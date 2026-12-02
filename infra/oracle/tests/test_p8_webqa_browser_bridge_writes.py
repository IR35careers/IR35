"""Short-write regressions: fake raw pipes only, no native process/API/network."""
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import p8_webqa_browser_bridge as bridge
import test_p8_webqa_browser_bridge as fixtures


class PartialWriter:
    def __init__(self, step=3):
        self.step, self.calls, self.flushes = step, 0, 0
        self.value = bytearray()
    def write(self, value):
        self.calls += 1
        part = bytes(value[:self.step]); self.value.extend(part)
        return len(part)
    def flush(self): self.flushes += 1


class PartialInput(fixtures.PreservedInput):
    def __init__(self): super().__init__(); self.calls = 0
    def write(self, value):
        self.calls += 1
        return super().write(value[:7])


class BrowserWriteAllTests(unittest.TestCase):
    def test_short_raw_writes_complete_one_exact_frame_before_flush(self):
        body = bridge.encode_frame({'value': 'PRIVATE_SENTINEL'})
        writer = PartialWriter(2)
        self.assertEqual(bridge.write_all(writer, body), len(body))
        self.assertEqual(bytes(writer.value), body)
        self.assertEqual(writer.flushes, 1)
        self.assertEqual(writer.calls, (len(body) + 1) // 2)

    def test_zero_none_bool_negative_float_or_excess_progress_fails_without_retry(self):
        body = b'{"value":1}\n'
        for progress in (0, None, True, False, -1, 1.0, '1', len(body) + 1):
            with self.subTest(progress_type=type(progress).__name__):
                writer = Mock(); writer.write.return_value = progress
                with self.assertRaisesRegex(bridge.BrowserBridgeError, 'PrivateFrameWriteFailed_RawWithheld'):
                    bridge.write_all(writer, body)
                writer.write.assert_called_once()
                writer.flush.assert_not_called()

    def test_unframed_empty_or_oversized_body_is_rejected_before_any_write(self):
        for body in (b'', b'{}', b'x' * bridge.MAX_FRAME + b'\n', bytearray(b'{}\n')):
            writer = Mock()
            with self.assertRaises(bridge.BrowserBridgeError): bridge.write_all(writer, body)
            writer.write.assert_not_called(); writer.flush.assert_not_called()

    def test_write_and_flush_exceptions_do_not_reveal_body_or_raw_error(self):
        body = bridge.encode_frame({'credential': 'PRIVATE_SENTINEL'})
        for location in ('write', 'flush'):
            writer = PartialWriter()
            setattr(writer, location, Mock(side_effect=RuntimeError('password=PRIVATE_SENTINEL')))
            with self.assertRaises(bridge.BrowserBridgeError) as raised: bridge.write_all(writer, body)
            self.assertNotIn('PRIVATE_SENTINEL', str(raised.exception))

    def test_private_guest_read_occurs_only_after_every_request_byte_and_flush(self):
        request = fixtures.requests()[0]
        expected = bridge.encode_frame(request)
        writer = PartialWriter(5)
        rpc = bridge.OwnedBrowserRpc(fixtures.Actions(), fixtures.SOURCE, fixtures.SLOT)
        reply = rpc.dispatch(request)
        class Reader:
            calls = 0
            def readline(inner, limit):
                inner.calls += 1
                self.assertEqual(bytes(writer.value), expected)
                self.assertEqual(writer.flushes, 1)
                self.assertEqual(limit, bridge.MAX_FRAME + 1)
                return bridge.encode_frame(reply)
        reader = Reader()
        wire = bridge.PrivateGuestWire(writer, reader, fixtures.SOURCE, fixtures.SLOT)
        self.assertEqual(wire.exchange(request), reply)
        self.assertEqual(reader.calls, 1)
        self.assertGreater(writer.calls, 1)

    def test_zero_guest_progress_never_reads_reply_and_closes_the_wire(self):
        writer = Mock(); writer.write.return_value = 0
        reader = Mock()
        wire = bridge.PrivateGuestWire(writer, reader, fixtures.SOURCE, fixtures.SLOT)
        with self.assertRaises(bridge.BrowserBridgeError): wire.exchange(fixtures.requests()[0])
        reader.readline.assert_not_called()
        with self.assertRaisesRegex(bridge.BrowserBridgeError, 'ClosedAfterFailure'):
            wire.exchange(fixtures.requests()[0])
        self.assertEqual(writer.write.call_count, 1)

    def test_browser_binding_and_all_rpc_replies_survive_partial_raw_stdin_writes(self):
        complete = {'version': 1, 'type': 'complete', 'sourceSHA': fixtures.SOURCE,
                    'slot': fixtures.SLOT, 'result': fixtures.result()}
        process = fixtures.FakeProcess(fixtures.requests() + [complete])
        process.stdin = PartialInput()
        child = bridge.BrowserChild(fixtures.LocalFakeWire(), Mock())
        value = fixtures.binding()
        observed = child.run(value, _popen=Mock(return_value=process),
                             _job_factory=fixtures.FakeJob, _platform='win32')
        self.assertEqual(observed, fixtures.result())
        lines = process.stdin.saved.splitlines(keepends=True)
        self.assertEqual(len(lines), 12)
        decoded = [bridge.decode_frame(body) for body in lines]
        self.assertEqual(decoded[0]['type'], 'binding')
        self.assertEqual(decoded[0]['binding']['credentials']['password'], 'f' * 48)
        self.assertEqual([row['id'] for row in decoded[1:]], list(range(1, 12)))
        self.assertEqual(value['credentials']['password'], '')
        self.assertGreater(process.stdin.calls, 12)

    def test_zero_initial_binding_progress_does_not_forward_any_guest_operation(self):
        process = fixtures.FakeProcess(fixtures.requests())
        process.stdin = fixtures.PreservedInput()
        process.stdin.write = Mock(return_value=0)
        wire = fixtures.LocalFakeWire(); value = fixtures.binding()
        with self.assertRaises(bridge.BrowserBridgeError):
            bridge.BrowserChild(wire, Mock()).run(value, _popen=Mock(return_value=process),
                _job_factory=fixtures.FakeJob, _platform='win32')
        self.assertEqual(wire.actions.calls, [])
        self.assertEqual(value['credentials']['password'], '')


if __name__ == '__main__':
    unittest.main()
