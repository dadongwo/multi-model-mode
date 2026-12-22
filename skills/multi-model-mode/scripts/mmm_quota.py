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
import concurrent.futures
import datetime
import json
import math
import os
import pathlib
import re
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import mmm_orca as orca_mod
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


def _parse_agy_window_kind(window_low):
    if "five hour" in window_low or "5 hour" in window_low or "5h" in window_low:
        return "5h"
    if "weekly" in window_low or "week" in window_low:
        return "weekly"
    return None


def parse_agy_usage_output(text):
    """Parse TSV output from `agy usage` or `agy -p \"/usage\"` into structured gemini/claude quotas."""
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
        win_kind = _parse_agy_window_kind(parts[1].lower())
        if win_kind is None:
            continue
        target = None
        if "gemini" in group_low:
            target = gemini
        elif "claude" in group_low:
            target = claude
        if target is None:
            continue

        val_s = parts[2].strip()
        if val_s.lower() == "disabled":
            target["%s_status" % win_kind] = "disabled"
            target["%s_remaining_pct" % win_kind] = None
            target["%s_reset" % win_kind] = None
            matched += 1
            continue

        m_pct = _PCT_RE.search(val_s)
        if not m_pct:
            continue
        pct_val = float(m_pct.group(1))
        pct_num = int(pct_val) if pct_val.is_integer() else pct_val
        reset_val = parts[3] if len(parts) >= 4 else None
        target["%s_remaining_pct" % win_kind] = pct_num
        target["%s_reset" % win_kind] = reset_val
        matched += 1

    if matched == 0:
        return {"ok": False, "error": "unrecognized agy /usage output format", "gemini": None, "claude": None}

    return {
        "ok": True,
        "gemini": gemini or None,
        "claude": claude or None,
    }


def parse_agy_usage_json(text):
    """Parse native `agy usage --json` output, strictly letting disabled=True override remaining_fraction."""
    if not isinstance(text, str) or not text.strip():
        return {"ok": False, "error": "empty agy usage --json output", "gemini": None, "claude": None}
    try:
        payload = json.loads(text)
    except Exception as exc:
        return {"ok": False, "error": _sanitize_error_text("invalid agy usage JSON: %s" % exc), "gemini": None, "claude": None}
    if not isinstance(payload, dict):
        return {"ok": False, "error": "unexpected agy usage JSON root", "gemini": None, "claude": None}

    cmd_obj = payload.get("command") if isinstance(payload.get("command"), dict) else {}
    data_obj = cmd_obj.get("data") if isinstance(cmd_obj.get("data"), dict) else {}
    groups = data_obj.get("groups")

    gemini = {}
    claude = {}
    matched = 0
    if isinstance(groups, list):
        for grp in groups:
            if not isinstance(grp, dict):
                continue
            gname = str(grp.get("name") or "").lower()
            target = None
            if "gemini" in gname:
                target = gemini
            elif "claude" in gname:
                target = claude
            if target is None:
                continue
            buckets = grp.get("buckets")
            if not isinstance(buckets, list):
                continue
            for bkt in buckets:
                if not isinstance(bkt, dict):
                    continue
                win_hint = " ".join(str(bkt.get(k) or "") for k in ("window", "name", "id")).lower()
                win_kind = _parse_agy_window_kind(win_hint)
                if win_kind is None:
                    continue
                if bkt.get("disabled") is True:
                    target["%s_status" % win_kind] = "disabled"
                    target["%s_remaining_pct" % win_kind] = None
                    target["%s_reset" % win_kind] = None
                    matched += 1
                    continue
                frac = _to_finite_float(bkt.get("remaining_fraction"))
                if frac is None:
                    continue
                clamped = max(0.0, min(1.0, frac))
                pct_num = int(math.floor(clamped * 100.0 + 1e-9))
                target["%s_remaining_pct" % win_kind] = pct_num
                target["%s_reset" % win_kind] = bkt.get("reset_time")
                matched += 1

    if matched > 0:
        return {"ok": True, "gemini": gemini or None, "claude": claude or None}

    resp_txt = payload.get("response")
    if isinstance(resp_txt, str) and resp_txt.strip():
        return parse_agy_usage_output(resp_txt)
    return {"ok": False, "error": "unrecognized agy usage --json structure", "gemini": None, "claude": None}


_AGY_ENV_ALLOWLIST = frozenset({
    "path", "pathext", "systemroot", "windir", "comspec", "systemdrive",
    "temp", "tmp", "tmpdir",
    "userprofile", "homedrive", "homepath", "home",
    "localappdata", "appdata", "programdata", "xdg_config_home", "xdg_data_home", "xdg_cache_home",
    "lang", "lc_all", "lc_ctype", "term", "no_color", "colorterm",
    "ssl_cert_file", "ssl_cert_dir", "node_extra_ca_certs",
    "http_proxy", "https_proxy", "no_proxy", "all_proxy",
    "pythonutf8", "pythonioencoding",
})
_AGY_ENV_FORBIDDEN = frozenset({
    "mmm_sub2api_admin_key", "sub2api_admin_key",
    "openai_api_key", "mmm_codex_api_key", "openai_base_url",
    "mmm_coord", "orca_coord", "mmm_coord_token",
    "mmm_coord_owner", "orca_coord_owner",
    "anthropic_api_key", "xai_api_key",
})


def _sanitized_agy_env(env=None):
    """Build a least-privilege allowlisted child env for `agy usage`, stripping all Codex/admin/coordinator secrets."""
    src = os.environ if env is None else env
    out = {}
    for k, v in src.items():
        kl = str(k).lower()
        if kl in _AGY_ENV_FORBIDDEN:
            continue
        if kl in _AGY_ENV_ALLOWLIST or kl.startswith("agy_"):
            out[k] = v
    out["MMM_NO_WIN_REG_KEY"] = "1"
    return out


_AGY_UNSUPPORTED_RE = re.compile(
    r"(?:unknown\s+(?:flag|option|command|subcommand)|unrecognized\s+(?:flag|option|argument|command)|"
    r"invalid\s+flag|no\s+such\s+command|flag\s+provided\s+but\s+not\s+defined)",
    re.I,
)


def _kill_proc_tree(pid):
    if not pid or pid <= 1:
        return
    if os.name == "nt":
        sys32 = os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32")
        tk = os.path.join(sys32, "taskkill.exe")
        if not os.path.isfile(tk) or os.path.islink(tk):
            return
        try:
            subprocess.run(
                [tk, "/F", "/T", "/PID", str(pid)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5.0,
            )
        except Exception:
            pass
    else:
        try:
            os.killpg(pid, 9)
        except Exception:
            try:
                os.kill(pid, 9)
            except Exception:
                pass


def _bounded_stream_drain(stream, max_bytes, out_box):
    chunks = []
    total = 0
    try:
        while True:
            buf = stream.read(16384)
            if not buf:
                break
            if total < max_bytes:
                keep = buf[:max_bytes - total]
                chunks.append(keep)
                total += len(keep)
    except Exception:
        pass
    finally:
        try:
            stream.close()
        except Exception:
            pass
    out_box[0] = b"".join(chunks).decode("utf-8", errors="replace")


def _run_agy_cmd(cmd, rem_timeout, child_env, runner=None):
    if runner is not None:
        return runner(cmd, rem_timeout, env=child_env)
    popen_kw = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "env": child_env,
    }
    if os.name != "nt":
        popen_kw["start_new_session"] = True
    proc = subprocess.Popen(cmd, **popen_kw)
    max_bytes = 2 * 1024 * 1024
    out_box = [""]
    err_box = [""]
    t_out = threading.Thread(target=_bounded_stream_drain, args=(proc.stdout, max_bytes, out_box), daemon=True)
    t_err = threading.Thread(target=_bounded_stream_drain, args=(proc.stderr, max_bytes, err_box), daemon=True)
    t_out.start()
    t_err.start()
    try:
        rc = proc.wait(timeout=max(0.5, float(rem_timeout)))
        t_out.join(timeout=1.0)
        t_err.join(timeout=1.0)
        return rc, out_box[0], err_box[0]
    except subprocess.TimeoutExpired:
        _kill_proc_tree(proc.pid)
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.wait(timeout=1.0)
        except Exception:
            pass
        t_out.join(timeout=0.5)
        t_err.join(timeout=0.5)
        raise


def collect_agy_quota(agy_bin=None, timeout=45, runner=None, env=None):
    """Collect Gemini 4 & Claude 5.5 remaining quotas via native `agy usage --json` under one monotonic deadline."""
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
    child_env = _sanitized_agy_env(env=env)
    total_budget = max(1.0, float(timeout))
    deadline = time.monotonic() + total_budget

    def _rem():
        return deadline - time.monotonic()

    try:
        # 1) Primary: native `agy usage --json`
        cmd_json = [exe, "usage", "--json"]
        rc, out, err = _run_agy_cmd(cmd_json, max(0.5, _rem()), child_env, runner=runner)
        if rc == 0:
            parsed = parse_agy_usage_json(out)
            if parsed.get("ok"):
                return parsed
            tsv_parsed = parse_agy_usage_output(out)
            if tsv_parsed.get("ok"):
                return tsv_parsed
            return parsed

        diag = (err or out or "")
        unsupported = (rc == 2 or bool(_AGY_UNSUPPORTED_RE.search(diag)))
        if not unsupported or _rem() < 1.0:
            msg = _sanitize_error_text(diag or ("agy exited with code %s" % rc))
            return {"ok": False, "error": msg, "gemini": None, "claude": None}

        # 2) Fallback on unsupported `--json`: native `agy usage` TSV
        cmd_tsv = [exe, "usage"]
        rc2, out2, err2 = _run_agy_cmd(cmd_tsv, max(0.5, _rem()), child_env, runner=runner)
        if rc2 == 0:
            return parse_agy_usage_output(out2)

        diag2 = (err2 or out2 or "")
        unsupported2 = (rc2 == 2 or bool(_AGY_UNSUPPORTED_RE.search(diag2)))
        if not unsupported2 or _rem() < 1.0:
            msg = _sanitize_error_text(diag2 or ("agy exited with code %s" % rc2))
            return {"ok": False, "error": msg, "gemini": None, "claude": None}

        # 3) Legacy fallback on pre-1.5 agy without `usage` subcommand
        cmd_legacy = [exe, "--model", "gemini-4-neon", "--effort", "low", "-p", "/usage"]
        rc3, out3, err3 = _run_agy_cmd(cmd_legacy, max(0.5, _rem()), child_env, runner=runner)
        if rc3 != 0:
            msg = _sanitize_error_text((err3 or out3 or ("agy exited with code %s" % rc3)))
            return {"ok": False, "error": msg, "gemini": None, "claude": None}
        return parse_agy_usage_output(out3)
    except Exception as exc:
        return {"ok": False, "error": _sanitize_error_text(exc), "gemini": None, "claude": None}


def _build_sqlite_ro_uri(path):
    """Build a properly percent-encoded file:// URI with ?mode=ro (safe for `#`, `?`, spaces)."""
    return pathlib.Path(os.path.realpath(path)).as_uri() + "?mode=ro"


def _open_sqlite_ro(path):
    return sqlite3.connect(_build_sqlite_ro_uri(path), uri=True, timeout=5.0)


def _empty_codex_result(err, gateway_mode="local_cockpit"):
    return {
        "ok": False,
        "error": _sanitize_error_text(err),
        "pool_count": 0,
        "pool_inventory_available": False,
        "quota_data_available": False,
        "usage_data_available": False,
        "authentication_status": "unknown",
        "gateway_mode": gateway_mode,
        "plus": {"count": 0, "5h_sum": None, "weekly_sum": None, "sampled": 0},
        "team": {"count": 0, "5h_sum": None, "weekly_sum": None, "sampled": 0},
        "api_key": {"count": 0, "5h_sum": None, "weekly_sum": None, "sampled": 0},
        "other": {"count": 0, "5h_sum": None, "weekly_sum": None, "sampled": 0},
        "accounts": [],
    }


def _detect_codex_gateway_info(env_src):
    try:
        gw = v2_mod.resolve_codex_gateway_config(v2_mod.DEFAULT_POLICY, env=env_src)
        ht = gw.get("host_trust")
        if ht == "rfc1918_lan":
            mode = "remote_lan"
        elif ht == "remote_opt_in":
            mode = "remote"
        elif ht == "untrusted":
            mode = "untrusted"
        else:
            mode = "local_cockpit"
        return mode, gw
    except ValueError:
        return "invalid", None
    except Exception:
        return "invalid", None


def _detect_codex_gateway_mode(env_src):
    mode, _gw = _detect_codex_gateway_info(env_src)
    return mode


def _collect_orca_native_codex_accounts(env_src, timeout=5.0):
    """Query Orca CLI for managed native Codex OAuth accounts (read-only, fail-open, test-isolated)."""
    test_mode = str(env_src.get("MMM_TEST_MODE") or "").strip().lower() in ("1", "true", "yes", "on")
    if test_mode and not str(env_src.get("MMM_ORCA_BIN") or "").strip():
        return None
    try:
        orca_bin = orca_mod.find_orca_bin(env=env_src)
        if not orca_bin:
            return None
        payload = orca_mod._run_orca_json(
            orca_bin,
            ["account", "list", "--agent", "codex", "--json"],
            env_src,
            timeout=timeout,
        )
        if not isinstance(payload, dict) or payload.get("ok") is not True:
            return None
        res = payload.get("result")
        if not isinstance(res, dict):
            return None
        raw_accs = res.get("accounts")
        if not isinstance(raw_accs, list) or not raw_accs:
            return None
        active_id = res.get("activeAccountId")
        plus = {"count": 0, "5h_sum": None, "weekly_sum": None, "sampled": 0}
        team = {"count": 0, "5h_sum": None, "weekly_sum": None, "sampled": 0}
        api_key = {"count": 0, "5h_sum": None, "weekly_sum": None, "sampled": 0}
        other = {"count": 0, "5h_sum": None, "weekly_sum": None, "sampled": 0}
        accounts = []
        for item in raw_accs:
            if not isinstance(item, dict):
                continue
            aid = str(item.get("id") or "")
            label = str(item.get("workspaceLabel") or "OAuth").strip() or "OAuth"
            pl_low = label.lower()
            if "team" in pl_low:
                bucket = team
            elif "plus" in pl_low:
                bucket = plus
            else:
                bucket = other
            bucket["count"] += 1
            accounts.append({
                "account": mask_email(item.get("email") or aid),
                "plan": label,
                "active": bool(active_id and aid and aid == active_id),
                "5h_remaining_pct": None,
                "weekly_remaining_pct": None,
                "observed_at": None,
                "requests": None,
                "total_tokens": None,
            })
        if not accounts:
            return None
        accounts.sort(key=lambda a: (
            0 if a.get("active") else 1,
            0 if "team" in a["plan"].lower() else (1 if "plus" in a["plan"].lower() else 2),
            a["account"],
        ))
        return {
            "ok": True,
            "pool_count": len(accounts),
            "pool_inventory_available": True,
            "quota_data_available": False,
            "usage_data_available": False,
            "authentication_status": "oauth_configured",
            "gateway_mode": "orca_native_oauth",
            "plus": plus,
            "team": team,
            "api_key": api_key,
            "other": other,
            "latest_observed_at": None,
            "accounts": accounts,
            "note": "当前走 Orca 原生 Codex OAuth（托管 %d 个官方账号，百分比额度请在 Orca 界面查看）" % len(accounts),
        }
    except Exception:
        return None


def collect_codex_pool(cockpit_dir=None, env=None):
    """Collect Codex/GPT account inventory & quotas from Orca native OAuth or Cockpit Tools local caches."""
    env_src = os.environ if env is None else env
    gateway_mode, gw_cfg = _detect_codex_gateway_info(env_src)
    # When no explicit Cockpit dir or gateway override is configured and config.toml is on native OpenAI OAuth,
    # report Orca managed Codex accounts (or local ~/.codex/auth.json OAuth) cleanly instead of Cockpit errors.
    if (
        cockpit_dir is None
        and not str(env_src.get("MMM_COCKPIT_DIR") or "").strip()
        and not str(env_src.get("MMM_CODEX_BASE_URL") or "").strip()
        and not str(env_src.get("MMM_CODEX_API_KEY") or "").strip()
        and not v2_mod._is_valid_codex_bearer_token(env_src.get("OPENAI_API_KEY"))
    ):
        _snap, native_oauth_eligible = v2_mod._inspect_codex_config_toml_once(env=env_src)
        if native_oauth_eligible:
            orca_res = _collect_orca_native_codex_accounts(env_src)
            if orca_res is not None:
                return orca_res
            has_oauth, _oauth_p = v2_mod.has_codex_native_oauth_auth(env=env_src)
            if has_oauth:
                return {
                    "ok": True,
                    "pool_count": 1,
                    "pool_inventory_available": False,
                    "quota_data_available": False,
                    "usage_data_available": False,
                    "authentication_status": "oauth_configured",
                    "gateway_mode": "codex_native_oauth",
                    "plus": {"count": 0, "5h_sum": None, "weekly_sum": None, "sampled": 0},
                    "team": {"count": 0, "5h_sum": None, "weekly_sum": None, "sampled": 0},
                    "api_key": {"count": 0, "5h_sum": None, "weekly_sum": None, "sampled": 0},
                    "other": {"count": 1, "5h_sum": None, "weekly_sum": None, "sampled": 0},
                    "latest_observed_at": None,
                    "accounts": [],
                    "note": "当前走原生 Codex OAuth（~/.codex/auth.json），无本地 Cockpit 百分比采样",
                }
    try:
        base = cockpit_dir or env_src.get("MMM_COCKPIT_DIR") or os.path.expanduser("~/.antigravity_cockpit")
        base = os.path.expanduser(str(base))
        if not os.path.isdir(base):
            return _empty_codex_result("Cockpit Tools data directory not found", gateway_mode=gateway_mode)

        la_path = os.path.join(base, "codex_local_access.json")
        if not os.path.isfile(la_path):
            return _empty_codex_result("codex_local_access.json not found in Cockpit directory", gateway_mode=gateway_mode)

        with open(la_path, encoding="utf-8") as fh:
            la_data = json.load(fh)
        if not isinstance(la_data, dict):
            return _empty_codex_result("invalid codex_local_access.json root", gateway_mode=gateway_mode)
        raw_ids = la_data.get("accountIds")
        la_port = la_data.get("port")
        # Immediately extract only accountIds and port, discarding the loaded dict (which may hold apiKey).
        if not isinstance(raw_ids, list):
            del la_data
            return _empty_codex_result("invalid codex_local_access.json: accountIds must be a list", gateway_mode=gateway_mode)
        pool_ids = []
        pool_set = set()
        for x in raw_ids:
            if not x:
                continue
            sx = str(x)
            if sx not in pool_set:
                pool_set.add(sx)
                pool_ids.append(sx)
        del la_data

        # WS2: External / proxy loopback port honesty (strict predicate: genuine empty raw_ids, real int ports 1..65535,
        # explicit loopback source in config.toml or MMM_CODEX_BASE_URL, active_port != la_port).
        active_port = None
        if isinstance(gw_cfg, dict):
            cdest = gw_cfg.get("canonical_destination")
            if isinstance(cdest, (tuple, list)) and len(cdest) >= 3:
                active_port = cdest[2]
        external_proxy = (
            gateway_mode == "local_cockpit"
            and isinstance(gw_cfg, dict)
            and gw_cfg.get("host_trust") == "loopback"
            and raw_ids == []
            and not pool_ids
            and _is_real_int(la_port)
            and _is_real_int(active_port)
            and 1 <= la_port <= 65535
            and 1 <= active_port <= 65535
            and active_port != la_port
            and gw_cfg.get("base_url_source") in ("env:MMM_CODEX_BASE_URL", "codex_config_toml")
        )
        if external_proxy:
            return {
                "ok": True,
                "pool_count": 0,
                "pool_inventory_available": False,
                "quota_data_available": False,
                "usage_data_available": False,
                "authentication_status": "unknown",
                "gateway_mode": "external_proxy",
                "active_gateway_port": active_port,
                "local_cockpit_port": la_port,
                "plus": {"count": 0, "5h_sum": None, "weekly_sum": None, "sampled": 0},
                "team": {"count": 0, "5h_sum": None, "weekly_sum": None, "sampled": 0},
                "api_key": {"count": 0, "5h_sum": None, "weekly_sum": None, "sampled": 0},
                "other": {"count": 0, "5h_sum": None, "weekly_sum": None, "sampled": 0},
                "latest_observed_at": None,
                "accounts": [],
                "note": "当前走代理端口 :%d，本地 :%d 号池未启用活跃账号" % (active_port, la_port),
            }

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
        api_key = {"count": 0, "5h_sum": None, "weekly_sum": None, "sampled": 0}
        other = {"count": 0, "5h_sum": None, "weekly_sum": None, "sampled": 0}
        accounts = []
        total_sampled = 0
        usage_available = False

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
            if reqs is not None or toks is not None:
                usage_available = True

            pl_low = plan.lower()
            if pl_low in ("api_key", "apikey") or (pl_low == "unknown" and aid.lower().startswith("codex_apikey")):
                bucket = api_key
                if pl_low == "unknown":
                    plan = "API_KEY"
            elif "team" in pl_low:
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

        accounts.sort(key=lambda a: (
            0 if "plus" in a["plan"].lower() else (1 if "team" in a["plan"].lower() else 2),
            -(a["5h_remaining_pct"] if isinstance(a.get("5h_remaining_pct"), (int, float)) else -1),
        ))
        pool_inventory_available = len(accounts) > 0
        quota_available = bool(quota_db_readable and total_sampled > 0)
        is_api_key_only = bool(pool_inventory_available and api_key["count"] == len(accounts))
        ok_flag = bool(quota_available or is_api_key_only)
        out = {
            "ok": ok_flag,
            "pool_count": len(accounts),
            "pool_inventory_available": pool_inventory_available,
            "quota_data_available": quota_available,
            "usage_data_available": usage_available,
            "authentication_status": "unknown",
            "gateway_mode": gateway_mode,
            "plus": plus,
            "team": team,
            "api_key": api_key,
            "other": other,
            "latest_observed_at": latest_obs,
            "accounts": accounts,
        }
        if not ok_flag:
            out["error"] = "Cockpit quota history database missing or contains no samples for active pool accounts"
        elif is_api_key_only and not quota_available:
            out["note"] = "当前号池为 API_KEY 模式（无 Plus/Team 百分比额度采样；认证状态未在线探测）"
        return out
    except Exception as exc:
        return _empty_codex_result(exc, gateway_mode=gateway_mode)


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
    deadline = time.monotonic() + max(0.5, float(timeout))
    max_bytes = 16 * 1024 * 1024
    with opener.open(req, timeout=max(0.5, deadline - time.monotonic())) as resp:
        raw_fp = getattr(resp, "fp", None)
        raw_sock = getattr(getattr(raw_fp, "raw", None), "_sock", None)
        chunks = []
        total = 0
        while True:
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError("sub2api HTTP response read timed out")
            if raw_sock is not None and hasattr(raw_sock, "settimeout"):
                try:
                    raw_sock.settimeout(max(0.05, rem))
                except Exception:
                    pass
            try:
                chunk = resp.read(min(65536, max_bytes - total + 1))
            except TypeError:
                chunk = resp.read()
                if time.monotonic() > deadline:
                    raise TimeoutError("sub2api HTTP response read timed out")
                if chunk:
                    if len(chunk) > max_bytes - total:
                        raise ValueError("sub2api HTTP response exceeded maximum size limit")
                    total += len(chunk)
                    chunks.append(chunk)
                break
            if time.monotonic() > deadline:
                raise TimeoutError("sub2api HTTP response read timed out")
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValueError("sub2api HTTP response exceeded maximum size limit")
            chunks.append(chunk)
        return json.loads(b"".join(chunks).decode("utf-8", errors="replace"))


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
    raw_bsnap = ex.get("grok_billing_snapshot")
    if not isinstance(raw_bsnap, dict):
        raw_bsnap = ex.get("billing_snapshot")
    bsnap = raw_bsnap if isinstance(raw_bsnap, dict) else {}
    usnap = ex.get("grok_usage_snapshot") if isinstance(ex.get("grok_usage_snapshot"), dict) else {}

    status = str(item.get("status") or "").strip().lower()
    schedulable = item.get("schedulable", True)
    rl_reset = item.get("rate_limit_reset_at") or ex.get("rate_limit_reset_at")
    temp_until = item.get("temp_unschedulable_until") or ex.get("temp_unschedulable_until")
    overload_until = item.get("overload_until") or ex.get("overload_until")

    rl_ts = _parse_iso_ts(rl_reset)
    temp_ts = _parse_iso_ts(temp_until)
    ov_ts = _parse_iso_ts(overload_until)

    # Require usage_percent and period_end from the SAME authoritative snapshot source to avoid
    # combining stale top-level values with newer billing period timestamps.
    auth_src = None
    for src in (bsnap, ex, item):
        if not isinstance(src, dict):
            continue
        if src.get("usage_percent") is not None or src.get("period_end") is not None:
            auth_src = src
            break

    used_pct = auth_src.get("usage_percent") if auth_src is not None else None
    period_end = auth_src.get("period_end") if auth_src is not None else None
    p_ts = _parse_iso_ts(period_end)
    weekly_period_expired = bool(p_ts is not None and p_ts <= now_epoch)

    fetched_raw = bsnap.get("fetched_at") or bsnap.get("updated_at")
    fetched_ts = _parse_iso_ts(fetched_raw)
    billing_snapshot_stale = bool(fetched_ts is not None and (now_epoch - fetched_ts) > 86400.0)

    weekly_rem = None
    used_f = _to_finite_float(used_pct)
    if used_f is not None and not weekly_period_expired:
        weekly_rem = max(0, min(100, 100 - used_f))
        if isinstance(weekly_rem, float) and weekly_rem.is_integer():
            weekly_rem = int(weekly_rem)

    exhausted_confirmed = bool(
        auth_src is not None
        and used_f is not None
        and (100.0 - used_f) <= 0.0
        and p_ts is not None
        and p_ts > now_epoch
    )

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
        or ex.get("plan")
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
        "weekly_exhausted": bool(exhausted_confirmed),
        "weekly_remaining_pct": weekly_rem,
        "weekly_reset": None if weekly_period_expired else period_end,
        "weekly_period_expired": weekly_period_expired,
        "expired_period_end": period_end if weekly_period_expired else None,
        "billing_snapshot_stale": billing_snapshot_stale,
        "billing_fetched_at": fetched_raw,
        "monthly_used_usd": monthly_used,
        "rate_limit_reset_at": rl_reset if (rl_ts is not None and rl_ts > now_epoch) else None,
        "temp_unschedulable_until": temp_until if (temp_ts is not None and temp_ts > now_epoch) else None,
        "overload_until": overload_until if (ov_ts is not None and ov_ts > now_epoch) else None,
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
        deadline = time.monotonic() + max(1.0, float(timeout))
        while page <= max_pages:
            rem = deadline - time.monotonic()
            if rem <= 0:
                return _empty_grok_result("sub2api Grok pool pagination timed out", truncated=(page > 1))
            url = "%s/api/v1/admin/accounts?page=%d&page_size=100&platform=grok" % (eff_origin.rstrip("/"), page)
            payload = fetcher(url, headers, max(0.5, rem))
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


def collect_all_quotas(agy_bin=None, skip_agy=False, timeout=45, env=None):
    """Collect unified quota report across Gemini, Claude, Codex pool, and Grok pool concurrently."""
    env_src = os.environ if env is None else env
    allow_reg = not any(str(k).lower() == "mmm_no_win_reg_key" and str(v or "").strip() for k, v in env_src.items())
    eff_timeout = max(3.0, float(timeout))
    deadline = time.monotonic() + eff_timeout

    def _run_agy():
        if skip_agy:
            return {"ok": False, "skipped": True, "error": "skipped (--no-agy)", "gemini": None, "claude": None}
        try:
            rem = max(1.0, deadline - time.monotonic())
            return collect_agy_quota(agy_bin=agy_bin, timeout=rem, env=env_src)
        except Exception as exc:
            return {"ok": False, "error": _sanitize_error_text(exc), "gemini": None, "claude": None}

    def _run_codex():
        try:
            return collect_codex_pool(env=env_src)
        except Exception as exc:
            return _empty_codex_result(exc, gateway_mode=_detect_codex_gateway_mode(env_src))

    def _run_grok():
        try:
            rem = min(max(1.0, deadline - time.monotonic()), 15.0)
            return collect_grok_pool(env=env_src, allow_win_registry=allow_reg, timeout=rem)
        except Exception as exc:
            return _empty_grok_result(exc)

    pool = concurrent.futures.ThreadPoolExecutor(max_workers=3)
    try:
        f_agy = pool.submit(_run_agy)
        f_codex = pool.submit(_run_codex)
        f_grok = pool.submit(_run_grok)

        def _wait_future(fut, fallback_fn):
            rem = max(0.05, deadline - time.monotonic())
            try:
                return fut.result(timeout=rem)
            except concurrent.futures.TimeoutError:
                return fallback_fn("quota collector timed out after %.1fs" % eff_timeout)
            except Exception as exc:
                return fallback_fn(_sanitize_error_text(exc))

        codex_gw_mode = _detect_codex_gateway_mode(env_src)
        agy_res = _wait_future(f_agy, lambda msg: {"ok": False, "error": msg, "gemini": None, "claude": None})
        codex_res = _wait_future(f_codex, lambda msg: _empty_codex_result(msg, gateway_mode=codex_gw_mode))
        grok_res = _wait_future(f_grok, _empty_grok_result)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    return {
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "agy": agy_res,
        "codex_pool": codex_res,
        "grok_pool": grok_res,
    }


def _fmt_agy_window(bucket, prefix, label):
    if not isinstance(bucket, dict):
        return "%s 未知" % label
    if bucket.get("%s_status" % prefix) == "disabled":
        return "%s 已停用" % label
    pct = bucket.get("%s_remaining_pct" % prefix)
    if pct is None:
        return "%s 未知" % label
    return "%s 剩余 %s%%（重置 %s）" % (label, pct, _fmt_local_time(bucket.get("%s_reset" % prefix)))


def _fmt_tokens_human(toks):
    if not isinstance(toks, (int, float)) or isinstance(toks, bool) or toks < 0:
        return None
    val = float(toks)
    if val >= 1e9:
        return "%.2fB" % (val / 1e9)
    if val >= 1e6:
        return "%.1fM" % (val / 1e6)
    if val >= 1e3:
        return "%.1fK" % (val / 1e3)
    return str(int(val))


def format_quota_report(report):
    """Render a concise, plain-Chinese summary table for all four model families."""
    lines = ["=== 多模型四家额度与号池状态（%s）===" % (report.get("generated_at") or "-"), ""]

    agy = report.get("agy") or {}
    lines.append("1. Gemini 4 & Claude 5.5（agy）")
    if agy.get("ok"):
        g = agy.get("gemini") or {}
        c = agy.get("claude") or {}
        lines.append(
            "   - Gemini 4   : %s | %s"
            % (_fmt_agy_window(g, "5h", "5h"), _fmt_agy_window(g, "weekly", "本周"))
        )
        c_wk = c.get("weekly_remaining_pct")
        c_hint = " [已触及 30% 保护线]" if isinstance(c_wk, (int, float)) and c_wk < 30 else ""
        lines.append(
            "   - Claude 5.5 : %s | %s%s"
            % (_fmt_agy_window(c, "5h", "5h"), _fmt_agy_window(c, "weekly", "本周"), c_hint)
        )
    else:
        lines.append("   - 状态：%s" % (agy.get("error") or "不可用"))
    lines.append("")

    cp = report.get("codex_pool") or {}
    cp_mode = cp.get("gateway_mode")
    if cp_mode == "orca_native_oauth":
        lines.append("2. Codex / GPT 账号（Orca 原生 OAuth 托管）")
    elif cp_mode == "codex_native_oauth":
        lines.append("2. Codex / GPT 账号（原生 Codex OAuth）")
    else:
        lines.append("2. Codex / GPT 号池（Cockpit Tools 本地采样库）")
    if cp.get("ok"):
        if cp_mode == "external_proxy":
            lines.append("   - 模式：外部/本地代理网关（external_proxy）")
            if cp.get("note"):
                lines.append("   - 说明：%s" % cp["note"])
        elif cp_mode in ("orca_native_oauth", "codex_native_oauth"):
            pl = cp.get("plus") or {}
            tm = cp.get("team") or {}
            ot = cp.get("other") or {}
            if cp_mode == "orca_native_oauth":
                summary = ["Orca 托管 %d 个官方 OAuth 账号" % cp.get("pool_count", 0)]
                if tm.get("count", 0):
                    summary.append("TEAM(%d)" % tm["count"])
                if pl.get("count", 0):
                    summary.append("PLUS(%d)" % pl["count"])
                if ot.get("count", 0):
                    summary.append("其他(%d)" % ot["count"])
                lines.append("   - " + " | ".join(summary))
            if cp.get("note"):
                lines.append("   - 说明：%s" % cp["note"])
            for a in (cp.get("accounts") or []):
                act_mark = "  [当前激活]" if a.get("active") else ""
                lines.append("     • %-22s [%-15s]%s" % (a["account"], a["plan"], act_mark))
        else:
            pl = cp.get("plus") or {}
            tm = cp.get("team") or {}
            ak = cp.get("api_key") or {}
            parts = ["在池合计 %d 个账号" % cp.get("pool_count", 0)]
            if pl.get("count", 0) or (not ak.get("count", 0)):
                pl_5h = ("%s%%" % pl["5h_sum"]) if pl.get("5h_sum") is not None else "未知"
                pl_wk = ("%s%%" % pl["weekly_sum"]) if pl.get("weekly_sum") is not None else "未知"
                parts.append("PLUS(%d): 5h合计 %s / 周合计 %s" % (pl.get("count", 0), pl_5h, pl_wk))
            if tm.get("count", 0) or (not ak.get("count", 0)):
                tm_5h = ("%s%%" % tm["5h_sum"]) if tm.get("5h_sum") is not None else "未知"
                tm_wk = ("%s%%" % tm["weekly_sum"]) if tm.get("weekly_sum") is not None else "未知"
                parts.append("TEAM(%d): 5h合计 %s / 周合计 %s" % (tm.get("count", 0), tm_5h, tm_wk))
            if ak.get("count", 0):
                parts.append("API_KEY(%d): 百分比额度无采样(认证未探测)" % ak.get("count", 0))
            if cp.get("latest_observed_at"):
                parts.append("最近采样 %s" % _fmt_local_time(cp.get("latest_observed_at")))
            lines.append("   - " + " | ".join(parts))
            if cp.get("gateway_mode") in ("remote_lan", "remote"):
                lines.append("   - 提示：当前 Codex 指向非本机网关（%s），本地 Cockpit 采样库仅反映本机缓存" % cp.get("gateway_mode"))
            elif cp.get("gateway_mode") in ("untrusted", "invalid"):
                lines.append("   - 警告：当前 Codex 网关配置不可信或非法（gateway_mode=%s），派工将被安全拦截" % cp.get("gateway_mode"))
            if cp.get("note"):
                lines.append("   - 说明：%s" % cp["note"])
            for a in (cp.get("accounts") or []):
                h5 = "%s%%" % a["5h_remaining_pct"] if a.get("5h_remaining_pct") is not None else "-"
                wk = "%s%%" % a["weekly_remaining_pct"] if a.get("weekly_remaining_pct") is not None else "-"
                req = a.get("requests") if a.get("requests") is not None else "-"
                tok_s = _fmt_tokens_human(a.get("total_tokens"))
                tok_part = ("  tokens=%s" % tok_s) if tok_s else ""
                lines.append("     • %-20s [%-7s]  5h=%-4s  周=%-4s  累计请求=%s%s" % (a["account"], a["plan"], h5, wk, req, tok_part))
    else:
        lines.append("   - 状态：%s" % (cp.get("error") or "不可用"))
        if cp.get("gateway_mode") in ("untrusted", "invalid"):
            lines.append("   - 警告：当前 Codex 网关配置不可信或非法（gateway_mode=%s），派工将被安全拦截" % cp.get("gateway_mode"))
    lines.append("")

    gp = report.get("grok_pool") or {}
    lines.append("3. Grok 号池（sub2api 管理员视图）")
    if gp.get("ok"):
        lines.append(
            "   - 共 %d 个账号 | 可用 %d | 限流冷却 %d | 不可用 %d"
            % (gp.get("total", 0), gp.get("available_count", 0), gp.get("rate_limited_count", 0), gp.get("unavailable_count", 0))
        )
        stale_accs = [a for a in (gp.get("accounts") or []) if a.get("billing_snapshot_stale")]
        if stale_accs:
            sample_ft = next((a.get("billing_fetched_at") for a in stale_accs if a.get("billing_fetched_at")), None)
            lines.append("   - 提示：账单快照已超过 24h 未刷新（最后更新 %s），过期周期百分比已抑制" % _fmt_local_time(sample_ft))
        state_zh = {"available": "可用", "rate_limited": "限流冷却", "temp_paused": "暂停", "unavailable": "不可用", "exhausted": "额度耗尽"}
        for a in (gp.get("accounts") or []):
            if a.get("weekly_period_expired"):
                wk_s = "已过期"
            elif a.get("weekly_remaining_pct") is not None:
                wk_s = "%s%%" % a["weekly_remaining_pct"]
            else:
                wk_s = "-"
            extra_parts = []
            if a.get("rate_limit_reset_at"):
                extra_parts.append("解封 %s" % _fmt_local_time(a["rate_limit_reset_at"]))
            if a.get("overload_until"):
                extra_parts.append("过载冷却至 %s" % _fmt_local_time(a["overload_until"]))
            if a.get("temp_unschedulable_until"):
                extra_parts.append("暂停至 %s" % _fmt_local_time(a["temp_unschedulable_until"]))
            if a.get("weekly_reset") and not a.get("weekly_period_expired"):
                extra_parts.append("周重置 %s" % _fmt_local_time(a["weekly_reset"]))
            elif a.get("weekly_period_expired"):
                extra_parts.append("账期已过期/待刷新")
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
                    if acc.get("state") == "unavailable":
                        continue
                    blockers = []
                    for key in ("rate_limit_reset_at", "temp_unschedulable_until", "overload_until"):
                        ts = _parse_iso_ts(acc.get(key))
                        if ts is not None:
                            blockers.append(ts)
                    if acc.get("weekly_exhausted") is True or acc.get("state") == "exhausted":
                        wk_ts = _parse_iso_ts(acc.get("weekly_reset"))
                        if wk_ts is not None:
                            blockers.append(wk_ts)
                    if blockers:
                        acct_unblock = max(blockers)
                        if earliest_ts is None or acct_unblock < earliest_ts:
                            earliest_ts = acct_unblock
            if earliest_ts is not None:
                details.append("预计最早解封 %s" % _fmt_local_time(earliest_ts))
            suffix = ("（%s）" % "，".join(details)) if details else ""
            return "Grok 号池当前可用 %d/%d%s" % (avail, total, suffix)

        if pool_res.get("gateway_mode") in ("external_proxy", "orca_native_oauth", "codex_native_oauth"):
            return str(pool_res.get("note") or "")
        pool_count = pool_res.get("pool_count")
        if not _is_real_int(pool_count) or pool_count < 0:
            return ""
        parts = []
        for key, label in (("plus", "PLUS"), ("team", "TEAM"), ("api_key", "API_KEY")):
            sub = pool_res.get(key)
            if isinstance(sub, dict) and _is_real_int(sub.get("count")) and sub["count"] > 0:
                s5 = sub.get("5h_sum")
                if isinstance(s5, (int, float)) and not isinstance(s5, bool):
                    parts.append("%s %d（5h 合计 %s%%）" % (label, sub["count"], int(s5) if float(s5).is_integer() else s5))
                elif key == "api_key":
                    parts.append("API_KEY %d（无百分比采样）" % sub["count"])
                else:
                    parts.append("%s %d" % (label, sub["count"]))
        suffix = ("（%s）" % "，".join(parts)) if parts else ""
        return "GPT 号池当前在池 %d 个账号%s" % (pool_count, suffix)
    except Exception:
        return ""
