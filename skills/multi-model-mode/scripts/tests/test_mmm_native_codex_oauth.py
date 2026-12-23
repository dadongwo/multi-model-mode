# -*- coding: utf-8 -*-
"""Offline regression suite for native Codex OAuth writer mode, Orca Codex account quota view,
and Pi Grok-only fail-closed diagnostics.

100% offline: uses isolated temp dirs, fake codex/orca .cmd shims, and synthetic test tokens.
Never touches host $HOME or real Orca runtime.
"""
import builtins
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import mmm_quota  # noqa: E402
import mmm_v2  # noqa: E402

MMM_BLOCK_PATH = os.path.join(SCRIPTS_DIR, "mmm-block")
AUTHOR = "Tester <tester@example.test>"
FAKE_JWT = "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiJ0ZXN0LXVzZXItMTIzNDUifQ.c2lnbmF0dXJlLWR1bW15LTEyMzQ1"
FAKE_REFRESH = "rt_dummy_refresh_token_000111222"


def _write(path, text):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def _read(path):
    with open(path, encoding="utf-8", errors="replace") as fh:
        return fh.read()


def _on_rm_error(func, path, _exc):
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        pass


def _rmtree(path):
    if path and os.path.exists(path):
        shutil.rmtree(path, onerror=_on_rm_error)


def _run(args, cwd, env=None, timeout=180):
    return subprocess.run(
        args, cwd=cwd, env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout,
    )


def _git(repo, *args):
    p = _run(["git", *args], cwd=repo, timeout=60)
    if p.returncode != 0:
        raise AssertionError("git %s failed: %s\n%s" % (args, p.stdout, p.stderr))
    return (p.stdout or "").strip()


def _make_cmd_shim(root, name, py_body):
    py_path = os.path.join(root, name + ".py")
    _write(py_path, py_body)
    if os.name == "nt":
        cmd_path = os.path.join(root, name + ".cmd")
        _write(
            cmd_path,
            '@echo off\r\nset PYTHONUNBUFFERED=1\r\n"%s" -X utf8 -I "%s" %%*\r\nexit /b %%ERRORLEVEL%%\r\n'
            % (sys.executable, py_path),
        )
        return cmd_path
    sh_path = os.path.join(root, name + ".sh")
    _write(sh_path, '#!/bin/sh\nexec "%s" -X utf8 -I "%s" "$@"\n' % (sys.executable, py_path))
    os.chmod(sh_path, 0o755)
    return sh_path


def _oauth_auth_json():
    return json.dumps({
        "auth_mode": "chatgpt",
        "OPENAI_API_KEY": None,
        "tokens": {
            "id_token": FAKE_JWT,
            "access_token": FAKE_JWT,
            "refresh_token": FAKE_REFRESH,
            "account_id": "00000000-0000-0000-0000-000000000001",
        },
        "last_refresh": "2026-12-22T12:00:00Z",
    }, indent=2) + "\n"


def _isolated_env(home_dir, ui_dir, extra=None):
    env = {
        k: v for k, v in os.environ.items()
        if not k.startswith("MMM_") and k not in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "CODEX_HOME", "ORCA_CLI_COMMAND")
    }
    env["HOME"] = home_dir
    env["USERPROFILE"] = home_dir
    env["MMM_TEST_MODE"] = "1"
    env["MMM_ORCA_UI"] = "off"
    env["MMM_ORCA_UI_DIR"] = ui_dir
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["PYTHONUNBUFFERED"] = "1"
    if extra:
        env.update(extra)
    return env


class TestNativeCodexOAuthCore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mmm-oauth-core-", ignore_cleanup_errors=True)
        self.root = self.tmp.name

    def tearDown(self):
        _rmtree(self.root)
        self.tmp.cleanup()

    def test_inspect_toml_once_all_states_and_single_read(self):
        # 1) Missing config.toml -> native OAuth eligible
        h_miss = os.path.join(self.root, "h-miss")
        os.makedirs(h_miss)
        snap, elig = mmm_v2._inspect_codex_config_toml_once(env={"HOME": h_miss, "USERPROFILE": h_miss})
        self.assertIsNone(snap)
        self.assertTrue(elig)

        # 2) Valid config.toml with model_provider = "openai" -> native OAuth eligible
        h_oa = os.path.join(self.root, "h-openai")
        cfg_oa = os.path.join(h_oa, ".codex", "config.toml")
        _write(cfg_oa, 'model = "gpt-6.3-astra"\nmodel_provider = "openai"\n')
        snap2, elig2 = mmm_v2._inspect_codex_config_toml_once(env={"HOME": h_oa, "USERPROFILE": h_oa})
        self.assertIsNone(snap2)
        self.assertTrue(elig2)

        # 3) Custom provider with base_url -> gateway snapshot, NOT native OAuth eligible
        h_gw = os.path.join(self.root, "h-gw")
        _write(
            os.path.join(h_gw, ".codex", "config.toml"),
            'model_provider = "codex_local_access"\n[model_providers.codex_local_access]\nbase_url = "http://localhost:57921/v1"\n',
        )
        snap3, elig3 = mmm_v2._inspect_codex_config_toml_once(env={"HOME": h_gw, "USERPROFILE": h_gw})
        self.assertIsNotNone(snap3)
        self.assertEqual(snap3["provider"], "codex_local_access")
        self.assertFalse(elig3)

        # 4) Custom provider without section -> fail-closed (None, False)
        h_bad_prov = os.path.join(self.root, "h-badprov")
        _write(os.path.join(h_bad_prov, ".codex", "config.toml"), 'model_provider = "my_custom_proxy"\n')
        snap4, elig4 = mmm_v2._inspect_codex_config_toml_once(env={"HOME": h_bad_prov, "USERPROFILE": h_bad_prov})
        self.assertIsNone(snap4)
        self.assertFalse(elig4)

        # 5) Corrupt TOML -> fail-closed (None, False), read AT MOST ONCE
        h_corrupt = os.path.join(self.root, "h-corrupt")
        cfg_corrupt = os.path.join(h_corrupt, ".codex", "config.toml")
        _write(cfg_corrupt, "[[[broken toml\n")
        _write(os.path.join(h_corrupt, ".codex", "auth.json"), _oauth_auth_json())
        reads = {"n": 0}
        real_open = builtins.open

        def _counting_open(path, *a, **kw):
            try:
                if os.path.normcase(os.path.abspath(str(path))) == os.path.normcase(os.path.abspath(cfg_corrupt)):
                    reads["n"] += 1
            except Exception:
                pass
            return real_open(path, *a, **kw)

        with mock.patch("builtins.open", side_effect=_counting_open):
            ok, key, src, _gw, _err = mmm_v2.resolve_codex_dispatch_credentials(
                mmm_v2.DEFAULT_POLICY, env={"HOME": h_corrupt, "USERPROFILE": h_corrupt},
            )
        self.assertEqual(reads["n"], 1)
        self.assertTrue(ok)
        self.assertIsNone(key)
        self.assertIsNone(src)

        # 6) Python 3.10 minimal parser parity
        self.assertEqual(mmm_v2._parse_toml_minimal_codex_state('model = "gpt-6.3-astra"\n'), ("native_oauth", None))
        self.assertEqual(mmm_v2._parse_toml_minimal_codex_state('model_provider = "openai"\n'), ("native_oauth", None))
        self.assertEqual(mmm_v2._parse_toml_minimal_codex_state('model_provider = "missing_gw"\n'), ("error", None))
        st_gw, info_gw = mmm_v2._parse_toml_minimal_codex_state(
            'model_provider = "proxy"\n[model_providers.proxy]\nbase_url = "http://localhost:57921/v1"\n'
        )
        self.assertEqual(st_gw, "provider")
        self.assertEqual(info_gw["base_url"], "http://localhost:57921/v1")

    def test_dispatch_credentials_native_oauth_vs_gateway_precedence(self):
        h = os.path.join(self.root, "h-oauth")
        _write(os.path.join(h, ".codex", "config.toml"), 'model_provider = "openai"\n')
        auth_p = os.path.join(h, ".codex", "auth.json")
        _write(auth_p, _oauth_auth_json())

        # Native OAuth succeeds when no gateway override is set
        ok, key, src, gw, err = mmm_v2.resolve_codex_dispatch_credentials(
            mmm_v2.DEFAULT_POLICY, env={"HOME": h, "USERPROFILE": h},
        )
        self.assertTrue(ok, err)
        self.assertIsNone(key)
        self.assertEqual(src, "codex_native_oauth")
        self.assertEqual(gw.get("auth_mode"), "native_oauth")
        self.assertEqual(gw.get("provider_id"), "openai")
        self.assertEqual(gw.get("oauth_auth_path"), auth_p)
        self.assertNotIn(FAKE_JWT, json.dumps(gw, default=str))
        self.assertNotIn(FAKE_REFRESH, json.dumps(gw, default=str))

        # Explicit MMM_CODEX_BASE_URL disables native OAuth fallback
        ok2, key2, src2, gw2, _ = mmm_v2.resolve_codex_dispatch_credentials(
            mmm_v2.DEFAULT_POLICY,
            env={"HOME": h, "USERPROFILE": h, "MMM_CODEX_BASE_URL": "http://localhost:57921/v1"},
        )
        self.assertTrue(ok2)
        self.assertIsNone(key2)
        self.assertIsNone(src2)
        self.assertNotEqual((gw2 or {}).get("auth_mode"), "native_oauth")

        # override_base_url (used by Pi binding) NEVER returns native_oauth
        ok3, key3, src3, gw3, _ = mmm_v2.resolve_codex_dispatch_credentials(
            mmm_v2.DEFAULT_POLICY,
            env={"HOME": h, "USERPROFILE": h},
            override_base_url="http://localhost:57921/v1",
        )
        self.assertTrue(ok3)
        self.assertIsNone(key3)
        self.assertIsNone(src3)
        self.assertNotEqual((gw3 or {}).get("auth_mode"), "native_oauth")

        # Explicit MMM_CODEX_API_KEY takes precedence over native OAuth
        ok4, key4, src4, gw4, _ = mmm_v2.resolve_codex_dispatch_credentials(
            mmm_v2.DEFAULT_POLICY,
            env={"HOME": h, "USERPROFILE": h, "MMM_CODEX_API_KEY": "agt_codex_dummy_override_1234567890"},
        )
        self.assertTrue(ok4)
        self.assertEqual(key4, "agt_codex_dummy_override_1234567890")
        self.assertEqual(src4, "env:MMM_CODEX_API_KEY")
        self.assertNotEqual((gw4 or {}).get("auth_mode"), "native_oauth")

    def test_write_isolated_codex_home_native_oauth_and_symlink_rejection(self):
        h = os.path.join(self.root, "h-write")
        auth_p = os.path.join(h, ".codex", "auth.json")
        _write(auth_p, _oauth_auth_json())
        iso = os.path.join(self.root, "iso-home")
        cfg_p = mmm_v2.write_isolated_codex_home(
            iso, {"auth_mode": "native_oauth", "oauth_auth_path": auth_p},
        )
        cfg_txt = _read(cfg_p)
        self.assertIn('model_provider = "openai"', cfg_txt)
        self.assertIn('approval_policy = "never"', cfg_txt)
        self.assertNotIn(FAKE_JWT, cfg_txt)
        self.assertTrue(os.path.isfile(os.path.join(iso, "auth.json")))
        self.assertEqual(_read(os.path.join(iso, "auth.json")), _oauth_auth_json())

        # Symlink auth.json must be refused
        iso_bad = os.path.join(self.root, "iso-bad")
        with mock.patch.object(os.path, "islink", side_effect=lambda p: os.path.normcase(os.path.abspath(p)) == os.path.normcase(os.path.abspath(auth_p))):
            with self.assertRaises(ValueError):
                mmm_v2.write_isolated_codex_home(iso_bad, {"auth_mode": "native_oauth", "oauth_auth_path": auth_p})

    def test_redact_secrets_masks_jwt_and_oauth_tokens(self):
        sample = "auth failed jwt=%s refresh_token=%s id_token=%s" % (FAKE_JWT, FAKE_REFRESH, FAKE_JWT)
        red = mmm_v2.redact_secrets(sample)
        self.assertNotIn(FAKE_JWT, red)
        self.assertNotIn(FAKE_REFRESH, red)
        self.assertIn("[REDACTED]", red)

    def test_detect_codex_bin_falls_back_to_trusted_npm_vendor_when_primary_missing_and_no_min_ver(self):
        import importlib.machinery
        import importlib.util
        loader = importlib.machinery.SourceFileLoader("mmm_block_oauth_detect", MMM_BLOCK_PATH)
        spec = importlib.util.spec_from_loader(loader.name, loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        fake_vendor = os.path.join(self.root, "npm-global", "node_modules", "@openai", "codex", "vendor", "codex.exe")
        _write(fake_vendor, "MZfake")
        with mock.patch.object(mod.shutil, "which", return_value=None), \
             mock.patch.object(mod.v2_mod, "is_safe_codex_binary_path", side_effect=lambda p, env=None: os.path.normcase(str(p)) == os.path.normcase(fake_vendor)), \
             mock.patch.object(mod, "_trusted_npm_codex_vendor_candidates", return_value=[fake_vendor]):
            chosen = mod._detect_codex_bin(model="gpt-6.2-sol", env={"PATH": self.root, "LOCALAPPDATA": self.root})
        self.assertEqual(chosen, fake_vendor)


_CODEX_OAUTH_STUB = r'''# -*- coding: utf-8 -*-
import json, os, sys
CAP = r"__CAP__"
home = os.environ.get("CODEX_HOME")
argv = sys.argv[1:]
sbx = argv[argv.index("--sandbox") + 1] if "--sandbox" in argv else None
is_ro = (sbx == "read-only")
rec = {
    "argv": argv,
    "cwd": os.path.realpath(os.getcwd()),
    "sandbox": sbx,
    "codex_home": home,
    "has_config": bool(home and os.path.isfile(os.path.join(home, "config.toml"))),
    "config_toml": open(os.path.join(home, "config.toml"), encoding="utf-8").read() if (home and os.path.isfile(os.path.join(home, "config.toml"))) else None,
    "has_auth_json": bool(home and os.path.isfile(os.path.join(home, "auth.json"))),
    "mmm_codex_api_key_in_env": ("MMM_CODEX_API_KEY" in os.environ),
}
os.makedirs(os.path.dirname(CAP), exist_ok=True)
with open(CAP, "w", encoding="utf-8") as fh:
    json.dump(rec, fh)
msg = (
    "Native Codex read-only review complete. No blocking defects found in snapshot.\nVERDICT: PASS\n"
    if is_ro else "NATIVE_OAUTH_WRITER_DONE\n"
)
if "-o" in sys.argv:
    out_p = sys.argv[sys.argv.index("-o") + 1]
    with open(out_p, "w", encoding="utf-8") as fh:
        fh.write(msg)
if not is_ro:
    os.makedirs("src", exist_ok=True)
    with open(os.path.join("src", "oauth_made.py"), "w", encoding="utf-8") as fh:
        fh.write("OK = True\n")
sys.stdout.write(json.dumps({"type": "thread.started", "thread_id": "t-oauth"}) + "\n")
sys.stdout.write(json.dumps({"type": "item.completed", "item": {"id": "m1", "type": "agent_message", "text": msg.strip()}}) + "\n")
sys.stdout.write(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 2, "output_tokens": 2}}) + "\n")
sys.exit(0)
'''


class TestNativeCodexOAuthE2E(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mmm-oauth-e2e-", ignore_cleanup_errors=True)
        self.root = self.tmp.name
        self.home = os.path.join(self.root, "home")
        self.ui = os.path.join(self.root, "ui")
        os.makedirs(self.home)
        os.makedirs(self.ui)
        _write(os.path.join(self.home, ".codex", "config.toml"), 'model = "gpt-6.3-astra"\nmodel_provider = "openai"\n')
        _write(os.path.join(self.home, ".codex", "auth.json"), _oauth_auth_json())
        # Pi models.json with grok-pool ONLY (no codex-pool)
        _write(
            os.path.join(self.home, ".pi", "agent", "models.json"),
            json.dumps({"providers": {"grok-pool": {"baseUrl": "http://localhost:60031/v1"}}}) + "\n",
        )
        self.cap_path = os.path.join(self.root, "cap", "codex.json")
        self.codex_bin = _make_cmd_shim(
            self.root, "fake-codex-oauth",
            _CODEX_OAUTH_STUB.replace("__CAP__", self.cap_path.replace("\\", "\\\\")),
        )

    def tearDown(self):
        _rmtree(self.root)
        self.tmp.cleanup()

    def test_native_oauth_zero_copy_writer_and_codex_ro_sandbox_reviewer_e2e(self):
        orig_codex_home = os.path.normcase(os.path.realpath(os.path.join(self.home, ".codex")))

        # 1) mmm-block exec --role writer --model gpt-6.2-sol reuses real CODEX_HOME (zero auth.json copy!)
        ws = os.path.join(self.root, "exec-ws")
        os.makedirs(ws)
        pf = os.path.join(self.root, "prompt.md")
        _write(pf, "Create src/oauth_made.py\n")
        out_p = os.path.join(self.root, "exec-out", "out.md")
        env = _isolated_env(self.home, self.ui, extra={"MMM_CODEX_BIN": self.codex_bin})
        p_ex = _run(
            [sys.executable, "-X", "utf8", "-I", MMM_BLOCK_PATH, "exec",
             "--role", "writer", "--model", "gpt-6.2-sol",
             "--cwd", ws, "--prompt-file", pf, "--out", out_p],
            cwd=ws, env=env,
        )
        self.assertEqual(p_ex.returncode, 0, p_ex.stdout + "\n" + p_ex.stderr)
        cap = json.loads(_read(self.cap_path))
        self.assertEqual(os.path.normcase(os.path.realpath(cap["codex_home"])), orig_codex_home)
        self.assertTrue(os.path.isdir(orig_codex_home), "original ~/.codex MUST NEVER be deleted!")
        self.assertTrue(os.path.isfile(os.path.join(orig_codex_home, "auth.json")))
        self.assertIn('approval_policy="never"', cap["argv"])
        self.assertIn('windows.sandbox="unelevated"', cap["argv"])
        self.assertEqual(cap["sandbox"], "workspace-write")
        self.assertFalse(cap["mmm_codex_api_key_in_env"])
        self.assertIn("NATIVE_OAUTH_WRITER_DONE", _read(out_p))
        self.assertNotIn(FAKE_JWT, _read(os.path.join(self.root, "exec-out", "exec-events.jsonl")))

        # 2) Standalone exec --role reviewer --model gpt-6.3-astra routes to native codex --sandbox read-only when pi is grok-only!
        os.unlink(self.cap_path)
        ex_rev_out = os.path.join(self.root, "exec-out", "rev.md")
        p_ex_rev = _run(
            [sys.executable, "-X", "utf8", "-I", MMM_BLOCK_PATH, "exec",
             "--role", "reviewer", "--model", "gpt-6.3-astra",
             "--cwd", ws, "--prompt-file", pf, "--out", ex_rev_out],
            cwd=ws, env=env,
        )
        self.assertEqual(p_ex_rev.returncode, 0, p_ex_rev.stdout + "\n" + p_ex_rev.stderr)
        cap_er = json.loads(_read(self.cap_path))
        self.assertEqual(cap_er["sandbox"], "read-only")
        self.assertEqual(os.path.normcase(os.path.realpath(cap_er["codex_home"])), orig_codex_home)
        self.assertIn("VERDICT: PASS", _read(ex_rev_out))

        # 3) Block run writer + reviewer + review-pass (codex_ro_sandbox on scrubbed snapshot)
        repo = os.path.join(self.root, "repo")
        coord = os.path.join(self.root, "coord")
        wt_root = os.path.join(self.root, "wt")
        hooks = os.path.join(self.root, "hooks")
        for d in (repo, coord, wt_root, hooks):
            os.makedirs(d, exist_ok=True)
        _git(repo, "init", "-b", "main")
        _git(repo, "config", "user.name", "mmm-test")
        _git(repo, "config", "user.email", "mmm-test@example.test")
        _git(repo, "config", "core.hooksPath", hooks)
        _write(os.path.join(repo, "README.md"), "init\n")
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "init")
        init_sha = _git(repo, "rev-parse", "HEAD")
        _git(repo, "branch", "integration")
        _git(repo, "config", "mmm.coordDir", coord.replace("\\", "/"))
        _write(os.path.join(coord, "project.json"), json.dumps({
            "gate_commands": [[sys.executable, "-c", "import sys; sys.exit(0)"]],
            "test_globs": ["tests/**/*.py"],
            "clone_dirs": [],
            "wt_root": wt_root,
        }) + "\n")
        _write(os.path.join(coord, "baseline.json"), json.dumps({
            "sha": init_sha, "collected": 0, "xfail_max": 0, "skipped_max": 0,
            "vitest_files_min": 0, "vitest_tests_min": 0,
        }) + "\n")

        run_env = _isolated_env(self.home, self.ui, extra={
            "MMM_CODEX_BIN": self.codex_bin,
            "MMM_COORD": coord,
            "MMM_COORD_OWNER": "coord-oauth",
        })
        def cli(*a, env_override=None):
            return _run([sys.executable, "-X", "utf8", "-I", MMM_BLOCK_PATH, *a], cwd=repo, env=(env_override or run_env))

        self.assertEqual(cli("lock", "coord-oauth").returncode, 0)
        self.assertEqual(cli("new", "blk-oauth", "--branch", "feat/blk-oauth", "--base", "integration").returncode, 0)
        self.assertEqual(cli("no-tdd", "blk-oauth", "--reason", "oauth e2e").returncode, 0)
        _write(os.path.join(coord, "blocks", "blk-oauth", "allowed.txt"), "src/*\nREADME.md\n")
        os.unlink(self.cap_path)

        p_wr = cli("run", "blk-oauth", "--role", "writer", "--model", "gpt-6.2-sol",
                   "--prompt-file", pf, "--out", os.path.join(coord, "blocks", "blk-oauth", "wr.md"))
        self.assertEqual(p_wr.returncode, 0, p_wr.stdout + "\n" + p_wr.stderr)
        cap2 = json.loads(_read(self.cap_path))
        self.assertEqual(os.path.normcase(os.path.realpath(cap2["codex_home"])), orig_codex_home)
        self.assertTrue(os.path.isdir(orig_codex_home))
        self.assertFalse(cap2["mmm_codex_api_key_in_env"])

        # Cross-family block reviewed by gpt-6.3-astra via native codex --sandbox read-only + review-pass!
        self.assertEqual(cli("new", "blk-rev-ro", "--branch", "feat/blk-rev-ro", "--base", "integration").returncode, 0)
        self.assertEqual(cli("no-tdd", "blk-rev-ro", "--reason", "codex ro review e2e").returncode, 0)
        _write(os.path.join(coord, "blocks", "blk-rev-ro", "allowed.txt"), "README.md\n")
        wt_ro = os.path.join(wt_root, "feat", "blk-rev-ro")
        _write(os.path.join(wt_ro, "README.md"), "updated by gemini\n")
        self.assertEqual(cli("commit", "blk-rev-ro", "--writer-model", "gemini-4-neon", "-m", "impl", "--author", AUTHOR).returncode, 0)
        sha_ro = _git(wt_ro, "rev-parse", "HEAD")
        self.assertEqual(cli("gate", "blk-rev-ro", sha_ro).returncode, 0)

        # Dry-run shows codex --sandbox read-only
        p_dry = cli("run", "blk-rev-ro", "--role", "reviewer", "--model", "gpt-6.3-astra", "--prompt-file", pf, "--dry-run")
        self.assertEqual(p_dry.returncode, 0, p_dry.stdout + "\n" + p_dry.stderr)
        dry_argv = json.loads([ln for ln in p_dry.stdout.splitlines() if ln.strip().startswith("[")][-1])
        self.assertIn("--sandbox", dry_argv)
        self.assertEqual(dry_argv[dry_argv.index("--sandbox") + 1], "read-only")

        os.unlink(self.cap_path)
        rev_out = os.path.join(coord, "blocks", "blk-rev-ro", "rev-astra.md")
        p_rev = cli("run", "blk-rev-ro", "--role", "reviewer", "--model", "gpt-6.3-astra",
                    "--prompt-file", pf, "--out", rev_out)
        self.assertEqual(p_rev.returncode, 0, p_rev.stdout + "\n" + p_rev.stderr)
        cap_r = json.loads(_read(self.cap_path))
        self.assertEqual(cap_r["sandbox"], "read-only")
        self.assertNotEqual(os.path.normcase(cap_r["cwd"]), os.path.normcase(os.path.realpath(wt_ro)), "must run inside scrubbed snapshot dir, not live worktree")

        # Audit event records honest isolation_level='codex_ro_sandbox' and review-pass accepts it!
        ev_rows = [json.loads(ln) for ln in _read(os.path.join(coord, "events.jsonl")).splitlines() if ln.strip()]
        rev_exits = [r for r in ev_rows if r.get("event") == "exit" and r.get("block") == "blk-rev-ro" and r.get("role") == "reviewer"]
        self.assertTrue(rev_exits)
        self.assertEqual(rev_exits[-1].get("isolation_level"), "codex_ro_sandbox")
        p_rp = cli("review-pass", "blk-rev-ro", sha_ro, "--model", "gpt-6.3-astra", "--file", rev_out)
        self.assertEqual(p_rp.returncode, 0, p_rp.stdout + "\n" + p_rp.stderr)

        # validate_arbitrator_pair accepts codex_ro_sandbox for GPT arbitrator, still rejects agy!
        sp_ok = {"block": "b1", "role": "arbitrator", "model": "gpt-6.3-astra", "input_sha": "abc", "frozen_digest": None, "isolation_level": "codex_ro_sandbox"}
        ex_ok = {"run_id": "r1", "block": "b1", "role": "arbitrator", "model": "gpt-6.3-astra", "head_sha": "abc", "frozen_digest": None,
                 "rc": 0, "cli_rc": 0, "final_status": "ok", "reason": "normal", "isolation_level": "codex_ro_sandbox", "isolation_verified": False}
        ok_a, _ = mmm_v2.validate_arbitrator_pair(ex_ok, 2, "b1", {"r1": 1}, {"r1": 1}, {"r1": sp_ok}, {"r1": 1})
        self.assertTrue(ok_a)
        sp_agy = dict(sp_ok, model="claude-opus-5-5", isolation_level="audited_non_sandboxed")
        ex_agy = dict(ex_ok, model="claude-opus-5-5", isolation_level="audited_non_sandboxed")
        ok_agy, _ = mmm_v2.validate_arbitrator_pair(ex_agy, 2, "b1", {"r1": 1}, {"r1": 1}, {"r1": sp_agy}, {"r1": 1})
        self.assertFalse(ok_agy)

        # 4) Fail-closed when NEITHER Pi GPT provider NOR native Codex OAuth exists -> rc=7!
        home_empty = os.path.join(self.root, "home-no-auth")
        _write(
            os.path.join(home_empty, ".pi", "agent", "models.json"),
            json.dumps({"providers": {"grok-pool": {"baseUrl": "http://localhost:60031/v1"}}}) + "\n",
        )
        no_auth_env = _isolated_env(home_empty, self.ui, extra={
            "MMM_CODEX_BIN": self.codex_bin,
            "MMM_COORD": coord,
            "MMM_COORD_OWNER": "coord-oauth",
        })
        p_fail = cli("run", "blk-rev-ro", "--role", "reviewer", "--model", "gpt-6.3-astra",
                     "--prompt-file", pf, "--out", os.path.join(coord, "blocks", "blk-rev-ro", "rev-fail.md"),
                     env_override=no_auth_env)
        self.assertEqual(p_fail.returncode, 7, p_fail.stdout + "\n" + p_fail.stderr)
        self.assertIn("grok-4.7", p_fail.stderr)


_FAKE_ORCA_ACCOUNTS_PY = r'''# -*- coding: utf-8 -*-
import json, sys
if sys.argv[1:5] == ["account", "list", "--agent", "codex"]:
    sys.stdout.write(json.dumps({
        "ok": True,
        "result": {
            "activeAccountId": "acc-team-1",
            "accounts": [
                {"id": "acc-team-1", "email": "alpha.team@example.test", "workspaceLabel": "Team"},
                {"id": "acc-plus-1", "email": "beta.plus@example.test", "workspaceLabel": "Personal (Plus)"},
                {"id": "acc-free-1", "email": "gamma.free@example.test", "workspaceLabel": "Personal (Free)"},
            ],
        },
    }) + "\n")
    sys.exit(0)
sys.exit(1)
'''


class TestOrcaNativeCodexQuota(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mmm-oauth-quota-", ignore_cleanup_errors=True)
        self.root = self.tmp.name
        self.home = os.path.join(self.root, "home")
        os.makedirs(self.home)
        _write(os.path.join(self.home, ".codex", "config.toml"), 'model_provider = "openai"\n')
        _write(os.path.join(self.home, ".codex", "auth.json"), _oauth_auth_json())
        self.orca_bin = _make_cmd_shim(self.root, "fake-orca-acc", _FAKE_ORCA_ACCOUNTS_PY)

    def tearDown(self):
        _rmtree(self.root)
        self.tmp.cleanup()

    def test_orca_native_oauth_inventory_masks_emails_and_formats_cleanly(self):
        env = {
            "HOME": self.home,
            "USERPROFILE": self.home,
            "MMM_TEST_MODE": "1",
            "MMM_ORCA_BIN": self.orca_bin,
        }
        res = mmm_quota.collect_codex_pool(env=env)
        self.assertIs(res["ok"], True, res)
        self.assertEqual(res["gateway_mode"], "orca_native_oauth")
        self.assertEqual(res["pool_count"], 3)
        self.assertEqual(res["team"]["count"], 1)
        self.assertEqual(res["plus"]["count"], 1)
        self.assertEqual(res["other"]["count"], 1)
        self.assertTrue(res["accounts"][0]["active"])
        blob = json.dumps(res, ensure_ascii=False)
        for raw_email in ("alpha.team@example.test", "beta.plus@example.test", "gamma.free@example.test"):
            self.assertNotIn(raw_email, blob)

        txt = mmm_quota.format_quota_report({
            "generated_at": "2026-12-22 22:30:00",
            "agy": {"ok": False, "error": "skipped"},
            "codex_pool": res,
            "grok_pool": {"ok": False, "error": "skipped"},
        })
        self.assertIn("Orca 原生 OAuth 托管", txt)
        self.assertIn("[当前激活]", txt)
        self.assertNotIn("alpha.team@example.test", txt)
        hint = mmm_quota.format_pool_cooldown_hint("gpt", res)
        self.assertIn("Orca 原生 Codex OAuth", hint)

    def test_test_mode_without_orca_bin_falls_back_to_codex_native_oauth_and_explicit_cockpit_dir_preserved(self):
        env_no_orca = {"HOME": self.home, "USERPROFILE": self.home, "MMM_TEST_MODE": "1"}
        res = mmm_quota.collect_codex_pool(env=env_no_orca)
        self.assertIs(res["ok"], True, res)
        self.assertEqual(res["gateway_mode"], "codex_native_oauth")

        # Explicit missing cockpit_dir must still fail cleanly (no Orca/OAuth hijack)
        res_explicit = mmm_quota.collect_codex_pool(
            cockpit_dir=os.path.join(self.root, "missing-cockpit"),
            env={"HOME": self.home, "USERPROFILE": self.home, "MMM_TEST_MODE": "1", "MMM_ORCA_BIN": self.orca_bin},
        )
        self.assertIs(res_explicit["ok"], False)


class TestFreezeTestsAttributionOrcaWriteFlow(unittest.TestCase):
    """Regression tests for Orca-Write + MMM-Verify flow via `freeze-tests --test-writer-model`."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mmm-frz-tw-", ignore_cleanup_errors=True)
        self.root = self.tmp.name
        self.home = os.path.join(self.root, "home")
        self.ui = os.path.join(self.root, "ui")
        self.repo = os.path.join(self.root, "repo")
        self.coord = os.path.join(self.root, "coord")
        self.wt_root = os.path.join(self.root, "wt")
        self.hooks = os.path.join(self.root, "hooks")
        for d in (self.home, self.ui, self.repo, self.coord, self.wt_root, self.hooks):
            os.makedirs(d, exist_ok=True)
        _git(self.repo, "init", "-b", "main")
        _git(self.repo, "config", "user.name", "mmm-test")
        _git(self.repo, "config", "user.email", "mmm-test@example.test")
        _git(self.repo, "config", "core.hooksPath", self.hooks)
        _write(os.path.join(self.repo, "src", "calc.py"), "def mul(a, b):\n    return a * b\n")
        _write(
            os.path.join(self.repo, "tests", "test_calc.py"),
            "import unittest\nfrom src.calc import mul\n\nclass T(unittest.TestCase):\n    def test_mul(self):\n        self.assertEqual(mul(2, 3), 6)\n",
        )
        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-m", "init")
        init_sha = _git(self.repo, "rev-parse", "HEAD")
        _git(self.repo, "branch", "integration")
        _git(self.repo, "config", "mmm.coordDir", self.coord.replace("\\", "/"))
        _write(os.path.join(self.coord, "project.json"), json.dumps({
            "gate_commands": [[sys.executable, "-m", "unittest", "discover", "-s", "tests"]],
            "test_globs": ["tests/**/*.py"],
            "clone_dirs": [],
            "wt_root": self.wt_root,
        }) + "\n")
        _write(os.path.join(self.coord, "baseline.json"), json.dumps({
            "sha": init_sha, "collected": 0, "xfail_max": 0, "skipped_max": 0,
            "vitest_files_min": 0, "vitest_tests_min": 0,
        }) + "\n")
        self.env = _isolated_env(self.home, self.ui, extra={
            "MMM_COORD": self.coord,
            "MMM_COORD_OWNER": "coord-frz",
        })
        self.assertEqual(self._cli("lock", "coord-frz").returncode, 0)

    def tearDown(self):
        _rmtree(self.root)
        self.tmp.cleanup()

    def _cli(self, *args):
        return _run([sys.executable, "-X", "utf8", "-I", MMM_BLOCK_PATH, *args], cwd=self.repo, env=self.env)

    def _prep_red_block(self, blk, risk="high"):
        self.assertEqual(self._cli("new", blk, "--branch", "feat/" + blk, "--base", "integration", "--risk", risk).returncode, 0)
        wt = os.path.join(self.wt_root, "feat", blk)
        _write(os.path.join(self.coord, "blocks", blk, "allowed.txt"), "src/calc.py\ntests/test_calc.py\n")
        _write(
            os.path.join(wt, "tests", "test_calc.py"),
            "import unittest\nfrom src.calc import mul\n\nclass T(unittest.TestCase):\n"
            "    def test_mul(self):\n        self.assertEqual(mul(2, 3), 6)\n"
            "    def test_zero(self):\n        self.assertEqual(mul(0, 5), 99)\n",
        )
        p_red = self._cli("red-check", blk, "--", sys.executable, "-m", "unittest", "discover", "-s", "tests")
        self.assertEqual(p_red.returncode, 0, p_red.stdout + "\n" + p_red.stderr)
        return wt

    def test_freeze_tests_test_writer_model_enforces_cross_family_commit_on_high_risk(self):
        wt = self._prep_red_block("blk-orca-write", risk="high")
        p_frz = self._cli("freeze-tests", "blk-orca-write", "--test-writer-model", "claude-sonnet-5-5")
        self.assertEqual(p_frz.returncode, 0, p_frz.stdout + "\n" + p_frz.stderr)

        bd = os.path.join(self.coord, "blocks", "blk-orca-write")
        meta = json.loads(_read(os.path.join(bd, "frozen-meta.json")))
        self.assertEqual(meta.get("test_writer_model"), "claude-sonnet-5-5")
        p_show = self._cli("show", "blk-orca-write")
        self.assertEqual(p_show.returncode, 0, p_show.stdout + "\n" + p_show.stderr)
        self.assertIn("test_writer_model: claude-sonnet-5-5", p_show.stdout)

        # Orca worker writes implementation
        _write(os.path.join(wt, "src", "calc.py"), "def mul(a, b):\n    return 99 if a == 0 else a * b\n")

        # Same-family commit on risk=high MUST be blocked!
        p_bad = self._cli("commit", "blk-orca-write", "--writer-model", "claude-sonnet-5-5", "-m", "same fam", "--author", AUTHOR)
        self.assertNotEqual(p_bad.returncode, 0)

        # Cross-family commit (Codex GPT writer) succeeds and passes gate!
        p_ok = self._cli("commit", "blk-orca-write", "--writer-model", "gpt-6.2-sol", "-m", "cross fam impl", "--author", AUTHOR)
        self.assertEqual(p_ok.returncode, 0, p_ok.stdout + "\n" + p_ok.stderr)
        sha = _git(wt, "rev-parse", "HEAD")
        self.assertEqual(self._cli("gate", "blk-orca-write", sha, "--full").returncode, 0)

    def test_freeze_tests_rejects_unapproved_or_malformed_test_writer_model_without_mutation(self):
        self._prep_red_block("blk-bad-tw", risk="normal")
        bd = os.path.join(self.coord, "blocks", "blk-bad-tw")
        for bad in ("", "   ", "gpt-99-unapproved", "-flag"):
            p = self._cli("freeze-tests", "blk-bad-tw", "--test-writer-model", bad)
            self.assertNotEqual(p.returncode, 0, "must reject %r" % (bad,))
            self.assertNotIn("Traceback", p.stderr, "must fail cleanly without Traceback: %s" % p.stderr)
            self.assertFalse(os.path.exists(os.path.join(bd, "frozen-tests.json")))

    def test_freeze_tests_rejects_same_family_as_existing_writer_on_high_risk(self):
        self._prep_red_block("blk-rev-tw", risk="high")
        self.assertEqual(self._cli("note", "blk-rev-tw", "writer_model=gpt-6.2-sol").returncode, 0)
        p_same = self._cli("freeze-tests", "blk-rev-tw", "--test-writer-model", "gpt-6.3-astra")
        self.assertNotEqual(p_same.returncode, 0)
        self.assertIn("测写异家", p_same.stderr)
        self.assertNotIn("Traceback", p_same.stderr)
        bd = os.path.join(self.coord, "blocks", "blk-rev-tw")
        self.assertFalse(os.path.exists(os.path.join(bd, "frozen-tests.json")))

    def test_high_risk_requires_explicit_test_writer_and_writer_attribution_no_silent_fallback(self):
        wt = self._prep_red_block("blk-hi-explicit", risk="high")
        bd = os.path.join(self.coord, "blocks", "blk-hi-explicit")

        # 1) Missing --test-writer-model on risk=high without spawned test-writer MUST hard-fail without mutating disk
        p_frz_miss = self._cli("freeze-tests", "blk-hi-explicit")
        self.assertNotEqual(p_frz_miss.returncode, 0, "high-risk freeze-tests must require --test-writer-model")
        self.assertIn("--test-writer-model", p_frz_miss.stderr)
        self.assertNotIn("Traceback", p_frz_miss.stderr)
        self.assertFalse(os.path.exists(os.path.join(bd, "frozen-tests.json")))

        # Explicit --test-writer-model succeeds
        p_frz_ok = self._cli("freeze-tests", "blk-hi-explicit", "--test-writer-model", "claude-sonnet-5-5")
        self.assertEqual(p_frz_ok.returncode, 0, p_frz_ok.stdout + "\n" + p_frz_ok.stderr)

        # 2) Missing --writer-model AND --coordinator-direct on risk=high MUST hard-fail even if MMM_COORD_MODEL is set
        _write(os.path.join(wt, "src", "calc.py"), "def mul(a, b):\n    return 99 if a == 0 else a * b\n")
        head_before = _git(wt, "rev-parse", "HEAD")
        env_with_coord = dict(self.env, MMM_COORD_MODEL="gemini-4-neon")
        p_com_miss = _run(
            [sys.executable, "-X", "utf8", "-I", MMM_BLOCK_PATH, "commit", "blk-hi-explicit",
             "-m", "unattributed high impl", "--author", AUTHOR],
            cwd=self.repo, env=env_with_coord,
        )
        self.assertNotEqual(p_com_miss.returncode, 0, "high-risk commit must reject silent coordinator fallback")
        self.assertIn("--coordinator-direct", p_com_miss.stderr)
        self.assertNotIn("Traceback", p_com_miss.stderr)
        self.assertEqual(_git(wt, "rev-parse", "HEAD"), head_before)
        self.assertEqual(_git(wt, "diff", "--cached", "--name-only"), "")

        # 3) Explicit --coordinator-direct succeeds and records coordinator_direct_confirmed
        p_com_ok = self._cli("commit", "blk-hi-explicit", "--coordinator-direct", "-m", "coord direct high", "--author", AUTHOR)
        self.assertEqual(p_com_ok.returncode, 0, p_com_ok.stdout + "\n" + p_com_ok.stderr)
        evs = [json.loads(ln) for ln in _read(os.path.join(self.coord, "events.jsonl")).splitlines() if ln.strip()]
        com_evs = [e for e in evs if e.get("block") == "blk-hi-explicit" and e.get("event") == "commit"]
        self.assertTrue(com_evs)
        self.assertTrue(com_evs[-1].get("coordinator_direct_confirmed"))
        self.assertEqual(com_evs[-1].get("coordinator_model"), "gemini-4-neon")

    def test_high_risk_amend_refreeze_requires_explicit_test_writer_without_spawn(self):
        wt = self._prep_red_block("blk-hi-amend", risk="high")
        base_sha = _git(wt, "rev-parse", "HEAD")
        self.assertEqual(self._cli("freeze-tests", "blk-hi-amend", "--test-writer-model", "claude-sonnet-5-5").returncode, 0)
        _write(os.path.join(wt, "src", "calc.py"), "def mul(a, b):\n    return 99 if a == 0 else a * b\n")
        self.assertEqual(self._cli("commit", "blk-hi-amend", "--writer-model", "gpt-6.2-sol", "-m", "impl", "--author", AUTHOR).returncode, 0)

        # Open amend-tests and add a new failing assertion
        self.assertEqual(self._cli("amend-tests", "blk-hi-amend", "--reason", "add negative boundary case").returncode, 0)
        _write(
            os.path.join(wt, "tests", "test_calc.py"),
            "import unittest\nfrom src.calc import mul\n\nclass T(unittest.TestCase):\n"
            "    def test_mul(self):\n        self.assertEqual(mul(2, 3), 6)\n"
            "    def test_zero(self):\n        self.assertEqual(mul(0, 5), 99)\n"
            "    def test_neg(self):\n        self.assertEqual(mul(-1, 5), -55)\n",
        )
        p_red2 = self._cli("red-check", "blk-hi-amend", "--verify-red-on", base_sha, "--", sys.executable, "-m", "unittest", "discover", "-s", "tests")
        self.assertEqual(p_red2.returncode, 0, p_red2.stdout + "\n" + p_red2.stderr)

        # Re-freeze without --test-writer-model MUST fail on risk=high
        p_ref_miss = self._cli("freeze-tests", "blk-hi-amend")
        self.assertNotEqual(p_ref_miss.returncode, 0, "high-risk amend refreeze must require --test-writer-model")
        self.assertIn("--test-writer-model", p_ref_miss.stderr)

        # Re-freeze with same-family GPT MUST fail; with claude-sonnet-5-5 succeeds as v2
        p_ref_same = self._cli("freeze-tests", "blk-hi-amend", "--test-writer-model", "gpt-6.3-astra")
        self.assertNotEqual(p_ref_same.returncode, 0)
        self.assertIn("测写异家", p_ref_same.stderr)

        p_ref_ok = self._cli("freeze-tests", "blk-hi-amend", "--test-writer-model", "claude-sonnet-5-5")
        self.assertEqual(p_ref_ok.returncode, 0, p_ref_ok.stdout + "\n" + p_ref_ok.stderr)
        meta = json.loads(_read(os.path.join(self.coord, "blocks", "blk-hi-amend", "frozen-meta.json")))
        self.assertEqual(meta.get("version"), 2)

    def test_spawned_writer_rejects_coordinator_direct_override(self):
        wt = self._prep_red_block("blk-sp-override", risk="high")
        self.assertEqual(self._cli("freeze-tests", "blk-sp-override", "--test-writer-model", "claude-sonnet-5-5").returncode, 0)
        fdig = json.loads(_read(os.path.join(self.coord, "blocks", "blk-sp-override", "frozen-meta.json")))["digest"]
        # Append a qualifying paired worktree-bound spawned writer spawn+exit event for gpt-6.2-sol
        ev_path = os.path.join(self.coord, "events.jsonl")
        with open(ev_path, "a", encoding="utf-8", newline="\n") as ef:
            ef.write(json.dumps({
                "t": "2026-12-23 11:59:00", "event": "spawn", "block": "blk-sp-override",
                "run_id": "run-sp-1", "schema_version": 2, "role": "writer",
                "model": "gpt-6.2-sol", "cwd": wt, "frozen_digest": fdig,
            }) + "\n")
            ef.write(json.dumps({
                "t": "2026-12-23 12:00:00", "event": "exit", "block": "blk-sp-override",
                "run_id": "run-sp-1", "schema_version": 2, "role": "writer",
                "model": "gpt-6.2-sol", "final_status": "ok", "reason": "normal",
                "rc": 0, "cli_rc": 0, "worktree_changed": True, "frozen_digest": fdig,
            }) + "\n")
        _write(os.path.join(wt, "src", "calc.py"), "def mul(a, b):\n    return 99 if a == 0 else a * b\n")
        p_bad = self._cli("commit", "blk-sp-override", "--coordinator-direct", "-m", "try override", "--author", AUTHOR)
        self.assertNotEqual(p_bad.returncode, 0)
        self.assertIn("--coordinator-direct", p_bad.stderr)

    def test_normal_risk_requires_explicit_attribution_for_freeze_and_commit_no_silent_fallback(self):
        wt = self._prep_red_block("blk-norm-strict", risk="normal")
        # 1) Normal-risk freeze-tests WITHOUT explicit flag MUST hard-fail (no silent empty attribution!)
        p_frz_miss = self._cli("freeze-tests", "blk-norm-strict")
        self.assertNotEqual(p_frz_miss.returncode, 0, "normal-risk freeze-tests must require explicit attribution!")
        self.assertIn("--test-writer-model", p_frz_miss.stderr)
        self.assertNotIn("Traceback", p_frz_miss.stderr)
        # Explicit --coordinator-direct on freeze-tests succeeds and records coordinator_direct source
        p_frz_ok = self._cli("freeze-tests", "blk-norm-strict", "--coordinator-direct")
        self.assertEqual(p_frz_ok.returncode, 0, p_frz_ok.stdout + "\n" + p_frz_ok.stderr)
        meta = json.loads(_read(os.path.join(self.coord, "blocks", "blk-norm-strict", "frozen-meta.json")))
        self.assertEqual(meta.get("test_writer_model"), "gemini-4-neon")
        self.assertTrue(str(meta.get("test_writer_source") or "").startswith("coordinator_direct:"))

        # 2) Normal-risk commit WITHOUT explicit flag MUST hard-fail (prevents silent GPT self-review!)
        _write(os.path.join(wt, "src", "calc.py"), "def mul(a, b):\n    return 99 if a == 0 else a * b\n")
        p_com_miss = self._cli("commit", "blk-norm-strict", "-m", "unattributed normal impl", "--author", AUTHOR)
        self.assertNotEqual(p_com_miss.returncode, 0, "normal-risk commit must reject silent coordinator fallback!")
        self.assertIn("--writer-model", p_com_miss.stderr)
        self.assertNotIn("Traceback", p_com_miss.stderr)
        # Explicit --writer-model succeeds cleanly
        p_com_ok = self._cli("commit", "blk-norm-strict", "--writer-model", "gpt-6.2-sol", "-m", "explicit normal impl", "--author", AUTHOR)
        self.assertEqual(p_com_ok.returncode, 0, p_com_ok.stdout + "\n" + p_com_ok.stderr)

    def test_b01_high_risk_initial_freeze_rejects_note_and_failed_spawn_bypass(self):
        self._prep_red_block("blk-b01-bypass", risk="high")
        bd = os.path.join(self.coord, "blocks", "blk-b01-bypass")
        # 1) Planting `note test_writer_model=...` MUST NOT bypass --test-writer-model on risk=high!
        self.assertEqual(self._cli("note", "blk-b01-bypass", "test_writer_model=claude-sonnet-5-5").returncode, 0)
        p_note_bypass = self._cli("freeze-tests", "blk-b01-bypass")
        self.assertNotEqual(p_note_bypass.returncode, 0, "note test_writer_model must NOT bypass risk=high freeze-tests!")
        self.assertFalse(os.path.exists(os.path.join(bd, "frozen-tests.json")))

        # 2) Failed / zero-write test-writer spawn+exit MUST NOT bypass --test-writer-model on risk=high!
        wt = os.path.join(self.wt_root, "feat", "blk-b01-bypass")
        with open(os.path.join(self.coord, "events.jsonl"), "a", encoding="utf-8", newline="\n") as ef:
            ef.write(json.dumps({
                "t": "2026-12-23 12:01:00", "event": "spawn", "block": "blk-b01-bypass",
                "run_id": "run-tw-fail", "schema_version": 2, "role": "test-writer",
                "model": "claude-sonnet-5-5", "cwd": wt,
            }) + "\n")
            ef.write(json.dumps({
                "t": "2026-12-23 12:01:10", "event": "exit", "block": "blk-b01-bypass",
                "run_id": "run-tw-fail", "schema_version": 2, "role": "test-writer",
                "model": "claude-sonnet-5-5", "final_status": "error", "reason": "no_worktree_change",
                "rc": 10, "cli_rc": 10, "worktree_changed": False,
            }) + "\n")
        p_fail_bypass = self._cli("freeze-tests", "blk-b01-bypass")
        self.assertNotEqual(p_fail_bypass.returncode, 0, "failed/zero-write test-writer must NOT bypass risk=high freeze-tests!")
        self.assertFalse(os.path.exists(os.path.join(bd, "frozen-tests.json")))

    def test_b02_normal_to_high_risk_upgrade_blocks_unattributed_freeze_until_amended(self):
        wt = self._prep_red_block("blk-b02-upgrade", risk="normal")
        # Simulate a legacy normal-risk block frozen without test_writer_model before strict enforcement
        self.assertEqual(self._cli("freeze-tests", "blk-b02-upgrade", "--test-writer-model", "claude-sonnet-5-5").returncode, 0)
        meta_p = os.path.join(self.coord, "blocks", "blk-b02-upgrade", "frozen-meta.json")
        meta = json.loads(_read(meta_p))
        meta.pop("test_writer_model", None)
        _write(meta_p, json.dumps(meta) + "\n")
        # Upgrade block risk to high!
        self.assertEqual(self._cli("note", "blk-b02-upgrade", "risk=high").returncode, 0)
        # Commit MUST now be blocked because frozen-meta lacks verified test_writer_model!
        _write(os.path.join(wt, "src", "calc.py"), "def mul(a, b):\n    return 99 if a == 0 else a * b\n")
        p_com = self._cli("commit", "blk-b02-upgrade", "--writer-model", "gpt-6.2-sol", "-m", "try commit", "--author", AUTHOR)
        self.assertNotEqual(p_com.returncode, 0, "normal->high upgrade must block unattributed freeze at commit!")
        self.assertIn("测试作者归属", p_com.stderr)

    def test_b03_commit_writer_model_and_coordinator_direct_mutually_exclusive(self):
        wt = self._prep_red_block("blk-b03-mutex", risk="high")
        self.assertEqual(self._cli("freeze-tests", "blk-b03-mutex", "--test-writer-model", "claude-sonnet-5-5").returncode, 0)
        _write(os.path.join(wt, "src", "calc.py"), "def mul(a, b):\n    return 99 if a == 0 else a * b\n")
        p_both = self._cli(
            "commit", "blk-b03-mutex", "--writer-model", "gpt-6.2-sol", "--coordinator-direct",
            "-m", "both flags", "--author", AUTHOR,
        )
        self.assertNotEqual(p_both.returncode, 0, "--writer-model and --coordinator-direct must be mutually exclusive!")
        self.assertNotIn("Traceback", p_both.stderr)

        # Valid --coordinator-direct records coordinator_model_source cleanly
        p_ok = self._cli("commit", "blk-b03-mutex", "--coordinator-direct", "-m", "coord only", "--author", AUTHOR)
        self.assertEqual(p_ok.returncode, 0, p_ok.stdout + "\n" + p_ok.stderr)
        evs = [json.loads(ln) for ln in _read(os.path.join(self.coord, "events.jsonl")).splitlines() if ln.strip()]
        com_evs = [e for e in evs if e.get("block") == "blk-b03-mutex" and e.get("event") == "commit"]
        self.assertEqual(com_evs[-1].get("coordinator_model_source"), "project.json")

    def test_b04_cross_worktree_spawn_and_pre_amend_writer_cannot_claim_attribution(self):
        wt = self._prep_red_block("blk-b04-wt", risk="high")
        base_sha = _git(wt, "rev-parse", "HEAD")
        other_dir = os.path.join(self.root, "other-wt")
        os.makedirs(other_dir, exist_ok=True)
        # 1) Mismatched-cwd test-writer spawn+exit MUST NOT satisfy risk=high freeze-tests
        with open(os.path.join(self.coord, "events.jsonl"), "a", encoding="utf-8", newline="\n") as ef:
            ef.write(json.dumps({
                "t": "2026-12-23 12:02:00", "event": "spawn", "block": "blk-b04-wt",
                "run_id": "run-tw-other-wt", "schema_version": 2, "role": "test-writer",
                "model": "claude-sonnet-5-5", "cwd": other_dir,
            }) + "\n")
            ef.write(json.dumps({
                "t": "2026-12-23 12:02:10", "event": "exit", "block": "blk-b04-wt",
                "run_id": "run-tw-other-wt", "schema_version": 2, "role": "test-writer",
                "model": "claude-sonnet-5-5", "final_status": "ok", "reason": "normal",
                "rc": 0, "cli_rc": 0, "worktree_changed": True,
            }) + "\n")
        p_frz_bad = self._cli("freeze-tests", "blk-b04-wt")
        self.assertNotEqual(p_frz_bad.returncode, 0, "cross-worktree test-writer spawn must NOT bypass --test-writer-model!")

        # Properly freeze with --test-writer-model
        self.assertEqual(self._cli("freeze-tests", "blk-b04-wt", "--test-writer-model", "claude-sonnet-5-5").returncode, 0)

        # 2) Mismatched-cwd writer spawn+exit MUST NOT satisfy commit attribution
        with open(os.path.join(self.coord, "events.jsonl"), "a", encoding="utf-8", newline="\n") as ef:
            ef.write(json.dumps({
                "t": "2026-12-23 12:03:00", "event": "spawn", "block": "blk-b04-wt",
                "run_id": "run-wr-other-wt", "schema_version": 2, "role": "writer",
                "model": "gpt-6.2-sol", "cwd": other_dir,
            }) + "\n")
            ef.write(json.dumps({
                "t": "2026-12-23 12:03:10", "event": "exit", "block": "blk-b04-wt",
                "run_id": "run-wr-other-wt", "schema_version": 2, "role": "writer",
                "model": "gpt-6.2-sol", "final_status": "ok", "reason": "normal",
                "rc": 0, "cli_rc": 0, "worktree_changed": True,
            }) + "\n")
        _write(os.path.join(wt, "src", "calc.py"), "def mul(a, b):\n    return 99 if a == 0 else a * b\n")
        p_com_bad = self._cli("commit", "blk-b04-wt", "-m", "other wt writer", "--author", AUTHOR)
        self.assertNotEqual(p_com_bad.returncode, 0, "cross-worktree writer spawn must NOT satisfy commit!")

        # 3) Qualifying pre-amend writer spawn is invalidated once amend-tests + refreeze occurs
        with open(os.path.join(self.coord, "events.jsonl"), "a", encoding="utf-8", newline="\n") as ef:
            ef.write(json.dumps({
                "t": "2026-12-23 12:04:00", "event": "spawn", "block": "blk-b04-wt",
                "run_id": "run-wr-pre-amend", "schema_version": 2, "role": "writer",
                "model": "gpt-6.2-sol", "cwd": wt,
            }) + "\n")
            ef.write(json.dumps({
                "t": "2026-12-23 12:04:10", "event": "exit", "block": "blk-b04-wt",
                "run_id": "run-wr-pre-amend", "schema_version": 2, "role": "writer",
                "model": "gpt-6.2-sol", "final_status": "ok", "reason": "normal",
                "rc": 0, "cli_rc": 0, "worktree_changed": True,
            }) + "\n")
        self.assertEqual(self._cli("amend-tests", "blk-b04-wt", "--reason", "amend after writer spawn").returncode, 0)
        _write(
            os.path.join(wt, "tests", "test_calc.py"),
            "import unittest\nfrom src.calc import mul\n\nclass T(unittest.TestCase):\n"
            "    def test_mul(self):\n        self.assertEqual(mul(2, 3), 6)\n"
            "    def test_zero(self):\n        self.assertEqual(mul(0, 5), 99)\n"
            "    def test_neg(self):\n        self.assertEqual(mul(-1, 5), -55)\n",
        )
        # Re-check fails red on the new assertion, then refreeze
        p_rc2 = self._cli("red-check", "blk-b04-wt", "--", sys.executable, "-m", "unittest", "discover", "-s", "tests")
        self.assertEqual(p_rc2.returncode, 0, p_rc2.stdout + "\n" + p_rc2.stderr)
        self.assertEqual(self._cli("freeze-tests", "blk-b04-wt", "--test-writer-model", "claude-sonnet-5-5").returncode, 0)
        _write(os.path.join(wt, "src", "calc.py"), "def mul(a, b):\n    return 99 if a == 0 else (-55 if a == -1 else a * b)\n")
        # Now committing with gemini-4-neon MUST succeed (pre-amend gpt-6.2-sol writer spawn was invalidated!)
        p_post = self._cli("commit", "blk-b04-wt", "--writer-model", "gemini-4-neon", "-m", "post amend impl", "--author", AUTHOR)
        self.assertEqual(p_post.returncode, 0, p_post.stdout + "\n" + p_post.stderr)

    def test_b05_missing_freeze_audit_blocked_and_a01_amend_window_checked_first(self):
        wt = self._prep_red_block("blk-b05-a01", risk="high")
        self.assertEqual(self._cli("freeze-tests", "blk-b05-a01", "--test-writer-model", "claude-sonnet-5-5").returncode, 0)

        # A01: Calling freeze-tests again without opening amend-tests MUST report amend-tests error first, NOT attribution error
        p_no_amend = self._cli("freeze-tests", "blk-b05-a01")
        self.assertNotEqual(p_no_amend.returncode, 0)
        self.assertIn("amend-tests", p_no_amend.stderr)

        # B05: If frozen-meta.json has a valid version/digest but NO matching freeze_tests audit event in events.jsonl, commit MUST fail!
        ev_p = os.path.join(self.coord, "events.jsonl")
        kept = [
            ln for ln in _read(ev_p).splitlines()
            if ln.strip() and not (json.loads(ln).get("block") == "blk-b05-a01" and json.loads(ln).get("event") == "freeze_tests")
        ]
        _write(ev_p, "\n".join(kept) + "\n")
        _write(os.path.join(wt, "src", "calc.py"), "def mul(a, b):\n    return 99 if a == 0 else a * b\n")
        p_mismatch = self._cli("commit", "blk-b05-a01", "--writer-model", "gpt-6.2-sol", "-m", "try commit", "--author", AUTHOR)
        self.assertNotEqual(p_mismatch.returncode, 0, "missing matching freeze_tests audit event must block commit!")
        self.assertIn("freeze_tests", p_mismatch.stderr)

    def test_r2_b01_normal_to_high_upgrade_rejects_same_family_exemption_and_silent_fallback_commits(self):
        # (a) Normal-risk same-family exemption carried across note risk=high MUST block gate/consumers
        wt1 = self._prep_red_block("blk-r2b01-exempt", risk="normal")
        self.assertEqual(self._cli("freeze-tests", "blk-r2b01-exempt", "--test-writer-model", "claude-sonnet-5-5").returncode, 0)
        _write(os.path.join(wt1, "src", "calc.py"), "def mul(a, b):\n    return 99 if a == 0 else a * b\n")
        p_c1 = self._cli(
            "commit", "blk-r2b01-exempt", "--writer-model", "claude-sonnet-5-5",
            "--allow-same-family-test", "--reason", "normal risk emergency exemption",
            "-m", "same fam normal", "--author", AUTHOR,
        )
        self.assertEqual(p_c1.returncode, 0, p_c1.stdout + "\n" + p_c1.stderr)
        sha1 = _git(wt1, "rev-parse", "HEAD")
        self.assertEqual(self._cli("note", "blk-r2b01-exempt", "risk=high").returncode, 0)
        p_g1 = self._cli("gate", "blk-r2b01-exempt", sha1, "--full")
        self.assertNotEqual(p_g1.returncode, 0, "upgraded high-risk block must reject carried same_family_test_exempt!")
        self.assertIn("same_family_test_exempt", (p_g1.stdout or "") + "\n" + (p_g1.stderr or ""))

        # (b) Legacy unconfirmed silent-fallback commit carried across note risk=high MUST block gate/consumers
        wt2 = self._prep_red_block("blk-r2b01-silent", risk="normal")
        self.assertEqual(self._cli("freeze-tests", "blk-r2b01-silent", "--test-writer-model", "claude-sonnet-5-5").returncode, 0)
        _write(os.path.join(wt2, "src", "calc.py"), "def mul(a, b):\n    return 99 if a == 0 else a * b\n")
        p_c2 = self._cli("commit", "blk-r2b01-silent", "--coordinator-direct", "-m", "legacy silent fallback normal", "--author", AUTHOR)
        self.assertEqual(p_c2.returncode, 0, p_c2.stdout + "\n" + p_c2.stderr)
        sha2 = _git(wt2, "rev-parse", "HEAD")
        # Rewrite the commit event to legacy unconfirmed fallback shape (no coordinator_direct_confirmed, source=default)
        ev_p = os.path.join(self.coord, "events.jsonl")
        rewritten = []
        for ln in _read(ev_p).splitlines():
            if not ln.strip():
                continue
            row = json.loads(ln)
            if row.get("block") == "blk-r2b01-silent" and row.get("event") == "commit":
                row.pop("coordinator_direct_confirmed", None)
                row["coordinator_model_source"] = "default"
            rewritten.append(json.dumps(row, ensure_ascii=False))
        _write(ev_p, "\n".join(rewritten) + "\n")
        self.assertEqual(self._cli("note", "blk-r2b01-silent", "risk=high").returncode, 0)
        p_g2 = self._cli("gate", "blk-r2b01-silent", sha2, "--full")
        self.assertNotEqual(p_g2.returncode, 0, "upgraded high-risk block must reject silent fallback commit!")
        self.assertIn("静默兜底", (p_g2.stdout or "") + "\n" + (p_g2.stderr or ""))

    def test_r2_b02_in_flight_cross_amend_writer_spawn_and_relative_cwd_rejected(self):
        wt = self._prep_red_block("blk-r2b02-flight", risk="high")
        self.assertEqual(self._cli("freeze-tests", "blk-r2b02-flight", "--test-writer-model", "claude-sonnet-5-5").returncode, 0)
        v1_meta = json.loads(_read(os.path.join(self.coord, "blocks", "blk-r2b02-flight", "frozen-meta.json")))
        ev_p = os.path.join(self.coord, "events.jsonl")

        # Interleave: spawn writer under v1 -> amend-tests -> freeze v2 -> exit writer (still v1!)
        with open(ev_p, "a", encoding="utf-8", newline="\n") as ef:
            ef.write(json.dumps({
                "t": "2026-12-23 12:10:00", "event": "spawn", "block": "blk-r2b02-flight",
                "run_id": "run-wr-v1-inflight", "schema_version": 2, "role": "writer",
                "model": "gpt-6.2-sol", "cwd": wt, "frozen_digest": v1_meta["digest"],
            }) + "\n")
        self.assertEqual(self._cli("amend-tests", "blk-r2b02-flight", "--reason", "amend during inflight writer").returncode, 0)
        _write(
            os.path.join(wt, "tests", "test_calc.py"),
            "import unittest\nfrom src.calc import mul\n\nclass T(unittest.TestCase):\n"
            "    def test_mul(self):\n        self.assertEqual(mul(2, 3), 6)\n"
            "    def test_zero(self):\n        self.assertEqual(mul(0, 5), 99)\n"
            "    def test_neg(self):\n        self.assertEqual(mul(-1, 5), -55)\n",
        )
        self.assertEqual(self._cli("red-check", "blk-r2b02-flight", "--", sys.executable, "-m", "unittest", "discover", "-s", "tests").returncode, 0)
        self.assertEqual(self._cli("freeze-tests", "blk-r2b02-flight", "--test-writer-model", "claude-sonnet-5-5").returncode, 0)
        with open(ev_p, "a", encoding="utf-8", newline="\n") as ef:
            ef.write(json.dumps({
                "t": "2026-12-23 12:11:00", "event": "exit", "block": "blk-r2b02-flight",
                "run_id": "run-wr-v1-inflight", "schema_version": 2, "role": "writer",
                "model": "gpt-6.2-sol", "final_status": "ok", "reason": "normal",
                "rc": 0, "cli_rc": 0, "worktree_changed": True, "frozen_digest": v1_meta["digest"],
            }) + "\n")
            # Also append a relative-cwd spawn+exit after freeze v2 — MUST ALSO be rejected!
            ef.write(json.dumps({
                "t": "2026-12-23 12:12:00", "event": "spawn", "block": "blk-r2b02-flight",
                "run_id": "run-wr-rel-cwd", "schema_version": 2, "role": "writer",
                "model": "gpt-6.2-sol", "cwd": ".",
            }) + "\n")
            ef.write(json.dumps({
                "t": "2026-12-23 12:12:10", "event": "exit", "block": "blk-r2b02-flight",
                "run_id": "run-wr-rel-cwd", "schema_version": 2, "role": "writer",
                "model": "gpt-6.2-sol", "final_status": "ok", "reason": "normal",
                "rc": 0, "cli_rc": 0, "worktree_changed": True,
            }) + "\n")
        _write(os.path.join(wt, "src", "calc.py"), "def mul(a, b):\n    return 99 if a == 0 else (-55 if a == -1 else a * b)\n")
        p_com_fail = self._cli("commit", "blk-r2b02-flight", "-m", "try stale/rel spawn", "--author", AUTHOR)
        self.assertNotEqual(p_com_fail.returncode, 0, "cross-amend in-flight and relative-cwd writer spawns must NOT qualify!")

    def test_r2_b03_freeze_unlink_and_audit_failures_rollback_cleanly_preserving_arbitration_stop(self):
        wt = self._prep_red_block("blk-r2b03-rb", risk="high")
        base_sha = _git(wt, "rev-parse", "HEAD")
        self.assertEqual(self._cli("freeze-tests", "blk-r2b03-rb", "--test-writer-model", "claude-sonnet-5-5").returncode, 0)
        _write(os.path.join(wt, "src", "calc.py"), "def mul(a, b):\n    return 99 if a == 0 else a * b\n")
        self.assertEqual(self._cli("commit", "blk-r2b03-rb", "--writer-model", "gpt-6.2-sol", "-m", "impl", "--author", AUTHOR).returncode, 0)
        sha1 = _git(wt, "rev-parse", "HEAD")
        bd = os.path.join(self.coord, "blocks", "blk-r2b03-rb")
        v1_meta = json.loads(_read(os.path.join(bd, "frozen-meta.json")))
        ev_p = os.path.join(self.coord, "events.jsonl")

        # Plant a valid v1 ARBITRATION: STOP ruling on sha1
        with open(ev_p, "a", encoding="utf-8", newline="\n") as ef:
            ef.write(json.dumps({
                "t": "2026-12-23 12:15:00", "event": "spawn", "block": "blk-r2b03-rb",
                "run_id": "run-arb-stop-1", "schema_version": 3, "role": "arbitrator",
                "model": "grok-4.7", "input_sha": sha1, "frozen_digest": v1_meta["digest"],
            }) + "\n")
            ef.write(json.dumps({
                "t": "2026-12-23 12:15:20", "event": "exit", "block": "blk-r2b03-rb",
                "run_id": "run-arb-stop-1", "schema_version": 3, "role": "arbitrator",
                "model": "grok-4.7", "head_sha": sha1, "final_status": "ok", "reason": "normal",
                "rc": 0, "cli_rc": 0, "arbitration_valid": True, "arbitration_decision": "STOP",
                "arbitrator_independent": True, "isolation_verified": True,
                "frozen_digest": v1_meta["digest"],
            }) + "\n")

        # Open amend-tests, modify test, and red-check against base_sha
        self.assertEqual(self._cli("amend-tests", "blk-r2b03-rb", "--reason", "test rollback safety").returncode, 0)
        _write(
            os.path.join(wt, "tests", "test_calc.py"),
            "import unittest\nfrom src.calc import mul\n\nclass T(unittest.TestCase):\n"
            "    def test_mul(self):\n        self.assertEqual(mul(2, 3), 6)\n"
            "    def test_zero(self):\n        self.assertEqual(mul(0, 5), 99)\n"
            "    def test_neg(self):\n        self.assertEqual(mul(-1, 5), -55)\n",
        )
        self.assertEqual(self._cli("red-check", "blk-r2b03-rb", "--verify-red-on", base_sha, "--", sys.executable, "-m", "unittest", "discover", "-s", "tests").returncode, 0)

        # In-process fault injection: (1) os.unlink fails on tests-amend.json, (2) event("freeze_tests") fails
        import importlib.machinery
        import importlib.util
        loader = importlib.machinery.SourceFileLoader("mmm_block_r2b03", MMM_BLOCK_PATH)
        spec = importlib.util.spec_from_loader(loader.name, loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        prev_cwd = os.getcwd()
        prev_owner = os.environ.get("MMM_COORD_OWNER")
        os.chdir(self.repo)
        os.environ["MMM_COORD_OWNER"] = "coord-frz"
        try:
            real_unlink = os.unlink
            ap = os.path.join(bd, "tests-amend.json")

            def _fail_unlink(path, *args, **kwargs):
                if os.path.normcase(os.path.abspath(str(path))) == os.path.normcase(os.path.abspath(ap)):
                    raise PermissionError("simulated file lock on tests-amend.json")
                return real_unlink(path, *args, **kwargs)

            with mock.patch.object(mod.os, "unlink", side_effect=_fail_unlink):
                with self.assertRaises(PermissionError):
                    mod.cmd_freeze_tests(["blk-r2b03-rb", "--test-writer-model", "claude-sonnet-5-5"])

            # Verify rollback: v1 restored, tests-amend.json still open, ZERO v2 freeze_tests event!
            self.assertEqual(json.loads(_read(os.path.join(bd, "frozen-meta.json"))).get("version"), 1)
            self.assertTrue(os.path.isfile(ap))
            frz_evs = [json.loads(ln) for ln in _read(ev_p).splitlines() if ln.strip() and json.loads(ln).get("block") == "blk-r2b03-rb" and json.loads(ln).get("event") == "freeze_tests"]
            self.assertEqual([e.get("version") for e in frz_evs], [1], "failed unlink must NOT append orphaned v2 freeze_tests event!")

            # Also simulate KeyboardInterrupt AFTER event("freeze_tests") already flushed to disk (R3-B02)!
            real_event = mod.event

            def _interrupt_after_flush(kind, **kw):
                real_event(kind, **kw)
                if kind == "freeze_tests":
                    raise KeyboardInterrupt("simulated interrupt right after flush")

            with mock.patch.object(mod, "event", side_effect=_interrupt_after_flush):
                with self.assertRaises(KeyboardInterrupt):
                    mod.cmd_freeze_tests(["blk-r2b03-rb", "--test-writer-model", "claude-sonnet-5-5"])
            self.assertEqual(json.loads(_read(os.path.join(bd, "frozen-meta.json"))).get("version"), 1)
            self.assertTrue(os.path.isfile(ap), "interrupted freeze_tests must restore tests-amend.json!")
        finally:
            os.chdir(prev_cwd)
            if prev_owner is None:
                os.environ.pop("MMM_COORD_OWNER", None)
            else:
                os.environ["MMM_COORD_OWNER"] = prev_owner

        # Abort amend-tests and add a POST-ABORT v1 STOP -> MUST be active (R3-B02)!
        self.assertEqual(self._cli("amend-tests", "blk-r2b03-rb", "--abort").returncode, 0)
        with open(ev_p, "a", encoding="utf-8", newline="\n") as ef:
            ef.write(json.dumps({
                "t": "2026-12-23 12:16:00", "event": "spawn", "block": "blk-r2b03-rb",
                "run_id": "run-arb-stop-post", "schema_version": 3, "role": "arbitrator",
                "model": "grok-4.7", "input_sha": sha1, "frozen_digest": v1_meta["digest"],
            }) + "\n")
            ef.write(json.dumps({
                "t": "2026-12-23 12:16:20", "event": "exit", "block": "blk-r2b03-rb",
                "run_id": "run-arb-stop-post", "schema_version": 3, "role": "arbitrator",
                "model": "grok-4.7", "head_sha": sha1, "final_status": "ok", "reason": "normal",
                "rc": 0, "cli_rc": 0, "arbitration_valid": True, "arbitration_decision": "STOP",
                "arbitrator_independent": True, "isolation_verified": True,
                "frozen_digest": v1_meta["digest"],
            }) + "\n")
        audit_rows = [json.loads(ln) for ln in _read(ev_p).splitlines() if ln.strip()]
        bud = mmm_v2.compute_block_budget(
            "blk-r2b03-rb", audit_rows,
            policy=mmm_v2.DEFAULT_POLICY,
            family_fn=mod.model_family,
        )
        self.assertTrue(bud.get("arbitration_hard_stopped"), "v1 ARBITRATION STOP must survive post-flush interrupt rollback + abort! %r" % (bud,))
        self.assertEqual(bud.get("arbitration_hard_stop_decision"), "STOP")
        # Also verify clean retry of amend-tests + freeze-tests succeeds after prior rollback!
        self.assertEqual(self._cli("amend-tests", "blk-r2b03-rb", "--reason", "retry after rollback").returncode, 0)
        _write(
            os.path.join(wt, "tests", "test_calc.py"),
            "import unittest\nfrom src.calc import mul\n\nclass T(unittest.TestCase):\n"
            "    def test_mul(self):\n        self.assertEqual(mul(2, 3), 6)\n"
            "    def test_zero(self):\n        self.assertEqual(mul(0, 5), 99)\n"
            "    def test_neg(self):\n        self.assertEqual(mul(-1, 5), -55)\n",
        )
        self.assertEqual(self._cli("red-check", "blk-r2b03-rb", "--verify-red-on", base_sha, "--", sys.executable, "-m", "unittest", "discover", "-s", "tests").returncode, 0)
        p_retry = self._cli("freeze-tests", "blk-r2b03-rb", "--test-writer-model", "claude-sonnet-5-5")
        self.assertEqual(p_retry.returncode, 0, p_retry.stdout + "\n" + p_retry.stderr)
        self.assertEqual(json.loads(_read(os.path.join(bd, "frozen-meta.json"))).get("version"), 2)

    def test_r2_b04_b05_sync_preflight_blocks_nested_reverse_link_and_symlink_tree(self):
        repo_root = os.path.abspath(os.path.join(SCRIPTS_DIR, "..", "..", ".."))
        sync_ps1 = os.path.join(repo_root, "sync.ps1")
        sync_sh = os.path.join(repo_root, "sync.sh")
        if not (os.path.isfile(sync_ps1) and os.path.isfile(sync_sh)):
            self.skipTest("sync.ps1/sync.sh only exist in source repo checkout (not installed skill dir)")
        ps_txt = _read(sync_ps1)
        sh_txt = _read(sync_sh)
        # Verify nested-overlap preflight, post-link verification, symlink-tree guard, and repo backup before pull-local
        for marker in ("Test-PathOverlap", "Resolve-FullPhysicalPath", "Assert-NoSymlinksInTree", "multi-model-mode-repo-pull"):
            self.assertIn(marker, ps_txt)
        for marker in ("def overlaps(", "verify_post_link", "assert_no_symlinks_in_tree", "multi-model-mode-repo-pull"):
            self.assertIn(marker, sh_txt)
        # Exercise sync.sh's exact preflight overlap check in Python against a nested reverse link!
        td = tempfile.mkdtemp(prefix="mmm-r2b04-sync-")
        try:
            agents_dir = os.path.join(td, "agents_root")
            nested_real = os.path.join(agents_dir, "skills", "multi-model-mode")
            os.makedirs(nested_real)
            local_parent = os.path.join(td, "local_parent")
            os.makedirs(local_parent)
            local_link = os.path.join(local_parent, "multi-model-mode")
            if os.name == "nt":
                subprocess.run(["cmd", "/c", "mklink", "/J", local_link, nested_real], check=True, capture_output=True)
            else:
                os.symlink(nested_real, local_link)
            rl = os.path.realpath(local_link)
            ra = os.path.realpath(agents_dir)
            self.assertTrue(rl == ra or rl.startswith(ra + os.sep) or ra.startswith(rl + os.sep))
            if os.name == "nt":
                os.rmdir(local_link)
        finally:
            _rmtree(td)


class TestOrcaDispatchAttributionAndHelp(unittest.TestCase):
    """End-to-end tests for `--orca-dispatch` cross-verification and top-level `--help` accuracy."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mmm-orca-disp-")
        self.root = self.tmp.name
        self.repo = os.path.join(self.root, "repo")
        self.coord = os.path.join(self.root, "coord")
        self.wt_root = os.path.join(self.root, "wt")
        self.home = os.path.join(self.root, "home")
        self.ui = os.path.join(self.root, "ui")
        self.disp_db = os.path.join(self.root, "dispatches.json")
        for d in (self.repo, self.coord, self.wt_root, self.home, self.ui):
            os.makedirs(d, exist_ok=True)
        _git(self.repo, "init", "-b", "main")
        _git(self.repo, "config", "user.name", "mmm-test")
        _git(self.repo, "config", "user.email", "mmm-test@example.com")
        hooks = os.path.join(self.root, "hooks")
        os.makedirs(hooks, exist_ok=True)
        _git(self.repo, "config", "core.hooksPath", hooks)
        _write(os.path.join(self.repo, "src", "calc.py"), "def mul(a, b):\n    return a * b\n")
        _write(os.path.join(self.repo, "tests", "test_calc.py"),
               "import unittest\nfrom src.calc import mul\n\nclass T(unittest.TestCase):\n"
               "    def test_mul(self):\n        self.assertEqual(mul(2, 3), 6)\n")
        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-m", "init")
        sha0 = _git(self.repo, "rev-parse", "HEAD")
        _git(self.repo, "branch", "integration")
        _git(self.repo, "config", "mmm.coordDir", self.coord.replace("\\", "/"))
        _write(os.path.join(self.coord, "project.json"), json.dumps({
            "gate_commands": [[sys.executable, "-m", "unittest", "discover", "-s", "tests"]],
            "test_globs": ["tests/**/*.py"],
            "clone_dirs": [],
            "wt_root": self.wt_root,
            "coordinator_model": "gemini-4-neon",
        }, indent=2) + "\n")
        _write(os.path.join(self.coord, "baseline.json"), json.dumps({
            "sha": sha0, "collected": 1, "xfail_max": 0, "skipped_max": 0,
            "vitest_files_min": 0, "vitest_tests_min": 0,
        }) + "\n")
        _write(self.disp_db, "{}\n")
        orca_body = (
            "import json, os, sys\n"
            "args = sys.argv[1:]\n"
            "db_path = %r\n"
            "if 'worker-show' in args and '--dispatch' in args:\n"
            "    did = args[args.index('--dispatch') + 1]\n"
            "    db = json.load(open(db_path, encoding='utf-8'))\n"
            "    if did in db:\n"
            "        print(json.dumps({'ok': True, 'result': db[did]}))\n"
            "        sys.exit(0)\n"
            "    print(json.dumps({'ok': False, 'error': {'code': 'not_found'}}))\n"
            "    sys.exit(1)\n"
            "print(json.dumps({'ok': False}))\n"
            "sys.exit(1)\n"
        ) % (self.disp_db,)
        self.orca_bin = _make_cmd_shim(self.root, "fake-orca", orca_body)
        self.env = _isolated_env(
            self.home, self.ui,
            extra={"MMM_COORD_OWNER": "coord-disp", "MMM_ORCA_BIN": self.orca_bin},
        )
        self.assertEqual(self._cli("lock", "coord-disp").returncode, 0)

    def tearDown(self):
        _rmtree(self.root)
        self.tmp.cleanup()

    def _cli(self, *args):
        return _run([sys.executable, "-X", "utf8", "-I", MMM_BLOCK_PATH, *args], cwd=self.repo, env=self.env)

    def _set_dispatches(self, mapping):
        _write(self.disp_db, json.dumps(mapping, indent=2) + "\n")

    def _prep_red(self, blk, risk="high"):
        self.assertEqual(self._cli("new", blk, "--branch", "feat/" + blk, "--base", "integration", "--risk", risk).returncode, 0)
        wt = os.path.join(self.wt_root, "feat", blk)
        _write(os.path.join(self.coord, "blocks", blk, "allowed.txt"), "src/calc.py\ntests/test_calc.py\n")
        _write(
            os.path.join(wt, "tests", "test_calc.py"),
            "import unittest\nfrom src.calc import mul\n\nclass T(unittest.TestCase):\n"
            "    def test_mul(self):\n        self.assertEqual(mul(2, 3), 6)\n"
            "    def test_zero(self):\n        self.assertEqual(mul(0, 5), 99)\n",
        )
        p_red = self._cli("red-check", blk, "--", sys.executable, "-m", "unittest", "discover", "-s", "tests")
        self.assertEqual(p_red.returncode, 0, p_red.stdout + "\n" + p_red.stderr)
        return wt

    def test_orca_dispatch_verifies_model_worktree_and_records_audit_for_freeze_and_commit(self):
        wt = self._prep_red("blk-od-ok", risk="high")
        self._set_dispatches({
            "disp-tw-claude-1": {
                "dispatch": {"id": "disp-tw-claude-1", "agent": "antigravity", "model": "claude-sonnet-5-5", "worktreePath": wt},
            },
            "disp-wr-codex-1": {
                "dispatchId": "disp-wr-codex-1", "agent": "codex", "model": "gpt-6.2-sol", "worktree": {"path": wt},
            },
        })
        # Dispatch-only freeze-tests auto-adopts verified Orca model!
        p_frz = self._cli("freeze-tests", "blk-od-ok", "--orca-dispatch", "disp-tw-claude-1")
        self.assertEqual(p_frz.returncode, 0, p_frz.stdout + "\n" + p_frz.stderr)
        meta = json.loads(_read(os.path.join(self.coord, "blocks", "blk-od-ok", "frozen-meta.json")))
        self.assertEqual(meta.get("test_writer_model"), "claude-sonnet-5-5")
        self.assertEqual(meta.get("test_writer_source"), "orca_dispatch_verified")
        self.assertEqual(meta.get("orca_dispatch_id"), "disp-tw-claude-1")
        self.assertIs(meta.get("orca_dispatch_verified"), True)

        # Commit with BOTH --writer-model AND matching --orca-dispatch succeeds and passes gate --full!
        _write(os.path.join(wt, "src", "calc.py"), "def mul(a, b):\n    return 99 if a == 0 else a * b\n")
        p_com = self._cli(
            "commit", "blk-od-ok", "--writer-model", "gpt-6.2-sol", "--orca-dispatch", "disp-wr-codex-1",
            "-m", "verified orca impl", "--author", AUTHOR,
        )
        self.assertEqual(p_com.returncode, 0, p_com.stdout + "\n" + p_com.stderr)
        evs = [json.loads(ln) for ln in _read(os.path.join(self.coord, "events.jsonl")).splitlines() if ln.strip()]
        com_ev = [e for e in evs if e.get("block") == "blk-od-ok" and e.get("event") == "commit"][-1]
        self.assertEqual(com_ev.get("coordinator_model"), "gpt-6.2-sol")
        self.assertEqual(com_ev.get("coordinator_model_source"), "orca_dispatch_verified")
        self.assertEqual(com_ev.get("orca_dispatch_id"), "disp-wr-codex-1")
        self.assertIs(com_ev.get("orca_dispatch_verified"), True)
        sha = _git(wt, "rev-parse", "HEAD")
        self.assertEqual(self._cli("gate", "blk-od-ok", sha, "--full").returncode, 0)

    def test_orca_dispatch_rejects_model_mismatch_lying_claim(self):
        wt = self._prep_red("blk-od-lie", risk="high")
        self._set_dispatches({
            "disp-codex-real": {
                "dispatchId": "disp-codex-real", "agent": "codex", "model": "gpt-6.2-sol", "worktreePath": wt,
            },
        })
        self.assertEqual(self._cli("freeze-tests", "blk-od-lie", "--test-writer-model", "claude-sonnet-5-5").returncode, 0)
        _write(os.path.join(wt, "src", "calc.py"), "def mul(a, b):\n    return 99 if a == 0 else a * b\n")
        # Caller lies that a codex/gpt-6.2-sol dispatch was gemini-4-neon -> MUST HARD REJECT!
        p_lie = self._cli(
            "commit", "blk-od-lie", "--writer-model", "gemini-4-neon", "--orca-dispatch", "disp-codex-real",
            "-m", "lying model", "--author", AUTHOR,
        )
        self.assertNotEqual(p_lie.returncode, 0, "model mismatch against Orca dispatch must be rejected!")
        self.assertIn("不一致", p_lie.stderr)
        self.assertNotIn("Traceback", p_lie.stderr)

    def test_orca_dispatch_rejects_agent_family_mismatch_when_model_absent(self):
        wt = self._prep_red("blk-od-fam", risk="normal")
        self._set_dispatches({
            "disp-codex-nomodel": {
                "dispatchId": "disp-codex-nomodel", "agent": "codex", "worktreeId": "repo1::" + wt,
            },
        })
        self.assertEqual(self._cli("freeze-tests", "blk-od-fam", "--test-writer-model", "claude-sonnet-5-5").returncode, 0)
        _write(os.path.join(wt, "src", "calc.py"), "def mul(a, b):\n    return 99 if a == 0 else a * b\n")
        # Omitting --writer-model when Orca lacks model -> rejected
        p_nom = self._cli("commit", "blk-od-fam", "--orca-dispatch", "disp-codex-nomodel", "-m", "no model", "--author", AUTHOR)
        self.assertNotEqual(p_nom.returncode, 0)
        # Claiming gemini-4-neon on a codex agent -> rejected by agent-family binding!
        p_bad = self._cli(
            "commit", "blk-od-fam", "--writer-model", "gemini-4-neon", "--orca-dispatch", "disp-codex-nomodel",
            "-m", "wrong family", "--author", AUTHOR,
        )
        self.assertNotEqual(p_bad.returncode, 0, "claiming gemini for codex agent must be rejected!")
        self.assertIn("矛盾", p_bad.stderr)
        # Claiming gpt-6.2-sol on codex agent -> succeeds!
        p_ok = self._cli(
            "commit", "blk-od-fam", "--writer-model", "gpt-6.2-sol", "--orca-dispatch", "disp-codex-nomodel",
            "-m", "matching family", "--author", AUTHOR,
        )
        self.assertEqual(p_ok.returncode, 0, p_ok.stdout + "\n" + p_ok.stderr)

    def test_orca_dispatch_rejects_worktree_mismatch(self):
        wt = self._prep_red("blk-od-wt", risk="high")
        other_wt = os.path.join(self.root, "other-wt")
        os.makedirs(other_wt, exist_ok=True)
        self._set_dispatches({
            "disp-other-wt": {
                "dispatchId": "disp-other-wt", "agent": "antigravity", "model": "claude-sonnet-5-5", "worktreePath": other_wt,
            },
        })
        p_bad = self._cli("freeze-tests", "blk-od-wt", "--orca-dispatch", "disp-other-wt")
        self.assertNotEqual(p_bad.returncode, 0, "worktree mismatch must be rejected!")
        self.assertIn("工作树", p_bad.stderr)

    def test_orca_dispatch_rejects_cross_block_replay(self):
        wt1 = self._prep_red("blk-od-r1", risk="normal")
        wt2 = self._prep_red("blk-od-r2", risk="normal")
        self._set_dispatches({
            "disp-shared-1": {
                "dispatchId": "disp-shared-1", "agent": "antigravity", "model": "claude-sonnet-5-5", "worktreePath": wt1,
            },
        })
        self.assertEqual(self._cli("freeze-tests", "blk-od-r1", "--orca-dispatch", "disp-shared-1").returncode, 0)
        # Even if dispatch DB were mutated to point to wt2, cross-block replay in audit log MUST reject!
        self._set_dispatches({
            "disp-shared-1": {
                "dispatchId": "disp-shared-1", "agent": "antigravity", "model": "claude-sonnet-5-5", "worktreePath": wt2,
            },
        })
        p_rep = self._cli("freeze-tests", "blk-od-r2", "--orca-dispatch", "disp-shared-1")
        self.assertNotEqual(p_rep.returncode, 0, "cross-block Orca dispatch replay must be rejected!")
        self.assertIn("拒绝复用", p_rep.stderr)

    def test_orca_dispatch_mutually_exclusive_with_coordinator_direct_and_spawned_runner(self):
        wt = self._prep_red("blk-od-mutex", risk="high")
        self._set_dispatches({
            "disp-m1": {
                "dispatchId": "disp-m1", "agent": "antigravity", "model": "claude-sonnet-5-5", "worktreePath": wt,
            },
        })
        p_frz_both = self._cli("freeze-tests", "blk-od-mutex", "--coordinator-direct", "--orca-dispatch", "disp-m1")
        self.assertNotEqual(p_frz_both.returncode, 0)
        self.assertIn("互斥", p_frz_both.stderr)

        self.assertEqual(self._cli("freeze-tests", "blk-od-mutex", "--orca-dispatch", "disp-m1").returncode, 0)
        _write(os.path.join(wt, "src", "calc.py"), "def mul(a, b):\n    return 99 if a == 0 else a * b\n")
        p_com_both = self._cli(
            "commit", "blk-od-mutex", "--coordinator-direct", "--orca-dispatch", "disp-m1",
            "-m", "mutex", "--author", AUTHOR,
        )
        self.assertNotEqual(p_com_both.returncode, 0)
        self.assertIn("互斥", p_com_both.stderr)

    def test_top_level_help_lists_new_attribution_flags_and_orca_oauth_quota(self):
        p = self._cli("--help")
        self.assertEqual(p.returncode, 0, p.stdout + "\n" + p.stderr)
        out = p.stdout or ""
        for token in (
            "--test-writer-model",
            "--writer-model",
            "--coordinator-direct",
            "--orca-dispatch",
            "Orca 原生 OAuth",
            "codex --sandbox read-only",
        ):
            self.assertIn(token, out, "top-level --help missing %r" % (token,))

    def test_b01_normal_risk_rejects_v1_unpaired_exit_bypass(self):
        wt = self._prep_red("blk-od-v1", risk="normal")
        ev_p = os.path.join(self.coord, "events.jsonl")
        # Legacy v1 test-writer exit without run_id/spawn/cwd MUST NOT bypass freeze-tests on risk=normal!
        with open(ev_p, "a", encoding="utf-8", newline="\n") as ef:
            ef.write(json.dumps({
                "t": "2020-01-01 00:00:00", "event": "exit", "block": "blk-od-v1",
                "role": "test-writer", "model": "claude-sonnet-5-5", "rc": 0,
            }) + "\n")
        p_frz = self._cli("freeze-tests", "blk-od-v1")
        self.assertNotEqual(p_frz.returncode, 0, "v1 unpaired test-writer exit must NOT bypass normal-risk freeze-tests!")
        self.assertEqual(self._cli("freeze-tests", "blk-od-v1", "--test-writer-model", "claude-sonnet-5-5").returncode, 0)

        # Legacy v1 writer exit without run_id/spawn/cwd MUST NOT bypass commit on risk=normal!
        with open(ev_p, "a", encoding="utf-8", newline="\n") as ef:
            ef.write(json.dumps({
                "t": "2020-01-01 00:01:00", "event": "exit", "block": "blk-od-v1",
                "role": "writer", "model": "gpt-6.2-sol", "rc": 0,
            }) + "\n")
        _write(os.path.join(wt, "src", "calc.py"), "def mul(a, b):\n    return 99 if a == 0 else a * b\n")
        p_com = self._cli("commit", "blk-od-v1", "-m", "v1 bypass", "--author", AUTHOR)
        self.assertNotEqual(p_com.returncode, 0, "v1 unpaired writer exit must NOT bypass normal-risk commit!")

    def test_a01_a02_orca_dispatch_rejects_missing_conflicting_id_and_same_dispatch_model_drift(self):
        wt = self._prep_red("blk-od-a12", risk="high")
        self._set_dispatches({
            "disp-noid": {"agent": "antigravity", "model": "claude-sonnet-5-5", "worktreePath": wt},
            "disp-badtype": {"dispatchId": "disp-badtype", "dispatch": {"id": 12345, "agent": "antigravity", "model": "claude-sonnet-5-5", "worktreePath": wt}},
            "disp-nullid": {"dispatchId": "disp-nullid", "dispatch": {"id": None, "agent": "antigravity", "model": "claude-sonnet-5-5", "worktreePath": wt}},
            "disp-conflict": {
                "dispatchId": "disp-conflict",
                "dispatch": {"id": "disp-other-id", "agent": "antigravity", "model": "claude-sonnet-5-5", "worktreePath": wt},
            },
            "disp-agy-nomodel": {"dispatchId": "disp-agy-nomodel", "agent": "antigravity", "worktreePath": wt},
        })
        # A02: missing dispatch ID, non-string ID, or conflicting top/nested IDs MUST reject!
        p_noid = self._cli("freeze-tests", "blk-od-a12", "--orca-dispatch", "disp-noid")
        self.assertNotEqual(p_noid.returncode, 0)
        self.assertIn("缺少明确", p_noid.stderr)
        p_badt = self._cli("freeze-tests", "blk-od-a12", "--orca-dispatch", "disp-badtype")
        self.assertNotEqual(p_badt.returncode, 0)
        self.assertIn("非法", p_badt.stderr)
        p_nullid = self._cli("freeze-tests", "blk-od-a12", "--orca-dispatch", "disp-nullid")
        self.assertNotEqual(p_nullid.returncode, 0)
        self.assertIn("非法", p_nullid.stderr)
        p_conf = self._cli("freeze-tests", "blk-od-a12", "--orca-dispatch", "disp-conflict")
        self.assertNotEqual(p_conf.returncode, 0)
        self.assertIn("冲突", p_conf.stderr)

        # A01: agent_family-only verification records verification_level and blocks reusing same dispatch under another model!
        p_frz = self._cli("freeze-tests", "blk-od-a12", "--test-writer-model", "claude-sonnet-5-5", "--orca-dispatch", "disp-agy-nomodel")
        self.assertEqual(p_frz.returncode, 0, p_frz.stdout + "\n" + p_frz.stderr)
        meta = json.loads(_read(os.path.join(self.coord, "blocks", "blk-od-a12", "frozen-meta.json")))
        self.assertEqual(meta.get("orca_dispatch_verification_level"), "agent_family")
        _write(os.path.join(wt, "src", "calc.py"), "def mul(a, b):\n    return 99 if a == 0 else a * b\n")
        p_drift = self._cli(
            "commit", "blk-od-a12", "--writer-model", "gemini-4-neon", "--orca-dispatch", "disp-agy-nomodel",
            "-m", "drift model", "--author", AUTHOR,
        )
        self.assertNotEqual(p_drift.returncode, 0, "same dispatch ID must NOT be relabeled to a different model!")
        self.assertIn("禁止改标", p_drift.stderr)

        # Verify concurrent freeze-tests on the same block/dispatch are serialized by exclusive coord lock!
        wt_c = self._prep_red("blk-od-conc", risk="high")
        self._set_dispatches({
            "disp-conc-1": {"dispatchId": "disp-conc-1", "agent": "antigravity", "worktreePath": wt_c},
        })
        cmd1 = [sys.executable, "-X", "utf8", "-I", MMM_BLOCK_PATH, "freeze-tests", "blk-od-conc",
                "--test-writer-model", "claude-sonnet-5-5", "--orca-dispatch", "disp-conc-1"]
        cmd2 = [sys.executable, "-X", "utf8", "-I", MMM_BLOCK_PATH, "freeze-tests", "blk-od-conc",
                "--test-writer-model", "gemini-4-neon", "--orca-dispatch", "disp-conc-1"]
        p1 = subprocess.Popen(cmd1, cwd=self.repo, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
        p2 = subprocess.Popen(cmd2, cwd=self.repo, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
        o1, e1 = p1.communicate(timeout=30)
        o2, e2 = p2.communicate(timeout=30)
        self.assertEqual(sorted([p1.returncode == 0, p2.returncode == 0]), [False, True],
                         "exclusive lock must let exactly one concurrent freeze-tests win: rc=(%s,%s)\n1:%s\n2:%s" % (p1.returncode, p2.returncode, e1, e2))

    def test_real_orca_14_full_worker_show_nested_schema_and_worker_id_conflict(self):
        wt = self._prep_red("blk-od-real14", risk="high")
        # Exact sanitized Orca 1.4.319 `worker-show --environment local --dispatch <id> --json --full` structure:
        # model lives 4 levels deep under worker.startOptions.launch.effective AND under projection.provider,
        # while terminalResource.id ("wtr_...") must NOT be mistaken for a conflicting dispatch ID!
        self._set_dispatches({
            "ctx_real_tw_1": {
                "dispatch": {"id": "ctx_real_tw_1", "runId": "run_demo", "status": "dispatched"},
                "worker": {
                    "dispatchId": "ctx_real_tw_1",
                    "state": "ready",
                    "worktreeId": "repo-uuid-1::" + wt,
                    "startOptions": {
                        "worktree": "path:" + wt,
                        "resolvedWorktreeId": "repo-uuid-1::" + wt,
                        "agent": "antigravity",
                        "launch": {
                            "requested": {"agent": "antigravity", "model": "claude-sonnet-5-5", "effort": "medium"},
                            "effective": {"agent": "antigravity", "model": "claude-sonnet-5-5", "effort": "medium"},
                        },
                    },
                },
                "projection": {
                    "id": "ctx_real_tw_1",
                    "dispatchId": "ctx_real_tw_1",
                    "provider": {"id": "antigravity", "model": "claude-sonnet-5-5"},
                    "workspace": {"id": "repo-uuid-1::" + wt, "kind": "folder_or_worktree"},
                    "resource": {"id": "wtr_ignored_resource_id", "ownerDispatchId": "ctx_real_tw_1"},
                },
                "terminalResource": {"id": "wtr_ignored_resource_id", "worktreeId": "repo-uuid-1::" + wt},
            },
            "ctx_worker_id_mismatch": {
                "dispatch": {"id": "ctx_worker_id_mismatch"},
                "worker": {
                    "dispatchId": "ctx_evil_other",
                    "worktreeId": "repo-uuid-1::" + wt,
                    "startOptions": {"launch": {"effective": {"agent": "antigravity", "model": "claude-sonnet-5-5"}}},
                },
            },
            "ctx_real_wr_codex": {
                "dispatch": {"id": "ctx_real_wr_codex"},
                "worker": {
                    "dispatchId": "ctx_real_wr_codex",
                    "worktreeId": "repo-uuid-1::" + wt,
                    "startOptions": {
                        "agent": "codex",
                        "launch": {"effective": {"agent": "codex", "model": "gpt-6.2-sol", "effort": "high"}},
                    },
                },
                "projection": {
                    "id": "ctx_real_wr_codex",
                    "dispatchId": "ctx_real_wr_codex",
                    "provider": {"id": "codex", "model": "gpt-6.2-sol"},
                    "workspace": {"id": "repo-uuid-1::" + wt},
                },
            },
        })
        # Conflicting worker.dispatchId MUST be rejected!
        p_bad = self._cli("freeze-tests", "blk-od-real14", "--orca-dispatch", "ctx_worker_id_mismatch")
        self.assertNotEqual(p_bad.returncode, 0, "mismatched result.worker.dispatchId must be rejected!")
        self.assertIn("冲突", p_bad.stderr)

        # Full Orca 1.4.319 nested payload extracts model="claude-sonnet-5-5" at verification_level="model"!
        p_frz = self._cli("freeze-tests", "blk-od-real14", "--orca-dispatch", "ctx_real_tw_1")
        self.assertEqual(p_frz.returncode, 0, p_frz.stdout + "\n" + p_frz.stderr)
        meta = json.loads(_read(os.path.join(self.coord, "blocks", "blk-od-real14", "frozen-meta.json")))
        self.assertEqual(meta.get("test_writer_model"), "claude-sonnet-5-5")
        self.assertEqual(meta.get("orca_dispatch_verification_level"), "model")
        self.assertEqual(meta.get("orca_dispatch_agent"), "antigravity")

        # Full Orca 1.4.319 codex payload catches lying --writer-model and accepts truthful model!
        _write(os.path.join(wt, "src", "calc.py"), "def mul(a, b):\n    return 99 if a == 0 else a * b\n")
        p_lie = self._cli(
            "commit", "blk-od-real14", "--writer-model", "gemini-4-neon", "--orca-dispatch", "ctx_real_wr_codex",
            "-m", "lying", "--author", AUTHOR,
        )
        self.assertNotEqual(p_lie.returncode, 0, "must reject lying gemini claim against real Orca 1.4 codex effective model!")
        p_ok = self._cli(
            "commit", "blk-od-real14", "--orca-dispatch", "ctx_real_wr_codex",
            "-m", "real orca 1.4 codex impl", "--author", AUTHOR,
        )
        self.assertEqual(p_ok.returncode, 0, p_ok.stdout + "\n" + p_ok.stderr)


if __name__ == "__main__":
    unittest.main()
