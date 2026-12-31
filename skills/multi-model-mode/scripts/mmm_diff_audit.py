#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fast read-only workspace risk & cleanliness auditor (zero external deps, supports Git & non-Git dirs).

Exit codes:
  0 = Clean / normal changes only (or clean workspace match under --check-clean)
  1 = High-risk warning (auth/privacy/delete-data/lock/tx/gateway/secret pattern detected -> verify real semantics)
  2 = Hard block (deleted test file, weakened/skipped tests without reason, or unexpected mutation under --check-clean)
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

HIGH_RISK_PATH_RE = re.compile(
    r"(?:^|/|_|-)(?:auth|oauth|rbac|acl|perm(?:ission)?s?|security|privacy|"
    r"billing|payment|stripe|ledger|wallet|withdraw|refund|"
    r"migration|migrations|schema|gateway|proxy|lock|mutex|tx|transaction|concurren)(?:$|/|[_.\-])",
    re.I,
)

SECRET_VALUE_RE = re.compile(
    r"(?:sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z\-_]{20,})"
)

HIGH_RISK_DIFF_PATTERNS = [
    ("sql_destructive", re.compile(r"\b(?:DROP\s+(?:TABLE|DATABASE|COLUMN|INDEX)|TRUNCATE\s+TABLE|DELETE\s+FROM)\b", re.I)),
    ("sql_alter_drop", re.compile(r"\bALTER\s+TABLE\b[^\n;]*\bDROP\b", re.I)),
    ("auth_bypass", re.compile(r"\b(?:allow_all|skip_auth|disable_auth|bypass_auth|verify\s*=\s*False|rejectUnauthorized\s*:\s*false)\b", re.I)),
    ("lock_or_tx", re.compile(r"\b(?:BEGIN\s+TRANSACTION|FOR\s+UPDATE|SELECT\s+[^\n]*FOR\s+UPDATE|threading\.(?:Lock|RLock)|asyncio\.Lock|atomic\.CompareAndSwap|sync\.Mutex|fcntl\.flock)\b")),
    ("unsafe_sandbox", re.compile(r"(?:danger-full-access|--dangerously-bypass-approvals-and-sandbox|chmod\s+777)")),
    ("possible_secret", SECRET_VALUE_RE),
]

SKIP_TEST_ADDED_RE = re.compile(
    r"(?:@unittest\.skip|@pytest\.mark\.skip|pytest\.skip\(|unittest\.SkipTest|"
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


def _run_git(cwd, *args):
    proc = subprocess.run(
        ["git", "-c", "core.quotepath=false", "-C", cwd, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return proc.returncode, proc.stdout, proc.stderr


def _redact_snippet(text, kind=""):
    if kind == "possible_secret":
        return "[REDACTED]"
    return SECRET_VALUE_RE.sub("[REDACTED]", text).strip()[:100]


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


def _is_test_file(rel):
    return bool(TEST_FILE_RE.search(_norm_rel(rel)))


def _is_sensitive_file(rel):
    return bool(SENSITIVE_FILE_RE.search(_norm_rel(rel)))


def _is_ignored_for_clean_check(rel):
    norm = _norm_rel(rel)
    parts = norm.split("/")
    return any(p in BASELINE_IGNORE_DIRS for p in parts)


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


def _scan_sensitive_files(cwd):
    sens = {}
    for rel, abs_p in _walk_workspace_files(cwd):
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


def snapshot_workspace(cwd):
    cwd = os.path.abspath(cwd)
    if not os.path.isdir(cwd):
        raise RuntimeError("Target directory does not exist: %s" % cwd)

    is_git, git_root = _resolve_git_root(cwd)
    base_dir = git_root if is_git else cwd
    files = {}
    head = ""

    if is_git:
        rc_h, head_out, _ = _run_git(base_dir, "rev-parse", "HEAD")
        head = head_out.strip() if rc_h == 0 else ""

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
            if os.path.isfile(abs_p):
                files[rel] = {"status": code, "sha256": _sha256_file(abs_p)}
            else:
                files[rel] = {"status": code, "sha256": None}
    else:
        for rel, abs_p in _walk_workspace_files(base_dir):
            if os.path.isfile(abs_p):
                try:
                    files[rel] = {"status": "NG", "sha256": _sha256_file(abs_p)}
                except OSError:
                    files[rel] = {"status": "NG", "sha256": None}

    sensitive_files = _scan_sensitive_files(base_dir)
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
    after = snapshot_workspace(cwd)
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
        if rel in b_files or rel in a_files:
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


def _collect_diff_text(base_dir):
    rc_h, _, _ = _run_git(base_dir, "rev-parse", "--verify", "HEAD")
    if rc_h == 0:
        rc, out, err = _run_git(base_dir, "diff", "HEAD", "--unified=0", "--no-color")
        if rc != 0:
            raise RuntimeError("git diff HEAD failed in %s: %s" % (base_dir, err.strip()))
        return out
    rc1, out1, err1 = _run_git(base_dir, "diff", "--cached", "--unified=0", "--no-color")
    if rc1 != 0:
        raise RuntimeError("git diff --cached failed in %s: %s" % (base_dir, err1.strip()))
    rc2, out2, err2 = _run_git(base_dir, "diff", "--unified=0", "--no-color")
    if rc2 != 0:
        raise RuntimeError("git diff failed in %s: %s" % (base_dir, err2.strip()))
    return out1 + "\n" + out2


def _looks_binary(abs_path):
    try:
        with open(abs_path, "rb") as fh:
            sample = fh.read(4096)
        return b"\x00" in sample
    except OSError:
        return True


def _audit_non_git_workspace(cwd):
    warnings = []
    scanned = 0
    for rel, abs_p in _walk_workspace_files(cwd):
        if not os.path.isfile(abs_p):
            continue
        scanned += 1
        if _is_test_file(rel):
            continue
        if HIGH_RISK_PATH_RE.search(rel):
            warnings.append({"kind": "high_risk_path", "path": rel, "detail": "文件路径涉及高危模块: %s" % rel})
        try:
            if os.path.getsize(abs_p) > 256 * 1024 or _looks_binary(abs_p):
                continue
            with open(abs_p, "r", encoding="utf-8", errors="replace") as fh:
                for lno, body in enumerate(fh, 1):
                    for kind, pat in HIGH_RISK_DIFF_PATTERNS:
                        if pat.search(body):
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
    return {
        "cwd": cwd,
        "is_git": False,
        "exit_code": exit_code,
        "verdict": "WARN_HIGH_RISK" if exit_code == 1 else "PASS",
        "changed_count": scanned,
        "blocks": [],
        "warnings": dedup_warn,
        "coverage_note": "非 Git 目录降级扫描：已检查高危路径与 256KB 内文本模式（无历史 diff 基线，无法比对删测）。",
    }


def audit_workspace(cwd, allow_test_deletion_reason=""):
    cwd = os.path.abspath(cwd)
    if not os.path.isdir(cwd):
        raise RuntimeError("Target directory does not exist: %s" % cwd)
    is_git, git_root = _resolve_git_root(cwd)
    if not is_git:
        return _audit_non_git_workspace(cwd)
    base_dir = git_root

    rc_s, st_out, st_err = _run_git(base_dir, "status", "--porcelain", "-uall")
    if rc_s != 0:
        raise RuntimeError("git status failed in %s: %s" % (base_dir, st_err.strip()))

    blocks = []
    warnings = []
    changed_files = []
    deleted_files = []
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
            changed_files.append(new_p)
            if _is_test_file(old_p) and not _is_test_file(new_p):
                deleted_files.append(old_p)
            continue
        rel = _norm_rel(raw_path.strip('"'))
        if _is_ignored_for_clean_check(rel):
            continue
        if x == "?" and y == "?":
            untracked_files.append(rel)
            changed_files.append(rel)
        elif "D" in (x, y):
            deleted_files.append(rel)
            changed_files.append(rel)
        else:
            changed_files.append(rel)

    # 1) Check deleted test files
    for rel in deleted_files:
        if _is_test_file(rel):
            item = {"kind": "deleted_test_file", "path": rel, "detail": "删除了测试文件: %s" % rel}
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

    # 3) Inspect unified diff line-by-line
    diff_text = _collect_diff_text(base_dir)
    cur_file = None
    test_assert_delta = {}

    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            cur_file = None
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
        if line.startswith("--- ") or line.startswith("@@") or not cur_file:
            continue
        if _is_ignored_for_clean_check(cur_file):
            continue
        is_test = _is_test_file(cur_file)
        if line.startswith("+"):
            body = line[1:]
            if is_test:
                if SKIP_TEST_ADDED_RE.search(body):
                    blocks.append({
                        "kind": "added_test_skip",
                        "path": cur_file,
                        "detail": "新增跳过测试标记: %s" % _redact_snippet(body),
                    })
                if ASSERT_LINE_RE.search(body):
                    test_assert_delta[cur_file] = test_assert_delta.get(cur_file, 0) + 1
            else:
                for kind, pat in HIGH_RISK_DIFF_PATTERNS:
                    if pat.search(body):
                        snippet = _redact_snippet(body, kind)
                        warnings.append({
                            "kind": kind,
                            "path": cur_file,
                            "detail": "改动命中高危模式 [%s]: %s" % (kind, snippet),
                        })
        elif line.startswith("-"):
            body = line[1:]
            if is_test and ASSERT_LINE_RE.search(body):
                test_assert_delta[cur_file] = test_assert_delta.get(cur_file, 0) - 1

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

    # 4) Inspect untracked text files (both skip markers in new tests and high-risk patterns in code)
    for rel in untracked_files:
        abs_p = os.path.join(base_dir, rel.replace("/", os.sep))
        if not os.path.isfile(abs_p) or os.path.getsize(abs_p) > 256 * 1024 or _looks_binary(abs_p):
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
                        if pat.search(body):
                            snippet = _redact_snippet(body, kind)
                            warnings.append({
                                "kind": kind,
                                "path": rel,
                                "detail": "新增文件第 %d 行命中高危模式 [%s]: %s" % (lno, kind, snippet),
                            })
                            break
        except OSError:
            pass

    # Deduplicate warnings by (kind, path)
    dedup_warn = []
    seen_w = set()
    for w in warnings:
        k = (w["kind"], w["path"])
        if k not in seen_w:
            seen_w.add(k)
            dedup_warn.append(w)

    exit_code = 2 if blocks else (1 if dedup_warn else 0)
    return {
        "cwd": base_dir,
        "requested_cwd": cwd,
        "is_git": True,
        "exit_code": exit_code,
        "verdict": "BLOCK" if exit_code == 2 else ("WARN_HIGH_RISK" if exit_code == 1 else "PASS"),
        "changed_count": len(set(changed_files)),
        "blocks": blocks,
        "warnings": dedup_warn,
        "coverage_note": "Git 工作区审计：覆盖追踪改动、未追踪文本文件与删测/跳测；外部服务/数据库副作用不在覆盖范围内。",
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="Fast read-only workspace risk & cleanliness auditor (Git & non-Git).")
    ap.add_argument("--cwd", default=".", help="Target project directory (Git repo or plain folder).")
    ap.add_argument("--allow-test-deletion-reason", default="", help="Explicit reason if test removal is intentional.")
    ap.add_argument("--save-baseline", default="", help="Save workspace SHA256 fingerprint before independent review.")
    ap.add_argument("--check-clean", default="", help="Verify zero source/sensitive mutations against a saved baseline JSON.")
    ap.add_argument("--json", action="store_true", help="Emit structured JSON output.")
    args = ap.parse_args(argv)

    try:
        if args.save_baseline:
            snap = snapshot_workspace(args.cwd)
            os.makedirs(os.path.dirname(os.path.abspath(args.save_baseline)), exist_ok=True)
            with open(args.save_baseline, "w", encoding="utf-8") as fh:
                json.dump(snap, fh, ensure_ascii=False, indent=2)
            if args.json:
                print(json.dumps({
                    "ok": True,
                    "is_git": snap["is_git"],
                    "baseline": os.path.abspath(args.save_baseline),
                    "manifest_sha256": snap["manifest_sha256"],
                    "tracked_files": len(snap["files"]),
                    "sensitive_files": len(snap["sensitive_files"]),
                }, ensure_ascii=False))
            else:
                mode_s = "git" if snap["is_git"] else "non-git"
                print("[diff-audit] Baseline saved (%s, files=%d, sensitive=%d, manifest=%s) -> %s" % (
                    mode_s, len(snap["files"]), len(snap["sensitive_files"]),
                    snap["manifest_sha256"][:12], os.path.abspath(args.save_baseline),
                ))
            return 0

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

        res = audit_workspace(args.cwd, allow_test_deletion_reason=args.allow_test_deletion_reason)
    except Exception as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print("[diff-audit] ERROR: %s" % exc, file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        mode_s = "git" if res.get("is_git") else "non-git"
        print("[diff-audit] %s (%s, checked=%d, blocks=%d, warnings=%d)" % (
            res["verdict"], mode_s, res["changed_count"], len(res["blocks"]), len(res["warnings"]),
        ))
        for b in res["blocks"]:
            print("  [BLOCK] %s" % b["detail"])
        for w in res["warnings"]:
            print("  [WARN]  %s" % w["detail"])
    return res["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
