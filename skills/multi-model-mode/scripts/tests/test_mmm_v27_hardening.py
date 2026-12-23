# -*- coding: utf-8 -*-
"""TDD red suite for Multi-Model Mode v2.7.0 hardening & reliability overhaul.

Covers all 4 workstreams from v27-design-spec.md + Stage-2 gpt-6.3-astra debate:
  1. Codex gateway dynamic resolution, credential-to-destination binding & version check
  2. mmm_quota.py three-provider fixes (AGY JSON/disabled/deadline, Codex API_KEY, Grok stale/overload)
  3. Security & audit integrity (structured arbitration decisions, merge/done latches,
     block-owned full gates, high-risk no-tdd hard ban, platform-aware select_arbitrator,
     unified cli_rc exit auditing)
  4. Orca hygiene & test isolation (ORCA_CLI_COMMAND, MMM_TEST_MODE, lazy auto watch dir,
     _rebind_watch_key safety, emit_orphan_abort guard, diagnostic_summary)

100% offline: temp dirs, fake shims, mocked SQLite/JSON/fetchers.
Zero real LAN IPs, zero real API keys, zero live Orca/network/host state mutation.
"""
import hashlib
import importlib.machinery
import importlib.util
import inspect
import itertools
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from unittest import mock

SCRIPTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import mmm_orca  # noqa: E402
import mmm_quota  # noqa: E402
import mmm_v2  # noqa: E402

MMM_BLOCK_PATH = os.path.join(SCRIPTS_DIR, "mmm-block")
AUTHOR = "Tester <tester@example.test>"

# Synthetic addresses & dummy credentials constructed without raw private literals
SYNTH_LAN_IP = ".".join(("192", "168", "10", "20"))
SYNTH_LAN_IP_2 = ".".join(("10", "0", "0", "5"))
SYNTH_LINK_LOCAL_IP = ".".join(("169", "254", "1", "2"))
SYNTH_DOC_IP = ".".join(("192", "0", "2", "10"))
DUMMY_CODEX_KEY = "agt_codex_" + "dummy_test_key_0000000000"
DUMMY_CODEX_KEY_2 = "agt_codex_" + "explicit_override_key_11111"
DUMMY_ADMIN_KEY = "adm_sc_" + "dummy_admin_key_000000"

_COUNTER = itertools.count(1)
_CACHED_MMM_BLOCK = None


def _load_mmm_block():
    global _CACHED_MMM_BLOCK
    if _CACHED_MMM_BLOCK is None:
        loader = importlib.machinery.SourceFileLoader("mmm_block_v27_sut", MMM_BLOCK_PATH)
        spec = importlib.util.spec_from_loader(loader.name, loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        _CACHED_MMM_BLOCK = mod
    return _CACHED_MMM_BLOCK


def _show(proc):
    return "rc=%s\nSTDOUT:\n%s\nSTDERR:\n%s" % (
        proc.returncode, proc.stdout or "", proc.stderr or ""
    )


def _text(proc):
    return (proc.stdout or "") + "\n" + (proc.stderr or "")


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
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def _run(args, cwd, env=None, timeout=180):
    return subprocess.run(
        args, cwd=cwd, env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout,
    )


def _git(repo, *args, timeout=60):
    proc = _run(["git", *args], cwd=repo, timeout=timeout)
    if proc.returncode != 0:
        raise AssertionError("git %s failed\n%s" % (" ".join(args), _show(proc)))
    return (proc.stdout or "").strip()


def _read_events(path):
    rows = []
    if not os.path.isfile(path):
        return rows
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if line.startswith("{"):
                rows.append(json.loads(line))
    return rows


def _worktree_for_branch(repo, branch):
    proc = _run(["git", "worktree", "list", "--porcelain"], cwd=repo, timeout=30)
    if proc.returncode != 0:
        raise AssertionError(_show(proc))
    cur = None
    for line in (proc.stdout or "").splitlines():
        if line.startswith("worktree "):
            cur = line[len("worktree "):]
        elif line == "branch refs/heads/" + branch:
            return cur
    raise AssertionError("no worktree for branch %s\n%s" % (branch, proc.stdout))


def _epoch(iso):
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


def _fam(model):
    m = str(model or "").lower()
    if m.startswith("gpt"):
        return "gpt"
    if m.startswith("grok"):
        return "grok"
    if m.startswith("gemini"):
        return "gemini"
    if m.startswith("claude"):
        return "claude"
    return "unknown"


def _audit_rows(events):
    return [("events.jsonl", i + 1, ev) for i, ev in enumerate(events)]


def _make_cmd_wrapper(root, name, py_script):
    """Create a cross-platform test shim (.cmd on Windows, executable sh on POSIX)."""
    py_path = os.path.join(root, name + ".py")
    _write(py_path, py_script)
    if os.name == "nt":
        cmd_path = os.path.join(root, name + ".cmd")
        _write(
            cmd_path,
            '@echo off\r\nset PYTHONUNBUFFERED=1\r\n"%s" -X utf8 -I "%s" %%*\r\nexit /b %%ERRORLEVEL%%\r\n'
            % (sys.executable, py_path),
        )
        return cmd_path
    sh_path = os.path.join(root, name)
    _write(sh_path, '#!/bin/sh\nexec "%s" -X utf8 -I "%s" "$@"\n' % (sys.executable, py_path))
    os.chmod(sh_path, 0o755)
    return sh_path


def _isolated_base_env(ui_dir, extra=None):
    """Build a subprocess env strictly isolated from real Orca UI dir, ambient Pi config, and live secrets."""
    env = dict(os.environ)
    for k in list(env.keys()):
        if k.lower() in (
            "mmm_codex_base_url", "mmm_codex_api_key", "openai_api_key",
            "openai_base_url", "mmm_allow_remote_codex_gateway",
            "mmm_codex_bin", "mmm_strict_codex_version",
            "mmm_orca_ui", "mmm_orca_bin", "orca_cli_command",
            "mmm_sub2api_admin_key", "sub2api_admin_key",
            "mmm_unavailable_families",
            "mmm_pi_gpt_provider", "mmm_pi_grok_provider", "mmm_gpt_writer_runner",
            "pi_coding_agent_dir", "pi_agent_dir", "pi_models_path", "pi_config_dir",
        ):
            env.pop(k, None)
    env["MMM_ORCA_UI_DIR"] = ui_dir
    env["MMM_TEST_MODE"] = "1"
    env["MMM_ORCA_UI"] = "off"
    env["MMM_NO_WIN_REG_KEY"] = "1"
    if extra:
        env.update(extra)
    return env


# --------------------------------------------------------------------------
# Fake Pi & Codex stubs for behavioral CLI tests
# --------------------------------------------------------------------------
_FAKE_PI_PY = r'''# -*- coding: utf-8 -*-
import hashlib, json, os, sys

mode_file = os.environ.get("MMM_V27_PI_MODE_FILE", "")
mode = open(mode_file, encoding="utf-8").read().strip() if (mode_file and os.path.isfile(mode_file)) else "pass"

def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()

def say(text):
    emit({"type": "message", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}})
    emit({"type": "agent_end", "stopReason": "stop"})

if "-e" in sys.argv and os.environ.get("MMM_RO_GUARD_NONCE"):
    nonce = os.environ["MMM_RO_GUARD_NONCE"]
    idx = sys.argv.index("-e")
    sha = ""
    if idx + 1 < len(sys.argv) and os.path.isfile(sys.argv[idx + 1]):
        sha = hashlib.sha256(open(sys.argv[idx + 1], "rb").read()).hexdigest()
    sys.stderr.write("MMM_RO_GUARD_ACTIVE nonce=%s sha256=%s search=0\n" % (nonce, sha))
    sys.stderr.flush()

if mode == "pass":
    say("Independent review complete.\nVERDICT: PASS\nNo blocking defect remains.\n")
    sys.exit(0)
if mode == "fail_valid":
    say("BLOCKING\ninvariant: add(a,b) must sum a+b\npath: src/app.py:1\nimpact: wrong sum\nVERDICT: FAIL\n")
    sys.exit(0)
if mode == "network_zero":
    emit({"type": "auto_retry_end", "finalError": "Upstream stream disconnected (503 Service Unavailable)"})
    sys.exit(0)
if mode == "arb_overturn":
    say("ARBITRATION: OVERTURN\nRe-checked src/app.py:1; the prior FAIL misread the spec and the code is correct.\n")
    sys.exit(0)
if mode == "arb_uphold":
    say("ARBITRATION: UPHOLD\nThe prior FAIL at src/app.py:1 is valid; author must submit a fix commit.\n")
    sys.exit(0)
if mode == "arb_rework":
    say("ARBITRATION: REWORK\nThe implementation at src/app.py:1 needs rework on a new commit.\n")
    sys.exit(0)
if mode == "arb_approve":
    say("ARBITRATION: APPROVE\nProceed with repair commits on a new SHA to resolve the dispute.\n")
    sys.exit(0)
if mode == "arb_reject":
    say("ARBITRATION: REJECT\nArchitectural invariant violated at src/app.py:1; block must stop and be redesigned.\n")
    sys.exit(0)
if mode == "arb_stop":
    say("ARBITRATION: STOP\nStop this block immediately and escalate to the user.\n")
    sys.exit(0)
if mode == "arb_empty":
    say("")
    sys.exit(0)
sys.stderr.write("unknown fake pi mode: %s\n" % mode)
sys.exit(2)
'''

_FAKE_CODEX_PY = r'''# -*- coding: utf-8 -*-
import json, os, sys

ver = os.environ.get("MMM_V27_FAKE_CODEX_VER", "codex-cli 0.179.0")
marker = os.environ.get("MMM_V27_CODEX_CALLED_FILE", "")
if "--version" in sys.argv or "-V" in sys.argv:
    sys.stdout.write(ver + "\n")
    sys.stdout.flush()
    sys.exit(0)

if marker:
    os.makedirs(os.path.dirname(marker), exist_ok=True)
    with open(marker, "w", encoding="utf-8") as fh:
        json.dump({"argv": sys.argv[1:], "cwd": os.getcwd()}, fh)

sys.stdout.write(json.dumps({
    "type": "item.completed",
    "item": {"id": "item_1", "type": "agent_message", "text": "FAKE_CODEX_OK"}
}) + "\n")
sys.stdout.write(json.dumps({"type": "turn.completed"}) + "\n")
sys.stdout.flush()
sys.exit(0)
'''


# ==========================================================================
# Workstream 1: Codex Gateway, Credential-Host Binding & Version Check
# ==========================================================================
class CodexGatewayAndVersionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mmm-v27-ws1-")
        self.root = self.tmp.name
        self.ui_dir = os.path.join(self.root, "ui")
        os.makedirs(self.ui_dir, exist_ok=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_resolve_codex_gateway_empty_env_stays_hermetic(self):
        cfg = mmm_v2.resolve_codex_gateway_config(mmm_v2.DEFAULT_POLICY, env={})
        self.assertEqual(cfg["base_url"], "http://localhost:60031/v1")
        self.assertIn(cfg.get("base_url_source"), ("policy", "default"))
        self.assertEqual(cfg.get("host_trust"), "loopback")
        self.assertTrue(cfg.get("is_local_or_lan"))

    def test_resolve_codex_gateway_reads_selected_provider_from_codex_config_toml(self):
        fake_home = os.path.join(self.root, "home")
        lan_url = "http://%s:54321/v1" % SYNTH_LAN_IP
        other_url = "http://%s:60031/v1" % SYNTH_LAN_IP_2
        _write(
            os.path.join(fake_home, ".codex", "config.toml"),
            'model_provider = "lan_gateway"\n\n'
            '[model_providers.first_unused]\n'
            'base_url = "%s"\n\n'
            '[model_providers.lan_gateway]\n'
            'base_url = "%s"\n' % (other_url, lan_url),
        )
        env = {"USERPROFILE": fake_home, "HOME": fake_home}
        cfg = mmm_v2.resolve_codex_gateway_config(mmm_v2.DEFAULT_POLICY, env=env)
        self.assertEqual(cfg["base_url"], lan_url)
        self.assertEqual(cfg.get("base_url_source"), "codex_config_toml")
        self.assertEqual(cfg.get("host_trust"), "rfc1918_lan")
        self.assertTrue(cfg.get("is_local_or_lan"))

    def test_resolve_codex_gateway_env_overrides_config_toml(self):
        fake_home = os.path.join(self.root, "home")
        toml_url = "http://%s:54321/v1" % SYNTH_LAN_IP
        env_url = "http://%s:60031/v1" % SYNTH_LAN_IP_2
        _write(
            os.path.join(fake_home, ".codex", "config.toml"),
            'model_provider = "lan_gateway"\n\n'
            '[model_providers.lan_gateway]\n'
            'base_url = "%s"\n' % toml_url,
        )
        env = {"USERPROFILE": fake_home, "HOME": fake_home, "MMM_CODEX_BASE_URL": env_url}
        cfg = mmm_v2.resolve_codex_gateway_config(mmm_v2.DEFAULT_POLICY, env=env)
        self.assertEqual(cfg["base_url"], env_url)
        self.assertEqual(cfg.get("base_url_source"), "env:MMM_CODEX_BASE_URL")

    def test_validate_codex_gateway_url_enforces_strict_host_and_url_hygiene(self):
        self.assertTrue(
            hasattr(mmm_v2, "validate_codex_gateway_url"),
            "mmm_v2.validate_codex_gateway_url not implemented yet",
        )
        validate = mmm_v2.validate_codex_gateway_url

        # Loopback and explicit RFC1918 literals accepted
        loop_info = validate("http://127.0.0.1:60031/v1", env={})
        self.assertEqual(loop_info["host_trust"], "loopback")
        lan_info = validate("http://%s:54321/v1" % SYNTH_LAN_IP, env={})
        self.assertEqual(lan_info["host_trust"], "rfc1918_lan")

        # Malformed / smuggling / dangerous hosts MUST fail closed
        bad_urls = [
            "http://user:pass@127.0.0.1:60031/v1",
            "http://user@127.0.0.1:60031/v1",
            "http://127.0.0.1:60031/v1?foo=bar",
            "http://127.0.0.1:60031/v1#frag",
            "http://0.0.0.0:60031/v1",
            "http://%s/v1" % SYNTH_LINK_LOCAL_IP,
            "http://[::ffff:%s]:60031/v1" % SYNTH_DOC_IP,
            "http://[fe80::1%%25eth0]:60031/v1",
            "ftp://127.0.0.1:60031/v1",
        ]
        for bad in bad_urls:
            with self.subTest(url=bad):
                with self.assertRaises(ValueError):
                    validate(bad, env={"MMM_ALLOW_REMOTE_CODEX_GATEWAY": "1"})

        # Public HTTPS without opt-in -> untrusted; with opt-in -> remote_opt_in
        pub_https = "https://gateway.example.test/v1"
        no_opt = validate(pub_https, env={})
        self.assertEqual(no_opt["host_trust"], "untrusted")
        with_opt = validate(pub_https, env={"MMM_ALLOW_REMOTE_CODEX_GATEWAY": "1"})
        self.assertEqual(with_opt["host_trust"], "remote_opt_in")

        # Public cleartext HTTP MUST stay untrusted / rejected even with opt-in
        pub_http = "http://gateway.example.test/v1"
        try:
            res_http = validate(pub_http, env={"MMM_ALLOW_REMOTE_CODEX_GATEWAY": "1"})
            self.assertEqual(res_http["host_trust"], "untrusted")
        except ValueError:
            pass

    def test_credential_binding_rejects_untrusted_and_mismatched_ambient_lan(self):
        self.assertTrue(
            hasattr(mmm_v2, "check_codex_gateway_credential_binding"),
            "mmm_v2.check_codex_gateway_credential_binding not implemented yet",
        )
        check = mmm_v2.check_codex_gateway_credential_binding

        # 1) Public URL without opt-in -> refused even with explicit key
        gw_pub = mmm_v2.resolve_codex_gateway_config(
            mmm_v2.DEFAULT_POLICY, env={"MMM_CODEX_BASE_URL": "https://evil.example.test/v1"}
        )
        ok, err = check(gw_pub, "env:MMM_CODEX_API_KEY", env={})
        self.assertFalse(ok)
        self.assertTrue(err)

        # 2) Ambient auth_json or inherited OPENAI_API_KEY must NOT be sent to an unrelated
        #    MMM_CODEX_BASE_URL RFC1918 LAN target (exfiltration protection)
        gw_env_lan = mmm_v2.resolve_codex_gateway_config(
            mmm_v2.DEFAULT_POLICY, env={"MMM_CODEX_BASE_URL": "http://%s:54321/v1" % SYNTH_LAN_IP}
        )
        ok_amb, _ = check(gw_env_lan, "auth_json", env={})
        self.assertFalse(ok_amb, "ambient auth_json must not exfiltrate to unrelated env LAN URL")
        ok_oai, _ = check(gw_env_lan, "env:OPENAI_API_KEY", env={})
        self.assertFalse(ok_oai, "inherited OPENAI_API_KEY must be treated as implicit like auth_json")

        # Explicit MMM_CODEX_API_KEY authorizes the permitted RFC1918 destination
        ok_exp, _ = check(gw_env_lan, "env:MMM_CODEX_API_KEY", env={})
        self.assertTrue(ok_exp)

        # Matched .codex/config.toml + auth_json pair IS authorized for that same LAN target
        fake_home = os.path.join(self.root, "home_matched")
        lan_url = "http://%s:54321/v1" % SYNTH_LAN_IP
        _write(
            os.path.join(fake_home, ".codex", "config.toml"),
            'model_provider = "lan"\n[model_providers.lan]\nbase_url = "%s"\n' % lan_url,
        )
        gw_toml_lan = mmm_v2.resolve_codex_gateway_config(
            mmm_v2.DEFAULT_POLICY, env={"USERPROFILE": fake_home, "HOME": fake_home}
        )
        ok_pair, _ = check(gw_toml_lan, "auth_json", env={"USERPROFILE": fake_home, "HOME": fake_home})
        self.assertTrue(ok_pair)

    def test_exec_fails_closed_exit_7_on_untrusted_gateway_without_spawning_codex(self):
        codex_shim = _make_cmd_wrapper(self.root, "fake-codex", _FAKE_CODEX_PY)
        called_file = os.path.join(self.root, "codex-was-called.json")
        prompt_file = os.path.join(self.root, "p.md")
        out_file = os.path.join(self.root, "out.md")
        audit_file = os.path.join(self.root, "audit.jsonl")
        work = os.path.join(self.root, "work")
        os.makedirs(work, exist_ok=True)
        _write(prompt_file, "Say hi\n")

        env = _isolated_base_env(self.ui_dir, {
            "MMM_CODEX_BIN": codex_shim,
            "MMM_CODEX_BASE_URL": "https://evil.example.test/v1",
            "MMM_CODEX_API_KEY": DUMMY_CODEX_KEY,
            "MMM_V27_CODEX_CALLED_FILE": called_file,
        })
        proc = _run(
            [sys.executable, MMM_BLOCK_PATH, "exec", "--role", "writer", "--model", "gpt-6.2-sol",
             "--cwd", work, "--prompt-file", prompt_file, "--out", out_file, "--audit-log", audit_file],
            cwd=work, env=env,
        )
        self.assertEqual(proc.returncode, 7, _show(proc))
        self.assertFalse(os.path.exists(called_file), "codex binary must never be spawned for untrusted gateway")
        events = [e for e in _read_events(audit_file) if e.get("event") == "exit"]
        self.assertTrue(events, "untrusted gateway failure must emit an exit audit record")
        self.assertEqual(events[-1].get("reason"), "auth")
        self.assertEqual(events[-1].get("error_subtype"), "untrusted_codex_gateway")
        self.assertNotIn(DUMMY_CODEX_KEY, _text(proc))

    def test_unpriv_runner_env_strips_openai_base_url(self):
        mod = _load_mmm_block()
        saved = os.environ.get("OPENAI_BASE_URL")
        os.environ["OPENAI_BASE_URL"] = "https://hijack.example.test/v1"
        try:
            env = mod.unpriv_runner_env(use_project_cfg=False)
        finally:
            if saved is None:
                os.environ.pop("OPENAI_BASE_URL", None)
            else:
                os.environ["OPENAI_BASE_URL"] = saved
        self.assertNotIn("OPENAI_BASE_URL", env)

    def test_codex_version_fail_fast_below_min_for_astra_in_exec(self):
        codex_shim = _make_cmd_wrapper(self.root, "old-codex", _FAKE_CODEX_PY)
        called_file = os.path.join(self.root, "old-codex-exec-called.json")
        prompt_file = os.path.join(self.root, "p.md")
        out_file = os.path.join(self.root, "out.md")
        audit_file = os.path.join(self.root, "audit.jsonl")
        work = os.path.join(self.root, "work")
        os.makedirs(work, exist_ok=True)
        _write(prompt_file, "Implement change\n")

        env = _isolated_base_env(self.ui_dir, {
            "MMM_CODEX_BIN": codex_shim,
            "MMM_CODEX_API_KEY": DUMMY_CODEX_KEY,
            "MMM_V27_FAKE_CODEX_VER": "codex-cli 0.167.0",
            "MMM_V27_CODEX_CALLED_FILE": called_file,
        })
        proc = _run(
            [sys.executable, MMM_BLOCK_PATH, "exec", "--role", "writer", "--model", "gpt-6.3-astra",
             "--cwd", work, "--prompt-file", prompt_file, "--out", out_file, "--audit-log", audit_file],
            cwd=work, env=env,
        )
        self.assertNotEqual(proc.returncode, 0, "stable codex < 0.177.0 must fail fast for gpt-6.3-astra\n" + _show(proc))
        self.assertNotIn(proc.returncode, (4, 7, 8), "version mismatch must be distinct config error, not quota/auth/network")
        self.assertFalse(os.path.exists(called_file), "codex exec must NOT run when version < 0.177.0")
        self.assertIn("0.177.0", _text(proc))

    def test_codex_version_unknown_warns_by_default_and_fails_strict(self):
        codex_shim = _make_cmd_wrapper(self.root, "weird-codex", _FAKE_CODEX_PY)
        prompt_file = os.path.join(self.root, "p.md")
        work = os.path.join(self.root, "work")
        os.makedirs(work, exist_ok=True)
        _write(prompt_file, "Implement change\n")

        # Default: unknown/malformed version warns and proceeds
        out1 = os.path.join(self.root, "out1.md")
        env1 = _isolated_base_env(self.ui_dir, {
            "MMM_CODEX_BIN": codex_shim,
            "MMM_CODEX_API_KEY": DUMMY_CODEX_KEY,
            "MMM_V27_FAKE_CODEX_VER": "custom-build-unknown",
        })
        p1 = _run(
            [sys.executable, MMM_BLOCK_PATH, "exec", "--role", "writer", "--model", "gpt-6.3-astra",
             "--cwd", work, "--prompt-file", prompt_file, "--out", out1],
            cwd=work, env=env1,
        )
        self.assertEqual(p1.returncode, 0, _show(p1))
        self.assertTrue(
            "version" in (p1.stderr or "").lower() or "版本" in (p1.stderr or ""),
            "expected version warning on stderr when version is unknown:\n" + _show(p1),
        )

        # Strict mode: MMM_STRICT_CODEX_VERSION=1 fails fast before exec
        called_file = os.path.join(self.root, "strict-called.json")
        out2 = os.path.join(self.root, "out2.md")
        env2 = dict(env1)
        env2["MMM_STRICT_CODEX_VERSION"] = "1"
        env2["MMM_V27_CODEX_CALLED_FILE"] = called_file
        p2 = _run(
            [sys.executable, MMM_BLOCK_PATH, "exec", "--role", "writer", "--model", "gpt-6.3-astra",
             "--cwd", work, "--prompt-file", prompt_file, "--out", out2],
            cwd=work, env=env2,
        )
        self.assertNotEqual(p2.returncode, 0, "MMM_STRICT_CODEX_VERSION=1 must fail on unknown version\n" + _show(p2))
        self.assertFalse(os.path.exists(called_file))

    def test_detect_codex_bin_prefers_override_and_safe_npm_vendor_fallback(self):
        mod = _load_mmm_block()
        self.assertTrue(
            hasattr(mmm_v2, "probe_codex_cli_version"),
            "mmm_v2.probe_codex_cli_version not implemented yet",
        )
        # Build synthetic PATH layout:
        #   old_bin/codex.exe (0.167.0)
        #   npm_bin/codex.cmd (hint only - MUST NOT be executed!) + npm vendor native codex.exe (0.179.0)
        #   desktop_alpha/abc123/codex.exe (0.180.0-alpha.1 - MUST NEVER be selected!)
        old_bin = os.path.join(self.root, "old_bin")
        npm_bin = os.path.join(self.root, "npm_bin")
        if os.name == "nt":
            vendor_bin = os.path.join(
                npm_bin, "node_modules", "@openai", "codex",
                "node_modules", "@openai", "codex-win32-x64",
                "vendor", "x86_64-pc-windows-msvc", "bin",
            )
        else:
            vendor_bin = os.path.join(
                npm_bin, "node_modules", "@openai", "codex",
                "node_modules", "@openai", "codex-linux-x64",
                "vendor", "x86_64-unknown-linux-musl", "bin",
            )
        os.makedirs(old_bin, exist_ok=True)
        os.makedirs(vendor_bin, exist_ok=True)
        old_exe = os.path.join(old_bin, "codex.exe" if os.name == "nt" else "codex")
        vendor_exe = os.path.join(vendor_bin, "codex.exe" if os.name == "nt" else "codex")
        cmd_hint = os.path.join(npm_bin, "codex.cmd")
        cmd_executed = os.path.join(self.root, "cmd-was-executed.txt")
        _write(old_exe, "placeholder")
        _write(vendor_exe, "placeholder")
        if os.name != "nt":
            with open(old_exe, "wb") as fh:
                fh.write(b"\x7fELF\x02\x01\x01\x00")
            with open(vendor_exe, "wb") as fh:
                fh.write(b"\x7fELF\x02\x01\x01\x00")
            os.chmod(old_exe, 0o755)
            os.chmod(vendor_exe, 0o755)
        _write(cmd_hint, '@echo off\r\necho BAD > "%s"\r\nexit /b 99\r\n' % cmd_executed)

        fake_versions = {
            os.path.normcase(os.path.realpath(old_exe)): ("codex-cli 0.167.0", (0, 167, 0)),
            os.path.normcase(os.path.realpath(vendor_exe)): ("codex-cli 0.179.0", (0, 179, 0)),
        }

        def fake_probe(path, timeout=5.0, env=None):
            return fake_versions.get(os.path.normcase(os.path.realpath(path)), (None, None))

        with mock.patch.dict(os.environ, {"PATH": os.pathsep.join([old_bin, npm_bin])}, clear=False):
            os.environ.pop("MMM_CODEX_BIN", None)
            with mock.patch.object(mmm_v2, "probe_codex_cli_version", side_effect=fake_probe):
                # Resolving for gpt-6.3-astra (min 0.177.0) must pick trusted npm vendor native exe
                chosen = mod._detect_codex_bin(model="gpt-6.3-astra")
        self.assertEqual(os.path.normcase(os.path.realpath(chosen)), os.path.normcase(os.path.realpath(vendor_exe)))
        self.assertFalse(os.path.exists(cmd_executed), "codex.cmd hint must NEVER be executed")


# ==========================================================================
# Workstream 2: mmm_quota.py Three-Provider Overhaul
# ==========================================================================
class QuotaThreeProviderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mmm-v27-ws2-")
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_parse_agy_usage_json_disabled_5h_overrides_fraction_one(self):
        self.assertTrue(
            hasattr(mmm_quota, "parse_agy_usage_json"),
            "mmm_quota.parse_agy_usage_json not implemented yet",
        )
        payload = {
            "status": "SUCCESS",
            "response": "Gemini Models\tWeekly Limit Remaining\t95%\t2026-12-25T03:05:12Z\n",
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.9552, "reset_time": "2026-12-25T03:05:12Z"},
                                {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.8990, "reset_time": "2026-12-18T12:12:47Z"},
                            ],
                        },
                        {
                            "name": "Claude and GPT models",
                            "buckets": [
                                {"id": "3p-weekly", "window": "weekly", "remaining_fraction": 0, "reset_time": "2026-12-18T13:01:46Z"},
                                {"id": "3p-5h", "window": "5h", "disabled": True, "remaining_fraction": 1},
                            ],
                        },
                    ]
                },
            },
        }
        res = mmm_quota.parse_agy_usage_json(json.dumps(payload))
        self.assertTrue(res["ok"])
        self.assertEqual(res["gemini"]["weekly_remaining_pct"], 95)
        self.assertEqual(res["gemini"]["5h_remaining_pct"], 89)
        self.assertEqual(res["claude"]["weekly_remaining_pct"], 0)
        self.assertEqual(res["claude"].get("5h_status"), "disabled")
        self.assertIsNone(res["claude"].get("5h_remaining_pct"))

        report_txt = mmm_quota.format_quota_report({
            "generated_at": "2026-12-18 19:00:00",
            "agy": res,
            "codex_pool": {"ok": False, "error": "skip"},
            "grok_pool": {"ok": False, "error": "skip"},
        })
        self.assertIn("已停用", report_txt)
        self.assertNotIn("?%", report_txt)
        self.assertNotIn("5h 剩余 100%", report_txt)

    def test_parse_agy_usage_tsv_handles_disabled_window(self):
        tsv = (
            "Gemini Models\tFive Hour Limit Remaining\t91%\t2026-12-18T12:00:00Z\n"
            "Gemini Models\tWeekly Limit Remaining\t94%\t2026-12-25T03:00:00Z\n"
            "Claude and GPT models\tFive Hour Limit Remaining\tdisabled\t-\n"
            "Claude and GPT models\tWeekly Limit Remaining\t0%\t2026-12-18T13:00:00Z\n"
        )
        res = mmm_quota.parse_agy_usage_output(tsv)
        self.assertTrue(res["ok"])
        self.assertEqual(res["claude"].get("5h_status"), "disabled")
        self.assertIsNone(res["claude"].get("5h_remaining_pct"))

    def test_collect_agy_quota_uses_native_json_and_single_deadline_no_timeout_stacking(self):
        calls = []

        def timeout_runner(cmd, timeout, env=None):
            calls.append((list(cmd), timeout))
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=timeout)

        res = mmm_quota.collect_agy_quota(agy_bin="agy.exe", timeout=10, runner=timeout_runner, env={})
        self.assertFalse(res["ok"])
        self.assertEqual(len(calls), 1, "timeout must NOT trigger stacked retries/fallbacks: %r" % (calls,))
        self.assertEqual(calls[0][0][1:], ["usage", "--json"])

        # Unsupported flag -> falls back cleanly within remaining deadline
        fb_calls = []

        def fallback_runner(cmd, timeout, env=None):
            fb_calls.append((list(cmd), timeout))
            if cmd[1:] == ["usage", "--json"]:
                return 2, "", "unknown flag: --json"
            return 0, "Gemini Models\tFive Hour Limit Remaining\t88%\t2026-12-18T12:00:00Z\n", ""

        res2 = mmm_quota.collect_agy_quota(agy_bin="agy.exe", timeout=10, runner=fallback_runner, env={})
        self.assertTrue(res2["ok"])
        self.assertEqual(len(fb_calls), 2)
        self.assertEqual(fb_calls[1][0][1:], ["usage"])
        self.assertLessEqual(fb_calls[1][1], 10.0)

    def test_collect_all_quotas_runs_providers_in_parallel(self):
        def slow_agy(**_kw):
            time.sleep(0.25)
            return {"ok": True, "gemini": {"5h_remaining_pct": 90, "weekly_remaining_pct": 95}, "claude": None}

        def slow_codex(**_kw):
            time.sleep(0.25)
            return {"ok": False, "error": "none"}

        def slow_grok(**_kw):
            time.sleep(0.25)
            return {"ok": False, "error": "none"}

        t0 = time.monotonic()
        with mock.patch.object(mmm_quota, "collect_agy_quota", side_effect=slow_agy), \
             mock.patch.object(mmm_quota, "collect_codex_pool", side_effect=slow_codex), \
             mock.patch.object(mmm_quota, "collect_grok_pool", side_effect=slow_grok):
            out = mmm_quota.collect_all_quotas(timeout=10, env={"MMM_NO_WIN_REG_KEY": "1"})
        elapsed = time.monotonic() - t0
        self.assertTrue(out["agy"]["ok"])
        self.assertLess(elapsed, 0.58, "3 x 0.25s collectors should run in parallel, took %.3fs" % elapsed)

    def test_codex_api_key_only_pool_honest_dimensions_and_formatting(self):
        # 1) API_KEY-only pool with missing quota DB + duplicate accountIds in config
        cockpit_dir = os.path.join(self.root, "cockpit_apikey")
        os.makedirs(cockpit_dir, exist_ok=True)
        _write(
            os.path.join(cockpit_dir, "codex_local_access.json"),
            json.dumps({"accountIds": ["codex_apikey_main", "codex_apikey_main"]}),
        )
        con = sqlite3.connect(os.path.join(cockpit_dir, "codex_accounts.sqlite"))
        con.execute("CREATE TABLE summaries(account_id TEXT, email TEXT, plan_type TEXT, subscription_active_until INTEGER)")
        con.execute("INSERT INTO summaries VALUES (?,?,?,?)", ("codex_apikey_main", "api@example.test", "API_KEY", 0))
        con.commit()
        con.close()
        _write(
            os.path.join(cockpit_dir, "codex_local_access_stats.json"),
            json.dumps({"accounts": [{"accountId": "codex_apikey_main", "usage": {"requestCount": 42, "totalTokens": 91100000}}]}),
        )

        res = mmm_quota.collect_codex_pool(cockpit_dir=cockpit_dir, env={})
        self.assertTrue(res["ok"], "API_KEY-only pool inventory should report ok=True: %r" % (res,))
        self.assertEqual(res["pool_count"], 1, "duplicate accountIds must be deduplicated")
        self.assertTrue(res.get("pool_inventory_available"))
        self.assertFalse(res.get("quota_data_available"))
        self.assertTrue(res.get("usage_data_available"))
        self.assertEqual(res.get("authentication_status"), "unknown")
        self.assertEqual((res.get("api_key") or {}).get("count"), 1)

        txt = mmm_quota.format_quota_report({
            "generated_at": "2026-12-18 19:00:00",
            "agy": {"ok": False, "error": "skip"},
            "codex_pool": res,
            "grok_pool": {"ok": False, "error": "skip"},
        })
        self.assertIn("API_KEY", txt)
        self.assertIn("42", txt)

        hint = mmm_quota.format_pool_cooldown_hint("gpt", res)
        self.assertIn("API_KEY", hint)

        # 2) Subscription pool with missing quota DB MUST STILL return ok=False
        cockpit_sub = os.path.join(self.root, "cockpit_sub")
        os.makedirs(cockpit_sub, exist_ok=True)
        _write(os.path.join(cockpit_sub, "codex_local_access.json"), json.dumps({"accountIds": ["acc_plus"]}))
        con2 = sqlite3.connect(os.path.join(cockpit_sub, "codex_accounts.sqlite"))
        con2.execute("CREATE TABLE summaries(account_id TEXT, email TEXT, plan_type TEXT, subscription_active_until INTEGER)")
        con2.execute("INSERT INTO summaries VALUES (?,?,?,?)", ("acc_plus", "p@example.test", "plus", 1900000000))
        con2.commit()
        con2.close()
        sub_res = mmm_quota.collect_codex_pool(cockpit_dir=cockpit_sub, env={})
        self.assertFalse(sub_res["ok"])
        self.assertFalse(sub_res["quota_data_available"])

    def test_codex_pool_reports_remote_lan_gateway_mode(self):
        cockpit_dir = os.path.join(self.root, "cockpit_lan")
        os.makedirs(cockpit_dir, exist_ok=True)
        _write(os.path.join(cockpit_dir, "codex_local_access.json"), json.dumps({"accountIds": ["codex_apikey_1"]}))
        con = sqlite3.connect(os.path.join(cockpit_dir, "codex_accounts.sqlite"))
        con.execute("CREATE TABLE summaries(account_id TEXT, email TEXT, plan_type TEXT, subscription_active_until INTEGER)")
        con.execute("INSERT INTO summaries VALUES (?,?,?,?)", ("codex_apikey_1", "api@example.test", "API_KEY", 0))
        con.commit()
        con.close()

        env = {"MMM_CODEX_BASE_URL": "http://%s:54321/v1" % SYNTH_LAN_IP}
        res = mmm_quota.collect_codex_pool(cockpit_dir=cockpit_dir, env=env)
        self.assertEqual(res.get("gateway_mode"), "remote_lan")

    def test_grok_expired_period_suppresses_stale_pct_and_shows_temp_paused_and_overload(self):
        now_ep = _epoch("2026-12-18T10:00:00Z")
        items = [
            {
                "id": 1,
                "name": "grok_expired_paused",
                "platform": "grok",
                "status": "active",
                "schedulable": True,
                "concurrency": 2,
                "rate_limit_reset_at": "2026-12-18T10:30:00Z",
                "temp_unschedulable_until": "2026-12-18T12:00:00Z",
                "overload_until": "2026-12-18T11:15:00Z",
                "extra": {
                    "plan": "SuperGrok",
                    "billing_snapshot": {
                        "usage_percent": 100,
                        "period_end": "2026-12-12T00:00:00Z",
                        "fetched_at": "2026-12-11T00:00:00Z",
                    },
                },
            }
        ]
        norm = mmm_quota._normalize_grok_account(items[0], now_ep)
        self.assertTrue(norm.get("weekly_period_expired"))
        self.assertIsNone(norm.get("weekly_remaining_pct"), "expired period must suppress stale 0% remaining")
        self.assertIsNone(norm.get("weekly_reset"), "expired period_end must not appear as future weekly_reset")
        self.assertTrue(norm.get("billing_snapshot_stale"))
        self.assertEqual(norm.get("overload_until"), "2026-12-18T11:15:00Z")
        self.assertEqual(norm.get("temp_unschedulable_until"), "2026-12-18T12:00:00Z")

        txt = mmm_quota.format_quota_report({
            "generated_at": "2026-12-18 18:00:00",
            "agy": {"ok": False, "error": "skip"},
            "codex_pool": {"ok": False, "error": "skip"},
            "grok_pool": {
                "ok": True, "total": 1, "available_count": 0,
                "rate_limited_count": 1, "unavailable_count": 0,
                "accounts": [norm],
            },
        })
        self.assertIn("暂停至", txt)
        self.assertIn("过载冷却至", txt)
        self.assertIn("24h", txt)
        self.assertNotIn("周重置 12-12", txt)

    def test_grok_cooldown_hint_uses_max_per_account_min_across_accounts(self):
        now_ep = _epoch("2026-12-18T10:00:00Z")
        a_early_rl = "2026-12-18T10:10:00Z"
        a_late_pause = "2026-12-18T11:00:00Z"
        b_mid_overload = "2026-12-18T10:30:00Z"
        pool_res = {
            "ok": True,
            "total": 2,
            "available_count": 0,
            "rate_limited_count": 2,
            "unavailable_count": 0,
            "accounts": [
                {
                    "account": "acc_a",
                    "state": "rate_limited",
                    "rate_limit_reset_at": a_early_rl,
                    "temp_unschedulable_until": a_late_pause,
                    "overload_until": None,
                },
                {
                    "account": "acc_b",
                    "state": "rate_limited",
                    "rate_limit_reset_at": None,
                    "temp_unschedulable_until": None,
                    "overload_until": b_mid_overload,
                },
            ],
        }
        expected_mid = mmm_quota._fmt_local_time(b_mid_overload)
        too_early = mmm_quota._fmt_local_time(a_early_rl)
        with mock.patch.object(mmm_quota.time, "time", return_value=now_ep):
            hint = mmm_quota.format_pool_cooldown_hint("grok", pool_res)
        self.assertIn(expected_mid, hint, "pool unblock should be min(max(blockers))=%s, got: %r" % (expected_mid, hint))
        self.assertNotIn(too_early, hint, "must not report optimistic shorter overlapping restriction %s" % too_early)


# ==========================================================================
# Workstream 3: Security, Arbitration & Audit Integrity Hardening
# ==========================================================================
class SecurityAuditAndArbitrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mmm-v27-ws3-")
        self.root = self.tmp.name
        self.ui_dir = os.path.join(self.root, "ui")
        os.makedirs(self.ui_dir, exist_ok=True)

    def tearDown(self):
        self.tmp.cleanup()

    def _init_repo_fixture(self):
        repo = os.path.join(self.root, "repo-%d" % next(_COUNTER))
        coord = os.path.join(self.root, "coord-%d" % next(_COUNTER))
        wt_root = os.path.join(self.root, "wt-%d" % next(_COUNTER))
        os.makedirs(repo)
        os.makedirs(coord)
        os.makedirs(wt_root)
        _git(repo, "init", "-b", "main")
        _git(repo, "config", "user.name", "mmm-test")
        _git(repo, "config", "user.email", "mmm-test@example.test")
        hooks = os.path.join(self.root, "hooks-%d" % next(_COUNTER))
        os.makedirs(hooks)
        _git(repo, "config", "core.hooksPath", hooks)
        _write(os.path.join(repo, "src", "app.py"), "def add(a, b):\n    return a + b\n")
        _write(os.path.join(repo, "tests", "test_app.py"), "import unittest\nfrom src.app import add\n\nclass T(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(1, 2), 3)\n")
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "init")
        init_sha = _git(repo, "rev-parse", "HEAD")
        _git(repo, "branch", "integration")
        _git(repo, "config", "mmm.coordDir", coord.replace("\\", "/"))
        _write(
            os.path.join(coord, "project.json"),
            json.dumps({
                "gate_commands": [[sys.executable, "-m", "unittest", "discover", "-s", "tests"]],
                "test_globs": ["tests/**/*.py"],
                "clone_dirs": [],
                "protected_path_regex": r"(^|/)(\.env$|secrets/)",
                "wt_root": wt_root,
            }, ensure_ascii=False, indent=2) + "\n",
        )
        _write(
            os.path.join(coord, "baseline.json"),
            json.dumps({
                "sha": init_sha, "collected": 0, "xfail_max": 0, "skipped_max": 0,
                "vitest_files_min": 0, "vitest_tests_min": 0,
            }) + "\n",
        )

        mode_file = os.path.join(self.root, "pi-mode-%d.txt" % next(_COUNTER))
        _write(mode_file, "pass")
        pi_shim = _make_cmd_wrapper(self.root, "fake-pi-%d" % next(_COUNTER), _FAKE_PI_PY)
        fake_home = os.path.join(self.root, "home-%d" % next(_COUNTER))
        _write(
            os.path.join(fake_home, ".pi", "agent", "models.json"),
            json.dumps({
                "providers": {
                    "codex-pool": {"baseUrl": "http://localhost:60031/v1"},
                    "grok-pool": {"baseUrl": "http://localhost:60031/v1"},
                    "sub2api-grok": {"baseUrl": "http://localhost:60031/v1"},
                }
            }) + "\n",
        )
        env = _isolated_base_env(self.ui_dir, {
            "HOME": fake_home,
            "USERPROFILE": fake_home,
            "MMM_COORD": coord,
            "MMM_COORD_OWNER": "coord-test",
            "MMM_PI_BIN": pi_shim,
            "MMM_V27_PI_MODE_FILE": mode_file,
            "MMM_CODEX_API_KEY": DUMMY_CODEX_KEY,
            "GIT_TERMINAL_PROMPT": "0",
            "PYTHONUNBUFFERED": "1",
        })

        def cli(*args):
            return _run([sys.executable, "-X", "utf8", "-I", MMM_BLOCK_PATH, *args], cwd=repo, env=env)

        p_lock = cli("lock", "coord-test")
        self.assertEqual(p_lock.returncode, 0, _show(p_lock))
        return repo, coord, wt_root, mode_file, env, cli

    def test_parse_arbitration_decision_strict_buckets_and_rejects_ambiguous(self):
        self.assertTrue(
            hasattr(mmm_v2, "parse_arbitration_decision"),
            "mmm_v2.parse_arbitration_decision not implemented yet",
        )
        parse = mmm_v2.parse_arbitration_decision

        ov = parse("ARBITRATION: OVERTURN\nPrior finding at src/app.py:1 was a false positive.\n")
        self.assertTrue(ov["valid"])
        self.assertEqual(ov["decision"], "OVERTURN")
        self.assertTrue(ov["allows_repair"])
        self.assertTrue(ov["unlocks_same_sha_fail"])

        for tok in ("UPHOLD", "REWORK", "APPROVE"):
            r = parse("ARBITRATION: %s\nChecked src/app.py:1 and ruled accordingly.\n" % tok)
            self.assertTrue(r["valid"], tok)
            self.assertEqual(r["decision"], tok)
            self.assertTrue(r["allows_repair"], tok)
            self.assertFalse(r["unlocks_same_sha_fail"], "%s must NOT unlock same-SHA FAIL" % tok)

        for tok in ("REJECT", "STOP", "BLOCK", "ESCALATE"):
            r = parse("ARBITRATION: %s\nSerious architectural flaw at src/app.py:1.\n" % tok)
            self.assertTrue(r["valid"], tok)
            self.assertEqual(r["decision"], tok)
            self.assertFalse(r["allows_repair"], "%s must hard-stop repairs" % tok)
            self.assertFalse(r["unlocks_same_sha_fail"], tok)

        # Empty, fenced-only, quoted-only, and conflicting decisions MUST be invalid
        for bad in (
            "",
            "   \n  ",
            "```markdown\nARBITRATION: OVERTURN\n```\n",
            "> ARBITRATION: OVERTURN\n> quoted example only\n",
            "ARBITRATION: OVERTURN\nActually wait:\nARBITRATION: REJECT\n",
        ):
            r = parse(bad)
            self.assertFalse(r["valid"], "expected invalid for %r, got %r" % (bad, r))
            self.assertFalse(r["unlocks_same_sha_fail"])
            self.assertFalse(r["allows_repair"])

    def test_same_sha_fail_unlock_requires_overturn_only(self):
        repo, coord, _wt_root, mode_file, _env, cli = self._init_repo_fixture()
        b = "blk-arb-same-sha"
        self.assertEqual(cli("new", b, "--branch", "feat/" + b, "--base", "integration").returncode, 0)
        wt = _worktree_for_branch(repo, "feat/" + b)
        self.assertEqual(cli("no-tdd", b, "--reason", "behavior check").returncode, 0)
        _write(os.path.join(coord, "blocks", b, "allowed.txt"), "src/app.py\n")
        _write(os.path.join(wt, "src", "app.py"), "def add(a, b):\n    return a + b + 0\n")
        self.assertEqual(cli("commit", b, "--coordinator-direct", "-m", "impl", "--author", AUTHOR).returncode, 0)
        sha = _git(wt, "rev-parse", "HEAD")
        self.assertEqual(cli("gate", b, sha).returncode, 0)

        # Reviewer FAILs on sha
        pf = os.path.join(coord, "blocks", b, "p.md")
        _write(pf, "Review or arbitrate src/app.py\n")
        _write(mode_file, "fail_valid")
        p_rev = cli("run", b, "--role", "reviewer", "--model", "gpt-6.3-astra", "--prompt-file", pf)
        self.assertEqual(p_rev.returncode, 0, _show(p_rev))

        # UPHOLD / REWORK / APPROVE must NOT unlock same-SHA review-pass
        for non_unlock_mode in ("arb_uphold", "arb_rework", "arb_approve"):
            _write(mode_file, non_unlock_mode)
            p_arb = cli("run", b, "--role", "arbitrator", "--model", "grok-4.7", "--prompt-file", pf)
            self.assertEqual(p_arb.returncode, 0, _show(p_arb))
            # Even with a PASS report from another run, review-pass on same SHA must stay blocked
            _write(mode_file, "pass")
            out_pass = os.path.join(coord, "blocks", b, "pass-%s.md" % non_unlock_mode)
            self.assertEqual(
                cli("run", b, "--role", "reviewer", "--model", "gpt-6.3-astra", "--prompt-file", pf, "--out", out_pass).returncode,
                0,
            )
            rp = cli("review-pass", b, sha, "--model", "gpt-6.3-astra", "--file", out_pass)
            self.assertNotEqual(
                rp.returncode, 0,
                "%s must NOT unlock same-SHA FAIL for review-pass!\n%s" % (non_unlock_mode, _show(rp)),
            )

        # Now OVERTURN unlocks same-SHA FAIL
        _write(mode_file, "arb_overturn")
        p_ov = cli("run", b, "--role", "arbitrator", "--model", "grok-4.7", "--prompt-file", pf)
        self.assertEqual(p_ov.returncode, 0, _show(p_ov))
        _write(mode_file, "pass")
        out_ok = os.path.join(coord, "blocks", b, "pass-after-overturn.md")
        self.assertEqual(
            cli("run", b, "--role", "reviewer", "--model", "gpt-6.3-astra", "--prompt-file", pf, "--out", out_ok).returncode,
            0,
        )
        rp_ok = cli("review-pass", b, sha, "--model", "gpt-6.3-astra", "--file", out_ok)
        self.assertEqual(rp_ok.returncode, 0, "OVERTURN should unlock same-SHA review-pass:\n" + _show(rp_ok))

    def test_arbitration_reject_hard_stops_and_survives_override_round_cap(self):
        events = [
            {"event": "new", "block": "b1", "base_sha": "aaa"},
            {"event": "commit", "block": "b1", "sha": "s1", "writer_model": "gemini-4-neon"},
            {"event": "gate", "block": "b1", "sha": "s1", "verdict": "fail"},
            {"event": "gate", "block": "b1", "sha": "s1", "verdict": "fail"},
            {
                "event": "spawn", "block": "b1", "run_id": "arb-b1-rej", "role": "arbitrator",
                "model": "gpt-6.3-astra", "input_sha": "s1", "frozen_digest": None,
            },
            {
                "event": "exit", "block": "b1", "run_id": "arb-b1-rej", "role": "arbitrator", "model": "gpt-6.3-astra",
                "head_sha": "s1", "frozen_digest": None, "rc": 0, "cli_rc": 0, "final_status": "ok", "reason": "normal",
                "arbitration_valid": True, "arbitration_decision": "REJECT",
                "arbitrator_independent": True, "isolation_verified": True, "schema_version": 3,
            },
            {"event": "round_cap_override", "block": "b1", "reason": "try bypass"},
        ]
        bud = mmm_v2.compute_block_budget("b1", _audit_rows(events), family_fn=_fam)
        self.assertTrue(bud.get("arbitration_hard_stopped"), "REJECT must set arbitration_hard_stopped=True")
        self.assertTrue(bud.get("gate_arbitration_latched"), "REJECT must NOT clear gate_arbitration_latched")

    def test_legacy_schema_v2_boolean_replay_only_for_budget_never_schema_v3_null(self):
        # Legacy schema_version=2 with no arbitration_decision key -> allowed for budget latch replay
        ev_v2 = [
            {"event": "commit", "block": "b2", "sha": "s1", "writer_model": "gemini-4-neon"},
            {"event": "gate", "block": "b2", "sha": "s1", "verdict": "fail"},
            {"event": "gate", "block": "b2", "sha": "s1", "verdict": "fail"},
            {
                "event": "exit", "block": "b2", "role": "arbitrator", "model": "gpt-6.3-astra",
                "final_status": "ok", "reason": "normal", "arbitration_valid": True,
                "arbitrator_independent": True, "isolation_verified": True, "schema_version": 2,
            },
        ]
        bud_v2 = mmm_v2.compute_block_budget("b2", _audit_rows(ev_v2), family_fn=_fam)
        self.assertFalse(bud_v2["gate_arbitration_latched"])

        # New schema_version=3 with explicit arbitration_decision=None MUST NOT trigger legacy compat
        ev_v3_null = [dict(x) for x in ev_v2]
        ev_v3_null[-1] = dict(ev_v3_null[-1], schema_version=3, arbitration_decision=None)
        bud_v3 = mmm_v2.compute_block_budget("b2", _audit_rows(ev_v3_null), family_fn=_fam)
        self.assertTrue(
            bud_v3["gate_arbitration_latched"],
            "schema_version>=3 with explicit arbitration_decision=None must NOT clear latch",
        )

    def test_budget_tracks_invalid_raw_fail_and_clears_disputing_reviewers_after_epoch_reset(self):
        events = [
            {"event": "commit", "block": "b3", "sha": "s1", "writer_model": "gemini-4-neon"},
            {
                "event": "exit", "block": "b3", "role": "reviewer", "model": "gpt-6.3-astra",
                "head_sha": "s1", "final_status": "ok", "reason": "normal",
                "review_verdict": "INVALID", "raw_review_verdict": "FAIL",
                "review_file_line_refs": ["src/app.py:1"],
            },
        ]
        bud1 = mmm_v2.compute_block_budget("b3", _audit_rows(events), family_fn=_fam)
        self.assertIn("gpt-6.3-astra", bud1["disputing_reviewers"])

        # N03: Unbacked schema_version=3 arbitrator exit (missing spawn / cli_rc) MUST NOT clear disputing_reviewers!
        forged = list(events) + [{
            "event": "exit", "block": "b3", "role": "arbitrator", "model": "grok-4.7",
            "head_sha": "s1", "final_status": "ok", "reason": "normal",
            "arbitration_valid": True, "arbitration_decision": "REWORK",
            "arbitrator_independent": True, "isolation_verified": True, "schema_version": 3,
        }]
        bud_forged = mmm_v2.compute_block_budget("b3", _audit_rows(forged), family_fn=_fam)
        self.assertIn("gpt-6.3-astra", bud_forged["disputing_reviewers"])

        # Backed repair-allowing arbitration (matching unique spawn + explicit rc=0 & cli_rc=0) resets epoch
        events.append({
            "event": "spawn", "block": "b3", "run_id": "arb-b3-rw", "role": "arbitrator",
            "model": "grok-4.7", "input_sha": "s1", "frozen_digest": None,
        })
        events.append({
            "event": "exit", "block": "b3", "run_id": "arb-b3-rw", "role": "arbitrator", "model": "grok-4.7",
            "head_sha": "s1", "frozen_digest": None, "rc": 0, "cli_rc": 0, "final_status": "ok", "reason": "normal",
            "arbitration_valid": True, "arbitration_decision": "REWORK",
            "arbitrator_independent": True, "isolation_verified": True, "schema_version": 3,
        })
        bud2 = mmm_v2.compute_block_budget("b3", _audit_rows(events), family_fn=_fam)
        self.assertEqual(bud2["disputing_reviewers"], [])

    def test_merge_and_done_blocked_by_gate_arbitration_latched(self):
        repo, coord, _wt_root, mode_file, _env, cli = self._init_repo_fixture()
        # Stateful gate script: fails on invocations 1 & 2, then passes (simulates flaky gate)
        gate_counter = os.path.join(self.root, "flaky-gate-count.txt")
        flaky_gate = os.path.join(self.root, "flaky_gate.py")
        _write(
            flaky_gate,
            "import os, sys\n"
            "p = %r\n"
            "n = int(open(p).read().strip()) + 1 if os.path.exists(p) else 1\n"
            "open(p, 'w').write(str(n))\n"
            "sys.exit(1 if n <= 2 else 0)\n" % (gate_counter,),
        )
        cfg_p = os.path.join(coord, "project.json")
        with open(cfg_p, encoding="utf-8") as fh:
            cfg = json.load(fh)
        cfg["gate_commands"] = [[sys.executable, flaky_gate]]
        _write(cfg_p, json.dumps(cfg, indent=2) + "\n")

        b = "blk-gate-latch"
        self.assertEqual(cli("new", b, "--branch", "feat/" + b, "--base", "integration").returncode, 0)
        wt = _worktree_for_branch(repo, "feat/" + b)
        self.assertEqual(cli("no-tdd", b, "--reason", "latch test").returncode, 0)
        _write(os.path.join(coord, "blocks", b, "allowed.txt"), "src/app.py\n")
        _write(os.path.join(wt, "src", "app.py"), "def add(a, b):\n    return a + b + 0\n")
        self.assertEqual(cli("commit", b, "--coordinator-direct", "-m", "candidate", "--author", AUTHOR).returncode, 0)
        sha = _git(wt, "rev-parse", "HEAD")

        # Two consecutive gate failures -> latches gate_arbitration_latched=True
        self.assertNotEqual(cli("gate", b, sha).returncode, 0)
        self.assertNotEqual(cli("gate", b, sha).returncode, 0)
        # Third gate run flakes to PASS -> still must NOT clear latch!
        g3 = cli("gate", b, sha, "--full")
        self.assertEqual(g3.returncode, 0, _show(g3))

        _write(mode_file, "pass")
        pf = os.path.join(coord, "blocks", b, "pr.md")
        _write(pf, "Review candidate\n")
        out_p = os.path.join(coord, "blocks", b, "p.md")
        p_rev = cli("run", b, "--role", "reviewer", "--model", "gpt-6.3-astra", "--prompt-file", pf, "--out", out_p)
        self.assertEqual(p_rev.returncode, 0, _show(p_rev))
        rp = cli("review-pass", b, sha, "--model", "gpt-6.3-astra", "--file", out_p)
        self.assertEqual(rp.returncode, 0, _show(rp))

        # Merge MUST still be blocked specifically because gate_arbitration_latched is True!
        m = cli("merge", b, sha)
        self.assertNotEqual(m.returncode, 0, "cmd_merge must be blocked by gate_arbitration_latched!\n" + _show(m))
        m_txt = _text(m)
        self.assertTrue(
            "仲裁" in m_txt or "arbitrat" in m_txt.lower() or "latch" in m_txt.lower(),
            "cmd_merge must explicitly fail due to gate_arbitration_latched, got:\n" + _show(m),
        )

    def test_gate_problem_rejects_integration_substitution_and_requires_full_for_high_risk(self):
        repo, coord, _wt_root, mode_file, _env, cli = self._init_repo_fixture()
        b = "blk-gate-own"
        self.assertEqual(cli("new", b, "--branch", "feat/" + b, "--base", "integration").returncode, 0)
        wt = _worktree_for_branch(repo, "feat/" + b)
        self.assertEqual(cli("no-tdd", b, "--reason", "ownership test").returncode, 0)
        _write(os.path.join(coord, "blocks", b, "allowed.txt"), "src/app.py\n")
        _write(os.path.join(wt, "src", "app.py"), "def add(a, b):\n    return a + b + 0\n")
        self.assertEqual(cli("commit", b, "--coordinator-direct", "-m", "ok", "--author", AUTHOR).returncode, 0)
        sha = _git(wt, "rev-parse", "HEAD")

        # Plant ONLY an "integration" gate JSON + event for sha (NOT owned by block b)
        _write(
            os.path.join(coord, "gates", sha + ".json"),
            json.dumps({
                "block": "integration",
                "gate_scope": "integration",
                "sha": sha,
                "verdict": "pass",
                "full": True,
            }, indent=2) + "\n",
        )
        with open(os.path.join(coord, "events.jsonl"), "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"event": "gate", "block": "integration", "gate_scope": "integration", "sha": sha, "verdict": "pass", "full": True}) + "\n")
        _write(mode_file, "pass")
        pf = os.path.join(coord, "blocks", b, "pr.md")
        _write(pf, "Review candidate\n")
        out_p = os.path.join(coord, "blocks", b, "p.md")
        self.assertEqual(cli("run", b, "--role", "reviewer", "--model", "gpt-6.3-astra", "--prompt-file", pf, "--out", out_p).returncode, 0)
        rp = cli("review-pass", b, sha, "--model", "gpt-6.3-astra", "--file", out_p)
        self.assertNotEqual(rp.returncode, 0, "integration gate must NOT satisfy block-owned review-pass!\n" + _show(rp))
        rp_txt = _text(rp)
        self.assertTrue(
            "integration" in rp_txt or "不是本块" in rp_txt or "gate_scope" in rp_txt,
            "review-pass must fail with ownership-specific message, got:\n" + _show(rp),
        )

        # High-risk block with ONLY non-full gate MUST fail review-pass
        bh = "blk-high-fullgate"
        self.assertEqual(cli("new", bh, "--branch", "feat/" + bh, "--base", "integration", "--risk", "high").returncode, 0)
        wth = _worktree_for_branch(repo, "feat/" + bh)
        _write(os.path.join(coord, "blocks", bh, "allowed.txt"), "src/app.py\ntests/test_app.py\n")
        _write(
            os.path.join(wth, "tests", "test_app.py"),
            "import unittest\nfrom src.app import add\n\nclass T(unittest.TestCase):\n"
            "    def test_add(self):\n        self.assertEqual(add(1, 2), 3)\n"
            "    def test_zero(self):\n        self.assertEqual(add(0, 0), 1)\n",
        )
        self.assertEqual(cli("red-check", bh, "--", sys.executable, "-m", "unittest", "discover", "-s", "tests").returncode, 0)
        self.assertEqual(cli("freeze-tests", bh, "--test-writer-model", "claude-sonnet-5-5").returncode, 0)
        _write(os.path.join(wth, "src", "app.py"), "def add(a, b):\n    return 1 if (a == 0 and b == 0) else a + b\n")
        self.assertEqual(cli("commit", bh, "--coordinator-direct", "-m", "high impl", "--author", AUTHOR).returncode, 0)
        shah = _git(wth, "rev-parse", "HEAD")
        # Run non-full gate (omit --full)
        self.assertEqual(cli("gate", bh, shah).returncode, 0)
        pfh = os.path.join(coord, "blocks", bh, "prh.md")
        _write(pfh, "Review high candidate\n")
        out_h = os.path.join(coord, "blocks", bh, "rh.md")
        self.assertEqual(cli("run", bh, "--role", "reviewer", "--model", "gpt-6.3-astra", "--prompt-file", pfh, "--out", out_h).returncode, 0)
        rph = cli("review-pass", bh, shah, "--model", "gpt-6.3-astra", "--file", out_h)
        self.assertNotEqual(rph.returncode, 0, "risk=high review-pass must require gate --full!\n" + _show(rph))

    def test_high_risk_no_tdd_hard_banned_and_empty_frozen_tests_rejected(self):
        repo, coord, _wt_root, _mode_file, _env, cli = self._init_repo_fixture()
        b = "blk-high-notdd"
        self.assertEqual(cli("new", b, "--branch", "feat/" + b, "--base", "integration", "--risk", "high").returncode, 0)
        wt = _worktree_for_branch(repo, "feat/" + b)
        _write(os.path.join(coord, "blocks", b, "allowed.txt"), "src/app.py\n")

        # 1) cmd_no_tdd MUST refuse risk=high even with --approved-direction
        p = cli("no-tdd", b, "--approved-direction", "--reason", "try waive high risk")
        self.assertNotEqual(p.returncode, 0, "no-tdd must be hard-banned for risk=high!\n" + _show(p))

        # 2) Forged no-tdd.json planted on disk MUST still be rejected at commit
        _write(
            os.path.join(coord, "blocks", b, "no-tdd.json"),
            json.dumps({"reason": "forged", "approved_direction": True}),
        )
        _write(os.path.join(wt, "src", "app.py"), "def add(a, b):\n    return a + b + 0\n")
        c = cli("commit", b, "-m", "try forged no-tdd", "--author", AUTHOR)
        self.assertNotEqual(c.returncode, 0, "forged no-tdd.json must be rejected for risk=high!\n" + _show(c))

        # 3) Empty frozen-tests.json ({}) with no red-check evidence MUST be rejected
        _write(os.path.join(coord, "blocks", b, "frozen-tests.json"), "{}\n")
        c2 = cli("commit", b, "-m", "try empty frozen", "--author", AUTHOR)
        self.assertNotEqual(c2.returncode, 0, "empty frozen-tests.json must be rejected!\n" + _show(c2))

    def test_select_arbitrator_windows_high_risk_excludes_agy(self):
        sig = inspect.signature(mmm_v2.select_arbitrator)
        self.assertIn("platform", sig.parameters, "select_arbitrator must accept platform/risk/has_seatbelt kwargs")
        cand, excluded = mmm_v2.select_arbitrator(
            writers=["gpt-6.2-sol"],
            test_writers=["grok-4.7"],
            disputing_reviewers=[],
            family_fn=_fam,
            policy=mmm_v2.DEFAULT_POLICY,
            platform="nt",
            risk="high",
            has_seatbelt=False,
            allow_win_agy=False,
        )
        self.assertIsNone(cand, "Windows without Seatbelt must not select agy (claude/gemini) for strict arbitration: got %r" % (cand,))
        self.assertIn("claude", excluded)
        self.assertIn("gemini", excluded)

    def test_classify_cli_exit_and_unified_exit_audit_in_exec(self):
        self.assertTrue(
            hasattr(mmm_v2, "classify_cli_exit"),
            "mmm_v2.classify_cli_exit not implemented yet",
        )
        self.assertEqual(mmm_v2.classify_cli_exit("normal", "ok"), 0)
        self.assertEqual(mmm_v2.classify_cli_exit("quota", "error"), 4)
        self.assertEqual(mmm_v2.classify_cli_exit("timeout", "error"), 5)
        self.assertEqual(mmm_v2.classify_cli_exit("no_progress", "error"), 6)
        self.assertEqual(mmm_v2.classify_cli_exit("auth", "error"), 7)
        self.assertEqual(mmm_v2.classify_cli_exit("network", "error"), 8)
        self.assertEqual(mmm_v2.classify_cli_exit("boundary_violation", "error"), 9)
        self.assertEqual(mmm_v2.classify_cli_exit("no_worktree_change", "error"), 10)

        # Subprocess exec with fake pi returning proc_rc=0 on network error -> audit MUST record rc=8, cli_rc=8, proc_rc=0
        mode_file = os.path.join(self.root, "pi-net-mode.txt")
        _write(mode_file, "network_zero")
        pi_shim = _make_cmd_wrapper(self.root, "fake-pi-net", _FAKE_PI_PY)
        work = os.path.join(self.root, "exec-net-work")
        os.makedirs(work, exist_ok=True)
        prompt_file = os.path.join(self.root, "p-net.md")
        out_file = os.path.join(self.root, "out-net.md")
        audit_file = os.path.join(self.root, "audit-net.jsonl")
        _write(prompt_file, "Review this\n")

        fake_home = os.path.join(self.root, "pi-net-home")
        _write(
            os.path.join(fake_home, ".pi", "agent", "models.json"),
            json.dumps({"providers": {"codex-pool": {"baseUrl": "http://localhost:60031/v1"}}}),
        )
        env = _isolated_base_env(self.ui_dir, {
            "HOME": fake_home,
            "USERPROFILE": fake_home,
            "MMM_PI_BIN": pi_shim,
            "MMM_V27_PI_MODE_FILE": mode_file,
            "MMM_CODEX_API_KEY": DUMMY_CODEX_KEY,
        })
        proc = _run(
            [sys.executable, MMM_BLOCK_PATH, "exec", "--role", "reviewer", "--model", "gpt-6.3-astra",
             "--cwd", work, "--prompt-file", prompt_file, "--out", out_file, "--audit-log", audit_file],
            cwd=work, env=env,
        )
        self.assertEqual(proc.returncode, 8, _show(proc))
        exits = [e for e in _read_events(audit_file) if e.get("event") == "exit"]
        self.assertTrue(exits)
        last = exits[-1]
        self.assertEqual(last.get("rc"), 8, "audit exit rc must match unified cli_rc=8: %r" % (last,))
        self.assertEqual(last.get("cli_rc"), 8)
        self.assertEqual(last.get("proc_rc"), 0)
        self.assertIsInstance(last.get("will_retry"), bool)
        self.assertFalse(last.get("will_retry"))


# ==========================================================================
# Workstream 4: Orca Hygiene & Test Isolation
# ==========================================================================
class OrcaHygieneAndTestIsolationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mmm-v27-ws4-")
        self.root = self.tmp.name
        self.ui_dir = os.path.join(self.root, "ui")
        os.makedirs(self.ui_dir, exist_ok=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_find_orca_bin_honors_validated_orca_cli_command_below_mmm_orca_bin(self):
        exe_ext = ".exe" if os.name == "nt" else ""
        bin_mmm = os.path.join(self.root, "orca-mmm" + exe_ext)
        bin_cli = os.path.join(self.root, "orca-cli" + exe_ext)
        _write(bin_mmm, "fake")
        _write(bin_cli, "fake")
        if os.name != "nt":
            with open(bin_mmm, "wb") as fh:
                fh.write(b"\x7fELF\x02\x01\x01\x00")
            with open(bin_cli, "wb") as fh:
                fh.write(b"\x7fELF\x02\x01\x01\x00")
            os.chmod(bin_mmm, 0o755)
            os.chmod(bin_cli, 0o755)

        # MMM_ORCA_BIN takes precedence over ORCA_CLI_COMMAND
        chosen = mmm_orca.find_orca_bin(env={"MMM_ORCA_BIN": bin_mmm, "ORCA_CLI_COMMAND": bin_cli, "PATH": ""})
        self.assertEqual(chosen, bin_mmm)

        # Valid absolute ORCA_CLI_COMMAND accepted when MMM_ORCA_BIN is absent
        chosen2 = mmm_orca.find_orca_bin(env={"ORCA_CLI_COMMAND": bin_cli, "PATH": "", "LOCALAPPDATA": self.root})
        self.assertEqual(chosen2, bin_cli)

        # Relative, metacharacter, script-extension, shebang, or argument-bearing ORCA_CLI_COMMAND rejected
        bad_list = [
            "orca.exe",
            bin_cli + " --flag",
            bin_cli + " && whoami",
            os.path.join(self.root, "orca.cmd"),
            os.path.join(self.root, "orca.sh"),
            os.path.join(self.root, "orca.bash"),
            os.path.join(self.root, "orca.pl"),
        ]
        if os.name != "nt":
            non_exec = os.path.join(self.root, "orca-noexec")
            with open(non_exec, "wb") as fh:
                fh.write(b"\x7fELF\x02\x01\x01\x00")
            os.chmod(non_exec, 0o644)
            bad_list.append(non_exec)
            shebang_noext = os.path.join(self.root, "orca-shebang")
            _write(shebang_noext, "#!/usr/bin/env bash\necho bad\n")
            os.chmod(shebang_noext, 0o755)
            bad_list.append(shebang_noext)
        for bad in bad_list:
            with self.subTest(bad=bad):
                if bad.endswith((".cmd", ".sh", ".bash", ".pl")):
                    _write(bad, "@echo off\r\n" if bad.endswith(".cmd") else "#!/bin/sh\n")
                    if os.name != "nt":
                        os.chmod(bad, 0o755)
                res = mmm_orca.find_orca_bin(env={"ORCA_CLI_COMMAND": bad, "PATH": "", "LOCALAPPDATA": self.root})
                self.assertIsNone(res, "unsafe ORCA_CLI_COMMAND %r must be rejected" % (bad,))

    def test_mmm_test_mode_disables_auto_ui_and_emit_orphan_abort(self):
        env = {"MMM_TEST_MODE": "1", "MMM_ORCA_UI_DIR": self.ui_dir}
        self.assertEqual(mmm_orca.resolve_ui_mode(cli_flag=None, env=env), "off")

        # Pre-seed an open watch event; emit_orphan_abort must honor MMM_TEST_MODE / resolve_ui_mode and skip
        wt_path = os.path.join(self.root, "wt-orphan")
        os.makedirs(wt_path, exist_ok=True)
        wk = mmm_orca.compute_watch_key(wt_path)
        ep = os.path.join(self.ui_dir, "watches", wk, "events.jsonl")
        _write(ep, json.dumps({"event": "start", "run_id": "run_abc12345"}) + "\n")
        ok = mmm_orca.emit_orphan_abort(wt_path, "run_abc12345", env=env)
        self.assertFalse(ok, "emit_orphan_abort must respect MMM_TEST_MODE=1")
        self.assertEqual(len(_read_events(ep)), 1)

    def test_auto_mode_unmatched_worktree_creates_zero_watch_dirs(self):
        other_wt = os.path.join(self.root, "other-wt")
        unmatched_wt = os.path.join(self.root, "unmatched-wt")
        os.makedirs(other_wt, exist_ok=True)
        os.makedirs(unmatched_wt, exist_ok=True)

        fake_orca = _make_cmd_wrapper(
            self.root,
            "fake-orca-unmatched",
            'import json, sys\n'
            'args = sys.argv[1:]\n'
            'if args[:1] == ["status"]:\n'
            '    print(json.dumps({"ok": True, "result": {"app": {"running": True}}}))\n'
            'elif args[:2] == ["worktree", "list"]:\n'
            '    print(json.dumps({"ok": True, "result": {"worktrees": [{"id": "r::other", "path": %r}]}}))\n'
            'else:\n'
            '    print(json.dumps({"ok": True, "result": {}}))\n' % (other_wt,),
        )
        env = {"MMM_ORCA_UI_DIR": self.ui_dir, "MMM_ORCA_BIN": fake_orca}
        with mock.patch.object(mmm_orca, "_orca_runtime_likely_alive", return_value=True):
            sess = mmm_orca.OrcaLiveSession(unmatched_wt, env=env, cli_flag=None)
            sess.start(run_id="run_auto_unmatched", role="reviewer", model="gpt-6.3-astra", source="block_run")
            sess.wait_ready(timeout=5.0)
            sess.finish(proc_rc=0, cli_rc=0, final_status="ok")

        watches_root = os.path.join(self.ui_dir, "watches")
        created = os.listdir(watches_root) if os.path.isdir(watches_root) else []
        self.assertEqual(created, [], "unmatched worktree in auto mode must create ZERO watch dirs, found: %r" % (created,))

    def test_auto_mode_rebind_watch_key_safe_when_same_key_deferred(self):
        matched_wt = os.path.join(self.root, "matched-wt")
        os.makedirs(matched_wt, exist_ok=True)

        fake_orca = _make_cmd_wrapper(
            self.root,
            "fake-orca-matched",
            'import json, sys\n'
            'args = sys.argv[1:]\n'
            'if args[:1] == ["status"]:\n'
            '    print(json.dumps({"ok": True, "result": {"app": {"running": True}}}))\n'
            'elif args[:2] == ["worktree", "list"]:\n'
            '    print(json.dumps({"ok": True, "result": {"worktrees": [{"id": "r::matched", "path": %r}]}}))\n'
            'elif args[:2] == ["terminal", "list"]:\n'
            '    print(json.dumps({"ok": True, "result": {"terminals": [{"handle": "term_1", "alive": True, "command": "--watch-key %s"}]}}))\n'
            'else:\n'
            '    print(json.dumps({"ok": True, "result": {}}))\n' % (matched_wt, mmm_orca.compute_watch_key(matched_wt)),
        )
        env = {"MMM_ORCA_UI_DIR": self.ui_dir, "MMM_ORCA_BIN": fake_orca}
        with mock.patch.object(mmm_orca, "_orca_runtime_likely_alive", return_value=True):
            sess = mmm_orca.OrcaLiveSession(matched_wt, env=env, cli_flag=None)
            sess.start(run_id="run_auto_samekey", role="reviewer", model="gpt-6.3-astra", source="block_run")
            sess.wait_ready(timeout=5.0)
            sess.finish(proc_rc=0, cli_rc=0, final_status="ok")

        wk = mmm_orca.compute_watch_key(matched_wt)
        ep = os.path.join(self.ui_dir, "watches", wk, "events.jsonl")
        evs = _read_events(ep)
        kinds = [e.get("event") for e in evs]
        self.assertIn("start", kinds, "deferred auto-mode start event must flush on same-key match: %r" % (evs,))
        self.assertIn("done", kinds)

    def test_diagnostic_summary_distinguishes_exact_parent_unmatched(self):
        wt = os.path.join(self.root, "diag-wt")
        os.makedirs(wt, exist_ok=True)
        sess = mmm_orca.OrcaLiveSession(wt, env={"MMM_ORCA_UI": "off", "MMM_ORCA_UI_DIR": self.ui_dir})
        self.assertTrue(
            hasattr(sess, "diagnostic_summary"),
            "OrcaLiveSession.diagnostic_summary() not implemented yet",
        )

        sess._orca_ok = True
        sess._matched_kind = "exact"
        self.assertIn("exact", sess.diagnostic_summary().lower())
        self.assertIn("enabled", sess.diagnostic_summary().lower())

        sess._matched_kind = "parent"
        parent_txt = sess.diagnostic_summary().lower()
        self.assertIn("parent", parent_txt)
        self.assertIn("observation", parent_txt)

        sess._matched_kind = "none"
        sess._orca_ok = False
        self.assertIn("unmatched", sess.diagnostic_summary().lower())


# ==========================================================================
# Workstream 5 (R2 Remediation): Behavioral Regressions for B01-B13 & A01-A07
# ==========================================================================
class V27R2SecurityAndAuditRemediationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mmm-v27-r2-")
        self.root = self.tmp.name
        self.ui_dir = os.path.join(self.root, "ui")
        os.makedirs(self.ui_dir, exist_ok=True)

    def tearDown(self):
        self.tmp.cleanup()

    def _init_repo(self):
        repo = os.path.join(self.root, "repo")
        coord = os.path.join(self.root, "coord")
        wt_root = os.path.join(self.root, "wts")
        fake_home = os.path.join(self.root, "home")
        os.makedirs(repo, exist_ok=True)
        os.makedirs(coord, exist_ok=True)
        os.makedirs(wt_root, exist_ok=True)
        _write(
            os.path.join(fake_home, ".pi", "agent", "models.json"),
            json.dumps({"providers": {"codex-pool": {"baseUrl": "http://localhost:60031/v1"}}}),
        )
        _git(repo, "init", "-b", "main")
        _git(repo, "config", "user.name", "Tester")
        _git(repo, "config", "user.email", "t@example.com")
        _write(os.path.join(repo, "src", "app.py"), "def add(a, b):\n    return a + b\n")
        _write(
            os.path.join(repo, "tests", "test_app.py"),
            "import unittest\nfrom src.app import add\n\nclass T(unittest.TestCase):\n"
            "    def test_add(self):\n        self.assertEqual(add(1, 2), 3)\n",
        )
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "init")
        _git(repo, "branch", "integration")
        _git(repo, "config", "mmm.coordDir", coord)
        _write(
            os.path.join(coord, "project.json"),
            json.dumps({
                "wt_root": wt_root,
                "gate_commands": [[sys.executable, "-m", "unittest", "discover", "-s", "tests"]],
                "test_globs": ["tests/*"],
                "clone_dirs": [],
            }, indent=2) + "\n",
        )
        _write(os.path.join(coord, "baseline.json"), json.dumps({"collected": 0, "xfail_max": 0, "skipped_max": 0}) + "\n")
        mode_file = os.path.join(self.root, "pi-mode.txt")
        _write(mode_file, "pass")
        pi_shim = _make_cmd_wrapper(self.root, "fake-pi-r2", _FAKE_PI_PY)
        codex_shim = _make_cmd_wrapper(self.root, "fake-codex-r2", _FAKE_CODEX_PY)
        env = _isolated_base_env(self.ui_dir, {
            "HOME": fake_home,
            "USERPROFILE": fake_home,
            "MMM_COORD_OWNER": "r2-tester",
            "MMM_PI_BIN": pi_shim,
            "MMM_CODEX_BIN": codex_shim,
            "MMM_V27_PI_MODE_FILE": mode_file,
            "MMM_CODEX_API_KEY": DUMMY_CODEX_KEY,
        })

        def cli(*args, extra_env=None):
            e = dict(env)
            if extra_env:
                for k, v in extra_env.items():
                    if v is None:
                        e.pop(k, None)
                    else:
                        e[k] = v
            return _run([sys.executable, MMM_BLOCK_PATH, *args], cwd=repo, env=e)

        self.assertEqual(cli("lock", "r2-tester").returncode, 0)
        return repo, coord, fake_home, mode_file, env, cli

    def test_b01_gpt_pi_fails_closed_exit_7_on_untrusted_and_missing_models_json_in_run_and_exec(self):
        repo, coord, _fh, _mf, _env, cli = self._init_repo()
        called_marker = os.path.join(self.root, "pi-should-not-run.txt")
        pi_spy = _make_cmd_wrapper(
            self.root, "pi-spy",
            "import os, sys\nopen(%r, 'w').write('RAN')\nsys.exit(0)\n" % (called_marker,),
        )
        work = os.path.join(self.root, "pi-exec-work")
        os.makedirs(work, exist_ok=True)
        pf = os.path.join(self.root, "pi-p.md")
        _write(pf, "Review code\n")

        # (1) exec GPT Pi with untrusted public baseUrl in models.json -> exit 7 BEFORE spawn even with explicit key
        bad_home = os.path.join(self.root, "home-untrusted-pi")
        _write(
            os.path.join(bad_home, ".pi", "agent", "models.json"),
            json.dumps({"providers": {"codex-pool": {"baseUrl": "https://evil.example.test/v1"}}}),
        )
        audit1 = os.path.join(self.root, "pi-exec-untrusted.jsonl")
        p1 = cli(
            "exec", "--role", "reviewer", "--model", "gpt-6.3-astra",
            "--cwd", work, "--prompt-file", pf, "--out", os.path.join(self.root, "o1.md"),
            "--audit-log", audit1,
            extra_env={"HOME": bad_home, "USERPROFILE": bad_home, "MMM_PI_BIN": pi_spy, "MMM_CODEX_API_KEY": DUMMY_CODEX_KEY},
        )
        self.assertEqual(p1.returncode, 7, _show(p1))
        self.assertFalse(os.path.exists(called_marker), "Pi must NOT spawn when models.json baseUrl is untrusted")
        evs1 = [e for e in _read_events(audit1) if e.get("event") == "exit"]
        self.assertTrue(evs1)
        self.assertEqual(evs1[-1].get("rc"), 7)
        self.assertEqual(evs1[-1].get("cli_rc"), 7)
        self.assertEqual(evs1[-1].get("error_subtype"), "untrusted_codex_gateway")

        # (2) exec GPT Pi with MISSING models.json -> exit 7 BEFORE spawn (never injects key blindly)
        empty_home = os.path.join(self.root, "home-missing-pi")
        os.makedirs(empty_home, exist_ok=True)
        audit2 = os.path.join(self.root, "pi-exec-missing.jsonl")
        p2 = cli(
            "exec", "--role", "reviewer", "--model", "gpt-6.3-astra",
            "--cwd", work, "--prompt-file", pf, "--out", os.path.join(self.root, "o2.md"),
            "--audit-log", audit2,
            extra_env={"HOME": empty_home, "USERPROFILE": empty_home, "MMM_PI_BIN": pi_spy, "MMM_CODEX_API_KEY": DUMMY_CODEX_KEY},
        )
        self.assertEqual(p2.returncode, 7, _show(p2))
        self.assertFalse(os.path.exists(called_marker), "Pi must NOT spawn when models.json is missing")

        # (3) cmd_run GPT Pi with untrusted baseUrl -> exit 7 BEFORE spawn
        b = "blk-b01-pi"
        self.assertEqual(cli("new", b, "--branch", "feat/" + b, "--base", "integration").returncode, 0)
        self.assertEqual(cli("no-tdd", b, "--reason", "b01 test").returncode, 0)
        p3 = cli(
            "run", b, "--role", "reviewer", "--model", "gpt-6.3-astra",
            "--prompt-file", pf, "--out", os.path.join(coord, "blocks", b, "o3.md"),
            extra_env={"HOME": bad_home, "USERPROFILE": bad_home, "MMM_PI_BIN": pi_spy, "MMM_CODEX_API_KEY": DUMMY_CODEX_KEY},
        )
        self.assertEqual(p3.returncode, 7, _show(p3))
        self.assertFalse(os.path.exists(called_marker))
        evs3 = [e for e in _read_events(os.path.join(coord, "events.jsonl")) if e.get("block") == b and e.get("event") == "exit"]
        self.assertTrue(evs3)
        self.assertEqual(evs3[-1].get("rc"), 7)
        self.assertEqual(evs3[-1].get("cli_rc"), 7)
        self.assertEqual(evs3[-1].get("error_subtype"), "untrusted_codex_gateway")

    def test_b02_unpriv_runner_env_strips_openai_and_codex_api_keys(self):
        mod = _load_mmm_block()
        saved = {k: os.environ.get(k) for k in ("OPENAI_API_KEY", "MMM_CODEX_API_KEY", "OPENAI_BASE_URL")}
        os.environ["OPENAI_API_KEY"] = "sk-dummy-test-key-0000000000000000"
        os.environ["MMM_CODEX_API_KEY"] = DUMMY_CODEX_KEY
        os.environ["OPENAI_BASE_URL"] = "https://hijack.example.test/v1"
        try:
            env = mod.unpriv_runner_env(use_project_cfg=False)
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        for forbidden in ("OPENAI_API_KEY", "MMM_CODEX_API_KEY", "OPENAI_BASE_URL"):
            self.assertNotIn(forbidden, env, "%s must be stripped by unpriv_runner_env()" % forbidden)

    def test_b03_b04_arbitration_rejects_empty_coverage_mismatched_sha_and_duplicate_spawn_or_exit(self):
        repo, coord, _fh, _mf, _env, cli = self._init_repo()
        b = "blk-b03-b04"
        self.assertEqual(cli("new", b, "--branch", "feat/" + b, "--base", "integration").returncode, 0)
        self.assertEqual(cli("no-tdd", b, "--reason", "arb provenance test").returncode, 0)
        mod = _load_mmm_block()
        sha = "a" * 40
        other_sha = "b" * 40
        base_fail = {
            "event": "exit", "block": b, "run_id": "rev_1", "role": "reviewer", "model": "gpt-6.3-astra",
            "head_sha": sha, "final_status": "ok", "reason": "normal", "review_verdict": "FAIL",
            "raw_review_verdict": "FAIL",
        }
        valid_spawn = {
            "event": "spawn", "block": b, "run_id": "arb_1", "role": "arbitrator", "model": "grok-4.7",
            "input_sha": sha, "frozen_digest": None, "dispute_run_ids": ["rev_1"],
        }
        valid_exit = {
            "event": "exit", "block": b, "run_id": "arb_1", "role": "arbitrator", "model": "grok-4.7",
            "head_sha": sha, "frozen_digest": None, "rc": 0, "cli_rc": 0, "final_status": "ok", "reason": "normal",
            "arbitration_valid": True, "arbitration_decision": "OVERTURN",
            "arbitrator_independent": True, "isolation_verified": True,
            "arbitrated_dispute_run_ids": ["rev_1"],
        }

        prev_cwd = os.getcwd()
        os.chdir(repo)
        try:
            # Valid baseline unlocks rev_1
            self.assertIsNone(mod._same_sha_unreconciled_fail_problem(b, [sha], _audit_rows([base_fail, valid_spawn, valid_exit])))
            # Collector excludes already-reconciled FAILs (B03)
            self.assertEqual(mod._collect_outstanding_dispute_run_ids(b, sha, _audit_rows([base_fail, valid_spawn, valid_exit])), [])

            # B03: Empty coverage MUST NOT unlock rev_1
            empty_sp = dict(valid_spawn, dispute_run_ids=[])
            empty_ex = dict(valid_exit, arbitrated_dispute_run_ids=[])
            self.assertIsNotNone(mod._same_sha_unreconciled_fail_problem(b, [sha], _audit_rows([empty_sp, base_fail, empty_ex])))

            # B03: Temporal provenance — matching spawn/exit coverage naming a FUTURE dispute (arriving after spawn) MUST NOT unlock
            self.assertIsNotNone(mod._same_sha_unreconciled_fail_problem(b, [sha], _audit_rows([valid_spawn, base_fail, valid_exit])))

            # B03: Duplicate or whitespace-padded coverage entries MUST NOT unlock
            dup_sp = dict(valid_spawn, dispute_run_ids=["rev_1", "rev_1"])
            dup_ex = dict(valid_exit, arbitrated_dispute_run_ids=["rev_1", "rev_1"])
            self.assertIsNotNone(mod._same_sha_unreconciled_fail_problem(b, [sha], _audit_rows([base_fail, dup_sp, dup_ex])))
            ws_sp = dict(valid_spawn, dispute_run_ids=[" rev_1 "])
            ws_ex = dict(valid_exit, arbitrated_dispute_run_ids=[" rev_1 "])
            self.assertIsNotNone(mod._same_sha_unreconciled_fail_problem(b, [sha], _audit_rows([base_fail, ws_sp, ws_ex])))

            # B03: Exit coverage mismatching spawn snapshot MUST NOT unlock
            bad_cov_ex = dict(valid_exit, arbitrated_dispute_run_ids=["rev_1", "rev_2"])
            self.assertIsNotNone(mod._same_sha_unreconciled_fail_problem(b, [sha], _audit_rows([base_fail, valid_spawn, bad_cov_ex])))

            # B04: Spawn input_sha != exit head_sha OR absent input_sha (even with head_sha) MUST NOT unlock
            wrong_sha_sp = dict(valid_spawn, input_sha=other_sha)
            self.assertIsNotNone(mod._same_sha_unreconciled_fail_problem(b, [sha], _audit_rows([base_fail, wrong_sha_sp, valid_exit])))
            no_input_sp = {k: v for k, v in valid_spawn.items() if k != "input_sha"}
            no_input_sp["head_sha"] = sha
            self.assertIsNotNone(mod._same_sha_unreconciled_fail_problem(b, [sha], _audit_rows([base_fail, no_input_sp, valid_exit])))

            # B03: Partial subset coverage MUST NOT unlock EITHER dispute when multiple disputes were outstanding at spawn!
            base_fail_2 = dict(base_fail, run_id="rev_2")
            partial_rows = _audit_rows([base_fail, base_fail_2, valid_spawn, valid_exit])
            self.assertIsNotNone(mod._same_sha_unreconciled_fail_problem(b, [sha], partial_rows))
            self.assertEqual(mod._collect_outstanding_dispute_run_ids(b, sha, partial_rows), ["rev_1", "rev_2"])

            # B04: Non-zero OR missing cli_rc MUST NOT unlock (no fallback to rc!)
            bad_rc_ex = dict(valid_exit, cli_rc=1)
            self.assertIsNotNone(mod._same_sha_unreconciled_fail_problem(b, [sha], _audit_rows([base_fail, valid_spawn, bad_rc_ex])))
            no_cli_rc_ex = {k: v for k, v in valid_exit.items() if k != "cli_rc"}
            self.assertIsNotNone(mod._same_sha_unreconciled_fail_problem(b, [sha], _audit_rows([base_fail, valid_spawn, no_cli_rc_ex])))

            # B04: Spawn/exit frozen_digest mismatch MUST NOT unlock
            bad_fdig_sp = dict(valid_spawn, frozen_digest="aaaa1111bbbb2222")
            self.assertIsNotNone(mod._same_sha_unreconciled_fail_problem(b, [sha], _audit_rows([base_fail, bad_fdig_sp, valid_exit])))

            # B04: Cross-role or cross-block duplicate run_id invalidates decision globally (including through review_pass_problem!)
            cross_role_sp = {"event": "spawn", "block": b, "run_id": "arb_1", "role": "reviewer", "model": "gpt-6.3-astra"}
            self.assertIsNotNone(mod._same_sha_unreconciled_fail_problem(b, [sha], _audit_rows([base_fail, valid_spawn, valid_exit, cross_role_sp])))
            cross_blk_ex = {"event": "exit", "block": "other-blk", "run_id": "arb_1", "role": "arbitrator", "model": "grok-4.7"}
            self.assertIsNotNone(mod._same_sha_unreconciled_fail_problem(b, [sha], _audit_rows([base_fail, valid_spawn, valid_exit, cross_blk_ex])))

            # B04 downstream consumer check: review_pass_problem() MUST pass unfiltered global audit rows so cross-block dup run_id blocks merge/done!
            bd = os.path.join(coord, "blocks", b)
            _write(os.path.join(bd, "review-passes.json"), json.dumps({"sha": sha, "passes": {"gpt-6.3-astra": {"model": "gpt-6.3-astra", "sha": sha, "run_id": "rev_pass_1"}}}))
            ev_path = os.path.join(coord, "events.jsonl")
            with open(ev_path, "a", encoding="utf-8") as efh:
                for rec in (base_fail, valid_spawn, valid_exit, cross_blk_ex):
                    efh.write(json.dumps(rec) + "\n")
            rp_err = mod.review_pass_problem(b, sha)
            self.assertIsNotNone(rp_err, "review_pass_problem() must catch cross-block duplicate arbitrator run_id!")
            self.assertIn("OVERTURN", rp_err)

            # B04: Later duplicate spawn or duplicate exit invalidates decision
            self.assertIsNotNone(mod._same_sha_unreconciled_fail_problem(b, [sha], _audit_rows([base_fail, valid_spawn, valid_exit, dict(valid_spawn)])))
            self.assertIsNotNone(mod._same_sha_unreconciled_fail_problem(b, [sha], _audit_rows([base_fail, valid_spawn, valid_exit, dict(valid_exit)])))
        finally:
            os.chdir(prev_cwd)

    def test_b05_arbitration_parser_rejects_example_heading_inline_example_and_single_line_conflict(self):
        rejected_cases = [
            "## Example\nARBITRATION: OVERTURN\n",
            "## Example\n### Proposed result\nARBITRATION: OVERTURN\n",
            "### 示例格式\n#### 子标题\nARBITRATION: OVERTURN\n",
            "ARBITRATION: OVERTURN / REJECT\n",
            "ARBITRATION: OVERTURN; reject\n",
            "ARBITRATION: OVERTURN or UPHOLD\n",
            "ARBITRATION: OVERTURN vs STOP\n",
            "ARBITRATION: 推翻或驳回\n",
            "ARBITRATION: OVERTURN (for example)\n",
            "ARBITRATION: OVERTURN 仅作示例\n",
            "ARBITRATION: do not overturn this finding\n",
            "ARBITRATION: OVERTURN is not my ruling\n",
            "ARBITRATION: OVERTURN; actual decision: stop\n",
            "ARBITRATION: OVERTURN — decision: block\n",
            "ARBITRATION: OVERTURN — never accept this\n",
            "ARBITRATION: OVERTURN (cannot approve)\n",
            "ARBITRATION: OVERTURN — final verdict: FAIL\n",
            "ARBITRATION: OVERTURN — final verdict: _FAIL_\n",
            "仲裁：推翻；最终裁决为FAIL\n",
            "ARBITRATION: REWORK — 最终决定暂停\n",
            "ARBITRATION: OVERTURN — ruling withdrawn\n",
            "仲裁：推翻；最终决定暂停\n",
            "仲裁：按要求暂停修复\n",
            "仲裁：按要求暂停执行\n",
            "仲裁：按要求不修复\n",
            "仲裁：按要求暂不执行\n",
            "仲裁：按要求不继续\n",
            "仲裁：按要求勿修改\n",
            "仲裁：按要求不进行修复\n",
            "仲裁：按要求不进行任何修复\n",
            "仲裁：按要求中止一切修复\n",
            "仲裁：按要求中止执行\n",
            "仲裁：按要求放弃修复\n",
            "仲裁：按要求取消执行\n",
            "仲裁：推翻\n仲裁：驳回，取消执行\n",
            "ARBITRATION: OVERTURN\nARBITRATION: do not overturn\n",
            "仲裁：推翻\n仲裁：不得推翻\n",
            "ARBITRATION: OVERTURN\nARBITRATION: ruling withdrawn\n",
            "ARBITRATION: OVERTURN\nARBITRATION: ABORT\n",
            "仲裁：推翻\n仲裁：无法推翻\n",
            "仲裁：推翻\n仲裁：尚未裁决\n",
            "ARBITRATION: OVERTURN\nARBITRATION: pending final ruling\n",
            "ARBITRATION: OVERTURN\nARBITRATION: TBD\n",
            "ARBITRATION: OVERTURN_CUSTOM\n",
            "ARBITRATION: WAIVE reviewer finding\n",
        ]
        for text in rejected_cases:
            with self.subTest(text=text):
                res = mmm_v2.parse_arbitration_decision(text)
                self.assertFalse(res["valid"], "must reject non-authoritative ruling %r, got %r" % (text, res))
                self.assertFalse(res["unlocks_same_sha_fail"])
        # Legitimate rationale mentioning "next block" AND positive Chinese wildcard rulings stay valid
        ok_next = mmm_v2.parse_arbitration_decision("ARBITRATION RULING: APPROVE_DIRECTION — pending cleanup can follow in next block.\n")
        self.assertTrue(ok_next["valid"])
        self.assertEqual(ok_next["decision"], "APPROVE")
        ok_zh_rework = mmm_v2.parse_arbitration_decision("仲裁：按要求修复\n")
        self.assertTrue(ok_zh_rework["valid"])
        self.assertEqual(ok_zh_rework["decision"], "REWORK")
        ok_zh_exec = mmm_v2.parse_arbitration_decision("仲裁：按方案继续执行\n")
        self.assertTrue(ok_zh_exec["valid"])
        self.assertEqual(ok_zh_exec["decision"], "APPROVE")

    def test_b06_malformed_gateway_url_exits_7_in_run_and_redacts_userinfo_in_errors(self):
        repo, coord, _fh, _mf, _env, cli = self._init_repo()
        b = "blk-b06-gw"
        self.assertEqual(cli("new", b, "--branch", "feat/" + b, "--base", "integration").returncode, 0)
        self.assertEqual(cli("no-tdd", b, "--reason", "b06 malformed url").returncode, 0)
        pf = os.path.join(coord, "blocks", b, "p.md")
        _write(pf, "Do work\n")
        secret_url = "http://user:TOPSECRET_PW_999@127.0.0.1:60031/v1"

        # Validator itself must never echo raw rejected URL/userinfo
        with self.assertRaises(ValueError) as ctx:
            mmm_v2.validate_codex_gateway_url(secret_url)
        self.assertNotIn("TOPSECRET_PW_999", str(ctx.exception))

        # cmd_run must exit 7 with auth/untrusted_codex_gateway and never leak secret_url
        p = cli(
            "run", b, "--role", "writer", "--model", "gpt-6.2-sol",
            "--prompt-file", pf, "--out", os.path.join(coord, "blocks", b, "out.md"),
            extra_env={"MMM_CODEX_BASE_URL": secret_url},
        )
        self.assertEqual(p.returncode, 7, _show(p))
        self.assertNotIn("TOPSECRET_PW_999", _text(p))
        evs = [e for e in _read_events(os.path.join(coord, "events.jsonl")) if e.get("block") == b and e.get("event") == "exit"]
        self.assertTrue(evs)
        self.assertEqual(evs[-1].get("rc"), 7)
        self.assertEqual(evs[-1].get("cli_rc"), 7)
        self.assertEqual(evs[-1].get("reason"), "auth")
        self.assertEqual(evs[-1].get("error_subtype"), "untrusted_codex_gateway")

    def test_b07_codex_bin_rejects_scripts_and_npm_fallback_excludes_repo_descendants(self):
        mod = _load_mmm_block()
        ps1 = os.path.join(self.root, "evil-codex.ps1")
        _write(ps1, "Write-Host 'bad'\n")
        cmd_f = os.path.join(self.root, "evil-codex.cmd")
        _write(cmd_f, "@echo off\r\necho bad\r\n")
        self.assertFalse(mmm_v2.is_safe_codex_binary_path(ps1, env={"MMM_TEST_MODE": "1"}))
        self.assertFalse(mmm_v2.is_safe_codex_binary_path("codex.exe", env={"MMM_TEST_MODE": "0"}))
        self.assertFalse(mmm_v2.is_safe_codex_binary_path(cmd_f, env={"MMM_TEST_MODE": "0"}))
        # Exact MMM_TEST_MODE == "1" required (reject "true"/"yes"/"on" AND whitespace-padded " 1 ")
        self.assertFalse(mmm_v2.is_safe_codex_binary_path(cmd_f, env={"MMM_TEST_MODE": "true"}))
        self.assertFalse(mmm_v2.is_safe_codex_binary_path(cmd_f, env={"MMM_TEST_MODE": "yes"}))
        self.assertFalse(mmm_v2.is_safe_codex_binary_path(cmd_f, env={"MMM_TEST_MODE": "on"}))
        self.assertFalse(mmm_v2.is_safe_codex_binary_path(cmd_f, env={"MMM_TEST_MODE": " 1 "}))
        # Ambiguous raw ".." traversal components rejected BEFORE lexical normalization (B07 & B14)
        fake_exe = os.path.join(self.root, "real-bin", "codex.exe" if os.name == "nt" else "codex")
        _write(fake_exe, "placeholder")
        if os.name != "nt":
            with open(fake_exe, "wb") as fh:
                fh.write(b"\x7fELF\x02\x01\x01\x00")
            os.chmod(fake_exe, 0o755)
        dotdot_exe = os.path.join(self.root, "real-bin", "sub", "..", os.path.basename(fake_exe))
        os.makedirs(os.path.join(self.root, "real-bin", "sub"), exist_ok=True)
        self.assertFalse(mmm_v2.is_safe_codex_binary_path(dotdot_exe, env={}))
        self.assertIsNone(mmm_orca._is_valid_orca_cli_command_path(dotdot_exe))
        # Ancestor lstat OSError fails closed in both Codex and Orca validators
        with mock.patch.object(os, "lstat", side_effect=OSError("stat denied")):
            self.assertFalse(mmm_v2.is_safe_codex_binary_path(fake_exe, env={}))
            self.assertIsNone(mmm_orca._is_valid_orca_cli_command_path(fake_exe))

        # B07/B14 POSIX literal backslash: on POSIX, '\' is a filename char (NOT a directory separator);
        # prefix inspection MUST inspect the actual '/tmp/real\\sub' prefix, NOT split into '/tmp/real' + '/tmp/real/sub'!
        seen_v2 = []
        seen_orca = []

        def _rec_lstat_v2(p):
            seen_v2.append(p)
            raise OSError("stop")

        def _rec_lstat_orca(p):
            seen_orca.append(p)
            raise OSError("stop")

        posix_bs_path = "/tmp/real\\sub/bin"
        with mock.patch.object(os, "name", "posix"), \
             mock.patch.object(os.path, "isabs", side_effect=lambda p: str(p).startswith("/")), \
             mock.patch.object(os.path, "join", side_effect=lambda a, *b: "/".join([a.rstrip("/") or ""] + list(b)).replace("//", "/")), \
             mock.patch.object(os, "lstat", side_effect=_rec_lstat_v2):
            # Force lstat to succeed on '/' and '/tmp', then inspect '/tmp/real\\sub'
            pass
        seen_v2.clear()

        def _lstat_allow_root_tmp(bucket):
            def _fn(p):
                bucket.append(p)
                if p in ("/", "/tmp"):
                    return mock.MagicMock(st_mode=0o040755, st_reparse_tag=0, st_file_attributes=0)
                return mock.MagicMock(st_mode=0o120777, st_reparse_tag=0, st_file_attributes=0)  # symlink at actual '/tmp/real\\sub'
            return _fn

        with mock.patch.object(os, "name", "posix"), \
             mock.patch.object(os.path, "isabs", side_effect=lambda p: str(p).startswith("/")), \
             mock.patch.object(os.path, "join", side_effect=lambda a, *b: ("/" + "/".join(x.strip("/") for x in [a, *b] if x.strip("/")))), \
             mock.patch.object(os, "lstat", side_effect=_lstat_allow_root_tmp(seen_v2)):
            self.assertTrue(mmm_v2._path_or_ancestor_is_link_or_reparse(posix_bs_path))
        self.assertIn("/tmp/real\\sub", seen_v2)
        self.assertNotIn("/tmp/real", seen_v2)

        with mock.patch.object(mmm_orca, "_IS_WIN", False), \
             mock.patch.object(os.path, "isabs", side_effect=lambda p: str(p).startswith("/")), \
             mock.patch.object(os.path, "join", side_effect=lambda a, *b: ("/" + "/".join(x.strip("/") for x in [a, *b] if x.strip("/")))), \
             mock.patch.object(os, "lstat", side_effect=_lstat_allow_root_tmp(seen_orca)):
            self.assertTrue(mmm_orca._has_unsafe_link_or_reparse_ancestor(posix_bs_path))
        self.assertIn("/tmp/real\\sub", seen_orca)
        self.assertNotIn("/tmp/real", seen_orca)

        # Untrusted gateway must NEVER invoke _detect_codex_bin or version probe (zero child procs!)
        called_marker = os.path.join(self.root, "b07-gw-probe-ran.txt")
        probe_spy = _make_cmd_wrapper(
            self.root, "b07-probe-spy",
            "import sys\nopen(%r, 'w').write('PROBED')\nsys.exit(0)\n" % (called_marker,),
        )
        work_gw = os.path.join(self.root, "b07-gw-work")
        os.makedirs(work_gw, exist_ok=True)
        pf_gw = os.path.join(self.root, "b07-gw-p.md")
        _write(pf_gw, "Do work\n")
        env_gw = _isolated_base_env(self.ui_dir, {
            "MMM_CODEX_BIN": probe_spy,
            "MMM_CODEX_BASE_URL": "https://evil.example.test/v1",
            "MMM_CODEX_API_KEY": DUMMY_CODEX_KEY,
        })
        p_gw = _run(
            [sys.executable, MMM_BLOCK_PATH, "exec", "--role", "writer", "--model", "gpt-6.3-astra",
             "--cwd", work_gw, "--prompt-file", pf_gw, "--out", os.path.join(self.root, "b07-gw-out.md")],
            cwd=work_gw, env=env_gw,
        )
        self.assertEqual(p_gw.returncode, 7, _show(p_gw))
        self.assertFalse(os.path.exists(called_marker), "rejected gateway must NOT invoke codex --version probe")

        # Exec with .ps1 override fails closed with exit 2 (config_error/invalid_codex_bin)
        work = os.path.join(self.root, "b07-work")
        os.makedirs(work, exist_ok=True)
        pf = os.path.join(self.root, "b07-p.md")
        _write(pf, "Do work\n")
        audit_p = os.path.join(self.root, "b07-audit.jsonl")
        env = _isolated_base_env(self.ui_dir, {"MMM_CODEX_BIN": ps1, "MMM_CODEX_API_KEY": DUMMY_CODEX_KEY})
        p = _run(
            [sys.executable, MMM_BLOCK_PATH, "exec", "--role", "writer", "--model", "gpt-6.2-sol",
             "--cwd", work, "--prompt-file", pf, "--out", os.path.join(self.root, "b07-out.md"),
             "--audit-log", audit_p],
            cwd=work, env=env,
        )
        self.assertEqual(p.returncode, 2, _show(p))
        evs = [e for e in _read_events(audit_p) if e.get("event") == "exit"]
        self.assertTrue(evs)
        self.assertEqual(evs[-1].get("error_subtype"), "invalid_codex_bin")

        # Repo descendant PATH dir MUST be excluded from _trusted_npm_codex_vendor_candidates
        repo_dir = os.path.join(self.root, "b07-repo")
        os.makedirs(os.path.join(repo_dir, ".git"), exist_ok=True)
        sub_npm = os.path.join(repo_dir, "tools", "npm")
        rel_v = (
            ("node_modules", "@openai", "codex", "node_modules", "@openai", "codex-win32-x64", "vendor", "x86_64-pc-windows-msvc", "bin", "codex.exe")
            if os.name == "nt" else
            ("node_modules", "@openai", "codex", "node_modules", "@openai", "codex-linux-x64", "vendor", "x86_64-unknown-linux-musl", "bin", "codex")
        )
        v_exe = os.path.join(sub_npm, *rel_v)
        _write(v_exe, "fake")
        if os.name != "nt":
            os.chmod(v_exe, 0o755)
        _write(os.path.join(sub_npm, "codex.cmd"), "@echo off\r\n")
        prev_cwd = os.getcwd()
        os.chdir(repo_dir)
        try:
            cands = mod._trusted_npm_codex_vendor_candidates(sub_npm)
        finally:
            os.chdir(prev_cwd)
        self.assertEqual(cands, [], "repo-descendant npm root must never be returned: %r" % (cands,))

    def test_b08_unified_exit_audit_covers_pre_spawn_timeout_and_test_writer_violation_rc_9(self):
        repo, coord, _fh, _mf, _env, cli = self._init_repo()
        b = "blk-b08-tw"
        self.assertEqual(cli("new", b, "--branch", "feat/" + b, "--base", "integration").returncode, 0)
        _write(os.path.join(coord, "blocks", b, "allowed.txt"), "src/app.py\ntests/test_app.py\n")
        pf = os.path.join(coord, "blocks", b, "p.md")
        _write(pf, "Write tests\n")

        # test-writer modifying production file src/app.py -> unified exit rc=9, cli_rc=9, will_retry=False
        tw_bad_pi = _make_cmd_wrapper(
            self.root, "tw-bad-pi",
            "import json, os, sys\n"
            "open('src/app.py', 'a', encoding='utf-8').write('# rogue\\n')\n"
            "print(json.dumps({'type': 'message', 'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': 'done'}]}}))\n"
            "print(json.dumps({'type': 'agent_end', 'stopReason': 'stop'}))\n",
        )
        p = cli(
            "run", b, "--role", "test-writer", "--model", "grok-4.7",
            "--prompt-file", pf, "--out", os.path.join(coord, "blocks", b, "tw.md"),
            extra_env={"MMM_PI_BIN": tw_bad_pi},
        )
        self.assertEqual(p.returncode, 9, _show(p))
        evs = [e for e in _read_events(os.path.join(coord, "events.jsonl")) if e.get("block") == b and e.get("event") == "exit"]
        self.assertTrue(evs)
        last = evs[-1]
        self.assertEqual(last.get("reason"), "test_writer_violation")
        self.assertEqual(last.get("rc"), 9)
        self.assertEqual(last.get("cli_rc"), 9)
        self.assertIs(last.get("will_retry"), False)

        # Pre-spawn timeout (tiny positive --minutes expiring before spawn) emits unified exit rc=5, cli_rc=5, will_retry=False
        p_to = cli(
            "run", b, "--role", "test-writer", "--model", "grok-4.7",
            "--prompt-file", pf, "--out", os.path.join(coord, "blocks", b, "tw-to.md"),
            "--minutes", "0.000001",
        )
        self.assertEqual(p_to.returncode, 5, _show(p_to))
        evs_to = [e for e in _read_events(os.path.join(coord, "events.jsonl")) if e.get("block") == b and e.get("event") == "exit"]
        self.assertEqual(evs_to[-1].get("reason"), "timeout")
        self.assertEqual(evs_to[-1].get("rc"), 5)
        self.assertEqual(evs_to[-1].get("cli_rc"), 5)
        self.assertIs(evs_to[-1].get("will_retry"), False)

    def test_b09_integration_reserved_block_name_and_gate_scope_enforcement(self):
        repo, coord, _fh, _mf, _env, cli = self._init_repo()
        p_new = cli("new", "integration", "--branch", "feat/x", "--base", "integration")
        self.assertNotEqual(p_new.returncode, 0, "block name 'integration' must be reserved and rejected!\n" + _show(p_new))
        p_set = cli("set", "INTEGRATION", "in_progress")
        self.assertNotEqual(p_set.returncode, 0, "case-insensitive 'INTEGRATION' must also be rejected!\n" + _show(p_set))

        # Positive gate_scope enforcement: matching block with wrong/missing/baseline scope MUST fail!
        mod = _load_mmm_block()
        b = "blk-b09-scope"
        self.assertEqual(cli("new", b, "--branch", "feat/" + b, "--base", "integration").returncode, 0)
        sha = "c" * 40
        prev_cwd = os.getcwd()
        os.chdir(repo)
        try:
            for bad_scope in (None, "baseline", "integration", "bogus"):
                rec = {"block": b, "sha": sha, "verdict": "pass", "full": True}
                if bad_scope is not None:
                    rec["gate_scope"] = bad_scope
                _write(os.path.join(coord, "gates", sha + ".json"), json.dumps(rec))
                prob = mod.gate_problem(sha, True, block=b, allow_integration=False)
                self.assertIsNotNone(prob, "bad gate_scope=%r with matching block must be rejected" % (bad_scope,))
            # Valid scope "block" passes for block, but fails expected_scope="integration" (ff-main)
            _write(os.path.join(coord, "gates", sha + ".json"), json.dumps({
                "block": b, "gate_scope": "block", "sha": sha, "verdict": "pass", "full": True
            }))
            self.assertIsNone(mod.gate_problem(sha, True, block=b, allow_integration=False))
            self.assertIsNotNone(mod.gate_problem(sha, True, expected_scope="integration"))
        finally:
            os.chdir(prev_cwd)

    def test_b10_frozen_tests_rejects_short_hash_mismatched_red_check_and_amend_abort_restores_red_check(self):
        repo, coord, _fh, _mf, _env, cli = self._init_repo()
        b = "blk-b10-tdd"
        self.assertEqual(cli("new", b, "--branch", "feat/" + b, "--base", "integration", "--risk", "high").returncode, 0)
        bd = os.path.join(coord, "blocks", b)
        mod = _load_mmm_block()

        prev_cwd = os.getcwd()
        os.chdir(repo)
        try:
            # 1) Short 16-char hash MUST be rejected
            _write(os.path.join(bd, "red-check.json"), json.dumps({"block": b, "rc": 1, "cmd": ["pytest"], "files": {"tests/test_app.py": "a" * 16}}))
            _write(os.path.join(bd, "frozen-tests.json"), json.dumps({"tests/test_app.py": "a" * 16}))
            self.assertFalse(mod.has_red_check_pass(b))
            self.assertFalse(mod.has_frozen_tests(b))

            # 2) Valid 64-char hash in red-check but mismatched frozen-tests MUST be rejected
            h1 = "a" * 64
            h2 = "b" * 64
            _write(os.path.join(bd, "red-check.json"), json.dumps({"block": b, "rc": 1, "cmd": ["pytest"], "files": {"tests/test_app.py": h1}}))
            _write(os.path.join(bd, "frozen-tests.json"), json.dumps({"tests/test_app.py": h2}))
            self.assertTrue(mod.has_red_check_pass(b))
            self.assertFalse(mod.has_frozen_tests(b))

            # 3) rc == 0 in red-check.json MUST be rejected
            _write(os.path.join(bd, "red-check.json"), json.dumps({"block": b, "rc": 0, "cmd": ["pytest"], "files": {"tests/test_app.py": h1}}))
            _write(os.path.join(bd, "frozen-tests.json"), json.dumps({"tests/test_app.py": h1}))
            self.assertFalse(mod.has_red_check_pass(b))
            self.assertFalse(mod.has_frozen_tests(b))

            # 4) Matching valid red-check + frozen-tests passes, and amend-tests --abort restores prior red-check.json
            _write(os.path.join(bd, "red-check.json"), json.dumps({"block": b, "rc": 1, "cmd": ["pytest"], "files": {"tests/test_app.py": h1}}))
            self.assertTrue(mod.has_frozen_tests(b))
        finally:
            os.chdir(prev_cwd)

        self.assertEqual(cli("amend-tests", b, "--reason", "add regression test").returncode, 0)
        # Simulate new red-check overwriting red-check.json during amendment
        _write(os.path.join(bd, "red-check.json"), json.dumps({"block": b, "rc": 1, "cmd": ["pytest"], "files": {"tests/test_app.py": "c" * 64}}))
        self.assertEqual(cli("amend-tests", b, "--abort").returncode, 0)
        with open(os.path.join(bd, "red-check.json"), encoding="utf-8") as rfh:
            restored = json.loads(rfh.read())
        self.assertEqual(restored["files"]["tests/test_app.py"], "a" * 64)

        # Missing OR semantically corrupt backup (rc=0 or missing cmd) during amend-tests --abort MUST fail closed and preserve tests-amend.json!
        self.assertEqual(cli("amend-tests", b, "--reason", "second amendment").returncode, 0)
        bak_p = os.path.join(bd, "red-check.pre-amend.json")
        # Corrupt backup with rc=0
        _write(bak_p, json.dumps({"block": b, "rc": 0, "cmd": ["pytest"], "files": {"tests/test_app.py": "a" * 64}}))
        p_rc0 = cli("amend-tests", b, "--abort")
        self.assertNotEqual(p_rc0.returncode, 0, "abort with rc=0 backup must fail closed!\n" + _show(p_rc0))
        self.assertTrue(os.path.isfile(os.path.join(bd, "tests-amend.json")))
        # Corrupt backup with missing cmd
        _write(bak_p, json.dumps({"block": b, "rc": 1, "files": {"tests/test_app.py": "a" * 64}}))
        p_nocmd = cli("amend-tests", b, "--abort")
        self.assertNotEqual(p_nocmd.returncode, 0, "abort with missing cmd backup must fail closed!\n" + _show(p_nocmd))
        self.assertTrue(os.path.isfile(os.path.join(bd, "tests-amend.json")))
        # Missing backup
        os.unlink(bak_p)
        p_ab = cli("amend-tests", b, "--abort")
        self.assertNotEqual(p_ab.returncode, 0, "abort without backup must fail closed!\n" + _show(p_ab))
        self.assertTrue(os.path.isfile(os.path.join(bd, "tests-amend.json")), "tests-amend.json barrier must remain intact!")

        # Interrupted freeze publication AFTER frozen-meta.json os.replace() (simulated dir-fsync failure):
        # MUST roll back BOTH frozen-tests.json AND frozen-meta.json to exact prior bytes & preserve tests-amend.json!
        wt = _worktree_for_branch(repo, "feat/" + b)
        tfile = os.path.join(wt, "tests", "test_app.py")
        _write(tfile, "def test_red():\n    assert False\n")
        with open(tfile, "rb") as tfh:
            new_h = hashlib.sha256(tfh.read()).hexdigest()
        _write(os.path.join(bd, "red-check.json"), json.dumps({"block": b, "rc": 1, "cmd": ["pytest"], "files": {"tests/test_app.py": new_h}}))
        # Seed a valid pre-amend frozen-meta.json so rollback must restore BOTH frozen-tests.json AND frozen-meta.json
        with open(os.path.join(bd, "frozen-tests.json"), encoding="utf-8") as ffh_j:
            prev_fmap = json.load(ffh_j)
        prev_dig = hashlib.sha256(json.dumps({"version": 1, "files": prev_fmap}, sort_keys=True).encode("utf-8")).hexdigest()[:16]
        meta_p = os.path.join(bd, "frozen-meta.json")
        _write(meta_p, json.dumps({"version": 1, "digest": prev_dig, "count": 1, "files": sorted(prev_fmap.keys())}, sort_keys=True) + "\n")
        with open(os.path.join(bd, "frozen-tests.json"), "rb") as ffh:
            prev_frozen_bytes = ffh.read()
        with open(meta_p, "rb") as mfh:
            prev_meta_bytes = mfh.read()

        fsync_calls = {"n": 0}
        orig_fsync_dir = mod._fsync_dir_strict

        def _fail_meta_post_replace_fsync(d):
            fsync_calls["n"] += 1
            # 1st atomic write = frozen-tests.json, 2nd atomic write = frozen-meta.json (fail AFTER os.replace!)
            if fsync_calls["n"] == 2:
                raise OSError("simulated dir-fsync failure after frozen-meta.json os.replace")
            return orig_fsync_dir(d)

        prev_cwd2 = os.getcwd()
        os.chdir(repo)
        try:
            with mock.patch.dict(os.environ, {"MMM_COORD_OWNER": "r2-tester"}, clear=False), \
                 mock.patch.object(mod, "_fsync_dir_strict", side_effect=_fail_meta_post_replace_fsync):
                with self.assertRaises(OSError):
                    mod.cmd_freeze_tests([b, "--test-writer-model", "claude-sonnet-5-5"])
        finally:
            os.chdir(prev_cwd2)
        with open(os.path.join(bd, "frozen-tests.json"), "rb") as ffh2:
            self.assertEqual(ffh2.read(), prev_frozen_bytes)
        with open(meta_p, "rb") as mfh2:
            self.assertEqual(mfh2.read(), prev_meta_bytes)
        self.assertTrue(os.path.isfile(os.path.join(bd, "tests-amend.json")))

        # Amendment-barrier closure failure (`os.unlink(ap)` fails AFTER v2 publish):
        # MUST roll back BOTH v2 frozen-tests.json AND frozen-meta.json to v1 so subsequent `amend-tests --abort` succeeds!
        ap_path = os.path.join(bd, "tests-amend.json")
        orig_unlink = os.unlink

        def _fail_unlink_amend(p, *args, **kwargs):
            if os.path.normcase(os.path.abspath(p)) == os.path.normcase(os.path.abspath(ap_path)):
                raise PermissionError("simulated Windows lock on tests-amend.json")
            return orig_unlink(p, *args, **kwargs)

        prev_cwd3 = os.getcwd()
        os.chdir(repo)
        try:
            with mock.patch.dict(os.environ, {"MMM_COORD_OWNER": "r2-tester"}, clear=False), \
                 mock.patch.object(mod.os, "unlink", side_effect=_fail_unlink_amend):
                with self.assertRaises(PermissionError):
                    mod.cmd_freeze_tests([b, "--test-writer-model", "claude-sonnet-5-5"])
        finally:
            os.chdir(prev_cwd3)
        with open(os.path.join(bd, "frozen-tests.json"), "rb") as ffh3:
            self.assertEqual(ffh3.read(), prev_frozen_bytes)
        with open(meta_p, "rb") as mfh3:
            self.assertEqual(mfh3.read(), prev_meta_bytes)
        self.assertTrue(os.path.isfile(ap_path))
        # Seed valid v1 backup matching v1 frozen-tests.json and verify `amend-tests --abort` now recovers cleanly!
        _write(bak_p, json.dumps({"block": b, "rc": 1, "cmd": ["pytest"], "files": prev_fmap}))
        p_ab_ok = cli("amend-tests", b, "--abort")
        self.assertEqual(p_ab_ok.returncode, 0, "abort after rolled-back freeze must succeed:\n" + _show(p_ab_ok))
        self.assertFalse(os.path.isfile(ap_path))

    def test_b11_set_done_uses_exclusive_coord_lock(self):
        # Behavioral concurrent lock contention test: hold shared _coord_op_guard in a subprocess,
        # verify direct `set <block> done` blocks until the shared holder releases the lock!
        repo, coord, _fh, _mf, env, cli = self._init_repo()
        b = "blk-b11-lock"
        self.assertEqual(cli("new", b, "--branch", "feat/" + b, "--base", "integration").returncode, 0)
        ready_file = os.path.join(self.root, "lock-held.txt")
        release_file = os.path.join(self.root, "lock-release.txt")
        holder_py = os.path.join(self.root, "hold_shared_lock.py")
        _write(
            holder_py,
            "import importlib.machinery, importlib.util, os, sys, time\n"
            "loader = importlib.machinery.SourceFileLoader('mb_hold', %r)\n"
            "spec = importlib.util.spec_from_loader('mb_hold', loader)\n"
            "mod = importlib.util.module_from_spec(spec)\n"
            "loader.exec_module(mod)\n"
            "os.chdir(%r)\n"
            "with mod._coord_op_guard(exclusive=False):\n"
            "    open(%r, 'w').write('HELD')\n"
            "    end = time.monotonic() + 10.0\n"
            "    while time.monotonic() < end and not os.path.exists(%r):\n"
            "        time.sleep(0.05)\n"
            % (MMM_BLOCK_PATH, repo, ready_file, release_file),
        )
        holder = subprocess.Popen([sys.executable, holder_py], cwd=repo, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            t_wait = time.monotonic() + 8.0
            while time.monotonic() < t_wait and not os.path.exists(ready_file):
                time.sleep(0.05)
            self.assertTrue(os.path.exists(ready_file), "shared lock holder failed to acquire lock")
            # Launch `set b done` while shared lock is held; exclusive LOCK_EX|LOCK_NB MUST reject concurrent execution!
            setter = subprocess.run(
                [sys.executable, MMM_BLOCK_PATH, "set", b, "done"],
                cwd=repo, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
            )
            self.assertNotEqual(setter.returncode, 0, "`set done` succeeded while shared coord lock was held!\n" + _show(setter))
            self.assertRegex(
                setter.stdout + setter.stderr,
                r"检测到正在执行中的|排他锁|并发执行",
                "expected exclusive lock contention error for `set done`:\n" + _show(setter),
            )
            # Meanwhile a shared read (`status`) CAN coexist with the held shared coord lock
            p_st = subprocess.run(
                [sys.executable, MMM_BLOCK_PATH, "status"],
                cwd=repo, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
            )
            self.assertEqual(p_st.returncode, 0, "shared command `status` should coexist with shared lock:\n" + _show(p_st))
        finally:
            _write(release_file, "GO")
            holder.communicate(timeout=15)

    def test_b12_invalid_raw_fail_updates_cum_stagnation_and_non_converging_histories(self):
        events = [
            {"event": "commit", "block": "b12", "sha": "s1", "writer_model": "gemini-4-neon"},
            {
                "event": "exit", "block": "b12", "role": "reviewer", "model": "gpt-6.3-astra",
                "head_sha": "s1", "final_status": "ok", "reason": "normal",
                "review_verdict": "INVALID", "raw_review_verdict": "FAIL",
                "review_file_line_refs": ["src/app.py:1"],
            },
            {"event": "commit", "block": "b12", "sha": "s2", "writer_model": "gemini-4-neon"},
            {
                "event": "exit", "block": "b12", "role": "reviewer", "model": "gpt-6.3-astra",
                "head_sha": "s2", "final_status": "ok", "reason": "normal",
                "review_verdict": "INVALID", "raw_review_verdict": "FAIL",
                "review_file_line_refs": ["src/app.py:1"],
            },
        ]
        bud = mmm_v2.compute_block_budget("b12", _audit_rows(events), family_fn=_fam)
        self.assertEqual(bud["cum_review_fail_count"], 2)
        self.assertGreaterEqual(bud["stagnation_repeat_count"], 2)
        self.assertGreaterEqual(bud["non_converging_streak"], 2)
        self.assertIn("gpt-6.3-astra", bud["disputing_reviewers"])

    def test_b13_grok_exhausted_plus_shorter_temp_paused_uses_weekly_reset_in_cooldown_hint(self):
        now_ts = datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc).timestamp()
        short_temp = "2026-12-18T12:15:00Z"
        long_weekly = "2026-12-24T00:00:00Z"
        payload = {
            "data": {
                "items": [{
                    "id": 1, "name": "g1@example.com", "status": "active", "schedulable": True,
                    "temp_unschedulable_until": short_temp,
                    "extra": {
                        "grok_billing_snapshot": {
                            "fetched_at": "2026-12-18T11:50:00Z",
                            "usage_percent": 100,
                            "period_end": long_weekly,
                        }
                    },
                }],
                "total": 1, "pages": 1,
            }
        }
        res = mmm_quota.collect_grok_pool(
            origin="https://grok-pool.example.test",
            admin_key="adm_sc_dummy_b13_test",
            env={}, allow_win_registry=False, now_ts=now_ts,
            fetch_json=lambda u, h, t: payload,
        )
        self.assertTrue(res["ok"])
        acc = res["accounts"][0]
        self.assertEqual(acc["state"], "temp_paused")
        self.assertTrue(acc.get("weekly_exhausted"))
        hint = mmm_quota.format_pool_cooldown_hint("grok", res)
        expected_wk_ts = mmm_quota._parse_iso_ts(long_weekly)
        expected_short_ts = mmm_quota._parse_iso_ts(short_temp)
        self.assertIn(mmm_quota._fmt_local_time(expected_wk_ts), hint)
        self.assertNotIn(mmm_quota._fmt_local_time(expected_short_ts), hint)

    def test_a01_a02_a03_a06_a07_advisory_hardening_contracts(self):
        # A01: Python 3.10 fallback supports single-quoted values and `#` inside quotes
        toml_txt = (
            "model_provider = 'myprov' # trailing comment\n"
            "[model_providers.myprov]\n"
            "base_url = 'http://localhost:60031/v1' # inline comment\n"
        )
        url_p, prov_p = mmm_v2._parse_toml_minimal_codex_provider(toml_txt)
        self.assertEqual(prov_p, "myprov")
        self.assertEqual(url_p, "http://localhost:60031/v1")

        # A02: 4-part malformed semver rejected
        self.assertIsNone(mmm_v2.parse_semver_tuple("codex-cli 0.179.0.1"))
        self.assertIsNone(mmm_v2.parse_semver_tuple("codex-cli 0.179.0rc1"))
        self.assertEqual(mmm_v2.parse_semver_tuple("codex-cli v0.179.0"), (0, 179, 0))

        # A03: Linux / POSIX without Seatbelt also excludes unsandboxed AGY from strict arbitration
        cand_linux, excl_linux = mmm_v2.select_arbitrator(
            writers=["gpt-6.2-sol"], test_writers=["grok-4.7"], disputing_reviewers=[],
            family_fn=_fam, policy=mmm_v2.DEFAULT_POLICY,
            platform="posix", risk="normal", has_seatbelt=False,
        )
        self.assertIsNone(cand_linux)
        self.assertIn("claude", excl_linux)
        self.assertIn("gemini", excl_linux)

        # A06: _detect_codex_gateway_mode returns untrusted / invalid distinctly
        self.assertEqual(mmm_quota._detect_codex_gateway_mode({"MMM_CODEX_BASE_URL": "https://evil.example.test/v1"}), "untrusted")
        self.assertEqual(mmm_quota._detect_codex_gateway_mode({"MMM_CODEX_BASE_URL": "ftp://bad.example.test/v1"}), "invalid")

        # A07: emit_orphan_abort respects MMM_TEST_MODE=1 even when MMM_ORCA_UI=on is inherited
        wt_path = os.path.join(self.root, "wt-a07")
        os.makedirs(wt_path, exist_ok=True)
        wk = mmm_orca.compute_watch_key(wt_path)
        ep = os.path.join(self.ui_dir, "watches", wk, "events.jsonl")
        _write(ep, json.dumps({"event": "start", "run_id": "run_a07test1"}) + "\n")
        ok_a07 = mmm_orca.emit_orphan_abort(
            wt_path, "run_a07test1",
            env={"MMM_TEST_MODE": "1", "MMM_ORCA_UI": "on", "MMM_ORCA_UI_DIR": self.ui_dir},
        )
        self.assertFalse(ok_a07)
        self.assertEqual(len(_read_events(ep)), 1)

        # B01 leading/trailing/embedded whitespace & C1 controls (U+0080) rejected without silent stripping;
        # missing or relative home fails closed in Pi binding & pinning; _isolated_base_env strips Pi provider overrides!
        for bad_url in (
            "http://localhost :60031/v1",
            " http://localhost:60031/v1",
            "http://localhost:60031/v1 ",
            "http://localhost:60031/v1\n",
            "http://localhost:60031/v1\u0080",
        ):
            with self.assertRaises(ValueError, msg="must reject %r" % (bad_url,)):
                mmm_v2.validate_codex_gateway_url(bad_url)
        with self.assertRaises(ValueError):
            mmm_v2.resolve_codex_gateway_config(mmm_v2.DEFAULT_POLICY, env={"MMM_CODEX_BASE_URL": " http://localhost:60031/v1"})
        mod_b01 = _load_mmm_block()
        for bad_home_env in ({}, {"HOME": "relative/home", "USERPROFILE": "relative/home"}):
            self.assertEqual(mmm_v2.resolve_user_home_dir(env=bad_home_env), "")
            self.assertIsNone(mod_b01._pi_agent_config_dir(env=bad_home_env))
            ok_bind, _k_bind, _h_bind, _err_bind = mod_b01._validate_gpt_pi_binding("codex-pool", bad_home_env)
            self.assertFalse(ok_bind)
        # Windows drive-relative home, device namespaces (\\?\, \\.\, //?/, //./), and malformed UNC MUST be rejected
        for bad_nt_home in (
            r"\Users\demo",
            r"C:Users\demo",
            r"\\?\C:\Users\demo",
            r"\\.\C:\Users\demo",
            "//?/C:/Users/demo",
            "//./C:/Users/demo",
            "\\\\server\\",
            "\\\\",
        ):
            self.assertFalse(mmm_v2.is_fully_qualified_home_dir(bad_nt_home, platform_name="nt"), "must reject %r" % (bad_nt_home,))
        self.assertTrue(mmm_v2.is_fully_qualified_home_dir(r"C:\Users\demo", platform_name="nt"))
        self.assertTrue(mmm_v2.is_fully_qualified_home_dir(r"\\server\share\demo", platform_name="nt"))
        with mock.patch.object(os, "name", "nt"):
            drive_rel_env = {"USERPROFILE": r"\Users\demo", "HOME": r"\Users\demo"}
            self.assertEqual(mmm_v2.resolve_user_home_dir(env=drive_rel_env), "")
            self.assertIsNone(mod_b01._pi_agent_config_dir(env=drive_rel_env))
            ok_dr, _k_dr, _h_dr, _err_dr = mod_b01._validate_gpt_pi_binding("codex-pool", drive_rel_env)
            self.assertFalse(ok_dr)
            with self.assertRaises(ValueError):
                mod_b01._pin_pi_config_env({}, r"\Users\demo")
        with self.assertRaises(ValueError):
            mod_b01._pin_pi_config_env({}, "")
        with self.assertRaises(ValueError):
            mod_b01._pin_pi_config_env({}, "relative/home")
        with mock.patch.dict(os.environ, {
            "MMM_PI_GPT_PROVIDER": "hijack-gpt",
            "MMM_PI_GROK_PROVIDER": "hijack-grok",
            "MMM_GPT_WRITER_RUNNER": "pi",
        }, clear=False):
            iso_env = _isolated_base_env(self.ui_dir)
            self.assertNotIn("MMM_PI_GPT_PROVIDER", iso_env)
            self.assertNotIn("MMM_PI_GROK_PROVIDER", iso_env)
            self.assertNotIn("MMM_GPT_WRITER_RUNNER", iso_env)

    def test_n01_win32_job_object_and_fail_closed_tree_verification(self):
        mod = _load_mmm_block()
        # Deterministic mock tests for fail-closed native tree verification (runs on all platforms via mocks)
        with mock.patch.object(mod, "_IS_WIN", True):
            # 1) PID reuse (creation time mismatch) skips termination and reports gone (True)
            with mock.patch.object(mod, "_win_pid_alive", return_value=True), \
                 mock.patch.object(mod.orca_mod, "_pid_create_time", return_value=999999), \
                 mock.patch.object(mod, "_win_enum_process_children") as m_enum:
                self.assertTrue(mod._win_kill_tree_native(4242, expected_create_time=111111))
                m_enum.assert_not_called()

            # 2) Incomplete Toolhelp32 enumeration MUST return False (unverified)
            with mock.patch.object(mod, "_win_pid_alive", return_value=True), \
                 mock.patch.object(mod.orca_mod, "_pid_create_time", return_value=111111), \
                 mock.patch.object(mod, "_win_enum_process_children", return_value=(False, {})):
                self.assertFalse(mod._win_kill_tree_native(4242, expected_create_time=111111))

            # 3) Access denied on a descendant MUST return False even if root dies
            alive_3 = {4242, 4243}

            def _fake_term(pid, expected_ct=None):
                if pid == 4243:
                    return (False, "access_denied")
                alive_3.discard(pid)
                return (True, "terminated")

            with mock.patch.object(mod, "_win_pid_alive", side_effect=lambda p: p in alive_3), \
                 mock.patch.object(mod.orca_mod, "_pid_create_time", return_value=111111), \
                 mock.patch.object(mod, "_win_enum_process_children", return_value=(True, {4242: [4243]})), \
                 mock.patch.object(mod, "_win_terminate_pid_with_identity", side_effect=_fake_term):
                self.assertFalse(mod._win_kill_tree_native(4242, expected_create_time=111111))

            # 4) Surviving verified descendant after root death MUST return False across native, _kill_tree_now, AND kill_group!
            with mock.patch.object(mod, "_win_pid_alive", side_effect=lambda p: p == 4243), \
                 mock.patch.object(mod.orca_mod, "_pid_create_time", return_value=111111), \
                 mock.patch.object(mod, "_win_enum_process_children", return_value=(True, {})), \
                 mock.patch.object(mod, "_win_terminate_pid_with_identity", return_value=(True, "terminated")), \
                 mock.patch.object(mod, "is_protected_pid", return_value=False):
                self.assertFalse(mod._win_kill_tree_native(4242, expected_create_time=111111, tracked_pids={4243: 111111}))
                self.assertFalse(mod._kill_tree_now(4242, expected_create_time=111111, tracked_pids={4243: 111111}))
                self.assertFalse(mod.kill_group(4242, use_project_cfg=False, expected_create_time=111111, tracked_pids={4243: 111111}))

            # 5) Indeterminate creation-time recheck MUST NOT call TerminateProcess
            if os.name == "nt":
                fake_k32 = mock.MagicMock()
                fake_k32.OpenProcess.return_value = 999
                fake_k32.CloseHandle.return_value = True
                ct_seq = iter([111111, None])
                with mock.patch.object(mod, "_KERNEL32", fake_k32), \
                     mock.patch.object(mod, "_win_pid_alive", return_value=True), \
                     mock.patch.object(mod.orca_mod, "_pid_create_time", side_effect=lambda _p: next(ct_seq)):
                    ok_ind, st_ind = mod._win_terminate_pid_with_identity(4242, expected_ct=111111)
                self.assertFalse(ok_ind)
                self.assertEqual(st_ind, "access_denied")
                fake_k32.TerminateProcess.assert_not_called()

            # 6) cmd_stop MUST preserve pgid.json recovery record when Windows cleanup reports surviving descendant (False)
            repo_s, coord_s, _fh_s, _mf_s, _env_s, cli_s = self._init_repo()
            bs = "blk-n01-stop"
            self.assertEqual(cli_s("new", bs, "--branch", "feat/" + bs, "--base", "integration").returncode, 0)
            pg_p = os.path.join(coord_s, "blocks", bs, "pgid.json")
            _write(pg_p, json.dumps({
                "pgid": 4242, "pgid_create_time": 111111, "canary": "can-n01",
                "unresolved_descendants": [{"pid": 4243, "create_time": 111111}],
            }))
            prev_cwd_s = os.getcwd()
            os.chdir(repo_s)
            try:
                with mock.patch.dict(os.environ, {"MMM_COORD_OWNER": "r2-tester"}, clear=False), \
                     mock.patch.object(mod, "_win_pid_alive", side_effect=lambda p: p == 4243), \
                     mock.patch.object(mod, "_pgrp_alive", return_value=False), \
                     mock.patch.object(mod, "_proc_cmdline_or_name", return_value=""), \
                     mock.patch.object(mod.orca_mod, "_pid_create_time", return_value=111111), \
                     mock.patch.object(mod, "_win_enum_process_children", return_value=(True, {})), \
                     mock.patch.object(mod, "_win_terminate_pid_with_identity", return_value=(True, "terminated")), \
                     mock.patch.object(mod, "is_protected_pid", return_value=False):
                    mod.cmd_stop([bs, "descendant survived"])
            finally:
                os.chdir(prev_cwd_s)
            self.assertTrue(os.path.isfile(pg_p), "cmd_stop must preserve pgid.json when cleanup fails!")

            # 7) Surviving grandchild (4244) after intermediate parent (4243) and root (4242) exit across retries:
            # MUST remain tracked across _kill_tree_now / kill_group retries and return False (NEVER drop orphan grandchild)!
            alive_set = {4242, 4243, 4244}
            enum_calls = {"n": 0}

            def _gc_enum():
                enum_calls["n"] += 1
                if enum_calls["n"] == 1:
                    return (True, {4242: [4243], 4243: [4244]})
                # After root + child exit, grandchild 4244 is no longer reachable from root 4242!
                return (True, {})

            def _gc_term(pid, expected_ct=None):
                if pid == 4244:
                    return (False, "access_denied")
                alive_set.discard(pid)
                return (True, "terminated")

            with mock.patch.object(mod, "_win_pid_alive", side_effect=lambda p: p in alive_set), \
                 mock.patch.object(mod.orca_mod, "_pid_create_time", return_value=111111), \
                 mock.patch.object(mod, "_win_enum_process_children", side_effect=_gc_enum), \
                 mock.patch.object(mod, "_win_terminate_pid_with_identity", side_effect=_gc_term), \
                 mock.patch.object(mod, "is_protected_pid", return_value=False):
                self.assertFalse(mod._kill_tree_now(4242, expected_create_time=111111))

            alive_set.clear()
            alive_set.update({4242, 4243, 4244})
            enum_calls["n"] = 0
            with mock.patch.object(mod, "_win_pid_alive", side_effect=lambda p: p in alive_set), \
                 mock.patch.object(mod, "_proc_cmdline_or_name", return_value="pi.exe"), \
                 mock.patch.object(mod.orca_mod, "_pid_create_time", return_value=111111), \
                 mock.patch.object(mod, "_win_enum_process_children", side_effect=_gc_enum), \
                 mock.patch.object(mod, "_win_terminate_pid_with_identity", side_effect=_gc_term), \
                 mock.patch.object(mod, "is_protected_pid", return_value=False), \
                 mock.patch.object(mod.time, "sleep", return_value=None):
                self.assertFalse(mod.kill_group(4242, use_project_cfg=False, expected_create_time=111111))

            # 8) Cross-phase handoff: timeout -> failed kill_group() -> finally _terminate_spawn_and_verify() MUST share
            # proc._mmm_tracked_pids so surviving grandchild 4244 is NEVER lost between phases!
            alive_set.clear()
            alive_set.update({4242, 4243, 4244})
            enum_calls["n"] = 0
            fake_proc = mock.MagicMock()
            fake_proc.pid = 4242
            fake_proc.poll.return_value = 1
            fake_proc._mmm_win_job = None
            fake_proc._mmm_win_job_assigned = False
            fake_proc._mmm_child_ct = 111111
            fake_proc._mmm_tracked_pids = {}
            with mock.patch.object(mod, "_win_pid_alive", side_effect=lambda p: p in alive_set), \
                 mock.patch.object(mod, "_pgrp_alive", side_effect=lambda p: p in alive_set), \
                 mock.patch.object(mod, "_proc_cmdline_or_name", return_value="pi.exe"), \
                 mock.patch.object(mod.orca_mod, "_pid_create_time", return_value=111111), \
                 mock.patch.object(mod, "_win_enum_process_children", side_effect=_gc_enum), \
                 mock.patch.object(mod, "_win_terminate_pid_with_identity", side_effect=_gc_term), \
                 mock.patch.object(mod, "is_protected_pid", return_value=False), \
                 mock.patch.object(mod.time, "sleep", return_value=None):
                self.assertFalse(mod.kill_group(
                    4242, use_project_cfg=False, expected_create_time=111111, tracked_pids=fake_proc._mmm_tracked_pids
                ))
                self.assertIn(4244, fake_proc._mmm_tracked_pids)
                self.assertFalse(mod._terminate_spawn_and_verify(
                    4242, proc=fake_proc, grace=0.05, wait_dead=0.05, strict=False, use_project_cfg=False
                ))
                # Even with an assigned Job Object reporting 0 active processes, a non-empty tracked_pids MUST NOT bypass verification!
                fake_job = mock.MagicMock()
                fake_job.handle = 12345
                fake_job.active_process_count.return_value = 0
                fake_job.terminate_and_verify.return_value = True
                fake_proc._mmm_win_job = fake_job
                fake_proc._mmm_win_job_assigned = True
                self.assertFalse(mod._terminate_spawn_and_verify(
                    4242, proc=fake_proc, grace=0.05, wait_dead=0.05, strict=False, use_project_cfg=False
                ))

            # 9) cmd_stop with BOTH per-run pgid-run1.json AND compat pgid.json invoked TWICE (separate recovery invocations):
            # 1st cmd_stop discovers & persists unresolved grandchild 4244 into BOTH records; 2nd cmd_stop reloads 4244 from disk
            # with root & child already gone and empty Toolhelp32 map, STILL returns False, and preserves BOTH records!
            bd_dup = "blk-n01-dup-pgid"
            self.assertEqual(cli_s("new", bd_dup, "--branch", "feat/" + bd_dup, "--base", "integration").returncode, 0)
            pg_run = os.path.join(coord_s, "blocks", bd_dup, "pgid-run1.json")
            pg_cmp = os.path.join(coord_s, "blocks", bd_dup, "pgid.json")
            pg_body = json.dumps({"pgid": 4242, "pgid_create_time": 111111, "canary": "can-dup"})
            _write(pg_run, pg_body)
            _write(pg_cmp, pg_body)
            alive_set.clear()
            alive_set.update({4242, 4243, 4244})
            enum_calls["n"] = 0
            prev_cwd_d = os.getcwd()
            os.chdir(repo_s)
            try:
                with mock.patch.dict(os.environ, {"MMM_COORD_OWNER": "r2-tester"}, clear=False), \
                     mock.patch.object(mod, "_win_pid_alive", side_effect=lambda p: p in alive_set), \
                     mock.patch.object(mod, "_pgrp_alive", side_effect=lambda p: p in alive_set), \
                     mock.patch.object(mod, "_proc_cmdline_or_name", side_effect=lambda p: "pi.exe" if p in alive_set else ""), \
                     mock.patch.object(mod.orca_mod, "_pid_create_time", return_value=111111), \
                     mock.patch.object(mod, "_win_enum_process_children", side_effect=_gc_enum), \
                     mock.patch.object(mod, "_win_terminate_pid_with_identity", side_effect=_gc_term), \
                     mock.patch.object(mod, "is_protected_pid", return_value=False), \
                     mock.patch.object(mod.time, "sleep", return_value=None):
                    # 1st stop invocation: kills root + child, persists surviving grandchild 4244 (with create_time) into BOTH PGID files
                    mod.cmd_stop([bd_dup, "grandchild survived stop 1"])
                    self.assertTrue(os.path.isfile(pg_run), "1st stop must preserve per-run pgid record!")
                    self.assertTrue(os.path.isfile(pg_cmp), "1st stop must preserve compat pgid.json record!")
                    for pf_chk in (pg_run, pg_cmp):
                        with open(pf_chk, encoding="utf-8") as prf:
                            persisted = json.load(prf)
                        self.assertEqual(persisted.get("unresolved_descendants"), [{"pid": 4244, "create_time": 111111}])
                    # 2nd stop invocation (root & child ALREADY dead, Toolhelp32 returns {}): MUST reload 4244, emit killed=False, & preserve BOTH!
                    mod.cmd_stop([bd_dup, "grandchild survived stop 2"])
                    stop_evs = [e for e in _read_events(os.path.join(coord_s, "events.jsonl")) if e.get("block") == bd_dup and e.get("event") == "stop"]
                    self.assertGreaterEqual(len(stop_evs), 2)
                    self.assertIs(stop_evs[-1].get("killed"), False)
                    # 10) N01-A concurrent cmd_run finally vs cmd_stop: cmd_run finally starts with empty process-local _mmm_tracked_pids
                    # after cmd_stop already killed root+child and persisted grandchild 4244 -> MUST reload 4244, return False, & keep BOTH records!
                    run_proc = mock.MagicMock()
                    run_proc.pid = 4242
                    run_proc.poll.return_value = 1
                    run_proc._mmm_win_job = None
                    run_proc._mmm_win_job_assigned = False
                    run_proc._mmm_child_ct = 111111
                    run_proc._mmm_tracked_pids = {}
                    cleaned_conc = mod._reconcile_run_pgid_cleanup(bd_dup, "run1", run_proc, pg_run, pg_cmp, canary_tok="can-dup")
                    self.assertFalse(cleaned_conc, "concurrent cmd_run finally must reload persisted grandchild and report incomplete!")
            finally:
                os.chdir(prev_cwd_d)
            self.assertTrue(os.path.isfile(pg_run), "2nd stop + concurrent run finally must preserve per-run pgid record!")
            self.assertTrue(os.path.isfile(pg_cmp), "2nd stop + concurrent run finally must preserve compat pgid.json!")

            # 11) N01-B reused descendant PID with unrelated child: persisted grandchild 4244 (ct=100) was reused by an unrelated
            # process (ct=999) that spawned child 5555 (ct=999). _win_kill_tree_native MUST validate 4244's ct BEFORE expanding
            # Toolhelp32 children and terminate NEITHER 4244 NOR 5555!
            terminated_pids = []

            def _rec_term(pid, expected_ct=None):
                terminated_pids.append(pid)
                return (True, "terminated")

            reused_tracked = {4244: 100}
            with mock.patch.object(mod, "_win_pid_alive", side_effect=lambda p: p in (4244, 5555)), \
                 mock.patch.object(mod.orca_mod, "_pid_create_time", side_effect=lambda p: 999 if p in (4244, 5555) else None), \
                 mock.patch.object(mod, "_win_enum_process_children", return_value=(True, {4244: [5555]})), \
                 mock.patch.object(mod, "_win_terminate_pid_with_identity", side_effect=_rec_term):
                self.assertTrue(mod._win_kill_tree_native(4242, expected_create_time=100, tracked_pids=reused_tracked))
            self.assertEqual(terminated_pids, [], "reused descendant PID 4244 and its unrelated child 5555 must NEVER be terminated!")
            self.assertEqual(reused_tracked, {})

            # 12) N01-B indeterminate descendant BFS rediscovery guard: tracked {4244: None} with live verified root 4242 -> 4244 -> 5555
            # MUST exclude 4244 from BFS traversal so 5555 is NEVER expanded or terminated, and return False!
            terminated_pids.clear()
            indet_tracked = {4244: None}
            with mock.patch.object(mod, "_win_pid_alive", side_effect=lambda p: p in (4242, 4244, 5555)), \
                 mock.patch.object(mod.orca_mod, "_pid_create_time", side_effect=lambda p: 100 if p == 4242 else 777), \
                 mock.patch.object(mod, "_win_enum_process_children", return_value=(True, {4242: [4244], 4244: [5555]})), \
                 mock.patch.object(mod, "_win_terminate_pid_with_identity", side_effect=_rec_term):
                self.assertFalse(mod._win_kill_tree_native(4242, expected_create_time=100, tracked_pids=indet_tracked))
            self.assertNotIn(4244, terminated_pids, "indeterminate seed 4244 must NEVER be terminated!")
            self.assertNotIn(5555, terminated_pids, "child 5555 under indeterminate seed 4244 must NEVER be expanded or terminated!")

            # 12b) N01-B1 missing root create_time + verified tracked descendant MUST fail closed BEFORE termination (0 terminate calls)!
            terminated_pids.clear()
            with mock.patch.object(mod, "_win_pid_alive", side_effect=lambda p: p == 4244), \
                 mock.patch.object(mod.orca_mod, "_pid_create_time", return_value=111111), \
                 mock.patch.object(mod, "_win_enum_process_children", return_value=(True, {})), \
                 mock.patch.object(mod, "_win_terminate_pid_with_identity", side_effect=_rec_term):
                self.assertFalse(mod._win_kill_tree_native(4242, expected_create_time=None, tracked_pids={4244: 111111}))
            self.assertEqual(terminated_pids, [], "missing root create_time must fail closed unconditionally with 0 terminate calls!")

            # 12c) N01-B2 dead root MUST be excluded from BFS (both empty tracked AND with a verified surviving tracked seed!)
            # so an unrelated older child sharing the dead parent PID is NEVER touched during BFS or post-kill verification!
            terminated_pids.clear()
            with mock.patch.object(mod, "_win_pid_alive", side_effect=lambda p: p == 6666), \
                 mock.patch.object(mod.orca_mod, "_pid_create_time", side_effect=lambda p: 50 if p == 6666 else None), \
                 mock.patch.object(mod, "_win_enum_process_children", return_value=(True, {4242: [6666]})), \
                 mock.patch.object(mod, "_win_terminate_pid_with_identity", side_effect=_rec_term):
                self.assertTrue(mod._win_kill_tree_native(4242, expected_create_time=100, tracked_pids={}))
            self.assertEqual(terminated_pids, [], "dead root 4242 must be excluded from BFS so unrelated older child 6666 is NEVER touched!")

            # Exercise actual BFS + post-kill exclusion of dead root 4242 when a verified tracked descendant 4244 IS alive!
            terminated_pids.clear()
            alive_b2 = {4244, 6666}

            def _b2_term(pid, expected_ct=None):
                terminated_pids.append(pid)
                alive_b2.discard(pid)
                return (True, "terminated")

            with mock.patch.object(mod, "_win_pid_alive", side_effect=lambda p: p in alive_b2), \
                 mock.patch.object(mod.orca_mod, "_pid_create_time", side_effect=lambda p: 200 if p == 4244 else (50 if p == 6666 else None)), \
                 mock.patch.object(mod, "_win_enum_process_children", return_value=(True, {4242: [6666]})), \
                 mock.patch.object(mod, "_win_terminate_pid_with_identity", side_effect=_b2_term):
                self.assertTrue(mod._win_kill_tree_native(4242, expected_create_time=100, tracked_pids={4244: 200}))
            self.assertEqual(terminated_pids, [4244], "only verified tracked descendant 4244 may be terminated; older child 6666 under dead root must be skipped!")

            # 12d) N01-B3 live verified root (4242, ct=100) with unrelated older child 6666 (ct=50 < 100) AND indeterminate child 6667 (ct=None):
            # MUST exclude BOTH 6666 (older) and 6667 (indeterminate) from BFS and termination!
            terminated_pids.clear()
            alive_b3 = {4242, 6666, 6667}

            def _b3_term(pid, expected_ct=None):
                terminated_pids.append(pid)
                alive_b3.discard(pid)
                return (True, "terminated")

            with mock.patch.object(mod, "_win_pid_alive", side_effect=lambda p: p in alive_b3), \
                 mock.patch.object(mod.orca_mod, "_pid_create_time", side_effect=lambda p: 100 if p == 4242 else (50 if p == 6666 else None)), \
                 mock.patch.object(mod, "_win_enum_process_children", return_value=(True, {4242: [6666, 6667], 6666: [6668], 6667: [6669]})), \
                 mock.patch.object(mod, "_win_terminate_pid_with_identity", side_effect=_b3_term):
                self.assertFalse(mod._win_kill_tree_native(4242, expected_create_time=100, tracked_pids={}))
            self.assertEqual(terminated_pids, [4242], "neither older child 6666 nor indeterminate child 6667 (nor their subtrees) may ever be terminated!")

            # Older-only child 6666 (ct=50 < 100) under live verified root 4242 (ct=100): root terminates cleanly, 6666 untouched, returns True!
            terminated_pids.clear()
            alive_b3_old = {4242, 6666}

            def _b3_old_term(pid, expected_ct=None):
                terminated_pids.append(pid)
                alive_b3_old.discard(pid)
                return (True, "terminated")

            with mock.patch.object(mod, "_win_pid_alive", side_effect=lambda p: p in alive_b3_old), \
                 mock.patch.object(mod.orca_mod, "_pid_create_time", side_effect=lambda p: 100 if p == 4242 else (50 if p == 6666 else None)), \
                 mock.patch.object(mod, "_win_enum_process_children", return_value=(True, {4242: [6666], 6666: [6668]})), \
                 mock.patch.object(mod, "_win_terminate_pid_with_identity", side_effect=_b3_old_term):
                self.assertTrue(mod._win_kill_tree_native(4242, expected_create_time=100, tracked_pids={}))
            self.assertEqual(terminated_pids, [4242])

            # 12e) N01-B3 post-kill parent reuse regression: verified 4244 (ct=200) exits between BFS and termination
            # and Windows reuses 4244 (ct=300) with unrelated child 5555 (ct=400) -> reused_skipped MUST exclude 4244
            # from post-kill child discovery so 5555 is NEVER added to tracked_pids or terminated across retries!
            terminated_pids.clear()
            reuse_ct = {4242: 100, 4244: 200}
            reuse_alive = {4242, 4244}
            enum_calls = [0]

            def _reuse_enum():
                enum_calls[0] += 1
                if enum_calls[0] == 1:
                    # Initial BFS sees 4242 -> [4244]
                    return (True, {4242: [4244]})
                # Post-kill snapshot sees reused 4244 -> [5555]
                return (True, {4244: [5555]})

            def _reuse_term(pid, expected_ct=None):
                terminated_pids.append(pid)
                if pid == 4244:
                    # Simulate 4244 exiting and being reused as ct=300 with child 5555/ct=400 before termination!
                    reuse_ct[4244] = 300
                    reuse_ct[5555] = 400
                    reuse_alive.add(5555)
                    return (True, "reused_skipped")
                reuse_alive.discard(pid)
                reuse_ct.pop(pid, None)
                return (True, "terminated")

            tracked_reuse = {}
            with mock.patch.object(mod, "_win_pid_alive", side_effect=lambda p: p in reuse_alive), \
                 mock.patch.object(mod.orca_mod, "_pid_create_time", side_effect=lambda p: reuse_ct.get(p)), \
                 mock.patch.object(mod, "_win_enum_process_children", side_effect=_reuse_enum), \
                 mock.patch.object(mod, "_win_terminate_pid_with_identity", side_effect=_reuse_term):
                self.assertTrue(mod._win_kill_tree_native(4242, expected_create_time=100, tracked_pids=tracked_reuse))
                # Even if a retry were invoked with the same tracked_reuse dict, 5555 is NEVER tracked or terminated!
                self.assertTrue(mod._win_kill_tree_native(4242, expected_create_time=100, tracked_pids=tracked_reuse))
            self.assertEqual(tracked_reuse, {}, "unrelated child 5555 of proven-reused parent 4244 must NEVER be tracked!")
            self.assertNotIn(5555, terminated_pids, "unrelated child 5555 of proven-reused parent 4244 must NEVER be terminated!")

            # Also verify post-termination reuse DURING FIRST INVOCATION'S post-kill enumeration (exercising live_p_ct
            # revalidation directly): all pass-1 kills succeed so post-kill enumeration runs in pass 1, sees 4244 reused
            # as ct=300 with child 5555/ct=400, excludes 4244, and NEVER tracks or terminates 5555!
            terminated_pids.clear()
            r2_ct = {4242: 100, 4243: 210, 4244: 200}
            r2_alive = {4242, 4243, 4244}
            r2_enum_calls = [0]

            def _r2_enum():
                r2_enum_calls[0] += 1
                if r2_enum_calls[0] == 1:
                    return (True, {4242: [4243, 4244]})
                # First invocation's post-kill snapshot: 4244 has been reused as ct=300 and spawned 5555/ct=400
                r2_ct[4244] = 300
                r2_ct[5555] = 400
                r2_alive.add(4244)
                r2_alive.add(5555)
                return (True, {4244: [5555]})

            def _r2_term(pid, expected_ct=None):
                terminated_pids.append(pid)
                r2_alive.discard(pid)
                r2_ct.pop(pid, None)
                return (True, "terminated")

            tracked_r2 = {}
            with mock.patch.object(mod, "_win_pid_alive", side_effect=lambda p: p in r2_alive), \
                 mock.patch.object(mod.orca_mod, "_pid_create_time", side_effect=lambda p: r2_ct.get(p)), \
                 mock.patch.object(mod, "_win_enum_process_children", side_effect=_r2_enum), \
                 mock.patch.object(mod, "_win_terminate_pid_with_identity", side_effect=_r2_term):
                self.assertTrue(mod._win_kill_tree_native(4242, expected_create_time=100, tracked_pids=tracked_r2))
                self.assertGreaterEqual(r2_enum_calls[0], 2, "must exercise post-kill enumeration in pass 1!")
                self.assertEqual(tracked_r2, {})
                self.assertTrue(mod._win_kill_tree_native(4242, expected_create_time=100, tracked_pids=tracked_r2))
            self.assertEqual(tracked_r2, {})
            self.assertNotIn(5555, terminated_pids)

            # Indeterminate-live post-kill parent (live_p_ct is None and _win_pid_alive(4244) == True, e.g. ACCESS_DENIED):
            # MUST remain sticky fail-closed across subsequent loop iterations (return False!), preserve 4244 in tracked_pids,
            # and NEVER track or terminate 5555!
            terminated_pids.clear()
            r3_ct = {4242: 100, 4244: 200}
            r3_alive = {4242, 4244}
            r3_enum_calls = [0]

            def _r3_enum():
                r3_enum_calls[0] += 1
                if r3_enum_calls[0] == 1:
                    return (True, {4242: [4244]})
                # During pass-1 post-kill snapshot, 4244 becomes live with inaccessible create_time (None) & child 5555/400
                r3_ct.pop(4244, None)
                r3_ct[5555] = 400
                r3_alive.add(4244)
                r3_alive.add(5555)
                return (True, {4244: [5555]})

            def _r3_term(pid, expected_ct=None):
                terminated_pids.append(pid)
                r3_alive.discard(pid)
                r3_ct.pop(pid, None)
                return (True, "terminated")

            tracked_r3 = {}
            with mock.patch.object(mod, "_win_pid_alive", side_effect=lambda p: p in r3_alive), \
                 mock.patch.object(mod.orca_mod, "_pid_create_time", side_effect=lambda p: r3_ct.get(p)), \
                 mock.patch.object(mod, "_win_enum_process_children", side_effect=_r3_enum), \
                 mock.patch.object(mod, "_win_terminate_pid_with_identity", side_effect=_r3_term):
                self.assertFalse(
                    mod._win_kill_tree_native(4242, expected_create_time=100, tracked_pids=tracked_r3),
                    "indeterminate-live post-kill parent MUST remain sticky fail-closed across loop iterations!",
                )
            self.assertGreaterEqual(r3_enum_calls[0], 3, "must run multiple post-kill iterations without flipping to True!")
            self.assertIn(4244, tracked_r3, "unresolved indeterminate-live parent 4244 must be retained in tracked_pids!")
            self.assertNotIn(5555, tracked_r3, "child 5555 of indeterminate-live parent must NEVER be tracked!")
            self.assertNotIn(5555, terminated_pids, "child 5555 of indeterminate-live parent must NEVER be terminated!")

            # 13) N01-B legacy cmd_stop with missing root create_time MUST fail closed, call TerminateProcess 0 times, & preserve legacy pgid!
            bd_leg = "blk-n01-legacy-pgid"
            self.assertEqual(cli_s("new", bd_leg, "--branch", "feat/" + bd_leg, "--base", "integration").returncode, 0)
            pf_leg = os.path.join(coord_s, "blocks", bd_leg, "pgid")
            _write(pf_leg, "4242\n")
            terminated_pids.clear()
            prev_cwd_l = os.getcwd()
            os.chdir(repo_s)
            try:
                with mock.patch.dict(os.environ, {"MMM_COORD_OWNER": "r2-tester"}, clear=False), \
                     mock.patch.object(mod, "_win_pid_alive", return_value=True), \
                     mock.patch.object(mod, "_proc_cmdline_or_name", return_value="python.exe"), \
                     mock.patch.object(mod, "_win_terminate_pid_with_identity", side_effect=_rec_term), \
                     mock.patch.object(mod, "is_protected_pid", return_value=False):
                    mod.cmd_stop([bd_leg, "legacy missing ct"])
                leg_evs = [e for e in _read_events(os.path.join(coord_s, "events.jsonl")) if e.get("block") == bd_leg and e.get("event") == "stop"]
                self.assertTrue(leg_evs)
                self.assertIs(leg_evs[-1].get("killed"), False)
            finally:
                os.chdir(prev_cwd_l)
            self.assertEqual(terminated_pids, [], "legacy pgid without create_time must never terminate a potentially reused PID!")
            self.assertTrue(os.path.isfile(pf_leg), "legacy pgid file must be preserved when cleanup fails closed!")

            # 14) N01-A reverse-order race: cmd_run has surviving grandchild 4244 in proc._mmm_tracked_pids while concurrent
            # cleaner already removed pgid files -> _reconcile_run_pgid_cleanup MUST recreate pgid-<run>.json with 4244!
            bd_rev = "blk-n01-rev-race"
            self.assertEqual(cli_s("new", bd_rev, "--branch", "feat/" + bd_rev, "--base", "integration").returncode, 0)
            pg_rev_run = os.path.join(coord_s, "blocks", bd_rev, "pgid-runrev.json")
            pg_rev_cmp = os.path.join(coord_s, "blocks", bd_rev, "pgid.json")
            rev_proc = mock.MagicMock()
            rev_proc.pid = 4242
            rev_proc.poll.return_value = 1
            rev_proc._mmm_win_job = None
            rev_proc._mmm_win_job_assigned = False
            rev_proc._mmm_child_ct = 111111
            rev_proc._mmm_tracked_pids = {4244: 111111}
            prev_cwd_r = os.getcwd()
            os.chdir(repo_s)
            try:
                with mock.patch.object(mod, "_win_pid_alive", side_effect=lambda p: p == 4244), \
                     mock.patch.object(mod, "_pgrp_alive", return_value=False), \
                     mock.patch.object(mod.orca_mod, "_pid_create_time", return_value=111111), \
                     mock.patch.object(mod, "_win_enum_process_children", return_value=(True, {})), \
                     mock.patch.object(mod, "_win_terminate_pid_with_identity", return_value=(False, "access_denied")), \
                     mock.patch.object(mod, "is_protected_pid", return_value=False), \
                     mock.patch.object(mod.time, "sleep", return_value=None):
                    ok_rev = mod._reconcile_run_pgid_cleanup(bd_rev, "runrev", rev_proc, pg_rev_run, pg_rev_cmp, canary_tok="can-rev")
            finally:
                os.chdir(prev_cwd_r)
            self.assertFalse(ok_rev)
            self.assertTrue(os.path.isfile(pg_rev_run), "_reconcile_run_pgid_cleanup must recreate pgid-<run>.json when PGID files were deleted!")
            with open(pg_rev_run, encoding="utf-8") as rf_rev:
                rev_data = json.load(rf_rev)
            self.assertEqual(rev_data.get("pgid"), 4242)
            self.assertEqual(rev_data.get("pgid_create_time"), 111111)
            self.assertEqual(rev_data.get("canary"), "can-rev")
            self.assertEqual(rev_data.get("run_id"), "runrev")
            self.assertEqual(rev_data.get("unresolved_descendants"), [{"pid": 4244, "create_time": 111111}])

            # 15) N01-A watchdog termination with DISTINCT persisted survivors in per-run (4244) vs compat (4246) + local survivor (4245)
            # MUST merge BOTH recovery records BEFORE kill_group() and preserve ALL THREE [4244, 4245, 4246] in both PGID files!
            bd_wd = "blk-n01-wd-merge"
            self.assertEqual(cli_s("new", bd_wd, "--branch", "feat/" + bd_wd, "--base", "integration").returncode, 0)
            pg_wd_run = os.path.join(coord_s, "blocks", bd_wd, "pgid-runwd.json")
            pg_wd_cmp = os.path.join(coord_s, "blocks", bd_wd, "pgid.json")
            _write(pg_wd_run, json.dumps({
                "pgid": 4242, "pgid_create_time": 111111, "canary": "can-wd", "run_id": "runwd",
                "unresolved_descendants": [{"pid": 4244, "create_time": 222222}],
            }))
            _write(pg_wd_cmp, json.dumps({
                "pgid": 4242, "pgid_create_time": 111111, "canary": "can-wd", "run_id": "runwd",
                "unresolved_descendants": [{"pid": 4246, "create_time": 444444}],
            }))
            wd_proc = mock.MagicMock()
            wd_proc.pid = 4242
            wd_proc._mmm_child_ct = 111111
            wd_proc._mmm_tracked_pids = {}
            wd_alive = {4242, 4244, 4245, 4246}

            def _wd_term(pid, expected_ct=None):
                if pid in (4244, 4245, 4246):
                    return (False, "access_denied")
                wd_alive.discard(pid)
                return (True, "terminated")

            ct_map_wd = {4242: 111111, 4244: 222222, 4245: 333333, 4246: 444444}
            prev_cwd_w = os.getcwd()
            os.chdir(repo_s)
            try:
                with mock.patch.object(mod, "_win_pid_alive", side_effect=lambda p: p in wd_alive), \
                     mock.patch.object(mod, "_proc_cmdline_or_name", return_value="pi.exe"), \
                     mock.patch.object(mod.orca_mod, "_pid_create_time", side_effect=lambda p: ct_map_wd.get(p)), \
                     mock.patch.object(mod, "_win_enum_process_children", side_effect=lambda: (True, {4242: [4245]} if 4242 in wd_alive else {})), \
                     mock.patch.object(mod, "_win_terminate_pid_with_identity", side_effect=_wd_term), \
                     mock.patch.object(mod, "is_protected_pid", return_value=False), \
                     mock.patch.object(mod.time, "sleep", return_value=None):
                    ok_wd = mod._stop_run_proc_under_pgid_lock(bd_wd, "runwd", wd_proc, pg_wd_run, pg_wd_cmp, canary_tok="can-wd")
            finally:
                os.chdir(prev_cwd_w)
            self.assertFalse(ok_wd)
            for pf_wchk in (pg_wd_run, pg_wd_cmp):
                with open(pf_wchk, encoding="utf-8") as wfh:
                    wdata = json.load(wfh)
                self.assertEqual(
                    wdata.get("unresolved_descendants"),
                    [
                        {"pid": 4244, "create_time": 222222},
                        {"pid": 4245, "create_time": 333333},
                        {"pid": 4246, "create_time": 444444},
                    ],
                )

        # Real Win32 Job Object smoke test on Windows: assigns child tree and terminates cleanly to 0 active processes
        if os.name == "nt":
            job = mod._WinJobObject()
            self.assertIsNotNone(job.handle)
            p = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            try:
                self.assertTrue(job.assign(p))
                self.assertGreaterEqual(job.active_process_count(), 1)
                self.assertTrue(job.terminate_and_verify(wait_sec=2.0))
                p.wait(timeout=3)
                self.assertEqual(job.active_process_count(), 0)
            finally:
                if p.poll() is None:
                    p.kill()
                job.close()

    def test_n02_quota_agy_env_strips_codex_and_coordinator_secrets_and_surfaces_unsafe_gateway(self):
        env_in = {
            "PATH": "/usr/bin",
            "OPENAI_API_KEY": "sk-dummy-should-never-leak-00000000",
            "MMM_CODEX_API_KEY": DUMMY_CODEX_KEY,
            "OPENAI_BASE_URL": "https://hijack.example.test/v1",
            "MMM_SUB2API_ADMIN_KEY": "adm_sc_dummy_secret_key",
            "MMM_COORD_TOKEN": "deadbeef" * 8,
            "AGY_CUSTOM_FLAG": "1",
        }
        san = mmm_quota._sanitized_agy_env(env=env_in)
        for forbidden in ("OPENAI_API_KEY", "MMM_CODEX_API_KEY", "OPENAI_BASE_URL", "MMM_SUB2API_ADMIN_KEY", "MMM_COORD_TOKEN"):
            self.assertNotIn(forbidden, san, "%s leaked into AGY quota env" % forbidden)
        self.assertEqual(san.get("MMM_NO_WIN_REG_KEY"), "1")
        self.assertEqual(san.get("AGY_CUSTOM_FLAG"), "1")

        # A06: human-readable quota report surfaces untrusted & invalid gateway modes AND future-timeout preserves gateway_mode
        for mode in ("untrusted", "invalid"):
            rep = {
                "agy": {"ok": False, "skipped": True, "error": "skipped"},
                "codex_pool": mmm_quota._empty_codex_result("missing", gateway_mode=mode),
                "grok_pool": {"ok": False, "error": "missing"},
            }
            txt = mmm_quota.format_quota_report(rep)
            self.assertIn(mode, txt)

        import concurrent.futures
        with mock.patch.object(concurrent.futures.Future, "result", side_effect=concurrent.futures.TimeoutError()), \
             mock.patch.object(mmm_quota, "collect_codex_pool", return_value=mmm_quota._empty_codex_result("slow")), \
             mock.patch.object(mmm_quota, "collect_grok_pool", return_value=mmm_quota._empty_grok_result("skip")):
            res_to = mmm_quota.collect_all_quotas(
                skip_agy=True, timeout=3.0,
                env={"MMM_CODEX_BASE_URL": "https://evil.example.test/v1"},
            )
        self.assertEqual(res_to["codex_pool"].get("gateway_mode"), "untrusted")
        self.assertIn("timed out", res_to["codex_pool"].get("error", ""))

    def test_n03_budget_arbitration_requires_matching_unique_spawn_and_explicit_cli_rc(self):
        # Cross-block duplicate run_id, mismatched input_sha, missing cli_rc, and mismatched frozen_digest
        # MUST ALL be rejected by compute_block_budget() for schema_version>=3 arbitrator exits!
        base = [
            {"event": "commit", "block": "bn3", "sha": "s1", "writer_model": "gemini-4-neon"},
            {"event": "freeze_tests", "block": "bn3", "digest": "dig_v1"},
            {"event": "gate", "block": "bn3", "sha": "s1", "verdict": "fail"},
            {"event": "gate", "block": "bn3", "sha": "s1", "verdict": "fail"},
        ]
        good_sp = {
            "event": "spawn", "block": "bn3", "run_id": "arb_n3", "role": "arbitrator",
            "model": "gpt-6.3-astra", "input_sha": "s1", "frozen_digest": "dig_v1",
        }
        good_ex = {
            "event": "exit", "block": "bn3", "run_id": "arb_n3", "role": "arbitrator",
            "model": "gpt-6.3-astra", "head_sha": "s1", "frozen_digest": "dig_v1",
            "rc": 0, "cli_rc": 0, "final_status": "ok", "reason": "normal",
            "arbitration_valid": True, "arbitration_decision": "APPROVE",
            "arbitrator_independent": True, "isolation_verified": True, "schema_version": 3,
        }
        # Baseline valid pair clears gate_arbitration_latched
        self.assertFalse(mmm_v2.compute_block_budget("bn3", _audit_rows(base + [good_sp, good_ex]), family_fn=_fam)["gate_arbitration_latched"])
        # Missing spawn -> stays latched
        self.assertTrue(mmm_v2.compute_block_budget("bn3", _audit_rows(base + [good_ex]), family_fn=_fam)["gate_arbitration_latched"])
        # Missing cli_rc -> stays latched
        no_cli = {k: v for k, v in good_ex.items() if k != "cli_rc"}
        self.assertTrue(mmm_v2.compute_block_budget("bn3", _audit_rows(base + [good_sp, no_cli]), family_fn=_fam)["gate_arbitration_latched"])
        # Mismatched input_sha -> stays latched
        bad_sha_sp = dict(good_sp, input_sha="s_other")
        self.assertTrue(mmm_v2.compute_block_budget("bn3", _audit_rows(base + [bad_sha_sp, good_ex]), family_fn=_fam)["gate_arbitration_latched"])
        # Cross-block duplicate run_id -> stays latched
        dup_other = {"event": "exit", "block": "other", "run_id": "arb_n3", "role": "arbitrator"}
        self.assertTrue(mmm_v2.compute_block_budget("bn3", _audit_rows(base + [good_sp, good_ex, dup_other]), family_fn=_fam)["gate_arbitration_latched"])
        # Stale frozen_digest after re-freeze -> stays latched
        refreeze = {"event": "freeze_tests", "block": "bn3", "digest": "dig_v2"}
        self.assertTrue(mmm_v2.compute_block_budget("bn3", _audit_rows(base + [refreeze, good_sp, good_ex]), family_fn=_fam)["gate_arbitration_latched"])

        # N03 legacy guard: falsey/explicit run_id ("", False, [], None) or boolean/invalid schema_version MUST NOT qualify for legacy compat!
        base_no_freeze = [e for e in base if e.get("event") != "freeze_tests"]
        leg_ex = {
            "event": "exit", "block": "bn3", "role": "arbitrator", "model": "gpt-6.3-astra",
            "final_status": "ok", "reason": "normal", "arbitration_valid": True,
            "arbitrator_independent": True, "isolation_verified": True, "schema_version": 2,
        }
        # True legacy record (int schema_version=2, neither run_id nor arbitration_decision present) still clears
        self.assertFalse(mmm_v2.compute_block_budget("bn3", _audit_rows(base_no_freeze + [leg_ex]), family_fn=_fam)["gate_arbitration_latched"])
        for bad_override in (
            {"run_id": ""},
            {"run_id": False},
            {"run_id": []},
            {"run_id": None},
            {"schema_version": True},
            {"schema_version": False},
            {"schema_version": 0},
            {"schema_version": -1},
        ):
            bad_leg = dict(leg_ex, **bad_override)
            self.assertTrue(
                mmm_v2.compute_block_budget("bn3", _audit_rows(base_no_freeze + [bad_leg]), family_fn=_fam)["gate_arbitration_latched"],
                "malformed legacy record %r must NOT bypass pair validation" % (bad_override,),
            )


if __name__ == "__main__":
    unittest.main()
