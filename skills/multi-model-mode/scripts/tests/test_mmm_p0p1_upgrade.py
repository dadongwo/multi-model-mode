# -*- coding: utf-8 -*-
"""TDD regression suite for the /multi-model-mode P0 + P1 upgrade.

Everything here runs inside tempfile git repos / coord dirs with a fake `pi`
stub (same style as test_mmm_block.py).  No network, no real model, nothing
outside the temp dirs is touched.

These cases describe behavior that is NOT implemented yet.  A few guard-rail
cases (default-off behavior, positive controls) are expected to be green
already; the rest must fail with real assertion failures, never with syntax /
import / NameError problems.
"""
import contextlib
import hashlib
import inspect
import itertools
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

SCRIPTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)
import mmm_v2  # noqa: E402  (pure stdlib helper module shipped with the skill)

MMM_BLOCK_PATH = os.path.join(SCRIPTS_DIR, "mmm-block")
AUTHOR = "Tester <t@example.com>"
GUARD_MSG = "MMM_RO_GUARD blocked path outside allowed roots: %s"

_COUNTER = itertools.count(1)


# --------------------------------------------------------------------------
# generic helpers
# --------------------------------------------------------------------------
def _show(proc):
    return "rc=%s\nSTDOUT:\n%s\nSTDERR:\n%s" % (proc.returncode, proc.stdout or "", proc.stderr or "")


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


def _write(path, text):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def _read(path):
    with open(path, encoding="utf-8", errors="replace") as fh:
        return fh.read()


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


def _read_events(coord):
    path = os.path.join(coord, "events.jsonl")
    rows = []
    if not os.path.isfile(path):
        return rows
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def _worktree(repo, branch):
    proc = _run(["git", "worktree", "list", "--porcelain"], cwd=repo, timeout=30)
    if proc.returncode != 0:
        raise AssertionError(_show(proc))
    cur = None
    for line in (proc.stdout or "").splitlines():
        if line.startswith("worktree "):
            cur = line[len("worktree "):]
        elif line == "branch refs/heads/" + branch:
            return cur
    raise AssertionError("no worktree for %s\n%s" % (branch, proc.stdout))


# --------------------------------------------------------------------------
# fake pi stub (superset of test_mmm_block._STUB_PY)
# --------------------------------------------------------------------------
_STUB_PY = r'''# -*- coding: utf-8 -*-
import hashlib, json, os, sys, time
mode = open(r"__MMM_SCENARIO__", encoding="utf-8").read().strip()
CAP = r"__MMM_CAPTURE__"

def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()

def say(text):
    emit({"type": "message", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}})
    emit({"type": "agent_end", "stopReason": "stop"})

def capture():
    prompt = ""
    if "-p" in sys.argv:
        i = sys.argv.index("-p")
        if i + 1 < len(sys.argv):
            arg = sys.argv[i + 1]
            path = arg[1:] if arg.startswith("@") else arg
            if os.path.isfile(path):
                prompt = open(path, encoding="utf-8", errors="replace").read()
    rec = {"argv": sys.argv[1:], "cwd": os.getcwd(), "cwd_listing": sorted(os.listdir(os.getcwd())),
           "prompt": prompt, "mode": mode}
    os.makedirs(CAP, exist_ok=True)
    with open(os.path.join(CAP, "cap-%020d.json" % time.time_ns()), "w", encoding="utf-8") as fh:
        json.dump(rec, fh, ensure_ascii=False)

capture()

if "-e" in sys.argv and os.environ.get("MMM_RO_GUARD_NONCE") and mode != "no_guard_canary":
    nonce = os.environ.get("MMM_RO_GUARD_NONCE")
    sha = ""
    idx = sys.argv.index("-e")
    if idx + 1 < len(sys.argv) and os.path.isfile(sys.argv[idx + 1]):
        sha = hashlib.sha256(open(sys.argv[idx + 1], "rb").read()).hexdigest()
    sys.stderr.write("MMM_RO_GUARD_ACTIVE nonce=%s sha256=%s search=0\n" % (nonce, sha))
    sys.stderr.flush()

PASS = "Independent review of the candidate.\nVERDICT: PASS\nNo blocking defect remains.\n"
FAIL_OK = (
    "BLOCKING\n"
    "invariant: add(a,b) must equal a+b\n"
    "path: src/app.py:1 when add(1, 2) is called\n"
    "impact: callers persist a wrong total\n"
    "VERDICT: FAIL\n"
)
FAIL_BAD = "VERDICT: FAIL\nlooks wrong\n"
ARBITRATION = (
    "ARBITRATION: OVERTURN\n"
    "The earlier FAIL finding at src/app.py:1 was independently re-checked and found to be a false positive; "
    "overturning the disputed finding so this SHA may proceed.\n"
)

if mode == "pass":
    say(PASS); sys.exit(0)
if mode == "fail_valid":
    say(FAIL_OK); sys.exit(0)
if mode == "fail_invalid":
    say(FAIL_BAD); sys.exit(0)
if mode == "arbitration":
    say(ARBITRATION); sys.exit(0)
if mode == "network":
    emit({"type": "auto_retry_end", "finalError": "Connection error."})
    sys.exit(0)
if mode == "tw_noop":
    say("Inspected the worktree; nothing needed to change."); sys.exit(0)
if mode == "tw_write":
    os.makedirs("tests", exist_ok=True)
    with open(os.path.join("tests", "test_tw_new.py"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write("def test_new_behavior():\n    assert 1 + 1 == 3\n")
    say("Wrote tests/test_tw_new.py"); sys.exit(0)
if mode == "tw_modify":
    with open(os.path.join("tests", "test_tw_dirty.py"), "a", encoding="utf-8", newline="\n") as fh:
        fh.write("# modified by the fake test-writer\n")
    say("Updated tests/test_tw_dirty.py"); sys.exit(0)
if mode.startswith("probe="):
    spec = json.loads(mode[len("probe="):])
    for i, call in enumerate(spec["calls"]):
        cid = "call-%d" % i
        emit({"type": "tool_execution_start", "toolCallId": cid, "toolName": call["tool"], "args": call["args"]})
        if call.get("delay"):
            time.sleep(float(call["delay"]))
        if not call.get("no_end"):
            err = bool(call["is_error"])
            emit({"type": "tool_execution_end", "toolCallId": cid, "toolName": call["tool"], "isError": err,
                  "result": {"content": [{"type": "text", "text": call["msg"]}], "isError": err}})
    say(PASS); sys.exit(0)
if mode == "no_guard_canary":
    say(PASS); sys.exit(0)
sys.stderr.write("unknown scenario " + mode + "\n")
sys.exit(2)
'''


def _make_stub(root, scenario_path, capture_dir):
    stub = os.path.join(root, "stub.py")
    body = (_STUB_PY
            .replace("__MMM_SCENARIO__", scenario_path.replace("\\", "\\\\"))
            .replace("__MMM_CAPTURE__", capture_dir.replace("\\", "\\\\")))
    _write(stub, body)
    cmd = '@echo off\r\nset PYTHONUNBUFFERED=1\r\n"%s" -X utf8 -I "%s" %%*\r\nexit /b %%ERRORLEVEL%%\r\n' % (
        sys.executable, stub)
    pi_cmd = os.path.join(root, "pi-stub.cmd")
    _write(pi_cmd, cmd)
    return pi_cmd


def probe_scenario(*calls):
    return "probe=" + json.dumps({"calls": list(calls)}, separators=(",", ":"))


def probe_call(tool, args, is_error=True, msg=None, no_end=False, delay=0):
    if msg is None:
        msg = (GUARD_MSG % (args.get("path", ".."))) if is_error else "listing returned normally"
    return {"tool": tool, "args": args, "is_error": is_error, "msg": msg, "no_end": no_end, "delay": delay}


# --------------------------------------------------------------------------
# repo fixture (isolated temp git repo + coord dir + fake pi)
# --------------------------------------------------------------------------
class P01Fixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="mmm-p01-")
        root = cls._tmp.name
        cls.repo = os.path.join(root, "repo")
        cls.coord = os.path.join(root, "coord")
        cls.wt_root = os.path.join(root, "wt")
        cls.capture_dir = os.path.join(root, "capture")
        os.makedirs(cls.repo)
        os.makedirs(cls.coord)
        _git(cls.repo, "init", "-b", "main")
        _git(cls.repo, "config", "user.name", "mmm-test")
        _git(cls.repo, "config", "user.email", "mmm-test@example.com")
        hooks = os.path.join(root, "empty-hooks")
        os.makedirs(hooks)
        _git(cls.repo, "config", "core.hooksPath", hooks)
        _write(os.path.join(cls.repo, "README.md"), "init\n")
        _git(cls.repo, "add", "README.md")
        _git(cls.repo, "commit", "-m", "init")
        cls.init_sha = _git(cls.repo, "rev-parse", "HEAD")
        _git(cls.repo, "branch", "integration")
        _git(cls.repo, "config", "mmm.coordDir", cls.coord.replace("\\", "/"))
        gate = [sys.executable, "-c", "import sys; sys.exit(0)"]
        _write(os.path.join(cls.coord, "project.json"), json.dumps({
            "gate_commands": [gate],
            "test_globs": ["tests/**/*.py"],
            "clone_dirs": [],
            "protected_path_regex": r"(^|/)(\.env$|secrets/)",
            "wt_root": cls.wt_root,
        }, ensure_ascii=False, indent=2) + "\n")
        _write(os.path.join(cls.coord, "baseline.json"), json.dumps({
            "sha": cls.init_sha, "collected": 0, "xfail_max": 0, "skipped_max": 0,
            "vitest_files_min": 0, "vitest_tests_min": 0,
        }) + "\n")
        cls.scenario = os.path.join(root, "scenario.txt")
        _write(cls.scenario, "pass\n")
        cls.pi_cmd = _make_stub(root, cls.scenario, cls.capture_dir)
        cls.env = os.environ.copy()
        _apply_fake_home(cls.env, root)
        cls.env["MMM_COORD_OWNER"] = "test-coord"
        cls.env["MMM_PI_BIN"] = cls.pi_cmd
        cls.env["GIT_TERMINAL_PROMPT"] = "0"
        cls.env["PYTHONUNBUFFERED"] = "1"
        cls.env.pop("MMM_UNAVAILABLE_FAMILIES", None)
        proc = cls._mmm(["lock", "test-coord"], timeout=60)
        if proc.returncode != 0:
            raise AssertionError("lock failed\n" + _show(proc))

    @classmethod
    def tearDownClass(cls):
        proc = _run(["git", "worktree", "list", "--porcelain"], cwd=cls.repo, timeout=30)
        cur = None
        for line in (proc.stdout or "").splitlines():
            if line.startswith("worktree "):
                cur = line[len("worktree "):]
            elif line.startswith("branch ") and cur and os.path.abspath(cur) != os.path.abspath(cls.repo):
                _run(["git", "worktree", "remove", "--force", cur], cwd=cls.repo, timeout=60)
        _rmtree(cls._tmp.name)
        try:
            cls._tmp.cleanup()
        except Exception:
            pass

    # ---- command helpers -------------------------------------------------
    @classmethod
    def _mmm(cls, args, timeout=180, env=None):
        merged = dict(cls.env)
        if env:
            merged.update(env)
        return _run([sys.executable, "-X", "utf8", "-I", MMM_BLOCK_PATH, *args],
                    cwd=cls.repo, env=merged, timeout=timeout)

    def mmm(self, args, timeout=180, env=None):
        return self._mmm(args, timeout=timeout, env=env)

    def set_scenario(self, name):
        _write(self.scenario, name + "\n")

    def bd(self, block):
        return os.path.join(self.coord, "blocks", block)

    def new_block(self, name, risk="normal"):
        proc = self.mmm(["new", name, "--risk", risk, "--no-clone-deps"])
        self.assertEqual(proc.returncode, 0, _show(proc))
        wt = _worktree(self.repo, name)
        _write(os.path.join(self.bd(name), "allowed.txt"), "README.md\nsrc/*\ntests/*\n*\n")
        return wt

    def no_tdd(self, block, high=False):
        args = ["no-tdd", block, "--reason", "audit exemption for harness"]
        if high:
            args.append("--approved-direction")
        proc = self.mmm(args)
        self.assertEqual(proc.returncode, 0, _show(proc))

    def note_writer(self, block, model="gemini-4-neon"):
        proc = self.mmm(["note", block, "writer_model=" + model])
        self.assertEqual(proc.returncode, 0, _show(proc))

    def mutate(self, wt, rel, text):
        path = os.path.join(wt, rel.replace("/", os.sep))
        _write(path, text)
        return path

    def commit(self, block, msg="edit"):
        return self.mmm(["commit", block, "--coordinator-direct", "-m", msg, "--author", AUTHOR])

    def head(self, wt):
        return _git(wt, "rev-parse", "HEAD")

    def gate(self, block, sha):
        return self.mmm(["gate", block, sha, "--timeout", "120"], timeout=180)

    def ready(self, block, risk="normal", writer="gemini-4-neon",
              rel="src/mod.py", text="VALUE = 1\n"):
        """Block with a gated commit by a gemini (coordinator-direct) writer."""
        wt = self.new_block(block, risk=risk)
        self.no_tdd(block, high=(risk == "high"))
        self.note_writer(block, writer)
        self.mutate(wt, rel, text)
        committed = self.commit(block, "impl " + block)
        self.assertEqual(committed.returncode, 0, _show(committed))
        sha = self.head(wt)
        gated = self.gate(block, sha)
        self.assertEqual(gated.returncode, 0, _show(gated))
        return wt, sha

    def advance(self, block, wt, rel, text):
        """Add one more gated commit on an existing block."""
        self.mutate(wt, rel, text)
        committed = self.commit(block, "more " + block)
        self.assertEqual(committed.returncode, 0, _show(committed))
        sha = self.head(wt)
        gated = self.gate(block, sha)
        self.assertEqual(gated.returncode, 0, _show(gated))
        return sha

    def run_role(self, block, role, model, scenario, extra=None, timeout=90, out=None):
        self.set_scenario(scenario)
        bd = self.bd(block)
        prompt = os.path.join(bd, "PROMPT.md")
        if not os.path.isfile(prompt):
            _write(prompt, "Review the current HEAD and answer with a verdict.\n")
        if out is None:
            out = os.path.join(bd, "out-%s-%d.md" % (role, next(_COUNTER)))
        args = ["run", block, "--role", role, "--model", model,
                "--prompt-file", prompt, "--out", out]
        if extra:
            args.extend(extra)
        return self.mmm(args, timeout=timeout), out

    def events(self, block=None, kind=None):
        rows = _read_events(self.coord)
        if block is not None:
            rows = [r for r in rows if r.get("block") == block]
        if kind is not None:
            rows = [r for r in rows if r.get("event") == kind]
        return rows

    def last_exit(self, block):
        exits = self.events(block, "exit")
        self.assertTrue(exits, "missing exit event for %s" % block)
        return exits[-1]

    def review_pass(self, block, sha, out, model="gpt-6.2-astra"):
        return self.mmm(["review-pass", block, sha, "--model", model, "--file", out])

    def captures(self):
        if not os.path.isdir(self.capture_dir):
            return []
        rows = []
        for name in sorted(os.listdir(self.capture_dir)):
            with open(os.path.join(self.capture_dir, name), encoding="utf-8") as fh:
                rows.append(json.load(fh))
        return rows

    def latest_capture(self):
        caps = self.captures()
        self.assertTrue(caps, "fake pi was never invoked")
        return caps[-1]

    @contextlib.contextmanager
    def project_patch(self, **kw):
        path = os.path.join(self.coord, "project.json")
        orig = _read(path)
        cfg = json.loads(orig)
        cfg.update(kw)
        _write(path, json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")
        try:
            yield
        finally:
            _write(path, orig)

    def append_events(self, rows):
        path = os.path.join(self.coord, "events.jsonl")
        with open(path, "a", encoding="utf-8", newline="\n") as fh:
            for row in rows:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    def events_bytes(self):
        with open(os.path.join(self.coord, "events.jsonl"), "rb") as fh:
            return fh.read()


# ==========================================================================
# P0-1  parse_review_verdict_detail / parse_review_verdict
# ==========================================================================
class TestReviewVerdictParsing(unittest.TestCase):
    def detail(self, text):
        fn = getattr(mmm_v2, "parse_review_verdict_detail", None)
        if fn is None:
            self.fail("mmm_v2.parse_review_verdict_detail is not implemented yet")
        res = fn(text)
        self.assertIsInstance(res, dict, res)
        for key in ("verdict", "raw_verdict", "invalid_reason", "evidence_grade", "file_line_refs"):
            self.assertIn(key, res, "missing key %r in %r" % (key, res))
        self.assertIsInstance(res["file_line_refs"], list)
        return res

    def assert_fail(self, text, grade=None, ref_hint=None):
        res = self.detail(text)
        self.assertEqual(res["verdict"], "FAIL", res)
        self.assertEqual(res["raw_verdict"], "FAIL", res)
        self.assertIsNone(res["invalid_reason"], res)
        if grade is not None:
            self.assertEqual(res["evidence_grade"], grade, res)
        self.assertTrue(res["file_line_refs"], res)
        if ref_hint:
            self.assertTrue(any(ref_hint in r for r in res["file_line_refs"]), res)
        self.assertEqual(mmm_v2.parse_review_verdict(text), "FAIL")
        return res

    def assert_invalid(self, text, reason):
        res = self.detail(text)
        self.assertEqual(res["verdict"], "INVALID", res)
        self.assertEqual(res["raw_verdict"], "FAIL", res)
        self.assertEqual(res["invalid_reason"], reason, res)
        self.assertEqual(mmm_v2.parse_review_verdict(text), "INVALID")
        return res

    # ---- must be FAIL ----------------------------------------------------
    def test_natural_english_defect_report_is_fail_structural(self):
        text = (
            "Review of the session cache.\n\n"
            "The handler returns the cached object even after the tenant id changes, "
            "so one tenant can read another tenant's data.\n"
            "Observed at pkg/server.py:103 where the cache key ignores the tenant.\n\n"
            "VERDICT: FAIL\n"
        )
        self.assert_fail(text, grade="structural", ref_hint="pkg/server.py")

    def test_natural_chinese_defect_report_is_fail(self):
        text = (
            "合同要求每个兑换码只能核销一次，但当前实现在并发请求下隔离失效，"
            "同一个码能被两个会话同时使用。\n"
            "证据位于 redeem/core.js:79，互斥保护只覆盖读取没有覆盖写入。\n\n"
            "VERDICT: FAIL\n"
        )
        self.assert_fail(text, ref_hint="redeem/core.js")

    def test_markdown_table_report_is_fail(self):
        text = (
            "| Item | Detail |\n"
            "| --- | --- |\n"
            "| Finding | The dropdown handler reads a stale selection from the node at app/ui.js:80 |\n"
            "| Effect | The submitted form carries the previous choice |\n\n"
            "**VERDICT: FAIL**\n"
        )
        self.assert_fail(text, ref_hint="app/ui.js")

    def test_accepts_all_legal_line_reference_formats(self):
        refs = [
            "app.py\uff1a42",            # full-width colon
            "app.py:L42",
            "app.py#L42",
            "`docs/guide.md` \u7b2c 75 \u884c",
            "app.py (line 42)",
            "app.py, line 42",
        ]
        for ref in refs:
            with self.subTest(ref=ref):
                text = ("The handler returns None for an empty input so callers crash on attribute access. "
                        "Evidence: %s\n\nVERDICT: FAIL\n" % ref)
                self.assert_fail(text)

    def test_short_but_legal_fail_is_accepted(self):
        text = "VERDICT: FAIL\napp.py:12 returns None; callers crash\n"
        self.assert_fail(text, ref_hint="app.py")

    def test_legacy_three_element_report_is_strong(self):
        text = (
            "BLOCKING\n"
            "invariant: add(a,b) must equal a+b\n"
            "path: src/app.py:1 when add(1, 2) is called\n"
            "impact: callers persist a wrong total\n"
            "VERDICT: FAIL\n"
        )
        self.assert_fail(text, grade="strong", ref_hint="src/app.py")

    # ---- must stay INVALID ----------------------------------------------
    def test_empty_talk_fail_is_invalid_missing_file_line(self):
        self.assert_invalid("VERDICT: FAIL\nlooks wrong\n", "fail_missing_file_line")

    def test_long_talk_without_file_line_is_invalid(self):
        text = "VERDICT: FAIL\nThe code looks bad overall with zero file or line specifics anywhere.\n"
        self.assert_invalid(text, "fail_missing_file_line")

    def test_bare_file_line_without_explanation_is_too_short(self):
        self.assert_invalid("VERDICT: FAIL\nsrc/a.py:1\n", "fail_body_too_short")

    # ---- fenced code block hijack ----------------------------------------
    def test_fenced_fail_line_cannot_hijack_a_real_pass(self):
        text = (
            "Earlier log excerpt for context:\n\n"
            "```\n"
            "VERDICT: FAIL\n"
            "old.py:3 broke the export\n"
            "```\n\n"
            "The current candidate resolves that concern.\n"
            "VERDICT: PASS\n"
            "No blocking defect remains.\n"
        )
        res = self.detail(text)
        self.assertEqual(res["verdict"], "PASS", res)
        self.assertEqual(res["raw_verdict"], "PASS", res)
        self.assertEqual(mmm_v2.parse_review_verdict(text), "PASS")

    def test_verdict_only_inside_fence_counts_as_no_verdict(self):
        text = (
            "Quoting a previous run:\n\n"
            "```\n"
            "VERDICT: FAIL\n"
            "old.py:3 broke the export badly\n"
            "```\n\n"
            "No standalone verdict was reached here.\n"
        )
        res = self.detail(text)
        self.assertEqual(res["verdict"], "INVALID", res)
        self.assertIsNone(res["raw_verdict"], res)
        self.assertEqual(mmm_v2.parse_review_verdict(text), "INVALID")

    # ---- wrapper consistency ---------------------------------------------
    def test_parse_review_verdict_equals_detail_verdict(self):
        samples = [
            "Independent review.\nVERDICT: PASS\nNo blocking defect remains.\n",
            "VERDICT: FAIL\nlooks wrong\n",
            "VERDICT: FAIL\nsrc/a.py:1\n",
            "VERDICT: FAIL\napp.py:12 returns None; callers crash\n",
            "VERDICT: INVALID\nreport was cut off halfway through\n",
            "no verdict line anywhere in this text body\n",
            "",
        ]
        for text in samples:
            with self.subTest(text=text[:30]):
                self.assertEqual(mmm_v2.parse_review_verdict(text), self.detail(text)["verdict"])


# ==========================================================================
# P0-1  end-to-end telemetry on `mmm-block run`
# ==========================================================================
class TestVerdictTelemetryE2E(P01Fixture):
    def test_exit_event_records_raw_verdict_reason_and_grade(self):
        block = "tele-verdict"
        _wt, _sha = self.ready(block)
        cases = [
            ("pass", "PASS", "PASS", None),
            ("fail_valid", "FAIL", "FAIL", None),
            ("fail_invalid", "INVALID", "FAIL", "fail_missing_file_line"),
        ]
        for scenario, verdict, raw, reason in cases:
            with self.subTest(scenario=scenario):
                proc, _out = self.run_role(block, "reviewer", "gpt-6.2-astra", scenario)
                self.assertEqual(proc.returncode, 0, _show(proc))
                last = self.last_exit(block)
                self.assertEqual(last.get("review_verdict"), verdict)
                for key in ("raw_review_verdict", "review_invalid_reason", "review_evidence_grade"):
                    self.assertIn(key, last, "exit event lacks %s: %r" % (key, last))
                self.assertEqual(last.get("raw_review_verdict"), raw)
                self.assertEqual(last.get("review_invalid_reason"), reason)
                if scenario == "fail_valid":
                    self.assertEqual(last.get("review_evidence_grade"), "strong")


# ==========================================================================
# P0-2  same-SHA reroll laundering lock + arbitration unlock
# ==========================================================================
class TestSameShaLaunderLock(P01Fixture):
    def _lock_msg(self, proc):
        return re.search(r"FAIL|洗白|同\s*SHA|同一\s*SHA|仲裁|arbitrat", _text(proc), re.I)

    def _first_then_pass(self, block, first_scenario):
        wt, sha = self.ready(block)
        first, first_out = self.run_role(block, "reviewer", "gpt-6.2-astra", first_scenario)
        self.assertEqual(first.returncode, 0, _show(first))
        before = self.last_exit(block)
        self.assertEqual(before.get("head_sha"), sha)
        again, again_out = self.run_role(block, "reviewer", "gpt-6.2-astra", "pass")
        self.assertEqual(again.returncode, 0, _show(again))
        self.assertEqual(self.last_exit(block).get("review_verdict"), "PASS")
        self.assertEqual(self.head(wt), sha, "worktree head must not move for a same-SHA reroll")
        return sha, again_out, before

    def _arbitrate(self, block):
        proc, _out = self.run_role(block, "arbitrator", "grok-4.7", "arbitration")
        self.assertEqual(proc.returncode, 0, _show(proc))
        last = self.last_exit(block)
        self.assertIs(last.get("arbitration_valid"), True, last)
        self.assertIs(last.get("arbitrator_independent"), True, last)
        self.assertIs(last.get("isolation_verified"), True, last)

    def test_scenario_a_same_sha_fail_then_pass_is_rejected(self):
        block = "p02-same-a"
        sha, pass_out, _before = self._first_then_pass(block, "fail_valid")
        signed = self.review_pass(block, sha, pass_out)
        self.assertNotEqual(signed.returncode, 0, "same-SHA FAIL->PASS reroll was laundered\n" + _show(signed))
        self.assertTrue(self._lock_msg(signed), _show(signed))

    def test_scenario_b_same_sha_invalid_raw_fail_then_pass_is_rejected(self):
        block = "p02-same-b"
        sha, pass_out, before = self._first_then_pass(block, "fail_invalid")
        self.assertEqual(before.get("review_verdict"), "INVALID")
        self.assertEqual(before.get("raw_review_verdict"), "FAIL", before)
        signed = self.review_pass(block, sha, pass_out)
        self.assertNotEqual(signed.returncode, 0, "INVALID(raw FAIL) reroll was laundered\n" + _show(signed))
        self.assertTrue(self._lock_msg(signed), _show(signed))

    def test_scenario_c_independent_arbitration_unlocks_after_fail(self):
        block = "p02-arb-a"
        sha, pass_out, _before = self._first_then_pass(block, "fail_valid")
        locked = self.review_pass(block, sha, pass_out)
        self.assertNotEqual(locked.returncode, 0, "must be locked before arbitration\n" + _show(locked))
        self._arbitrate(block)
        unlocked = self.review_pass(block, sha, pass_out)
        self.assertEqual(unlocked.returncode, 0, "arbitration must unlock the SHA\n" + _show(unlocked))

    def test_scenario_c_independent_arbitration_unlocks_after_invalid_raw_fail(self):
        block = "p02-arb-b"
        sha, pass_out, _before = self._first_then_pass(block, "fail_invalid")
        locked = self.review_pass(block, sha, pass_out)
        self.assertNotEqual(locked.returncode, 0, "must be locked before arbitration\n" + _show(locked))
        self._arbitrate(block)
        unlocked = self.review_pass(block, sha, pass_out)
        self.assertEqual(unlocked.returncode, 0, "arbitration must unlock the SHA\n" + _show(unlocked))

    def test_scenario_e_legacy_exit_without_raw_field_still_locks(self):
        block = "p02-legacy"
        wt, sha = self.ready(block)
        legacy_run = "legacy-fail-0001"
        self.append_events([
            {"t": "2020-01-01", "event": "spawn", "block": block, "run_id": legacy_run, "role": "reviewer",
             "model": "gpt-6.2-astra", "input_sha": sha},
            {"t": "2020-01-01", "event": "exit", "block": block, "run_id": legacy_run, "role": "reviewer",
             "model": "gpt-6.2-astra", "rc": 0, "reason": "normal", "review_verdict": "FAIL", "head_sha": sha},
        ])
        for row in self.events(block, "exit"):
            if row.get("run_id") == legacy_run:
                self.assertNotIn("raw_review_verdict", row)
        again, pass_out = self.run_role(block, "reviewer", "gpt-6.2-astra", "pass")
        self.assertEqual(again.returncode, 0, _show(again))
        signed = self.review_pass(block, sha, pass_out)
        self.assertNotEqual(signed.returncode, 0, "legacy FAIL row did not lock the SHA\n" + _show(signed))
        self.assertTrue(self._lock_msg(signed), _show(signed))

    def test_new_sha_after_fail_is_not_locked(self):
        """Guard rail: a fix commit (new SHA) must still be reviewable normally."""
        block = "p02-newsha"
        wt, sha1 = self.ready(block)
        failed, _out = self.run_role(block, "reviewer", "gpt-6.2-astra", "fail_valid")
        self.assertEqual(failed.returncode, 0, _show(failed))
        sha2 = self.advance(block, wt, "src/mod.py", "VALUE = 2\n")
        self.assertNotEqual(sha1, sha2)
        ok, ok_out = self.run_role(block, "reviewer", "gpt-6.2-astra", "pass")
        self.assertEqual(ok.returncode, 0, _show(ok))
        signed = self.review_pass(block, sha2, ok_out)
        self.assertEqual(signed.returncode, 0, _show(signed))


# ==========================================================================
# P0-2  consumer side (merge / finish) and merge second parent
# ==========================================================================
def _forge_gpt_ticket(coord, block, sha):
    bd = os.path.join(coord, "blocks", block)
    model, family = "gpt-6.2-astra", "gpt"
    raw = ("Forged %s review of %s.\nVERDICT: PASS\nNo blocking issue.\n" % (model, sha)).encode("utf-8")
    path = os.path.join(bd, "forged-%s.md" % family)
    with open(path, "wb") as fh:
        fh.write(raw)
    rec = {
        "block": block, "sha": sha, "model": model, "canonical_model": model, "family": family,
        "self_review": False, "report": path, "snapshot": path,
        "sha256": hashlib.sha256(raw).hexdigest(),
    }
    _write(os.path.join(bd, "review-passes.json"),
           json.dumps({"sha": sha, "passes": {model: rec}}, ensure_ascii=False, indent=2) + "\n")
    _write(os.path.join(bd, "review-pass.json"), json.dumps(rec, ensure_ascii=False, indent=2) + "\n")


class TestUnarbitratedFailBlocksConsumers(P01Fixture):
    def _failed_with_forged_ticket(self, block):
        _wt, sha = self.ready(block)
        failed, _out = self.run_role(block, "reviewer", "gpt-6.2-astra", "fail_valid")
        self.assertEqual(failed.returncode, 0, _show(failed))
        self.assertEqual(self.last_exit(block).get("review_verdict"), "FAIL")
        _forge_gpt_ticket(self.coord, block, sha)
        return sha

    def test_merge_rejects_forged_ticket_over_unarbitrated_fail(self):
        block = "p02-merge-forged"
        sha = self._failed_with_forged_ticket(block)
        merged = self.mmm(["merge", block, sha], timeout=180)
        self.assertNotEqual(merged.returncode, 0, "merge accepted a forged ticket over a FAIL\n" + _show(merged))
        self.assertRegex(_text(merged), r"(?i)FAIL|仲裁|arbitrat")

    def test_finish_rejects_forged_ticket_over_unarbitrated_fail(self):
        block = "p02-finish-forged"
        sha = self._failed_with_forged_ticket(block)
        finished = self.mmm(["finish", block, sha, "--timeout", "120"], timeout=240)
        self.assertNotEqual(finished.returncode, 0, "finish accepted a forged ticket over a FAIL\n" + _show(finished))
        self.assertRegex(_text(finished), r"(?i)FAIL|仲裁|arbitrat")


class TestMergeSecondParentCannotBypass(P01Fixture):
    HELPER = (
        "import importlib.machinery, importlib.util, json, sys\n"
        "path, block, sha, flag = sys.argv[1:5]\n"
        "loader = importlib.machinery.SourceFileLoader('mmm_block_under_test', path)\n"
        "spec = importlib.util.spec_from_loader('mmm_block_under_test', loader)\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "loader.exec_module(mod)\n"
        "res = mod.review_pass_problem(block, sha, allow_merge_second_parent=(flag == '1'))\n"
        "print('RESULT:' + json.dumps(res, ensure_ascii=False))\n"
    )

    def problem(self, block, sha, second_parent=True):
        proc = _run([sys.executable, "-X", "utf8", "-c", self.HELPER, MMM_BLOCK_PATH, block, sha,
                     "1" if second_parent else "0"], cwd=self.repo, env=self.env, timeout=120)
        self.assertEqual(proc.returncode, 0, _show(proc))
        m = re.search(r"^RESULT:(.*)$", proc.stdout or "", re.M)
        self.assertTrue(m, _show(proc))
        return json.loads(m.group(1))

    def fake_merge(self, sha):
        tree = _git(self.repo, "rev-parse", sha + "^{tree}")
        merge_sha = _git(self.repo, "commit-tree", tree, "-p", "integration", "-p", sha, "-m", "merge test block")
        _git(self.repo, "update-ref", "refs/heads/integration", merge_sha)
        return merge_sha

    def test_second_parent_with_real_pass_is_still_accepted(self):
        block = "p02-sp-control"
        _wt, sha = self.ready(block, rel="src/sp_control.py", text="SP_CONTROL = 1\n")
        ok, out = self.run_role(block, "reviewer", "gpt-6.2-astra", "pass")
        self.assertEqual(ok.returncode, 0, _show(ok))
        signed = self.review_pass(block, sha, out)
        self.assertEqual(signed.returncode, 0, _show(signed))
        merge_sha = self.fake_merge(sha)
        self.assertIsNone(self.problem(block, merge_sha, True))

    def test_second_parent_does_not_bypass_unarbitrated_fail(self):
        block = "p02-sp-fail"
        _wt, sha = self.ready(block)
        failed, _out = self.run_role(block, "reviewer", "gpt-6.2-astra", "fail_valid")
        self.assertEqual(failed.returncode, 0, _show(failed))
        _forge_gpt_ticket(self.coord, block, sha)
        merge_sha = self.fake_merge(sha)
        res = self.problem(block, merge_sha, True)
        self.assertIsInstance(res, str, "review_pass_problem let the merge commit bypass an unarbitrated FAIL")
        self.assertRegex(res, r"(?i)FAIL|仲裁|arbitrat")


# ==========================================================================
# P0-2 F  /  P1-1 layer 1  /  P1-2 baseline: what the reviewer actually receives
# ==========================================================================
class TestReviewerPromptInjection(P01Fixture):
    def _prompt(self):
        return self.latest_capture()["prompt"]

    # ---- P0-2 F: out.md overwritten before the next R2 round ---------------
    def _r2_after_overwrite(self, block, overwrite):
        wt, _sha1 = self.ready(block)
        report = os.path.join(self.bd(block), "shared-out.md")
        failed, _ = self.run_role(block, "reviewer", "gpt-6.2-astra", "fail_valid", out=report)
        self.assertEqual(failed.returncode, 0, _show(failed))
        recorded = self.last_exit(block).get("out_sha256")
        self.assertTrue(recorded)
        overwrite(block, report)
        self.assertNotEqual(hashlib.sha256(open(report, "rb").read()).hexdigest(), recorded)
        self.advance(block, wt, "src/mod.py", "VALUE = 2\n")
        r2, _ = self.run_role(block, "reviewer", "gpt-6.2-astra", "pass")
        self.assertEqual(r2.returncode, 0, _show(r2))
        return self._prompt()

    def test_r2_does_not_inject_report_overwritten_by_another_run(self):
        def overwrite(block, report):
            again, _ = self.run_role(block, "reviewer", "gpt-6.2-astra", "pass", out=report)
            self.assertEqual(again.returncode, 0, _show(again))
        prompt = self._r2_after_overwrite("p02-f-run", overwrite)
        self.assertIn("R2+ Incremental Review Context", prompt)
        self.assertNotIn("No blocking defect remains.", prompt,
                         "R2 injected a replaced PASS report as the Prior FAIL Report")

    def test_r2_does_not_inject_hand_overwritten_report_without_backup(self):
        marker = "SENTINEL_FOREIGN_REPORT_CONTENT_7731"

        def overwrite(_block, report):
            _write(report, "%s\nunrelated text from another run\n" % marker)
        prompt = self._r2_after_overwrite("p02-f-hand", overwrite)
        self.assertIn("R2+ Incremental Review Context", prompt)
        self.assertNotIn(marker, prompt, "R2 injected a report whose hash no longer matches out_sha256")

    # ---- P1-1 layer 1: read-only sandbox hint + top level listing ---------
    def test_reviewer_prompt_has_sandbox_boundary_hint_and_toplevel_listing(self):
        block = "p11-layer1"
        self.ready(block, rel="src/layer1_mod.py", text="LAYER1 = True\n")
        proc, _out = self.run_role(block, "reviewer", "gpt-6.2-astra", "pass")
        self.assertEqual(proc.returncode, 0, _show(proc))
        cap = self.latest_capture()
        prompt = cap["prompt"]
        self.assertIn("README.md", cap["cwd_listing"], "snapshot should contain README.md")
        self.assertRegex(prompt, r"(?i)(read-?only sandbox|只读沙箱|沙箱边界|sandbox boundary)")
        self.assertRegex(prompt, r"(?s)\.\..{0,240}\bls\b|\bls\b.{0,240}\.\.")
        self.assertIn("README.md", prompt, "top-level snapshot listing is missing")

    # ---- P1-2: R1 baseline context ------------------------------------------
    def test_r1_baseline_context_is_injected_for_first_reviewer(self):
        block = "p12-r1"
        _wt, sha = self.ready(block, rel="src/r1_mod.py", text="R1_UNIQUE_DIFF_LINE = 'alpha'\n")
        proc, _out = self.run_role(block, "reviewer", "gpt-6.2-astra", "pass")
        self.assertEqual(proc.returncode, 0, _show(proc))
        prompt = self._prompt()
        self.assertIn("R1 Baseline Review Context", prompt)
        section = prompt.split("R1 Baseline Review Context", 1)[1]
        self.assertIn(self.init_sha[:7], section)
        self.assertIn(sha[:7], section)
        self.assertIn("src/r1_mod.py", section)
        self.assertIn("R1_UNIQUE_DIFF_LINE", section)
        self.assertRegex(section, r"(?i)gate[^\n]*(pass|通过|ok)|(pass|通过)[^\n]*gate")
        self.assertRegex(section, r"(?i)(导航|navigation|navigat)")
        self.assertRegex(section, r"(?i)(整份快照|entire snapshot|whole snapshot|full snapshot)")
        self.assertRegex(section, r"(?i)(一次性列全|all blocking|every blocking|list all)")
        self.assertRegex(section, r"(?i)(无法重跑测试|cannot re-?run|unable to re-?run|can't re-?run)")

    def test_r1_baseline_omits_diff_when_regex_protected_path_touched(self):
        block = "p12-r1-prot"
        wt = self.new_block(block)
        self.no_tdd(block)
        self.note_writer(block, "gemini-4-neon")
        self.mutate(wt, "secrets/key.txt", "TOP_SECRET_MARKER_91\n")
        self.mutate(wt, "src/open.py", "OPEN = 1\n")
        _git(wt, "add", "-A")
        _git(wt, "commit", "-m", "touch protected path")
        proc, _out = self.run_role(block, "reviewer", "gpt-6.2-astra", "pass")
        self.assertEqual(proc.returncode, 0, "R1 baseline must not abort the review\n" + _show(proc))
        prompt = self._prompt()
        self.assertIn("R1 Baseline Review Context", prompt)
        self.assertNotIn("TOP_SECRET_MARKER_91", prompt)
        self.assertNotIn("secrets/key.txt", prompt)
        self.assertRegex(prompt.split("R1 Baseline Review Context", 1)[1], r"(省略|omitted|redact|脱敏|withheld)")

    def test_r1_baseline_omits_diff_when_protected_dir_touched(self):
        block = "p12-r1-pdir"
        with self.project_patch(protected_dirs=["private-area"]):
            wt = self.new_block(block)
            self.no_tdd(block)
            self.note_writer(block, "gemini-4-neon")
            self.mutate(wt, "private-area/notes.txt", "PRIVATE_DIR_MARKER_55\n")
            _git(wt, "add", "-A")
            _git(wt, "commit", "-m", "touch protected dir")
            proc, _out = self.run_role(block, "reviewer", "gpt-6.2-astra", "pass")
            self.assertEqual(proc.returncode, 0, "R1 baseline must not abort the review\n" + _show(proc))
            prompt = self._prompt()
        self.assertIn("R1 Baseline Review Context", prompt)
        self.assertNotIn("PRIVATE_DIR_MARKER_55", prompt)
        self.assertRegex(prompt.split("R1 Baseline Review Context", 1)[1], r"(省略|omitted|redact|脱敏|withheld)")

    def test_r2_gets_incremental_context_only_and_new_family_still_gets_r1(self):
        block = "p12-r2"
        wt, _sha1 = self.ready(block, rel="src/r2_mod.py", text="R2_V1 = 1\n")
        failed, _ = self.run_role(block, "reviewer", "gpt-6.2-astra", "fail_valid")
        self.assertEqual(failed.returncode, 0, _show(failed))
        self.advance(block, wt, "src/r2_mod.py", "R2_V2 = 2\n")
        again, _ = self.run_role(block, "reviewer", "gpt-6.2-astra", "pass")
        self.assertEqual(again.returncode, 0, _show(again))
        prompt = self._prompt()
        self.assertIn("R2+ Incremental Review Context", prompt)
        self.assertNotIn("R1 Baseline Review Context", prompt)
        other, _ = self.run_role(block, "reviewer", "grok-4.7", "pass")
        self.assertEqual(other.returncode, 0, _show(other))
        self.assertIn("R1 Baseline Review Context", self._prompt(),
                      "a reviewer family with no prior FAIL must still get the R1 baseline")


# ==========================================================================
# P0-3  test-writer zero-write detection (exit code 10)
# ==========================================================================
class TestTestWriterZeroWrites(P01Fixture):
    def _effective_rounds(self, block):
        rows = [("events.jsonl", i + 1, r) for i, r in enumerate(_read_events(self.coord))]
        return mmm_v2.compute_block_budget(block, rows)["effective_rounds"]

    def test_zero_write_test_writer_exits_10_and_costs_no_round(self):
        block = "p03-zero"
        self.new_block(block)
        before = self._effective_rounds(block)
        proc, _out = self.run_role(block, "test-writer", "grok-4.7", "tw_noop")
        self.assertEqual(proc.returncode, 10, _show(proc))
        last = self.last_exit(block)
        self.assertEqual(last.get("final_status"), "error", last)
        self.assertEqual(last.get("reason"), "no_worktree_change", last)
        self.assertEqual(last.get("error_subtype"), "test_writer_zero_writes", last)
        self.assertIs(last.get("worktree_changed"), False, last)
        self.assertEqual(self._effective_rounds(block), before)

    def test_allow_no_write_turns_zero_write_into_ok(self):
        block = "p03-allow"
        self.new_block(block)
        proc, _out = self.run_role(block, "test-writer", "grok-4.7", "tw_noop", extra=["--allow-no-write"])
        self.assertEqual(proc.returncode, 0, _show(proc))
        last = self.last_exit(block)
        self.assertEqual(last.get("final_status"), "ok", last)
        self.assertIs(last.get("worktree_changed"), False, last)

    def test_test_writer_that_writes_a_test_file_is_ok(self):
        block = "p03-write"
        wt = self.new_block(block)
        proc, _out = self.run_role(block, "test-writer", "grok-4.7", "tw_write")
        self.assertEqual(proc.returncode, 0, _show(proc))
        self.assertTrue(os.path.isfile(os.path.join(wt, "tests", "test_tw_new.py")))
        last = self.last_exit(block)
        self.assertEqual(last.get("final_status"), "ok", last)
        self.assertIs(last.get("worktree_changed"), True, last)

    def test_editing_an_already_dirty_test_file_counts_as_a_write(self):
        block = "p03-dirty"
        wt = self.new_block(block)
        self.mutate(wt, "tests/test_tw_dirty.py", "def test_x():\n    assert True\n")
        proc, _out = self.run_role(block, "test-writer", "grok-4.7", "tw_modify")
        self.assertEqual(proc.returncode, 0, _show(proc))
        last = self.last_exit(block)
        self.assertEqual(last.get("final_status"), "ok", last)
        self.assertIs(last.get("worktree_changed"), True, last)


# ==========================================================================
# P1-1 layer 2  soft `ls ..` probe tolerance (default OFF)
# ==========================================================================
class TestSoftLsProbe(P01Fixture):
    def _reviewer(self, block, calls, role="reviewer", model="gpt-6.2-astra", risk="normal", note_gemini=False):
        self.new_block(block, risk=risk)
        if note_gemini:
            self.note_writer(block, "gemini-4-neon")
        return self.run_role(block, role, model, probe_scenario(*calls), timeout=120)

    def assert_hard_block(self, proc, block):
        self.assertEqual(proc.returncode, 9, _show(proc))
        last = self.last_exit(block)
        self.assertEqual(last.get("reason"), "boundary_violation", last)
        self.assertEqual(last.get("final_status"), "error", last)

    def test_default_off_ls_parent_is_boundary_violation(self):
        block = "soft-default-off"
        proc, _ = self._reviewer(block, [probe_call("ls", {"path": ".."})])
        self.assert_hard_block(proc, block)

    def test_enabled_one_or_two_guarded_ancestor_probes_are_tolerated(self):
        block = "soft-two-ok"
        with self.project_patch(allow_soft_ls_probe=True):
            proc, _ = self._reviewer(block, [
                probe_call("ls", {"path": ".."}),
                probe_call("ls", {"path": "../.."}),
            ])
        self.assertEqual(proc.returncode, 0, _show(proc))
        last = self.last_exit(block)
        self.assertIs(last.get("isolation_verified"), True, last)
        self.assertEqual(last.get("review_verdict"), "PASS", last)
        probes = last.get("soft_boundary_probes")
        self.assertTrue(probes, "exit event must record soft_boundary_probes: %r" % last)

    def test_enabled_third_probe_is_hard_blocked(self):
        block = "soft-third"
        with self.project_patch(allow_soft_ls_probe=True):
            proc, _ = self._reviewer(block, [probe_call("ls", {"path": ".."}) for _ in range(3)])
        self.assert_hard_block(proc, block)

    def test_enabled_but_out_of_whitelist_calls_are_hard_blocked(self):
        cases = [
            ("non-ancestor path", [probe_call("ls", {"path": "C:/Users/secret"})]),
            ("non-ls tool", [probe_call("read", {"path": ".."})]),
            ("multi path keys", [probe_call("ls", {"path": "..", "dir": "."})]),
            ("guard did not block", [probe_call("ls", {"path": ".."}, is_error=False)]),
            ("no guard confirmation within 5s", [probe_call("ls", {"path": ".."}, no_end=False, delay=8)]),
        ]
        for idx, (label, calls) in enumerate(cases):
            with self.subTest(case=label):
                block = "soft-hard-%d" % idx
                with self.project_patch(allow_soft_ls_probe=True):
                    proc, _ = self._reviewer(block, calls)
                self.assert_hard_block(proc, block)

    def test_enabled_high_risk_block_is_hard_blocked(self):
        block = "soft-high"
        with self.project_patch(allow_soft_ls_probe=True):
            proc, _ = self._reviewer(block, [probe_call("ls", {"path": ".."})], risk="high")
        self.assert_hard_block(proc, block)

    def test_enabled_arbitrator_is_hard_blocked(self):
        block = "soft-arb"
        with self.project_patch(allow_soft_ls_probe=True):
            proc, _ = self._reviewer(block, [probe_call("ls", {"path": ".."})],
                                     role="arbitrator", model="grok-4.7", note_gemini=True)
        self.assert_hard_block(proc, block)


class TestStreamWatchdogSoftProbeUnit(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="mmm-wd-")
        self.snap = os.path.join(self._tmp.name, "snap")
        os.makedirs(self.snap)
        self.log = os.path.join(self._tmp.name, "stream.jsonl")
        _write(self.log, "")

    def tearDown(self):
        self._tmp.cleanup()

    def _append(self, obj):
        with open(self.log, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(obj) + "\n")

    def _start(self, path=".."):
        return {"type": "tool_execution_start", "toolCallId": "c1", "toolName": "ls", "args": {"path": path}}

    def _end(self, path=".."):
        return {"type": "tool_execution_end", "toolCallId": "c1", "toolName": "ls", "isError": True,
                "result": {"content": [{"type": "text", "text": GUARD_MSG % path}]}}

    def _poll(self, state, now, events, **kw):
        def on_event(kind, **info):
            events.append((kind, info))
        state.poll_file(self.log, now, runner_kind="pi", cwd=self.snap,
                        allowed_roots=[self.snap], on_event=on_event, **kw)

    def test_default_off_violation_is_set_and_event_never_reaches_ui(self):
        events = []
        state = mmm_v2.StreamWatchdogState(0.0)
        self._append(self._start())
        self._poll(state, 1.0, events)
        self.assertTrue(state.boundary_violation, "default behavior must stay a hard boundary violation")
        self.assertEqual([e for e in events if e[0].startswith("tool")], [])

    def test_soft_probe_pending_does_not_leak_ls_event_to_ui(self):
        init_params = inspect.signature(mmm_v2.StreamWatchdogState.__init__).parameters
        poll_params = inspect.signature(mmm_v2.StreamWatchdogState.poll_file).parameters
        soft_init = [n for n in init_params if "soft" in n.lower()]
        soft_poll = [n for n in poll_params if "soft" in n.lower()]
        if not soft_init and not soft_poll:
            self.fail("StreamWatchdogState has no soft-probe switch in __init__/poll_file yet")

        def values(params, names):
            kw = {}
            for name in names:
                p = params[name]
                if p.default is False or p.default is inspect.Parameter.empty:
                    kw[name] = True
            return kw
        state = mmm_v2.StreamWatchdogState(0.0, **values(init_params, soft_init))
        poll_kw = values(poll_params, soft_poll)
        events = []
        self._append(self._start())
        self._poll(state, 1.0, events, **poll_kw)
        self.assertFalse(state.boundary_violation, "soft probe must stay pending, not hard-fail")
        self.assertEqual([e for e in events if e[0].startswith("tool")], [],
                         "pending soft probe leaked the ls event to on_event")
        self._append(self._end())
        self._poll(state, 2.0, events, **poll_kw)
        self.assertFalse(state.boundary_violation, "guard-confirmed probe must be tolerated")


# ==========================================================================
# P1-2  red-check understands `node --test`
# ==========================================================================
class TestRedCheckNodeTest(P01Fixture):
    RE = mmm_v2.MULTI_STACK_RED_RE

    def test_matches_node_failure_markers(self):
        positives = {
            "node spec summary": "\u2139 tests 4\n\u2139 pass 3\n\u2139 fail 1\n\u2139 cancelled 0\n",
            "node tap summary": "# tests 4\n# pass 2\n# fail 2\n# cancelled 0\n",
            "tap failed item": "TAP version 13\nnot ok 1 - route key matches\n",
            "spec failing section": "\u2716 failing tests:\n\ntest at tests/a.test.js:3:1\n",
            "assertion code": "  code: 'ERR_ASSERTION',\n",
        }
        for label, text in positives.items():
            with self.subTest(label):
                self.assertTrue(self.RE.search(text), "not recognized as red: %r" % text)

    def test_does_not_match_green_or_lint_output(self):
        negatives = {
            "node spec zero fail": "\u2139 tests 5\n\u2139 pass 5\n\u2139 fail 0\n\u2139 cancelled 0\n\u2139 skipped 0\n",
            "node tap zero fail": "# tests 5\n# pass 5\n# fail 0\n",
            "tap passing item": "TAP version 13\nok 1 - route key matches\n",
            "eslint summary": "\u2716 3 problems (3 errors, 0 warnings)\n",
        }
        for label, text in negatives.items():
            with self.subTest(label):
                self.assertFalse(self.RE.search(text), "wrongly recognized as red: %r" % text)

    def _red_check(self, block, script):
        wt = self.new_block(block)
        _write(os.path.join(wt, "tests", "test_node_style.py"), "# placeholder test file for the red-check harness\n")
        return self.mmm(["red-check", block, "--", sys.executable, "-c", script], timeout=180)

    def test_red_check_accepts_tap_style_failure_output(self):
        script = ("import sys\n"
                  "print('tests/test_node_style.py')\n"
                  "print('TAP version 13')\n"
                  "print('not ok 1 - route key matches')\n"
                  "print('# fail 1')\n"
                  "sys.exit(1)\n")
        proc = self._red_check("p12-red-tap", script)
        self.assertEqual(proc.returncode, 0, _show(proc))

    def test_red_check_still_rejects_zero_fail_summary(self):
        script = ("import sys\n"
                  "print('tests/test_node_style.py')\n"
                  "print('# tests 3')\n"
                  "print('# pass 3')\n"
                  "print('# fail 0')\n"
                  "sys.exit(1)\n")
        proc = self._red_check("p12-red-zero", script)
        self.assertNotEqual(proc.returncode, 0, _show(proc))


# ==========================================================================
# P1-3  upstream transient classification + budget + orphans + cooldown
# ==========================================================================
class TestUpstreamTransientClassification(unittest.TestCase):
    TRANSIENT = ("network", "upstream_transient", 8)
    NONE = (None, None, 0)

    def test_gateway_style_errors_are_upstream_transient(self):
        samples = [
            'codex-pool API error (503): {"message":"Service temporarily unavailable"}',
            "HTTP/1.1 502",
            "HTTP/1.1 504 Gateway Timeout",
            '{"type":"error","error":{"type":"overloaded_error","message":"Overloaded"}}',
        ]
        for text in samples:
            with self.subTest(text=text):
                self.assertEqual(mmm_v2.classify_error_text(text), self.TRANSIENT)

    def test_plain_prose_is_never_misclassified(self):
        samples = [
            "Bad Gateway",
            "Request timed out",
            "The reviewer notes that a Bad Gateway page is rendered by the proxy docs.",
            "The unit test asserts that Request timed out is surfaced to the caller.",
        ]
        for text in samples:
            with self.subTest(text=text):
                self.assertEqual(mmm_v2.classify_error_text(text), self.NONE)

    def test_existing_classes_are_unchanged(self):
        self.assertEqual(mmm_v2.classify_error_text("You have no credits remaining."), ("quota", "no_credits", 4))
        self.assertEqual(mmm_v2.classify_error_text("Connection error."), ("network", "connection", 8))


class TestInterruptedWriterDoesNotCostRounds(unittest.TestCase):
    def _rows(self, reason):
        block = "budget-blk"
        base = [
            {"event": "spawn", "block": block, "run_id": "w1", "role": "writer", "model": "grok-4.7"},
            {"event": "exit", "block": block, "run_id": "w1", "role": "writer", "model": "grok-4.7",
             "rc": 1, "proc_rc": 1, "final_status": "error", "reason": reason, "schema_version": 2},
        ]
        return block, [("events.jsonl", i + 1, r) for i, r in enumerate(base)]

    def test_interrupted_and_orphaned_writer_exits_are_free(self):
        for reason in ("interrupted", "orphaned"):
            with self.subTest(reason=reason):
                block, rows = self._rows(reason)
                self.assertEqual(mmm_v2.compute_block_budget(block, rows)["effective_rounds"], 0)

    def test_real_writer_failure_still_costs_a_round(self):
        block, rows = self._rows("timeout")
        self.assertEqual(mmm_v2.compute_block_budget(block, rows)["effective_rounds"], 1)


class TestOrphanSpawnAndCooldown(P01Fixture):
    DEAD_PID = 99999999

    def _spawn(self, block, run_id, pid, with_exit=False):
        rows = [{"t": "2026-01-01 00:00:00", "event": "spawn", "block": block, "run_id": run_id,
                 "role": "writer", "model": "grok-4.7", "family": "grok", "pgid": pid,
                 "parent_pid": pid, "schema_version": 2}]
        if with_exit:
            rows.append({"t": "2026-01-01 00:00:01", "event": "exit", "block": block, "run_id": run_id,
                         "role": "writer", "model": "grok-4.7", "rc": 0, "proc_rc": 0,
                         "final_status": "ok", "reason": "normal", "schema_version": 2})
        self.append_events(rows)

    def _orphan_exits(self, block, run_id):
        return [r for r in self.events(block, "exit")
                if r.get("run_id") == run_id and r.get("reason") == "orphaned"]

    def test_real_spawn_event_records_pgid_and_parent_pid(self):
        block = "p13-spawn-fields"
        self.new_block(block)
        proc, _ = self.run_role(block, "reviewer", "gpt-6.2-astra", "pass")
        self.assertEqual(proc.returncode, 0, _show(proc))
        spawn = self.events(block, "spawn")[-1]
        self.assertIsInstance(spawn.get("pgid"), int, spawn)
        self.assertIsInstance(spawn.get("parent_pid"), int, spawn)
        self.assertGreater(spawn["parent_pid"], 0)

    def test_plain_status_reports_orphan_but_stays_read_only(self):
        block = "p13-orphan-status"
        self.new_block(block)
        self._spawn(block, "orphan-dead-0001", self.DEAD_PID)
        self._spawn(block, "paired-dead-0001", self.DEAD_PID, with_exit=True)
        before = self.events_bytes()
        proc = self.mmm(["status", block])
        self.assertEqual(proc.returncode, 0, _show(proc))
        self.assertEqual(self.events_bytes(), before, "plain status must not touch events.jsonl")
        text = _text(proc)
        self.assertRegex(text, r"(?i)(孤儿|orphan)")
        self.assertRegex(text, r"(?i)(孤儿|orphan)[^\n]*1|1[^\n]*(孤儿|orphan)")
        self.assertIn("--reap-orphans", text)

    def test_reap_orphans_appends_one_exit_and_is_idempotent(self):
        block = "p13-orphan-reap"
        self.new_block(block)
        run_id = "orphan-dead-0002"
        self._spawn(block, run_id, self.DEAD_PID)
        first = self.mmm(["status", "--reap-orphans", block])
        self.assertEqual(first.returncode, 0, _show(first))
        exits = self._orphan_exits(block, run_id)
        self.assertEqual(len(exits), 1, exits)
        row = exits[0]
        self.assertEqual(row.get("final_status"), "error", row)
        self.assertEqual(row.get("error_subtype"), "reaped_orphan_spawn", row)
        self.assertEqual(row.get("role"), "writer", row)
        self.assertEqual(row.get("model"), "grok-4.7", row)
        second = self.mmm(["status", "--reap-orphans", block])
        self.assertEqual(second.returncode, 0, _show(second))
        self.assertEqual(len(self._orphan_exits(block, run_id)), 1, "second reap must be idempotent")

    def test_reap_orphans_never_touches_a_live_process(self):
        block = "p13-orphan-live"
        self.new_block(block)
        run_id = "orphan-alive-0001"
        self._spawn(block, run_id, os.getpid())
        proc = self.mmm(["status", "--reap-orphans", block])
        self.assertEqual(proc.returncode, 0, _show(proc))
        self.assertEqual(self._orphan_exits(block, run_id), [], "a live spawn was wrongly reaped")

    def test_repeated_network_failures_print_cooldown_advice(self):
        block = "p13-repeat-net"
        self.new_block(block)
        last = None
        for _ in range(3):
            last, _out = self.run_role(block, "reviewer", "gpt-6.2-astra", "network")
            self.assertEqual(last.returncode, 8, _show(last))
        self.assertRegex(_text(last), r"(?i)(冷却|cool-?down|候补|备用|fallback)")

    def test_single_failure_prints_no_cooldown_advice(self):
        block = "p13-single-net"
        self.new_block(block)
        proc, _out = self.run_role(block, "reviewer", "gpt-6.2-astra", "network")
        self.assertEqual(proc.returncode, 8, _show(proc))
        self.assertNotRegex(_text(proc), r"(?i)(冷却|cool-?down|候补|备用)")


# ==========================================================================
# P1-1 layer 1 for `exec` (no snapshot => hint only, no top-level listing)
# ==========================================================================
class TestExecSandboxHint(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="mmm-p01-exec-")
        root = self._tmp.name
        self.plain = os.path.join(root, "plain")
        os.makedirs(self.plain)
        _write(os.path.join(self.plain, "ZZ_EXEC_TOPLEVEL_MARKER.txt"), "private user file\n")
        self.capture_dir = os.path.join(root, "capture")
        scenario = os.path.join(root, "scenario.txt")
        _write(scenario, "pass\n")
        self.pi_cmd = _make_stub(root, scenario, self.capture_dir)
        self.prompt = os.path.join(root, "PROMPT.md")
        _write(self.prompt, "Standalone review.\n")
        self.out = os.path.join(root, "out.md")
        self.audit = os.path.join(root, "audit.jsonl")
        self.env = os.environ.copy()
        _apply_fake_home(self.env, root)
        self.env["MMM_PI_BIN"] = self.pi_cmd
        self.env["PYTHONUNBUFFERED"] = "1"
        self.env.pop("MMM_COORD_OWNER", None)

    def tearDown(self):
        _rmtree(self._tmp.name)
        try:
            self._tmp.cleanup()
        except Exception:
            pass

    def test_exec_prompt_has_boundary_hint_but_no_toplevel_listing(self):
        proc = _run([sys.executable, "-X", "utf8", "-I", MMM_BLOCK_PATH, "exec",
                     "--role", "reviewer", "--model", "gpt-6.2-astra",
                     "--cwd", self.plain, "--prompt-file", self.prompt,
                     "--out", self.out, "--audit-log", self.audit],
                    cwd=self.plain, env=self.env, timeout=90)
        self.assertEqual(proc.returncode, 0, _show(proc))
        names = sorted(os.listdir(self.capture_dir))
        self.assertTrue(names, "fake pi was never invoked")
        with open(os.path.join(self.capture_dir, names[-1]), encoding="utf-8") as fh:
            prompt = json.load(fh)["prompt"]
        self.assertRegex(prompt, r"(?i)(read-?only sandbox|只读沙箱|沙箱边界|sandbox boundary)")
        self.assertRegex(prompt, r"(?s)\.\..{0,240}\bls\b|\bls\b.{0,240}\.\.")
        self.assertNotIn("ZZ_EXEC_TOPLEVEL_MARKER", prompt,
                         "exec has no sanitized snapshot, it must not list the user's directory")


if __name__ == "__main__":
    unittest.main()
