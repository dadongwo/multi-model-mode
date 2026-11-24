# -*- coding: utf-8 -*-
"""mmm_retire.py：multi-model-mode 显式退役（--retire-list）与 xfail 放行（--release-xpass）辅助模块（跨平台 Windows/macOS/Linux 版）。

从主脚本 mmm-block 拆分出来，保持主脚本精简；仅在使用 --retire-list 或 --release-xpass 时按需加载。
"""
import errno, hashlib, io, json, os, shlex, shutil, stat, subprocess, tarfile, tempfile, time
from collections import Counter

try:
    import fcntl as _fcntl
except ImportError:
    _fcntl = None

MANIFEST = "backend/tests/xfail_manifest.txt"
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_O_BINARY = getattr(os, "O_BINARY", 0)


def _write_no_symlink(path, content):
    if os.path.islink(path):
        raise OSError(errno.ELOOP, "refusing symlink target", path)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | _O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)


def _read_no_symlink(path, max_bytes=32 * 1024 * 1024):
    if not os.path.lexists(path) or os.path.islink(path):
        return None
    try:
        fd = os.open(path, os.O_RDONLY | _O_NOFOLLOW | _O_NONBLOCK | _O_BINARY)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None
        if _fcntl is not None and _O_NONBLOCK:
            flags = _fcntl.fcntl(fd, _fcntl.F_GETFL)
            _fcntl.fcntl(fd, _fcntl.F_SETFL, flags & ~_O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            fd = -1
            raw = f.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raw = raw[:max_bytes]
        return raw.decode("utf-8", errors="replace")
    finally:
        if fd >= 0:
            os.close(fd)


def extract_git_archive(rev, dest_dir, cwd=None, timeout=900):
    """跨平台提取 git archive 到 dest_dir（避免 Windows GNU tar 将盘符 C: 误判为远端主机或缺失 /bin/sh）。"""
    os.makedirs(dest_dir, mode=0o700, exist_ok=True)
    proc = subprocess.Popen(
        ["git", "archive", "--format=tar", rev],
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        out_bytes, err_bytes = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise ValueError("git archive 超时（>%ss）：%s" % (timeout, rev))
    if proc.returncode != 0:
        raise ValueError("git archive 失败（rc=%d）：%s" % (proc.returncode, err_bytes.decode("utf-8", "replace").strip()))
    with tarfile.open(fileobj=io.BytesIO(out_bytes), mode="r:*") as tf:
        if hasattr(tarfile, "data_filter"):
            tf.extractall(dest_dir, filter="data")
        else:
            for member in tf.getmembers():
                m_dest = os.path.realpath(os.path.join(dest_dir, member.name))
                if os.path.commonpath([os.path.realpath(dest_dir), m_dest]) != os.path.realpath(dest_dir):
                    raise ValueError("tar 成员路径越界：" + member.name)
            tf.extractall(dest_dir)


def clone_tree_dir(src, dst, sh_fn=None, timeout=300):
    """跨平台克隆依赖目录（macOS 优先 APFS cp -c -R，Windows/Linux 回退 robocopy / copytree）。"""
    if not os.path.isdir(src) or os.path.lexists(dst):
        return False
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.name != "nt" and sh_fn is not None:
        r = sh_fn(["cp", "-c", "-R", src, dst], check=False, timeout=timeout)
        if r.returncode == 0 and os.path.isdir(dst):
            return True
        r2 = sh_fn(["cp", "-R", src, dst], check=False, timeout=timeout)
        if r2.returncode == 0 and os.path.isdir(dst):
            return True
    if os.name == "nt":
        r_robo = subprocess.run(
            ["robocopy", src, dst, "/E", "/SL", "/NFL", "/NDL", "/NJH", "/NJS", "/NC", "/NS", "/NP"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout,
        )
        if r_robo.returncode < 8 and os.path.isdir(dst):
            return True
    shutil.copytree(src, dst, symlinks=True)
    return os.path.isdir(dst)


def pop_release(a, die):
    ids, rest, i = [], [], 0
    while i < len(a):
        if a[i] == "--release-xpass":
            if i + 1 >= len(a) or a[i + 1].startswith("-"):
                die("--release-xpass 后面要跟测试 ID")
            ids.append(a[i + 1]); i += 2
        else:
            rest.append(a[i]); i += 1
    if len(set(ids)) != len(ids):
        die("--release-xpass 有重复 ID")
    return ids, rest


def manifest_id(line):
    if isinstance(line, bytes):
        line = line.decode("utf-8", "replace")
    return line.rstrip("\r\n").split("\t", 1)[0].strip()


def is_entry(l):
    t = l.decode("utf-8", "replace") if isinstance(l, bytes) else l
    return bool(t.strip()) and not t.startswith("#")


def manifest_blob(rev, sh, cwd=None):
    t = sh(["git", "cat-file", "-t", "%s:%s" % (rev, MANIFEST)], cwd=cwd, check=False)
    if t.returncode != 0 or t.stdout.strip() != "blob":
        return None
    r = subprocess.run(["git", "cat-file", "blob", "%s:%s" % (rev, MANIFEST)], cwd=cwd,
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    return r.stdout if r.returncode == 0 else None


def check_manifest_deletion(old_b, new_b, ids):
    errs = []
    if old_b is None:
        return ["父提交上没有普通文件 " + MANIFEST]
    if new_b is None:
        return ["当前提交/工作树上没有普通文件 " + MANIFEST + "（不许删整个清单）"]
    old = old_b.splitlines(keepends=True)
    new = new_b.splitlines(keepends=True)
    for i in ids:
        n = sum(1 for l in old if is_entry(l) and manifest_id(l) == i)
        if n != 1:
            errs.append("放行 ID 在父提交清单里出现 %d 次（要恰好 1 次）：%s" % (n, i))
    want = [l for l in old if not (is_entry(l) and manifest_id(l) in ids)]
    if new != want:
        added = [l.decode("utf-8", "replace") for l in new if l not in old]
        removed = [manifest_id(l) for l in old if l not in new and is_entry(l)]
        errs.append("清单改动不等于『只删放行 ID 那几行』（按字节、含行尾比）：实际删除 %s；新增/改动 %s" % (removed, added[:5]))
    return errs


def manifest_copies(args, git_fn, cwd=None):
    out = git_fn("diff", "--name-status", "--find-copies-harder", "-M30%", "-C30%", *args, cwd=cwd)
    return [l for l in out.splitlines() if l[:1] in "RC" and l.split("\t")[1:2] == [MANIFEST]]


def run_ids(rev, ids, runxfail, sh, codex_bin, py_bin, timeout=900, sandbox_runner=None):
    if sandbox_runner is None:
        raise ValueError("必须提供 sandbox_runner")
    ctrl_dir = tempfile.mkdtemp(prefix="mmm-release-ctrl-%s-%s-" % (rev[:12], "runxfail" if runxfail else "plain"))
    work_dir = tempfile.mkdtemp(prefix="mmm-release-work-%s-%s-" % (rev[:12], "runxfail" if runxfail else "plain"))
    src_dir = os.path.join(work_dir, "src")
    extract_git_archive(rev, src_dir, timeout=timeout)
    be_dir = os.path.join(src_dir, "backend")
    if os.path.islink(be_dir) or not os.path.isdir(be_dir):
        return {i: "backend目录异常或缺失" for i in ids}, ctrl_dir
    args = [py_bin, "-m", "pytest", "-p", "no:cacheprovider", "-o", "addopts=", "-rA"]
    if runxfail:
        args.append("--runxfail")
    args.extend(ids)
    sb = sandbox_runner(args, be_dir, ctrl_dir=ctrl_dir, timeout=timeout, allow_net=False)
    log = sb.stdout or ""
    ex = "exit=%d" % sb.returncode
    _write_no_symlink(os.path.join(ctrl_dir, "release-check.log"), log)
    _write_no_symlink(os.path.join(ctrl_dir, "release-check.exit"), ex + "\n")
    st = {}
    owner = []
    for l in log.splitlines():
        best = None
        for k in ("PASSED", "FAILED", "ERROR", "SKIPPED", "XFAIL", "XPASS"):
            for i in ids:
                pre = k + " " + i
                if (l == pre or l.startswith(pre + " - ")) and (best is None or len(i) > len(best[1])):
                    best = (k, i)
        if best:
            owner.append(best)
    for i in ids:
        hits = [k for k, j in owner if j == i]
        st[i] = hits[0] if len(hits) == 1 else ("结果%d条:%s" % (len(hits), "+".join(hits)) if hits else "没跑到")
    if sb.returncode != 0:
        for i in ids:
            st[i] = "运行异常(sandbox=%d,%s)/%s" % (sb.returncode, ex, st[i])
    return st, ctrl_dir


def verify_release(sha, base, ids, sh, git_fn, codex_bin, py_bin, timeout=900, sandbox_runner=None):
    errs = []
    old = manifest_blob(base, sh)
    new = manifest_blob(sha, sh)
    ns = [l for l in git_fn("diff", "--name-status", "--no-renames", base, sha).splitlines() if l]
    mst = [l.split("\t")[0] for l in ns if l.split("\t")[-1] == MANIFEST]
    if mst != ["M"]:
        errs.append("给了 --release-xpass，但 %s 在本块里的变化不是单纯修改（%s）" % (MANIFEST, mst or "没改"))
    cp = manifest_copies([base, sha], git_fn)
    if cp:
        errs.append("给了 --release-xpass，但清单被复制/改名到别处：%s" % "; ".join(cp))
    errs += check_manifest_deletion(old, new, ids)
    detail = {"ids": ids, "parent": base, "sha": sha}
    if errs:
        return errs, detail
    pst, pd = run_ids(base, ids, False, sh, codex_bin, py_bin, timeout=timeout, sandbox_runner=sandbox_runner)
    cst, cd = run_ids(sha, ids, True, sh, codex_bin, py_bin, timeout=timeout, sandbox_runner=sandbox_runner)
    detail.update(parent_status={i: pst.get(i, "没跑到") for i in ids},
                  current_runxfail={i: cst.get(i, "没跑到") for i in ids},
                  parent_dir=pd, current_dir=cd)
    for i in ids:
        if pst.get(i) != "XFAIL":
            errs.append("父提交 %s 上不是 XFAIL：%s（%s）" % (base[:7], i, pst.get(i, "没跑到")))
        if cst.get(i) != "PASSED":
            errs.append("当前提交 %s 上 --runxfail 没通过：%s（%s）" % (sha[:7], i, cst.get(i, "没跑到")))
    return errs, detail


def pop_retire(a):
    path, rest, errors, seen, i = None, [], [], 0, 0
    while i < len(a):
        if a[i] == "--retire-list":
            seen += 1
            if i + 1 == len(a) or a[i + 1].startswith("-"):
                errors.append("R2：--retire-list 后面要跟仓库内相对路径"); i += 1
            else:
                path = a[i + 1]; i += 2
        elif a[i] == "--release-xpass":
            errors.append("R6：--retire-list 与 --release-xpass 不可同时使用")
            i += 2 if i + 1 < len(a) and not a[i + 1].startswith("--") else 1
        else:
            rest.append(a[i]); i += 1
    if seen > 1: errors.append("R2：--retire-list 不能重复指定")
    return path, rest, errors


def retire_path(p):
    if not isinstance(p, str) or not p or p != p.strip() or "\\" in p or p.startswith(("/", "-")) or p.endswith("/"):
        return False
    parts = p.split("/")
    return all(part and part not in (".", "..") for part in parts) and parts[0] != ".git"


def tree_blob(rev, path, git_fn, cwd=None):
    if not retire_path(path): return None
    out = git_fn("ls-tree", "-z", rev, "--", path, cwd=cwd)
    for row in out.split("\x00"):
        if not row or "\t" not in row: continue
        meta, name = row.split("\t", 1)
        parts = meta.split()
        if name == path and len(parts) == 3 and parts[0] in ("100644", "100755") and parts[1] == "blob":
            r = subprocess.run(["git", "cat-file", "blob", parts[2]], cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            return r.stdout if r.returncode == 0 else None
    return None


def index_blob(wt, path, git_fn):
    if not retire_path(path): return None
    out = git_fn("ls-files", "--stage", "-z", "--", path, cwd=wt)
    for row in out.split("\x00"):
        if not row or "\t" not in row: continue
        meta, name = row.split("\t", 1)
        parts = meta.split()
        if name == path and len(parts) == 3 and parts[0] in ("100644", "100755") and parts[2] == "0":
            r = subprocess.run(["git", "cat-file", "blob", parts[1]], cwd=wt, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            return r.stdout if r.returncode == 0 else None
    return None


def worktree_blob(wt, path):
    if not retire_path(path): return None
    cur = wt
    for part in path.split("/"):
        cur = os.path.join(cur, part)
        if os.path.islink(cur): return None
    raw = _read_no_symlink(cur)
    return open(cur, "rb").read() if raw is not None else None


def load_retire(path, git_fn, cwd=None, rev=None):
    detail = {"path": path, "sha256": None, "errors": []}
    if not retire_path(path):
        detail["errors"].append("R2：退役明细路径必须是仓库内规范相对路径：%r" % (path,))
        return None, detail
    raw = tree_blob(rev, path, git_fn, cwd=cwd) if rev else worktree_blob(cwd, path)
    if raw is None:
        detail["errors"].append("R2：找不到普通文件退役明细：%s" % path)
        return None, detail
    detail["sha256"] = hashlib.sha256(raw).hexdigest()
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        detail["errors"].append("R2：退役明细不是合法 UTF-8 JSON：%s" % e)
        return None, detail
    if not isinstance(data, dict):
        detail["errors"].append("R2：退役明细顶层必须是 JSON 对象")
        return None, detail
    errs = []
    allowed_top = {"approved_by_boss", "approval_note", "backend", "vitest", "vitest_files"}
    extra = sorted(set(data) - allowed_top)
    if extra: errs.append("R2：退役明细有未知顶层字段：" + ", ".join(extra))
    if data.get("approved_by_boss") is not True: errs.append("R2：approved_by_boss 必须显式为布尔 true")
    note = data.get("approval_note")
    if not isinstance(note, str) or len(note.strip()) < 4: errs.append("R2：approval_note 必须是非空说明（至少 4 个字）")
    be, vt, vf = data.get("backend", []), data.get("vitest", []), data.get("vitest_files", [])
    if not all(isinstance(x, list) for x in (be, vt, vf)):
        errs.append("R2：backend / vitest / vitest_files 必须是数组")
    else:
        seen_be = set()
        for idx, row in enumerate(be):
            if not isinstance(row, dict) or set(row) - {"id", "xfail_manifest", "reason"}:
                errs.append("R3：backend[%d] 字段不合法" % idx); continue
            tid, xf, rsn = row.get("id"), row.get("xfail_manifest", False), row.get("reason")
            if not isinstance(tid, str) or "::" not in tid or tid != tid.strip() or any(c.isspace() for c in tid):
                errs.append("R3：backend[%d].id 必须是精确 pytest nodeid" % idx)
            elif tid in seen_be: errs.append("R3：backend 重复登记 ID：" + tid)
            else: seen_be.add(tid)
            if type(xf) is not bool: errs.append("R4：backend[%d].xfail_manifest 必须是布尔值" % idx)
            if not isinstance(rsn, str) or not rsn.strip(): errs.append("R3：backend[%d].reason 不能为空" % idx)
        seen_vt = set()
        for idx, row in enumerate(vt):
            if not isinstance(row, dict) or set(row) - {"file", "name", "reason"}:
                errs.append("R5：vitest[%d] 字段不合法" % idx); continue
            f, nm, rsn = row.get("file"), row.get("name"), row.get("reason")
            if not retire_path(f): errs.append("R5：vitest[%d].file 必须是 web/ 下的规范相对路径" % idx)
            if not isinstance(nm, str) or not nm.strip(): errs.append("R5：vitest[%d].name 不能为空" % idx)
            if isinstance(f, str) and isinstance(nm, str):
                key = (f, nm)
                if key in seen_vt: errs.append("R5：vitest 重复登记：%s :: %s" % key)
                seen_vt.add(key)
            if not isinstance(rsn, str) or not rsn.strip(): errs.append("R5：vitest[%d].reason 不能为空" % idx)
        seen_vf = set()
        for idx, f in enumerate(vf):
            if not retire_path(f): errs.append("R5：vitest_files[%d] 必须是 web/ 下的规范相对路径" % idx)
            elif f in seen_vf: errs.append("R5：vitest_files 重复登记：" + f)
            else: seen_vf.add(f)
        uncovered = seen_vf - {r.get("file") for r in vt if isinstance(r, dict)}
        if uncovered: errs.append("R5：vitest_files 中的文件也必须在 vitest 逐条列出其全部用例：" + ", ".join(sorted(uncovered)))
        if not be and not vt and not vf: errs.append("R2：退役明细至少要登记一条 backend 或 vitest 退役项")
    detail["errors"] += errs
    if errs: return None, detail
    norm = {"approved_by_boss": True, "approval_note": note.strip(),
            "backend": [{"id": r["id"], "xfail_manifest": r.get("xfail_manifest", False), "reason": r["reason"].strip()} for r in be],
            "vitest": [{"file": r["file"], "name": r["name"], "reason": r["reason"].strip()} for r in vt],
            "vitest_files": list(vf)}
    detail.update(approval_note=norm["approval_note"], backend_count=len(norm["backend"]),
                  xfail_manifest_count=sum(r["xfail_manifest"] for r in norm["backend"]),
                  vitest_count=len(norm["vitest"]), vitest_files_count=len(norm["vitest_files"]))
    return norm, detail


def check_retire_manifest(data, old_b, new_b):
    ids = [r["id"] for r in data["backend"] if r["xfail_manifest"]]
    if not ids:
        return [] if old_b == new_b else ["R4：未登记 xfail_manifest=true 的退役项，禁止修改 " + MANIFEST]
    return ["R4：" + e for e in check_manifest_deletion(old_b, new_b, ids)]


def compare_retire_backend(data, base_ids, cur_ids):
    want = {r["id"] for r in data["backend"]}
    cur_set = set(cur_ids)
    actual_removed = sorted(base_ids - cur_set)
    errors = []
    missing_base = sorted(want - base_ids)
    still_present = sorted(want & cur_set)
    unlisted = sorted(set(actual_removed) - want)
    dup = sorted(k for k, n in Counter(cur_ids).items() if n > 1)
    if missing_base: errors.append("R3：登记的后端测试在基准里本来就不存在：" + ", ".join(missing_base[:10]))
    if still_present: errors.append("R3：登记退役的后端测试仍在当前套件里：" + ", ".join(still_present[:10]))
    if unlisted: errors.append("R3：实际少掉的后端测试未登记（%d 条）：%s" % (len(unlisted), ", ".join(unlisted[:10])))
    if dup: errors.append("R3：当前后端收集出现重复 nodeid：" + ", ".join(dup[:10]))
    return {"declared": sorted(want), "actual_removed": actual_removed, "errors": errors}


def compare_retire_vitest(data, old_rows, new_rows):
    old_cnt = Counter((r["file"], r["name"]) for r in old_rows)
    new_cnt = Counter((r["file"], r["name"]) for r in new_rows)
    want = {(r["file"], r["name"]) for r in data["vitest"]}
    errors = []
    dup_old = [k for k, n in old_cnt.items() if n > 1 and k in want]
    dup_new = [k for k, n in new_cnt.items() if n > 1]
    if dup_old: errors.append("R5：基准 vitest 存在同名同文件重复用例，无法精确核对退役：" + repr(dup_old[:5]))
    if dup_new: errors.append("R5：当前 vitest 存在同名同文件重复用例：" + repr(dup_new[:5]))
    old_set, new_set = set(old_cnt), set(new_cnt)
    missing_base = sorted(want - old_set)
    still_present = sorted(want & new_set)
    unlisted = sorted((old_set - new_set) - want)
    if missing_base: errors.append("R5：登记的 vitest 用例在基准里不存在：" + repr(missing_base[:5]))
    if still_present: errors.append("R5：登记退役的 vitest 用例仍在当前套件里：" + repr(still_present[:5]))
    if unlisted: errors.append("R5：实际少掉的 vitest 用例未登记（%d 条）：%s" % (len(unlisted), repr(unlisted[:5])))
    old_files = {r["file"] for r in old_rows}
    new_files = {r["file"] for r in new_rows}
    want_files = set(data["vitest_files"])
    actual_gone_files = old_files - new_files
    if want_files - old_files: errors.append("R5：vitest_files 在基准 vitest 列表里不存在：" + ", ".join(sorted(want_files - old_files)))
    if want_files & new_files: errors.append("R5：vitest_files 仍在当前 vitest 列表里：" + ", ".join(sorted(want_files & new_files)))
    if actual_gone_files - want_files: errors.append("R5：实际减少的 vitest 测试文件未在 vitest_files 登记：" + ", ".join(sorted(actual_gone_files - want_files)))
    return {"declared_count": len(want), "actual_removed_count": len(old_set - new_set),
            "declared_files": sorted(want_files), "actual_removed_files": sorted(actual_gone_files), "errors": errors}


def check_retire_file_trees(data, base, sha, git_fn):
    errors = []
    for f in data["vitest_files"]:
        if tree_blob(base, "web/" + f, git_fn) is None: errors.append("R5：登记文件在基准不是普通文件：" + f)
        if git_fn("ls-tree", sha, "--", "web/" + f): errors.append("R5：登记文件仍在 SHA 的树里：" + f)
    return errors


def run_vitest_list(rev, gate_dir, label, sh, repo_root, codex_bin, node_bin, timeout=900, sandbox_runner=None, allow_net=False):
    ctrl_dir = os.path.join(gate_dir, "retire-vitest-" + label)
    work_dir = tempfile.mkdtemp(prefix="mmm-retire-vt-%s-%s-" % (label, rev[:12]))
    src_dir = os.path.join(work_dir, "src")
    detail = {"sha": rev, "dir": ctrl_dir, "json": os.path.join(ctrl_dir, "vitest-list.json")}
    try:
        os.makedirs(ctrl_dir, mode=0o700, exist_ok=True)
        extract_git_archive(rev, src_dir, timeout=timeout)
        web_dir = os.path.join(src_dir, "web")
        nm_dst = os.path.join(web_dir, "node_modules")
        if os.path.islink(web_dir) or not os.path.isdir(web_dir) or os.path.lexists(nm_dst):
            raise ValueError("副本准备失败：web 目录异常或已含 node_modules")
        nm_src = os.path.join(repo_root, "web", "node_modules")
        if not clone_tree_dir(nm_src, nm_dst, sh_fn=sh, timeout=timeout):
            raise ValueError("副本准备失败：无法复制 web/node_modules")
        if sandbox_runner is None:
            raise ValueError("必须提供 sandbox_runner")
        npx_cmd = "npx.cmd" if os.name == "nt" else "npx"
        if node_bin and os.path.isdir(node_bin):
            cand_npx = os.path.join(node_bin, npx_cmd)
            if os.path.isfile(cand_npx):
                npx_cmd = cand_npx
        sb = sandbox_runner([npx_cmd, "vitest", "list", "--json"], web_dir, ctrl_dir=ctrl_dir, timeout=timeout, allow_net=allow_net, separate_stderr=True)
        detail["sandbox_exit"] = sb.returncode
        raw_json = sb.stdout or ""
        err_txt = getattr(sb, "stderr", "") or ""
        ex = "list_exit=%d" % sb.returncode
        detail["exit"] = ex
        _write_no_symlink(os.path.join(ctrl_dir, "sandbox.log"), raw_json)
        if err_txt:
            _write_no_symlink(os.path.join(ctrl_dir, "vitest-list.err"), err_txt)
        if sb.returncode != 0:
            raise ValueError("运行失败（sandbox=%s，%s）：%s" % (sb.returncode, ex, (err_txt or raw_json)[-400:]))
        if not raw_json.strip():
            raise ValueError("vitest-list.json 输出为空")
        _write_no_symlink(detail["json"], raw_json)
        rows = json.loads(raw_json)
        if not isinstance(rows, list): raise ValueError("list --json 顶层必须是列表")
        result = []
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("file"), str) or not isinstance(row.get("name"), str) or not row["name"].strip():
                raise ValueError("list --json 条目缺少 file/name：%s" % row)
            web = os.path.realpath(os.path.join(src_dir, "web"))
            f = os.path.realpath(os.path.join(web, row["file"]))
            if os.path.commonpath([web, f]) != web:
                raise ValueError("list --json 文件不在 web/ 内：" + row["file"])
            f = os.path.relpath(f, web).replace("\\", "/")
            if not retire_path(f): raise ValueError("list --json 文件不在 web/ 内：" + f)
            result.append({"file": f, "name": row["name"]})
        return result, detail, []
    except (ValueError, OSError, UnicodeError) as e:
        return [], detail, ["R5：%s 的 vitest list 失败：%s" % (rev, e)]


def retire_limits(bl, data):
    adjusted = dict(bl); errors = []
    for k, n in (("xfail_max", sum(r["xfail_manifest"] for r in data["backend"])),
                 ("vitest_files_min", len(data["vitest_files"])), ("vitest_tests_min", len(data["vitest"]))):
        v = bl.get(k)
        if type(v) is not int or v < n:
            errors.append("R4/R5：基线 %s=%s 无法扣除登记的 %d 条" % (k, v, n))
        else: adjusted[k] = v - n
    return adjusted, errors


def git_bytes(*a, cwd=None):
    return subprocess.run(["git", "--literal-pathspecs", *a], cwd=cwd, text=False,
                          check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout


def retire_snapshot_entry(path, rev=None, cwd=None):
    if rev is None:
        meta = git_bytes("ls-files", "--stage", "-z", "--", path, cwd=cwd)
    else:
        meta = git_bytes("ls-tree", "-z", rev, "--", path, cwd=cwd)
    entries = [row.split(b"\t", 1) for row in meta.split(b"\x00") if row]
    exact = [head.split() for head, name in entries if name == path]
    if not exact and rev is None and any(name.startswith(path + b"/") for _, name in entries):
        return b"040000", None
    if len(exact) != 1:
        raise ValueError("路径 %r 不存在或条目不唯一" % os.fsdecode(path))
    fields = exact[0]
    if len(fields) != 3 or (rev is None and fields[2] != b"0"):
        raise ValueError("路径 %r 的快照元数据无效或 index 未合并" % os.fsdecode(path))
    mode, oid = (fields[0], fields[1]) if rev is None else (fields[0], fields[2])
    if mode not in (b"040000", b"100644", b"100755", b"120000"):
        raise ValueError("路径 %r 的条目类型不支持（mode=%s）" % (os.fsdecode(path), os.fsdecode(mode)))
    return mode, oid


def retire_snapshot_blobs(path, rev=None, cwd=None):
    path = os.fsencode(path)
    pending, resolved, seen, links = path.split(b"/"), [], set(), 0
    while pending:
        state = (tuple(resolved), tuple(pending))
        if state in seen: raise ValueError("symlink 环（路径 %r）" % os.fsdecode(b"/".join(resolved + pending)))
        seen.add(state)
        part = pending.pop(0)
        if part in (b"", b"."): continue
        if part == b"..":
            if not resolved: raise ValueError("symlink 目标跑出仓库根")
            resolved.pop()
            continue
        prefix = b"/".join(resolved + [part])
        mode, oid = retire_snapshot_entry(prefix, rev=rev, cwd=cwd)
        if mode == b"040000":
            resolved.append(part)
            continue
        raw = git_bytes("cat-file", "blob", oid, cwd=cwd)
        if not pending: yield prefix, raw
        if mode == b"120000":
            links += 1
            if links > 40: raise ValueError("symlink 解析超过 40 次（路径 %r）" % os.fsdecode(prefix))
            if raw.startswith(b"/"): raise ValueError("绝对路径 symlink 目标（路径 %r）" % os.fsdecode(prefix))
            if not raw or b"\x00" in raw: raise ValueError("symlink 目标为空或包含 NUL（路径 %r）" % os.fsdecode(prefix))
            pending = raw.split(b"/") + pending
        elif pending:
            raise ValueError("路径 %r 不是目录，无法继续解析" % os.fsdecode(prefix))
        else:
            return
    raise ValueError("路径 %r 解析结果是目录，无法读取普通文件内容" % os.fsdecode(b"/".join(resolved)))


def retire_manifest_copies(args, old, new, git_fn, rev=None, cwd=None):
    errors = []
    cp = manifest_copies(args, git_fn, cwd=cwd)
    if cp: errors.append("R4：清单被复制/改名：" + "; ".join(cp))
    try:
        out = git_bytes("diff", "--name-only", "--no-renames", "--diff-filter=AMT", "-z", *args, cwd=cwd)
    except (OSError, subprocess.CalledProcessError) as e:
        errors.append("R4：无法读取新增/修改/类型变化路径：%s" % e)
        return errors
    lines = {line for line in (new or b"").splitlines() if line.strip()}
    for path in out.split(b"\x00"):
        if not path or path == os.fsencode(MANIFEST): continue
        try:
            for resolved, raw in retire_snapshot_blobs(path, rev=rev, cwd=cwd):
                label = repr(os.fsdecode(path))
                if resolved != path: label += "（解析到 %r）" % os.fsdecode(resolved)
                if old is not None and raw == old:
                    errors.append("R4：文件 %s 与旧清单 blob 逐字节相同" % label)
                elif new is not None and raw == new:
                    errors.append("R4：文件 %s 与新清单 blob 逐字节相同" % label)
                elif lines and lines <= set(raw.splitlines()):
                    errors.append("R4：文件 %s 按行包含新清单全部非空行" % label)
        except (ValueError, OSError, subprocess.CalledProcessError) as e:
            errors.append("R4：文件 %r 无法读取快照内容：%s" % (os.fsdecode(path), e))
    return errors


def retire_gate_base(sha, merge_base, git_fn, sh):
    if merge_base != sha:
        return merge_base, "merge-base", []
    parents = git_fn("rev-list", "--parents", "-n", "1", sha).split()[1:]
    if len(parents) != 2:
        return None, "first-parent", ["R1：SHA 已在 integration 中，但必须恰好有 2 个父提交（实际 %d 个），无法确定退役基准" % len(parents)]
    first = parents[0]
    if sh(["git", "merge-base", "--is-ancestor", first, "integration"], check=False).returncode != 0:
        return None, "first-parent", ["R1：第一父 %s 不是 integration 的祖先，无法确定退役基准" % first]
    return first, "first-parent", []
