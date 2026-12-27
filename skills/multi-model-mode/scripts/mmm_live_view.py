#!/usr/bin/python3 -I
# -*- coding: utf-8 -*-
"""Read-only Orca live dashboard viewer for multi-model-mode.

Standalone under `python -I -X utf8 -u`: reads ONLY allowlisted observation JSONL
inside the private UI directory keyed by a strictly validated 16-hex `--watch-key`.
Never opens raw runner logs, stderr files, symlinks/junctions, FIFOs, or user worktree files.
"""
import argparse
import ctypes
import json
import os
import re
import stat
import sys
import time

_IS_WIN = (os.name == "nt")
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
WATCH_KEY_RE = re.compile(r"^[0-9a-f]{16}$")

_ANSI_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_ANSI_CSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_ANSI_ESC_RE = re.compile(r"\x1b[@-Z\\-_]")
_CTL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]+")

_C_RESET = "\x1b[0m"
_C_BOLD = "\x1b[1m"
_C_DIM = "\x1b[2m"
_C_CYAN = "\x1b[36m"
_C_GREEN = "\x1b[32m"
_C_YELLOW = "\x1b[33m"
_C_RED = "\x1b[31m"


def _setup_utf8_console():
    if _IS_WIN:
        try:
            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
            ctypes.windll.kernel32.SetConsoleTitleW("MMM Live")
        except Exception:
            pass
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _clean(text, max_len=140):
    if text is None:
        return ""
    s = str(text)
    s = _ANSI_OSC_RE.sub("", s)
    s = _ANSI_CSI_RE.sub("", s)
    s = _ANSI_ESC_RE.sub("", s)
    s = _CTL_RE.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if max_len and len(s) > max_len:
        s = s[:max_len]
    return s


def _is_link_or_reparse(path):
    try:
        if os.path.islink(path):
            return True
        if _IS_WIN:
            st = os.lstat(path)
            if getattr(st, "st_reparse_tag", 0):
                return True
    except OSError:
        return False
    return False


def _has_unsafe_ancestor(path):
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


def _private_ui_root():
    custom = str(os.environ.get("MMM_ORCA_UI_DIR") or "").strip()
    if custom:
        if not os.path.isabs(custom) or any(ord(c) < 0x20 for c in custom):
            return None
        root = os.path.abspath(custom)
    elif _IS_WIN:
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~/AppData/Local")
        root = os.path.abspath(os.path.join(base, "mmm-live-ui"))
    else:
        home = os.environ.get("HOME") or os.path.expanduser("~")
        root = os.path.abspath(os.path.join(home, ".cache", "mmm-live-ui"))
    if _has_unsafe_ancestor(root):
        return None
    return root


def _pid_alive(pid, expected_create_time=None):
    try:
        pid_i = int(pid)
    except (TypeError, ValueError):
        return False
    if pid_i <= 0:
        return False
    if _IS_WIN:
        try:
            import ctypes.wintypes as wt
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            h = k32.OpenProcess(0x1000, False, pid_i)
            if not h:
                return ctypes.get_last_error() == 5
            try:
                code = wt.DWORD()
                if not k32.GetExitCodeProcess(h, ctypes.byref(code)) or code.value != 259:
                    return False
                if expected_create_time is not None:
                    ct, et, kt, ut = wt.FILETIME(), wt.FILETIME(), wt.FILETIME(), wt.FILETIME()
                    if k32.GetProcessTimes(h, ctypes.byref(ct), ctypes.byref(et), ctypes.byref(kt), ctypes.byref(ut)):
                        actual = int((ct.dwHighDateTime << 32) | ct.dwLowDateTime)
                        if actual != int(expected_create_time):
                            return False
                return True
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


def _safe_float(val, default):
    try:
        return float(val)
    except (TypeError, ValueError):
        return float(default)


def _fmt_ts(ts):
    try:
        return time.strftime("%H:%M:%S", time.localtime(float(ts)))
    except Exception:
        return "--:--:--"


def _fmt_dur(sec):
    try:
        s = max(0, int(round(float(sec))))
    except Exception:
        return "0s"
    if s < 60:
        return "%ds" % s
    m, r = divmod(s, 60)
    return "%dm%02ds" % (m, r)


class EventStreamReader:
    """Byte-offset incremental UTF-8-safe reader for private regular events.jsonl."""

    def __init__(self, path, max_chunk=262144, max_line=65536):
        self.path = path
        self.offset = 0
        self.pending = b""
        self.max_chunk = max_chunk
        self.max_line = max_line
        self.has_incomplete_tail = False
        self.eof_reached = True

    def poll(self):
        events = []
        self.eof_reached = True
        if not self.path or _has_unsafe_ancestor(self.path):
            return events
        if not os.path.lexists(self.path):
            return events

        chunk = b""
        flags = os.O_RDONLY | _O_NOFOLLOW
        if hasattr(os, "O_NONBLOCK"):
            flags |= os.O_NONBLOCK
        if hasattr(os, "O_BINARY"):
            flags |= os.O_BINARY

        for attempt in range(3):
            fd = None
            try:
                fd = os.open(self.path, flags)
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode):
                    return events
                sz = st.st_size
                if sz < self.offset:
                    self.offset = 0
                    self.pending = b""
                if sz == self.offset:
                    self.has_incomplete_tail = bool(self.pending)
                    self.eof_reached = True
                    return events
                os.lseek(fd, self.offset, os.SEEK_SET)
                to_read = min(sz - self.offset, self.max_chunk)
                chunk = os.read(fd, to_read)
                self.offset += len(chunk)
                self.eof_reached = (self.offset >= sz)
                break
            except PermissionError:
                if attempt < 2:
                    time.sleep(0.04 * (attempt + 1))
                else:
                    return events
            except OSError:
                return events
            finally:
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass

        buf = self.pending + chunk
        parts = buf.split(b"\n")
        self.pending = parts.pop()
        if len(self.pending) > self.max_line:
            self.pending = b""
        self.has_incomplete_tail = bool(self.pending)

        for raw in parts:
            raw = raw.rstrip(b"\r")
            if not raw or len(raw) > self.max_line:
                continue
            line = raw.decode("utf-8", errors="replace").strip()
            if not line.startswith("{"):
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            if isinstance(obj, dict):
                events.append(obj)
        return events

    def drain_all(self, max_bytes=16 * 1024 * 1024):
        """Read until EOF (bounded by max_bytes) so --once never misses trailing events."""
        all_events = []
        start_off = self.offset
        while (self.offset - start_off) < max_bytes:
            prev_off = self.offset
            batch = self.poll()
            all_events.extend(batch)
            if self.eof_reached or self.offset == prev_off:
                break
        return all_events


class DashboardState:
    def __init__(self, watch_key):
        self.watch_key = watch_key
        self.runs = {}
        self.order = []
        self.timeline = []

    def apply(self, obj):
        ev = _clean(obj.get("event"), 32)
        rid = _clean(obj.get("run_id"), 64)
        if not rid:
            return
        now_fallback = time.time()
        ts = _safe_float(obj.get("ts") or obj.get("started_at"), now_fallback)
        run = self.runs.get(rid)
        if run is None:
            run = {
                "run_id": rid,
                "role": _clean(obj.get("role"), 32) or "-",
                "model": _clean(obj.get("model"), 64) or "-",
                "source": _clean(obj.get("source"), 32) or "-",
                "block": _clean(obj.get("block"), 64) or "-",
                "title": _clean(obj.get("title"), 80),
                "note": _clean(obj.get("note"), 100),
                "isolation_requested": _clean(obj.get("isolation_requested"), 40) or "",
                "parent_pid": obj.get("parent_pid"),
                "parent_create_time": obj.get("parent_create_time"),
                "started_at": _safe_float(obj.get("started_at"), ts),
                "last_event_ts": ts,
                "state": "running",
                "tool_count": 0,
                "thinking_chars": 0,
                "thinking_elapsed_s": 0.0,
                "last_action": "已启动",
                "proc_rc": None,
                "cli_rc": None,
                "final_status": None,
                "reason": None,
                "review_verdict": None,
                "isolation_verified": None,
                "elapsed_sec": None,
            }
            self.runs[rid] = run
            self.order.append(rid)

        run["last_event_ts"] = ts
        for k in ("role", "model", "source", "block", "title", "note", "isolation_requested"):
            if obj.get(k):
                run[k] = _clean(obj.get(k), 80)

        if ev == "start":
            run["state"] = "running"
            run["started_at"] = _safe_float(obj.get("started_at"), ts)
            if obj.get("parent_pid") is not None:
                run["parent_pid"] = obj.get("parent_pid")
            if obj.get("parent_create_time") is not None:
                run["parent_create_time"] = obj.get("parent_create_time")
            self._push_timeline(ts, run, "启动 [%s] %s (%s)" % (run["role"], run["model"], run["source"]))
        elif ev == "thinking":
            run["thinking_chars"] = int(obj.get("thinking_chars") or run["thinking_chars"])
            run["thinking_elapsed_s"] = float(obj.get("thinking_elapsed_s") or 0.0)
            run["last_action"] = "思考中 %s (+%d字)" % (_fmt_dur(run["thinking_elapsed_s"]), run["thinking_chars"])
            self._push_timeline(ts, run, "思考 %s (+%d字)" % (_fmt_dur(run["thinking_elapsed_s"]), run["thinking_chars"]))
        elif ev == "tool_start":
            run["tool_count"] = int(obj.get("tool_count") or (run["tool_count"] + 1))
            tsum = _clean(obj.get("tool_summary"), 80) or "tool"
            run["last_action"] = "工具 %s" % tsum
            self._push_timeline(ts, run, "调用工具 %s" % tsum)
        elif ev == "tool_end":
            tsum = _clean(obj.get("tool_summary"), 80) or "tool"
            run["last_action"] = "完成工具 %s" % tsum
        elif ev == "progress":
            note = _clean(obj.get("note"), 80) or "推进中"
            run["last_action"] = note
            self._push_timeline(ts, run, note)
        elif ev == "done":
            run["state"] = "done"
            run["proc_rc"] = obj.get("proc_rc")
            run["cli_rc"] = obj.get("cli_rc")
            run["final_status"] = _clean(obj.get("final_status"), 32) or "unknown"
            run["reason"] = _clean(obj.get("reason"), 48) or "normal"
            run["review_verdict"] = _clean(obj.get("review_verdict"), 24) if obj.get("review_verdict") else None
            run["isolation_verified"] = obj.get("isolation_verified") if isinstance(obj.get("isolation_verified"), bool) else None
            run["elapsed_sec"] = obj.get("elapsed_sec")
            if obj.get("tool_count") is not None:
                run["tool_count"] = int(obj.get("tool_count"))
            verdict_s = (" 裁决=%s" % run["review_verdict"]) if run["review_verdict"] else ""
            self._push_timeline(ts, run, "完成 status=%s reason=%s%s" % (run["final_status"], run["reason"], verdict_s))
        elif ev == "aborted":
            run["state"] = "interrupted"
            run["reason"] = _clean(obj.get("reason"), 48) or "interrupted"
            self._push_timeline(ts, run, "中断 INTERRUPTED (%s · 结果未知)" % run["reason"])

    def _push_timeline(self, ts, run, msg):
        entry = "%s [%s/%s] %s" % (_fmt_ts(ts), run["role"], run["model"], _clean(msg, 120))
        self.timeline.append(entry)
        if len(self.timeline) > 20:
            self.timeline = self.timeline[-20:]

    def refresh_liveness(self, now_ts=None):
        now_t = time.time() if now_ts is None else now_ts
        for run in self.runs.values():
            if run["state"] != "running":
                continue
            ppid = run.get("parent_pid")
            age = now_t - float(run.get("started_at") or now_t)
            if ppid is not None and age >= 1.0:
                if not _pid_alive(ppid, expected_create_time=run.get("parent_create_time")):
                    run["state"] = "interrupted"
                    run["reason"] = "parent_exited"

    def render(self, color=True, has_incomplete_tail=False):
        now_t = time.time()
        self.refresh_liveness(now_t)
        c_b = _C_BOLD if color else ""
        c_r = _C_RESET if color else ""
        c_c = _C_CYAN if color else ""
        c_g = _C_GREEN if color else ""
        c_y = _C_YELLOW if color else ""
        c_e = _C_RED if color else ""
        c_d = _C_DIM if color else ""

        lines = []
        lines.append("%s%s=== MMM Live 多模型实时看板 [watch:%s] %s ===%s" % (
            c_b, c_c, self.watch_key, _fmt_ts(now_t), c_r))

        running = [self.runs[r] for r in self.order if self.runs[r]["state"] == "running"]
        interrupted = [self.runs[r] for r in self.order if self.runs[r]["state"] == "interrupted"]
        done = [self.runs[r] for r in reversed(self.order) if self.runs[r]["state"] == "done"]

        lines.append("")
        lines.append("%s[运行中 (%d)]%s" % (c_y, len(running), c_r))
        if not running:
            lines.append("  %s(当前无运行中任务)%s" % (c_d, c_r))
        for r in running:
            elapsed = _fmt_dur(now_t - r["started_at"])
            since_ev = _fmt_dur(now_t - r["last_event_ts"])
            iso_s = ("已请求:%s(校验中)" % r["isolation_requested"]) if r["isolation_requested"] else "常规"
            title_s = (" | %s" % r["title"]) if r["title"] else ""
            lines.append(
                "  ● [%s] %s | run=%s | 来源=%s | 块=%s%s | 耗时=%s | 距上次事件=%s | 工具=%d | 隔离=%s | %s"
                % (r["role"], r["model"], r["run_id"], r["source"], r["block"], title_s,
                   elapsed, since_ev, r["tool_count"], iso_s, r["last_action"])
            )

        if interrupted:
            lines.append("")
            lines.append("%s[异常中断 (%d)]%s" % (c_e, len(interrupted), c_r))
            for r in interrupted[-10:]:
                lines.append(
                    "  ! [%s] %s | run=%s | INTERRUPTED (中断 · 结果未知) | 原因=%s | 来源=%s"
                    % (r["role"], r["model"], r["run_id"], r["reason"] or "interrupted", r["source"])
                )

        lines.append("")
        lines.append("%s[已完成 (%d，显示最近 12 条)]%s" % (c_g, len(done), c_r))
        if not done:
            lines.append("  %s(暂无已完成任务)%s" % (c_d, c_r))
        for r in done[:12]:
            ok = (r["final_status"] == "ok")
            tag = "%sOK%s" % (c_g, c_r) if ok else "%sERR%s" % (c_e, c_r)
            verdict_s = r["review_verdict"] or "-"
            if r["isolation_verified"] is True:
                iso_v = "已验证"
            elif r["isolation_verified"] is False:
                iso_v = "未验证"
            else:
                iso_v = "-"
            el_s = _fmt_dur(r["elapsed_sec"]) if r["elapsed_sec"] is not None else "-"
            lines.append(
                "  [%s] [%s] %s | run=%s | 来源=%s | 原因=%s | 裁决=%s | 隔离=%s | proc_rc=%s cli_rc=%s | 工具=%d | 耗时=%s"
                % (tag, r["role"], r["model"], r["run_id"], r["source"], r["reason"],
                   verdict_s, iso_v, r["proc_rc"], r["cli_rc"], r["tool_count"], el_s)
            )

        if self.timeline:
            lines.append("")
            lines.append("%s[最近事件流]%s" % (c_c, c_r))
            for item in self.timeline[-10:]:
                lines.append("  %s" % item)

        if has_incomplete_tail:
            lines.append("  %s(提示：检测到尾行尚在写入/不完整，已安全等待)%s" % (c_d, c_r))

        return "\n".join(lines) + "\n"


def main(argv=None):
    _setup_utf8_console()
    parser = argparse.ArgumentParser(prog="mmm_live_view")
    parser.add_argument("--watch-key", required=True)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--poll-ms", type=int, default=500)
    parser.add_argument("--idle-exit", type=int, default=180,
                        help="全部任务结束后连续空闲超过该秒数自动退出（默认 180 秒；设为 0 禁用自动退出）")
    args = parser.parse_args(argv)

    wk = str(args.watch_key or "")
    if not WATCH_KEY_RE.match(wk):
        sys.stderr.write("mmm_live_view: invalid --watch-key (must be 16 lowercase hex chars)\n")
        return 2

    ui_root = _private_ui_root()
    if not ui_root:
        sys.stderr.write("mmm_live_view: invalid MMM_ORCA_UI_DIR\n")
        return 2

    watch_dir = os.path.join(ui_root, "watches", wk)
    events_path = os.path.join(watch_dir, "events.jsonl")
    reader = EventStreamReader(events_path)
    state = DashboardState(wk)

    if args.once:
        for ev in reader.drain_all():
            state.apply(ev)
        sys.stdout.write(state.render(color=False, has_incomplete_tail=reader.has_incomplete_tail))
        sys.stdout.flush()
        return 0

    poll_sec = max(0.2, min(5.0, float(args.poll_ms) / 1000.0))
    idle_exit_sec = max(0, int(args.idle_exit))
    use_color = bool(sys.stdout.isatty())
    last_render = 0.0
    last_active_mono = time.monotonic()
    saw_watch_dir = os.path.isdir(watch_dir)
    try:
        while True:
            dir_exists = os.path.isdir(watch_dir)
            if dir_exists:
                saw_watch_dir = True
            elif saw_watch_dir:
                state.refresh_liveness()
                if use_color:
                    sys.stdout.write("\x1b[2J\x1b[H")
                sys.stdout.write(state.render(color=use_color, has_incomplete_tail=reader.has_incomplete_tail))
                sys.stdout.flush()
                return 0

            prev_off = reader.offset
            evs = reader.drain_all(max_bytes=1048576)
            bytes_grew = (reader.offset != prev_off)
            for ev in evs:
                state.apply(ev)
            state.refresh_liveness()
            now_t = time.monotonic()
            has_running = any(r["state"] == "running" for r in state.runs.values())
            if evs or bytes_grew or has_running:
                last_active_mono = now_t

            if evs or (now_t - last_render) >= 2.0:
                last_render = now_t
                if use_color:
                    sys.stdout.write("\x1b[2J\x1b[H")
                sys.stdout.write(state.render(color=use_color, has_incomplete_tail=reader.has_incomplete_tail))
                sys.stdout.flush()

            if idle_exit_sec > 0 and not has_running:
                idle_elapsed = now_t - last_active_mono
                limit = idle_exit_sec if state.runs else max(idle_exit_sec, 300)
                if idle_elapsed >= limit:
                    if last_render == 0.0:
                        sys.stdout.write(state.render(color=use_color, has_incomplete_tail=reader.has_incomplete_tail))
                        sys.stdout.flush()
                    return 0
            time.sleep(poll_sec)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
