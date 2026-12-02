"""Offline TDD tests for the unified 4-family quota & pool viewer.

Covers: ``mmm_quota.py``, ``mmm-block quota`` and admin-key secret hardening.
100% offline: temp dirs + local SQLite/JSON fixtures + mocked ``fetch_json``.
No real network, no real API keys, no real registry access.
"""
import importlib.machinery
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime

SCRIPTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
MMM_BLOCK_PATH = os.path.join(SCRIPTS_DIR, "mmm-block")
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

FAKE_ADMIN_KEY = "adm_sc_FAKE_TEST_ADMIN_KEY_000111"
CODEX_API_KEY = "agt_codex_DO_NOT_LEAK_123"
PLUS_EMAIL = "plususer@example.test"
TEAM_EMAIL = "teamuser@example.test"


def _load_mmm_block():
    loader = importlib.machinery.SourceFileLoader("mmm_block_under_test_quota", MMM_BLOCK_PATH)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def _epoch(iso):
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


def _build_cockpit(root):
    """Create a fake Cockpit Tools dir with local SQLite/JSON fixtures."""
    with open(os.path.join(root, "codex_local_access.json"), "w", encoding="utf-8") as f:
        json.dump({"accountIds": ["acc_plus", "acc_team1"], "apiKey": CODEX_API_KEY}, f)

    con = sqlite3.connect(os.path.join(root, "codex_accounts.sqlite"))
    con.execute(
        "CREATE TABLE summaries(account_id TEXT, email TEXT, plan_type TEXT, "
        "subscription_active_until INTEGER)"
    )
    con.executemany(
        "INSERT INTO summaries VALUES (?,?,?,?)",
        [
            ("acc_plus", PLUS_EMAIL, "plus", 1900000000),
            ("acc_team1", TEAM_EMAIL, "team", 1900000000),
            ("acc_excluded", "ignored@example.test", "API_KEY", 0),
        ],
    )
    con.commit()
    con.close()

    con = sqlite3.connect(os.path.join(root, "codex-quota-history-v1.sqlite"))
    con.execute(
        "CREATE TABLE quota_samples(account_id TEXT, short_remaining INTEGER, "
        "weekly_remaining INTEGER, observed_at INTEGER)"
    )
    con.executemany(
        "INSERT INTO quota_samples VALUES (?,?,?,?)",
        [
            ("acc_plus", 50, 80, 1000),   # older
            ("acc_plus", 89, 98, 2000),   # newer -> must win
            ("acc_team1", 60, 90, 1500),
        ],
    )
    con.commit()
    con.close()

    with open(os.path.join(root, "codex_local_access_stats.json"), "w", encoding="utf-8") as f:
        json.dump(
            {"accounts": [{"accountId": "acc_plus",
                           "usage": {"requestCount": 120, "totalTokens": 50000}}]},
            f,
        )


# --------------------------------------------------------------------------
# 1. Secret hardening (P0)
# --------------------------------------------------------------------------
class SecretHardeningTests(unittest.TestCase):
    def test_mmm_v2_redact_secrets_masks_admin_key(self):
        import mmm_v2
        out = mmm_v2.redact_secrets("key=adm_sc_abc1234567_deadbeef9999 failed")
        self.assertNotIn("adm_sc_", out)
        self.assertNotIn("deadbeef9999", out)
        self.assertIn("[REDACTED]", out)

    def test_mmm_orca_redact_sensitive_masks_admin_key(self):
        import mmm_orca
        out = mmm_orca._redact_sensitive("error adm_sc_abc1234567_deadbeef9999")
        self.assertNotIn("adm_sc_", out)
        self.assertNotIn("deadbeef9999", out)

    def test_unpriv_runner_env_strips_admin_keys(self):
        mod = _load_mmm_block()
        saved = {k: os.environ.get(k) for k in ("MMM_SUB2API_ADMIN_KEY", "SUB2API_ADMIN_KEY")}
        os.environ["MMM_SUB2API_ADMIN_KEY"] = FAKE_ADMIN_KEY
        os.environ["SUB2API_ADMIN_KEY"] = FAKE_ADMIN_KEY
        try:
            env = mod.unpriv_runner_env(use_project_cfg=False)
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.assertNotIn("MMM_SUB2API_ADMIN_KEY", env)
        self.assertNotIn("SUB2API_ADMIN_KEY", env)
        self.assertNotIn(FAKE_ADMIN_KEY, json.dumps(env))

    def test_mask_email_hides_local_part(self):
        import mmm_quota
        out = mmm_quota.mask_email("alice.smith@example.com")
        self.assertIn("@example.com", out)
        self.assertIn(out, ("ali***@example.com", "alic***@example.com"))
        self.assertNotIn("alice.smith", out)

    def test_mask_email_handles_non_email_gracefully(self):
        import mmm_quota
        for value in ("not-an-email", "", None, "@", "a@b", 12345):
            try:
                out = mmm_quota.mask_email(value)
            except Exception as exc:  # pragma: no cover - failure path
                self.fail("mask_email(%r) raised %r" % (value, exc))
            self.assertIsInstance(out, str)


# --------------------------------------------------------------------------
# 2. parse_agy_usage_output
# --------------------------------------------------------------------------
class ParseAgyUsageTests(unittest.TestCase):
    TSV = (
        "Gemini Models\tWeekly Limit Remaining\t86%\t2026-12-08T06:26:31Z\n"
        "Gemini Models\tFive Hour Limit Remaining\t80%\t2026-12-02T17:58:16Z\n"
        "Claude and GPT models\tWeekly Limit Remaining\t33%\t2026-12-03T06:21:55Z\n"
        "Claude and GPT models\tFive Hour Limit Remaining\t80%\t2026-12-02T17:45:36Z\n"
    )

    def test_parses_standard_tsv(self):
        import mmm_quota
        res = mmm_quota.parse_agy_usage_output(self.TSV)
        self.assertIs(res["ok"], True)
        self.assertEqual(res["gemini"], {
            "5h_remaining_pct": 80, "5h_reset": "2026-12-02T17:58:16Z",
            "weekly_remaining_pct": 86, "weekly_reset": "2026-12-08T06:26:31Z",
        })
        self.assertEqual(res["claude"], {
            "5h_remaining_pct": 80, "5h_reset": "2026-12-02T17:45:36Z",
            "weekly_remaining_pct": 33, "weekly_reset": "2026-12-03T06:21:55Z",
        })

    def test_empty_output_is_not_ok(self):
        import mmm_quota
        for text in ("", "   \n  ", None):
            res = mmm_quota.parse_agy_usage_output(text)
            self.assertIs(res["ok"], False)
            self.assertTrue(res.get("error"))

    def test_garbled_output_is_not_ok(self):
        import mmm_quota
        res = mmm_quota.parse_agy_usage_output("\x00\x01 total garbage ### no tabs here")
        self.assertIs(res["ok"], False)
        self.assertTrue(res.get("error"))


# --------------------------------------------------------------------------
# 3. collect_codex_pool
# --------------------------------------------------------------------------
class CodexPoolTests(unittest.TestCase):
    def test_pool_aggregation_and_no_leak(self):
        import mmm_quota
        with tempfile.TemporaryDirectory() as td:
            _build_cockpit(td)
            res = mmm_quota.collect_codex_pool(cockpit_dir=td)
        self.assertIs(res["ok"], True)
        self.assertEqual(res["pool_count"], 2)  # acc_excluded dropped
        self.assertEqual(res["plus"]["count"], 1)
        self.assertEqual(res["plus"]["5h_sum"], 89)       # latest wins, not 50
        self.assertEqual(res["plus"]["weekly_sum"], 98)   # latest wins, not 80
        self.assertEqual(res["team"]["count"], 1)
        self.assertEqual(res["team"]["5h_sum"], 60)
        self.assertEqual(res["team"]["weekly_sum"], 90)
        blob = json.dumps(res, ensure_ascii=False)
        self.assertNotIn(CODEX_API_KEY, blob)
        self.assertNotIn(PLUS_EMAIL, blob)
        self.assertNotIn(TEAM_EMAIL, blob)
        self.assertNotIn("ignored@example.test", blob)

    def test_missing_cockpit_dir_fails_cleanly(self):
        import mmm_quota
        with tempfile.TemporaryDirectory() as td:
            missing = os.path.join(td, "does_not_exist")
            res = mmm_quota.collect_codex_pool(cockpit_dir=missing)
        self.assertIs(res["ok"], False)


# --------------------------------------------------------------------------
# 4. collect_grok_pool
# --------------------------------------------------------------------------
NOW_ISO = "2026-12-03T01:15:00+08:00"


def _grok_accounts():
    def acct(aid, email, **kw):
        base = {
            "id": aid, "name": email, "email": email, "platform": "grok",
            "status": "active", "schedulable": True,
            "usage_percent": 0, "period_end": None,
            "rate_limit_reset_at": None, "temp_unschedulable_until": None,
            "plan_from_45_responses": None,
        }
        base.update(kw)
        base["extra"] = {k: base[k] for k in (
            "usage_percent", "period_end", "rate_limit_reset_at",
            "temp_unschedulable_until", "plan_from_45_responses")}
        return base

    return [
        acct(1, "grokone@example.com", usage_percent=76,
             period_end="2026-12-04T18:00:57Z", rate_limit_reset_at=None,
             temp_unschedulable_until="2026-11-27T18:58:10+08:00",  # PAST
             plan_from_45_responses="supergrok_heavy"),
        acct(2, "groktwo@example.com", usage_percent=100,
             rate_limit_reset_at="2026-12-06T14:31:22+08:00"),      # FUTURE
        acct(3, "grokthree@example.com", status="error", schedulable=False),
    ]


class GrokPoolTests(unittest.TestCase):
    def _make_fetch(self, calls):
        accounts = _grok_accounts()

        def fetch_json(url, headers, timeout):
            calls.append({"url": url, "headers": dict(headers or {}), "timeout": timeout})
            page = 1
            if "page=" in url:
                try:
                    page = int(url.split("page=")[1].split("&")[0])
                except ValueError:
                    page = 1
            items = accounts if page == 1 else []
            return {"code": 0, "data": {
                "items": items, "total": len(accounts),
                "page": page, "page_size": 100, "pages": 1}}

        return fetch_json

    def _collect(self, **overrides):
        import mmm_quota
        calls = []
        kwargs = dict(
            origin="https://sub2api.example.test",
            admin_key=FAKE_ADMIN_KEY,
            env={},
            allow_win_registry=False,
            fetch_json=self._make_fetch(calls),
            now_ts=_epoch(NOW_ISO),
        )
        kwargs.update(overrides)
        return mmm_quota.collect_grok_pool(**kwargs), calls

    def test_states_counts_and_remaining(self):
        res, calls = self._collect()
        self.assertIs(res["ok"], True)
        self.assertEqual(res["total"], 3)
        self.assertEqual(res["available_count"], 1)    # past temp pause ignored
        self.assertEqual(res["rate_limited_count"], 1)
        self.assertEqual(res["unavailable_count"], 1)
        accounts = res["accounts"]
        self.assertEqual(accounts[0]["state"], "available")
        self.assertNotEqual(accounts[0]["state"], "temp_paused")
        self.assertEqual(accounts[0]["weekly_remaining_pct"], 24)
        self.assertEqual(accounts[1]["state"], "rate_limited")
        self.assertEqual(accounts[1]["weekly_remaining_pct"], 0)
        self.assertEqual(accounts[2]["state"], "unavailable")

    def test_sends_admin_key_header_and_never_leaks(self):
        res, calls = self._collect()
        self.assertTrue(calls)
        for c in calls:
            self.assertEqual(c["headers"].get("x-api-key"), FAKE_ADMIN_KEY)
        blob = json.dumps(res, ensure_ascii=False)
        self.assertNotIn(FAKE_ADMIN_KEY, blob)
        for email in ("grokone@example.com", "groktwo@example.com", "grokthree@example.com"):
            self.assertNotIn(email, blob)

    def test_missing_admin_key_fails_without_network(self):
        calls = []
        res, calls = self._collect(admin_key=None, env={}, allow_win_registry=False,
                                   fetch_json=self._make_fetch(calls))
        self.assertIs(res["ok"], False)
        self.assertIn("MMM_SUB2API_ADMIN_KEY", json.dumps(res, ensure_ascii=False))
        self.assertEqual(calls, [])

    def test_fetch_exception_error_is_redacted(self):
        def boom(url, headers, timeout):
            raise RuntimeError("upstream failed key=adm_sc_secret_leak_999")

        res, _ = self._collect(fetch_json=boom)
        self.assertIs(res["ok"], False)
        self.assertNotIn("adm_sc_secret_leak_999", json.dumps(res, ensure_ascii=False))
        self.assertTrue(res.get("error"))

    def test_non_http_origin_rejected(self):
        calls = []
        res, calls = self._collect(origin="file:///etc/passwd",
                                   fetch_json=self._make_fetch(calls))
        self.assertIs(res["ok"], False)
        self.assertEqual(calls, [])


# --------------------------------------------------------------------------
# 5. mmm-block quota CLI integration
# --------------------------------------------------------------------------
class QuotaCliTests(unittest.TestCase):
    def _run(self, *args):
        with tempfile.TemporaryDirectory() as cockpit, tempfile.TemporaryDirectory() as cwd:
            _build_cockpit(cockpit)
            env = dict(os.environ)
            for k in ("MMM_COORD", "ORCA_COORD", "MMM_COORD_OWNER", "ORCA_COORD_OWNER",
                      "MMM_COORD_TOKEN", "SUB2API_ADMIN_KEY"):
                env.pop(k, None)
            env["MMM_COCKPIT_DIR"] = cockpit
            env["MMM_SUB2API_ADMIN_KEY"] = ""   # explicit empty -> fail open, no network
            env["SUB2API_ADMIN_KEY"] = ""
            env["MMM_NO_WIN_REG_KEY"] = "1"     # never touch real HKCU registry
            env["PYTHONIOENCODING"] = "utf-8"
            proc = subprocess.run(
                [sys.executable, "-X", "utf8", MMM_BLOCK_PATH, "quota", *args],
                cwd=cwd, env=env, capture_output=True, timeout=60,
            )
        out = proc.stdout.decode("utf-8", errors="replace")
        err = proc.stderr.decode("utf-8", errors="replace")
        return proc.returncode, out, err

    def test_json_output_without_coord_dir_or_lock(self):
        rc, out, err = self._run("--json", "--no-agy")
        self.assertEqual(rc, 0, err)
        data = json.loads(out)
        for key in ("agy", "codex_pool", "grok_pool"):
            self.assertIn(key, data)
        self.assertIs(data["codex_pool"]["ok"], True)
        self.assertEqual(data["codex_pool"]["pool_count"], 2)
        blob = out + err
        for secret in (CODEX_API_KEY, PLUS_EMAIL, TEAM_EMAIL):
            self.assertNotIn(secret, blob)

    def test_human_readable_output(self):
        rc, out, err = self._run("--no-agy")
        self.assertEqual(rc, 0, err)
        for name in ("Gemini", "Claude", "Codex", "Grok"):
            self.assertIn(name, out)
        # Chinese section headings (CJK characters present)
        self.assertTrue(any("\u4e00" <= ch <= "\u9fff" for ch in out))
        blob = out + err
        for secret in (CODEX_API_KEY, PLUS_EMAIL, TEAM_EMAIL):
            self.assertNotIn(secret, blob)


# --------------------------------------------------------------------------
# 6. Blind-audit hardening regressions (items 1-9)
# --------------------------------------------------------------------------
class QuotaAuditHardeningTests(unittest.TestCase):
    def test_unpriv_runner_env_disables_win_registry_fallback(self):
        mod = _load_mmm_block()
        env = mod.unpriv_runner_env(use_project_cfg=False)
        self.assertEqual(env.get("MMM_NO_WIN_REG_KEY"), "1")

    def test_agy_runner_strips_admin_keys_and_masks_emails_in_errors(self):
        import mmm_quota
        captured = {}

        def fake_runner(cmd, timeout, env=None):
            captured["env"] = dict(env or {})
            return 1, "", "auth failed for victim.user@example.com with adm_sc_secret999"

        res = mmm_quota.collect_agy_quota(
            agy_bin="agy",
            runner=fake_runner,
            env={"PATH": "/bin", "MMM_SUB2API_ADMIN_KEY": FAKE_ADMIN_KEY, "SUB2API_ADMIN_KEY": FAKE_ADMIN_KEY},
        )
        self.assertIs(res["ok"], False)
        self.assertNotIn("MMM_SUB2API_ADMIN_KEY", captured["env"])
        self.assertNotIn("SUB2API_ADMIN_KEY", captured["env"])
        self.assertEqual(captured["env"].get("MMM_NO_WIN_REG_KEY"), "1")
        self.assertNotIn("victim.user@example.com", res["error"])
        self.assertNotIn("adm_sc_secret999", res["error"])

    def test_sqlite_ro_uri_escapes_hash_and_query_chars(self):
        import mmm_quota
        with tempfile.TemporaryDirectory(prefix="cockpit#1 test-") as td:
            _build_cockpit(td)
            uri = mmm_quota._build_sqlite_ro_uri(os.path.join(td, "codex_accounts.sqlite"))
            self.assertIn("%23", uri)
            self.assertIn("%20", uri)
            self.assertTrue(uri.endswith("?mode=ro"))
            res = mmm_quota.collect_codex_pool(cockpit_dir=td)
            self.assertIs(res["ok"], True)
            self.assertEqual(res["pool_count"], 2)

    def test_missing_codex_quota_db_is_not_reported_as_zero_capacity(self):
        import mmm_quota
        with tempfile.TemporaryDirectory() as td:
            _build_cockpit(td)
            os.remove(os.path.join(td, "codex-quota-history-v1.sqlite"))
            res = mmm_quota.collect_codex_pool(cockpit_dir=td)
            self.assertIs(res["ok"], False)
            self.assertIs(res["quota_data_available"], False)
            self.assertIsNone(res["plus"]["5h_sum"])
            self.assertIsNone(res["team"]["weekly_sum"])

    def test_malformed_codex_usage_and_bad_ipv6_url_do_not_crash(self):
        import mmm_quota
        with tempfile.TemporaryDirectory() as td:
            _build_cockpit(td)
            with open(os.path.join(td, "codex_local_access_stats.json"), "w", encoding="utf-8") as f:
                json.dump({"accounts": [{"accountId": "acc_plus", "usage": "not-a-dict"}]}, f)
            res_c = mmm_quota.collect_codex_pool(cockpit_dir=td)
            self.assertIs(res_c["ok"], True)
            res_g = mmm_quota.collect_grok_pool(
                origin="http://[broken-ipv6",
                admin_key=FAKE_ADMIN_KEY,
                env={},
                allow_win_registry=False,
            )
            self.assertIs(res_g["ok"], False)

    def test_grok_error_envelope_and_pagination_truncation_fail_closed(self):
        import mmm_quota
        res_err = mmm_quota.collect_grok_pool(
            origin="https://sub2api.example.test",
            admin_key=FAKE_ADMIN_KEY,
            env={},
            allow_win_registry=False,
            fetch_json=lambda u, h, t: {"code": 401, "message": "unauthorized"},
        )
        self.assertIs(res_err["ok"], False)

        res_nodata = mmm_quota.collect_grok_pool(
            origin="https://sub2api.example.test",
            admin_key=FAKE_ADMIN_KEY,
            env={},
            allow_win_registry=False,
            fetch_json=lambda u, h, t: {"code": 0, "message": "ok"},
        )
        self.assertIs(res_nodata["ok"], False)

        res_trunc = mmm_quota.collect_grok_pool(
            origin="https://sub2api.example.test",
            admin_key=FAKE_ADMIN_KEY,
            env={},
            allow_win_registry=False,
            fetch_json=lambda u, h, t: {"code": 0, "data": {"items": [{"id": 1, "name": "a@b.com", "status": "active"}], "pages": 15}},
        )
        self.assertIs(res_trunc["ok"], False)
        self.assertIs(res_trunc.get("truncated"), True)

    def test_no_redirect_handler_blocks_cross_origin_redirect(self):
        import mmm_quota, urllib.error, urllib.request
        handler = mmm_quota._NoRedirectHandler()
        req = urllib.request.Request("https://sub2api.example.test/api/v1/admin/accounts", headers={"x-api-key": FAKE_ADMIN_KEY})
        with self.assertRaises(urllib.error.HTTPError):
            handler.redirect_request(req, None, 302, "Found", {}, "https://evil.example/steal")

    def test_registry_key_refused_with_custom_env_base_url(self):
        import mmm_quota
        from unittest import mock
        with tempfile.TemporaryDirectory() as td:
            mp = os.path.join(td, "models.json")
            with open(mp, "w", encoding="utf-8") as f:
                json.dump({"providers": {"grok-pool": {"baseUrl": "https://trusted.example/v1"}}}, f)
            calls = []
            with mock.patch.object(mmm_quota, "resolve_sub2api_admin_key", return_value=(FAKE_ADMIN_KEY, "win_registry")):
                res = mmm_quota.collect_grok_pool(
                    models_path=mp,
                    env={"MMM_SUB2API_BASE_URL": "https://attacker.example"},
                    fetch_json=lambda u, h, t: calls.append(u) or {},
                )
            self.assertIs(res["ok"], False)
            self.assertEqual(calls, [])

            # Also check explicit origin= with path case mismatch is refused for registry key
            with mock.patch.object(mmm_quota, "resolve_sub2api_admin_key", return_value=(FAKE_ADMIN_KEY, "win_registry")):
                res2 = mmm_quota.collect_grok_pool(
                    origin="https://trusted.example/Admin",
                    models_path=mp,
                    env={},
                    fetch_json=lambda u, h, t: calls.append(u) or {},
                )
            self.assertIs(res2["ok"], False)
            self.assertEqual(calls, [])

    def test_quoted_email_and_non_numeric_monthly_used_and_empty_intermediate_page(self):
        import mmm_quota
        # Quoted local-part email (including embedded @) masked
        san = mmm_quota._sanitize_error_text('auth failed for "quota user"@example.com and "quota@team"@example.com')
        self.assertNotIn("quota user", san)
        self.assertNotIn("quota@team", san)

        # Query/fragment in origin rejected and huge integer monthly_used does not raise OverflowError
        res_q = mmm_quota.collect_grok_pool(
            origin="https://sub2api.example.test?foo=1",
            admin_key=FAKE_ADMIN_KEY,
            env={},
            allow_win_registry=False,
        )
        self.assertIs(res_q["ok"], False)
        self.assertIsNone(mmm_quota._to_finite_float(10 ** 400))

        # Non-numeric monthly_used does not crash formatter
        res = mmm_quota.collect_grok_pool(
            origin="https://sub2api.example.test",
            admin_key=FAKE_ADMIN_KEY,
            env={},
            allow_win_registry=False,
            fetch_json=lambda u, h, t: {
                "code": 0,
                "data": {"items": [{"id": 1, "name": "a@b.com", "status": "active", "extra": {"grok_billing_snapshot": {"monthly_used": "unknown"}}}], "pages": 1},
            },
        )
        self.assertIs(res["ok"], True)
        self.assertIsNone(res["accounts"][0]["monthly_used_usd"])
        txt = mmm_quota.format_quota_report({"generated_at": "now", "agy": {"ok": False}, "codex_pool": {"ok": False}, "grok_pool": res})
        self.assertIn("Grok", txt)

        # Empty intermediate page fails closed
        def paged_empty(url, h, t):
            if "page=1" in url:
                return {"code": 0, "data": {"items": [{"id": 1, "name": "a@b.com", "status": "active"}], "pages": 3}}
            return {"code": 0, "data": {"items": [], "pages": 3}}

        res_empty_mid = mmm_quota.collect_grok_pool(
            origin="https://sub2api.example.test",
            admin_key=FAKE_ADMIN_KEY,
            env={},
            allow_win_registry=False,
            fetch_json=paged_empty,
        )
        self.assertIs(res_empty_mid["ok"], False)
        self.assertIs(res_empty_mid.get("truncated"), True)

        # Malformed non-list accountIds & empty accountIds fail closed on quota_data_available
        with tempfile.TemporaryDirectory() as td:
            _build_cockpit(td)
            with open(os.path.join(td, "codex_local_access.json"), "w", encoding="utf-8") as f:
                json.dump({"accountIds": "not-a-list"}, f)
            r_bad = mmm_quota.collect_codex_pool(cockpit_dir=td)
            self.assertIs(r_bad["ok"], False)
            with open(os.path.join(td, "codex_local_access.json"), "w", encoding="utf-8") as f:
                json.dump({"accountIds": []}, f)
            r_empty = mmm_quota.collect_codex_pool(cockpit_dir=td)
            self.assertIs(r_empty["ok"], False)
            self.assertIs(r_empty["quota_data_available"], False)


if __name__ == "__main__":
    unittest.main()
