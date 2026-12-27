# -*- coding: utf-8 -*-
"""Orca live-view observer bridge for multi-model-mode (fail-open UI projection).

Security & reliability invariants:
- Never weakens mmm-block isolation, audit logs, exit codes, or formal verdicts.
- Never opens raw runner logs/stderr/out from the viewer; writes strictly allowlisted,
  sanitized observation events into a private UI directory outside repo/worktree/out.
- Never blocks the engine watchdog loop: stream events go into a bounded non-blocking
  queue drained by a daemon writer thread, opening regular files only (no symlinks/FIFOs).
- Viewer launch command carries only a validated 16-hex watch_key (no chcp, no &&,
  no user-controlled paths/names/prompts).
- All Orca CLI invocations drain stdout continuously (preventing pipe buffer deadlocks),
  enforce strict argument validation, bound timeouts, clean up process trees, and fail open.

Scope boundaries (single-host same-user observer):
- Ancestor symlink/junction checks prior to os.open() are best-effort single-user guards
  and do not defend against concurrent directory-replacement races by another process
  running under the same user account.
- On Windows, orphaned grandchild processes left after an Orca CLI wrapper exits are not
  reclaimed via Job Objects.
"""
import contextlib
import hashlib
import json
import os
import queue
import re
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time

_IS_WIN = (os.name == "nt")
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)

WATCH_KEY_RE = re.compile(r"^[0-9a-f]{16}$")
SAFE_RUN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")
_SAFE_SELECTOR_RE = re.compile(r"^(?:id|path|name|branch):[A-Za-z0-9_.:/\\@+-]{1,260}$")
_CMD_META_CHARS = frozenset('&|<>^%!"\r\n\x00')
_UNSAFE_CMD_CHARS = frozenset('&|<>^%;`$"\r\n\x00')

_ANSI_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_ANSI_CSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_ANSI_ESC_RE = re.compile(r"\x1b[@-Z\\-_]")
_CTL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]+")

_PATH_TOOLS = frozenset({
    "read", "edit", "write", "grep", "find", "ls",
    "read_file", "view_file", "edit_file", "write_file",
    "grep_search", "find_by_name", "list_dir",
})
_CMD_TOOLS = frozenset({"bash", "run_command", "shell", "exec"})
_KNOWN_EXTRA_TOOLS = frozenset({
    "search", "glob", "think", "todo", "ask",
    "grok_web_search", "grok_x_keyword_search", "grok_x_semantic_search",
    "grok_x_user_search", "grok_x_thread_fetch",
})
_SAFE_CMD_PROGS = frozenset({
    "pytest", "python", "python3", "git", "npm", "pnpm", "yarn",
    "node", "npx", "cargo", "go", "mvn", "gradle", "rg", "tsc", "vitest", "jest",
})
_PATH_ARG_KEYS = (
    "path", "Path", "file", "File", "dir",
    "DirectoryPath", "SearchPath", "AbsolutePath",
)
_SAFE_BASENAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,32}$")
_SENSITIVE_NAME_RE = re.compile(
    r"(?:nonce|sha256|token|api[_-]?key|password|passwd|bearer|sk-|agt_codex|adm_sc_|mmm_ro_guard|canary|[0-9a-f]{16,})",
    re.I,
)
_SENSITIVE_TEXT_RE = re.compile(
    r"(?:MMM_RO_GUARD_ACTIVE|nonce=\S+|sha256=\S+|agt_codex_[A-Za-z0-9._-]{4,}|adm_sc_[A-Za-z0-9._-]{4,}|sk-[A-Za-z0-9._-]{6,}|"
    r"(?:api[_-]?key|token|password|passwd|bearer)\s*[:=]\s*\S+)",
    re.I,
)

_PROCESS_LOCKS = {}
_PROCESS_LOCKS_MU = threading.Lock()


def strip_control_and_ansi(text, max_len=160):
    """Remove all ANSI CSI/OSC sequences and control chars, collapsing whitespace."""
    if text is None:
        return ""
    s = str(text)
    s = _ANSI_OSC_RE.sub("", s)
    s = _ANSI_CSI_RE.sub("", s)
    s = _ANSI_ESC_RE.sub("", s)
    s = _CTL_RE.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if max_len is not None and max_len > 0 and len(s) > max_len:
        s = s[:max_len]
    return s


def _redact_sensitive(text, max_len=160):
    s = strip_control_and_ansi(text, max_len=max_len)
    if not s:
        return ""
    return _SENSITIVE_TEXT_RE.sub("[redacted]", s)[:max_len]


def sanitize_tool_summary(tool_name, args):
    """Build a strict allowlisted, non-leaking short summary for a tool call.

    Unknown tool names are mapped to 'custom_tool' so runner-supplied tool names
    cannot leak secrets or canary values. File basenames are restricted to short,
    non-sensitive ASCII identifiers.
    """
    raw_tname = strip_control_and_ansi(tool_name or "", max_len=40).lower()
    if raw_tname in _PATH_TOOLS:
        tname = raw_tname
        if isinstance(args, dict):
            target = None
            for key in _PATH_ARG_KEYS:
                val = args.get(key)
                if isinstance(val, str) and val.strip():
                    target = val.strip()
                    break
            if target:
                norm = target.replace("\\", "/").rstrip("/")
                base = strip_control_and_ansi(os.path.basename(norm) if norm else "", max_len=64)
                if base and base not in (".", ".."):
                    if (_SAFE_BASENAME_RE.match(base)
                            and not _SENSITIVE_NAME_RE.search(base)
                            and not _SENSITIVE_TEXT_RE.search(base)):
                        return "%s:%s" % (tname, base)
                    return "%s:<file>" % tname
        return tname
    if raw_tname in _CMD_TOOLS:
        tname = raw_tname
        if isinstance(args, dict):
            raw_cmd = args.get("command") or args.get("CommandLine") or args.get("cmd")
            if isinstance(raw_cmd, str) and raw_cmd.strip():
                first = raw_cmd.strip().split()[0].strip("\"'")
                prog = os.path.basename(first.replace("\\", "/")).lower()
                if prog.endswith(".exe") or prog.endswith(".cmd"):
                    prog = prog[:-4]
                if prog in _SAFE_CMD_PROGS:
                    return "%s:%s" % (tname, prog)
        return tname
    if raw_tname in _KNOWN_EXTRA_TOOLS:
        return raw_tname
    return "custom_tool"


def _normalize_match_path(path):
    """Normalize local/POSIX/Windows paths consistently for boundary-safe matching."""
    if not path:
        return ""
    raw = str(path).strip()
    if raw.startswith("\\\\?\\"):
        raw = raw[4:]
    is_win_drive = bool(re.match(r"^[A-Za-z]:[/\\]", raw))
    if not is_win_drive and not raw.startswith("/"):
        raw = os.path.abspath(os.path.expanduser(raw))
    if os.path.exists(raw):
        try:
            raw = os.path.realpath(raw)
        except OSError:
            pass
    if raw.startswith("\\\\?\\"):
        raw = raw[4:]
    norm = raw.replace("\\", "/")
    norm = re.sub(r"/+", "/", norm)
    if len(norm) > 1 and not re.match(r"^[A-Za-z]:/$", norm):
        norm = norm.rstrip("/")
    if _IS_WIN or is_win_drive:
        norm = norm.lower()
    return norm


def _paths_overlap(path_a, path_b):
    """Return True if normalized path_a and path_b are equal or one contains the other."""
    na = _normalize_match_path(path_a)
    nb = _normalize_match_path(path_b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    pa = na if na.endswith("/") else (na + "/")
    pb = nb if nb.endswith("/") else (nb + "/")
    return na.startswith(pb) or nb.startswith(pa)


def compute_watch_key(path):
    """Return deterministic 16-char lowercase hex key for a worktree path."""
    norm = _normalize_match_path(path) or "default"
    return hashlib.sha256(norm.encode("utf-8", errors="replace")).hexdigest()[:16]


def build_viewer_command(python_exe, viewer_script, watch_key):
    """Construct an injection-free single command for Orca terminal create."""
    wk = str(watch_key or "")
    if not WATCH_KEY_RE.match(wk):
        raise ValueError("invalid watch_key: %r" % (watch_key,))
    py = str(python_exe or "").strip()
    vs = str(viewer_script or "").strip()
    if not py or not vs:
        raise ValueError("python_exe and viewer_script must be non-empty")
    for label, val in (("python_exe", py), ("viewer_script", vs)):
        if any(ch in _UNSAFE_CMD_CHARS or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in val):
            raise ValueError("unsafe characters in %s: %r" % (label, val))
    return '"%s" -I -X utf8 -u "%s" --watch-key %s' % (py, vs, wk)


def _is_link_or_reparse(path, fail_closed=False):
    try:
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode):
            return True
        if _IS_WIN:
            if getattr(st, "st_reparse_tag", 0) or (getattr(st, "st_file_attributes", 0) & 0x0400):
                return True
    except OSError:
        return bool(fail_closed)
    return False


def _has_unsafe_ancestor(path):
    """Check every existing component from filesystem root down to path for symlinks/junctions."""
    cur = os.path.abspath(path)
    seen = set()
    while cur and cur not in seen:
        seen.add(cur)
        if os.path.lexists(cur) and _is_link_or_reparse(cur):
            return True
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return False


def _pid_alive(pid):
    try:
        pid_i = int(pid)
    except (TypeError, ValueError):
        return False
    if pid_i <= 0:
        return False
    if _IS_WIN:
        try:
            import ctypes
            import ctypes.wintypes as wt
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            h = k32.OpenProcess(0x1000, False, pid_i)
            if not h:
                return ctypes.get_last_error() == 5
            try:
                code = wt.DWORD()
                if k32.GetExitCodeProcess(h, ctypes.byref(code)):
                    return code.value == 259
                return False
            finally:
                k32.CloseHandle(h)
        except Exception:
            return False
    try:
        os.kill(pid_i, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def _pid_create_time(pid):
    """Return process creation timestamp (100ns ticks on Windows) to mitigate PID reuse."""
    try:
        pid_i = int(pid)
    except (TypeError, ValueError):
        return None
    if pid_i <= 0 or not _IS_WIN:
        return None
    try:
        import ctypes
        import ctypes.wintypes as wt
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        h = k32.OpenProcess(0x1000, False, pid_i)
        if not h:
            return None
        try:
            ct, et, kt, ut = wt.FILETIME(), wt.FILETIME(), wt.FILETIME(), wt.FILETIME()
            if k32.GetProcessTimes(h, ctypes.byref(ct), ctypes.byref(et), ctypes.byref(kt), ctypes.byref(ut)):
                return int((ct.dwHighDateTime << 32) | ct.dwLowDateTime)
        finally:
            k32.CloseHandle(h)
    except Exception:
        return None
    return None


def _orca_runtime_likely_alive(env=None):
    e = os.environ if env is None else env
    candidates = []
    if _IS_WIN:
        appdata = e.get("APPDATA") or os.path.expanduser("~/AppData/Roaming")
        candidates.append(os.path.join(appdata, "orca", "orca-runtime.json"))
    else:
        home = e.get("HOME") or os.path.expanduser("~")
        candidates.append(os.path.join(home, "Library", "Application Support", "orca", "orca-runtime.json"))
        candidates.append(os.path.join(home, ".config", "orca", "orca-runtime.json"))
    for p in candidates:
        if os.path.isfile(p) and not _is_link_or_reparse(p):
            try:
                data = json.load(open(p, encoding="utf-8"))
                pid = data.get("pid") if isinstance(data, dict) else None
                if pid and _pid_alive(pid):
                    return True
            except Exception:
                continue
    return False


_ORCA_FORBIDDEN_SCRIPT_EXTS = frozenset({
    ".cmd", ".bat", ".ps1", ".sh", ".bash", ".zsh", ".ksh", ".csh", ".fish",
    ".vbs", ".js", ".mjs", ".cjs", ".py", ".pl", ".rb", ".php",
})
_ORCA_POSIX_NATIVE_MAGICS = (
    b"\x7fELF",
    b"\xfe\xed\xfa\xce",
    b"\xce\xfa\xed\xfe",
    b"\xfe\xed\xfa\xcf",
    b"\xcf\xfa\xed\xfe",
    b"\xca\xfe\xba\xbe",
    b"\xbe\xba\xfe\xca",
    b"\xca\xfe\xba\xbf",
    b"\xbf\xba\xfe\xca",
)


def _has_unsafe_link_or_reparse_ancestor(path):
    """Fail-closed raw-path ancestor check using platform-native separators (POSIX: '/' only; Windows: '/' or '\\')."""
    if not isinstance(path, str) or not path or not os.path.isabs(path):
        return True
    raw_segs = re.split(r"[\\/]+", path) if _IS_WIN else path.split("/")
    if any(seg in (".", "..") for seg in raw_segs):
        return True
    if _IS_WIN:
        drive, tail = os.path.splitdrive(path)
        parts = [seg for seg in re.split(r"[\\/]+", tail) if seg]
        cur = (drive + os.sep) if drive else os.sep
    else:
        parts = [seg for seg in path.split("/") if seg]
        cur = "/"
    prefixes = [cur]
    for seg in parts:
        cur = os.path.join(cur, seg)
        prefixes.append(cur)
    for pref in prefixes:
        if _is_link_or_reparse(pref, fail_closed=True):
            return True
    return False


def _is_valid_orca_cli_command_path(raw_cmd):
    """Validate ORCA_CLI_COMMAND strictly as one absolute regular non-symlink native executable path."""
    if not isinstance(raw_cmd, str) or not raw_cmd or raw_cmd != raw_cmd.strip():
        return None
    cand = raw_cmd
    if not os.path.isabs(cand):
        return None
    if any(ch in _UNSAFE_CMD_CHARS or ch in _CMD_META_CHARS or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cand):
        return None
    # Reject flag/argument-bearing strings (e.g. "C:\\...\\orca.exe --flag") and raw traversal/symlink ancestors
    if _has_unsafe_link_or_reparse_ancestor(cand) or not os.path.isfile(cand):
        return None
    ext = os.path.splitext(cand)[1].lower()
    if ext in _ORCA_FORBIDDEN_SCRIPT_EXTS:
        return None
    if _IS_WIN:
        if ext != ".exe":
            return None
    else:
        if not os.access(cand, os.X_OK):
            return None
        try:
            with open(cand, "rb") as fh:
                hdr = fh.read(4)
            if len(hdr) != 4 or hdr not in _ORCA_POSIX_NATIVE_MAGICS:
                return None
        except OSError:
            return None
    return cand


def find_orca_bin(env=None):
    """Locate trusted Orca CLI binary. Rejects relative/symlink MMM_ORCA_BIN and unsafe ORCA_CLI_COMMAND.

    Precedence: MMM_ORCA_BIN -> validated ORCA_CLI_COMMAND -> PATH -> known Windows install path.
    On Windows, automatic discovery (and ORCA_CLI_COMMAND) only accepts files whose final extension is .exe;
    explicit MMM_ORCA_BIN overrides pointing to .cmd/.bat are validated for shell metacharacters before execution.
    """
    e = os.environ if env is None else env
    override = e.get("MMM_ORCA_BIN")
    if override is not None and str(override).strip():
        cand = str(override).strip()
        if not os.path.isabs(cand):
            return None
        if _is_link_or_reparse(cand) or not os.path.isfile(cand):
            return None
        return cand
    cli_cmd = e.get("ORCA_CLI_COMMAND")
    if cli_cmd is not None and str(cli_cmd).strip():
        valid_cli = _is_valid_orca_cli_command_path(str(cli_cmd))
        if valid_cli:
            return valid_cli
        # Explicit unsafe/malformed ORCA_CLI_COMMAND fails closed rather than silently falling through to unrelated PATH binaries.
        return None
    path_val = e.get("PATH")
    names = ("orca.exe",) if _IS_WIN else ("orca",)
    for name in names:
        found = shutil.which(name, path=path_val)
        if (found and os.path.isabs(found) and os.path.isfile(found)
                and not _is_link_or_reparse(found)
                and (not _IS_WIN or os.path.splitext(found)[1].lower() == ".exe")):
            return found
    if _IS_WIN:
        local_app = e.get("LOCALAPPDATA") or os.path.expanduser("~/AppData/Local")
        cand = os.path.join(local_app, "Programs", "orca", "resources", "bin", "orca.exe")
        if os.path.isfile(cand) and not _is_link_or_reparse(cand):
            return cand
    return None


def _is_explicit_ui_activation(cli_flag=None, env=None):
    if cli_flag is True:
        return True
    if cli_flag is False:
        return False
    e = os.environ if env is None else env
    raw = str(e.get("MMM_ORCA_UI") or "").strip().lower()
    return raw in ("on", "1", "true", "yes")


def resolve_ui_mode(cli_flag=None, env=None):
    """Resolve effective UI mode as strictly 'on' or 'off'."""
    e = os.environ if env is None else env
    if cli_flag is True:
        return "on"
    if cli_flag is False:
        return "off"
    raw = str(e.get("MMM_ORCA_UI") or "").strip().lower()
    if raw in ("on", "1", "true", "yes"):
        return "on"
    if raw in ("off", "0", "false", "no"):
        return "off"
    if e.get("PYTEST_CURRENT_TEST"):
        return "off"
    test_mode = str(e.get("MMM_TEST_MODE") or "").strip().lower()
    if test_mode and test_mode not in ("0", "false", "no", "off"):
        return "off"
    ci_val = str(e.get("CI") or "").strip().lower()
    if ci_val and ci_val not in ("0", "false", "no"):
        return "off"
    if _orca_runtime_likely_alive(e) and find_orca_bin(e):
        return "on"
    return "off"


def match_worktree(business_path, worktrees):
    """Match business_path against Orca worktrees with strict path component boundaries.

    Returns (kind, worktree_dict | None) where kind in ('exact', 'parent', 'none').
    Duplicate exact path matches with distinct selectors are treated as ambiguous ('none', None).
    """
    norm_b = _normalize_match_path(business_path)
    if not norm_b or not worktrees:
        return ("none", None)
    exact_matches = []
    best_parent = None
    best_parent_len = -1
    for wt in worktrees:
        if not isinstance(wt, dict):
            continue
        wpath = wt.get("path") or ((wt.get("git") or {}).get("path") if isinstance(wt.get("git"), dict) else "")
        norm_w = _normalize_match_path(wpath)
        if not norm_w:
            continue
        if norm_b == norm_w:
            exact_matches.append(wt)
            continue
        prefix = norm_w if norm_w.endswith("/") else (norm_w + "/")
        if norm_b.startswith(prefix) and len(norm_w) > best_parent_len:
            best_parent = wt
            best_parent_len = len(norm_w)
    if exact_matches:
        if len(exact_matches) == 1:
            return ("exact", exact_matches[0])
        sels = {_worktree_selector(w) for w in exact_matches}
        if len(sels) == 1 and None not in sels:
            return ("exact", exact_matches[0])
        return ("none", None)
    if best_parent is not None:
        return ("parent", best_parent)
    return ("none", None)


def _iter_guard_paths(business_path):
    if not business_path:
        return []
    if isinstance(business_path, (list, tuple, set)):
        return [str(p) for p in business_path if p]
    return [str(business_path)]


def private_ui_root(env=None, business_path=None):
    """Return private UI storage root outside repo/worktree/out, rejecting links & overlap."""
    e = os.environ if env is None else env
    custom = str(e.get("MMM_ORCA_UI_DIR") or "").strip()
    if custom:
        if not os.path.isabs(custom) or any(ord(c) < 0x20 for c in custom):
            return None
        root = os.path.abspath(custom)
    elif _IS_WIN:
        base = e.get("LOCALAPPDATA") or os.path.expanduser("~/AppData/Local")
        root = os.path.abspath(os.path.join(base, "mmm-live-ui"))
    else:
        home = e.get("HOME") or os.path.expanduser("~")
        root = os.path.abspath(os.path.join(home, ".cache", "mmm-live-ui"))
    if _has_unsafe_ancestor(root):
        return None
    for gp in _iter_guard_paths(business_path):
        if _paths_overlap(root, gp):
            return None
    return root


def _watch_dir(watch_key, env=None, business_path=None):
    if not WATCH_KEY_RE.match(str(watch_key or "")):
        return None
    root = private_ui_root(env, business_path=business_path)
    if not root:
        return None
    watches_dir = os.path.join(root, "watches")
    wdir = os.path.join(watches_dir, watch_key)
    if _has_unsafe_ancestor(wdir):
        return None
    try:
        os.makedirs(wdir, mode=0o700, exist_ok=True)
    except OSError:
        return None
    if _has_unsafe_ancestor(wdir):
        return None
    return wdir


def _open_regular_file_fd(path, flags, mode=0o600):
    if _has_unsafe_ancestor(path):
        return None
    open_flags = flags | _O_NOFOLLOW
    if hasattr(os, "O_NONBLOCK"):
        open_flags |= os.O_NONBLOCK
    if hasattr(os, "O_BINARY"):
        open_flags |= os.O_BINARY
    try:
        fd = os.open(path, open_flags, mode)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            os.close(fd)
            return None
    except OSError:
        try:
            os.close(fd)
        except OSError:
            pass
        return None
    return fd


def _append_jsonl_safe(path, record):
    """Append one compact JSON line to a regular non-symlink file with bounded retry."""
    line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
    data = line.encode("utf-8", errors="replace")
    for attempt in range(3):
        fd = _open_regular_file_fd(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND)
        if fd is not None:
            try:
                view = memoryview(data)
                written = 0
                while written < len(data):
                    n = os.write(fd, view[written:])
                    if n <= 0:
                        return False
                    written += n
                return True
            except PermissionError:
                pass
            except OSError:
                return False
            finally:
                try:
                    os.close(fd)
                except OSError:
                    pass
        if attempt < 2:
            time.sleep(0.02 * (attempt + 1))
    return False


def _read_json_safe(path):
    for attempt in range(3):
        fd = _open_regular_file_fd(path, os.O_RDONLY)
        if fd is not None:
            try:
                chunks = []
                total = 0
                while total < 1048576:
                    b = os.read(fd, 65536)
                    if not b:
                        break
                    chunks.append(b)
                    total += len(b)
                obj = json.loads(b"".join(chunks).decode("utf-8", errors="replace"))
                return obj if isinstance(obj, dict) else {}
            except PermissionError:
                pass
            except Exception:
                return {}
            finally:
                try:
                    os.close(fd)
                except OSError:
                    pass
        if not os.path.exists(path):
            return {}
        if attempt < 2:
            time.sleep(0.02 * (attempt + 1))
    return {}


def _write_json_atomic_safe(path, obj):
    if _has_unsafe_ancestor(path):
        return False
    tmp = "%s.tmp-%d-%d-%d" % (path, os.getpid(), threading.get_ident(), int(time.monotonic() * 1e6))
    payload = (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    fd = _open_regular_file_fd(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    if fd is None:
        return False
    try:
        view = memoryview(payload)
        written = 0
        while written < len(payload):
            n = os.write(fd, view[written:])
            if n <= 0:
                return False
            written += n
    except OSError:
        return False
    finally:
        try:
            os.close(fd)
        except OSError:
            pass
    try:
        for attempt in range(3):
            try:
                if _is_link_or_reparse(path):
                    return False
                os.replace(tmp, path)
                return True
            except PermissionError:
                if attempt < 2:
                    time.sleep(0.02 * (attempt + 1))
            except OSError:
                break
    finally:
        if os.path.lexists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return False


@contextlib.contextmanager
def _watch_mutex(watch_dir, timeout=1.5, cancel_event=None):
    """Acquire both in-process and cross-process non-blocking mutex; yield acquired bool."""
    if not watch_dir or _has_unsafe_ancestor(watch_dir):
        yield False
        return
    with _PROCESS_LOCKS_MU:
        tlock = _PROCESS_LOCKS.setdefault(watch_dir, threading.Lock())
    deadline = time.monotonic() + max(0.2, float(timeout))
    got_tlock = False
    while time.monotonic() < deadline:
        if cancel_event is not None and cancel_event.is_set():
            break
        if tlock.acquire(blocking=False):
            got_tlock = True
            break
        time.sleep(0.02)
    if not got_tlock:
        yield False
        return

    lock_file = os.path.join(watch_dir, "pane.lock")
    fd = None
    got_flock = False
    try:
        fd = _open_regular_file_fd(lock_file, os.O_CREAT | os.O_RDWR, 0o600)
        if fd is not None:
            while time.monotonic() < deadline:
                if cancel_event is not None and cancel_event.is_set():
                    break
                try:
                    if not _IS_WIN:
                        import fcntl
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    else:
                        import msvcrt
                        os.lseek(fd, 0, os.SEEK_SET)
                        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    got_flock = True
                    break
                except OSError:
                    time.sleep(0.03)
        yield got_flock
    finally:
        if fd is not None:
            if got_flock:
                try:
                    if _IS_WIN:
                        import msvcrt
                        os.lseek(fd, 0, os.SEEK_SET)
                        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
            try:
                os.close(fd)
            except OSError:
                pass
        tlock.release()


def _minimal_orca_env(env):
    """Build a minimal environment for invoking trusted orca CLI (no mmm tokens)."""
    src = os.environ if env is None else env
    keep = (
        "PATH", "PATHEXT", "SYSTEMROOT", "COMSPEC", "WINDIR", "TEMP", "TMP",
        "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA",
        "HOME", "USER", "LANG", "LC_ALL", "MMM_ORCA_UI_DIR", "MMM_ORCA_BIN",
        "ORCA_ENVIRONMENT",
    )
    out = {}
    for k in keep:
        v = src.get(k)
        if v is not None:
            out[k] = v
    out["PYTHONIOENCODING"] = "utf-8"
    return out


def _kill_proc_tree(proc):
    if proc is None:
        return
    try:
        pid = proc.pid
        if _IS_WIN and pid and pid > 1:
            sys32 = os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32")
            tk_exe = os.path.join(sys32, "taskkill.exe")
            if os.path.isfile(tk_exe) and not _is_link_or_reparse(tk_exe, fail_closed=True):
                subprocess.run(
                    [tk_exe, "/F", "/T", "/PID", str(pid)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=2.0,
                    check=False,
                )
        elif not _IS_WIN and pid and pid > 1:
            try:
                os.killpg(os.getpgid(pid), signal.SIGKILL)
            except OSError:
                pass
    except Exception:
        pass
    try:
        if proc.poll() is None:
            proc.kill()
    except Exception:
        pass
    try:
        proc.wait(timeout=1.0)
    except Exception:
        pass


def _args_safe_for_bin(orca_bin, args):
    is_batch = _IS_WIN and os.path.splitext(orca_bin)[1].lower() in (".cmd", ".bat")
    if is_batch and any(ch in _CMD_META_CHARS for ch in str(orca_bin)):
        return False
    for idx, a in enumerate(args):
        s = str(a)
        if "\r" in s or "\n" in s or "\x00" in s:
            return False
        if is_batch:
            prev = str(args[idx - 1]) if idx > 0 else ""
            # Only --command is permitted to carry balanced double quotes around trusted paths.
            if prev == "--command":
                if any(ch in '&|<>^%!\r\n\x00' for ch in s):
                    return False
            else:
                if any(ch in _CMD_META_CHARS for ch in s):
                    return False
    return True


def _run_orca_json(orca_bin, args, env, timeout=2.5, cwd=None, cancel_event=None, proc_slot=None):
    """Invoke Orca CLI safely with continuous stdout draining (no pipe buffer deadlock)."""
    if not orca_bin:
        return None
    if cancel_event is not None and cancel_event.is_set():
        return None
    if not _args_safe_for_bin(orca_bin, args):
        return None
    trusted_default_cwd = os.path.dirname(os.path.realpath(__file__))
    safe_cwd = cwd if (cwd and os.path.isdir(cwd)) else trusted_default_cwd
    argv = [orca_bin] + [str(a) for a in args]
    proc = None
    chunks = []
    reader_t = None
    try:
        popen_kw = {
            "cwd": safe_cwd,
            "env": _minimal_orca_env(env),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.DEVNULL,
        }
        if not _IS_WIN:
            popen_kw["start_new_session"] = True
        proc = subprocess.Popen(argv, **popen_kw)
        if proc_slot is not None:
            proc_slot[0] = proc

        def _drain_stdout():
            total = 0
            try:
                assert proc.stdout is not None
                while True:
                    block = proc.stdout.read(8192)
                    if not block:
                        break
                    if total < 2097152:
                        chunks.append(block)
                        total += len(block)
            except Exception:
                pass
            finally:
                try:
                    if proc.stdout is not None:
                        proc.stdout.close()
                except OSError:
                    pass

        reader_t = threading.Thread(target=_drain_stdout, daemon=True)
        reader_t.start()

        deadline = time.monotonic() + max(0.2, float(timeout))
        while proc.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                _kill_proc_tree(proc)
                return None
            rem = deadline - time.monotonic()
            if rem <= 0:
                _kill_proc_tree(proc)
                return None
            try:
                proc.wait(timeout=min(0.05, rem))
                break
            except subprocess.TimeoutExpired:
                continue

        reader_t.join(timeout=0.5)
        if proc.returncode != 0:
            return None
        text = b"".join(chunks).decode("utf-8", errors="replace").strip()
        if not text:
            return None
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else None
    except Exception:
        _kill_proc_tree(proc)
        return None
    finally:
        if proc_slot is not None and proc_slot[0] is proc:
            proc_slot[0] = None
        if proc is not None and proc.poll() is None:
            _kill_proc_tree(proc)
        if reader_t is not None and reader_t.is_alive():
            reader_t.join(timeout=0.2)
        if not _IS_WIN and proc is not None and reader_t is not None and reader_t.is_alive():
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            reader_t.join(timeout=0.2)


def _status_ok(obj):
    if not isinstance(obj, dict) or obj.get("ok") is not True:
        return False
    if obj.get("running") is True:
        return True
    res = obj.get("result")
    if isinstance(res, dict):
        app = res.get("app") if isinstance(res.get("app"), dict) else {}
        rt = res.get("runtime") if isinstance(res.get("runtime"), dict) else {}
        if app.get("running") is True or rt.get("reachable") is True:
            return True
    return False


def _extract_worktrees(obj):
    """Return list of worktrees, or None when the query failed or payload is malformed."""
    if not isinstance(obj, dict) or obj.get("ok") is not True:
        return None
    if isinstance(obj.get("worktrees"), list):
        return obj["worktrees"]
    res = obj.get("result")
    if isinstance(res, dict) and isinstance(res.get("worktrees"), list):
        return res["worktrees"]
    return None


def _extract_terminals(obj):
    """Return list of terminals, or None when the query itself failed."""
    if not isinstance(obj, dict) or obj.get("ok") is not True:
        return None
    if isinstance(obj.get("terminals"), list):
        return obj["terminals"]
    res = obj.get("result")
    if isinstance(res, dict) and isinstance(res.get("terminals"), list):
        return res["terminals"]
    return None


def _extract_created_handle(obj):
    if not isinstance(obj, dict) or obj.get("ok") is not True:
        return None
    res = obj.get("result")
    if isinstance(res, dict):
        term = res.get("terminal")
        if isinstance(term, dict):
            h = term.get("handle") or term.get("id")
            if h:
                return str(h)
    term2 = obj.get("terminal")
    if isinstance(term2, dict):
        h = term2.get("handle") or term2.get("id")
        if h:
            return str(h)
    if obj.get("handle") or obj.get("id"):
        return str(obj.get("handle") or obj.get("id"))
    return None


def _terminal_alive(term):
    if not isinstance(term, dict):
        return False
    if term.get("alive") is False:
        return False
    if term.get("exitCode") is not None or term.get("exit_code") is not None:
        return False
    for key in ("status", "state"):
        st = str(term.get(key) or "").strip().lower()
        if st in ("exited", "closed", "dead", "terminated"):
            return False
    return True


def _worktree_selector(wt):
    if not isinstance(wt, dict):
        return None
    wid = wt.get("id")
    if wid:
        sel = "id:%s" % str(wid)
        if _SAFE_SELECTOR_RE.match(sel) and ".." not in sel:
            return sel
    wpath = wt.get("path")
    if wpath:
        sel = "path:%s" % str(wpath).replace("\\", "/")
        if _SAFE_SELECTOR_RE.match(sel) and ".." not in sel:
            return sel
    return None


def _worktree_path_of(wt):
    if not isinstance(wt, dict):
        return ""
    return str(wt.get("path") or ((wt.get("git") or {}).get("path") if isinstance(wt.get("git"), dict) else "") or "")


def _trusted_python_exe():
    if sys.executable and os.path.isfile(sys.executable):
        return os.path.abspath(sys.executable)
    return shutil.which("python.exe" if _IS_WIN else "python3") or sys.executable


def _viewer_script_path():
    return os.path.abspath(os.path.join(os.path.dirname(os.path.realpath(__file__)), "mmm_live_view.py"))


_ATTENTION_OFF_VALUES = frozenset({"0", "off", "false", "no"})
_ARB_HARD_STOP_DECISIONS = frozenset({"REJECT", "STOP", "BLOCK", "ESCALATE"})


def _needs_attention(
    source,
    role,
    final_status,
    reason,
    review_verdict,
    isolation_verified,
    env=None,
    *,
    arbitration_decision=None,
    arbitration_valid=None,
    arbitrator_independent=None,
):
    """Return True only for audited block_run outcomes needing explicit human attention in Orca.

    Asymmetric signaling contract:
    - Only formal block runs (source == 'block_run') may trigger --unread.
    - Fires on:
      1) audited boundary_violation / reviewer_write_violation,
      2) engine-verified isolated reviewer FAIL,
      3) quota exhaustion/rate-limit error (final_status == 'error' and reason == 'quota'),
      4) verified, independent, isolated current-run arbitrator hard-stop ruling
         (REJECT / STOP / BLOCK / ESCALATE).
    - Suppressed cleanly when MMM_ORCA_ATTENTION is set to 0/off/false/no.
    """
    e = os.environ if env is None else env
    if str(e.get("MMM_ORCA_ATTENTION") or "").strip().lower() in _ATTENTION_OFF_VALUES:
        return False
    if source != "block_run":
        return False
    if reason in ("boundary_violation", "reviewer_write_violation"):
        return True
    if final_status == "error" and reason == "quota":
        return True
    if role == "arbitrator":
        return (
            final_status == "ok"
            and reason == "normal"
            and isolation_verified is True
            and arbitration_valid is True
            and arbitrator_independent is True
            and isinstance(arbitration_decision, str)
            and arbitration_decision in _ARB_HARD_STOP_DECISIONS
        )
    return (
        role in ("reviewer", "grok-reviewer")
        and final_status == "ok"
        and reason == "normal"
        and review_verdict == "FAIL"
        and isolation_verified is True
    )


class OrcaLiveSession:
    """Best-effort, fail-open live observer projecting allowlisted progress into Orca."""

    def __init__(self, worktree_path, env=None, cli_flag=None, dry_run=False, orca_timeout=2.5, guard_paths=None):
        self.worktree_path = str(worktree_path or "")
        self._guard_paths = [self.worktree_path] + [str(p) for p in (guard_paths or []) if p]
        self._env = dict(os.environ if env is None else env)
        self._cli_flag = cli_flag
        self._dry_run = bool(dry_run)
        self._orca_timeout = float(orca_timeout)
        self.watch_key = compute_watch_key(self.worktree_path)
        self._explicit_mode = _is_explicit_ui_activation(cli_flag=cli_flag, env=self._env)
        self.mode = "off" if self._dry_run else resolve_ui_mode(cli_flag=cli_flag, env=self._env)
        self.enabled = (self.mode == "on")

        self._watch_dir = None
        self._events_path = None
        self._state_path = None
        self._events_mu = threading.Lock()
        self._closed = False
        self._start_rec = None

        self._run_id = None
        self._role = ""
        self._model = ""
        self._source = ""
        self._block = None
        self._started_at = None
        self._finished = False
        self._tool_count = 0
        self._thinking_chars = 0
        self._last_think_emit = 0.0

        self._ready_event = threading.Event()
        self._cancel_event = threading.Event()
        self._active_proc = [None]
        self._bg_thread = None
        self._event_q = queue.Queue(maxsize=64)
        self._writer_gate = threading.Event()
        self._writer_stop = threading.Event()
        self._writer_thread = None

        self._orca_bin = None
        self._matched_kind = "none"
        self._matched_selector = None
        self._orca_ok = False
        self._terminal_handle = None

    def _enqueue_record(self, rec):
        if self._closed:
            return
        try:
            self._event_q.put_nowait(rec)
        except queue.Full:
            pass

    def _writer_loop(self):
        # Hold progress writes until background worktree overlap check finishes.
        while not self._writer_gate.is_set():
            if self._writer_stop.is_set() or self._closed:
                return
            self._writer_gate.wait(timeout=0.05)
        while True:
            if self._closed:
                break
            try:
                rec = self._event_q.get(timeout=0.1)
            except queue.Empty:
                if self._writer_stop.is_set() or self._closed:
                    break
                continue
            try:
                with self._events_mu:
                    if not self._closed and self._events_path:
                        _append_jsonl_safe(self._events_path, rec)
            except Exception:
                pass
            finally:
                self._event_q.task_done()

    def diagnostic_summary(self):
        """Return concise single-line Orca connection / worktree-match / attention status."""
        if self._orca_ok and self._matched_kind == "exact":
            att_muted = str(self._env.get("MMM_ORCA_ATTENTION") or "").strip().lower() in _ATTENTION_OFF_VALUES
            return "Orca: connected | worktree: exact | attention: %s" % ("muted" if att_muted else "enabled")
        if self._matched_kind == "parent":
            return "Orca: parent match | observation only | attention: disabled"
        return "Orca: unmatched | observation skipped"

    def _rebind_watch_key(self, new_key, matched_path=None):
        if not new_key or not WATCH_KEY_RE.match(new_key):
            return False
        check_paths = list(self._guard_paths) + ([str(matched_path)] if matched_path else [])
        if private_ui_root(self._env, business_path=check_paths) is None:
            with self._events_mu:
                if self._closed:
                    return False
                self._closed = True
                self._events_path = None
            return False
        with self._events_mu:
            if self._closed:
                return False
            if new_key == self.watch_key and self._events_path is not None:
                return True
        new_wdir = _watch_dir(new_key, env=self._env, business_path=check_paths)
        if not new_wdir:
            return False
        new_ep = os.path.join(new_wdir, "events.jsonl")
        new_sp = os.path.join(new_wdir, "state.json")
        with self._events_mu:
            if self._closed:
                return False
            self.watch_key = new_key
            self._watch_dir = new_wdir
            self._events_path = new_ep
            self._state_path = new_sp
            if self._start_rec:
                _append_jsonl_safe(new_ep, dict(self._start_rec))
        return True

    def start(self, run_id, role, model, source="block_run", block=None, family=None,
              parent_pid=None, isolation_requested=None, max_think_min=None, title=None):
        """Record sanitized start event and asynchronously ensure a single Orca viewer pane."""
        if not self.enabled or self._dry_run:
            self._ready_event.set()
            return False
        try:
            rid = strip_control_and_ansi(run_id, max_len=64)
            if not SAFE_RUN_ID_RE.match(rid):
                rid = hashlib.sha256(str(run_id).encode("utf-8", errors="replace")).hexdigest()[:16]
            self._run_id = rid
            self._role = _redact_sensitive(role, max_len=32)
            self._model = _redact_sensitive(model, max_len=64)
            self._source = _redact_sensitive(source, max_len=32)
            self._block = _redact_sensitive(block, max_len=64) if block else None
            self._started_at = time.time()
            ppid = int(parent_pid) if parent_pid is not None else os.getpid()

            if private_ui_root(self._env, business_path=self._guard_paths) is None:
                self._ready_event.set()
                return False

            rec = {
                "event": "start",
                "ts": self._started_at,
                "run_id": self._run_id,
                "role": self._role,
                "model": self._model,
                "family": _redact_sensitive(family, max_len=24) if family else None,
                "block": self._block,
                "source": self._source,
                "parent_pid": ppid,
                "parent_create_time": _pid_create_time(ppid),
                "started_at": self._started_at,
                "isolation_requested": _redact_sensitive(isolation_requested, max_len=40) if isolation_requested else None,
                "max_think_min": float(max_think_min) if max_think_min is not None else None,
                "state": "running",
            }
            if title:
                rec["title"] = _redact_sensitive(title, max_len=80)
            self._start_rec = rec

            if self._explicit_mode:
                self._watch_dir = _watch_dir(self.watch_key, env=self._env, business_path=self._guard_paths)
                if not self._watch_dir:
                    self._ready_event.set()
                    return False
                self._events_path = os.path.join(self._watch_dir, "events.jsonl")
                self._state_path = os.path.join(self._watch_dir, "state.json")
                with self._events_mu:
                    if self._closed:
                        return False
                    _append_jsonl_safe(self._events_path, rec)

            self._writer_thread = threading.Thread(target=self._writer_loop, daemon=True)
            self._writer_thread.start()

            self._bg_thread = threading.Thread(target=self._ensure_orca_pane_bg, daemon=True)
            self._bg_thread.start()
            return True
        except Exception:
            self._ready_event.set()
            return False

    def wait_ready(self, timeout=5.0):
        return bool(self._ready_event.wait(max(0.0, float(timeout))))

    def _ensure_orca_pane_bg(self):
        deadline = time.monotonic() + max(2.5, self._orca_timeout * 3.2)
        overlap_checked = False
        try:
            orca_bin = find_orca_bin(self._env)
            if not orca_bin:
                # No Orca binary present; no Orca worktree overlap can occur.
                overlap_checked = True
                return
            self._orca_bin = orca_bin

            def _rem():
                return min(self._orca_timeout, max(0.2, deadline - time.monotonic()))

            def _call(cli_args, t=None):
                return _run_orca_json(
                    orca_bin, cli_args, self._env,
                    timeout=(t if t is not None else _rem()),
                    cancel_event=self._cancel_event,
                    proc_slot=self._active_proc,
                )

            st = _call(["status", "--json"])
            if not _status_ok(st):
                return
            if time.monotonic() >= deadline or self._cancel_event.is_set():
                return

            wt_resp = _call(["worktree", "list", "--json"])
            worktrees = _extract_worktrees(wt_resp)
            if worktrees is None:
                return
            kind, wt_obj = match_worktree(self.worktree_path, worktrees)
            if kind == "none" or not wt_obj:
                # Checked against all registered Orca worktrees: none matched.
                overlap_checked = True
                return

            # Canonicalize watch_key to the matched Orca worktree and enforce overlap guard.
            matched_wt_path = _worktree_path_of(wt_obj)
            if matched_wt_path:
                wt_key = compute_watch_key(matched_wt_path)
                if not self._rebind_watch_key(wt_key, matched_path=matched_wt_path):
                    return
            overlap_checked = True

            selector = _worktree_selector(wt_obj)
            if not selector:
                return
            self._matched_kind = kind
            self._matched_selector = selector

            with self._events_mu:
                cur_wdir = self._watch_dir
                cur_spath = self._state_path
                cur_wkey = self.watch_key

            with _watch_mutex(cur_wdir, timeout=min(1.5, _rem()), cancel_event=self._cancel_event) as acquired:
                if not acquired or time.monotonic() >= deadline or self._cancel_event.is_set():
                    return
                state = _read_json_safe(cur_spath)
                saved_handle = state.get("handle")
                tlist_resp = _call(["terminal", "list", "--worktree", selector, "--json"])
                terminals = _extract_terminals(tlist_resp)
                if terminals is None:
                    # Query failed: never assume empty and blindly create a duplicate pane.
                    return

                live_handles = {}
                existing_match = None
                for t in terminals:
                    if not _terminal_alive(t):
                        continue
                    h = t.get("handle") or t.get("id")
                    if h:
                        live_handles[str(h)] = t
                    cmd_txt = str(t.get("command") or "")
                    if ("--watch-key " + cur_wkey) in cmd_txt and h:
                        existing_match = str(h)

                reused = None
                if saved_handle and str(saved_handle) in live_handles:
                    reused = str(saved_handle)
                elif existing_match:
                    reused = existing_match

                if reused:
                    self._terminal_handle = reused
                    self._orca_ok = True
                    if state.get("handle") != reused:
                        state["handle"] = reused
                        state["watch_key"] = cur_wkey
                        state["worktree_id"] = wt_obj.get("id")
                        state["updated_at"] = time.time()
                        _write_json_atomic_safe(cur_spath, state)
                else:
                    if time.monotonic() >= deadline or self._cancel_event.is_set():
                        return
                    viewer_cmd = build_viewer_command(_trusted_python_exe(), _viewer_script_path(), cur_wkey)
                    create_args = [
                        "terminal", "create",
                        "--worktree", selector,
                        "--title", "MMM Live",
                    ]
                    if _IS_WIN:
                        create_args += ["--shell", "cmd.exe"]
                    create_args += ["--command", viewer_cmd, "--json"]
                    created = _call(create_args)
                    handle = _extract_created_handle(created)
                    if handle:
                        self._terminal_handle = handle
                        self._orca_ok = True
                        _write_json_atomic_safe(cur_spath, {
                            "handle": handle,
                            "watch_key": cur_wkey,
                            "worktree_id": wt_obj.get("id"),
                            "worktree_label": _redact_sensitive(
                                wt_obj.get("displayName") or wt_obj.get("name") or os.path.basename(matched_wt_path or self.worktree_path),
                                max_len=60,
                            ),
                            "updated_at": time.time(),
                        })

            if self._orca_ok and kind == "exact" and time.monotonic() < deadline and not self._cancel_event.is_set():
                comment = _redact_sensitive("[MMM] running %s %s" % (self._role, self._model), max_len=100)
                _call(["worktree", "set", "--worktree", selector, "--comment", comment, "--json"], t=min(0.8, _rem()))
        except Exception:
            pass
        finally:
            with self._events_mu:
                allow_writes = (overlap_checked and not self._closed and self._events_path is not None)
            if allow_writes:
                self._writer_gate.set()
            else:
                self._writer_stop.set()
            self._ready_event.set()

    def on_stream_event(self, ev_kind, tool_name=None, tool_args=None, delta_chars=0,
                        pure_thinking_sec=None, note=None):
        """Queue strictly allowlisted live progress events without blocking the watchdog."""
        if not self.enabled or self._dry_run or not self._run_id or self._finished:
            return
        try:
            now_t = time.time()
            if ev_kind == "thinking":
                self._thinking_chars += max(0, int(delta_chars or 0))
                if (now_t - self._last_think_emit) < 2.0:
                    return
                self._last_think_emit = now_t
                self._enqueue_record({
                    "event": "thinking",
                    "ts": now_t,
                    "run_id": self._run_id,
                    "thinking_chars": self._thinking_chars,
                    "thinking_elapsed_s": round(float(pure_thinking_sec or 0.0), 1),
                })
            elif ev_kind == "tool_start":
                self._tool_count += 1
                summary = sanitize_tool_summary(tool_name, tool_args)
                self._enqueue_record({
                    "event": "tool_start",
                    "ts": now_t,
                    "run_id": self._run_id,
                    "tool_count": self._tool_count,
                    "tool_summary": summary,
                })
            elif ev_kind == "tool_end":
                summary = sanitize_tool_summary(tool_name, None)
                self._enqueue_record({
                    "event": "tool_end",
                    "ts": now_t,
                    "run_id": self._run_id,
                    "tool_count": self._tool_count,
                    "tool_summary": summary,
                })
            elif ev_kind == "progress":
                rec = {
                    "event": "progress",
                    "ts": now_t,
                    "run_id": self._run_id,
                    "tool_count": self._tool_count,
                }
                if note:
                    rec["note"] = _redact_sensitive(note, max_len=80)
                self._enqueue_record(rec)
        except Exception:
            pass

    def _stop_background_tasks(self):
        self._cancel_event.set()
        try:
            if not self._ready_event.is_set() and self._active_proc[0] is not None:
                _kill_proc_tree(self._active_proc[0])
            if self._bg_thread is not None and self._bg_thread.is_alive():
                self._bg_thread.join(timeout=0.5)
        except Exception:
            pass
        self._writer_stop.set()
        try:
            if self._writer_thread is not None and self._writer_thread.is_alive():
                self._writer_thread.join(timeout=0.4)
        except Exception:
            pass

    def _claim_terminal_state(self):
        """Atomically claim the single terminal event slot under _events_mu."""
        with self._events_mu:
            if self._finished or self._closed:
                return False, None
            self._finished = True
            self._closed = True
            return True, self._events_path

    def finish(self, proc_rc, cli_rc, final_status, reason="normal",
               review_verdict=None, isolation_verified=None, elapsed_sec=None,
               arbitration_decision=None, arbitration_valid=None, arbitrator_independent=None):
        """Publish engine-verified final summary ONLY after formal exit audit is written."""
        if not self.enabled or self._dry_run or not self._run_id:
            return
        claimed, ep = self._claim_terminal_state()
        if not claimed:
            return
        self._stop_background_tasks()
        if ep is None:
            return
        try:
            now_t = time.time()
            elapsed = elapsed_sec if elapsed_sec is not None else (
                round(max(0.0, now_t - self._started_at), 2) if self._started_at else 0.0
            )
            rec = {
                "event": "done",
                "ts": now_t,
                "run_id": self._run_id,
                "role": self._role,
                "model": self._model,
                "block": self._block,
                "source": self._source,
                "proc_rc": int(proc_rc) if proc_rc is not None else None,
                "cli_rc": int(cli_rc) if cli_rc is not None else None,
                "final_status": _redact_sensitive(final_status, max_len=32),
                "reason": _redact_sensitive(reason or "normal", max_len=48),
                "review_verdict": _redact_sensitive(review_verdict, max_len=24) if review_verdict else None,
                "arbitration_decision": (
                    _redact_sensitive(arbitration_decision, max_len=24)
                    if isinstance(arbitration_decision, str) and arbitration_decision else None
                ),
                "arbitration_valid": arbitration_valid if isinstance(arbitration_valid, bool) else None,
                "arbitrator_independent": arbitrator_independent if isinstance(arbitrator_independent, bool) else None,
                "isolation_verified": isolation_verified if isinstance(isolation_verified, bool) else None,
                "tool_count": self._tool_count,
                "elapsed_sec": round(float(elapsed), 2),
            }
            with self._events_mu:
                cur_ep = self._events_path
                if not cur_ep:
                    return
                _append_jsonl_safe(cur_ep, rec)

            if (self._ready_event.is_set() and self._orca_ok
                    and self._matched_kind == "exact" and self._matched_selector and self._orca_bin):
                tag_txt = rec["review_verdict"] or rec["arbitration_decision"] or (
                    "quota" if (final_status == "error" and reason == "quota") else None
                )
                verdict_part = (" (%s)" % tag_txt) if tag_txt else ""
                comment = _redact_sensitive(
                    "[MMM] %s%s %s %s" % (rec["final_status"], verdict_part, self._role, self._model),
                    max_len=100,
                )
                args = ["worktree", "set", "--worktree", self._matched_selector, "--comment", comment]
                if _needs_attention(
                    self._source,
                    self._role,
                    final_status,
                    reason,
                    review_verdict,
                    isolation_verified,
                    env=self._env,
                    arbitration_decision=arbitration_decision,
                    arbitration_valid=arbitration_valid,
                    arbitrator_independent=arbitrator_independent,
                ):
                    args.append("--unread")
                args.append("--json")
                _run_orca_json(
                    self._orca_bin,
                    args,
                    self._env,
                    timeout=0.8,
                )
        except Exception:
            pass

    def abort(self, reason="interrupted"):
        """Mark run interrupted and stop any in-flight UI background activity."""
        if not self.enabled or self._dry_run or not self._run_id:
            return
        claimed, ep = self._claim_terminal_state()
        if not claimed:
            return
        self._stop_background_tasks()
        if ep is None:
            return
        try:
            rec = {
                "event": "aborted",
                "ts": time.time(),
                "run_id": self._run_id,
                "role": self._role,
                "model": self._model,
                "block": self._block,
                "source": self._source,
                "reason": _redact_sensitive(reason, max_len=48),
            }
            with self._events_mu:
                cur_ep = self._events_path
                if cur_ep:
                    _append_jsonl_safe(cur_ep, rec)
        except Exception:
            pass


def sync_worktree_lifecycle(business_path, workspace_status=None, comment=None, env=None, cli_flag=None):
    """Best-effort one-way lifecycle hint for exact-matched Orca worktrees only.

    Only sets terminal 'completed' status (monotonic) or updates comment; never
    issues non-atomic read-modify-write status downgrades from late callers.
    """
    e = os.environ if env is None else env
    if resolve_ui_mode(cli_flag=cli_flag, env=e) != "on":
        return False
    try:
        orca_bin = find_orca_bin(e)
        if not orca_bin:
            return False
        wt_resp = _run_orca_json(orca_bin, ["worktree", "list", "--json"], e, timeout=1.5)
        worktrees = _extract_worktrees(wt_resp)
        if worktrees is None:
            return False
        kind, wt_obj = match_worktree(business_path, worktrees)
        if kind != "exact" or not wt_obj:
            return False
        selector = _worktree_selector(wt_obj)
        if not selector:
            return False
        args = ["worktree", "set", "--worktree", selector]
        added = False
        if workspace_status:
            want = strip_control_and_ansi(workspace_status, max_len=32).lower()
            # Only apply monotonic terminal 'completed' directly to avoid TOCTOU downgrade races.
            if want == "completed":
                args += ["--workspace-status", "completed"]
                added = True
        if comment is not None:
            args += ["--comment", _redact_sensitive(comment, max_len=100)]
            added = True
        if not added:
            return False
        args.append("--json")
        res = _run_orca_json(orca_bin, args, e, timeout=1.5)
        return bool(isinstance(res, dict) and res.get("ok") is True)
    except Exception:
        return False


def emit_orphan_abort(business_path, run_id, role=None, model=None, block=None, reason="orphaned", env=None):
    """Best-effort fail-open reconciliation: append 'aborted' to an existing Orca Live-UI watch if run_id is open."""
    try:
        e = os.environ if env is None else env
        test_mode = str(e.get("MMM_TEST_MODE") or "").strip().lower()
        if (test_mode and test_mode not in ("0", "false", "no", "off")) or e.get("PYTEST_CURRENT_TEST"):
            return False
        if resolve_ui_mode(cli_flag=None, env=e) != "on":
            return False
        rid = str(run_id or "")
        if not SAFE_RUN_ID_RE.match(rid):
            return False
        root = private_ui_root(env=env, business_path=business_path)
        if not root:
            return False
        wk = compute_watch_key(business_path)
        ep = os.path.join(root, "watches", wk, "events.jsonl")
        if not os.path.isfile(ep) or _is_link_or_reparse(ep) or _has_unsafe_ancestor(ep):
            return False
        saw_start = False
        saw_term = False
        with open(ep, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line or not line.startswith("{"):
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                if isinstance(obj, dict) and obj.get("run_id") == rid:
                    ev = obj.get("event")
                    if ev == "start":
                        saw_start = True
                    elif ev in ("done", "aborted"):
                        saw_term = True
        if not saw_start or saw_term:
            return False
        rec = {
            "event": "aborted",
            "ts": time.time(),
            "run_id": rid,
            "role": strip_control_and_ansi(role or "", max_len=32) or None,
            "model": strip_control_and_ansi(model or "", max_len=64) or None,
            "block": strip_control_and_ansi(block or "", max_len=80) or None,
            "source": "reaped_orphan",
            "reason": _redact_sensitive(reason, max_len=48),
        }
        return _append_jsonl_safe(ep, rec)
    except Exception:
        return False
