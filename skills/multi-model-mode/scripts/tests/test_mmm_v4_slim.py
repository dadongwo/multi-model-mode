#!/usr/bin/env python3
"""Behavioral and structural regression tests for Multi-Model Mode v5.0.0."""

import io
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
SCRIPTS_DIR = os.path.dirname(TESTS_DIR)
SKILL_DIR = os.path.dirname(SCRIPTS_DIR)
REPO_ROOT = os.path.dirname(os.path.dirname(SKILL_DIR))

if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import mmm_diff_audit
import mmm_thumb

SKILL_MD = os.path.join(SKILL_DIR, "SKILL.md")
OPENAI_YAML = os.path.join(SKILL_DIR, "agents", "openai.yaml")
DISPATCH_PREAMBLE = os.path.join(SKILL_DIR, "templates", "dispatch-preamble.md")
TASK_BRIEF_TPL = os.path.join(SKILL_DIR, "templates", "TASK-BRIEF.template.md")
TOOLBOX_MD = os.path.join(SKILL_DIR, "references", "toolbox.md")
HIGH_RISK_MD = os.path.join(SKILL_DIR, "references", "high-risk.md")
MACHINE_SAFETY = os.path.join(REPO_ROOT, "rules", "machine-safety.md")
SYNC_PS1 = os.path.join(REPO_ROOT, "sync.ps1")
SYNC_SH = os.path.join(REPO_ROOT, "sync.sh")


def _read(path):
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _write(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(content)


def _git(cwd, *args):
    proc = subprocess.run(
        ["git", "-C", cwd, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        raise AssertionError("git %s failed: %s\n%s" % (args, proc.stdout, proc.stderr))
    return proc.stdout


class TestV5LeanStructureAndArchival(unittest.TestCase):
    def test_v5_line_and_byte_budgets_and_fallback_policy(self):
        skill_txt = _read(SKILL_MD)
        skill_lines = skill_txt.splitlines()
        self.assertLessEqual(len(skill_lines), 30, "SKILL.md must stay <= 30 lines, got %d" % len(skill_lines))
        self.assertLessEqual(len(skill_txt.encode("utf-8")), 4200, "SKILL.md byte budget exceeded")
        for required in ("v5.0.0", "orchestration", "0 审", "Opus 5.5", "Carbon", "Neon", "dispatch-preamble.md", "bak/candidate-"):
            self.assertIn(required, skill_txt)
        for forbidden in ("压过", "Armored Normal", "异脑双审", "5–10 分钟", "mmm-block", "mmm_quota", "必须中文"):
            self.assertNotIn(forbidden, skill_txt)

        if os.path.isfile(MACHINE_SAFETY):
            ms_txt = _read(MACHINE_SAFETY)
            self.assertLessEqual(len(ms_txt.encode("utf-8")), 1250, "machine-safety.md byte budget exceeded")
            self.assertIn("git push", ms_txt)
            self.assertNotIn("异脑双审", ms_txt)

        yaml_txt = _read(OPENAI_YAML)
        self.assertIn("allow_implicit_invocation: false", yaml_txt)
        self.assertIn("v5", yaml_txt)
        self.assertNotIn("mmm-block", yaml_txt)

        pre_txt = _read(DISPATCH_PREAMBLE)
        self.assertLessEqual(len(pre_txt.splitlines()), 10)
        self.assertIn("spawn_agent", pre_txt)
        self.assertIn("mmm_thumb.py", pre_txt)

        self.assertTrue(os.path.isfile(TASK_BRIEF_TPL))

        tb_txt = _read(TOOLBOX_MD)
        self.assertIn("v5.0.0", tb_txt)
        self.assertIn("grok-pool/grok-4.7", tb_txt)
        self.assertIn("capture_output=True", tb_txt)
        self.assertNotIn("mmm-block.cmd", tb_txt)

        hr_txt = _read(HIGH_RISK_MD)
        self.assertIn("v5.0.0", hr_txt)
        self.assertLessEqual(len(hr_txt.splitlines()), 25)
        self.assertNotIn("mmm-block.cmd", hr_txt)

    def test_legacy_mmm_block_and_quota_archived_cleanly(self):
        removed = (
            os.path.join(SCRIPTS_DIR, "mmm-block"),
            os.path.join(SCRIPTS_DIR, "mmm-block.cmd"),
            os.path.join(SCRIPTS_DIR, "mmm_v2.py"),
            os.path.join(SCRIPTS_DIR, "mmm_quota.py"),
            os.path.join(SCRIPTS_DIR, "mmm_orca.py"),
            os.path.join(SCRIPTS_DIR, "mmm_retire.py"),
            os.path.join(SCRIPTS_DIR, "mmm_live_view.py"),
            os.path.join(SCRIPTS_DIR, "pi_ro_guard.ts"),
            os.path.join(SCRIPTS_DIR, "hooks"),
            os.path.join(SKILL_DIR, "config"),
            os.path.join(SKILL_DIR, "references", "commands.md"),
            os.path.join(SKILL_DIR, "templates", "HANDOFF.template.md"),
        )
        for path in removed:
            self.assertFalse(os.path.exists(path), "Legacy file/dir must be archived out of active skill: %s" % path)

        if os.path.isfile(SYNC_PS1):
            ps1 = _read(SYNC_PS1)
            self.assertNotIn("-WithHooks", ps1)
            self.assertNotIn("\n    cur = $full", ps1)
        if os.path.isfile(SYNC_SH):
            sh = _read(SYNC_SH)
            self.assertNotIn("--with-hooks", sh)


class TestMmmThumbContactSheet(unittest.TestCase):
    def test_contact_sheet_creation_and_size_cap(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow not installed")

        with tempfile.TemporaryDirectory(prefix="mmm-thumb-") as td:
            in_dir = os.path.join(td, "shots")
            os.makedirs(in_dir)
            colors = [(210, 80, 60), (60, 180, 90), (70, 110, 220), (220, 190, 70), (140, 80, 190)]
            for i, col in enumerate(colors, 1):
                im = Image.new("RGB", (1280, 720), col)
                im.save(os.path.join(in_dir, "shot_%02d.png" % i))

            out_jpg = os.path.join(td, "grid.jpg")
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = mmm_thumb.main([in_dir, "-o", out_jpg, "--cols", "3", "--cell-width", "360", "--max-kb", "250", "--json"])
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["count"], 5)
            self.assertEqual(payload["total_found"], 5)
            self.assertFalse(payload["sampled"])
            self.assertLessEqual(os.path.getsize(out_jpg), 250 * 1024)
            with Image.open(out_jpg) as res_im:
                self.assertEqual((payload["width"], payload["height"]), res_im.size)

    def test_sampling_boundaries_and_cli_messages(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow not installed")

        with tempfile.TemporaryDirectory(prefix="mmm-thumb-bounds-") as td:
            in_dir = os.path.join(td, "frames")
            os.makedirs(in_dir)
            for i in range(25):
                im = Image.new("RGB", (240, 135), ((i * 11) % 255, 90, 140))
                im.save(os.path.join(in_dir, "frame_%02ds.png" % i))

            # max_images=0 => unlimited
            sel0, tot0, samp0 = mmm_thumb.collect_images([in_dir], max_images=0, return_meta=True)
            self.assertEqual((len(sel0), tot0, samp0), (25, 25, False))

            # max_images=1 => first only, CLI text must NOT claim "first & last preserved"
            out1 = os.path.join(td, "one.jpg")
            buf1 = io.StringIO()
            with redirect_stdout(buf1):
                rc1 = mmm_thumb.main([in_dir, "-o", out1, "--max-images", "1"])
            self.assertEqual(rc1, 0)
            txt1 = buf1.getvalue()
            self.assertIn("sampled first of 25", txt1)
            self.assertNotIn("first & last preserved", txt1)

            # max_images=2 => exact first and last
            sel2, tot2, samp2 = mmm_thumb.collect_images([in_dir], max_images=2, return_meta=True)
            self.assertEqual((len(sel2), tot2, samp2), (2, 25, True))
            self.assertEqual([os.path.basename(p) for p in sel2], ["frame_00s.png", "frame_24s.png"])

            # max_images=24 on 25 files => 24 unique indices keeping 00s and 24s
            sel24, tot24, samp24 = mmm_thumb.collect_images([in_dir], max_images=24, return_meta=True)
            self.assertEqual((len(sel24), len(set(sel24)), tot24, samp24), (24, 24, 25, True))
            self.assertEqual(os.path.basename(sel24[0]), "frame_00s.png")
            self.assertEqual(os.path.basename(sel24[-1]), "frame_24s.png")

            # n=24 with max_images=24 => not sampled
            os.remove(os.path.join(in_dir, "frame_24s.png"))
            sel24_exact, tot24_exact, samp24_exact = mmm_thumb.collect_images([in_dir], max_images=24, return_meta=True)
            self.assertEqual((len(sel24_exact), tot24_exact, samp24_exact), (24, 24, False))

    def test_output_inside_input_dir_excluded_and_noisy_sheet_respects_size_and_dims(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow not installed")

        with tempfile.TemporaryDirectory(prefix="mmm-thumb-noisy-") as td:
            in_dir = os.path.join(td, "shots")
            os.makedirs(in_dir)
            rng = random.Random(42)
            for i in range(18):
                raw = bytes(rng.getrandbits(8) for _ in range(160 * 160 * 3))
                im = Image.frombytes("RGB", (160, 160), raw)
                im.save(os.path.join(in_dir, "shot_%02d.png" % i))

            # Output placed INSIDE input dir with name sorting AFTER shot_17.png
            out_inside = os.path.join(in_dir, "z_grid.jpg")
            for _run in range(2):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = mmm_thumb.main([in_dir, "-o", out_inside, "--max-images", "10", "--max-kb", "120", "--json"])
                self.assertEqual(rc, 0)
                payload = json.loads(buf.getvalue())
                self.assertEqual(payload["total_found"], 18)
                self.assertEqual(payload["items"][-1]["name"], "shot_17.png")
                self.assertLessEqual(os.path.getsize(out_inside), 120 * 1024)
                with Image.open(out_inside) as res_im:
                    self.assertEqual((payload["width"], payload["height"]), res_im.size)


class TestMmmDiffAudit(unittest.TestCase):
    def _make_repo(self, td):
        repo = os.path.join(td, "repo")
        os.makedirs(repo)
        _git(repo, "init")
        _git(repo, "config", "user.email", "demo@example.com")
        _git(repo, "config", "user.name", "Demo")
        _write(os.path.join(repo, "src", "app.py"), "def add(a, b):\n    return a + b\n")
        _write(
            os.path.join(repo, "tests", "test_app.py"),
            "import unittest\nfrom src.app import add\n\nclass T(unittest.TestCase):\n"
            "    def test_add(self):\n"
            "        self.assertEqual(add(1, 2), 3)\n"
            "        self.assertEqual(add(0, 0), 0)\n"
            "        self.assertEqual(add(-1, 1), 0)\n"
            "        self.assertEqual(add(5, 5), 10)\n",
        )
        _git(repo, "add", "-A")
        _git(repo, "commit", "-m", "init")
        return repo

    def test_clean_normal_diff_passes(self):
        with tempfile.TemporaryDirectory(prefix="mmm-audit-") as td:
            repo = self._make_repo(td)
            _write(os.path.join(repo, "src", "app.py"), "def add(a, b):\n    return int(a) + int(b)\n")
            res = mmm_diff_audit.audit_workspace(repo)
            self.assertEqual(res["exit_code"], 0, res)
            self.assertEqual(res["verdict"], "PASS")

    def test_subdirectory_snapshot_and_audit_resolve_git_root_cleanly(self):
        with tempfile.TemporaryDirectory(prefix="mmm-audit-subdir-") as td:
            repo = self._make_repo(td)
            _write(os.path.join(repo, "src", "app.py"), "def add(a, b):\n    return a + b + 1\n")
            subdir = os.path.join(repo, "src")
            snap = mmm_diff_audit.snapshot_workspace(subdir)
            self.assertTrue(snap["is_git"])
            self.assertIn("src/app.py", snap["files"])
            self.assertIsNotNone(snap["files"]["src/app.py"]["sha256"])

            baseline = os.path.join(td, "sub_base.json")
            self.assertEqual(mmm_diff_audit.main(["--cwd", subdir, "--save-baseline", baseline]), 0)
            self.assertEqual(mmm_diff_audit.main(["--cwd", subdir, "--check-clean", baseline]), 0)
            _write(os.path.join(repo, "src", "app.py"), "def add(a, b):\n    return a + b + 2\n")
            self.assertEqual(mmm_diff_audit.main(["--cwd", subdir, "--check-clean", baseline]), 2)

    def test_git_error_fails_closed_with_exit_2(self):
        with tempfile.TemporaryDirectory(prefix="mmm-audit-giterr-") as td:
            repo = self._make_repo(td)
            with mock.patch.object(
                mmm_diff_audit, "_run_git", return_value=(128, "", "fatal: detected dubious ownership in repository")
            ):
                rc = mmm_diff_audit.main(["--cwd", repo, "--json"])
                self.assertEqual(rc, 2)

    def test_deleted_test_file_blocks_unless_reason_given_and_never_waives_skip(self):
        with tempfile.TemporaryDirectory(prefix="mmm-audit-") as td:
            repo = self._make_repo(td)
            os.remove(os.path.join(repo, "tests", "test_app.py"))
            res = mmm_diff_audit.audit_workspace(repo)
            self.assertEqual(res["exit_code"], 2, res)
            self.assertEqual(res["verdict"], "BLOCK")

            res_allowed = mmm_diff_audit.audit_workspace(repo, allow_test_deletion_reason="replaced by new suite")
            self.assertEqual(res_allowed["exit_code"], 1, res_allowed)

            # Adding an untracked test with @unittest.skip MUST still block even with deletion reason!
            _write(
                os.path.join(repo, "tests", "test_new.py"),
                "import unittest\nclass N(unittest.TestCase):\n    @unittest.skip('no')\n    def test_x(self): pass\n",
            )
            res_skip = mmm_diff_audit.audit_workspace(repo, allow_test_deletion_reason="replaced by new suite")
            self.assertEqual(res_skip["exit_code"], 2, res_skip)
            self.assertTrue(any(b["kind"] == "added_test_skip" for b in res_skip["blocks"]))

    def test_deleted_file_diff_does_not_bleed_assertions_into_previous_test_file(self):
        with tempfile.TemporaryDirectory(prefix="mmm-audit-bleed-") as td:
            repo = self._make_repo(td)
            _write(
                os.path.join(repo, "tests", "test_zeta.py"),
                "import unittest\nclass Z(unittest.TestCase):\n    def test_z(self):\n"
                "        self.assertEqual(1, 1)\n        self.assertEqual(2, 2)\n"
                "        self.assertEqual(3, 3)\n        self.assertEqual(4, 4)\n        self.assertEqual(5, 5)\n",
            )
            _git(repo, "add", "-A")
            _git(repo, "commit", "-m", "add zeta")

            app_test = os.path.join(repo, "tests", "test_app.py")
            _write(app_test, _read(app_test) + "# minor comment\n")
            os.remove(os.path.join(repo, "tests", "test_zeta.py"))

            res = mmm_diff_audit.audit_workspace(repo)
            self.assertEqual(res["exit_code"], 2, res)
            reduced = [b for b in res["blocks"] if b["kind"] == "reduced_test_assertions"]
            self.assertEqual(reduced, [], "deleted test_zeta.py must not bleed assertion count: %r" % (res,))
            deleted = [b for b in res["blocks"] if b["kind"] == "deleted_test_file"]
            self.assertEqual(len(deleted), 1)
            self.assertEqual(deleted[0]["path"], "tests/test_zeta.py")

    def test_secret_is_redacted_even_when_line_hits_other_high_risk_pattern(self):
        with tempfile.TemporaryDirectory(prefix="mmm-audit-redact-") as td:
            repo = self._make_repo(td)
            fake_secret = "sk-" + "Z" * 28
            _write(os.path.join(repo, "src", "app.py"), "skip_auth = True; key = '%s'\n" % fake_secret)
            res = mmm_diff_audit.audit_workspace(repo)
            self.assertEqual(res["exit_code"], 1, res)
            serialized = json.dumps(res, ensure_ascii=False)
            self.assertNotIn("Z" * 20, serialized)
            self.assertIn("[REDACTED]", serialized)

    def test_baseline_clean_check_catches_sqlite3_wal_and_shm_mutations(self):
        with tempfile.TemporaryDirectory(prefix="mmm-audit-wal-") as td:
            repo = self._make_repo(td)
            _write(os.path.join(repo, ".gitignore"), ".env\n*.sqlite3*\n")
            _git(repo, "add", ".gitignore")
            _git(repo, "commit", "-m", "ignore sqlite3")
            wal = os.path.join(repo, "app.sqlite3-wal")
            shm = os.path.join(repo, "app.sqlite3-shm")
            _write(wal, "wal-v1\n")
            _write(shm, "shm-v1\n")

            baseline = os.path.join(td, "baseline.json")
            self.assertEqual(mmm_diff_audit.main(["--cwd", repo, "--save-baseline", baseline]), 0)
            self.assertEqual(mmm_diff_audit.main(["--cwd", repo, "--check-clean", baseline]), 0)

            _write(wal, "wal-v2\n")
            res = mmm_diff_audit.check_clean_against_baseline(repo, baseline)
            self.assertFalse(res["clean"], res)
            self.assertTrue(any("app.sqlite3-wal" in m for m in res["mutations"]), res)

    def test_non_git_directory_audit_and_clean_check_work_without_crash(self):
        with tempfile.TemporaryDirectory(prefix="mmm-audit-nongit-") as td:
            proj = os.path.join(td, "plain-proj")
            _write(os.path.join(proj, "main.py"), "print('hello')\n")
            res_ok = mmm_diff_audit.audit_workspace(proj)
            self.assertFalse(res_ok["is_git"])
            self.assertEqual(res_ok["exit_code"], 0, res_ok)

            baseline = os.path.join(td, "ng-base.json")
            self.assertEqual(mmm_diff_audit.main(["--cwd", proj, "--save-baseline", baseline]), 0)
            _write(os.path.join(proj, ".tmp", "review-carbon", "notes.md"), "played ok\n")
            self.assertEqual(mmm_diff_audit.main(["--cwd", proj, "--check-clean", baseline]), 0)

            _write(os.path.join(proj, "main.py"), "print('mutated')\n")
            self.assertEqual(mmm_diff_audit.main(["--cwd", proj, "--check-clean", baseline]), 2)


class TestSyncScriptBehavior(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt" and os.path.isfile(SYNC_PS1), "Windows sync.ps1 behavioral test")
    def test_sync_ps1_install_clean_and_pull_local_blocks_legacy_resurrection(self):
        pwsh = shutil.which("pwsh") or shutil.which("powershell")
        if not pwsh:
            self.skipTest("PowerShell not available")

        with tempfile.TemporaryDirectory(prefix="mmm-sync-test-") as td:
            fake_home = os.path.join(td, "home")
            fake_repo = os.path.join(td, "repo")
            os.makedirs(fake_home)
            os.makedirs(fake_repo, exist_ok=True)
            shutil.copy2(SYNC_PS1, os.path.join(fake_repo, "sync.ps1"))
            shutil.copytree(os.path.join(REPO_ROOT, "rules"), os.path.join(fake_repo, "rules"))
            shutil.copytree(
                SKILL_DIR,
                os.path.join(fake_repo, "skills", "multi-model-mode"),
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )
            _git(fake_repo, "init")

            env = os.environ.copy()
            env["HOME"] = fake_home
            env["USERPROFILE"] = fake_home

            def run_ps(*args):
                return subprocess.run(
                    [pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", os.path.join(fake_repo, "sync.ps1"), *args],
                    cwd=fake_repo,
                    env=env,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )

            # 1) Pre-populate stale v4 legacy file in fake local dir
            local_skill = os.path.join(fake_home, ".gemini", "config", "skills", "multi-model-mode")
            _write(os.path.join(local_skill, "SKILL.md"), "old v4\n")
            _write(os.path.join(local_skill, "scripts", "mmm_quota.py"), "# stale legacy\n")

            # 2) pull-local MUST refuse while legacy file exists in local dir (and keep repo intact!)
            r_refuse = run_ps("pull-local")
            self.assertNotEqual(r_refuse.returncode, 0, r_refuse.stdout + r_refuse.stderr)
            self.assertTrue(os.path.isfile(os.path.join(fake_repo, "skills", "multi-model-mode", "SKILL.md")))

            # 3) install replaces local cleanly (backs up old dir, removes stale mmm_quota.py from active local)
            r_inst = run_ps("install")
            self.assertEqual(r_inst.returncode, 0, r_inst.stdout + r_inst.stderr)
            self.assertFalse(os.path.exists(os.path.join(local_skill, "scripts", "mmm_quota.py")))
            self.assertTrue(os.path.isfile(os.path.join(local_skill, "SKILL.md")))
            self.assertTrue(os.path.isdir(os.path.join(fake_home, "Backups")))

            # 4) Clean pull-local now succeeds and does not resurrect archived files
            r_pull = run_ps("pull-local")
            self.assertEqual(r_pull.returncode, 0, r_pull.stdout + r_pull.stderr)
            self.assertFalse(os.path.exists(os.path.join(fake_repo, "skills", "multi-model-mode", "scripts", "mmm_quota.py")))

            # 5) Install with missing repo SKILL.md fails preflight and keeps existing local skill intact!
            os.rename(
                os.path.join(fake_repo, "skills", "multi-model-mode", "SKILL.md"),
                os.path.join(fake_repo, "skills", "multi-model-mode", "SKILL.md.bak"),
            )
            r_bad = run_ps("install")
            self.assertNotEqual(r_bad.returncode, 0)
            self.assertTrue(os.path.isfile(os.path.join(local_skill, "SKILL.md")))


if __name__ == "__main__":
    unittest.main()
