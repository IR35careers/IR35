"""Owning coordinator regressions: fake processes, TLS and guest only.

These tests do not contact a VM, use authentication, launch a browser or prove
native P8. Historical controller/browser tests and deadlines stay unchanged.
"""
import contextlib
import copy
import io
import json
import os
from pathlib import Path
import runpy
import ssl
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import p8_webqa_operator as operator
import test_p8_webqa_browser_bridge as browser
import test_p8_webqa_controller as controller

SOURCE, SLOT = browser.SOURCE, browser.SLOT


def checks():
    return {'check_runs': [{'id': i + 1, 'name': name, 'head_sha': SOURCE,
        'status': 'completed', 'conclusion': 'success'}
        for i, name in enumerate(sorted(operator.hosted_checks.__globals__['REQUIRED_CHECKS']))]}


def receipt():
    return {'sourceSHA': SOURCE, 'slot': SLOT, 'fixtureManifestSHA256': 'e' * 64,
        'journalSHA256': 'd' * 64, 'resultSHA256': 'c' * 64,
        'outcomes': [row['value'] for row in browser.outcome_frames()],
        'cases': browser.result()['cases'], 'exitCode': 0, 'jobEmpty': True, 'closed': True}


def attestation():
    return {'status': 'PASS', 'scope': 'OWNED_DISPOSABLE_STAGING_ONLY', 'sourceSHA': SOURCE,
        'slot': SLOT, 'nativeActionsCompleted': True, 'browserReceiptBound': True,
        'browserRpcOperations': 11, 'fullOriginalContainmentBefore': True,
        'fullOriginalContainmentAfter': True, 'issues': [], 'phaseComplete': False,
        'cutover': False, 'googleLoginProven': False, 'realSmtpProven': False,
        'signupNewUserProven': False, 'cleanup': {key: 'PASS' for key in
            ('stop-owned', 'clean-queue', 'destroy-clone', 'clean-files')},
        'anchor': {'stage': '29-final-attestation', 'sha256': '9' * 64},
        'beforeContainment': controller.full(), 'afterContainment': controller.full(),
        'baselineAnchor': {'stage': '03-full-containment', 'sha256': 'd' * 64},
        'fixtureAnchor': {'stage': '07-configuration', 'sha256': 'e' * 64},
        'nativeImageAnchors': image_anchors(), 'sdkGate': controller.Adapter().reports['sdk_gate'],
        'lifecycle': controller.ledger(), 'restart': controller.Adapter().reports['restart_proof'],
        'browserCompletionSHA256': operator.hashlib.sha256(operator._canonical(receipt())).hexdigest()}


def image_anchors(): return {'web': '1' * 64, 'worker': '2' * 64, 'post': '3' * 64}


class Journal:
    def __init__(self, events=None): self.values = {}; self.events = events if events is not None else []
    def put(self, name, value):
        operator._safe(value)
        if name in self.values: raise AssertionError('EXCLUSIVE')
        self.values[name] = copy.deepcopy(value); self.events.append(name)
    def seal(self): self.events.append('seal'); return '8' * 64
    def close(self): self.events.append('journal-close')
    def verify(self): self.events.append('journal-verify')


class Browser:
    def __init__(self, wire, journal): self.receipt = None
    def run(self, binding):
        self._used = True; binding['credentials']['password'] = ''
        self.receipt = receipt(); return browser.result()
    def require_receipt(self):
        if self.receipt is None: raise operator.QaError('ActualReceiptMissing')
        return copy.deepcopy(self.receipt)


class Relay:
    def __init__(self, events=None):
        self.events = events if events is not None else []
        self.wire = browser.LocalFakeWire(); self.calls = []; self.fail = None
        self.reports = controller.Adapter().reports
        self.reports['preflight']['slot'] = SLOT
    def preclaim(self, checks, image): self.events.append('preclaim')
    def begin(self): self.events.append('begin')
    def call(self, operation, args=None, host=False):
        self.calls.append((operation, copy.deepcopy(args), host)); self.events.append(operation)
        if self.fail == operation: raise operator.QaError('FakeGuestFailure')
        names = {'full-containment': 'full_containment', 'prepare-fixture': 'prepare_fixture',
            'start-owned': 'start_owned', 'sdk': 'sdk_gate', 'lifecycle': 'lifecycle_proof',
            'restart': 'restart_proof', 'stop-owned': 'stop_owned', 'clean-queue': 'clean_queue',
            'destroy-clone': 'destroy_clone', 'clean-files': 'clean_files'}
        if operation in names: return copy.deepcopy(self.reports[names[operation]])
        if operation == 'preflight': return copy.deepcopy(self.reports[operation])
        if operation == 'forward-target': return {'containerId': '1' * 64,
            'containerName': 'ir35-p8-webqa01-caddy', 'sourceSHA': SOURCE,
            'network': 'ir35-staging_backend', 'ip': '172.18.0.222', 'port': 8443, 'fixture': 'webqa01'}
        if operation == 'open-forward': return {'tunnel': browser.binding()['tunnel'],
            'ownedDestinationAttested': True, 'loopbackOnly': True, 'originalEdgeRetargeted': False}
        if operation == 'close-forward': return {'status': 'PASS', 'tunnelClosed': True}
        if operation == 'private-binding': return browser.binding()
        if operation == 'accept-browser-receipt': return {'status': 'PASS',
            'sixActualBrowserReloads': True, 'heldChildClosed': True}
        if operation == 'finalise': return {'attestation': attestation()}
        raise AssertionError('UNEXPECTED_OPERATION')
    def close(self):
        self.events.append('relay-close'); return {'exitCode': 0, 'closed': True, 'stderrBytes': 0, 'stderrReadErrors': 0}


def tls(*unused):
    return {'status': 'PASS', 'tlsVerified': True, 'certificateVerified': True,
        'loopbackOnly': True, 'sourceBuildVerified': True, 'windowsMissingStatus': 401,
        'windowsSuffixStatus': 401, 'windowsValidSdkTested': False, 'guestValidSdkRequired': True}


class NoopLease:
    def __init__(self, path): self.path = path
    def close(self): pass


class OperatorTests(unittest.TestCase):
    def test_isolated_script_bootstrap_adds_only_fixed_helper_directory(self):
        helper = str(Path(operator.__file__).resolve().parent)
        safe_paths = [item for item in sys.path if item and not Path(item).is_relative_to(operator.REPO)]
        with patch.object(sys, 'path', safe_paths), patch.object(sys, 'argv', [operator.__file__, '--dry-run']), \
                patch.dict(sys.modules), patch.object(operator.subprocess, 'Popen', side_effect=AssertionError('NO_NATIVE')), \
                patch.object(operator.socket, 'create_connection', side_effect=AssertionError('NO_NETWORK')), \
                patch.object(sys, 'stdin', None), contextlib.redirect_stdout(io.StringIO()) as out:
            for name in ('p8_image_policy', 'p8_webqa_browser_bridge', 'p8_webqa_controller', 'p8_webqa_config'):
                sys.modules.pop(name, None)
            with self.assertRaises(SystemExit) as finished:
                runpy.run_path(operator.__file__, run_name='__main__')
            self.assertEqual(finished.exception.code, 0)
            self.assertEqual(sys.path[0], helper)
            self.assertNotIn('', sys.path); self.assertNotIn('.', sys.path)
        self.assertEqual(json.loads(out.getvalue())['status'], 'DRY_RUN')

    def test_default_dry_run_reads_no_private_state_or_stdin_and_launches_nothing(self):
        with patch.object(operator, 'source_identity', side_effect=AssertionError('NO_GIT')), \
                patch.object(operator, 'Relay', side_effect=AssertionError('NO_PROCESS')), \
                patch.object(operator, 'PublicJournal', side_effect=AssertionError('NO_CLAIM')), \
                patch.object(operator.sys, 'stdin', None), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(operator.main([]), 0)
        value = json.loads(out.getvalue())
        self.assertEqual(value['status'], 'DRY_RUN')
        self.assertFalse(value['localFamilyClaimed']); self.assertFalse(value['nativeExecutionProven'])

    def flow(self, relay=None, browser_type=Browser, recheck=lambda unused, journal: True):
        events = []; relay = relay or Relay(events); journal = Journal(events)
        def claim(): events.append('claim'); return journal
        def adapter(r, j, source, slot): return operator.RemoteAdapter(r, j, source, slot, _browser=browser_type, _tls=tls)
        result = operator.run_owned(SOURCE, SLOT, checks(), '7' * 64, _relay=lambda *unused: relay,
            _journal=claim, _adapter=adapter, _source_recheck=recheck,
            _image_handoff=lambda *unused: {'nativeImageAnchors': image_anchors()})
        return result, relay, journal, events

    def test_actual_controller_contract_is_preserved_separate_fake_native_signoff(self):
        result, relay, journal, events = self.flow()
        self.assertEqual(result['status'], 'PASS')
        self.assertFalse(result['phaseComplete']); self.assertFalse(result['cutover'])
        self.assertEqual(journal.values['workflow-result.json']['status'], 'WORKFLOW_PASS_NATIVE_UNPROVEN')
        self.assertFalse(journal.values['workflow-result.json']['nativeExecutionProven'])
        self.assertEqual(journal.values['owned-browser-receipt.json'], receipt())
        self.assertLess(events.index('preclaim'), events.index('claim'))
        self.assertLess(events.index('intent.json'), events.index('begin'))
        self.assertLess(events.index('accept-browser-receipt'), events.index('lifecycle'))
        self.assertLess(events.index('close-forward'), events.index('stop-owned'))
        self.assertEqual(len([op for op, unused, host in relay.calls if op == 'lifecycle']), 2)
        self.assertNotIn('"credentials":', json.dumps(journal.values))
        self.assertNotIn('f' * 48, json.dumps(journal.values))

    def test_preclaim_failure_never_claims_local_family_or_begins_guest(self):
        relay = Relay(); relay.preclaim = Mock(side_effect=RuntimeError('PRIVATE_SENTINEL'))
        claim = Mock(side_effect=AssertionError('MUST_NOT_CLAIM'))
        result = operator.run_owned(SOURCE, SLOT, checks(), '7' * 64,
            _relay=lambda *unused: relay, _journal=claim, _source_recheck=lambda unused, journal: True,
            _image_handoff=lambda *unused: {'nativeImageAnchors': image_anchors()})
        self.assertEqual(result['status'], 'STOP'); claim.assert_not_called()
        self.assertNotIn('begin', relay.events); self.assertNotIn('PRIVATE_SENTINEL', str(result))

    def test_wrong_or_pending_hosted_source_fails_before_any_relay(self):
        values = checks(); values['check_runs'][0]['conclusion'] = 'failure'
        create = Mock()
        with self.assertRaises(RuntimeError):
            operator.run_owned(SOURCE, SLOT, values, '7' * 64, _relay=create)
        create.assert_not_called()

    def test_browser_without_held_receipt_cannot_reach_lifecycle_or_native_pass(self):
        class Missing(Browser):
            def run(self, binding): self._used = True; return browser.result()
        result, relay, journal, unused = self.flow(browser_type=Missing)
        self.assertEqual(result['status'], 'STOP'); self.assertFalse(result['nativeExecutionProven'])
        self.assertFalse(any(op == 'lifecycle' for op, args, host in relay.calls))
        self.assertTrue(any(op == 'stop-owned' for op, args, host in relay.calls))

    def test_current_source_change_or_unconfirmed_relay_close_refuses_native_pass(self):
        result, unused, journal, events = self.flow(recheck=lambda unused, journal: False)
        self.assertEqual(result['status'], 'STOP'); self.assertFalse(result['nativeExecutionProven'])
        relay = Relay(); relay.close = Mock(side_effect=RuntimeError('PRIVATE_SENTINEL'))
        result, unused, journal, events = self.flow(relay=relay)
        self.assertEqual(result['code'], 'OwnedQaFailed_RawWithheld')
        relay.close.assert_called_once()
        self.assertNotIn('PRIVATE_SENTINEL', str(journal.values))

    def test_guest_attestation_requires_all_actual_proofs_and_sealed_anchor(self):
        operator.final_attestation(attestation(), SOURCE, SLOT, receipt(), 'd' * 64, image_anchors())
        for key, replacement in [('browserRpcOperations', 10), ('browserReceiptBound', False),
                ('fullOriginalContainmentAfter', False), ('phaseComplete', True), ('sourceSHA', 'b' * 40),
                ('cleanup', {}), ('anchor', {'stage': 'other', 'sha256': '9' * 64})]:
            value = attestation(); value[key] = replacement
            with self.subTest(key=key), self.assertRaises(operator.QaError):
                operator.final_attestation(value, SOURCE, SLOT, receipt(), 'd' * 64, image_anchors())

    def test_transport_cannot_open_without_actual_guest_sdk_401_401_200(self):
        relay = Relay(); value = operator.RemoteAdapter(relay, Journal(), SOURCE, SLOT, _browser=Browser, _tls=tls)
        with self.assertRaises(operator.QaError): value.open_tunnel()
        self.assertEqual(relay.calls, [])
        relay.reports['sdk_gate']['validStatus'] = 401
        with self.assertRaises(operator.QaError): value.sdk_gate()

    def test_windows_tls_records_its_actual_scope_not_guest_valid200(self):
        calls = []
        def request(tunnel, path, headers):
            calls.append((path, headers))
            common = {'cache-control': 'no-store', 'x-robots-tag': 'noindex, nofollow'}
            if path == '/api/health':
                return 200, common | {'x-ir35-matched-route': 'page-proxy', 'set-cookie':
                    '__Host-ir35-staging=' + 'c' * 64 + '; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age=1800'}, \
                    json.dumps({'ok': True, 'buildSHA': SOURCE, 'checks': {name: 'ready' for name in
                        ('database', 'auth', 'storage', 'realtime', 'worker')}}).encode()
            return 401, common | {'x-ir35-matched-route': 'sdk-guard'}, b''
        value = operator.verify_windows_tls(browser.binding()['tunnel'], browser.binding(), SOURCE, _request=request)
        self.assertTrue(value['certificateVerified']); self.assertFalse(value['windowsValidSdkTested'])
        self.assertTrue(value['guestValidSdkRequired'])
        self.assertEqual(len(calls), 3); self.assertEqual(calls[1][1], {})
        self.assertTrue(calls[2][1]['Cookie'].endswith('extra'))
        self.assertNotIn('f' * 48, str(value)); self.assertNotIn('c' * 64, str(value))

    def test_windows_tls_rejects_bad_build_headers_guard_and_exceptions_without_raw_values(self):
        def failed(*unused): raise RuntimeError('PRIVATE_SENTINEL')
        with self.assertRaises(operator.QaError) as raised:
            operator.verify_windows_tls(browser.binding()['tunnel'], browser.binding(), SOURCE, _request=failed)
        self.assertNotIn('PRIVATE_SENTINEL', str(raised.exception))
        with self.assertRaises(operator.QaError): operator._tunnel({'host': '0.0.0.0', 'port': 8443, 'fixture': 'webqa01'})

    def test_real_tls_primitive_pins_localhost_sni_and_certificate_validation(self):
        raw = Mock(); raw.getpeername.return_value = ('127.0.0.1', 12345)
        connection = Mock(); context = Mock(verify_mode=ssl.CERT_REQUIRED, check_hostname=True)
        context.wrap_socket.return_value = connection
        response = Mock(status=401); response.read.return_value = b''
        response.getheaders.return_value = [('Cache-Control', 'no-store'), ('X-Robots-Tag', 'noindex'),
            ('X-IR35-Matched-Route', 'sdk-guard')]
        with patch.object(operator.socket, 'create_connection', return_value=raw) as dial, \
                patch.object(operator.ssl, 'create_default_context', return_value=context), \
                patch.object(operator.http.client, 'HTTPResponse', return_value=response):
            operator.tls_request(browser.binding()['tunnel'], '/supabase/auth/v1/health', {})
        dial.assert_called_once_with(('127.0.0.1', 19443), timeout=10)
        context.wrap_socket.assert_called_once_with(raw, server_hostname='staging.ir35careers.com')
        self.assertTrue(connection.close.called)

    def test_portable_journal_exclusive_files_hash_custody_and_seal(self):
        with tempfile.TemporaryDirectory() as root:
            journal = operator.PublicJournal(Path(root) / 'owned', _lease=NoopLease)
            journal.put('first.json', {'status': 'PASS', 'count': 2})
            with self.assertRaises(operator.QaError): journal.put('first.json', {'status': 'FAIL'})
            digest = journal.seal()
            self.assertRegex(digest, '^[a-f0-9]{64}$')
            with self.assertRaises(operator.QaError): journal.put('late.json', {'status': 'PASS'})
            journal.close()
            with self.assertRaises(operator.QaError): operator.PublicJournal(Path(root) / 'owned', _lease=NoopLease)
            for path in (Path(root) / 'owned').iterdir(): os.chmod(path, 0o600)

    def test_journal_detects_changed_bytes_and_private_fields_never_written(self):
        with tempfile.TemporaryDirectory() as root:
            journal = operator.PublicJournal(Path(root) / 'owned', _lease=NoopLease)
            with self.assertRaises(operator.QaError): journal.put('private.json', {'password': 'PRIVATE_SENTINEL'})
            self.assertFalse((journal.root / 'private.json').exists())
            journal.put('first.json', {'status': 'PASS'})
            with (journal.root / 'first.json').open('wb') as target: target.write(b'changed')
            with self.assertRaisesRegex(operator.QaError, 'EvidenceHashMismatch'): journal.verify()
            journal.close()

    def test_control_frames_use_fixed_operations_monotonic_ids_and_exact_identity(self):
        relay = operator.Relay.__new__(operator.Relay)
        relay.source, relay.slot, relay.ids = SOURCE, SLOT, {'control': 0, 'host-control': 0}
        relay.finalised = False
        sent = []; relay.send = lambda value: sent.append(value)
        relay.read = lambda: {'version': 1, 'type': 'control-reply', 'id': 1,
            'sourceSHA': SOURCE, 'slot': SLOT, 'operation': 'sdk', 'ok': True, 'result': {'status': 'PASS'}}
        self.assertEqual(relay.call('sdk'), {'status': 'PASS'})
        self.assertEqual(sent[0]['id'], 1)
        with self.assertRaises(operator.QaError): relay.call('sdk')
        with self.assertRaises(operator.QaError): relay.call('arbitrary-shell')

    def test_preclaim_requires_pinned_identity_and_exact_image_before_begin(self):
        relay = operator.Relay.__new__(operator.Relay)
        relay.source, relay.slot = SOURCE, SLOT
        relay.send = Mock()
        ready = {'version': 1, 'type': 'preclaim-ready', 'sourceSHA': SOURCE, 'slot': SLOT,
            'sourceVerified': True, 'hostKeyVerified': True, 'identityLoaded': True, 'imageManifest': '7' * 64}
        for key, bad in [('hostKeyVerified', False), ('identityLoaded', 1), ('imageManifest', '8' * 64),
                ('sourceSHA', 'b' * 40), ('slot', 'other')]:
            reply = ready | {key: bad}; relay.read = lambda: reply
            with self.subTest(key=key), self.assertRaises(operator.QaError): relay.preclaim(checks(), '7' * 64)
        relay.read = lambda: ready
        relay.preclaim(checks(), '7' * 64)
        self.assertFalse(any(call.args[0]['type'] == 'begin' for call in relay.send.call_args_list))

    def test_finalised_relay_requires_exact_closed_ssh_attestation_and_zero_exit(self):
        def configured():
            relay = operator.Relay.__new__(operator.Relay)
            relay.source, relay.slot, relay.finalised, relay.close_attempted = SOURCE, SLOT, True, False
            relay.process = Mock(); relay.process.stdin.closed = False; relay.process.wait.return_value = 0
            relay.reader = types.SimpleNamespace(thread=Mock(), queue=operator.queue.Queue(), error=False)
            relay.reader.thread.is_alive.return_value = False
            relay.error_thread = Mock(); relay.error_thread.is_alive.return_value = False
            relay.stderr = {'bytes': 0, 'readErrors': 0}
            relay.read = lambda: {'version': 1, 'type': 'closed', 'sourceSHA': SOURCE, 'slot': SLOT,
                'sshExitVerified': True, 'forwardClosed': True}
            return relay
        relay = configured()
        self.assertTrue(relay.close()['closed'])
        with self.assertRaises(operator.QaError): relay.close()
        for change in ('wrong-source', 'missing-close', 'nonzero', 'stderr-read-error'):
            relay = configured()
            if change == 'wrong-source': relay.read = lambda: {'version': 1, 'type': 'closed', 'sourceSHA': 'b' * 40}
            if change == 'missing-close': relay.read = Mock(side_effect=OSError('PRIVATE_SENTINEL'))
            if change == 'nonzero': relay.process.wait.return_value = 1
            if change == 'stderr-read-error': relay.stderr['readErrors'] = 1
            with self.subTest(change=change), self.assertRaises(operator.QaError) as raised: relay.close()
            self.assertNotIn('PRIVATE_SENTINEL', str(raised.exception))


if __name__ == '__main__':
    unittest.main()
