#!/usr/bin/env python3
"""Behavioral and structural regression tests for Multi-Model Mode v5.1.0."""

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
        for required in ("v5.1.0", "orchestration", "0 审", "Opus 5.5", "Carbon", "Neon", "dispatch-preamble.md", "bak/candidate-", "references/high-risk.md"):
            self.assertIn(required, skill_txt)
        for forbidden in ("压过", "Armored Normal", "异脑双审", "5–10 分钟", "mmm-block", "mmm_quota", "必须中文", "全走 Orca"):
            self.assertNotIn(forbidden, skill_txt)

        if os.path.isfile(MACHINE_SAFETY):
            ms_txt = _read(MACHINE_SAFETY)
            self.assertLessEqual(len(ms_txt.encode("utf-8")), 1250, "machine-safety.md byte budget exceeded")
            self.assertIn("git push", ms_txt)
            self.assertIn("--no-verify", ms_txt)
            self.assertIn("references/high-risk.md", ms_txt)
            self.assertNotIn("异脑双审", ms_txt)

        yaml_txt = _read(OPENAI_YAML)
        self.assertIn("allow_implicit_invocation: false", yaml_txt)
        self.assertIn("v5.1.0", yaml_txt)
        self.assertNotIn("mmm-block", yaml_txt)
        self.assertNotIn("全走 Orca", yaml_txt)

        pre_txt = _read(DISPATCH_PREAMBLE)
        self.assertLessEqual(len(pre_txt.splitlines()), 10)
        self.assertIn("spawn_agent", pre_txt)
        self.assertIn("mmm_thumb.py", pre_txt)
        self.assertIn("--no-verify", pre_txt)

        self.assertTrue(os.path.isfile(TASK_BRIEF_TPL))

        tb_txt = _read(TOOLBOX_MD)
        self.assertIn("v5.1.0", tb_txt)
        self.assertIn("grok-pool/grok-4.7", tb_txt)
        self.assertIn("--no-mcp", tb_txt)
        pi_lines = [ln for ln in tb_txt.splitlines() if "| pi " in ln and "grok-pool/grok-4.7" in ln]
        self.assertEqual(len(pi_lines), 1, "Expected 1 canonical pi Grok 4.7 review command in toolbox.md")
        for tok in ("--mode json", "--no-session", "--no-mcp", '--tools "read,grep,find,ls"'):
            self.assertIn(tok, pi_lines[0])
        self.assertNotIn("bash", pi_lines[0].lower())
        self.assertIn("run-current", tb_txt)
        self.assertIn("codex -a never exec -s workspace-write", tb_txt)
        self.assertIn("capture_output=True", tb_txt)
        self.assertNotIn("mmm-block.cmd", tb_txt)
        self.assertNotIn("全部使用 Orca", tb_txt)

        hr_txt = _read(HIGH_RISK_MD)
        self.assertIn("v5.1.0", hr_txt)
        self.assertLessEqual(len(hr_txt.splitlines()), 25)
        self.assertIn("高危执行凭据", hr_txt)
        self.assertNotIn("mmm-block.cmd", hr_txt)
        self.assertNotIn("git config --unset core.hooksPath", hr_txt)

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

    def test_v51_high_risk_patterns_case_insensitive_tx_and_vault(self):
        with tempfile.TemporaryDirectory(prefix="mmm-audit-v51-pat-") as td:
            repo = self._make_repo(td)
            # Lowercase SQL lock & beginTransaction()
            _write(
                os.path.join(repo, "src", "app.py"),
                "def pay():\n    q = 'select * from accounts where id = 1 for update'\n    conn.beginTransaction()\n",
            )
            res = mmm_diff_audit.audit_workspace(repo)
            self.assertEqual(res["exit_code"], 1, res)
            kinds = {w["kind"] for w in res["warnings"]}
            self.assertIn("lock_or_tx", kinds, res)

            # Client credential vault path & refreshToken()
            _write(os.path.join(repo, "src", "app.py"), "def add(a, b):\n    return a + b\n")
            _write(os.path.join(repo, "src", "token-vault.js"), "export function sync() { return refreshToken(); }\n")
            res2 = mmm_diff_audit.audit_workspace(repo)
            self.assertEqual(res2["exit_code"], 1, res2)
            kinds2 = {w["kind"] for w in res2["warnings"]}
            self.assertIn("high_risk_path", kinds2, res2)
            self.assertIn("cred_or_token", kinds2, res2)

    def test_v51_clean_tree_last_commit_fallback_and_multi_commit_since_and_baseline_linkage(self):
        with tempfile.TemporaryDirectory(prefix="mmm-audit-v51-since-") as td:
            repo = self._make_repo(td)
            start_sha = _git(repo, "rev-parse", "HEAD").strip()

            # Commit 1: high-risk SQL lock change
            _write(os.path.join(repo, "src", "store.js"), "async function lockRow(conn) { await conn.beginTransaction(); return 'select * from t for update'; }\n")
            _git(repo, "add", "-A")
            _git(repo, "commit", "-m", "commit 1 high risk")

            # Clean working tree without --since MUST fall back to HEAD~1..HEAD and still warn!
            res_fb = mmm_diff_audit.audit_workspace(repo)
            self.assertEqual(res_fb["exit_code"], 1, res_fb)
            self.assertEqual(res_fb["audit_scope"], "last_commit_fallback(HEAD~1..HEAD)")

            # Commit 2: benign doc edit (hides commit 1 from HEAD~1..HEAD)
            _write(os.path.join(repo, "README.md"), "# benign edit\n")
            _git(repo, "add", "-A")
            _git(repo, "commit", "-m", "commit 2 benign")

            # --since start_sha MUST catch commit 1's high-risk lock across multiple commits!
            res_since = mmm_diff_audit.audit_workspace(repo, since=start_sha)
            self.assertEqual(res_since["exit_code"], 1, res_since)
            self.assertTrue(res_since["audit_scope"].startswith("since("), res_since)
            self.assertTrue(any(w["kind"] == "lock_or_tx" for w in res_since["warnings"]), res_since)

            # --save-baseline with --since MUST save baseline JSON AND propagate risk exit code + high-risk.md action!
            baseline = os.path.join(td, "base_v51.json")
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc_save = mmm_diff_audit.main(["--cwd", repo, "--since", start_sha, "--save-baseline", baseline])
            self.assertEqual(rc_save, 1, buf.getvalue())
            self.assertTrue(os.path.isfile(baseline))
            self.assertIn("references/high-risk.md", buf.getvalue())
            # Baseline file itself remains valid for --check-clean
            self.assertEqual(mmm_diff_audit.main(["--cwd", repo, "--check-clean", baseline]), 0)

            # --since HEAD with 0 changes marks checked_zero_unverified=True
            head_sha = _git(repo, "rev-parse", "HEAD").strip()
            res_zero = mmm_diff_audit.audit_workspace(repo, since=head_sha)
            self.assertEqual(res_zero["exit_code"], 0, res_zero)
            self.assertTrue(res_zero["checked_zero_unverified"], res_zero)

            # Invalid --since ref fails closed with exit 2
            self.assertEqual(mmm_diff_audit.main(["--cwd", repo, "--since", "nonexistent_ref_xyz"]), 2)

    def test_v51_p1_fixes_redaction_git_prefix_baseline_order_rename_lock_removal_and_staged(self):
        with tempfile.TemporaryDirectory(prefix="mmm-audit-v51-p1-") as td:
            repo = self._make_repo(td)
            start_sha = _git(repo, "rev-parse", "HEAD").strip()

            # P1-1: cred_or_token & plain token= & case-insensitive Bearer MUST redact values
            _write(
                os.path.join(repo, "src", "app.py"),
                'skip_auth = True; refresh_token = "SYNTHETIC_SECRET_XYZ_999"\n'
                'skip_auth = True; token = "TEST_ONLY_FIXTURE"\n'
                'skip_auth = True; headers = {"Authorization": "bearer DEMO1234"}\n',
            )
            res_cred = mmm_diff_audit.audit_workspace(repo)
            self.assertEqual(res_cred["exit_code"], 1, res_cred)
            cred_dump = json.dumps(res_cred, ensure_ascii=False)
            self.assertNotIn("SYNTHETIC_SECRET_XYZ_999", cred_dump)
            self.assertNotIn("TEST_ONLY_FIXTURE", cred_dump)
            self.assertNotIn("DEMO1234", cred_dump)
            self.assertIn("[REDACTED]", cred_dump)

            # P1-2: diff.noprefix=true & diff.mnemonicPrefix=true & log.showRoot=false MUST NOT break auditing
            _git(repo, "config", "diff.noprefix", "true")
            _git(repo, "config", "diff.mnemonicPrefix", "true")
            _git(repo, "config", "log.showRoot", "false")
            _write(os.path.join(repo, "src", "app.py"), "def lock():\n    return 'select * from t for update'\n")
            res_cfg = mmm_diff_audit.audit_workspace(repo)
            self.assertEqual(res_cfg["exit_code"], 1, res_cfg)
            self.assertTrue(any(w["kind"] == "lock_or_tx" for w in res_cfg["warnings"]), res_cfg)

            # P1-5: Removing existing lock/transaction protection in production code MUST warn
            _git(repo, "add", "-A")
            _git(repo, "commit", "-m", "add lock")
            _write(os.path.join(repo, "src", "app.py"), "def lock():\n    return 'select * from t'\n")
            res_rem = mmm_diff_audit.audit_workspace(repo)
            self.assertEqual(res_rem["exit_code"], 1, res_rem)
            self.assertTrue(any(w["kind"] == "removed_lock_or_tx" for w in res_rem["warnings"]), res_rem)

            # P1-3: --save-baseline validates BEFORE writing (invalid --since preserves existing baseline!)
            # AND saving baseline inside repo root (outside .tmp/) MUST NOT mask HEAD~1..HEAD fallback!
            _git(repo, "add", "-A")
            _git(repo, "commit", "-m", "remove lock")
            in_repo_baseline = os.path.join(repo, "baseline-in-repo.json")
            rc_in = mmm_diff_audit.main(["--cwd", repo, "--save-baseline", in_repo_baseline])
            self.assertEqual(rc_in, 1, "In-repo baseline must not mask HEAD~1..HEAD lock removal warning")
            before_bytes = _read(in_repo_baseline)
            _write(os.path.join(repo, "src", "app.py"), "def lock():\n    return 'changed'\n")
            self.assertEqual(mmm_diff_audit.main(["--cwd", repo, "--check-clean", in_repo_baseline]), 2)
            rc_bad = mmm_diff_audit.main(["--cwd", repo, "--since", "BAD_REF_999", "--save-baseline", in_repo_baseline])
            self.assertEqual(rc_bad, 2)
            self.assertEqual(_read(in_repo_baseline), before_bytes, "Failed --save-baseline must not overwrite old baseline")
            self.assertEqual(mmm_diff_audit.main(["--cwd", repo, "--check-clean", in_repo_baseline]), 2)
            os.remove(in_repo_baseline)
            _git(repo, "checkout", "--", "src/app.py")

            # P1-4: Renaming test into bak/ or losing test_* naming MUST BLOCK
            _write(os.path.join(repo, "bak", ".keep"), "")
            os.rename(os.path.join(repo, "tests", "test_app.py"), os.path.join(repo, "bak", "test_app.py"))
            _git(repo, "add", "-A")
            res_bak_mv = mmm_diff_audit.audit_workspace(repo)
            self.assertEqual(res_bak_mv["exit_code"], 2, res_bak_mv)
            self.assertTrue(any(b["kind"] == "deleted_test_file" for b in res_bak_mv["blocks"]), res_bak_mv)
            _git(repo, "reset", "--hard", "HEAD")

            os.rename(os.path.join(repo, "tests", "test_app.py"), os.path.join(repo, "tests", "helper.py"))
            _git(repo, "add", "-A")
            res_name_mv = mmm_diff_audit.audit_workspace(repo)
            self.assertEqual(res_name_mv["exit_code"], 2, res_name_mv)
            self.assertTrue(any(b["kind"] == "deleted_test_file" for b in res_name_mv["blocks"]), res_name_mv)
            _git(repo, "reset", "--hard", "HEAD")

            # P1-6: Staged high-risk change masked by reverting worktree MUST still be caught
            clean_head = _git(repo, "rev-parse", "HEAD").strip()
            orig_app = _read(os.path.join(repo, "src", "app.py"))
            _write(os.path.join(repo, "src", "app.py"), orig_app + "\ndb.BeginTx()\n")
            _git(repo, "add", "src/app.py")
            _write(os.path.join(repo, "src", "app.py"), orig_app)
            _write(os.path.join(repo, "README.md"), "# benign\n")
            res_staged = mmm_diff_audit.audit_workspace(repo, since=clean_head)
            self.assertEqual(res_staged["exit_code"], 1, res_staged)
            self.assertTrue(any(w["kind"] == "lock_or_tx" for w in res_staged["warnings"]), res_staged)

            # P2: Plural high-risk paths & concurrency.py & >256KB untracked file warning note
            _git(repo, "reset", "--hard", "HEAD")
            _write(os.path.join(repo, "src", "concurrency.py"), "x = 1\n")
            _write(os.path.join(repo, "src", "tokens.py"), "y = 1\n")
            _write(os.path.join(repo, "src", "huge_untracked.py"), "a" * (256 * 1024 + 10))
            res_p2 = mmm_diff_audit.audit_workspace(repo)
            self.assertEqual(res_p2["exit_code"], 1, res_p2)
            warn_paths = {w["path"] for w in res_p2["warnings"] if w["kind"] == "high_risk_path"}
            self.assertIn("src/concurrency.py", warn_paths, res_p2)
            self.assertIn("src/tokens.py", warn_paths, res_p2)
            self.assertEqual([x["path"] for x in res_p2["skipped_large_files"]], ["src/huge_untracked.py"])

            # Verify --since across start_sha still works cleanly
            self.assertEqual(mmm_diff_audit.audit_workspace(repo, since=start_sha)["exit_code"], 1)

            # P1-5 rename edge: renaming prod file to bak/ or tests/ while removing db.BeginTx() MUST warn
            _git(repo, "reset", "--hard", "HEAD")
            _write(os.path.join(repo, "src", "txmod.py"), "def run(db):\n    db.BeginTx()\n    return 1\n")
            _git(repo, "add", "src/txmod.py")
            _git(repo, "commit", "-m", "add txmod")
            _write(os.path.join(repo, "bak", ".keep"), "")
            _write(os.path.join(repo, "bak", "txmod.py"), "def run(db):\n    return 1\n")
            os.remove(os.path.join(repo, "src", "txmod.py"))
            _git(repo, "add", "-A")
            res_mv_bak = mmm_diff_audit.audit_workspace(repo)
            self.assertEqual(res_mv_bak["exit_code"], 1, res_mv_bak)
            self.assertTrue(any(w["kind"] == "removed_lock_or_tx" for w in res_mv_bak["warnings"]), res_mv_bak)
            _git(repo, "reset", "--hard", "HEAD")

            _write(os.path.join(repo, "tests", "helper_tx.py"), "def run(db):\n    return 1\n")
            os.remove(os.path.join(repo, "src", "txmod.py"))
            _git(repo, "add", "-A")
            res_mv_test = mmm_diff_audit.audit_workspace(repo)
            self.assertEqual(res_mv_test["exit_code"], 1, res_mv_test)
            self.assertTrue(any(w["kind"] == "removed_lock_or_tx" for w in res_mv_test["warnings"]), res_mv_test)
            _git(repo, "reset", "--hard", "HEAD")

            # P1-3 snapshot HEAD error: non-unborn git rev-parse HEAD failure MUST NOT silently overwrite baseline
            err_base = os.path.join(td, "err_base.json")
            _write(err_base, '{"sentinel": "keep-me"}\n')
            orig_run_git = mmm_diff_audit._run_git

            def _fail_head_only(cwd_arg, *g_args):
                if g_args == ("rev-parse", "--verify", "HEAD"):
                    return (128, "", "fatal: bad object HEAD")
                return orig_run_git(cwd_arg, *g_args)

            with mock.patch.object(mmm_diff_audit, "_run_git", side_effect=_fail_head_only):
                rc_head_err = mmm_diff_audit.main(["--cwd", repo, "--save-baseline", err_base])
            self.assertEqual(rc_head_err, 2)
            self.assertEqual(_read(err_base), '{"sentinel": "keep-me"}\n')

    def test_v51_conditional_skip_decorators_allowed_while_unconditional_skip_still_blocks(self):
        with tempfile.TemporaryDirectory(prefix="mmm-audit-cond-skip-") as td:
            repo = os.path.join(td, "repo")
            os.makedirs(repo)
            _git(repo, "init")
            _write(os.path.join(repo, "tests", "test_platform.py"), "import unittest\n")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "init")

            # Conditional skip decorators (cross-platform tests) MUST NOT falsely block
            _write(
                os.path.join(repo, "tests", "test_platform.py"),
                "import os, sys, unittest\n"
                "@unittest.skipUnless(os.name == 'nt', 'win only')\n"
                "def test_win():\n    assert True\n"
                "@unittest.skipIf(sys.platform == 'darwin', 'non-mac')\n"
                "def test_non_mac():\n    assert True\n"
                "@pytest.mark.skipif(os.name != 'nt', reason='win only')\n"
                "def test_pytest_win():\n    assert True\n",
            )
            res_cond = mmm_diff_audit.audit_workspace(repo)
            self.assertEqual(res_cond["exit_code"], 0, res_cond)
            self.assertEqual(res_cond["blocks"], [])

            # Unconditional @unittest.skip and @pytest.mark.skip MUST still block (exit 2)
            _write(
                os.path.join(repo, "tests", "test_platform.py"),
                "import unittest\n@unittest.skip('broken')\ndef test_bad():\n    assert True\n",
            )
            res_u = mmm_diff_audit.audit_workspace(repo)
            self.assertEqual(res_u["exit_code"], 2, res_u)
            self.assertTrue(any(b["kind"] == "added_test_skip" for b in res_u["blocks"]), res_u)

            _write(
                os.path.join(repo, "tests", "test_platform.py"),
                "import pytest\n@pytest.mark.skip(reason='broken')\ndef test_bad2():\n    assert True\n",
            )
            res_p = mmm_diff_audit.audit_workspace(repo)
            self.assertEqual(res_p["exit_code"], 2, res_p)
            self.assertTrue(any(b["kind"] == "added_test_skip" for b in res_p["blocks"]), res_p)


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
