"""Offline RED-first tests for multi-model-mode v2.5.0 (models lineup + exec-only Grok researcher).

Contracts covered:
  1. models-policy.json / mmm_v2.DEFAULT_POLICY lineup parity (gemini-4-hydrogen, gpt-6.3-astra, researcher role)
  2. mmm_v2 search-tool audit, stream watchdog and guard-canary ``search=`` verification
  3. real Node.js execution of scripts/pi_ro_guard.ts with MMM_RO_ALLOW_SEARCH 0/1
  4. ``mmm-block exec --role researcher`` end-to-end (dry-run argv + stub ``pi`` subprocess runs)

Pure standard library, 100% offline, all scratch data lives in tempfile directories.
"""

import importlib.machinery
import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS_DIR))
import mmm_orca
import mmm_v2

SKILL_DIR = SCRIPTS_DIR.parent
MMM_BLOCK_PATH = SCRIPTS_DIR / "mmm-block"
GUARD_TS = SCRIPTS_DIR / "pi_ro_guard.ts"
POLICY_JSON = SKILL_DIR / "config" / "models-policy.json"

SEARCH_TOOLS = (
    "grok_web_search",
    "grok_x_keyword_search",
    "grok_x_semantic_search",
    "grok_x_user_search",
    "grok_x_thread_fetch",
)
CLEAN_SEARCH_ARGS = {
    "grok_web_search": {"query": "latest release", "allowedDomains": ["example.com"]},
    "grok_x_keyword_search": {"query": "release notes", "handles": ["demo"]},
    "grok_x_semantic_search": {"query": "what changed"},
    "grok_x_user_search": {"query": "demo", "username": "demo"},
    "grok_x_thread_fetch": {"url": "https://example.com/status/1"},
}


def _load_mmm_block_module():
    saved = list(sys.path)
    try:
        loader = importlib.machinery.SourceFileLoader("mmm_block_v25_under_test", str(MMM_BLOCK_PATH))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        return mod
    finally:
        sys.path[:] = saved


def _policies():
    with open(POLICY_JSON, encoding="utf-8") as fh:
        file_policy = json.load(fh)
    return (("models-policy.json", file_policy), ("DEFAULT_POLICY", mmm_v2.DEFAULT_POLICY))


def _show(proc):
    return "rc=%s\nSTDOUT:\n%s\nSTDERR:\n%s" % (proc.returncode, proc.stdout, proc.stderr)


# ---------------------------------------------------------------------------
# 1. Policy & model lineup parity
# ---------------------------------------------------------------------------
class TestPolicyLineupParity(unittest.TestCase):
    def test_gemini_family(self):
        for label, pol in _policies():
            with self.subTest(policy=label):
                fam = pol["families"]["gemini"]
                self.assertEqual(fam["primary"], "gemini-4-neon")
                self.assertEqual(fam.get("fast"), "gemini-helium")
                self.assertEqual(fam["fallbacks"], ["gemini-4-carbon", "gemini-helium", "gemini-4-hydrogen"])
                self.assertNotIn("gemini-4-argon", fam["fallbacks"])
                self.assertEqual(set(fam["high_risk_reviewers"]), {"gemini-4-neon", "gemini-4-carbon"})
                self.assertNotIn("gemini-helium", fam["high_risk_reviewers"])
                self.assertNotIn("gemini-4-hydrogen", fam["high_risk_reviewers"])
                self.assertNotIn("gemini-4-argon", fam["high_risk_reviewers"])

    def test_gpt_family(self):
        for label, pol in _policies():
            with self.subTest(policy=label):
                fam = pol["families"]["gpt"]
                self.assertEqual(fam["primary"], "gpt-6.2-sol")
                self.assertEqual(fam.get("flagship"), "gpt-6.3-astra")
                self.assertEqual(fam["security_reviewer"], "gpt-6.3-astra")
                self.assertIn("gpt-6.3-astra", fam["fallbacks"])
                for m in ("gpt-6.3-astra", "gpt-6.2-astra", "gpt-6-astra"):
                    self.assertIn(m, fam["high_risk_reviewers"])

    def test_grok_family_and_routing(self):
        for label, pol in _policies():
            with self.subTest(policy=label):
                grok = pol["families"]["grok"]
                self.assertEqual(grok["primary"], "grok-4.7")
                self.assertEqual(grok["default_effort"].get("researcher"), "medium")
                routing = pol["routing"]
                self.assertEqual(routing.get("researcher"), ["grok-4.7", "grok-4.6"])
                self.assertEqual(routing["swarm_monitor"], ["gemini-helium", "gemini-4-hydrogen", "gemini-4-neon"])
                self.assertNotEqual(routing["test_writer"][0], "grok-4.7")
                self.assertIn("claude-sonnet-5-5", routing["test_writer"])
                self.assertIn("gpt-6.3-astra", routing["arbitrator_priority"])
                self.assertIn("gpt-6.3-astra", routing["windows_high_risk_isolated_reviewers"])
                self.assertEqual(
                    pol["watchdog_defaults"]["max_think_minutes_by_role"].get("researcher"), 8)

    def test_high_risk_reviewers_and_runner_kind(self):
        for label, pol in _policies():
            with self.subTest(policy=label):
                hr = set(mmm_v2.high_risk_reviewers_from_policy(pol))
                self.assertIn("gpt-6.3-astra", hr)
                self.assertNotIn("gemini-helium", hr)
                self.assertNotIn("gemini-4-hydrogen", hr)
                self.assertNotIn("gemini-4-argon", hr)
                self.assertEqual(mmm_v2.resolve_runner_kind(pol, "gpt", "researcher"), "pi")
                self.assertEqual(mmm_v2.resolve_runner_kind(pol, "grok", "researcher"), "pi")

    def test_mmm_block_model_family(self):
        mod = _load_mmm_block_module()
        self.assertEqual(mod.model_family("gemini-helium"), "gemini")
        self.assertEqual(mod.model_family("gemini-helium-xhigh"), "gemini")
        self.assertEqual(mod.model_family("helium"), "gemini")
        self.assertEqual(mod.model_family("helium-xhigh"), "gemini")
        self.assertEqual(mod.canonical_model_id("gemini-helium-xhigh"), "gemini-helium")
        self.assertEqual(mod.canonical_model_id("helium"), "gemini-helium")
        self.assertEqual(mod.canonical_model_id("helium-xhigh"), "gemini-helium")
        for non_gemini in ("heliumfoo", "helium-1-preview", "kyutai/helium-1-preview"):
            self.assertEqual(mod.model_family(non_gemini), "unknown", non_gemini)
        self.assertEqual(mod.model_family("gemini-4-hydrogen"), "gemini")
        self.assertEqual(mod.model_family("hydrogen"), "gemini")
        self.assertEqual(mod.model_family("gpt-6.3-astra"), "gpt")

    def test_gemini_helium_fast_tier_and_canonical_id(self):
        mod = _load_mmm_block_module()
        self.assertEqual(mod.model_family("gemini-helium"), "gemini")
        self.assertEqual(mod.model_family("gemini-helium-xhigh"), "gemini")
        self.assertEqual(mod.model_family("helium"), "gemini")
        self.assertEqual(mod.model_family("helium-xhigh"), "gemini")
        self.assertEqual(mod.canonical_model_id("gemini-helium-xhigh"), "gemini-helium")
        self.assertEqual(mod.canonical_model_id("helium"), "gemini-helium")
        self.assertEqual(mod.canonical_model_id("helium-xhigh"), "gemini-helium")
        for non_gemini in ("heliumfoo", "helium-1-preview", "kyutai/helium-1-preview"):
            self.assertEqual(mod.model_family(non_gemini), "unknown", non_gemini)
        for label, pol in _policies():
            with self.subTest(policy=label):
                self.assertNotIn("gemini-helium", mmm_v2.high_risk_reviewers_from_policy(pol))
                self.assertNotIn("gemini-4-hydrogen", mmm_v2.high_risk_reviewers_from_policy(pol))
        with open(POLICY_JSON, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), mmm_v2.DEFAULT_POLICY)

    def test_shipped_policy_matches_default_policy_exactly(self):
        with open(POLICY_JSON, encoding="utf-8") as fh:
            file_policy = json.load(fh)
        self.assertEqual(file_policy, mmm_v2.DEFAULT_POLICY)


# ---------------------------------------------------------------------------
# 2. mmm_v2 search-tool audit, watchdog and canary
# ---------------------------------------------------------------------------
class TestSearchAuditAndCanary(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="mmm-v25-audit-")
        self.cwd = os.path.realpath(self._tmp.name)
        Path(self.cwd, "inside.txt").write_text("x\n", encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def audit(self, calls, runner_kind="pi", **kw):
        return mmm_v2.audit_readonly_tool_calls(calls, runner_kind, self.cwd, [self.cwd], **kw)

    def test_search_tool_constant(self):
        self.assertEqual(mmm_v2.RO_SEARCH_TOOLS_PI, frozenset(SEARCH_TOOLS))

    def test_default_rejects_every_search_tool(self):
        for name in sorted(mmm_v2.RO_SEARCH_TOOLS_PI):
            with self.subTest(tool=name):
                viols = self.audit([(name, {"query": "test"})])
                self.assertEqual(viols, ["disallowed_tool:%s" % name])
                viols2 = self.audit([(name, {"query": "test"})], allow_search=False)
                self.assertEqual(viols2, ["disallowed_tool:%s" % name])

    def test_allow_search_accepts_clean_search_calls(self):
        for name in SEARCH_TOOLS:
            with self.subTest(tool=name):
                self.assertEqual(
                    self.audit([(name, CLEAN_SEARCH_ARGS[name])], allow_search=True), [])

    def test_allow_search_keeps_other_boundaries(self):
        for name, args in (("write", {"path": "inside.txt", "content": "x"}),
                           ("edit", {"path": "inside.txt"}),
                           ("bash", {"command": "echo hi"})):
            with self.subTest(tool=name):
                viols = self.audit([(name, args)], allow_search=True)
                self.assertEqual(viols, ["disallowed_tool:%s" % name])
        viols = self.audit([("read", {"path": "../secret.txt"})], allow_search=True)
        self.assertTrue(viols and viols[0].startswith("path_escape:"), viols)
        self.assertEqual(self.audit([("read", {"path": "inside.txt"})], allow_search=True), [])

    def test_allow_search_rejects_path_smuggling(self):
        for args in ({"query": "x", "path": "../secret"}, {"query": "x", "PATH": "/etc/passwd"}):
            with self.subTest(args=args):
                viols = self.audit([("grok_web_search", args)], allow_search=True)
                self.assertEqual(viols, ["search_tool_path_arg:grok_web_search"])

    def test_agy_runner_never_gets_search_tools(self):
        for name in SEARCH_TOOLS:
            with self.subTest(tool=name):
                viols = self.audit([(name, CLEAN_SEARCH_ARGS[name])], runner_kind="agy", allow_search=True)
                self.assertEqual(viols, ["disallowed_tool:%s" % name])

    # -- watchdog ------------------------------------------------------
    def _poll(self, events, allow_search):
        log = os.path.join(self.cwd, "pi-stream.jsonl")
        with open(log, "w", encoding="utf-8") as fh:
            for i, (tool, args) in enumerate(events):
                fh.write(json.dumps({"type": "tool_execution_start", "toolName": tool,
                                     "toolCallId": "c%d" % i, "args": args}) + "\n")
        st = mmm_v2.StreamWatchdogState(0.0, allow_search=allow_search)
        st.poll_file(log, 1.0, runner_kind="pi", cwd=self.cwd, allowed_roots=[self.cwd])
        return st

    def test_watchdog_search_gate(self):
        st = self._poll([("grok_web_search", {"query": "latest release"})], allow_search=False)
        self.assertEqual(st.boundary_violation, "disallowed_tool:grok_web_search")
        ok = self._poll([("grok_web_search", {"query": "latest release"})], allow_search=True)
        self.assertIsNone(ok.boundary_violation)
        bad_bash = self._poll([("bash", {"command": "echo hi"})], allow_search=True)
        self.assertTrue(bad_bash.boundary_violation)
        bad_path = self._poll([("grok_web_search", {"query": "x", "path": "."})], allow_search=True)
        self.assertTrue(bad_path.boundary_violation)

    # -- canary --------------------------------------------------------
    def test_canary_expected_search_true(self):
        base = "MMM_RO_GUARD_ACTIVE nonce=N1 sha256=S1 %s roots=/tmp/x\n"
        chk = lambda extra: mmm_v2.check_guard_canary(  # noqa: E731
            base % extra, "N1", "S1", expected_allow_search=True)
        self.assertTrue(chk("search=1"))
        self.assertFalse(chk("search=0"))
        self.assertFalse(chk(""))
        self.assertFalse(chk("search=0 search=1"))

    def test_canary_expected_search_false_and_none(self):
        base = "MMM_RO_GUARD_ACTIVE nonce=N1 sha256=S1 %s roots=/tmp/x\n"
        chk = lambda extra, exp: mmm_v2.check_guard_canary(  # noqa: E731
            base % extra, "N1", "S1", expected_allow_search=exp)
        self.assertTrue(chk("search=0", False))
        # B2 strict offline invariant: missing search= MUST be rejected when expected_allow_search=False!
        self.assertFalse(chk("", False))
        self.assertFalse(chk("search=1", False))
        self.assertFalse(chk("search=invalid", False))
        self.assertTrue(chk("", None))
        self.assertTrue(chk("search=0", None))
        self.assertTrue(mmm_v2.check_guard_canary(base % "", "N1", "S1"))

    def test_canary_rejects_contradictory_duplicate_and_roots_spoof(self):
        # Contradictory matching lines with same nonce must fail closed
        both = (
            "MMM_RO_GUARD_ACTIVE nonce=N1 sha256=S1 search=0 roots=/tmp/a\n"
            "MMM_RO_GUARD_ACTIVE nonce=N1 sha256=S1 search=1 roots=/tmp/a\n"
        )
        self.assertFalse(mmm_v2.check_guard_canary(both, "N1", "S1", expected_allow_search=False))
        self.assertFalse(mmm_v2.check_guard_canary(both, "N1", "S1", expected_allow_search=True))
        dup = (
            "MMM_RO_GUARD_ACTIVE nonce=N1 sha256=S1 search=0 roots=/tmp/a\n"
            "MMM_RO_GUARD_ACTIVE nonce=N1 sha256=S1 search=0 roots=/tmp/a\n"
        )
        self.assertFalse(mmm_v2.check_guard_canary(dup, "N1", "S1", expected_allow_search=False))
        # Spoofed search=1 hidden inside roots= payload must not satisfy expected_allow_search=True
        spoof = "MMM_RO_GUARD_ACTIVE nonce=N1 sha256=S1 roots=/tmp/dir search=1\n"
        self.assertFalse(mmm_v2.check_guard_canary(spoof, "N1", "S1", expected_allow_search=True))
        self.assertFalse(mmm_v2.check_guard_canary(spoof, "N1", "S1", expected_allow_search=False))

    def test_unconditional_tool_execution_end_integrity_in_watchdog_and_audit(self):
        # B3: default strict mode (allow_soft_ls_probe=False, soft_probe_limit=0) MUST catch
        # unmatched tool_execution_end, mismatched toolName, duplicate call IDs, and guard-blocked ends!
        cases = (
            ("unmatched_end", [
                {"type": "tool_execution_end", "toolCallId": "orphan1", "toolName": "bash",
                 "isError": False, "result": {"content": [{"type": "text", "text": "ok"}]}},
            ]),
            ("unmatched_guard_blocked_end", [
                {"type": "tool_execution_end", "toolCallId": "orphan2", "toolName": "read",
                 "isError": True, "result": {"content": [{"type": "text", "text": "MMM_RO_GUARD blocked path outside allowed roots: .."}]}},
            ]),
            ("duplicate_start_id", [
                {"type": "tool_execution_start", "toolCallId": "c1", "toolName": "read", "args": {"path": "inside.txt"}},
                {"type": "tool_execution_start", "toolCallId": "c1", "toolName": "read", "args": {"path": "inside.txt"}},
            ]),
            ("duplicate_end_id", [
                {"type": "tool_execution_start", "toolCallId": "c1", "toolName": "read", "args": {"path": "inside.txt"}},
                {"type": "tool_execution_end", "toolCallId": "c1", "toolName": "read",
                 "isError": False, "result": {"content": [{"type": "text", "text": "ok"}]}},
                {"type": "tool_execution_end", "toolCallId": "c1", "toolName": "read",
                 "isError": False, "result": {"content": [{"type": "text", "text": "ok"}]}},
            ]),
            ("mismatched_end_tool", [
                {"type": "tool_execution_start", "toolCallId": "c1", "toolName": "read", "args": {"path": "inside.txt"}},
                {"type": "tool_execution_end", "toolCallId": "c1", "toolName": "bash",
                 "isError": False, "result": {"content": [{"type": "text", "text": "ok"}]}},
            ]),
            ("guard_blocked_on_matched_read", [
                {"type": "tool_execution_start", "toolCallId": "c1", "toolName": "read", "args": {"path": "inside.txt"}},
                {"type": "tool_execution_end", "toolCallId": "c1", "toolName": "read",
                 "isError": True, "result": {"content": [{"type": "text", "text": "MMM_RO_GUARD blocked symlink/junction traversal: inside.txt"}]}},
            ]),
        )
        for label, rows in cases:
            with self.subTest(case=label):
                log = os.path.join(self.cwd, "pi-b3-%s.jsonl" % label)
                with open(log, "w", encoding="utf-8") as fh:
                    for obj in rows:
                        fh.write(json.dumps(obj) + "\n")
                # 1) Live watchdog (default strict mode)
                st = mmm_v2.StreamWatchdogState(0.0, allow_search=False)
                st.poll_file(log, 1.0, runner_kind="pi", cwd=self.cwd, allowed_roots=[self.cwd])
                self.assertTrue(st.boundary_violation, "watchdog missed %s" % label)
                # 2) Post-run audit_readonly_tool_calls (default soft_probe_limit=0)
                parsed = mmm_v2.parse_pi_jsonl_file(log, None, write_out=False)
                viols = mmm_v2.audit_readonly_tool_calls(
                    parsed["tool_calls"], "pi", self.cwd, [self.cwd],
                    allow_search=False,
                    tool_executions=parsed["tool_executions"],
                    guard_canary_ok=True,
                )
                self.assertTrue(viols, "post-run audit missed %s" % label)


# ---------------------------------------------------------------------------
# 3. Real Node.js execution of pi_ro_guard.ts
# ---------------------------------------------------------------------------
_GUARD_LOADER = textwrap.dedent(r"""
    import { pathToFileURL } from "node:url";
    const mod = await import(pathToFileURL(process.env.MMM_GUARD_TS).href);
    const factory = mod.default || mod.activate || mod;
    const handlers = {};
    const pi = { on(name, fn) { handlers[name] = fn; } };
    await factory(pi);
    if (typeof handlers.session_start === "function") await handlers.session_start();
    const calls = JSON.parse(process.env.MMM_GUARD_CALLS);
    const out = {};
    for (const [label, tool, input] of calls) {
      let blocked = false;
      const event = { toolName: tool, name: tool, input, args: input, block() { blocked = true; } };
      const res = await handlers.tool_call(event);
      if (res && (res.block === true || res.blocked === true)) blocked = true;
      out[label] = blocked;
    }
    process.stdout.write(JSON.stringify(out));
""")


class TestRealGuardExecution(unittest.TestCase):
    def _run_guard(self, allow_search, calls):
        node = shutil.which("node")
        self.assertTrue(node, "node is required to load pi_ro_guard.ts")
        self.assertTrue(GUARD_TS.is_file(), str(GUARD_TS))
        with tempfile.TemporaryDirectory(prefix="mmm-v25-guard-") as tmp:
            snap = os.path.join(tmp, "snap")
            os.makedirs(snap)
            Path(snap, "inside.txt").write_text("inside\n", encoding="utf-8")
            Path(tmp, "outside.txt").write_text("outside\n", encoding="utf-8")
            loader = os.path.join(tmp, "load-guard.mjs")
            Path(loader).write_text(_GUARD_LOADER, encoding="utf-8")
            env = {k: v for k, v in os.environ.items() if not k.startswith("MMM_")}
            env.update(MMM_RO_GUARD_NONCE="nonce-v25", MMM_GUARD_TS=str(GUARD_TS),
                       MMM_GUARD_CALLS=json.dumps(calls))
            if allow_search is not None:
                env["MMM_RO_ALLOW_SEARCH"] = allow_search
            proc = subprocess.run(
                [node, "--experimental-strip-types", loader], cwd=snap, env=env,
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        self.assertEqual(proc.returncode, 0, _show(proc))
        return json.loads(proc.stdout), proc.stderr or ""

    def _calls(self):
        calls = [("read_in", "read", {"path": "inside.txt"}),
                 ("read_out", "read", {"path": "../outside.txt"}),
                 ("write", "write", {"path": "inside.txt", "content": "x"}),
                 ("edit", "edit", {"path": "inside.txt"}),
                 ("bash", "bash", {"command": "echo hi"})]
        for name in SEARCH_TOOLS:
            calls.append(("s_" + name, name, CLEAN_SEARCH_ARGS[name]))
        calls.append(("smuggle_path", "grok_web_search", {"query": "hi", "path": "inside.txt"}))
        calls.append(("smuggle_cwd", "grok_web_search", {"query": "hi", "CWD": "."}))
        return calls

    def test_guard_search_disabled(self):
        for flag in ("0", None):
            with self.subTest(MMM_RO_ALLOW_SEARCH=flag):
                res, err = self._run_guard(flag, self._calls())
                self.assertIn("MMM_RO_GUARD_ACTIVE", err)
                self.assertIn("search=0", err.split())
                self.assertFalse(res["read_in"])
                for k in ("read_out", "write", "edit", "bash"):
                    self.assertTrue(res[k], k)
                for name in SEARCH_TOOLS:
                    self.assertTrue(res["s_" + name], name)

    def test_guard_search_enabled(self):
        res, err = self._run_guard("1", self._calls())
        self.assertIn("MMM_RO_GUARD_ACTIVE", err)
        self.assertIn("search=1", err.split())
        self.assertFalse(res["read_in"])
        for name in SEARCH_TOOLS:
            self.assertFalse(res["s_" + name], name)
        for k in ("read_out", "write", "edit", "bash", "smuggle_path", "smuggle_cwd"):
            self.assertTrue(res[k], k)

    def test_guard_roots_with_whitespace_and_token_text_stays_safe(self):
        node = shutil.which("node")
        self.assertTrue(node)
        sha = mmm_v2.file_sha256(str(GUARD_TS))
        with tempfile.TemporaryDirectory(prefix="mmm-v25-space-") as tmp:
            tricky = os.path.join(tmp, "dir search=1 fake")
            os.makedirs(tricky)
            loader = os.path.join(tmp, "load-guard.mjs")
            Path(loader).write_text(_GUARD_LOADER, encoding="utf-8")
            env = {k: v for k, v in os.environ.items() if not k.startswith("MMM_")}
            env.update(MMM_RO_GUARD_NONCE="nonce-space", MMM_RO_ALLOW_SEARCH="0",
                       MMM_GUARD_TS=str(GUARD_TS), MMM_GUARD_CALLS=json.dumps([]))
            proc = subprocess.run(
                [node, "--experimental-strip-types", loader], cwd=tricky, env=env,
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        self.assertEqual(proc.returncode, 0, _show(proc))
        self.assertTrue(mmm_v2.check_guard_canary(proc.stderr, "nonce-space", sha, expected_allow_search=False))
        self.assertFalse(mmm_v2.check_guard_canary(proc.stderr, "nonce-space", sha, expected_allow_search=True))


# ---------------------------------------------------------------------------
# 4. mmm-block exec researcher end-to-end (offline stub pi)
# ---------------------------------------------------------------------------
_PI_STUB = r'''
import hashlib
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
state = Path(os.environ["STUB_STATE_DIR"])
state.mkdir(parents=True, exist_ok=True)
(state / "allow_search_env.txt").write_text(os.environ.get("MMM_RO_ALLOW_SEARCH", "<unset>"), encoding="utf-8")
(state / "argv.json").write_text(json.dumps(args), encoding="utf-8")

guard = None
for i, a in enumerate(args):
    if a == "-e" and i + 1 < len(args) and args[i + 1].endswith("pi_ro_guard.ts"):
        guard = args[i + 1]
scenario = os.environ.get("STUB_SCENARIO", "ok")
nonce = os.environ.get("MMM_RO_GUARD_NONCE")
if guard and nonce:
    digest = hashlib.sha256(Path(guard).read_bytes()).hexdigest()
    search = {"search0": "search=0", "nocanary_search": ""}.get(scenario, None)
    if search is None:
        search = "search=" + os.environ.get("STUB_CANARY_SEARCH", "1")
    line = "MMM_RO_GUARD_ACTIVE nonce=%s sha256=%s %s roots=stub" % (nonce, digest, search)
    print(" ".join(line.split()), file=sys.stderr, flush=True)


def tool(name, targs, cid):
    print(json.dumps({"type": "tool_execution_start", "toolName": name, "toolCallId": cid, "args": targs}), flush=True)
    print(json.dumps({"type": "tool_execution_end", "toolName": name, "toolCallId": cid, "isError": False,
                      "result": {"content": [{"type": "text", "text": "ok"}]}}), flush=True)


def finish(text):
    msg = {"role": "assistant", "content": [{"type": "text", "text": text}]}
    print(json.dumps({"type": "message", "message": msg}), flush=True)
    print(json.dumps({"type": "agent_end", "stopReason": "stop"}), flush=True)


if scenario in ("ok", "search0"):
    tool("grok_web_search", {"query": "latest release"}, "c1")
    tool("grok_x_keyword_search", {"query": "release notes"}, "c2")
elif scenario == "bash":
    tool("bash", {"command": "echo hi"}, "c1")
elif scenario == "path_arg":
    tool("grok_web_search", {"query": "x", "path": "."}, "c1")
elif scenario == "reviewer_search_call":
    tool("grok_web_search", {"query": "latest release"}, "c1")
elif scenario == "unmatched_end":
    print(json.dumps({"type": "tool_execution_end", "toolCallId": "orphan1", "toolName": "bash",
                      "isError": False, "result": {"content": [{"type": "text", "text": "ok"}]}}), flush=True)
elif scenario == "ok_check_staged":
    # Verify extensions were staged into owner-private ~/.pi/agent/.mmm-exec-ext-stage/run-*, NOT under --out or --cwd!
    ext_args = [args[i + 1] for i, a in enumerate(args) if a == "-e" and i + 1 < len(args) and "grok-" in args[i + 1]]
    staged_info = []
    for p in ext_args:
        pp = Path(p)
        staged_info.append({
            "path": str(pp),
            "exists": pp.is_file(),
            "parent_name": pp.parent.name,
            "grandparent_name": pp.parent.parent.name,
            "has_mjs": (pp.parent / (pp.stem + ".mjs")).is_file(),
            "has_json": (pp.parent / (pp.stem + ".json")).is_file(),
        })
    (state / "staged_exts.json").write_text(json.dumps(staged_info), encoding="utf-8")
    tool("grok_web_search", {"query": "latest release"}, "c1")
finish("FINDINGS: researched upstream release notes. VERDICT: PASS")
'''


def _make_launcher(directory, name, script_text):
    script = Path(directory) / (name + "_stub.py")
    script.write_text(script_text, encoding="utf-8")
    if os.name == "nt":
        launcher = Path(directory) / (name + "-stub.cmd")
        launcher.write_text('@echo off\r\n"%s" -X utf8 -I -B "%s" %%*\r\n' % (sys.executable, script),
                            encoding="utf-8")
    else:
        launcher = Path(directory) / (name + "-stub")
        launcher.write_text('#!/bin/sh\nexec %s -X utf8 -I -B %s "$@"\n' % (
            shlex.quote(sys.executable), shlex.quote(str(script))), encoding="utf-8")
        launcher.chmod(0o700)
    return launcher


class _ExecCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="mmm-v25-exec-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(os.path.realpath(self._tmp.name))
        self.home = self.root / "home"
        self.work = self.root / "work"
        self.state = self.root / "state"
        for d in (self.home, self.work, self.state, self.root / "locks", self.root / "stubs", self.root / "tmp"):
            d.mkdir(parents=True, exist_ok=True)
        (self.work / "sample.py").write_text("x = 1\n", encoding="utf-8")
        self.prompt = self.root / "prompt.md"
        self.prompt.write_text("Research the upstream release notes.\n", encoding="utf-8")
        self.launcher = _make_launcher(self.root / "stubs", "pi", _PI_STUB)
        keep = {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "SYSTEMDRIVE"}
        self.env = {k: v for k, v in os.environ.items() if k.upper() in keep}
        self.env.update(
            HOME=str(self.home), USERPROFILE=str(self.home),
            TMPDIR=str(self.root / "tmp"), TMP=str(self.root / "tmp"), TEMP=str(self.root / "tmp"),
            MMM_PI_BIN=str(self.launcher), MMM_PI_CMD=str(self.launcher),
            MMM_PI_GPT_PROVIDER="test-offline", MMM_PI_GROK_PROVIDER="test-offline",
            MMM_GROK_LOCK_DIR=str(self.root / "locks"), MMM_GROK_SLOT_WAIT_SEC="10",
            MMM_ORCA_UI="off", CI="1", MMM_NO_WIN_REG_KEY="1",
            MMM_RO_RETRY_MAX="0", MMM_RO_RETRY_BASE_SEC="0.05",
            STUB_STATE_DIR=str(self.state),
        )

    # -- helpers ---------------------------------------------------------
    @property
    def ext_dir(self):
        return self.home / ".pi" / "agent" / "extensions"

    def install_extensions(self, target_dir=None):
        d = Path(target_dir) if target_dir else self.ext_dir
        d.mkdir(parents=True, exist_ok=True)
        for name in ("grok-search", "grok-x-search"):
            for ext in (".ts", ".mjs"):
                (d / (name + ext)).write_text("// stub extension\n", encoding="utf-8")
        return d

    def mmm(self, *args, env=None, timeout=120):
        return subprocess.run(
            [sys.executable, "-X", "utf8", "-I", "-B", str(MMM_BLOCK_PATH), *args],
            cwd=str(self.work), env=env or self.env, timeout=timeout,
            capture_output=True, text=True, encoding="utf-8", errors="replace")

    def exec_args(self, role, model, *extra, out="out.md", audit="audit.jsonl"):
        return ["exec", "--role", role, "--model", model, "--cwd", str(self.work),
                "--prompt-file", str(self.prompt), "--out", str(self.root / out),
                "--audit-log", str(self.root / audit), *extra]

    def dry_argv(self, role, model):
        proc = self.mmm(*self.exec_args(role, model, "--dry-run"))
        self.assertEqual(proc.returncode, 0, _show(proc))
        return json.loads(proc.stdout.strip().splitlines()[-1])

    @staticmethod
    def e_paths(argv):
        return [argv[i + 1] for i, a in enumerate(argv) if a == "-e" and i + 1 < len(argv)]

    @staticmethod
    def tools_of(argv):
        return argv[argv.index("--tools") + 1]

    def audit_rows(self, audit="audit.jsonl"):
        p = self.root / audit
        if not p.is_file():
            return []
        return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]

    def exit_row(self, audit="audit.jsonl"):
        rows = [r for r in self.audit_rows(audit) if r.get("event") == "exit"]
        self.assertTrue(rows, self.audit_rows(audit))
        return rows[-1]


class TestExecCliSurface(_ExecCase):
    def test_run_rejects_researcher_role_but_exec_accepts_it(self):
        proc = self.mmm("run", "blk-v25", "--role", "researcher", "--model", "grok-4.7",
                        "--prompt-file", str(self.prompt), "--dry-run")
        self.assertNotEqual(proc.returncode, 0, _show(proc))
        self.assertRegex(((proc.stderr or "") + (proc.stdout or "")).lower(), r"invalid choice|researcher")
        # positive control: the very same role is exec-only, not rejected by exec's parser
        self.install_extensions()
        argv = self.dry_argv("researcher", "grok-4.7")
        self.assertIn("--no-extensions", argv)

    def test_exec_researcher_rejects_non_grok_models(self):
        self.install_extensions()
        for model in ("gpt-6.3-astra", "gemini-4-neon"):
            with self.subTest(model=model):
                proc = self.mmm(*self.exec_args("researcher", model, "--dry-run"))
                self.assertNotEqual(proc.returncode, 0, _show(proc))
        # positive control
        self.assertIn("--tools", self.dry_argv("researcher", "grok-4.7"))

    def test_researcher_dry_run_argv(self):
        self.install_extensions()
        argv = self.dry_argv("researcher", "grok-4.7")
        eps = [os.path.normcase(os.path.realpath(p)) for p in self.e_paths(argv)]
        self.assertIn(os.path.normcase(os.path.realpath(str(GUARD_TS))), eps)
        # B1-R2: researcher stages under owner-private ~/.pi/agent/.mmm-exec-ext-stage/run-*,
        # independent of BOTH mutable extensions/ AND caller-controlled --out / --cwd!
        expected_stage_root = os.path.normcase(os.path.realpath(str(self.home / ".pi" / "agent" / ".mmm-exec-ext-stage")))
        raw_home_search = os.path.normcase(os.path.realpath(str(self.ext_dir / "grok-search.ts")))
        raw_home_x = os.path.normcase(os.path.realpath(str(self.ext_dir / "grok-x-search.ts")))
        self.assertNotIn(raw_home_search, eps)
        self.assertNotIn(raw_home_x, eps)
        staged_parents = {os.path.basename(p): os.path.dirname(p) for p in eps}
        for name in ("grok-search.ts", "grok-x-search.ts"):
            pdir = staged_parents.get(name, "")
            self.assertTrue(os.path.basename(pdir).startswith("run-"), eps)
            self.assertEqual(os.path.dirname(pdir), expected_stage_root, eps)
        self.assertIn("--no-extensions", argv)
        self.assertNotIn("--offline", argv)
        tools = self.tools_of(argv).split(",")
        for t in ("read", "grep", "find", "ls") + SEARCH_TOOLS:
            self.assertIn(t, tools)

    def test_reviewer_dry_run_stays_offline_and_search_free(self):
        self.install_extensions()
        rev = self.dry_argv("reviewer", "grok-4.7")
        self.assertIn("--offline", rev)
        self.assertEqual(self.tools_of(rev), "read,grep,find,ls")
        blob = " ".join(rev)
        self.assertNotIn("grok-search.ts", blob)
        self.assertNotIn("grok-x-search.ts", blob)
        # contrast: researcher with the same HOME DOES load the search extensions
        res = self.dry_argv("researcher", "grok-4.7")
        self.assertIn("grok-search.ts", " ".join(res))

    def test_missing_extensions_fail_closed(self):
        self.ext_dir.mkdir(parents=True, exist_ok=True)
        proc = self.mmm(*self.exec_args("researcher", "grok-4.7", "--dry-run"))
        self.assertNotEqual(proc.returncode, 0, _show(proc))
        # only one of the two present is still a failure
        (self.ext_dir / "grok-search.ts").write_text("// x\n", encoding="utf-8")
        proc2 = self.mmm(*self.exec_args("researcher", "grok-4.7", "--dry-run"))
        self.assertNotEqual(proc2.returncode, 0, _show(proc2))
        # missing individual required .mjs companion must also fail closed
        self.install_extensions()
        (self.ext_dir / "grok-x-search.mjs").unlink()
        proc3 = self.mmm(*self.exec_args("researcher", "grok-4.7", "--dry-run"))
        self.assertNotEqual(proc3.returncode, 0, _show(proc3))
        # positive control once everything is installed
        self.install_extensions()
        self.assertIn("--tools", self.dry_argv("researcher", "grok-4.7"))

    def test_symlinked_extension_file_fails_closed(self):
        self.install_extensions()
        self.assertIn("--tools", self.dry_argv("researcher", "grok-4.7"))  # positive control
        real = self.root / "elsewhere-grok-search.ts"
        real.write_text("// real\n", encoding="utf-8")
        link = self.ext_dir / "grok-search.ts"
        link.unlink()
        try:
            os.symlink(str(real), str(link))
        except (OSError, NotImplementedError, AttributeError) as exc:
            self.skipTest("symlink unavailable: %s" % exc)
        proc = self.mmm(*self.exec_args("researcher", "grok-4.7", "--dry-run"))
        self.assertNotEqual(proc.returncode, 0, _show(proc))

    def test_junctioned_extensions_dir_fails_closed(self):
        self.install_extensions()
        self.assertIn("--tools", self.dry_argv("researcher", "grok-4.7"))  # positive control
        target = self.root / "real-extensions"
        os.rename(str(self.ext_dir), str(target))
        link = self.ext_dir
        if os.name == "nt":
            made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                                  capture_output=True, text=True, encoding="utf-8", errors="replace")
            if made.returncode != 0:
                self.skipTest("junction unavailable: %s" % (made.stdout + made.stderr))
        else:
            try:
                os.symlink(str(target), str(link))
            except OSError as exc:
                self.skipTest("symlink unavailable: %s" % exc)
        proc = self.mmm(*self.exec_args("researcher", "grok-4.7", "--dry-run"))
        self.assertNotEqual(proc.returncode, 0, _show(proc))

    def test_untrusted_stage_root_fails_closed(self):
        self.install_extensions()
        stage_root = self.home / ".pi" / "agent" / ".mmm-exec-ext-stage"
        if os.name == "nt":
            # 1) Junction stage_root fails closed
            target = self.root / "evil-stage-root"
            target.mkdir()
            made = subprocess.run(["cmd", "/c", "mklink", "/J", str(stage_root), str(target)],
                                  capture_output=True, text=True, encoding="utf-8", errors="replace")
            if made.returncode == 0:
                proc_j = self.mmm(*self.exec_args("researcher", "grok-4.7", "--dry-run"))
                self.assertNotEqual(proc_j.returncode, 0, _show(proc_j))
                os.rmdir(str(stage_root))
            # 2) Pre-existing stage_root inheriting default/permissive parent ACL (missing D:P) fails closed!
            stage_root.mkdir()
            proc_acl = self.mmm(*self.exec_args("researcher", "grok-4.7", "--dry-run"))
            self.assertNotEqual(proc_acl.returncode, 0, _show(proc_acl))
        else:
            stage_root.mkdir(mode=0o777)
            os.chmod(str(stage_root), 0o777)
            proc = self.mmm(*self.exec_args("researcher", "grok-4.7", "--dry-run"))
            self.assertNotEqual(proc.returncode, 0, _show(proc))

    def test_workspace_overlapping_stage_root_fails_closed(self):
        self.install_extensions()
        # Passing ~/.pi/agent (or a case-variant alias on case-insensitive FS) as --cwd must be rejected!
        agent_dir = self.home / ".pi" / "agent"
        candidates = [str(agent_dir)]
        alt = str(self.home / ".PI" / "AGENT")
        if os.path.exists(alt):
            candidates.append(alt)
        for cand in candidates:
            with self.subTest(cwd=cand):
                args = ["exec", "--role", "researcher", "--model", "grok-4.7", "--cwd", cand,
                        "--prompt-file", str(self.prompt), "--out", str(self.root / "out.md"), "--dry-run"]
                proc = self.mmm(*args)
                self.assertNotEqual(proc.returncode, 0, _show(proc))
        # Direct unit check of _paths_overlap with simulated case-variant alias via samefile
        mod = _load_mmm_block_module()
        stage_root = str(agent_dir / ".mmm-exec-ext-stage")
        self.assertTrue(mod._paths_overlap(stage_root, str(agent_dir)))
        self.assertFalse(mod._paths_overlap(stage_root, str(self.work)))


class TestExecLiveStub(_ExecCase):
    def run_exec(self, role, scenario, extra_env=None, out="out.md", audit="audit.jsonl"):
        env = dict(self.env, STUB_SCENARIO=scenario)
        env.update(extra_env or {})
        return self.mmm(*self.exec_args(role, "grok-4.7", out=out, audit=audit), env=env)

    def test_reviewer_strips_ambient_allow_search_and_rejects_search_canary(self):
        self.install_extensions()
        for scenario, canary in (("ok_reviewer", "1"), ("reviewer_search_call", "0")):
            with self.subTest(scenario=scenario):
                out = "rev-%s.md" % scenario
                audit = "rev-%s.jsonl" % scenario
                proc = self.run_exec("reviewer", scenario,
                                     {"MMM_RO_ALLOW_SEARCH": "1", "STUB_CANARY_SEARCH": canary},
                                     out=out, audit=audit)
                self.assertEqual(proc.returncode, 9, _show(proc))
                seen = (self.state / "allow_search_env.txt").read_text(encoding="utf-8")
                self.assertEqual(seen, "0")
                row = self.exit_row(audit)
                self.assertEqual(row.get("reason"), "boundary_violation", row)
                self.assertIs(row.get("isolation_verified"), False, row)
                self.assertFalse((self.root / out).exists())

    def test_researcher_success_with_search_canary(self):
        self.install_extensions()
        (self.ext_dir / "grok-search.json").write_text('{"model":"grok-4.7"}\n', encoding="utf-8")
        # Place --out INSIDE --cwd to prove staging stays outside BOTH --cwd and --out (B1-R2 / A1-R2)!
        out_in_cwd = str(self.work / "report-in-cwd.md")
        args = ["exec", "--role", "researcher", "--model", "grok-4.7", "--cwd", str(self.work),
                "--prompt-file", str(self.prompt), "--out", out_in_cwd,
                "--audit-log", str(self.root / "audit.jsonl")]
        env = dict(self.env, STUB_SCENARIO="ok_check_staged", MMM_RO_ALLOW_SEARCH="0")
        proc = self.mmm(*args, env=env)
        self.assertEqual(proc.returncode, 0, _show(proc))
        self.assertEqual((self.state / "allow_search_env.txt").read_text(encoding="utf-8"), "1")
        staged = json.loads((self.state / "staged_exts.json").read_text(encoding="utf-8"))
        self.assertEqual(len(staged), 2, staged)
        work_norm = os.path.normcase(os.path.realpath(str(self.work)))
        for item in staged:
            self.assertTrue(item["exists"], item)
            self.assertTrue(item["has_mjs"], item)
            self.assertTrue(item["parent_name"].startswith("run-"), item)
            self.assertEqual(item["grandparent_name"], ".mmm-exec-ext-stage", item)
            # Must NEVER live inside --cwd or --out directory!
            self.assertFalse(os.path.normcase(item["path"]).startswith(work_norm + os.sep), item)
            if item["path"].endswith("grok-search.ts"):
                self.assertTrue(item["has_json"], item)
            # Staging dir must be cleaned up after exec exits
            self.assertFalse(Path(item["path"]).exists(), "staged dir leaked: %s" % item["path"])
        out = Path(out_in_cwd)
        self.assertTrue(out.is_file())
        self.assertIn("FINDINGS", out.read_text(encoding="utf-8"))
        row = self.exit_row()
        self.assertEqual(row.get("isolation_level"), "pre_exec_guard_search", row)
        self.assertIs(row.get("isolation_verified"), True, row)

    def test_staged_dir_cleaned_up_when_runner_spawn_fails(self):
        self.install_extensions()
        bad_bin = str(self.root / "no-such-pi-binary.exe")
        proc = self.run_exec("researcher", "ok", {"MMM_PI_BIN": bad_bin, "MMM_PI_CMD": bad_bin},
                             out="fail-spawn.md", audit="fail-spawn.jsonl")
        self.assertNotEqual(proc.returncode, 0, _show(proc))
        stage_root = self.home / ".pi" / "agent" / ".mmm-exec-ext-stage"
        if stage_root.is_dir():
            self.assertEqual(list(stage_root.iterdir()), [], "staged run dir leaked after spawn failure")

    def test_researcher_boundary_violations_exit_9_without_publishing(self):
        self.install_extensions()
        for scenario in ("search0", "bash", "path_arg", "unmatched_end"):
            with self.subTest(scenario=scenario):
                out = "res-%s.md" % scenario
                audit = "res-%s.jsonl" % scenario
                proc = self.run_exec("researcher", scenario, out=out, audit=audit)
                self.assertEqual(proc.returncode, 9, _show(proc))
                row = self.exit_row(audit)
                self.assertEqual(row.get("reason"), "boundary_violation", row)
                self.assertIs(row.get("isolation_verified"), False, row)
                self.assertFalse((self.root / out).exists())


# ---------------------------------------------------------------------------
# 5. Orca UI summary must not leak search queries
# ---------------------------------------------------------------------------
class TestOrcaSearchSummary(unittest.TestCase):
    def test_grok_search_summary_is_name_only(self):
        for tool_name in SEARCH_TOOLS:
            with self.subTest(tool=tool_name):
                got = mmm_orca.sanitize_tool_summary(
                    tool_name, {"query": "SECRET_QUERY", "url": "https://secret.example.com/1"}
                )
                self.assertEqual(got, tool_name)
                self.assertNotIn("SECRET_QUERY", got)
                self.assertNotIn("secret.example.com", got)


if __name__ == "__main__":
    unittest.main()
