# -*- coding: utf-8 -*-
"""TDD red suite: native Codex (Cockpit gateway) runner for GPT writer / test-writer.

Contract under test (NOT implemented yet -- every case below is expected to fail
with a real assertion / "not implemented" failure, never a syntax error):

* mmm_v2.resolve_runner_kind / resolve_codex_model_id / resolve_codex_gateway_config
  / write_isolated_codex_home / resolve_codex_api_key / redact_secrets
* mmm_v2.classify_error_text  -> 401 invalid key is ("auth", "invalid_api_key", 7)
* mmm_v2.compute_block_budget -> a writer exit with reason "auth" is NOT a repair round
* mmm_v2.parse_codex_jsonl_file + StreamWatchdogState.poll_file(runner_kind="codex")
* mmm_orca._redact_sensitive / sanitize_tool_summary redact agt_codex_* tokens
* mmm-block run / exec: GPT writer + test-writer use a native `codex exec` shim
  (MMM_CODEX_BIN); GPT reviewer / grok-reviewer / arbitrator ALWAYS stay on
  `pi + pi_ro_guard.ts` (hard read-only security invariant).

Everything runs offline in temp dirs with fake `codex` / `pi` .cmd shims
(same Windows-safe harness as test_mmm_p0p1_upgrade.py).  No network, no real
key: the only "keys" are fake literals.  Nothing outside the temp dirs is touched.
"""
import contextlib
import copy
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
from unittest import mock

SCRIPTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)
import mmm_v2  # noqa: E402  (pure stdlib helper module shipped with the skill)

MMM_BLOCK_PATH = os.path.join(SCRIPTS_DIR, "mmm-block")
AUTHOR = "Tester <t@example.com>"
FAKE_KEY = "agt_codex_test_key_999"
MSG_MARKER = "CODEX_AGENT_DONE_MARKER_42"

_COUNTER = itertools.count(1)


# --------------------------------------------------------------------------
# generic helpers (Windows-safe, mirrors test_mmm_p0p1_upgrade.py)
# --------------------------------------------------------------------------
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


def _jsonl(*objs):
    return "".join(json.dumps(o, ensure_ascii=False) + "\n" for o in objs)


def _g(obj, key):
    """Read `key` from a dict-like OR attribute-style config object."""
    if isinstance(obj, dict):
        return obj.get(key)
    return getattr(obj, key, None)


def _norm(p):
    return os.path.normcase(os.path.realpath(p))


def _is_under(child, parent):
    c, p = _norm(child), _norm(parent)
    try:
        return os.path.commonpath([c, p]) == p
    except ValueError:  # different drives
        return False


def _need(testcase, name):
    fn = getattr(mmm_v2, name, None)
    if fn is None:
        testcase.fail("mmm_v2.%s is not implemented yet" % name)
    return fn


def _clean_env(extra=None):
    """Process-like env with every host MMM_* / Codex / OpenAI secret removed."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("MMM_CODEX") and not k.startswith("MMM_GPT")
           and k not in ("OPENAI_API_KEY", "CODEX_HOME")}
    if extra:
        env.update(extra)
    return env


# ==========================================================================
# 1. policy / runner routing (pure functions)
# ==========================================================================
class TestRunnerRouting(unittest.TestCase):
    def policy(self, **gpt_extra):
        pol = copy.deepcopy(mmm_v2.DEFAULT_POLICY)
        pol.setdefault("families", {}).setdefault("gpt", {}).update(gpt_extra)
        return pol

    def kind(self, family, role, env=None, policy=None):
        fn = _need(self, "resolve_runner_kind")
        return fn(policy if policy is not None else self.policy(), family, role, env=env)

    def test_gpt_writer_defaults_to_codex(self):
        self.assertEqual(self.kind("gpt", "writer", env={}), "codex")

    def test_gpt_test_writer_defaults_to_codex(self):
        self.assertEqual(self.kind("gpt", "test-writer", env={}), "codex")

    def test_default_when_policy_has_no_writer_runner_key(self):
        pol = {"families": {"gpt": {"runner": "pi"}}}
        self.assertEqual(self.kind("gpt", "writer", env={}, policy=pol), "codex")

    def test_policy_writer_runner_pi_is_honoured(self):
        pol = self.policy(writer_runner="pi")
        self.assertEqual(self.kind("gpt", "writer", env={}, policy=pol), "pi")

    def test_env_override_writer_runner_pi(self):
        self.assertEqual(self.kind("gpt", "writer", env={"MMM_GPT_WRITER_RUNNER": "pi"}), "pi")

    def test_env_none_reads_process_environment(self):
        with mock.patch.dict(os.environ, {"MMM_GPT_WRITER_RUNNER": "pi"}):
            self.assertEqual(self.kind("gpt", "writer", env=None), "pi")

    def test_gpt_readonly_roles_always_pi(self):
        for role in ("reviewer", "grok-reviewer", "arbitrator"):
            with self.subTest(role=role):
                self.assertEqual(self.kind("gpt", role, env={}), "pi")

    def test_gpt_readonly_roles_never_bypass_guard_via_env_or_policy(self):
        pol = self.policy(writer_runner="codex", reviewer_runner="codex")
        evil_env = {"MMM_GPT_WRITER_RUNNER": "codex", "MMM_GPT_REVIEWER_RUNNER": "codex"}
        for role in ("reviewer", "grok-reviewer", "arbitrator"):
            with self.subTest(role=role):
                self.assertEqual(self.kind("gpt", role, env=evil_env, policy=pol), "pi")

    def test_grok_always_pi(self):
        for role in ("writer", "test-writer", "reviewer"):
            with self.subTest(role=role):
                self.assertEqual(self.kind("grok", role, env={"MMM_GPT_WRITER_RUNNER": "codex"}), "pi")

    def test_gemini_and_claude_use_agy(self):
        self.assertEqual(self.kind("gemini", "writer", env={}), "agy")
        self.assertEqual(self.kind("claude", "reviewer", env={}), "agy")


class TestCodexModelMap(unittest.TestCase):
    def resolve(self, model, env=None, aliases=None):
        fn = _need(self, "resolve_codex_model_id")
        pol = copy.deepcopy(mmm_v2.DEFAULT_POLICY)
        if aliases is not None:
            pol["families"]["gpt"]["model_aliases"] = aliases
        return fn(pol, model, env=env)

    def test_unmapped_model_is_unchanged(self):
        self.assertEqual(self.resolve("gpt-6.2-sol", env={}, aliases={}), "gpt-6.2-sol")

    def test_policy_alias_is_case_insensitive(self):
        aliases = {"gpt-6.2-sol": "gpt-5.4"}
        self.assertEqual(self.resolve("GPT-6.2-SOL", env={}, aliases=aliases), "gpt-5.4")
        self.assertEqual(self.resolve("gpt-6.2-sol", env={}, aliases=aliases), "gpt-5.4")

    def test_policy_alias_key_case_is_ignored(self):
        aliases = {"GPT-6.2-Sol": "gpt-5.4"}
        self.assertEqual(self.resolve("gpt-6.2-sol", env={}, aliases=aliases), "gpt-5.4")

    def test_env_json_object_map(self):
        env = {"MMM_CODEX_MODEL_MAP": '{"gpt-6.2-sol":"gpt-5.4"}'}
        self.assertEqual(self.resolve("gpt-6.2-sol", env=env, aliases={}), "gpt-5.4")

    def test_env_comma_map(self):
        env = {"MMM_CODEX_MODEL_MAP": "gpt-6.1-terra=gpt-5.1, gpt-6.2-sol=gpt-5.4"}
        self.assertEqual(self.resolve("gpt-6.2-sol", env=env, aliases={}), "gpt-5.4")
        self.assertEqual(self.resolve("gpt-6.1-terra", env=env, aliases={}), "gpt-5.1")

    def test_env_overrides_policy_alias(self):
        env = {"MMM_CODEX_MODEL_MAP": "gpt-6.2-sol=gpt-5.4"}
        self.assertEqual(self.resolve("gpt-6.2-sol", env=env, aliases={"gpt-6.2-sol": "gpt-5.3"}), "gpt-5.4")

    def test_env_map_leaves_other_models_alone(self):
        env = {"MMM_CODEX_MODEL_MAP": "gpt-6.2-sol=gpt-5.4"}
        self.assertEqual(self.resolve("gpt-6.2-astra", env=env, aliases={}), "gpt-6.2-astra")


class TestCodexGatewayConfig(unittest.TestCase):
    def cfg(self, env=None):
        fn = _need(self, "resolve_codex_gateway_config")
        return fn(copy.deepcopy(mmm_v2.DEFAULT_POLICY), env=env)

    def test_defaults(self):
        cfg = self.cfg(env={})
        self.assertEqual(_g(cfg, "provider_id"), "cockpit")
        self.assertEqual(_g(cfg, "base_url"), "http://localhost:60031/v1")
        self.assertEqual(_g(cfg, "env_key"), "MMM_CODEX_API_KEY")
        self.assertEqual(_g(cfg, "wire_api"), "responses")
        self.assertIs(_g(cfg, "supports_websockets"), False)
        self.assertEqual(_g(cfg, "sandbox"), "workspace-write")

    def test_env_overrides_base_url_and_read_only_sandbox(self):
        cfg = self.cfg(env={"MMM_CODEX_BASE_URL": "http://127.0.0.1:9/v1", "MMM_CODEX_SANDBOX": "read-only"})
        self.assertEqual(_g(cfg, "base_url"), "http://127.0.0.1:9/v1")
        self.assertEqual(_g(cfg, "sandbox"), "read-only")

    def test_danger_full_access_is_refused(self):
        for bad in ("danger-full-access", "Danger-Full-Access"):
            with self.subTest(value=bad):
                with self.assertRaises(ValueError):
                    self.cfg(env={"MMM_CODEX_SANDBOX": bad})

    def test_invalid_sandbox_is_refused(self):
        for bad in ("yolo", "workspace-write; rm -rf", "none"):
            with self.subTest(value=bad):
                with self.assertRaises(ValueError):
                    self.cfg(env={"MMM_CODEX_SANDBOX": bad})


class TestIsolatedCodexHome(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="mmm-cdxhome-", ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.home = os.path.join(self._tmp.name, "codex-home")
        os.makedirs(self.home)

    def write(self, cfg):
        fn = _need(self, "write_isolated_codex_home")
        fn(self.home, cfg)
        path = os.path.join(self.home, "config.toml")
        self.assertTrue(os.path.isfile(path), "config.toml was not created in %s" % self.home)
        return _read(path)

    def gateway(self):
        fn = _need(self, "resolve_codex_gateway_config")
        return fn(copy.deepcopy(mmm_v2.DEFAULT_POLICY), env={})

    def test_config_toml_declares_cockpit_provider(self):
        text = self.write(self.gateway())
        self.assertRegex(text, r'(?m)^\s*model_provider\s*=\s*"cockpit"\s*$')
        self.assertRegex(text, r'(?m)^\s*\[model_providers\.cockpit\]\s*$')
        self.assertRegex(text, r'(?m)^\s*base_url\s*=\s*"http://localhost:60031/v1"\s*$')
        self.assertRegex(text, r'(?m)^\s*env_key\s*=\s*"MMM_CODEX_API_KEY"\s*$')
        self.assertRegex(text, r'(?m)^\s*wire_api\s*=\s*"responses"\s*$')
        self.assertRegex(text, r'(?m)^\s*supports_websockets\s*=\s*false\s*$')

    def test_config_toml_is_valid_toml(self):
        try:
            import tomllib
        except ImportError:  # pragma: no cover (py < 3.11)
            self.skipTest("tomllib unavailable")
        data = tomllib.loads(self.write(self.gateway()))
        self.assertEqual(data.get("model_provider"), "cockpit")
        prov = (data.get("model_providers") or {}).get("cockpit") or {}
        self.assertEqual(prov.get("env_key"), "MMM_CODEX_API_KEY")
        self.assertIs(prov.get("supports_websockets"), False)

    def test_never_writes_any_api_key_value(self):
        cfg = self.gateway()
        if isinstance(cfg, dict):
            cfg = dict(cfg)
            cfg["api_key"] = "agt_codex_leak_should_never_land_1"
            cfg["token"] = "sk-leak-should-never-land-2"
        text = self.write(cfg)
        self.assertNotIn("agt_codex_", text)
        self.assertNotIn("sk-leak", text)
        self.assertNotRegex(text, r'(?i)(?:api_key|token|bearer)\s*=')


class TestCodexApiKeyResolution(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="mmm-cdxkey-", ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)

    def auth_json(self, value):
        path = os.path.join(self._tmp.name, "auth-%d.json" % next(_COUNTER))
        _write(path, json.dumps({"OPENAI_API_KEY": value}))
        return path

    def resolve(self, env=None, auth_json_path=None):
        fn = _need(self, "resolve_codex_api_key")
        return fn(env=env, auth_json_path=auth_json_path)

    def test_prefers_mmm_codex_api_key(self):
        key, source = self.resolve(env={"MMM_CODEX_API_KEY": "agt_codex_primary_1",
                                        "OPENAI_API_KEY": "agt_codex_secondary_2"})
        self.assertEqual(key, "agt_codex_primary_1")
        self.assertEqual(source, "env:MMM_CODEX_API_KEY")

    def test_openai_env_accepted_only_with_cockpit_prefix(self):
        key, source = self.resolve(env={"OPENAI_API_KEY": "agt_codex_from_openai_env"})
        self.assertEqual(key, "agt_codex_from_openai_env")
        self.assertTrue(source)

    def test_openai_env_rejects_legacy_sk_key(self):
        self.assertEqual(self.resolve(env={"OPENAI_API_KEY": "sk-4e149legacylegacy"}), (None, None))

    def test_auth_json_accepted_only_with_cockpit_prefix(self):
        key, source = self.resolve(env={}, auth_json_path=self.auth_json("agt_codex_from_auth_json"))
        self.assertEqual(key, "agt_codex_from_auth_json")
        self.assertTrue(source)

    def test_auth_json_rejects_legacy_sk_key(self):
        res = self.resolve(env={}, auth_json_path=self.auth_json("sk-4e149legacylegacy"))
        self.assertEqual(res, (None, None))

    def test_env_beats_auth_json(self):
        key, _src = self.resolve(env={"MMM_CODEX_API_KEY": "agt_codex_env_wins"},
                                 auth_json_path=self.auth_json("agt_codex_file_loses"))
        self.assertEqual(key, "agt_codex_env_wins")

    def test_nothing_matches_returns_none_pair(self):
        missing = os.path.join(self._tmp.name, "does-not-exist.json")
        self.assertEqual(self.resolve(env={}, auth_json_path=missing), (None, None))


# ==========================================================================
# 2. auth classification, redaction, budget non-billing
# ==========================================================================
class TestAuthClassificationAndRedaction(unittest.TestCase):
    def test_401_invalid_api_key_is_auth_exit_7(self):
        res = mmm_v2.classify_error_text("unexpected status 401 Unauthorized: Invalid API key")
        self.assertEqual(tuple(res), ("auth", "invalid_api_key", 7))

    def test_rate_limit_still_quota_control(self):
        res = mmm_v2.classify_error_text("unexpected status 429 Too Many Requests: rate limit exceeded")
        self.assertEqual(res[0], "quota")

    def test_redact_secrets_strips_cockpit_and_sk_tokens(self):
        fn = _need(self, "redact_secrets")
        out = fn("Bearer agt_codex_abc123456789 and sk-secret999999 ok")
        self.assertNotIn("agt_codex_abc123456789", out)
        self.assertNotIn("abc123456789", out)
        self.assertNotIn("sk-secret999999", out)
        self.assertNotIn("secret999999", out)
        self.assertIn("ok", out)

    def test_redact_secrets_leaves_plain_text_alone(self):
        fn = _need(self, "redact_secrets")
        self.assertEqual(fn("plain message without secrets"), "plain message without secrets")

    def test_orca_redact_sensitive_strips_cockpit_token(self):
        import mmm_orca
        out = mmm_orca._redact_sensitive("key=agt_codex_secret998877")
        self.assertNotIn("agt_codex_secret998877", out)
        self.assertNotIn("secret998877", out)

    def test_orca_sanitize_tool_summary_hides_cockpit_token_in_path(self):
        import mmm_orca
        out = mmm_orca.sanitize_tool_summary("read", {"path": "agt_codex_secret998877.txt"})
        self.assertNotIn("agt_codex_secret998877", out)
        self.assertNotIn("secret998877", out)


class TestAuthFailureIsNotABillableRound(unittest.TestCase):
    @staticmethod
    def rows(*reasons):
        out = []
        for i, reason in enumerate(reasons, 1):
            out.append(("events.jsonl", i, {
                "block": "b1", "event": "exit", "role": "writer", "model": "gpt-6.2-sol",
                "run_id": "run-%d" % i, "schema_version": 2, "rc": 7 if reason == "auth" else 0,
                "final_status": "error" if reason == "auth" else "ok", "reason": reason,
            }))
        return out

    def test_writer_auth_exit_does_not_increment_effective_rounds(self):
        bud = mmm_v2.compute_block_budget("b1", self.rows("auth"), None)
        self.assertEqual(bud["effective_rounds"], 0, bud)

    def test_repeated_auth_exits_never_exhaust_repair_budget(self):
        bud = mmm_v2.compute_block_budget("b1", self.rows("auth", "auth", "auth", "auth", "auth", "auth"), None)
        self.assertEqual(bud["effective_rounds"], 0, bud)
        self.assertLess(bud["effective_rounds"], bud["effective_limit"])

    def test_quota_exit_control_is_not_billed(self):
        bud = mmm_v2.compute_block_budget("b1", self.rows("quota"), None)
        self.assertEqual(bud["effective_rounds"], 0, bud)

    def test_normal_writer_exit_control_is_billed(self):
        bud = mmm_v2.compute_block_budget("b1", self.rows("normal"), None)
        self.assertEqual(bud["effective_rounds"], 1, bud)


# ==========================================================================
# 3. Codex JSONL parser + live watchdog
# ==========================================================================
class TestCodexJsonlParser(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="mmm-cdxparse-", ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name

    def parse(self, *events, stderr="", last_msg=None):
        fn = _need(self, "parse_codex_jsonl_file")
        jl = os.path.join(self.dir, "events-%d.jsonl" % next(_COUNTER))
        err = os.path.join(self.dir, "stderr-%d.log" % next(_COUNTER))
        out = os.path.join(self.dir, "out-%d.md" % next(_COUNTER))
        _write(jl, _jsonl(*events))
        _write(err, stderr)
        lm = None
        if last_msg is not None:
            lm = os.path.join(self.dir, "last-%d.txt" % next(_COUNTER))
            _write(lm, last_msg)
        res = fn(jl, err, out, last_msg_path=lm, write_out=True)
        self.assertIsInstance(res, dict, res)
        return res, out

    def test_success_with_benign_metadata_warning(self):
        res, out = self.parse(
            {"type": "thread.started", "thread_id": "t-1"},
            {"type": "item.completed", "item": {"id": "i0", "type": "error",
                                                "message": "Model metadata for gpt-6.2-sol not found",
                                                "text": "Model metadata for gpt-6.2-sol not found"}},
            {"type": "turn.started"},
            {"type": "item.completed", "item": {"id": "i1", "type": "command_execution", "command": "pytest",
                                                "exit_code": 0, "status": "completed"}},
            {"type": "item.completed", "item": {"id": "i2", "type": "file_change", "status": "completed",
                                                "changes": [{"path": "src/a.py", "kind": "update"}]}},
            {"type": "item.completed", "item": {"id": "i3", "type": "agent_message", "text": "All green"}},
            {"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 5}},
            stderr="WARN codex_core: Model metadata for gpt-6.2-sol not found. Defaulting to fallback.\n",
        )
        self.assertEqual(res["final_status"], "ok", res)
        self.assertEqual(res["last_text"], "All green", res)
        blob = repr(res.get("tool_calls"))
        self.assertIn("command_execution", blob, res)
        self.assertIn("file_change", blob, res)
        self.assertEqual(_read(out).strip(), "All green")

    def test_last_message_file_fallback(self):
        res, out = self.parse(
            {"type": "thread.started", "thread_id": "t-2"},
            {"type": "turn.started"},
            {"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}},
            last_msg="Final answer\n",
        )
        self.assertEqual(res["final_status"], "ok", res)
        self.assertEqual(res["last_text"], "Final answer", res)
        self.assertEqual(_read(out).strip(), "Final answer")

    def test_turn_failed_401_is_auth_and_redacts_leaked_key(self):
        res, _out = self.parse(
            {"type": "thread.started", "thread_id": "t-3"},
            {"type": "turn.started"},
            {"type": "turn.failed", "error": {
                "message": "unexpected status 401 Unauthorized: Invalid API key agt_codex_xyz12345"}},
        )
        self.assertEqual(res["final_status"], "error", res)
        self.assertEqual(res["reason"], "auth", res)
        self.assertEqual(res["error_subtype"], "invalid_api_key", res)
        self.assertTrue(res.get("error_message"), res)
        self.assertNotIn("agt_codex_xyz12345", str(res["error_message"]))
        self.assertNotIn("xyz12345", str(res["error_message"]))

    def test_turn_failed_429_is_quota(self):
        res, _out = self.parse(
            {"type": "turn.started"},
            {"type": "turn.failed", "error": {"message": "unexpected status 429 Too Many Requests: rate limit exceeded"}},
        )
        self.assertEqual(res["final_status"], "error", res)
        self.assertEqual(res["reason"], "quota", res)

    def test_turn_failed_503_is_transient_network(self):
        res, _out = self.parse(
            {"type": "turn.started"},
            {"type": "turn.failed", "error": {"message": "unexpected status 503 Service Unavailable: overloaded"}},
        )
        self.assertEqual(res["final_status"], "error", res)
        self.assertEqual(res["reason"], "network", res)
        self.assertEqual(res["error_subtype"], "upstream_transient", res)


class TestCodexWatchdogStream(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="mmm-cdxwd-", ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.log = os.path.join(self._tmp.name, "stream.jsonl")
        _write(self.log, "")
        self.state = mmm_v2.StreamWatchdogState(100.0)
        self.events = []

    def cb(self, name, **kw):
        self.events.append((name, kw))

    def feed(self, obj, now_ts):
        with open(self.log, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(obj) + "\n")
        self.state.poll_file(self.log, now_ts, runner_kind="codex", on_event=self.cb)

    def names(self):
        return [n for n, _kw in self.events]

    def test_reasoning_start_marks_pure_thinking_and_emits_thinking(self):
        self.feed({"type": "item.started", "item": {"type": "reasoning", "text": "thinking..."}}, 110.0)
        self.assertEqual(self.state.pure_thinking_since, 110.0)
        self.assertTrue(self.state.saw_thinking)
        self.assertIn("thinking", self.names(), self.events)

    def test_command_completion_clears_thinking_and_advances_progress(self):
        self.feed({"type": "item.started", "item": {"type": "reasoning", "text": "thinking..."}}, 110.0)
        self.assertEqual(self.state.pure_thinking_since, 110.0)
        self.feed({"type": "item.completed", "item": {"type": "command_execution", "command": "pytest -q"}}, 130.0)
        self.assertIsNone(self.state.pure_thinking_since)
        self.assertEqual(self.state.last_substantive_ts, 130.0)
        ends = [kw for n, kw in self.events if n == "tool_end"]
        self.assertTrue(ends, self.events)
        self.assertEqual(ends[-1].get("tool_name"), "shell")

    def test_command_start_emits_shell_tool_start_with_command_args(self):
        self.feed({"type": "item.started", "item": {"type": "command_execution", "command": "pytest -q"}}, 120.0)
        starts = [kw for n, kw in self.events if n == "tool_start"]
        self.assertTrue(starts, self.events)
        self.assertEqual(starts[-1].get("tool_name"), "shell")
        self.assertEqual(starts[-1].get("tool_args"), {"command": "pytest -q"})

    def test_file_change_clears_thinking_and_emits_edit_event(self):
        self.feed({"type": "item.started", "item": {"type": "reasoning", "text": "hmm"}}, 110.0)
        self.assertEqual(self.state.pure_thinking_since, 110.0)
        self.feed({"type": "item.completed", "item": {"type": "file_change", "changes": [{"path": "app.py"}]}}, 125.0)
        self.assertIsNone(self.state.pure_thinking_since)
        self.assertEqual(self.state.last_substantive_ts, 125.0)
        self.assertTrue(any(kw.get("tool_name") == "edit" for _n, kw in self.events), self.events)

    def test_codex_stream_never_sets_boundary_violation(self):
        self.feed({"type": "item.completed", "item": {"type": "command_execution", "command": "echo hi"}}, 105.0)
        self.assertIsNone(self.state.boundary_violation)


# ==========================================================================
# 4. mmm-block run / exec end-to-end with fake codex / fake pi shims
# ==========================================================================
_CODEX_STUB_PY = r'''# -*- coding: utf-8 -*-
import json, os, sys, time
CAP = r"__MMM_CAPTURE__"
MSG = "__MMM_MSG__"

def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()

home = os.environ.get("CODEX_HOME")
cfg_text = None
if home and os.path.isfile(os.path.join(home, "config.toml")):
    with open(os.path.join(home, "config.toml"), encoding="utf-8", errors="replace") as fh:
        cfg_text = fh.read()
stdin_text = ""
try:
    if not sys.stdin.isatty():
        stdin_text = sys.stdin.read()
except Exception:
    pass
rec = {
    "argv": sys.argv[1:],
    "cwd": os.path.realpath(os.getcwd()),
    "codex_home": home,
    "codex_home_real": os.path.realpath(home) if home else None,
    "codex_home_exists": bool(home and os.path.isdir(home)),
    "config_toml": cfg_text,
    "api_key": os.environ.get("MMM_CODEX_API_KEY"),
    "stdin": stdin_text,
}
os.makedirs(CAP, exist_ok=True)
with open(os.path.join(CAP, "cap-%020d.json" % time.time_ns()), "w", encoding="utf-8") as fh:
    json.dump(rec, fh, ensure_ascii=False)

os.makedirs("src", exist_ok=True)
with open(os.path.join("src", "codex_made.py"), "w", encoding="utf-8", newline="\n") as fh:
    fh.write("VALUE = 'written by fake codex'\n")

if "-o" in sys.argv or "--output-last-message" in sys.argv:
    flag = "-o" if "-o" in sys.argv else "--output-last-message"
    i = sys.argv.index(flag)
    if i + 1 < len(sys.argv):
        with open(sys.argv[i + 1], "w", encoding="utf-8", newline="\n") as fh:
            fh.write(MSG + "\n")

emit({"type": "thread.started", "thread_id": "thread-fake-1"})
emit({"type": "turn.started"})
emit({"type": "item.started", "item": {"id": "i1", "type": "command_execution", "command": "pytest -q", "status": "in_progress"}})
emit({"type": "item.completed", "item": {"id": "i1", "type": "command_execution", "command": "pytest -q", "exit_code": 0, "status": "completed"}})
emit({"type": "item.completed", "item": {"id": "i2", "type": "file_change", "status": "completed",
                                         "changes": [{"path": "src/codex_made.py", "kind": "add"}]}})
emit({"type": "item.completed", "item": {"id": "i3", "type": "agent_message", "text": MSG}})
emit({"type": "turn.completed", "usage": {"input_tokens": 10, "cached_input_tokens": 0, "output_tokens": 5}})
sys.exit(0)
'''


def _make_cmd_shim(root, name, body_py, replacements):
    stub = os.path.join(root, name + ".py")
    body = body_py
    for key, val in replacements.items():
        body = body.replace(key, val)
    _write(stub, body)
    cmd = '@echo off\r\nset PYTHONUNBUFFERED=1\r\n"%s" -X utf8 -I "%s" %%*\r\nexit /b %%ERRORLEVEL%%\r\n' % (
        sys.executable, stub)
    path = os.path.join(root, name + ".cmd")
    _write(path, cmd)
    return path


_PI_STUB_PY = r'''# -*- coding: utf-8 -*-
import json, sys
sys.stdout.write(json.dumps({"type": "message", "message": {"role": "assistant",
                 "content": [{"type": "text", "text": "VERDICT: PASS"}]}}) + "\n")
sys.stdout.write(json.dumps({"type": "agent_end", "stopReason": "stop"}) + "\n")
sys.exit(0)
'''


class CodexCockpitFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="mmm-cdx-", ignore_cleanup_errors=True)
        root = cls._tmp.name
        cls.root = root
        cls.repo = os.path.join(root, "repo")
        cls.coord = os.path.join(root, "coord")
        cls.wt_root = os.path.join(root, "wt")
        cls.capture_dir = os.path.join(root, "capture")
        cls.fake_home = os.path.join(root, "isolated-home")
        os.makedirs(cls.repo)
        os.makedirs(cls.coord)
        os.makedirs(cls.fake_home)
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
        cls.codex_cmd = _make_cmd_shim(root, "codex-stub", _CODEX_STUB_PY, {
            "__MMM_CAPTURE__": cls.capture_dir.replace("\\", "\\\\"),
            "__MMM_MSG__": MSG_MARKER,
        })
        cls.pi_cmd = _make_cmd_shim(root, "pi-stub", _PI_STUB_PY, {})
        cls.env = os.environ.copy()
        for k in list(cls.env):
            if k.startswith("MMM_CODEX") or k.startswith("MMM_GPT") or k in ("OPENAI_API_KEY", "CODEX_HOME"):
                cls.env.pop(k, None)
        cls.env["MMM_COORD_OWNER"] = "test-coord"
        cls.env["MMM_PI_BIN"] = cls.pi_cmd
        cls.env["MMM_TEST_MODE"] = "1"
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

    def run_env(self, key=None, **extra):
        """Per-call env: fake codex shim, hermetic HOME (no real ~/.codex/auth.json), optional fake key."""
        env = {
            "MMM_CODEX_BIN": self.codex_cmd,
            "USERPROFILE": self.fake_home,
            "HOME": self.fake_home,
        }
        for k in ("MMM_CODEX_API_KEY", "OPENAI_API_KEY", "CODEX_HOME"):
            env[k] = ""
        if key is not None:
            env["MMM_CODEX_API_KEY"] = key
        env.update(extra)
        # an empty string is "unset" for our purposes; make that literal for the child
        return env

    def mmm_env(self, args, key=None, timeout=180, **extra):
        env = self.run_env(key=key, **extra)
        merged = dict(self.env)
        merged.update(env)
        for k in ("MMM_CODEX_API_KEY", "OPENAI_API_KEY", "CODEX_HOME"):
            if merged.get(k) == "":
                merged.pop(k, None)
        return _run([sys.executable, "-X", "utf8", "-I", MMM_BLOCK_PATH, *args],
                    cwd=self.repo, env=merged, timeout=timeout)

    def bd(self, block):
        return os.path.join(self.coord, "blocks", block)

    def new_block(self, name, risk="normal"):
        proc = self.mmm(["new", name, "--risk", risk, "--no-clone-deps"])
        self.assertEqual(proc.returncode, 0, _show(proc))
        wt = _worktree(self.repo, name)
        _write(os.path.join(self.bd(name), "allowed.txt"), "README.md\nsrc/*\ntests/*\n*\n")
        return wt

    def no_tdd(self, block):
        proc = self.mmm(["no-tdd", block, "--reason", "audit exemption for harness"])
        self.assertEqual(proc.returncode, 0, _show(proc))

    def writer_block(self, name):
        wt = self.new_block(name)
        self.no_tdd(name)
        prompt = os.path.join(self.bd(name), "PROMPT.md")
        _write(prompt, "Implement the feature described in the block.\n")
        return wt, prompt

    def events(self, block=None, kind=None):
        rows = _read_events(self.coord)
        if block is not None:
            rows = [r for r in rows if r.get("block") == block]
        if kind is not None:
            rows = [r for r in rows if r.get("event") == kind]
        return rows

    def budget(self, block):
        rows = [("events.jsonl", i, r) for i, r in enumerate(_read_events(self.coord), 1)]
        return mmm_v2.compute_block_budget(block, rows, None)

    def captures(self):
        if not os.path.isdir(self.capture_dir):
            return []
        rows = []
        for name in sorted(os.listdir(self.capture_dir)):
            with open(os.path.join(self.capture_dir, name), encoding="utf-8") as fh:
                rows.append(json.load(fh))
        return rows

    def reset_captures(self):
        _rmtree(self.capture_dir)

    def dry_argv(self, proc):
        self.assertEqual(proc.returncode, 0, _show(proc))
        lines = [ln for ln in (proc.stdout or "").splitlines() if ln.strip().startswith("[")]
        self.assertTrue(lines, "dry-run printed no argv JSON\n" + _show(proc))
        argv = json.loads(lines[-1])
        self.assertIsInstance(argv, list)
        return argv

    def has_exe(self, argv, exe_path):
        target = _norm(exe_path)
        return any(isinstance(a, str) and a.lower().endswith((".cmd", ".exe", ".bat", ".py", ".js"))
                   and _norm(a) == target for a in argv)

    def assert_codex_config(self, cap):
        cfg = cap["config_toml"]
        self.assertIsNotNone(cfg, "fake codex saw no CODEX_HOME/config.toml: %r" % cap)
        self.assertRegex(cfg, r'(?m)^\s*supports_websockets\s*=\s*false\s*$')
        self.assertRegex(cfg, r'(?m)^\s*base_url\s*=\s*"http://localhost:60031/v1"\s*$')
        self.assertRegex(cfg, r'(?m)^\s*env_key\s*=\s*"MMM_CODEX_API_KEY"\s*$')
        self.assertNotIn(FAKE_KEY, cfg)


class TestRunWriterDryRun(CodexCockpitFixture):
    def test_writer_dry_run_uses_codex_without_api_key(self):
        _wt, prompt = self.writer_block("cdx-dry-writer")
        proc = self.mmm_env(["run", "cdx-dry-writer", "--role", "writer", "--model", "gpt-6.2-sol",
                             "--prompt-file", prompt, "--dry-run"], key=None)
        argv = self.dry_argv(proc)
        self.assertTrue(self.has_exe(argv, self.codex_cmd), "argv must start with MMM_CODEX_BIN: %r" % argv)
        self.assertFalse(self.has_exe(argv, self.pi_cmd), "writer must not use pi: %r" % argv)
        for token in ("exec", "--ephemeral", "--skip-git-repo-check", "--ignore-rules",
                      "--sandbox", "workspace-write", "--json", "-m"):
            self.assertIn(token, argv, "missing %r in %r" % (token, argv))
        self.assertNotIn("--ignore-user-config", argv)
        self.assertNotIn("danger-full-access", argv)
        self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", argv)

    def test_writer_dry_run_never_prints_the_api_key(self):
        _wt, prompt = self.writer_block("cdx-dry-secret")
        secret = "agt_codex_dry_secret_777"
        proc = self.mmm_env(["run", "cdx-dry-secret", "--role", "writer", "--model", "gpt-6.2-sol",
                             "--prompt-file", prompt, "--dry-run"], key=secret)
        argv = self.dry_argv(proc)
        self.assertTrue(self.has_exe(argv, self.codex_cmd), argv)
        self.assertNotIn(secret, proc.stdout or "")
        self.assertNotIn(secret, proc.stderr or "")

    def test_test_writer_dry_run_uses_codex(self):
        self.new_block("cdx-dry-tw")
        prompt = os.path.join(self.bd("cdx-dry-tw"), "PROMPT.md")
        _write(prompt, "Write the failing tests.\n")
        proc = self.mmm_env(["run", "cdx-dry-tw", "--role", "test-writer", "--model", "gpt-6.2-sol",
                             "--prompt-file", prompt, "--dry-run"], key=None)
        argv = self.dry_argv(proc)
        self.assertTrue(self.has_exe(argv, self.codex_cmd), argv)
        self.assertFalse(self.has_exe(argv, self.pi_cmd), argv)

    def test_env_pi_override_keeps_writer_on_pi(self):
        _wt, prompt = self.writer_block("cdx-dry-pi")
        proc = self.mmm_env(["run", "cdx-dry-pi", "--role", "writer", "--model", "gpt-6.2-sol",
                             "--prompt-file", prompt, "--dry-run"], key=None, MMM_GPT_WRITER_RUNNER="pi")
        argv = self.dry_argv(proc)
        self.assertTrue(self.has_exe(argv, self.pi_cmd), argv)
        self.assertFalse(self.has_exe(argv, self.codex_cmd), argv)


class TestRunWriterMissingKey(CodexCockpitFixture):
    def test_missing_key_fails_before_spawn_and_costs_no_round(self):
        wt, prompt = self.writer_block("cdx-nokey")
        self.reset_captures()
        before = self.budget("cdx-nokey")
        out = os.path.join(self.bd("cdx-nokey"), "out-nokey.md")
        proc = self.mmm_env(["run", "cdx-nokey", "--role", "writer", "--model", "gpt-6.2-sol",
                             "--prompt-file", prompt, "--out", out], key=None)
        self.assertEqual(proc.returncode, 7, _show(proc))
        self.assertEqual(self.captures(), [], "codex must NOT be spawned without a Cockpit key")
        exits = self.events("cdx-nokey", "exit")
        self.assertTrue(exits, "missing exit event\n" + _show(proc))
        last = exits[-1]
        self.assertEqual(last.get("reason"), "auth", last)
        self.assertEqual(last.get("error_subtype"), "missing_api_key", last)
        after = self.budget("cdx-nokey")
        self.assertEqual(after["effective_rounds"], before["effective_rounds"], (before, after))
        self.assertNotIn("agt_codex_", (proc.stdout or "") + (proc.stderr or ""))


class TestRunWriterNativeCodex(CodexCockpitFixture):
    def test_writer_runs_native_codex_with_isolated_home_and_cleans_up(self):
        wt, prompt = self.writer_block("cdx-run-ok")
        self.reset_captures()
        out = os.path.join(self.bd("cdx-run-ok"), "out-ok.md")
        proc = self.mmm_env(["run", "cdx-run-ok", "--role", "writer", "--model", "gpt-6.2-sol",
                             "--prompt-file", prompt, "--out", out], key=FAKE_KEY,
                            MMM_CODEX_MODEL_MAP="gpt-6.2-sol=gpt-5.4")
        self.assertEqual(proc.returncode, 0, _show(proc))
        caps = self.captures()
        self.assertEqual(len(caps), 1, "fake codex should run exactly once: %r" % caps)
        cap = caps[0]
        # ---- isolated CODEX_HOME seen by the child --------------------------
        self.assertTrue(cap["codex_home"], "CODEX_HOME was not set for codex")
        self.assertTrue(cap["codex_home_exists"], "CODEX_HOME must exist while codex runs")
        self.assertFalse(_is_under(cap["codex_home_real"], tempfile.gettempdir()),
                         "CODEX_HOME must not live under the system temp dir: %s" % cap["codex_home_real"])
        self.assert_codex_config(cap)
        self.assertEqual(cap["api_key"], FAKE_KEY)
        # ---- argv + cwd -------------------------------------------------------
        argv = cap["argv"]
        for token in ("exec", "--ephemeral", "--skip-git-repo-check", "--ignore-rules",
                      "--sandbox", "workspace-write", "--json", "-m"):
            self.assertIn(token, argv, "missing %r in %r" % (token, argv))
        self.assertEqual(argv[argv.index("-m") + 1], "gpt-5.4", argv)
        self.assertNotIn("--ignore-user-config", argv)
        self.assertNotIn("danger-full-access", argv)
        self.assertNotIn(FAKE_KEY, " ".join(argv))
        self.assertEqual(_norm(cap["cwd"]), _norm(wt))
        # ---- post-run: cleaned up, output captured, key never persisted -----
        self.assertFalse(os.path.exists(cap["codex_home"]), "CODEX_HOME must be deleted in finally")
        self.assertTrue(os.path.isfile(out), "out file missing\n" + _show(proc))
        self.assertIn(MSG_MARKER, _read(out))
        self.assertTrue(os.path.isfile(os.path.join(wt, "src", "codex_made.py")))
        events_raw = _read(os.path.join(self.coord, "events.jsonl"))
        self.assertNotIn(FAKE_KEY, events_raw)
        for name in os.listdir(self.bd("cdx-run-ok")):
            path = os.path.join(self.bd("cdx-run-ok"), name)
            if os.path.isfile(path) and name.startswith("run-"):
                self.assertNotIn(FAKE_KEY, _read(path), "key leaked into %s" % name)
        exits = self.events("cdx-run-ok", "exit")
        self.assertTrue(exits, "missing exit event")
        self.assertEqual(exits[-1].get("final_status"), "ok", exits[-1])


class TestReadOnlyRolesStayOnPi(CodexCockpitFixture):
    def assert_pi_guard(self, argv):
        self.assertTrue(self.has_exe(argv, self.pi_cmd), "reviewer must use MMM_PI_BIN: %r" % argv)
        self.assertFalse(self.has_exe(argv, self.codex_cmd), "reviewer must NEVER use codex: %r" % argv)
        self.assertTrue(any(isinstance(a, str) and a.replace("\\", "/").endswith("pi_ro_guard.ts") for a in argv),
                        "pi_ro_guard.ts missing: %r" % argv)
        self.assertIn("--tools", argv)
        self.assertEqual(argv[argv.index("--tools") + 1], "read,grep,find,ls", argv)
        self.assertNotIn("exec", argv)

    def test_run_reviewer_dry_run_still_pi_with_guard(self):
        self.new_block("cdx-rev-dry")
        prompt = os.path.join(self.bd("cdx-rev-dry"), "PROMPT.md")
        _write(prompt, "Review the current HEAD.\n")
        proc = self.mmm_env(["run", "cdx-rev-dry", "--role", "reviewer", "--model", "gpt-6.2-astra",
                             "--prompt-file", prompt, "--dry-run"], key=FAKE_KEY,
                            MMM_GPT_WRITER_RUNNER="codex", MMM_GPT_REVIEWER_RUNNER="codex")
        self.assert_pi_guard(self.dry_argv(proc))

    def test_exec_reviewer_dry_run_still_pi_with_guard(self):
        cwd = os.path.join(self.root, "exec-rev-cwd")
        os.makedirs(cwd, exist_ok=True)
        prompt = os.path.join(self.root, "exec-rev-prompt.md")
        _write(prompt, "Review this tree.\n")
        out = os.path.join(self.root, "exec-rev-out", "out.md")
        proc = self.mmm_env(["exec", "--role", "reviewer", "--model", "gpt-6.2-astra", "--cwd", cwd,
                             "--prompt-file", prompt, "--out", out, "--dry-run"], key=FAKE_KEY,
                            MMM_GPT_WRITER_RUNNER="codex", MMM_GPT_REVIEWER_RUNNER="codex")
        self.assert_pi_guard(self.dry_argv(proc))


class TestExecWriterNativeCodex(CodexCockpitFixture):
    def test_exec_writer_runs_codex_and_cleans_up_home(self):
        cwd = os.path.join(self.root, "exec-writer-cwd")
        os.makedirs(cwd, exist_ok=True)
        prompt = os.path.join(self.root, "exec-writer-prompt.md")
        _write(prompt, "Create src/codex_made.py.\n")
        out_dir = os.path.join(self.root, "exec-writer-out")
        out = os.path.join(out_dir, "out.md")
        self.reset_captures()
        proc = self.mmm_env(["exec", "--role", "writer", "--model", "gpt-6.2-sol", "--cwd", cwd,
                             "--prompt-file", prompt, "--out", out], key=FAKE_KEY)
        self.assertEqual(proc.returncode, 0, _show(proc))
        caps = self.captures()
        self.assertEqual(len(caps), 1, "fake codex should run exactly once: %r" % caps)
        cap = caps[0]
        self.assertTrue(cap["codex_home_exists"])
        self.assertFalse(_is_under(cap["codex_home_real"], tempfile.gettempdir()),
                         "CODEX_HOME must not live under the system temp dir: %s" % cap["codex_home_real"])
        self.assert_codex_config(cap)
        self.assertEqual(cap["api_key"], FAKE_KEY)
        for token in ("exec", "--json", "--ephemeral", "--skip-git-repo-check", "--sandbox", "workspace-write"):
            self.assertIn(token, cap["argv"], cap["argv"])
        self.assertNotIn("--ignore-user-config", cap["argv"])
        self.assertNotIn("danger-full-access", cap["argv"])
        self.assertEqual(_norm(cap["cwd"]), _norm(cwd))
        self.assertFalse(os.path.exists(cap["codex_home"]), "temp codex-home must be removed after exec")
        self.assertTrue(os.path.isfile(out), "out file missing\n" + _show(proc))
        self.assertIn(MSG_MARKER, _read(out))
        for name in os.listdir(out_dir):
            path = os.path.join(out_dir, name)
            if os.path.isfile(path):
                self.assertNotIn(FAKE_KEY, _read(path), "key leaked into %s" % name)


if __name__ == "__main__":
    unittest.main()
