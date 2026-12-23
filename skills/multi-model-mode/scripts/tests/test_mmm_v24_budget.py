"""Offline regression tests for the multi-model-mode v2.4 review budget."""

import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import unittest

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS_DIR))
import mmm_quota
import mmm_v2

MMM_BLOCK_PATH = SCRIPTS_DIR / "mmm-block"
POLICY_PATH = SCRIPTS_DIR.parent / "config" / "models-policy.json"
BLOCK = "budget-v24"
REVIEWER = "gpt-6.2-astra"
ARBITRATOR = "grok-4.7"
BOLD_APPROVAL = "**ARBITRATION: APPROVE**"
CONVERGING_REFS = (
    ("redeem/flow.js:100", "redeem/flow.js:210", "redeem/flow.js:305"),
    ("redeem/balance.js:44", "redeem/balance.js:88"),
    ("redeem/redact.js:82",),
)
REPEATED_REF = "src/pay.js:42"
ROUND_CAPS = {
    "soft_warn_rounds": 5,
    "effective_repair_max": 12,
    "bare_commit_warn": 10,
    "bare_commit_max": 18,
    "stagnation_repeat_arbitrate": 2,
    "non_converging_fail_stop": 4,
    "consec_gate_fail_arbitrate": 2,
    "override_once_bonus": 4,
}


def _budget(events):
    rows = [("events.jsonl", i, {"block": BLOCK, "schema_version": 2, **event})
            for i, event in enumerate(events, 1)]
    return mmm_v2.compute_block_budget(BLOCK, rows)


def _review(sha, refs=(), verdict="FAIL", model=REVIEWER):
    return dict(event="exit", role="reviewer", model=model, head_sha=sha,
                review_verdict=verdict, final_status="ok", reason="normal", rc=0,
                review_file_line_refs=list(refs))


def _fail_history(findings):
    events = []
    for i, refs in enumerate(findings, 1):
        sha = f"{i:07x}"
        events.extend([dict(event="commit", sha=sha), _review(sha, refs)])
    return events


class TestArbitrationReport(unittest.TestCase):
    def test_accepts_plain_and_markdown_decisions(self):
        for report in (
            "ARBITRATION: APPROVE",
            "仲裁结论：允许按修复计划继续",
            BOLD_APPROVAL,
            "> **ARBITRATION: REJECT** — keep strict check",
            "## ARBITRATION: APPROVE",
            "`ARBITRATION: APPROVE`",
        ):
            with self.subTest(report=report):
                self.assertTrue(mmm_v2.has_valid_arbitration_report(report))

    def test_rejects_empty_decisions(self):
        for marker in ("ARBITRATION:", "**ARBITRATION:**", "ARBITRATION:   \n"):
            for report in (marker, "Independent review of the proposed repair.\n" + marker):
                with self.subTest(report=report):
                    self.assertFalse(mmm_v2.has_valid_arbitration_report(report))

    def test_rejects_marker_only_inside_fenced_code(self):
        report = "```\nARBITRATION: APPROVE\n```"
        self.assertFalse(mmm_v2.has_valid_arbitration_report(report))


class TestReviewBudget(unittest.TestCase):
    def test_policy_defaults(self):
        policies = {
            "models-policy.json": json.loads(POLICY_PATH.read_text(encoding="utf-8")),
            "DEFAULT_POLICY": mmm_v2.DEFAULT_POLICY,
        }
        for source, policy in policies.items():
            for key, expected in ROUND_CAPS.items():
                with self.subTest(source=source, key=key):
                    self.assertEqual(policy["round_caps"].get(key), expected)

    def test_transient_reviewer_errors_consume_no_effective_round(self):
        sha = "aaa1111"
        for reason, rc in (("network", 8), ("quota", 4), ("auth", 7)):
            with self.subTest(reason=reason):
                budget = _budget([
                    dict(event="commit", sha=sha),
                    dict(event="exit", role="reviewer", model="grok-4.7", head_sha=sha,
                         final_status="error", reason=reason, rc=rc),
                ])
                self.assertEqual(budget["effective_rounds"], 0)
                self.assertEqual(budget["effective_rounds_for_commit"], 0)

    def test_same_sha_pass_cannot_clear_other_reviewers_fail(self):
        fail_first, pass_first = [], []
        for sha in ("aaa1111", "bbb2222"):
            commit = dict(event="commit", sha=sha)
            failed = _review(sha, (REPEATED_REF,))
            passed = _review(sha, verdict="PASS", model="grok-4.6")
            fail_first.extend([commit, failed, passed])
            pass_first.extend([commit, passed, failed])

        a, b = _budget(fail_first), _budget(pass_first)
        for key in ("stagnation_repeat_count", "non_converging_streak",
                    "cum_review_fail_count", "disputing_reviewers"):
            with self.subTest(key=key):
                self.assertIn(key, a)
                self.assertIn(key, b)
                self.assertEqual(a[key], b[key])
        self.assertGreaterEqual(a.get("stagnation_repeat_count", 0), 2)
        self.assertEqual(a["cum_review_fail_count"], 2)
        self.assertIn(REVIEWER, a["disputing_reviewers"])
        self.assertNotIn("grok-4.6", a["disputing_reviewers"])

    def test_shrinking_disjoint_findings_are_converging(self):
        budget = _budget(_fail_history(CONVERGING_REFS))
        for key, expected in {
            "stagnation_repeat_count": 0,
            "non_converging_streak": 0,
            "cum_review_fail_count": 3,
            "effective_limit": 12,
        }.items():
            with self.subTest(key=key):
                self.assertEqual(budget.get(key), expected)

    def test_repeated_citation_reaches_stagnation_threshold(self):
        budget = _budget(_fail_history([(REPEATED_REF,), (REPEATED_REF,)]))
        self.assertIn("stagnation_repeat_count", budget)
        self.assertGreaterEqual(budget["stagnation_repeat_count"], 2)

    def test_four_non_converging_shas_reach_hard_stop(self):
        history = _fail_history([
            ("src/a.js:10", "src/a.js:20"),
            ("src/b.js:10", "src/b.js:20"),
            ("src/c.js:10", "src/c.js:20", "src/c.js:30"),
            ("src/d.js:10", "src/d.js:20", "src/d.js:30"),
        ])
        budget = _budget(history)
        self.assertIn("non_converging_streak", budget)
        self.assertIn("non_converging_fail_limit", budget)
        self.assertGreaterEqual(budget["non_converging_streak"], 4)
        self.assertGreaterEqual(budget["non_converging_streak"],
                                budget["non_converging_fail_limit"])

    def test_return_to_older_finding_increments_non_converging_streak(self):
        history = _fail_history([("src/a.js:10",), ("src/b.js:20",), ("src/a.js:10",)])
        before, after = _budget(history[:-2]), _budget(history)
        self.assertIn("non_converging_streak", before)
        self.assertIn("non_converging_streak", after)
        self.assertGreater(after["non_converging_streak"], before["non_converging_streak"])

    def test_one_override_adds_four_to_both_hard_ceilings(self):
        for events, effective, bare in (([], 12, 18),
                                        ([dict(event="round_cap_override")], 16, 22)):
            with self.subTest(overrides=len(events)):
                budget = _budget(events)
                self.assertEqual((budget["effective_limit"], budget["bare_limit"]),
                                 (effective, bare))


class TestPoolCooldownHint(unittest.TestCase):
    def setUp(self):
        self.hint = getattr(mmm_quota, "format_pool_cooldown_hint", None)
        self.assertTrue(callable(self.hint), "mmm_quota.format_pool_cooldown_hint is missing")

    def test_grok_hint_includes_availability_and_local_reset_time(self):
        result = self.hint("grok", {
            "ok": True, "total": 4, "available_count": 0,
            "rate_limited_count": 3, "unavailable_count": 1,
            "accounts": [{"rate_limit_reset_at": "2026-12-03T11:22:00+08:00"}],
        })
        self.assertRegex(result, r"[\u4e00-\u9fff]")
        self.assertIn("0/4", result)
        self.assertIn("11:22", result)

    def test_gpt_hint_summarizes_pool_size(self):
        result = self.hint("gpt", {
            "ok": True, "pool_count": 5,
            "plus": {"count": 1, "5h_sum": 72},
            "team": {"count": 4, "5h_sum": 380},
        })
        self.assertRegex(result, r"[\u4e00-\u9fff]")
        self.assertRegex(result, r"(?i)(?:\b5(?![0-9h])|plus[^\n]*\b1\b[^\n]*team[^\n]*\b4\b)")

    def test_failed_or_malformed_pool_results_have_no_hint(self):
        for family in ("grok", "gpt"):
            for payload in ({"ok": False}, None, "bad response", [], {}, {"ok": True}):
                with self.subTest(family=family, payload=payload):
                    self.assertEqual(self.hint(family, payload), "")


_PI_STUB = '''\
import hashlib
import json
import os
from pathlib import Path
import sys

args = sys.argv[1:]
guard = Path(args[args.index("-e") + 1])
nonce = os.environ["MMM_RO_GUARD_NONCE"]
digest = hashlib.sha256(guard.read_bytes()).hexdigest()
print(f"MMM_RO_GUARD_ACTIVE nonce={nonce} sha256={digest} search=0", file=sys.stderr)

prompt_arg = args[args.index("-p") + 1]
assert prompt_arg.startswith("@"), prompt_arg
prompt = Path(prompt_arg[1:]).read_text(encoding="utf-8")
print("TEST_PROMPT " + json.dumps(prompt), file=sys.stderr)
report = Path(__file__).with_name("report.txt").read_text(encoding="utf-8")
print(json.dumps({"type": "message", "message": {
    "role": "assistant", "content": [{"type": "text", "text": report}],
}}))
print(json.dumps({"type": "agent_end", "stopReason": "stop"}))
'''


def _make_pi(root):
    script = root / "pi_stub.py"
    script.write_text(_PI_STUB, encoding="utf-8")
    if os.name == "nt":
        launcher = root / "pi-stub.cmd"
        launcher.write_text(f'@echo off\n"{sys.executable}" -X utf8 -I -B "{script}" %*\n',
                            encoding="utf-8")
    else:
        launcher = root / "pi-stub"
        launcher.write_text(
            f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -X utf8 -I -B '
            f'{shlex.quote(str(script))} "$@"\n', encoding="utf-8")
        launcher.chmod(0o700)
    return launcher


class TestBlockBudgetCLI(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="mmm-v24-")
        self.addCleanup(temp.cleanup)
        self.root = root = Path(temp.name).resolve()
        self.repo = root / "repo"
        self.coord = root / "coord"
        for path in (self.repo, self.coord, root / "home", root / "hooks", root / "tmp"):
            path.mkdir()
        pi_agent_dir = root / "home" / ".pi" / "agent"
        pi_agent_dir.mkdir(parents=True, exist_ok=True)
        (pi_agent_dir / "models.json").write_text(
            json.dumps({"providers": {"test-offline": {"baseUrl": "http://localhost:60031/v1"}}}),
            encoding="utf-8",
        )

        # Only inherit OS settings needed to find and launch local executables.
        system_keys = {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "SYSTEMDRIVE"}
        self.env = {k: v for k, v in os.environ.items() if k.upper() in system_keys}
        self.env.update(
            HOME=str(root / "home"), USERPROFILE=str(root / "home"),
            TMPDIR=str(root / "tmp"), TMP=str(root / "tmp"), TEMP=str(root / "tmp"),
            GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="file",
            MMM_COORD_OWNER="test-coord", MMM_ORCA_UI="off", CI="1",
            MMM_PI_BIN=str(_make_pi(root)),
            MMM_PI_GPT_PROVIDER="test-offline", MMM_PI_GROK_PROVIDER="test-offline",
        )
        self.git("init", "-b", "main")
        self.git("config", "user.name", "Budget Tester")
        self.git("config", "user.email", "budget@example.test")
        self.git("config", "core.hooksPath", str(root / "hooks"))
        self.git("config", "mmm.coordDir", self.coord.as_posix())
        (self.repo / "README.md").write_text("base\n", encoding="utf-8")
        self.git("add", "README.md")
        self.git("commit", "-m", "initial commit")
        self.git("branch", "integration")
        (self.coord / "project.json").write_text(json.dumps({
            "gate_commands": [[sys.executable, "-I", "-c", "pass"]],
            "clone_dirs": [],
            "coordinator_model": "gemini-4-neon",
            "wt_root": str(root / "wt"),
        }), encoding="utf-8")
        (self.coord / "baseline.json").write_text(json.dumps({
            "sha": self.git("rev-parse", "HEAD"), "collected": 0,
            "xfail_max": 0, "skipped_max": 0, "vitest_files_min": 0, "vitest_tests_min": 0,
        }), encoding="utf-8")
        self.require_ok(self.mmm("lock", "test-coord"))
        self.require_ok(self.mmm("new", BLOCK, "--risk", "normal", "--no-clone-deps"))
        self.wt = next(Path(record.splitlines()[0][len("worktree "):])
                       for record in self.git("worktree", "list", "--porcelain").split("\n\n")
                       if f"branch refs/heads/{BLOCK}" in record.splitlines())
        self.block_dir = self.coord / "blocks" / BLOCK
        (self.block_dir / "allowed.txt").write_text("README.md\nredeem/*\nsrc/*\n", encoding="utf-8")
        self.prompt = self.block_dir / "test-prompt.md"
        self.prompt.write_text("Review this candidate and report your decision.\n", encoding="utf-8")
        self.require_ok(self.mmm("no-tdd", BLOCK, "--reason", "offline budget regression fixture"))

    def run_local(self, *args, cwd=None):
        return subprocess.run(args, cwd=cwd or self.repo, env=self.env, timeout=45,
                              capture_output=True, text=True, encoding="utf-8", errors="replace")

    def require_ok(self, proc):
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def git(self, *args, cwd=None):
        proc = self.run_local("git", *args, cwd=cwd)
        self.require_ok(proc)
        return proc.stdout.strip()

    def mmm(self, *args):
        return self.run_local(sys.executable, "-X", "utf8", "-I", "-B", str(MMM_BLOCK_PATH), *args)

    def events(self, kind, **filters):
        rows = (self.coord / "events.jsonl").read_text(encoding="utf-8").splitlines()
        events = [json.loads(line) for line in rows if line.strip()]
        return [row for row in events if row.get("block") == BLOCK and row.get("event") == kind
                and all(row.get(key) == value for key, value in filters.items())]

    def commit(self, round_number):
        return self.mmm("commit", BLOCK, "--coordinator-direct", "-m", f"repair {round_number}",
                        "--author", "Budget Tester <budget@example.test>")

    def edit(self, round_number, refs=()):
        (self.wt / "README.md").write_text(f"repair {round_number}\n", encoding="utf-8")
        for rel in {ref.split(":")[0] for ref in refs}:
            file = self.wt / rel
            file.parent.mkdir(parents=True, exist_ok=True)
            last_line = max(int(ref.split(":")[1]) for ref in refs if ref.startswith(rel + ":"))
            file.write_text(f"// repair {round_number}\n" * last_line, encoding="utf-8")

    def gated_round(self, round_number, refs=()):
        self.edit(round_number, refs)
        self.require_ok(self.commit(round_number))
        sha = self.git("rev-parse", "HEAD", cwd=self.wt)
        self.require_ok(self.mmm("gate", BLOCK, sha, "--timeout", "30"))
        return sha

    def run_role(self, role, model, report, label):
        (self.root / "report.txt").write_text(report, encoding="utf-8")
        return self.mmm("run", BLOCK, "--role", role, "--model", model,
                        "--prompt-file", str(self.prompt), "--out", str(self.block_dir / f"{label}.md"))

    def fail_round(self, round_number, refs):
        sha = self.gated_round(round_number, refs)
        findings = "\n".join(f"- {ref}: callers can persist an incorrect payment total." for ref in refs)
        report = "BLOCKING\nInvariant: the stored total must match the charged amount.\n"
        proc = self.run_role("reviewer", REVIEWER, report + findings + "\nVERDICT: FAIL\n",
                             f"review-{round_number}")
        self.require_ok(proc)
        exits = self.events("exit", role="reviewer", head_sha=sha)
        self.assertEqual(len(exits), 1, exits)
        self.assertEqual(exits[0].get("review_verdict"), "FAIL", exits[0])
        self.assertIs(exits[0].get("isolation_verified"), True, exits[0])
        return exits[0]

    def assert_no_budget_bypass(self):
        self.assertEqual(self.events("exit", role="arbitrator"), [])
        self.assertEqual(self.events("round_cap_override"), [])

    def test_converging_failures_allow_fourth_commit_and_persist_refs(self):
        for i, refs in enumerate(CONVERGING_REFS, 1):
            exit_event = self.fail_round(i, refs)
            with self.subTest(round=i, contract="persisted citations"):
                actual = exit_event.get("review_file_line_refs")
                self.assertIsInstance(actual, list)
                self.assertCountEqual(actual, refs)

        self.edit(4)
        self.require_ok(self.commit(4))
        self.assertEqual(len(self.events("commit")), 4)
        self.assert_no_budget_bypass()

    def test_repeated_finding_blocks_until_isolated_markdown_arbitration(self):
        self.fail_round(1, (REPEATED_REF,))
        second = self.fail_round(2, (REPEATED_REF,))
        self.edit(3)
        blocked = self.commit(3)
        self.assertNotEqual(blocked.returncode, 0)
        self.assertRegex(blocked.stdout + blocked.stderr, r"停滞|仲裁")
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=self.wt), second["head_sha"])
        self.assert_no_budget_bypass()

        self.require_ok(self.run_role("arbitrator", ARBITRATOR, BOLD_APPROVAL, "arbitration"))
        exits = self.events("exit", role="arbitrator")
        self.assertEqual(len(exits), 1, exits)
        for key in ("arbitration_valid", "arbitrator_independent", "isolation_verified"):
            self.assertIs(exits[0].get(key), True, exits[0])
        self.require_ok(self.commit(3))
        self.assertEqual(len(self.events("commit")), 3)
        self.assertEqual(self.events("round_cap_override"), [])

    def test_fifth_gated_round_warns_without_blocking_sixth_commit(self):
        for i in range(1, 6):
            self.gated_round(i)
        gate_shas = {row["sha"] for row in self.events("gate", verdict="pass")}
        self.assertEqual(len(gate_shas), 5)
        self.edit(6)
        sixth = self.commit(6)
        self.require_ok(sixth)
        self.assertRegex(sixth.stdout + sixth.stderr, r"软提醒|5\s*/\s*12")
        self.assertEqual(len(self.events("commit")), 6)
        self.assert_no_budget_bypass()

    def captured_context(self, exit_event, header):
        stderr = Path(exit_event["stderr_log"]).read_text(encoding="utf-8")
        prefix = "TEST_PROMPT "
        lines = [line[len(prefix):] for line in stderr.splitlines() if line.startswith(prefix)]
        self.assertEqual(len(lines), 1, stderr)
        prompt = json.loads(lines[0])
        self.assertIn(header, prompt)
        # The prior FAIL report and diff can contain the labels themselves.
        context = prompt.split(header, 1)[1]
        return re.split(r"\n### (?:Prior FAIL Report|Sanitized .* Diff|Changed Files)", context, 1)[0]

    def test_review_prompts_set_baseline_and_incremental_scope(self):
        first = self.fail_round(1, CONVERGING_REFS[0])
        r1 = self.captured_context(first, "## R1 Baseline Review Context")
        with self.subTest(round="R1"):
            self.assertIn("BLOCKING", r1)
            self.assertIn("ADVISORY", r1)

        second = self.fail_round(2, CONVERGING_REFS[1])
        r2 = self.captured_context(second, "## R2+ Incremental Review Context")
        with self.subTest(round="R2+", rule="new blocking findings"):
            self.assertRegex(r2, r"\bBLOCKING\b")
            self.assertRegex(r2, r"(?i)\bnew\b|新增|新\s*的")
            self.assertRegex(r2, r"(?i)production[-\s]+reachab|reachab[^\n]*production|生产[^\n]*可达|可达[^\n]*生产")
            self.assertRegex(r2, r"(?i)\bevidence\b|证据")
            self.assertRegex(r2, r"(?i)\b(?:must|requir\w*|only)\b|必须|才可|仅当")
        with self.subTest(round="R2+", rule="advisory findings"):
            self.assertRegex(r2, r"\bADVISORY\b")
            self.assertRegex(r2, r"(?i)non[-\s]*blocking|theoretical|hypothetical|非阻塞|理论|假设")

    def test_dry_run_override_does_not_mutate_events_ledger(self):
        self.gated_round(1)
        proc = self.mmm(
            "run", BLOCK, "--role", "writer", "--model", "gpt-6.2-sol",
            "--prompt-file", str(self.prompt), "--override-round-cap",
            "--reason", "preview only dry run", "--dry-run",
        )
        self.require_ok(proc)
        self.assertEqual(self.events("round_cap_override"), [])

    def test_non_converging_hard_stop_blocks_merge_even_after_arbitration(self):
        self.fail_round(1, ("src/a.js:10", "src/a.js:20"))
        self.fail_round(2, ("src/b.js:10", "src/b.js:20"))
        self.fail_round(3, ("src/c.js:10", "src/c.js:20", "src/c.js:30"))
        fourth = self.fail_round(4, ("src/d.js:10", "src/d.js:20", "src/d.js:30"))
        self.require_ok(self.run_role("arbitrator", ARBITRATOR, BOLD_APPROVAL, "arb-4"))
        merged = self.mmm("merge", BLOCK, fourth["head_sha"])
        self.assertNotEqual(merged.returncode, 0)
        self.assertRegex(merged.stdout + merged.stderr, r"不收敛|override-round-cap")
        set_done = self.mmm("set", BLOCK, "done", "bypass attempt")
        self.assertNotEqual(set_done.returncode, 0)
        self.assertRegex(set_done.stdout + set_done.stderr, r"不收敛|override-round-cap")


class TestV24AuditHardening(unittest.TestCase):
    def test_blockquoted_fenced_arbitration_and_punctuation_only_rejected(self):
        for bad in (
            "> ```\n> ARBITRATION: APPROVE\n> ```",
            "> > ~~~\n> > ARBITRATION: APPROVE\n> > ~~~",
            "ARBITRATION: ///",
            "ARBITRATION: ---===",
            "**ARBITRATION:** !!!",
        ):
            with self.subTest(bad=bad):
                self.assertFalse(mmm_v2.has_valid_arbitration_report(bad))

    def test_advisory_citations_excluded_from_blocking_fingerprints(self):
        r1 = (
            "## BLOCKING\n"
            "- src/a.js:10 invariant broken causing wrong total.\n"
            "- src/a.js:20 invariant broken causing duplicate charge.\n\n"
            "## ADVISORY\n"
            "- src/util.js:99 consider renaming helper.\n\n"
            "VERDICT: FAIL\n"
        )
        r2 = (
            "## BLOCKING\n"
            "- src/b.js:30 invariant broken causing missing refund.\n\n"
            "## ADVISORY\n"
            "- src/util.js:99 consider renaming helper.\n\n"
            "VERDICT: FAIL\n"
        )
        d1 = mmm_v2.parse_review_verdict_detail(r1)
        d2 = mmm_v2.parse_review_verdict_detail(r2)
        self.assertEqual(d1["verdict"], "FAIL")
        self.assertEqual(d2["verdict"], "FAIL")
        self.assertEqual(d1["file_line_refs"], ["src/a.js:10", "src/a.js:20"])
        self.assertEqual(d2["file_line_refs"], ["src/b.js:30"])
        bud = _budget([
            dict(event="commit", sha="aaa1111"), _review("aaa1111", d1["file_line_refs"]),
            dict(event="commit", sha="bbb2222"), _review("bbb2222", d2["file_line_refs"]),
        ])
        self.assertEqual(bud["stagnation_repeat_count"], 0)
        self.assertEqual(bud["non_converging_streak"], 0)

    def test_non_converging_streak_persists_across_pre_latch_arbitration(self):
        events = [
            dict(event="commit", sha="aaa1111"), _review("aaa1111", (REPEATED_REF,)),
            dict(event="commit", sha="bbb2222"), _review("bbb2222", (REPEATED_REF,)),
            dict(event="exit", role="arbitrator", model=ARBITRATOR, head_sha="bbb2222",
                 final_status="ok", reason="normal", rc=0,
                 arbitration_valid=True, arbitrator_independent=True, isolation_verified=True),
            dict(event="commit", sha="ccc3333"), _review("ccc3333", (REPEATED_REF,)),
            dict(event="commit", sha="ddd4444"), _review("ddd4444", (REPEATED_REF,)),
        ]
        bud = _budget(events)
        self.assertGreaterEqual(bud["non_converging_streak"], 4)
        self.assertGreaterEqual(bud["non_converging_streak"], bud["non_converging_fail_limit"])

    def test_multiple_billable_writer_attempts_not_erased_by_single_commit(self):
        events = [
            dict(event="exit", role="writer", model="gpt-6.2-sol", final_status="error", reason="timeout", rc=5),
            dict(event="exit", role="writer", model="gpt-6.2-sol", final_status="error", reason="timeout", rc=5),
            dict(event="exit", role="writer", model="gpt-6.2-sol", final_status="ok", reason="normal", rc=0),
            dict(event="commit", sha="aaa1111"),
            dict(event="gate", sha="aaa1111", verdict="pass"),
        ]
        bud = _budget(events)
        self.assertEqual(bud["effective_rounds"], 3)

    def test_two_gate_failures_latch_arbitration_even_after_flaky_pass(self):
        events = [
            dict(event="commit", sha="aaa1111"),
            dict(event="gate", sha="aaa1111", verdict="fail"),
            dict(event="gate", sha="aaa1111", verdict="fail"),
            dict(event="gate", sha="aaa1111", verdict="pass"),
        ]
        bud = _budget(events)
        self.assertTrue(bud["gate_arbitration_latched"])
        self.assertGreaterEqual(bud["consec_gate_fails"], bud["consec_gate_fail_arbitrate"])
        events.append(dict(
            event="exit", role="arbitrator", model=ARBITRATOR, head_sha="aaa1111",
            final_status="ok", reason="normal", rc=0,
            arbitration_valid=True, arbitrator_independent=True, isolation_verified=True,
        ))
        unlocked = _budget(events)
        self.assertFalse(unlocked["gate_arbitration_latched"])
        self.assertEqual(unlocked["consec_gate_fails"], 0)

    def test_delayed_older_sha_review_pass_ordered_by_commit_not_arrival(self):
        events = [
            dict(event="commit", sha="aaa1111"),
            dict(event="commit", sha="bbb2222"),
            _review("bbb2222", (REPEATED_REF,)),
            dict(event="review_pass", sha="aaa1111"),
            dict(event="commit", sha="ccc3333"),
            _review("ccc3333", (REPEATED_REF,)),
        ]
        bud = _budget(events)
        self.assertGreaterEqual(bud["stagnation_repeat_count"], 2)

    def test_oversized_citation_digits_never_crash_budget_replay(self):
        huge = "src/pay.js:" + ("9" * 6000)
        bud = _budget([
            dict(event="commit", sha="aaa1111"), _review("aaa1111", (huge,)),
            dict(event="commit", sha="bbb2222"), _review("bbb2222", (huge,)),
        ])
        self.assertGreaterEqual(bud["stagnation_repeat_count"], 2)
        det = mmm_v2.parse_review_verdict_detail("BLOCKING\n- %s breaks invariant\nVERDICT: FAIL\n" % huge)
        self.assertEqual(det["file_line_refs"], [])

    def test_grok_pool_rejects_cleartext_non_loopback_http_origin(self):
        res = mmm_quota.collect_grok_pool(
            origin="http://sub2api.example.com",
            admin_key="adm_sc_fake_token_value",
            allow_win_registry=False,
        )
        self.assertFalse(res["ok"])
        self.assertEqual(mmm_quota.format_pool_cooldown_hint("grok", {
            "ok": True, "total": 2, "available_count": 5,
        }), "")

    def test_outer_unquoted_fence_not_closed_by_quoted_tilde_line(self):
        tricky = "~~~\n> ~~~\n> ARBITRATION: APPROVE\n~~~"
        self.assertFalse(mmm_v2.has_valid_arbitration_report(tricky))
        indented = "~~~\n    ~~~\nARBITRATION: APPROVE\n~~~"
        self.assertFalse(mmm_v2.has_valid_arbitration_report(indented))
        tabbed = "```\n\t```\nARBITRATION: APPROVE\n```"
        self.assertFalse(mmm_v2.has_valid_arbitration_report(tabbed))
        list_fenced = "10. Example from the previous report:\n\n    ~~~\n    ARBITRATION: APPROVE\n    ~~~"
        self.assertFalse(mmm_v2.has_valid_arbitration_report(list_fenced))
        indented_code = "Example:\n\n    ARBITRATION: APPROVE\n"
        self.assertFalse(mmm_v2.has_valid_arbitration_report(indented_code))
        one_space_fence = "Example:\n\n ~~~\n    ~~~\nARBITRATION: APPROVE\n ~~~"
        self.assertFalse(mmm_v2.has_valid_arbitration_report(one_space_fence))
        list_marker_fence = "- ~~~\n  ARBITRATION: APPROVE\n  ~~~"
        self.assertFalse(mmm_v2.has_valid_arbitration_report(list_marker_fence))
        list_fence_then_top = "- Example:\n\n  ~~~\n  sample\n    ~~~\n\n~~~\nARBITRATION: APPROVE\n~~~"
        self.assertFalse(mmm_v2.has_valid_arbitration_report(list_fence_then_top))
        marker_dedent_then_top = "- ~~~\n  sample\n~~~\nARBITRATION: APPROVE\n~~~"
        self.assertFalse(mmm_v2.has_valid_arbitration_report(marker_dedent_then_top))
        list_bq_fence = "- > ~~~\n  > ARBITRATION: APPROVE\n  > ~~~"
        self.assertFalse(mmm_v2.has_valid_arbitration_report(list_bq_fence))
        thematic_then_fence = "- - -\n  ~~~\nsample\n~~~\nARBITRATION: APPROVE\n"
        self.assertTrue(mmm_v2.has_valid_arbitration_report(thematic_then_fence))
        bullet_tab_decision = "-\tARBITRATION: APPROVE"
        self.assertTrue(mmm_v2.has_valid_arbitration_report(bullet_tab_decision))
        bullet_two_tabs_code = "-\t\tARBITRATION: APPROVE"
        self.assertFalse(mmm_v2.has_valid_arbitration_report(bullet_two_tabs_code))
        with tempfile.TemporaryDirectory(prefix="mmm-pi-indent-") as td:
            jlog = Path(td) / "pi.jsonl"
            out_p = Path(td) / "out.md"
            jlog.write_text(
                json.dumps({"type": "message", "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "    ARBITRATION: APPROVE"}],
                }}) + "\n",
                encoding="utf-8",
            )
            parsed = mmm_v2.parse_pi_jsonl_file(str(jlog), str(out_p), write_out=True)
            self.assertEqual(parsed["last_text"], "    ARBITRATION: APPROVE")
            self.assertFalse(mmm_v2.has_valid_arbitration_report(out_p.read_text(encoding="utf-8")))

    def test_bold_markdown_section_headings_exclude_advisory_citations(self):
        for b_hdr, a_hdr in (("## **BLOCKING**", "## **ADVISORY**"), ("## _BLOCKING_", "## _ADVISORY_")):
            report = (
                f"{b_hdr}\n"
                "- src/a.js:10 invariant broken causing wrong charge.\n\n"
                f"{a_hdr}\n"
                "- src/util.js:99 consider renaming helper.\n\n"
                "VERDICT: FAIL\n"
            )
            with self.subTest(b_hdr=b_hdr):
                det = mmm_v2.parse_review_verdict_detail(report)
                self.assertEqual(det["verdict"], "FAIL")
                self.assertEqual(det["file_line_refs"], ["src/a.js:10"])

    def test_three_fails_after_clean_pass_do_not_trigger_four_fail_stop(self):
        events = [
            dict(event="commit", sha="s1"), _review("s1", ("src/x.js:10",)),
            dict(event="commit", sha="s2"), _review("s2", verdict="PASS"),
            dict(event="commit", sha="s3"), _review("s3", ("src/x.js:10",)),
            dict(event="commit", sha="s4"), _review("s4", ("src/y.js:20",)),
            dict(event="commit", sha="s5"), _review("s5", ("src/z.js:30",)),
        ]
        bud = _budget(events)
        self.assertEqual(bud["non_converging_streak"], 3)
        self.assertLess(bud["non_converging_streak"], bud["non_converging_fail_limit"])

    def test_surplus_writer_before_commit_grants_no_discount_to_later_coordinator_commit(self):
        events = (
            [dict(event="exit", role="writer", model="gpt-6.2-sol",
                  final_status="error", reason="timeout", rc=5) for _ in range(10)]
            + [
                dict(event="exit", role="writer", model="gpt-6.2-sol",
                     final_status="ok", reason="normal", rc=0, worktree_changed=True),
                dict(event="exit", role="writer", model="gpt-6.2-sol",
                     final_status="ok", reason="normal", rc=0, worktree_changed=True),
                dict(event="commit", sha="c1", writer_mode="writer_run"),
            ]
        )
        bud = _budget(events)
        self.assertEqual(bud["effective_rounds"], 12)
        self.assertEqual(bud["effective_rounds_for_commit"], 12)

    def test_legacy_arbitrator_without_explicit_validity_and_isolation_rejected(self):
        events = [
            dict(event="commit", sha="aaa1111"), _review("aaa1111", (REPEATED_REF,)),
            dict(event="commit", sha="bbb2222"), _review("bbb2222", (REPEATED_REF,)),
            dict(event="exit", role="arbitrator", model=ARBITRATOR, head_sha="bbb2222",
                 schema_version=1, final_status="ok", reason="normal", rc=0),
        ]
        bud = _budget(events)
        self.assertGreaterEqual(bud["stagnation_repeat_count"], 2)

    def test_subheadings_preserve_parent_blocking_and_advisory_sections(self):
        report = (
            "## BLOCKING\n"
            "### Incorrect total\n"
            "- src/a.js:10 invariant broken causing wrong charge.\n\n"
            "## ADVISORY\n"
            "### Naming\n"
            "- src/util.js:99 consider renaming helper.\n\n"
            "VERDICT: FAIL\n"
        )
        det = mmm_v2.parse_review_verdict_detail(report)
        self.assertEqual(det["verdict"], "FAIL")
        self.assertEqual(det["file_line_refs"], ["src/a.js:10"])

    def test_base_sha_from_new_event_sorted_before_repair_commits(self):
        events = [
            dict(event="new", base_sha="base000"),
            _review("base000", (REPEATED_REF,)),
            dict(event="commit", sha="aaa1111"),
            _review("aaa1111", verdict="PASS"),
            dict(event="commit", sha="bbb2222"),
            _review("bbb2222", (REPEATED_REF,)),
        ]
        bud = _budget(events)
        self.assertEqual(bud["stagnation_repeat_count"], 0)

    def test_coordinator_direct_commit_cannot_retire_failed_writer_timeouts(self):
        events = [
            dict(event="exit", role="writer", model="gpt-6.2-sol",
                 final_status="error", reason="timeout", rc=5)
            for _ in range(12)
        ] + [
            dict(event="commit", sha="aaa1111", writer_mode="coordinator_direct",
                 coordinator_model="gemini-4-neon"),
        ]
        bud = _budget(events)
        self.assertEqual(bud["effective_rounds"], 12)
        self.assertEqual(bud["effective_rounds_for_commit"], 12)

    def test_loopback_http_fetch_disables_ambient_proxy(self):
        captured_handlers = []
        orig_build = mmm_quota.urllib.request.build_opener

        class _FakeResp:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return b'{"ok": true}'

        class _FakeOpener:
            def open(self, req, timeout=None):
                return _FakeResp()

        def fake_build(*handlers):
            captured_handlers.extend(handlers)
            return _FakeOpener()

        mmm_quota.urllib.request.build_opener = fake_build
        try:
            res = mmm_quota._default_fetch_json("http://127.0.0.1:8080/api", {}, 3)
            self.assertEqual(res, {"ok": True})
            proxy_handlers = [h for h in captured_handlers if isinstance(h, mmm_quota.urllib.request.ProxyHandler)]
            self.assertEqual(len(proxy_handlers), 1)
            self.assertEqual(proxy_handlers[0].proxies, {})
        finally:
            mmm_quota.urllib.request.build_opener = orig_build


if __name__ == "__main__":
    unittest.main()
