# -*- coding: utf-8 -*-
"""TDD red tests for multi-model-mode v2.6.0: narrow asymmetric Orca attention signaling.

Contracts (all offline; fake ``orca`` + stub ``pi`` live in temp dirs only):

1. ``mmm_orca._needs_attention(source, role, final_status, reason, review_verdict,
   isolation_verified, env=None) -> bool``
   True only for block-level (``source == "block_run"``) runs that ended in a
   boundary / reviewer-write violation, or in an engine-verified reviewer FAIL.
   ``MMM_ORCA_ATTENTION=0|off|false|no`` suppresses everything.
2. ``mmm_orca.match_worktree``: duplicate *exact* path matches with DISTINCT
   selectors are ambiguous -> ``("none", None)``.
3. ``OrcaLiveSession.finish`` piggybacks ``--unread`` onto the one existing
   ``worktree set --comment`` call (zero extra subprocesses). ``--read`` is never sent.
4. ``mmm-block run`` writes the formal ``exit`` audit event BEFORE the Orca
   terminal ``done`` event on early violation exits, and ``mmm-block`` never
   touches Orca ``file/repo/search/computer/emulator/skills`` or ``--read``.
"""
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock


SCRIPTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
MMM_BLOCK_PATH = os.path.join(SCRIPTS_DIR, "mmm-block")
AUTHOR = "Tester <t@example.com>"
FORBIDDEN_SUBCMDS = frozenset({"file", "repo", "search", "computer", "emulator", "skills"})
MALICIOUS_REF = "ZZ_MALICIOUS_FINDING_PATH"
ATTENTION_OFF = ("0", "off", "false", "no", "OFF", "False", " No ")


# --------------------------------------------------------------------------- helpers
def _show(proc):
    return "rc=%s\nSTDOUT:\n%s\nSTDERR:\n%s" % (proc.returncode, proc.stdout or "", proc.stderr or "")


def _on_rm_error(func, path, _exc):
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        pass


def _rmtree(path):
    if path and os.path.exists(path):
        shutil.rmtree(path, onerror=_on_rm_error)


def _run(args, cwd, env=None, timeout=120):
    return subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)


def _git(repo, *args):
    proc = _run(["git", *args], cwd=repo, timeout=60)
    if proc.returncode != 0:
        raise AssertionError("git %s failed\n%s" % (" ".join(args), _show(proc)))
    return (proc.stdout or "").strip()


def _write(path, text):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def _read_jsonl(path):
    rows = []
    if not os.path.isfile(path):
        return rows
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    return rows


def _worktree_of(repo, branch):
    proc = _run(["git", "worktree", "list", "--porcelain"], cwd=repo, timeout=30)
    cur = None
    for line in (proc.stdout or "").splitlines():
        if line.startswith("worktree "):
            cur = line[len("worktree "):]
        elif line == "branch refs/heads/" + branch:
            return cur
    raise AssertionError("no worktree for %s\n%s" % (branch, proc.stdout))


def _import_orca():
    if SCRIPTS_DIR not in sys.path:
        sys.path.insert(0, SCRIPTS_DIR)
    import mmm_orca
    return mmm_orca


def _launcher(path_no_ext, py_script):
    """Create an executable wrapper around a python script; return its path."""
    if os.name == "nt":
        cmd = path_no_ext + ".cmd"
        _write(cmd, '@echo off\r\nset PYTHONUNBUFFERED=1\r\n"%s" -X utf8 -I "%s" %%*\r\nexit /b %%ERRORLEVEL%%\r\n'
               % (sys.executable, py_script))
        return cmd
    sh = path_no_ext + ".sh"
    _write(sh, '#!/bin/sh\nexec "%s" -X utf8 -I "%s" "$@"\n' % (sys.executable, py_script))
    os.chmod(sh, 0o755)
    return sh


# Fake ``orca``: every argv is appended to a JSONL log together with the reasons of all
# formal ``exit`` rows that already exist in the coord audit log at call time.
_ORCA_FAKE = r'''# -*- coding: utf-8 -*-
import json, os, sys
CFG = __CFG__
LOG = __LOG__


def load_cfg():
    try:
        with open(CFG, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


def coord_exit_reasons(cfg):
    path = cfg.get("coord_events")
    out = []
    if path and os.path.isfile(path):
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                except Exception:
                    continue
                if isinstance(row, dict) and row.get("event") == "exit":
                    out.append([row.get("run_id"), row.get("reason")])
    return out


def main():
    argv = sys.argv[1:]
    cfg = load_cfg()
    with open(LOG, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps({"argv": argv, "coord_exits": coord_exit_reasons(cfg)}) + "\n")
    mode = cfg.get("mode", "ok")
    if mode == "exit1":
        sys.stdout.write('{"ok": false}\n')
        return 1
    if mode == "badjson":
        sys.stdout.write("NOT_JSON{{{\n")
        return 0
    a = [x.lower() for x in argv]
    state_path = CFG + ".state"
    state = {"terminals": []}
    if os.path.isfile(state_path):
        try:
            state = json.load(open(state_path, encoding="utf-8"))
        except Exception:
            state = {"terminals": []}
    if a[:1] == ["status"]:
        sys.stdout.write(json.dumps({"ok": True, "running": True}) + "\n")
        return 0
    if a[:2] == ["worktree", "list"]:
        sys.stdout.write(json.dumps({"ok": True, "worktrees": cfg.get("worktrees", [])}) + "\n")
        return 0
    if a[:2] == ["terminal", "list"]:
        sys.stdout.write(json.dumps({"ok": True, "terminals": state.get("terminals", [])}) + "\n")
        return 0
    if a[:2] == ["terminal", "create"]:
        command = argv[argv.index("--command") + 1] if "--command" in argv else ""
        term = {"id": "term_fake_1", "handle": "term_fake_1", "alive": True, "status": "alive",
                "command": command}
        with open(state_path, "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"terminals": [term]}, fh)
        sys.stdout.write(json.dumps({"ok": True, "id": "term_fake_1",
                                     "terminal": {"id": "term_fake_1", "handle": "term_fake_1"}}) + "\n")
        return 0
    if a[:2] == ["worktree", "set"]:
        if mode == "set_fail":
            sys.stdout.write('{"ok": false}\n')
            return 1
        if mode == "set_badjson":
            sys.stdout.write("NOT_JSON{{{\n")
            return 0
        sys.stdout.write(json.dumps({"ok": True}) + "\n")
        return 0
    sys.stdout.write(json.dumps({"ok": True}) + "\n")
    return 0


if __name__ == "__main__":
    try:
        rc = main()
    except Exception as exc:
        sys.stderr.write(str(exc) + "\n")
        rc = 1
    sys.stdout.flush()
    sys.exit(rc)
'''


class FakeOrca:
    """A fake Orca CLI recording every argv; config (worktrees / mode) is mutable."""

    def __init__(self, root, name="orca", worktrees=None, mode="ok", coord_events=None):
        self.root = root
        self.cfg_path = os.path.join(root, name + "-cfg.json")
        self.log_path = os.path.join(root, name + "-calls.jsonl")
        script = os.path.join(root, name + "-fake.py")
        body = _ORCA_FAKE.replace("__CFG__", repr(self.cfg_path)).replace("__LOG__", repr(self.log_path))
        _write(script, body)
        self.bin = _launcher(os.path.join(root, name), script)
        self.configure(worktrees=worktrees or [], mode=mode, coord_events=coord_events)

    def configure(self, worktrees=None, mode=None, coord_events=None):
        cfg = {}
        if os.path.isfile(self.cfg_path):
            with open(self.cfg_path, encoding="utf-8") as fh:
                cfg = json.load(fh)
        if worktrees is not None:
            cfg["worktrees"] = worktrees
        if mode is not None:
            cfg["mode"] = mode
        if coord_events is not None:
            cfg["coord_events"] = coord_events
        _write(self.cfg_path, json.dumps(cfg))

    def reset_log(self):
        if os.path.isfile(self.log_path):
            os.unlink(self.log_path)

    def rows(self):
        return _read_jsonl(self.log_path)

    def calls(self):
        return [[str(x) for x in r.get("argv") or []] for r in self.rows()]

    def set_calls(self):
        return [a for a in self.calls() if a[:2] == ["worktree", "set"]]

    def count(self, a, b):
        return sum(1 for c in self.calls() if c[:2] == [a, b])


class OrcaSurfaceMixin:
    def assert_clean_surface(self, calls):
        for argv in calls:
            if argv:
                self.assertNotIn(argv[0], FORBIDDEN_SUBCMDS, "forbidden orca command: %r" % (argv,))
            self.assertNotIn("--read", argv, "--read must never be sent: %r" % (argv,))

    def unread_sets(self, orca):
        return [c for c in orca.set_calls() if "--unread" in c]


def _attention(**kw):
    mmm_orca = _import_orca()
    base = dict(source="block_run", role="reviewer", final_status="ok", reason="normal",
                review_verdict="FAIL", isolation_verified=True, env={})
    base.update(kw)
    return mmm_orca._needs_attention(**base)


# --------------------------------------------------------------------------- 1. _needs_attention
class TestNeedsAttentionUnit(unittest.TestCase):
    def test_helper_exists(self):
        self.assertTrue(hasattr(_import_orca(), "_needs_attention"))

    def test_verified_block_reviewer_fail_is_true(self):
        for role in ("reviewer", "grok-reviewer"):
            self.assertIs(_attention(role=role), True, role)

    def test_boundary_and_reviewer_write_violation_are_true(self):
        for reason in ("boundary_violation", "reviewer_write_violation"):
            for role in ("reviewer", "grok-reviewer", "writer"):
                self.assertIs(_attention(role=role, final_status="error", reason=reason,
                                         review_verdict=None, isolation_verified=False), True, (role, reason))

    def test_non_fail_verdicts_are_false(self):
        for verdict in ("PASS", "INVALID", None, "", "pass"):
            self.assertIs(_attention(review_verdict=verdict), False, repr(verdict))

    def test_fail_without_verified_isolation_is_false(self):
        for iso in (False, None, 1, "True"):
            self.assertIs(_attention(isolation_verified=iso), False, repr(iso))

    def test_fail_only_counts_when_final_ok_normal_reviewer(self):
        self.assertIs(_attention(final_status="error"), False)
        self.assertIs(_attention(reason="provider_error"), False)
        for role in ("writer", "test-writer", "arbitrator", "researcher"):
            self.assertIs(_attention(role=role), False, role)

    def test_ordinary_errors_never_trigger(self):
        for reason in ("network", "timeout", "provider_error", "empty_output", "auth",
                       "no_progress", "thinking_runaway", "concurrent_worktree_change",
                       "test_writer_violation", "terminate_failed", "internal_error"):
            self.assertIs(_attention(final_status="error", reason=reason, review_verdict=None,
                                     isolation_verified=False), False, reason)
            self.assertIs(_attention(role="writer", final_status="error", reason=reason,
                                     review_verdict=None, isolation_verified=None), False, reason)

    def test_non_block_sources_never_trigger(self):
        for source in ("standalone_exec", "researcher", "", None, "reaped_orphan"):
            self.assertIs(_attention(source=source), False, repr(source))
            self.assertIs(_attention(source=source, final_status="error", reason="boundary_violation",
                                     review_verdict=None, isolation_verified=False), False, repr(source))
            self.assertIs(_attention(source=source, final_status="error", reason="reviewer_write_violation",
                                     review_verdict=None, isolation_verified=False), False, repr(source))

    def test_kill_switch_values_suppress_everything(self):
        for val in ATTENTION_OFF:
            env = {"MMM_ORCA_ATTENTION": val}
            self.assertIs(_attention(env=env), False, repr(val))
            self.assertIs(_attention(env=env, final_status="error", reason="boundary_violation",
                                     review_verdict=None, isolation_verified=False), False, repr(val))

    def test_other_attention_values_do_not_suppress(self):
        for val in ("", "on", "1", "true", "yes"):
            self.assertIs(_attention(env={"MMM_ORCA_ATTENTION": val}), True, repr(val))

    def test_env_none_reads_process_environment(self):
        mmm_orca = _import_orca()
        kw = dict(source="block_run", role="reviewer", final_status="ok", reason="normal",
                  review_verdict="FAIL", isolation_verified=True)
        with mock.patch.dict(os.environ, {"MMM_ORCA_ATTENTION": "off"}):
            self.assertIs(mmm_orca._needs_attention(**kw), False)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MMM_ORCA_ATTENTION", None)
            self.assertIs(mmm_orca._needs_attention(**kw), True)

    def test_empty_env_dict_is_not_replaced_by_process_environment(self):
        mmm_orca = _import_orca()
        with mock.patch.dict(os.environ, {"MMM_ORCA_ATTENTION": "off"}):
            self.assertIs(mmm_orca._needs_attention(
                "block_run", "reviewer", "ok", "normal", "FAIL", True, env={}), True)


# --------------------------------------------------------------------------- 2. match_worktree
class TestMatchWorktreeAmbiguity(unittest.TestCase):
    P = "D:/proj/app"

    def test_duplicate_exact_paths_with_distinct_ids_are_ambiguous(self):
        mmm_orca = _import_orca()
        wts = [{"id": "wt_a", "path": self.P}, {"id": "wt_b", "path": self.P}]
        self.assertEqual(mmm_orca.match_worktree(self.P, wts), ("none", None))

    def test_ambiguity_survives_path_spelling_differences(self):
        mmm_orca = _import_orca()
        wts = [{"id": "wt_a", "path": "D:/proj/app"}, {"id": "wt_b", "path": "D:\\proj\\app\\"}]
        self.assertEqual(mmm_orca.match_worktree("D:/proj/app", wts), ("none", None))

    def test_ambiguous_exact_does_not_fall_back_to_parent(self):
        mmm_orca = _import_orca()
        wts = [{"id": "wt_root", "path": "D:/proj"},
               {"id": "wt_a", "path": self.P}, {"id": "wt_b", "path": self.P}]
        self.assertEqual(mmm_orca.match_worktree(self.P, wts), ("none", None))

    def test_ambiguity_found_even_when_unrelated_entries_precede(self):
        mmm_orca = _import_orca()
        wts = [{"id": "wt_x", "path": "D:/other"}, {"id": "wt_a", "path": self.P},
               {"id": "wt_y", "path": "D:/proj/app-2"}, {"id": "wt_b", "path": self.P}]
        self.assertEqual(mmm_orca.match_worktree(self.P, wts), ("none", None))

    def test_single_exact_match_still_exact(self):
        mmm_orca = _import_orca()
        wt = {"id": "wt_a", "path": self.P}
        kind, got = mmm_orca.match_worktree(self.P, [{"id": "wt_x", "path": "D:/other"}, wt])
        self.assertEqual(kind, "exact")
        self.assertIs(got, wt)

    def test_duplicate_entries_with_identical_selector_are_safe_exact(self):
        mmm_orca = _import_orca()
        first = {"id": "wt_a", "path": self.P}
        second = {"id": "wt_a", "path": self.P}
        kind, got = mmm_orca.match_worktree(self.P, [first, second])
        self.assertEqual(kind, "exact")
        self.assertEqual(mmm_orca._worktree_selector(got), "id:wt_a")

    def test_parent_match_unchanged(self):
        mmm_orca = _import_orca()
        wts = [{"id": "wt_root", "path": "D:/proj"}]
        self.assertEqual(mmm_orca.match_worktree("D:/proj/app/src", wts)[0], "parent")
        self.assertEqual(mmm_orca.match_worktree("D:/proj/app-2", [{"id": "w", "path": self.P}])[0], "none")


# --------------------------------------------------------------------------- 3. OrcaLiveSession + fake orca
class TestOrcaLiveSessionAttention(OrcaSurfaceMixin, unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="mmm-v26-sess-")
        self.root = self._tmp.name
        self._n = 0

    def tearDown(self):
        self._tmp.cleanup()

    def _session(self, role="reviewer", source="block_run", final_status="ok", reason="normal",
                 verdict="FAIL", iso=True, extra_env=None, mode="ok", parent_only=False,
                 do_finish=True):
        self._n += 1
        base = os.path.join(self.root, "case%d" % self._n)
        os.makedirs(base)
        if parent_only:
            parent = os.path.join(base, "parent-wt")
            wt = os.path.join(parent, "sub")
            os.makedirs(wt)
            registered = parent
        else:
            wt = os.path.join(base, "app")
            os.makedirs(wt)
            registered = wt
        ui_dir = os.path.join(base, "ui")
        os.makedirs(ui_dir)
        orca = FakeOrca(base, worktrees=[{"id": "wt_fake_1", "path": registered, "name": "app"}], mode=mode)
        env = dict(os.environ)
        env.pop("MMM_ORCA_ATTENTION", None)
        env.update({"MMM_ORCA_BIN": orca.bin, "MMM_ORCA_UI_DIR": ui_dir, "MMM_ORCA_UI": "on"})
        env.update(extra_env or {})
        mmm_orca = _import_orca()
        sess = mmm_orca.OrcaLiveSession(wt, env=env)
        sess.start(run_id="run-v26-%d" % self._n, role=role, model="gpt-6.2-astra", source=source,
                   block=("blk" if source == "block_run" else None), parent_pid=os.getpid())
        self.assertTrue(sess.wait_ready(timeout=8), "orca pane thread not ready")
        t0 = time.monotonic()
        if do_finish:
            sess.finish(proc_rc=0, cli_rc=(0 if final_status == "ok" else 9), final_status=final_status,
                        reason=reason, review_verdict=verdict, isolation_verified=iso)
        return orca, time.monotonic() - t0, ui_dir, wt

    def test_verified_block_reviewer_fail_piggybacks_unread_on_single_set_call(self):
        for role in ("reviewer", "grok-reviewer"):
            orca, _t, _ui, _wt = self._session(role=role)
            sets = orca.set_calls()
            self.assertTrue(sets, "no worktree set at all")
            final = sets[-1]
            self.assertIn("--unread", final, final)
            self.assertIn("--comment", final)
            self.assertIn("id:wt_fake_1", final)
            self.assertIn("FAIL", final[final.index("--comment") + 1])
            self.assertEqual(len(self.unread_sets(orca)), 1)
            self.assert_clean_surface(orca.calls())

    def test_unread_adds_zero_extra_subprocesses(self):
        fail_orca, _t, _u, _w = self._session(verdict="FAIL", iso=True)
        pass_orca, _t2, _u2, _w2 = self._session(verdict="PASS", iso=True)
        self.assertEqual(len(fail_orca.calls()), len(pass_orca.calls()))
        self.assertEqual(len(fail_orca.set_calls()), len(pass_orca.set_calls()))
        self.assertEqual(len(self.unread_sets(fail_orca)), 1)
        self.assertEqual(len(self.unread_sets(pass_orca)), 0)

    def test_fail_attention_with_cli_rc_zero_is_not_suppressed(self):
        orca, _t, _u, _w = self._session()
        self.assertTrue(self.unread_sets(orca))

    def test_block_boundary_violation_sets_unread(self):
        for reason in ("boundary_violation", "reviewer_write_violation"):
            orca, _t, _u, _w = self._session(final_status="error", reason=reason, verdict=None, iso=False)
            self.assertEqual(len(self.unread_sets(orca)), 1, reason)
            self.assertIn("--comment", orca.set_calls()[-1])
            self.assert_clean_surface(orca.calls())

    def test_quiet_outcomes_never_send_unread_or_read(self):
        cases = {
            "pass": dict(verdict="PASS", iso=True),
            "invalid": dict(verdict="INVALID", iso=True),
            "unverified_fail": dict(verdict="FAIL", iso=False),
            "unknown_iso_fail": dict(verdict="FAIL", iso=None),
            "standalone_boundary": dict(source="standalone_exec", final_status="error",
                                        reason="boundary_violation", verdict=None, iso=False),
            "standalone_fail": dict(source="standalone_exec", verdict="FAIL", iso=True),
            "writer_error": dict(role="writer", final_status="error", reason="provider_error",
                                 verdict=None, iso=None),
        }
        for label, kw in cases.items():
            orca, _t, _u, _w = self._session(**kw)
            self.assertEqual(self.unread_sets(orca), [], label)
            self.assert_clean_surface(orca.calls())
            if kw.get("source", "block_run") == "block_run":
                self.assertTrue(orca.set_calls(), label + ": normal comment update must still happen")

    def test_attention_off_still_updates_comment_without_unread(self):
        for val in ("off", "0", "false", "no"):
            orca, _t, _u, _w = self._session(extra_env={"MMM_ORCA_ATTENTION": val})
            sets = orca.set_calls()
            self.assertTrue(sets, val)
            self.assertIn("--comment", sets[-1])
            self.assertIn("FAIL", sets[-1][sets[-1].index("--comment") + 1])
            self.assertEqual(self.unread_sets(orca), [], val)
            self.assert_clean_surface(orca.calls())

    def test_parent_only_match_creates_pane_but_never_mutates_worktree(self):
        orca, _t, _u, _w = self._session(parent_only=True)
        self.assertEqual(orca.count("terminal", "create"), 1, orca.calls())
        self.assertEqual(orca.set_calls(), [], orca.calls())
        self.assert_clean_surface(orca.calls())
        orca2, _t2, _u2, _w2 = self._session(parent_only=True, final_status="error",
                                             reason="boundary_violation", verdict=None, iso=False)
        self.assertEqual(orca2.set_calls(), [])

    def test_sync_worktree_lifecycle_completed_never_sends_read(self):
        mmm_orca = _import_orca()
        base = os.path.join(self.root, "sync")
        wt = os.path.join(base, "app")
        os.makedirs(wt)
        orca = FakeOrca(base, worktrees=[{"id": "wt_fake_1", "path": wt}])
        env = dict(os.environ)
        env.update({"MMM_ORCA_BIN": orca.bin, "MMM_ORCA_UI": "on",
                    "MMM_ORCA_UI_DIR": os.path.join(base, "ui")})
        env.pop("MMM_ORCA_ATTENTION", None)
        ok = mmm_orca.sync_worktree_lifecycle(wt, workspace_status="completed",
                                              comment="[MMM] finished blk", env=env)
        self.assertTrue(ok)
        sets = orca.set_calls()
        self.assertEqual(len(sets), 1, sets)
        self.assertIn("--workspace-status", sets[0])
        self.assertEqual(sets[0][sets[0].index("--workspace-status") + 1], "completed")
        self.assertNotIn("--read", sets[0])
        self.assertNotIn("--unread", sets[0])
        self.assert_clean_surface(orca.calls())

    def test_sync_worktree_lifecycle_ambiguous_exact_match_does_nothing(self):
        mmm_orca = _import_orca()
        base = os.path.join(self.root, "sync-amb")
        wt = os.path.join(base, "app")
        os.makedirs(wt)
        orca = FakeOrca(base, worktrees=[{"id": "wt_a", "path": wt}, {"id": "wt_b", "path": wt}])
        env = dict(os.environ)
        env.update({"MMM_ORCA_BIN": orca.bin, "MMM_ORCA_UI": "on"})
        ok = mmm_orca.sync_worktree_lifecycle(wt, workspace_status="completed", comment="x", env=env)
        self.assertFalse(ok)
        self.assertEqual(orca.set_calls(), [])

    def test_fail_open_on_broken_orca_cli(self):
        for mode in ("exit1", "badjson", "set_fail", "set_badjson"):
            orca, elapsed, ui_dir, _wt = self._session(mode=mode)  # must not raise
            self.assertLess(elapsed, 3.0, "finish blocked in mode %s" % mode)
            rows = []
            for dirpath, _d, files in os.walk(ui_dir):
                if "events.jsonl" in files:
                    rows.extend(_read_jsonl(os.path.join(dirpath, "events.jsonl")))
            self.assertIn("done", [r.get("event") for r in rows], mode)
            self.assert_clean_surface(orca.calls())
            if mode in ("set_fail", "set_badjson"):
                # the attention attempt must have been made (on the one set call), then failed open
                self.assertEqual(len(self.unread_sets(orca)), 1, mode)

    def test_finish_never_raises_when_needs_attention_explodes(self):
        mmm_orca = _import_orca()
        with mock.patch.object(mmm_orca, "_needs_attention", side_effect=RuntimeError("boom"), create=True):
            orca, _t, ui_dir, _w = self._session()
        rows = []
        for dirpath, _d, files in os.walk(ui_dir):
            if "events.jsonl" in files:
                rows.extend(_read_jsonl(os.path.join(dirpath, "events.jsonl")))
        self.assertIn("done", [r.get("event") for r in rows])


# --------------------------------------------------------------------------- 4. e2e mmm-block
_PI_STUB = r'''# -*- coding: utf-8 -*-
import hashlib, json, os, sys, time
raw = open(__SCEN__, encoding="utf-8").read().strip()
mode, _, arg = raw.partition("|")


def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


if "-e" in sys.argv and os.environ.get("MMM_RO_GUARD_NONCE") and mode != "write_no_canary":
    nonce = os.environ.get("MMM_RO_GUARD_NONCE")
    sha = ""
    idx = sys.argv.index("-e")
    if idx + 1 < len(sys.argv) and os.path.isfile(sys.argv[idx + 1]):
        sha = hashlib.sha256(open(sys.argv[idx + 1], "rb").read()).hexdigest()
    sys.stderr.write("MMM_RO_GUARD_ACTIVE nonce=%s sha256=%s search=0\n" % (nonce, sha))
    sys.stderr.flush()

# Give the Orca pane thread time to finish before the engine publishes its result.
time.sleep(3.5)
PASS = "Independent review of the candidate.\nVERDICT: PASS\nNo blocking defect remains.\n"
FAIL = (
    "BLOCKING\n"
    "invariant: add(a,b) must equal a+b\n"
    "path: src/app.py:1 when add(1, 2) is called\n"
    "impact: callers persist a wrong total\n"
    "see also __MAL__/evil.txt:7 for details\n"
    "VERDICT: FAIL\n"
)
if mode in ("pass", "fail_valid"):
    emit({"type": "message", "message": {"role": "assistant",
                                         "content": [{"type": "text", "text": PASS if mode == "pass" else FAIL}]}})
    emit({"type": "agent_end", "stopReason": "stop"})
    sys.exit(0)
if mode in ("boundary", "boundary_dirty"):
    if mode == "boundary_dirty" and arg:
        with open(arg, "a", encoding="utf-8") as fh:
            fh.write("concurrent external edit\n")
    outside = "C:/Windows/win.ini" if os.name == "nt" else "/etc/hostname"
    emit({"type": "tool_execution_start", "toolName": "read", "args": {"path": outside}})
    time.sleep(30)
    sys.exit(0)
if mode == "write_no_canary" and arg:
    with open(arg, "a", encoding="utf-8") as fh:
        fh.write("unauthorized reviewer write\n")
    emit({"type": "message", "message": {"role": "assistant", "content": [{"type": "text", "text": PASS}]}})
    emit({"type": "agent_end", "stopReason": "stop"})
    sys.exit(0)
sys.stderr.write("unknown scenario " + mode + "\n")
sys.exit(2)
'''


class TestMmmBlockOrcaAttentionE2E(OrcaSurfaceMixin, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="mmm-v26-e2e-")
        root = cls._tmp.name
        cls.root = root
        cls.repo = os.path.join(root, "repo")
        cls.coord = os.path.join(root, "coord")
        cls.wt_root = os.path.join(root, "wt")
        cls.ui_dir = os.path.join(root, "ui")
        os.makedirs(cls.repo)
        os.makedirs(cls.coord)
        os.makedirs(cls.ui_dir)
        _git(cls.repo, "init", "-b", "main")
        _git(cls.repo, "config", "user.name", "mmm-test")
        _git(cls.repo, "config", "user.email", "mmm-test@example.com")
        hooks = os.path.join(root, "empty-hooks")
        os.makedirs(hooks)
        _git(cls.repo, "config", "core.hooksPath", hooks)
        _write(os.path.join(cls.repo, "README.md"), "init\n")
        _git(cls.repo, "add", "README.md")
        _git(cls.repo, "commit", "-m", "init")
        cls.init_sha = _git(cls.repo, "rev-parse", "HEAD")
        _git(cls.repo, "branch", "integration")
        _git(cls.repo, "config", "mmm.coordDir", cls.coord.replace("\\", "/"))
        _write(os.path.join(cls.coord, "project.json"), json.dumps({
            "gate_commands": [[sys.executable, "-c", "import sys; sys.exit(0)"]],
            "test_globs": ["tests/**/*.py"],
            "clone_dirs": [],
            "protected_path_regex": r"(^|/)(\.env$|secrets/)",
            "wt_root": cls.wt_root,
        }, indent=2) + "\n")
        _write(os.path.join(cls.coord, "baseline.json"), json.dumps({
            "sha": cls.init_sha, "collected": 0, "xfail_max": 0, "skipped_max": 0,
            "vitest_files_min": 0, "vitest_tests_min": 0}) + "\n")
        cls.scenario = os.path.join(root, "scenario.txt")
        _write(cls.scenario, "pass\n")
        stub = os.path.join(root, "pi-stub.py")
        _write(stub, _PI_STUB.replace("__SCEN__", repr(cls.scenario)).replace("__MAL__", MALICIOUS_REF))
        cls.pi_bin = _launcher(os.path.join(root, "pi-stub"), stub)
        cls.orca = FakeOrca(root, name="orca-e2e", coord_events=os.path.join(cls.coord, "events.jsonl"))
        cls.fake_home = os.path.join(root, "fake-home")
        _write(
            os.path.join(cls.fake_home, ".pi", "agent", "models.json"),
            json.dumps({
                "providers": {
                    "codex-pool": {"baseUrl": "http://localhost:60031/v1"},
                    "grok-pool": {"baseUrl": "http://localhost:60031/v1"},
                }
            }) + "\n",
        )
        _write(os.path.join(cls.fake_home, ".codex", "config.toml"), 'model_provider = "openai"\n')
        _write(
            os.path.join(cls.fake_home, ".codex", "auth.json"),
            json.dumps({"auth_mode": "chatgpt", "tokens": {"access_token": "dummy_test_oauth_token"}}) + "\n",
        )
        env = os.environ.copy()
        for k in list(env):
            if k.startswith("MMM_CODEX") or k.startswith("MMM_GPT") or k in (
                "OPENAI_API_KEY", "OPENAI_BASE_URL", "CODEX_HOME", "MMM_PI_GPT_PROVIDER", "MMM_PI_GROK_PROVIDER",
            ):
                env.pop(k, None)
        env.pop("MMM_ORCA_ATTENTION", None)
        env.update({
            "HOME": cls.fake_home, "USERPROFILE": cls.fake_home,
            "MMM_COORD_OWNER": "test-coord", "MMM_PI_BIN": cls.pi_bin,
            "MMM_ORCA_BIN": cls.orca.bin, "MMM_ORCA_UI_DIR": cls.ui_dir, "MMM_ORCA_UI": "on",
            "GIT_TERMINAL_PROMPT": "0", "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8",
        })
        cls.env = env
        proc = cls.mmm(["lock", "test-coord"])
        if proc.returncode != 0:
            raise AssertionError("lock failed\n" + _show(proc))

    @classmethod
    def tearDownClass(cls):
        proc = _run(["git", "worktree", "list", "--porcelain"], cwd=cls.repo, timeout=30)
        cur = None
        for line in (proc.stdout or "").splitlines():
            if line.startswith("worktree "):
                cur = line[len("worktree "):]
            elif line.startswith("branch ") and cur and os.path.abspath(cur) != os.path.abspath(cls.repo):
                _run(["git", "worktree", "remove", "--force", cur], cwd=cls.repo, timeout=60)
        try:
            cls._tmp.cleanup()
        except Exception:
            _rmtree(cls.root)

    @classmethod
    def mmm(cls, args, timeout=180, env=None):
        merged = dict(cls.env)
        merged.update(env or {})
        return _run([sys.executable, "-X", "utf8", "-I", MMM_BLOCK_PATH, *args],
                    cwd=cls.repo, env=merged, timeout=timeout)

    def _ok(self, args, **kw):
        proc = self.mmm(args, **kw)
        self.assertEqual(proc.returncode, 0, " ".join(args) + "\n" + _show(proc))
        return proc

    def _events(self, block, kind):
        rows = _read_jsonl(os.path.join(self.coord, "events.jsonl"))
        return [r for r in rows if r.get("block") == block and r.get("event") == kind]

    def _ready_block(self, block):
        self.orca.reset_log()
        self.orca.configure(worktrees=[], mode="ok")
        self._ok(["new", block, "--risk", "normal", "--no-clone-deps"])
        wt = _worktree_of(self.repo, block)
        _write(os.path.join(self.coord, "blocks", block, "allowed.txt"), "README.md\nsrc/*\ntests/*\n*\n")
        self._ok(["no-tdd", block, "--reason", "audit exemption for harness"])
        self._ok(["note", block, "writer_model=grok-4.7"])
        with open(os.path.join(wt, "README.md"), "a", encoding="utf-8", newline="\n") as fh:
            fh.write("change for %s\n" % block)
        self._ok(["commit", block, "--writer-model", "grok-4.7", "-m", "impl", "--author", AUTHOR])
        sha = _git(wt, "rev-parse", "HEAD")
        self._ok(["gate", block, sha, "--timeout", "120"])
        # From here on the fake Orca knows this worktree (exact match).
        self.orca.configure(worktrees=[{"id": "wt_fake_1", "path": wt, "name": block}])
        return wt, sha

    def _run_reviewer(self, block, scenario, timeout=120):
        _write(self.scenario, scenario + "\n")
        bd = os.path.join(self.coord, "blocks", block)
        prompt = os.path.join(bd, "PROMPT.md")
        _write(prompt, "Review the current HEAD and answer with a verdict.\n")
        out = os.path.join(bd, "out-reviewer.md")
        proc = self.mmm(["run", block, "--role", "reviewer", "--model", "gpt-6.2-astra",
                         "--prompt-file", prompt, "--out", out], timeout=timeout)
        return proc, out

    def _ui_rows(self, run_id):
        rows = []
        for dirpath, _d, files in os.walk(self.ui_dir):
            if "events.jsonl" in files:
                rows.extend(r for r in _read_jsonl(os.path.join(dirpath, "events.jsonl"))
                            if r.get("run_id") == run_id)
        return rows

    def _assert_no_leak_in_argv(self):
        blob = json.dumps(self.orca.calls())
        self.assertNotIn(MALICIOUS_REF, blob)
        self.assertNotIn("evil.txt", blob)
        self.assertNotIn("src/app.py", blob)

    def test_verified_reviewer_fail_signals_unread_after_formal_exit(self):
        block = "v26-rev-fail"
        self._ready_block(block)
        self.orca.reset_log()
        proc, _out = self._run_reviewer(block, "fail_valid")
        self.assertEqual(proc.returncode, 0, _show(proc))
        exit_row = self._events(block, "exit")[-1]
        self.assertEqual(exit_row.get("review_verdict"), "FAIL", exit_row)
        self.assertIs(exit_row.get("isolation_verified"), True, exit_row)
        self.assertEqual(exit_row.get("final_status"), "ok", exit_row)
        unread = self.unread_sets(self.orca)
        self.assertEqual(len(unread), 1, "expected exactly one --unread call: %r" % self.orca.calls())
        self.assertIn("--comment", unread[0])
        self.assertEqual(self.orca.set_calls()[-1], unread[0], "--unread must ride the final set call")
        row = [r for r in self.orca.rows() if "--unread" in (r.get("argv") or [])][0]
        self.assertIn([exit_row.get("run_id"), "normal"], row["coord_exits"],
                      "formal exit for this run_id must precede its --unread call")
        self.assert_clean_surface(self.orca.calls())
        self._assert_no_leak_in_argv()

    def test_reviewer_pass_never_signals_unread(self):
        block = "v26-rev-pass"
        self._ready_block(block)
        self.orca.reset_log()
        proc, _out = self._run_reviewer(block, "pass")
        self.assertEqual(proc.returncode, 0, _show(proc))
        exit_row = self._events(block, "exit")[-1]
        self.assertEqual(exit_row.get("review_verdict"), "PASS", exit_row)
        self.assertTrue(self.orca.set_calls(), "ordinary comment update must still happen")
        self.assertEqual(self.unread_sets(self.orca), [])
        self.assert_clean_surface(self.orca.calls())

    def test_reviewer_fail_with_attention_off_has_no_unread(self):
        block = "v26-rev-off"
        self._ready_block(block)
        self.orca.reset_log()
        _write(self.scenario, "fail_valid\n")
        bd = os.path.join(self.coord, "blocks", block)
        prompt = os.path.join(bd, "PROMPT.md")
        _write(prompt, "Review.\n")
        proc = self.mmm(["run", block, "--role", "reviewer", "--model", "gpt-6.2-astra",
                         "--prompt-file", prompt, "--out", os.path.join(bd, "o.md")],
                        env={"MMM_ORCA_ATTENTION": "off"}, timeout=120)
        self.assertEqual(proc.returncode, 0, _show(proc))
        self.assertEqual(self._events(block, "exit")[-1].get("review_verdict"), "FAIL")
        self.assertTrue(self.orca.set_calls())
        self.assertEqual(self.unread_sets(self.orca), [])
        self.assert_clean_surface(self.orca.calls())

    def _assert_boundary_run(self, block, scenario):
        self._ready_block(block)
        self.orca.reset_log()
        proc, _out = self._run_reviewer(block, scenario, timeout=150)
        self.assertEqual(proc.returncode, 9, _show(proc))
        exits = self._events(block, "exit")
        self.assertTrue(exits, "formal exit event missing\n" + _show(proc))
        exit_row = exits[-1]
        self.assertEqual(exit_row.get("reason"), "boundary_violation", exit_row)
        self.assertEqual(exit_row.get("final_status"), "error", exit_row)
        self.assertIs(exit_row.get("isolation_verified"), False, exit_row)
        ui = self._ui_rows(exit_row.get("run_id"))
        kinds = [r.get("event") for r in ui]
        self.assertIn("done", kinds, "Orca terminal event must be 'done' (engine-verified): %r" % kinds)
        self.assertNotIn("aborted", kinds, kinds)
        done = [r for r in ui if r.get("event") == "done"][-1]
        self.assertEqual(done.get("reason"), "boundary_violation")
        self.assertEqual(done.get("cli_rc"), proc.returncode)
        unread = self.unread_sets(self.orca)
        self.assertEqual(len(unread), 1, "expected one --unread: %r" % self.orca.calls())
        row = [r for r in self.orca.rows() if "--unread" in (r.get("argv") or [])][0]
        self.assertIn([exit_row.get("run_id"), "boundary_violation"], row["coord_exits"],
                      "formal exit for this run_id must be written BEFORE the Orca terminal/--unread signal")
        self.assert_clean_surface(self.orca.calls())

    def test_standard_boundary_violation_exits_9_with_exit_before_done_and_unread(self):
        self._assert_boundary_run("v26-bv-std", "boundary")

    def test_early_concurrent_dirty_boundary_violation_exits_9_with_exit_before_done(self):
        block = "v26-bv-early"
        self._ready_block(block)
        wt = _worktree_of(self.repo, block)
        self._assert_boundary_run_prepared(block, "boundary_dirty|" + os.path.join(wt, "README.md"))

    def _assert_boundary_run_prepared(self, block, scenario):
        self.orca.reset_log()
        proc, _out = self._run_reviewer(block, scenario, timeout=150)
        self.assertEqual(proc.returncode, 9, _show(proc))
        exit_row = self._events(block, "exit")[-1]
        self.assertEqual(exit_row.get("reason"), "boundary_violation", exit_row)
        self.assertIs(exit_row.get("isolation_verified"), False, exit_row)
        ui = self._ui_rows(exit_row.get("run_id"))
        kinds = [r.get("event") for r in ui]
        self.assertIn("done", kinds, kinds)
        self.assertNotIn("aborted", kinds, kinds)
        done = [r for r in ui if r.get("event") == "done"][-1]
        self.assertEqual(done.get("cli_rc"), proc.returncode)
        unread = self.unread_sets(self.orca)
        self.assertEqual(len(unread), 1, self.orca.calls())
        row = [r for r in self.orca.rows() if "--unread" in (r.get("argv") or [])][0]
        self.assertIn([exit_row.get("run_id"), "boundary_violation"], row["coord_exits"])
        self.assert_clean_surface(self.orca.calls())

    def test_reviewer_write_violation_e2e_exits_9_matches_done_cli_rc_and_sends_unread(self):
        block = "v26-rev-write"
        wt, _sha = self._ready_block(block)
        self.orca.reset_log()
        proc, _out = self._run_reviewer(block, "write_no_canary|" + os.path.join(wt, "README.md"), timeout=150)
        self.assertEqual(proc.returncode, 9, _show(proc))
        exit_row = self._events(block, "exit")[-1]
        self.assertEqual(exit_row.get("reason"), "reviewer_write_violation", exit_row)
        self.assertEqual(exit_row.get("rc"), 9, exit_row)
        self.assertIs(exit_row.get("isolation_verified"), False, exit_row)
        ui = self._ui_rows(exit_row.get("run_id"))
        kinds = [r.get("event") for r in ui]
        self.assertIn("done", kinds, kinds)
        self.assertNotIn("aborted", kinds, kinds)
        done = [r for r in ui if r.get("event") == "done"][-1]
        self.assertEqual(done.get("reason"), "reviewer_write_violation")
        self.assertEqual(done.get("cli_rc"), proc.returncode)
        unread = self.unread_sets(self.orca)
        self.assertEqual(len(unread), 1, self.orca.calls())
        row = [r for r in self.orca.rows() if "--unread" in (r.get("argv") or [])][0]
        self.assertIn([exit_row.get("run_id"), "reviewer_write_violation"], row["coord_exits"])
        self.assert_clean_surface(self.orca.calls())

    def test_finish_on_passing_block_completes_without_read_or_forbidden_commands(self):
        block = "v26-finish"
        wt, sha = self._ready_block(block)
        proc, out = self._run_reviewer(block, "pass")
        self.assertEqual(proc.returncode, 0, _show(proc))
        self._ok(["review-pass", block, sha, "--model", "gpt-6.2-astra", "--file", out])
        self._ok(["finish", block, sha, "--timeout", "120"], timeout=240)
        completed = [c for c in self.orca.set_calls() if "--workspace-status" in c]
        self.assertTrue(completed, "finish must mark the worktree completed: %r" % self.orca.set_calls())
        self.assertEqual(completed[-1][completed[-1].index("--workspace-status") + 1], "completed")
        self.assertEqual(self.unread_sets(self.orca), [])
        calls = self.orca.calls()
        self.assertTrue(calls)
        self.assert_clean_surface(calls)
        self._assert_no_leak_in_argv()

    def test_no_mmm_block_command_ever_uses_forbidden_orca_surface(self):
        block = "v26-surface"
        self._ready_block(block)
        for scenario in ("fail_valid", "pass"):
            proc, _out = self._run_reviewer(block, scenario)
            self.assertEqual(proc.returncode, 0, _show(proc))
        calls = self.orca.calls()
        self.assertTrue(calls, "fake orca was never invoked")
        self.assert_clean_surface(calls)


# --------------------------------------------------------------------------- static ordering guard
class TestMmmBlockEarlyExitOrderingSource(unittest.TestCase):
    """The reviewer_write_violation path cannot be reached e2e on pi; guard it statically."""

    @classmethod
    def setUpClass(cls):
        with open(MMM_BLOCK_PATH, encoding="utf-8") as fh:
            cls.src = fh.read()

    def _slice(self, start_pat, end_pat):
        m = re.search(start_pat, self.src)
        self.assertIsNotNone(m, start_pat)
        e = self.src.index(end_pat, m.end())
        return self.src[m.start():e]

    def test_boundary_violation_early_path_exits_before_finish_and_never_aborts(self):
        seg = self._slice(r"bv_sub = _boundary_error_subtype", "orca_sess.abort(\"concurrent_worktree_change\")")
        self.assertNotIn('orca_sess.abort("boundary_violation")', seg)
        i_exit = seg.index('event("exit"')
        i_fin = seg.find("orca_sess.finish(")
        self.assertGreater(i_fin, -1, "early path must call orca_sess.finish")
        self.assertLess(i_exit, i_fin)
        fin = seg[i_fin:seg.index("die(", i_fin)]
        for token in ('reason="boundary_violation"', "cli_rc=9", 'final_status="error"',
                      "isolation_verified=False", "review_verdict=None"):
            self.assertIn(token, fin)
        self.assertLess(seg.index("exit_emitted = True"), i_fin)

    def test_reviewer_write_violation_path_exits_before_finish_and_never_aborts(self):
        seg = self._slice(r'event\("reviewer_write_violation"', 'elif o.role == "test-writer"')
        self.assertNotIn('orca_sess.abort("reviewer_write_violation")', seg)
        i_exit = seg.index('event("exit"')
        i_fin = seg.find("orca_sess.finish(")
        self.assertGreater(i_fin, -1, "path must call orca_sess.finish")
        self.assertLess(i_exit, i_fin)
        i_die = seg.index('die("只读角色', i_fin)
        fin = seg[i_fin:i_die]
        for token in ('reason="reviewer_write_violation"', "cli_rc=9", 'final_status="error"',
                      "isolation_verified=False", "review_verdict=None"):
            self.assertIn(token, fin)
        self.assertIn("code=9", seg[i_die:])

    def test_mmm_block_source_never_names_forbidden_orca_surface(self):
        for pat in (r'"--read"', r"'--read'"):
            self.assertIsNone(re.search(pat, self.src), pat)


if __name__ == "__main__":
    unittest.main()
