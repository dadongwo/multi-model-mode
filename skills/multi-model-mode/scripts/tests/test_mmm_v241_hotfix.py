"""Offline RED-first regression tests for the multi-model-mode v2.4.1 hotfix.

Nine contracts (see the v2.4.1 task brief):
  1. inline / bullet / parenthetical BLOCKING-ADVISORY section splitting
  2. ARBITRATION_RE modifier whitelist + copied-template guard
  3. transient error classification, non-body probing, boundary_violation subtype
  4. compute_block_budget() effective_rounds attribution (merge / base gates)
  5. auto-injected test-writer boundary preamble
  6. Codex private temp dir + pytest cache isolation
  7. Grok cross-process concurrency=1 lock + read-only bounded backoff retry
  8. mmm_quota weekly-zero "exhausted" marking
  9. cmd_status unfinished merged-block reminder

Pure standard library, 100% offline (stub ``pi`` / ``codex`` executables only),
Windows + POSIX compatible, all scratch data lives in tempfile directories.
"""

import datetime
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import time
import unittest

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS_DIR))
import mmm_quota
import mmm_v2

MMM_BLOCK_PATH = SCRIPTS_DIR / "mmm-block"
AUTHOR = "Hotfix Tester <hotfix@example.test>"
GROK = "grok-4.7"
GPT_REVIEWER = "gpt-6.2-astra"
GPT_WRITER = "gpt-6.2-sol"


# ---------------------------------------------------------------------------
# 1. Inline / bullet / parenthetical BLOCKING & ADVISORY section splitting
# ---------------------------------------------------------------------------
def _detail(report):
    return mmm_v2.parse_review_verdict_detail(report)


class TestInlineSectionSplitting(unittest.TestCase):
    def test_sentinel_local_bullet_style_only_first_blocking_ref_survives(self):
        report = (
            "VERDICT: FAIL\n"
            "- **BLOCKING** `app/engine/mod.py:84-85,92-100` \u2014 explicit None leaks TypeError "
            "breaking invariant.\n"
            "- **ADVISORY** `app/engine/mod.py:81,95-100` \u2014 metaclass edge case, non-blocking.\n"
            "- **ADVISORY** `tests/test_mod.py:257-304` \u2014 test coverage polish.\n"
            "- **ADVISORY\uff08\u6838\u9a8c\u7ed3\u8bba\uff0c\u975e\u963b\u585e\uff09** `app/engine/mod.py:34-75` "
            "\u2014 verified items 1, 2, 4.\n"
        )
        det = _detail(report)
        self.assertEqual(det["verdict"], "FAIL", det)
        self.assertEqual(det["file_line_refs"], ["app/engine/mod.py:84"])
        for leaked in ("app/engine/mod.py:81", "tests/test_mod.py:257", "app/engine/mod.py:34"):
            self.assertNotIn(leaked, det["file_line_refs"])

    def test_kc_pay_blocking_heading_then_inline_advisory_paragraph(self):
        report = (
            "**BLOCKING**\n\n"
            "- redeem/flow.js:2655 \u2014 the retry path breaks the ledger invariant causing a double charge.\n\n"
            "**ADVISORY [LOW]** The branch releases early (server.js:16332, mysql-store.js:1407).\n\n"
            "VERDICT: FAIL\n"
        )
        det = _detail(report)
        self.assertEqual(det["verdict"], "FAIL", det)
        self.assertEqual(det["file_line_refs"], ["redeem/flow.js:2655"])
        self.assertNotIn("server.js:16332", det["file_line_refs"])
        self.assertNotIn("mysql-store.js:1407", det["file_line_refs"])

    def test_kc_pay_bold_dash_blocking_paragraph_then_inline_advisory(self):
        report = (
            "**BLOCKING \u2014 [HIGH] Order rollback bug.**\n\n"
            "The rollback in redeem/flow.js:2692 skips the refund, so the customer is charged twice.\n\n"
            "**ADVISORY \u2014 [LOW]** Overstated check (redeem/flow.js:2656).\n\n"
            "VERDICT: FAIL\n"
        )
        det = _detail(report)
        self.assertEqual(det["verdict"], "FAIL", det)
        self.assertIn("redeem/flow.js:2692", det["file_line_refs"])
        self.assertNotIn("redeem/flow.js:2656", det["file_line_refs"])

    def test_parenthetical_and_slash_headings_split_cleanly(self):
        report = (
            "**BLOCKING\uff08R2 \u7684\u95ee\u9898\uff0c\u6ca1\u6709\u89e3\u51b3\uff09**\n\n"
            "- src/a.js:10 \u2014 invariant broken causing wrong charge on retry.\n\n"
            "**ADVISORY / \u5176\u4f59\u6838\u9a8c**\n\n"
            "- src/b.js:20 \u2014 verified fine, polish only.\n\n"
            "**BLOCKING**\uff08\u8bf4\u660e\u6587\u5b57\uff09\n\n"
            "- src/c.js:30 \u2014 invariant violation causing a duplicate refund.\n\n"
            "VERDICT: FAIL\n"
        )
        det = _detail(report)
        self.assertEqual(det["verdict"], "FAIL", det)
        self.assertEqual(det["file_line_refs"], ["src/a.js:10", "src/c.js:30"])

    def test_inline_advisory_bullet_does_not_swallow_following_inline_blocking(self):
        report = (
            "- **ADVISORY** src/nit.py:10 \u2014 polish\n"
            "- **BLOCKING** src/real.py:20 \u2014 invariant broken causing double charge\n"
            "VERDICT: FAIL\n"
        )
        det = _detail(report)
        self.assertEqual(det["verdict"], "FAIL", det)
        self.assertEqual(det["file_line_refs"], ["src/real.py:20"])

    def test_inline_advisory_bullet_does_not_swallow_unlabeled_sibling_bullet(self):
        report = (
            "- **ADVISORY** src/nit.py:10 \u2014 polish\n"
            "- src/real.py:20 \u2014 invariant broken causing wrong charge\n"
            "VERDICT: FAIL\n"
        )
        det = _detail(report)
        self.assertEqual(det["verdict"], "FAIL", det)
        self.assertEqual(det["file_line_refs"], ["src/real.py:20"])

    def test_inline_advisory_indented_continuation_is_also_advisory(self):
        report = (
            "- **ADVISORY** src/nit.py:10\n"
            "  see also src/nit2.py:11\n"
            "- **BLOCKING** src/real.py:20 \u2014 invariant broken causing double charge\n"
            "VERDICT: FAIL\n"
        )
        det = _detail(report)
        self.assertEqual(det["verdict"], "FAIL", det)
        self.assertEqual(det["file_line_refs"], ["src/real.py:20"])
        self.assertNotIn("src/nit.py:10", det["file_line_refs"])
        self.assertNotIn("src/nit2.py:11", det["file_line_refs"])

    def test_fail_with_only_advisory_citations_is_invalid_not_a_bypass(self):
        det = _detail("- **ADVISORY** src/nit.py:10 \u2014 polish\nVERDICT: FAIL\n")
        self.assertEqual(det["verdict"], "INVALID", det)
        self.assertEqual(det["invalid_reason"], "fail_missing_file_line")
        self.assertEqual(det["file_line_refs"], [])

    def test_plain_sentence_starting_with_blocking_does_not_reopen_blocking(self):
        for sentence in (
            "Blocking calls in src/app.py:42 cause stalls.",
            "- Blocking calls in src/app.py:42 cause stalls.",
            "- **ADVISORY** note: Blocking calls in src/app.py:42 cause stalls.",
        ):
            with self.subTest(sentence=sentence):
                report = (
                    "## BLOCKING\n"
                    "- src/real.py:5 \u2014 invariant broken causing a double charge.\n\n"
                    "## ADVISORY\n"
                    f"{sentence}\n\n"
                    "VERDICT: FAIL\n"
                )
                det = _detail(report)
                self.assertEqual(det["verdict"], "FAIL", det)
                self.assertEqual(det["file_line_refs"], ["src/real.py:5"])

    def test_plain_sentence_inside_advisory_only_report_stays_invalid(self):
        report = "## ADVISORY\nBlocking calls in src/app.py:42 cause stalls.\n\nVERDICT: FAIL\n"
        det = _detail(report)
        self.assertEqual(det["verdict"], "INVALID", det)
        self.assertEqual(det["invalid_reason"], "fail_missing_file_line")
        self.assertEqual(det["file_line_refs"], [])


# ---------------------------------------------------------------------------
# 2. ARBITRATION_RE modifier whitelist + template guard
# ---------------------------------------------------------------------------
class TestArbitrationWhitelist(unittest.TestCase):
    def test_accepts_whitelisted_modifiers_and_new_chinese_labels(self):
        for report in (
            "**ARBITRATION RULING: APPROVE_DIRECTION**",
            "ARBITRATION DECISION: REJECT",
            "## ARBITRATION VERDICT: APPROVE",
            "- **ARBITRATION RESULT: ESCALATE_USER**",
            "\u4ef2\u88c1\u88c1\u51b3\uff1a\u7ee7\u7eed\u6309\u5f53\u524d\u65b9\u6848\u63a8\u8fdb",
            "\u4ef2\u88c1\u7ed3\u679c\uff1a\u9a73\u56de\u91cd\u5199",
            # existing v2.4.0 forms must keep working
            "ARBITRATION: APPROVE",
            "**ARBITRATION: APPROVE**",
            "\u4ef2\u88c1\u7ed3\u8bba\uff1a\u5141\u8bb8\u7ee7\u7eed",
            "Independent analysis of the repair plan.\n\n**ARBITRATION RULING: REJECT** \u2014 keep strict check",
        ):
            with self.subTest(report=report):
                self.assertTrue(mmm_v2.has_valid_arbitration_report(report))

    def test_rejects_non_whitelisted_modifier_words(self):
        for report in (
            "ARBITRATION note: approve this anyway",
            "ARBITRATION context: see prior report",
            "ARBITRATION summary: looks good",
            "**ARBITRATION history: approved earlier**",
        ):
            with self.subTest(report=report):
                self.assertFalse(mmm_v2.has_valid_arbitration_report(report))

    def test_rejects_copied_prompt_template_placeholders(self):
        for report in (
            "ARBITRATION: APPROVE_DIRECTION | REJECT | ESCALATE_USER",
            "**ARBITRATION RULING: <decision>**",
            "ARBITRATION: <APPROVE|REJECT>",
        ):
            with self.subTest(report=report):
                self.assertFalse(mmm_v2.has_valid_arbitration_report(report))

    def test_real_decision_with_prose_is_not_mistaken_for_template(self):
        self.assertTrue(mmm_v2.has_valid_arbitration_report(
            "ARBITRATION: APPROVE_DIRECTION \u2014 the proposed direction is sound."))

    def test_rejects_new_form_inside_fenced_code_blocks(self):
        for report in (
            "```\n**ARBITRATION RULING: APPROVE_DIRECTION**\n```",
            "~~~\nARBITRATION DECISION: REJECT\n~~~",
            "> ```\n> ARBITRATION VERDICT: APPROVE\n> ```",
        ):
            with self.subTest(report=report):
                self.assertFalse(mmm_v2.has_valid_arbitration_report(report))


# ---------------------------------------------------------------------------
# 3a. Transient error classification (pure function)
# ---------------------------------------------------------------------------
class TestTransientClassification(unittest.TestCase):
    def test_tls_close_notify_disconnect_is_network_connection(self):
        text = ("Upstream stream disconnected: peer closed connection without sending TLS "
                "close_notify: [redacted URL]")
        self.assertEqual(mmm_v2.classify_error_text(text), ("network", "connection", 8))

    def test_additional_socket_errors_are_network(self):
        for text in ("connection reset by peer", "ECONNABORTED", "write EPIPE", "getaddrinfo EAI_AGAIN api.example"):
            with self.subTest(text=text):
                reason, _subtype, code = mmm_v2.classify_error_text(text)
                self.assertEqual(reason, "network")
                self.assertEqual(code, 8)

    def test_gateway_concurrency_limit_is_network_concurrency_limit_not_quota(self):
        text = "gateway_concurrency_limit: Concurrency limit exceeded for account, please retry later"
        self.assertEqual(mmm_v2.classify_error_text(text), ("network", "concurrency_limit", 8))

    def test_please_retry_later_alone_is_not_transient(self):
        for text in ("please retry later", "Please retry later.", "The job failed, please retry later after fixing the config"):
            with self.subTest(text=text):
                self.assertEqual(mmm_v2.classify_error_text(text), (None, None, 0))

    def test_existing_transient_and_quota_classes_still_hold(self):
        self.assertEqual(mmm_v2.classify_error_text("API error (503): Service temporarily unavailable"),
                         ("network", "upstream_transient", 8))
        self.assertEqual(mmm_v2.classify_error_text("no credits remaining")[0:3:2], ("quota", 4))
        self.assertEqual(mmm_v2.classify_error_text("unexpected status 401 invalid_api_key")[0:3:2], ("auth", 7))


# ---------------------------------------------------------------------------
# 4. compute_block_budget() effective_rounds attribution
# ---------------------------------------------------------------------------
BLOCK = "hotfix-budget"


def _budget(events):
    rows = [("events.jsonl", i, {"block": BLOCK, "schema_version": 2, **event})
            for i, event in enumerate(events, 1)]
    return mmm_v2.compute_block_budget(BLOCK, rows)


def _review(sha, verdict="PASS", refs=(), model=GPT_REVIEWER):
    return dict(event="exit", role="reviewer", model=model, head_sha=sha,
                review_verdict=verdict, final_status="ok", reason="normal", rc=0,
                review_file_line_refs=list(refs))


def _clean_block_events(sha="c1"):
    return [
        dict(event="new", base_sha="base000"),
        dict(event="commit", sha=sha),
        dict(event="gate", sha=sha, verdict="pass"),
        _review(sha),
        dict(event="review_pass", sha=sha),
    ]


class TestBudgetAttribution(unittest.TestCase):
    def test_post_merge_integration_gate_is_not_a_repair_round(self):
        budget = _budget(_clean_block_events() + [
            dict(event="merge", sha="c1", integration="m1"),
            dict(event="gate", sha="m1", verdict="pass"),
            dict(event="finish", sha="c1", merge_sha="m1"),
        ])
        self.assertEqual(budget["effective_rounds"], 1)
        self.assertEqual(budget["raw_commits"], 1)

    def test_post_merge_manual_gate_on_main_sha_is_not_a_repair_round(self):
        budget = _budget(_clean_block_events() + [
            dict(event="merge", sha="c1", integration="m1"),
            dict(event="gate", sha="m2", verdict="pass"),
        ])
        self.assertEqual(budget["effective_rounds"], 1)

    def test_post_merge_gate_failures_do_not_inflate_rounds_but_still_latch_arbitration(self):
        budget = _budget(_clean_block_events() + [
            dict(event="merge", sha="c1", integration="m1"),
            dict(event="gate", sha="m1", verdict="fail"),
            dict(event="gate", sha="m1", verdict="fail"),
        ])
        self.assertEqual(budget["effective_rounds"], 1)
        self.assertEqual(budget["consec_gate_fails"], 2)
        self.assertIs(budget["gate_arbitration_latched"], True)

    def test_two_commit_block_counts_two_rounds_even_after_merge_gate(self):
        events = _clean_block_events("c1") + [
            dict(event="commit", sha="c2"),
            dict(event="gate", sha="c2", verdict="pass"),
            _review("c2"),
            dict(event="review_pass", sha="c2"),
            dict(event="merge", sha="c2", integration="m2"),
            dict(event="gate", sha="m2", verdict="pass"),
        ]
        self.assertEqual(_budget(events)["effective_rounds"], 2)

    def test_baseline_gate_on_base_sha_is_not_a_repair_round(self):
        budget = _budget([
            dict(event="new", base_sha="base000"),
            dict(event="gate", sha="base000", verdict="pass"),
            dict(event="commit", sha="c1"),
            dict(event="gate", sha="c1", verdict="pass"),
        ])
        self.assertEqual(budget["effective_rounds"], 1)

    def test_uncommitted_block_internal_gate_still_counts(self):
        budget = _budget([
            dict(event="new", base_sha="base000"),
            dict(event="gate", sha="worksha1", verdict="pass"),
        ])
        self.assertEqual(budget["effective_rounds"], 1)

    def test_anti_bypass_coordinator_direct_and_failed_writers_count_as_in_v240(self):
        events = [
            dict(event="new", base_sha="base000"),
        ] + [
            dict(event="exit", role="writer", model=GPT_WRITER, final_status="error",
                 reason="timeout", rc=5) for _ in range(12)
        ] + [
            dict(event="commit", sha="c1", writer_mode="coordinator_direct",
                 coordinator_model="gemini-4-neon"),
            dict(event="gate", sha="c1", verdict="pass"),
            dict(event="merge", sha="c1", integration="m1"),
            dict(event="gate", sha="m1", verdict="pass"),
        ]
        budget = _budget(events)
        # 12 failed writer attempts + the c1 candidate; the post-merge gate on m1 adds nothing.
        self.assertEqual(budget["effective_rounds"], 13)

    def test_anti_bypass_writer_attempts_before_single_commit_unchanged(self):
        events = [
            dict(event="exit", role="writer", model=GPT_WRITER, final_status="error", reason="timeout", rc=5),
            dict(event="exit", role="writer", model=GPT_WRITER, final_status="error", reason="timeout", rc=5),
            dict(event="exit", role="writer", model=GPT_WRITER, final_status="ok", reason="normal", rc=0),
            dict(event="commit", sha="aaa1111"),
            dict(event="gate", sha="aaa1111", verdict="pass"),
        ]
        self.assertEqual(_budget(events)["effective_rounds"], 3)


# ---------------------------------------------------------------------------
# 8. mmm_quota weekly-zero exhausted marking
# ---------------------------------------------------------------------------
NOW_TS = 1796400000


def _iso(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).isoformat()


class TestQuotaWeeklyExhausted(unittest.TestCase):
    def _collect(self):
        future = _iso(NOW_TS + 3 * 86400)
        past = _iso(NOW_TS - 3 * 86400)

        def acct(idx, name, usage, period_end, **top):
            snap = {}
            if usage is not None:
                snap["usage_percent"] = usage
            if period_end is not None:
                snap["period_end"] = period_end
            item = {"id": idx, "name": name, "status": "active", "schedulable": True,
                    "extra": {"grok_billing_snapshot": snap}}
            item.update(top)
            return item

        items = [
            acct(1, "alpha", 100, future),                                         # A: exhausted
            acct(2, "bravo", 100, past),                                           # B: stale snapshot
            acct(3, "charlie", None, future),                                      # C: missing usage
            acct(4, "delta", 100, future, rate_limit_reset_at=_iso(NOW_TS + 3600)),  # D: rate limited
        ]

        def fake_fetch(url, headers, timeout):
            return {"code": 0, "data": {"items": items, "pages": 1}}

        return mmm_quota.collect_grok_pool(
            origin="http://127.0.0.1:9", admin_key="adm_sc_fake_token_value",
            allow_win_registry=False, fetch_json=fake_fetch, now_ts=NOW_TS)

    def test_weekly_zero_with_future_period_end_is_exhausted_only(self):
        res = self._collect()
        self.assertTrue(res["ok"], res)
        by_name = {a["account"][:3]: a for a in res["accounts"]}
        a, b, c, d = by_name["alp"], by_name["bra"], by_name["cha"], by_name["del"]
        self.assertEqual(a["weekly_remaining_pct"], 0)
        self.assertEqual(a["state"], "exhausted")
        self.assertEqual(b["state"], "available")      # period already rolled over -> stale
        self.assertEqual(c["state"], "available")      # no usage data -> unknown, not exhausted
        self.assertEqual(d["state"], "rate_limited")   # higher-priority state is preserved
        self.assertEqual(res["available_count"], 2)
        self.assertEqual(res["rate_limited_count"], 1)
        self.assertEqual(res["unavailable_count"], 1)
        self.assertEqual(res["total"], 4)

    def test_report_renders_exhausted_account_in_plain_chinese(self):
        res = self._collect()
        report = {"generated_at": "t", "agy": {"ok": False, "error": "skipped"},
                  "codex_pool": {"ok": False, "error": "skipped"}, "grok_pool": res}
        text = mmm_quota.format_quota_report(report)
        by_name = {a["account"][:3]: a["account"] for a in res["accounts"]}
        lines = {key: next((ln for ln in text.splitlines() if masked in ln), "")
                 for key, masked in by_name.items()}
        self.assertIn("\u989d\u5ea6\u8017\u5c3d", lines["alp"])
        for other in ("bra", "cha", "del"):
            self.assertNotIn("\u989d\u5ea6\u8017\u5c3d", lines[other])


# ---------------------------------------------------------------------------
# Offline CLI fixture (stub pi + stub codex, one shared repo for the module)
# ---------------------------------------------------------------------------
_PI_STUB = r'''
import hashlib
import json
import os
from pathlib import Path
import sys
import time

DEFAULT_REPORT = "VERDICT: PASS\n\nNo blocking issues were found; the candidate behaves as documented."
args = sys.argv[1:]


def opt(name):
    return args[args.index(name) + 1] if name in args else None


state = Path(os.environ.get("STUB_STATE_DIR") or Path(__file__).resolve().parent)
state.mkdir(parents=True, exist_ok=True)
counter = state / "attempts.txt"
n = (int(counter.read_text()) if counter.exists() else 0) + 1
counter.write_text(str(n))

nonce = os.environ.get("MMM_RO_GUARD_NONCE")
guard = opt("-e")
if guard and nonce:
    digest = hashlib.sha256(Path(guard).read_bytes()).hexdigest()
    print("MMM_RO_GUARD_ACTIVE nonce=%s sha256=%s search=0" % (nonce, digest), file=sys.stderr, flush=True)
    with open(state / "nonces.txt", "a", encoding="utf-8") as fh:
        fh.write(nonce + "\n")

prompt_arg = opt("-p") or ""
if prompt_arg.startswith("@"):
    text = Path(prompt_arg[1:]).read_text(encoding="utf-8")
    (state / ("prompt-%d.txt" % n)).write_text(text, encoding="utf-8", newline="")

plan = [p for p in os.environ.get("STUB_PLAN", "").split(",") if p]
mode = plan[min(n, len(plan)) - 1] if plan else os.environ.get("STUB_MODE", "pass")
start = time.time()


def emit_text(text, error=None):
    msg = {"role": "assistant", "content": [{"type": "text", "text": text}]}
    if error:
        msg["stopReason"] = "error"
        msg["errorMessage"] = error
    print(json.dumps({"type": "message", "message": msg}), flush=True)
    print(json.dumps({"type": "agent_end", "stopReason": "error" if error else "stop"}), flush=True)


def fail(text):
    print(text, file=sys.stderr, flush=True)
    sys.exit(1)


if mode == "503":
    fail("API error (503): Service temporarily unavailable")
if mode == "concurrency":
    fail("gateway_concurrency_limit: Concurrency limit exceeded for account, please retry later")
if mode == "auth":
    fail("unexpected status 401 Unauthorized: invalid_api_key")
if mode == "quota":
    fail("Error: no credits remaining for this account")
if mode == "empty":
    print(json.dumps({"type": "agent_end", "stopReason": "stop"}), flush=True)
    sys.exit(0)
if mode == "prose":
    emit_text(os.environ["STUB_PROSE"])
    sys.exit(1)
if mode == "boundary":
    outside = os.environ["STUB_OUTSIDE"]
    print(json.dumps({"type": "tool_execution_start", "toolName": "read", "toolCallId": "c1",
                      "args": {"path": outside}}), flush=True)
    print(json.dumps({"type": "tool_execution_end", "toolName": "read", "toolCallId": "c1", "isError": True,
                      "result": {"content": [{"type": "text", "text": "blocked"}]}}), flush=True)
    emit_text("The read was blocked by the guard.", error=os.environ.get("STUB_BOUNDARY_ERR") or None)
    sys.exit(int(os.environ.get("STUB_BOUNDARY_RC", "0")))
if mode == "hold":
    Path(os.environ["STUB_HELD_FLAG"]).write_text("held", encoding="utf-8")
    release = Path(os.environ["STUB_RELEASE_FLAG"])
    deadline = time.time() + 40
    while not release.exists() and time.time() < deadline:
        time.sleep(0.05)

sleep_s = float(os.environ.get("STUB_SLEEP", "0") or 0)
if sleep_s:
    time.sleep(sleep_s)
for rel, content in json.loads(os.environ.get("STUB_WRITE") or "{}").items():
    target = Path.cwd() / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
timelog = os.environ.get("STUB_TIMELOG")
if timelog:
    Path(timelog, "%d.json" % os.getpid()).write_text(
        json.dumps({"start": start, "end": time.time(), "model": opt("--model")}), encoding="utf-8")
emit_text(os.environ.get("STUB_REPORT") or DEFAULT_REPORT)
'''

_CODEX_STUB = r'''
import json
import os
from pathlib import Path
import re
import subprocess
import sys

args = sys.argv[1:]
cwd = Path(os.getcwd())
prompt = sys.stdin.buffer.read().decode("utf-8", "replace")
keys = ("TEMP", "TMP", "TMPDIR", "PYTEST_DEBUG_TEMPROOT", "PYTEST_ADDOPTS",
        "PYTHONDONTWRITEBYTECODE", "CODEX_HOME")
rec = {k: os.environ.get(k) for k in keys}
rec["cwd"] = str(cwd)
rec["prompt_len"] = len(prompt)

written = []
temp = os.environ.get("TEMP")
if temp:
    Path(temp).mkdir(parents=True, exist_ok=True)
    p = Path(temp) / "stub-dummy.tmp"
    p.write_text("x", encoding="utf-8")
    written.append(str(p))
m = re.search(r"--basetemp=(\"[^\"]+\"|'[^']+'|\S+)", os.environ.get("PYTEST_ADDOPTS") or "")
if m:
    base = Path(m.group(1).strip("\"'"))
    base.mkdir(parents=True, exist_ok=True)
    p = base / "stub-dummy.txt"
    p.write_text("x", encoding="utf-8")
    written.append(str(p))
    rec["basetemp"] = str(base)
test_file = cwd / "tests" / "test_service.py"
test_file.parent.mkdir(parents=True, exist_ok=True)
test_file.write_text("def test_service():\n    assert False\n", encoding="utf-8")
rec["written"] = written
rec["porcelain"] = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"],
                                  cwd=str(cwd), capture_output=True, text=True).stdout
Path(os.environ["STUB_RECORD"]).write_text(json.dumps(rec), encoding="utf-8")
last = args[args.index("-o") + 1]
Path(last).write_text("tests written", encoding="utf-8")
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "tests written"}}), flush=True)
print(json.dumps({"type": "turn.completed"}), flush=True)
'''


def _launcher(root, name, script_text):
    script = root / (name + "_stub.py")
    script.write_text(script_text, encoding="utf-8")
    if os.name == "nt":
        launcher = root / (name + "-stub.cmd")
        launcher.write_text(f'@echo off\n"{sys.executable}" -X utf8 -I -B "{script}" %*\n', encoding="utf-8")
    else:
        launcher = root / (name + "-stub")
        launcher.write_text(
            f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -X utf8 -I -B {shlex.quote(str(script))} "$@"\n',
            encoding="utf-8")
        launcher.chmod(0o700)
    return launcher


class _Shared:
    """One git repo + coordinator dir reused by every CLI test (each test makes its own block)."""

    def __init__(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="mmm-v241-")
        self.root = root = Path(self._tmp.name).resolve()
        self.repo, self.coord = root / "repo", root / "coord"
        for path in (self.repo, self.coord, root / "home", root / "hooks", root / "tmp",
                     root / "locks", root / "stubs"):
            path.mkdir()
        pi_agent_dir = root / "home" / ".pi" / "agent"
        pi_agent_dir.mkdir(parents=True, exist_ok=True)
        (pi_agent_dir / "models.json").write_text(
            json.dumps({"providers": {"test-offline": {"baseUrl": "http://localhost:60031/v1"}}}),
            encoding="utf-8",
        )
        system_keys = {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "SYSTEMDRIVE"}
        self.env = {k: v for k, v in os.environ.items() if k.upper() in system_keys}
        self.env.update(
            HOME=str(root / "home"), USERPROFILE=str(root / "home"),
            TMPDIR=str(root / "tmp"), TMP=str(root / "tmp"), TEMP=str(root / "tmp"),
            GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="file",
            MMM_COORD_OWNER="test-coord", MMM_ORCA_UI="off", CI="1", MMM_TEST_MODE="1",
            MMM_PI_BIN=str(_launcher(root / "stubs", "pi", _PI_STUB)),
            MMM_CODEX_BIN=str(_launcher(root / "stubs", "codex", _CODEX_STUB)),
            MMM_CODEX_API_KEY="agt_codex_test123456", MMM_GPT_WRITER_RUNNER="codex",
            MMM_PI_GPT_PROVIDER="test-offline", MMM_PI_GROK_PROVIDER="test-offline",
            MMM_GROK_LOCK_DIR=str(root / "locks"), MMM_GROK_SLOT_WAIT_SEC="10",
            MMM_RO_RETRY_MAX="0", MMM_RO_RETRY_BASE_SEC="0.05",
        )
        self.git("init", "-b", "main")
        self.git("config", "user.name", "Hotfix Tester")
        self.git("config", "user.email", "hotfix@example.test")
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
            "test_globs": ["tests/**"],
        }), encoding="utf-8")
        (self.coord / "baseline.json").write_text(json.dumps({
            "sha": self.git("rev-parse", "HEAD"), "collected": 0,
            "xfail_max": 0, "skipped_max": 0, "vitest_files_min": 0, "vitest_tests_min": 0,
        }), encoding="utf-8")
        self.require_ok(self.mmm("lock", "test-coord"))
        self.seq = 0

    def cleanup(self):
        self._tmp.cleanup()

    def run(self, *args, cwd=None, env=None, timeout=90):
        return subprocess.run(args, cwd=cwd or self.repo, env=env or self.env, timeout=timeout,
                              capture_output=True, text=True, encoding="utf-8", errors="replace")

    @staticmethod
    def require_ok(proc):
        if proc.returncode != 0:
            raise AssertionError(proc.stdout + proc.stderr)

    def git(self, *args, cwd=None):
        proc = self.run("git", *args, cwd=cwd)
        self.require_ok(proc)
        return proc.stdout.strip()

    def mmm(self, *args, env=None, timeout=90):
        return self.run(sys.executable, "-X", "utf8", "-I", "-B", str(MMM_BLOCK_PATH), *args,
                        env=env, timeout=timeout)

    def popen_mmm(self, *args, env):
        return subprocess.Popen(
            [sys.executable, "-X", "utf8", "-I", "-B", str(MMM_BLOCK_PATH), *args],
            cwd=self.repo, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace")

    def new_block(self, allowed=("README.md",)):
        self.seq += 1
        name = "hf%d-%d" % (os.getpid() % 100000, self.seq)
        self.require_ok(self.mmm("new", name, "--risk", "normal", "--no-clone-deps"))
        wt = next(Path(rec.splitlines()[0][len("worktree "):])
                  for rec in self.git("worktree", "list", "--porcelain").split("\n\n")
                  if f"branch refs/heads/{name}" in rec.splitlines())
        bdir = self.coord / "blocks" / name
        (bdir / "allowed.txt").write_text("\n".join(allowed) + "\n", encoding="utf-8")
        prompt = bdir / "user-prompt.md"
        prompt.write_text("USER-PROMPT-MARKER-%s: do the assigned work.\n" % name, encoding="utf-8")
        self.require_ok(self.mmm("no-tdd", name, "--reason", "offline v241 hotfix fixture"))
        return name, wt, bdir, prompt

    def events(self):
        path = self.coord / "events.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


_SHARED = None


def _shared():
    global _SHARED
    if _SHARED is None:
        _SHARED = _Shared()
    return _SHARED


def tearDownModule():
    global _SHARED
    if _SHARED is not None:
        _SHARED.cleanup()
        _SHARED = None


class _CliCase(unittest.TestCase):
    """Base class: shared repo + per-test env/state helpers (no tests of its own)."""

    @classmethod
    def setUpClass(cls):
        cls.sh = _shared()

    def setUp(self):
        self.env = dict(self.sh.env)
        self.state = Path(tempfile.mkdtemp(prefix="stub-state-", dir=str(self.sh.root / "tmp")))
        self.env["STUB_STATE_DIR"] = str(self.state)
        self.mark = len(self.sh.events())

    def block(self, **kw):
        self.name, self.wt, self.bdir, self.prompt = self.sh.new_block(**kw)
        self.mark = len(self.sh.events())
        return self.name

    def fresh_state(self):
        """New private stub-state dir (attempt counter, nonces, captured prompts) for one mmm-block call."""
        self.state = Path(tempfile.mkdtemp(prefix="stub-state-", dir=str(self.sh.root / "tmp")))
        self.env["STUB_STATE_DIR"] = str(self.state)
        return self.state

    def run_role(self, role, model, label, env=None, extra=(), name=None):
        return self.sh.mmm("run", name or self.name, "--role", role, "--model", model,
                           "--prompt-file", str(self.prompt),
                           "--out", str(self.bdir / f"{label}.md"), *extra, env=env or self.env)

    def new_events(self, kind, name=None, **filters):
        rows = self.sh.events()[self.mark:]
        return [r for r in rows if r.get("event") == kind and r.get("block") == (name or self.name)
                and all(r.get(k) == v for k, v in filters.items())]

    def stub_prompt(self, n=1):
        return (self.state / f"prompt-{n}.txt").read_text(encoding="utf-8")


def _under(child, parent):
    c = os.path.normcase(os.path.realpath(str(child)))
    p = os.path.normcase(os.path.realpath(str(parent)))
    try:
        return os.path.commonpath([c, p]) == p
    except ValueError:
        return False


# ---------------------------------------------------------------------------
# 3b. Reviewer exit classification must not probe model prose; boundary subtype
# ---------------------------------------------------------------------------
class TestReviewerClassificationCli(_CliCase):
    def test_reviewer_prose_mentioning_rate_limit_or_connection_error_is_provider_error(self):
        self.block()
        for label, phrase in (("rate", "the retry loop must handle a rate limit response correctly"),
                              ("conn", "the client logs Connection error and reconnects")):
            with self.subTest(phrase=phrase):
                mark = len(self.sh.events())
                env = dict(self.env, STUB_MODE="prose",
                           STUB_PROSE="Code-review discussion: %s. VERDICT: PASS." % phrase)
                proc = self.run_role("reviewer", GPT_REVIEWER, "prose-" + label, env=env)
                exits = [e for e in self.sh.events()[mark:]
                         if e.get("event") == "exit" and e.get("block") == self.name]
                self.assertEqual(len(exits), 1, proc.stdout + proc.stderr)
                self.assertEqual(exits[0].get("proc_rc"), 1, exits[0])
                self.assertEqual(exits[0].get("reason"), "provider_error", exits[0])
                self.assertEqual(exits[0].get("rc"), 1, exits[0])
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)

    def test_boundary_violation_exit_carries_a_boundary_subtype_not_provider_error(self):
        self.block()
        outside = str(self.sh.root / "outside-secret.txt")
        for label, extra in (("clean", {}),
                             ("errored", {"STUB_BOUNDARY_ERR": "tool call blocked by guard",
                                          "STUB_BOUNDARY_RC": "1"})):
            with self.subTest(stub=label):
                mark = len(self.sh.events())
                env = dict(self.env, STUB_MODE="boundary", STUB_OUTSIDE=outside, **extra)
                proc = self.run_role("reviewer", GPT_REVIEWER, "boundary-" + label, env=env)
                exits = [e for e in self.sh.events()[mark:]
                         if e.get("event") == "exit" and e.get("block") == self.name]
                self.assertEqual(len(exits), 1, proc.stdout + proc.stderr)
                self.assertEqual(exits[0].get("reason"), "boundary_violation", exits[0])
                subtype = exits[0].get("error_subtype")
                self.assertTrue(isinstance(subtype, str) and subtype, exits[0])
                self.assertNotEqual(subtype, "provider_error", exits[0])
                self.assertEqual(proc.returncode, 9, proc.stdout + proc.stderr)


# ---------------------------------------------------------------------------
# 5. Auto-injected test-writer preamble
# ---------------------------------------------------------------------------
class TestTestWriterPreamble(_CliCase):
    ALLOWED = ("app/service.py", "tests/test_service.py")
    NEW_TEST = {"tests/test_service.py": "def test_service():\n    assert False\n"}

    def test_preamble_precedes_prompt_and_states_boundaries(self):
        self.block(allowed=self.ALLOWED)
        user_prompt = self.prompt.read_text(encoding="utf-8")
        env = dict(self.env, STUB_MODE="write", STUB_WRITE=json.dumps(self.NEW_TEST))
        proc = self.run_role("test-writer", GROK, "tw", env=env)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        prompt = self.stub_prompt()
        self.assertIn(user_prompt, prompt)
        preamble = prompt[:prompt.rindex(user_prompt)]
        self.assertTrue(preamble.strip(), "no preamble is injected before the user prompt")
        self.assertIn("tests/test_service.py", preamble)
        self.assertRegex(preamble, r"(?i)intersect|\u4ea4\u96c6|\u2229")
        self.assertRegex(preamble, r"(?i)allowed\.txt")
        self.assertRegex(preamble, r"(?i)test_globs|test globs|test glob")
        self.assertRegex(preamble, r"(?i)(?:production|non-test|\u751f\u4ea7|\u975e\u6d4b\u8bd5|\u4e1a\u52a1)")
        self.assertRegex(preamble, r"(?i)(?:do not|must not|never|forbid|\u4e25\u7981|\u7981\u6b62|\u4e0d\u5f97)")
        self.assertIn("OUT.md", preamble)
        self.assertRegex(preamble, r"(?i)(?:report|\u62a5\u544a)")

    def test_writer_role_does_not_get_the_test_writer_preamble(self):
        self.block(allowed=self.ALLOWED)
        user_prompt = self.prompt.read_text(encoding="utf-8")
        env = dict(self.env, STUB_MODE="pass")
        proc = self.run_role("writer", GROK, "wr", env=env)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        prompt = self.stub_prompt()
        self.assertIn(user_prompt, prompt)
        self.assertNotIn("OUT.md", prompt)
        self.assertNotRegex(prompt, r"(?i)intersect|\u4ea4\u96c6|\u2229")
        self.assertNotIn("tests/test_service.py", prompt)

    def test_test_writer_violation_enforcement_still_rolls_back_disobedient_writes(self):
        self.block(allowed=self.ALLOWED)
        writes = dict(self.NEW_TEST, **{"app/service.py": "VALUE = 1\n", "work/OUT.md": "report\n"})
        env = dict(self.env, STUB_MODE="write", STUB_WRITE=json.dumps(writes))
        proc = self.run_role("test-writer", GROK, "tw-bad", env=env)
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        violations = self.new_events("test_writer_violation")
        self.assertEqual(len(violations), 1, proc.stdout + proc.stderr)
        self.assertIn("app/service.py", violations[0]["bad_files"])
        self.assertIn("work/OUT.md", violations[0]["bad_files"])
        self.assertFalse((self.wt / "app" / "service.py").exists())
        self.assertFalse((self.wt / "work" / "OUT.md").exists())


# ---------------------------------------------------------------------------
# 6. Codex private temp dir + pytest cache isolation
# ---------------------------------------------------------------------------
class TestCodexPrivateTemp(_CliCase):
    def test_codex_run_uses_private_worktree_temp_and_cleans_it_up(self):
        self.block(allowed=("app/service.py", "tests/test_service.py"))
        record = self.state / "codex-record.json"
        env = dict(self.env, STUB_RECORD=str(record), MMM_GPT_WRITER_RUNNER="codex")
        proc = self.run_role("test-writer", GPT_WRITER, "codex-tw", env=env)
        self.assertTrue(record.exists(), "codex stub never ran: " + proc.stdout + proc.stderr)
        rec = json.loads(record.read_text(encoding="utf-8"))
        wt = Path(rec["cwd"])
        private_root = wt / ".mmm-tmp"

        exits = self.new_events("exit", role="test-writer")
        self.assertEqual(len(exits), 1, proc.stdout + proc.stderr)
        self.assertEqual(self.new_events("test_writer_violation"), [], "private temp dir tripped the violation check")
        self.assertEqual(exits[0].get("final_status"), "ok", exits[0])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        run_tag = re.search(r"run-test-writer-(.+)\.log$", os.path.basename(exits[0]["log"])).group(1)

        # 1. all temp roots are private and live inside the worktree sandbox; CODEX_HOME stays outside
        for key in ("TEMP", "TMP", "TMPDIR", "PYTEST_DEBUG_TEMPROOT"):
            with self.subTest(env=key):
                self.assertTrue(rec.get(key), key + " is not set")
                self.assertTrue(_under(rec[key], private_root), "%s=%s" % (key, rec[key]))
                self.assertTrue(_under(rec[key], private_root / run_tag), "%s not per-run: %s" % (key, rec[key]))
        codex_home = rec["CODEX_HOME"]
        self.assertTrue(codex_home)
        self.assertFalse(_under(codex_home, self.sh.root / "tmp"), codex_home)
        self.assertFalse(_under(codex_home, wt), codex_home)

        # 2./3. pytest cache + bytecode isolation
        addopts = rec.get("PYTEST_ADDOPTS") or ""
        self.assertRegex(addopts, r"-p[ =]no:cacheprovider")
        self.assertTrue(rec.get("basetemp"), "PYTEST_ADDOPTS lacks --basetemp: %r" % addopts)
        self.assertTrue(_under(rec["basetemp"], private_root / run_tag), rec["basetemp"])
        self.assertEqual(rec.get("PYTHONDONTWRITEBYTECODE"), "1")

        # 4. excluded locally (never via tracked .gitignore) and invisible to git status
        exclude = self.sh.git("rev-parse", "--git-path", "info/exclude", cwd=wt)
        exclude_path = Path(exclude) if os.path.isabs(exclude) else wt / exclude
        self.assertIn(".mmm-tmp", exclude_path.read_text(encoding="utf-8"))
        self.assertFalse((wt / ".gitignore").exists())
        self.assertNotIn(".mmm-tmp", rec["porcelain"])
        self.assertNotIn(".mmm-tmp", self.sh.git("status", "--porcelain", "--untracked-files=all", cwd=wt))

        # 5. the per-run directory is completely cleaned up afterwards
        self.assertFalse((private_root / run_tag).exists(), "per-run .mmm-tmp dir leaked")
        for leaked in rec["written"]:
            self.assertFalse(os.path.exists(leaked), leaked)
        self.assertTrue((wt / "tests" / "test_service.py").exists(), "legit test file must survive cleanup")


# ---------------------------------------------------------------------------
# 7. Grok concurrency=1 lock + read-only bounded backoff retry
# ---------------------------------------------------------------------------
class TestGrokLockAndRetry(_CliCase):
    def _ro_attempts(self, plan, extra_env=None, role="reviewer", model=GROK, label="ro"):
        env = dict(self.env, STUB_PLAN=plan, MMM_RO_RETRY_MAX="2", MMM_RO_RETRY_BASE_SEC="0.05")
        env.update(extra_env or {})
        proc = self.run_role(role, model, label, env=env)
        spawns = self.new_events("spawn", role=role)
        exits = self.new_events("exit", role=role)
        return proc, spawns, exits

    @staticmethod
    def _attempt_field(spawn, exit_, key):
        for row in (exit_, spawn):
            if row.get(key) is not None:
                return row[key]
        return None

    def test_read_only_retries_transient_errors_with_paired_events_and_fresh_guard(self):
        self.block()
        proc, spawns, exits = self._ro_attempts("503,concurrency,pass")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual((len(spawns), len(exits)), (3, 3), proc.stdout + proc.stderr)
        run_ids = [s["run_id"] for s in spawns]
        self.assertEqual(len(set(run_ids)), 3)
        self.assertEqual(sorted(e["run_id"] for e in exits), sorted(run_ids))
        by_run = {e["run_id"]: e for e in exits}
        ordered = [(s, by_run[s["run_id"]]) for s in spawns]
        self.assertEqual([e["reason"] for _, e in ordered], ["network", "network", "normal"])
        self.assertEqual([e.get("error_subtype") for _, e in ordered[:2]],
                         ["upstream_transient", "concurrency_limit"])
        self.assertEqual(ordered[2][1].get("review_verdict"), "PASS")
        self.assertEqual(ordered[2][1].get("rc"), 0)
        self.assertIsNone(self._attempt_field(*ordered[0], "retry_of"))
        for attempt, (spawn, exit_) in enumerate(ordered[1:], 1):
            self.assertEqual(self._attempt_field(spawn, exit_, "retry_of"), run_ids[0])
            self.assertEqual(self._attempt_field(spawn, exit_, "retry_attempt"), attempt)
        for _spawn, exit_ in ordered:
            self.assertIs(exit_.get("isolation_verified"), True, exit_)
        nonces = (self.state / "nonces.txt").read_text(encoding="utf-8").split()
        self.assertEqual(len(nonces), 3)
        self.assertEqual(len(set(nonces)), 3, "every retry needs a fresh guard nonce")

    def test_writer_and_test_writer_never_auto_retry_transient_errors(self):
        for role in ("writer", "test-writer"):
            with self.subTest(role=role):
                self.block(allowed=("README.md", "tests/*"))
                self.fresh_state()
                proc, spawns, exits = self._ro_attempts("503,pass", role=role, label="w-" + role)
                self.assertEqual((len(spawns), len(exits)), (1, 1), proc.stdout + proc.stderr)
                self.assertEqual(exits[0].get("reason"), "network")
                self.assertEqual(proc.returncode, 8, proc.stdout + proc.stderr)
                self.assertEqual((self.state / "attempts.txt").read_text(), "1")

    def test_read_only_never_retries_auth_quota_or_boundary(self):
        self.block()
        outside = str(self.sh.root / "outside-secret.txt")
        for mode, reason, code in (("auth", "auth", 7), ("quota", "quota", 4), ("boundary", "boundary_violation", 9)):
            with self.subTest(mode=mode):
                self.fresh_state()
                mark = len(self.sh.events())
                env = dict(self.env, STUB_PLAN=mode + ",pass", STUB_OUTSIDE=outside, STUB_BOUNDARY_RC="1",
                           MMM_RO_RETRY_MAX="2", MMM_RO_RETRY_BASE_SEC="0.05")
                proc = self.run_role("reviewer", GROK, "noretry-" + mode, env=env)
                rows = [e for e in self.sh.events()[mark:] if e.get("block") == self.name]
                self.assertEqual(len([e for e in rows if e["event"] == "spawn"]), 1, proc.stdout + proc.stderr)
                exits = [e for e in rows if e["event"] == "exit"]
                self.assertEqual(len(exits), 1)
                self.assertEqual(exits[0].get("reason"), reason)
                self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)

    def test_two_concurrent_grok_runs_never_overlap(self):
        self.block()
        timelog = self.state / "timelogs"
        timelog.mkdir()
        procs = []
        for i in (1, 2):
            env = dict(self.env, STUB_MODE="pass", STUB_SLEEP="1.2", STUB_TIMELOG=str(timelog),
                       STUB_STATE_DIR=str(self.state / f"p{i}"), MMM_RO_RETRY_MAX="0",
                       MMM_GROK_SLOT_WAIT_SEC="30")
            procs.append(self.sh.popen_mmm(
                "run", self.name, "--role", "reviewer", "--model", GROK,
                "--prompt-file", str(self.prompt), "--out", str(self.bdir / f"conc-{i}.md"), env=env))
        results = [p.communicate(timeout=120) + (p.returncode,) for p in procs]
        for out, err, rc in results:
            self.assertEqual(rc, 0, out + err)
        windows = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(timelog.glob("*.json"))]
        self.assertEqual(len(windows), 2)
        first, second = sorted(windows, key=lambda w: w["start"])
        self.assertLessEqual(first["end"], second["start"] + 0.05,
                             "grok runs overlapped: %r" % (windows,))

    def test_slot_timeout_fails_cleanly_and_gpt_is_not_blocked(self):
        self.block()
        held, release = self.state / "held.flag", self.state / "release.flag"
        holder_env = dict(self.env, STUB_MODE="hold", STUB_HELD_FLAG=str(held), STUB_RELEASE_FLAG=str(release),
                          STUB_STATE_DIR=str(self.state / "holder"), MMM_GROK_SLOT_WAIT_SEC="30")
        holder = self.sh.popen_mmm("run", self.name, "--role", "reviewer", "--model", GROK,
                                   "--prompt-file", str(self.prompt),
                                   "--out", str(self.bdir / "holder.md"), env=holder_env)
        try:
            deadline = time.time() + 45
            while not held.exists() and time.time() < deadline and holder.poll() is None:
                time.sleep(0.1)
            self.assertTrue(held.exists(), "holder stub never started")
            mark = len(self.sh.events())
            env = dict(self.env, STUB_MODE="pass", STUB_STATE_DIR=str(self.state / "waiter"),
                       MMM_GROK_SLOT_WAIT_SEC="0.4", MMM_RO_RETRY_MAX="0")
            started = time.time()
            waiter = self.run_role("reviewer", GROK, "waiter", env=env)
            elapsed = time.time() - started
            self.assertIsNone(holder.poll(), "holder must still be running while the waiter gives up")
            gpt_env = dict(self.env, STUB_MODE="pass", STUB_STATE_DIR=str(self.state / "gpt"),
                           MMM_GROK_SLOT_WAIT_SEC="0.4", MMM_RO_RETRY_MAX="0")
            gpt = self.run_role("reviewer", GPT_REVIEWER, "gpt-free", env=gpt_env)
            exits = [e for e in self.sh.events()[mark:]
                     if e.get("event") == "exit" and e.get("block") == self.name and e.get("model") == GROK]
            self.assertEqual(waiter.returncode, 8, waiter.stdout + waiter.stderr)
            self.assertEqual(len(exits), 1, waiter.stdout + waiter.stderr)
            self.assertEqual(exits[0].get("reason"), "network")
            self.assertEqual(exits[0].get("error_subtype"), "concurrency_limit")
            self.assertLess(elapsed, 40, "slot wait did not honour MMM_GROK_SLOT_WAIT_SEC")
            self.assertEqual(gpt.returncode, 0, "GPT must not be blocked by the Grok lock: " + gpt.stdout + gpt.stderr)
        finally:
            release.write_text("go", encoding="utf-8")
            try:
                out, err = holder.communicate(timeout=90)
            except subprocess.TimeoutExpired:
                holder.kill()
                out, err = holder.communicate()
        self.assertEqual(holder.returncode, 0, out + err)


# ---------------------------------------------------------------------------
# 9. cmd_status reminder for merged-but-unfinished blocks
# ---------------------------------------------------------------------------
MERGED_RE = re.compile(r"已合并|already[ _-]merged", re.I)


class TestStatusMergedReminder(_CliCase):
    def _state_head(self, name):
        path = self.sh.coord / "blocks" / f"{name}.state"
        return path.read_text(encoding="utf-8").splitlines()[0].strip()

    def test_merged_but_unfinished_block_prompts_finish_without_mutating_state(self):
        fresh = self.block()
        before_summary = self.sh.mmm("status", env=self.env)
        before_single = self.sh.mmm("status", fresh, env=self.env)
        self.assertEqual(before_summary.returncode, 0, before_summary.stderr)
        self.assertEqual(before_single.returncode, 0, before_single.stderr)
        for proc in (before_summary, before_single):
            self.assertNotRegex(proc.stdout, MERGED_RE, "unmerged blocks must not show the reminder")

        name = self.block()
        (self.wt / "README.md").write_text("repair 1\n", encoding="utf-8")
        self.sh.require_ok(self.sh.mmm("commit", name, "--coordinator-direct", "-m", "repair 1", "--author", AUTHOR, env=self.env))
        sha = self.sh.git("rev-parse", "HEAD", cwd=self.wt)
        self.sh.require_ok(self.sh.mmm("gate", name, sha, "--timeout", "30", env=self.env))
        self.sh.require_ok(self.run_role("reviewer", GPT_REVIEWER, "pass-review",
                                         env=dict(self.env, STUB_MODE="pass")))
        self.sh.require_ok(self.sh.mmm("review-pass", name, sha, "--model", GPT_REVIEWER,
                                       "--file", str(self.bdir / "pass-review.md"), env=self.env))
        self.sh.require_ok(self.sh.mmm("merge", name, sha, env=self.env))
        self.assertEqual(self._state_head(name), "in_progress")

        summary = self.sh.mmm("status", env=self.env)
        single = self.sh.mmm("status", name, env=self.env)
        other = self.sh.mmm("status", fresh, env=self.env)
        for label, proc in (("summary", summary), ("single", single)):
            with self.subTest(view=label):
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertRegex(proc.stdout, MERGED_RE)
                self.assertIn("finish", proc.stdout)
        self.assertIn(name, summary.stdout)
        self.assertNotRegex(other.stdout, MERGED_RE, "a block still at base_sha must not claim to be merged")
        self.assertEqual(self._state_head(name), "in_progress", "status must never mutate block state")


# ---------------------------------------------------------------------------
# 10. R1 audit hardening regressions (10 targeted contracts)
# ---------------------------------------------------------------------------
class TestV241R1AuditHardening(_CliCase):
    def test_advisory_descriptive_subheading_blocking_calls_does_not_open_blocking(self):
        adv_only = (
            "## ADVISORY\n"
            "### Blocking calls in the parser\n"
            "- src/parser.py:42 — mention of blocking I/O in advisory notes.\n\n"
            "VERDICT: FAIL\n"
        )
        det = _detail(adv_only)
        self.assertEqual(det["verdict"], "INVALID", det)
        self.assertEqual(det["file_line_refs"], [])

        real_heading = (
            "## BLOCKING Findings\n"
            "- src/real.py:19 — breaks transactional invariant causing data loss.\n\n"
            "## ADVISORY Notes\n"
            "### Blocking calls in the parser\n"
            "- src/parser.py:42 — non-blocking note.\n\n"
            "VERDICT: FAIL\n"
        )
        det2 = _detail(real_heading)
        self.assertEqual(det2["verdict"], "FAIL", det2)
        self.assertEqual(det2["file_line_refs"], ["src/real.py:19"])

    def test_non_citation_inline_advisory_does_not_swallow_following_general_finding(self):
        report = (
            "**ADVISORY [LOW]** Consider renaming this helper in a future cleanup.\n\n"
            "- src/pay.py:88 — missing lock allows double charge on retry.\n\n"
            "VERDICT: FAIL\n"
        )
        det = _detail(report)
        self.assertEqual(det["verdict"], "FAIL", det)
        self.assertEqual(det["file_line_refs"], ["src/pay.py:88"])

    def test_arbitration_rejects_long_placeholder_and_non_decisions(self):
        long_ph = "ARBITRATION: <" + ("x" * 105) + ">"
        for bad in (
            "ARBITRATION: pending",
            "ARBITRATION RULING: TBD",
            "仲裁裁决：待定",
            long_ph,
            "ARBITRATION: {{decision}}",
        ):
            with self.subTest(report=bad):
                self.assertFalse(mmm_v2.has_valid_arbitration_report(bad))
        self.assertTrue(mmm_v2.has_valid_arbitration_report("**ARBITRATION RULING: APPROVE_DIRECTION**"))

    def test_parsers_ignore_network_or_quota_phrases_in_json_event_bodies(self):
        tmp = Path(tempfile.mkdtemp(prefix="parser-nonbody-", dir=str(self.sh.root / "tmp")))
        # 1) Pi JSONL with tool result mentioning "Connection error" and no assistant text
        pi_log = tmp / "pi.log"
        pi_out = tmp / "pi.out"
        pi_log.write_text(
            json.dumps({
                "type": "tool_execution_end", "toolName": "read", "toolCallId": "c1", "isError": False,
                "result": {"content": [{"type": "text", "text": "docs: handle Connection error and 503"}]},
            }) + "\n",
            encoding="utf-8",
        )
        pi_res = mmm_v2.parse_pi_jsonl_file(str(pi_log), str(pi_out), write_out=False)
        self.assertNotEqual(pi_res.get("reason"), "network", pi_res)

        # 2) AGY incomplete stream-json whose text_delta discusses rate limit / Connection error
        agy_log = tmp / "agy.log"
        agy_err = tmp / "agy.err"
        agy_out = tmp / "agy.out"
        agy_log.write_text(
            json.dumps({
                "event": "step_update",
                "step_update": {"step_type": "text", "text_delta": "Fix rate limit and Connection error handling"},
            }) + "\n",
            encoding="utf-8",
        )
        agy_err.write_text("", encoding="utf-8")
        agy_res = mmm_v2.parse_agy_output(str(agy_log), str(agy_err), str(agy_out))
        self.assertEqual(agy_res.get("final_status"), "error", agy_res)
        self.assertEqual(agy_res.get("reason"), "provider_error", agy_res)

        # 3) Codex JSONL whose command_execution mentions "Connection error" without turn.completed
        cdx_log = tmp / "cdx.log"
        cdx_err = tmp / "cdx.err"
        cdx_out = tmp / "cdx.out"
        cdx_log.write_text(
            json.dumps({
                "type": "item.completed",
                "item": {"type": "command_execution", "command": "grep 'Connection error' src/net.py"},
            }) + "\n",
            encoding="utf-8",
        )
        cdx_err.write_text("", encoding="utf-8")
        cdx_res = mmm_v2.parse_codex_jsonl_file(str(cdx_log), str(cdx_err), str(cdx_out), write_out=False)
        self.assertNotEqual(cdx_res.get("reason"), "network", cdx_res)

    def test_budget_post_merge_reopened_block_and_explicit_gate_scope(self):
        blk = "reopen-b"
        events = [
            dict(event="new", base_sha="0000001"),
            dict(event="commit", sha="1111111"),
            dict(event="gate", sha="1111111", verdict="pass", gate_scope="block"),
            dict(event="merge", sha="1111111", integration="2222222"),
            dict(event="gate", sha="2222222", verdict="pass", gate_scope="integration"),
            dict(event="gate", sha="0000001", verdict="pass", gate_scope="baseline"),
            # Reopened block after merge: new writer spawn followed by a new candidate gate
            dict(event="spawn", role="writer", model=GPT_WRITER),
            dict(event="gate", sha="3333333", verdict="pass", gate_scope="block"),
        ]
        rows = [("events.jsonl", i, {"block": blk, "schema_version": 2, **ev}) for i, ev in enumerate(events, 1)]
        bud = mmm_v2.compute_block_budget(blk, rows)
        self.assertEqual(bud["effective_rounds"], 2, bud)

    def test_quota_exhausted_requires_same_authoritative_snapshot_source(self):
        now = datetime.datetime(2026, 12, 5, 12, 0, 0, tzinfo=datetime.timezone.utc)
        future = (now + datetime.timedelta(days=2)).isoformat().replace("+00:00", "Z")
        stale_mixed = {
            "id": 901,
            "name": "mixed@example.test",
            "status": "active",
            "schedulable": True,
            "usage_percent": 100,
            "extra": {"grok_billing_snapshot": {"period_end": future}},
        }
        norm = mmm_quota._normalize_grok_account(stale_mixed, now.timestamp())
        self.assertEqual(norm["state"], "available", norm)

    def test_test_writer_edits_to_already_dirty_prod_file_or_stray_mmm_tmp_sibling_are_caught(self):
        # (a) Pre-existing dirty production file modified further by test-writer
        self.block(allowed=("README.md", "tests/test_service.py"))
        (self.wt / "README.md").write_text("dirty v1\n", encoding="utf-8")
        writes = {
            "tests/test_service.py": "def test_x():\n    assert False\n",
            "README.md": "dirty v2\n",
        }
        env = dict(self.env, STUB_MODE="write", STUB_WRITE=json.dumps(writes))
        proc = self.run_role("test-writer", GROK, "tw-dirty-prod", env=env)
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        viols = self.new_events("test_writer_violation")
        self.assertEqual(len(viols), 1, proc.stdout + proc.stderr)
        self.assertIn("README.md", viols[0]["bad_files"])

        # (b) Stray sibling inside .mmm-tmp/ alongside a legitimate test write
        self.block(allowed=("app/service.py", "tests/test_service.py"))
        writes2 = {
            "tests/test_service.py": "def test_y():\n    assert False\n",
            ".mmm-tmp/evil.py": "print('sneaky')\n",
        }
        env2 = dict(self.env, STUB_MODE="write", STUB_WRITE=json.dumps(writes2))
        proc2 = self.run_role("test-writer", GROK, "tw-stray-tmp", env=env2)
        self.assertNotEqual(proc2.returncode, 0, proc2.stdout + proc2.stderr)
        viols2 = self.new_events("test_writer_violation")
        self.assertEqual(len(viols2), 1, proc2.stdout + proc2.stderr)
        self.assertTrue(any("evil.py" in f for f in viols2[0]["bad_files"]), viols2[0])

    def test_codex_replaces_conflicting_pytest_basetemp_and_skips_git_exclude_outside_repo(self):
        self.block(allowed=("app/service.py", "tests/test_service.py"))
        record = self.state / "codex-basetemp.json"
        env = dict(
            self.env,
            STUB_RECORD=str(record),
            MMM_GPT_WRITER_RUNNER="codex",
            PYTEST_ADDOPTS="--basetemp=/external/shared-tmp -k smoke_case",
        )
        proc = self.run_role("test-writer", GPT_WRITER, "codex-bt", env=env)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        rec = json.loads(record.read_text(encoding="utf-8"))
        addopts = rec.get("PYTEST_ADDOPTS") or ""
        self.assertNotIn("/external/shared-tmp", addopts)
        self.assertIn("-k", addopts)
        self.assertIn("smoke_case", addopts)
        self.assertTrue(_under(rec["basetemp"], Path(rec["cwd"]) / ".mmm-tmp"), rec["basetemp"])

        # Non-Git directory under standalone exec: must not create bogus fatal:* exclude files
        non_git = Path(tempfile.mkdtemp(prefix="non-git-codex-", dir=str(self.sh.root / "tmp")))
        prompt_f = self.state / "exec-codex-prompt.md"
        prompt_f.write_text("Write test file\n", encoding="utf-8")
        out_f = self.state / "exec-codex.out.md"
        rec2 = self.state / "codex-nongit.json"
        env2 = dict(self.env, STUB_RECORD=str(rec2), MMM_GPT_WRITER_RUNNER="codex")
        proc2 = self.sh.mmm(
            "exec", "--role", "writer", "--model", GPT_WRITER,
            "--cwd", str(non_git), "--prompt-file", str(prompt_f),
            "--out", str(out_f), "--audit-log", str(self.state / "exec-nongit.jsonl"),
            env=env2,
        )
        self.assertEqual(proc2.returncode, 0, proc2.stdout + proc2.stderr)
        stray = [p.name for p in non_git.iterdir() if p.name.lower().startswith("fatal") or p.name == ".mmm-tmp"]
        self.assertEqual(stray, [], stray)

    def test_exec_read_only_retries_503_and_boundary_overrides_network_error(self):
        work_dir = Path(tempfile.mkdtemp(prefix="exec-ro-cwd-", dir=str(self.sh.root / "tmp")))
        (work_dir / "sample.py").write_text("x = 1\n", encoding="utf-8")
        prompt_f = self.state / "exec-ro-prompt.md"
        prompt_f.write_text("Review sample.py\n", encoding="utf-8")

        # (a) 503 then pass under standalone exec retries cleanly with fresh nonce
        out_ok = self.state / "exec-ro-ok.md"
        alog_ok = self.state / "exec-ro-ok.jsonl"
        env_ok = dict(self.env, STUB_PLAN="503,pass", MMM_RO_RETRY_MAX="2", MMM_RO_RETRY_BASE_SEC="0.05")
        p_ok = self.sh.mmm(
            "exec", "--role", "reviewer", "--model", GROK,
            "--cwd", str(work_dir), "--prompt-file", str(prompt_f),
            "--out", str(out_ok), "--audit-log", str(alog_ok),
            env=env_ok,
        )
        self.assertEqual(p_ok.returncode, 0, p_ok.stdout + p_ok.stderr)
        rows = [json.loads(l) for l in alog_ok.read_text(encoding="utf-8").splitlines() if l.strip()]
        spawns = [r for r in rows if r.get("event") == "spawn"]
        exits = [r for r in rows if r.get("event") == "exit"]
        self.assertEqual((len(spawns), len(exits)), (2, 2), rows)
        self.assertEqual(exits[0].get("reason"), "network")
        self.assertEqual(exits[1].get("final_status"), "ok")
        self.assertEqual(exits[1].get("retry_of"), spawns[0]["run_id"])
        self.assertEqual(exits[1].get("retry_attempt"), 1)
        nonces = (self.state / "nonces.txt").read_text(encoding="utf-8").split()
        self.assertEqual(len(set(nonces)), 2)
        self.assertTrue(out_ok.exists() and "VERDICT: PASS" in out_ok.read_text(encoding="utf-8"))

        # (b) Simultaneous boundary violation + 503 network error => rc 9, no retry, --out NOT published
        self.fresh_state()
        out_bv = self.state / "exec-ro-bv.md"
        alog_bv = self.state / "exec-ro-bv.jsonl"
        outside = str(self.sh.root / "outside-secret.txt")
        env_bv = dict(
            self.env,
            STUB_MODE="boundary",
            STUB_OUTSIDE=outside,
            STUB_BOUNDARY_ERR="API error (503): Service temporarily unavailable",
            STUB_BOUNDARY_RC="1",
            MMM_RO_RETRY_MAX="2",
            MMM_RO_RETRY_BASE_SEC="0.05",
        )
        p_bv = self.sh.mmm(
            "exec", "--role", "reviewer", "--model", GROK,
            "--cwd", str(work_dir), "--prompt-file", str(prompt_f),
            "--out", str(out_bv), "--audit-log", str(alog_bv),
            env=env_bv,
        )
        self.assertEqual(p_bv.returncode, 9, p_bv.stdout + p_bv.stderr)
        rows_bv = [json.loads(l) for l in alog_bv.read_text(encoding="utf-8").splitlines() if l.strip()]
        exits_bv = [r for r in rows_bv if r.get("event") == "exit"]
        self.assertEqual(len(exits_bv), 1, rows_bv)
        self.assertEqual(exits_bv[0].get("reason"), "boundary_violation", exits_bv[0])
        self.assertFalse(out_bv.exists(), "boundary_violation output must never be published")

    def test_status_is_strictly_readonly_on_pending_txn_and_verifies_head_ancestry(self):
        # (a) Plain status stays strictly read-only when a .finish-txn recovery barrier exists
        txn_dir = self.sh.coord / ".finish-txn"
        txn_state = txn_dir / "state.json"
        txn_dir.mkdir(exist_ok=True)
        txn_state.write_text(json.dumps({"block": "dummy", "phase": "merging"}), encoding="utf-8")
        try:
            st_proc = self.sh.mmm("status", env=self.env)
            self.assertEqual(st_proc.returncode, 0, st_proc.stdout + st_proc.stderr)
            self.assertIn("恢复屏障", st_proc.stdout)
            self.assertTrue(txn_state.exists(), "plain status must NOT mutate or delete .finish-txn")
        finally:
            if txn_state.exists():
                txn_state.unlink()
            if txn_dir.exists():
                txn_dir.rmdir()

        # (b) After merging sha1, advancing block HEAD to unmerged sha2 clears the merged reminder
        name = self.block()
        (self.wt / "README.md").write_text("merge step 1\n", encoding="utf-8")
        self.sh.require_ok(self.sh.mmm("commit", name, "--coordinator-direct", "-m", "step 1", "--author", AUTHOR, env=self.env))
        sha1 = self.sh.git("rev-parse", "HEAD", cwd=self.wt)
        self.sh.require_ok(self.sh.mmm("gate", name, sha1, "--timeout", "30", env=self.env))
        self.sh.require_ok(self.run_role("reviewer", GPT_REVIEWER, "rev-pass-1",
                                         env=dict(self.env, STUB_MODE="pass")))
        self.sh.require_ok(self.sh.mmm("review-pass", name, sha1, "--model", GPT_REVIEWER,
                                       "--file", str(self.bdir / "rev-pass-1.md"), env=self.env))
        self.sh.require_ok(self.sh.mmm("merge", name, sha1, env=self.env))
        st_merged = self.sh.mmm("status", name, env=self.env)
        self.assertRegex(st_merged.stdout, MERGED_RE)

        (self.wt / "README.md").write_text("post-merge step 2\n", encoding="utf-8")
        self.sh.require_ok(self.sh.mmm("commit", name, "--coordinator-direct", "-m", "step 2", "--author", AUTHOR, env=self.env))
        st_advanced = self.sh.mmm("status", name, env=self.env)
        self.assertEqual(st_advanced.returncode, 0, st_advanced.stderr)
        self.assertNotRegex(st_advanced.stdout, MERGED_RE, "advanced unmerged HEAD must not be flagged as merged")

    def test_r2_test_writer_revert_and_dirty_edit_preserve_original_unstaged_bytes(self):
        # (a) Editing an already-dirty production file catches violation AND restores exact pre-run unstaged bytes
        self.block(allowed=("README.md", "tests/test_service.py"))
        orig_dirty = "original unstaged v1\n"
        (self.wt / "README.md").write_text(orig_dirty, encoding="utf-8")
        writes_edit = {
            "tests/test_service.py": "def test_a():\n    assert False\n",
            "README.md": "clobbered v2\n",
        }
        p1 = self.run_role("test-writer", GROK, "tw-r2-edit", env=dict(self.env, STUB_MODE="write", STUB_WRITE=json.dumps(writes_edit)))
        self.assertNotEqual(p1.returncode, 0, p1.stdout + p1.stderr)
        self.assertEqual((self.wt / "README.md").read_text(encoding="utf-8"), orig_dirty)

        # (b) Reverting an already-dirty production file back to HEAD is caught AND restores exact pre-run unstaged bytes
        writes_rev = {
            "tests/test_service.py": "def test_b():\n    assert False\n",
            "README.md": "base\n",
        }
        p2 = self.run_role("test-writer", GROK, "tw-r2-revert", env=dict(self.env, STUB_MODE="write", STUB_WRITE=json.dumps(writes_rev)))
        self.assertNotEqual(p2.returncode, 0, p2.stdout + p2.stderr)
        self.assertEqual((self.wt / "README.md").read_text(encoding="utf-8"), orig_dirty)

    def test_r2_agy_stream_json_quoting_agy_error_and_chinese_arbitration_negation(self):
        tmp = Path(tempfile.mkdtemp(prefix="r2-agy-arb-", dir=str(self.sh.root / "tmp")))
        agy_log = tmp / "agy.log"
        agy_err = tmp / "agy.err"
        agy_log.write_text(
            json.dumps({
                "event": "result",
                "result": {"status": "SUCCESS", "response": "Verified handler for AGY_ERROR: {} cleanly.\nVERDICT: PASS"},
            }) + "\n",
            encoding="utf-8",
        )
        agy_err.write_text("", encoding="utf-8")
        res = mmm_v2.parse_agy_output(str(agy_log), str(agy_err), None)
        self.assertEqual(res.get("final_status"), "ok", res)
        self.assertIsNone(res.get("reason"), res)
        self.assertIn("VERDICT: PASS", res.get("last_text") or "")

        for bad in ("仲裁结论：尚不能决定是否批准", "仲裁结论：暂未决定批准或驳回", "仲裁裁决：不确定是否允许继续"):
            with self.subTest(bad=bad):
                self.assertFalse(mmm_v2.has_valid_arbitration_report(bad))
        for good in ("仲裁结论：批准继续推进", "ARBITRATION: UPHOLD", "仲裁结果：驳回并要求重写"):
            with self.subTest(good=good):
                self.assertTrue(mmm_v2.has_valid_arbitration_report(good))

    def test_r2_exec_empty_review_fails_and_two_fail_breaker_and_atomic_backup(self):
        work_dir = Path(tempfile.mkdtemp(prefix="r2-exec-ro-", dir=str(self.sh.root / "tmp")))
        (work_dir / "mod.py").write_text("x = 1\n", encoding="utf-8")
        prompt_f = self.state / "p.md"
        prompt_f.write_text("Review mod.py\n", encoding="utf-8")
        out_f = self.state / "rep.md"
        alog = self.state / "exec-r2.jsonl"

        # First run succeeds and writes report v1
        p1 = self.sh.mmm(
            "exec", "--role", "reviewer", "--model", GROK,
            "--cwd", str(work_dir), "--prompt-file", str(prompt_f),
            "--out", str(out_f), "--audit-log", str(alog),
            env=dict(self.env, STUB_MODE="pass", STUB_REPORT="Report V1\nVERDICT: PASS"),
        )
        self.assertEqual(p1.returncode, 0, p1.stdout + p1.stderr)
        self.assertIn("Report V1", out_f.read_text(encoding="utf-8"))

        # Empty assistant output on guarded pi reviewer must fail (rc=1, empty_output), not return ok with stale --out
        self.fresh_state()
        p_empty = self.sh.mmm(
            "exec", "--role", "reviewer", "--model", GROK,
            "--cwd", str(work_dir), "--prompt-file", str(prompt_f),
            "--out", str(out_f), "--audit-log", str(alog),
            env=dict(self.env, STUB_MODE="empty"),
        )
        self.assertEqual(p_empty.returncode, 1, p_empty.stdout + p_empty.stderr)

        # Second success replaces --out cleanly and preserves V1 in bak/ with zero leftover .tmp files
        self.fresh_state()
        p2 = self.sh.mmm(
            "exec", "--role", "reviewer", "--model", GROK,
            "--cwd", str(work_dir), "--prompt-file", str(prompt_f),
            "--out", str(out_f), "--audit-log", str(alog),
            env=dict(self.env, STUB_MODE="pass", STUB_REPORT="Report V2\nVERDICT: PASS"),
        )
        self.assertEqual(p2.returncode, 0, p2.stdout + p2.stderr)
        self.assertIn("Report V2", out_f.read_text(encoding="utf-8"))
        bak_files = list((out_f.parent / "bak").glob("rep.md.pre-*"))
        self.assertTrue(bak_files and any("Report V1" in bf.read_text(encoding="utf-8") for bf in bak_files))
        leftover_tmps = [f.name for f in out_f.parent.iterdir() if ".tmp-" in f.name]
        self.assertEqual(leftover_tmps, [], leftover_tmps)

        # Two prior logical network failures suppress auto-retry in standalone exec
        for idx in (1, 2):
            with open(alog, "a", encoding="utf-8") as af:
                af.write(json.dumps({
                    "event": "exit", "source": "standalone_exec", "run_id": f"prior-net-{idx}", "role": "reviewer",
                    "model": GROK, "final_status": "error", "reason": "network",
                    "error_subtype": "upstream_transient",
                }) + "\n")
        self.fresh_state()
        before_n = len(alog.read_text(encoding="utf-8").splitlines())
        p_brk = self.sh.mmm(
            "exec", "--role", "reviewer", "--model", GROK,
            "--cwd", str(work_dir), "--prompt-file", str(prompt_f),
            "--out", str(out_f), "--audit-log", str(alog),
            env=dict(self.env, STUB_PLAN="503,pass", MMM_RO_RETRY_MAX="2", MMM_RO_RETRY_BASE_SEC="0.05"),
        )
        self.assertEqual(p_brk.returncode, 8, p_brk.stdout + p_brk.stderr)
        new_rows = [json.loads(l) for l in alog.read_text(encoding="utf-8").splitlines()[before_n:] if l.strip()]
        self.assertEqual(len([r for r in new_rows if r.get("event") == "spawn"]), 1, new_rows)

    def test_r2_plain_status_never_creates_missing_coord_dir_or_flock(self):
        tmp = Path(tempfile.mkdtemp(prefix="r2-ro-status-", dir=str(self.sh.root / "tmp")))
        repo = tmp / "repo"
        repo.mkdir()
        uninit_coord = tmp / "never-created-coord"
        self.sh.git("init", "-b", "main", cwd=repo)
        self.sh.git("config", "mmm.coordDir", uninit_coord.as_posix(), cwd=repo)
        proc = self.sh.run(
            sys.executable, "-X", "utf8", "-I", "-B", str(MMM_BLOCK_PATH), "status",
            cwd=repo, env=self.env,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertFalse(uninit_coord.exists(), "plain status must NEVER create missing coordDir or .finish-txn.flock")

    def test_r2_post_merge_main_gate_records_integration_scope(self):
        name = self.block()
        (self.wt / "README.md").write_text("main-scope step\n", encoding="utf-8")
        self.sh.require_ok(self.sh.mmm("commit", name, "--coordinator-direct", "-m", "main-scope step", "--author", AUTHOR, env=self.env))
        sha1 = self.sh.git("rev-parse", "HEAD", cwd=self.wt)
        self.sh.require_ok(self.sh.mmm("gate", name, sha1, "--timeout", "30", env=self.env))
        self.sh.require_ok(self.run_role("reviewer", GPT_REVIEWER, "ms-pass", env=dict(self.env, STUB_MODE="pass")))
        self.sh.require_ok(self.sh.mmm("review-pass", name, sha1, "--model", GPT_REVIEWER,
                                       "--file", str(self.bdir / "ms-pass.md"), env=self.env))
        self.sh.require_ok(self.sh.mmm("merge", name, sha1, env=self.env))
        # Advance main independently to a new commit distinct from integration tip
        self.sh.git("checkout", "main", cwd=self.sh.repo)
        (self.sh.repo / "README.md").write_text("main advance\n", encoding="utf-8")
        self.sh.git("add", "README.md", cwd=self.sh.repo)
        self.sh.git("commit", "-m", "advance main", cwd=self.sh.repo)
        main_sha = self.sh.git("rev-parse", "main", cwd=self.sh.repo)
        self.sh.require_ok(self.sh.mmm("gate", name, main_sha, "--timeout", "30", env=self.env))
        gates = self.new_events("gate", name=name)
        main_gate = [g for g in gates if g.get("sha") == main_sha][-1]
        self.assertEqual(main_gate.get("gate_scope"), "integration", main_gate)
        rows = [("events.jsonl", i, r) for i, r in enumerate(self.sh.events(), 1)]
        bud = mmm_v2.compute_block_budget(name, rows)
        self.assertEqual(bud["effective_rounds"], 1, bud)

    def test_r3_pi_empty_final_after_tool_clears_intermediate_text_and_withheld_arb_rejected(self):
        tmp = Path(tempfile.mkdtemp(prefix="r3-pi-empty-", dir=str(self.sh.root / "tmp")))
        pi_log = tmp / "pi.log"
        # Intermediate assistant announcement -> permitted tool call -> empty final assistant message
        pi_log.write_text(
            "\n".join([
                json.dumps({"type": "message", "message": {"role": "assistant", "content": [{"type": "text", "text": "I will inspect sample.py now."}]}}),
                json.dumps({"type": "tool_execution_start", "toolName": "read", "toolCallId": "c1", "args": {"path": "sample.py"}}),
                json.dumps({"type": "tool_execution_end", "toolName": "read", "toolCallId": "c1", "isError": False, "result": {"content": [{"type": "text", "text": "x=1"}]}}),
                json.dumps({"type": "agent_end", "stopReason": "stop", "messages": [
                    {"role": "assistant", "content": [{"type": "text", "text": "I will inspect sample.py now."}]},
                    {"role": "assistant", "content": []},
                ]}),
            ]) + "\n",
            encoding="utf-8",
        )
        res = mmm_v2.parse_pi_jsonl_file(str(pi_log), None, write_out=False)
        self.assertEqual(res.get("last_text"), "", res)

        for withheld in (
            "仲裁结论：批准与否尚未决定",
            "仲裁裁决：通过与否待进一步确认",
            "ARBITRATION: APPROVE — pending further review",
            "ARBITRATION: APPROVE — ruling is pending",
            "ARBITRATION: APPROVE — the final decision is still pending.",
            "ARBITRATION RULING: REJECT (undecided)",
        ):
            with self.subTest(report=withheld):
                self.assertFalse(mmm_v2.has_valid_arbitration_report(withheld))
        # Definite rulings whose rationale mentions pending evidence/tests MUST still be accepted!
        for definite in (
            "ARBITRATION: REJECT — the required tests are still pending.",
            "ARBITRATION RULING: APPROVE_DIRECTION — pending cleanup can follow in next block.",
            "仲裁结论：驳回，相关测试仍待补齐",
        ):
            with self.subTest(report=definite):
                self.assertTrue(mmm_v2.has_valid_arbitration_report(definite))

    def test_r3_test_writer_head_reset_preserves_unrelated_pre_dirty_file(self):
        self.block(allowed=("README.md", "tests/test_service.py"))
        staged_readme = "unrelated staged version B\n"
        worktree_readme = "unrelated unstaged version C\n"
        (self.wt / "b.txt").write_text("b0\n", encoding="utf-8")
        self.sh.git("add", "b.txt", cwd=self.wt)
        self.sh.git("commit", "-m", "add b.txt", cwd=self.wt)
        # Create a partially staged README.md (index=B, worktree=C) AND an intent-to-add entry (`git add -N`)
        (self.wt / "README.md").write_text(staged_readme, encoding="utf-8")
        self.sh.git("add", "README.md", cwd=self.wt)
        (self.wt / "README.md").write_text(worktree_readme, encoding="utf-8")
        (self.wt / "intent.txt").write_text("intent content\n", encoding="utf-8")
        self.sh.git("add", "-N", "intent.txt", cwd=self.wt)
        # Custom stub commits b.txt (advancing HEAD) and writes forbidden app/c.py without touching README.md or intent.txt
        custom_pi = _launcher(
            self.state, "pi-head-move",
            "import json, subprocess, sys\nfrom pathlib import Path\n"
            "Path('b.txt').write_text('b1\\n', encoding='utf-8')\n"
            "subprocess.run(['git', 'add', 'b.txt'], check=True)\n"
            "subprocess.run(['git', 'commit', '--no-verify', '-m', 'sneaky commit'], check=True)\n"
            "Path('app').mkdir(exist_ok=True)\n"
            "Path('app/c.py').write_text('bad=1\\n', encoding='utf-8')\n"
            "print(json.dumps({'type':'message','message':{'role':'assistant','content':[{'type':'text','text':'done'}]}}))\n"
            "print(json.dumps({'type':'agent_end','stopReason':'stop'}))\n",
        )
        env = dict(self.env, MMM_PI_BIN=str(custom_pi))
        proc = self.run_role("test-writer", GROK, "tw-head-reset", env=env)
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        # Staged index version B, worktree version C, AND the intent-to-add entry for intent.txt must ALL survive!
        self.assertEqual(self.sh.git("show", ":README.md", cwd=self.wt) + "\n", staged_readme)
        self.assertEqual((self.wt / "README.md").read_text(encoding="utf-8"), worktree_readme)
        por = self.sh.git("status", "--porcelain", cwd=self.wt)
        self.assertRegex(por, r"(?m)^ A intent\.txt$", por)
        self.assertEqual((self.wt / "intent.txt").read_text(encoding="utf-8"), "intent content\n")
        self.assertEqual((self.wt / "b.txt").read_text(encoding="utf-8"), "b0\n")
        self.assertFalse((self.wt / "app" / "c.py").exists())

        # Also test NO-COMMIT case: test-writer edits & stages previously clean tracked b.txt + new app/d.py without committing!
        custom_stage_only = _launcher(
            self.state, "pi-stage-only",
            "import json, subprocess\nfrom pathlib import Path\n"
            "Path('b.txt').write_text('b-rogue-staged\\n', encoding='utf-8')\n"
            "subprocess.run(['git', 'add', 'b.txt'], check=True)\n"
            "Path('app').mkdir(exist_ok=True)\n"
            "Path('app/d.py').write_text('bad=2\\n', encoding='utf-8')\n"
            "subprocess.run(['git', 'add', 'app/d.py'], check=True)\n"
            "print(json.dumps({'type':'message','message':{'role':'assistant','content':[{'type':'text','text':'done'}]}}))\n"
            "print(json.dumps({'type':'agent_end','stopReason':'stop'}))\n",
        )
        proc2 = self.run_role("test-writer", GROK, "tw-stage-only", env=dict(self.env, MMM_PI_BIN=str(custom_stage_only)))
        self.assertNotEqual(proc2.returncode, 0, proc2.stdout + proc2.stderr)
        # Both index AND worktree for b.txt must return to clean b0; app/d.py gone from both; README.md (B/C) & intent.txt preserved!
        self.assertEqual(self.sh.git("show", ":b.txt", cwd=self.wt) + "\n", "b0\n")
        self.assertEqual((self.wt / "b.txt").read_text(encoding="utf-8"), "b0\n")
        self.assertFalse((self.wt / "app" / "d.py").exists())
        self.assertNotIn("app/d.py", self.sh.git("ls-files", cwd=self.wt))
        self.assertEqual(self.sh.git("show", ":README.md", cwd=self.wt) + "\n", staged_readme)
        self.assertEqual((self.wt / "README.md").read_text(encoding="utf-8"), worktree_readme)
        por2 = self.sh.run("git", "status", "--porcelain", cwd=self.wt).stdout
        self.assertRegex(por2, r"(?m)^ A intent\.txt$", por2)
        self.assertEqual((self.wt / "intent.txt").read_text(encoding="utf-8"), "intent content\n")


if __name__ == "__main__":
    unittest.main()
