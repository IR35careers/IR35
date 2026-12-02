"""Fake pipes/processes only: never acquire auth, launch Chromium or contact a VM."""
import copy
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import p8_webqa_browser_bridge as bridge

SOURCE = 'a' * 40
SLOT = 'writable-qa-20261128t110000z-0123abcd'
TOKEN = 'a' * 32 + '.' + 'b' * 32 + '.' + 'c' * 32


def binding():
    return {'version': 1, 'scope': 'OWNED_DISPOSABLE_STAGING_ONLY', 'slot': SLOT, 'sourceSHA': SOURCE,
        'fixture': 'webqa01', 'origin': bridge.ORIGIN, 'account': bridge.ACCOUNT,
        'database': 'ir35_p4_20261021t170139z_8be0fc2e_p8_webqa01',
        'tunnel': {'host': '127.0.0.1', 'port': 19443, 'fixture': 'webqa01'},
        'images': {name: {'sourceSHA': SOURCE, 'digest': 'sha256:' + char * 64}
                   for name, char in (('web', 'b'), ('worker', 'c'))},
        'baselineManifestSHA256': 'd' * 64, 'fixtureManifestSHA256': 'e' * 64,
        'originalRuntimeReadOnly': True, 'cloneHbaDenials': 8, 'applyRunner': 'mock',
        'smtpSink': True, 'acceptJobs': False, 'liveProvidersConfigured': False, 'publicPorts': 0,
        'credentials': {'username': 'ir35', 'password': 'f' * 48}}


def public():
    return {k: v for k, v in binding().items() if k != 'credentials'}


def request(identifier, operation, args):
    return {'version': 1, 'type': 'rpc', 'id': identifier, 'sourceSHA': SOURCE,
            'slot': SLOT, 'operation': operation, 'args': args}


def requests():
    return [request(1, 'attest', {'binding': public()}), request(2, 'sinkLink', {'kind': 'recovery'}),
            request(3, 'requestMagicLink', {}), request(4, 'sinkLink', {'kind': 'magiclink'}),
            request(5, 'beginCdc', {'accessToken': TOKEN})] + [
        request(i + 6, 'terminal', {'jobId': value}) for i, value in enumerate(bridge.JOBS)]


def sink(kind):
    redirect = bridge.ORIGIN + '/auth/callback?' + urlencode({'next': '/account/reset' if kind == 'recovery' else '/dashboard'})
    return 'https://api-staging.ir35careers.com/auth/v1/verify?' + urlencode(
        {'token': 'a' * 56, 'type': kind, 'redirect_to': redirect})


def terminal(job):
    i = bridge.JOBS.index(job)
    return {'jobId': job, 'applicationId': '11111111-1111-4111-8111-111111111111',
            'status': 'submitted' if i == 0 else 'failed', 'failure': bridge.FAILURES[i],
            'mockReceipts': 1 if i == 0 else 0, 'browserAttempts': 1,
            'realEmailMessages': 0, 'employerPayloads': 0, 'queueAcknowledged': True}


def result():
    return {'status': 'PASS', 'cases': [{'name': name, 'status': 'PASS'} for name in bridge.JOURNEYS],
        'headed': True, 'actualServerResponses': True, 'namedAccountOnly': True,
        'mockOnly': True, 'credentialsPersisted': False, 'realEmailMessages': 0,
        'employerRequests': 0, 'transportErrors': 0, 'nativeExecutionProven': True,
        'phaseComplete': False, 'signupNewUserProven': False, 'googleLoginProven': False,
        'realSmtpProven': False, 'magicLinkMode': 'PRIVATE_GOTRUE_REQUEST_AND_BROWSER_CALLBACK'}


def outcome_frames():
    frames = []
    for index, job in enumerate(bridge.JOBS):
        value = {'status': 'PASS', 'jobIdSHA256': bridge.hashlib.sha256(job.encode()).hexdigest(),
            'deliveryStatus': 'submitted' if index == 0 else 'failed', 'failure': bridge.FAILURES[index],
            'visibleAfterReload': True, 'mockReceipts': 1 if index == 0 else 0, 'browserAttempts': 1,
            'employerPayloads': 0, 'realEmailMessages': 0}
        frames.append({'version': 1, 'type': 'journal', 'sourceSHA': SOURCE, 'slot': SLOT,
                       'name': 'mock-outcome-' + str(index) + '-result.json', 'value': value})
    return frames


class Actions:
    def __init__(self): self.calls = []
    def browser_attest(self, value):
        self.calls.append(('attest', value))
        return {'sourceSHA': SOURCE, 'slot': SLOT, 'fixtureManifestSHA256': 'e' * 64, 'verified': True}
    def browser_sink_link(self, kind):
        self.calls.append(('sink', kind)); return sink(kind)
    def browser_request_magic_link(self):
        self.calls.append(('otp', None)); return {'accepted': True, 'accountVerified': True, 'smtpSink': True}
    def browser_terminal(self, job):
        self.calls.append(('terminal', job)); return terminal(job)
    def browser_begin_cdc(self, token):
        self.calls.append(('cdc', token))
        return {'subscribed': True, 'namedUserVerified': True, 'rlsRead': True, 'tokenPersisted': False}


class PreservedInput(io.BytesIO):
    def close(self):
        self.saved = self.getvalue()
        super().close()


class FakeProcess:
    def __init__(self, frames, stderr=b''):
        self.stdin = PreservedInput()
        self.stdout = io.BytesIO(b''.join(bridge.encode_frame(frame) for frame in frames))
        self.stderr = io.BytesIO(stderr)
        self.code = None
        self._handle = 777
    def wait(self, timeout):
        self.code = 0; return 0
    def poll(self): return self.code
    def kill(self): self.code = -1
    def terminate(self): self.code = -1


class FakeJob:
    def __init__(self): self.assigned = False; self.closed = False
    def assign(self, process): self.assigned = True
    def require_empty(self):
        if not self.assigned: raise AssertionError('NO_JOB_ASSIGNMENT')
    def close(self, force=False): self.closed = True


class FakeJobApi:
    def __init__(self, *, assignment=True, configuration=True):
        self.assignment, self.configuration = assignment, configuration
        self.live = {1: 0, 99: 77}; self.calls = []
    def create(self): self.calls.append(('create',)); return 1
    def configure(self, handle, flags):
        self.calls.append(('configure', handle, flags)); return self.configuration
    def assign(self, handle, process_handle):
        self.calls.append(('assign', handle, process_handle)); return self.assignment
    def active(self, handle): self.calls.append(('active', handle)); return self.live[handle]
    def terminate(self, handle): self.calls.append(('terminate', handle)); self.live[handle] = 0; return True
    def close(self, handle): self.calls.append(('close', handle)); return True


class LocalFakeWire:
    def __init__(self):
        self.source, self.slot = SOURCE, SLOT
        self.actions = Actions()
        self.dispatcher = bridge.OwnedBrowserRpc(self.actions, SOURCE, SLOT)
        self.sequence = self.dispatcher.sequence
    def exchange(self, value): return self.dispatcher.dispatch(value)


class BrowserBridgeTests(unittest.TestCase):
    def test_import_and_default_cli_do_not_acquire_private_state_or_launch(self):
        text = Path(bridge.__file__).read_text()
        self.assertIn("Imported by the owned native CLI only", text)
        self.assertNotIn('import cloud_schema', text)
        self.assertNotIn('SourceStack.consume', text)

    def test_private_public_binding_exact_types_and_no_credential_roundtrip(self):
        self.assertEqual(bridge.private_binding(binding())['sourceSHA'], SOURCE)
        with self.assertRaises(bridge.BrowserBridgeError): bridge.public_binding(binding())
        for key, value in (('acceptJobs', True), ('smtpSink', False), ('account', 'customer@invalid.test'),
                           ('publicPorts', False), ('database', None)):
            bad = public(); bad[key] = value
            with self.assertRaises(bridge.BrowserBridgeError): bridge.public_binding(bad)
        bad = public(); bad['tunnel']['host'] = '0.0.0.0'
        with self.assertRaises(bridge.BrowserBridgeError): bridge.public_binding(bad)

    def test_frame_parser_rejects_duplicate_nonfinite_overlong_and_partial(self):
        for body in (b'{"id":1,"id":2}\n', b'{"x":NaN}\n', b'{}\r', b'x' * bridge.MAX_FRAME + b'\n', b'\xff\n'):
            with self.assertRaises(bridge.BrowserBridgeError): bridge.decode_frame(body)
        self.assertEqual(bridge.decode_frame(b'{"version":1}\n'), {'version': 1})

    def test_rpc_dispatch_calls_only_fixed_actual_actions_in_sequence(self):
        actions = Actions(); rpc = bridge.OwnedBrowserRpc(actions, SOURCE, SLOT)
        for item in requests():
            reply = bridge.decode_frame(rpc.serve_one(bridge.encode_frame(item)))
            self.assertEqual(reply['id'], item['id'])
            self.assertEqual(reply['operation'], item['operation'])
            self.assertTrue(reply['ok'])
        self.assertTrue(rpc.sequence.complete)
        self.assertEqual([call[0] for call in actions.calls], ['attest', 'sink', 'otp', 'sink', 'cdc'] + ['terminal'] * 6)
        self.assertNotIn('credentials', actions.calls[0][1])

    def test_rpc_rejects_wrong_source_slot_replay_order_and_arbitrary_operation_before_actions(self):
        for change in ({'sourceSHA': 'b' * 40}, {'slot': SLOT.replace('0123abcd', '0123abce')},
                       {'id': True}, {'id': 2}, {'operation': 'exec', 'args': {'command': 'PRIVATE_SENTINEL'}},
                       {'operation': 'terminal', 'args': {'jobId': bridge.JOBS[0]}}):
            actions = Actions(); rpc = bridge.OwnedBrowserRpc(actions, SOURCE, SLOT)
            item = requests()[0] | change
            with self.assertRaises(bridge.BrowserBridgeError) as raised: rpc.dispatch(item)
            self.assertNotIn('PRIVATE_SENTINEL', str(raised.exception))
            self.assertEqual(actions.calls, [])
            with self.assertRaisesRegex(bridge.BrowserBridgeError, 'ClosedAfterFailure'): rpc.dispatch(requests()[0])

    def test_actual_backend_failure_is_redacted_and_consumed_without_second_call(self):
        actions = Actions(); actions.browser_attest = Mock(side_effect=RuntimeError('password=PRIVATE_SENTINEL'))
        rpc = bridge.OwnedBrowserRpc(actions, SOURCE, SLOT)
        with self.assertRaises(bridge.BrowserBridgeError) as raised: rpc.dispatch(requests()[0])
        self.assertNotIn('PRIVATE_SENTINEL', str(raised.exception))
        with self.assertRaises(bridge.BrowserBridgeError): rpc.dispatch(requests()[0])
        self.assertEqual(actions.browser_attest.call_count, 1)

    def test_sink_links_are_returned_for_browser_exchange_and_not_consumed(self):
        for kind in ('recovery', 'magiclink'):
            self.assertEqual(bridge._link(sink(kind), kind), sink(kind))
            for bad in (sink(kind).replace('api-staging', 'api'), sink(kind) + '&token=' + 'b' * 56,
                        sink(kind).replace('staging.ir35careers.com', 'www.ir35careers.com', 1)):
                with self.assertRaises(bridge.BrowserBridgeError): bridge._link(bad, kind)

    def test_terminal_proof_must_be_actual_exact_row_not_ready_or_real_payload(self):
        for key, value in (('status', 'ready'), ('employerPayloads', 1), ('realEmailMessages', 1),
                           ('mockReceipts', True), ('queueAcknowledged', False), ('applicationId', 'PRIVATE_SENTINEL')):
            item = terminal(bridge.JOBS[0]); item[key] = value
            with self.assertRaises(bridge.BrowserBridgeError):
                bridge.operation_result('terminal', item, {'jobId': bridge.JOBS[0]}, SOURCE, SLOT)

    def test_cdc_token_is_fixed_private_operation_with_no_echo_or_persisted_substitute(self):
        item = request(5, 'beginCdc', {'accessToken': TOKEN})
        self.assertEqual(bridge.request_frame(item, SOURCE, SLOT, 5), ('beginCdc', {'accessToken': TOKEN}))
        for bad in ({'accessToken': 'PRIVATE_SENTINEL'}, {'accessToken': TOKEN, 'role': 'service_role'}):
            with self.assertRaises(bridge.BrowserBridgeError):
                bridge.request_frame(item | {'args': bad}, SOURCE, SLOT, 5)
        for value in ({'subscribed': True, 'namedUserVerified': True, 'rlsRead': True, 'tokenPersisted': True},
                      {'subscribed': True, 'namedUserVerified': True, 'rlsRead': True, 'tokenPersisted': False, 'token': TOKEN}):
            with self.assertRaises(bridge.BrowserBridgeError):
                bridge.operation_result('beginCdc', value, {'accessToken': TOKEN}, SOURCE, SLOT)

    def test_private_pipe_exchange_never_reuses_reply_identity(self):
        actions = Actions(); rpc = bridge.OwnedBrowserRpc(actions, SOURCE, SLOT)
        first = requests()[0]; reply = rpc.dispatch(first)
        writer = io.BytesIO()
        wire = bridge.PrivateGuestWire(writer, io.BytesIO(bridge.encode_frame(reply)), SOURCE, SLOT)
        self.assertEqual(wire.exchange(first), reply)
        self.assertNotIn(b'credentials', writer.getvalue())
        bad = copy.deepcopy(reply); bad['id'] = True
        wire = bridge.PrivateGuestWire(io.BytesIO(), io.BytesIO(bridge.encode_frame(bad)), SOURCE, SLOT)
        with self.assertRaises(bridge.BrowserBridgeError): wire.exchange(first)

    def test_public_journal_rejects_raw_values_and_bool_count_coercion(self):
        self.assertEqual(bridge.safe_journal('recovery-intent.json', {'operation': 'recovery', 'retryAllowed': False}),
                         {'operation': 'recovery', 'retryAllowed': False})
        for name, value in (('recovery-result.json', {'status': 'PASS', 'password': 'PRIVATE_SENTINEL'}),
                            ('recovery-intent.json', {'operation': 'recovery', 'retryAllowed': 0}),
                            ('../../private.json', {})):
            with self.assertRaises(bridge.BrowserBridgeError): bridge.safe_journal(name, value)

    def test_fixed_browser_process_gets_secret_only_in_private_stdin_and_wipes_binding(self):
        complete = {'version': 1, 'type': 'complete', 'sourceSHA': SOURCE, 'slot': SLOT, 'result': result()}
        process = FakeProcess(requests() + [complete]); popen = Mock(return_value=process)
        journal = Mock(); wire = LocalFakeWire(); value = binding()
        with patch.dict(bridge.os.environ, {'PRIVATE_API_TOKEN': 'PRIVATE_SENTINEL'}, clear=False):
            observed = bridge.BrowserChild(wire, journal).run(value, _popen=popen, _job_factory=FakeJob, _platform='win32')
        self.assertEqual(observed, result())
        arguments, options = popen.call_args
        self.assertEqual(arguments[0], [bridge.NODE, '--import', 'tsx',
            str(bridge.REPO / 'scripts/oracle-staging-browser-write-native.ts'), '--owned-private-stdio'])
        self.assertNotIn('f' * 48, str(arguments)); self.assertNotIn('PRIVATE_SENTINEL', str(options))
        self.assertNotIn('PRIVATE_API_TOKEN', options['env'])
        self.assertIn(b'f' * 48, process.stdin.saved)
        self.assertEqual(value['credentials']['password'], '')
        self.assertEqual(len(wire.actions.calls), 11)
        journal.put.assert_not_called()

    def test_browser_cannot_complete_without_actual_rpc_or_on_wrong_platform(self):
        process = FakeProcess([{'version': 1, 'type': 'complete', 'sourceSHA': SOURCE, 'slot': SLOT, 'result': result()}])
        value = binding()
        with self.assertRaises(bridge.BrowserBridgeError):
            bridge.BrowserChild(LocalFakeWire(), Mock()).run(value, _popen=Mock(return_value=process), _job_factory=FakeJob, _platform='win32')
        self.assertEqual(value['credentials']['password'], '')
        popen = Mock()
        with self.assertRaises(bridge.BrowserBridgeError):
            bridge.BrowserChild(LocalFakeWire(), Mock()).run(binding(), _popen=popen, _job_factory=FakeJob, _platform='linux')
        popen.assert_not_called()

    def test_raw_child_stderr_never_escapes(self):
        complete = {'version': 1, 'type': 'complete', 'sourceSHA': SOURCE, 'slot': SLOT, 'result': result()}
        process = FakeProcess(requests() + [complete], b'password=PRIVATE_SENTINEL')
        with self.assertRaises(bridge.BrowserBridgeError) as raised:
            bridge.BrowserChild(LocalFakeWire(), Mock()).run(binding(), _popen=Mock(return_value=process), _job_factory=FakeJob, _platform='win32')
        self.assertNotIn('PRIVATE_SENTINEL', str(raised.exception))

    def test_failed_process_spawn_wipes_basic_and_withholds_raw_exception(self):
        value = binding()
        with self.assertRaises(bridge.BrowserBridgeError) as raised:
            bridge.BrowserChild(LocalFakeWire(), Mock()).run(value,
                _popen=Mock(side_effect=RuntimeError('PRIVATE_SENTINEL')), _job_factory=FakeJob, _platform='win32')
        self.assertNotIn('PRIVATE_SENTINEL', str(raised.exception))
        self.assertEqual(value['credentials']['password'], '')

    def test_windows_job_assignment_failure_sends_no_binding_or_credentials(self):
        api = FakeJobApi(assignment=False); process = FakeProcess([]); value = binding()
        with self.assertRaisesRegex(bridge.BrowserBridgeError, 'AssignmentFailed_NoBindingSent'):
            bridge.BrowserChild(LocalFakeWire(), Mock()).run(value, _popen=Mock(return_value=process),
                _job_factory=lambda: bridge.WindowsProcessJob(_api=api), _platform='win32')
        self.assertEqual(process.stdin.saved, b'')
        self.assertEqual(value['credentials']['password'], '')
        self.assertIn(('configure', 1, bridge.WindowsProcessJob.KILL_ON_JOB_CLOSE), api.calls)
        self.assertIn(('assign', 1, 777), api.calls)
        self.assertIn(('close', 1), api.calls)
        self.assertEqual(api.live[99], 77)

    def test_windows_job_normal_close_has_no_termination_or_foreign_job_action(self):
        api = FakeJobApi(); process = FakeProcess([]); job = bridge.WindowsProcessJob(_api=api)
        job.assign(process); process.code = 0; job.require_empty(); job.close(force=True)
        self.assertTrue(job.closed)
        self.assertNotIn(('terminate', 1), api.calls)
        self.assertEqual([call for call in api.calls if len(call) > 1 and call[1] == 99], [])

    def test_windows_job_timeout_cleanup_terminates_only_owned_descendants(self):
        api = FakeJobApi(); process = FakeProcess([]); job = bridge.WindowsProcessJob(_api=api)
        job.assign(process); api.live[1] = 3; job.close(force=True)
        self.assertIn(('terminate', 1), api.calls); self.assertIn(('close', 1), api.calls)
        self.assertEqual(api.live[1], 0); self.assertEqual(api.live[99], 77)

    def test_windows_job_handles_node_fast_exit_without_leaving_chromium(self):
        api = FakeJobApi(); process = FakeProcess([]); job = bridge.WindowsProcessJob(_api=api)
        job.assign(process); process.code = 0; api.live[1] = 2
        with self.assertRaisesRegex(bridge.BrowserBridgeError, 'DescendantsRemain'): job.require_empty()
        job.close(force=True)
        self.assertEqual(api.live[1], 0); self.assertEqual(api.live[99], 77)

    def test_windows_job_configuration_failure_never_assigns_a_process(self):
        api = FakeJobApi(configuration=False)
        with self.assertRaisesRegex(bridge.BrowserBridgeError, 'KillOnCloseBrowserJobRequired'):
            bridge.WindowsProcessJob(_api=api)
        self.assertIn(('close', 1), api.calls)
        self.assertEqual([call for call in api.calls if call[0] == 'assign'], [])


    def test_held_child_receipt_requires_six_observed_reload_journals_and_clean_job_close(self):
        complete = {'version': 1, 'type': 'complete', 'sourceSHA': SOURCE, 'slot': SLOT, 'result': result()}
        process = FakeProcess(requests() + outcome_frames() + [complete]); journal = Mock()
        child = bridge.BrowserChild(LocalFakeWire(), journal)
        child.run(binding(), _popen=Mock(return_value=process), _job_factory=FakeJob, _platform='win32')
        receipt = child.require_receipt()
        self.assertEqual(set(receipt), {'sourceSHA', 'slot', 'fixtureManifestSHA256', 'journalSHA256',
            'resultSHA256', 'outcomes', 'cases', 'exitCode', 'jobEmpty', 'closed'})
        self.assertEqual(receipt['sourceSHA'], SOURCE); self.assertEqual(receipt['slot'], SLOT)
        self.assertEqual(receipt['outcomes'], [item['value'] for item in outcome_frames()])
        self.assertEqual(receipt['cases'], result()['cases'])
        self.assertTrue(receipt['jobEmpty']); self.assertTrue(receipt['closed'])
        self.assertEqual(receipt['exitCode'], 0); self.assertEqual(journal.put.call_count, 6)
        self.assertNotIn(TOKEN, str(receipt)); self.assertNotIn('f' * 48, str(receipt))
        receipt['sourceSHA'] = 'b' * 40
        self.assertEqual(child.require_receipt()['sourceSHA'], SOURCE)

    def test_no_reload_records_never_becomes_a_lifecycle_receipt_or_reusable_child(self):
        complete = {'version': 1, 'type': 'complete', 'sourceSHA': SOURCE, 'slot': SLOT, 'result': result()}
        child = bridge.BrowserChild(LocalFakeWire(), Mock()); process = FakeProcess(requests() + [complete])
        child.run(binding(), _popen=Mock(return_value=process), _job_factory=FakeJob, _platform='win32')
        self.assertIsNone(child.receipt)
        with self.assertRaisesRegex(bridge.BrowserBridgeError, 'ActualSixReloadBrowserReceiptRequired'):
            child.require_receipt()
        popen = Mock()
        with self.assertRaisesRegex(bridge.BrowserBridgeError, 'AttemptUsed_NoReplay'):
            child.run(binding(), _popen=popen, _job_factory=FakeJob, _platform='win32')
        popen.assert_not_called()

    def test_duplicate_reload_record_hard_stops_and_leaves_no_completion_receipt(self):
        complete = {'version': 1, 'type': 'complete', 'sourceSHA': SOURCE, 'slot': SLOT, 'result': result()}
        frames = outcome_frames()
        process = FakeProcess(requests() + frames + [frames[0], complete]); child = bridge.BrowserChild(LocalFakeWire(), Mock())
        with self.assertRaises(bridge.BrowserBridgeError):
            child.run(binding(), _popen=Mock(return_value=process), _job_factory=FakeJob, _platform='win32')
        self.assertIsNone(child.receipt)

    def test_failed_job_close_never_exposes_success_receipt(self):
        class BadCloseJob(FakeJob):
            def close(self, force=False): raise bridge.BrowserBridgeError('OwnedJobCloseFailed')
        complete = {'version': 1, 'type': 'complete', 'sourceSHA': SOURCE, 'slot': SLOT, 'result': result()}
        process = FakeProcess(requests() + outcome_frames() + [complete]); child = bridge.BrowserChild(LocalFakeWire(), Mock())
        with self.assertRaises(bridge.BrowserBridgeError):
            child.run(binding(), _popen=Mock(return_value=process), _job_factory=BadCloseJob, _platform='win32')
        self.assertIsNone(child.receipt)


if __name__ == '__main__':
    unittest.main()
