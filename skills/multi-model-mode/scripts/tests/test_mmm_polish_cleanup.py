# -*- coding: utf-8 -*-
"""TDD red tests for the /multi-model-mode P0/P1 polish & cleanup pass.

100% offline: every ``pi`` call is a local fake stub, no real API key / network.
These cases are expected to FAIL until the production fixes land:

1. ``cmd_exec`` backs up an existing ``--out`` into ``<out_dir>/bak/<name>.pre-*``
   before overwriting it (and never creates an empty ``bak/`` for a fresh --out).
2. ``cmd_exec`` read-only roots whitelist: only ``sub_cwd`` + a dedicated per-run
   prompt dir (cleaned up afterwards); never the user's ``prompt_parent`` nor the
   ``out_dir``.  ``--cwd`` equal to ``$HOME`` or an ancestor of it is refused
   *before* ``pi`` is spawned.
3. ``mmm_v2.high_risk_reviewers_from_policy(policy)`` is the single source of
   truth for ``HIGH_RISK_REVIEWERS`` in ``mmm-block``; ``mmm_v2.load_policy`` warns
   on stderr (mentioning ``models-policy.json``) when the policy file is corrupt.
4. The dead ``sub2api-codex`` provider name is gone from ``mmm-block``.
"""
import contextlib
import glob
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
import warnings
from unittest import mock


SCRIPTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
MMM_BLOCK_PATH = os.path.join(SCRIPTS_DIR, "mmm-block")
GUARD_TS = os.path.join(SCRIPTS_DIR, "pi_ro_guard.ts")

if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)
import mmm_v2  # noqa: E402


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _show(proc):
    return "rc=%s\nSTDOUT:\n%s\nSTDERR:\n%s" % (proc.returncode, proc.stdout or "", proc.stderr or "")


def _on_rm_error(func, path, _exc):
    try:
        os.chmod(path, stat.S_IWRITE)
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
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)


def _read_bytes(path):
    with open(path, "rb") as fh:
        return fh.read()


def _run(args, cwd, env=None, timeout=60):
    return subprocess.run(
        args, cwd=cwd, env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout,
    )


def _norm(path):
    return os.path.normcase(os.path.realpath(path))


def _cmd_wrapper(py_script):
    return '@echo off\r\nset PYTHONUNBUFFERED=1\r\n"%s" -X utf8 -I "%s" %%*\r\nexit /b %%ERRORLEVEL%%\r\n' % (
        sys.executable, py_script)


_PI_STUB = r'''# -*- coding: utf-8 -*-
import hashlib, json, os, sys

CFG = json.load(open(__CFG_PATH__, encoding="utf-8"))

marker = CFG.get("marker")
if marker:
    with open(marker, "a", encoding="utf-8") as mf:
        mf.write("spawned\n")

def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()

nonce = os.environ.get("MMM_RO_GUARD_NONCE", "")
sha = hashlib.sha256(open(CFG["guard_ts"], "rb").read()).hexdigest()
sys.stderr.write("MMM_RO_GUARD_ACTIVE nonce=%s sha256=%s search=0\n" % (nonce, sha))
sys.stderr.flush()

if CFG.get("dump_roots"):
    text = os.environ.get("MMM_RO_ROOTS_JSON", "")
else:
    text = CFG.get("text", "")

emit({"type": "message", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}})
emit({"type": "agent_end", "stopReason": "stop"})
sys.exit(0)
'''


def _make_pi(root, name, **cfg):
    """Build a fake `pi.cmd` that prints a valid guard canary + one assistant message."""
    cfg_path = os.path.join(root, "pi-cfg-%s.json" % name)
    stub = os.path.join(root, "pi-stub-%s.py" % name)
    cmd = os.path.join(root, "pi-%s.cmd" % name)
    full = {"guard_ts": GUARD_TS}
    full.update(cfg)
    _write(cfg_path, json.dumps(full))
    _write(stub, _PI_STUB.replace("__CFG_PATH__", repr(cfg_path)))
    _write(cmd, _cmd_wrapper(stub))
    return cmd


def _load_mmm_block_module():
    """Import ``mmm-block`` as a module (its ``__main__`` guard keeps it inert)."""
    saved_path = list(sys.path)
    try:
        loader = importlib.machinery.SourceFileLoader("mmm_block_under_test", MMM_BLOCK_PATH)
        spec = importlib.util.spec_from_loader(loader.name, loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        return mod
    finally:
        sys.path[:] = saved_path


class _ExecBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="mmm-polish-")
        self.root = os.path.realpath(self._tmp.name)
        self.plain_dir = os.path.join(self.root, "plain_dir")
        self.prompt_parent = os.path.join(self.root, "prompt_parent")
        self.out_dir = os.path.join(self.root, "out_dir")
        for d in (self.plain_dir, self.prompt_parent, self.out_dir):
            os.makedirs(d)
        self.prompt = os.path.join(self.prompt_parent, "prompt.md")
        _write(self.prompt, "Standalone review.\n")
        self.fake_home = os.path.join(self.root, "fake-home")
        _write(
            os.path.join(self.fake_home, ".pi", "agent", "models.json"),
            json.dumps({
                "providers": {
                    "codex-pool": {"baseUrl": "http://localhost:60031/v1"},
                    "grok-pool": {"baseUrl": "http://localhost:60031/v1"},
                }
            }) + "\n",
        )
        self.env = os.environ.copy()
        for k in list(self.env):
            if k.startswith("MMM_CODEX") or k.startswith("MMM_GPT") or k in (
                "OPENAI_API_KEY", "OPENAI_BASE_URL", "CODEX_HOME", "MMM_PI_GPT_PROVIDER", "MMM_PI_GROK_PROVIDER",
            ):
                self.env.pop(k, None)
        self.env["HOME"] = self.fake_home
        self.env["USERPROFILE"] = self.fake_home
        self.env["PYTHONUNBUFFERED"] = "1"
        self.env.pop("MMM_COORD_OWNER", None)
        self.env.pop("MMM_ORCA_BIN", None)
        self.env["MMM_ORCA_UI"] = "off"

    def tearDown(self):
        try:
            self._tmp.cleanup()
        except OSError:
            _rmtree(self.root)

    def _exec(self, pi_cmd, out, cwd=None, audit=None, timeout=40):
        env = dict(self.env)
        env["MMM_PI_BIN"] = pi_cmd
        argv = [
            sys.executable, "-X", "utf8", "-I", MMM_BLOCK_PATH, "exec",
            "--role", "reviewer", "--model", "gpt-6.2-astra",
            "--cwd", cwd or self.plain_dir, "--prompt-file", self.prompt,
            "--out", out,
        ]
        if audit:
            argv += ["--audit-log", audit]
        return _run(argv, cwd=self.plain_dir, env=env, timeout=timeout)

    def _leftover_prompt_artifacts(self):
        found = []
        for dirpath, dirs, files in os.walk(self.root):
            found.extend(os.path.join(dirpath, d) for d in dirs if d.startswith(".mmm-exec-prompt-"))
            found.extend(os.path.join(dirpath, f) for f in files if f.startswith("exec-prompt-"))
        return found


# ---------------------------------------------------------------------------
# 1. cmd_exec backs up an existing --out before overwriting
# ---------------------------------------------------------------------------
class TestExecBacksUpExistingOut(_ExecBase):
    def test_existing_out_is_backed_up_then_replaced(self):
        out = os.path.join(self.out_dir, "report.md")
        _write(out, "PRIOR_REPORT_V1\n")
        pi = _make_pi(self.root, "v2", text="NEW_REPORT_V2")
        proc = self._exec(pi, out, audit=os.path.join(self.out_dir, "audit.jsonl"))
        self.assertEqual(proc.returncode, 0, _show(proc))

        self.assertEqual(_read_bytes(out).decode("utf-8").strip(), "NEW_REPORT_V2", _show(proc))

        backups = glob.glob(os.path.join(self.out_dir, "bak", "report.md.pre-*"))
        self.assertEqual(len(backups), 1, "expected exactly one backup, got %r\n%s" % (backups, _show(proc)))
        self.assertEqual(_read_bytes(backups[0]), b"PRIOR_REPORT_V1\n")

    def test_fresh_out_creates_no_bak_dir(self):
        out = os.path.join(self.out_dir, "fresh.md")
        self.assertFalse(os.path.exists(out))
        pi = _make_pi(self.root, "fresh", text="NEW_REPORT_V2")
        proc = self._exec(pi, out, audit=os.path.join(self.out_dir, "audit.jsonl"))
        self.assertEqual(proc.returncode, 0, _show(proc))
        self.assertTrue(os.path.isfile(out), _show(proc))
        self.assertFalse(os.path.exists(os.path.join(self.out_dir, "bak")),
                         "fresh --out must not create an empty bak/ dir: %s" % os.listdir(self.out_dir))


# ---------------------------------------------------------------------------
# 2. cmd_exec read-only whitelist + $HOME refusal
# ---------------------------------------------------------------------------
class TestExecReadOnlyWhitelist(_ExecBase):
    def test_ro_roots_are_cwd_plus_dedicated_prompt_subdir_and_cleaned_up(self):
        out = os.path.join(self.out_dir, "rep.md")
        audit = os.path.join(self.out_dir, "audit.jsonl")
        pi = _make_pi(self.root, "roots", dump_roots=True)
        proc = self._exec(pi, out, audit=audit)
        self.assertEqual(proc.returncode, 0, _show(proc))

        raw = _read_bytes(out).decode("utf-8").strip()
        try:
            roots = json.loads(raw)
        except ValueError:
            self.fail("MMM_RO_ROOTS_JSON dump is not JSON: %r\n%s" % (raw, _show(proc)))
        self.assertIsInstance(roots, list)
        normed = [_norm(r) for r in roots]

        self.assertIn(_norm(self.plain_dir), normed, "sub_cwd must stay whitelisted: %r" % roots)
        self.assertNotIn(_norm(self.prompt_parent), normed, "prompt_parent must NOT be whitelisted: %r" % roots)
        self.assertNotIn(_norm(self.out_dir), normed, "out_dir must NOT be whitelisted: %r" % roots)

        extras = [r for r, n in zip(roots, normed) if n != _norm(self.plain_dir)]
        self.assertTrue(extras, "a dedicated per-run prompt subdir root is required: %r" % roots)
        for extra in extras:
            self.assertNotEqual(_norm(extra), _norm(self.prompt_parent))
            self.assertNotEqual(_norm(extra), _norm(self.out_dir))

        # The dedicated prompt subdir (and every prompt copy) is gone after exit.
        for extra in extras:
            self.assertFalse(os.path.exists(extra), "per-run prompt subdir leaked: %s" % extra)
        self.assertEqual(self._leftover_prompt_artifacts(), [], "leftover exec prompt artifacts")

    def _assert_refused_before_spawn(self, cwd, label):
        out = os.path.join(self.out_dir, "refused-%s.md" % label)
        marker = os.path.join(self.root, "spawned-%s.txt" % label)
        pi = _make_pi(self.root, "refuse-" + label, text="SHOULD_NOT_RUN", marker=marker)
        proc = self._exec(pi, out, cwd=cwd, audit=os.path.join(self.out_dir, "audit-%s.jsonl" % label))
        self.assertNotEqual(proc.returncode, 0, "cwd=%s must be refused\n%s" % (cwd, _show(proc)))
        self.assertFalse(os.path.exists(marker), "pi was spawned despite refusal (cwd=%s)\n%s" % (cwd, _show(proc)))
        return proc

    def test_cwd_equal_to_home_is_refused(self):
        home = os.path.expanduser("~")
        proc = self._assert_refused_before_spawn(home, "home")
        err = proc.stderr or ""
        self.assertTrue("$HOME" in err or "家目录" in err,
                        "stderr must mention $HOME / 家目录:\n" + _show(proc))

    def test_cwd_ancestor_of_home_is_refused(self):
        home_real = os.path.realpath(os.path.expanduser("~"))
        parent = os.path.dirname(home_real)
        if not parent or parent == home_real:
            self.skipTest("HOME has no distinct ancestor on this machine")
        self._assert_refused_before_spawn(parent, "ancestor")


# ---------------------------------------------------------------------------
# 3. HIGH_RISK_REVIEWERS single source of truth + load_policy warning
# ---------------------------------------------------------------------------
class TestHighRiskReviewersSingleSource(unittest.TestCase):
    def test_helper_exists_and_unions_all_families_for_real_policy(self):
        self.assertTrue(hasattr(mmm_v2, "high_risk_reviewers_from_policy"),
                        "mmm_v2.high_risk_reviewers_from_policy is missing")
        policy = mmm_v2.load_policy(SCRIPTS_DIR)
        got = mmm_v2.high_risk_reviewers_from_policy(policy)
        self.assertIsInstance(got, (set, frozenset))
        self.assertEqual(set(got), {
            "gpt-6.3-astra", "gpt-6.2-astra", "gpt-6-astra", "claude-opus-5-5",
            "gemini-4-neon", "gemini-4-carbon",
        })

    def test_helper_on_custom_policy(self):
        self.assertTrue(hasattr(mmm_v2, "high_risk_reviewers_from_policy"))
        policy = {"families": {
            "gpt": {"high_risk_reviewers": ["gpt-9-sec"]},
            "claude": {"high_risk_reviewers": ["claude-9-arb"]},
        }}
        self.assertEqual(set(mmm_v2.high_risk_reviewers_from_policy(policy)), {"gpt-9-sec", "claude-9-arb"})

    def test_mmm_block_derives_constant_from_policy_not_a_literal(self):
        with open(MMM_BLOCK_PATH, encoding="utf-8") as fh:
            src = fh.read()
        m = re.search(r"^HIGH_RISK_REVIEWERS\s*=\s*(.+)$", src, re.M)
        self.assertIsNotNone(m, "HIGH_RISK_REVIEWERS assignment not found in mmm-block")
        rhs = m.group(1)
        self.assertIn("high_risk_reviewers_from_policy", rhs,
                      "HIGH_RISK_REVIEWERS must come from high_risk_reviewers_from_policy(): %r" % rhs)
        for literal in ("gpt-6.2-astra", "claude-opus-5-5", "gemini-4-neon"):
            self.assertNotIn(literal, rhs, "HIGH_RISK_REVIEWERS must not hardcode %s" % literal)

        mod = _load_mmm_block_module()
        expected = set(mmm_v2.high_risk_reviewers_from_policy(mmm_v2.load_policy(SCRIPTS_DIR)))
        self.assertEqual(set(mod.HIGH_RISK_REVIEWERS), expected)

    def test_load_policy_warns_on_corrupt_policy_file(self):
        with tempfile.TemporaryDirectory(prefix="mmm-badpolicy-") as td:
            fake_root = os.path.realpath(td)
            fake_scripts = os.path.join(fake_root, "scripts")
            os.makedirs(fake_scripts)
            _write(os.path.join(fake_root, "config", "models-policy.json"), "{corrupt")
            buf = io.StringIO()
            with warnings.catch_warnings():
                # an unclosed-file ResourceWarning also names the path; it is not the deliberate warning
                warnings.simplefilter("ignore", ResourceWarning)
                with contextlib.redirect_stderr(buf):
                    cfg = mmm_v2.load_policy(fake_scripts)
            self.assertEqual(cfg, mmm_v2.DEFAULT_POLICY, "corrupt policy must fall back to DEFAULT_POLICY")
            msg = buf.getvalue()
            self.assertIn("models-policy.json", msg,
                          "load_policy must warn on stderr, not swallow silently: %r" % msg)
            self.assertRegex(msg, r"(?i)warn|corrupt|invalid|fall\s*back|损坏|回退|警告")


# ---------------------------------------------------------------------------
# 4. dead sub2api-codex provider removed
# ---------------------------------------------------------------------------
class TestSub2ApiCodexRemoved(unittest.TestCase):
    def test_no_sub2api_codex_anywhere_in_mmm_block(self):
        with open(MMM_BLOCK_PATH, encoding="utf-8") as fh:
            src = fh.read()
        self.assertFalse("sub2api-codex" in src,
                         "dead provider 'sub2api-codex' still referenced in mmm-block (%d occurrences)" % src.count("sub2api-codex"))

    def test_gpt_provider_defaults_to_codex_pool_even_when_not_windows(self):
        mod = _load_mmm_block_module()
        with tempfile.TemporaryDirectory(prefix="mmm-emptyhome-") as home:
            env_patch = {"HOME": home, "USERPROFILE": home}
            with mock.patch.dict(os.environ, env_patch):
                os.environ.pop("MMM_PI_GPT_PROVIDER", None)
                with mock.patch.object(mod, "_IS_WIN", False):
                    self.assertEqual(mod._resolve_pi_provider("gpt"), "codex-pool")


# ---------------------------------------------------------------------------
# 5. Round-1 blind-audit hardening regressions
# ---------------------------------------------------------------------------
class TestAuditRound1Hardening(_ExecBase):
    def test_existing_dir_out_is_refused_before_spawn(self):
        dir_out = os.path.join(self.out_dir, "existing_subdir")
        os.makedirs(dir_out)
        _write(os.path.join(dir_out, "keep.txt"), "do_not_move\n")
        marker = os.path.join(self.root, "spawned-dirout.txt")
        pi = _make_pi(self.root, "dirout", text="SHOULD_NOT_RUN", marker=marker)
        proc = self._exec(pi, dir_out, audit=os.path.join(self.out_dir, "audit-dir.jsonl"))
        self.assertNotEqual(proc.returncode, 0, _show(proc))
        self.assertFalse(os.path.exists(marker), "pi must not spawn when --out is an existing directory")
        self.assertTrue(os.path.isfile(os.path.join(dir_out, "keep.txt")), "existing directory contents must stay untouched")

    def test_non_dir_bak_path_refuses_overwrite_without_clobbering_out(self):
        out = os.path.join(self.out_dir, "report.md")
        _write(out, "KEEP_ORIGINAL\n")
        # Create a regular file named `bak` where backup directory would go
        _write(os.path.join(self.out_dir, "bak"), "not a directory\n")
        pi = _make_pi(self.root, "badbak", text="NEW_CONTENT")
        proc = self._exec(pi, out, audit=os.path.join(self.out_dir, "audit-badbak.jsonl"))
        self.assertNotEqual(proc.returncode, 0, _show(proc))
        self.assertEqual(_read_bytes(out), b"KEEP_ORIGINAL\n")

    def test_non_windows_agy_readonly_exec_is_refused(self):
        mod = _load_mmm_block_module()
        out = os.path.join(self.out_dir, "agy-ro.md")
        with mock.patch.object(mod, "_IS_WIN", False):
            with self.assertRaises(SystemExit) as cm:
                mod.cmd_exec([
                    "--role", "reviewer", "--model", "gemini-4-neon",
                    "--cwd", self.plain_dir, "--prompt-file", self.prompt,
                    "--out", out, "--no-orca-ui",
                ])
        self.assertNotEqual(cm.exception.code, 0)

    def test_file_line_re_accepts_extensionless_script_path_and_rejects_noise(self):
        v_ok = mmm_v2.parse_review_verdict_detail(
            "VERDICT: FAIL\nBlocking defect at scripts/mmm-block:6603 allows overwriting an existing directory.\n"
        )
        self.assertEqual(v_ok["verdict"], "FAIL", v_ok)
        v_url = mmm_v2.parse_review_verdict_detail(
            "VERDICT: FAIL\nServer responded slowly on http://localhost:60031 during timeout checks.\n"
        )
        self.assertEqual(v_url["verdict"], "INVALID", v_url)
        self.assertEqual(v_url["invalid_reason"], "fail_missing_file_line")
        v_url_path = mmm_v2.parse_review_verdict_detail(
            "VERDICT: FAIL\nEndpoint https://api.example/v1/status:500 returned unexpected payload during health check.\n"
        )
        self.assertEqual(v_url_path["verdict"], "INVALID", v_url_path)
        self.assertEqual(v_url_path["invalid_reason"], "fail_missing_file_line")
        v_url_paren = mmm_v2.parse_review_verdict_detail(
            "VERDICT: FAIL\nRemote service at https://api.example/lookup(handler.py:42) returned unexpected error payload.\n"
        )
        self.assertEqual(v_url_paren["verdict"], "INVALID", v_url_paren)
        self.assertEqual(v_url_paren["invalid_reason"], "fail_missing_file_line")
        v_bare = mmm_v2.parse_review_verdict_detail(
            "VERDICT: FAIL\nObserved status:500 with unexpected retries in the handler loop.\n"
        )
        self.assertEqual(v_bare["verdict"], "INVALID", v_bare)
        self.assertEqual(v_bare["invalid_reason"], "fail_missing_file_line")

    def test_node_bin_empty_never_prepends_empty_path_segment(self):
        mod = _load_mmm_block_module()
        ctrl = os.path.join(self.root, "ctrl")
        os.makedirs(ctrl)
        captured = {}

        def fake_sandbox(argv, work_dir, **kw):
            captured["argv"] = argv
            if len(argv) >= 2 and os.path.isfile(argv[1]):
                captured["script"] = _read_bytes(argv[1]).decode("utf-8")
            return subprocess.CompletedProcess(argv, 0, "ok", "")

        with mock.patch.object(mod, "_IS_WIN", False):
            with mock.patch.object(mod, "run_gate_sandbox_script", side_effect=fake_sandbox):
                rc, _ = mod._run_isolated_step(ctrl, self.plain_dir, "step.sh", self.plain_dir, "", "echo hi", 30, False)
        self.assertEqual(rc, 0)
        self.assertNotIn("PATH='':", captured.get("script", ""))
        self.assertNotIn("PATH=:$PATH", captured.get("script", ""))

    def test_home_or_ancestor_checks_samefile_identity(self):
        mod = _load_mmm_block_module()
        home = os.path.realpath(os.path.expanduser("~"))
        self.assertTrue(mod._is_home_or_ancestor(home))
        parent = os.path.dirname(home)
        if parent and parent != home:
            self.assertTrue(mod._is_home_or_ancestor(parent))
        self.assertFalse(mod._is_home_or_ancestor(self.plain_dir))

    def test_reserved_publish_lock_name_as_out_is_refused(self):
        reserved = os.path.join(self.out_dir, ".mmm-exec-publish.lock")
        marker = os.path.join(self.root, "spawned-lockout.txt")
        pi = _make_pi(self.root, "lockout", text="SHOULD_NOT_RUN", marker=marker)
        proc = self._exec(pi, reserved, audit=os.path.join(self.out_dir, "audit-lockout.jsonl"))
        self.assertNotEqual(proc.returncode, 0, _show(proc))
        self.assertFalse(os.path.exists(marker), "pi must not spawn when --out uses reserved lock name")

    def test_win_pin_plain_dir_blocks_substitution_while_held(self):
        if os.name != "nt":
            self.skipTest("Windows-only kernel handle pinning test")
        mod = _load_mmm_block_module()
        bak = os.path.join(self.out_dir, "pinned_bak")
        os.makedirs(bak)
        h = mod._win_pin_plain_dir(bak)
        try:
            with self.assertRaises(PermissionError):
                os.rename(bak, os.path.join(self.out_dir, "swapped_bak"))
        finally:
            mod._KERNEL32.CloseHandle(h)


if __name__ == "__main__":
    unittest.main()
