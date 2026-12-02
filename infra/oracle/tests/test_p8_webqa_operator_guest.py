"""NEW operator fake-only tests. No VM, auth, network or native process replay."""
import copy
import builtins
import ast
import io
import json
from pathlib import Path
import socket
import stat
import subprocess
import sys
import types
import unittest
from contextlib import ExitStack
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import p8_webqa_operator_guest as g
import test_p8_webqa_runtime_guest as frames
import test_p8_webqa_controller as controller_fixtures

SOURCE = frames.SOURCE
SLOT = frames.SLOT
PRIVATE = 'f' * 48  # Public synthetic fixture, never a real credential.


class Store:
    def __init__(self): self.root = Path('/fake/operator'); self.records = {}; self.sealed = {}; self.verified = []
    def stage(self, name):
        if name in self.records: raise RuntimeError('No stage replay')
        self.records[name] = {}; return self.root / name
    def put(self, stage, name, body):
        if stage.name in self.sealed or name in self.records[stage.name]: raise RuntimeError('No artifact overwrite')
        self.records[stage.name][name] = body
    def seal(self, stage, previous=None):
        if stage.name in self.sealed: raise RuntimeError('No reseal')
        sha = g.digest(g._json({'files': {n: b.hex() for n,b in self.records[stage.name].items()}, 'previous': previous}))
        self.sealed[stage.name] = sha; return sha
    def verify(self, name, sha):
        if self.sealed[name] != sha: raise RuntimeError('Wrong manifest')
        self.verified.append((name, sha))


def session():
    fixture, configuration, authority, plan, files, subjects = frames.frame()
    data = copy.deepcopy(fixture.data)
    authority['approval'] = 'NEW_WRITABLE_QA_REHEARSAL_ONLY'
    migration = (Path(__file__).resolve().parents[3] / 'supabase/migrations/025_application_delivery_lifecycle.sql').read_text()
    return g.GuestSession(data, {}, authority, migration)


def opened():
    value = session(); value.store = Store(); value.stages = g.Stages(value.store); value.opened = True
    return value


def control(value, operation, args=None, identifier=None):
    return {'version': 1, 'type': 'control', 'id': value.next_id if identifier is None else identifier,
        'sourceSHA': value.source, 'slot': value.slot, 'operation': operation, 'args': args or {}}


class Safe(unittest.TestCase):
    def setUp(self):
        self.block = ExitStack()
        for name in ('subprocess.run', 'subprocess.Popen', 'socket.socket', 'socket.create_connection'):
            self.block.enter_context(patch(name, side_effect=AssertionError('Native/network blocked in NEW operator focus')))
        self.addCleanup(self.block.close)
        self.assertFalse((Path.home() / '.ir35').exists())


class ProtocolTests(Safe):
    def test_import_constructor_performs_no_native_private_io(self):
        migration = (Path(__file__).resolve().parents[3] / 'supabase/migrations/025_application_delivery_lifecycle.sql').read_text()
        fixture, conf, authority, plan, files, subjects = frames.frame(); authority['approval'] = 'NEW_WRITABLE_QA_REHEARSAL_ONLY'
        with patch.object(Path, 'read_bytes', side_effect=AssertionError('No private reads')):
            value = g.GuestSession(fixture.data, {}, authority, migration)
        self.assertFalse(value.opened); self.assertIsNone(value.fixture); self.assertIsNone(value.store)

    def test_exact_control_shape_no_commands_urls_or_sql(self):
        value = session(); row = control(value, 'preflight')
        self.assertEqual(g.frame(row, SOURCE, SLOT, 1), ('preflight', {}))
        for key, bad in (('version', True), ('id', True), ('id', 2), ('sourceSHA', 'a' * 40),
                ('slot', 'old'), ('operation', 'sql'), ('args', {'command': 'docker rm -f anything'})):
            changed = copy.deepcopy(row); changed[key] = bad
            with self.assertRaises(g.QaError): g.frame(changed, SOURCE, SLOT, 1)
        with self.assertRaises(g.QaError): g.frame({**row, 'url': 'https://elsewhere'}, SOURCE, SLOT, 1)

    def test_tunnel_only_loopback_exact_fixture_no_boolean_port(self):
        value = session(); tunnel = {'host': '127.0.0.1', 'port': 19443, 'fixture': 'webqa01'}
        self.assertEqual(g.frame(control(value, 'private-binding', {'tunnel': tunnel}), SOURCE, SLOT, 1)[1]['tunnel'], tunnel)
        for key, bad in (('host', '0.0.0.0'), ('host', 'localhost'), ('port', True), ('port', 443), ('fixture', 'p5')):
            bad_tunnel = {**tunnel, key: bad}
            with self.assertRaises(g.QaError):
                g.frame(control(value, 'private-binding', {'tunnel': bad_tunnel}), SOURCE, SLOT, 1)

    def test_order_and_bad_frames_latch_failure_no_retry(self):
        value = opened()
        with self.assertRaisesRegex(g.QaError, 'Ordering'): value.dispatch(control(value, 'start-owned'))
        self.assertTrue(value.failed)
        with self.assertRaisesRegex(g.QaError, 'OpenUnfailed'): value.dispatch(control(value, 'preflight'))
        value = opened()
        with self.assertRaises(g.QaError): value.dispatch(control(value, 'preflight', identifier=True))
        self.assertTrue(value.failed)

    def test_private_binding_reply_never_enters_public_metadata(self):
        value = opened(); value.position = g.SEQUENCE.index('private-binding')
        value._perform = lambda op,args: {'credentials': {'password': PRIVATE}, 'token': 'SYNTHETIC_TOKEN'}
        reply = value.dispatch(control(value, 'private-binding', {'tunnel': {'host': '127.0.0.1', 'port': 19443, 'fixture': 'webqa01'}}))
        self.assertEqual(reply['result']['credentials']['password'], PRIVATE)
        raw = str(value.store.records)
        self.assertNotIn(PRIVATE, raw); self.assertNotIn('SYNTHETIC_TOKEN', raw)
        self.assertNotIn('private-binding', value.proofs)

    def test_helper_stdout_and_error_are_only_length_digest_not_raw(self):
        value = opened()
        def bad():
            print(PRIVATE); print('SYNTHETIC_TOKEN', file=sys.stderr); raise RuntimeError('password=' + PRIVATE)
        with self.assertRaises(RuntimeError): value._step('offline-test', bad)
        raw = str(value.store.records)
        self.assertNotIn(PRIVATE, raw); self.assertNotIn('SYNTHETIC_TOKEN', raw)
        self.assertIn('stdoutBytes', raw); self.assertIn('stderrSHA256Prefix', raw)
        self.assertEqual(len(value.store.sealed), 1)

    def test_generic_failed_result_is_not_accepted_as_concrete_success(self):
        value = opened(); value._perform = lambda op,args: {'status': 'FAIL', 'phaseComplete': False}
        with self.assertRaisesRegex(g.QaError, 'ConcreteGuestActionDidNotPass'):
            value.dispatch(control(value, 'preflight'))
        self.assertTrue(value.failed)
        self.assertNotIn('preflight', value.proofs)

    def test_actual_browser_dispatch_token_stays_in_ram_not_guest_journal(self):
        value = opened(); value.position = g.SEQUENCE.index('accept-browser-receipt'); value.binding = {'held': True}
        action = types.SimpleNamespace(browser_begin_cdc=Mock(return_value={
            'subscribed': True, 'namedUserVerified': True, 'rlsRead': True, 'tokenPersisted': False}))
        value.rpc = g.OwnedBrowserRpc(action, SOURCE, SLOT); value.rpc.next_id = 5; value.rpc.sequence.position = 4
        token = 'a' * 32 + '.' + 'b' * 32 + '.' + 'c' * 32  # Obvious public fake, accepted boundary shape.
        request = {'version': 1, 'type': 'rpc', 'id': 5, 'sourceSHA': SOURCE, 'slot': SLOT,
            'operation': 'beginCdc', 'args': {'accessToken': token}}
        reply = value.dispatch(request)
        self.assertTrue(reply['ok']); action.browser_begin_cdc.assert_called_once_with(token)
        self.assertNotIn(token, str(value.store.records))
        self.assertNotIn('accessToken', str(value.store.records))

    def test_browser_before_private_binding_latches_failure_without_rpc(self):
        value = opened(); value.rpc = Mock()
        with self.assertRaisesRegex(g.QaError, 'BrowserRpcOnlyInsideHeldBrowserWindow'):
            value.dispatch({'type': 'rpc', 'args': {'accessToken': 'PUBLIC.FAKE.JWT'}})
        self.assertTrue(value.failed); value.rpc.dispatch.assert_not_called()

    def test_bounded_stages_all_unique_sealed_verified_and_no_overwrite(self):
        store = Store(); stages = g.Stages(store)
        a = stages.new('probe'); b = stages.new('probe')
        self.assertEqual((a.name, b.name), ('01-probe', '02-probe'))
        store.put(a, 'a.json', b'{}'); stages.seal_pending()
        self.assertEqual(len(store.verified), 2); self.assertFalse(stages.pending)
        with self.assertRaises(RuntimeError): store.put(a, 'a.json', b'overwrite')
        stages.number = 99
        with self.assertRaisesRegex(g.QaError, 'BoundedExclusive'): stages.new('probe')

    def test_each_new_stage_reverifies_all_previous_seals_before_any_action(self):
        store = Store(); stages = g.Stages(store)
        first = stages.new('first'); store.put(first, 'result.json', b'{}'); stages.seal(first)
        before = len(store.records); counter = stages.number
        with patch.object(store, 'verify', side_effect=RuntimeError('Prior artifact tampered')) as verify:
            with self.assertRaisesRegex(RuntimeError, 'Prior artifact tampered'): stages.new('next')
        verify.assert_called_once_with(first.name, stages.anchors[first]['sha256'])
        self.assertEqual(len(store.records), before); self.assertEqual(stages.number, counter)

    def test_global_family_claim_constant_not_source_scoped(self):
        self.assertEqual(str(g.FAMILY), '/opt/ir35/.env.p8-webqa-operator-current01')
        value = session()
        parent = types.SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_uid=0)
        with patch.object(Path, 'lstat', return_value=parent), patch.object(Path, 'resolve', lambda self: self), \
                patch.object(g, '_exclusive', side_effect=FileExistsError('already used')) as claim, patch.object(g, 'Store') as store:
            with self.assertRaises(FileExistsError): value.open()
        self.assertEqual(claim.call_args.args[0], g.FAMILY); store.assert_not_called()
        self.assertFalse(value.opened)

    def test_preclaim_begin_required_before_any_guest_claim(self):
        value = session(); value.open = Mock(); value.serve = Mock()
        writer = io.BytesIO()
        bad = {'version': 1, 'type': 'begin', 'sourceSHA': 'a' * 40, 'slot': SLOT}
        with self.assertRaises(g.QaError): g.serve_preclaimed(value, io.BytesIO(g.encode_frame(bad)), writer)
        value.open.assert_not_called(); value.serve.assert_not_called()
        self.assertEqual(json.loads(writer.getvalue())['type'], 'preclaim-ready')

    def test_preclaim_ready_begin_begun_exact_no_extra_payload(self):
        value = session(); calls = []; value.open = lambda: calls.append('open')
        value.serve = lambda r,w: (calls.append('serve') or {'status': 'FAIL', 'fakeOnly': True})
        writer = io.BytesIO(); begin = {'version': 1, 'type': 'begin', 'sourceSHA': SOURCE, 'slot': SLOT}
        g.serve_preclaimed(value, io.BytesIO(g.encode_frame(begin)), writer)
        rows = [json.loads(x) for x in writer.getvalue().splitlines()]
        self.assertEqual([x['type'] for x in rows], ['preclaim-ready', 'begun']); self.assertEqual(calls, ['open', 'serve'])
        self.assertEqual(set(rows[1]), {'version', 'type', 'sourceSHA', 'slot'})

    def test_original_custody_activation_only_after_exact_begin_before_open(self):
        value = session(); calls = []; value.open = lambda: calls.append('open')
        value.serve = lambda r,w: (calls.append('serve') or {'status': 'FAIL', 'fakeOnly': True})
        begin = {'version': 1, 'type': 'begin', 'sourceSHA': SOURCE, 'slot': SLOT}
        g.serve_preclaimed(value, io.BytesIO(g.encode_frame(begin)), io.BytesIO(), activate_runtime=lambda: calls.append('actual-original-guards'))
        self.assertEqual(calls, ['actual-original-guards', 'open', 'serve'])
        calls.clear()
        bad = {**begin, 'slot': 'foreign'}
        with self.assertRaises(g.QaError):
            g.serve_preclaimed(value, io.BytesIO(g.encode_frame(bad)), io.BytesIO(), activate_runtime=lambda: calls.append('forbidden'))
        self.assertEqual(calls, [])

    def test_failed_original_custody_activation_never_opens_family_or_logs_raw(self):
        value = session(); value.open = Mock(); value.serve = Mock()
        begin = {'version': 1, 'type': 'begin', 'sourceSHA': SOURCE, 'slot': SLOT}
        activate = Mock(side_effect=RuntimeError('password=' + PRIVATE))
        writer = io.BytesIO()
        with self.assertRaisesRegex(g.QaError, 'OriginalGuestCustodyActivationFailed') as error:
            g.serve_preclaimed(value, io.BytesIO(g.encode_frame(begin)), writer, activate_runtime=activate)
        value.open.assert_not_called(); value.serve.assert_not_called(); activate.assert_called_once_with()
        self.assertNotIn(PRIVATE, str(error.exception)); self.assertNotIn(PRIVATE, writer.getvalue().decode())


class RuntimeWiringTests(Safe):
    def test_preflight_never_constructs_fixture_or_calls_prepared_runtime_preflight(self):
        value = opened()
        class StopAfterActualImages(Exception): pass
        with patch.object(g, 'Fixture') as fixture, patch.object(g.GuardedQaRuntime, 'preflight') as prepared, \
                patch.object(g.GuardedQaRuntime, '_verify_images', side_effect=StopAfterActualImages):
            with self.assertRaises(StopAfterActualImages): value._preflight()
        fixture.assert_not_called(); prepared.assert_not_called()

    def test_forward_target_exact_seven_fields_from_owned_readback(self):
        value = opened(); row = {'Id': 'a' * 64, 'Name': '/ir35-p8-webqa01-caddy',
            'NetworkSettings': {'Networks': {g.config.NETWORK: {'NetworkID': 'b' * 64, 'IPAddress': '172.30.0.9'}}}}
        value.actions = types.SimpleNamespace(owned=Mock(return_value=row))
        observed = value._forward_target()
        self.assertEqual(observed, {'containerId': 'a' * 64, 'containerName': 'ir35-p8-webqa01-caddy', 'sourceSHA': SOURCE,
            'network': g.config.NETWORK, 'ip': '172.30.0.9', 'port': 8443, 'fixture': 'webqa01'})
        value.actions.owned.assert_called_once_with('caddy')

    def test_changed_forward_target_blocks_binding_not_tautological(self):
        value = opened(); value.forward = {'containerId': 'a' * 64}
        def changed(): value.forward = {'containerId': 'b' * 64}; return value.forward
        value._forward_target = changed
        with self.assertRaisesRegex(g.QaError, 'ForwardDestinationChanged'):
            value._private_binding({'host': '127.0.0.1', 'port': 19443, 'fixture': 'webqa01'})

    def test_full_before_actual_flat_result_anchor_and_single_verifier_instance(self):
        value = opened(); value.position = 1
        actual = Mock(return_value=controller_fixtures.full()); value.original.run = actual
        reply = value.dispatch(control(value, 'full-containment'))
        self.assertEqual(reply['result']['appRolePrivilegesEach'], 552)
        anchor = value.authority['baselineAnchor']; value.store.verify(anchor['stage'], anchor['sha256'])
        self.assertEqual(json.loads(value.store.records[anchor['stage']]['result.json'])['hbaActualLoginChecks'], 112)
        self.assertIsNotNone(value.before); actual.assert_called_once()

    def test_full_after_does_not_filter_extra_clone_or_skip_failed_cleanup(self):
        value = opened(); value.before = controller_fixtures.full()
        value.original.run = Mock(side_effect=g.QaError('Original112HbaMismatch'))
        with self.assertRaisesRegex(g.QaError, 'Original112HbaMismatch'): value._full_containment()
        value.original.run.assert_called_once_with()
        self.assertIsNone(value.after)

    def test_failed_runtime_stop_prevents_queue_and_db_drop_and_never_retries(self):
        value = opened(); value.owned_intent = True
        stop = Mock(side_effect=g.QaError('ActualStopFailed'))
        value.actions = types.SimpleNamespace(stop_owned=stop, cdc_token='PUBLIC_FAKE', values={}, basic=None, gate=None, browser_receipt=None)
        value.fixture = types.SimpleNamespace(destroy_disconnected_database=Mock())
        with self.assertRaises(g.QaError): value._cleanup_one('stop-owned')
        with self.assertRaisesRegex(g.QaError, 'AttemptConsumed'): value._cleanup_one('stop-owned')
        result = value.close()
        self.assertEqual(result['status'], 'FAIL'); self.assertEqual(stop.call_count, 1)
        value.fixture.destroy_disconnected_database.assert_not_called()
        self.assertNotIn('destroy-clone', value.cleanup)

    def test_partial_preparation_is_retained_not_dropped_by_guess(self):
        value = opened(); value.owned_intent = True
        value.fixture = types.SimpleNamespace(destroy_disconnected_database=Mock())
        result = value.close()
        self.assertEqual(result['status'], 'FAIL')
        value.fixture.destroy_disconnected_database.assert_not_called()
        self.assertIn('OwnedCleanupFailed_stop-owned', result['issues'])

    def test_unexpected_eof_closes_once_and_emits_failure_attestation(self):
        value = opened(); writer = io.BytesIO()
        result = value.serve(io.BytesIO(), writer)
        self.assertEqual(result['status'], 'FAIL'); self.assertIn('UnexpectedOwnedPipeEnd', result['issues'])
        lines = writer.getvalue().splitlines()
        self.assertEqual(len(lines), 1); self.assertEqual(json.loads(lines[0])['type'], 'attestation')
        count = len(value.store.records); self.assertEqual(value.close(), result)
        self.assertEqual(len(value.store.records), count)

    def test_eof_after_prepare_orders_owned_cleanup_and_unfiltered_full_after(self):
        value = opened(); value.before = controller_fixtures.full(); value.owned_intent = True; calls = []
        def record(name, result): calls.append(name); return result
        value.actions = types.SimpleNamespace(browser_receipt=None, cdc_token='PUBLIC.FAKE.JWT', values={'private': PRIVATE},
            basic=PRIVATE, gate=PRIVATE,
            stop_owned=lambda: record('stop', {'status': 'PASS', 'ownedContainersAbsent': True, 'originalContainersUnchanged': True}),
            clean_queue=lambda: record('queue', {'status': 'PASS', 'ownedRowsAbsent': True, 'preexistingRowsUnchanged': True}),
            clean_files=lambda: record('files', {'status': 'PASS', 'ownedFilesAbsent': True, 'ownedStorageAbsent': True, 'unrelatedPathsChanged': 0}))
        value.fixture = types.SimpleNamespace(destroy_disconnected_database=lambda stage: record('drop', {'status': 'PASS', 'databaseAbsent': True}))
        value.original.run = lambda: record('full-after', controller_fixtures.full())
        result = value.serve(io.BytesIO(), io.BytesIO())
        self.assertEqual(calls, ['stop', 'queue', 'drop', 'files', 'full-after'])
        self.assertEqual(result['status'], 'FAIL'); self.assertTrue(result['fullOriginalContainmentAfter'])
        self.assertEqual(result['afterContainment']['hbaActualLoginChecks'], 112)
        self.assertEqual(value.actions.values, {}); self.assertIsNone(value.actions.cdc_token)
        self.assertNotIn(PRIVATE, str(value.store.records)); self.assertNotIn('PUBLIC.FAKE.JWT', str(value.store.records))

    def test_failed_control_same_op_reply_then_cleanup_attestation_no_raw(self):
        value = opened(); value._preflight = lambda: (_ for _ in ()).throw(RuntimeError('SECRET=' + PRIVATE))
        writer = io.BytesIO(); result = value.serve(io.BytesIO(g.encode_frame(control(value, 'preflight'))), writer)
        rows = [json.loads(x) for x in writer.getvalue().splitlines()]
        self.assertEqual([x['type'] for x in rows], ['control-reply', 'attestation'])
        self.assertFalse(rows[0]['ok']); self.assertEqual(rows[0]['operation'], 'preflight')
        self.assertEqual(result['status'], 'FAIL')
        self.assertNotIn(PRIVATE, writer.getvalue().decode()); self.assertNotIn(PRIVATE, str(value.store.records))

    def test_explicit_finalise_normal_reply_has_nested_attestation_no_unsolicited_line(self):
        value = opened(); value.position = len(g.SEQUENCE) - 1
        value.before = value.after = controller_fixtures.full()
        value.cleanup = {name: {'status': 'PASS'} for name in g.CLEANUP}
        value.actions = types.SimpleNamespace(browser_receipt={'safe': True}, cdc_token=None, values={}, basic=None, gate=None)
        value.rpc = types.SimpleNamespace(sequence=types.SimpleNamespace(position=11), failed=False)
        value.proofs = dict.fromkeys(('start-owned', 'sdk', 'accept-browser-receipt', 'lifecycle', 'restart'), {'status': 'PASS'})
        writer = io.BytesIO(); result = value.serve(io.BytesIO(g.encode_frame(control(value, 'finalise'))), writer)
        rows = [json.loads(x) for x in writer.getvalue().splitlines()]
        self.assertEqual(len(rows), 1); self.assertEqual(rows[0]['type'], 'control-reply')
        self.assertEqual(rows[0]['result']['attestation'], result)
        self.assertEqual(result['status'], 'PASS'); self.assertFalse(result['phaseComplete'])
        self.assertFalse(result['cutover'])

    def test_actual_prepare_wires_exact_fixture_methods_then_sealed_configuration(self):
        value = opened(); value.before = controller_fixtures.full(); value.gateway = '172.30.0.1'
        value.authority['baselineAnchor'] = {'stage': '01-full-before', 'sha256': 'a' * 64}
        calls = []
        class FakeFixture:
            def __init__(self, data, runtime, store):
                calls.append('fixture'); self.store = store; self.target = 'owned-public-fixture'
            def create_clone(self, stage):
                calls.append('clone'); self.store.put(stage, 'clone-baseline.json', b'{"status":"PASS"}')
                return {'status': 'PASS', 'baselineExact': True, 'cloneRoleDenials': {'status': 'PASS', 'deniedLogins': 8}}
            def apply_reviewed_upgrade(self, stage, migration):
                calls.append('upgrade'); self.store.put(stage, 'upgrade-review.json', b'{"status":"PASS"}')
                if g.digest(migration.encode()) != g.MIGRATION_SHA256: raise AssertionError('Exact reviewed migration required')
                return {'status': 'PASS', 'queueCloneBoundary': {'status': 'PASS', 'deniedLogins': 8}}
            def copy_storage(self, stage):
                calls.append('storage'); self.store.put(stage, 'storage-copy.json', b'{"objects":73}')
                return {'status': 'PASS', 'objects': 73, 'sha256AndHeadersExact': True}
            def write_configuration(self, stage, **kwargs):
                calls.append(('config', kwargs))
                conf = {'status': 'PASS', 'realtimeConfigured': True, 'publicPorts': 0, 'servicesStarted': 0}
                self.store.put(stage, 'configuration.json', g._json(conf)); return conf
        class FakeActions:
            def __init__(self, fixture, runtime, stage_factory, authority):
                calls.append('actions-after-sealed-config')
                anchor = authority['fixtureAnchor']; fixture.store.verify(anchor['stage'], anchor['sha256'])
                if 'configuration.json' not in fixture.store.records[anchor['stage']]: raise AssertionError('No actual config artifact')
                if authority['baselineAnchor']['sha256'] != 'a' * 64: raise AssertionError('Before anchor changed')
        with patch.object(g, 'Fixture', FakeFixture), patch.object(g, 'OwnedQaActions', FakeActions):
            result, stage = value._step('prepare-fixture', value._prepare)
        self.assertEqual(calls, ['fixture', 'clone', 'upgrade', 'storage', ('config', {'private_gateway': '172.30.0.1'}),
            'actions-after-sealed-config'])
        self.assertEqual(result['queueCloneDenials'], 8); self.assertEqual(result['storageObjects'], 73)
        self.assertTrue(all(name in value.store.sealed for name in value.store.records))

    def test_readonly_preflight_actual_probe_contract_without_clone_dependency(self):
        import p6_restart_diagnosis_guest as original
        value = opened(); calls = []
        class FakeRuntime:
            def __init__(self, holder, conf, authority):
                self.holder = holder; calls.append('construct-readonly-runtime')
            def _verify_images(self): calls.append('verify-source-image-seals')
            def _network(self):
                calls.append('actual-internal-network')
                return {'Id': 'b' * 64}, '172.30.0.0/24', '172.30.0.1'
            def _certificates(self): calls.append('actual-certificate-custody')
            def _json_docker(self, args):
                calls.append('actual-local-image')
                return [{'Id': args[2] if args[2] in value.images.values() else 'sha256:' + 'c' * 64,
                    'Os': 'linux', 'Architecture': 'arm64', 'Config': {'Volumes': {}}}]
            def _containers(self): calls.append('actual-container-name-inventory'); return {}
        old = b"IR35_READ_ONLY='true'\nAPPLICATION_WORKER_ACCEPT_JOBS='false'\nAPPLY_RUNNER='mock'\n"
        def read(path, uid, mode):
            self.assertEqual(str(path), '/opt/ir35/.env.p5-web'); self.assertEqual((uid,mode), (1002,0o600)); return old
        def memory(reserved): calls.append(('actual-memory', reserved)); return {'minimumHeadroomBytes': 2*1024**3}
        isolation = {'status': 'PASS', 'APPLY_RUNNER': 'mock', 'APPLICATION_WORKER_ACCEPT_JOBS': 'false', 'smtp': {'status': 'PASS'}}
        with patch.object(g, 'GuardedQaRuntime', FakeRuntime), patch.object(g, 'Fixture') as fixture, \
                patch.object(Path, 'exists', return_value=False), patch.object(Path, 'is_symlink', return_value=False), \
                patch.object(Path, 'glob', return_value=[]), patch.object(g, '_read_fixed', side_effect=read), \
                patch.object(g, '_memory', side_effect=memory), patch.object(original, 'external_isolation', return_value=isolation) as external:
            result = value._preflight()
        fixture.assert_not_called(); external.assert_called_once_with(value.data, value.runtime)
        self.assertEqual(calls.count('actual-local-image'), 10)
        self.assertIn('actual-certificate-custody', calls)
        self.assertEqual(calls[-1][0], 'actual-memory'); self.assertGreater(calls[-1][1], 0)
        self.assertTrue(result['immutableImagesVerified']); self.assertTrue(result['smtpSink'])

    def test_cold_complete_bundle_imports_real_new_dependencies_with_no_private_state(self):
        import p8_webqa_bundle as bundle
        import p8_webqa_pipe as pipe
        from offline_bundle_fixture import public_bootstrap, OfflineBootstrapViolation
        import cloud_schema as schema
        modules = ('p8_webqa_controller', 'sdk_gate_observation', 'p8_webqa_browser_bridge',
            'p8_webqa_actions_guest', 'p8_webqa_operator_guest')
        # The failed old eager bundle remains in focus02. This NEW source input
        # uses the actual repaired entrypoint and exact original seven guards,
        # not a replacement public bootstrap which could hide a native read.
        real_guest_bundle = schema.guest_bundle
        def synthetic_private(path):
            if path == schema.STATE: return json.dumps({'export': {'status': 'PASS'}})
            if path == schema.infra.JOURNAL:
                return json.dumps({'dataMountIntent': {'uuid': '00000000-0000-4000-8000-000000000001'},
                    'ownerCIDR': '192.0.2.1/32'})
            raise AssertionError('Only two explicit synthetic bootstrap inputs allowed')
        with public_bootstrap():
            with patch.object(schema, 'private_file', side_effect=synthetic_private):
                raw = real_guest_bundle(rehearsal=True)
            with patch.object(schema, 'guest_bundle', return_value=raw):
                original = bundle.bundle()
            source = pipe.inert_prefix(original)
            transformed = ast.parse(source)
            activators = [node for node in transformed.body if isinstance(node, ast.FunctionDef) and node.name == 'activate_original_custody']
            self.assertEqual(len(activators), 1)
            self.assertEqual(len(activators[0].body[3:]), 7)
            for name in modules:
                file = schema.REPO/'infra/oracle'/(name+'.py')
                source += '\nmodule=types.ModuleType('+repr(name)+');sys.modules['+repr(name)+']=module\n'
                source += 'module.__file__='+repr(str(file))+'\nexec('+repr(file.read_text())+',module.__dict__)\n'
            compile(source, '<new-operator-cold-bundle>', 'exec')
            # Remove the supplied module graph, so a cached local import cannot
            # conceal a missing bundled dependency. No private bootstrap swap.
            supplied = set(g.re.findall(r"types\.ModuleType\('([^']+)'\)", source)) | set(modules)
            original_import = builtins.__import__
            def strict_import(name, *args, **kwargs):
                if name in supplied and name not in sys.modules:
                    raise AssertionError('Bundled import-order dependency missing: '+name)
                return original_import(name, *args, **kwargs)
            with patch.dict(sys.modules), patch.object(builtins, '__import__', side_effect=strict_import):
                for name in supplied: sys.modules.pop(name, None)
                namespace = {'__name__': 'p8_new_operator_cold_fixture'}
                exec(source, namespace)
                self.assertTrue(hasattr(sys.modules['p8_webqa_operator_guest'], 'GuestSession'))
                self.assertTrue(hasattr(sys.modules['p8_webqa_actions_guest'], 'OwnedQaActions'))
                self.assertFalse(namespace['_original_custody_attempted'])
                # Original identity guard remains; only the surrounding OS is
                # synthetic so its first process/private boundary is denied.
                with patch.object(namespace['os'], 'geteuid', return_value=0), \
                        patch.object(namespace['os'], 'uname', return_value=types.SimpleNamespace(machine='aarch64')), \
                        patch.object(namespace['pwd'], 'getpwnam', return_value=types.SimpleNamespace(pw_uid=1002)):
                    with self.assertRaises(OfflineBootstrapViolation): namespace['activate_original_custody']()
                with self.assertRaisesRegex(RuntimeError, 'OriginalCustodyActivationConsumed_NoRetry'):
                    namespace['activate_original_custody']()

    def test_actual_guest_program_reaches_only_preclaim_before_owner_begin(self):
        import p8_webqa_bundle as bundle
        import p8_webqa_pipe as pipe
        from offline_bundle_fixture import public_bootstrap
        import cloud_schema as schema
        real_guest_bundle = schema.guest_bundle
        def synthetic_private(path):
            if path == schema.STATE: return json.dumps({'export': {'status': 'PASS'}})
            if path == schema.infra.JOURNAL:
                return json.dumps({'dataMountIntent': {'uuid': '00000000-0000-4000-8000-000000000001'}, 'ownerCIDR': '192.0.2.1/32'})
            raise AssertionError('Unknown private bootstrap input')
        # This uses root's ACTUAL native entry builder, exact module set,
        # logical __file__ metadata, constructor and serve_preclaimed call.
        value = session()
        with public_bootstrap():
            with patch.object(schema, 'private_file', side_effect=synthetic_private): raw = real_guest_bundle(rehearsal=True)
            with patch.object(schema, 'guest_bundle', return_value=raw): prefix = bundle.bundle()
            names = ('p8_webqa_controller', 'p8_webqa_browser_bridge', 'p8_webqa_actions_guest', 'p8_webqa_operator_guest')
            modules = {name: (schema.REPO/'infra/oracle'/(name+'.py')).read_text() for name in names}
            program = pipe.guest_program(value.data, value.authority, value.migration, prefix, modules).decode()
            supplied = set(g.re.findall(r"types\.ModuleType\('([^']+)'\)", program)) | set(names)
            stdin, stdout = types.SimpleNamespace(buffer=io.BytesIO()), types.SimpleNamespace(buffer=io.BytesIO())
            namespace = {'__name__': 'p8_actual_entry_cold_fixture'}
            with patch.dict(sys.modules), patch.object(sys, 'stdin', stdin), patch.object(sys, 'stdout', stdout):
                for name in supplied: sys.modules.pop(name, None)
                with self.assertRaisesRegex(RuntimeError, 'BoundedBrowserFrameRequired'):
                    exec(compile(program, '<actual-owned-entry-cold>', 'exec'), namespace)
            self.assertFalse(namespace['_original_custody_attempted'])
            self.assertFalse(namespace['owned_session'].opened)
            self.assertIsNone(namespace['owned_session'].store)
            frames_out = [json.loads(line) for line in stdout.buffer.getvalue().splitlines()]
            self.assertEqual(frames_out, [{'version': 1, 'type': 'preclaim-ready', 'sourceSHA': SOURCE, 'slot': SLOT}])


if __name__ == '__main__': unittest.main()
