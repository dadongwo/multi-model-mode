# -*- coding: utf-8 -*-
"""Red tests for standalone exec cleanup and the Orca live-view bridge.

These cases are expected to fail until ``mmm_orca`` / ``mmm_live_view`` and the
``--orca-ui`` flags exist. They do not touch a real Orca process or the user
profile.

Public contract exercised here
------------------------------
``mmm_orca.strip_control_and_ansi(text, max_len=160) -> str``
``mmm_orca.sanitize_tool_summary(tool_name, args) -> str``
``mmm_orca.build_viewer_command(python_exe, viewer_script, watch_key) -> str``
``mmm_orca.find_orca_bin(env=None) -> str | None``
``mmm_orca.resolve_ui_mode(cli_flag=None, env=None) -> "on" | "off"``
``mmm_orca.compute_watch_key(path) -> str``  (16 lowercase hex, stable)
``mmm_orca.match_worktree(business_path, worktrees) -> (kind, ...)``
    kind is ``exact`` | ``parent`` | ``none``
``mmm_orca.OrcaLiveSession(worktree_path)``
    ``.start(run_id=, role=, model=, source=, block=None, parent_pid=None,
             isolation_requested=None)`` starts a daemon UI thread and returns
    immediately (fail-open).
    ``.wait_ready(timeout=5) -> bool``
    ``.finish(proc_rc=, cli_rc=, final_status=, reason=, review_verdict=None,
              isolation_verified=None)`` returns within 3s and never raises.
Events are appended to ``$MMM_ORCA_UI_DIR/watches/<watch_key>/events.jsonl``::

    {"event":"start","run_id":...,"role":...,"model":...,"source":...,
     "parent_pid":...,"started_at":...,"isolation_requested":...}
    {"event":"done","run_id":...,"proc_rc":...,"cli_rc":...,"final_status":...,
     "reason":...,"review_verdict":...,"isolation_verified":...}

Fake ``orca`` (``MMM_ORCA_BIN``) speaks, on stdout, exactly:

* ``status --json`` -> ``{"ok": true, "running": true}``
* ``worktree list --json`` -> ``{"ok": true, "worktrees": [{"id": "wt_fake_1", "path": <wt>}]}``
* ``terminal list --worktree <id> --json`` -> ``{"ok": true, "terminals": [...]}``
  each terminal: ``id``/``handle`` ``term_fake_1``, ``alive`` true, plus the
  create ``command``/``title``/``argv``
* ``terminal create ... --json`` -> ``{"ok": true, "id": "term_fake_1",
  "terminal": {"id": "term_fake_1", "handle": "term_fake_1"}}``
* ``worktree set ... --json`` -> ``{"ok": true}``
"""
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
import uuid


MMM_BLOCK_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "mmm-block"))
SCRIPTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
GUARD_TS = os.path.join(SCRIPTS_DIR, "pi_ro_guard.ts")
AUTHOR = "Tester <t@example.com>"
SECRET = "SUPER_SECRET_TOKEN_999"


def _show(proc):
    out = proc.stdout or ""
    err = proc.stderr or ""
    return "rc=%s\nSTDOUT:\n%s\nSTDERR:\n%s" % (proc.returncode, out, err)


def _on_rm_error(func, path, _exc):
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        pass


def _rmtree(path):
    if path and os.path.exists(path):
        shutil.rmtree(path, onerror=_on_rm_error)


def _run(args, cwd, env=None, timeout=60):
    return subprocess.run(
        args,
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _write(path, text, binary=False):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    if binary:
        with open(path, "wb") as fh:
            fh.write(text)
        return
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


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
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows


def _import_orca():
    if SCRIPTS_DIR not in sys.path:
        sys.path.insert(0, SCRIPTS_DIR)
    import mmm_orca
    return mmm_orca


_PI_STUB = r'''# -*- coding: utf-8 -*-
import hashlib, json, os, sys, time
mode = open(r"__MODE_FILE__", encoding="utf-8").read().strip()

def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()

if "-e" in sys.argv and os.environ.get("MMM_RO_GUARD_NONCE") and mode != "no_guard_canary":
    nonce = os.environ.get("MMM_RO_GUARD_NONCE")
    sha = ""
    idx = sys.argv.index("-e")
    if idx + 1 < len(sys.argv) and os.path.isfile(sys.argv[idx + 1]):
        sha = hashlib.sha256(open(sys.argv[idx + 1], "rb").read()).hexdigest()
    sys.stderr.write("MMM_RO_GUARD_ACTIVE nonce=%s sha256=%s search=0\n" % (nonce, sha))
    sys.stderr.flush()

PASS = "Independent review of the candidate.\nVERDICT: PASS\nNo blocking defect remains.\n"

if mode == "sleep30":
    time.sleep(30)
    emit({"type": "agent_end", "stopReason": "stop"})
    sys.exit(0)
if mode == "think":
    end = time.time() + 30
    while time.time() < end:
        emit({"type": "thinking_delta", "delta": "hmm"})
        time.sleep(0.2)
    sys.exit(0)
if mode == "boundary":
    emit({"type": "tool_execution_start", "toolName": "read", "args": {"path": "C:/Windows/win.ini"}})
    time.sleep(30)
    sys.exit(0)
if mode == "pass_secret":
    sys.stderr.write(" leaked SUPER_SECRET_TOKEN_999 in runner stderr\n")
    sys.stderr.flush()
    emit({
        "type": "tool_execution_start",
        "toolName": "read",
        "args": {"path": "notes.txt", "api_key": "SUPER_SECRET_TOKEN_999"},
    })
    emit({"type": "message", "message": {"role": "assistant", "content": [{"type": "text", "text": PASS}]}})
    emit({"type": "agent_end", "stopReason": "stop"})
    sys.exit(0)
sys.stderr.write("unknown scenario " + mode + "\n")
sys.exit(2)
'''


_ORCA_FAKE = r'''# -*- coding: utf-8 -*-
import json, os, sys, time
LOG = r"__LOG__"
STATE = r"__STATE__"
WT = r"__WT__"
MODE = r"__MODE__"

def main():
    argv = sys.argv[1:]
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps({"argv": argv}, ensure_ascii=False) + "\n")
    if MODE == "sleep":
        time.sleep(5)
        return 0
    if MODE == "exit1":
        sys.stdout.write("{\"ok\": false}\n")
        return 1
    if MODE == "badjson":
        sys.stdout.write("NOT_JSON{{{\n")
        return 0
    args = [a.lower() for a in argv]
    if args and os.path.basename(args[0]).startswith("orca"):
        args = args[1:]
        argv = argv[1:]
    def is_cmd(a, b):
        return len(args) >= 2 and args[0] == a and args[1] == b
    state = {"terminals": []}
    if os.path.isfile(STATE):
        try:
            state = json.loads(open(STATE, encoding="utf-8").read())
        except Exception:
            state = {"terminals": []}
    if is_cmd("status", "--json") or args == ["status", "--json"] or (args[:1] == ["status"] and "--json" in args):
        sys.stdout.write(json.dumps({"ok": True, "running": True}) + "\n")
        return 0
    if is_cmd("worktree", "list"):
        sys.stdout.write(json.dumps({"ok": True, "worktrees": [{"id": "wt_fake_1", "path": WT, "name": "app"}]}) + "\n")
        return 0
    if is_cmd("terminal", "list"):
        sys.stdout.write(json.dumps({"ok": True, "terminals": state.get("terminals") or []}) + "\n")
        return 0
    if is_cmd("terminal", "create"):
        command = ""
        title = ""
        if "--command" in argv:
            i = argv.index("--command")
            if i + 1 < len(argv):
                command = argv[i + 1]
        if "--title" in argv:
            i = argv.index("--title")
            if i + 1 < len(argv):
                title = argv[i + 1]
        term = {
            "id": "term_fake_1",
            "handle": "term_fake_1",
            "worktree": "wt_fake_1",
            "worktreeId": "wt_fake_1",
            "alive": True,
            "status": "alive",
            "title": title,
            "command": command or " ".join(argv),
            "argv": argv,
        }
        state["terminals"] = [term]
        with open(STATE, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(state))
        sys.stdout.write(json.dumps({
            "ok": True,
            "id": "term_fake_1",
            "terminal": {"id": "term_fake_1", "handle": "term_fake_1", "alive": True},
        }) + "\n")
        return 0
    if is_cmd("worktree", "set"):
        sys.stdout.write(json.dumps({"ok": True}) + "\n")
        return 0
    sys.stdout.write(json.dumps({"ok": True, "ignored": argv}) + "\n")
    return 0

if __name__ == "__main__":
    try:
        rc = main()
    except Exception as exc:
        sys.stderr.write(str(exc) + "\n")
        rc = 1
    sys.stdout.flush()
    sys.exit(rc)
'''


def _cmd_wrapper(py_script):
    return '@echo off\r\nset PYTHONUNBUFFERED=1\r\n"%s" -X utf8 -I "%s" %%*\r\nexit /b %%ERRORLEVEL%%\r\n' % (
        sys.executable, py_script)


def _make_pi(root, mode):
    mode_file = os.path.join(root, "mode-" + mode + ".txt")
    stub = os.path.join(root, "pi-stub-" + mode + ".py")
    cmd = os.path.join(root, "pi-" + mode + ".cmd")
    _write(mode_file, mode + "\n")
    _write(stub, _PI_STUB.replace("__MODE_FILE__", mode_file.replace("\\", "\\\\")))
    _write(cmd, _cmd_wrapper(stub))
    return cmd


def _make_orca(root, worktree, mode="ok", name="orca"):
    log_path = os.path.join(root, name + "-calls.jsonl")
    state_path = os.path.join(root, name + "-state.json")
    script = os.path.join(root, name + "-fake.py")
    cmd = os.path.join(root, name + ".cmd")
    body = (_ORCA_FAKE
            .replace("__LOG__", log_path.replace("\\", "\\\\"))
            .replace("__STATE__", state_path.replace("\\", "\\\\"))
            .replace("__WT__", worktree.replace("\\", "\\\\"))
            .replace("__MODE__", mode))
    _write(script, body)
    _write(cmd, _cmd_wrapper(script))
    return cmd, log_path, state_path


def _terminal_create_count(log_path):
    n = 0
    for row in _read_jsonl(log_path):
        argv = [str(x) for x in (row.get("argv") or [])]
        low = [os.path.basename(a).lower() for a in argv]
        if low and low[0].startswith("orca"):
            low = low[1:]
        if len(low) >= 2 and low[0] == "terminal" and low[1] == "create":
            n += 1
    return n


def _walk_text(root):
    chunks = []
    if not os.path.isdir(root):
        return ""
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            path = os.path.join(dirpath, name)
            try:
                with open(path, "rb") as fh:
                    chunks.append(fh.read().decode("utf-8", errors="replace"))
            except OSError:
                continue
    return "\n".join(chunks)


def _file_count(root):
    if not os.path.isdir(root):
        return 0
    n = 0
    for _dirpath, _dirs, files in os.walk(root):
        n += len(files)
    return n


def _apply_fake_home(env, root):
    fake_home = os.path.join(root, "fake-home")
    _write(
        os.path.join(fake_home, ".pi", "agent", "models.json"),
        json.dumps({
            "providers": {
                "codex-pool": {"baseUrl": "http://localhost:60031/v1"},
                "grok-pool": {"baseUrl": "http://localhost:60031/v1"},
            }
        }) + "\n",
    )
    _write(os.path.join(fake_home, ".codex", "config.toml"), 'model_provider = "openai"\n')
    _write(
        os.path.join(fake_home, ".codex", "auth.json"),
        json.dumps({"auth_mode": "chatgpt", "tokens": {"access_token": "dummy_test_oauth_token"}}) + "\n",
    )
    for k in list(env):
        if k.startswith("MMM_CODEX") or k.startswith("MMM_GPT") or k in (
            "OPENAI_API_KEY", "OPENAI_BASE_URL", "CODEX_HOME", "MMM_PI_GPT_PROVIDER", "MMM_PI_GROK_PROVIDER",
        ):
            env.pop(k, None)
    env["HOME"] = fake_home
    env["USERPROFILE"] = fake_home
    return fake_home


class TestExecNoGitTermination(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="mmm-exec-nogit-")
        self.root = self._tmp.name
        self.plain = os.path.join(self.root, "plain")
        os.makedirs(self.plain)
        self.prompt = os.path.join(self.root, "PROMPT.md")
        _write(self.prompt, "Standalone review.\n")
        self.env = os.environ.copy()
        _apply_fake_home(self.env, self.root)
        self.env["PYTHONUNBUFFERED"] = "1"
        self.env.pop("MMM_COORD_OWNER", None)
        self.env.pop("MMM_ORCA_BIN", None)
        self.env["MMM_ORCA_UI"] = "off"

    def tearDown(self):
        self._tmp.cleanup()

    def _exec(self, mode, extra, timeout=25):
        out_dir = os.path.join(self.root, "out-" + mode)
        os.makedirs(out_dir)
        out = os.path.join(out_dir, "report.md")
        audit = os.path.join(out_dir, "audit.jsonl")
        env = dict(self.env)
        env["MMM_PI_BIN"] = _make_pi(self.root, mode)
        proc = _run(
            [sys.executable, "-X", "utf8", "-I", MMM_BLOCK_PATH, "exec",
             "--role", "reviewer", "--model", "gpt-6.2-astra",
             "--cwd", self.plain, "--prompt-file", self.prompt,
             "--out", out, "--audit-log", audit, *extra],
            cwd=self.plain, env=env, timeout=timeout)
        return proc, out_dir, audit

    def _assert_clean(self, proc, out_dir, audit, reason):
        blob = (proc.stdout or "") + (proc.stderr or "")
        self.assertNotIn("未配置协调目录", blob, _show(proc))
        self.assertFalse(os.path.isdir(os.path.join(self.plain, ".git")))
        rows = _read_jsonl(audit)
        spawns = [r for r in rows if r.get("event") == "spawn"]
        exits = [r for r in rows if r.get("event") == "exit"]
        self.assertTrue(spawns, "missing spawn audit\n" + _show(proc))
        self.assertTrue(exits, "missing exit audit\n" + _show(proc))
        run_id = spawns[-1].get("run_id")
        self.assertTrue(run_id)
        same = [r for r in exits if r.get("run_id") == run_id]
        self.assertTrue(same, "exit run_id mismatch: %s" % run_id)
        self.assertEqual(same[-1].get("reason"), reason, _show(proc))
        leftover = []
        for dirpath, _dirs, files in os.walk(self.root):
            leftover.extend(name for name in files if name.startswith("exec-prompt-") and name.endswith(".md"))
        self.assertEqual(leftover, [], "exec prompt copy leaked: %s" % leftover)
        return same[-1]

    def test_exec_no_git_timeout_clean_exit_5(self):
        proc, out_dir, audit = self._exec("sleep30", ["--minutes", "0.03"], timeout=20)
        self.assertEqual(proc.returncode, 5, _show(proc))
        self._assert_clean(proc, out_dir, audit, "timeout")

    def test_exec_no_git_thinking_runaway_clean_exit_6(self):
        proc, out_dir, audit = self._exec("think", ["--max-think-min", "0.02"], timeout=20)
        self.assertEqual(proc.returncode, 6, _show(proc))
        self._assert_clean(proc, out_dir, audit, "thinking_runaway")

    def test_exec_no_git_boundary_violation_clean_exit_9(self):
        proc, out_dir, audit = self._exec("boundary", ["--minutes", "1"], timeout=20)
        self.assertEqual(proc.returncode, 9, _show(proc))
        exit_row = self._assert_clean(proc, out_dir, audit, "boundary_violation")
        self.assertIs(exit_row.get("isolation_verified"), False)


class TestMmmOrcaUnit(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="mmm-orca-unit-")
        self.root = self._tmp.name
        self._saved_env = {}
        for key in ("MMM_ORCA_BIN", "MMM_ORCA_UI_DIR", "MMM_ORCA_UI"):
            self._saved_env[key] = os.environ.get(key)

    def tearDown(self):
        for key, val in self._saved_env.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val
        self._tmp.cleanup()

    def test_strip_control_and_ansi_and_sanitize_tool_summary(self):
        mmm_orca = _import_orca()
        cleaned = mmm_orca.strip_control_and_ansi("\x1b[31mhi\x1b[0m\x1b]0;evil\x07\r\n\x00ok")
        for bad in ("\x1b", "\x07", "\x00", "\r", "\n"):
            self.assertNotIn(bad, cleaned)
        self.assertIn("hi", cleaned)
        self.assertIn("ok", cleaned)
        read_sum = mmm_orca.sanitize_tool_summary(
            "read", {"path": "/tmp/a/secret.py", "token": "sk-123456"})
        self.assertIn("read", read_sum)
        self.assertIn("secret.py", read_sum)
        self.assertNotIn("sk-123456", read_sum)
        bash_sum = mmm_orca.sanitize_tool_summary(
            "bash", {"command": "echo api_key=SUPER_SECRET_XYZ"})
        self.assertIn("bash", bash_sum)
        self.assertNotIn("SUPER_SECRET_XYZ", bash_sum)
        unk = mmm_orca.sanitize_tool_summary("unknown_tool", {"secret": "TOP_SECRET"})
        self.assertNotIn("TOP_SECRET", unk)

    def test_build_viewer_command_strict_validation(self):
        mmm_orca = _import_orca()
        watch_key = "0123456789abcdef"
        self.assertRegex(watch_key, mmm_orca.WATCH_KEY_RE)
        cmd = mmm_orca.build_viewer_command(
            sys.executable, os.path.join(SCRIPTS_DIR, "mmm_live_view.py"), watch_key)
        self.assertIsInstance(cmd, str)
        self.assertIn("-I -X utf8 -u", cmd)
        self.assertIn("--watch-key " + watch_key, cmd)
        self.assertNotIn("chcp", cmd.lower())
        self.assertNotIn("&&", cmd)
        for bad in ("../evil", "abc & calc", "ABCDEF0123456789", "short"):
            with self.assertRaises(ValueError):
                mmm_orca.build_viewer_command(sys.executable, "mmm_live_view.py", bad)
        for bad_exe in ("C:/Python/python.exe & calc", "py|thon", "py;thon", "py%thon"):
            with self.assertRaises(ValueError):
                mmm_orca.build_viewer_command(bad_exe, "mmm_live_view.py", watch_key)
        for bad_script in ("view&er.py", "view|er.py", "view;er.py", "view%er.py"):
            with self.assertRaises(ValueError):
                mmm_orca.build_viewer_command(sys.executable, bad_script, watch_key)

    def test_find_orca_bin_rejects_relative_and_resolve_ui_mode(self):
        mmm_orca = _import_orca()
        self.assertIsNone(mmm_orca.find_orca_bin(env={"MMM_ORCA_BIN": "./orca.exe"}))
        self.assertEqual(mmm_orca.resolve_ui_mode(cli_flag=None, env={"PYTEST_CURRENT_TEST": "t"}), "off")
        self.assertEqual(mmm_orca.resolve_ui_mode(cli_flag=True, env={"PYTEST_CURRENT_TEST": "t"}), "on")
        self.assertEqual(mmm_orca.resolve_ui_mode(cli_flag=False, env={"MMM_ORCA_UI": "on"}), "off")

    def test_match_worktree_component_boundary(self):
        mmm_orca = _import_orca()
        worktrees = [{"id": "r::D:/proj/app", "path": "D:/proj/app"}]
        self.assertEqual(mmm_orca.match_worktree("D:/proj/app", worktrees)[0], "exact")
        self.assertEqual(mmm_orca.match_worktree("D:/proj/app/src/sub", worktrees)[0], "parent")
        self.assertEqual(mmm_orca.match_worktree("D:/proj/app-2", worktrees)[0], "none")

    def test_single_pane_reuse_across_five_runs(self):
        mmm_orca = _import_orca()
        worktree = os.path.join(self.root, "app")
        os.makedirs(worktree)
        ui_dir = os.path.join(self.root, "ui")
        os.makedirs(ui_dir)
        orca_cmd, log_path, _state = _make_orca(self.root, worktree, mode="ok")
        os.environ["MMM_ORCA_BIN"] = orca_cmd
        os.environ["MMM_ORCA_UI_DIR"] = ui_dir
        os.environ["MMM_ORCA_UI"] = "on"
        run_ids = []
        for i in range(5):
            rid = "run-%d-%s" % (i, uuid.uuid4().hex[:8])
            run_ids.append(rid)
            sess = mmm_orca.OrcaLiveSession(worktree)
            sess.start(
                run_id=rid, role="writer", model="gpt-6.2-sol", source="block_run",
                block="pane-reuse", parent_pid=os.getpid(), isolation_requested=None)
            self.assertTrue(sess.wait_ready(timeout=5), "UI thread not ready for " + rid)
            sess.finish(
                proc_rc=0, cli_rc=0, final_status="ok", reason="normal",
                review_verdict=None, isolation_verified=False)
        self.assertEqual(_terminal_create_count(log_path), 1)
        watch_key = mmm_orca.compute_watch_key(worktree)
        self.assertRegex(watch_key, mmm_orca.WATCH_KEY_RE)
        events_path = os.path.join(ui_dir, "watches", watch_key, "events.jsonl")
        rows = _read_jsonl(events_path)
        started = {r.get("run_id") for r in rows if r.get("event") == "start"}
        done = {r.get("run_id") for r in rows if r.get("event") == "done"}
        self.assertEqual(started, set(run_ids))
        self.assertEqual(done, set(run_ids))

    def test_orca_failure_and_timeout_are_strictly_fail_open(self):
        mmm_orca = _import_orca()
        worktree = os.path.join(self.root, "app")
        os.makedirs(worktree)
        for mode in ("exit1", "badjson", "sleep"):
            ui_dir = os.path.join(self.root, "ui-" + mode)
            os.makedirs(ui_dir)
            orca_cmd, _log, _state = _make_orca(self.root, worktree, mode=mode, name="orca-" + mode)
            os.environ["MMM_ORCA_BIN"] = orca_cmd
            os.environ["MMM_ORCA_UI_DIR"] = ui_dir
            os.environ["MMM_ORCA_UI"] = "on"
            sess = mmm_orca.OrcaLiveSession(worktree)
            started = time.monotonic()
            sess.start(
                run_id="fail-" + mode, role="reviewer", model="gpt-6.2-astra",
                source="standalone_exec", parent_pid=os.getpid())
            sess.finish(proc_rc=0, cli_rc=0, final_status="ok", reason="normal")
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 3.0, "fail-open blocked on mode %s (%.2fs)" % (mode, elapsed))


class TestMmmLiveView(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="mmm-live-view-")
        self.root = self._tmp.name
        self.ui_dir = os.path.join(self.root, "ui")
        os.makedirs(self.ui_dir)

    def tearDown(self):
        self._tmp.cleanup()

    def _once(self, watch_key, timeout=20):
        env = os.environ.copy()
        env["MMM_ORCA_UI_DIR"] = self.ui_dir
        env["PYTHONIOENCODING"] = "utf-8"
        return _run(
            [sys.executable, "-I", "-X", "utf8", os.path.join(SCRIPTS_DIR, "mmm_live_view.py"),
             "--watch-key", watch_key, "--once"],
            cwd=self.root, env=env, timeout=timeout)

    def test_live_view_once_renders_concurrent_runs_and_utf8_and_distinguishes_verdict(self):
        watch_key = "0123456789abcdef"
        path = os.path.join(self.ui_dir, "watches", watch_key, "events.jsonl")
        now = time.time()
        live = {
            "event": "start",
            "run_id": "run_live_1",
            "role": "reviewer",
            "model": "gpt-6.2-astra",
            "source": "standalone_exec",
            "isolation_requested": "pre_exec_guard",
            "parent_pid": os.getpid(),
            "started_at": now,
            "state": "running",
            "title": "实时审查",
            "note": "prefix\x1b]0;pwn\x07suffix",
        }
        done_start = {
            "event": "start",
            "run_id": "run_done_2",
            "role": "reviewer",
            "model": "grok-4.7",
            "source": "block_run",
            "parent_pid": os.getpid(),
            "started_at": now,
            "state": "running",
        }
        done = {
            "event": "done",
            "run_id": "run_done_2",
            "role": "reviewer",
            "model": "grok-4.7",
            "source": "block_run",
            "proc_rc": 0,
            "cli_rc": 0,
            "final_status": "ok",
            "reason": "normal",
            "review_verdict": "PASS",
            "isolation_verified": True,
        }
        payload = b"".join(
            (json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8")
            for row in (live, done_start, done)
        )
        payload += "残".encode("utf-8")[:2]
        _write(path, payload, binary=True)
        proc = self._once(watch_key)
        self.assertEqual(proc.returncode, 0, _show(proc))
        text = proc.stdout or ""
        for token in ("gpt-6.2-astra", "grok-4.7", "PASS", "block_run", "standalone_exec", "实时审查", "run_live_1"):
            self.assertIn(token, text, _show(proc))
        self.assertNotIn("\x1b]0;pwn\x07", text)
        live_lines = [ln for ln in text.splitlines() if "run_live_1" in ln or "gpt-6.2-astra" in ln]
        self.assertTrue(live_lines, _show(proc))
        for ln in live_lines:
            self.assertNotIn("PASS", ln)
            self.assertNotIn("已验证", ln)

    def test_live_view_invalid_watch_key_rejected(self):
        proc = self._once("../bad")
        self.assertNotEqual(proc.returncode, 0, _show(proc))

    def test_live_view_dead_parent_marked_interrupted(self):
        watch_key = "abcdef0123456789"
        path = os.path.join(self.ui_dir, "watches", watch_key, "events.jsonl")
        row = {
            "event": "start",
            "run_id": "run_dead",
            "role": "reviewer",
            "model": "gpt-6.2-astra",
            "source": "standalone_exec",
            "parent_pid": 99999999,
            "started_at": time.time() - 120,
            "state": "running",
        }
        _write(path, json.dumps(row, ensure_ascii=False) + "\n")
        proc = self._once(watch_key)
        self.assertEqual(proc.returncode, 0, _show(proc))
        text = proc.stdout or ""
        self.assertTrue(("INTERRUPTED" in text) or ("中断" in text), _show(proc))
        self.assertNotIn("PASS", text)


class TestEndToEndOrcaIntegration(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="mmm-orca-e2e-")
        self.root = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def _base_env(self, pi_cmd):
        env = os.environ.copy()
        _apply_fake_home(env, self.root)
        env["MMM_PI_BIN"] = pi_cmd
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env.pop("MMM_COORD_OWNER", None)
        return env

    def test_exec_orca_ui_equivalence_and_zero_secret_leak(self):
        plain = os.path.join(self.root, "plain")
        os.makedirs(plain)
        _write(os.path.join(plain, "notes.txt"), "notes\n")
        prompt = os.path.join(self.root, "PROMPT.md")
        _write(prompt, "Review and answer.\n")
        pi_cmd = _make_pi(self.root, "pass_secret")
        good_cmd, good_log, _st = _make_orca(self.root, plain, mode="ok", name="orca-good")
        bad_cmd, bad_log, _st2 = _make_orca(self.root, plain, mode="exit1", name="orca-bad")
        ui_dir = os.path.join(self.root, "ui")
        os.makedirs(ui_dir)
        outs = []
        audits = []
        for label, flag, orca in (
            ("off", "--no-orca-ui", None),
            ("on", "--orca-ui", good_cmd),
            ("bad", "--orca-ui", bad_cmd),
        ):
            case = os.path.join(self.root, "case-" + label)
            os.makedirs(case)
            out = os.path.join(case, "out.md")
            audit = os.path.join(case, "audit.jsonl")
            env = self._base_env(pi_cmd)
            env["MMM_ORCA_UI_DIR"] = ui_dir
            if orca:
                env["MMM_ORCA_BIN"] = orca
            else:
                env["MMM_ORCA_BIN"] = good_cmd
            before = os.path.getsize(good_log) if os.path.isfile(good_log) else 0
            proc = _run(
                [sys.executable, "-X", "utf8", "-I", MMM_BLOCK_PATH, "exec",
                 "--role", "reviewer", "--model", "gpt-6.2-astra",
                 "--cwd", plain, "--prompt-file", prompt,
                 "--out", out, "--audit-log", audit, "--minutes", "1", flag],
                cwd=plain, env=env, timeout=40)
            self.assertEqual(proc.returncode, 0, label + "\n" + _show(proc))
            if label == "off":
                self.assertEqual(os.path.getsize(good_log) if os.path.isfile(good_log) else 0, before)
            with open(out, encoding="utf-8") as fh:
                outs.append(fh.read())
            rows = _read_jsonl(audit)
            exits = [r for r in rows if r.get("event") == "exit"]
            self.assertTrue(exits, label)
            self.assertIs(exits[-1].get("isolation_verified"), True, label)
            audits.append(exits[-1])
        self.assertEqual(outs[0], outs[1])
        self.assertEqual(outs[1], outs[2])
        self.assertIn("VERDICT: PASS", outs[0])
        ui_blob = _walk_text(ui_dir)
        self.assertNotIn(SECRET, ui_blob)
        self.assertNotIn("nonce=", ui_blob)
        self.assertNotIn("sha256=", ui_blob)

        dry_ui = os.path.join(self.root, "ui-dry")
        os.makedirs(dry_ui)
        dry_cmd, dry_log, _st3 = _make_orca(self.root, plain, mode="ok", name="orca-dry")
        env = self._base_env(pi_cmd)
        env["MMM_ORCA_UI_DIR"] = dry_ui
        env["MMM_ORCA_BIN"] = dry_cmd
        dry_out = os.path.join(self.root, "dry-out.md")
        proc = _run(
            [sys.executable, "-X", "utf8", "-I", MMM_BLOCK_PATH, "exec",
             "--role", "reviewer", "--model", "gpt-6.2-astra",
             "--cwd", plain, "--prompt-file", prompt,
             "--out", dry_out, "--dry-run", "--orca-ui"],
            cwd=plain, env=env, timeout=30)
        self.assertEqual(proc.returncode, 0, _show(proc))
        self.assertFalse(os.path.isfile(dry_log), "dry-run invoked fake orca")
        self.assertEqual(_file_count(dry_ui), 0)

    def test_run_cli_accepts_orca_flags_and_dry_run_clean(self):
        repo = os.path.join(self.root, "repo")
        coord = os.path.join(self.root, "coord")
        os.makedirs(repo)
        os.makedirs(coord)
        _git(repo, "init", "-b", "main")
        _git(repo, "config", "user.name", "mmm-test")
        _git(repo, "config", "user.email", "mmm-test@example.com")
        hooks = os.path.join(self.root, "hooks")
        os.makedirs(hooks)
        _git(repo, "config", "core.hooksPath", hooks)
        _write(os.path.join(repo, "README.md"), "init\n")
        _git(repo, "add", "README.md")
        _git(repo, "commit", "-m", "init")
        _git(repo, "branch", "integration")
        _git(repo, "config", "mmm.coordDir", coord.replace("\\", "/"))
        _write(os.path.join(coord, "project.json"), json.dumps({
            "gate_commands": [[sys.executable, "-c", "import sys; sys.exit(0)"]],
            "test_globs": ["tests/**/*.py"],
            "clone_dirs": [],
            "protected_path_regex": r"(^|/)(\.env$|secrets/)",
            "wt_root": os.path.join(self.root, "wt"),
        }) + "\n")
        sha0 = _git(repo, "rev-parse", "HEAD")
        _write(os.path.join(coord, "baseline.json"), json.dumps({
            "sha": sha0, "collected": 0, "xfail_max": 0, "skipped_max": 0,
            "vitest_files_min": 0, "vitest_tests_min": 0,
        }) + "\n")
        pi_cmd = _make_pi(self.root, "sleep30")
        env = self._base_env(pi_cmd)
        env["MMM_COORD_OWNER"] = "test-coord"
        ui_dir = os.path.join(self.root, "ui-run")
        os.makedirs(ui_dir)
        orca_cmd, orca_log, _st = _make_orca(self.root, repo, mode="ok", name="orca-run")
        env["MMM_ORCA_UI_DIR"] = ui_dir
        env["MMM_ORCA_BIN"] = orca_cmd

        def mmm(args, timeout=90, extra_env=None):
            call_env = dict(env)
            if extra_env:
                call_env.update(extra_env)
            return _run(
                [sys.executable, "-X", "utf8", "-I", MMM_BLOCK_PATH, *args],
                cwd=repo, env=call_env, timeout=timeout)

        self.assertEqual(mmm(["lock", "test-coord"]).returncode, 0)
        block = "orca-dry"
        # Isolate `new` lifecycle sync so this test strictly verifies `run --dry-run`
        # never invokes Orca even when Orca Desktop is running on the host.
        self.assertEqual(
            mmm(["new", block, "--risk", "normal", "--no-clone-deps"], extra_env={"MMM_ORCA_UI": "off"}).returncode,
            0,
        )
        self.assertEqual(mmm(["no-tdd", block, "--reason", "audit exemption for harness"]).returncode, 0)
        prompt = os.path.join(coord, "blocks", block, "PROMPT.md")
        _write(prompt, "Write the docs change.\n")
        for flag in ("--orca-ui", "--no-orca-ui"):
            before_files = _file_count(ui_dir)
            before_log = os.path.getsize(orca_log) if os.path.isfile(orca_log) else 0
            proc = mmm([
                "run", block, "--role", "writer", "--model", "gpt-6.2-sol",
                "--prompt-file", prompt, "--dry-run", flag,
            ])
            self.assertEqual(proc.returncode, 0, flag + "\n" + _show(proc))
            self.assertEqual(_file_count(ui_dir), before_files)
            self.assertEqual(os.path.getsize(orca_log) if os.path.isfile(orca_log) else 0, before_log)
        self.assertFalse(os.path.isfile(orca_log))


class TestArbitrationF1ToF7(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="mmm-arb-f1f7-")
        self.root = self._tmp.name
        self._saved_env = {}
        for key in ("MMM_ORCA_BIN", "MMM_ORCA_UI_DIR", "MMM_ORCA_UI", "MMM_PI_BIN"):
            self._saved_env[key] = os.environ.get(key)

    def tearDown(self):
        for key, val in self._saved_env.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val
        self._tmp.cleanup()

    def test_f1_auto_discovery_rejects_cmd_and_checks_batch_path(self):
        mmm_orca = _import_orca()
        fake_path = os.path.join(self.root, "fake-bin")
        empty_dir = os.path.join(self.root, "empty-local")
        os.makedirs(fake_path)
        os.makedirs(empty_dir)
        _write(os.path.join(fake_path, "orca.exe.cmd"), "@echo off\r\n")
        _write(os.path.join(fake_path, "orca.cmd"), "@echo off\r\n")
        env = {
            "PATH": fake_path,
            "LOCALAPPDATA": empty_dir,
            "PATHEXT": ".COM;.EXE;.BAT;.CMD",
        }
        old_cwd = os.getcwd()
        try:
            os.chdir(empty_dir)
            found = mmm_orca.find_orca_bin(env=env)
        finally:
            os.chdir(old_cwd)
        self.assertIsNone(found)
        if os.name == "nt":
            self.assertIs(mmm_orca._args_safe_for_bin(r"C:\a&b\orca.cmd", ["status"]), False)

    def test_f2_guard_paths_and_matched_worktree_overlap_blocked(self):
        mmm_orca = _import_orca()
        ui_dir = os.path.join(self.root, "ui")
        sub_in_ui = os.path.join(ui_dir, "out")
        os.makedirs(sub_in_ui)
        wt = os.path.join(self.root, "wt")
        os.makedirs(wt)
        os.environ["MMM_ORCA_UI_DIR"] = ui_dir
        os.environ["MMM_ORCA_UI"] = "on"
        os.environ.pop("MMM_ORCA_BIN", None)

        sess = mmm_orca.OrcaLiveSession(wt, guard_paths=[sub_in_ui])
        started = sess.start(run_id="f2-a", role="writer", model="gpt-6.2-sol")
        self.assertFalse(started)
        leaked = []
        for dirpath, _dirs, files in os.walk(ui_dir):
            if "events.jsonl" in files:
                leaked.append(os.path.join(dirpath, "events.jsonl"))
        self.assertEqual(leaked, [], "ui_dir must not receive events.jsonl: %s" % leaked)

        wt_child = os.path.join(self.root, "child")
        os.makedirs(wt_child)
        orca_cmd, log_path, _state = _make_orca(self.root, self.root, mode="ok", name="orca-f2")
        os.environ["MMM_ORCA_BIN"] = orca_cmd
        sess2 = mmm_orca.OrcaLiveSession(wt_child)
        sess2.start(run_id="f2-b", role="writer", model="gpt-6.2-sol")
        sess2.wait_ready(timeout=5)
        sess2.finish(proc_rc=0, cli_rc=0, final_status="ok", reason="normal")
        self.assertEqual(_terminal_create_count(log_path), 0)

    def test_f3_basename_blocks_guard_canary_and_sk_prefix(self):
        mmm_orca = _import_orca()
        self.assertEqual(
            mmm_orca.sanitize_tool_summary("read", {"path": "x/MMM_RO_GUARD_ACTIVE"}),
            "read:<file>",
        )
        self.assertEqual(
            mmm_orca.sanitize_tool_summary("read", {"path": "x/sk-ab_cd"}),
            "read:<file>",
        )

    def test_f4_thinking_suppressed_after_boundary_violation(self):
        if SCRIPTS_DIR not in sys.path:
            sys.path.insert(0, SCRIPTS_DIR)
        import mmm_v2

        tmp_dir = os.path.join(self.root, "wd-cwd")
        os.makedirs(tmp_dir)
        log_path = os.path.join(self.root, "stream.jsonl")
        _write(
            log_path,
            json.dumps({"type": "tool_execution_start", "toolName": "read", "args": {"path": "C:/Windows/win.ini"}}, ensure_ascii=False)
            + "\n"
            + json.dumps({"type": "thinking_delta", "delta": "more thoughts"}, ensure_ascii=False)
            + "\n",
        )
        wd = mmm_v2.StreamWatchdogState(time.time())
        seen = []
        wd.poll_file(
            log_path, time.time(), runner_kind="pi", cwd=tmp_dir,
            allowed_roots=[tmp_dir],
            on_event=lambda kind, **kw: seen.append(kind),
        )
        self.assertTrue(wd.boundary_violation)
        self.assertNotIn("thinking", seen)
        self.assertEqual(seen, [])

    def test_f5_exec_terminate_failed_aborts_and_forbids_out_and_done(self):
        plain = os.path.join(self.root, "plain")
        os.makedirs(plain)
        _write(os.path.join(plain, "notes.txt"), "notes\n")
        prompt = os.path.join(self.root, "PROMPT.md")
        _write(prompt, "Review and answer.\n")
        case = os.path.join(self.root, "case-f5")
        os.makedirs(case)
        out = os.path.join(case, "out.md")
        audit = os.path.join(case, "audit.jsonl")
        ui_dir = os.path.join(self.root, "ui")
        os.makedirs(ui_dir)
        pi_cmd = _make_pi(self.root, "pass_secret")
        orca_cmd, _log_path, _state = _make_orca(self.root, plain, mode="ok", name="orca-f5")
        wrapper = os.path.join(self.root, "f5-wrapper.py")
        _write(wrapper, textwrap.dedent(r'''
            # -*- coding: utf-8 -*-
            import importlib.machinery
            import importlib.util
            import os
            import sys

            block_path = os.environ["MMM_BLOCK_PATH"]
            loader = importlib.machinery.SourceFileLoader("mmm_block_f5", block_path)
            spec = importlib.util.spec_from_loader(loader.name, loader)
            mod = importlib.util.module_from_spec(spec)
            sys.modules[loader.name] = mod
            loader.exec_module(mod)

            def _stub(pgid, canary_tok=None, proc=None, grace=0.15, wait_dead=3.0, strict=True, use_project_cfg=True):
                if proc is not None:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                    try:
                        proc.wait()
                    except Exception:
                        pass
                return False

            mod._terminate_spawn_and_verify = _stub
            try:
                mod.cmd_exec(sys.argv[1:])
            except SystemExit as exc:
                code = exc.code
                if code is None:
                    raise SystemExit(0)
                if isinstance(code, int):
                    raise SystemExit(code)
                raise SystemExit(1)
        ''').lstrip())
        env = os.environ.copy()
        _apply_fake_home(env, self.root)
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["MMM_BLOCK_PATH"] = MMM_BLOCK_PATH
        env["MMM_PI_BIN"] = pi_cmd
        env["MMM_ORCA_BIN"] = orca_cmd
        env["MMM_ORCA_UI_DIR"] = ui_dir
        env["MMM_ORCA_UI"] = "on"
        env.pop("MMM_COORD_OWNER", None)
        proc = _run(
            [sys.executable, "-X", "utf8", "-I", wrapper,
             "--role", "reviewer", "--model", "gpt-6.2-astra",
             "--cwd", plain, "--prompt-file", prompt,
             "--out", out, "--audit-log", audit, "--orca-ui"],
            cwd=plain, env=env, timeout=40)
        self.assertNotEqual(proc.returncode, 0, _show(proc))
        exits = [r for r in _read_jsonl(audit) if r.get("event") == "exit"]
        self.assertTrue(exits, "missing exit audit\n" + _show(proc))
        self.assertEqual(exits[-1].get("reason"), "terminate_failed", _show(proc))
        self.assertEqual(exits[-1].get("final_status"), "error", _show(proc))
        self.assertFalse(os.path.isfile(out), "out must not be published after terminate_failed")
        ui_rows = []
        for dirpath, _dirs, files in os.walk(ui_dir):
            if "events.jsonl" in files:
                ui_rows.extend(_read_jsonl(os.path.join(dirpath, "events.jsonl")))
        ui_events = [r.get("event") for r in ui_rows]
        self.assertIn("aborted", ui_events, "events.jsonl missing aborted: %s" % ui_rows)
        self.assertNotIn("done", ui_events, "events.jsonl must not contain done: %s" % ui_rows)

    def test_f6_rebind_watch_dir_failure_skips_terminal_create(self):
        mmm_orca = _import_orca()
        wt_parent = os.path.join(self.root, "parent")
        wt_sub = os.path.join(wt_parent, "sub")
        os.makedirs(wt_sub)
        ui_dir = os.path.join(self.root, "ui")
        os.makedirs(ui_dir)
        orca_cmd, log_path, _state = _make_orca(self.root, wt_parent, mode="ok", name="orca-f6")
        os.environ["MMM_ORCA_BIN"] = orca_cmd
        os.environ["MMM_ORCA_UI_DIR"] = ui_dir
        os.environ["MMM_ORCA_UI"] = "on"
        orig_watch_dir = mmm_orca._watch_dir
        parent_key = mmm_orca.compute_watch_key(wt_parent)

        def _patched_watch_dir(watch_key, env=None, business_path=None):
            if str(watch_key) == parent_key:
                return None
            return orig_watch_dir(watch_key, env=env, business_path=business_path)

        mmm_orca._watch_dir = _patched_watch_dir
        try:
            sess = mmm_orca.OrcaLiveSession(wt_sub)
            sess.start(run_id="f6-rebind", role="writer", model="gpt-6.2-sol")
            sess.wait_ready(timeout=5)
            sess.finish(proc_rc=0, cli_rc=0, final_status="ok", reason="normal")
        finally:
            mmm_orca._watch_dir = orig_watch_dir
        self.assertEqual(_terminal_create_count(log_path), 0)

    def test_f7_done_is_strictly_last_event_under_slow_writer(self):
        mmm_orca = _import_orca()
        wt = os.path.join(self.root, "wt")
        ui_dir = os.path.join(self.root, "ui")
        os.makedirs(wt)
        os.makedirs(ui_dir)
        os.environ["MMM_ORCA_UI_DIR"] = ui_dir
        os.environ["MMM_ORCA_UI"] = "on"
        os.environ["MMM_ORCA_BIN"] = os.path.join(self.root, "missing-orca.exe")
        orig_append = mmm_orca._append_jsonl_safe

        def _slow_append(path, record):
            ev = record.get("event") if isinstance(record, dict) else None
            if ev in ("tool_start", "progress"):
                time.sleep(0.05)
            return orig_append(path, record)

        mmm_orca._append_jsonl_safe = _slow_append
        try:
            sess = mmm_orca.OrcaLiveSession(wt)
            sess.start(run_id="f7-order", role="writer", model="gpt-6.2-sol")
            for i in range(20):
                sess.on_stream_event("progress", note="step-%d" % i)
            sess.finish(proc_rc=0, cli_rc=0, final_status="ok", reason="normal")
            time.sleep(0.3)
            watch_key = mmm_orca.compute_watch_key(wt)
            events_path = os.path.join(ui_dir, "watches", watch_key, "events.jsonl")
            rows = [r for r in _read_jsonl(events_path) if r.get("run_id") == "f7-order"]
            self.assertTrue(rows, "missing f7-order events at %s" % events_path)
            self.assertEqual(rows[-1].get("event"), "done", rows)
        finally:
            mmm_orca._append_jsonl_safe = orig_append


if __name__ == "__main__":
    unittest.main()
