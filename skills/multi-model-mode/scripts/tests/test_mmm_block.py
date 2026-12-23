# -*- coding: utf-8 -*-
"""Regression tests for /multi-model-mode v2.2.

Runs mmm-block only inside tempfile git repos and coord dirs.
Expected red failures are unimplemented v2.2 behavior, not test errors.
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

MMM_BLOCK_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "mmm-block"))
SKILL_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
GUARD_TS = os.path.join(SKILL_ROOT, "scripts", "pi_ro_guard.ts")
POLICY_JSON = os.path.join(SKILL_ROOT, "config", "models-policy.json")
AUTHOR = "Tester <t@example.com>"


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


def _run(args, cwd, env=None, timeout=180):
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


class RepoFixture(unittest.TestCase):
    """One temporary git repo + coord dir shared by the cases in a class."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="mmm-v22-")
        root = cls._tmp.name
        cls.repo = os.path.join(root, "repo")
        cls.coord = os.path.join(root, "coord")
        cls.wt_root = os.path.join(root, "wt")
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
            "sha": cls.init_sha,
            "collected": 0,
            "xfail_max": 0,
            "skipped_max": 0,
            "vitest_files_min": 0,
            "vitest_tests_min": 0,
        }) + "\n")
        cls.scenario = os.path.join(root, "scenario.txt")
        _write(cls.scenario, "pass\n")
        stub = os.path.join(root, "stub.py")
        _write(stub, _STUB_PY.replace("__MMM_SCENARIO__", cls.scenario.replace("\\", "\\\\")))
        cls.pi_cmd = os.path.join(root, "pi-stub.cmd")
        cls.agy_cmd = os.path.join(root, "agy-stub.cmd")
        cmd = '@echo off\r\nset PYTHONUNBUFFERED=1\r\n"%s" -X utf8 -I "%s" %%*\r\nexit /b %%ERRORLEVEL%%\r\n' % (
            sys.executable, stub)
        _write(cls.pi_cmd, cmd)
        _write(cls.agy_cmd, cmd)
        cls.fake_home = os.path.join(root, "fake-home")
        _write(
            os.path.join(cls.fake_home, ".pi", "agent", "models.json"),
            json.dumps({
                "providers": {
                    "codex-pool": {"baseUrl": "http://localhost:60031/v1"},
                    "grok-pool": {"baseUrl": "http://localhost:60031/v1"},
                }
            }) + "\n",
        )
        _write(os.path.join(cls.fake_home, ".codex", "config.toml"), 'model_provider = "openai"\n')
        _write(
            os.path.join(cls.fake_home, ".codex", "auth.json"),
            json.dumps({"auth_mode": "chatgpt", "tokens": {"access_token": "dummy_test_oauth_token"}}) + "\n",
        )
        cls.env = os.environ.copy()
        for k in list(cls.env):
            if k.startswith("MMM_CODEX") or k.startswith("MMM_GPT") or k in (
                "OPENAI_API_KEY", "OPENAI_BASE_URL", "CODEX_HOME", "MMM_PI_GPT_PROVIDER", "MMM_PI_GROK_PROVIDER",
            ):
                cls.env.pop(k, None)
        cls.env["HOME"] = cls.fake_home
        cls.env["USERPROFILE"] = cls.fake_home
        cls.env["MMM_COORD_OWNER"] = "test-coord"
        cls.env["MMM_PI_BIN"] = cls.pi_cmd
        cls.env["MMM_AGY_BIN"] = cls.agy_cmd
        cls.env["GIT_TERMINAL_PROMPT"] = "0"
        cls.env["PYTHONUNBUFFERED"] = "1"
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
        _rmtree(getattr(cls, "_tmp", None) and cls._tmp.name)
        try:
            cls._tmp.cleanup()
        except Exception:
            pass

    @classmethod
    def _mmm(cls, args, timeout=180, env=None):
        merged = dict(cls.env)
        if env:
            merged.update(env)
        return _run(
            [sys.executable, "-X", "utf8", "-I", MMM_BLOCK_PATH, *args],
            cwd=cls.repo,
            env=merged,
            timeout=timeout,
        )

    def mmm(self, args, timeout=180, env=None):
        return self._mmm(args, timeout=timeout, env=env)

    def set_scenario(self, name):
        _write(self.scenario, name + "\n")

    def new_block(self, name, risk="normal"):
        proc = self.mmm(["new", name, "--risk", risk, "--no-clone-deps"])
        self.assertEqual(proc.returncode, 0, _show(proc))
        wt = _worktree(self.repo, name)
        _write(os.path.join(self.coord, "blocks", name, "allowed.txt"),
               "README.md\nsrc/*\ntests/*\n*\n")
        return wt

    def no_tdd(self, block, high=False):
        args = ["no-tdd", block, "--reason", "audit exemption for harness"]
        if high:
            args.append("--approved-direction")
        proc = self.mmm(args)
        self.assertEqual(proc.returncode, 0, _show(proc))

    def note_writer(self, block, model="grok-4.7"):
        proc = self.mmm(["note", block, "writer_model=" + model])
        self.assertEqual(proc.returncode, 0, _show(proc))

    def mutate(self, wt, rel="README.md", text=None):
        path = os.path.join(wt, rel.replace("/", os.sep))
        if text is None:
            prev = ""
            if os.path.isfile(path):
                with open(path, encoding="utf-8") as fh:
                    prev = fh.read()
            text = prev + "x\n"
        _write(path, text)
        return path

    def commit(self, block, msg="edit", extra=None):
        args = ["commit", block, "-m", msg, "--author", AUTHOR]
        if not extra or not any(x in ("--writer-model", "--coordinator-direct", "--orca-dispatch") for x in extra):
            args.append("--coordinator-direct")
        if extra:
            args.extend(extra)
        return self.mmm(args)

    def head(self, wt):
        return _git(wt, "rev-parse", "HEAD")

    def gate(self, block, sha, full=False):
        args = ["gate", block, sha, "--timeout", "120"]
        if full:
            args.append("--full")
        return self.mmm(args, timeout=180)

    def run_role(self, block, role, model, scenario, extra=None, timeout=90):
        self.set_scenario(scenario)
        bd = os.path.join(self.coord, "blocks", block)
        prompt = os.path.join(bd, "PROMPT.md")
        if not os.path.isfile(prompt):
            _write(prompt, "Review the current HEAD and answer with a verdict.\n")
        out = os.path.join(bd, "out-%s-%s.md" % (role, scenario))
        args = ["run", block, "--role", role, "--model", model,
                "--prompt-file", prompt, "--out", out]
        if extra:
            args.extend(extra)
        proc = self.mmm(args, timeout=timeout)
        return proc, out

    def events(self, block=None, kind=None):
        rows = _read_events(self.coord)
        if block is not None:
            rows = [r for r in rows if r.get("block") == block]
        if kind is not None:
            rows = [r for r in rows if r.get("event") == kind]
        return rows


_STUB_PY = r'''# -*- coding: utf-8 -*-
import hashlib, json, os, sys, time
mode = open(r"__MMM_SCENARIO__", encoding="utf-8").read().strip()

def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()

if "-e" in sys.argv and os.environ.get("MMM_RO_GUARD_NONCE") and mode != "no_guard_canary":
    nonce = os.environ.get("MMM_RO_GUARD_NONCE")
    sha = ""
    idx = sys.argv.index("-e")
    if idx + 1 < len(sys.argv) and os.path.isfile(sys.argv[idx + 1]):
        sha = hashlib.sha256(open(sys.argv[idx + 1], "rb").read()).hexdigest()
    sys.stderr.write(f"MMM_RO_GUARD_ACTIVE nonce={nonce} sha256={sha} search=0\n")
    sys.stderr.flush()

PASS = "Independent review of the candidate.\nVERDICT: PASS\nNo blocking defect remains.\n"

if mode == "no_guard_canary":
    emit({"type": "message", "message": {"role": "assistant", "content": [{"type": "text", "text": PASS}]}})
    emit({"type": "agent_end", "stopReason": "stop"})
    sys.exit(0)
FAIL_OK = (
    "BLOCKING\n"
    "invariant: add(a,b) must equal a+b\n"
    "path: src/app.py:1 when add(1, 2) is called\n"
    "impact: callers persist a wrong total\n"
    "VERDICT: FAIL\n"
)
FAIL_BAD = "VERDICT: FAIL\nlooks wrong\n"

if mode == "pass":
    emit({"type": "message", "message": {"role": "assistant", "content": [{"type": "text", "text": PASS}]}})
    emit({"type": "agent_end", "stopReason": "stop"})
    sys.exit(0)
if mode == "fail_valid":
    emit({"type": "message", "message": {"role": "assistant", "content": [{"type": "text", "text": FAIL_OK}]}})
    emit({"type": "agent_end", "stopReason": "stop"})
    sys.exit(0)
if mode == "fail_invalid":
    emit({"type": "message", "message": {"role": "assistant", "content": [{"type": "text", "text": FAIL_BAD}]}})
    emit({"type": "agent_end", "stopReason": "stop"})
    sys.exit(0)
if mode == "quota_pi":
    emit({"type": "message", "message": {"role": "assistant", "content": [{"type": "text", "text": "interim note\nVERDICT: PASS\nlong enough body\n"}]}})
    emit({"type": "agent_end", "stopReason": "error", "errorMessage": "You have no credits remaining."})
    sys.exit(0)
if mode == "quota_agy":
    sys.stdout.write("AGY_ERROR: {\"status\":\"RESOURCE_EXHAUSTED\",\"error_code\":429}\n")
    sys.stdout.flush()
    sys.exit(0)
if mode == "network":
    emit({"type": "auto_retry_end", "finalError": "Connection error."})
    sys.exit(0)
if mode == "think":
    end = time.time() + 15
    while time.time() < end:
        emit({"type": "thinking_delta", "delta": "still thinking"})
        time.sleep(0.3)
    emit({"type": "agent_end", "stopReason": "stop"})
    sys.exit(0)
sys.stderr.write("unknown scenario " + mode + "\n")
sys.exit(2)
'''


class TestLegacyV1Compatibility(RepoFixture):
    def _plant_legacy(self):
        block = "legacy-v1"
        state_dir = os.path.join(self.coord, "blocks")
        os.makedirs(state_dir, exist_ok=True)
        _write(os.path.join(state_dir, block + ".state"),
               "in_progress\nupdated: 2020-01-01 00:00:00\nwriter_model: gpt-6.2-astra\n")
        bd = os.path.join(state_dir, block)
        os.makedirs(bd, exist_ok=True)
        digest = hashlib.sha256(b"print('a')\n").hexdigest()
        _write(os.path.join(bd, "frozen-tests.json"),
               json.dumps({"tests/a.py": digest}, indent=2) + "\n")
        legacy_rows = [
            {"t": "2020-01-01", "event": "new", "block": block, "risk": "normal",
             "branch": block, "base": "integration", "base_sha": self.init_sha},
            {"t": "2020-01-01", "event": "spawn", "block": block, "role": "writer",
             "model": "gpt-6.2-astra"},
            {"t": "2020-01-01", "event": "exit", "block": block, "role": "writer",
             "model": "gpt-6.2-astra", "rc": 0, "reason": "normal"},
            {"t": "2020-01-01", "event": "commit", "block": block, "sha": self.init_sha},
        ]
        with open(os.path.join(self.coord, "events.jsonl"), "a", encoding="utf-8", newline="\n") as fh:
            for row in legacy_rows:
                self.assertNotIn("schema_version", row)
                self.assertNotIn("run_id", row)
                self.assertNotIn("final_status", row)
                self.assertNotIn("review_verdict", row)
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        return block

    def test_list_status_survive_v1_records(self):
        block = self._plant_legacy()
        listed = self.mmm(["list"])
        self.assertEqual(listed.returncode, 0, _show(listed))
        self.assertIn(block, listed.stdout or "")
        status = self.mmm(["status"])
        self.assertEqual(status.returncode, 0, _show(status))
        one = self.mmm(["status", block])
        self.assertEqual(one.returncode, 0, _show(one))


class TestStatusCommand(RepoFixture):
    def test_status_shows_owner_and_active_block(self):
        self.new_block("st-overview")
        proc = self.mmm(["status"])
        self.assertEqual(proc.returncode, 0, _show(proc))
        text = (proc.stdout or "") + (proc.stderr or "")
        self.assertIn("test-coord", text)
        self.assertIn("st-overview", text)

    def test_status_block_shows_gaps_and_next_command(self):
        self.new_block("st-detail", risk="high")
        proc = self.mmm(["status", "st-detail"])
        self.assertEqual(proc.returncode, 0, _show(proc))
        text = (proc.stdout or "") + (proc.stderr or "")
        self.assertRegex(text, r"high")
        self.assertRegex(text, r"轮|round|commit")
        self.assertRegex(text, r"冻结|frozen")
        self.assertRegex(text, r"gate")
        self.assertRegex(text, r"review")
        self.assertRegex(text, r"mmm-block \S+")


class TestStructuredErrorClassificationAndFakePassRejection(RepoFixture):
    def _ready(self, block, model_family_writer="grok-4.7"):
        wt = self.new_block(block)
        self.no_tdd(block)
        self.note_writer(block, model_family_writer)
        self.mutate(wt)
        committed = self.commit(block, "base")
        self.assertEqual(committed.returncode, 0, _show(committed))
        sha = self.head(wt)
        gated = self.gate(block, sha)
        self.assertEqual(gated.returncode, 0, _show(gated))
        return wt, sha

    def test_pi_zero_exit_no_credits_is_quota_and_cannot_sign(self):
        block = "err-pi-quota"
        _wt, sha = self._ready(block)
        proc, out = self.run_role(block, "reviewer", "gpt-6.2-astra", "quota_pi")
        self.assertEqual(proc.returncode, 4, _show(proc))
        exits = self.events(block, "exit")
        self.assertTrue(exits, "missing exit event")
        last = exits[-1]
        self.assertEqual(last.get("reason"), "quota")
        self.assertEqual(last.get("error_subtype"), "no_credits")
        self.assertEqual(last.get("final_status"), "error")
        self.assertEqual(last.get("proc_rc"), 0)
        signed = self.mmm(["review-pass", block, sha, "--model", "gpt-6.2-astra", "--file", out])
        self.assertNotEqual(signed.returncode, 0, _show(signed))

    def test_agy_resource_exhausted_is_quota(self):
        block = "err-agy-quota"
        self._ready(block, "gpt-6.2-astra")
        proc, _out = self.run_role(block, "writer", "gemini-4-neon", "quota_agy")
        self.assertEqual(proc.returncode, 4, _show(proc))
        last = self.events(block, "exit")[-1]
        self.assertEqual(last.get("reason"), "quota")

    def test_pi_connection_error_is_network(self):
        block = "err-pi-net"
        self._ready(block)
        proc, _out = self.run_role(block, "reviewer", "gpt-6.2-astra", "network")
        self.assertEqual(proc.returncode, 8, _show(proc))
        last = self.events(block, "exit")[-1]
        self.assertEqual(last.get("reason"), "network")


class TestStrictReviewProvenanceAndHighRiskDoubleReview(RepoFixture):
    def test_fail_verdict_is_recorded_and_rejected(self):
        block = "rev-fail"
        wt = self.new_block(block)
        self.no_tdd(block)
        self.note_writer(block, "grok-4.7")
        self.mutate(wt)
        self.assertEqual(self.commit(block, "impl").returncode, 0)
        sha = self.head(wt)
        self.assertEqual(self.gate(block, sha).returncode, 0, "gate should pass before review")
        proc, out = self.run_role(block, "reviewer", "gpt-6.2-astra", "fail_valid")
        self.assertEqual(proc.returncode, 0, _show(proc))
        last = self.events(block, "exit")[-1]
        self.assertEqual(last.get("review_verdict"), "FAIL")
        signed = self.mmm(["review-pass", block, sha, "--model", "gpt-6.2-astra", "--file", out])
        self.assertNotEqual(signed.returncode, 0, _show(signed))

    def test_fail_missing_blocking_elements_is_invalid(self):
        block = "rev-invalid"
        wt = self.new_block(block)
        self.no_tdd(block)
        self.note_writer(block, "grok-4.7")
        self.mutate(wt)
        self.assertEqual(self.commit(block, "impl").returncode, 0)
        sha = self.head(wt)
        self.assertEqual(self.gate(block, sha).returncode, 0)
        proc, out = self.run_role(block, "reviewer", "gpt-6.2-astra", "fail_invalid")
        self.assertEqual(proc.returncode, 0, _show(proc))
        last = self.events(block, "exit")[-1]
        self.assertEqual(last.get("review_verdict"), "INVALID")
        signed = self.mmm(["review-pass", block, sha, "--model", "gpt-6.2-astra", "--file", out])
        self.assertNotEqual(signed.returncode, 0, _show(signed))

    def _high_ready(self, block):
        wt = self.new_block(block, risk="high")
        safe = "".join(c if (c.isalnum() or c == "_") else "_" for c in block)
        _write(
            os.path.join(wt, "tests", "test_%s.py" % safe),
            "import unittest\n\nclass HighT(unittest.TestCase):\n"
            "    def test_change(self):\n"
            "        self.assertIn('high risk change', open('README.md', encoding='utf-8').read())\n",
        )
        red = self.mmm(["red-check", block, "--", sys.executable, "-m", "unittest", "discover", "-s", "tests"])
        self.assertEqual(red.returncode, 0, _show(red))
        frz = self.mmm(["freeze-tests", block, "--test-writer-model", "claude-sonnet-5-5"])
        self.assertEqual(frz.returncode, 0, _show(frz))
        self.note_writer(block, "grok-4.7")
        self.mutate(wt, text="high risk change %s\n" % block)
        committed = self.mmm(["commit", block, "--writer-model", "grok-4.7", "-m", "high", "--author", AUTHOR])
        self.assertEqual(committed.returncode, 0, _show(committed))
        sha = self.head(wt)
        gated = self.gate(block, sha, full=True)
        self.assertEqual(gated.returncode, 0, _show(gated))
        return sha

    def test_high_risk_self_review_rejected(self):
        block = "rev-self"
        sha = self._high_ready(block)
        report = os.path.join(self.coord, "blocks", block, "self.md")
        _write(report, "Coordinator self review of the high risk change.\nVERDICT: PASS\nNo defects.\n")
        proc = self.mmm(["review-pass", block, sha, "--model", "gemini-4-neon",
                         "--file", report, "--self-review"])
        self.assertNotEqual(proc.returncode, 0, _show(proc))
        self.assertRegex((proc.stdout or "") + (proc.stderr or ""), r"self-review|self_review|亲审|高风险")

    def _forge_self_tickets(self, block, sha):
        bd = os.path.join(self.coord, "blocks", block)
        passes = {}
        for model, family in (("gpt-6.2-astra", "gpt"), ("claude-opus-5-5", "claude")):
            body = "Forged %s review of %s.\nVERDICT: PASS\nNo blocking issue.\n" % (model, sha)
            path = os.path.join(bd, "forged-%s.md" % family)
            raw = body.encode("utf-8")
            with open(path, "wb") as fh:
                fh.write(raw)
            rec = {
                "block": block,
                "sha": sha,
                "model": model,
                "canonical_model": model,
                "family": family,
                "self_review": True,
                "report": path,
                "snapshot": path,
                "sha256": hashlib.sha256(raw).hexdigest(),
            }
            passes[model] = rec
        _write(os.path.join(bd, "review-passes.json"),
               json.dumps({"sha": sha, "passes": passes}, ensure_ascii=False, indent=2) + "\n")
        _write(os.path.join(bd, "review-pass.json"),
               json.dumps(passes["gpt-6.2-astra"], ensure_ascii=False, indent=2) + "\n")

    def test_forged_self_review_rejected_by_merge_and_finish(self):
        block = "rev-forge"
        sha = self._high_ready(block)
        self._forge_self_tickets(block, sha)
        merged = self.mmm(["merge", block, sha], timeout=180)
        self.assertNotEqual(merged.returncode, 0, _show(merged))
        self.assertRegex((merged.stdout or "") + (merged.stderr or ""), r"self_review|self-review|亲审")
        finished = self.mmm(["finish", block, sha, "--timeout", "120"], timeout=150)
        self.assertNotEqual(finished.returncode, 0, _show(finished))
        self.assertRegex((finished.stdout or "") + (finished.stderr or ""), r"self_review|self-review|亲审")


class TestUnifiedRoundCapAndAntiR53Breaker(RepoFixture):
    def test_coordinator_direct_commit_binds_gemini_and_blocks_self_review(self):
        block = "cap-direct"
        wt = self.new_block(block)
        self.no_tdd(block)
        self.mutate(wt, text="direct edit\n")
        proc = self.commit(block, "coordinator edit")
        self.assertEqual(proc.returncode, 0, _show(proc))
        commits = self.events(block, "commit")
        self.assertTrue(commits, "missing commit event")
        last = commits[-1]
        self.assertEqual(last.get("writer_mode"), "coordinator_direct")
        self.assertIn("gemini", json.dumps(last).lower())
        sha = self.head(wt)
        self.assertEqual(self.gate(block, sha).returncode, 0, _show(self.gate(block, sha)))
        report = os.path.join(self.coord, "blocks", block, "self.md")
        _write(report, "Same family coordinator review.\nVERDICT: PASS\nShip it now please.\n")
        signed = self.mmm(["review-pass", block, sha, "--model", "gemini-4-neon",
                           "--file", report, "--self-review"])
        self.assertNotEqual(signed.returncode, 0, _show(signed))
        self.assertRegex((signed.stdout or "") + (signed.stderr or ""), r"写审异家|同一家族")

    def _fail_round(self, block, wt, n):
        self.mutate(wt)
        committed = self.commit(block, "fix %d" % n)
        self.assertEqual(committed.returncode, 0, _show(committed))
        sha = self.head(wt)
        gated = self.gate(block, sha)
        self.assertEqual(gated.returncode, 0, _show(gated))
        reviewed, _out = self.run_role(block, "reviewer", "gpt-6.2-astra", "fail_valid")
        self.assertEqual(reviewed.returncode, 0, _show(reviewed))
        self.assertEqual(self.events(block, "exit")[-1].get("review_verdict"), "FAIL")
        return sha

    def test_two_fail_shas_block_third_commit_and_note_cannot_unlock(self):
        block = "cap-r53"
        wt = self.new_block(block)
        self.no_tdd(block)
        self.note_writer(block, "grok-4.7")
        self._fail_round(block, wt, 1)
        self._fail_round(block, wt, 2)
        self.mutate(wt)
        blocked = self.commit(block, "fix 3")
        self.assertNotEqual(blocked.returncode, 0, _show(blocked))
        self.assertRegex((blocked.stdout or "") + (blocked.stderr or ""), r"仲裁")
        noted = self.mmm(["note", block, "finding=opus-arbitrated"])
        self.assertEqual(noted.returncode, 0, _show(noted))
        self.mutate(wt)
        again = self.commit(block, "fix 3b")
        self.assertNotEqual(again.returncode, 0, _show(again))
        self.assertRegex((again.stdout or "") + (again.stderr or ""), r"仲裁")

    def test_twelfth_round_can_close_thirteenth_blocked_until_one_plus_four(self):
        block = "cap-twelve"
        wt = self.new_block(block)
        self.no_tdd(block)
        self.note_writer(block, "grok-4.7")
        sha = None
        for i in range(1, 12):
            self.mutate(wt)
            committed = self.commit(block, "round %d" % i)
            self.assertEqual(committed.returncode, 0, _show(committed))
            sha = self.head(wt)
            gated = self.gate(block, sha)
            self.assertEqual(gated.returncode, 0, _show(gated))
        self.mutate(wt)
        twelfth = self.commit(block, "round 12")
        self.assertEqual(twelfth.returncode, 0, _show(twelfth))
        sha = self.head(wt)
        self.assertEqual(self.gate(block, sha).returncode, 0)
        reviewed, out = self.run_role(block, "reviewer", "gpt-6.2-astra", "pass")
        self.assertEqual(reviewed.returncode, 0, _show(reviewed))
        signed = self.mmm(["review-pass", block, sha, "--model", "gpt-6.2-astra", "--file", out])
        self.assertEqual(signed.returncode, 0, _show(signed))
        self.mutate(wt)
        thirteenth = self.commit(block, "round 13")
        self.assertNotEqual(thirteenth.returncode, 0, _show(thirteenth))
        self.mutate(wt)
        bumped = self.commit(block, "round 13 override",
                             extra=["--override-round-cap", "--reason", "user approved four more rounds"])
        self.assertEqual(bumped.returncode, 0, _show(bumped))
        blob = json.dumps(self.events(block), ensure_ascii=False)
        self.assertIn("round_cap_override", blob)
        for i in range(14, 17):
            self.mutate(wt)
            extra_round = self.commit(block, "round %d" % i)
            self.assertEqual(extra_round.returncode, 0, _show(extra_round))
        self.mutate(wt)
        seventeenth = self.commit(block, "round 17",
                                  extra=["--override-round-cap", "--reason", "second extension is forbidden"])
        self.assertNotEqual(seventeenth.returncode, 0, _show(seventeenth))

    def test_nineteenth_bare_commit_is_hard_blocked(self):
        block = "cap-bare"
        wt = self.new_block(block)
        self.no_tdd(block)
        codes = []
        for i in range(1, 19):
            self.mutate(wt)
            proc = self.commit(block, "bare %d" % i)
            codes.append(proc.returncode)
            if proc.returncode != 0:
                self.fail("bare commit %d should stay under the hard cap\n%s" % (i, _show(proc)))
        self.assertEqual(codes, [0] * 18)
        self.mutate(wt)
        nineteenth = self.commit(block, "bare 19")
        self.assertNotEqual(nineteenth.returncode, 0, _show(nineteenth))


class TestFrozenTestsLoopholeAndAmendTests(RepoFixture):
    def _plant_red(self, block):
        wt = self.new_block(block)
        _write(os.path.join(self.coord, "blocks", block, "allowed.txt"), "src/*\ntests/*\nREADME.md\n")
        _write(os.path.join(wt, "src", "app.py"), "def add(a, b):\n    return None\n")
        _write(os.path.join(wt, "tests", "test_a.py"),
               "import pathlib, sys\n"
               "sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'src'))\n"
               "from app import add\n"
               "assert add(1, 2) == 3, 'tests/test_a.py AssertionError add'\n")
        red = self.mmm(["red-check", block, "--", sys.executable, "-c", _RED_RUNNER])
        self.assertEqual(red.returncode, 0, _show(red))
        frozen = self.mmm(["freeze-tests", block, "--test-writer-model", "claude-sonnet-5-5"])
        self.assertEqual(frozen.returncode, 0, _show(frozen))
        committed = self.commit(block, "red tests")
        self.assertEqual(committed.returncode, 0, _show(committed))
        return wt, self.head(wt)

    def test_unfrozen_new_test_file_cannot_commit(self):
        block = "tdd-escape"
        wt, _sha = self._plant_red(block)
        _write(os.path.join(wt, "tests", "test_b.py"),
               "def test_b():\n    assert True\n")
        proc = self.commit(block, "escape hatch")
        self.assertNotEqual(proc.returncode, 0, _show(proc))
        self.assertRegex((proc.stdout or "") + (proc.stderr or ""), r"test_b|冻结|frozen")

    def test_amend_window_blocks_commit_review_merge_finish(self):
        block = "tdd-window"
        wt, sha = self._plant_red(block)
        opened = self.mmm(["amend-tests", block, "--reason", "F-01 add regression test"])
        self.assertEqual(opened.returncode, 0, _show(opened))
        self.mutate(wt, "src/app.py", "def add(a, b):\n    return a + b\n")
        committed = self.commit(block, "during window")
        self.assertNotEqual(committed.returncode, 0, _show(committed))
        report = os.path.join(self.coord, "blocks", block, "pass.md")
        _write(report, "Window must not accept an old ticket.\nVERDICT: PASS\nStill open.\n")
        signed = self.mmm(["review-pass", block, sha, "--model", "gpt-6.2-astra", "--file", report])
        merged = self.mmm(["merge", block, sha])
        finished = self.mmm(["finish", block, sha, "--timeout", "60"], timeout=90)
        self.assertNotEqual(signed.returncode, 0, _show(signed))
        self.assertNotEqual(merged.returncode, 0, _show(merged))
        self.assertNotEqual(finished.returncode, 0, _show(finished))

    def test_amend_abort_restores_commit(self):
        block = "tdd-abort"
        wt, _sha = self._plant_red(block)
        opened = self.mmm(["amend-tests", block, "--reason", "F-01 add regression test"])
        self.assertEqual(opened.returncode, 0, _show(opened))
        aborted = self.mmm(["amend-tests", block, "--abort"])
        self.assertEqual(aborted.returncode, 0, _show(aborted))
        self.assertFalse(os.path.isfile(os.path.join(self.coord, "blocks", block, "tests-amend.json")))
        self.mutate(wt, "src/app.py", "def add(a, b):\n    return a + b\n")
        committed = self.commit(block, "after abort")
        self.assertEqual(committed.returncode, 0, _show(committed))

    def test_amend_refreeze_keeps_flat_map_and_invalidates_old_digest(self):
        block = "tdd-amend"
        wt, old_sha = self._plant_red(block)
        self.note_writer(block, "grok-4.7")
        self.mutate(wt, "src/app.py", "def add(a, b):\n    return a + b\n")
        fixed = self.commit(block, "implement add")
        self.assertEqual(fixed.returncode, 0, _show(fixed))
        fix_sha = self.head(wt)
        self.assertEqual(self.gate(block, fix_sha).returncode, 0)
        reviewed, out = self.run_role(block, "reviewer", "gpt-6.2-astra", "pass")
        self.assertEqual(reviewed.returncode, 0, _show(reviewed))
        signed = self.mmm(["review-pass", block, fix_sha, "--model", "gpt-6.2-astra", "--file", out])
        self.assertEqual(signed.returncode, 0, _show(signed))
        first_digest = self.events(block, "freeze_tests")[-1].get("digest")
        opened = self.mmm(["amend-tests", block, "--reason", "F-01 add regression test"])
        self.assertEqual(opened.returncode, 0, _show(opened))
        test_path = os.path.join(wt, "tests", "test_a.py")
        with open(test_path, encoding="utf-8") as fh:
            body = fh.read()
        _write(test_path, body + "assert add(2, 2) == 4, 'tests/test_a.py AssertionError extra'\n")
        before = (self.head(wt), open(test_path, encoding="utf-8").read(),
                  _git(wt, "status", "--porcelain"))
        verified = self.mmm(["red-check", block, "--verify-red-on", old_sha, "--",
                             sys.executable, "-c", _RED_RUNNER], timeout=180)
        self.assertEqual(verified.returncode, 0, _show(verified))
        after = (self.head(wt), open(test_path, encoding="utf-8").read(),
                 _git(wt, "status", "--porcelain"))
        self.assertEqual(before, after)
        refrozen = self.mmm(["freeze-tests", block, "--test-writer-model", "claude-sonnet-5-5"])
        self.assertEqual(refrozen.returncode, 0, _show(refrozen))
        flat_path = os.path.join(self.coord, "blocks", block, "frozen-tests.json")
        flat = json.loads(open(flat_path, encoding="utf-8").read())
        self.assertIsInstance(flat, dict)
        self.assertNotIn("version", flat)
        self.assertNotIn("digest", flat)
        for key, val in flat.items():
            self.assertIsInstance(key, str)
            self.assertRegex(val, r"^[0-9a-f]{64}$")
        meta_path = os.path.join(self.coord, "blocks", block, "frozen-meta.json")
        self.assertTrue(os.path.isfile(meta_path))
        meta = json.loads(open(meta_path, encoding="utf-8").read())
        self.assertGreaterEqual(int(meta.get("version", 0)), 2)
        self.assertTrue(meta.get("digest"))
        self.assertNotEqual(meta.get("digest"), first_digest)
        reused = self.mmm(["review-pass", block, fix_sha, "--model", "gpt-6.2-astra", "--file", out])
        self.assertNotEqual(reused.returncode, 0, _show(reused))
        self.assertRegex((reused.stdout or "") + (reused.stderr or ""), r"frozen_digest|digest")


_RED_RUNNER = (
    "import pathlib, runpy, sys\n"
    "p = pathlib.Path('tests/test_a.py')\n"
    "print(p.as_posix())\n"
    "try:\n"
    "    runpy.run_path(str(p))\n"
    "except AssertionError as exc:\n"
    "    print('AssertionError', exc)\n"
    "    sys.exit(1)\n"
    "print('OK')\n"
)


@unittest.skipUnless(os.name == "nt", "Windows isolation contract")
class TestWindowsIsolationAndPiRoGuard(RepoFixture):
    def test_guard_and_policy_files_exist(self):
        self.assertTrue(os.path.isfile(GUARD_TS), GUARD_TS)
        self.assertTrue(os.path.isfile(POLICY_JSON), POLICY_JSON)

    def test_pi_reviewer_dry_run_is_offline_guarded_without_cwd(self):
        block = "iso-pi"
        self.new_block(block)
        prompt = os.path.join(self.coord, "blocks", block, "PROMPT.md")
        _write(prompt, "Read only.\n")
        proc = self.mmm(["run", block, "--role", "reviewer", "--model", "gpt-6.2-astra",
                         "--prompt-file", prompt, "--dry-run"])
        self.assertEqual(proc.returncode, 0, _show(proc))
        cmd = json.loads(proc.stdout)
        self.assertIsInstance(cmd, list)
        joined = " ".join(str(x) for x in cmd)
        for flag in ("--offline", "--no-approve", "--no-extensions", "-e"):
            self.assertIn(flag, cmd, joined)
        ext = cmd[cmd.index("-e") + 1]
        self.assertTrue(os.path.isabs(ext), ext)
        self.assertTrue(os.path.normcase(ext).endswith(os.path.normcase(os.path.join("scripts", "pi_ro_guard.ts"))))
        repo_real = os.path.realpath(self.repo)
        ext_real = os.path.realpath(ext)
        self.assertFalse(ext_real == repo_real or ext_real.startswith(repo_real + os.sep))
        self.assertNotIn("--cwd", cmd)
        bad = self.mmm(["run", block, "--role", "reviewer", "--model", "gpt-6.2-astra",
                        "--prompt-file", prompt, "--cwd", self.repo, "--dry-run"])
        self.assertNotEqual(bad.returncode, 0, _show(bad))

    def test_pi_missing_guard_canary_rejected(self):
        block = "iso-canary"
        wt = self.new_block(block)
        self.no_tdd(block)
        self.note_writer(block, "grok-4.7")
        self.mutate(wt)
        self.assertEqual(self.commit(block, "impl").returncode, 0)
        sha = self.head(wt)
        self.assertEqual(self.gate(block, sha).returncode, 0)
        proc, out = self.run_role(block, "reviewer", "gpt-6.2-astra", "no_guard_canary")
        exits = self.events(block, "exit")
        self.assertTrue(exits, _show(proc))
        self.assertIs(exits[-1].get("isolation_verified"), False)
        signed = self.mmm(["review-pass", block, sha, "--model", "gpt-6.2-astra", "--file", out])
        self.assertNotEqual(signed.returncode, 0, _show(signed))

    def test_windows_agy_reviewer_rejected_without_explicit_opt_in(self):
        block = "iso-agy"
        self.new_block(block)
        prompt = os.path.join(self.coord, "blocks", block, "PROMPT.md")
        _write(prompt, "Read only.\n")
        proc = self.mmm(["run", block, "--role", "reviewer", "--model", "gemini-4-neon",
                         "--prompt-file", prompt, "--dry-run"])
        self.assertNotEqual(proc.returncode, 0, _show(proc))
        self.assertRegex((proc.stdout or "") + (proc.stderr or ""), r"agy|隔离|Windows|allow_win_agy")

    def test_pi_ro_guard_blocks_escape_and_writes(self):
        self.assertTrue(os.path.isfile(GUARD_TS), GUARD_TS)
        node = shutil.which("node")
        self.assertTrue(node, "node is required to load pi_ro_guard.ts")
        nonce = "nonce-mmm-ro"
        with tempfile.TemporaryDirectory(prefix="mmm-ro-") as tmp:
            snap = os.path.join(tmp, "snap")
            outside = os.path.join(tmp, "outside")
            os.makedirs(snap)
            os.makedirs(outside)
            _write(os.path.join(snap, "inside.txt"), "inside\n")
            _write(os.path.join(outside, "secret.txt"), "secret\n")
            link = os.path.join(snap, "linked")
            made = subprocess.run(["cmd", "/c", "mklink", "/J", link, outside],
                                  capture_output=True, text=True, encoding="utf-8", errors="replace")
            self.assertEqual(made.returncode, 0, made.stdout + made.stderr)
            wrapper = os.path.join(tmp, "load-guard.mjs")
            _write(wrapper, _GUARD_LOADER)
            proc = subprocess.run(
                [node, "--experimental-strip-types", wrapper],
                cwd=snap,
                env={**os.environ, "MMM_RO_GUARD_NONCE": nonce, "MMM_GUARD_TS": GUARD_TS},
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
            )
        self.assertEqual(proc.returncode, 0, _show(proc))
        data = json.loads(proc.stdout)
        blob = (proc.stderr or "") + (proc.stdout or "")
        self.assertIn("MMM_RO_GUARD_ACTIVE", blob)
        self.assertIn(nonce, blob)
        self.assertFalse(data["inside"])
        self.assertTrue(data["outside_rel"])
        self.assertFalse(data["grep_home"])
        self.assertTrue(data["junction"])
        self.assertTrue(data["write"])
        self.assertTrue(data["bash"])


_GUARD_LOADER = textwrap.dedent(r"""
    import { pathToFileURL } from "node:url";
    const spec = pathToFileURL(process.env.MMM_GUARD_TS).href;
    const mod = await import(spec);
    const factory = mod.default || mod.activate || mod;
    if (typeof factory !== "function") {
      console.error("pi_ro_guard.ts must default-export function(pi)");
      process.exit(2);
    }
    const handlers = {};
    const pi = { on(name, fn) { handlers[name] = fn; } };
    await factory(pi);
    if (typeof handlers.session_start === "function") {
      await handlers.session_start();
    }
    async function call(toolName, input) {
      if (typeof handlers.tool_call !== "function") return true;
      let blocked = false;
      const event = { toolName, name: toolName, input, args: input, path: input.path,
        block() { blocked = true; } };
      const res = await handlers.tool_call(event);
      if (res && (res.block === true || res.blocked === true)) blocked = true;
      return blocked;
    }
    const data = {
      inside: await call("read", { path: "inside.txt" }),
      outside_rel: await call("read", { path: "..\\outside.txt" }),
      grep_home: await call("grep", { pattern: "C:\\Users\\demo", path: "." }),
      junction: await call("read", { path: "linked\\secret.txt" }),
      write: await call("write", { path: "inside.txt", content: "nope" }),
      bash: await call("bash", { command: "echo hi" }),
    };
    process.stdout.write(JSON.stringify(data));
""")


class TestThinkingRunawayWatchdogAndDynamicArbitration(RepoFixture):
    def test_thinking_without_tools_is_killed(self):
        block = "wd-think"
        self.new_block(block)
        started = time.monotonic()
        proc, _out = self.run_role(
            block, "test-writer", "grok-4.7", "think",
            extra=["--max-think-min", "0.05"], timeout=25)
        elapsed = time.monotonic() - started
        self.assertEqual(proc.returncode, 6, _show(proc))
        self.assertGreaterEqual(elapsed, 3.0)
        self.assertLessEqual(elapsed, 8.0)
        last = self.events(block, "exit")[-1]
        self.assertEqual(last.get("reason"), "thinking_runaway")

    def test_policy_and_status_exclude_used_families_when_claude_missing(self):
        self.assertTrue(os.path.isfile(POLICY_JSON), POLICY_JSON)
        with open(POLICY_JSON, encoding="utf-8") as fh:
            policy = json.load(fh)
        self.assertIsInstance(policy, dict)
        blob = json.dumps(policy).lower()
        for fam in ("gpt", "grok", "gemini", "claude"):
            self.assertIn(fam, blob)
        self.assertTrue(any(k in policy for k in ("families", "models", "routing", "priority")))
        block = "arb-route"
        wt = self.new_block(block)
        self.no_tdd(block)
        self.note_writer(block, "gemini-4-neon")
        self.mmm(["note", block, "test_writer_model=gpt-6.2-astra"])
        self.mutate(wt)
        self.assertEqual(self.commit(block, "seed").returncode, 0)
        self.assertEqual(self.gate(block, self.head(wt)).returncode, 0)
        _proc, _out = self.run_role(block, "reviewer", "grok-4.7", "fail_valid")
        status = self.mmm(["status", block], env={"MMM_UNAVAILABLE_FAMILIES": "claude"})
        self.assertEqual(status.returncode, 0, _show(status))
        text = (status.stdout or "") + (status.stderr or "")
        if "独立" in text and "不足" in text:
            return
        suggested = []
        for fam, token in (("gemini", "gemini-"), ("gpt", "gpt-"), ("grok", "grok-"), ("claude", "claude-")):
            if token in text:
                suggested.append(fam)
        self.assertFalse(set(suggested) & {"gemini", "gpt", "grok", "claude"})
        self.assertRegex(text, r"gpt-|grok-|gemini-|claude-|独立")


class TestStandaloneExec(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="mmm-exec-")
        root = self._tmp.name
        self.plain = os.path.join(root, "plain")
        os.makedirs(self.plain)
        self.scenario = os.path.join(root, "scenario.txt")
        stub = os.path.join(root, "stub.py")
        _write(self.scenario, "pass\n")
        _write(stub, _STUB_PY.replace("__MMM_SCENARIO__", self.scenario.replace("\\", "\\\\")))
        self.pi_cmd = os.path.join(root, "pi-stub.cmd")
        cmd = '@echo off\r\nset PYTHONUNBUFFERED=1\r\n"%s" -X utf8 -I "%s" %%*\r\nexit /b %%ERRORLEVEL%%\r\n' % (
            sys.executable, stub)
        _write(self.pi_cmd, cmd)
        self.prompt = os.path.join(root, "PROMPT.md")
        _write(self.prompt, "Standalone review.\n")
        self.out = os.path.join(root, "out.md")
        self.audit = os.path.join(root, "audit.jsonl")
        self.fake_home = os.path.join(root, "fake-home")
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
        self.env["MMM_PI_BIN"] = self.pi_cmd
        self.env["PYTHONUNBUFFERED"] = "1"
        self.env.pop("MMM_COORD_OWNER", None)

    def tearDown(self):
        self._tmp.cleanup()

    def _exec(self, scenario, timeout=60):
        _write(self.scenario, scenario + "\n")
        return _run(
            [sys.executable, "-X", "utf8", "-I", MMM_BLOCK_PATH, "exec",
             "--role", "reviewer", "--model", "gpt-6.2-astra",
             "--cwd", self.plain, "--prompt-file", self.prompt,
             "--out", self.out, "--audit-log", self.audit],
            cwd=self.plain, env=self.env, timeout=timeout)

    def test_exec_propagates_quota_and_network_without_lock(self):
        self.assertFalse(os.path.isdir(os.path.join(self.plain, ".git")))
        quota = self._exec("quota_pi")
        self.assertEqual(quota.returncode, 4, _show(quota))
        self.assertTrue(os.path.isfile(self.audit), "audit log was not written to --audit-log")
        with open(self.audit, encoding="utf-8") as fh:
            audit_body = fh.read()
        self.assertTrue(audit_body.strip())
        self.assertNotIn(os.path.expanduser("~/.gemini"), self.audit)
        network = self._exec("network")
        self.assertEqual(network.returncode, 8, _show(network))

    def test_exec_report_cannot_be_registered_as_block_review(self):
        proc = self._exec("pass")
        self.assertEqual(proc.returncode, 0, _show(proc))
        root = tempfile.mkdtemp(prefix="mmm-exec-repo-")
        try:
            repo = os.path.join(root, "repo")
            coord = os.path.join(root, "coord")
            os.makedirs(repo)
            os.makedirs(coord)
            _git(repo, "init", "-b", "main")
            _git(repo, "config", "user.name", "mmm-test")
            _git(repo, "config", "user.email", "mmm-test@example.com")
            hooks = os.path.join(root, "hooks")
            os.makedirs(hooks)
            _git(repo, "config", "core.hooksPath", hooks)
            _write(os.path.join(repo, "README.md"), "init\n")
            _git(repo, "add", "README.md")
            _git(repo, "commit", "-m", "init")
            sha0 = _git(repo, "rev-parse", "HEAD")
            _git(repo, "branch", "integration")
            _git(repo, "config", "mmm.coordDir", coord.replace("\\", "/"))
            _write(os.path.join(coord, "project.json"), json.dumps({
                "gate_commands": [[sys.executable, "-c", "import sys; sys.exit(0)"]],
                "test_globs": ["tests/**/*.py"],
                "clone_dirs": [],
                "protected_path_regex": r"(^|/)(\\.env$|secrets/)",
                "wt_root": os.path.join(root, "wt"),
            }) + "\n")
            _write(os.path.join(coord, "baseline.json"), json.dumps({
                "sha": sha0, "collected": 0, "xfail_max": 0, "skipped_max": 0,
                "vitest_files_min": 0, "vitest_tests_min": 0,
            }) + "\n")
            env = dict(self.env)
            env["MMM_COORD_OWNER"] = "test-coord"
            def mmm(args, timeout=180):
                return _run([sys.executable, "-X", "utf8", "-I", MMM_BLOCK_PATH, *args],
                            cwd=repo, env=env, timeout=timeout)
            self.assertEqual(mmm(["lock", "test-coord"]).returncode, 0)
            block = "exec-reject"
            self.assertEqual(mmm(["new", block, "--no-clone-deps"]).returncode, 0)
            wt = _worktree(repo, block)
            _write(os.path.join(coord, "blocks", block, "allowed.txt"), "*\nREADME.md\n")
            self.assertEqual(mmm(["no-tdd", block, "--reason", "exec provenance case"]).returncode, 0)
            self.assertEqual(mmm(["note", block, "writer_model=grok-4.7"]).returncode, 0)
            _write(os.path.join(wt, "README.md"), "changed\n")
            self.assertEqual(mmm(["commit", block, "--writer-model", "grok-4.7", "-m", "edit", "--author", AUTHOR]).returncode, 0)
            sha = _git(wt, "rev-parse", "HEAD")
            self.assertEqual(mmm(["gate", block, sha, "--timeout", "120"], timeout=180).returncode, 0)
            signed = mmm(["review-pass", block, sha, "--model", "gpt-6.2-astra", "--file", self.out])
            self.assertNotEqual(signed.returncode, 0, _show(signed))
            self.assertRegex((signed.stdout or "") + (signed.stderr or ""), r"exec|provenance|verify_review")
        finally:
            _rmtree(root)


if __name__ == "__main__":
    unittest.main()
