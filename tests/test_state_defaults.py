import importlib.util
import os
from pathlib import Path
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/stage_gate.py'
spec = importlib.util.spec_from_file_location('stage_defaults', SCRIPT)
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)

class StateDefaultsTests(unittest.TestCase):
    def test_new_variable_precedes_legacy(self):
        with patch.dict(os.environ, {'ZELEADER_HOME':'new', 'STAGE_PILOT_HOME':'old'}, clear=True):
            self.assertEqual(gate.default_state_dir(), Path('new'))

    def test_legacy_fallback(self):
        with patch.dict(os.environ, {'STAGE_PILOT_HOME':'old'}, clear=True):
            self.assertEqual(gate.default_state_dir(), Path('old'))

    def test_host_default(self):
        with patch.dict(os.environ, {'ZELEADER_HOME':'', 'STAGE_PILOT_HOME':''}):
            self.assertEqual(gate.default_state_dir().parts[-2:], ('state', 'zeleader'))

if __name__ == '__main__':
    unittest.main()
