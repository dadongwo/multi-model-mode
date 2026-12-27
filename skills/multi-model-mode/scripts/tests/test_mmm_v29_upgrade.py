# -*- coding: utf-8 -*-
"""TDD Red Test Suite for multi-model-mode v2.9.0 (offline, hermetic, stdlib-only).

Covers the 5 real-world reliability & workflow upgrades validated by the 8h A/B benchmark:
  1. Crash-safe persistence: fsync on events.jsonl & .state appends, atomic writes for
     gates/<sha>.json / red-check.json / no-tdd.json, shared read lock & fail-closed
     NUL-tail diagnostic in status.
  2. Parallel-block baseline isolation: per-block creation baseline snapshot at `new`,
     used by block-scope `gate` while integration-scope `gate` enforces global baseline.
  3. Live-view idle auto-exit (`--idle-exit`) & Orca `_terminal_alive` exit detection.
  4. Windows read-only snapshot (`S_IREAD` skip on Windows), `codex_ro_sandbox` ACL
     classification, and `_extract_orca_dispatch_fields` precision (dispatch IDs,
     worktree priority over generic cwd, effective vs requested model source).
  5. `ENV-NOTES.md` visibility in `status` and lean v2.9.0 Orca-First docs/rules contract.
"""
import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
SCRIPTS_DIR = os.path.abspath(os.path.join(TESTS_DIR, ".."))
SKILL_DIR = os.path.abspath(os.path.join(SCRIPTS_DIR, ".."))
REPO_ROOT = os.path.abspath(os.path.join(SKILL_DIR, "..", ".."))
MMM_BLOCK_PATH = os.path.join(SCRIPTS_DIR, "mmm-block")
LIVE_VIEW_PATH = os.path.join(SCRIPTS_DIR, "mmm_live_view.py")
SKILL_MD_PATH = os.path.join(SKILL_DIR, "SKILL.md")
COMMANDS_MD_PATH = os.path.join(SKILL_DIR, "references", "commands.md")
BRIEF_TPL_PATH = os.path.join(SKILL_DIR, "templates", "TASK-BRIEF.template.md")
OPENAI_YAML_PATH = os.path.join(SKILL_DIR, "agents", "openai.yaml")
MACHINE_SAFETY_PATH = os.path.join(REPO_ROOT, "rules", "machine-safety.md")
README_MD_PATH = os.path.join(REPO_ROOT, "README.md")

if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import mmm_live_view  # noqa: E402
import mmm_orca  # noqa: E402
import mmm_v2  # noqa: E402

AUTHOR = "Tester <tester@example.test>"
_CACHED_MOD = None


def _load_mmm_block():
    global _CACHED_MOD
    if _CACHED_MOD is None:
        loader = importlib.machinery.SourceFileLoader("mmm_block_v29_sut", MMM_BLOCK_PATH)
        spec = importlib.util.spec_from_loader(loader.name, loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        _CACHED_MOD = mod
    return _CACHED_MOD


def _on_rm_error(func, path, _exc):
    try:
        os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
        func(path)
    except OSError:
        pass


def _rmtree(path):
    if path and os.path.exists(path):
        shutil.rmtree(path, onerror=_on_rm_error)


def _write(path, text):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def _read_text(path):
    with open(path, encoding="utf-8", errors="replace") as fh:
        return fh.read()


def _run(args, cwd, env=None, timeout=120):
    return subprocess.run(
        args, cwd=cwd, env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout,
    )


def _git(repo, *args):
    p = _run(["git", *args], cwd=repo)
    if p.returncode != 0:
        raise AssertionError("git %s failed:\n%s\n%s" % (" ".join(args), p.stdout, p.stderr))
    return (p.stdout or "").strip()


def _isolated_env(ui_dir, extra=None):
    env = dict(os.environ)
    for k in list(env.keys()):
        if k.lower() in (
            "mmm_orca_ui", "mmm_orca_bin", "orca_cli_command", "mmm_orca_attention",
            "mmm_codex_base_url", "mmm_codex_api_key", "openai_api_key",
            "mmm_sub2api_admin_key", "sub2api_admin_key",
            "mmm_grok_circuit_file", "mmm_grok_lock_dir",
            "pi_coding_agent_dir", "pi_agent_dir", "pi_models_path", "pi_config_dir",
        ):
            env.pop(k, None)
    env["MMM_TEST_MODE"] = "1"
    env["MMM_ORCA_UI"] = "off"
    env["MMM_ORCA_UI_DIR"] = ui_dir
    env["MMM_NO_WIN_REG_KEY"] = "1"
    env["MMM_SKIP_QUOTA_HINT"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    if extra:
        env.update(extra)
    return env


def _make_fake_pi_cmd(root):
    py_p = os.path.join(root, "fake_pi_v29.py")
    _write(py_p, r'''# -*- coding: utf-8 -*-
import hashlib, json, os, sys
if "-e" in sys.argv and os.environ.get("MMM_RO_GUARD_NONCE"):
    nonce = os.environ["MMM_RO_GUARD_NONCE"]
    idx = sys.argv.index("-e")
    sha = hashlib.sha256(open(sys.argv[idx + 1], "rb").read()).hexdigest()
    sys.stderr.write("MMM_RO_GUARD_ACTIVE nonce=%s sha256=%s search=0\n" % (nonce, sha))
    sys.stderr.flush()
msg = {"type": "message", "message": {"role": "assistant", "content": [{"type": "text", "text": "Independent read-only blind review complete. Checked tests, gate results, and diff with no blocking issues.\nVERDICT: PASS\n"}]}}
sys.stdout.write(json.dumps(msg) + "\n")
sys.stdout.write(json.dumps({"type": "agent_end", "stopReason": "stop"}) + "\n")
sys.stdout.flush()
''')
    if os.name == "nt":
        cmd_p = os.path.join(root, "fake_pi_v29.cmd")
        _write(cmd_p, '@echo off\r\n"%s" -X utf8 -I "%s" %%*\r\nexit /b %%ERRORLEVEL%%\r\n' % (sys.executable, py_p))
        return cmd_p
    sh_p = os.path.join(root, "fake_pi_v29.sh")
    _write(sh_p, '#!/bin/sh\nexec "%s" -X utf8 -I "%s" "$@"\n' % (sys.executable, py_p))
    os.chmod(sh_p, 0o755)
    return sh_p


def _init_backend_repo_fixture(root):
    """Create a real git repo with 12 backend pytest tests + privacy invariant for baseline tests."""
    repo = os.path.join(root, "repo")
    coord = os.path.join(root, "coord")
    wt_root = os.path.join(root, "wt")
    ui_dir = os.path.join(root, "ui")
    os.makedirs(repo, exist_ok=True)
    os.makedirs(coord, exist_ok=True)
    os.makedirs(wt_root, exist_ok=True)
    os.makedirs(ui_dir, exist_ok=True)

    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Tester")
    _git(repo, "config", "user.email", "tester@example.test")
    _git(repo, "config", "mmm.coordDir", coord)

    _write(os.path.join(repo, "backend", "app.py"), "def base_val():\n    return 1\n")
    tests_src = [
        "from app import base_val\n",
        "def test_privacy_invariant():\n    assert base_val() == 1\n",
    ]
    for i in range(1, 12):
        tests_src.append("def test_base_%02d():\n    assert base_val() == 1\n" % i)
    _write(os.path.join(repo, "backend", "tests", "test_base.py"), "\n".join(tests_src))
    _write(os.path.join(repo, "backend", "__init__.py"), "")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial 12 backend tests")
    _git(repo, "branch", "integration")

    proj = {
        "wt_root": wt_root,
        "py_bin": sys.executable,
        "node_bin": "",
        "clone_dirs": [],
        "test_globs": ["backend/tests/test_*.py", "tests/test_*.py"],
        "forbidden_files": [],
        "direction_globs": [],
        "coordinator_model": "gemini-4-neon",
    }
    _write(os.path.join(coord, "project.json"), json.dumps(proj, indent=2) + "\n")
    _write(os.path.join(coord, "privacy-invariants.txt"), "tests/test_base.py::test_privacy_invariant\n")

    fake_pi = _make_fake_pi_cmd(root)
    grok_lock = os.path.join(root, "grok-lock")
    os.makedirs(grok_lock, exist_ok=True)
    env = _isolated_env(ui_dir, extra={
        "MMM_COORD_OWNER": "coord-v29",
        "MMM_PI_BIN": fake_pi,
        "MMM_GROK_LOCK_DIR": grok_lock,
    })

    def cli(*args, cwd=repo, extra_env=None):
        e = dict(env)
        if extra_env:
            e.update(extra_env)
        return _run([sys.executable, "-X", "utf8", MMM_BLOCK_PATH, *args], cwd=cwd, env=e)

    r_lock = cli("lock", "coord-v29")
    assert r_lock.returncode == 0, r_lock.stdout + r_lock.stderr
    r_bl = cli("baseline-init", "integration")
    assert r_bl.returncode == 0, r_bl.stdout + r_bl.stderr
    return {"repo": repo, "coord": coord, "wt_root": wt_root, "ui_dir": ui_dir, "cli": cli, "env": env}


# ===========================================================================
# 1. Crash-Safe Persistence & Fail-Closed Diagnostics
# ===========================================================================
class TestV29CrashSafePersistence(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="mmm-v29-persist-")
        self.ui_dir = os.path.join(self.root, "ui")
        os.makedirs(self.ui_dir, exist_ok=True)

    def tearDown(self):
        _rmtree(self.root)

    def test_event_calls_os_fsync(self):
        mod = _load_mmm_block()
        coord_d = os.path.join(self.root, "coord")
        os.makedirs(coord_d, exist_ok=True)
        fsync_calls = []
        orig_fsync = os.fsync

        def spy_fsync(fd):
            fsync_calls.append(fd)
            return orig_fsync(fd)

        with mock.patch.object(mod, "coord", return_value=coord_d), \
             mock.patch.object(os, "fsync", side_effect=spy_fsync):
            mod.event("unit_ping", block="blk-fsync")
        self.assertGreaterEqual(len(fsync_calls), 1, "event() MUST fsync events.jsonl before releasing lock")

    def test_no_bare_json_dump_open_writes_in_mmm_block(self):
        src = _read_text(MMM_BLOCK_PATH)
        bad_hits = re.findall(r"json\.dump\s*\([^)]*open\s*\(", src)
        self.assertEqual(bad_hits, [], "Found bare non-atomic json.dump(..., open(...)) writes: %r" % (bad_hits,))

    def test_status_detects_trailing_nul_corruption_fail_closed_with_hint(self):
        fx = _init_backend_repo_fixture(self.root)
        ev_p = os.path.join(fx["coord"], "events.jsonl")
        with open(ev_p, "ab") as fh:
            fh.write(b"\x00" * 41)
        before_bytes = open(ev_p, "rb").read()

        res = fx["cli"]("status")
        out = (res.stdout or "") + "\n" + (res.stderr or "")
        self.assertNotEqual(res.returncode, 0, "status MUST stay fail-closed on NUL-corrupted events.jsonl")
        self.assertEqual(open(ev_p, "rb").read(), before_bytes, "status MUST NOT auto-truncate or modify events.jsonl")
        self.assertRegex(out, r"(NUL|\\x00|空字节)", "diagnostic should mention NUL/空字节 corruption:\n%s" % out)
        self.assertIn("41", out, "diagnostic should report exact NUL byte count:\n%s" % out)
        self.assertIn("bak", out.lower(), "diagnostic should instruct backing up to bak/ before recovery:\n%s" % out)

    def test_append_state_line_helper_fsyncs(self):
        mod = _load_mmm_block()
        self.assertTrue(hasattr(mod, "_append_state_line"), "mmm-block should define _append_state_line helper")
        st_p = os.path.join(self.root, "sample.state")
        _write(st_p, "in_progress\n")
        fsync_calls = []
        orig_fsync = os.fsync

        def spy_fsync(fd):
            fsync_calls.append(fd)
            return orig_fsync(fd)

        with mock.patch.object(os, "fsync", side_effect=spy_fsync):
            mod._append_state_line(st_p, "note: hello")
        self.assertGreaterEqual(len(fsync_calls), 1, "_append_state_line MUST call os.fsync")
        self.assertIn("note: hello\n", _read_text(st_p))

    def test_missing_trailing_lf_rejected_by_both_reader_and_event_appender(self):
        mod = _load_mmm_block()
        coord_d = os.path.join(self.root, "coord-nolf")
        os.makedirs(coord_d, exist_ok=True)
        ev_p = os.path.join(coord_d, "events.jsonl")
        # Write a valid JSON record WITHOUT trailing LF (simulating crash truncation right before '\n')
        raw = json.dumps({"event": "lock", "owner": "c1", "schema_version": 3})
        with open(ev_p, "wb") as fh:
            fh.write(raw.encode("utf-8"))
        with mock.patch.object(mod, "coord", return_value=coord_d):
            with self.assertRaises(SystemExit):
                mod._read_audit_events()
            with self.assertRaises(SystemExit):
                mod.event("unit_after_nolf", block="blk-nolf")
        # File must remain untouched (no two-JSON-object fusion!)
        self.assertEqual(open(ev_p, "rb").read(), raw.encode("utf-8"))

    def test_event_refuses_symlink_target(self):
        mod = _load_mmm_block()
        coord_d = os.path.join(self.root, "coord-sym")
        os.makedirs(coord_d, exist_ok=True)
        ev_p = os.path.join(coord_d, "events.jsonl")
        with mock.patch.object(mod, "coord", return_value=coord_d), \
             mock.patch.object(os.path, "islink", side_effect=lambda p: os.path.normcase(p) == os.path.normcase(ev_p)):
            with self.assertRaises(SystemExit):
                mod.event("unit_sym", block="blk-sym")

    def test_read_audit_reports_exact_first_nul_byte_offset(self):
        mod = _load_mmm_block()
        coord_d = os.path.join(self.root, "coord-nuloff")
        os.makedirs(coord_d, exist_ok=True)
        ev_p = os.path.join(coord_d, "events.jsonl")
        prefix = b'{"event":"ok"}\nabcde'  # 15 bytes line1 + 5 bytes before NUL => exact NUL offset = 20
        with open(ev_p, "wb") as fh:
            fh.write(prefix + b"\x00\x00\n")
        buf = []
        with mock.patch.object(mod, "coord", return_value=coord_d), \
             mock.patch.object(mod, "die", side_effect=lambda msg, code=1: (buf.append(msg), (_ for _ in ()).throw(SystemExit(code)))):
            with self.assertRaises(SystemExit):
                mod._read_audit_events()
        self.assertTrue(buf and ("首个 NUL 字节偏移=20" in buf[0]), "Expected exact NUL offset 20, got: %r" % (buf,))


# ===========================================================================
# 2. Parallel-Block Baseline Isolation
# ===========================================================================
class TestV29ParallelBlockBaselineIsolation(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="mmm-v29-parbase-")

    def tearDown(self):
        _rmtree(self.root)

    def test_parallel_block_b_gate_passes_after_block_a_finishes_and_adds_tests(self):
        fx = _init_backend_repo_fixture(self.root)
        cli = fx["cli"]

        # Open two parallel blocks from the same 12-test integration baseline
        self.assertEqual(cli("new", "blk-a", "--branch", "feat/blk-a", "--base", "integration").returncode, 0)
        self.assertEqual(cli("new", "blk-b", "--branch", "feat/blk-b", "--base", "integration").returncode, 0)

        # Both blocks must have creation-time baseline snapshots
        for blk in ("blk-a", "blk-b"):
            self.assertTrue(os.path.isfile(os.path.join(fx["coord"], "blocks", blk, "base-baseline.json")))
            self.assertTrue(os.path.isfile(os.path.join(fx["coord"], "blocks", blk, "base-baseline-ids.txt")))

        wt_a = os.path.join(fx["wt_root"], "feat", "blk-a")
        wt_b = os.path.join(fx["wt_root"], "feat", "blk-b")
        _write(os.path.join(fx["coord"], "blocks", "blk-a", "allowed.txt"), "backend/mod_a.py\nbackend/tests/test_a.py\n")
        _write(os.path.join(fx["coord"], "blocks", "blk-b", "allowed.txt"), "backend/mod_b.py\nbackend/tests/test_b.py\n")

        # Block A: red -> freeze -> implement -> commit -> gate -> review -> finish (adds 2 tests => global baseline 14)
        _write(os.path.join(wt_a, "backend", "tests", "test_a.py"),
               "import os, sys\n"
               "_BE = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))\n"
               "if _BE not in sys.path: sys.path.insert(0, _BE)\n"
               "def test_a1():\n"
               "    assert os.path.isfile(os.path.join(_BE, 'mod_a.py'))\n"
               "    import mod_a\n"
               "    assert mod_a.fn_a() == 10\n"
               "def test_a2():\n"
               "    assert os.path.isfile(os.path.join(_BE, 'mod_a.py'))\n"
               "    import mod_a\n"
               "    assert mod_a.fn_a() > 0\n")
        r_ra = cli("red-check", "blk-a", "--", sys.executable, "-m", "pytest", "backend/tests/test_a.py")
        self.assertEqual(r_ra.returncode, 0, r_ra.stdout + r_ra.stderr)
        self.assertEqual(cli("freeze-tests", "blk-a", "--test-writer-model", "claude-sonnet-5-5").returncode, 0)
        _write(os.path.join(wt_a, "backend", "mod_a.py"), "def fn_a():\n    return 10\n")
        r_ca = cli("commit", "blk-a", "--writer-model", "gemini-4-neon", "-m", "blk-a impl", "--author", AUTHOR)
        self.assertEqual(r_ca.returncode, 0, r_ca.stdout + r_ca.stderr)
        sha_a = _git(wt_a, "rev-parse", "HEAD")
        r_ga = cli("gate", "blk-a", sha_a, "--full")
        self.assertEqual(r_ga.returncode, 0, r_ga.stdout + r_ga.stderr)
        pf_a = os.path.join(fx["coord"], "blocks", "blk-a", "work", "rev.md")
        out_a = os.path.join(fx["coord"], "blocks", "blk-a", "rev.out.md")
        _write(pf_a, "Review blk-a\n")
        r_run_a = cli("run", "blk-a", "--role", "reviewer", "--model", "grok-4.7", "--prompt-file", pf_a, "--out", out_a)
        self.assertEqual(r_run_a.returncode, 0, r_run_a.stdout + r_run_a.stderr)
        r_rp_a = cli("review-pass", "blk-a", sha_a, "--model", "grok-4.7", "--file", out_a)
        self.assertEqual(r_rp_a.returncode, 0, r_rp_a.stdout + r_rp_a.stderr)
        r_fa = cli("finish", "blk-a", sha_a)
        self.assertEqual(r_fa.returncode, 0, r_fa.stdout + r_fa.stderr)

        # Verify global baseline now has 14 tests
        global_ids = open(os.path.join(fx["coord"], "baseline-ids.txt"), encoding="utf-8").read().splitlines()
        self.assertEqual(len(global_ids), 14)

        # Block B (on older 12-test base, without blk-a's tests!): add 2 tests, implement, commit, gate -> MUST PASS!
        _write(os.path.join(wt_b, "backend", "tests", "test_b.py"),
               "import os, sys\n"
               "_BE = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))\n"
               "if _BE not in sys.path: sys.path.insert(0, _BE)\n"
               "def test_b1():\n"
               "    assert os.path.isfile(os.path.join(_BE, 'mod_b.py'))\n"
               "    import mod_b\n"
               "    assert mod_b.fn_b() == 20\n"
               "def test_b2():\n"
               "    assert os.path.isfile(os.path.join(_BE, 'mod_b.py'))\n"
               "    import mod_b\n"
               "    assert mod_b.fn_b() > 0\n")
        r_rb = cli("red-check", "blk-b", "--", sys.executable, "-m", "pytest", "backend/tests/test_b.py")
        self.assertEqual(r_rb.returncode, 0, r_rb.stdout + r_rb.stderr)
        self.assertEqual(cli("freeze-tests", "blk-b", "--test-writer-model", "claude-sonnet-5-5").returncode, 0)
        _write(os.path.join(wt_b, "backend", "mod_b.py"), "def fn_b():\n    return 20\n")
        r_cb = cli("commit", "blk-b", "--writer-model", "gemini-4-neon", "-m", "blk-b impl", "--author", AUTHOR)
        self.assertEqual(r_cb.returncode, 0, r_cb.stdout + r_cb.stderr)
        sha_b = _git(wt_b, "rev-parse", "HEAD")
        r_gb = cli("gate", "blk-b", sha_b, "--full")
        self.assertEqual(r_gb.returncode, 0, "Parallel Block B block-scope gate must NOT false-alarm on Block A's new tests:\n%s\n%s" % (r_gb.stdout, r_gb.stderr))

        # Block B finishes -> post-merge integration gate runs against global 14-test baseline and brings total to 16!
        pf_b = os.path.join(fx["coord"], "blocks", "blk-b", "work", "rev.md")
        out_b = os.path.join(fx["coord"], "blocks", "blk-b", "rev.out.md")
        _write(pf_b, "Review blk-b\n")
        self.assertEqual(cli("run", "blk-b", "--role", "reviewer", "--model", "grok-4.7", "--prompt-file", pf_b, "--out", out_b).returncode, 0)
        self.assertEqual(cli("review-pass", "blk-b", sha_b, "--model", "grok-4.7", "--file", out_b).returncode, 0)
        r_fb = cli("finish", "blk-b", sha_b)
        self.assertEqual(r_fb.returncode, 0, r_fb.stdout + r_fb.stderr)
        final_ids = open(os.path.join(fx["coord"], "baseline-ids.txt"), encoding="utf-8").read().splitlines()
        self.assertEqual(len(final_ids), 16)

    def test_parallel_block_still_blocks_deleting_creation_baseline_test(self):
        fx = _init_backend_repo_fixture(self.root)
        cli = fx["cli"]
        self.assertEqual(cli("new", "blk-del", "--branch", "feat/blk-del", "--base", "integration").returncode, 0)
        wt_d = os.path.join(fx["wt_root"], "feat", "blk-del")
        _write(os.path.join(fx["coord"], "blocks", "blk-del", "allowed.txt"), "backend/tests/test_base.py\nbackend/app.py\n")
        self.assertEqual(cli("no-tdd", "blk-del", "--reason", "testing deletion ratchet still fails").returncode, 0)
        orig = _read_text(os.path.join(wt_d, "backend", "tests", "test_base.py"))
        _write(os.path.join(wt_d, "backend", "tests", "test_base.py"), orig.replace("def test_base_01():", "def _removed_01():"))
        r_cd = cli("commit", "blk-del", "--writer-model", "gemini-4-neon", "-m", "delete test", "--author", AUTHOR)
        self.assertEqual(r_cd.returncode, 0, r_cd.stdout + r_cd.stderr)
        sha_d = _git(wt_d, "rev-parse", "HEAD")
        r_gd = cli("gate", "blk-del", sha_d, "--full")
        self.assertNotEqual(r_gd.returncode, 0, "Deleting a creation-baseline test must STILL fail block-scope gate")

        # Tampering with base-baseline-ids.txt to hide the deleted test MUST be rejected fail-closed!
        blk_ids_p = os.path.join(fx["coord"], "blocks", "blk-del", "base-baseline-ids.txt")
        lines = [ln for ln in _read_text(blk_ids_p).splitlines() if "test_base_01" not in ln]
        _write(blk_ids_p, "\n".join(lines) + "\n")
        r_tamper = cli("gate", "blk-del", sha_d, "--full")
        out_t = (r_tamper.stdout or "") + "\n" + (r_tamper.stderr or "")
        self.assertNotEqual(r_tamper.returncode, 0, "Tampered base-baseline-ids.txt MUST fail closed")
        self.assertIn("SHA256", out_t)

    def test_baseline_for_gate_returns_in_memory_verified_set_and_refuses_global_id_mixing(self):
        mod = _load_mmm_block()
        fx = _init_backend_repo_fixture(self.root)
        self.assertEqual(fx["cli"]("new", "blk-mem", "--branch", "feat/blk-mem", "--base", "integration").returncode, 0)
        with mock.patch.object(mod, "coord", return_value=fx["coord"]):
            bl_obj, ids_set = mod._baseline_for_gate("blk-mem", "block")
            self.assertIsInstance(bl_obj, dict)
            self.assertIsInstance(ids_set, set)
            self.assertEqual(len(ids_set), 12)
            # Corrupting base-baseline-ids.txt AFTER _baseline_for_gate returns does NOT mutate already-verified ids_set!
            blk_ids_p = os.path.join(fx["coord"], "blocks", "blk-mem", "base-baseline-ids.txt")
            _write(blk_ids_p, "only_one_id\n")
            self.assertEqual(len(ids_set), 12)
            # And a subsequent call to _baseline_for_gate immediately rejects the tampered file fail-closed!
            with self.assertRaises(SystemExit):
                mod._baseline_for_gate("blk-mem", "block")

        # Also verify _snapshot_block_baseline refuses creating a block snapshot when baseline.json has backend tests but baseline-ids.txt is missing!
        c2 = os.path.join(self.root, "coord-mix")
        os.makedirs(c2, exist_ok=True)
        _write(os.path.join(c2, "baseline.json"), json.dumps({"sha": "abc", "collected": 12}))
        with mock.patch.object(mod, "coord", return_value=c2):
            with self.assertRaises(SystemExit):
                mod._snapshot_block_baseline("blk-noids")

    def test_torn_global_baseline_pair_rejected_by_snapshot_and_gate(self):
        mod = _load_mmm_block()
        fx = _init_backend_repo_fixture(self.root)
        # Verify baseline-init recorded ids_sha256 in global baseline.json
        bl_raw = json.loads(_read_text(os.path.join(fx["coord"], "baseline.json")))
        self.assertTrue(isinstance(bl_raw.get("ids_sha256"), str) and len(bl_raw["ids_sha256"]) == 64)
        # Simulate a torn baseline publish: replace baseline-ids.txt with Version B while baseline.json stays Version A
        orig_ids = _read_text(os.path.join(fx["coord"], "baseline-ids.txt"))
        torn_ids = orig_ids.replace("test_base_01", "test_base_v2_replacement")
        _write(os.path.join(fx["coord"], "baseline-ids.txt"), torn_ids)
        with mock.patch.object(mod, "coord", return_value=fx["coord"]):
            with self.assertRaises(SystemExit):
                mod._snapshot_block_baseline("blk-torn")
            with self.assertRaises(SystemExit):
                mod._baseline_for_gate("integration", "integration")

        # Also test zero-test real baseline format (empty baseline-ids.txt + ids_sha256 of b"") returns exact set(), never {""}!
        import hashlib as _hl
        c3 = os.path.join(self.root, "coord-zero")
        os.makedirs(c3, exist_ok=True)
        _write(os.path.join(c3, "project.json"), json.dumps({"gate_commands": None}))
        empty_sha = _hl.sha256(b"").hexdigest()
        _write(os.path.join(c3, "baseline.json"), json.dumps({"sha": "z0", "collected": 0, "ids_sha256": empty_sha}))
        _write(os.path.join(c3, "baseline-ids.txt"), "")
        with mock.patch.object(mod, "coord", return_value=c3):
            meta_z = mod._snapshot_block_baseline("blk-z")
            self.assertEqual(meta_z.get("base_baseline_ids_sha256"), empty_sha)
            mod.event("new", block="blk-z", **meta_z)
            bl_z, ids_z = mod._baseline_for_gate("blk-z", "block")
            self.assertEqual(bl_z.get("collected"), 0)
            self.assertEqual(ids_z, set(), "Zero-test baseline must parse as empty set(), not {''}")

        # Verify custom-gate collected=0 without ids file consistently returns (bl_obj, None), never global IDs!
        c4 = os.path.join(self.root, "coord-custom0")
        os.makedirs(c4, exist_ok=True)
        _write(os.path.join(c4, "project.json"), json.dumps({"gate_commands": [["echo", "ok"]]}))
        _write(os.path.join(c4, "baseline.json"), json.dumps({"sha": "cg0", "collected": 0}))
        with mock.patch.object(mod, "coord", return_value=c4):
            meta_c4 = mod._snapshot_block_baseline("blk-cg0")
            mod.event("new", block="blk-cg0", **meta_c4)
            bl_c4, ids_c4 = mod._baseline_for_gate("blk-cg0", "block")
            self.assertEqual(bl_c4.get("collected"), 0)
            self.assertIsNone(ids_c4)

        # Runtime spy verifying cmd_baseline_init actually writes baseline.json BEFORE baseline-ids.txt (not comment matching!)
        write_order = []
        orig_atomic = mod._atomic_write_no_symlink

        def spy_atomic(path, content):
            write_order.append(os.path.basename(path))
            return orig_atomic(path, content)

        c5 = os.path.join(self.root, "coord-order")
        os.makedirs(c5, exist_ok=True)
        _write(os.path.join(c5, "project.json"), json.dumps({"gate_commands": None}))
        fake_suite_dir = os.path.join(self.root, "fake-suite-dir")
        os.makedirs(fake_suite_dir, exist_ok=True)
        _write(os.path.join(fake_suite_dir, "exits.txt"), "collect_exit=0\npytest_exit=0\nDONE\n")
        fake_parsed = {
            "exits": {"collect_exit": "0", "pytest_exit": "0"},
            "pytest_summary": "12 passed in 0.1s",
            "counts": {"passed": 12},
            "status": {},
            "ids": ["tests/t.py::test_%02d" % i for i in range(12)],
            "vitest_files": None, "vitest_tests": None, "vf": None, "vt": None,
        }
        with mock.patch.object(mod, "coord", return_value=c5), \
             mock.patch.object(mod, "need_lock"), \
             mock.patch.object(mod, "_coord_op_guard", return_value=mock.MagicMock(__enter__=lambda s: None, __exit__=lambda s, *a: False)), \
             mock.patch.object(mod, "git", return_value="a" * 40), \
             mock.patch.object(mod, "run_suites", return_value=(fake_suite_dir, "")), \
             mock.patch.object(mod, "parse", return_value=fake_parsed), \
             mock.patch.object(mod, "_suite_flags", return_value=(True, False, [])), \
             mock.patch.object(mod, "_atomic_write_no_symlink", side_effect=spy_atomic):
            mod.cmd_baseline_init(["a" * 40, "--rerun"])
        self.assertIn("baseline.json", write_order)
        self.assertIn("baseline-ids.txt", write_order)
        self.assertLess(
            write_order.index("baseline.json"),
            write_order.index("baseline-ids.txt"),
            "cmd_baseline_init MUST write baseline.json before baseline-ids.txt at runtime, got: %r" % (write_order,),
        )


# ===========================================================================
# 3. Live-View Idle Auto-Exit & Orca Terminal Liveness
# ===========================================================================
class TestV29LiveViewIdleExitAndOrcaLiveness(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="mmm-v29-live-")

    def tearDown(self):
        _rmtree(self.root)

    def test_live_view_auto_exits_after_idle_when_all_runs_done(self):
        wk = "0123456789abcdef"
        ev_p = os.path.join(self.root, "watches", wk, "events.jsonl")
        now_t = time.time()
        _write(ev_p, "\n".join([
            json.dumps({"event": "start", "run_id": "r1", "role": "reviewer", "model": "grok-4.7", "ts": now_t, "started_at": now_t}),
            json.dumps({"event": "done", "run_id": "r1", "role": "reviewer", "model": "grok-4.7", "final_status": "ok", "reason": "normal", "ts": now_t + 1}),
        ]) + "\n")
        env = _isolated_env(self.root)
        t0 = time.monotonic()
        proc = _run(
            [sys.executable, "-I", "-X", "utf8", "-u", LIVE_VIEW_PATH, "--watch-key", wk, "--poll-ms", "200", "--idle-exit", "1"],
            cwd=self.root, env=env, timeout=10,
        )
        elapsed = time.monotonic() - t0
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertLess(elapsed, 8.0, "live view should auto-exit shortly after idle-exit=1s")

    def test_live_view_exits_when_watch_dir_deleted(self):
        wk = "fedcba9876543210"
        watch_dir = os.path.join(self.root, "watches", wk)
        ev_p = os.path.join(watch_dir, "events.jsonl")
        now_t = time.time()
        _write(ev_p, json.dumps({"event": "start", "run_id": "r2", "role": "reviewer", "model": "grok-4.7", "ts": now_t, "started_at": now_t}) + "\n")
        env = _isolated_env(self.root)
        proc = subprocess.Popen(
            [sys.executable, "-I", "-X", "utf8", "-u", LIVE_VIEW_PATH, "--watch-key", wk, "--poll-ms", "200", "--idle-exit", "30"],
            cwd=self.root, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
        )
        try:
            time.sleep(0.5)
            _rmtree(watch_dir)
            rc = proc.wait(timeout=8)
            self.assertEqual(rc, 0)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    def test_orca_terminal_alive_checks_state_and_exit_code(self):
        self.assertFalse(mmm_orca._terminal_alive({"state": "exited"}))
        self.assertFalse(mmm_orca._terminal_alive({"state": "closed"}))
        self.assertFalse(mmm_orca._terminal_alive({"exitCode": 0}))
        self.assertFalse(mmm_orca._terminal_alive({"exit_code": 1}))
        self.assertTrue(mmm_orca._terminal_alive({"status": "running", "alive": True, "exitCode": None}))

    def test_live_view_exits_with_permanent_incomplete_tail_and_handles_bad_ts(self):
        wk = "1122334455667788"
        ev_p = os.path.join(self.root, "watches", wk, "events.jsonl")
        now_t = time.time()
        # Include a bad timestamp string + a permanent incomplete trailing partial JSON line
        _write(ev_p, "\n".join([
            json.dumps({"event": "start", "run_id": "r3", "role": "reviewer", "model": "grok-4.7", "ts": "bad-ts", "started_at": now_t}),
            json.dumps({"event": "done", "run_id": "r3", "role": "reviewer", "model": "grok-4.7", "final_status": "ok", "reason": "normal", "ts": now_t + 1}),
        ]) + "\n{\"event\":\"partial_truncated_without_lf")
        env = _isolated_env(self.root)
        proc = _run(
            [sys.executable, "-I", "-X", "utf8", "-u", LIVE_VIEW_PATH, "--watch-key", wk, "--poll-ms", "200", "--idle-exit", "1"],
            cwd=self.root, env=env, timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


# ===========================================================================
# 4. Windows Snapshot, Codex RO ACL Classification & Orca Dispatch Precision
# ===========================================================================
class TestV29SnapshotAclAndDispatchPrecision(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="mmm-v29-snap-")

    def tearDown(self):
        _rmtree(self.root)

    def test_export_readonly_snapshot_avoids_dos_readonly_bit_on_windows(self):
        repo = os.path.join(self.root, "repo")
        snap = os.path.join(self.root, "snap")
        os.makedirs(repo, exist_ok=True)
        _git(repo, "init", "-b", "main")
        _git(repo, "config", "user.name", "Tester")
        _git(repo, "config", "user.email", "tester@example.test")
        _write(os.path.join(repo, "hello.txt"), "hello snapshot\n")
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "init")
        sha = _git(repo, "rev-parse", "HEAD")
        mmm_v2.export_readonly_snapshot(repo, sha, snap)
        target = os.path.join(snap, "hello.txt")
        self.assertTrue(os.path.isfile(target))
        mode = os.stat(target).st_mode
        if os.name == "nt":
            self.assertTrue(bool(mode & stat.S_IWRITE), "Windows snapshot files must not force DOS S_IREAD attribute")
        else:
            self.assertFalse(bool(mode & stat.S_IWRITE), "POSIX snapshot files should remain read-only")

    def test_extract_orca_dispatch_fields_precision_and_model_source(self):
        mod = _load_mmm_block()
        # Case A: unrelated top-level RPC `id`, generic `cwd`, effective vs requested model
        payload_a = {
            "id": "rpc-envelope-999",
            "cwd": "C:/unrelated/dir",
            "dispatch": {"id": "ctx_112233445566"},
            "worker": {
                "dispatchId": "ctx_112233445566",
                "worktreeId": "repo1::D:/worktrees/feat/blk-a",
                "startOptions": {
                    "launch": {
                        "effective": {"agent": "codex", "model": "gpt-6.3-astra"},
                        "requested": {"agent": "codex", "model": "gpt-6.2-sol"},
                    }
                },
            },
            "projection": {
                "id": "proj_other_id",
                "dispatchId": "ctx_112233445566",
                "workspace": {"id": "repo1::D:/worktrees/feat/blk-a"},
            },
        }
        res_a = mod._extract_orca_dispatch_fields(payload_a)
        self.assertEqual(len(res_a), 5, "_extract_orca_dispatch_fields should return 5-tuple including model_source")
        ids, wt, agent, model, model_src = res_a
        self.assertEqual(ids, ["ctx_112233445566"])
        self.assertEqual(wt, "D:/worktrees/feat/blk-a")
        self.assertEqual(agent, "codex")
        self.assertEqual(model, "gpt-6.3-astra")
        self.assertEqual(model_src, "effective")

        # Case B: only requested model present
        payload_b = {
            "dispatch": {"id": "ctx_aabbccddeeff"},
            "worker": {
                "dispatchId": "ctx_aabbccddeeff",
                "worktreeId": "repo1::D:/worktrees/feat/blk-b",
                "startOptions": {
                    "launch": {
                        "requested": {"agent": "codex", "model": "gpt-6.2-sol"},
                    }
                },
            },
        }
        ids_b, wt_b, ag_b, mod_b, src_b = mod._extract_orca_dispatch_fields(payload_b)
        self.assertEqual(ids_b, ["ctx_aabbccddeeff"])
        self.assertEqual(wt_b, "D:/worktrees/feat/blk-b")
        self.assertEqual(ag_b, "codex")
        self.assertEqual(mod_b, "gpt-6.2-sol")
        self.assertEqual(src_b, "requested")

        # Case C: bare projection.id WITHOUT authoritative dispatchId/dispatch.id must NOT become a dispatch ID!
        payload_c = {
            "projection": {"id": "proj_only_id"},
            "worker": {"worktreeId": "repo1::D:/worktrees/feat/blk-c"},
        }
        ids_c, _wt_c, _ag_c, _mod_c, _src_c = mod._extract_orca_dispatch_fields(payload_c)
        self.assertEqual(ids_c, [], "projection.id alone must not be accepted as a dispatch ID")

        # Case D: conflicting worktreePath vs worker.worktreeId MUST fail closed!
        payload_d = {
            "worktreePath": "D:/worktrees/feat/spoofed",
            "dispatch": {"id": "ctx_conflict_wt"},
            "worker": {
                "dispatchId": "ctx_conflict_wt",
                "worktreeId": "repo1::D:/worktrees/feat/real-wt",
            },
        }
        with self.assertRaises(SystemExit):
            mod._extract_orca_dispatch_fields(payload_d)

        # Case E: bare absolute worktreeId & top-level startOptions conflict detection
        payload_e = {
            "dispatch": {"id": "ctx_bare_abs"},
            "startOptions": {"resolvedWorktreeId": "D:/worktrees/feat/top-wt"},
            "worker": {
                "dispatchId": "ctx_bare_abs",
                "worktreeId": "D:/worktrees/feat/worker-wt",
            },
        }
        with self.assertRaises(SystemExit):
            mod._extract_orca_dispatch_fields(payload_e)

    def test_classify_windows_codex_ro_acl_denied_as_config_error(self):
        reason, subtype, _ = mmm_v2.classify_error_text(
            "Windows sandbox unelevated error:\n[WinError 5] Access is denied reading snapshot file"
        )
        self.assertEqual(reason, "config_error")
        self.assertEqual(subtype, "codex_ro_acl_denied")
        # Must NOT false-match unrelated os error 53!
        r53, s53, _ = mmm_v2.classify_error_text("Windows sandbox failure (os error 53)")
        self.assertNotEqual(s53, "codex_ro_acl_denied")


# ===========================================================================
# 5. ENV-NOTES.md Visibility & Lean v2.9.0 Docs/Rules Contract
# ===========================================================================
class TestV29EnvNotesAndDocsContract(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="mmm-v29-notes-")

    def tearDown(self):
        _rmtree(self.root)

    def test_status_surfaces_env_notes_only_when_present(self):
        fx = _init_backend_repo_fixture(self.root)
        r0 = fx["cli"]("status")
        self.assertEqual(r0.returncode, 0, r0.stdout + r0.stderr)
        self.assertNotIn("ENV-NOTES.md", r0.stdout)
        notes_p = os.path.join(fx["coord"], "ENV-NOTES.md")
        self.assertFalse(os.path.exists(notes_p), "status/new must not create empty ENV-NOTES.md")

        _write(notes_p, "- [Blender 5.3.1 / RX 6800 XT] 关闭 use_dof 防无头渲染死锁\n- [Windows] 串口/端口冲突避让\n")
        r1 = fx["cli"]("status")
        self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
        self.assertIn("ENV-NOTES.md", r1.stdout)
        self.assertIn("2", r1.stdout)

        # Single-block status <block> MUST also surface ENV-NOTES.md!
        self.assertEqual(fx["cli"]("new", "blk-notes", "--branch", "feat/blk-notes", "--base", "integration").returncode, 0)
        r2 = fx["cli"]("status", "blk-notes")
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        self.assertIn("ENV-NOTES.md", r2.stdout)

    def test_v29_skill_rules_commands_and_template_contract(self):
        skill_txt = _read_text(SKILL_MD_PATH)
        skill_lines = skill_txt.splitlines()
        self.assertLessEqual(len(skill_lines), 75, "SKILL.md must remain ultra-lean (<= 75 lines, got %d)" % len(skill_lines))
        self.assertIn("v2.9.0", skill_txt)
        self.assertIn("ENV-NOTES.md", skill_txt)
        self.assertRegex(skill_txt, r"按需并行")
        self.assertRegex(skill_txt, r"体验验收")
        self.assertRegex(skill_txt, r"(单一主创|单一主笔|1\s*个主笔)")

        if os.path.isfile(MACHINE_SAFETY_PATH):
            ms_txt = _read_text(MACHINE_SAFETY_PATH)
            self.assertLessEqual(len(ms_txt.splitlines()), 22)
            self.assertIn("v2.9.0", ms_txt)
            self.assertNotIn("工作区已覆盖为反重力", ms_txt)
            self.assertNotIn("严禁调 `orca` CLI", ms_txt)

        cmd_txt = _read_text(COMMANDS_MD_PATH)
        self.assertIn("v2.9.0", cmd_txt)
        self.assertIn("ENV-NOTES.md", cmd_txt)
        self.assertIn("--idle-exit", cmd_txt)
        self.assertIn("--no-read-memories", cmd_txt)
        self.assertIn("--web-search disabled", cmd_txt)
        self.assertIn("follow_up", cmd_txt)
        # Ensure default high-risk 2nd review example actually uses grok-4.7 rather than only showing fallback sol
        self.assertIn("--role reviewer --model grok-4.7", cmd_txt)

        tpl_txt = _read_text(BRIEF_TPL_PATH)
        self.assertIn("ENV-NOTES.md", tpl_txt)
        self.assertIn("体验验收", tpl_txt)
        self.assertNotIn("派工时自动记录 sha256 到事件日志", tpl_txt)

        yaml_txt = _read_text(OPENAI_YAML_PATH)
        self.assertIn("v2.9.0", yaml_txt)

        if os.path.isfile(README_MD_PATH):
            readme_txt = _read_text(README_MD_PATH)
            self.assertIn("v2.9.0", readme_txt)


class TestCodexV0180HardeningFlags(unittest.TestCase):
    def test_build_codex_exec_cmd_v0180_and_legacy_fallback(self):
        # 1) Codex >= 0.180.0 read-only reviewer: native --effort + offline/zero-memory/no-subagents hardening
        ro_180 = mmm_v2.build_codex_exec_cmd(
            "codex.exe", "/snap", "/out.md", "gpt-6.3-astra",
            sandbox="workspace-write", effort="high",
            is_native_oauth=True, read_only=True, codex_version=(0, 180, 0),
        )
        self.assertEqual(ro_180[ro_180.index("--sandbox") + 1], "read-only")
        self.assertEqual(ro_180[ro_180.index("--effort") + 1], "high")
        self.assertEqual(ro_180[ro_180.index("--web-search") + 1], "disabled")
        self.assertIn("--no-read-memories", ro_180)
        self.assertIn("--no-subagents", ro_180)
        self.assertIn('approval_policy="never"', ro_180)
        self.assertIn('windows.sandbox="unelevated"', ro_180)
        self.assertFalse(any("model_reasoning_effort" in a for a in ro_180), ro_180)
        for forbidden in ("--trust", "--approve-for-me", "--dangerously-bypass-approvals-and-sandbox", "danger-full-access"):
            self.assertNotIn(forbidden, ro_180)

        # 2) Codex >= 0.180.0 writer (non-OAuth): native --effort, NO read-only restriction or OAuth flags
        wr_180 = mmm_v2.build_codex_exec_cmd(
            "codex.exe", "/wt", "/out.md", "gpt-6.3-astra",
            sandbox="workspace-write", effort="medium",
            is_native_oauth=False, read_only=False, codex_version=(0, 180, 0),
        )
        self.assertEqual(wr_180[wr_180.index("--sandbox") + 1], "workspace-write")
        self.assertEqual(wr_180[wr_180.index("--effort") + 1], "medium")
        self.assertEqual(wr_180[wr_180.index("-C") + 1], "/wt")
        self.assertEqual(wr_180[wr_180.index("-o") + 1], "/out.md")
        self.assertEqual(wr_180[-1], "-")
        self.assertNotIn("--web-search", wr_180)
        self.assertNotIn("--no-read-memories", wr_180)
        self.assertNotIn("--no-subagents", wr_180)
        self.assertNotIn('approval_policy="never"', wr_180)
        self.assertNotIn('windows.sandbox="unelevated"', wr_180)
        self.assertFalse(any("model_reasoning_effort" in a for a in wr_180), wr_180)

        # 3) Legacy or malformed codex_version tuples: NEVER crash with TypeError, ALWAYS fall back safely to -c
        for ver in ((0, 179, 0), None, (0, 180, None), (0, 180, 0, "rc"), (True, 180, 0), (-1, 180, 0), "0.180.0"):
            ro_old = mmm_v2.build_codex_exec_cmd(
                "codex.exe", "/snap", "/out.md", "gpt-6.3-astra",
                sandbox="read-only", effort="high",
                is_native_oauth=True, read_only=True, codex_version=ver,
            )
            self.assertIn('model_reasoning_effort="high"', ro_old)
            self.assertNotIn("--effort", ro_old)
            self.assertNotIn("--web-search", ro_old)
            self.assertNotIn("--no-read-memories", ro_old)
            self.assertNotIn("--no-subagents", ro_old)

        # 4) Rejects danger-full-access and forbidden/injected effort values
        with self.assertRaises(ValueError):
            mmm_v2.build_codex_exec_cmd(
                "codex.exe", "/wt", "/out.md", "gpt-6.3-astra",
                sandbox="danger-full-access", effort="high",
                read_only=False, codex_version=(0, 180, 0),
            )
        for bad_eff in ("--trust", "--approve-for-me", "", "high --trust", "-x", "turbo"):
            with self.assertRaises(ValueError):
                mmm_v2.build_codex_exec_cmd(
                    "codex.exe", "/snap", "/out.md", "gpt-6.3-astra",
                    sandbox="read-only", effort=bad_eff,
                    read_only=True, codex_version=(0, 180, 0),
                )

    def test_seatbelt_prefix_preserved_and_writable_codex_out_path(self):
        root = tempfile.mkdtemp(prefix="mmm-v29-sb-")
        self.addCleanup(_rmtree, root)
        fx = _init_backend_repo_fixture(root)
        self.assertEqual(fx["cli"]("new", "blk-sb", "--branch", "feat/blk-sb", "--base", "integration").returncode, 0)
        bd = os.path.join(fx["coord"], "blocks", "blk-sb")
        wt = os.path.join(fx["wt_root"], "feat", "blk-sb")
        pf = os.path.join(root, "sb-prompt.md")
        _write(pf, "Review code under macOS Seatbelt.\n")
        mod = _load_mmm_block()
        meta = {}
        orig_cwd = os.getcwd()
        os.chdir(fx["repo"])
        self.addCleanup(os.chdir, orig_cwd)
        fake_gw = {"auth_mode": "native_oauth", "sandbox": "read-only"}
        mac_tmp = os.path.join(root, "mac-os-tmp")
        os.makedirs(mac_tmp, exist_ok=True)
        with mock.patch.object(mod, "_HAS_MACOS_SEATBELT", True), \
             mock.patch.object(mod, "SANDBOX_EXEC_BIN", "/usr/bin/sandbox-exec"), \
             mock.patch.object(mod, "coord", return_value=fx["coord"]), \
             mock.patch.object(mod, "repo_root", return_value=fx["repo"]), \
             mock.patch.object(mod, "project_cfg", return_value=json.loads(_read_text(os.path.join(fx["coord"], "project.json")))), \
             mock.patch.dict(os.environ, {"TMPDIR": mac_tmp}, clear=False):
            cmd = mod.build_runner_cmd(
                "reviewer", "gpt-6.3-astra", pf, wt, "high", bd, "20261227-153000-test", "blk-sb",
                out_meta=meta, snap_dir=wt, head_sha=None,
                pre_codex_gw=fake_gw, pre_codex_gw_err=None, runner_kind_override="codex",
            )
        self.addCleanup(mod._cleanup_codex_last_msg, meta.get("codex_last_msg"), meta.get("codex_last_msg_dir"))

        idx_cb = int(meta["codex_bin_argv_idx"])
        self.assertEqual(idx_cb, 3)
        self.assertEqual(cmd[:idx_cb], ["/usr/bin/sandbox-exec", "-f", meta["sb_path"]])
        last_msg_real = os.path.realpath(meta["codex_last_msg"])
        coord_real = os.path.realpath(fx["coord"])
        wt_real = os.path.realpath(wt)
        self.assertFalse(last_msg_real.startswith(coord_real + os.sep), "Seatbelt -o must NOT be under deny-write coord(): %s" % last_msg_real)
        self.assertFalse(last_msg_real.startswith(wt_real + os.sep), "Seatbelt -o must NOT be inside worktree: %s" % last_msg_real)
        self.assertTrue(os.path.isdir(meta["codex_last_msg_dir"]))

        # Verify _alloc_seatbelt_writable_out_dir skips TMPDIR inside repo_root()/state_dir() and fails closed if all candidates denied
        bad_tmp_repo = os.path.join(fx["repo"], "tmp-in-repo")
        os.makedirs(bad_tmp_repo, exist_ok=True)
        good_tmp = os.path.join(root, "good-os-tmp")
        os.makedirs(good_tmp, exist_ok=True)
        cfg_obj = json.loads(_read_text(os.path.join(fx["coord"], "project.json")))
        with mock.patch.object(mod, "coord", return_value=fx["coord"]), \
             mock.patch.object(mod, "repo_root", return_value=fx["repo"]), \
             mock.patch.object(mod, "project_cfg", return_value=cfg_obj), \
             mock.patch.dict(os.environ, {"TMPDIR": bad_tmp_repo}, clear=False), \
             mock.patch.object(mod.tempfile, "gettempdir", return_value=good_tmp):
            # Add good_tmp into Seatbelt allow_write via patched policy helper result while keeping repo_root in deny_write
            allow_w, deny_w, frz_l, pr_d = mod._seatbelt_write_policy("reviewer", wt, "blk-sb", cfg=cfg_obj)
            with mock.patch.object(mod, "_seatbelt_write_policy", return_value=(allow_w + [good_tmp], deny_w, frz_l, pr_d)):
                chosen = mod._alloc_seatbelt_writable_out_dir("reviewer", wt, "blk-sb", cfg=cfg_obj)
                self.addCleanup(mod._cleanup_codex_last_msg, None, chosen)
                self.assertTrue(os.path.realpath(chosen).startswith(os.path.realpath(good_tmp) + os.sep))
                self.assertFalse(os.path.realpath(chosen).startswith(os.path.realpath(fx["repo"]) + os.sep))
            # If ALL candidate roots are denied, must fail closed (SystemExit) rather than allocating an unchecked dir
            with mock.patch.object(mod, "_seatbelt_write_policy", return_value=(allow_w, deny_w + [bad_tmp_repo, good_tmp, "/private/tmp", "/tmp"], frz_l, pr_d)):
                with self.assertRaises(SystemExit):
                    mod._alloc_seatbelt_writable_out_dir("reviewer", wt, "blk-sb", cfg=cfg_obj)
            # Root-path deny ("/" on POSIX or drive root on Windows) must ALSO match all children and fail closed
            fs_root = os.path.splitdrive(os.path.realpath(good_tmp))[0] + os.sep
            self.assertTrue(mod._path_in_subpaths(good_tmp, [fs_root]))
            with mock.patch.object(mod, "_seatbelt_write_policy", return_value=(allow_w + [good_tmp], deny_w + [fs_root, "/"], frz_l, pr_d)):
                with self.assertRaises(SystemExit):
                    mod._alloc_seatbelt_writable_out_dir("reviewer", wt, "blk-sb", cfg=cfg_obj)

        # Rebuild cmd[idx_cb:] with Codex 0.180.0 flags and verify Seatbelt prefix + writable -o path are preserved
        cmd[idx_cb:] = mmm_v2.build_codex_exec_cmd(
            "/usr/local/bin/codex", wt, meta["codex_last_msg"], "gpt-6.3-astra",
            sandbox="read-only", effort="high", is_native_oauth=True, read_only=True, codex_version=(0, 180, 0),
        )
        self.assertEqual(cmd[:idx_cb], ["/usr/bin/sandbox-exec", "-f", meta["sb_path"]])
        self.assertEqual(cmd[idx_cb], "/usr/local/bin/codex")
        self.assertEqual(os.path.realpath(cmd[cmd.index("-o") + 1]), last_msg_real)
        self.assertIn("--no-read-memories", cmd)
        self.assertEqual(cmd[-1], "-")

    def test_exec_and_run_reviewer_pass_v0180_flags_e2e(self):
        root = tempfile.mkdtemp(prefix="mmm-v29-codex180-")
        self.addCleanup(_rmtree, root)
        fx = _init_backend_repo_fixture(root)
        fx["env"].pop("CODEX_HOME", None)
        fx["env"].pop("MMM_CODEX_BIN", None)
        home = os.path.join(root, "home")
        _write(os.path.join(home, ".codex", "config.toml"), 'model = "gpt-6.3-astra"\nmodel_provider = "openai"\n')
        _write(os.path.join(home, ".codex", "auth.json"), json.dumps({
            "auth_mode": "chatgpt",
            "OPENAI_API_KEY": None,
            "tokens": {
                "id_token": "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ0ZXN0In0.sig1234567890",
                "access_token": "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ0ZXN0In0.sig1234567890",
                "refresh_token": "rt_dummy_test_token_1234567890",
                "account_id": "00000000-0000-0000-0000-000000000001",
            },
        }) + "\n")
        _write(
            os.path.join(home, ".pi", "agent", "models.json"),
            json.dumps({"providers": {"grok-pool": {"baseUrl": "http://localhost:60031/v1"}}}) + "\n",
        )
        cap_file = os.path.join(root, "cap-codex.json")
        invoked_marker = os.path.join(root, "stub-invoked.marker")
        stub_body = (
            "import json, os, sys\n"
            "with open(%r, 'a', encoding='utf-8') as mf:\n"
            "    mf.write(' '.join(sys.argv[1:]) + '\\n')\n"
            "if '--version' in sys.argv or '-V' in sys.argv:\n"
            "    print(os.environ.get('MMM_V27_FAKE_CODEX_VER', 'codex-cli 0.180.0'))\n"
            "    sys.exit(0)\n"
            "CAP = %r\n"
            "argv = sys.argv[1:]\n"
            "stdin_txt = sys.stdin.read()\n"
            "with open(CAP, 'w', encoding='utf-8') as fh:\n"
            "    json.dump({'argv': argv, 'stdin': stdin_txt}, fh)\n"
            "msg = 'Read-only review clean.\\nVERDICT: PASS\\n'\n"
            "if '-o' in argv:\n"
            "    with open(argv[argv.index('-o') + 1], 'w', encoding='utf-8') as fh:\n"
            "        fh.write(msg)\n"
            "sys.stdout.write(json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': msg}}) + '\\n')\n"
            "sys.exit(0)\n"
        ) % (invoked_marker, cap_file)
        py_stub = os.path.join(root, "fake-codex-180.py")
        _write(py_stub, stub_body)
        if os.name == "nt":
            codex_bin = os.path.join(root, "fake-codex-180.cmd")
            _write(codex_bin, '@echo off\r\n"%s" -X utf8 -I "%s" %%*\r\nexit /b %%ERRORLEVEL%%\r\n' % (sys.executable, py_stub))
        else:
            # Extensionless executable on POSIX (is_safe_codex_binary_path rejects .sh even under MMM_TEST_MODE=1)
            codex_bin = os.path.join(root, "fake-codex-180")
            _write(codex_bin, '#!/bin/sh\nexec "%s" -X utf8 -I "%s" "$@"\n' % (sys.executable, py_stub))
            os.chmod(codex_bin, 0o755)

        pf = os.path.join(root, "rev-prompt.md")
        _write(pf, "Audit the code and return VERDICT: PASS.\n")
        out_dir = os.path.join(root, "exec-out")
        os.makedirs(out_dir, exist_ok=True)
        base_extra = {"HOME": home, "USERPROFILE": home, "MMM_CODEX_BIN": codex_bin}

        # 0) CLI rejects injected effort flags fail-closed before touching Codex binary
        r_bad_eff = fx["cli"](
            "exec", "--role", "reviewer", "--model", "gpt-6.3-astra",
            "--effort=--trust",
            "--cwd", fx["repo"], "--prompt-file", pf, "--out", os.path.join(out_dir, "bad-eff.md"),
            extra_env={**base_extra, "MMM_V27_FAKE_CODEX_VER": "codex-cli 0.180.0"},
        )
        self.assertNotEqual(r_bad_eff.returncode, 0)
        self.assertFalse(os.path.exists(cap_file), "invalid --effort must fail closed before launching Codex")
        self.assertFalse(os.path.exists(invoked_marker), "invalid --effort must never spawn Codex stub (not even --version)")

        # 1) exec --role reviewer on gpt-6.3-astra with codex 0.180.0
        out1 = os.path.join(out_dir, "rev-astra.md")
        r1 = fx["cli"](
            "exec", "--role", "reviewer", "--model", "gpt-6.3-astra",
            "--cwd", fx["repo"], "--prompt-file", pf, "--out", out1,
            extra_env={**base_extra, "MMM_V27_FAKE_CODEX_VER": "codex-cli 0.180.0"},
        )
        self.assertEqual(r1.returncode, 0, r1.stdout + "\n" + r1.stderr)
        cap1 = json.loads(_read_text(cap_file))
        argv1 = cap1["argv"]
        self.assertEqual(argv1[argv1.index("--sandbox") + 1], "read-only")
        self.assertEqual(argv1[argv1.index("--effort") + 1], "high")
        self.assertEqual(argv1[argv1.index("--web-search") + 1], "disabled")
        self.assertEqual(os.path.realpath(argv1[argv1.index("-C") + 1]), os.path.realpath(fx["repo"]))
        self.assertTrue(argv1[argv1.index("-o") + 1].endswith(".md"))
        self.assertEqual(argv1[-1], "-")
        self.assertIn("Audit the code", cap1["stdin"])
        self.assertIn("--no-read-memories", argv1)
        self.assertIn("--no-subagents", argv1)
        self.assertNotIn("--trust", argv1)
        self.assertNotIn("--approve-for-me", argv1)
        self.assertFalse(any("model_reasoning_effort" in a for a in argv1), argv1)
        # Verify actual exec-events.jsonl audit rows truthfully report codex_ro_sandbox / isolation_verified=False
        ev_rows = [json.loads(ln) for ln in _read_text(os.path.join(out_dir, "exec-events.jsonl")).splitlines() if ln.strip()]
        ex_rows = [r for r in ev_rows if r.get("event") == "exit"]
        sp_rows = [r for r in ev_rows if r.get("event") == "spawn"]
        self.assertTrue(sp_rows and ex_rows)
        self.assertEqual(sp_rows[-1].get("isolation_level"), "codex_ro_sandbox")
        self.assertEqual(ex_rows[-1].get("isolation_level"), "codex_ro_sandbox")
        self.assertIs(ex_rows[-1].get("isolation_verified"), False)

        # 2) exec --role reviewer on gpt-6.2-sol (no min_ver, still read_only=True!) with codex 0.180.0
        os.unlink(cap_file)
        out2 = os.path.join(out_dir, "rev-sol.md")
        r2 = fx["cli"](
            "exec", "--role", "reviewer", "--model", "gpt-6.2-sol",
            "--cwd", fx["repo"], "--prompt-file", pf, "--out", out2,
            extra_env={**base_extra, "MMM_V27_FAKE_CODEX_VER": "codex-cli 0.180.0"},
        )
        self.assertEqual(r2.returncode, 0, r2.stdout + "\n" + r2.stderr)
        argv2 = json.loads(_read_text(cap_file))["argv"]
        self.assertEqual(argv2[argv2.index("--effort") + 1], "high")
        self.assertEqual(argv2[argv2.index("--web-search") + 1], "disabled")
        self.assertIn("--no-read-memories", argv2)
        self.assertIn("--no-subagents", argv2)

        # 3) Legacy Codex 0.179.0 falls back cleanly to -c model_reasoning_effort="high"
        os.unlink(cap_file)
        out3 = os.path.join(out_dir, "rev-179.md")
        r3 = fx["cli"](
            "exec", "--role", "reviewer", "--model", "gpt-6.3-astra",
            "--cwd", fx["repo"], "--prompt-file", pf, "--out", out3,
            extra_env={**base_extra, "MMM_V27_FAKE_CODEX_VER": "codex-cli 0.179.0"},
        )
        self.assertEqual(r3.returncode, 0, r3.stdout + "\n" + r3.stderr)
        argv3 = json.loads(_read_text(cap_file))["argv"]
        self.assertIn('model_reasoning_effort="high"', argv3)
        self.assertNotIn("--effort", argv3)
        self.assertNotIn("--web-search", argv3)
        self.assertNotIn("--no-read-memories", argv3)
        self.assertNotIn("--no-subagents", argv3)

        # 4) Block run --role reviewer on codex 0.180.0 also receives the hardened flags
        self.assertEqual(fx["cli"]("new", "blk-cdx180", "--branch", "feat/blk-cdx180", "--base", "integration").returncode, 0)
        self.assertEqual(fx["cli"]("no-tdd", "blk-cdx180", "--reason", "test codex 0.180.0 flags").returncode, 0)
        wt_p = os.path.join(fx["wt_root"], "feat", "blk-cdx180")
        _write(os.path.join(wt_p, "README.md"), "changed for review\n")
        _write(os.path.join(fx["coord"], "blocks", "blk-cdx180", "allowed.txt"), "README.md\n")
        self.assertEqual(
            fx["cli"]("commit", "blk-cdx180", "--coordinator-direct", "-m", "blk-cdx180: change", "--author", AUTHOR).returncode, 0
        )
        os.unlink(cap_file)
        out4 = os.path.join(fx["coord"], "blocks", "blk-cdx180", "rev-run.md")
        r4 = fx["cli"](
            "run", "blk-cdx180", "--role", "reviewer", "--model", "gpt-6.3-astra",
            "--prompt-file", pf, "--out", out4,
            extra_env={**base_extra, "MMM_V27_FAKE_CODEX_VER": "codex-cli 0.180.0"},
        )
        self.assertEqual(r4.returncode, 0, r4.stdout + "\n" + r4.stderr)
        argv4 = json.loads(_read_text(cap_file))["argv"]
        self.assertEqual(argv4[argv4.index("--sandbox") + 1], "read-only")
        self.assertEqual(argv4[argv4.index("--effort") + 1], "high")
        self.assertEqual(argv4[argv4.index("--web-search") + 1], "disabled")
        self.assertTrue(argv4[argv4.index("-o") + 1].endswith(".md"))
        self.assertEqual(argv4[-1], "-")
        self.assertIn("--no-read-memories", argv4)
        self.assertIn("--no-subagents", argv4)
        self.assertNotIn("--trust", argv4)
        self.assertNotIn("--approve-for-me", argv4)

        # 5) Block run also rejects injected effort fail-closed without ever executing Codex stub (not even --version)
        os.unlink(cap_file)
        if os.path.exists(invoked_marker):
            os.unlink(invoked_marker)
        r_bad_run = fx["cli"](
            "run", "blk-cdx180", "--role", "reviewer", "--model", "gpt-6.3-astra",
            "--effort=--approve-for-me", "--prompt-file", pf, "--out", out4,
            extra_env={**base_extra, "MMM_V27_FAKE_CODEX_VER": "codex-cli 0.180.0"},
        )
        self.assertNotEqual(r_bad_run.returncode, 0)
        self.assertFalse(os.path.exists(cap_file), "invalid run --effort must fail closed before launching Codex")
        self.assertFalse(os.path.exists(invoked_marker), "invalid run --effort must never spawn Codex stub (not even --version)")


if __name__ == "__main__":
    unittest.main()
