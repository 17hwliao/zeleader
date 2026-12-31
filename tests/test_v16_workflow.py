"""Behavioral tests for Zeleader v1.6.0: Stage Brief, CAS, Checkpoint, Verification, Dual-Layer State."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import project_state as pstate  # noqa: E402
import stage_gate as gate  # noqa: E402
import verification as verify_mod  # noqa: E402


class V16WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.project = self.root / "demo_project"
        self.project.mkdir()
        (self.project / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
        (self.project / "README.md").write_text("# Demo\n", encoding="utf-8")
        self.states_a = self.root / "host_a_states"
        self.states_b = self.root / "host_b_states"
        self.shared_projects = self.root / "shared_projects"
        self.ev_a = {"session_id": "sess-codex", "turn_id": "t1"}
        self.ev_b = {"session_id": "sess-antigravity", "turn_id": "t1"}

    def tearDown(self):
        self.tmp.cleanup()

    def run_a(self, action, **data):
        return gate.process(self.ev_a, self.states_a, action, data, project_state_dir=self.shared_projects)

    def run_b(self, action, **data):
        return gate.process(self.ev_b, self.states_b, action, data, project_state_dir=self.shared_projects)

    def cli(self, state_dir, session_id, action, *extra, fails=False):
        cmd = [
            sys.executable, "-B", "-X", "utf8", str(SCRIPTS / "stage_gate.py"),
            "--state-dir", str(state_dir),
            "--project-state-dir", str(self.shared_projects),
            "--session-id", session_id,
            "--action", action,
            *extra,
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
        if fails:
            self.assertNotEqual(proc.returncode, 0, proc.stdout)
        else:
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return json.loads(proc.stdout)

    def test_stage_brief_default_settle_and_explicit_no_offer(self):
        res = self.run_a(
            "plan",
            phase_key="sync-feat",
            title="云同步核心",
            project_root=str(self.project),
            decision_level="L1",
            confirmed=True,
            criteria=["增量同步不丢数据"],
            non_goals=["不改动本地数据库表结构"],
            contracts=["冲突保留双版本"],
            verify_cmds=["python -m unittest"],
            plan_ref="docs/sync-plan.md#r1",
            steps=["实现增量协议", "补充回归测试"],
        )
        phase = res["phase"]
        self.assertEqual(phase["decision_level"], "L1")
        self.assertEqual(phase["plan_revision"], 1)
        self.assertTrue(phase["plan_hash"])
        self.assertEqual(len(phase["steps"]), 2)
        self.assertEqual(res["state_version"], 1)

        # Incomplete required steps block completion (Fail-Closed).
        blocked = self.run_a(
            "complete",
            phase_key="sync-feat",
            checks=[{"id": "c1", "status": "met", "kind": "command", "layer": "floor", "evidence": "ok"}],
            summary="尝试提前完成",
            safe=True,
            has_next=False,
        )
        self.assertFalse(blocked["eligible"])
        self.assertEqual(blocked["why"], "incomplete_steps")
        self.assertEqual(blocked["incomplete_steps"], ["s1", "s2"])

        # Batch complete steps and settle silently by default when has_next=False.
        cp = self.run_a("checkpoint", phase_key="sync-feat", completed_steps=["s1", "s2"], summary="全部步骤完成")
        self.assertTrue(cp["recorded"])
        done = self.run_a(
            "complete",
            phase_key="sync-feat",
            checks=[{"id": "c1", "status": "met", "kind": "command", "layer": "floor", "evidence": "ok"}],
            summary="增量同步验收通过",
            safe=True,
            has_next=False,
        )
        self.assertFalse(done["eligible"])
        self.assertTrue(done["completed"])
        self.assertEqual(done["why"], "direct_settle")
        self.assertEqual(done["status"], "closed")
        self.assertEqual(self.run_a("status")["phase"]["status"], "closed")

        # Also test --no-offer when has_next=True suppresses choice menu.
        self.run_a("plan", phase_key="next-feat", title="下阶段", project_root=str(self.project),
                   criteria=["行为达成"], confirmed=True)
        quiet = self.run_a(
            "complete", phase_key="next-feat",
            checks=[{"id": "c1", "status": "met", "evidence": "ok"}],
            summary="完成且静默继续", safe=True, has_next=True, next_action="后续模块", offer_choice=False,
        )
        self.assertEqual(quiet["why"], "direct_settle")
        self.assertEqual(quiet["status"], "continued")

    def test_awaiting_choice_auto_superseded_by_new_explicit_plan(self):
        self.run_a("plan", phase_key="stage-1", title="阶段一", project_root=str(self.project),
                   criteria=["功能一"], confirmed=True)
        offer = self.run_a(
            "complete", phase_key="stage-1",
            checks=[{"id": "c1", "status": "met", "evidence": "ok"}],
            summary="完成", safe=True, has_next=True, next_action="阶段二",
        )
        self.assertTrue(offer["eligible"])
        self.assertEqual(self.run_a("status")["phase"]["status"], "awaiting_choice")

        # Starting a new explicit stage supersedes old awaiting_choice cleanly instead of raising.
        res = self.run_a("plan", phase_key="stage-2", title="阶段二", project_root=str(self.project),
                         criteria=["功能二"], confirmed=True)
        self.assertTrue(res["registered"])
        self.assertEqual(res["superseded_phase"], "stage-1")
        full = gate.process(self.ev_a, self.states_a, "status", full=True, project_state_dir=self.shared_projects)
        old = full["phase_gate"]["phases"]["stage-1"]
        self.assertEqual(old["status"], "superseded")
        self.assertEqual(old["superseded_by"], "stage-2")
        self.assertEqual(old["superseded_reason"], "new_explicit_task")

        # Old offer cannot be answered afterwards.
        with self.assertRaises(ValueError):
            self.run_a("choose", phase_key="stage-1", offer_id=offer["offer_id"], choice="review",
                       human_confirmed=True, approval_note="迟到的选择")

    def test_checkpoint_skip_integrity_and_retry_stop_guard(self):
        self.run_a("plan", phase_key="retry-demo", title="重试测试", project_root=str(self.project),
                   criteria=["稳健"], steps=["步骤一", "步骤二"], confirmed=True)
        # Skipping without valid skip_reason or explanatory note is rejected.
        with self.assertRaises(ValueError):
            self.run_a("checkpoint", phase_key="retry-demo",
                       step_updates=[{"id": "s1", "status": "skipped", "skip_reason": "missing_env", "note": "无环境"}])
        with self.assertRaises(ValueError):
            self.run_a("checkpoint", phase_key="retry-demo",
                       step_updates=[{"id": "s1", "status": "skipped", "skip_reason": "not_applicable", "note": ""}])

        # First failure -> failed; second identical failure with no changed_input -> blocked + stop_recommended.
        r1 = self.run_a("checkpoint", phase_key="retry-demo",
                        step_updates=[{"id": "s1", "status": "failed", "error_signature": "ImportError: foo"}])
        self.assertNotIn("stop_recommended", r1)
        r2 = self.run_a("checkpoint", phase_key="retry-demo",
                        step_updates=[{"id": "s1", "status": "failed", "error_signature": "ImportError: foo"}])
        self.assertTrue(r2["stop_recommended"])
        self.assertEqual(r2["why"], "repeated_failure_without_new_evidence")
        steps = {s["id"]: s for s in self.run_a("status")["phase"]["steps"]}
        self.assertEqual(steps["s1"]["status"], "blocked")

        # Validly skipping s2 with reason+note succeeds, while blocked s1 still blocks complete.
        self.run_a("checkpoint", phase_key="retry-demo",
                   step_updates=[{"id": "s2", "status": "skipped", "skip_reason": "not_applicable", "note": "仅单平台需求"}])
        res = self.run_a("complete", phase_key="retry-demo",
                         checks=[{"id": "c1", "status": "met", "evidence": "ok"}],
                         summary="试完成", safe=True, has_next=False)
        self.assertEqual(res["why"], "incomplete_steps")
        self.assertEqual(res["incomplete_steps"], ["s1"])

    def test_targeted_post_edit_invalidation_and_antiforgery(self):
        self.run_a("plan", phase_key="verify-demo", title="验证演示", project_root=str(self.project),
                   criteria=["核心代码通过", "文档可读"], confirmed=True)
        # Anti-forgery: bare echo or shell wrappers swallowing failures are rejected.
        for bad_cmd in (
            ["echo", "PASSED"],
            ["sh", "-c", "false || true"],
            ["cmd", "/c", "echo ok"],
            ["powershell", "-Command", "Write-Output ok"],
            ["cmd", "/c", "false & exit /b 0"],
        ):
            with self.subTest(bad_cmd=bad_cmd), self.assertRaises(ValueError):
                self.run_a("verify", phase_key="verify-demo", layer="floor", scope=["app.py"], command=bad_cmd)
        with self.assertRaises(ValueError):
            self.run_a("verify", phase_key="verify-demo", source="executor_receipt",
                       layer="floor", result="passed", evidence="自称通过")

        # Run real python command (-B avoids same-second .pyc staleness) scoped strictly to app.py.
        v_res = self.run_a(
            "verify", phase_key="verify-demo", layer="floor", scope=["app.py"],
            command=[sys.executable, "-B", "-c", "import app; assert app.VALUE == 1; print('verified ok')"],
        )
        receipt = v_res["receipt"]
        self.assertEqual(receipt["source"], "executor_receipt")
        self.assertEqual(receipt["result"], "passed")
        self.assertTrue(receipt["scope_bound"])

        # Editing README.md (outside scope=['app.py']) MUST NOT invalidate the receipt!
        (self.project / "README.md").write_text("# Updated Docs\n", encoding="utf-8")
        fresh = verify_mod.evaluate_receipt_freshness(receipt, self.project, current_plan_revision=1, current_edit_revision=0)
        self.assertTrue(fresh["fresh"])
        self.assertEqual(fresh["status"], "fresh")

        # Editing app.py (inside scope) MUST invalidate receipt and fail-closed on complete!
        (self.project / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
        stale_complete = self.run_a(
            "complete", phase_key="verify-demo",
            checks=[
                {"id": "c1", "status": "met", "kind": "command", "layer": "floor",
                 "receipt_id": receipt["receipt_id"], "evidence": "旧回执"},
                {"id": "c2", "status": "met", "kind": "static", "layer": "truth", "evidence": "文档核对"},
            ],
            summary="尝试用过期回执完成", safe=True, has_next=False,
        )
        self.assertFalse(stale_complete["eligible"])
        self.assertEqual(stale_complete["why"], "stale_or_invalid_receipts")
        self.assertEqual(stale_complete["stale_checks"][0]["reason"], "scope_files_changed")

        # Re-verify after edit -> now passes cleanly with Floor/Truth summary (old stale v1 must not poison floor!).
        v_res2 = self.run_a(
            "verify", phase_key="verify-demo", layer="floor", scope=["app.py"],
            command=[sys.executable, "-B", "-c", "import app; assert app.VALUE == 2; print('re-verified')"],
        )
        t_res = self.run_a(
            "verify", phase_key="verify-demo", source="host_tool", kind="render", layer="truth",
            result="passed", scope=["README.md"], evidence="真实检查通过",
        )
        ok = self.run_a(
            "complete", phase_key="verify-demo", require_receipts=True,
            checks=[
                {"id": "c1", "status": "met", "kind": "command", "layer": "floor",
                 "receipt_id": v_res2["receipt"]["receipt_id"], "evidence": "最新回执通过"},
                {"id": "c2", "status": "met", "kind": "render", "layer": "truth",
                 "receipt_id": t_res["receipt"]["receipt_id"], "evidence": "真实核验通过"},
            ],
            summary="全部新鲜回执通过", safe=True, has_next=False,
        )
        self.assertTrue(ok["completed"])
        self.assertEqual(ok["verification_summary"]["floor"], "pass")
        self.assertEqual(ok["verification_summary"]["truth"], "pass")

    def test_require_receipts_blocks_bare_self_declared_command_check(self):
        self.run_a("plan", phase_key="strict-v", title="严格验证", project_root=str(self.project),
                   criteria=["命令通过"], confirmed=True)
        res = self.run_a(
            "complete", phase_key="strict-v", require_receipts=True,
            checks=[{"id": "c1", "status": "met", "kind": "command", "layer": "floor", "evidence": "口头通过"}],
            summary="无回执", safe=True, has_next=False,
        )
        self.assertFalse(res["eligible"])
        self.assertEqual(res["why"], "missing_trusted_receipts")

    def test_cas_optimistic_lock_and_cross_agent_ownership_and_claim(self):
        p1 = self.run_a("plan", phase_key="shared-work", title="跨宿主协同", project_root=str(self.project),
                        criteria=["完成接口"], steps=["步骤1", "步骤2"], confirmed=True)
        self.assertEqual(p1["state_version"], 1)

        # Read-only project-status works without session_id from any host.
        ps = gate.process({}, self.states_b, "project-status", {"project_root": str(self.project)},
                          project_state_dir=self.shared_projects)
        self.assertEqual(ps["current_phase"], "shared-work")
        self.assertEqual(ps["ownership"]["owner_session"] if "ownership" in ps else ps["phase"]["ownership"]["owner_session"], "sess-codex")

        # Another session cannot start a conflicting phase on the same project while sess-codex owns an active one.
        with self.assertRaises(pstate.ConflictError):
            self.run_b("plan", phase_key="other-work", title="冲突阶段", project_root=str(self.project),
                       criteria=["覆盖"], confirmed=True)
        # Ensure host B session ledger was NOT written on conflict!
        self.assertFalse(gate.state_path(self.states_b, "sess-antigravity").exists())

        # Stale expected_revision or expected_state_version aborts atomically.
        with self.assertRaises(pstate.ConflictError):
            self.run_a("checkpoint", phase_key="shared-work", completed_steps=["s1"], expected_revision=99)
        with self.assertRaises(pstate.ConflictError):
            self.run_a("checkpoint", phase_key="shared-work", completed_steps=["s1"], expected_state_version=99)

        # Valid checkpoint with matching CAS succeeds.
        cp = self.run_a("checkpoint", phase_key="shared-work", completed_steps=["s1"],
                        expected_revision=1, expected_state_version=1)
        self.assertEqual(cp["state_version"], 2)

        # Host B explicitly claims ownership -> imports full phase & blocks Host A stale writes.
        claimed = self.run_b("claim", project_root=str(self.project), phase_key="shared-work",
                             human_confirmed=True, approval_note="切换到 Antigravity 继续执行")
        self.assertTrue(claimed["claimed"])
        self.assertEqual(claimed["ownership"]["owner_session"], "sess-antigravity")
        self.assertEqual(self.run_b("status")["phase"]["steps"][0]["status"], "completed")

        # Host A trying to mutate afterwards is blocked by ownership ConflictError, and Host A session stays intact.
        before_a = gate.state_path(self.states_a, "sess-codex").read_bytes()
        with self.assertRaises(pstate.ConflictError):
            self.run_a("checkpoint", phase_key="shared-work", completed_steps=["s2"])
        self.assertEqual(gate.state_path(self.states_a, "sess-codex").read_bytes(), before_a)

        # Host B finishes s2 and settles cleanly.
        self.run_b("checkpoint", phase_key="shared-work", completed_steps=["s2"])
        done = self.run_b("complete", phase_key="shared-work",
                          checks=[{"id": "c1", "status": "met", "evidence": "接手完成"}],
                          summary="跨宿主收尾", safe=True, has_next=False)
        self.assertTrue(done["completed"])
        self.assertEqual(done["status"], "closed")

    def test_cli_verify_and_conflict_exit_code(self):
        self.cli(self.states_a, "cli-s1", "plan", "--phase-key", "cli-p", "--title", "CLI测试",
                 "--project-root", str(self.project), "--decision-level", "L0",
                 "--criterion", "通过", "--non-goal", "不改文档", "--step", "跑验证", "--confirmed")
        v = self.cli(self.states_a, "cli-s1", "verify", "--phase-key", "cli-p",
                     "--layer", "truth", "--scope", "app.py",
                     "--", sys.executable, "-c", "import app; assert app.VALUE == 1")
        self.assertEqual(v["receipt"]["result"], "passed")
        # Trigger CAS conflict via CLI -> returns code="conflict" and non-zero exit.
        err = self.cli(self.states_a, "cli-s1", "checkpoint", "--phase-key", "cli-p",
                       "--completed-step", "s1", "--expected-revision", "9", fails=True)
        self.assertEqual(err["code"], "conflict")

    def test_project_state_dir_resolution_rules(self):
        env_without_override = {k: v for k, v in os.environ.items() if k != "ZELEADER_PROJECT_STATE_DIR"}
        with patch.dict(os.environ, env_without_override, clear=True):
            # Standard host default state dir shares ~/.zeleader/projects.
            codex_default = Path.home() / ".codex" / "state" / "zeleader"
            self.assertEqual(pstate.resolve_project_state_dir(codex_default), Path.home() / ".zeleader" / "projects")
            # Custom/test state dir stays isolated inside <state_dir>/_projects.
            self.assertEqual(pstate.resolve_project_state_dir(self.states_a), self.states_a / "_projects")
        with patch.dict(os.environ, {"ZELEADER_PROJECT_STATE_DIR": str(self.shared_projects)}):
            self.assertEqual(pstate.resolve_project_state_dir(self.states_a), self.shared_projects)

    def test_mutated_during_run_receipt_fails_closed(self):
        self.run_a("plan", phase_key="mut-test", title="运行期篡改检测", project_root=str(self.project),
                   criteria=["验证期间不篡改源码"], confirmed=True)
        # Command mutates app.py inside scope while running -> mutated_during_run=True -> fail-closed!
        v = self.run_a(
            "verify", phase_key="mut-test", layer="floor", scope=["app.py"],
            command=[sys.executable, "-B", "-c", "open('app.py','w').write('VALUE = 99\\n')"],
        )
        self.assertTrue(v["receipt"]["mutated_during_run"])
        res = self.run_a(
            "complete", phase_key="mut-test",
            checks=[{"id": "c1", "status": "met", "kind": "command", "layer": "floor",
                     "receipt_id": v["receipt"]["receipt_id"], "evidence": "mutated"}],
            summary="试图用运行期篡改回执完成", safe=True, has_next=False,
        )
        self.assertFalse(res["eligible"])
        self.assertEqual(res["why"], "stale_or_invalid_receipts")
        self.assertEqual(res["stale_checks"][0]["reason"], "scope_mutated_during_verification")

    def test_amend_enforces_project_ledger_cas_and_claim_blocks_cancelled(self):
        self.run_a("plan", phase_key="cas-amend", title="修订CAS", project_root=str(self.project),
                   criteria=["原标准"], confirmed=True)
        # Amend with matching expected_revision=1 succeeds -> plan_revision=2.
        a1 = self.run_a("amend", phase_key="cas-amend", criteria=["新标准"], expected_revision=1,
                        human_confirmed=True, approval_note="修订1")
        self.assertEqual(a1["plan_revision"], 2)
        # Stale expected_revision=1 is rejected atomically.
        with self.assertRaises(pstate.ConflictError):
            self.run_a("amend", phase_key="cas-amend", criteria=["旧版本修订"], expected_revision=1,
                       human_confirmed=True, approval_note="过期修订")
        # Cancelled phase cannot be resurrected via claim.
        self.run_a("cancel", phase_key="cas-amend", human_confirmed=True, approval_note="取消")
        with self.assertRaises(ValueError):
            self.run_b("claim", project_root=str(self.project), phase_key="cas-amend",
                       human_confirmed=True, approval_note="试图复活已取消阶段")

    def test_unscoped_receipt_invalidated_by_checkpoint_edited_flag(self):
        self.run_a("plan", phase_key="unscoped-v", title="无范围回执", project_root=str(self.project),
                   criteria=["通过"], confirmed=True)
        v = self.run_a("verify", phase_key="unscoped-v", layer="floor",
                       command=[sys.executable, "-B", "-c", "assert 1 + 1 == 2"])
        self.assertFalse(v["receipt"]["scope_bound"])
        # Mark edited -> bumps edit_revision -> unscoped receipt becomes stale!
        self.run_a("checkpoint", phase_key="unscoped-v", edited=True, summary="修改核心文件")
        res = self.run_a(
            "complete", phase_key="unscoped-v",
            checks=[{"id": "c1", "status": "met", "kind": "command", "layer": "floor",
                     "receipt_id": v["receipt"]["receipt_id"], "evidence": "旧无范围回执"}],
            summary="试完成", safe=True, has_next=False,
        )
        self.assertFalse(res["eligible"])
        self.assertEqual(res["stale_checks"][0]["reason"], "unscoped_edit_occurred")

    def test_scope_path_escape_rejected(self):
        with self.assertRaises(ValueError):
            verify_mod.normalize_scope(self.project, ["../outside.txt"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
