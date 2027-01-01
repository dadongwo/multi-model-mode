#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fast read-only workspace risk & cleanliness auditor (zero external deps, supports Git & non-Git dirs).

Exit codes:
  0 = Clean / normal changes only (or clean workspace match under --check-clean)
  1 = High-risk warning (auth/privacy/payment/cred/delete-data/lock/tx/gateway/secret pattern detected -> read high-risk.md & verify real semantics)
  2 = Hard block (deleted test file, weakened/skipped tests without reason, git error, or unexpected mutation under --check-clean)
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys

TEST_FILE_RE = re.compile(
    r"(?:^|/)(?:tests?|__tests__|spec)/|"
    r"(?:^|/)test_[^/]+\.py$|"
    r"_test\.(?:py|go|rs|ts|tsx|js|jsx|gd)$|"
    r"\.(?:test|spec)\.(?:ts|tsx|js|jsx|mjs|cjs)$",
    re.I,
)

NAMED_TEST_FILE_RE = re.compile(
    r"(?:^|/)test_[^/]+\.py$|"
    r"_test\.(?:py|go|rs|ts|tsx|js|jsx|gd)$|"
    r"\.(?:test|spec)\.(?:ts|tsx|js|jsx|mjs|cjs)$",
    re.I,
)

HIGH_RISK_PATH_RE = re.compile(
    r"(?:^|/|_|-)(?:auth|oauth|rbac|acl|perm(?:ission)?s?|security|privacy|"
    r"billing|pay(?:ment)?s?|stripe|ledger|wallet|withdraw|refund|redeem|checkout|"
    r"vaults?|tokens?|cred(?:ential)?s?|secrets?|sessions?|"
    r"migration|migrations|schema|gateway|proxy|lock|mutex|tx|transaction|concurren\w*)(?:$|/|[_.\-])",
    re.I,
)

SECRET_VALUE_RE = re.compile(
    r"(?:sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z\-_]{20,}|"
    r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}|"
    r"(?i:Bearer\s+[A-Za-z0-9._~+/=-]{12,}))"
)

BEARER_TOKEN_RE = re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{4,}", re.I)

CRED_OR_TOKEN_RE = re.compile(
    r"\b(?:refresh_?token|access_?token|session_?token|token_?vault|save_?tokens?|delete_?tokens?|revoke_?token|cookie_?jar)\b",
    re.I,
)

SENSITIVE_ASSIGN_RE = re.compile(
    r"\b(?:password|passwd|secret|api_?key|private_?key|access_?token|refresh_?token|session_?token|token|cookie|authorization)\b\s*[:=]",
    re.I,
)

DOC_FILE_RE = re.compile(r"\.(?:md|markdown|txt|rst)$", re.I)
READONLY_HOOK_QUERY_RE = re.compile(r"\bgit\s+config\b[^\n]*(?:--get|--get-all|--show-origin|--list)\b", re.I)

HIGH_RISK_DIFF_PATTERNS = [
    ("sql_destructive", re.compile(r"\b(?:DROP\s+(?:TABLE|DATABASE|COLUMN|INDEX)|TRUNCATE\s+TABLE|DELETE\s+FROM)\b", re.I)),
    ("sql_alter_drop", re.compile(r"\bALTER\s+TABLE\b[^\n;]*\bDROP\b", re.I)),
    ("auth_bypass", re.compile(r"\b(?:allow_all|skip_auth|disable_auth|bypass_auth|verify\s*=\s*False|rejectUnauthorized\s*:\s*false)\b", re.I)),
    (
        "lock_or_tx",
        re.compile(
            r"\b(?:BEGIN\s+TRANSACTION|START\s+TRANSACTION|FOR\s+UPDATE|FOR\s+SHARE|LOCK\s+IN\s+SHARE\s+MODE|"
            r"SELECT\s+[^\n]*FOR\s+(?:UPDATE|SHARE)|threading\.(?:Lock|RLock)|asyncio\.Lock|"
            r"atomic\.CompareAndSwap|sync\.(?:Mutex|RWMutex)|fcntl\.flock)\b|"
            r"\b(?:beginTransaction|startTransaction|withTransaction|BeginTx)\s*\(",
            re.I,
        ),
    ),
    ("cred_or_token", CRED_OR_TOKEN_RE),
    ("unsafe_sandbox", re.compile(r"(?:danger-full-access|--dangerously-bypass-approvals-and-sandbox|chmod\s+777|--no-verify|\bcore\.hooksPath\b)", re.I)),
    ("possible_secret", SECRET_VALUE_RE),
]

REMOVAL_HIGH_RISK_KINDS = {"lock_or_tx", "auth_bypass", "cred_or_token"}

SKIP_TEST_ADDED_RE = re.compile(
    r"(?:@unittest\.skip(?!If\b|Unless\b)\b|@pytest\.mark\.skip(?!if\b)\b|pytest\.skip\(|unittest\.SkipTest|"
    r"\b(?:it|test|describe)\.skip\s*\(|\b(?:xit|xdescribe|xtest)\s*\()",
)

ASSERT_LINE_RE = re.compile(
    r"(?:\bassert\b|\bself\.assert[A-Z]|\bexpect\s*\(|\bassertEqual|\bassertTrue|\bassertFalse|\bassertRaises|\bcheck\s*\()",
)

SENSITIVE_FILE_RE = re.compile(
    r"(?:^|/)(?:\.env(?:\.[^/]+)?|[^/]+\.(?:sqlite|sqlite3|sqlite-wal|sqlite-shm|sqlite-journal|sqlite3-wal|sqlite3-shm|sqlite3-journal|db|db-wal|db-shm|db-journal|pem|key))$",
    re.I,
)

BASELINE_IGNORE_DIRS = {".git", ".tmp", "bak", "__pycache__", ".godot", "node_modules", ".pytest_cache"}
UNTRACKED_MAX_BYTES = 256 * 1024

GIT_DIFF_SAFE_FLAGS = ("--unified=0", "--no-color", "--no-ext-diff", "--no-textconv", "--src-prefix=a/", "--dst-prefix=b/", "-M")


def _run_git(cwd, *args):
    proc = subprocess.run(
        ["git", "-c", "core.quotepath=false", "-C", cwd, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return proc.returncode, proc.stdout, proc.stderr


def _contains_sensitive_cred(text):
    return bool(
        SECRET_VALUE_RE.search(text)
        or BEARER_TOKEN_RE.search(text)
        or CRED_OR_TOKEN_RE.search(text)
        or SENSITIVE_ASSIGN_RE.search(text)
    )


def _redact_snippet(text, kind=""):
    if kind in ("possible_secret", "cred_or_token") or _contains_sensitive_cred(text):
        return "[REDACTED]"
    return SECRET_VALUE_RE.sub("[REDACTED]", text).strip()[:100]


def _should_skip_pattern_on_line(rel, kind, body):
    if kind == "unsafe_sandbox":
        if DOC_FILE_RE.search(rel):
            return True
        if "core.hookspath" in body.lower() and READONLY_HOOK_QUERY_RE.search(body):
            return True
    return False


def _resolve_git_root(cwd):
    """Return (is_git, git_root_abs). Raises RuntimeError on real git errors (e.g., dubious ownership)."""
    rc, out, err = _run_git(cwd, "rev-parse", "--show-toplevel")
    if rc == 0 and out.strip():
        return True, os.path.abspath(out.strip())
    low = (err or "").lower()
    if "not a git repository" in low:
        return False, None
    raise RuntimeError("git rev-parse failed in %s (rc=%d): %s" % (cwd, rc, (err or out).strip()))


def _norm_rel(path):
    p = path.replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p.lstrip("/")


def _is_ignored_for_clean_check(rel):
    norm = _norm_rel(rel)
    parts = norm.split("/")
    return any(p in BASELINE_IGNORE_DIRS for p in parts)


def _is_test_file(rel):
    if _is_ignored_for_clean_check(rel):
        return False
    return bool(TEST_FILE_RE.search(_norm_rel(rel)))


def _is_named_test_file(rel):
    if _is_ignored_for_clean_check(rel):
        return False
    return bool(NAMED_TEST_FILE_RE.search(_norm_rel(rel)))


def _lost_test_coverage_on_rename(old_p, new_p):
    if not _is_test_file(old_p):
        return False
    if _is_ignored_for_clean_check(new_p):
        return True
    if _is_named_test_file(old_p) and not _is_named_test_file(new_p):
        return True
    return not _is_test_file(new_p)


def _is_sensitive_file(rel):
    return bool(SENSITIVE_FILE_RE.search(_norm_rel(rel)))


def _normalize_exclude_reals(exclude_paths):
    reals = set()
    for p in (exclude_paths or []):
        if p:
            try:
                reals.add(os.path.realpath(os.path.abspath(p)))
            except OSError:
                pass
    return reals


def _is_excluded_abs(abs_path, exclude_reals):
    if not exclude_reals:
        return False
    try:
        return os.path.realpath(abs_path) in exclude_reals
    except OSError:
        return False


def _sha256_file(abs_path):
    h = hashlib.sha256()
    with open(abs_path, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _walk_workspace_files(cwd):
    """Yield (rel_posix, abs_path) for all non-ignored files in cwd (does not follow symlinks)."""
    for dp, dn, fns in os.walk(cwd, followlinks=False):
        dn[:] = sorted(d for d in dn if d not in BASELINE_IGNORE_DIRS)
        for fn in sorted(fns):
            abs_p = os.path.join(dp, fn)
            rel = _norm_rel(os.path.relpath(abs_p, cwd))
            if _is_ignored_for_clean_check(rel):
                continue
            yield rel, abs_p


def _scan_sensitive_files(cwd, exclude_reals=None):
    sens = {}
    for rel, abs_p in _walk_workspace_files(cwd):
        if _is_excluded_abs(abs_p, exclude_reals):
            continue
        if _is_sensitive_file(rel) and os.path.isfile(abs_p):
            try:
                sens[rel] = {"sha256": _sha256_file(abs_p), "size": os.path.getsize(abs_p)}
            except OSError:
                sens[rel] = {"sha256": None, "size": None}
    return sens


def _compute_manifest_sha256(head, files, sensitive_files):
    payload = json.dumps(
        {"head": head, "files": files, "sensitive_files": sensitive_files},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def snapshot_workspace(cwd, exclude_paths=None):
    cwd = os.path.abspath(cwd)
    if not os.path.isdir(cwd):
        raise RuntimeError("Target directory does not exist: %s" % cwd)

    exclude_reals = _normalize_exclude_reals(exclude_paths)
    is_git, git_root = _resolve_git_root(cwd)
    base_dir = git_root if is_git else cwd
    files = {}
    head = ""

    if is_git:
        rc_h, head_out, head_err = _run_git(base_dir, "rev-parse", "--verify", "HEAD")
        if rc_h == 0 and head_out.strip():
            head = head_out.strip()
        else:
            err_l = (head_err or "").lower()
            is_unborn = ("needed a single revision" in err_l or "unknown revision" in err_l)
            rc_sym, _, _ = _run_git(base_dir, "symbolic-ref", "--quiet", "HEAD") if is_unborn else (1, "", "")
            if is_unborn and rc_sym == 0:
                head = ""
            else:
                raise RuntimeError("git rev-parse HEAD failed in %s (rc=%d): %s" % (base_dir, rc_h, (head_err or head_out).strip()))

        rc_s, st_out, st_err = _run_git(base_dir, "status", "--porcelain", "-uall")
        if rc_s != 0:
            raise RuntimeError("git status failed in %s: %s" % (base_dir, st_err.strip()))

        for line in st_out.splitlines():
            if len(line) < 4:
                continue
            code = line[:2]
            raw_path = line[3:].strip()
            if " -> " in raw_path:
                raw_path = raw_path.split(" -> ", 1)[1].strip()
            raw_path = raw_path.strip('"')
            rel = _norm_rel(raw_path)
            if _is_ignored_for_clean_check(rel):
                continue
            abs_p = os.path.join(base_dir, rel.replace("/", os.sep))
            if _is_excluded_abs(abs_p, exclude_reals):
                continue
            if os.path.isfile(abs_p):
                files[rel] = {"status": code, "sha256": _sha256_file(abs_p)}
            else:
                files[rel] = {"status": code, "sha256": None}
    else:
        for rel, abs_p in _walk_workspace_files(base_dir):
            if _is_excluded_abs(abs_p, exclude_reals):
                continue
            if os.path.isfile(abs_p):
                try:
                    files[rel] = {"status": "NG", "sha256": _sha256_file(abs_p)}
                except OSError:
                    files[rel] = {"status": "NG", "sha256": None}

    sensitive_files = _scan_sensitive_files(base_dir, exclude_reals=exclude_reals)
    manifest_sha256 = _compute_manifest_sha256(head, files, sensitive_files)
    return {
        "cwd": base_dir,
        "requested_cwd": cwd,
        "is_git": is_git,
        "head": head,
        "manifest_sha256": manifest_sha256,
        "files": files,
        "sensitive_files": sensitive_files,
    }


def check_clean_against_baseline(cwd, baseline_path):
    baseline_real = os.path.realpath(baseline_path)
    with open(baseline_path, "r", encoding="utf-8") as fh:
        before = json.load(fh)
    after = snapshot_workspace(cwd, exclude_paths=[baseline_path])
    diffs = []
    if before.get("cwd") and os.path.realpath(before["cwd"]) != os.path.realpath(after["cwd"]):
        diffs.append("Workspace path mismatch: %s != %s" % (before.get("cwd"), after.get("cwd")))
    if bool(before.get("is_git", True)) != bool(after.get("is_git", True)):
        diffs.append("Git repository state changed during review")
    if before.get("head") != after.get("head"):
        diffs.append("HEAD changed: %s -> %s" % (before.get("head"), after.get("head")))

    def _is_baseline_self(rel):
        try:
            return os.path.realpath(os.path.join(after["cwd"], rel.replace("/", os.sep))) == baseline_real
        except OSError:
            return False

    b_files = before.get("files") or {}
    a_files = after.get("files") or {}
    for rel in sorted(set(b_files.keys()) | set(a_files.keys())):
        if _is_baseline_self(rel):
            continue
        if rel not in b_files:
            diffs.append("Added/modified during review: %s" % rel)
        elif rel not in a_files:
            diffs.append("Removed/reverted during review: %s" % rel)
        else:
            if b_files[rel].get("sha256") != a_files[rel].get("sha256"):
                diffs.append("File content mutated during review: %s" % rel)
            elif b_files[rel].get("status") != a_files[rel].get("status"):
                diffs.append("Git status changed during review: %s (%s -> %s)" % (
                    rel, b_files[rel].get("status"), a_files[rel].get("status"),
                ))

    b_sens = before.get("sensitive_files") or {}
    a_sens = after.get("sensitive_files") or {}
    for rel in sorted(set(b_sens.keys()) | set(a_sens.keys())):
        if rel in b_files or rel in a_files or _is_baseline_self(rel):
            continue
        if rel not in b_sens:
            diffs.append("Sensitive/ignored file added during review: %s" % rel)
        elif rel not in a_sens:
            diffs.append("Sensitive/ignored file removed during review: %s" % rel)
        elif b_sens[rel].get("sha256") != a_sens[rel].get("sha256"):
            diffs.append("Sensitive/ignored file mutated during review: %s" % rel)

    return {
        "clean": len(diffs) == 0,
        "is_git": after.get("is_git", False),
        "baseline_manifest_sha256": before.get("manifest_sha256"),
        "current_manifest_sha256": after.get("manifest_sha256"),
        "mutations": diffs,
    }


def _parse_name_status(text, base_dir="", exclude_reals=None):
    changed = []
    deleted = []
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        code = parts[0].strip()
        if code.startswith(("R", "C")) and len(parts) >= 3:
            old_p = _norm_rel(parts[1].strip().strip('"'))
            new_p = _norm_rel(parts[2].strip().strip('"'))
            if base_dir and _is_excluded_abs(os.path.join(base_dir, new_p.replace("/", os.sep)), exclude_reals):
                continue
            if code.startswith("R") and not _is_ignored_for_clean_check(old_p):
                changed.append(old_p)
            if not _is_ignored_for_clean_check(new_p):
                changed.append(new_p)
            if code.startswith("R") and _lost_test_coverage_on_rename(old_p, new_p):
                deleted.append(old_p)
            continue
        rel = _norm_rel(parts[1].strip().strip('"'))
        if _is_ignored_for_clean_check(rel):
            continue
        if base_dir and _is_excluded_abs(os.path.join(base_dir, rel.replace("/", os.sep)), exclude_reals):
            continue
        changed.append(rel)
        if code.startswith("D"):
            deleted.append(rel)
    return changed, deleted


def _collect_working_tree_diffs(base_dir):
    """Return list of unified diff texts covering working tree AND staged index vs HEAD."""
    diffs = []
    rc_h, _, _ = _run_git(base_dir, "rev-parse", "--verify", "HEAD")
    if rc_h == 0:
        rc, out, err = _run_git(base_dir, "diff", "HEAD", *GIT_DIFF_SAFE_FLAGS)
        if rc != 0:
            raise RuntimeError("git diff HEAD failed in %s: %s" % (base_dir, err.strip()))
        diffs.append(out)
        rc_c, out_c, err_c = _run_git(base_dir, "diff", "--cached", "HEAD", *GIT_DIFF_SAFE_FLAGS)
        if rc_c != 0:
            raise RuntimeError("git diff --cached HEAD failed in %s: %s" % (base_dir, err_c.strip()))
        if out_c and out_c != out:
            diffs.append(out_c)
        return diffs
    rc1, out1, err1 = _run_git(base_dir, "diff", "--cached", *GIT_DIFF_SAFE_FLAGS)
    if rc1 != 0:
        raise RuntimeError("git diff --cached failed in %s: %s" % (base_dir, err1.strip()))
    rc2, out2, err2 = _run_git(base_dir, "diff", *GIT_DIFF_SAFE_FLAGS)
    if rc2 != 0:
        raise RuntimeError("git diff failed in %s: %s" % (base_dir, err2.strip()))
    diffs.append(out1)
    if out2 and out2 != out1:
        diffs.append(out2)
    return diffs


def _looks_binary(abs_path):
    try:
        with open(abs_path, "rb") as fh:
            sample = fh.read(4096)
        return b"\x00" in sample
    except OSError:
        return True


def _audit_non_git_workspace(cwd, since="", exclude_reals=None):
    warnings = []
    skipped_large = []
    scanned = 0
    for rel, abs_p in _walk_workspace_files(cwd):
        if _is_excluded_abs(abs_p, exclude_reals):
            continue
        if not os.path.isfile(abs_p):
            continue
        scanned += 1
        if _is_test_file(rel):
            continue
        if HIGH_RISK_PATH_RE.search(rel):
            warnings.append({"kind": "high_risk_path", "path": rel, "detail": "文件路径涉及高危模块: %s" % rel})
        try:
            fsize = os.path.getsize(abs_p)
            if fsize > UNTRACKED_MAX_BYTES:
                skipped_large.append({"path": rel, "size": fsize})
                continue
            if _looks_binary(abs_p):
                continue
            with open(abs_p, "r", encoding="utf-8", errors="replace") as fh:
                for lno, body in enumerate(fh, 1):
                    for kind, pat in HIGH_RISK_DIFF_PATTERNS:
                        if pat.search(body) and not _should_skip_pattern_on_line(rel, kind, body):
                            snippet = _redact_snippet(body, kind)
                            warnings.append({
                                "kind": kind,
                                "path": rel,
                                "detail": "文件第 %d 行命中高危模式 [%s]: %s" % (lno, kind, snippet),
                            })
                            break
        except OSError:
            pass

    dedup_warn = []
    seen_w = set()
    for w in warnings:
        k = (w["kind"], w["path"])
        if k not in seen_w:
            seen_w.add(k)
            dedup_warn.append(w)

    exit_code = 1 if dedup_warn else 0
    note = "非 Git 目录降级扫描：已检查高危路径与 256KB 内文本模式（无历史 diff 基线，无法比对删测）；脚本 PASS 不替代高危语义判断与真机实测。"
    if since:
        note += "（非 Git 目录已忽略 --since 参数。）"
    return {
        "cwd": cwd,
        "is_git": False,
        "audit_scope": "non_git_tree",
        "exit_code": exit_code,
        "verdict": "WARN_HIGH_RISK" if exit_code == 1 else "PASS",
        "changed_count": scanned,
        "checked_zero_unverified": scanned == 0,
        "skipped_large_files": skipped_large,
        "blocks": [],
        "warnings": dedup_warn,
        "coverage_note": note,
    }


def _scan_unified_diff(diff_text, blocks, warnings, allow_test_deletion_reason="", base_dir="", exclude_reals=None, check_assert_delta=True):
    cur_file = None
    old_file = None
    test_assert_delta = {}

    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            cur_file = None
            old_file = None
            continue
        if line.startswith("--- a/"):
            old_file = _norm_rel(line[6:].strip())
            continue
        if line.startswith('--- "a/'):
            old_file = _norm_rel(line[7:].strip().rstrip('"'))
            continue
        if line.startswith("--- /dev/null"):
            old_file = None
            continue
        if line.startswith("+++ /dev/null"):
            cur_file = None
            continue
        if line.startswith("+++ b/"):
            cur_file = _norm_rel(line[6:].strip())
            continue
        if line.startswith('+++ "b/'):
            cur_file = _norm_rel(line[7:].strip().rstrip('"'))
            continue
        if line.startswith("@@"):
            continue

        if line.startswith("+"):
            if not cur_file or _is_ignored_for_clean_check(cur_file):
                continue
            if base_dir and _is_excluded_abs(os.path.join(base_dir, cur_file.replace("/", os.sep)), exclude_reals):
                continue
            body = line[1:]
            if _is_test_file(cur_file):
                if SKIP_TEST_ADDED_RE.search(body):
                    blocks.append({
                        "kind": "added_test_skip",
                        "path": cur_file,
                        "detail": "新增跳过测试标记: %s" % _redact_snippet(body),
                    })
                if check_assert_delta and ASSERT_LINE_RE.search(body):
                    test_assert_delta[cur_file] = test_assert_delta.get(cur_file, 0) + 1
            else:
                for kind, pat in HIGH_RISK_DIFF_PATTERNS:
                    if pat.search(body) and not _should_skip_pattern_on_line(cur_file, kind, body):
                        snippet = _redact_snippet(body, kind)
                        warnings.append({
                            "kind": kind,
                            "path": cur_file,
                            "detail": "改动命中高危模式 [%s]: %s" % (kind, snippet),
                        })
        elif line.startswith("-"):
            body = line[1:]
            if cur_file and not _is_ignored_for_clean_check(cur_file) and _is_test_file(cur_file):
                if not (base_dir and _is_excluded_abs(os.path.join(base_dir, cur_file.replace("/", os.sep)), exclude_reals)):
                    if check_assert_delta and ASSERT_LINE_RE.search(body):
                        test_assert_delta[cur_file] = test_assert_delta.get(cur_file, 0) - 1
            rem_file = old_file or cur_file
            if rem_file and not _is_ignored_for_clean_check(rem_file) and not _is_test_file(rem_file):
                if not (base_dir and _is_excluded_abs(os.path.join(base_dir, rem_file.replace("/", os.sep)), exclude_reals)):
                    for kind, pat in HIGH_RISK_DIFF_PATTERNS:
                        if kind not in REMOVAL_HIGH_RISK_KINDS:
                            continue
                        if pat.search(body) and not _should_skip_pattern_on_line(rem_file, kind, body):
                            snippet = _redact_snippet(body, kind)
                            warnings.append({
                                "kind": "removed_%s" % kind,
                                "path": rem_file,
                                "detail": "改动移除了高危保护 [%s]: %s" % (kind, snippet),
                            })

    if check_assert_delta:
        for rel, delta in sorted(test_assert_delta.items()):
            if delta <= -3:
                item = {
                    "kind": "reduced_test_assertions",
                    "path": rel,
                    "detail": "测试断言净减少 %d 条: %s" % (-delta, rel),
                }
                if allow_test_deletion_reason:
                    warnings.append({**item, "reason": allow_test_deletion_reason})
                else:
                    blocks.append(item)


def audit_workspace(cwd, allow_test_deletion_reason="", since="", exclude_paths=None):
    cwd = os.path.abspath(cwd)
    if not os.path.isdir(cwd):
        raise RuntimeError("Target directory does not exist: %s" % cwd)
    exclude_reals = _normalize_exclude_reals(exclude_paths)
    is_git, git_root = _resolve_git_root(cwd)
    if not is_git:
        return _audit_non_git_workspace(cwd, since=since, exclude_reals=exclude_reals)
    base_dir = git_root

    rc_s, st_out, st_err = _run_git(base_dir, "status", "--porcelain", "-uall")
    if rc_s != 0:
        raise RuntimeError("git status failed in %s: %s" % (base_dir, st_err.strip()))

    blocks = []
    warnings = []
    skipped_large = []
    wt_changed = []
    wt_deleted = []
    untracked_files = []

    for line in st_out.splitlines():
        if len(line) < 4:
            continue
        x, y = line[0], line[1]
        raw_path = line[3:].strip()
        if " -> " in raw_path:
            old_p, new_p = raw_path.split(" -> ", 1)
            old_p = _norm_rel(old_p.strip().strip('"'))
            new_p = _norm_rel(new_p.strip().strip('"'))
            if _is_excluded_abs(os.path.join(base_dir, new_p.replace("/", os.sep)), exclude_reals):
                continue
            if not _is_ignored_for_clean_check(old_p):
                wt_changed.append(old_p)
            if not _is_ignored_for_clean_check(new_p):
                wt_changed.append(new_p)
            if "D" in (x, y):
                if not _is_ignored_for_clean_check(old_p):
                    wt_deleted.append(old_p)
                if not _is_ignored_for_clean_check(new_p):
                    wt_deleted.append(new_p)
            elif _lost_test_coverage_on_rename(old_p, new_p):
                wt_deleted.append(old_p)
            continue
        rel = _norm_rel(raw_path.strip('"'))
        if _is_ignored_for_clean_check(rel):
            continue
        if _is_excluded_abs(os.path.join(base_dir, rel.replace("/", os.sep)), exclude_reals):
            continue
        if x == "?" and y == "?":
            untracked_files.append(rel)
            wt_changed.append(rel)
        elif "D" in (x, y):
            wt_deleted.append(rel)
            wt_changed.append(rel)
        else:
            wt_changed.append(rel)

    changed_files = []
    deleted_files = []
    diff_texts = []

    if since:
        rc_ref, since_sha_out, err_ref = _run_git(base_dir, "rev-parse", "--verify", "%s^{commit}" % since)
        if rc_ref != 0 or not since_sha_out.strip():
            raise RuntimeError("Invalid --since ref %r in %s: %s" % (since, base_dir, err_ref.strip()))
        since_sha = since_sha_out.strip()
        # Net diff: since_sha -> WORKTREE
        rc_ns, ns_out, ns_err = _run_git(base_dir, "diff", "--name-status", "-M", since_sha)
        if rc_ns != 0:
            raise RuntimeError("git diff --name-status %s failed: %s" % (since_sha, ns_err.strip()))
        c_since, d_since = _parse_name_status(ns_out, base_dir=base_dir, exclude_reals=exclude_reals)
        changed_files.extend(c_since)
        deleted_files.extend(d_since)
        # Also inspect staged index: since_sha -> INDEX (prevents staged high-risk code being masked by worktree edits)
        rc_nsc, nsc_out, nsc_err = _run_git(base_dir, "diff", "--cached", "--name-status", "-M", since_sha)
        if rc_nsc != 0:
            raise RuntimeError("git diff --cached --name-status %s failed: %s" % (since_sha, nsc_err.strip()))
        c_idx, d_idx = _parse_name_status(nsc_out, base_dir=base_dir, exclude_reals=exclude_reals)
        changed_files.extend(c_idx)
        deleted_files.extend(d_idx)
        changed_files.extend(untracked_files)

        rc_d, d_out, d_err = _run_git(base_dir, "diff", since_sha, *GIT_DIFF_SAFE_FLAGS)
        if rc_d != 0:
            raise RuntimeError("git diff %s failed: %s" % (since_sha, d_err.strip()))
        diff_texts.append((d_out, True))
        rc_dc, dc_out, dc_err = _run_git(base_dir, "diff", "--cached", since_sha, *GIT_DIFF_SAFE_FLAGS)
        if rc_dc != 0:
            raise RuntimeError("git diff --cached %s failed: %s" % (since_sha, dc_err.strip()))
        if dc_out and dc_out != d_out:
            diff_texts.append((dc_out, True))

        audit_scope = "since(%s..WORKTREE+INDEX)" % since_sha[:12]
        coverage_note = (
            "Git 候选版净改动审计（%s..工作区及暂存区）：覆盖开工基线以来保留在最终工作树或暂存区的全部净变更与未追踪文本文件"
            "（中间已被撤回的历史提交不在净差异内）；脚本 PASS 不替代高危语义判断与真机实测。" % since_sha[:12]
        )
    elif wt_changed or wt_deleted or untracked_files:
        changed_files = list(wt_changed)
        deleted_files = list(wt_deleted)
        for idx_i, dt in enumerate(_collect_working_tree_diffs(base_dir)):
            diff_texts.append((dt, True))
        audit_scope = "working_tree+index"
        coverage_note = (
            "Git 工作区与暂存区审计：覆盖未提交改动、暂存区、未追踪文本文件与删测/跳测；"
            "如本轮已含多次提交请传 --since <开工SHA>；脚本 PASS 不替代高危语义判断与真机实测。"
        )
    else:
        rc_p, _, _ = _run_git(base_dir, "rev-parse", "--verify", "HEAD~1")
        if rc_p == 0:
            rc_ns, ns_out, ns_err = _run_git(base_dir, "diff", "--name-status", "-M", "HEAD~1", "HEAD")
            if rc_ns != 0:
                raise RuntimeError("git diff --name-status HEAD~1 HEAD failed: %s" % ns_err.strip())
            changed_files, deleted_files = _parse_name_status(ns_out, base_dir=base_dir, exclude_reals=exclude_reals)
            rc_d, d_out, d_err = _run_git(base_dir, "diff", "HEAD~1", "HEAD", *GIT_DIFF_SAFE_FLAGS)
            if rc_d != 0:
                raise RuntimeError("git diff HEAD~1 HEAD failed: %s" % d_err.strip())
            diff_texts.append((d_out, True))
            audit_scope = "last_commit_fallback(HEAD~1..HEAD)"
            coverage_note = (
                "工作区无未提交改动，已自动有限兜底扫描最近 1 次提交（HEAD~1..HEAD）；"
                "若本轮含多次提交请传 --since <开工SHA>，以免漏扫更早提交。"
            )
        else:
            rc_h, _, _ = _run_git(base_dir, "rev-parse", "--verify", "HEAD")
            if rc_h == 0:
                rc_ns, ns_out, ns_err = _run_git(base_dir, "diff-tree", "--root", "--no-commit-id", "--name-status", "-r", "-M", "HEAD")
                if rc_ns != 0:
                    raise RuntimeError("git diff-tree root HEAD failed: %s" % ns_err.strip())
                changed_files, deleted_files = _parse_name_status(ns_out, base_dir=base_dir, exclude_reals=exclude_reals)
                rc_d, d_out, d_err = _run_git(base_dir, "show", "--root", "--format=", *GIT_DIFF_SAFE_FLAGS, "HEAD")
                if rc_d != 0:
                    raise RuntimeError("git show HEAD failed: %s" % d_err.strip())
                diff_texts.append((d_out, True))
                audit_scope = "root_commit_fallback(HEAD)"
                coverage_note = "工作区无未提交改动且无 HEAD~1（首个提交或浅克隆），已有限兜底扫描 HEAD；脚本 PASS 不替代高危语义判断与真机实测。"
            else:
                audit_scope = "empty_clean"
                coverage_note = "未检测到任何提交或工作区改动（checked=0 不代表已验证）。"

    # 1) Check deleted test files
    for rel in sorted(set(deleted_files)):
        if _is_test_file(rel):
            item = {"kind": "deleted_test_file", "path": rel, "detail": "删除/移出测试文件: %s" % rel}
            if allow_test_deletion_reason:
                warnings.append({**item, "reason": allow_test_deletion_reason})
            else:
                blocks.append(item)

    # 2) Check high-risk file paths
    for rel in sorted(set(changed_files)):
        if _is_test_file(rel):
            continue
        if HIGH_RISK_PATH_RE.search(rel):
            warnings.append({"kind": "high_risk_path", "path": rel, "detail": "改动涉及高危路径: %s" % rel})

    # 3) Inspect unified diffs line-by-line (both worktree and staged index if distinct)
    for dt, chk_assert in diff_texts:
        _scan_unified_diff(
            dt,
            blocks,
            warnings,
            allow_test_deletion_reason=allow_test_deletion_reason,
            base_dir=base_dir,
            exclude_reals=exclude_reals,
            check_assert_delta=chk_assert,
        )

    # 4) Inspect untracked text files (both skip markers in new tests and high-risk patterns in code)
    for rel in untracked_files:
        abs_p = os.path.join(base_dir, rel.replace("/", os.sep))
        if not os.path.isfile(abs_p):
            continue
        fsize = os.path.getsize(abs_p)
        if fsize > UNTRACKED_MAX_BYTES:
            skipped_large.append({"path": rel, "size": fsize})
            continue
        if _looks_binary(abs_p):
            continue
        is_test = _is_test_file(rel)
        try:
            with open(abs_p, "r", encoding="utf-8", errors="replace") as fh:
                for lno, body in enumerate(fh, 1):
                    if is_test:
                        if SKIP_TEST_ADDED_RE.search(body):
                            blocks.append({
                                "kind": "added_test_skip",
                                "path": rel,
                                "detail": "新增测试文件第 %d 行含跳过标记: %s" % (lno, _redact_snippet(body)),
                            })
                        continue
                    for kind, pat in HIGH_RISK_DIFF_PATTERNS:
                        if pat.search(body) and not _should_skip_pattern_on_line(rel, kind, body):
                            snippet = _redact_snippet(body, kind)
                            warnings.append({
                                "kind": kind,
                                "path": rel,
                                "detail": "新增文件第 %d 行命中高危模式 [%s]: %s" % (lno, kind, snippet),
                            })
                            break
        except OSError:
            pass

    # Deduplicate blocks & warnings by (kind, path)
    dedup_blocks = []
    seen_b = set()
    for b in blocks:
        k = (b["kind"], b["path"], b.get("detail", ""))
        if k not in seen_b:
            seen_b.add(k)
            dedup_blocks.append(b)

    dedup_warn = []
    seen_w = set()
    for w in warnings:
        k = (w["kind"], w["path"])
        if k not in seen_w:
            seen_w.add(k)
            dedup_warn.append(w)

    checked_cnt = len(set(changed_files))
    exit_code = 2 if dedup_blocks else (1 if dedup_warn else 0)
    return {
        "cwd": base_dir,
        "requested_cwd": cwd,
        "is_git": True,
        "audit_scope": audit_scope,
        "exit_code": exit_code,
        "verdict": "BLOCK" if exit_code == 2 else ("WARN_HIGH_RISK" if exit_code == 1 else "PASS"),
        "changed_count": checked_cnt,
        "checked_zero_unverified": checked_cnt == 0,
        "skipped_large_files": skipped_large,
        "blocks": dedup_blocks,
        "warnings": dedup_warn,
        "coverage_note": coverage_note,
    }


def _print_audit_summary(res):
    mode_s = "git" if res.get("is_git") else "non-git"
    scope_s = res.get("audit_scope") or mode_s
    print("[diff-audit] %s (%s, scope=%s, checked=%d, blocks=%d, warnings=%d)" % (
        res["verdict"], mode_s, scope_s, res["changed_count"], len(res["blocks"]), len(res["warnings"]),
    ))
    for b in res["blocks"]:
        print("  [BLOCK] %s" % b["detail"])
    for w in res["warnings"]:
        print("  [WARN]  %s" % w["detail"])
    if res.get("skipped_large_files"):
        print("  [NOTE]  跳过 %d 个超过 256KB 的未追踪/非Git文本文件（未做逐行扫描）: %s" % (
            len(res["skipped_large_files"]),
            ", ".join(x["path"] for x in res["skipped_large_files"][:5]),
        ))
    if res.get("checked_zero_unverified"):
        print("  [NOTE]  checked=0（未覆盖任何变更，不得把 PASS 视为已验证；如已提交请传 --since <开工SHA>）")
    if res["exit_code"] >= 1:
        print("  [ACTION] 命中高危或阻断改动 -> 首次写入或送审前请先 read_file 读取 references/high-risk.md，核实授权、隔离与异族双审。")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Fast read-only workspace risk & cleanliness auditor (Git & non-Git).")
    ap.add_argument("--cwd", default=".", help="Target project directory (Git repo or plain folder).")
    ap.add_argument("--since", default="", help="Git commit/ref at task start to audit net diff + staged index since then.")
    ap.add_argument("--allow-test-deletion-reason", default="", help="Explicit reason if test removal is intentional.")
    ap.add_argument("--save-baseline", default="", help="Save workspace SHA256 fingerprint before independent review (runs risk scan first).")
    ap.add_argument("--check-clean", default="", help="Verify zero source/sensitive mutations against a saved baseline JSON.")
    ap.add_argument("--json", action="store_true", help="Emit structured JSON output.")
    args = ap.parse_args(argv)

    try:
        if args.save_baseline:
            # Validate & audit BEFORE writing baseline so invalid --since or git errors never overwrite an existing baseline!
            risk_res = audit_workspace(
                args.cwd,
                allow_test_deletion_reason=args.allow_test_deletion_reason,
                since=args.since,
                exclude_paths=[args.save_baseline],
            )
            snap = snapshot_workspace(args.cwd, exclude_paths=[args.save_baseline])
            os.makedirs(os.path.dirname(os.path.abspath(args.save_baseline)), exist_ok=True)
            with open(args.save_baseline, "w", encoding="utf-8") as fh:
                json.dump(snap, fh, ensure_ascii=False, indent=2)
            if args.json:
                print(json.dumps({
                    "ok": risk_res["exit_code"] == 0,
                    "baseline_saved": True,
                    "is_git": snap["is_git"],
                    "baseline": os.path.abspath(args.save_baseline),
                    "manifest_sha256": snap["manifest_sha256"],
                    "tracked_files": len(snap["files"]),
                    "sensitive_files": len(snap["sensitive_files"]),
                    "risk_audit": risk_res,
                }, ensure_ascii=False))
            else:
                mode_s = "git" if snap["is_git"] else "non-git"
                print("[diff-audit] Baseline saved (%s, files=%d, sensitive=%d, manifest=%s) -> %s" % (
                    mode_s, len(snap["files"]), len(snap["sensitive_files"]),
                    snap["manifest_sha256"][:12], os.path.abspath(args.save_baseline),
                ))
                _print_audit_summary(risk_res)
            return risk_res["exit_code"]

        if args.check_clean:
            res = check_clean_against_baseline(args.cwd, args.check_clean)
            if args.json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            else:
                if res["clean"]:
                    print("[diff-audit] CLEAN: 审查期间源码与敏感文件零改动（manifest=%s）。" % str(res.get("current_manifest_sha256") or "")[:12])
                else:
                    print("[diff-audit] DIRTY: 审查期间检测到文件改动（审查结论作废）：")
                    for m in res["mutations"]:
                        print("  - %s" % m)
            return 0 if res["clean"] else 2

        res = audit_workspace(
            args.cwd,
            allow_test_deletion_reason=args.allow_test_deletion_reason,
            since=args.since,
        )
    except Exception as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print("[diff-audit] ERROR: %s" % exc, file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        _print_audit_summary(res)
    return res["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
