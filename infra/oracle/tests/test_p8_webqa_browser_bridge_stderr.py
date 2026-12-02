"""A failing private stderr pipe must never reach threading.excepthook."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import p8_webqa_browser_bridge as bridge
import test_p8_webqa_browser_bridge as fixtures


class BrowserStderrTests(unittest.TestCase):
    def test_read_error_is_sealed_without_raw_exception_or_receipt(self):
        complete = {'version': 1, 'type': 'complete', 'sourceSHA': fixtures.SOURCE,
                    'slot': fixtures.SLOT, 'result': fixtures.result()}
        process = fixtures.FakeProcess(fixtures.requests() + fixtures.outcome_frames() + [complete])
        process.stderr = Mock()
        process.stderr.read.side_effect = OSError('PRIVATE_SENTINEL=password')
        journal = Mock(); job = fixtures.FakeJob()
        child = bridge.BrowserChild(fixtures.LocalFakeWire(), journal)
        with patch('threading.excepthook') as hook:
            with self.assertRaises(bridge.BrowserBridgeError) as raised:
                child.run(fixtures.binding(), _popen=Mock(return_value=process),
                          _job_factory=Mock(return_value=job), _platform='win32')
        hook.assert_not_called()
        self.assertNotIn('PRIVATE_SENTINEL', str(raised.exception))
        self.assertIsNone(child.receipt)
        self.assertTrue(job.closed)
        rows = [call.args for call in journal.put.call_args_list
                if call.args[0] == 'browser-child-diagnostics.json']
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][1]['stderrReadErrors'], 1)
        self.assertEqual(rows[0][1]['stderrBytes'], 0)
        self.assertNotIn('PRIVATE_SENTINEL', str(rows))


if __name__ == '__main__':
    unittest.main()
