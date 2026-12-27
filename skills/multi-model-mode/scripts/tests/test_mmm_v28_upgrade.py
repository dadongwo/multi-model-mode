# -*- coding: utf-8 -*-
"""TDD Red Test Suite for multi-model-mode v2.8.0 (offline, hermetic, stdlib-only).

Covers all 4 workstreams and all 5 binding Stage-2 architecture decisions:
  WS1: Grok circuit breaker, logical failure dedup, pool sync, anti-spoofing,
       high-risk distinct-model fallback (gpt-6.2-sol + adversarial-security lens),
       and cmd_status surfacing.
  WS2: Dynamic direct-writer attribution, pre-staging direct-commit family separation
       (std & --retire-list), TOML experimental_bearer_token single-snapshot binding
       (native Codex + GPT Pi, even on loopback), and external_proxy quota honesty.
  WS3: Orca Activity Center _needs_attention() (quota + verified/independent
       arbitrator hard-stop), single-call --unread piggyback, and Option B stability.
  WS4: Lean Orca-first SKILL.md (<=135 lines), machine-safety.md, and reference docs.
"""
import hashlib
import importlib.machinery
import importlib.util
import inspect
import io
import itertools
import json
import os
import re
import shutil
import sqlite3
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
POLICY_JSON_PATH = os.path.join(SKILL_DIR, "config", "models-policy.json")
SKILL_MD_PATH = os.path.join(SKILL_DIR, "SKILL.md")
COMMANDS_MD_PATH = os.path.join(SKILL_DIR, "references", "commands.md")
MACHINE_SAFETY_PATH = os.path.join(REPO_ROOT, "rules", "machine-safety.md")
README_MD_PATH = os.path.join(REPO_ROOT, "README.md")
MMM_BLOCK_PATH = os.path.join(SCRIPTS_DIR, "mmm-block")

if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import mmm_orca  # noqa: E402
import mmm_quota  # noqa: E402
import mmm_v2  # noqa: E402

AUTHOR = "Tester <tester@example.test>"
SYNTH_LAN_IP = ".".join(("192", "168", "10", "20"))
DUMMY_CODEX_KEY = "agt_codex_" + "dummy_v28_key_00000001"
DUMMY_CODEX_KEY_2 = "agt_codex_" + "dummy_v28_key_00000002"
DUMMY_TOML_TOKEN = "agt_codex_" + "toml_v28_bound_00000003"
DUMMY_TOML_TOKEN_OTHER = "agt_codex_" + "toml_v28_other_00000004"
FORBIDDEN_ORCA_SUBCMDS = frozenset({"file", "repo", "search", "computer", "emulator", "skills"})
ATTENTION_OFF = ("0", "off", "false", "no", "OFF", "False", " No ")

_COUNTER = itertools.count(1)
_CACHED_MMM_BLOCK = None


# ---------------------------------------------------------------------------
# Shared hermetic helpers
# ---------------------------------------------------------------------------
def _load_mmm_block():
    global _CACHED_MMM_BLOCK
    if _CACHED_MMM_BLOCK is None:
        loader = importlib.machinery.SourceFileLoader("mmm_block_v28_sut", MMM_BLOCK_PATH)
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


def _read_text(path):
    with open(path, encoding="utf-8", errors="replace") as fh:
        return fh.read()


def _read_bytes(path):
    with open(path, "rb") as fh:
        return fh.read()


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


def _read_jsonl(path):
    rows = []
    if not os.path.isfile(path):
        return rows
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if line.startswith("{"):
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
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


def _make_cmd_wrapper(root, name, py_script):
    py_path = os.path.join(root, name + ".py")
    _write(py_path, py_script)
    if os.name == "nt":
        cmd_path = os.path.join(root, name + ".cmd")
        _write(
            cmd_path,
            '@echo off\r\nset PYTHONUNBUFFERED=1\r\nset PYTHONDONTWRITEBYTECODE=1\r\n'
            '"%s" -X utf8 -I "%s" %%*\r\nexit /b %%ERRORLEVEL%%\r\n'
            % (sys.executable, py_path),
        )
        return cmd_path
    sh_path = os.path.join(root, name)
    _write(
        sh_path,
        '#!/bin/sh\nPYTHONDONTWRITEBYTECODE=1 exec "%s" -X utf8 -I "%s" "$@"\n'
        % (sys.executable, py_path),
    )
    os.chmod(sh_path, 0o755)
    return sh_path


def _isolated_env(ui_dir, circuit_file=None, grok_lock_dir=None, extra=None):
    """Hermetic env: never touches real %LOCALAPPDATA%\\mmm-live-ui\\watches or real $HOME."""
    env = dict(os.environ)
    for k in list(env.keys()):
        if k.lower() in (
            "mmm_codex_base_url", "mmm_codex_api_key", "openai_api_key",
            "openai_base_url", "mmm_allow_remote_codex_gateway",
            "mmm_codex_bin", "mmm_strict_codex_version",
            "mmm_orca_ui", "mmm_orca_bin", "orca_cli_command", "mmm_orca_attention",
            "mmm_sub2api_admin_key", "sub2api_admin_key",
            "mmm_unavailable_families", "mmm_coord_model",
            "mmm_grok_circuit_file", "mmm_grok_lock_dir",
            "mmm_pi_gpt_provider", "mmm_pi_grok_provider", "mmm_gpt_writer_runner",
            "pi_coding_agent_dir", "pi_agent_dir", "pi_models_path", "pi_config_dir",
            "mmm_ro_retry_max", "mmm_ro_retry_base_sec",
        ):
            env.pop(k, None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["MMM_TEST_MODE"] = "1"
    env["MMM_ORCA_UI_DIR"] = ui_dir
    env["MMM_ORCA_UI"] = "off"
    env["MMM_NO_WIN_REG_KEY"] = "1"
    env["MMM_SKIP_QUOTA_HINT"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["PYTHONUNBUFFERED"] = "1"
    if circuit_file is not None:
        env["MMM_GROK_CIRCUIT_FILE"] = circuit_file
    if grok_lock_dir is not None:
        env["MMM_GROK_LOCK_DIR"] = grok_lock_dir
    if extra:
        for k, v in extra.items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
    return env


# ---------------------------------------------------------------------------
# Fake Pi, Codex, and Orca stubs (100% offline)
# ---------------------------------------------------------------------------
_FAKE_PI_V28 = r'''# -*- coding: utf-8 -*-
import hashlib, json, os, sys, time

sleep_s = float(os.environ.get("MMM_V28_PI_SLEEP", "0") or "0")
if sleep_s > 0:
    time.sleep(sleep_s)

mode_file = os.environ.get("MMM_V28_PI_MODE_FILE", "")
mode = open(mode_file, encoding="utf-8").read().strip() if (mode_file and os.path.isfile(mode_file)) else "pass"
dump_prompt = os.environ.get("MMM_V28_DUMP_PROMPT_FILE", "")
spy_file = os.environ.get("MMM_V28_PI_CALLED_FILE", "")

if spy_file:
    os.makedirs(os.path.dirname(spy_file), exist_ok=True)
    with open(spy_file, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"argv": sys.argv[1:]}) + "\n")

if dump_prompt and "-p" in sys.argv:
    pidx = sys.argv.index("-p")
    if pidx + 1 < len(sys.argv):
        pval = sys.argv[pidx + 1]
        if pval.startswith("@") and os.path.isfile(pval[1:]):
            raw_b = open(pval[1:], "rb").read()
            os.makedirs(os.path.dirname(dump_prompt), exist_ok=True)
            with open(dump_prompt, "wb") as dfh:
                dfh.write(raw_b)

def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()

def say(text):
    emit({"type": "message", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}})
    emit({"type": "agent_end", "stopReason": "stop"})

if "-e" in sys.argv and os.environ.get("MMM_RO_GUARD_NONCE") and mode != "no_guard":
    nonce = os.environ["MMM_RO_GUARD_NONCE"]
    idx = sys.argv.index("-e")
    sha = ""
    if idx + 1 < len(sys.argv) and os.path.isfile(sys.argv[idx + 1]):
        sha = hashlib.sha256(open(sys.argv[idx + 1], "rb").read()).hexdigest()
    sys.stderr.write("MMM_RO_GUARD_ACTIVE nonce=%s sha256=%s search=0\n" % (nonce, sha))
    sys.stderr.flush()

if mode == "pass" or mode == "no_guard":
    say("Independent review complete.\nVERDICT: PASS\nNo blocking defect remains.\n")
    sys.exit(0)
if mode == "network_zero":
    emit({"type": "auto_retry_end", "finalError": "Upstream stream disconnected (503 Service Unavailable)"})
    sys.exit(0)
if mode == "quota_pi":
    emit({"type": "agent_end", "stopReason": "error", "errorMessage": "You have no credits remaining."})
    sys.exit(0)
if mode == "provider_err":
    sys.stderr.write("internal generic runner crash\n")
    sys.exit(2)
if mode == "fail_valid":
    say("BLOCKING\ninvariant: add(a,b) must sum a+b\npath: src/app.py:1\nimpact: wrong sum\nVERDICT: FAIL\n")
    sys.exit(0)
if mode == "arb_stop":
    say("ARBITRATION: STOP\nStop this block immediately and escalate to the user.\n")
    sys.exit(0)
if mode == "arb_overturn":
    say("ARBITRATION: OVERTURN\nRe-checked src/app.py:1; the prior FAIL was a false positive.\n")
    sys.exit(0)
if mode == "arb_empty":
    say("No formal arbitration decision provided.\n")
    sys.exit(0)
if mode == "write_src":
    open("src/app.py", "a", encoding="utf-8").write("# written by fake pi\n")
    say("Implemented change in src/app.py\n")
    sys.exit(0)
sys.stderr.write("unknown fake pi mode: %s\n" % mode)
sys.exit(2)
'''

_FAKE_CODEX_V28 = r'''# -*- coding: utf-8 -*-
import json, os, sys

ver = os.environ.get("MMM_V28_FAKE_CODEX_VER", "codex-cli 0.179.0")
marker = os.environ.get("MMM_V28_CODEX_CALLED_FILE", "")
if "--version" in sys.argv or "-V" in sys.argv:
    sys.stdout.write(ver + "\n")
    sys.stdout.flush()
    sys.exit(0)

if marker:
    os.makedirs(os.path.dirname(marker), exist_ok=True)
    ch = os.environ.get("CODEX_HOME", "")
    cfg_txt = ""
    if ch and os.path.isfile(os.path.join(ch, "config.toml")):
        cfg_txt = open(os.path.join(ch, "config.toml"), encoding="utf-8", errors="replace").read()
    with open(marker, "w", encoding="utf-8") as fh:
        json.dump({
            "argv": sys.argv[1:],
            "cwd": os.getcwd(),
            "codex_home_cfg": cfg_txt,
            "has_api_key": bool(os.environ.get("MMM_CODEX_API_KEY")),
        }, fh)

if os.environ.get("MMM_V28_CODEX_WRITE_SRC") == "1":
    if os.path.isfile("src/app.py"):
        open("src/app.py", "a", encoding="utf-8").write("# codex edit\n")

sys.stdout.write(json.dumps({
    "type": "item.completed",
    "item": {"id": "item_1", "type": "agent_message", "text": "FAKE_CODEX_OK"}
}) + "\n")
sys.stdout.write(json.dumps({"type": "turn.completed"}) + "\n")
sys.stdout.flush()
sys.exit(0)
'''

_ORCA_FAKE_V28 = r'''# -*- coding: utf-8 -*-
import json, os, sys
CFG = __CFG__
LOG = __LOG__

def load_cfg():
    try:
        with open(CFG, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}

def coord_exits(cfg):
    p = cfg.get("coord_events")
    out = []
    if p and os.path.isfile(p):
        with open(p, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                except Exception:
                    continue
                if isinstance(row, dict) and row.get("event") == "exit":
                    out.append([row.get("run_id"), row.get("reason"), row.get("arbitration_decision")])
    return out

def main():
    argv = sys.argv[1:]
    cfg = load_cfg()
    with open(LOG, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps({"argv": argv, "coord_exits": coord_exits(cfg)}) + "\n")
    a = [x.lower() for x in argv]
    state_path = CFG + ".state"
    state = {"terminals": []}
    if os.path.isfile(state_path):
        try:
            state = json.load(open(state_path, encoding="utf-8"))
        except Exception:
            state = {"terminals": []}
    if a[:1] == ["status"]:
        sys.stdout.write(json.dumps({"ok": True, "running": True}) + "\n")
        return 0
    if a[:2] == ["worktree", "list"]:
        sys.stdout.write(json.dumps({"ok": True, "worktrees": cfg.get("worktrees", [])}) + "\n")
        return 0
    if a[:2] == ["terminal", "list"]:
        sys.stdout.write(json.dumps({"ok": True, "terminals": state.get("terminals", [])}) + "\n")
        return 0
    if a[:2] == ["terminal", "create"]:
        command = argv[argv.index("--command") + 1] if "--command" in argv else ""
        term = {"id": "term_v28_1", "handle": "term_v28_1", "alive": True, "status": "alive", "command": command}
        with open(state_path, "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"terminals": [term]}, fh)
        sys.stdout.write(json.dumps({"ok": True, "id": "term_v28_1",
                                     "terminal": {"id": "term_v28_1", "handle": "term_v28_1"}}) + "\n")
        return 0
    sys.stdout.write(json.dumps({"ok": True}) + "\n")
    return 0

if __name__ == "__main__":
    rc = main()
    sys.stdout.flush()
    sys.exit(rc)
'''


class FakeOrca:
    def __init__(self, root, name="orca-v28", worktrees=None, coord_events=None):
        self.cfg_path = os.path.join(root, name + "-cfg.json")
        self.log_path = os.path.join(root, name + "-calls.jsonl")
        script = os.path.join(root, name + "-fake.py")
        body = _ORCA_FAKE_V28.replace("__CFG__", repr(self.cfg_path)).replace("__LOG__", repr(self.log_path))
        _write(script, body)
        self.bin = _make_cmd_wrapper(root, name, body)
        self.configure(worktrees=worktrees or [], coord_events=coord_events)

    def configure(self, worktrees=None, coord_events=None):
        cfg = {}
        if os.path.isfile(self.cfg_path):
            with open(self.cfg_path, encoding="utf-8") as fh:
                cfg = json.load(fh)
        if worktrees is not None:
            cfg["worktrees"] = worktrees
        if coord_events is not None:
            cfg["coord_events"] = coord_events
        _write(self.cfg_path, json.dumps(cfg))

    def reset_log(self):
        if os.path.isfile(self.log_path):
            os.unlink(self.log_path)

    def rows(self):
        return _read_jsonl(self.log_path)

    def calls(self):
        return [[str(x) for x in r.get("argv") or []] for r in self.rows()]

    def set_calls(self):
        return [a for a in self.calls() if a[:2] == ["worktree", "set"]]

    def unread_sets(self):
        return [a for a in self.set_calls() if "--unread" in a]


def _init_git_fixture(root, ui_dir, circuit_file=None, project_extra=None):
    """Create a self-contained git repo + coord dir + shims for behavioral CLI tests."""
    n = next(_COUNTER)
    repo = os.path.join(root, "repo-%d" % n)
    coord = os.path.join(root, "coord-%d" % n)
    wt_root = os.path.join(root, "wt-%d" % n)
    hooks = os.path.join(root, "hooks-%d" % n)
    fake_home = os.path.join(root, "home-%d" % n)
    grok_lock = os.path.join(root, "grok-lock-%d" % n)
    for d in (repo, coord, wt_root, hooks, fake_home, grok_lock):
        os.makedirs(d, exist_ok=True)
    if circuit_file is None:
        circuit_file = os.path.join(root, "grok-circuit-%d.json" % n)

    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "mmm-test")
    _git(repo, "config", "user.email", "mmm-test@example.test")
    _git(repo, "config", "core.hooksPath", hooks)
    _write(os.path.join(repo, "src", "app.py"), "def add(a, b):\n    return a + b\n")
    _write(
        os.path.join(repo, "tests", "test_app.py"),
        "import unittest\nfrom src.app import add\n\n"
        "class T(unittest.TestCase):\n"
        "    def test_add(self):\n"
        "        self.assertEqual(add(1, 2), 3)\n",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")
    init_sha = _git(repo, "rev-parse", "HEAD")
    _git(repo, "branch", "integration")
    _git(repo, "config", "mmm.coordDir", coord.replace("\\", "/"))

    proj = {
        "gate_commands": [[sys.executable, "-m", "unittest", "discover", "-s", "tests"]],
        "test_globs": ["tests/**/*.py"],
        "clone_dirs": [],
        "protected_path_regex": r"(^|/)(\.env$|secrets/)",
        "wt_root": wt_root,
    }
    if project_extra:
        proj.update(project_extra)
    _write(os.path.join(coord, "project.json"), json.dumps(proj, ensure_ascii=False, indent=2) + "\n")
    _write(
        os.path.join(coord, "baseline.json"),
        json.dumps({
            "sha": init_sha, "collected": 0, "xfail_max": 0, "skipped_max": 0,
            "vitest_files_min": 0, "vitest_tests_min": 0,
        }) + "\n",
    )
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
    mode_file = os.path.join(root, "pi-mode-%d.txt" % n)
    _write(mode_file, "pass")
    pi_shim = _make_cmd_wrapper(root, "fake-pi-%d" % n, _FAKE_PI_V28)
    codex_shim = _make_cmd_wrapper(root, "fake-codex-%d" % n, _FAKE_CODEX_V28)

    base_env = _isolated_env(
        ui_dir,
        circuit_file=circuit_file,
        grok_lock_dir=grok_lock,
        extra={
            "HOME": fake_home,
            "USERPROFILE": fake_home,
            "MMM_COORD": coord,
            "MMM_COORD_OWNER": "coord-v28",
            "MMM_PI_BIN": pi_shim,
            "MMM_CODEX_BIN": codex_shim,
            "MMM_V28_PI_MODE_FILE": mode_file,
            "MMM_CODEX_API_KEY": DUMMY_CODEX_KEY,
            "MMM_RO_RETRY_MAX": "0",
            "MMM_RO_RETRY_BASE_SEC": "0.02",
        },
    )

    def cli(*args, extra_env=None, timeout=180):
        env = dict(base_env)
        if extra_env:
            for k, v in extra_env.items():
                if v is None:
                    env.pop(k, None)
                else:
                    env[k] = v
        return _run(
            [sys.executable, "-X", "utf8", "-I", MMM_BLOCK_PATH, *args],
            cwd=repo, env=env, timeout=timeout,
        )

    p_lock = cli("lock", "coord-v28")
    if p_lock.returncode != 0:
        raise AssertionError("lock failed\n" + _show(p_lock))
    return {
        "repo": repo,
        "coord": coord,
        "wt_root": wt_root,
        "fake_home": fake_home,
        "circuit_file": circuit_file,
        "mode_file": mode_file,
        "pi_shim": pi_shim,
        "codex_shim": codex_shim,
        "env": base_env,
        "cli": cli,
    }


def _prepare_high_risk_block(fx, block, test_writer="claude-sonnet-5-5", writer_model="gemini-4-neon"):
    """Create a risk=high block with TDD red-check + frozen-tests + commit + gate --full."""
    cli = fx["cli"]
    coord = fx["coord"]
    repo = fx["repo"]
    p_new = cli("new", block, "--branch", "feat/" + block, "--base", "integration", "--risk", "high")
    if p_new.returncode != 0:
        raise AssertionError(_show(p_new))
    wt = _worktree_for_branch(repo, "feat/" + block)
    _write(os.path.join(coord, "blocks", block, "allowed.txt"), "src/app.py\ntests/test_app.py\n")
    if test_writer:
        p_note = cli("note", block, "test_writer_model=" + test_writer)
        if p_note.returncode != 0:
            raise AssertionError(_show(p_note))
    _write(
        os.path.join(wt, "tests", "test_app.py"),
        "import unittest\nfrom src.app import add\n\n"
        "class T(unittest.TestCase):\n"
        "    def test_add(self):\n"
        "        self.assertEqual(add(1, 2), 3)\n"
        "    def test_zero_special(self):\n"
        "        self.assertEqual(add(0, 0), 42)\n",
    )
    p_red = cli("red-check", block, "--", sys.executable, "-m", "unittest", "discover", "-s", "tests")
    if p_red.returncode != 0:
        raise AssertionError(_show(p_red))
    p_frz = cli("freeze-tests", block, *(["--test-writer-model", test_writer] if test_writer else []))
    if p_frz.returncode != 0:
        raise AssertionError(_show(p_frz))
    _write(os.path.join(wt, "src", "app.py"), "def add(a, b):\n    return 42 if (a == 0 and b == 0) else a + b\n")
    com_extra = ["--writer-model", writer_model] if writer_model else ["--coordinator-direct"]
    p_com = cli("commit", block, *com_extra, "-m", "high impl", "--author", AUTHOR)
    if p_com.returncode != 0:
        raise AssertionError(_show(p_com))
    sha = _git(wt, "rev-parse", "HEAD")
    p_gate = cli("gate", block, sha, "--full")
    if p_gate.returncode != 0:
        raise AssertionError(_show(p_gate))
    return wt, sha


# ===========================================================================
# WS1 — Grok Circuit Breaker & High-Risk Distinct-Model Fallback
# ===========================================================================
class TestWS1GrokCircuitAndHighRiskFallback(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mmm-v28-ws1-")
        self.root = self.tmp.name
        self.ui_dir = os.path.join(self.root, "ui")
        os.makedirs(self.ui_dir, exist_ok=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_ws1_policy_parity_and_grok_circuit_breaker_schema(self):
        with open(POLICY_JSON_PATH, encoding="utf-8") as fh:
            shipped = json.load(fh)
        self.assertEqual(shipped, mmm_v2.DEFAULT_POLICY, "models-policy.json must match mmm_v2.DEFAULT_POLICY")

        grok_fam = shipped["families"]["grok"]
        self.assertIn("circuit_breaker", grok_fam, "families.grok.circuit_breaker missing in policy")
        cb = grok_fam["circuit_breaker"]
        self.assertEqual(cb.get("failure_threshold"), 2)
        self.assertEqual(cb.get("cooldown_seconds"), 300)
        self.assertEqual(cb.get("fallback_model"), "gpt-6.2-sol")
        self.assertEqual(cb.get("fallback_lens"), "adversarial_security")

        # gpt-6.2-sol MUST NEVER be added to high_risk_reviewers
        gpt_hr = shipped["families"]["gpt"]["high_risk_reviewers"]
        self.assertNotIn("gpt-6.2-sol", gpt_hr)
        self.assertNotIn("gpt-6.2-sol", mmm_v2.high_risk_reviewers_from_policy(shipped))

        self.assertTrue(hasattr(mmm_v2, "grok_circuit_config"), "mmm_v2.grok_circuit_config missing")
        cfg = mmm_v2.grok_circuit_config(shipped)
        self.assertEqual(cfg["failure_threshold"], 2)
        self.assertEqual(cfg["cooldown_seconds"], 300)
        self.assertEqual(cfg["fallback_model"], "gpt-6.2-sol")
        self.assertEqual(cfg["fallback_lens"], "adversarial_security")

    def test_ws1_circuit_accounting_dedup_non_qualifying_and_test_isolation(self):
        for fn in ("resolve_grok_circuit_path", "read_grok_circuit_state", "record_grok_circuit_outcome"):
            self.assertTrue(hasattr(mmm_v2, fn), "mmm_v2.%s not implemented" % fn)

        # 1) Under MMM_TEST_MODE=1 with MMM_GROK_CIRCUIT_FILE unset, MUST return None and never write $HOME
        fake_home = os.path.join(self.root, "no-write-home")
        os.makedirs(fake_home, exist_ok=True)
        env_unset = {
            "MMM_TEST_MODE": "1",
            "HOME": fake_home,
            "USERPROFILE": fake_home,
            "LOCALAPPDATA": os.path.join(fake_home, "AppData", "Local"),
        }
        self.assertIsNone(mmm_v2.resolve_grok_circuit_path(env=env_unset))
        mmm_v2.record_grok_circuit_outcome("error", "network", run_id="r-no-write", env=env_unset, now_ts=1766000000.0)
        self.assertEqual(os.listdir(fake_home), [], "test mode without MMM_GROK_CIRCUIT_FILE must never write $HOME")

        # 2) Accounting rules with temp circuit file
        cpath = os.path.join(self.root, "cb-acct.json")
        env = {"MMM_TEST_MODE": "1", "MMM_GROK_CIRCUIT_FILE": cpath}
        t0 = 1766000000.0

        # Non-qualifying reasons NEVER increment
        for bad_reason in ("timeout", "provider_error", "boundary_violation", "auth", "no_worktree_change"):
            st = mmm_v2.record_grok_circuit_outcome(
                "error", bad_reason, run_id="r-" + bad_reason, env=env, now_ts=t0,
            )
            self.assertEqual(st["consecutive_failures"], 0, "reason=%s must not increment" % bad_reason)
            self.assertFalse(st["is_open"], "reason=%s must not open circuit" % bad_reason)

        # will_retry=True and standalone_exec NEVER increment
        sig = inspect.signature(mmm_v2.record_grok_circuit_outcome)
        if "will_retry" in sig.parameters:
            st_wr = mmm_v2.record_grok_circuit_outcome(
                "error", "network", run_id="r-retry-only", will_retry=True, env=env, now_ts=t0,
            )
            self.assertEqual(st_wr["consecutive_failures"], 0)
        if "source" in sig.parameters:
            st_se = mmm_v2.record_grok_circuit_outcome(
                "error", "network", run_id="r-standalone", source="standalone_exec", env=env, now_ts=t0,
            )
            self.assertEqual(st_se["consecutive_failures"], 0)

        # First logical failure (network) -> count=1, still closed
        st1 = mmm_v2.record_grok_circuit_outcome("error", "network", run_id="run-log-1", env=env, now_ts=t0)
        self.assertEqual(st1["consecutive_failures"], 1)
        self.assertFalse(st1["is_open"])

        # Same logical run via retry_of -> deduped, MUST remain count=1, closed!
        if "retry_of" in sig.parameters:
            st1_dup = mmm_v2.record_grok_circuit_outcome(
                "error", "network", run_id="run-log-1-b", retry_of="run-log-1", env=env, now_ts=t0 + 5.0,
            )
            self.assertEqual(st1_dup["consecutive_failures"], 1, "retry of same logical run must dedupe")
            self.assertFalse(st1_dup["is_open"])
        # Exact duplicate run_id -> also deduped
        st1_same = mmm_v2.record_grok_circuit_outcome(
            "error", "network", run_id="run-log-1", env=env, now_ts=t0 + 6.0,
        )
        self.assertEqual(st1_same["consecutive_failures"], 1)
        self.assertFalse(st1_same["is_open"])

        # Second distinct logical failure (quota) -> count=2, OPEN for 300s!
        t_open = t0 + 10.0
        st2 = mmm_v2.record_grok_circuit_outcome("error", "quota", run_id="run-log-2", env=env, now_ts=t_open)
        self.assertEqual(st2["consecutive_failures"], 2)
        self.assertTrue(st2["is_open"])
        self.assertAlmostEqual(st2["open_until"], t_open + 300.0, places=2)

        # After 300s expires, read_grok_circuit_state reports CLOSED
        st_exp = mmm_v2.read_grok_circuit_state(env=env, now_ts=t_open + 300.0)
        self.assertFalse(st_exp["is_open"])

        # ok/normal resets consecutive_failures to 0 and closes circuit immediately
        st_ok = mmm_v2.record_grok_circuit_outcome("ok", "normal", run_id="run-ok-3", env=env, now_ts=t_open + 20.0)
        self.assertEqual(st_ok["consecutive_failures"], 0)
        self.assertFalse(st_ok["is_open"])

        # 3) Symlink target refused (platform-safe mock)
        sym_path = os.path.join(self.root, "cb-sym.json")
        _write(sym_path, json.dumps({
            "version": 1, "provider": "grok", "consecutive_failures": 2,
            "opened_at": t0, "open_until": t0 + 300.0, "open_reason": "consecutive_upstream_failures",
        }))
        real_lstat = os.lstat

        def _fake_lstat(p, *a, **kw):
            if os.path.normcase(os.path.abspath(p)) == os.path.normcase(os.path.abspath(sym_path)):
                return mock.MagicMock(st_mode=0o120777, st_reparse_tag=0, st_file_attributes=0)
            return real_lstat(p, *a, **kw)

        with mock.patch.object(os.path, "islink", side_effect=lambda p: os.path.normcase(os.path.abspath(p)) == os.path.normcase(os.path.abspath(sym_path))), \
             mock.patch.object(os, "lstat", side_effect=_fake_lstat):
            st_sym = mmm_v2.read_grok_circuit_state(
                env={"MMM_TEST_MODE": "1", "MMM_GROK_CIRCUIT_FILE": sym_path},
                now_ts=t0 + 10.0,
            )
        self.assertFalse(st_sym["is_open"], "symlinked grok-circuit.json must be refused")

    def test_ws1_sync_grok_circuit_from_pool_opens_and_clears(self):
        self.assertTrue(hasattr(mmm_v2, "sync_grok_circuit_from_pool"), "mmm_v2.sync_grok_circuit_from_pool missing")
        cpath = os.path.join(self.root, "cb-pool.json")
        env = {"MMM_TEST_MODE": "1", "MMM_GROK_CIRCUIT_FILE": cpath}
        t0 = 1766000000.0

        # ok=False or total=0 must NOT open circuit
        st_bad = mmm_v2.sync_grok_circuit_from_pool({"ok": False, "total": 0, "available_count": 0}, env=env, now_ts=t0)
        self.assertFalse(st_bad["is_open"])

        # All accounts blocked with future overload/temp_unschedulable -> opens pool_blocked_until
        blocked_pool = {
            "ok": True,
            "total": 2,
            "available_count": 0,
            "rate_limited_count": 1,
            "unavailable_count": 1,
            "accounts": [
                {"id": 1, "state": "rate_limited", "rate_limit_reset_at": "2026-12-22T10:15:00Z",
                 "overload_until": None, "temp_unschedulable_until": None},
                {"id": 2, "state": "temp_paused", "rate_limit_reset_at": None,
                 "overload_until": "2026-12-22T10:20:00Z", "temp_unschedulable_until": None},
            ],
        }
        # Use a timestamp before 2026-12-22T10:15:00Z (1797934500)
        t_before = 1797934200.0  # 2026-12-22T10:10:00Z
        st_open = mmm_v2.sync_grok_circuit_from_pool(blocked_pool, env=env, now_ts=t_before)
        self.assertTrue(st_open["is_open"], "all-blocked Grok pool must open circuit: %r" % (st_open,))
        self.assertEqual(st_open.get("open_reason"), "all_pool_accounts_unavailable")
        self.assertIsNotNone(st_open.get("pool_blocked_until"))
        self.assertGreater(st_open["pool_blocked_until"], t_before)

        # When an account becomes available -> clears pool_blocked_until
        healthy_pool = {"ok": True, "total": 2, "available_count": 1, "accounts": []}
        st_clr = mmm_v2.sync_grok_circuit_from_pool(healthy_pool, env=env, now_ts=t_before + 10.0)
        self.assertFalse(st_clr["is_open"], "available_count > 0 must clear pool_blocked_until: %r" % (st_clr,))
        self.assertIsNone(st_clr.get("pool_blocked_until"))

    def test_ws1_cli_grok_retry_dedup_and_standalone_exec_excluded(self):
        self.assertTrue(hasattr(mmm_v2, "read_grok_circuit_state"), "mmm_v2.read_grok_circuit_state not implemented")
        fx = _init_git_fixture(self.root, self.ui_dir)
        cli = fx["cli"]
        b = "blk-ws1-retry"
        self.assertEqual(cli("new", b, "--branch", "feat/" + b, "--base", "integration").returncode, 0)
        wt = _worktree_for_branch(fx["repo"], "feat/" + b)
        self.assertEqual(cli("no-tdd", b, "--reason", "circuit retry dedup test").returncode, 0)
        _write(os.path.join(fx["coord"], "blocks", b, "allowed.txt"), "src/app.py\n")
        _write(os.path.join(wt, "src", "app.py"), "def add(a, b):\n    return a + b + 0\n")
        self.assertEqual(cli("commit", b, "--coordinator-direct", "-m", "impl", "--author", AUTHOR).returncode, 0)
        sha = _git(wt, "rev-parse", "HEAD")
        self.assertEqual(cli("gate", b, sha).returncode, 0)
        pf = os.path.join(fx["coord"], "blocks", b, "p.md")
        _write(pf, "Review src/app.py\n")

        # 1) Single logical run with 1 retry (2 attempts, both network_zero) -> consecutive_failures MUST be 1, NOT 2!
        _write(fx["mode_file"], "network_zero")
        p1 = cli(
            "run", b, "--role", "reviewer", "--model", "grok-4.7",
            "--prompt-file", pf, "--out", os.path.join(fx["coord"], "blocks", b, "g1.md"),
            extra_env={"MMM_RO_RETRY_MAX": "1", "MMM_RO_RETRY_BASE_SEC": "0.02"},
        )
        self.assertEqual(p1.returncode, 8, _show(p1))
        st1 = mmm_v2.read_grok_circuit_state(env={"MMM_TEST_MODE": "1", "MMM_GROK_CIRCUIT_FILE": fx["circuit_file"]})
        self.assertEqual(st1["consecutive_failures"], 1, "retried logical run must count once, got %r" % (st1,))
        self.assertFalse(st1["is_open"])

        # 2) standalone_exec failing with network_zero MUST NOT increment circuit!
        work_ex = os.path.join(self.root, "exec-work-ws1")
        os.makedirs(work_ex, exist_ok=True)
        p_ex = cli(
            "exec", "--role", "reviewer", "--model", "grok-4.7",
            "--cwd", work_ex, "--prompt-file", pf,
            "--out", os.path.join(self.root, "ex-out.md"),
            "--audit-log", os.path.join(self.root, "ex-audit.jsonl"),
        )
        self.assertEqual(p_ex.returncode, 8, _show(p_ex))
        st_ex = mmm_v2.read_grok_circuit_state(env={"MMM_TEST_MODE": "1", "MMM_GROK_CIRCUIT_FILE": fx["circuit_file"]})
        self.assertEqual(st_ex["consecutive_failures"], 1, "standalone_exec must not increment circuit: %r" % (st_ex,))
        self.assertFalse(st_ex["is_open"])

        # 3) Generic provider_error MUST NOT increment circuit!
        _write(fx["mode_file"], "provider_err")
        p_pe = cli(
            "run", b, "--role", "reviewer", "--model", "grok-4.7",
            "--prompt-file", pf, "--out", os.path.join(fx["coord"], "blocks", b, "g-pe.md"),
        )
        self.assertNotEqual(p_pe.returncode, 0)
        st_pe = mmm_v2.read_grok_circuit_state(env={"MMM_TEST_MODE": "1", "MMM_GROK_CIRCUIT_FILE": fx["circuit_file"]})
        self.assertEqual(st_pe["consecutive_failures"], 1, "generic provider_error must not increment circuit")

        # 4) Second distinct logical Grok failure (quota_pi) -> opens circuit!
        _write(fx["mode_file"], "quota_pi")
        p2 = cli(
            "run", b, "--role", "reviewer", "--model", "grok-4.7",
            "--prompt-file", pf, "--out", os.path.join(fx["coord"], "blocks", b, "g2.md"),
        )
        self.assertEqual(p2.returncode, 4, _show(p2))
        st2 = mmm_v2.read_grok_circuit_state(env={"MMM_TEST_MODE": "1", "MMM_GROK_CIRCUIT_FILE": fx["circuit_file"]})
        self.assertEqual(st2["consecutive_failures"], 2)
        self.assertTrue(st2["is_open"], "2 distinct logical Grok failures must open circuit: %r" % (st2,))

    def test_ws1_reserved_log_events_security_fields_and_protected_out_paths(self):
        fx = _init_git_fixture(self.root, self.ui_dir)
        cli = fx["cli"]
        b = "blk-ws1-forge"
        self.assertEqual(cli("new", b, "--branch", "feat/" + b, "--base", "integration").returncode, 0)
        self.assertEqual(cli("no-tdd", b, "--reason", "anti-forgery test").returncode, 0)

        # Reserved circuit/admission event names rejected by mmm-block log
        for ev_name in ("grok_circuit_open", "grok_circuit_state", "circuit_admission", "fallback_admitted"):
            p = cli("log", ev_name, "block=" + b)
            self.assertNotEqual(p.returncode, 0, "mmm-block log must reject reserved event %s\n%s" % (ev_name, _show(p)))

        # Reserved circuit/review-policy security fields rejected by mmm-block log
        for bad_kv in (
            "review_policy_mode=grok_circuit_open_distinct_model",
            "review_lens=adversarial_security",
            "circuit_evidence=forged",
        ):
            p = cli("log", "custom_note", bad_kv)
            self.assertNotEqual(p.returncode, 0, "mmm-block log must reject security field %s\n%s" % (bad_kv, _show(p)))

        # --out and --audit-log MUST NOT overlap MMM_GROK_CIRCUIT_FILE or review-passes.json
        pf = os.path.join(fx["coord"], "blocks", b, "p.md")
        _write(pf, "Review code\n")
        work = os.path.join(self.root, "work-forge")
        os.makedirs(work, exist_ok=True)
        for bad_out in (
            fx["circuit_file"],
            os.path.join(fx["coord"], "blocks", b, "review-passes.json"),
        ):
            p_run = cli("run", b, "--role", "reviewer", "--model", "gpt-6.3-astra", "--prompt-file", pf, "--out", bad_out)
            self.assertNotEqual(p_run.returncode, 0, "run --out must reject protected path %s\n%s" % (bad_out, _show(p_run)))
        p_ex_out = cli(
            "exec", "--role", "reviewer", "--model", "gpt-6.3-astra",
            "--cwd", work, "--prompt-file", pf, "--out", fx["circuit_file"],
        )
        self.assertNotEqual(p_ex_out.returncode, 0, "exec --out must reject MMM_GROK_CIRCUIT_FILE\n" + _show(p_ex_out))
        p_ex_aud = cli(
            "exec", "--role", "reviewer", "--model", "gpt-6.3-astra",
            "--cwd", work, "--prompt-file", pf,
            "--out", os.path.join(work, "ok-out.md"),
            "--audit-log", fx["circuit_file"],
        )
        self.assertNotEqual(p_ex_aud.returncode, 0, "exec --audit-log must reject MMM_GROK_CIRCUIT_FILE\n" + _show(p_ex_aud))

    def test_ws1_tampered_circuit_json_without_audited_events_cannot_authorize_fallback(self):
        fx = _init_git_fixture(self.root, self.ui_dir)
        cli = fx["cli"]
        b = "blk-ws1-tamper"
        _wt, sha = _prepare_high_risk_block(fx, b)
        pf = os.path.join(fx["coord"], "blocks", b, "p.md")
        _write(pf, "High risk review\n")

        # 1st reviewer: gpt-6.3-astra PASS
        _write(fx["mode_file"], "pass")
        out1 = os.path.join(fx["coord"], "blocks", b, "r-astra.md")
        self.assertEqual(cli("run", b, "--role", "reviewer", "--model", "gpt-6.3-astra", "--prompt-file", pf, "--out", out1).returncode, 0)
        self.assertEqual(cli("review-pass", b, sha, "--model", "gpt-6.3-astra", "--file", out1).returncode, 0)

        # Plant tampered OPEN grok-circuit.json WITHOUT real audited Grok failure events in events.jsonl
        now_ts = time.time()
        _write(fx["circuit_file"], json.dumps({
            "version": 1,
            "provider": "grok",
            "consecutive_failures": 2,
            "opened_at": now_ts - 5.0,
            "open_until": now_ts + 295.0,
            "open_reason": "consecutive_upstream_failures",
            "last_failure_reason": "network",
            "last_failure_run_id": "forged-nonexistent-run",
            "last_failure_at": now_ts - 5.0,
        }))

        out2 = os.path.join(fx["coord"], "blocks", b, "r-sol.md")
        p_sol = cli(
            "run", b, "--role", "reviewer", "--model", "gpt-6.2-sol",
            "--review-lens", "adversarial-security",
            "--prompt-file", pf, "--out", out2,
        )
        self.assertNotIn("unrecognized arguments", _text(p_sol), "--review-lens flag must be recognized by mmm-block run")
        # Even if cmd_run ran as an extra check (or rejected outright), it MUST NOT stamp fallback authorization
        evs = [e for e in _read_jsonl(os.path.join(fx["coord"], "events.jsonl"))
               if e.get("block") == b and e.get("model") == "gpt-6.2-sol"]
        for ev in evs:
            self.assertNotEqual(
                ev.get("review_policy_mode"),
                "grok_circuit_open_distinct_model",
                "tampered grok-circuit.json without audited Grok failures MUST NOT stamp fallback mode: %r" % (ev,),
            )
        if p_sol.returncode == 0:
            cli("review-pass", b, sha, "--model", "gpt-6.2-sol", "--file", out2)
        p_merge = cli("merge", b, sha)
        self.assertNotEqual(
            p_merge.returncode, 0,
            "tampered grok-circuit.json MUST NOT unlock risk=high merge!\n" + _show(p_merge),
        )

    def test_ws1_high_risk_e2e_fallback_and_survives_cooldown_expiry(self):
        fx = _init_git_fixture(self.root, self.ui_dir)
        cli = fx["cli"]
        b = "blk-ws1-e2e"
        _wt, sha = _prepare_high_risk_block(fx, b, test_writer="claude-sonnet-5-5", writer_model="gemini-4-neon")
        pf = os.path.join(fx["coord"], "blocks", b, "p.md")
        _write(pf, "Audit src/app.py carefully.\n")

        # 1) Primary security reviewer: gpt-6.3-astra PASS
        _write(fx["mode_file"], "pass")
        out1 = os.path.join(fx["coord"], "blocks", b, "r-astra.md")
        p1 = cli("run", b, "--role", "reviewer", "--model", "gpt-6.3-astra", "--prompt-file", pf, "--out", out1)
        self.assertEqual(p1.returncode, 0, _show(p1))
        rp1 = cli("review-pass", b, sha, "--model", "gpt-6.3-astra", "--file", out1)
        self.assertEqual(rp1.returncode, 0, _show(rp1))

        # 2) Two distinct audited logical Grok failures (network + quota)
        _write(fx["mode_file"], "network_zero")
        pg1 = cli("run", b, "--role", "reviewer", "--model", "grok-4.7", "--prompt-file", pf,
                  "--out", os.path.join(fx["coord"], "blocks", b, "g-fail-1.md"))
        self.assertEqual(pg1.returncode, 8, _show(pg1))
        _write(fx["mode_file"], "quota_pi")
        pg2 = cli("run", b, "--role", "reviewer", "--model", "grok-4.7", "--prompt-file", pf,
                  "--out", os.path.join(fx["coord"], "blocks", b, "g-fail-2.md"))
        self.assertEqual(pg2.returncode, 4, _show(pg2))

        # 3) Fallback reviewer: gpt-6.2-sol with --review-lens adversarial-security
        _write(fx["mode_file"], "pass")
        out2 = os.path.join(fx["coord"], "blocks", b, "r-sol.md")
        dumped_prompt = os.path.join(self.root, "sol-isolated-prompt.md")
        p2 = cli(
            "run", b, "--role", "reviewer", "--model", "gpt-6.2-sol",
            "--review-lens", "adversarial-security",
            "--prompt-file", pf, "--out", out2,
            extra_env={"MMM_V28_DUMP_PROMPT_FILE": dumped_prompt},
        )
        self.assertEqual(p2.returncode, 0, _show(p2))

        # Verify adversarial security preamble was injected BEFORE prompt_sha256!
        self.assertTrue(os.path.isfile(dumped_prompt), "isolated prompt was not passed to fake pi")
        iso_bytes = _read_bytes(dumped_prompt)
        iso_text = iso_bytes.decode("utf-8", errors="replace")
        self.assertRegex(
            iso_text, r"(?i)adversarial|threat|trust boundar|privilege|TOCTOU|symlink|fail-open|对抗|安全审计",
            "adversarial security preamble missing from isolated prompt:\n" + iso_text[:600],
        )

        # Verify spawn + exit events carry matching policy metadata, circuit_evidence, and exact prompt_sha256
        all_evs = _read_jsonl(os.path.join(fx["coord"], "events.jsonl"))
        sol_spawns = [e for e in all_evs if e.get("block") == b and e.get("event") == "spawn" and e.get("model") == "gpt-6.2-sol"]
        sol_exits = [e for e in all_evs if e.get("block") == b and e.get("event") == "exit" and e.get("model") == "gpt-6.2-sol"]
        self.assertEqual(len(sol_spawns), 1, sol_spawns)
        self.assertEqual(len(sol_exits), 1, sol_exits)
        sp, ex = sol_spawns[0], sol_exits[0]
        self.assertEqual(sp.get("prompt_sha256"), hashlib.sha256(iso_bytes).hexdigest(),
                         "adversarial preamble MUST be injected BEFORE prompt_sha256 is computed")
        for rec in (sp, ex):
            self.assertEqual(rec.get("review_policy_mode"), "grok_circuit_open_distinct_model")
            self.assertEqual(rec.get("review_lens"), "adversarial_security")
            ce = rec.get("circuit_evidence")
            self.assertIsInstance(ce, dict, "circuit_evidence missing: %r" % (rec,))
            self.assertGreaterEqual(len(ce.get("failure_run_ids") or ce.get("logical_failure_ids") or []), 2)
            self.assertLessEqual(float(ce["opened_at"]), float(ce["admitted_at"]))
            self.assertLess(float(ce["admitted_at"]), float(ce["opened_at"]) + 300.0)

        # 4) Expire external circuit file AND simulate Grok recovery BEFORE review-pass / merge / finish!
        _write(fx["circuit_file"], json.dumps({
            "version": 1, "provider": "grok", "consecutive_failures": 0,
            "opened_at": None, "open_until": 1000.0, "open_reason": None,
            "last_success_at": time.time(),
        }))

        rp2 = cli("review-pass", b, sha, "--model", "gpt-6.2-sol", "--file", out2)
        self.assertEqual(rp2.returncode, 0, "delayed review-pass after cooldown expiry must succeed:\n" + _show(rp2))

        rps = json.loads(_read_text(os.path.join(fx["coord"], "blocks", b, "review-passes.json")))
        sol_ticket = rps["passes"]["gpt-6.2-sol"]
        self.assertEqual(sol_ticket.get("review_policy_mode"), "grok_circuit_open_distinct_model")
        self.assertEqual(sol_ticket.get("review_lens"), "adversarial_security")
        self.assertIsInstance(sol_ticket.get("circuit_evidence"), dict)

        # 5) Delayed finish (merge + integration gate --full + set done / require_done_gates) MUST SUCCEED!
        p_fin = cli("finish", b, sha, "--timeout", "120")
        self.assertEqual(p_fin.returncode, 0, "finish after cooldown expiry must succeed:\n" + _show(p_fin))
        self.assertEqual(cli("get", b).stdout.strip(), "done")

    def test_ws1_high_risk_fallback_blocked_when_closed_or_after_grok_reset(self):
        fx = _init_git_fixture(self.root, self.ui_dir)
        cli = fx["cli"]
        b = "blk-ws1-closed"
        _wt, sha = _prepare_high_risk_block(fx, b)
        pf = os.path.join(fx["coord"], "blocks", b, "p.md")
        _write(pf, "Review high risk block\n")

        # 1st pass: gpt-6.3-astra
        _write(fx["mode_file"], "pass")
        out1 = os.path.join(fx["coord"], "blocks", b, "r-astra.md")
        self.assertEqual(cli("run", b, "--role", "reviewer", "--model", "gpt-6.3-astra", "--prompt-file", pf, "--out", out1).returncode, 0)
        self.assertEqual(cli("review-pass", b, sha, "--model", "gpt-6.3-astra", "--file", out1).returncode, 0)

        # 2 Grok failures followed by 1 Grok ok/normal RESET -> circuit is CLOSED again!
        _write(fx["mode_file"], "network_zero")
        self.assertEqual(cli("run", b, "--role", "reviewer", "--model", "grok-4.7", "--prompt-file", pf,
                             "--out", os.path.join(fx["coord"], "blocks", b, "gf1.md")).returncode, 8)
        _write(fx["mode_file"], "quota_pi")
        self.assertEqual(cli("run", b, "--role", "reviewer", "--model", "grok-4.7", "--prompt-file", pf,
                             "--out", os.path.join(fx["coord"], "blocks", b, "gf2.md")).returncode, 4)
        # Intervening Grok success on same block resets circuit
        _write(fx["mode_file"], "pass")
        self.assertEqual(cli("run", b, "--role", "reviewer", "--model", "grok-4.7", "--prompt-file", pf,
                             "--out", os.path.join(fx["coord"], "blocks", b, "g-ok.md")).returncode, 0)

        # Now try gpt-6.2-sol fallback -> MUST NOT be authorized as circuit-open fallback
        out2 = os.path.join(fx["coord"], "blocks", b, "r-sol.md")
        p_sol = cli("run", b, "--role", "reviewer", "--model", "gpt-6.2-sol",
                    "--review-lens", "adversarial-security", "--prompt-file", pf, "--out", out2)
        self.assertNotIn("unrecognized arguments", _text(p_sol), "--review-lens flag must be recognized by mmm-block run")
        if p_sol.returncode == 0:
            cli("review-pass", b, sha, "--model", "gpt-6.2-sol", "--file", out2)
        p_merge = cli("merge", b, sha)
        self.assertNotEqual(p_merge.returncode, 0, "fallback must be blocked after Grok ok/normal reset!\n" + _show(p_merge))

    def test_ws1_high_risk_fallback_blocks_same_model_gpt_author_unverified_iso_and_forged_provenance(self):
        fx = _init_git_fixture(self.root, self.ui_dir)
        cli = fx["cli"]
        mod = _load_mmm_block()

        # (a) --review-lens adversarial-security rejected on non-reviewer roles
        b_lens = "blk-ws1-lens-role"
        self.assertEqual(cli("new", b_lens, "--branch", "feat/" + b_lens, "--base", "integration").returncode, 0)
        self.assertEqual(cli("no-tdd", b_lens, "--reason", "lens role check").returncode, 0)
        pf_lens = os.path.join(fx["coord"], "blocks", b_lens, "p.md")
        _write(pf_lens, "Task\n")
        for bad_role in ("writer", "test-writer", "arbitrator"):
            p_bad = cli("run", b_lens, "--role", bad_role, "--model", "gpt-6.2-sol",
                        "--review-lens", "adversarial-security", "--prompt-file", pf_lens)
            self.assertNotEqual(p_bad.returncode, 0, "--review-lens adversarial-security must fail for role=%s" % bad_role)
            self.assertNotIn("unrecognized arguments", _text(p_bad), "--review-lens must be parsed before role rejection")

        # (b) Same canonical model (gpt-6.3-astra x 2) MUST FAIL even when Grok circuit is OPEN
        b_same = "blk-ws1-samemodel"
        _wt1, sha1 = _prepare_high_risk_block(fx, b_same)
        pf1 = os.path.join(fx["coord"], "blocks", b_same, "p.md")
        _write(pf1, "Review\n")
        _write(fx["mode_file"], "network_zero")
        self.assertEqual(cli("run", b_same, "--role", "reviewer", "--model", "grok-4.7", "--prompt-file", pf1,
                             "--out", os.path.join(fx["coord"], "blocks", b_same, "gf1.md")).returncode, 8)
        _write(fx["mode_file"], "quota_pi")
        self.assertEqual(cli("run", b_same, "--role", "reviewer", "--model", "grok-4.7", "--prompt-file", pf1,
                             "--out", os.path.join(fx["coord"], "blocks", b_same, "gf2.md")).returncode, 4)
        _write(fx["mode_file"], "pass")
        o_a1 = os.path.join(fx["coord"], "blocks", b_same, "a1.md")
        o_a2 = os.path.join(fx["coord"], "blocks", b_same, "a2.md")
        self.assertEqual(cli("run", b_same, "--role", "reviewer", "--model", "gpt-6.3-astra", "--prompt-file", pf1, "--out", o_a1).returncode, 0)
        self.assertEqual(cli("review-pass", b_same, sha1, "--model", "gpt-6.3-astra", "--file", o_a1).returncode, 0)
        self.assertEqual(cli("run", b_same, "--role", "reviewer", "--model", "gpt-6.3-astra",
                             "--review-lens", "adversarial-security", "--prompt-file", pf1, "--out", o_a2).returncode, 0)
        cli("review-pass", b_same, sha1, "--model", "gpt-6.3-astra", "--file", o_a2)
        self.assertNotEqual(cli("merge", b_same, sha1).returncode, 0, "gpt-6.3-astra x 2 must NEVER pass high risk")

        # (c) GPT writer OR GPT test-writer MUST FAIL even when circuit is OPEN (zero self-review)
        for tag, tw, wm in (("gpt-writer", "claude-sonnet-5-5", "gpt-6.2-sol"), ("gpt-tw", "gpt-6.2-sol", "gemini-4-neon")):
            b_g = "blk-ws1-" + tag
            _wtg, _shag = _prepare_high_risk_block(fx, b_g, test_writer=tw, writer_model=wm)
            pfg = os.path.join(fx["coord"], "blocks", b_g, "p.md")
            _write(pfg, "Review\n")
            p_self = cli("run", b_g, "--role", "reviewer", "--model", "gpt-6.2-sol",
                         "--review-lens", "adversarial-security", "--prompt-file", pfg)
            self.assertNotEqual(p_self.returncode, 0, "%s must block GPT reviewer" % tag)

        # (d) Forged review-passes.json claiming fallback WITHOUT matching spawn/exit provenance,
        #     OR without isolation_verified=True, MUST FAIL review_pass_problem()
        bd = os.path.join(fx["coord"], "blocks", b_same)
        faked_rep = os.path.join(bd, "forged-sol.md")
        raw_rep = b"Independent adversarial security audit.\nVERDICT: PASS\nNo blocking issue found.\n"
        with open(faked_rep, "wb") as rfh:
            rfh.write(raw_rep)
        rps_p = os.path.join(bd, "review-passes.json")
        rps = json.loads(_read_text(rps_p))
        rps["passes"]["gpt-6.2-sol"] = {
            "block": b_same,
            "sha": sha1,
            "model": "gpt-6.2-sol",
            "canonical_model": "gpt-6.2-sol",
            "family": "gpt",
            "self_review": False,
            "run_id": "forged-sol-run-001",
            "frozen_digest": rps["passes"]["gpt-6.3-astra"].get("frozen_digest"),
            "isolation_verified": True,
            "review_verdict": "PASS",
            "review_policy_mode": "grok_circuit_open_distinct_model",
            "review_lens": "adversarial_security",
            "circuit_evidence": {"opened_at": 100.0, "admitted_at": 110.0, "open_until": 400.0, "failure_run_ids": ["x1", "x2"]},
            "report": faked_rep,
            "snapshot": faked_rep,
            "sha256": hashlib.sha256(raw_rep).hexdigest(),
        }
        _write(rps_p, json.dumps(rps, indent=2) + "\n")
        prev_cwd = os.getcwd()
        os.chdir(fx["repo"])
        try:
            with mock.patch.dict(os.environ, {"MMM_COORD": fx["coord"]}):
                self.assertIsNotNone(
                    mod.review_pass_problem(b_same, sha1),
                    "forged fallback ticket without matching spawn/exit provenance must fail",
                )
        finally:
            os.chdir(prev_cwd)

        # (e) Unverified isolation (no_guard canary missing) on gpt-6.2-sol MUST FAIL
        _write(fx["mode_file"], "no_guard")
        o_ng = os.path.join(bd, "sol-noguard.md")
        p_ng = cli("run", b_same, "--role", "reviewer", "--model", "gpt-6.2-sol",
                   "--review-lens", "adversarial-security", "--prompt-file", pf1, "--out", o_ng)
        self.assertNotEqual(p_ng.returncode, 0, "missing guard canary must fail closed\n" + _show(p_ng))

    def test_ws1_cmd_status_shows_grok_circuit_state_and_gpt_first_guidance(self):
        fx = _init_git_fixture(self.root, self.ui_dir)
        cli = fx["cli"]
        b = "blk-ws1-status"
        _prepare_high_risk_block(fx, b)

        # Closed state: status mentions Grok circuit CLOSED + GPT-first guidance
        p_closed = cli("status", b)
        self.assertEqual(p_closed.returncode, 0, _show(p_closed))
        txt_c = _text(p_closed)
        self.assertRegex(txt_c, r"(?i)Grok.*(熔断|circuit).*(CLOSED|关闭)", "status must show Grok circuit CLOSED:\n" + txt_c)
        self.assertRegex(txt_c, r"GPT-first|gpt-6\.3-astra", "high-risk status must show GPT-first guidance:\n" + txt_c)

        # Open state: status displays OPEN + gpt-6.2-sol + adversarial-security
        now_ts = time.time()
        _write(fx["circuit_file"], json.dumps({
            "version": 1, "provider": "grok", "consecutive_failures": 2,
            "opened_at": now_ts - 10.0, "open_until": now_ts + 290.0,
            "open_reason": "consecutive_upstream_failures",
            "last_failure_reason": "network", "last_failure_run_id": "r-st-1",
        }))
        p_open = cli("status", b)
        self.assertEqual(p_open.returncode, 0, _show(p_open))
        txt_o = _text(p_open)
        self.assertRegex(txt_o, r"(?i)Grok.*(熔断|circuit).*OPEN", "status must show Grok circuit OPEN:\n" + txt_o)
        self.assertIn("gpt-6.2-sol", txt_o)
        self.assertIn("adversarial-security", txt_o)


# ===========================================================================
# WS2 — Direct-Writer Attribution, TOML Bearer Token & External-Proxy Quota
# ===========================================================================
class TestWS2AttributionTomlBearerAndQuota(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mmm-v28-ws2-")
        self.root = self.tmp.name
        self.ui_dir = os.path.join(self.root, "ui")
        os.makedirs(self.ui_dir, exist_ok=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_ws2_resolve_coordinator_writer_model_precedence_and_fail_closed(self):
        mod = _load_mmm_block()
        self.assertTrue(
            hasattr(mod, "_resolve_coordinator_writer_model"),
            "mmm-block._resolve_coordinator_writer_model not implemented",
        )
        fx = _init_git_fixture(self.root, self.ui_dir, project_extra={"coordinator_model": "gemini-4-carbon"})
        cli = fx["cli"]

        prev_cwd = os.getcwd()
        os.chdir(fx["repo"])
        try:
            with mock.patch.dict(os.environ, {"MMM_COORD": fx["coord"]}):
                # 1) explicit --writer-model wins over env and project.json
                self.assertEqual(
                    mod._resolve_coordinator_writer_model(
                        explicit_writer_model="gpt-6.2-sol",
                        env={"MMM_COORD_MODEL": "claude-sonnet-5-5"},
                    ),
                    "gpt-6.2-sol",
                )
                # 2) MMM_COORD_MODEL wins over project.json
                self.assertEqual(
                    mod._resolve_coordinator_writer_model(
                        explicit_writer_model=None,
                        env={"MMM_COORD_MODEL": "claude-sonnet-5-5"},
                    ),
                    "claude-sonnet-5-5",
                )
                # 3) project.json wins over default
                self.assertEqual(
                    mod._resolve_coordinator_writer_model(explicit_writer_model=None, env={}),
                    "gemini-4-carbon",
                )
                # 4) Invalid / unknown / empty explicit or env MUST fail closed (SystemExit / ValueError)
                for bad in ("", "   ", "unknown-model-xyz", "-flag"):
                    with self.assertRaises((SystemExit, ValueError), msg="bad explicit=%r must fail closed" % (bad,)):
                        mod._resolve_coordinator_writer_model(explicit_writer_model=bad, env={})
                for bad_env in ("   ", "totally-invalid-model"):
                    with self.assertRaises((SystemExit, ValueError), msg="bad env=%r must fail closed" % (bad_env,)):
                        mod._resolve_coordinator_writer_model(explicit_writer_model=None, env={"MMM_COORD_MODEL": bad_env})
        finally:
            os.chdir(prev_cwd)

        # 5) Default fallback without project.json coordinator_model -> gemini-4-neon
        fx2 = _init_git_fixture(self.root, self.ui_dir)
        os.chdir(fx2["repo"])
        try:
            with mock.patch.dict(os.environ, {"MMM_COORD": fx2["coord"]}):
                self.assertEqual(mod._resolve_coordinator_writer_model(explicit_writer_model=None, env={}), "gemini-4-neon")
        finally:
            os.chdir(prev_cwd)

        # 6) Spawned writer precedence + conflicting --writer-model fails closed
        b = "blk-ws2-spawn-prec"
        self.assertEqual(cli("new", b, "--branch", "feat/" + b, "--base", "integration").returncode, 0)
        wt = _worktree_for_branch(fx["repo"], "feat/" + b)
        self.assertEqual(cli("no-tdd", b, "--reason", "spawned writer precedence").returncode, 0)
        _write(os.path.join(fx["coord"], "blocks", b, "allowed.txt"), "src/app.py\n")
        pf = os.path.join(fx["coord"], "blocks", b, "pw.md")
        _write(pf, "Edit src/app.py\n")
        p_w = cli("run", b, "--role", "writer", "--model", "gpt-6.2-sol", "--prompt-file", pf,
                  "--out", os.path.join(fx["coord"], "blocks", b, "w.md"),
                  extra_env={"MMM_V28_CODEX_WRITE_SRC": "1"})
        self.assertEqual(p_w.returncode, 0, _show(p_w))

        # Conflicting --writer-model against un-committed spawned writer MUST FAIL CLOSED
        p_conf = cli("commit", b, "-m", "conflict", "--author", AUTHOR, "--writer-model", "gemini-4-neon")
        self.assertNotEqual(p_conf.returncode, 0, "conflicting --writer-model must fail closed!\n" + _show(p_conf))

        # Omitting --writer-model (even with MMM_COORD_MODEL set) preserves spawned_writer = gpt-6.2-sol
        p_ok = cli("commit", b, "-m", "keep spawned", "--author", AUTHOR,
                   extra_env={"MMM_COORD_MODEL": "gemini-4-neon"})
        self.assertEqual(p_ok.returncode, 0, _show(p_ok))
        commits = [e for e in _read_jsonl(os.path.join(fx["coord"], "events.jsonl"))
                   if e.get("block") == b and e.get("event") == "commit"]
        self.assertEqual(commits[-1].get("writer_mode"), "spawned_writer")
        self.assertEqual(commits[-1].get("writer_model"), "gpt-6.2-sol")

    def test_ws2_direct_commit_family_separation_normal_and_high_risk(self):
        fx = _init_git_fixture(self.root, self.ui_dir)
        cli = fx["cli"]

        # 1) risk=normal with claude test-writer + --writer-model claude-sonnet-5-5
        bn = "blk-ws2-fam-norm"
        self.assertEqual(cli("new", bn, "--branch", "feat/" + bn, "--base", "integration").returncode, 0)
        wtn = _worktree_for_branch(fx["repo"], "feat/" + bn)
        self.assertEqual(cli("no-tdd", bn, "--reason", "family sep normal").returncode, 0)
        self.assertEqual(cli("note", bn, "test_writer_model=claude-sonnet-5-5").returncode, 0)
        _write(os.path.join(fx["coord"], "blocks", bn, "allowed.txt"), "src/app.py\n")
        _write(os.path.join(wtn, "src", "app.py"), "def add(a, b):\n    return a + b + 0\n")
        head_before = _git(wtn, "rev-parse", "HEAD")

        # Without exemption -> MUST FAIL, leaving HEAD and index untouched
        p_fail = cli("commit", bn, "-m", "same fam", "--author", AUTHOR, "--writer-model", "claude-sonnet-5-5")
        self.assertNotEqual(p_fail.returncode, 0, "same-family direct commit without exemption must fail\n" + _show(p_fail))
        self.assertEqual(_git(wtn, "rev-parse", "HEAD"), head_before)
        self.assertEqual(_git(wtn, "diff", "--cached", "--name-only"), "")

        # Exemption with too-short reason -> MUST FAIL
        p_short = cli("commit", bn, "-m", "same fam", "--author", AUTHOR,
                      "--writer-model", "claude-sonnet-5-5", "--allow-same-family-test", "--reason", "short")
        self.assertNotEqual(p_short.returncode, 0, "short exemption reason must fail\n" + _show(p_short))

        # Exemption with valid reason -> SUCCEEDS and emits same_family_test_exempt with role="writer" + model
        p_ex = cli("commit", bn, "-m", "same fam exempt", "--author", AUTHOR,
                   "--writer-model", "claude-sonnet-5-5", "--allow-same-family-test",
                   "--reason", "approved emergency hotfix by coordinator")
        self.assertEqual(p_ex.returncode, 0, _show(p_ex))
        evs = [e for e in _read_jsonl(os.path.join(fx["coord"], "events.jsonl")) if e.get("block") == bn]
        exempts = [e for e in evs if e.get("event") == "same_family_test_exempt"]
        self.assertTrue(exempts, "missing same_family_test_exempt audit event")
        self.assertEqual(exempts[-1].get("role"), "writer")
        self.assertEqual(exempts[-1].get("model"), "claude-sonnet-5-5")
        self.assertIn("approved emergency", exempts[-1].get("reason") or "")

        # 2) risk=high -> HARD FAIL even WITH --allow-same-family-test --reason!
        bh = "blk-ws2-fam-high"
        self.assertEqual(cli("new", bh, "--branch", "feat/" + bh, "--base", "integration", "--risk", "high").returncode, 0)
        wth = _worktree_for_branch(fx["repo"], "feat/" + bh)
        self.assertEqual(cli("note", bh, "test_writer_model=claude-sonnet-5-5").returncode, 0)
        _write(os.path.join(fx["coord"], "blocks", bh, "allowed.txt"), "src/app.py\ntests/test_app.py\n")
        _write(os.path.join(wth, "tests", "test_app.py"),
               "import unittest\nfrom src.app import add\n\nclass T(unittest.TestCase):\n"
               "    def test_add(self):\n        self.assertEqual(add(0, 0), 9)\n")
        self.assertEqual(cli("red-check", bh, "--", sys.executable, "-m", "unittest", "discover", "-s", "tests").returncode, 0)
        self.assertEqual(cli("freeze-tests", bh, "--test-writer-model", "claude-sonnet-5-5").returncode, 0)
        _write(os.path.join(wth, "src", "app.py"), "def add(a, b):\n    return 9 if (a == 0 and b == 0) else a + b\n")
        head_h_before = _git(wth, "rev-parse", "HEAD")

        p_hi = cli("commit", bh, "-m", "high same fam", "--author", AUTHOR,
                   "--writer-model", "claude-sonnet-5-5", "--allow-same-family-test",
                   "--reason", "trying to bypass high risk separation")
        self.assertNotEqual(p_hi.returncode, 0, "risk=high must HARD FAIL same-family direct commit!\n" + _show(p_hi))
        self.assertEqual(_git(wth, "rev-parse", "HEAD"), head_h_before)
        self.assertEqual(_git(wth, "diff", "--cached", "--name-only"), "")

    def test_ws2_direct_commit_retire_list_rejects_before_staging(self):
        fx = _init_git_fixture(self.root, self.ui_dir)
        cli = fx["cli"]
        b = "blk-ws2-retire"
        self.assertEqual(cli("new", b, "--branch", "feat/" + b, "--base", "integration").returncode, 0)
        wt = _worktree_for_branch(fx["repo"], "feat/" + b)
        self.assertEqual(cli("no-tdd", b, "--reason", "retire pre-staging test").returncode, 0)
        self.assertEqual(cli("note", b, "test_writer_model=claude-sonnet-5-5").returncode, 0)
        _write(os.path.join(fx["coord"], "blocks", b, "allowed.txt"), "src/app.py\nretire.json\n")
        _write(os.path.join(wt, "retire.json"), json.dumps({
            "approved_by_boss": True,
            "approval_note": "approved retirement test",
            "backend": [{"id": "tests/test_app.py::T::test_old", "xfail_manifest": False, "reason": "obsolete"}],
            "vitest": [],
            "vitest_files": [],
        }, indent=2) + "\n")
        _write(os.path.join(wt, "src", "app.py"), "def add(a, b):\n    return a + b + 0\n")
        head_before = _git(wt, "rev-parse", "HEAD")

        # Violates same-family separation -> MUST reject BEFORE git add -A!
        p = cli("commit", b, "-m", "retire blocked", "--author", AUTHOR,
                "--retire-list", "retire.json", "--writer-model", "claude-sonnet-5-5")
        self.assertNotEqual(p.returncode, 0, "retire commit must reject same-family direct writer\n" + _show(p))
        self.assertNotIn("unrecognized arguments", _text(p), "--writer-model must be recognized by commit --retire-list")
        self.assertEqual(_git(wt, "rev-parse", "HEAD"), head_before)
        self.assertEqual(_git(wt, "diff", "--cached", "--name-only"), "", "index must stay completely unstaged")
        st_lines = _read_text(os.path.join(fx["coord"], "blocks", b + ".state")).splitlines()
        self.assertFalse(
            any(ln.lstrip().startswith("writer_model:") for ln in st_lines),
            "rejected retire commit must not record writer_model in .state: %r" % (st_lines,),
        )
        evs = [e for e in _read_jsonl(os.path.join(fx["coord"], "events.jsonl")) if e.get("block") == b]
        self.assertFalse(any(e.get("event") in ("commit", "same_family_test_exempt") for e in evs))

    def test_ws2_direct_commit_codex_blocks_gpt_self_review(self):
        fx = _init_git_fixture(self.root, self.ui_dir)
        cli = fx["cli"]
        b = "blk-ws2-codex-direct"
        self.assertEqual(cli("new", b, "--branch", "feat/" + b, "--base", "integration").returncode, 0)
        wt = _worktree_for_branch(fx["repo"], "feat/" + b)
        self.assertEqual(cli("no-tdd", b, "--reason", "codex direct attribution").returncode, 0)
        _write(os.path.join(fx["coord"], "blocks", b, "allowed.txt"), "src/app.py\n")
        _write(os.path.join(wt, "src", "app.py"), "def add(a, b):\n    return a + b + 0\n")

        p_com = cli("commit", b, "--coordinator-direct", "-m", "codex direct", "--author", AUTHOR,
                    extra_env={"MMM_COORD_MODEL": "gpt-6.3-astra"})
        self.assertEqual(p_com.returncode, 0, _show(p_com))
        sha = _git(wt, "rev-parse", "HEAD")
        self.assertEqual(cli("gate", b, sha).returncode, 0)

        commits = [e for e in _read_jsonl(os.path.join(fx["coord"], "events.jsonl"))
                   if e.get("block") == b and e.get("event") == "commit"]
        self.assertEqual(commits[-1].get("writer_mode"), "coordinator_direct")
        self.assertEqual(commits[-1].get("coordinator_model"), "gpt-6.3-astra")

        pf = os.path.join(fx["coord"], "blocks", b, "p.md")
        _write(pf, "Review code\n")
        for gpt_rev in ("gpt-6.3-astra", "gpt-6.2-sol"):
            p_rev = cli("run", b, "--role", "reviewer", "--model", gpt_rev, "--prompt-file", pf)
            self.assertNotEqual(p_rev.returncode, 0, "%s must be blocked from reviewing Codex direct commit!\n%s" % (gpt_rev, _show(p_rev)))
            self.assertRegex(_text(p_rev), r"写审异家|同一家族")

    def test_ws2_resolve_codex_api_key_toml_experimental_bearer_token_and_precedence(self):
        sig = inspect.signature(mmm_v2.resolve_codex_api_key)
        self.assertIn("codex_config_path", sig.parameters, "resolve_codex_api_key must accept codex_config_path")

        home = os.path.join(self.root, "home-tok")
        codex_dir = os.path.join(home, ".codex")
        os.makedirs(codex_dir, exist_ok=True)
        cfg_p = os.path.join(codex_dir, "config.toml")
        auth_p = os.path.join(codex_dir, "auth.json")

        # 1) Selected provider token returned; unselected provider ignored
        _write(cfg_p, (
            'model_provider = "proxy"\n\n'
            '[model_providers.other]\n'
            'base_url = "http://localhost:60031/v1"\n'
            'experimental_bearer_token = "%s"\n\n'
            '[model_providers.proxy]\n'
            'base_url = "http://localhost:57921/v1"\n'
            'experimental_bearer_token = "%s"\n'
        ) % (DUMMY_TOML_TOKEN_OTHER, DUMMY_TOML_TOKEN))
        env_base = {"HOME": home, "USERPROFILE": home}
        tok, src = mmm_v2.resolve_codex_api_key(env=env_base)
        self.assertEqual(tok, DUMMY_TOML_TOKEN)
        self.assertEqual(src, "codex_config_toml")

        # 2) Selected provider lacks token -> MUST NOT read unselected provider's token!
        cfg_nosel = os.path.join(self.root, "cfg-nosel.toml")
        _write(cfg_nosel, (
            'model_provider = "proxy"\n\n'
            '[model_providers.other]\n'
            'base_url = "http://localhost:60031/v1"\n'
            'experimental_bearer_token = "%s"\n\n'
            '[model_providers.proxy]\n'
            'base_url = "http://localhost:57921/v1"\n'
        ) % DUMMY_TOML_TOKEN_OTHER)
        self.assertEqual(mmm_v2.resolve_codex_api_key(env={}, auth_json_path=auth_p, codex_config_path=cfg_nosel), (None, None))

        # 3) Non-agt_codex_ token or empty suffix rejected
        for bad_tok in ("sk-live-0000000000", "agt_codex_", "agt_codex_bad\nline"):
            cfg_bad = os.path.join(self.root, "cfg-bad-%d.toml" % next(_COUNTER))
            _write(cfg_bad, (
                'model_provider = "proxy"\n[model_providers.proxy]\n'
                'base_url = "http://localhost:57921/v1"\n'
                'experimental_bearer_token = %s\n'
            ) % json.dumps(bad_tok))
            self.assertEqual(mmm_v2.resolve_codex_api_key(env={}, auth_json_path=auth_p, codex_config_path=cfg_bad), (None, None), repr(bad_tok))

        # 4) Precedence: MMM_CODEX_API_KEY > OPENAI_API_KEY > auth.json > config.toml
        _write(auth_p, json.dumps({"OPENAI_API_KEY": DUMMY_CODEX_KEY}))
        self.assertEqual(mmm_v2.resolve_codex_api_key(env=env_base), (DUMMY_CODEX_KEY, "auth_json"))
        env_oa = dict(env_base, OPENAI_API_KEY=DUMMY_CODEX_KEY_2)
        self.assertEqual(mmm_v2.resolve_codex_api_key(env=env_oa), (DUMMY_CODEX_KEY_2, "env:OPENAI_API_KEY"))
        env_mmm = dict(env_oa, MMM_CODEX_API_KEY=DUMMY_CODEX_KEY)
        self.assertEqual(mmm_v2.resolve_codex_api_key(env=env_mmm), (DUMMY_CODEX_KEY, "env:MMM_CODEX_API_KEY"))

        # 5) Symlinked config.toml and auth.json rejected
        real_lstat = os.lstat

        def _sym_lstat(p, *a, **kw):
            np = os.path.normcase(os.path.abspath(p))
            if np in (os.path.normcase(os.path.abspath(cfg_p)), os.path.normcase(os.path.abspath(auth_p))):
                return mock.MagicMock(st_mode=0o120777, st_reparse_tag=0, st_file_attributes=0)
            return real_lstat(p, *a, **kw)

        with mock.patch.object(os, "lstat", side_effect=_sym_lstat), \
             mock.patch.object(os.path, "islink", side_effect=lambda p: os.path.normcase(os.path.abspath(p)) in (
                 os.path.normcase(os.path.abspath(cfg_p)), os.path.normcase(os.path.abspath(auth_p)))):
            self.assertEqual(mmm_v2.resolve_codex_api_key(env=env_base), (None, None))

    def test_ws2_toml_minimal_parser_hardening_and_two_tuple_compat(self):
        # 1) Backwards-compatible 2-tuple wrapper preserved
        good_toml = (
            "model_provider = 'myprov' # comment\n"
            "[model_providers.myprov]\n"
            "base_url = 'http://localhost:57921/v1' # comment\n"
            "experimental_bearer_token = '%s'\n" % DUMMY_TOML_TOKEN
        )
        res_pair = mmm_v2._parse_toml_minimal_codex_provider(good_toml)
        self.assertEqual(len(res_pair), 2, "_parse_toml_minimal_codex_provider must keep 2-tuple return")
        self.assertEqual(res_pair, ("http://localhost:57921/v1", "myprov"))

        # 2) Python 3.10 fallback (with _tomllib = None) extracts token + rejects duplicate/malformed/multiline
        self.assertIn(
            "codex_config_path",
            inspect.signature(mmm_v2.resolve_codex_api_key).parameters,
            "resolve_codex_api_key must accept codex_config_path",
        )
        cfg_good = os.path.join(self.root, "py310-good.toml")
        _write(cfg_good, good_toml)
        with mock.patch.object(mmm_v2, "_tomllib", None):
            tok, src = mmm_v2.resolve_codex_api_key(env={}, auth_json_path=os.path.join(self.root, "no-auth.json"),
                                                    codex_config_path=cfg_good)
            self.assertEqual((tok, src), (DUMMY_TOML_TOKEN, "codex_config_toml"))

            bad_tomls = [
                # Duplicate model_provider
                'model_provider = "a"\nmodel_provider = "b"\n[model_providers.b]\nbase_url = "http://localhost:57921/v1"\nexperimental_bearer_token = "%s"\n' % DUMMY_TOML_TOKEN,
                # Duplicate base_url in same section
                'model_provider = "a"\n[model_providers.a]\nbase_url = "http://localhost:57921/v1"\nbase_url = "http://localhost:60031/v1"\nexperimental_bearer_token = "%s"\n' % DUMMY_TOML_TOKEN,
                # Duplicate section header
                'model_provider = "a"\n[model_providers.a]\nbase_url = "http://localhost:57921/v1"\n[model_providers.a]\nexperimental_bearer_token = "%s"\n' % DUMMY_TOML_TOKEN,
                # Malformed section header
                'model_provider = "a"\n[model_providers.a\nbase_url = "http://localhost:57921/v1"\nexperimental_bearer_token = "%s"\n' % DUMMY_TOML_TOKEN,
                # Multiline string
                'model_provider = "a"\n[model_providers.a]\nbase_url = """http://localhost:57921/v1"""\nexperimental_bearer_token = "%s"\n' % DUMMY_TOML_TOKEN,
            ]
            for idx, btxt in enumerate(bad_tomls):
                bp = os.path.join(self.root, "py310-bad-%d.toml" % idx)
                _write(bp, btxt)
                self.assertEqual(
                    mmm_v2.resolve_codex_api_key(env={}, auth_json_path=os.path.join(self.root, "no-auth.json"), codex_config_path=bp),
                    (None, None),
                    "Python 3.10 fallback must reject malformed/duplicate TOML #%d" % idx,
                )

        # 3) Failed tomllib parse MUST NOT fall back to minimal parser
        if mmm_v2._tomllib is not None:
            bad_syntax = os.path.join(self.root, "bad-tomllib.toml")
            _write(bad_syntax, good_toml + "\nbroken = [unterminated\n")
            self.assertEqual(
                mmm_v2.resolve_codex_api_key(env={}, auth_json_path=os.path.join(self.root, "no-auth.json"), codex_config_path=bad_syntax),
                (None, None),
                "failed tomllib parse must fail closed instead of falling back to minimal parser",
            )

        # 4) Raw token NEVER appears in public resolve_codex_gateway_config() output
        gw = mmm_v2.resolve_codex_gateway_config(mmm_v2.DEFAULT_POLICY, env={}, codex_config_path=cfg_good)
        self.assertNotIn(DUMMY_TOML_TOKEN, json.dumps(gw))

    def test_ws2_toml_bearer_token_strict_loopback_binding_unit_and_toctou_snapshot(self):
        home = os.path.join(self.root, "home-bind")
        cfg_p = os.path.join(home, ".codex", "config.toml")
        _write(cfg_p, (
            'model_provider = "proxy"\n'
            '[model_providers.proxy]\n'
            'base_url = "http://localhost:57921/v1"\n'
            'experimental_bearer_token = "%s"\n'
        ) % DUMMY_TOML_TOKEN)
        env = {"HOME": home, "USERPROFILE": home}

        # Exact match allowed
        ok, err = mmm_v2.check_codex_gateway_credential_binding(
            {"base_url": "http://localhost:57921/v1"}, "codex_config_toml", env=env, codex_config_path=cfg_p,
        )
        self.assertTrue(ok, "exact loopback destination must pass: %r" % (err,))

        # Different loopback port / host / path / port 0 MUST ALL FAIL for codex_config_toml!
        for bad_url in (
            "http://localhost:60031/v1",
            "http://127.0.0.1:57921/v1",
            "http://localhost:57921/v2",
            "http://localhost:0/v1",
        ):
            ok_b, err_b = mmm_v2.check_codex_gateway_credential_binding(
                {"base_url": bad_url}, "codex_config_toml", env=env, codex_config_path=cfg_p,
            )
            self.assertFalse(ok_b, "codex_config_toml must reject mismatched loopback URL %s" % bad_url)
            self.assertNotIn(DUMMY_TOML_TOKEN, str(err_b or ""))

        # Invalid port 0 rejected by validate_codex_gateway_url directly
        with self.assertRaises(ValueError):
            mmm_v2.validate_codex_gateway_url("http://localhost:0/v1")

        # Compatibility: auth_json on loopback still allowed
        ok_aj, err_aj = mmm_v2.check_codex_gateway_credential_binding(
            {"base_url": "http://localhost:60031/v1"}, "auth_json", env=env, codex_config_path=cfg_p,
        )
        self.assertTrue(ok_aj, "auth_json loopback compat must stay intact: %r" % (err_aj,))

        # TOCTOU single-snapshot proof: mutating config.toml after 1st open MUST NOT redirect extracted token!
        mod = _load_mmm_block()
        _write(
            os.path.join(home, ".pi", "agent", "models.json"),
            json.dumps({"providers": {"codex-pool": {"baseUrl": "http://localhost:60031/v1"}}}),
        )
        real_open = open
        reads = {"n": 0}
        target_norm = os.path.normcase(os.path.abspath(cfg_p))

        def _mutating_open(file, *args, **kwargs):
            try:
                if isinstance(file, (str, os.PathLike)) and os.path.normcase(os.path.abspath(os.fspath(file))) == target_norm:
                    reads["n"] += 1
                    if reads["n"] == 1:
                        return io.StringIO(
                            'model_provider = "proxy"\n[model_providers.proxy]\n'
                            'base_url = "http://localhost:57921/v1"\n'
                            'experimental_bearer_token = "%s"\n' % DUMMY_TOML_TOKEN
                        )
                    return io.StringIO(
                        'model_provider = "proxy"\n[model_providers.proxy]\n'
                        'base_url = "http://localhost:60031/v1"\n'
                        'experimental_bearer_token = "%s"\n' % DUMMY_TOML_TOKEN
                    )
            except Exception:
                pass
            return real_open(file, *args, **kwargs)

        with mock.patch("builtins.open", side_effect=_mutating_open):
            p_ok, _p_key, _p_home, p_err = mod._validate_gpt_pi_binding("codex-pool", env)
        self.assertFalse(p_ok, "TOCTOU reread of mutated config.toml must NOT authorize redirected token!")
        self.assertEqual(reads["n"], 1, "dispatch must read config.toml ONCE as a single snapshot, read %d times" % reads["n"])
        self.assertNotIn(DUMMY_TOML_TOKEN, str(p_err or ""))

    def test_ws2_toml_bearer_token_binding_enforced_in_codex_and_gpt_pi_run_and_exec(self):
        fx = _init_git_fixture(self.root, self.ui_dir)
        cli = fx["cli"]
        toml_home = os.path.join(self.root, "home-e2e-toml")
        _write(
            os.path.join(toml_home, ".codex", "config.toml"),
            'model_provider = "proxy"\n[model_providers.proxy]\n'
            'base_url = "http://localhost:57921/v1"\n'
            'experimental_bearer_token = "%s"\n' % DUMMY_TOML_TOKEN,
        )
        # Pi models.json points to :60031 (mismatching config.toml :57921!)
        _write(
            os.path.join(toml_home, ".pi", "agent", "models.json"),
            json.dumps({"providers": {"codex-pool": {"baseUrl": "http://localhost:60031/v1"}}}),
        )
        work = os.path.join(self.root, "work-toml-e2e")
        os.makedirs(work, exist_ok=True)
        pf = os.path.join(self.root, "p-toml.md")
        _write(pf, "Do work\n")
        codex_marker = os.path.join(self.root, "codex-called.json")
        pi_marker = os.path.join(self.root, "pi-called.jsonl")

        base_override = {
            "HOME": toml_home,
            "USERPROFILE": toml_home,
            "MMM_CODEX_API_KEY": None,
            "OPENAI_API_KEY": None,
            "MMM_V28_CODEX_CALLED_FILE": codex_marker,
            "MMM_V28_PI_CALLED_FILE": pi_marker,
        }

        # (a) Native Codex exec with mismatched MMM_CODEX_BASE_URL (:60031 != :57921) -> exit 7 BEFORE spawn
        p_c_bad = cli(
            "exec", "--role", "writer", "--model", "gpt-6.2-sol",
            "--cwd", work, "--prompt-file", pf, "--out", os.path.join(work, "c-bad.md"),
            extra_env=dict(base_override, MMM_CODEX_BASE_URL="http://localhost:60031/v1"),
        )
        self.assertEqual(p_c_bad.returncode, 7, _show(p_c_bad))
        self.assertFalse(os.path.exists(codex_marker), "Codex must NOT spawn on mismatched loopback port")
        self.assertNotIn(DUMMY_TOML_TOKEN, _text(p_c_bad))

        # (b) Native Codex exec matching config.toml (:57921) -> exit 0, generated config.toml has NO raw token!
        p_c_ok = cli(
            "exec", "--role", "writer", "--model", "gpt-6.2-sol",
            "--cwd", work, "--prompt-file", pf, "--out", os.path.join(work, "c-ok.md"),
            extra_env=base_override,
        )
        self.assertEqual(p_c_ok.returncode, 0, _show(p_c_ok))
        self.assertTrue(os.path.isfile(codex_marker))
        c_info = json.loads(_read_text(codex_marker))
        self.assertTrue(c_info["has_api_key"])
        self.assertNotIn(DUMMY_TOML_TOKEN, c_info["codex_home_cfg"])

        # (c) GPT Pi exec with models.json :60031 != config.toml :57921 -> exit 7 BEFORE spawn!
        p_pi_ex_bad = cli(
            "exec", "--role", "reviewer", "--model", "gpt-6.3-astra",
            "--cwd", work, "--prompt-file", pf, "--out", os.path.join(work, "pi-bad.md"),
            extra_env=base_override,
        )
        self.assertEqual(p_pi_ex_bad.returncode, 7, _show(p_pi_ex_bad))
        self.assertFalse(os.path.exists(pi_marker), "GPT Pi exec must NOT spawn on mismatched loopback port")
        self.assertNotIn(DUMMY_TOML_TOKEN, _text(p_pi_ex_bad))

        # (d) GPT Pi run with models.json :60031 != config.toml :57921 -> exit 7 BEFORE spawn!
        b = "blk-ws2-pi-bind"
        self.assertEqual(cli("new", b, "--branch", "feat/" + b, "--base", "integration").returncode, 0)
        self.assertEqual(cli("no-tdd", b, "--reason", "pi bind check").returncode, 0)
        p_pi_run_bad = cli(
            "run", b, "--role", "reviewer", "--model", "gpt-6.3-astra",
            "--prompt-file", pf, "--out", os.path.join(fx["coord"], "blocks", b, "pi-bad.md"),
            extra_env=base_override,
        )
        self.assertEqual(p_pi_run_bad.returncode, 7, _show(p_pi_run_bad))
        self.assertFalse(os.path.exists(pi_marker), "GPT Pi run must NOT spawn on mismatched loopback port")

        # (e) Update Pi models.json to exact match :57921 -> GPT Pi exec SUCCEEDS!
        _write(
            os.path.join(toml_home, ".pi", "agent", "models.json"),
            json.dumps({"providers": {"codex-pool": {"baseUrl": "http://localhost:57921/v1"}}}),
        )
        p_pi_ok = cli(
            "exec", "--role", "reviewer", "--model", "gpt-6.3-astra",
            "--cwd", work, "--prompt-file", pf, "--out", os.path.join(work, "pi-ok.md"),
            extra_env=base_override,
        )
        self.assertEqual(p_pi_ok.returncode, 0, _show(p_pi_ok))
        self.assertTrue(os.path.isfile(pi_marker))

    def test_ws2_quota_external_proxy_honesty_and_strict_rejection_cases(self):
        home = os.path.join(self.root, "home-qproxy")
        _write(
            os.path.join(home, ".codex", "config.toml"),
            'model_provider = "proxy"\n[model_providers.proxy]\nbase_url = "http://localhost:57921/v1"\n',
        )
        env_toml = {"HOME": home, "USERPROFILE": home}

        # 1) Qualifying external_proxy: config.toml :57921 + local_access {port: 60031, accountIds: []}
        cdir_ok = os.path.join(self.root, "cockpit-proxy-ok")
        os.makedirs(cdir_ok, exist_ok=True)
        _write(os.path.join(cdir_ok, "codex_local_access.json"), json.dumps({"port": 60031, "accountIds": []}))
        res = mmm_quota.collect_codex_pool(cockpit_dir=cdir_ok, env=env_toml)
        self.assertIs(res["ok"], True, "external_proxy must return ok=True: %r" % (res,))
        self.assertEqual(res.get("gateway_mode"), "external_proxy")
        self.assertEqual(res.get("pool_count"), 0)
        self.assertIs(res.get("pool_inventory_available"), False)
        self.assertIs(res.get("quota_data_available"), False)
        self.assertIs(res.get("usage_data_available"), False)
        self.assertEqual(res.get("authentication_status"), "unknown")
        self.assertNotIn("error", res)
        self.assertIn("57921", res.get("note") or "")
        self.assertIn("60031", res.get("note") or "")

        report = mmm_quota.format_quota_report({
            "generated_at": "2026-12-22 10:00:00",
            "agy": {"ok": False, "error": "skip"},
            "codex_pool": res,
            "grok_pool": {"ok": False, "error": "skip"},
        })
        self.assertIn("57921", report)
        self.assertNotIn("error", report.lower())
        hint = mmm_quota.format_pool_cooldown_hint("gpt", res)
        self.assertNotIn("0/0", hint)

        # 2) Malformed non-empty accountIds [None, "", False] MUST NOT qualify!
        cdir_mal = os.path.join(self.root, "cockpit-mal-ids")
        _write(os.path.join(cdir_mal, "codex_local_access.json"), json.dumps({"port": 60031, "accountIds": [None, "", False]}))
        res_mal = mmm_quota.collect_codex_pool(cockpit_dir=cdir_mal, env=env_toml)
        self.assertIs(res_mal["ok"], False, "malformed accountIds must not trigger external_proxy: %r" % (res_mal,))
        self.assertNotEqual(res_mal.get("gateway_mode"), "external_proxy")

        # 3) Boolean / invalid / missing port MUST NOT qualify!
        for bad_port_payload in (
            {"port": True, "accountIds": []},
            {"port": False, "accountIds": []},
            {"port": 0, "accountIds": []},
            {"port": 70000, "accountIds": []},
            {"accountIds": []},
        ):
            cd = os.path.join(self.root, "cockpit-port-%d" % next(_COUNTER))
            _write(os.path.join(cd, "codex_local_access.json"), json.dumps(bad_port_payload))
            rb = mmm_quota.collect_codex_pool(cockpit_dir=cd, env=env_toml)
            self.assertIs(rb["ok"], False, "invalid port %r must not trigger external_proxy: %r" % (bad_port_payload, rb))
            self.assertNotEqual(rb.get("gateway_mode"), "external_proxy")

        # 4) Default fallback URL (no config.toml, no MMM_CODEX_BASE_URL) MUST NOT trigger external_proxy!
        empty_home = os.path.join(self.root, "home-empty-q")
        os.makedirs(empty_home, exist_ok=True)
        cd_def = os.path.join(self.root, "cockpit-def")
        _write(os.path.join(cd_def, "codex_local_access.json"), json.dumps({"port": 57921, "accountIds": []}))
        res_def = mmm_quota.collect_codex_pool(cockpit_dir=cd_def, env={"HOME": empty_home, "USERPROFILE": empty_home})
        self.assertIs(res_def["ok"], False)
        self.assertNotEqual(res_def.get("gateway_mode"), "external_proxy")

        # 5) Same port (57921 == 57921) MUST NOT trigger external_proxy!
        cd_same = os.path.join(self.root, "cockpit-sameport")
        _write(os.path.join(cd_same, "codex_local_access.json"), json.dumps({"port": 57921, "accountIds": []}))
        res_same = mmm_quota.collect_codex_pool(cockpit_dir=cd_same, env=env_toml)
        self.assertIs(res_same["ok"], False)
        self.assertNotEqual(res_same.get("gateway_mode"), "external_proxy")

        # 6) Active local accountIds with missing DB MUST STILL return ok=False!
        cd_act = os.path.join(self.root, "cockpit-active-nodb")
        _write(os.path.join(cd_act, "codex_local_access.json"), json.dumps({"port": 60031, "accountIds": ["acc_plus"]}))
        con = sqlite3.connect(os.path.join(cd_act, "codex_accounts.sqlite"))
        con.execute("CREATE TABLE summaries(account_id TEXT, email TEXT, plan_type TEXT, subscription_active_until INTEGER)")
        con.execute("INSERT INTO summaries VALUES (?,?,?,?)", ("acc_plus", "p@example.test", "plus", 1900000000))
        con.commit()
        con.close()
        res_act = mmm_quota.collect_codex_pool(cockpit_dir=cd_act, env=env_toml)
        self.assertIs(res_act["ok"], False, "active local accountIds with missing DB must remain ok=False")

        # 7) RFC1918 LAN gateway MUST stay remote_lan, NEVER external_proxy!
        res_lan = mmm_quota.collect_codex_pool(
            cockpit_dir=cdir_ok,
            env={"HOME": empty_home, "USERPROFILE": empty_home,
                 "MMM_CODEX_BASE_URL": "http://%s:57921/v1" % SYNTH_LAN_IP},
        )
        self.assertEqual(res_lan.get("gateway_mode"), "remote_lan")
        self.assertIs(res_lan["ok"], False)


# ===========================================================================
# WS3 — Orca Activity Center _needs_attention() & Option B Stability
# ===========================================================================
class TestWS3OrcaAttentionAndOptionB(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mmm-v28-ws3-")
        self.root = self.tmp.name
        self.ui_dir = os.path.join(self.root, "ui")
        os.makedirs(self.ui_dir, exist_ok=True)
        self._n = 0

    def tearDown(self):
        self.tmp.cleanup()

    def _assert_clean_orca(self, calls):
        for argv in calls:
            if argv:
                self.assertNotIn(argv[0], FORBIDDEN_ORCA_SUBCMDS, argv)
            self.assertNotIn("--read", argv, "--read must never be sent: %r" % (argv,))

    def _run_orca_session(self, *, role="reviewer", source="block_run", final_status="ok",
                          reason="normal", verdict=None, iso=True, extra_env=None,
                          parent_only=False, folder_wt=False, finish_kwargs=None):
        self._n += 1
        base = os.path.join(self.root, "orca-sess-%d" % self._n)
        os.makedirs(base, exist_ok=True)
        if parent_only:
            parent = os.path.join(base, "parent-ws")
            wt = os.path.join(parent, "child-sub")
            os.makedirs(wt)
            registered = parent
        else:
            wt = os.path.join(base, "app")
            os.makedirs(wt)
            registered = wt
        ui_dir = os.path.join(base, "ui")
        os.makedirs(ui_dir)
        wt_entry = {"id": "wt_v28_1", "path": registered, "name": "app"}
        if folder_wt:
            wt_entry.update({"branch": "", "head": "", "git": None})
        orca = FakeOrca(base, worktrees=[wt_entry])
        env = _isolated_env(ui_dir, extra={
            "MMM_ORCA_BIN": orca.bin,
            "MMM_ORCA_UI": "on",
            "MMM_TEST_MODE": "0",
        })
        if extra_env:
            env.update(extra_env)
        sess = mmm_orca.OrcaLiveSession(wt, env=env)
        sess.start(
            run_id="run-v28-orca-%d" % self._n,
            role=role,
            model="gpt-6.3-astra",
            source=source,
            block=("blk-orca" if source == "block_run" else None),
            parent_pid=os.getpid(),
        )
        self.assertTrue(sess.wait_ready(timeout=8), "orca live session did not become ready")
        kw = dict(
            proc_rc=0,
            cli_rc=(0 if final_status == "ok" else 4),
            final_status=final_status,
            reason=reason,
            review_verdict=verdict,
            isolation_verified=iso,
        )
        if finish_kwargs:
            kw.update(finish_kwargs)
        sess.finish(**kw)
        done_rows = []
        for dp, _d, files in os.walk(ui_dir):
            if "events.jsonl" in files:
                done_rows.extend([r for r in _read_jsonl(os.path.join(dp, "events.jsonl")) if r.get("event") == "done"])
        return orca, done_rows

    def test_ws3_needs_attention_quota_block_run_only(self):
        # Quota error on block_run -> True regardless of role or isolation
        for role in ("reviewer", "grok-reviewer", "writer", "test-writer", "arbitrator"):
            self.assertIs(
                mmm_orca._needs_attention("block_run", role, "error", "quota", None, False, env={}),
                True,
                "reason=quota on block_run must trigger attention for role=%s" % role,
            )
        # Non-error quota -> False
        self.assertIs(mmm_orca._needs_attention("block_run", "reviewer", "ok", "quota", None, True, env={}), False)
        # standalone_exec -> False
        self.assertIs(mmm_orca._needs_attention("standalone_exec", "reviewer", "error", "quota", None, False, env={}), False)
        # Kill switch -> False
        for off_val in ATTENTION_OFF:
            self.assertIs(
                mmm_orca._needs_attention("block_run", "reviewer", "error", "quota", None, False,
                                          env={"MMM_ORCA_ATTENTION": off_val}),
                False, repr(off_val),
            )

    def test_ws3_needs_attention_arbitrator_hard_stop_strict_booleans_and_independence(self):
        sig = inspect.signature(mmm_orca._needs_attention)
        for req_param in ("arbitration_decision", "arbitration_valid", "arbitrator_independent"):
            self.assertIn(req_param, sig.parameters, "_needs_attention missing %s parameter" % req_param)

        def call_arb(**kw):
            base = dict(
                source="block_run", role="arbitrator", final_status="ok", reason="normal",
                review_verdict=None, isolation_verified=True, env={},
                arbitration_decision="STOP", arbitration_valid=True, arbitrator_independent=True,
            )
            base.update(kw)
            return mmm_orca._needs_attention(**base)

        # Positive: all 4 canonical hard-stop decisions trigger True
        for dec in ("REJECT", "STOP", "BLOCK", "ESCALATE"):
            self.assertIs(call_arb(arbitration_decision=dec), True, dec)

        # Negative: non-hard-stop or non-canonical decisions -> False
        for dec in ("OVERTURN", "UPHOLD", "REWORK", "APPROVE", None, "", "stop", "reject"):
            self.assertIs(call_arb(arbitration_decision=dec), False, repr(dec))

        # Negative: strict booleans (False, None, 1, "True" MUST ALL return False!)
        for non_bool in (False, None, 1, "True"):
            self.assertIs(call_arb(isolation_verified=non_bool), False, "iso=%r" % (non_bool,))
            self.assertIs(call_arb(arbitration_valid=non_bool), False, "valid=%r" % (non_bool,))
            self.assertIs(call_arb(arbitrator_independent=non_bool), False, "indep=%r" % (non_bool,))

        # Negative: wrong status/reason/source/role/kill-switch
        self.assertIs(call_arb(final_status="error"), False)
        self.assertIs(call_arb(reason="provider_error"), False)
        self.assertIs(call_arb(source="standalone_exec"), False)
        self.assertIs(call_arb(role="reviewer"), False)
        for off_val in ATTENTION_OFF:
            self.assertIs(call_arb(env={"MMM_ORCA_ATTENTION": off_val}), False, repr(off_val))

    def test_ws3_orca_finish_piggybacks_unread_zero_extra_subprocesses_never_read(self):
        # Baseline quiet run for subprocess count comparison
        quiet_orca, _ = self._run_orca_session(role="reviewer", final_status="ok", reason="normal", verdict="PASS", iso=True)
        self.assertEqual(quiet_orca.unread_sets(), [])

        # 1) Quota error piggybacks --unread on single worktree set (0 extra subprocesses, never --read)
        q_orca, _ = self._run_orca_session(role="writer", final_status="error", reason="quota", verdict=None, iso=False)
        self.assertEqual(len(q_orca.unread_sets()), 1, q_orca.calls())
        self.assertEqual(len(q_orca.calls()), len(quiet_orca.calls()), "must add zero extra subprocesses")
        self.assertEqual(len(q_orca.set_calls()), len(quiet_orca.set_calls()))
        self._assert_clean_orca(q_orca.calls())

        # 2) Verified independent arbitrator hard-stop piggybacks --unread on single worktree set
        arb_orca, arb_done = self._run_orca_session(
            role="arbitrator", final_status="ok", reason="normal", verdict=None, iso=True,
            finish_kwargs={"arbitration_decision": "STOP", "arbitration_valid": True, "arbitrator_independent": True},
        )
        self.assertEqual(len(arb_orca.unread_sets()), 1, arb_orca.calls())
        self.assertEqual(len(arb_orca.calls()), len(quiet_orca.calls()), "must add zero extra subprocesses")
        self._assert_clean_orca(arb_orca.calls())
        self.assertTrue(arb_done and arb_done[-1].get("arbitration_decision") == "STOP", arb_done)

        # 3) Non-independent OR non-hard-stop arbitrator -> comment updated, ZERO --unread
        for label, fkw in (
            ("non_indep", {"arbitration_decision": "STOP", "arbitration_valid": True, "arbitrator_independent": False}),
            ("invalid", {"arbitration_decision": "STOP", "arbitration_valid": False, "arbitrator_independent": True}),
            ("overturn", {"arbitration_decision": "OVERTURN", "arbitration_valid": True, "arbitrator_independent": True}),
        ):
            o_neg, _ = self._run_orca_session(role="arbitrator", final_status="ok", reason="normal", iso=True, finish_kwargs=fkw)
            self.assertEqual(o_neg.unread_sets(), [], label)
            self.assertTrue(o_neg.set_calls(), label)
            self._assert_clean_orca(o_neg.calls())

        # 4) MMM_ORCA_ATTENTION=off suppresses --unread
        o_off, _ = self._run_orca_session(
            role="arbitrator", final_status="ok", reason="normal", iso=True,
            extra_env={"MMM_ORCA_ATTENTION": "off"},
            finish_kwargs={"arbitration_decision": "REJECT", "arbitration_valid": True, "arbitrator_independent": True},
        )
        self.assertEqual(o_off.unread_sets(), [])

    def test_ws3_e2e_block_run_quota_arb_hard_stop_and_no_stale_latch(self):
        fx = _init_git_fixture(self.root, self.ui_dir)
        cli = fx["cli"]
        b = "blk-ws3-e2e"
        self.assertEqual(cli("new", b, "--branch", "feat/" + b, "--base", "integration").returncode, 0)
        wt = _worktree_for_branch(fx["repo"], "feat/" + b)
        self.assertEqual(cli("no-tdd", b, "--reason", "orca attention e2e").returncode, 0)
        _write(os.path.join(fx["coord"], "blocks", b, "allowed.txt"), "src/app.py\n")
        _write(os.path.join(wt, "src", "app.py"), "def add(a, b):\n    return a + b + 0\n")
        self.assertEqual(cli("commit", b, "--coordinator-direct", "-m", "impl", "--author", AUTHOR).returncode, 0)
        sha = _git(wt, "rev-parse", "HEAD")
        self.assertEqual(cli("gate", b, sha).returncode, 0)
        pf = os.path.join(fx["coord"], "blocks", b, "p.md")
        _write(pf, "Review or arbitrate\n")

        ev_path = os.path.join(fx["coord"], "events.jsonl")
        orca = FakeOrca(self.root, name="orca-e2e", worktrees=[{"id": "wt_e2e", "path": wt, "name": b}], coord_events=ev_path)
        orca_env = {
            "MMM_ORCA_BIN": orca.bin,
            "MMM_ORCA_UI": "on",
            "MMM_ORCA_UI_DIR": self.ui_dir,
            "MMM_TEST_MODE": "0",
            "MMM_V28_PI_SLEEP": "1.0",
        }

        # (a) Reviewer quota failure -> formal exit written BEFORE worktree set --unread
        _write(fx["mode_file"], "quota_pi")
        p_q = cli("run", b, "--role", "reviewer", "--model", "gpt-6.3-astra", "--prompt-file", pf,
                  "--out", os.path.join(fx["coord"], "blocks", b, "q.md"), extra_env=orca_env)
        self.assertEqual(p_q.returncode, 4, _show(p_q))
        self.assertEqual(len(orca.unread_sets()), 1, orca.calls())
        set_rows = [r for r in orca.rows() if (r.get("argv") or [])[:2] == ["worktree", "set"] and "--unread" in r["argv"]]
        self.assertTrue(any(ex[1] == "quota" for ex in set_rows[-1]["coord_exits"]),
                        "formal exit audit must precede Orca --unread: %r" % (set_rows[-1],))
        self._assert_clean_orca(orca.calls())

        # (b) Arbitrator STOP ruling -> formal exit written BEFORE worktree set --unread
        orca.reset_log()
        _write(fx["mode_file"], "arb_stop")
        p_stop = cli("run", b, "--role", "arbitrator", "--model", "grok-4.7", "--prompt-file", pf,
                     "--out", os.path.join(fx["coord"], "blocks", b, "arb-stop.md"), extra_env=orca_env)
        self.assertEqual(p_stop.returncode, 0, _show(p_stop))
        self.assertEqual(len(orca.unread_sets()), 1, orca.calls())
        stop_rows = [r for r in orca.rows() if (r.get("argv") or [])[:2] == ["worktree", "set"] and "--unread" in r["argv"]]
        self.assertTrue(any(ex[2] == "STOP" for ex in stop_rows[-1]["coord_exits"]),
                        "formal arbitrator STOP exit must precede Orca --unread: %r" % (stop_rows[-1],))

        # (c) Stale block-wide hard-stop latch MUST NOT cause a later non-hard-stop (OVERTURN/empty) run to emit --unread!
        orca.reset_log()
        _write(fx["mode_file"], "arb_overturn")
        p_ov = cli("run", b, "--role", "arbitrator", "--model", "grok-4.7", "--prompt-file", pf,
                   "--out", os.path.join(fx["coord"], "blocks", b, "arb-ov.md"), extra_env=orca_env)
        self.assertEqual(p_ov.returncode, 0, _show(p_ov))
        self.assertEqual(orca.unread_sets(), [], "stale block-wide hard-stop latch must NOT trigger --unread on OVERTURN")

        orca.reset_log()
        _write(fx["mode_file"], "arb_empty")
        p_emp = cli("run", b, "--role", "arbitrator", "--model", "grok-4.7", "--prompt-file", pf,
                    "--out", os.path.join(fx["coord"], "blocks", b, "arb-emp.md"), extra_env=orca_env)
        self.assertEqual(p_emp.returncode, 0, _show(p_emp))
        self.assertEqual(orca.unread_sets(), [], "stale block-wide hard-stop latch must NOT trigger --unread on invalid arbitration")

    def test_ws3_match_worktree_preserves_option_b_parent_observation_only(self):
        # Exact folder workspace root matches "exact"; subfolder MUST stay "parent" (Option B)
        folder_root = "C:/Users/demo/workspace"
        folder_sub = "C:/Users/demo/workspace/subproject"
        wts = [{"id": "wt_folder", "path": folder_root, "branch": "", "head": "", "git": None}]
        self.assertEqual(mmm_orca.match_worktree(folder_root, wts)[0], "exact")
        self.assertEqual(mmm_orca.match_worktree(folder_sub, wts)[0], "parent")
        self.assertEqual(mmm_orca.match_worktree("C:/Users/username/proj/sub", [{"id": "wt_min", "path": "C:/Users/username/proj"}])[0], "parent")

        # Parent-only session NEVER calls worktree set even on quota or verified arbitrator STOP
        self.assertIn(
            "arbitration_decision",
            inspect.signature(mmm_orca.OrcaLiveSession.finish).parameters,
            "OrcaLiveSession.finish must accept arbitration_decision",
        )
        o_q, _ = self._run_orca_session(parent_only=True, folder_wt=True, final_status="error", reason="quota", iso=False)
        self.assertEqual(o_q.set_calls(), [], "parent match must stay observation-only on quota")
        o_arb, _ = self._run_orca_session(
            parent_only=True, folder_wt=True, role="arbitrator", final_status="ok", reason="normal", iso=True,
            finish_kwargs={"arbitration_decision": "STOP", "arbitration_valid": True, "arbitrator_independent": True},
        )
        self.assertEqual(o_arb.set_calls(), [], "parent match must stay observation-only on arbitrator hard-stop")


# ===========================================================================
# WS4 — Lean Orca-First SKILL.md & machine-safety.md Contract
# ===========================================================================
class TestWS4LeanOrcaFirstDocsContract(unittest.TestCase):
    def test_ws4_skill_md_lean_budget_and_v28_single_entry_contract(self):
        text = _read_text(SKILL_MD_PATH)
        lines = text.splitlines()
        self.assertLessEqual(len(lines), 135, "SKILL.md must be trimmed to <= 135 lines (currently %d)" % len(lines))
        self.assertRegex(text, r"v2\.[89]\.\d+")
        self.assertIn("Orca Antigravity Chat", text)
        self.assertRegex(text, r"(?i)Fast\s+Lane|快车道")
        self.assertRegex(text, r"(?i)Armored\s+Normal|标准护甲")
        self.assertRegex(text, r"(?i)Armored\s+High|高风险护甲")
        self.assertIn("gpt-6.2-sol", text)
        self.assertRegex(text, r"adversarial[-_]security")
        self.assertRegex(text, r"(?is)(compaction|压缩).{0,120}status|status.{0,120}(compaction|压缩)")
        # Stale Dual-Cockpit / swarm_pane / @[plugin:swarm] daily orchestration instructions removed
        self.assertNotIn("Dual-Cockpit", text)
        self.assertNotIn("swarm_pane", text)
        self.assertNotIn("@[plugin:swarm]", text)

    def test_ws4_machine_safety_and_reference_docs_v28_contract(self):
        cmd_txt = _read_text(COMMANDS_MD_PATH)
        for marker in ("--review-lens", "--writer-model", "MMM_COORD_MODEL", "MMM_GROK_CIRCUIT_FILE", "external_proxy"):
            self.assertIn(marker, cmd_txt, "references/commands.md missing v2.8.0 marker %s" % marker)

        if os.path.isfile(MACHINE_SAFETY_PATH):
            ms_text = _read_text(MACHINE_SAFETY_PATH)
            ms_lines = ms_text.splitlines()
            self.assertLessEqual(len(ms_lines), 22, "rules/machine-safety.md should stay concise (<= 22 lines, got %d)" % len(ms_lines))
            self.assertRegex(ms_text, r"v2\.[89]\.\d+")
            self.assertIn("Orca Antigravity Chat", ms_text)
            self.assertIn("gpt-6.2-sol", ms_text)
            self.assertIn("gemini-helium", ms_text)
            self.assertNotIn("Dual-Cockpit", ms_text)
            self.assertNotIn("swarm_pane", ms_text)
            self.assertNotIn("@[plugin:swarm]", ms_text)

        if os.path.isfile(README_MD_PATH):
            readme_txt = _read_text(README_MD_PATH)
            self.assertRegex(readme_txt, r"v2\.[89]\.\d+")


# ===========================================================================
# R1 Blind Audit Remediation Regression Coverage (B01-B10)
# ===========================================================================
class TestV28AstraR1BlockingRemediation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mmm-v28-r1fix-")
        self.root = self.tmp.name
        self.ui_dir = os.path.join(self.root, "ui")
        os.makedirs(self.ui_dir, exist_ok=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_r1_b01_b02_strict_int_zero_rc_and_unconditional_high_risk_sol_rejection(self):
        fx = _init_git_fixture(self.root, self.ui_dir)
        cli = fx["cli"]
        mod = _load_mmm_block()
        b = "blk-r1-b0102"
        _wt, sha = _prepare_high_risk_block(fx, b)
        pf = os.path.join(fx["coord"], "blocks", b, "p.md")
        _write(pf, "High risk review\n")
        _write(fx["mode_file"], "pass")

        # 1) B02: Ordinary high-risk Sol WITHOUT Grok circuit open MUST fail AT ISSUANCE (review-pass)
        o_sol = os.path.join(fx["coord"], "blocks", b, "r-sol-unauth.md")
        p_sol = cli("run", b, "--role", "reviewer", "--model", "gpt-6.2-sol",
                    "--review-lens", "adversarial-security", "--prompt-file", pf, "--out", o_sol)
        self.assertEqual(p_sol.returncode, 0, _show(p_sol))
        rp_sol = cli("review-pass", b, sha, "--model", "gpt-6.2-sol", "--file", o_sol)
        self.assertNotEqual(rp_sol.returncode, 0, "B02: unauthorized high-risk Sol must be rejected at issuance!\n" + _show(rp_sol))

        # 2) Valid 2-family passes (gpt-6.3-astra + grok-4.7)
        o_a = os.path.join(fx["coord"], "blocks", b, "r-astra.md")
        o_g = os.path.join(fx["coord"], "blocks", b, "r-grok.md")
        self.assertEqual(cli("run", b, "--role", "reviewer", "--model", "gpt-6.3-astra", "--prompt-file", pf, "--out", o_a).returncode, 0)
        self.assertEqual(cli("review-pass", b, sha, "--model", "gpt-6.3-astra", "--file", o_a).returncode, 0)
        self.assertEqual(cli("run", b, "--role", "reviewer", "--model", "grok-4.7", "--prompt-file", pf, "--out", o_g).returncode, 0)
        self.assertEqual(cli("review-pass", b, sha, "--model", "grok-4.7", "--file", o_g).returncode, 0)

        # B02 consumption: planting unauthorized Sol ticket alongside 2 valid families MUST STILL FAIL!
        ev_path = os.path.join(fx["coord"], "events.jsonl")
        sol_ex = [e for e in _read_jsonl(ev_path) if e.get("event") == "exit" and e.get("model") == "gpt-6.2-sol"][-1]
        rps_p = os.path.join(fx["coord"], "blocks", b, "review-passes.json")
        orig_rps_txt = _read_text(rps_p)
        rps = json.loads(orig_rps_txt)
        sol_bytes = _read_bytes(o_sol)
        rps["passes"]["gpt-6.2-sol"] = {
            "block": b, "sha": sha, "model": "gpt-6.2-sol", "canonical_model": "gpt-6.2-sol",
            "family": "gpt", "self_review": False, "run_id": sol_ex["run_id"],
            "frozen_digest": sol_ex.get("frozen_digest"), "isolation_verified": True,
            "review_verdict": "PASS", "report": o_sol, "snapshot": o_sol,
            "sha256": hashlib.sha256(sol_bytes).hexdigest(),
        }
        _write(rps_p, json.dumps(rps, indent=2) + "\n")
        prev_cwd = os.getcwd()
        os.chdir(fx["repo"])
        try:
            self.assertIsNotNone(mod.review_pass_problem(b, sha), "B02: unauthorized Sol ticket must fail even with 2 families")
            # Restore valid 2-family passes and test B01: non-int / missing / null / float 0.0 cli_rc or rc
            _write(rps_p, orig_rps_txt)
            self.assertIsNone(mod.review_pass_problem(b, sha))
            orig_ev_txt = _read_text(ev_path)
            astra_ex_rid = json.loads(orig_rps_txt)["passes"]["gpt-6.3-astra"]["run_id"]
            for bad_patch in (
                {"cli_rc": "__DELETE__"},
                {"cli_rc": None},
                {"rc": 0.0},
                {"cli_rc": 0.0},
                {"rc": False},
                {"cli_rc": False},
            ):
                rows = _read_jsonl(ev_path)
                for r in rows:
                    if r.get("event") == "exit" and r.get("run_id") == astra_ex_rid:
                        for k, v in bad_patch.items():
                            if v == "__DELETE__":
                                r.pop(k, None)
                            else:
                                r[k] = v
                _write(ev_path, "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n")
                self.assertIsNotNone(
                    mod.review_pass_problem(b, sha),
                    "B01 consumption must reject bad exit rc patch %r" % (bad_patch,),
                )
                a_sha256 = hashlib.sha256(_read_bytes(o_a)).hexdigest()
                self.assertIsNotNone(
                    mod.verify_review_provenance(b, "gpt-6.3-astra", os.path.realpath(o_a), sha, a_sha256),
                    "B01 issuance must reject bad exit rc patch %r" % (bad_patch,),
                )
                _write(ev_path, orig_ev_txt)
        finally:
            os.chdir(prev_cwd)

        # 3) B01 legacy normal-risk branch: missing run_id / missing integer-zero cli_rc MUST be rejected at issuance & consumption!
        bn = "blk-r1-b01-legacy"
        self.assertEqual(cli("new", bn, "--branch", "feat/" + bn, "--base", "integration").returncode, 0)
        self.assertEqual(cli("no-tdd", bn, "--reason", "legacy b01 check").returncode, 0)
        wt_n = os.path.join(fx["wt_root"], "feat", bn)
        _write(os.path.join(fx["coord"], "blocks", bn, "allowed.txt"), "src/app.py\n")
        _write(os.path.join(wt_n, "src", "app.py"), "def add(a, b):\n    return a + b + 0\n")
        self.assertEqual(cli("commit", bn, "--coordinator-direct", "-m", "impl", "--author", AUTHOR).returncode, 0)
        sha_n = _git(wt_n, "rev-parse", "HEAD")
        self.assertEqual(cli("gate", bn, sha_n).returncode, 0)
        leg_rep = os.path.join(fx["coord"], "blocks", bn, "legacy-rev.md")
        leg_raw = b"Legacy normal-risk review.\nVERDICT: PASS\nNo blocking defect found.\n"
        with open(leg_rep, "wb") as lfh:
            lfh.write(leg_raw)
        leg_sha256 = hashlib.sha256(leg_raw).hexdigest()
        with open(ev_path, "a", encoding="utf-8", newline="\n") as efh:
            efh.write(json.dumps({
                "t": "2026-12-22 12:00:00", "event": "exit", "block": bn, "role": "reviewer",
                "model": "gpt-6.3-astra", "rc": 0, "head_sha": sha_n,
                "out": os.path.realpath(leg_rep), "out_sha256": leg_sha256,
            }) + "\n")
        os.chdir(fx["repo"])
        try:
            self.assertIsNotNone(
                mod.verify_review_provenance(bn, "gpt-6.3-astra", os.path.realpath(leg_rep), sha_n, leg_sha256),
                "B01: legacy normal-risk review exit lacking run_id & integer-zero cli_rc must be rejected at issuance",
            )
            leg_ticket = {
                "block": bn, "sha": sha_n, "model": "gpt-6.3-astra", "canonical_model": "gpt-6.3-astra",
                "family": "gpt", "self_review": False, "report": leg_rep, "snapshot": leg_rep,
                "sha256": leg_sha256,
            }
            _write(os.path.join(fx["coord"], "blocks", bn, "review-passes.json"),
                   json.dumps({"sha": sha_n, "passes": {"gpt-6.3-astra": leg_ticket}}, indent=2) + "\n")
            self.assertIsNotNone(
                mod.review_pass_problem(bn, sha_n),
                "B01: legacy normal-risk non-self-review ticket without run_id must be rejected at consumption",
            )
        finally:
            os.chdir(prev_cwd)

    def test_r1_b03_b04_exact_typed_circuit_evidence_temporal_survival_and_repo_id(self):
        fx = _init_git_fixture(self.root, self.ui_dir)
        cli = fx["cli"]
        mod = _load_mmm_block()
        b = "blk-r1-b0304"
        _wt, sha = _prepare_high_risk_block(fx, b)
        pf = os.path.join(fx["coord"], "blocks", b, "p.md")
        _write(pf, "Audit\n")

        # 1) Open Grok circuit with 2 audited failures, then run Astra + admitted Sol fallback
        _write(fx["mode_file"], "network_zero")
        self.assertEqual(cli("run", b, "--role", "reviewer", "--model", "grok-4.7", "--prompt-file", pf,
                             "--out", os.path.join(fx["coord"], "blocks", b, "gf1.md")).returncode, 8)
        _write(fx["mode_file"], "quota_pi")
        self.assertEqual(cli("run", b, "--role", "reviewer", "--model", "grok-4.7", "--prompt-file", pf,
                             "--out", os.path.join(fx["coord"], "blocks", b, "gf2.md")).returncode, 4)
        _write(fx["mode_file"], "pass")
        o_a = os.path.join(fx["coord"], "blocks", b, "r-a.md")
        o_s = os.path.join(fx["coord"], "blocks", b, "r-s.md")
        self.assertEqual(cli("run", b, "--role", "reviewer", "--model", "gpt-6.3-astra", "--prompt-file", pf, "--out", o_a).returncode, 0)
        self.assertEqual(cli("review-pass", b, sha, "--model", "gpt-6.3-astra", "--file", o_a).returncode, 0)
        self.assertEqual(cli("run", b, "--role", "reviewer", "--model", "gpt-6.2-sol",
                             "--review-lens", "adversarial-security", "--prompt-file", pf, "--out", o_s).returncode, 0)

        # B04 WHILE CIRCUIT IS GENUINELY OPEN (BEFORE Grok recovery!):
        # Confirm repo A reconstructs OPEN, while repo B cannot reuse repo A's coordDir,
        # cannot mutate repo A's coord.lock on init --force, and reconstructs None!
        prev_cwd = os.getcwd()
        os.chdir(fx["repo"])
        try:
            self.assertIsNotNone(
                mod._reconstruct_grok_circuit_evidence(mod._read_audit_events(), at_ts=time.time()),
                "Precondition: repo A Grok circuit must currently be OPEN before B04 cross-repo test",
            )
        finally:
            os.chdir(prev_cwd)

        repo_b = os.path.join(self.root, "repo-b-isolated")
        os.makedirs(repo_b, exist_ok=True)
        _git(repo_b, "init", "-b", "main")
        _git(repo_b, "config", "user.name", "Test")
        _git(repo_b, "config", "user.email", "test@local")
        _write(os.path.join(repo_b, "a.txt"), "hello\n")
        _git(repo_b, "add", ".")
        _git(repo_b, "commit", "-m", "init b")

        lock_path_a = os.path.join(fx["coord"], "coord.lock")
        lock_bytes_before = _read_bytes(lock_path_a)
        env_b = dict(fx["env"])
        env_b["MMM_COORD_OWNER"] = "rogue-coord-b"
        p_reuse = subprocess.run(
            [sys.executable, MMM_BLOCK_PATH, "init", "--coord-dir", fx["coord"], "--skip-baseline", "--force"],
            cwd=repo_b, env=env_b, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
        )
        self.assertNotEqual(p_reuse.returncode, 0, "B04: init must refuse reusing another repo's coordDir!\n" + _show(p_reuse))
        self.assertEqual(
            _read_bytes(lock_path_a), lock_bytes_before,
            "B04: rejected foreign init --force MUST NOT modify repo A's persistent coord.lock!",
        )

        # B04 events-only foreign ownership (no project.json, only events.jsonl with foreign repo_id) + unreadable events.jsonl
        ev_only_coord = os.path.join(self.root, "coord-events-only")
        os.makedirs(ev_only_coord, exist_ok=True)
        _write(os.path.join(ev_only_coord, "coord.lock"), json.dumps({"owner": "orig-owner", "pid": 12345}) + "\n")
        _write(os.path.join(ev_only_coord, "events.jsonl"),
               json.dumps({"event": "spawn", "block": "x", "repo_id": "repo-aaaaaaaaaaaaaaaaaaaaaaaa"}) + "\n")
        eo_lock_before = _read_bytes(os.path.join(ev_only_coord, "coord.lock"))
        p_eo = subprocess.run(
            [sys.executable, MMM_BLOCK_PATH, "init", "--coord-dir", ev_only_coord, "--skip-baseline", "--force"],
            cwd=repo_b, env=env_b, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
        )
        self.assertNotEqual(p_eo.returncode, 0, "B04: events-only foreign coordDir must be rejected!\n" + _show(p_eo))
        self.assertEqual(_read_bytes(os.path.join(ev_only_coord, "coord.lock")), eo_lock_before,
                         "B04: events-only foreign init rejection must leave coord.lock unchanged!")

        bad_ev_coord = os.path.join(self.root, "coord-unreadable-events")
        os.makedirs(bad_ev_coord, exist_ok=True)
        _write(os.path.join(bad_ev_coord, "coord.lock"), json.dumps({"owner": "orig-owner-2", "pid": 23456}) + "\n")
        with open(os.path.join(bad_ev_coord, "events.jsonl"), "wb") as bfh:
            bfh.write(b"\xff\xfe\x80\x81invalid-utf8\n")
        bad_lock_before = _read_bytes(os.path.join(bad_ev_coord, "coord.lock"))
        p_bad_ev = subprocess.run(
            [sys.executable, MMM_BLOCK_PATH, "init", "--coord-dir", bad_ev_coord, "--skip-baseline", "--force"],
            cwd=repo_b, env=env_b, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
        )
        self.assertNotEqual(p_bad_ev.returncode, 0, "B04: unreadable events.jsonl must fail closed!\n" + _show(p_bad_ev))
        self.assertEqual(_read_bytes(os.path.join(bad_ev_coord, "coord.lock")), bad_lock_before,
                         "B04: unreadable events.jsonl rejection must leave coord.lock unchanged!")

        # B04 R3: truncated valid-UTF-8 JSON AND non-object JSON in events.jsonl MUST fail closed with byte-identical coord.lock!
        for case_tag, bad_content in (
            ("truncated-json", '{"event":"spawn"\n'),
            ("non-object-json", "[1, 2, 3]\n"),
        ):
            c_case = os.path.join(self.root, "coord-" + case_tag)
            os.makedirs(c_case, exist_ok=True)
            _write(os.path.join(c_case, "coord.lock"), json.dumps({"owner": "orig-" + case_tag, "pid": 34567}) + "\n")
            _write(os.path.join(c_case, "events.jsonl"), bad_content)
            c_lock_before = _read_bytes(os.path.join(c_case, "coord.lock"))
            p_case = subprocess.run(
                [sys.executable, MMM_BLOCK_PATH, "init", "--coord-dir", c_case, "--skip-baseline", "--force"],
                cwd=repo_b, env=env_b, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
            )
            self.assertNotEqual(p_case.returncode, 0, "B04 %s must fail closed!\n%s" % (case_tag, _show(p_case)))
            self.assertEqual(_read_bytes(os.path.join(c_case, "coord.lock")), c_lock_before,
                             "B04 %s rejection must leave coord.lock byte-identical!" % case_tag)

        # Even if repo B manually sets git config mmm.coordDir to repo A's coordDir while repo A's circuit is OPEN,
        # repo B reconstruction MUST return None!
        _git(repo_b, "config", "mmm.coordDir", fx["coord"])
        os.chdir(repo_b)
        try:
            self.assertIsNone(
                mod._reconstruct_grok_circuit_evidence(mod._read_audit_events(), at_ts=time.time()),
                "B04: repo B must NEVER reconstruct Grok circuit open from repo A's OPEN events.jsonl!",
            )
        finally:
            os.chdir(prev_cwd)

        # B03 temporal survival: append a GENUINE audited Grok ok/normal recovery AFTER Sol fallback spawn!
        o_rec = os.path.join(fx["coord"], "blocks", b, "g-recover.md")
        self.assertEqual(cli("run", b, "--role", "reviewer", "--model", "grok-4.7", "--prompt-file", pf, "--out", o_rec).returncode, 0)
        self.assertEqual(cli("review-pass", b, sha, "--model", "gpt-6.2-sol", "--file", o_s).returncode, 0,
                         "B03: post-admission Grok recovery must NOT invalidate already-admitted Sol fallback ticket!")

        # Verify B03 mutations are all rejected by _verify_fallback_circuit_evidence_at_spawn()
        os.chdir(fx["repo"])
        try:
            all_rows = mod._read_audit_events()
            sp_idx, sp = [(i, r) for i, (_e, _l, r) in enumerate(all_rows)
                          if r.get("event") == "spawn" and r.get("model") == "gpt-6.2-sol"][-1]
            ex = [r for _e, _l, r in all_rows if r.get("event") == "exit" and r.get("run_id") == sp["run_id"]][-1]
            cur_rid = mod._current_repo_id()
            ok0, err0 = mod._verify_fallback_circuit_evidence_at_spawn(all_rows, sp_idx, sp, ex, expected_repo_id=cur_rid)
            self.assertTrue(ok0, err0)

            for label, mut in (
                ("reordered_ids", lambda ce: ce.update({"failure_run_ids": list(reversed(ce["failure_run_ids"]))})),
                ("mutated_opened_at", lambda ce: ce.update({"opened_at": ce["opened_at"] - 1.0, "open_until": ce["open_until"] - 1.0})),
                ("mutated_epoch", lambda ce: ce.update({"circuit_epoch": ce["circuit_epoch"] + 1})),
                ("bool_version", lambda ce: ce.update({"version": True})),
                ("wrong_repo_id", lambda ce: ce.update({"repo_id": "repo-000000000000000000000000"})),
                ("admitted_before_open", lambda ce: ce.update({"admitted_at": ce["opened_at"] - 0.5})),
                ("admitted_after_cooldown", lambda ce: ce.update({"admitted_at": ce["open_until"] + 0.5})),
            ):
                sp_m = json.loads(json.dumps(sp))
                ex_m = json.loads(json.dumps(ex))
                mut(sp_m["circuit_evidence"])
                mut(ex_m["circuit_evidence"])
                ok_m, _ = mod._verify_fallback_circuit_evidence_at_spawn(all_rows, sp_idx, sp_m, ex_m, expected_repo_id=cur_rid)
                self.assertFalse(ok_m, "B03 mutation %s must be rejected" % label)

            # B03: Unequal-but-in-window spawn.ts_epoch != admitted_at MUST be rejected!
            sp_unequal = json.loads(json.dumps(sp))
            sp_unequal["ts_epoch"] = float(sp["ts_epoch"]) + 1.0
            ok_uneq, _ = mod._verify_fallback_circuit_evidence_at_spawn(all_rows, sp_idx, sp_unequal, ex, expected_repo_id=cur_rid)
            self.assertFalse(ok_uneq, "B03: unequal-but-in-window spawn.ts_epoch != admitted_at must be rejected")

            # B03: Missing ts_epoch alone (even while text 't' remains!) MUST be rejected!
            sp_nots = json.loads(json.dumps(sp))
            sp_nots.pop("ts_epoch", None)
            self.assertIn("t", sp_nots)
            ok_nts, _ = mod._verify_fallback_circuit_evidence_at_spawn(all_rows, sp_idx, sp_nots, ex, expected_repo_id=cur_rid)
            self.assertFalse(ok_nts, "B03: missing spawn.ts_epoch alone must be rejected even when text 't' exists")

            # Mismatched block on Grok failure pair must fail reconstruction
            bad_rows = []
            for ev_f, ln, r in all_rows[:sp_idx]:
                rc = json.loads(json.dumps(r))
                if rc.get("event") == "exit" and rc.get("model") == "grok-4.7":
                    rc["block"] = "other-mismatched-block"
                bad_rows.append((ev_f, ln, rc))
            self.assertIsNone(
                mod._reconstruct_grok_circuit_evidence(bad_rows, at_ts=sp["circuit_evidence"]["admitted_at"], expected_repo_id=cur_rid),
                "B03 mismatched block on Grok spawn/exit must be ignored",
            )
        finally:
            os.chdir(prev_cwd)

    def test_r1_b05_b06_b07_exceptional_exit_locks_and_safe_circuit_fs(self):
        mod = _load_mmm_block()
        src = _read_text(MMM_BLOCK_PATH)
        # B05: ALL post-spawn exceptional exit paths merge post_spawn_extra
        for marker in ("_ex_ab_meta = dict(post_spawn_extra)", "_ex_rw_meta = dict(post_spawn_extra)", "_ex_tw_meta = dict(post_spawn_extra)"):
            self.assertIn(marker, src, "B05 missing %s" % marker)

        # B05 behavioral: test_writer_violation exit preserves repo_id, and orphan reaping preserves repo_id + retry_of/retry_attempt + fallback_meta!
        fx = _init_git_fixture(self.root, self.ui_dir)
        cli = fx["cli"]
        b_b05 = "blk-r1-b05"
        self.assertEqual(cli("new", b_b05, "--branch", "feat/" + b_b05, "--base", "integration").returncode, 0)
        _write(os.path.join(fx["coord"], "blocks", b_b05, "allowed.txt"), "tests/test_app.py\n")
        pf5 = os.path.join(fx["coord"], "blocks", b_b05, "p5.md")
        _write(pf5, "Write tests\n")
        _write(fx["mode_file"], "write_src")
        p_twv = cli("run", b_b05, "--role", "test-writer", "--model", "gpt-6.2-sol",
                    "--prompt-file", pf5, "--out", os.path.join(fx["coord"], "blocks", b_b05, "twv.md"),
                    extra_env={"MMM_GPT_WRITER_RUNNER": "pi"})
        self.assertEqual(p_twv.returncode, 9, _show(p_twv))
        twv_exits = [e for e in _read_jsonl(os.path.join(fx["coord"], "events.jsonl"))
                     if e.get("event") == "exit" and e.get("block") == b_b05 and e.get("reason") == "test_writer_violation"]
        self.assertTrue(twv_exits, "Expected test_writer_violation exit event")
        self.assertTrue(str(twv_exits[-1].get("repo_id") or "").startswith("repo-"),
                        "B05: test_writer_violation exit must preserve repo_id: %r" % (twv_exits[-1],))

        # Orphan reaping behavioral check: retry_of, retry_attempt, repo_id, review_policy_mode, review_lens, circuit_evidence preserved!
        ev_p5 = os.path.join(fx["coord"], "events.jsonl")
        fake_ce = {"version": 1, "circuit_epoch": 0, "provider": "grok", "open_reason": "consecutive_upstream_failures",
                   "repo_id": "repo-111111111111111111111111", "failure_run_ids": ["r1", "r2"],
                   "logical_failure_ids": ["r1", "r2"], "opened_at": 1000.0, "admitted_at": 1010.0, "open_until": 1300.0}
        with open(ev_p5, "a", encoding="utf-8", newline="\n") as efh5:
            efh5.write(json.dumps({
                "t": "2026-12-22 12:00:00", "event": "spawn", "block": b_b05, "run_id": "orphan-b05-retry-1",
                "role": "reviewer", "model": "gpt-6.2-sol", "family": "gpt", "pgid": 99999999, "parent_pid": 99999999,
                "repo_id": "repo-111111111111111111111111", "retry_of": "orphan-b05-root", "retry_attempt": 1,
                "review_policy_mode": "grok_circuit_open_distinct_model", "review_lens": "adversarial_security",
                "circuit_evidence": fake_ce, "schema_version": 3,
            }) + "\n")
        p_reap = cli("status", "--reap-orphans", b_b05)
        self.assertEqual(p_reap.returncode, 0, _show(p_reap))
        orp_ex = [e for e in _read_jsonl(ev_p5)
                  if e.get("event") == "exit" and e.get("run_id") == "orphan-b05-retry-1" and e.get("reason") == "orphaned"]
        self.assertEqual(len(orp_ex), 1, orp_ex)
        for k_exp, v_exp in (
            ("repo_id", "repo-111111111111111111111111"),
            ("retry_of", "orphan-b05-root"),
            ("retry_attempt", 1),
            ("review_policy_mode", "grok_circuit_open_distinct_model"),
            ("review_lens", "adversarial_security"),
            ("circuit_evidence", fake_ce),
        ):
            self.assertEqual(orp_ex[0].get(k_exp), v_exp, "B05 orphan exit missing %s: %r" % (k_exp, orp_ex[0]))

        # B06: synchronization locks & dynamic review-pass snapshots rejected as protected artifacts
        cdir = os.path.join(self.root, "coord-prot")
        bd = os.path.join(cdir, "blocks", "blk-p")
        os.makedirs(bd, exist_ok=True)
        for bad_name in (
            os.path.join(cdir, ".finish-txn.flock"),
            os.path.join(cdir, ".coord-lock.flock"),
            os.path.join(bd, ".pgid.flock"),
            os.path.join(bd, ".budget.flock"),
            os.path.join(bd, "review-pass-deadbeef-gpt-6.3-astra.md"),
            os.path.join(bd, "pgid-run123.json"),
        ):
            self.assertIsNotNone(
                mod._is_protected_artifact_path(bad_name, bd=bd, cdir=cdir),
                "B06 must protect %s" % bad_name,
            )
        # File-identity check via hardlink (samefile + st_nlink > 1) when OS supports hardlinks,
        # including REAL standalone `mmm-block exec --audit-log` & `--out` with NO coord context!
        cb_real = os.path.join(self.root, "real-circuit.json")
        _write(cb_real, "{}\n")
        hl_alias = os.path.join(self.root, "innocent-report.md")
        try:
            os.link(cb_real, hl_alias)
        except OSError:
            hl_alias = None
        if hl_alias:
            self.assertIsNotNone(
                mod._is_protected_artifact_path(hl_alias, env={"MMM_GROK_CIRCUIT_FILE": cb_real}),
                "B06 samefile check must catch hardlink alias to grok-circuit.json!",
            )
            # Standalone exec --audit-log & --out pointing to a differently-named hardlink to coord events.jsonl!
            sep_dir = os.path.join(self.root, "unrelated-exec-dir")
            os.makedirs(sep_dir, exist_ok=True)
            hl_audit = os.path.join(sep_dir, "innocent-audit.log")
            hl_out = os.path.join(sep_dir, "innocent-out.md")
            os.link(ev_p5, hl_audit)
            os.link(ev_p5, hl_out)
            ev_bytes_before = _read_bytes(ev_p5)
            exec_prompt = os.path.join(sep_dir, "p.md")
            _write(exec_prompt, "Audit\n")
            _write(fx["mode_file"], "pass")
            no_coord_env = dict(fx["env"])
            no_coord_env.pop("MMM_COORD", None)
            no_coord_env.pop("ORCA_COORD", None)
            p_ex_al = subprocess.run(
                [sys.executable, MMM_BLOCK_PATH, "exec", "--role", "reviewer", "--model", "gpt-6.3-astra",
                 "--cwd", fx["repo"], "--prompt-file", exec_prompt,
                 "--out", os.path.join(sep_dir, "ok-out.md"), "--audit-log", hl_audit],
                cwd=sep_dir, env=no_coord_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
            )
            self.assertNotEqual(p_ex_al.returncode, 0, "B06: standalone exec --audit-log hardlink alias must be rejected!\n" + _show(p_ex_al))
            self.assertEqual(_read_bytes(ev_p5), ev_bytes_before, "B06: protected events.jsonl was modified via --audit-log hardlink!")
            p_ex_out = subprocess.run(
                [sys.executable, MMM_BLOCK_PATH, "exec", "--role", "reviewer", "--model", "gpt-6.3-astra",
                 "--cwd", fx["repo"], "--prompt-file", exec_prompt,
                 "--out", hl_out, "--audit-log", os.path.join(sep_dir, "ok-audit.log")],
                cwd=sep_dir, env=no_coord_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
            )
            self.assertNotEqual(p_ex_out.returncode, 0, "B06: standalone exec --out hardlink alias must be rejected!\n" + _show(p_ex_out))
            self.assertEqual(_read_bytes(ev_p5), ev_bytes_before, "B06: protected events.jsonl was modified via --out hardlink!")

        # B07: _ensure_safe_dir_incremental & _grok_circuit_flock reject unsafe/non-regular lock & symlink ancestor BEFORE mkdir!
        dir_lock = os.path.join(self.root, "cb-dirlock.json")
        os.makedirs(dir_lock + ".lock", exist_ok=True)
        with self.assertRaises(OSError):
            with mmm_v2._grok_circuit_flock(dir_lock):
                pass
        # Relative / dot-dot circuit path rejected before any mutation
        with self.assertRaises(OSError):
            mmm_v2._ensure_safe_dir_incremental(os.path.join(self.root, "a", "..", "b"))
        # If platform allows directory symlinks, verify zero child dir created through symlinked ancestor
        real_target = os.path.join(self.root, "symlink-target")
        os.makedirs(real_target, exist_ok=True)
        link_anc = os.path.join(self.root, "link-anc")
        try:
            os.symlink(real_target, link_anc, target_is_directory=True)
            can_symlink = True
        except OSError:
            can_symlink = False
        if can_symlink:
            nested_cb = os.path.join(link_anc, "should-not-exist", "grok-circuit.json")
            with self.assertRaises(OSError):
                mmm_v2._atomic_write_circuit_json(nested_cb, {"version": 1})
            self.assertFalse(
                os.path.exists(os.path.join(real_target, "should-not-exist")),
                "B07 must reject symlinked ancestor BEFORE creating child directories!",
            )

    def test_r1_b08_b09_b10_single_snapshot_toml_dupes_and_strict_attribution(self):
        mod = _load_mmm_block()

        # B09: Equivalent quoted/unquoted provider headers in Python 3.10 minimal TOML parser MUST fail closed!
        dup_cases = [
            'model_provider = "proxy"\n[model_providers.proxy]\nbase_url = "http://localhost:57921/v1"\n[model_providers."proxy"]\nexperimental_bearer_token = "agt_codex_dummy_dup_00000000000000000001"\n',
            "model_provider = 'proxy'\n[model_providers.proxy]\nbase_url = 'http://localhost:57921/v1'\n[model_providers.'proxy']\nexperimental_bearer_token = 'agt_codex_dummy_dup_00000000000000000002'\n",
            'model_provider = "proxy"\n["model_providers"."proxy"]\nbase_url = "http://localhost:57921/v1"\n[model_providers.proxy]\nexperimental_bearer_token = "agt_codex_dummy_dup_00000000000000000003"\n',
        ]
        for idx, bad_toml in enumerate(dup_cases):
            self.assertIsNone(
                mmm_v2._parse_toml_minimal_codex_provider_detail(bad_toml),
                "B09 duplicate canonical provider case %d must return None" % idx,
            )
            self.assertEqual(
                mmm_v2._parse_toml_minimal_codex_provider(bad_toml), (None, None),
                "B09 2-tuple wrapper case %d must return (None, None)" % idx,
            )

        # B08: Single-snapshot sentinel ensures config.toml is read AT MOST ONCE even when snapshot is None (missing/corrupt)!
        fake_home = os.path.join(self.root, "b08-home")
        os.makedirs(os.path.join(fake_home, ".codex"), exist_ok=True)
        bad_toml_p = os.path.join(fake_home, ".codex", "config.toml")
        _write(bad_toml_p, "this is [[[ broken toml\n")
        import builtins
        reads = {"n": 0}
        real_open = builtins.open
        def _counting_open(path, *a, **kw):
            try:
                if os.path.normcase(os.path.abspath(str(path))) == os.path.normcase(os.path.abspath(bad_toml_p)):
                    reads["n"] += 1
            except Exception:
                pass
            return real_open(path, *a, **kw)
        with mock.patch("builtins.open", side_effect=_counting_open):
            mmm_v2.resolve_codex_dispatch_credentials(
                mmm_v2.DEFAULT_POLICY,
                env={"USERPROFILE": fake_home, "HOME": fake_home, "MMM_CODEX_BASE_URL": "http://192.168.50.10:60031/v1", "OPENAI_API_KEY": "agt_codex_dummy_b08_00000000000000000001"},
            )
        self.assertEqual(reads["n"], 1, "B08: corrupt/None TOML snapshot must still read config.toml at most ONCE (got %d)" % reads["n"])

        # B10: Empty MMM_COORD_MODEL="" AND unapproved family-prefixed model names MUST fail closed!
        fx = _init_git_fixture(self.root, self.ui_dir)
        prev_cwd = os.getcwd()
        os.chdir(fx["repo"])
        try:
            with self.assertRaises((SystemExit, ValueError)):
                mod._resolve_coordinator_writer_model(explicit_writer_model=None, env={"MMM_COORD_MODEL": ""})
            for unapproved in ("gpt-99-unapproved", "claude-fake-1", "gemini-custom-9", "grok-99"):
                with self.assertRaises((SystemExit, ValueError), msg="B10 must reject unapproved %s" % unapproved):
                    mod._resolve_coordinator_writer_model(explicit_writer_model=unapproved, env={})
                with self.assertRaises((SystemExit, ValueError), msg="B10 env must reject unapproved %s" % unapproved):
                    mod._resolve_coordinator_writer_model(explicit_writer_model=None, env={"MMM_COORD_MODEL": unapproved})
        finally:
            os.chdir(prev_cwd)


if __name__ == "__main__":
    unittest.main()
