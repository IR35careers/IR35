"""New relay-only regressions. All peers/streams are synthetic, no SSH or VM."""
import ast
from contextlib import ExitStack
import io
import json
from pathlib import Path
import sys
import socket
import subprocess
import types
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import p8_webqa_pipe as pipe

SOURCE = 'a'*40
SLOT = 'writable-qa-20261130t110000z-0123abcd'
SENTINEL = 'SYNTHETIC_PRIVATE_DO_NOT_EMIT'


def frame(kind, **values):
    return {'version': 1, 'type': kind, 'sourceSHA': SOURCE, 'slot': SLOT} | values


def initial(**values):
    return frame('hello', hostedChecks={}, imageManifest='b'*64) | values


def control(name, identifier=1, **values):
    return frame('control', id=identifier, operation=name, args={}) | values


def stream(*values):
    return io.BytesIO(b''.join(pipe.encode(value) for value in values))


class FakePeer:
    def __init__(self, *, error=None, mutate=None):
        self.requests = []; self.closed = 0; self.error = error; self.mutate = mutate
        self.forward_target = None; self.forwarded = 0
    def read(self): return frame('preclaim-ready')
    def exchange(self, value):
        self.requests.append(value)
        if value['type'] == 'begin': return frame('begun')
        result = {'target': True} if value['operation'] == 'forward-target' else {'status': 'PASS'}
        reply = frame('reply' if value['type'] == 'rpc' else 'control-reply', id=value['id'],
            operation=value['operation'], ok=True, result=result)
        return self.mutate(reply) if self.mutate else reply
    def open_forward(self, target):
        if target != self.forward_target: raise pipe.PipeError('ActualGuestForwardTargetRequired')
        self.forwarded += 1
        return {'tunnel': {'host': '127.0.0.1', 'port': 40000, 'fixture': 'webqa01'},
            'ownedDestinationAttested': True, 'loopbackOnly': True, 'originalEdgeRetargeted': False}
    def close_forward(self): return {'status': 'PASS'}
    def close(self):
        self.closed += 1
        if self.error: raise self.error


def run(peer, *values):
    output = io.BytesIO(); prepared = Mock(return_value=peer)
    result = pipe.relay(stream(*values), output, prepared)
    return result, [json.loads(row) for row in output.getvalue().splitlines()], prepared


def bootstrap():
    # Exactly the original seven expressions. Function bodies are deliberately
    # instrumented public fakes so preservation/order can be measured, not IO.
    return '''events=[]
class State:
 def read_text(self):events.append('state');return '{}'
class Root:
 def __truediv__(self,name):return State()
class Json:
 def loads(self,value):return {'purpose':'ir35-disposable-staging'}
class Os:
 O_RDWR=2;O_CREAT=64;O_NOFOLLOW=131072
 def open(self,*args):events.append('lock');return 7
class Fcntl:
 LOCK_EX=2;LOCK_NB=4
 def flock(self,*args):events.append('flock')
STATE=State();ROOT=Root();json=Json();os=Os();fcntl=Fcntl()
def prerequisites(config):events.append('prerequisites')
def read_env():events.append('read-env')
prerequisites({'uuid':'public'})
read_env()
state=json.loads(STATE.read_text())
if state.get('purpose')!='ir35-disposable-staging' or (state.get('dataRehearsalStarted') and not True) or state.get('promotedToProduction'):
 raise RuntimeError('Disposable pre-rehearsal target only')
cloud=json.loads((ROOT/'.env.p3-source-catalog-v2.json').read_text())
lock=os.open(ROOT/'config/p3-owner-parity.lock',os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
def retained_check():return 'ASSERTION_RETAINED'
'''


class OwnedPipeTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack(); self.addCleanup(stack.close)
        def denied(*args, **kwargs): raise AssertionError('OfflineOnly_NoProcessNetworkOrPrivateAuth')
        for name in ('Popen', 'run', 'check_output', 'check_call'):
            stack.enter_context(patch.object(subprocess, name, side_effect=denied))
        for name in ('socket', 'create_connection', 'getaddrinfo'):
            stack.enter_context(patch.object(socket, name, side_effect=denied))

    def test_bad_public_hello_never_prepares_private_context(self):
        code, rows, prepare = run(FakePeer(), initial(sourceSHA='invalid'))
        self.assertEqual(code, 1); prepare.assert_not_called()
        self.assertEqual(rows[-1]['status'], 'STOP'); self.assertFalse(rows[-1]['guestBegan'])

    def test_duplicate_fields_and_nonfinite_or_missing_newline_rejected(self):
        for body in (b'{"x":1,"x":2}\n', b'{"x":NaN}\n', b'{}', b'[]\n'):
            with self.subTest(body=body), self.assertRaises(pipe.PipeError): pipe.decode(body)

    def test_preclaim_precedes_exact_begin_and_zero_exit_closed_proof(self):
        peer = FakePeer()
        code, rows, prepare = run(peer, initial(), frame('begin'), control('finalise'))
        self.assertEqual(code, 0); self.assertEqual(peer.closed, 1)
        self.assertEqual([x['type'] for x in rows], ['preclaim-ready', 'begun', 'control-reply', 'closed'])
        self.assertTrue(rows[-1]['sshExitVerified']); self.assertTrue(rows[-1]['forwardClosed'])
        self.assertEqual(peer.requests[0], frame('begin'))
        self.assertTrue(rows[0]['hostKeyVerified']); self.assertTrue(rows[0]['sourceVerified'])

    def test_preclaim_mismatch_never_sends_begin(self):
        peer = FakePeer(); peer.read = lambda: frame('preclaim-ready', slot='wrong')
        code, rows, unused = run(peer, initial(), frame('begin'))
        self.assertEqual(code, 1); self.assertEqual(peer.requests, [])
        self.assertEqual(peer.closed, 1); self.assertFalse(rows[-1]['guestBegan'])

    def test_invalid_begin_never_claims_guest(self):
        peer = FakePeer()
        code, rows, unused = run(peer, initial(), frame('begin', extra='forbidden'))
        self.assertEqual(code, 1); self.assertEqual(peer.requests, [])
        self.assertFalse(rows[-1]['guestBegan'])

    def test_parent_eof_after_begin_is_failure_not_completion(self):
        peer = FakePeer()
        code, rows, unused = run(peer, initial(), frame('begin'))
        self.assertEqual(code, 1); self.assertEqual(rows[-1]['type'], 'gate')
        self.assertTrue(rows[-1]['guestBegan']); self.assertEqual(peer.closed, 1)
        self.assertNotIn('closed', [x['type'] for x in rows])

    def test_nonmonotonic_control_rejected_before_forwarding(self):
        peer = FakePeer()
        code, rows, unused = run(peer, initial(), frame('begin'), control('preflight', 2))
        self.assertEqual(code, 1); self.assertEqual(len(peer.requests), 1)
        self.assertEqual(rows[-1]['code'], 'MonotonicOwnedControlRequired')

    def test_reply_bool_id_or_extra_field_or_wrong_operation_rejected(self):
        for change in ({'id': True}, {'extra': 'no'}, {'operation': 'different'}, {'sourceSHA': 'c'*40}):
            with self.subTest(change=change):
                peer = FakePeer(mutate=lambda value: value | change)
                code, rows, unused = run(peer, initial(), frame('begin'), control('finalise'))
                self.assertEqual(code, 1); self.assertNotEqual(rows[-1]['type'], 'closed')

    def test_rpc_private_args_and_results_only_travel_pipes(self):
        peer = FakePeer(); request = frame('rpc', id=1, operation='beginCdc', args={'accessToken': SENTINEL})
        code, rows, unused = run(peer, initial(), frame('begin'), request, control('finalise'))
        self.assertEqual(code, 0); self.assertEqual(peer.requests[1], request)
        self.assertNotIn(SENTINEL, json.dumps(rows))

    def test_forward_requires_the_actual_previous_guest_target(self):
        peer = FakePeer()
        request = frame('host-control', id=1, operation='open-forward', args={'target': {'target': True}})
        code, rows, unused = run(peer, initial(), frame('begin'), request)
        self.assertEqual(code, 1); self.assertEqual(peer.forwarded, 0)
        code, rows, unused = run(FakePeer(), initial(), frame('begin'), control('forward-target'),
            request, frame('host-control', id=2, operation='close-forward', args={}), control('finalise', 2))
        self.assertEqual(code, 0); self.assertEqual(rows[3]['type'], 'host-reply')
        self.assertNotIn('tlsVerified', json.dumps(rows))

    def test_failed_closure_is_never_retried_or_successful(self):
        peer = FakePeer(error=RuntimeError(SENTINEL))
        code, rows, unused = run(peer, initial(), frame('begin'), control('finalise'))
        self.assertEqual(code, 1); self.assertEqual(peer.closed, 1)
        self.assertNotIn(SENTINEL, json.dumps(rows)); self.assertEqual(rows[-1]['type'], 'gate')
        self.assertNotIn('closed', [x['type'] for x in rows])

    def test_raw_errors_never_emitted(self):
        peer = FakePeer(); peer.read = Mock(side_effect=RuntimeError(SENTINEL))
        code, rows, unused = run(peer, initial())
        self.assertEqual(code, 1); self.assertNotIn(SENTINEL, json.dumps(rows))

    def test_inert_bootstrap_preserves_operations_in_original_order_after_begin(self):
        original = bootstrap(); inert = pipe.inert_prefix(original); ns = {'__name__': 'public_fixture'}
        exec(inert, ns)
        self.assertEqual(ns['events'], []); self.assertEqual(ns['retained_check'](), 'ASSERTION_RETAINED')
        self.assertIn("def retained_check():return 'ASSERTION_RETAINED'", inert)
        ns['activate_original_custody']()
        self.assertEqual(ns['events'], ['prerequisites', 'read-env', 'state', 'state', 'lock', 'flock'])
        with self.assertRaisesRegex(RuntimeError, 'Consumed_NoRetry'): ns['activate_original_custody']()

    def test_failed_original_custody_cannot_reenter_or_skip_assertion(self):
        ns = {'__name__': 'public_fixture'}; exec(pipe.inert_prefix(bootstrap()), ns)
        ns['prerequisites'] = Mock(side_effect=RuntimeError('OriginalAssertion'))
        with self.assertRaisesRegex(RuntimeError, 'OriginalAssertion'): ns['activate_original_custody']()
        with self.assertRaisesRegex(RuntimeError, 'Consumed_NoRetry'): ns['activate_original_custody']()
        ns['prerequisites'].assert_called_once()

    def test_changed_missing_or_duplicate_original_custody_shape_rejected(self):
        source = bootstrap()
        for changed in (source.replace('read_env()\nstate=', 'state='), source+'read_env()\n',
                source.replace("'Disposable pre-rehearsal target only'", "'CHANGED'"),
                source.replace("'.env.p3-source-catalog-v2.json'", "'OTHER'"),
                source.replace('O_NOFOLLOW', 'O_EXCL')):
            with self.subTest(source=changed), self.assertRaises(pipe.PipeError): pipe.inert_prefix(changed)

    def test_default_cli_never_prepares_or_uses_auth(self):
        with patch.object(pipe, 'prepare') as prepare, self.assertRaises(pipe.PipeError): pipe.main([])
        prepare.assert_not_called()

    def test_prepare_never_repeats_start_owned_cleanup_even_when_it_failed(self):
        images = types.ModuleType('p8_images_current')
        images.legacy = types.SimpleNamespace(git_command=Mock(return_value=['SYNTHETIC_GIT']), hosted_checks=Mock())
        snapshot = {'sourceSHA': SOURCE, 'imageBinding': {'nativeImageAnchors': dict.fromkeys(('web','worker','post'),'b'*64)}}
        images.source_snapshot = Mock(return_value=snapshot); images.validated_context = Mock(return_value={})
        bundle = types.ModuleType('p8_webqa_bundle'); bundle.bundle = Mock(return_value='PUBLIC_SOURCE')
        channel = types.SimpleNamespace(close_attempted=True, start=Mock(side_effect=pipe.PipeError('SyntheticStartCleanupFailed')), close=Mock())
        with patch.dict(sys.modules, {'p8_images_current':images, 'p8_webqa_bundle':bundle}), \
                patch('p8_webqa_ssh.local_identity', return_value=object()), \
                patch('p8_webqa_ssh.PinnedDuplex', return_value=channel), \
                patch.object(pipe.subprocess,'check_output',return_value=b'PUBLIC_SOURCE'), \
                patch.object(pipe,'guest_program',return_value=b'PUBLIC_PROGRAM'):
            with self.assertRaisesRegex(pipe.PipeError,'SyntheticStartCleanupFailed'): pipe.prepare(initial())
        channel.start.assert_called_once(); channel.close.assert_not_called()


if __name__ == '__main__': unittest.main()
