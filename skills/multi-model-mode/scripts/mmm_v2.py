# -*- coding: utf-8 -*-
"""multi-model-mode v2.2 core helpers (policy, stream parsing, guard, snapshot, budget)."""
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import threading
import time

SCHEMA_VERSION = 2

DEFAULT_POLICY = {
    "schema_version": 2,
    "priority": ["gemini", "gpt", "grok", "claude"],
    "families": {
        "gemini": {"runner": "agy", "primary": "gemini-4-neon", "fallbacks": ["gemini-4-carbon", "gemini-4-argon"], "high_risk_reviewers": ["gemini-4-neon", "gemini-4-carbon", "gemini-4-argon"], "default_effort": {"writer": "high", "reviewer": "high", "arbitrator": "high"}},
        "gpt": {"runner": "pi", "providers": ["codex-pool", "sub2api-codex"], "primary": "gpt-6.2-sol", "security_reviewer": "gpt-6.2-astra", "fallbacks": ["gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.1-terra"], "high_risk_reviewers": ["gpt-6.2-astra", "gpt-6-astra"], "default_effort": {"writer": "high", "test-writer": "medium", "reviewer": "high", "arbitrator": "high"}},
        "grok": {"runner": "pi", "providers": ["grok-pool", "sub2api-grok"], "primary": "grok-4.7", "fallbacks": ["grok-4.7", "grok-4.6"], "high_risk_reviewers": [], "default_effort": {"test-writer": "medium", "reviewer": "high", "writer": "high", "arbitrator": "high"}},
        "claude": {"runner": "agy", "primary": "claude-sonnet-5-5", "arbitrator": "claude-opus-5-5", "fallbacks": ["claude-opus-5-5", "claude-sonnet-5-5"], "high_risk_reviewers": ["claude-opus-5-5"], "default_effort": {"writer": "high", "reviewer": "high", "arbitrator": "high"}},
    },
    "routing": {
        "arbitrator_priority": ["claude-opus-5-5", "gpt-6.2-astra", "gemini-4-neon", "grok-4.7"],
        "windows_high_risk_isolated_reviewers": ["gpt-6.2-astra", "grok-4.7"],
    },
    "watchdog_defaults": {
        "minutes": 30,
        "idle_minutes": 10,
        "max_think_minutes_by_role": {"test-writer": 6, "writer": 8, "reviewer": 10, "grok-reviewer": 10, "arbitrator": 10},
    },
    "round_caps": {
        "effective_repair_max": 5,
        "bare_commit_warn": 5,
        "bare_commit_max": 8,
        "consec_review_fail_arbitrate": 2,
        "cum_review_fail_stop": 3,
        "override_once_bonus": 2,
    },
}

NO_CREDITS_RE = re.compile(
    r"(?:no credits remaining|insufficient_quota|out of credits|add credits to continue|billing[_ ]hard[_ ]limit)",
    re.I,
)
RATE_LIMIT_RE = re.compile(
    r"(?:RESOURCE_EXHAUSTED|Individual quota reached|quota[ _]exceeded|usage[ _]limit|rate[ _]limit|"
    r"HTTP[/ ]1\.[01][\" ]+429|status[=: ]+429|error[=: ]+429|\"error_code\"\s*:\s*429|\(code 429\))",
    re.I,
)
NETWORK_ERR_RE = re.compile(
    r"(?:Connection error|ECONNRESET|ECONNREFUSED|ETIMEDOUT|ENOTFOUND|TLS handshake timeout|"
    r"network issue connecting|socket hang up|unexpected EOF|fetch failed|streamGenerateContent.*timeout)",
    re.I,
)
AGY_ERR_RE = re.compile(r"AGY_ERROR\s*:\s*(\{.*\})")
AGY_DEGRADED_RE = re.compile(
    r"(?:warning:\s*--mode plan has no effect|terminal sandbox is not available)",
    re.I,
)
FILE_LINE_RE = re.compile(r"[A-Za-z0-9_.\-/\\]+\.[A-Za-z0-9_]+:\d+")
INVARIANT_HINT_RE = re.compile(
    r"(?:invariant|不变量|契约|contract|must\s+|应保证|必须|违反|violat|safety|安全|幂等|原子|回滚|锁|leak|double|重复|越界|权限|隐私|BLOCKING|P0|P1)",
    re.I,
)
IMPACT_HINT_RE = re.compile(
    r"(?:impact|影响|后果|导致|造成|允许|丢失|泄露|重复|跳过|绕过|阻塞|卡死|损坏|错误|persist|corrupt|lose|allow|bypass|wrong|charge|consume|stall|block)",
    re.I,
)
REVIEW_FAIL_RE = re.compile(
    r"^\s*(?:[#>*`\-\s]*)(?:VERDICT\s*:\s*FAIL|结论\s*[：:]\s*(?:不通过|未通过|FAIL|REJECT))\s*[`*]*\s*$",
    re.I | re.M,
)
REVIEW_INVALID_RE = re.compile(
    r"^\s*(?:[#>*`\-\s]*)(?:VERDICT\s*:\s*INVALID|结论\s*[：:]\s*(?:无效|INVALID))\s*[`*]*\s*$",
    re.I | re.M,
)
REVIEW_PASS_RE = re.compile(
    r"^\s*(?:[#>*`\-\s]*)(?:VERDICT\s*:\s*PASS|结论\s*[：:]\s*(?:通过|PASS|APPROVE))\s*[`*]*\s*$",
    re.I | re.M,
)
ARBITRATION_RE = re.compile(r"(?:^|\n)\s*(?:#+\s*)?(?:ARBITRATION\s*:|仲裁结论\s*[：:])", re.I)

RO_TOOLS_PI = frozenset({"read", "grep", "find", "ls"})
RO_TOOLS_AGY = frozenset({
    "read_file", "view_file", "grep_search", "find_by_name", "list_dir",
    "read", "grep", "find", "ls",
})

MULTI_STACK_RED_RE = re.compile(
    r"(?:==+\s*FAILURES\s*==+|FAILED\s+\S+::|\b\d+\s+failed\b|FAIL\s+\S+\.(?:test|spec)\.|"
    r"AssertionError|Tests run:\s*\d+,\s*Failures:\s*[1-9]\d*|--- FAIL:\s+\S+|"
    r"test result:\s*FAILED|Tests:\s+\d+\s+failed|FAIL:\s+\S+)",
    re.M,
)


def load_policy(here_dir):
    p = os.path.join(os.path.dirname(os.path.realpath(here_dir)), "config", "models-policy.json")
    cfg = json.loads(json.dumps(DEFAULT_POLICY))
    if os.path.isfile(p):
        try:
            user = json.load(open(p, encoding="utf-8"))
            if isinstance(user, dict):
                for k, v in user.items():
                    if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                        cfg[k].update(v)
                    else:
                        cfg[k] = v
        except Exception:
            pass
    return cfg


def guard_ts_path(here_dir):
    return os.path.realpath(os.path.join(os.path.realpath(here_dir), "pi_ro_guard.ts"))


def file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def new_run_id():
    return "%s-%s" % (time.strftime("%Y%m%d%H%M%S"), secrets.token_hex(6))


def new_nonce():
    return secrets.token_hex(12)


def default_effort_for(policy, model_family_name, role):
    fam_cfg = (policy.get("families") or {}).get(model_family_name) or {}
    eff_map = fam_cfg.get("default_effort") or {}
    return eff_map.get(role) or "high"


def default_think_minutes(policy, role):
    wd = policy.get("watchdog_defaults") or {}
    by_role = wd.get("max_think_minutes_by_role") or {}
    return float(by_role.get(role, 10))


def classify_error_text(text):
    """Return (reason, subtype, exit_code) or (None, None, 0)."""
    if not text:
        return None, None, 0
    if NO_CREDITS_RE.search(text):
        return "quota", "no_credits", 4
    if RATE_LIMIT_RE.search(text):
        return "quota", "rate_limit", 4
    if NETWORK_ERR_RE.search(text):
        return "network", "connection", 8
    return None, None, 0


def parse_pi_jsonl_file(jsonl_path, out_path, write_out=True):
    """Parse pi --mode json output (stdout/combined log) strictly.
    Returns dict: final_status, reason, error_subtype, error_message, last_text,
                  tool_calls, guard_canary_line.
    """
    last_text = ""
    err_reason = None
    err_subtype = None
    err_msg = None
    saw_error = False
    tool_calls = []
    raw_tail_lines = []

    if os.path.isfile(jsonl_path):
        with open(jsonl_path, encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                line = raw.strip()
                if not line:
                    continue
                raw_tail_lines.append(line)
                if len(raw_tail_lines) > 80:
                    raw_tail_lines.pop(0)
                if not line.startswith("{"):
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                if not isinstance(obj, dict):
                    continue
                ev_type = obj.get("type")
                if ev_type == "tool_execution_start":
                    tool_calls.append((str(obj.get("toolName") or ""), obj.get("args") or {}))
                # Extract assistant text
                msg = obj.get("message")
                if isinstance(msg, dict) and msg.get("role") == "assistant":
                    parts = [
                        c.get("text", "")
                        for c in (msg.get("content") or [])
                        if isinstance(c, dict) and c.get("type") == "text"
                    ]
                    joined = "\n".join(p for p in parts if p).strip()
                    if joined:
                        last_text = joined
                    if msg.get("stopReason") == "error":
                        saw_error = True
                        err_msg = str(msg.get("errorMessage") or err_msg or "assistant error")
                # Check agent_end
                if ev_type == "agent_end":
                    if obj.get("stopReason") == "error":
                        saw_error = True
                        err_msg = str(obj.get("errorMessage") or err_msg or "agent_end error")
                    msgs = obj.get("messages")
                    if isinstance(msgs, list) and msgs:
                        last_m = msgs[-1]
                        if isinstance(last_m, dict):
                            if last_m.get("role") == "assistant":
                                parts = [
                                    c.get("text", "")
                                    for c in (last_m.get("content") or [])
                                    if isinstance(c, dict) and c.get("type") == "text"
                                ]
                                joined = "\n".join(p for p in parts if p).strip()
                                if joined:
                                    last_text = joined
                            if last_m.get("stopReason") == "error":
                                saw_error = True
                                err_msg = str(last_m.get("errorMessage") or err_msg or "agent_end message error")
                elif ev_type == "auto_retry_end":
                    if obj.get("success") is False or obj.get("finalError"):
                        saw_error = True
                        err_msg = str(obj.get("finalError") or err_msg or "auto_retry_end failed")

    # Classify error text
    probe_text = "\n".join([err_msg or ""] + raw_tail_lines[-20:])
    if saw_error:
        r, st, _ = classify_error_text(err_msg or probe_text)
        err_reason = r or "provider_error"
        err_subtype = st or "provider_error"
    else:
        # Even if stopReason not emitted, check raw stderr/stdout for structured error
        r, st, _ = classify_error_text("\n".join(raw_tail_lines[-10:]))
        if r and not last_text:
            saw_error = True
            err_reason, err_subtype = r, st
            err_msg = "\n".join(raw_tail_lines[-3:])

    if write_out and last_text and out_path:
        with open(out_path, "w", encoding="utf-8", newline="\n") as of:
            of.write(last_text + "\n")

    return {
        "final_status": "error" if saw_error else "ok",
        "reason": err_reason,
        "error_subtype": err_subtype,
        "error_message": err_msg,
        "last_text": last_text,
        "tool_calls": tool_calls,
    }


def parse_agy_output(stdout_path, stderr_path, out_path):
    """Parse agy --output-format stream-json (or plain fallback) cleanly."""
    stdout_raw = open(stdout_path, encoding="utf-8", errors="replace").read() if os.path.isfile(stdout_path) else ""
    stderr_raw = open(stderr_path, encoding="utf-8", errors="replace").read() if os.path.isfile(stderr_path) else ""
    combined = stdout_raw + "\n" + stderr_raw

    degraded = bool(AGY_DEGRADED_RE.search(combined))
    saw_error = False
    last_event_was_success_result = False
    err_reason = None
    err_subtype = None
    err_msg = None
    final_response = None
    text_deltas = []
    tool_calls = []
    is_stream_json = False

    for raw in stdout_raw.splitlines():
        line = raw.strip()
        if not line:
            continue
        m_err = AGY_ERR_RE.search(line)
        if m_err:
            saw_error = True
            last_event_was_success_result = False
            err_msg = m_err.group(1)
            continue
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        if not isinstance(obj, dict) or "event" not in obj:
            continue
        is_stream_json = True
        ev = obj.get("event")
        if ev == "step_update":
            last_event_was_success_result = False
            final_response = None
            su = obj.get("step_update") or {}
            stype = str(su.get("step_type") or "").lower()
            if stype == "tool" and su.get("state") in ("ACTIVE", "DONE"):
                tinfo = su.get("tool_info") or {}
                tname = str(su.get("tool_name") or tinfo.get("name") or "")
                tparams = tinfo.get("parameters") or {}
                if tname:
                    tool_calls.append((tname, tparams))
            if su.get("text_delta") and stype not in ("thought", "thinking", "reasoning"):
                text_deltas.append(str(su.get("text_delta")))
        elif ev == "result":
            res = obj.get("result") or {}
            st = str(res.get("status") or "").upper()
            if st == "SUCCESS":
                last_event_was_success_result = True
                final_response = res["response"] if isinstance(res.get("response"), str) else None
            else:
                last_event_was_success_result = False
                final_response = None
                if st:
                    saw_error = True
                    err_msg = str(res.get("error") or res.get("message") or st)
        else:
            last_event_was_success_result = False
            final_response = None

    if not saw_error:
        m_err2 = AGY_ERR_RE.search(stderr_raw)
        if m_err2:
            saw_error = True
            err_msg = m_err2.group(1)
    if is_stream_json and not last_event_was_success_result and not saw_error:
        saw_error = True
        err_msg = err_msg or "incomplete stream-json (missing terminal result SUCCESS)"

    if saw_error:
        r, st, _ = classify_error_text((err_msg or "") + "\n" + combined[-4000:])
        err_reason = r or "provider_error"
        err_subtype = st or "provider_error"
    else:
        r_err, st_err, _ = classify_error_text(stderr_raw[-4000:])
        if r_err and not (last_event_was_success_result and final_response is not None):
            saw_error = True
            err_reason, err_subtype = r_err, st_err
        else:
            r, st, _ = classify_error_text(combined[-4000:])
            if r and not final_response and not stdout_raw.strip():
                saw_error = True
                err_reason, err_subtype = r, st

    if final_response is not None:
        clean_text = final_response.strip()
    elif is_stream_json:
        clean_text = "".join(text_deltas).strip() if last_event_was_success_result else ""
    else:
        # Plain text fallback (strip AGY_ERROR / warning lines)
        clean_lines = [
            ln for ln in stdout_raw.splitlines()
            if not AGY_ERR_RE.search(ln) and not AGY_DEGRADED_RE.search(ln)
        ]
        clean_text = "\n".join(clean_lines).strip()

    if out_path:
        with open(out_path, "w", encoding="utf-8", newline="\n") as of:
            if clean_text:
                of.write(clean_text + "\n")

    return {
        "final_status": "error" if saw_error else "ok",
        "reason": err_reason,
        "error_subtype": err_subtype,
        "error_message": err_msg,
        "last_text": clean_text,
        "tool_calls": tool_calls,
        "degraded": degraded,
    }


def check_guard_canary(stderr_text, expected_nonce, expected_sha=None):
    if not stderr_text or "MMM_RO_GUARD_ACTIVE" not in stderr_text:
        return False
    for line in stderr_text.splitlines():
        tokens = line.split()
        if "MMM_RO_GUARD_ACTIVE" not in tokens:
            continue
        if expected_nonce and ("nonce=%s" % expected_nonce) not in tokens:
            continue
        if expected_sha and ("sha256=%s" % expected_sha) not in tokens:
            continue
        return True
    return False


def parse_review_verdict(report_text):
    """Return 'PASS', 'FAIL', or 'INVALID' using standalone verdict-line matching."""
    if not report_text or len(report_text.strip()) < 10:
        return "INVALID"
    has_fail = bool(REVIEW_FAIL_RE.search(report_text))
    has_invalid = bool(REVIEW_INVALID_RE.search(report_text))
    has_pass = bool(REVIEW_PASS_RE.search(report_text))
    if has_fail:
        has_file_line = bool(FILE_LINE_RE.search(report_text))
        has_inv = bool(INVARIANT_HINT_RE.search(report_text))
        has_impact = bool(IMPACT_HINT_RE.search(report_text))
        if has_file_line and has_inv and has_impact:
            return "FAIL"
        return "INVALID"
    if has_invalid:
        return "INVALID"
    if has_pass:
        return "PASS"
    return "INVALID"


def has_valid_arbitration_report(report_text):
    if not report_text or len(report_text.strip()) < 20:
        return False
    return bool(ARBITRATION_RE.search(report_text))


def _norm_win_path(p):
    p = os.path.realpath(p)
    return os.path.normcase(p)


def path_within_roots(target_path, cwd, allowed_roots):
    if not isinstance(target_path, str) or "\x00" in target_path:
        return False
    t = target_path.strip() or "."
    abs_p = os.path.abspath(os.path.join(cwd, t))
    real_p = _norm_win_path(abs_p)
    for r in allowed_roots:
        rk = _norm_win_path(r)
        if real_p == rk or real_p.startswith(rk + os.sep):
            return True
    return False


def audit_readonly_tool_calls(tool_calls, runner_kind, cwd, allowed_roots, prot_re=None):
    """Return list of violation strings if any tool call is non-readonly or escapes allowed_roots."""
    allowed_set = RO_TOOLS_PI if runner_kind == "pi" else RO_TOOLS_AGY
    violations = []
    for tname, args in (tool_calls or []):
        if tname not in allowed_set:
            violations.append("disallowed_tool:%s" % tname)
            continue
        if isinstance(args, dict):
            # Only inspect actual path keys (never grep.pattern or glob!)
            target = None
            for k in ("path", "Path", "file", "File", "dir", "DirectoryPath", "SearchPath", "AbsolutePath"):
                if k in args and args[k] is not None:
                    target = args[k]
                    break
            if target is not None:
                if not path_within_roots(str(target), cwd, allowed_roots):
                    violations.append("path_escape:%s:%s" % (tname, str(target)[:120]))
                elif prot_re:
                    abs_p = os.path.realpath(os.path.join(cwd, str(target)))
                    for r in allowed_roots:
                        rr = os.path.realpath(r)
                        if os.path.normcase(abs_p).startswith(os.path.normcase(rr) + os.sep):
                            rel = os.path.relpath(abs_p, rr).replace("\\", "/")
                            if prot_re.search(rel):
                                violations.append("protected_path:%s:%s" % (tname, rel))
                            break
    return violations


def _strip_rel_prefix(rel_posix, convert_backslash=True):
    norm = str(rel_posix)
    if convert_backslash:
        norm = norm.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def _is_protected_rel(rel_posix, prot_re, prot_dirs):
    norm = _strip_rel_prefix(rel_posix, convert_backslash=True)
    if prot_re and prot_re.search(norm):
        return True
    for d in (prot_dirs or []):
        dn = _strip_rel_prefix(str(d), convert_backslash=True).strip("/")
        if dn and (norm == dn or norm.startswith(dn + "/")):
            return True
    return False


def export_readonly_snapshot(wt, sha, dst_dir, prot_re=None, prot_dirs=None):
    """Export commit `sha` directly from git blobs (bypassing export-ignore & stripping symlinks/protected paths), with deadlock-free async stdin writer and collision/completeness verification."""
    os.makedirs(dst_dir, exist_ok=True)
    raw_tree = subprocess.check_output(["git", "ls-tree", "-r", "-z", sha], cwd=wt)
    allowed_blobs = {}
    skipped_symlinks = []
    skipped_protected = []
    for entry in raw_tree.split(b"\x00"):
        if not entry or b"\t" not in entry:
            continue
        meta, path_b = entry.split(b"\t", 1)
        # Preserve raw POSIX git path separators; never fold literal '\' into '/'!
        rel = _strip_rel_prefix(os.fsdecode(path_b), convert_backslash=False)
        meta_parts = meta.decode("ascii", errors="ignore").split()
        mode = meta_parts[0] if len(meta_parts) >= 1 else ""
        obj_type = meta_parts[1] if len(meta_parts) >= 2 else ""
        blob_sha = meta_parts[2] if len(meta_parts) >= 3 else ""
        if mode == "120000":
            skipped_symlinks.append(rel)
            continue
        if _is_protected_rel(rel, prot_re, prot_dirs):
            skipped_protected.append(rel)
            continue
        if mode in ("100644", "100755") and obj_type == "blob" and blob_sha:
            if os.name == "nt" and "\\" in rel:
                raise RuntimeError("snapshot 包含 Windows 非法反斜杠文件名：%s" % repr(rel))
            if rel in allowed_blobs:
                raise RuntimeError("snapshot 检测到重复树路径键冲突：%s" % repr(rel))
            allowed_blobs[rel] = blob_sha

    extracted = []
    dst_real = os.path.realpath(dst_dir)
    if allowed_blobs:
        ordered = sorted(allowed_blobs.items())
        proc = subprocess.Popen(
            ["git", "cat-file", "--batch"],
            cwd=wt,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        writer_err = []
        def _feed_stdin():
            try:
                assert proc.stdin is not None
                for _rel, bsha in ordered:
                    proc.stdin.write((bsha + "\n").encode("ascii"))
                proc.stdin.flush()
            except BaseException as exc:
                writer_err.append(exc)
            finally:
                try:
                    if proc.stdin is not None:
                        proc.stdin.close()
                except OSError:
                    pass
        feeder = threading.Thread(target=_feed_stdin, daemon=True)
        feeder.start()
        try:
            assert proc.stdout is not None
            for rel, bsha in ordered:
                hdr = proc.stdout.readline()
                if not hdr:
                    raise RuntimeError("git cat-file --batch 提前结束，缺失对象 %s (%s)" % (rel, bsha))
                hparts = hdr.decode("ascii", errors="replace").strip().split()
                if len(hparts) < 3 or hparts[1] != "blob":
                    raise RuntimeError("git cat-file --batch 无法读取 blob %s (%s): %s" % (rel, bsha, hdr))
                size = int(hparts[2])
                data = proc.stdout.read(size)
                if len(data) != size:
                    raise RuntimeError("git cat-file --batch 读取长度不足 %s (%d != %d)" % (rel, len(data), size))
                # Consume trailing newline emitted by --batch
                proc.stdout.read(1)
                parts = rel.split("/")
                if any(p in ("", ".", "..") for p in parts):
                    raise RuntimeError("snapshot 检测到非法相对路径：%s" % rel)
                target = os.path.realpath(os.path.join(dst_real, *parts))
                if not (os.path.normcase(target) == os.path.normcase(dst_real)
                        or os.path.normcase(target).startswith(os.path.normcase(dst_real) + os.sep)):
                    raise RuntimeError("snapshot 目标路径逃逸：%s" % rel)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with open(target, "wb") as out_f:
                    out_f.write(data)
                try:
                    os.chmod(target, stat.S_IREAD)
                except OSError:
                    pass
                extracted.append(rel)
            feeder.join(timeout=10)
            if writer_err:
                raise RuntimeError("git cat-file --batch stdin 写入异常：%s" % writer_err[0])
            rc_cat = proc.wait()
            if rc_cat != 0:
                err_b = proc.stderr.read() if proc.stderr else b""
                raise RuntimeError("git cat-file --batch 失败（rc=%d）：%s" % (rc_cat, err_b.decode("utf-8", errors="replace")))
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            feeder.join(timeout=2)

    if set(extracted) != set(allowed_blobs.keys()):
        missing = sorted(set(allowed_blobs.keys()) - set(extracted))
        raise RuntimeError("snapshot 导出不完整，缺失文件：%s" % missing[:10])

    # Verify zero symlinks/reparse points exist anywhere in snapshot tree
    for root, dirs, files in os.walk(dst_real, followlinks=False):
        for name in dirs + files:
            full = os.path.join(root, name)
            if os.path.islink(full):
                raise RuntimeError("snapshot 包含非法符号链接：%s" % full)
            if os.name == "nt":
                try:
                    st = os.lstat(full)
                    if getattr(st, "st_reparse_tag", 0):
                        raise RuntimeError("snapshot 包含非法重解析点：%s" % full)
                except OSError:
                    pass
    return {
        "files": sorted(extracted),
        "skipped_symlinks": sorted(skipped_symlinks),
        "skipped_protected": sorted(skipped_protected),
    }


def make_dir_writable_and_rmtree(path):
    if not path or not os.path.exists(path):
        return
    def _onerror(func, p, _exc):
        try:
            os.chmod(p, stat.S_IREAD | stat.S_IWRITE)
            func(p)
        except OSError:
            pass
    shutil.rmtree(path, onerror=_onerror)


def build_sanitized_diff(wt, prev_sha, head_sha, prot_re=None, prot_dirs=None):
    """Build diff prev_sha..head_sha; fail-closed if ANY touched/renamed/deleted path hits protected rules."""
    raw = subprocess.check_output(
        ["git", "diff", "--name-status", "-z", prev_sha, head_sha], cwd=wt
    )
    parts = [os.fsdecode(x) for x in raw.split(b"\x00") if x]
    i = 0
    touched = []
    while i < len(parts):
        status = parts[i]
        i += 1
        if status.startswith(("R", "C")) and i + 1 < len(parts):
            touched.append(parts[i])
            touched.append(parts[i + 1])
            i += 2
        elif i < len(parts):
            touched.append(parts[i])
            i += 1
    bad = [p for p in touched if _is_protected_rel(p, prot_re, prot_dirs)]
    if bad:
        raise RuntimeError("增量 diff 涉及受保护禁区路径，拒绝注入审查提示：%s" % bad[:10])
    diff_txt = subprocess.check_output(
        ["git", "diff", prev_sha, head_sha], cwd=wt, text=True, encoding="utf-8", errors="replace"
    )
    return diff_txt


class StreamWatchdogState:
    """Tracks substantive vs pure-thinking progress across streaming JSONL logs."""
    def __init__(self, now_ts):
        self.offset = 0
        self.partial = ""
        self.last_substantive_ts = now_ts
        self.pure_thinking_since = None
        self.saw_thinking = False
        self.boundary_violation = None

    def poll_file(self, log_path, now_ts, runner_kind=None, cwd=None, allowed_roots=None, prot_re=None):
        if not log_path or not os.path.isfile(log_path):
            return
        try:
            sz = os.path.getsize(log_path)
        except OSError:
            return
        if sz <= self.offset:
            return
        try:
            with open(log_path, "rb") as fh:
                fh.seek(self.offset)
                chunk = fh.read(sz - self.offset)
            self.offset += len(chunk)
        except OSError:
            return
        text = self.partial + chunk.decode("utf-8", errors="replace")
        lines = text.split("\n")
        self.partial = lines.pop()
        for raw in lines:
            line = raw.strip()
            if not line or not line.startswith("{"):
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            if not isinstance(obj, dict):
                continue
            ev = obj.get("type") or obj.get("event")
            ame = obj.get("assistantMessageEvent") if isinstance(obj.get("assistantMessageEvent"), dict) else {}
            su = obj.get("step_update") if (ev == "step_update" and isinstance(obj.get("step_update"), dict)) else {}
            is_think = (
                (ev == "thinking_delta")
                or (ev == "message_update" and ame.get("type") == "thinking_delta")
                or (ev == "step_update" and (
                    su.get("step_type") in ("thought", "thinking", "reasoning")
                    or bool(su.get("thinking_delta"))
                ) and su.get("step_type") != "tool")
            )
            if is_think:
                self.saw_thinking = True
                if self.pure_thinking_since is None:
                    self.pure_thinking_since = now_ts
                continue
            # Check substantive progress events
            is_substantive = False
            if ev in ("tool_execution_start", "tool_execution_end", "turn_end", "agent_end", "message_end", "result", "auto_retry_end"):
                is_substantive = True
            elif ev == "message_update" and ame.get("type") in ("text_delta", "toolcall_start", "toolcall_end"):
                is_substantive = True
            elif ev == "step_update":
                if su.get("step_type") == "tool" or su.get("text_delta"):
                    is_substantive = True
            if is_substantive:
                self.last_substantive_ts = now_ts
                self.pure_thinking_since = None
            # Live backup path check for read-only runs
            if allowed_roots and runner_kind == "pi" and ev == "tool_execution_start":
                viols = audit_readonly_tool_calls(
                    [(str(obj.get("toolName") or ""), obj.get("args") or {})],
                    "pi", cwd or "", allowed_roots, prot_re=prot_re
                )
                if viols:
                    self.boundary_violation = viols[0]
            elif allowed_roots and runner_kind == "agy" and ev == "step_update":
                su = obj.get("step_update") or {}
                if su.get("step_type") == "tool":
                    tinfo = su.get("tool_info") or {}
                    tname = str(su.get("tool_name") or tinfo.get("name") or "")
                    if tname:
                        viols = audit_readonly_tool_calls(
                            [(tname, tinfo.get("parameters") or {})],
                            "agy", cwd or "", allowed_roots, prot_re=prot_re
                        )
                        if viols:
                            self.boundary_violation = viols[0]


def _family_of_model(m):
    s = str(m or "").strip().lower()
    for p in ("gpt-", "grok-", "gemini-", "claude-"):
        if s.startswith(p):
            return p[:-1]
    return "unknown"


def compute_block_budget(block_name, audit_rows, policy=None, git_commit_count=0, family_fn=None):
    """Compute unified round/commit/fail budget for `block_name` from audit_rows."""
    fam_of = family_fn or _family_of_model
    caps = (policy or DEFAULT_POLICY).get("round_caps") or DEFAULT_POLICY["round_caps"]
    base_eff_max = int(caps.get("effective_repair_max", 5))
    bare_warn = int(caps.get("bare_commit_warn", 5))
    base_bare_max = int(caps.get("bare_commit_max", 8))
    consec_fail_arb = int(caps.get("consec_review_fail_arbitrate", 2))
    cum_fail_stop = int(caps.get("cum_review_fail_stop", 3))
    override_bonus = int(caps.get("override_once_bonus", 2))

    event_commits = 0
    committed_shas = []
    committed_sha_set = set()
    gated_or_reviewed_shas = set()
    post_override_shas = set()
    override_count = 0

    consec_gate_fails = 0
    # Track reviewer FAIL/PASS per distinct SHA; once latched (>= consec_fail_arb), only valid independent isolated arbitrator unlocks!
    consec_review_fail_shas = []
    cum_review_fail_shas = set()
    last_disputing_reviewer_models = []
    seen_writer_fams = set()
    seen_tw_fams = set()
    uncommitted_writer_exits = 0

    for _ev_file, _lineno, row in audit_rows:
        if row.get("block") != block_name:
            continue
        kind = row.get("event")
        if kind == "note":
            if row.get("writer_model"):
                seen_writer_fams.add(fam_of(row["writer_model"]))
            if row.get("test_writer_model"):
                seen_tw_fams.add(fam_of(row["test_writer_model"]))
        elif kind == "spawn":
            if row.get("role") == "writer" and row.get("model"):
                seen_writer_fams.add(fam_of(row["model"]))
            elif row.get("role") == "test-writer" and row.get("model"):
                seen_tw_fams.add(fam_of(row["model"]))
        elif kind == "commit":
            event_commits += 1
            if row.get("writer_mode") == "coordinator_direct" and row.get("coordinator_model"):
                seen_writer_fams.add(fam_of(row["coordinator_model"]))
            sha = row.get("sha")
            if sha:
                committed_shas.append(sha)
                committed_sha_set.add(sha)
                if override_count > 0:
                    post_override_shas.add(sha)
            uncommitted_writer_exits = 0
        elif kind == "round_cap_override":
            override_count += 1
        elif kind == "gate":
            sha = row.get("sha")
            if sha:
                gated_or_reviewed_shas.add(sha)
            if row.get("verdict") == "pass":
                consec_gate_fails = 0
            else:
                consec_gate_fails += 1
        elif kind == "exit":
            role = row.get("role")
            is_v2 = bool(row.get("run_id") or row.get("schema_version", 1) >= 2)
            final_ok = (row.get("final_status", "ok" if row.get("rc") == 0 else "error") == "ok")
            if role == "writer" and row.get("reason") not in ("quota", "network"):
                uncommitted_writer_exits += 1
            elif role in ("reviewer", "grok-reviewer"):
                sha = row.get("head_sha")
                if sha:
                    gated_or_reviewed_shas.add(sha)
                verdict = row.get("review_verdict")
                if verdict == "FAIL" and sha and final_ok:
                    cum_review_fail_shas.add(sha)
                    if sha not in consec_review_fail_shas:
                        consec_review_fail_shas.append(sha)
                    if row.get("model"):
                        last_disputing_reviewer_models.append(row.get("model"))
                elif verdict == "PASS" and sha and final_ok:
                    # Only clear non-latched streak; once >= consec_fail_arb, arbitration is latched!
                    if len(consec_review_fail_shas) < consec_fail_arb:
                        consec_review_fail_shas = []
            elif role == "arbitrator":
                arb_fam = fam_of(row.get("model"))
                disputing_fams = {fam_of(m) for m in last_disputing_reviewer_models}
                excluded_now = (seen_writer_fams | seen_tw_fams | disputing_fams) - {"unknown"}
                arb_ok = (row.get("arbitration_valid") is True) if is_v2 else bool(row.get("arbitration_valid", True))
                indep_ok = (row.get("arbitrator_independent") is True and arb_fam != "unknown" and arb_fam not in excluded_now) if is_v2 else True
                iso_ok = (row.get("isolation_verified") is True) if is_v2 else True
                if final_ok and row.get("reason") in (None, "normal") and arb_ok and indep_ok and iso_ok:
                    consec_gate_fails = 0
                    consec_review_fail_shas = []
        elif kind == "review_pass":
            sha = row.get("sha")
            if sha:
                gated_or_reviewed_shas.add(sha)
            if len(consec_review_fail_shas) < consec_fail_arb:
                consec_review_fail_shas = []

    raw_commits = max(event_commits, int(git_commit_count or 0))
    ungated_post_override = len(post_override_shas - gated_or_reviewed_shas)
    effective_rounds_for_commit = len(gated_or_reviewed_shas) + ungated_post_override
    effective_rounds = effective_rounds_for_commit + uncommitted_writer_exits
    effective_limit = base_eff_max + (override_bonus if override_count > 0 else 0)
    bare_limit = base_bare_max + (override_bonus if override_count > 0 else 0)
    cum_fail_limit = cum_fail_stop + (override_bonus if override_count > 0 else 0)

    return {
        "raw_commits": raw_commits,
        "committed_shas": committed_shas,
        "effective_rounds": effective_rounds,
        "effective_rounds_for_commit": effective_rounds_for_commit,
        "effective_limit": effective_limit,
        "bare_warn": bare_warn,
        "bare_limit": bare_limit,
        "override_count": override_count,
        "consec_gate_fails": consec_gate_fails,
        "consec_review_fail_count": len(consec_review_fail_shas),
        "consec_review_fail_shas": list(consec_review_fail_shas),
        "consec_fail_arb": consec_fail_arb,
        "cum_review_fail_count": len(cum_review_fail_shas),
        "cum_review_fail_limit": cum_fail_limit,
        "disputing_reviewers": sorted(set(last_disputing_reviewer_models)),
    }


def select_arbitrator(writers, test_writers, disputing_reviewers, family_fn, policy=None):
    """Select an eligible independent arbitrator excluding writer, test-writer, disputing reviewer, and unavailable families."""
    pol = policy or DEFAULT_POLICY
    unavail_raw = os.environ.get("MMM_UNAVAILABLE_FAMILIES", "")
    unavail = {x.strip().lower() for x in unavail_raw.split(",") if x.strip()}
    excluded = set(unavail)
    for m in list(writers or []) + list(test_writers or []) + list(disputing_reviewers or []):
        f = family_fn(m)
        if f and f != "unknown":
            excluded.add(f)
    candidates = ((pol.get("routing") or {}).get("arbitrator_priority")
                  or DEFAULT_POLICY["routing"]["arbitrator_priority"])
    for cand in candidates:
        cf = family_fn(cand)
        if cf != "unknown" and cf not in excluded:
            return cand, excluded
    return None, excluded
