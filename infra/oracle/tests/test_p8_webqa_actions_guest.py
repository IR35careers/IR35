"""NEW actions-only fake focus. No process, socket, private HOME or credentials."""
import copy
import io
import ipaddress
import json
from pathlib import Path
import socket
import struct
import subprocess
import sys
import types
import unittest
from contextlib import ExitStack
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import p8_webqa_actions_guest as g
from immutable_artifacts import digest

SOURCE = 'd' * 40
SLOT = 'writable-qa-20261130t100000z-0123abcd'
ACCOUNT = '00000000-0000-4000-8000-000000000001'
APP = '00000000-0000-4000-8000-000000000002'
TASK = '00000000-0000-4000-8000-000000000003'
JOB = '00000000-0000-4000-8000-000000000004'


def actions():
    fixture = types.SimpleNamespace()
    runtime = g.GuardedQaRuntime.__new__(g.GuardedQaRuntime)
    runtime.fixture = fixture
    value = g.OwnedQaActions(fixture, runtime, lambda x: x, {'sourceSHA': SOURCE, 'slot': SLOT,
        'fixtureAnchor': {'sha256': 'a' * 64}})
    value.account_id = ACCOUNT
    value.marker = 'ir35-p8-webqa:' + SOURCE + ':' + SLOT
    value.record = lambda *args: None
    return value


def canonical(index=0):
    job_id = g.config.JOBS[index]
    outcome = 'submitted' if index == 0 else 'failed'
    failure = g.FAILURES[index]
    kick = {'kind': 'staging_web_mock_delivery', 'applicationId': APP, 'jobId': job_id,
        'deliveryVersion': 1, 'requestedAt': '2026-11-30T10:00:00.000Z'}
    receipt = {'mockOnly': True, 'state': outcome, 'provider': 'ISOLATED STAGING MOCK — NOT AN EMPLOYER',
        'receiptId': 'staging-mock-' + TASK + '-1', 'destination': 'https://mock-ats.invalid/' + g.config.SCENARIOS[index]}
    packet = {'id': APP, 'job_id': job_id, 'user_id': ACCOUNT, 'delivery_status': outcome,
        'failure_reason': failure, 'receipt': copy.deepcopy(receipt) if index == 0 else None}
    task = {'id': TASK, 'application_id': APP, 'user_id': ACCOUNT, 'attempts': 1,
        'status': 'completed' if index == 0 else 'failed', 'destination': receipt['destination']}
    submission = {'application_id': APP, 'user_id': ACCOUNT, 'status': 'succeeded' if index == 0 else 'failed',
        'error_code': failure, 'provider_name': receipt['provider'], 'receipt': receipt}
    ledger = {'application_id': APP, 'job_id': job_id, 'state': 'acknowledged', 'callback_failures': 0,
        'delivery_version': 1, 'kick': kick, 'worker_id': 'staging-web-mock-' + JOB,
        'assignment': {'applicationId': APP, 'taskId': TASK, 'attempt': 1, 'scenario': g.config.SCENARIOS[index]},
        'outcome': {'kind': 'staging_web_mock_result', 'applicationId': APP, 'taskId': TASK, 'attempt': 1,
            'outcome': outcome, 'failure': failure, 'mockReceiptConfirmed': index == 0}}
    job = {'id': JOB, 'name': g.QUEUE, 'state': 'completed', 'retry_count': 0,
        'data': copy.deepcopy(kick), 'started_on': '2026-11-30T10:00:01Z', 'completed_on': '2026-11-30T10:00:02Z'}
    return packet, task, submission, ledger, job


def queue_state(value):
    packet, task, submission, ledger, job = canonical()
    queue = {'name': g.QUEUE, 'policy': 'short', 'retry_limit': 0, 'expire_seconds': 120,
        'retention_seconds': 86400, 'deletion_seconds': 86400, 'heartbeat_seconds': 15,
        'dead_letter': None, 'partition': False, 'table_name': 'job_common'}
    return ({'queue': queue, 'marker': value.marker, 'jobs': [job], 'ledger': [ledger]},
        [{'packet': packet, 'tasks': [task], 'submissions': [submission]}])


def receipt():
    journeys = ('recovery', 'password-login', 'magic-link', 'job-search', 'job-page', 'save-job',
        'mock-apply', 'account', 'dashboard', 'sitemap', 'robots', 'llms')
    return {'sourceSHA': SOURCE, 'slot': SLOT, 'fixtureManifestSHA256': 'a' * 64,
        'journalSHA256': 'b' * 64, 'resultSHA256': 'c' * 64,
        'outcomes': [{'status': 'PASS', 'jobIdSHA256': digest(job.encode()),
            'deliveryStatus': 'submitted' if index == 0 else 'failed', 'failure': g.FAILURES[index],
            'visibleAfterReload': True, 'mockReceipts': 1 if index == 0 else 0, 'browserAttempts': 1,
            'employerPayloads': 0, 'realEmailMessages': 0} for index, job in enumerate(g.config.JOBS)],
        'cases': [{'name': name, 'status': 'PASS'} for name in journeys],
        'exitCode': 0, 'jobEmpty': True, 'closed': True}


class SafeFocus(unittest.TestCase):
    def setUp(self):
        self.no_native = ExitStack()
        for target in ('subprocess.run', 'subprocess.Popen', 'socket.create_connection', 'socket.socket'):
            self.no_native.enter_context(patch(target, side_effect=AssertionError('Native/network forbidden in NEW fake focus')))
        self.addCleanup(self.no_native.close)
        self.assertFalse((Path.home() / '.ir35').exists(), 'Focus must use fresh HOME')


class Focus(SafeFocus):
    def test_constructor_has_no_private_reads_or_native_calls(self):
        with patch.object(Path, 'read_bytes', side_effect=AssertionError('Private read')):
            value = actions()
        self.assertIs(value.rt.actions, value)
        self.assertIsNone(value.browser_receipt)

    def test_constructor_rejects_generic_runtime(self):
        with self.assertRaisesRegex(g.QaError, 'GuardedOwnedRuntimeRequired'):
            g.OwnedQaActions(object(), object(), None, {})

    def test_constructor_rejects_old_or_unbound_slot(self):
        value = actions()
        with self.assertRaisesRegex(g.QaError, 'NewOwnedQaSlotRequired'):
            g.OwnedQaActions(value.fixture, value.rt, None, {'sourceSHA': SOURCE, 'slot': 'old-slot'})

    def test_same_rejects_numeric_boolean_coercion(self):
        self.assertFalse(g.same({'a': [True]}, {'a': [1]}))
        self.assertFalse(g.same(1, 1.0))
        self.assertTrue(g.same({'a': [1, 'two']}, {'a': [1, 'two']}))

    def test_sql_literal_escapes_and_refuses_lines(self):
        self.assertEqual(g.literal("it's public"), "'it''s public'")
        for value in ('a\nb', 'a\rb', 'a\0b', None):
            with self.assertRaises(g.QaError): g.literal(value)

    def test_env_decoder_exact_and_values_not_in_errors(self):
        self.assertEqual(g.decoded_env(b"PUBLIC='a$b = []'\nEMPTY=''\n"), {'PUBLIC': 'a$b = []', 'EMPTY': ''})
        for raw in (b"A='secret'\nA='secret'\n", b'A=secret', b"A='secret", b"A='sec\nret'", b"A='s'junk"):
            with self.assertRaises(g.QaError) as error: g.decoded_env(raw)
            self.assertNotIn('secret', str(error.exception))

    def test_kick_exact_timestamp_and_types(self):
        kick = canonical()[3]['kick']
        self.assertIs(g.valid_kick(kick), kick)
        for key, bad in (('deliveryVersion', True), ('requestedAt', '2026-02-30T00:00:00.000Z'),
                         ('applicationId', 'not-uuid'), ('kind', 'employer')):
            value = copy.deepcopy(kick); value[key] = bad
            with self.assertRaises(g.QaError): g.valid_kick(value)
        with self.assertRaises(g.QaError): g.valid_kick({**kick, 'password': 'must-not-travel'})

    def test_seed_only_new_six_jobs_and_no_upsert_or_profiles(self):
        sql = g.seed_jobs_sql()
        self.assertIn('INSERT INTO public.jobs', sql)
        self.assertIn('already exist', sql)
        self.assertNotIn('ON CONFLICT', sql)
        self.assertNotIn('profiles', sql)
        self.assertNotIn('DELETE ', sql)
        for job in g.config.JOBS: self.assertIn(job, sql)
        for scenario in g.config.SCENARIOS: self.assertIn('https://mock-ats.invalid/' + scenario, sql)

    def test_baseline_excludes_only_owned_queue_not_original_data(self):
        sql = g.queue_baseline_sql()
        self.assertEqual(sql.count("WHERE name<>'" + g.QUEUE + "'"), 2)
        self.assertIn('pgboss.ir35_mock_application', sql)
        self.assertIn('pgboss.ir35_mock_schedule', sql)
        self.assertNotIn('DELETE', sql)

    def test_six_strict_canonical_outcomes(self):
        for index in range(6):
            value = g.terminal_proof(*canonical(index), index, ACCOUNT)
            self.assertEqual(value['status'], 'submitted' if index == 0 else 'failed')
            self.assertEqual(value['mockReceipts'], 1 if index == 0 else 0)
            self.assertTrue(value['queueAcknowledged'])

    def test_terminal_rejects_ready_retry_wrong_owner_and_employer(self):
        for at, key, bad in ((0, 'delivery_status', 'ready'), (0, 'user_id', APP), (1, 'attempts', True),
                (1, 'attempts', 2), (1, 'destination', 'https://real.invalid/apply'),
                (2, 'provider_name', 'real employer'), (3, 'state', 'outcome'), (4, 'retry_count', 1)):
            rows = canonical(); rows[at][key] = bad
            with self.assertRaisesRegex(g.QaError, 'NoReadyFallback'):
                g.terminal_proof(*rows, 0, ACCOUNT)

    def test_terminal_rejects_boolean_coercion_deep_in_assignment(self):
        rows = canonical(); rows[3]['assignment']['attempt'] = True
        with self.assertRaises(g.QaError): g.terminal_proof(*rows, 0, ACCOUNT)

    def test_terminal_allows_durable_callback_retransmission_not_browser_retry(self):
        rows = canonical(); rows[3]['callback_failures'] = 2
        self.assertEqual(g.terminal_proof(*rows, 0, ACCOUNT)['browserAttempts'], 1)

    def test_worker_barrier_precedes_original_start(self):
        value = actions(); calls = []
        value.wait_readiness = lambda **kwargs: calls.append(('ready', kwargs))
        with patch.object(g.OwnedRuntime, '_docker', side_effect=lambda *a, **k: calls.append(('docker', k))):
            value.rt._docker(['start', 'fixed-id'], mutation='start-worker')
        self.assertEqual(calls, [('ready', {'partial': True}), ('docker', {'mutation': 'start-worker'})])

    def test_worker_barrier_failure_blocks_api_call(self):
        value = actions(); value.wait_readiness = lambda **k: (_ for _ in ()).throw(g.QaError('ActualReadinessFailed'))
        with patch.object(g.OwnedRuntime, '_docker') as native:
            with self.assertRaisesRegex(g.QaError, 'ActualReadinessFailed'):
                value.rt._docker(['start', 'fixed-id'], mutation='start-worker')
            native.assert_not_called()

    def test_browser_receipt_strict_binding_and_one_use(self):
        value = actions(); original = receipt(); value.accept_browser_receipt(original)
        original['outcomes'][0]['visibleAfterReload'] = False
        self.assertTrue(value.browser_receipt['outcomes'][0]['visibleAfterReload'])
        with self.assertRaisesRegex(g.QaError, 'AlreadyBound'): value.accept_browser_receipt(receipt())

    def test_browser_receipt_refuses_fake_startup_or_incomplete_reload(self):
        for key, bad in (('sourceSHA', 'e' * 40), ('slot', 'old-slot'), ('exitCode', False),
                ('closed', False), ('jobEmpty', False), ('outcomes', []), ('cases', []),
                ('fixtureManifestSHA256', 'b' * 64)):
            row = receipt(); row[key] = bad
            with self.assertRaises(g.QaError): actions().accept_browser_receipt(row)
        row = receipt(); row['outcomes'][0]['browserAttempts'] = True
        with self.assertRaisesRegex(g.QaError, 'EveryActualBrowserReload'): actions().accept_browser_receipt(row)

    def test_lifecycle_cannot_relabel_started_or_six_packets_as_reload_pass(self):
        value = actions(); value.terminals = dict.fromkeys(g.config.JOBS); value.peak_active = 1
        with self.assertRaisesRegex(g.QaError, 'AllSixActualOutcomes'): value.lifecycle_proof()

    def test_owned_queue_scope_and_duplicates_fail_closed(self):
        value = actions(); state, packets = queue_state(value)
        self.assertEqual(set(value._owned_queue_rows(state, packets)), {APP})
        for mutate in (lambda s,p: s.update(marker='foreign'),
                lambda s,p: s['queue'].update(partition=True),
                lambda s,p: s['jobs'].append(copy.deepcopy(s['jobs'][0])),
                lambda s,p: s['ledger'][0].update(application_id=ACCOUNT),
                lambda s,p: p[0]['packet'].update(user_id=TASK)):
            state, packets = queue_state(value); mutate(state, packets)
            with self.assertRaises(g.QaError): value._owned_queue_rows(state, packets)

    def test_uncertain_setup_never_cleans_queue(self):
        value = actions(); value.rt.used = False; value.setup_used = True
        with self.assertRaisesRegex(g.QaError, 'KeepQueueAndLedger'): value.clean_queue()

    def test_cleanup_only_owned_exact_snapshot_and_consumed_before_write(self):
        value = actions(); value.rt.used = False; value.queue_owned = True
        state, packets = queue_state(value); sqls = []
        value._queue_state = lambda: state
        value._packet_rows = lambda: packets
        value._queue_unchanged = lambda: None
        def query(sql, **kwargs):
            if kwargs.get('write'):
                self.assertTrue(value.queue_cleaned); sqls.append(sql); return ''
            return json.dumps({'queues': 0, 'jobs': 0, 'ledger': False})
        value._query = query
        self.assertTrue(value.clean_queue()['ownedRowsAbsent'])
        sql = sqls[0]
        self.assertIn('LOCK TABLE pgboss.ir35_mock_web_delivery IN ACCESS EXCLUSIVE MODE', sql)
        self.assertIn('Owned rows changed', sql)
        self.assertIn('FOR UPDATE', sql)
        self.assertNotIn('CASCADE', sql)
        self.assertNotIn('DROP SCHEMA', sql)
        self.assertNotIn('ir35_mock_application;', sql)
        with self.assertRaisesRegex(g.QaError, 'NoReplay'): value.clean_queue()

    def test_cleanup_foreign_payload_never_mutates(self):
        value = actions(); value.rt.used = False; value.queue_owned = True
        state, packets = queue_state(value); state['jobs'][0]['data']['jobId'] = ACCOUNT
        value._queue_state = lambda: state; value._packet_rows = lambda: packets
        value._query = lambda *a, **k: self.fail('Foreign rows must never reach cleanup SQL')
        with self.assertRaises(g.QaError): value.clean_queue()
        self.assertFalse(value.queue_cleaned)

    def test_request_foreign_ip_never_opens_socket(self):
        value = actions(); value.rt.subnet = ipaddress.ip_network('172.30.0.0/24')
        value.owned = lambda n: {'Id': 'a' * 64, 'NetworkSettings': {'Networks': {g.config.NETWORK: {'IPAddress': '203.0.113.5'}}}}
        with self.assertRaisesRegex(g.QaError, 'OwnedPrivateIp'): value.request('worker', 'GET', '/health')

    def test_request_refuses_paths_headers_and_large_body(self):
        value = actions(); value.rt.subnet = ipaddress.ip_network('172.30.0.0/24')
        value.owned = lambda n: {'Id': 'a' * 64, 'NetworkSettings': {'Networks': {g.config.NETWORK: {'IPAddress': '172.30.0.20'}}}}
        for path in ('//foreign/health', '/health#x', '/health\r\nX: secret', '/a\\b'):
            with self.assertRaises(g.QaError): value.request('worker', 'GET', path)
        with self.assertRaises(g.QaError): value.request('worker', 'GET', '/health', headers={'X': 'a\nb'})
        with self.assertRaises(g.QaError): value.request('worker', 'POST', '/health', body={'x': 'a' * 32769})

    def test_request_returns_real_body_and_reobserves_same_destination(self):
        value = actions(); value.rt.subnet = ipaddress.ip_network('172.30.0.0/24'); checks = []
        row = {'Id': 'a' * 64, 'NetworkSettings': {'Networks': {g.config.NETWORK: {'IPAddress': '172.30.0.20'}}}}
        value.owned = lambda n: (checks.append(n) or copy.deepcopy(row))
        response = types.SimpleNamespace(status=503, read=lambda n: b'actual-upstream-failure', getheaders=lambda: [('X-Actual', 'yes')])
        connection = types.SimpleNamespace(request=lambda *a, **k: None, getresponse=lambda: response, close=lambda: checks.append('closed'))
        with patch.object(g.http.client, 'HTTPConnection', return_value=connection):
            self.assertEqual(value.request('worker', 'GET', '/health'), (503, {'x-actual': 'yes'}, b'actual-upstream-failure'))
        self.assertEqual(checks, ['worker', 'closed', 'worker'])

    def test_request_destination_change_is_hard_stop(self):
        value = actions(); value.rt.subnet = ipaddress.ip_network('172.30.0.0/24')
        row = lambda ident: {'Id': ident * 64, 'NetworkSettings': {'Networks': {g.config.NETWORK: {'IPAddress': '172.30.0.20'}}}}
        value.owned = unittest.mock.Mock(side_effect=[row('a'), row('b')])
        response = types.SimpleNamespace(status=200, read=lambda n: b'{}', getheaders=lambda: [])
        connection = types.SimpleNamespace(request=lambda *a, **k: None, getresponse=lambda: response, close=lambda: None)
        with patch.object(g.http.client, 'HTTPConnection', return_value=connection):
            with self.assertRaisesRegex(g.QaError, 'DestinationChanged'): value.request('worker', 'GET', '/health')

    def test_caddy_tls_failure_closes_raw_and_redacts_exception(self):
        value = actions(); value.rt.subnet = ipaddress.ip_network('172.30.0.0/24')
        value.owned = lambda n: {'Id': 'a' * 64, 'NetworkSettings': {'Networks': {g.config.NETWORK: {'IPAddress': '172.30.0.20'}}}}
        closed = []; raw = types.SimpleNamespace(close=lambda: closed.append(True))
        context = types.SimpleNamespace(wrap_socket=lambda *a, **k: (_ for _ in ()).throw(ValueError('never print token')))
        with patch.object(g.socket, 'create_connection', return_value=raw), patch.object(g.ssl, 'create_default_context', return_value=context):
            with self.assertRaises(g.QaError) as error: value.request('caddy', 'GET', '/health')
        self.assertEqual(closed, [True]); self.assertNotIn('token', str(error.exception))

    def test_readiness_requires_actual_source_and_dependencies(self):
        value = actions(); checks = dict.fromkeys(('database', 'auth', 'storage', 'realtime', 'worker'), 'ready')
        value.request = lambda *a, **k: (200, {}, json.dumps({'checks': checks, 'buildSHA': SOURCE, 'ok': True}).encode())
        self.assertTrue(value.wait_readiness()['ok'])
        checks['worker'] = 'not-ready'
        self.assertEqual(value.wait_readiness(partial=True)['checks']['worker'], 'not-ready')
        value.request = lambda *a, **k: (200, {}, json.dumps({'checks': checks, 'buildSHA': 'e' * 40, 'ok': True}).encode())
        with patch.object(g.time, 'monotonic', side_effect=[0, 91]):
            with self.assertRaisesRegex(g.QaError, 'ReadinessDeadline'): value.wait_readiness(partial=True)

    def test_actual_user_validation_precedes_cdc_and_never_service_role_substitutes(self):
        value = actions(); value.values = {'ANON_KEY': 'PUBLIC_FAKE_ANON'}; value.gate = 'f' * 64
        value.request = lambda *a, **k: (200, {}, json.dumps({'id': ACCOUNT, 'email': g.EMAIL,
            'aud': 'service_role', 'role': 'service_role'}).encode())
        with patch.object(g, 'CdcObserver') as observer:
            with self.assertRaisesRegex(g.QaError, 'ActualNamedGoTrue'): value.browser_begin_cdc('PUBLIC.FAKE.JWT')
            observer.assert_not_called()
        self.assertIsNone(value.cdc_token)

    def test_actual_user_rls_and_publication_all_precede_cdc_join(self):
        value = actions(); value.values = {'ANON_KEY': 'PUBLIC_FAKE_ANON'}; value.gate = 'f' * 64
        calls = []
        def request(service, method, path, **kwargs):
            calls.append(path)
            data = {'id': ACCOUNT, 'email': g.EMAIL, 'aud': 'authenticated', 'role': 'authenticated'} if path.endswith('/user') else [{'id': ACCOUNT}]
            return 200, {}, json.dumps(data).encode()
        value.request = request; value._query = lambda *a, **k: '1'
        with patch.object(g, 'CdcObserver') as observer:
            result = value.browser_begin_cdc('PUBLIC.FAKE.JWT')
            observer.return_value.start.assert_called_once()
        self.assertEqual(calls, ['/supabase/auth/v1/user', '/supabase/rest/v1/profiles?select=id'])
        self.assertEqual(result, {'subscribed': True, 'namedUserVerified': True, 'rlsRead': True, 'tokenPersisted': False})


class SetupFocus(SafeFocus):
    def harness(self, exists=False, exit_code=0):
        # Reuse public plan/recorded Docker shapes, not any old assertion or native fixture.
        import test_p8_webqa_runtime_guest as frames
        fixture, configuration, authority, plan, files, subjects = frames.frame()
        runtime = g.GuardedQaRuntime(fixture, configuration, authority)
        value = g.OwnedQaActions(fixture, runtime, lambda x: x, authority)
        value.source_sha = frames.SOURCE; value.slot = frames.SLOT
        docker = frames.FakeDocker(copy.deepcopy(plan), subjects)
        docker.images[fixture.images['worker']]['Id'] = fixture.images['worker']
        writes = []; order = []
        def prepare():
            order.append('prepared')
            runtime.plan = copy.deepcopy(plan); runtime.source_sha = frames.SOURCE; runtime.slot = frames.SLOT
            runtime.subnet = ipaddress.ip_network('172.30.0.0/24'); runtime.network_id = docker.network['Id']
        value._configuration = prepare
        value._original_queue = lambda: {'original-fixed': 'unchanged'}
        value._queue_unchanged = lambda: order.append('original-unchanged')
        value._query = lambda sql, **kwargs: (writes.append(sql) or '') if kwargs.get('write') else json.dumps({'queue': int(exists), 'ledger': exists})
        runtime._recheck_prepared = lambda: order.append('custody')
        runtime._queue_and_jobs = lambda: order.append('same-original-empty-queue-and-six-job-check')
        def run(arguments, **kwargs):
            command = arguments[len(frames.guest.DOCKER):]
            if command[0] == 'create':
                name = command[command.index('--name') + 1]
                docker.plan['services']['worker']['container_name'] = name
            result = docker(arguments, **kwargs)
            if command[0] == 'start':
                docker.rows[command[1]]['State'].update(Status='exited', Running=False, ExitCode=exit_code, Pid=0)
            return result
        stack = ExitStack()
        stack.enter_context(patch.object(subprocess, 'run', side_effect=run))
        stack.enter_context(patch.object(frames.guest, '_container_memory'))
        return value, docker, writes, order, stack

    def test_actual_setup_contract_one_create_start_exact_remove_and_seed(self):
        value, docker, writes, order, stack = self.harness()
        with stack:
            self.assertEqual(value.setup_queue_and_jobs(), {'status': 'PASS', 'jobsSeeded': 6, 'queueSeededOnce': True})
        self.assertTrue(value.setup_used); self.assertTrue(value.queue_owned); self.assertTrue(value.seeded)
        self.assertEqual([args[0] for args in docker.mutations], ['create', 'start', 'rm'])
        self.assertEqual(len(writes), 2)
        self.assertTrue(writes[0].startswith('COMMENT ON TABLE pgboss.ir35_mock_web_delivery'))
        self.assertIn('INSERT INTO public.jobs', writes[1])
        self.assertEqual(order[0], 'prepared')
        self.assertEqual(order[-1], 'same-original-empty-queue-and-six-job-check')
        self.assertEqual(len(docker.rows), 1)
        with self.assertRaisesRegex(g.QaError, 'AttemptConsumed'): value.setup_queue_and_jobs()

    def test_preexisting_queue_is_never_adopted_or_created_twice(self):
        value, docker, writes, order, stack = self.harness(exists=True)
        with stack:
            with self.assertRaisesRegex(g.QaError, 'NoAdoption'): value.setup_queue_and_jobs()
        self.assertEqual(docker.mutations, []); self.assertEqual(writes, [])

    def test_failed_setup_cleans_exact_container_but_keeps_uncertain_queue(self):
        value, docker, writes, order, stack = self.harness(exit_code=1)
        with stack:
            with self.assertRaisesRegex(g.QaError, 'OwnedQueueSetupFailed'): value.setup_queue_and_jobs()
        self.assertEqual([args[0] for args in docker.mutations], ['create', 'start', 'rm'])
        self.assertEqual(writes, [])
        self.assertFalse(value.queue_owned); self.assertFalse(value.seeded)
        with self.assertRaisesRegex(g.QaError, 'KeepQueueAndLedger'): value.clean_queue()


class BytesConnection:
    def __init__(self, body): self.body = bytearray(body); self.sent = []
    def recv(self, n):
        part = self.body[:n]; del self.body[:n]; return bytes(part)
    def sendall(self, body): self.sent.append(body)


class CdcFocus(SafeFocus):
    def observer(self):
        value = actions(); return g.CdcObserver(value, 'PUBLIC.FAKE.TEST')

    def event(self, observer, state='queued'):
        return {'topic': observer.topic, 'event': 'postgres_changes', 'payload': {'data': {
            'schema': 'public', 'table': 'application_packets', 'type': 'INSERT', 'errors': [],
            'record': {'id': APP, 'user_id': ACCOUNT, 'job_id': g.config.JOBS[0], 'delivery_status': state}}}}

    def test_actual_cdc_queued_running_terminal_not_broadcast(self):
        observer = self.observer(); observer.thread = types.SimpleNamespace(is_alive=lambda: True)
        observer.accept({'topic': observer.topic, 'event': 'broadcast', 'payload': {'event': 'fake-pass'}})
        self.assertEqual(observer.records(), [])
        for state in ('queued', 'submitting', 'submitted'): observer.accept(self.event(observer, state))
        observer.require_terminal(APP, g.config.JOBS[0], 'submitted')
        self.assertEqual(set(observer.records()[0]), {'id', 'job_id', 'delivery_status'})

    def test_cdc_cross_owner_wrong_schema_delete_fails(self):
        for key, bad in (('user_id', TASK), ('job_id', ACCOUNT), ('delivery_status', 'ready')):
            observer = self.observer(); event = self.event(observer); event['payload']['data']['record'][key] = bad
            with self.assertRaisesRegex(g.QaError, 'HardStop'): observer.accept(event)
        for key, bad in (('schema', 'auth'), ('type', 'DELETE'), ('errors', ['secret-never-log'])):
            observer = self.observer(); event = self.event(observer); event['payload']['data'][key] = bad
            with self.assertRaises(g.QaError) as error: observer.accept(event)
            self.assertNotIn('secret', str(error.exception))

    def test_terminal_requires_actual_three_states(self):
        observer = self.observer(); observer.thread = types.SimpleNamespace(is_alive=lambda: True)
        observer.accept(self.event(observer, 'submitted'))
        with self.assertRaisesRegex(g.QaError, 'ActualQueuedSubmitting'): observer.require_terminal(APP, g.config.JOBS[0], 'submitted')

    def test_reconnected_history_remains_prior_not_new_write(self):
        observer = self.observer(); observer.thread = types.SimpleNamespace(is_alive=lambda: True)
        observer.history = [self.event(observer, state)['payload']['data']['record'] for state in ('queued', 'submitting', 'submitted')]
        observer.require_terminal(APP, g.config.JOBS[0], 'submitted')
        self.assertEqual(observer.events, [])

    def test_frame_fragmentation_ping_and_masked_client_pong(self):
        connection = BytesConnection(b'\x01\x03{"a' + b'\x89\x01x' + b'\x80\x04":1}')
        self.assertEqual(g._receive_message(connection), {'a': 1})
        self.assertEqual(connection.sent[0][0], 0x8a)
        self.assertEqual(connection.sent[0][1], 0x81)

    def test_frame_closed_masked_binary_and_oversize_rejected(self):
        for body in (b'\x88\x00', b'\x81\x80', b'\x82\x00', b'\x81\x7f' + struct.pack('!Q', g.MAX_BODY + 1)):
            with self.assertRaises(g.QaError): g._receive_message(BytesConnection(body))

    def test_partial_header_timeout_keeps_bytes(self):
        chunks = [b'\x81', socket.timeout(), b'\x02', b'{}']
        def recv(n):
            row = chunks.pop(0)
            if isinstance(row, Exception): raise row
            return row
        self.assertEqual(g._receive_message(types.SimpleNamespace(recv=recv)), {})

    def test_cdc_close_zeroes_ram_token_even_without_socket(self):
        observer = self.observer(); observer.close()
        self.assertIsNone(observer.token)
        self.assertTrue(observer.stop.is_set())


class ForwarderFocus(SafeFocus):
    def fake_listener(self, value, public=False, upstream_failure=False):
        calls = []; handlers = []
        class Server:
            def __init__(self, address, handler):
                calls.append(('bind', address)); self.server_address = ('0.0.0.0' if public else '127.0.0.1', 12345)
                handlers.append(handler)
            def serve_forever(self): self.fail_if_called = True
            def shutdown(self): calls.append('shutdown')
            def server_close(self): calls.append('closed')
        class Thread:
            def __init__(self, **kwargs): calls.append(('thread', kwargs['name']))
            def start(self): calls.append('started')
            def join(self, timeout): calls.append(('joined', timeout))
            def is_alive(self): return False
        def request(*args):
            calls.append(('upstream', args))
            if upstream_failure: raise g.QaError('ActualOwnedFailure')
            return 503, {'content-type': 'application/json'}, b'{"actual":"not-ready"}'
        value.request = request
        return Server, Thread, calls, handlers

    def handler_request(self, handler_type, path):
        handler = handler_type.__new__(handler_type); handler.path = path; handler.wfile = io.BytesIO(); result = []
        handler.send_response = lambda code: result.append(code)
        handler.send_header = lambda *args: None
        handler.end_headers = lambda: None
        handler.do_GET()
        return result, handler.wfile.getvalue()

    def test_loopback_only_actual_status_body_exact_path_and_cleanup(self):
        value = actions(); server, thread, calls, handlers = self.fake_listener(value)
        with patch.object(g, 'HTTPServer', server), patch.object(g.threading, 'Thread', thread):
            with value.loopback_health() as port:
                self.assertEqual(port, 12345)
                self.assertEqual(self.handler_request(handlers[0], '/health'), ([503], b'{"actual":"not-ready"}'))
                self.assertEqual(self.handler_request(handlers[0], '/health?bypass=1'), ([404], b''))
                self.assertNotIn('do_POST', handlers[0].__dict__)
        self.assertEqual(calls[0], ('bind', ('127.0.0.1', 0)))
        self.assertEqual(calls[-3:], ['shutdown', 'closed', ('joined', 5)])

    def test_loopback_public_bind_rejected_before_thread(self):
        value = actions(); server, thread, calls, handlers = self.fake_listener(value, public=True)
        with patch.object(g, 'HTTPServer', server), patch.object(g.threading, 'Thread', thread):
            with self.assertRaisesRegex(g.QaError, 'LoopbackOnly'):
                with value.loopback_health(): self.fail('Must not yield public port')
        self.assertEqual(calls, [('bind', ('127.0.0.1', 0)), 'closed'])

    def test_loopback_upstream_failure_not_canned_success_and_owner_failure_closes(self):
        value = actions(); server, thread, calls, handlers = self.fake_listener(value, upstream_failure=True)
        with patch.object(g, 'HTTPServer', server), patch.object(g.threading, 'Thread', thread):
            with self.assertRaisesRegex(RuntimeError, 'operator-failure'):
                with value.loopback_health():
                    self.assertEqual(self.handler_request(handlers[0], '/health'), ([502], b''))
                    raise RuntimeError('operator-failure')
        self.assertEqual(calls[-3:], ['shutdown', 'closed', ('joined', 5)])

    def test_loopback_failed_thread_start_still_closes_listener(self):
        value = actions(); server, thread, calls, handlers = self.fake_listener(value)
        class BrokenThread(thread):
            def start(self): raise RuntimeError('thread-start-failure')
        with patch.object(g, 'HTTPServer', server), patch.object(g.threading, 'Thread', BrokenThread):
            with self.assertRaisesRegex(RuntimeError, 'thread-start-failure'):
                with value.loopback_health(): self.fail('Unstarted listener')
        self.assertEqual(calls[-1], 'closed')


class HeartbeatFocus(SafeFocus):
    def harness(self, active=(1, 0), mutate=None):
        value = actions(); clock = types.SimpleNamespace(now=0)
        queries, records = [], []
        state = {'jobs': [{'fixed': 'owned'}], 'ledger': [{'fixed': 'owned'}]}
        count = 0
        def query(sql, **kwargs):
            nonlocal count
            self.assertTrue(sql.startswith('SELECT')); self.assertNotIn('write', kwargs)
            self.assertIn("interval '45 seconds'", sql); queries.append(sql)
            row = {'worker': 'staging-web-mock-' + JOB, 'version': SOURCE,
                'active': active[min(count, len(active)-1)], 'concurrency': 1, 'fresh': True}
            count += 1
            rows = [row]
            if mutate is not None: mutate(rows)
            return json.dumps(rows)
        value._query = query; value._worker_health = Mock(return_value={'active': 0})
        value._queue_state = Mock(side_effect=lambda: copy.deepcopy(state))
        value._queue_unchanged = Mock(); value.record = lambda op,result: records.append((op,result))
        def sleep(seconds): clock.now += seconds
        stack = ExitStack()
        stack.enter_context(patch.object(g.time, 'monotonic', side_effect=lambda: clock.now))
        stack.enter_context(patch.object(g.time, 'sleep', side_effect=sleep))
        return value, state, clock, queries, records, stack

    def test_fresh_active_sample_then_persisted_idle_passes_readonly(self):
        value, state, clock, queries, records, stack = self.harness()
        with stack: result = value._observe_idle_heartbeat(state)
        self.assertEqual(result[0]['active'], 0); self.assertEqual(clock.now, 1)
        self.assertEqual(len(queries), 2); self.assertEqual(value._worker_health.call_count, 2)
        self.assertEqual(records[0][1]['samples'], 2); self.assertEqual(records[0][1]['newPublications'], 0)

    def test_stale_identity_concurrency_and_count_mismatches_fail_immediately(self):
        for mutate in (lambda rows: rows[0].update(fresh=False), lambda rows: rows[0].update(version='e'*40),
                lambda rows: rows[0].update(worker='foreign'), lambda rows: rows[0].update(concurrency=2),
                lambda rows: rows[0].update(active=True), lambda rows: rows.append(copy.deepcopy(rows[0]))):
            value, state, clock, queries, records, stack = self.harness(mutate=mutate)
            with stack:
                with self.assertRaisesRegex(g.QaError, 'IdentityFreshnessMismatch'): value._observe_idle_heartbeat(state)
            self.assertEqual(clock.now, 0); self.assertEqual(len(queries), 1)
            value._worker_health.assert_not_called(); self.assertEqual(records, [])

    def test_stays_active_hits_same_90s_budget_no_forced_publication(self):
        value, state, clock, queries, records, stack = self.harness(active=(1,))
        with stack:
            with self.assertRaisesRegex(g.QaError, 'IdleObservationDeadline_NoPublication'): value._observe_idle_heartbeat(state)
        self.assertEqual(clock.now, 90); self.assertEqual(len(queries), 91)
        self.assertEqual(records, [])

    def test_live_busy_or_queue_drift_stops_not_a_sampling_retry(self):
        value, state, clock, queries, records, stack = self.harness()
        value._worker_health.return_value = {'active': 1}
        with stack:
            with self.assertRaisesRegex(g.QaError, 'ActualWorkerMustBeIdle'): value._observe_idle_heartbeat(state)
        self.assertEqual(clock.now, 0)
        value, state, clock, queries, records, stack = self.harness()
        value._queue_state.side_effect = None; value._queue_state.return_value = {'jobs': [], 'ledger': []}
        with stack:
            with self.assertRaisesRegex(g.QaError, 'QueueChangedDuringHeartbeat'): value._observe_idle_heartbeat(state)
        self.assertEqual(clock.now, 0); self.assertEqual(records, [])


class ContainmentFocus(SafeFocus):
    def proof(self):
        summary = {'status': 'PASS', 'tablesEach': 62, 'orderedMD5Each': True, 'sequencesEach': 2,
            'appRolePrivilegesEach': 552, 'approvedSchemaExceptionsEach': 3, 'storageObjectsEach': 73,
            'storageSHA256Match': True, 'approvedP6RolesEach': 2, 'baseline552Unchanged': True}
        return {'status': 'PASS', 'containment': summary, 'freshReadOnlyHBAProof': {'status': 'PASS', 'checks': 112},
            'pristine': {'passwordHashBytesCoveredByWholeTableFingerprints': True},
            'P5Fixture': {'passwordHashBytesCoveredByWholeTableFingerprints': True}}

    def test_original_full_verifier_is_called_without_extra_db_filter(self):
        import p6_restart_diagnosis_guest as original
        calls = []; proof = self.proof()
        runtime = {'run': lambda args: (calls.append(args) or '')}
        gate = g.OriginalContainment({'public-fixture': True}, runtime)
        with patch.object(original, 'containment', return_value=proof) as verifier:
            before = gate.run(); after = gate.run()
            self.assertEqual(verifier.call_args_list, [unittest.mock.call(gate.data, runtime), unittest.mock.call(gate.data, runtime)])
        self.assertEqual(before, after)
        self.assertEqual(before['hbaActualLoginChecks'], 112)
        self.assertEqual(before['appRolePrivilegesEach'], 552)
        self.assertTrue(all('container' in args for args in calls))

    def test_original_any_table_privilege_storage_auth_or_hba_mismatch_stops(self):
        import p6_restart_diagnosis_guest as original
        for path, bad in ((('containment', 'tablesEach'), 61), (('containment', 'appRolePrivilegesEach'), 551),
                (('containment', 'storageObjectsEach'), 72), (('containment', 'storageSHA256Match'), False),
                (('containment', 'approvedSchemaExceptionsEach'), 4), (('freshReadOnlyHBAProof', 'checks'), 120),
                (('pristine', 'passwordHashBytesCoveredByWholeTableFingerprints'), False)):
            proof = self.proof(); proof[path[0]][path[1]] = bad
            with patch.object(original, 'containment', return_value=proof):
                with self.assertRaisesRegex(g.QaError, 'OriginalFullContainmentMismatch'):
                    g.OriginalContainment({}, {'run': lambda a: self.fail('Cannot inspect after mismatch')}).run()

    def test_original_container_added_after_cleanup_is_not_filtered(self):
        import p6_restart_diagnosis_guest as original
        identifier = 'f' * 64
        row = {'Id': identifier, 'Image': 'sha256:' + 'b' * 64, 'Name': '/unexpected-owned-leftover',
            'RestartCount': 0, 'Config': {}, 'HostConfig': {}, 'NetworkSettings': {},
            'State': {'Status': 'exited', 'Running': False, 'Paused': False, 'ExitCode': 0, 'StartedAt': ''}}
        calls = 0
        def run(args):
            nonlocal calls
            calls += 1
            if calls == 1: return ''
            return identifier if args[1] == 'container' else json.dumps([row])
        gate = g.OriginalContainment({}, {'run': run})
        with patch.object(original, 'containment', return_value=self.proof()):
            gate.run()
            with self.assertRaisesRegex(g.QaError, 'OriginalRuntimeIdentityChanged'): gate.run()


if __name__ == '__main__': unittest.main()
