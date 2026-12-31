import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/stage_gate.py"
spec = importlib.util.spec_from_file_location("stage_defaults", SCRIPT)
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


class StateDefaultsTests(unittest.TestCase):
    def test_new_variable_precedes_legacy(self):
        with patch.dict(os.environ, {"ZELEADER_HOME": "new", "STAGE_PILOT_HOME": "old"}, clear=True):
            self.assertEqual(gate.default_state_dir(), Path("new"))

    def test_legacy_fallback(self):
        with patch.dict(os.environ, {"STAGE_PILOT_HOME": "old"}, clear=True):
            self.assertEqual(gate.default_state_dir(), Path("old"))

    def test_host_default(self):
        with patch.dict(os.environ, {"ZELEADER_HOME": "", "STAGE_PILOT_HOME": ""}):
            self.assertEqual(gate.default_state_dir().parts[-2:], ("state", "zeleader"))

    def test_dynamic_host_root_inference_across_hosts(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cases = [
                (base / ".codex" / "skills" / "zeleader" / "scripts" / "stage_gate.py",
                 base / ".codex" / "state" / "zeleader"),
                (base / ".gemini" / "config" / "skills" / "zeleader" / "scripts" / "stage_gate.py",
                 base / ".gemini" / "config" / "state" / "zeleader"),
                (base / ".claude" / "skills" / "zeleader" / "scripts" / "stage_gate.py",
                 base / ".claude" / "state" / "zeleader"),
            ]
            with patch.dict(os.environ, {}, clear=True):
                for script_path, expected in cases:
                    with self.subTest(script=str(script_path)):
                        self.assertEqual(gate.default_state_dir(script_path), expected)

    def test_non_skills_workspace_falls_back_to_codex_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace_script = Path(tmp).resolve() / "workspace" / "zeleader" / "scripts" / "stage_gate.py"
            with patch.dict(os.environ, {"ZELEADER_HOME": "", "STAGE_PILOT_HOME": ""}):
                self.assertEqual(
                    gate.default_state_dir(workspace_script),
                    Path.home() / ".codex" / "state" / "zeleader",
                )

    def test_session_id_resolution_chain(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(gate.resolve_session_id())
            self.assertEqual(gate.resolve_session_id("explicit-1"), "explicit-1")
            self.assertEqual(gate.resolve_session_id(""), "")
        env_all = {
            "ANTIGRAVITY_CONVERSATION_ID": "agy-1",
            "CLAUDE_SESSION_ID": "claude-1",
            "ORCA_AGENT_SESSION_ID": "orca-1",
            "CODEX_THREAD_ID": "codex-1",
            "ZELEADER_SESSION_ID": "zel-1",
        }
        with patch.dict(os.environ, env_all, clear=True):
            self.assertEqual(gate.resolve_session_id(), "zel-1")
            self.assertEqual(gate.resolve_session_id("explicit-override"), "explicit-override")
        env_all.pop("ZELEADER_SESSION_ID")
        with patch.dict(os.environ, env_all, clear=True):
            self.assertEqual(gate.resolve_session_id(), "codex-1")
        env_all.pop("CODEX_THREAD_ID")
        with patch.dict(os.environ, env_all, clear=True):
            self.assertEqual(gate.resolve_session_id(), "orca-1")
        env_all.pop("ORCA_AGENT_SESSION_ID")
        with patch.dict(os.environ, env_all, clear=True):
            self.assertEqual(gate.resolve_session_id(), "claude-1")
        env_all.pop("CLAUDE_SESSION_ID")
        with patch.dict(os.environ, env_all, clear=True):
            self.assertEqual(gate.resolve_session_id(), "agy-1")


if __name__ == "__main__":
    unittest.main()
