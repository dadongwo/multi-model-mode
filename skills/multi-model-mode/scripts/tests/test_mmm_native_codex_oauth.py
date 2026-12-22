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
rec = {
    "argv": sys.argv[1:],
    "codex_home": home,
    "has_config": bool(home and os.path.isfile(os.path.join(home, "config.toml"))),
    "config_toml": open(os.path.join(home, "config.toml"), encoding="utf-8").read() if (home and os.path.isfile(os.path.join(home, "config.toml"))) else None,
    "has_auth_json": bool(home and os.path.isfile(os.path.join(home, "auth.json"))),
    "mmm_codex_api_key_in_env": ("MMM_CODEX_API_KEY" in os.environ),
}
os.makedirs(os.path.dirname(CAP), exist_ok=True)
with open(CAP, "w", encoding="utf-8") as fh:
    json.dump(rec, fh)
if "-o" in sys.argv:
    out_p = sys.argv[sys.argv.index("-o") + 1]
    with open(out_p, "w", encoding="utf-8") as fh:
        fh.write("NATIVE_OAUTH_WRITER_DONE\n")
os.makedirs("src", exist_ok=True)
with open(os.path.join("src", "oauth_made.py"), "w", encoding="utf-8") as fh:
    fh.write("OK = True\n")
sys.stdout.write(json.dumps({"type": "thread.started", "thread_id": "t-oauth"}) + "\n")
sys.stdout.write(json.dumps({"type": "item.completed", "item": {"id": "m1", "type": "agent_message", "text": "NATIVE_OAUTH_WRITER_DONE"}}) + "\n")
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

    def test_exec_writer_and_run_writer_use_native_oauth_without_api_key_and_pi_grok_only_reviewer_fails_closed(self):
        # 1) mmm-block exec --role writer --model gpt-6.2-sol succeeds with ZERO API key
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
        self.assertTrue(cap["has_config"])
        self.assertIn('model_provider = "openai"', cap["config_toml"])
        self.assertTrue(cap["has_auth_json"])
        self.assertFalse(cap["mmm_codex_api_key_in_env"])
        self.assertFalse(os.path.exists(cap["codex_home"]), "isolated CODEX_HOME must be removed after exec")
        self.assertIn("NATIVE_OAUTH_WRITER_DONE", _read(out_p))
        self.assertNotIn(FAKE_JWT, _read(os.path.join(self.root, "exec-out", "exec-events.jsonl")))

        # 2) mmm-block run --role writer works AND run --role reviewer (gpt) fails closed cleanly when pi is grok-only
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
        def cli(*a):
            return _run([sys.executable, "-X", "utf8", "-I", MMM_BLOCK_PATH, *a], cwd=repo, env=run_env)

        self.assertEqual(cli("lock", "coord-oauth").returncode, 0)
        self.assertEqual(cli("new", "blk-oauth", "--branch", "feat/blk-oauth", "--base", "integration").returncode, 0)
        self.assertEqual(cli("no-tdd", "blk-oauth", "--reason", "oauth e2e").returncode, 0)
        _write(os.path.join(coord, "blocks", "blk-oauth", "allowed.txt"), "src/*\nREADME.md\n")
        os.unlink(self.cap_path)

        p_wr = cli("run", "blk-oauth", "--role", "writer", "--model", "gpt-6.2-sol",
                   "--prompt-file", pf, "--out", os.path.join(coord, "blocks", "blk-oauth", "wr.md"))
        self.assertEqual(p_wr.returncode, 0, p_wr.stdout + "\n" + p_wr.stderr)
        cap2 = json.loads(_read(self.cap_path))
        self.assertTrue(cap2["has_auth_json"])
        self.assertFalse(cap2["mmm_codex_api_key_in_env"])
        self.assertFalse(os.path.exists(cap2["codex_home"]))

        # GPT reviewer when pi only has grok-pool (on a cross-family block written by gemini-4-neon) -> rc=7 with clear Grok-only guidance
        self.assertEqual(cli("new", "blk-rev-only", "--branch", "feat/blk-rev-only", "--base", "integration").returncode, 0)
        self.assertEqual(cli("no-tdd", "blk-rev-only", "--reason", "grok-only pi check").returncode, 0)
        self.assertEqual(cli("note", "blk-rev-only", "writer_model=gemini-4-neon").returncode, 0)
        p_rev = cli("run", "blk-rev-only", "--role", "reviewer", "--model", "gpt-6.3-astra",
                    "--prompt-file", pf, "--out", os.path.join(coord, "blocks", "blk-rev-only", "rev.md"))
        self.assertEqual(p_rev.returncode, 7, p_rev.stdout + "\n" + p_rev.stderr)
        self.assertIn("grok-4.7", p_rev.stderr)

        # Standalone exec GPT reviewer when pi only has grok-pool -> rc=7 with clear Grok-only guidance
        p_ex_rev = _run(
            [sys.executable, "-X", "utf8", "-I", MMM_BLOCK_PATH, "exec",
             "--role", "reviewer", "--model", "gpt-6.3-astra",
             "--cwd", ws, "--prompt-file", pf, "--out", os.path.join(self.root, "exec-out", "rev.md")],
            cwd=ws, env=env,
        )
        self.assertEqual(p_ex_rev.returncode, 7, p_ex_rev.stdout + "\n" + p_ex_rev.stderr)
        self.assertIn("grok-4.7", p_ex_rev.stderr)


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


if __name__ == "__main__":
    unittest.main()
