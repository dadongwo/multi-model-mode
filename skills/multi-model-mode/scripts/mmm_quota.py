# -*- coding: utf-8 -*-
"""Unified read-only 4-family quota & account-pool viewer for multi-model-mode.

Covers:
1. Gemini 4 & Claude 5.5 via local `agy --model gemini-4-neon --effort low -p "/usage"`
2. Codex / GPT pool via Cockpit Tools local read-only metadata/quota caches (~/.antigravity_cockpit):
   reads ONLY `accountIds` from codex_local_access.json (discarding any credential fields),
   account summaries from codex_accounts.sqlite, quota samples from codex-quota-history-v1.sqlite,
   and request/token counters from codex_local_access_stats.json; never decrypts encrypted account vaults.
3. Grok pool via sub2api official admin API (/api/v1/admin/accounts?platform=grok)
   using user-supplied MMM_SUB2API_ADMIN_KEY (env or Windows HKCU\\Environment fallback).

Security invariants:
- Strictly read-only; never outputs raw API keys, admin keys, or full email addresses.
- Always masks emails and redacts secrets + inline emails in all error strings.
- Refuses HTTP redirects on credentialed admin API requests so x-api-key never crosses origins.
- Never sends Windows registry fallback admin keys to a custom MMM_SUB2API_BASE_URL override.
- Strips admin keys and disables registry fallback in spawned agy subprocess env.
- Percent-encodes SQLite paths via Path.as_uri() so `?mode=ro` is never turned into a URI fragment.
- Fails open independently per provider so one malformed/offline channel never crashes the report.
"""
import datetime
import json
import os
import pathlib
import re
import sqlite3
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request

import mmm_v2 as v2_mod

_PCT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")
_INLINE_EMAIL_RE = re.compile(r'(?:"(?:\\.|[^"\\\r\n]){1,64}"|\b[A-Za-z0-9._%+-]+)@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b')
_ADMIN_ENV_STRIP = frozenset({"mmm_sub2api_admin_key", "sub2api_admin_key"})


def mask_email(value):
    """Mask an email or identifier so full local parts are never printed or returned."""
    if value is None:
        return "***"
    s = str(value).strip()
    if not s:
        return "***"
    if "@" in s:
        local, domain = s.rsplit("@", 1)
        if not local or not domain:
            return "***"
        keep = 3 if len(local) > 3 else 1
        return "%s***@%s" % (local[:keep], domain)
    if len(s) <= 4:
        return s[:1] + "***"
    return s[:3] + "***"


def _sanitize_error_text(text, max_len=240):
    """Redact secret tokens and mask any inline email addresses in diagnostic strings."""
    s = v2_mod.redact_secrets(str(text or "")).strip()
    s = _INLINE_EMAIL_RE.sub(lambda m: mask_email(m.group(0)), s)
    return s[:max_len]


def _parse_iso_ts(raw):
    """Parse an ISO-8601 timestamp string into epoch seconds (UTC), or None."""
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s:
        return None
    try:
        if s.endswith("Z") or s.endswith("z"):
            s = s[:-1] + "+00:00"
        dt = datetime.datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.timestamp()
    except Exception:
        return None


def _fmt_local_time(raw_iso_or_epoch):
    """Format an ISO timestamp or epoch seconds/ms into local MM-DD HH:MM."""
    ts = None
    if isinstance(raw_iso_or_epoch, (int, float)):
        v = float(raw_iso_or_epoch)
        if v > 0:
            ts = v / 1000.0 if v > 1e12 else v
    elif isinstance(raw_iso_or_epoch, str):
        ts = _parse_iso_ts(raw_iso_or_epoch)
    if ts is None:
        return "-"
    try:
        return datetime.datetime.fromtimestamp(ts).strftime("%m-%d %H:%M")
    except Exception:
        return "-"


def parse_agy_usage_output(text):
    """Parse TSV output from `agy -p \"/usage\"` into structured gemini/claude quotas."""
    if not isinstance(text, str) or not text.strip():
        return {"ok": False, "error": "empty agy /usage output", "gemini": None, "claude": None}

    gemini = {}
    claude = {}
    matched = 0
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or "\t" not in line:
            continue
        parts = [p.strip() for p in line.split("\t")]
        if len(parts) < 3:
            continue
        group_low = parts[0].lower()
        window_low = parts[1].lower()
        m_pct = _PCT_RE.search(parts[2])
        if not m_pct:
            continue
        pct_val = float(m_pct.group(1))
        pct_num = int(pct_val) if pct_val.is_integer() else pct_val
        reset_val = parts[3] if len(parts) >= 4 else None

        target = None
        if "gemini" in group_low:
            target = gemini
        elif "claude" in group_low:
            target = claude
        if target is None:
            continue

        if "five hour" in window_low or "5 hour" in window_low or "5h" in window_low:
            target["5h_remaining_pct"] = pct_num
            target["5h_reset"] = reset_val
            matched += 1
        elif "weekly" in window_low or "week" in window_low:
            target["weekly_remaining_pct"] = pct_num
            target["weekly_reset"] = reset_val
            matched += 1

    if matched == 0:
        return {"ok": False, "error": "unrecognized agy /usage output format", "gemini": None, "claude": None}

    return {
        "ok": True,
        "gemini": gemini or None,
        "claude": claude or None,
    }


def _sanitized_agy_env(env=None):
    """Build a child env for `agy /usage` with sub2api admin keys stripped and registry fallback disabled."""
    src = os.environ if env is None else env
    out = {}
    for k, v in src.items():
        if str(k).lower() in _ADMIN_ENV_STRIP:
            continue
        out[k] = v
    out["MMM_NO_WIN_REG_KEY"] = "1"
    return out


def collect_agy_quota(agy_bin=None, timeout=25, runner=None, env=None):
    """Collect Gemini 4 & Claude 5.5 remaining quotas via `agy -p \"/usage\"`."""
    exe = agy_bin
    if not exe:
        if os.name == "nt":
            cand = os.path.join(
                os.environ.get("LOCALAPPDATA") or os.path.expanduser("~/AppData/Local"),
                "agy", "bin", "agy.exe",
            )
            exe = cand if os.path.isfile(cand) else "agy.exe"
        else:
            exe = "agy"
    cmd = [exe, "--model", "gemini-4-neon", "--effort", "low", "-p", "/usage"]
    child_env = _sanitized_agy_env(env=env)
    try:
        if runner is not None:
            rc, out, err = runner(cmd, timeout, env=child_env)
        else:
            proc = subprocess.run(
                cmd, capture_output=True, text=True, env=child_env,
                encoding="utf-8", errors="replace", timeout=timeout,
            )
            rc, out, err = proc.returncode, proc.stdout or "", proc.stderr or ""
        if rc != 0:
            msg = _sanitize_error_text((err or out or ("agy exited with code %s" % rc)))
            return {"ok": False, "error": msg, "gemini": None, "claude": None}
        return parse_agy_usage_output(out)
    except Exception as exc:
        return {"ok": False, "error": _sanitize_error_text(exc), "gemini": None, "claude": None}


def _build_sqlite_ro_uri(path):
    """Build a properly percent-encoded file:// URI with ?mode=ro (safe for `#`, `?`, spaces)."""
    return pathlib.Path(os.path.realpath(path)).as_uri() + "?mode=ro"


def _open_sqlite_ro(path):
    return sqlite3.connect(_build_sqlite_ro_uri(path), uri=True, timeout=5.0)


def _empty_codex_result(err):
    return {
        "ok": False,
        "error": _sanitize_error_text(err),
        "pool_count": 0,
        "quota_data_available": False,
        "plus": {"count": 0, "5h_sum": None, "weekly_sum": None, "sampled": 0},
        "team": {"count": 0, "5h_sum": None, "weekly_sum": None, "sampled": 0},
        "accounts": [],
    }


def collect_codex_pool(cockpit_dir=None, env=None):
    """Collect Codex/GPT pool account quotas from Cockpit Tools local read-only caches."""
    try:
        env_src = os.environ if env is None else env
        base = cockpit_dir or env_src.get("MMM_COCKPIT_DIR") or os.path.expanduser("~/.antigravity_cockpit")
        base = os.path.expanduser(str(base))
        if not os.path.isdir(base):
            return _empty_codex_result("Cockpit Tools data directory not found")

        la_path = os.path.join(base, "codex_local_access.json")
        if not os.path.isfile(la_path):
            return _empty_codex_result("codex_local_access.json not found in Cockpit directory")

        with open(la_path, encoding="utf-8") as fh:
            la_data = json.load(fh)
        if not isinstance(la_data, dict):
            return _empty_codex_result("invalid codex_local_access.json root")
        raw_ids = la_data.get("accountIds")
        # Immediately extract only accountIds and discard the loaded dict (which may hold apiKey).
        if not isinstance(raw_ids, list):
            del la_data
            return _empty_codex_result("invalid codex_local_access.json: accountIds must be a list")
        pool_ids = [str(x) for x in raw_ids if x]
        del la_data
        pool_set = set(pool_ids)

        # Read account metadata (plan_type, email, subscription_active_until)
        acc_meta = {}
        acc_db = os.path.join(base, "codex_accounts.sqlite")
        if os.path.isfile(acc_db):
            con = None
            try:
                con = _open_sqlite_ro(acc_db)
                for aid, email, plan, sub_until in con.execute(
                    "SELECT account_id, email, plan_type, subscription_active_until FROM summaries"
                ).fetchall():
                    acc_meta[str(aid)] = {
                        "email": email,
                        "plan_type": str(plan or ""),
                        "subscription_active_until": sub_until,
                    }
            except Exception:
                pass
            finally:
                if con is not None:
                    try:
                        con.close()
                    except Exception:
                        pass

        # Read latest quota sample per account from codex-quota-history-v1.sqlite
        qmap = {}
        latest_obs = None
        quota_db_readable = False
        q_db = os.path.join(base, "codex-quota-history-v1.sqlite")
        if os.path.isfile(q_db):
            con = None
            try:
                con = _open_sqlite_ro(q_db)
                rows = con.execute(
                    "SELECT account_id, short_remaining, weekly_remaining, observed_at "
                    "FROM quota_samples ORDER BY observed_at ASC"
                ).fetchall()
                quota_db_readable = True
                for aid, s5, wk, obs in rows:
                    aid_s = str(aid)
                    qmap[aid_s] = {
                        "5h_remaining_pct": s5,
                        "weekly_remaining_pct": wk,
                        "observed_at": obs,
                    }
                    if aid_s in pool_set and obs is not None:
                        if latest_obs is None or obs > latest_obs:
                            latest_obs = obs
            except Exception:
                pass
            finally:
                if con is not None:
                    try:
                        con.close()
                    except Exception:
                        pass

        # Read per-account request/token usage stats (strictly validate dict types)
        st_map = {}
        st_path = os.path.join(base, "codex_local_access_stats.json")
        if os.path.isfile(st_path):
            try:
                with open(st_path, encoding="utf-8") as fh:
                    st_data = json.load(fh)
                if isinstance(st_data, dict):
                    raw_accs = st_data.get("accounts")
                    if isinstance(raw_accs, list):
                        for item in raw_accs:
                            if isinstance(item, dict) and item.get("accountId") and isinstance(item.get("usage"), dict):
                                st_map[str(item["accountId"])] = item["usage"]
            except Exception:
                pass

        plus = {"count": 0, "5h_sum": None, "weekly_sum": None, "sampled": 0}
        team = {"count": 0, "5h_sum": None, "weekly_sum": None, "sampled": 0}
        other = {"count": 0, "5h_sum": None, "weekly_sum": None, "sampled": 0}
        accounts = []
        total_sampled = 0

        for aid in pool_ids:
            meta = acc_meta.get(aid) or {}
            plan = str(meta.get("plan_type") or "unknown")
            q = qmap.get(aid) or {}
            h5 = q.get("5h_remaining_pct")
            wk = q.get("weekly_remaining_pct")
            u = st_map.get(aid) if isinstance(st_map.get(aid), dict) else {}
            reqs = u.get("requestCount")
            if reqs is None:
                reqs = u.get("totalRequests")
            if reqs is None:
                reqs = u.get("textRequestCount")
            toks = u.get("totalTokens")

            pl_low = plan.lower()
            if "team" in pl_low:
                bucket = team
            elif "plus" in pl_low:
                bucket = plus
            else:
                bucket = other
            bucket["count"] += 1
            if isinstance(h5, (int, float)):
                bucket["5h_sum"] = (bucket["5h_sum"] or 0) + h5
            if isinstance(wk, (int, float)):
                bucket["weekly_sum"] = (bucket["weekly_sum"] or 0) + wk
            if isinstance(h5, (int, float)) or isinstance(wk, (int, float)):
                bucket["sampled"] += 1
                total_sampled += 1

            accounts.append({
                "account": mask_email(meta.get("email") or aid),
                "plan": plan,
                "5h_remaining_pct": h5,
                "weekly_remaining_pct": wk,
                "observed_at": q.get("observed_at"),
                "requests": reqs,
                "total_tokens": toks,
            })

        accounts.sort(key=lambda a: (0 if "plus" in a["plan"].lower() else 1, -(a["5h_remaining_pct"] if isinstance(a.get("5h_remaining_pct"), (int, float)) else -1)))
        quota_available = bool(quota_db_readable and total_sampled > 0)
        out = {
            "ok": True if quota_available else False,
            "pool_count": len(accounts),
            "quota_data_available": quota_available,
            "plus": plus,
            "team": team,
            "other": other,
            "latest_observed_at": latest_obs,
            "accounts": accounts,
        }
        if not quota_available:
            out["error"] = "Cockpit quota history database missing or contains no samples for active pool accounts"
        return out
    except Exception as exc:
        return _empty_codex_result(exc)


def resolve_sub2api_admin_key(env=None, allow_win_registry=True):
    """Resolve MMM_SUB2API_ADMIN_KEY from env first, then Windows HKCU\\Environment fallback."""
    env_src = os.environ if env is None else env
    for k, v in env_src.items():
        if str(k).lower() == "mmm_sub2api_admin_key":
            val = str(v or "").strip()
            if val:
                return val, "env"
            # Explicit empty string in env disables registry fallback
            return None, None
    for k, v in env_src.items():
        if str(k).lower() == "mmm_no_win_reg_key" and str(v or "").strip():
            return None, None
    if allow_win_registry and os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as rk:
                val, _ = winreg.QueryValueEx(rk, "MMM_SUB2API_ADMIN_KEY")
                s = str(val or "").strip()
                if s:
                    return s, "win_registry"
        except Exception:
            pass
    return None, None


def _origin_from_models_json(models_path=None):
    mp = models_path or os.path.expanduser("~/.pi/agent/models.json")
    if not os.path.isfile(mp):
        return None
    try:
        with open(mp, encoding="utf-8") as fh:
            mdata = json.load(fh)
        provs = mdata.get("providers", mdata) if isinstance(mdata, dict) else {}
        if isinstance(provs, dict):
            for pname in ("grok-pool", "sub2api-grok"):
                pobj = provs.get(pname)
                if isinstance(pobj, dict) and pobj.get("baseUrl"):
                    raw = str(pobj["baseUrl"]).strip().rstrip("/")
                    if raw.endswith("/v1"):
                        raw = raw[:-3]
                    return raw
    except Exception:
        return None
    return None


def resolve_sub2api_origin(models_path=None, env=None):
    """Resolve sub2api origin URL from MMM_SUB2API_BASE_URL or ~/.pi/agent/models.json grok-pool."""
    env_src = os.environ if env is None else env
    raw = str(env_src.get("MMM_SUB2API_BASE_URL") or "").strip()
    if raw:
        raw = raw.rstrip("/")
        if raw.endswith("/v1"):
            raw = raw[:-3]
        return raw, "env"
    cfg_origin = _origin_from_models_json(models_path=models_path)
    return (cfg_origin, "models_json") if cfg_origin else (None, None)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse all HTTP redirects so x-api-key can never be forwarded to another origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(
            req.full_url, code, "redirects refused for credentialed admin API", headers, fp
        )


def _default_fetch_json(url, headers, timeout):
    handlers = [_NoRedirectHandler()]
    try:
        # Loopback HTTP origins MUST bypass all ambient HTTP proxies so credentials never leave loopback in cleartext.
        if urllib.parse.urlparse(str(url or "")).scheme.lower() == "http":
            handlers.insert(0, urllib.request.ProxyHandler({}))
    except Exception:
        handlers.insert(0, urllib.request.ProxyHandler({}))
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(url, headers=headers)
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def _validate_http_origin(origin):
    """Allow https origins for any host, and http ONLY for loopback hosts so admin keys never cross cleartext networks."""
    if not origin or not isinstance(origin, str):
        return False
    try:
        parsed = urllib.parse.urlparse(origin.strip())
    except ValueError:
        return False
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").strip().lower()
    if not parsed.netloc or not host or parsed.params or parsed.query or parsed.fragment:
        return False
    if scheme == "https":
        return True
    return scheme == "http" and host in _LOOPBACK_HOSTS


def _same_http_destination(url_a, url_b):
    """Compare two http(s) URLs with case-insensitive scheme/host and case-sensitive path."""
    try:
        pa = urllib.parse.urlparse(str(url_a or "").strip().rstrip("/"))
        pb = urllib.parse.urlparse(str(url_b or "").strip().rstrip("/"))
    except ValueError:
        return False
    if pa.scheme.lower() != pb.scheme.lower():
        return False
    if pa.netloc.lower() != pb.netloc.lower():
        return False
    return pa.path == pb.path


def _to_finite_float(val):
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        try:
            f = float(val)
        except (ValueError, OverflowError):
            return None
        return f if (f == f and abs(f) != float("inf")) else None
    if isinstance(val, str):
        try:
            f = float(val.strip())
            return f if (f == f and abs(f) != float("inf")) else None
        except (ValueError, OverflowError):
            return None
    return None


def _normalize_grok_account(item, now_epoch):
    ex = item.get("extra") if isinstance(item.get("extra"), dict) else {}
    bsnap = ex.get("grok_billing_snapshot") if isinstance(ex.get("grok_billing_snapshot"), dict) else {}
    usnap = ex.get("grok_usage_snapshot") if isinstance(ex.get("grok_usage_snapshot"), dict) else {}

    status = str(item.get("status") or "").strip().lower()
    schedulable = item.get("schedulable", True)
    rl_reset = item.get("rate_limit_reset_at") or ex.get("rate_limit_reset_at")
    temp_until = item.get("temp_unschedulable_until") or ex.get("temp_unschedulable_until")
    overload_until = item.get("overload_until") or ex.get("overload_until")

    rl_ts = _parse_iso_ts(rl_reset)
    temp_ts = _parse_iso_ts(temp_until)
    ov_ts = _parse_iso_ts(overload_until)

    used_pct = bsnap.get("usage_percent")
    if used_pct is None:
        used_pct = ex.get("usage_percent")
    if used_pct is None:
        used_pct = item.get("usage_percent")

    weekly_rem = None
    used_f = _to_finite_float(used_pct)
    if used_f is not None:
        weekly_rem = max(0, min(100, 100 - used_f))
        if isinstance(weekly_rem, float) and weekly_rem.is_integer():
            weekly_rem = int(weekly_rem)

    period_end = bsnap.get("period_end") or ex.get("period_end") or item.get("period_end")

    # Require usage_percent and period_end from the SAME authoritative snapshot source to confirm weekly exhaustion
    # (prevents mixing a stale top-level 100% usage with a newer billing period's future period_end).
    exhausted_confirmed = False
    for src in (bsnap, ex, item):
        if not isinstance(src, dict):
            continue
        has_u = src.get("usage_percent") is not None
        has_p = src.get("period_end") is not None
        if not (has_u or has_p):
            continue
        if has_u and has_p:
            u_val = _to_finite_float(src.get("usage_percent"))
            p_ts = _parse_iso_ts(src.get("period_end"))
            if u_val is not None and (100.0 - u_val) <= 0.0 and p_ts is not None and p_ts > now_epoch:
                exhausted_confirmed = True
        break

    if status != "active" or schedulable is False:
        state = "unavailable"
    elif rl_ts is not None and rl_ts > now_epoch:
        state = "rate_limited"
    elif ov_ts is not None and ov_ts > now_epoch:
        state = "rate_limited"
    elif temp_ts is not None and temp_ts > now_epoch:
        state = "temp_paused"
    elif exhausted_confirmed:
        state = "exhausted"
    else:
        state = "available"
    monthly_used = _to_finite_float(bsnap.get("monthly_used"))
    if monthly_used is None:
        used_c = _to_finite_float(bsnap.get("used_cents"))
        if used_c is not None:
            monthly_used = round(used_c / 100.0, 2)

    plan = (
        usnap.get("plan_from_45_responses")
        or ex.get("plan_from_45_responses")
        or item.get("plan_from_45_responses")
        or ex.get("subscription_tier")
        or "grok"
    )
    req_obj = usnap.get("requests") if isinstance(usnap.get("requests"), dict) else {}

    raw_label = item.get("name") or item.get("email") or ("acct-%s" % item.get("id", "?"))
    return {
        "id": item.get("id"),
        "account": mask_email(raw_label),
        "plan": str(plan),
        "state": state,
        "weekly_remaining_pct": weekly_rem,
        "weekly_reset": period_end,
        "monthly_used_usd": monthly_used,
        "rate_limit_reset_at": rl_reset if (rl_ts is not None and rl_ts > now_epoch) else None,
        "temp_unschedulable_until": temp_until if (temp_ts is not None and temp_ts > now_epoch) else None,
        "concurrency": "%s/%s" % (item.get("current_concurrency", 0), item.get("concurrency", 0)),
        "window_req_remaining": req_obj.get("remaining"),
        "window_req_limit": req_obj.get("limit"),
    }


def _empty_grok_result(err, truncated=False):
    out = {
        "ok": False,
        "error": _sanitize_error_text(err),
        "total": 0,
        "available_count": 0,
        "rate_limited_count": 0,
        "unavailable_count": 0,
        "accounts": [],
    }
    if truncated:
        out["truncated"] = True
    return out


def collect_grok_pool(
    origin=None,
    admin_key=None,
    models_path=None,
    env=None,
    allow_win_registry=True,
    timeout=12,
    fetch_json=None,
    now_ts=None,
):
    """Collect Grok account pool details from sub2api admin API (/api/v1/admin/accounts)."""
    try:
        env_src = os.environ if env is None else env
        key_src = "arg" if admin_key is not None else None
        eff_key = admin_key
        if eff_key is None:
            eff_key, key_src = resolve_sub2api_admin_key(env=env_src, allow_win_registry=allow_win_registry)
        eff_key = str(eff_key or "").strip()
        if not eff_key:
            return _empty_grok_result("missing MMM_SUB2API_ADMIN_KEY (set User env var to query sub2api Grok pool)")

        if origin is not None:
            eff_origin, origin_src = str(origin).strip(), "arg"
        else:
            eff_origin, origin_src = resolve_sub2api_origin(models_path=models_path, env=env_src)
        if not _validate_http_origin(eff_origin):
            return _empty_grok_result("invalid or missing sub2api http(s) origin")

        # Bind any Windows registry fallback admin key strictly to the configured models.json destination
        # (case-insensitive scheme/host, case-sensitive path), regardless of whether origin came from env or arg!
        if key_src == "win_registry":
            trusted = _origin_from_models_json(models_path=models_path)
            if not trusted or not _same_http_destination(eff_origin, trusted):
                return _empty_grok_result(
                    "refused sending registry MMM_SUB2API_ADMIN_KEY to destination not matching models.json"
                )

        fetcher = fetch_json or _default_fetch_json
        now_epoch = float(now_ts) if now_ts is not None else time.time()
        headers = {
            "x-api-key": eff_key,
            "User-Agent": "mmm-quota/1.0",
            "Accept": "application/json",
        }

        raw_items = []
        max_pages = 10
        page = 1
        max_declared_pages = 1
        while page <= max_pages:
            url = "%s/api/v1/admin/accounts?page=%d&page_size=100&platform=grok" % (eff_origin.rstrip("/"), page)
            payload = fetcher(url, headers, timeout)
            if not isinstance(payload, dict):
                return _empty_grok_result("unexpected sub2api response type")
            code_val = payload.get("code")
            if code_val is not None and code_val != 0:
                return _empty_grok_result("sub2api error code=%s: %s" % (code_val, payload.get("message") or "unknown"))
            if "data" not in payload or payload["data"] is None:
                return _empty_grok_result("sub2api response missing data envelope")
            data = payload["data"]
            if isinstance(data, dict):
                items = data.get("items")
                if not isinstance(items, list):
                    return _empty_grok_result("sub2api response missing data.items list")
                if data.get("pages") is not None:
                    page_declared = int(data["pages"])
                    if page_declared > max_declared_pages:
                        max_declared_pages = page_declared
                if max_declared_pages > max_pages:
                    return _empty_grok_result(
                        "sub2api account list exceeded max_pages=%d (declared %d pages); refusing truncated totals"
                        % (max_pages, max_declared_pages),
                        truncated=True,
                    )
            elif isinstance(data, list):
                items = data
            else:
                return _empty_grok_result("unexpected sub2api data payload type")

            if not items and page < max_declared_pages:
                return _empty_grok_result(
                    "sub2api pagination returned empty intermediate page %d of %d" % (page, max_declared_pages),
                    truncated=True,
                )
            for it in items:
                if isinstance(it, dict):
                    raw_items.append(it)
            if page >= max_declared_pages or not items:
                break
            page += 1

        accounts = [_normalize_grok_account(it, now_epoch) for it in raw_items]
        avail = sum(1 for a in accounts if a["state"] == "available")
        rl = sum(1 for a in accounts if a["state"] == "rate_limited")
        unavail = sum(1 for a in accounts if a["state"] in ("unavailable", "temp_paused", "exhausted"))

        return {
            "ok": True,
            "total": len(accounts),
            "available_count": avail,
            "rate_limited_count": rl,
            "unavailable_count": unavail,
            "accounts": accounts,
        }
    except Exception as exc:
        return _empty_grok_result(exc)


def collect_all_quotas(agy_bin=None, skip_agy=False, timeout=25, env=None):
    """Collect unified quota report across Gemini, Claude, Codex pool, and Grok pool."""
    env_src = os.environ if env is None else env
    allow_reg = not any(str(k).lower() == "mmm_no_win_reg_key" and str(v or "").strip() for k, v in env_src.items())
    if skip_agy:
        agy_res = {"ok": False, "skipped": True, "error": "skipped (--no-agy)", "gemini": None, "claude": None}
    else:
        try:
            agy_res = collect_agy_quota(agy_bin=agy_bin, timeout=timeout, env=env_src)
        except Exception as exc:
            agy_res = {"ok": False, "error": _sanitize_error_text(exc), "gemini": None, "claude": None}
    try:
        codex_res = collect_codex_pool(env=env_src)
    except Exception as exc:
        codex_res = _empty_codex_result(exc)
    try:
        grok_res = collect_grok_pool(env=env_src, allow_win_registry=allow_reg, timeout=min(timeout, 15))
    except Exception as exc:
        grok_res = _empty_grok_result(exc)
    return {
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "agy": agy_res,
        "codex_pool": codex_res,
        "grok_pool": grok_res,
    }


def format_quota_report(report):
    """Render a concise, plain-Chinese summary table for all four model families."""
    lines = ["=== 多模型四家额度与号池状态（%s）===" % (report.get("generated_at") or "-"), ""]

    agy = report.get("agy") or {}
    lines.append("1. Gemini 4 & Claude 5.5（agy）")
    if agy.get("ok"):
        g = agy.get("gemini") or {}
        c = agy.get("claude") or {}
        lines.append(
            "   - Gemini 4   : 5h 剩余 %s%%（重置 %s） | 本周剩余 %s%%（重置 %s）"
            % (
                g.get("5h_remaining_pct", "?"), _fmt_local_time(g.get("5h_reset")),
                g.get("weekly_remaining_pct", "?"), _fmt_local_time(g.get("weekly_reset")),
            )
        )
        c_wk = c.get("weekly_remaining_pct")
        c_hint = " [已触及 30% 保护线]" if isinstance(c_wk, (int, float)) and c_wk < 30 else ""
        lines.append(
            "   - Claude 5.5 : 5h 剩余 %s%%（重置 %s） | 本周剩余 %s%%（重置 %s）%s"
            % (
                c.get("5h_remaining_pct", "?"), _fmt_local_time(c.get("5h_reset")),
                c.get("weekly_remaining_pct", "?"), _fmt_local_time(c.get("weekly_reset")),
                c_hint,
            )
        )
    else:
        lines.append("   - 状态：%s" % (agy.get("error") or "不可用"))
    lines.append("")

    cp = report.get("codex_pool") or {}
    lines.append("2. Codex / GPT 号池（Cockpit Tools 本地采样库）")
    if cp.get("ok"):
        pl = cp.get("plus") or {}
        tm = cp.get("team") or {}
        pl_5h = ("%s%%" % pl["5h_sum"]) if pl.get("5h_sum") is not None else "未知"
        pl_wk = ("%s%%" % pl["weekly_sum"]) if pl.get("weekly_sum") is not None else "未知"
        tm_5h = ("%s%%" % tm["5h_sum"]) if tm.get("5h_sum") is not None else "未知"
        tm_wk = ("%s%%" % tm["weekly_sum"]) if tm.get("weekly_sum") is not None else "未知"
        lines.append(
            "   - 在池合计 %d 个账号 | PLUS(%d): 5h %s / 周 %s | TEAM(%d): 5h %s / 周 %s | 最近采样 %s"
            % (
                cp.get("pool_count", 0),
                pl.get("count", 0), pl_5h, pl_wk,
                tm.get("count", 0), tm_5h, tm_wk,
                _fmt_local_time(cp.get("latest_observed_at")),
            )
        )
        for a in (cp.get("accounts") or []):
            h5 = "%s%%" % a["5h_remaining_pct"] if a.get("5h_remaining_pct") is not None else "-"
            wk = "%s%%" % a["weekly_remaining_pct"] if a.get("weekly_remaining_pct") is not None else "-"
            req = a.get("requests") if a.get("requests") is not None else "-"
            lines.append("     • %-20s [%-4s]  5h=%-4s  周=%-4s  累计请求=%s" % (a["account"], a["plan"], h5, wk, req))
    else:
        lines.append("   - 状态：%s" % (cp.get("error") or "不可用"))
    lines.append("")

    gp = report.get("grok_pool") or {}
    lines.append("3. Grok 号池（sub2api 管理员视图）")
    if gp.get("ok"):
        lines.append(
            "   - 共 %d 个账号 | 可用 %d | 限流冷却 %d | 不可用 %d"
            % (gp.get("total", 0), gp.get("available_count", 0), gp.get("rate_limited_count", 0), gp.get("unavailable_count", 0))
        )
        state_zh = {"available": "可用", "rate_limited": "限流冷却", "temp_paused": "暂停", "unavailable": "不可用", "exhausted": "额度耗尽"}
        for a in (gp.get("accounts") or []):
            wk_s = "%s%%" % a["weekly_remaining_pct"] if a.get("weekly_remaining_pct") is not None else "-"
            extra_parts = []
            if a.get("rate_limit_reset_at"):
                extra_parts.append("解封 %s" % _fmt_local_time(a["rate_limit_reset_at"]))
            elif a.get("weekly_reset"):
                extra_parts.append("周重置 %s" % _fmt_local_time(a["weekly_reset"]))
            if isinstance(a.get("monthly_used_usd"), (int, float)) and a["monthly_used_usd"]:
                extra_parts.append("本月已用 $%.2f" % float(a["monthly_used_usd"]))
            if a.get("window_req_remaining") is not None and a.get("window_req_limit") is not None:
                extra_parts.append("窗口请求 %s/%s" % (a["window_req_remaining"], a["window_req_limit"]))
            extra_txt = (" | " + "，".join(extra_parts)) if extra_parts else ""
            lines.append(
                "     • %-20s [%-15s] 状态=%-4s  周剩余=%-4s  并发=%s%s"
                % (a["account"], a["plan"], state_zh.get(a["state"], a["state"]), wk_s, a.get("concurrency", "-"), extra_txt)
            )
    else:
        lines.append("   - 状态：%s" % (gp.get("error") or "不可用"))

    return "\n".join(lines)


def _is_real_int(val):
    return isinstance(val, int) and not isinstance(val, bool)


def format_pool_cooldown_hint(family, pool_res):
    """Return a concise Chinese pool-status diagnostic string for cooldown advice, or '' on failure/malformed data."""
    try:
        fam = str(family or "").strip().lower()
        if fam not in ("grok", "gpt") or not isinstance(pool_res, dict) or pool_res.get("ok") is not True:
            return ""
        if fam == "grok":
            total = pool_res.get("total")
            avail = pool_res.get("available_count")
            if not (_is_real_int(total) and _is_real_int(avail)) or total < 0 or avail < 0 or avail > total:
                return ""
            details = []
            rl = pool_res.get("rate_limited_count")
            unavail = pool_res.get("unavailable_count")
            if _is_real_int(rl) and rl >= 0:
                details.append("限流冷却 %d" % rl)
            if _is_real_int(unavail) and unavail >= 0:
                details.append("不可用 %d" % unavail)
            earliest_ts = None
            raw_accs = pool_res.get("accounts")
            if isinstance(raw_accs, list):
                for acc in raw_accs:
                    if not isinstance(acc, dict):
                        continue
                    for key in ("rate_limit_reset_at", "temp_unschedulable_until"):
                        ts = _parse_iso_ts(acc.get(key))
                        if ts is not None and (earliest_ts is None or ts < earliest_ts):
                            earliest_ts = ts
            if earliest_ts is not None:
                details.append("预计最早解封 %s" % _fmt_local_time(earliest_ts))
            suffix = ("（%s）" % "，".join(details)) if details else ""
            return "Grok 号池当前可用 %d/%d%s" % (avail, total, suffix)

        pool_count = pool_res.get("pool_count")
        if not _is_real_int(pool_count) or pool_count < 0:
            return ""
        parts = []
        for key, label in (("plus", "PLUS"), ("team", "TEAM")):
            sub = pool_res.get(key)
            if isinstance(sub, dict) and _is_real_int(sub.get("count")) and sub["count"] >= 0:
                s5 = sub.get("5h_sum")
                if isinstance(s5, (int, float)) and not isinstance(s5, bool):
                    parts.append("%s %d（5h 合计 %s%%）" % (label, sub["count"], int(s5) if float(s5).is_integer() else s5))
                else:
                    parts.append("%s %d" % (label, sub["count"]))
        suffix = ("（%s）" % "，".join(parts)) if parts else ""
        return "GPT 号池当前在池 %d 个账号%s" % (pool_count, suffix)
    except Exception:
        return ""
