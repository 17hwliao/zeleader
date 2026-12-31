"""Adversarial regression tests for Zeleader v1.6.1 hardening (dual-agent evaluation findings F-01..F-14)."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import project_state as pstate  # noqa: E402
import stage_gate as gate  # noqa: E402
import verification as verify_mod  # noqa: E402


class V161HardeningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.project = self.root / "proj_a"
        self.project.mkdir()
        (self.project / "app.py").write_text("VAL = 1\n", encoding="utf-8")
        (self.project / "README.md").write_text("# A\n", encoding="utf-8")
        self.project_b = self.root / "proj_b"
        self.project_b.mkdir()
        (self.project_b / "main.py").write_text("X = 1\n", encoding="utf-8")
        self.states_a = self.root / "states_a"
        self.states_b = self.root / "states_b"
        self.states_c = self.root / "states_c"
        self.states_d = self.root / "states_d"
        self.shared_projects = self.root / "shared_projects"
        self.ev_a = {"session_id": "sess-A", "turn_id": "t1"}
        self.ev_b = {"session_id": "sess-B", "turn_id": "t1"}
        self.ev_c = {"session_id": "sess-C", "turn_id": "t1"}
        self.ev_d = {"session_id": "sess-D", "turn_id": "t1"}

    def tearDown(self):
        self.tmp.cleanup()

    def act(self, ev, states, action, **data):
        return gate.process(ev, states, action, data, project_state_dir=self.shared_projects)

    def test_f01_verify_checks_ownership_before_running_command(self):
        self.act(self.ev_a, self.states_a, "plan", phase_key="p1", title="P1",
                 project_root=str(self.project), criteria=["ok"], confirmed=True)
        # B claims ownership
        self.act(self.ev_b, self.states_b, "claim", project_root=str(self.project),
                 phase_key="p1", human_confirmed=True, approval_note="B takes over")
        # A tries to verify -> MUST fail in preflight BEFORE invoking run_verification_command!
        with patch.object(verify_mod, "run_verification_command") as mock_runner:
            with self.assertRaises(pstate.ConflictError):
                self.act(self.ev_a, self.states_a, "verify", phase_key="p1", layer="floor",
                         scope=["app.py"], command=[sys.executable, "-B", "-c", "print('should not run')"])
            self.assertEqual(mock_runner.call_count, 0)

    def test_f02_handoff_claim_requires_dispatched_target_match_and_one_time_use(self):
        self.act(self.ev_a, self.states_a, "plan", phase_key="h-phase", title="Handoff",
                 project_root=str(self.project), criteria=["done"], confirmed=True)
        offer = self.act(self.ev_a, self.states_a, "complete", phase_key="h-phase",
                         checks=[{"id": "c1", "status": "met", "evidence": "ok"}],
                         summary="done", safe=True, has_next=True, next_action="n", benefit="clean")
        self.act(self.ev_a, self.states_a, "choose", phase_key="h-phase", offer_id=offer["offer_id"],
                 choice="handoff", human_confirmed=True, approval_note="handoff")
        self.act(self.ev_a, self.states_a, "handoff-progress", phase_key="h-phase",
                 handoff_id="h-99", status="saved", evidence="saved")
        self.act(self.ev_a, self.states_a, "handoff-progress", phase_key="h-phase",
                 handoff_id="h-99", status="created", target_thread_id="sess-B", evidence="created")
        self.act(self.ev_a, self.states_a, "handoff-progress", phase_key="h-phase",
                 handoff_id="h-99", status="verified", evidence="verified")

        # Cannot claim when only verified (rank 2 < dispatched rank 3)
        with self.assertRaisesRegex(ValueError, "dispatched"):
            self.act(self.ev_b, self.states_b, "claim", project_root=str(self.project),
                     phase_key="h-phase", handoff_id="h-99")

        # Dispatch -> now rank 3, target = sess-B
        self.act(self.ev_a, self.states_a, "handoff-progress", phase_key="h-phase",
                 handoff_id="h-99", status="dispatched", evidence="dispatched")

        # Wrong session C cannot hijack handoff designated for sess-B
        with self.assertRaisesRegex(ValueError, "designated for target"):
            self.act(self.ev_c, self.states_c, "claim", project_root=str(self.project),
                     phase_key="h-phase", handoff_id="h-99")

        # Designated session B succeeds -> becomes active & consumed
        c1 = self.act(self.ev_b, self.states_b, "claim", project_root=str(self.project),
                      phase_key="h-phase", handoff_id="h-99")
        self.assertTrue(c1["claimed"])
        self.assertEqual(c1["status"], "active")

        # Same session B repeating claim is idempotent
        c2 = self.act(self.ev_b, self.states_b, "claim", project_root=str(self.project),
                      phase_key="h-phase", handoff_id="h-99")
        self.assertFalse(c2["claimed"])
        self.assertTrue(c2["already_claimed"])

        # Another session D trying to reuse handoff_id fails
        with self.assertRaises(ValueError):
            self.act(self.ev_d, self.states_d, "claim", project_root=str(self.project),
                     phase_key="h-phase", handoff_id="h-99")

    def test_f02_human_claim_of_handoff_in_progress_resets_to_active(self):
        self.act(self.ev_a, self.states_a, "plan", phase_key="h2", title="H2",
                 project_root=str(self.project), criteria=["done"], confirmed=True)
        offer = self.act(self.ev_a, self.states_a, "complete", phase_key="h2",
                         checks=[{"id": "c1", "status": "met", "evidence": "ok"}],
                         summary="done", safe=True, has_next=True, next_action="n", benefit="clean")
        self.act(self.ev_a, self.states_a, "choose", phase_key="h2", offer_id=offer["offer_id"],
                 choice="handoff", human_confirmed=True, approval_note="handoff")
        res = self.act(self.ev_b, self.states_b, "claim", project_root=str(self.project),
                       phase_key="h2", human_confirmed=True, approval_note="manual takeover")
        self.assertEqual(res["status"], "active")

    def test_f06_old_session_cannot_resurrect_closed_phase_or_overwrite_new_phase(self):
        self.act(self.ev_a, self.states_a, "plan", phase_key="x", title="X",
                 project_root=str(self.project), criteria=["x"], steps=["s1"], confirmed=True)
        self.act(self.ev_b, self.states_b, "claim", project_root=str(self.project),
                 phase_key="x", human_confirmed=True, approval_note="B claims")
        self.act(self.ev_b, self.states_b, "checkpoint", phase_key="x", completed_steps=["s1"])
        self.act(self.ev_b, self.states_b, "complete", phase_key="x",
                 checks=[{"id": "c1", "status": "met", "evidence": "ok"}],
                 summary="x done", safe=True, has_next=False)
        self.act(self.ev_b, self.states_b, "plan", phase_key="y", title="Y",
                 project_root=str(self.project), criteria=["y"], confirmed=True)

        # Old session A still thinks x is active; attempting checkpoint MUST raise ConflictError!
        with self.assertRaises(pstate.ConflictError):
            self.act(self.ev_a, self.states_a, "checkpoint", phase_key="x", completed_steps=["s1"])

        ps = gate.process({}, self.states_b, "project-status", {"project_root": str(self.project)},
                          project_state_dir=self.shared_projects)
        self.assertEqual(ps["current_phase"], "y")
        self.assertEqual(ps["phase"]["ownership"]["owner_session"], "sess-B")

    def test_f07_stale_session_mirror_cannot_regress_project_revision_after_partial_write(self):
        self.act(self.ev_a, self.states_a, "plan", phase_key="rev-p", title="Rev",
                 project_root=str(self.project), criteria=["old"], steps=["s1"], confirmed=True)
        # Snapshot session A at r1, then advance project ledger to r2 via amend
        sess_path = gate.state_path(self.states_a, "sess-A")
        stale_session_bytes = sess_path.read_bytes()
        a1 = self.act(self.ev_a, self.states_a, "amend", phase_key="rev-p", criteria=["new"],
                      human_confirmed=True, approval_note="bump to r2")
        self.assertEqual(a1["plan_revision"], 2)
        # Simulate second write (session write) having failed by restoring stale r1 session file
        sess_path.write_bytes(stale_session_bytes)

        # Now stale r1 session tries checkpoint without CAS -> Project Ledger MUST refuse revision regression!
        with self.assertRaisesRegex(pstate.ConflictError, "regression"):
            self.act(self.ev_a, self.states_a, "checkpoint", phase_key="rev-p", completed_steps=["s1"])

        ps = gate.process({}, self.states_a, "project-status", {"project_root": str(self.project)},
                          project_state_dir=self.shared_projects)
        self.assertEqual(ps["phase"]["plan_revision"], 2)

    def test_f08_f09_f10_verification_gate_blocks_failures_mismatches_and_masked_failures(self):
        self.act(self.ev_a, self.states_a, "plan", phase_key="vg", title="VG",
                 project_root=str(self.project), criteria=["code", "ui"], confirmed=True)
        # 1. Floor verification fails
        v_fail = self.act(self.ev_a, self.states_a, "verify", phase_key="vg", layer="floor",
                          scope=["app.py"], command=[sys.executable, "-B", "-c", "import sys; sys.exit(1)"])["receipt"]
        self.assertEqual(v_fail["result"], "failed")
        # Attempting to close via static checks while floor failed MUST be blocked (F-08)!
        blocked = self.act(self.ev_a, self.states_a, "complete", phase_key="vg",
                           checks=[
                               {"id": "c1", "status": "met", "kind": "static", "layer": "floor", "evidence": "read it"},
                               {"id": "c2", "status": "met", "kind": "static", "layer": "truth", "evidence": "read it"},
                           ], summary="try close", safe=True, has_next=False)
        self.assertFalse(blocked.get("completed"))
        self.assertEqual(blocked["why"], "verification_failed")

        # 2. Floor passes now with same verification_id -> clears previous failure
        v_pass = self.act(self.ev_a, self.states_a, "verify", phase_key="vg", layer="floor",
                          scope=["app.py"], verification_id=v_fail["verification_id"],
                          command=[sys.executable, "-B", "-c", "import app; assert app.VAL == 1"])["receipt"]
        self.assertEqual(v_pass["result"], "passed")

        # 3. Layer mismatch: Floor receipt cannot satisfy Truth check (F-09)!
        mismatch = self.act(self.ev_a, self.states_a, "complete", phase_key="vg",
                            checks=[
                                {"id": "c1", "status": "met", "kind": "command", "layer": "floor",
                                 "receipt_id": v_pass["receipt_id"], "evidence": "floor ok"},
                                {"id": "c2", "status": "met", "kind": "render", "layer": "truth",
                                 "receipt_id": v_pass["receipt_id"], "evidence": "wrong layer"},
                            ], summary="mismatch", safe=True, has_next=False)
        self.assertEqual(mismatch["why"], "stale_or_invalid_receipts")
        self.assertEqual(mismatch["stale_checks"][0]["reason"], "layer_mismatch")

        # 4. Newer failure on same verification_id cannot be masked by citing older passing receipt (F-10)!
        self.act(self.ev_a, self.states_a, "verify", phase_key="vg", layer="floor",
                 scope=["app.py"], verification_id=v_pass["verification_id"],
                 command=[sys.executable, "-B", "-c", "import sys; sys.exit(1)"])
        masked = self.act(self.ev_a, self.states_a, "complete", phase_key="vg",
                          checks=[
                              {"id": "c1", "status": "met", "kind": "command", "layer": "floor",
                               "receipt_id": v_pass["receipt_id"], "evidence": "cite old pass"},
                              {"id": "c2", "status": "met", "kind": "static", "evidence": "ok"},
                          ], summary="masked", safe=True, has_next=False)
        self.assertEqual(masked["why"], "stale_or_invalid_receipts")
        self.assertEqual(masked["stale_checks"][0]["reason"], "superseded_by_newer_failure")

        # 5. r1 not_applicable receipt rejected on r2 AND cannot satisfy met (F-09)
        na_rec = self.act(self.ev_a, self.states_a, "verify", phase_key="vg", source="host_tool",
                          kind="render", layer="truth", result="not_applicable", evidence="CLI only")["receipt"]
        na_as_met = self.act(self.ev_a, self.states_a, "complete", phase_key="vg",
                             checks=[
                                 {"id": "c1", "status": "met", "kind": "static", "evidence": "ok"},
                                 {"id": "c2", "status": "met", "kind": "render", "layer": "truth",
                                  "receipt_id": na_rec["receipt_id"], "evidence": "na as met"},
                             ], summary="bad", safe=True, has_next=False)
        self.assertEqual(na_as_met["stale_checks"][0]["reason"], "not_applicable_cannot_satisfy_met")

        # Amend to r2 -> r1 not_applicable becomes stale
        self.act(self.ev_a, self.states_a, "amend", phase_key="vg", criteria=["code2", "ui2"],
                 human_confirmed=True, approval_note="r2")
        stale_na = verify_mod.evaluate_receipt_freshness(na_rec, self.project, current_plan_revision=2, current_edit_revision=0)
        self.assertFalse(stale_na["fresh"])
        self.assertEqual(stale_na["reason"], "plan_revision_changed")

    def test_f03_mute_and_cross_project_superseded_sync_to_project_ledgers(self):
        self.act(self.ev_a, self.states_a, "plan", phase_key="pa-1", title="PA1",
                 project_root=str(self.project), criteria=["a"], confirmed=True)
        self.act(self.ev_a, self.states_a, "complete", phase_key="pa-1",
                 checks=[{"id": "c1", "status": "met", "evidence": "ok"}],
                 summary="done", safe=True, has_next=True, next_action="next")
        # Mute -> both session and project A must show dismissed!
        self.act(self.ev_a, self.states_a, "mute", human_confirmed=True, approval_note="quiet")
        ps_a = gate.process({}, self.states_a, "project-status", {"project_root": str(self.project)},
                            project_state_dir=self.shared_projects)
        self.assertEqual(ps_a["phase"]["status"], "dismissed")

        # Resume, create awaiting_choice on project A, then plan on project B -> project A synced to superseded!
        self.act(self.ev_a, self.states_a, "resume", human_confirmed=True, approval_note="resume")
        self.act(self.ev_a, self.states_a, "plan", phase_key="pa-2", title="PA2",
                 project_root=str(self.project), criteria=["a2"], confirmed=True)
        self.act(self.ev_a, self.states_a, "complete", phase_key="pa-2",
                 checks=[{"id": "c1", "status": "met", "evidence": "ok"}],
                 summary="done", safe=True, has_next=True, next_action="next")
        self.act(self.ev_a, self.states_a, "plan", phase_key="pb-1", title="PB1",
                 project_root=str(self.project_b), criteria=["b1"], confirmed=True)
        ps_a2 = gate.process({}, self.states_a, "project-status", {"project_root": str(self.project)},
                             project_state_dir=self.shared_projects)
        self.assertEqual(ps_a2["phase"]["status"], "superseded")
        self.assertEqual(ps_a2["phase"]["superseded_by"], "pb-1")

    def test_f11_f13_f14_empty_scope_zero_tests_redaction_and_duplicate_receipt_id(self):
        empty_dir = self.project / "empty_dir"
        empty_dir.mkdir()
        self.act(self.ev_a, self.states_a, "plan", phase_key="sc", title="SC",
                 project_root=str(self.project), criteria=["ok"], confirmed=True)
        # Empty / missing scope -> scope_valid=False -> evaluate_receipt_freshness returns unverified!
        rec_empty = self.act(self.ev_a, self.states_a, "verify", phase_key="sc", layer="floor",
                             scope=["empty_dir"], command=[sys.executable, "-B", "-c", "print('ok')"])["receipt"]
        self.assertFalse(rec_empty["scope_valid"])
        ev_empty = verify_mod.evaluate_receipt_freshness(rec_empty, self.project, 1, 0)
        self.assertFalse(ev_empty["fresh"])
        self.assertEqual(ev_empty["reason"], "incomplete_or_empty_scope")

        # Duplicate explicit receipt_id rejected
        self.act(self.ev_a, self.states_a, "verify", phase_key="sc", layer="floor", scope=["app.py"],
                 receipt_id="dup-1", command=[sys.executable, "-B", "-c", "print('ok')"])
        with self.assertRaisesRegex(ValueError, "duplicate receipt_id"):
            self.act(self.ev_a, self.states_a, "verify", phase_key="sc", layer="floor", scope=["app.py"],
                     receipt_id="dup-1", command=[sys.executable, "-B", "-c", "print('ok')"])

        # Sensitive token in output is redacted before persisting to receipt (built dynamically so scanners do not flag test fixtures)
        secret = "sk" + "-proj-" + "1234567890abcdefghijklmnop"
        rec_sec = self.act(self.ev_a, self.states_a, "verify", phase_key="sc", layer="floor", scope=["app.py"],
                           command=[sys.executable, "-B", "-c", f"print('token={secret}')"])["receipt"]
        self.assertNotIn(secret, rec_sec["output_summary"])
        self.assertIn("[REDACTED_TOKEN]", rec_sec["output_summary"])

        # unittest discovering 0 tests MUST be marked failed (F-13)
        rec_zero = self.act(self.ev_a, self.states_a, "verify", phase_key="sc", layer="floor", scope=["app.py"],
                            command=[sys.executable, "-B", "-m", "unittest", "discover", "-s", "empty_dir"])["receipt"]
        self.assertEqual(rec_zero["result"], "failed")
        self.assertIn("zero tests discovered", rec_zero["output_summary"])

    def test_f12_plan_idempotency_and_amend_preserves_unchanged_step_progress(self):
        self.act(self.ev_a, self.states_a, "plan", phase_key="idem", title="Idem",
                 project_root=str(self.project), criteria=["c1"], steps=["step1", "step2"], confirmed=True)
        # Re-planning with different steps must fail
        with self.assertRaises(ValueError):
            self.act(self.ev_a, self.states_a, "plan", phase_key="idem", title="Idem",
                     project_root=str(self.project), criteria=["c1"], steps=["step1", "DIFFERENT"], confirmed=True)
        # Complete s1, then amend criteria while passing identical steps -> s1 progress preserved!
        self.act(self.ev_a, self.states_a, "checkpoint", phase_key="idem", completed_steps=["s1"])
        self.act(self.ev_a, self.states_a, "amend", phase_key="idem", criteria=["c1-updated"],
                 steps=["step1", "step2"], human_confirmed=True, approval_note="update criteria only")
        steps = {s["id"]: s for s in self.act(self.ev_a, self.states_a, "status")["phase"]["steps"]}
        self.assertEqual(steps["s1"]["status"], "completed")
        self.assertEqual(steps["s2"]["status"], "pending")

    def test_f05_project_prune_and_strict_exit_code(self):
        self.act(self.ev_a, self.states_a, "plan", phase_key="done-p", title="Done",
                 project_root=str(self.project), criteria=["ok"], confirmed=True)
        # Test --strict-exit on failing verify via CLI -> exit code 2
        cmd = [
            sys.executable, "-B", "-X", "utf8", str(SCRIPTS / "stage_gate.py"),
            "--state-dir", str(self.states_a), "--project-state-dir", str(self.shared_projects),
            "--session-id", "sess-A", "--action", "verify", "--phase-key", "done-p",
            "--layer", "floor", "--scope", "app.py", "--strict-exit",
            "--", sys.executable, "-B", "-c", "import sys; sys.exit(1)",
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)

        # Complete phase via fresh pass, age project ledger, verify project-prune dry-run + apply
        v_ok = self.act(self.ev_a, self.states_a, "verify", phase_key="done-p", layer="floor",
                        scope=["app.py"],
                        verification_id=json.loads(proc.stdout)["receipt"]["verification_id"],
                        command=[sys.executable, "-B", "-c", "print('ok')"])["receipt"]
        self.act(self.ev_a, self.states_a, "complete", phase_key="done-p",
                 checks=[{"id": "c1", "status": "met", "kind": "command", "layer": "floor",
                          "receipt_id": v_ok["receipt_id"], "evidence": "ok"}],
                 summary="done", safe=True, has_next=False)
        pl_path = pstate.project_ledger_path(self.shared_projects, self.project)
        old_ts = time.time() - 90 * 86400
        os.utime(pl_path, (old_ts, old_ts))
        dry = gate.process({}, self.states_a, "project-prune", {"max_age_days": 60, "dry_run": True},
                           project_state_dir=self.shared_projects)
        self.assertEqual(dry["would_prune"], 1)
        self.assertTrue(pl_path.exists())
        real = gate.process({}, self.states_a, "project-prune", {"max_age_days": 60, "dry_run": False},
                            project_state_dir=self.shared_projects)
        self.assertEqual(real["pruned"], 1)
        self.assertFalse(pl_path.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
