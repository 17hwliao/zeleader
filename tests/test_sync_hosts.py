import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import sync_hosts as syncer


class SyncHostsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.src = self.root / "source"
        self.src.mkdir()
        (self.src / "SKILL.md").write_text("# Zeleader\n", encoding="utf-8")
        (self.src / "scripts").mkdir()
        (self.src / "scripts" / "stage_gate.py").write_text("print('ok')\n", encoding="utf-8")
        # Excluded noise in source should never enter RELEASE.json or targets
        (self.src / "scripts" / "__pycache__").mkdir()
        (self.src / "scripts" / "__pycache__" / "stage_gate.cpython-310.pyc").write_bytes(b"pyc")
        (self.src / ".orca" / "tasks").mkdir(parents=True)
        (self.src / ".orca" / "tasks" / "spec.md").write_text("task", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_refresh_manifest_and_verify_detects_missing_mismatched_extra(self):
        info = syncer.refresh_manifest(self.src, version="1.5.0", released="2026-12-27")
        self.assertTrue(info["refreshed"])
        self.assertEqual(info["file_count"], 2)
        manifest = json.loads((self.src / "RELEASE.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["version"], "1.5.0")
        self.assertEqual(manifest["license"], "Apache-2.0")
        self.assertEqual(sorted(manifest["files_sha256"].keys()), ["SKILL.md", "scripts/stage_gate.py"])
        self.assertTrue(syncer.verify_dir(self.src)["valid"])

        # Mismatch
        (self.src / "SKILL.md").write_text("# Tampered\n", encoding="utf-8")
        bad = syncer.verify_dir(self.src)
        self.assertFalse(bad["valid"])
        self.assertEqual(bad["mismatched"], ["SKILL.md"])

        # Restore and add extra + remove one
        (self.src / "SKILL.md").write_text("# Zeleader\n", encoding="utf-8")
        (self.src / "extra.txt").write_text("untracked", encoding="utf-8")
        (self.src / "scripts" / "stage_gate.py").unlink()
        bad2 = syncer.verify_dir(self.src)
        self.assertFalse(bad2["valid"])
        self.assertEqual(bad2["missing"], ["scripts/stage_gate.py"])
        self.assertEqual(bad2["extra"], ["extra.txt"])

    def test_sync_dry_run_does_not_write_and_apply_mirrors_and_prunes_stale(self):
        syncer.refresh_manifest(self.src, version="1.5.0", released="2026-12-27")
        dest = self.root / "host_dest"
        (dest / "old_dir").mkdir(parents=True)
        (dest / "old_dir" / "stale.txt").write_text("stale", encoding="utf-8")
        (dest / "scripts" / "__pycache__").mkdir(parents=True)
        (dest / "scripts" / "__pycache__" / "old.pyc").write_bytes(b"old")
        (dest / ".git").mkdir()
        (dest / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")

        preview = syncer.sync_hosts(self.src, [dest], apply=False)
        self.assertTrue(preview["dry_run"])
        self.assertFalse(preview["synced"])
        self.assertIn("SKILL.md", preview["targets"][0]["copy"])
        self.assertIn("old_dir/stale.txt", preview["targets"][0]["delete"])
        self.assertFalse((dest / "SKILL.md").exists())
        self.assertTrue((dest / "old_dir" / "stale.txt").exists())

        applied = syncer.sync_hosts(self.src, [dest], apply=True)
        self.assertTrue(applied["synced"])
        self.assertTrue(applied["targets"][0]["verify"]["valid"])
        self.assertEqual((dest / "SKILL.md").read_bytes(), (self.src / "SKILL.md").read_bytes())
        self.assertFalse((dest / "old_dir" / "stale.txt").exists())
        self.assertFalse((dest / "old_dir").exists())
        self.assertFalse((dest / "scripts" / "__pycache__").exists())
        self.assertTrue((dest / ".git" / "HEAD").exists())

    def test_sync_apply_refuses_stale_source_manifest(self):
        syncer.refresh_manifest(self.src, version="1.5.0", released="2026-12-27")
        (self.src / "SKILL.md").write_text("# Unrefreshed edit\n", encoding="utf-8")
        dest = self.root / "dest"
        res = syncer.sync_hosts(self.src, [dest], apply=True)
        self.assertFalse(res["synced"])
        self.assertFalse(dest.exists())

    def test_cli_end_to_end(self):
        dest = self.root / "cli_dest"
        cmd_base = [sys.executable, "-B", "-X", "utf8", str(SCRIPTS / "sync_hosts.py")]
        r1 = subprocess.run(cmd_base + ["--refresh-manifest", "--source", str(self.src),
                                        "--version", "1.5.0", "--released", "2026-12-27"],
                            capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r1.returncode, 0, r1.stderr)
        r2 = subprocess.run(cmd_base + ["--verify", "--target", str(self.src)],
                            capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        r3 = subprocess.run(cmd_base + ["--sync", "--apply", "--source", str(self.src), "--dest", str(dest)],
                            capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r3.returncode, 0, r3.stderr)
        self.assertTrue(json.loads(r3.stdout)["synced"])
        r4 = subprocess.run(cmd_base + ["--verify", "--target", str(dest)],
                            capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r4.returncode, 0, r4.stderr)


    def test_protected_metadata_and_cache_preview(self):
        syncer.refresh_manifest(self.src)
        dest = self.root / "mirror"
        for rel in [".orca/keep.pyc", ".git/__pycache__/keep", "extra.pyc", "cache/__pycache__/data"]:
            path = dest / rel
            path.parent.mkdir(exist_ok=True, parents=True)
            path.touch()
        preview = syncer.sync_target(self.src, dest)
        self.assertCountEqual(preview["delete"], ["extra.pyc", "cache/__pycache__/data"])
        self.assertTrue((dest / "extra.pyc").exists())
        syncer.sync_target(self.src, dest, apply=True)
        self.assertTrue((dest / ".orca/keep.pyc").exists())
        self.assertTrue((dest / ".git/__pycache__/keep").exists())
        self.assertFalse((dest / "extra.pyc").exists())
        self.assertFalse((dest / "cache").exists())
        same = syncer.sync_target(self.src, dest)
        self.assertFalse(same["copy"] or same["delete"])
        self.assertCountEqual(same["unchanged"], ["RELEASE.json", "SKILL.md", "scripts/stage_gate.py"])

    def test_separate_targets_and_overlap(self):
        syncer.refresh_manifest(self.src)
        targets = syncer.default_host_targets(self.root)
        for name, host in (("codex", ".codex"), ("antigravity", ".gemini/config"), ("claude", ".claude")):
            self.assertEqual(targets[name], self.root / host / "skills/zeleader")
        report = syncer.sync_hosts(self.src, targets.values(), apply=True)
        self.assertTrue(report["synced"])
        for bad in (self.src, self.root, self.src / "child"):
            with self.assertRaises(ValueError):
                syncer.sync_target(self.src, bad, apply=True)

    def test_bad_manifest_and_missing_target(self):
        self.assertFalse(syncer.verify_dir(self.root / "absent")["valid"])
        for raw in ("[]", "null", "{", "{}", '{"files_sha256": {}}'):
            (self.src / "RELEASE.json").write_text(raw, encoding="utf8")
            self.assertFalse(syncer.verify_dir(self.src)["valid"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
