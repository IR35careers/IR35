"""Concrete actions for ONE owned disposable QA fixture; never a native CLI.

Construction/import does no I/O. The operator must first verify fresh authority,
source images and original containment. Secrets and Realtime frames stay in RAM;
only fixed facts/counts/digests enter the existing write-once private store.
These operations do not enable a real runner or mutate an original app/queue.
"""
import base64
import copy
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
from html import unescape
import http.client
from http.server import BaseHTTPRequestHandler, HTTPServer
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import stat
import struct
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit

from immutable_artifacts import digest
import p7_auth_profile
from p7_auth_rehearsal_guest import matching_tokens, link_metadata
from p4_mail_probe import Anchors, EMAIL
from p8_upgrade_guest import clone_denials
from p8_webqa_controller import QaError
import p8_webqa_config as config
import p8_webqa_edge as edge
import p8_webqa_realtime as realtime
from p8_webqa_runtime_guest import (OwnedRuntime, ORDER, ROOT, _read_fixed, _json,
                                     _memory, create_arguments)
from sdk_gate_observation import Observer, sdk_cases

QUEUE = 'ir35-staging-web-mock-apply'
LEDGER = 'pgboss.ir35_mock_web_delivery'
FAILURES = (None, 'mock_ats_http_500', 'mock_ats_timeout', 'mock_unknown_outcome',
            'mock_captcha_required', 'mock_input_required')
UUID = re.compile('[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}')
PORTS = {'web': 3000, 'worker': 8787, 'kong': 8000, 'smtp': 8025, 'caddy': 8443}
MAX_BODY = 2 * 1024 * 1024


def literal(value):
    if type(value) is not str or any(c in value for c in '\0\r\n'):
        raise QaError('FixedOwnedSqlLiteralRequired')
    return "'" + value.replace("'", "''") + "'"


def uuid(value):
    if type(value) is not str or not UUID.fullmatch(value):
        raise QaError('OwnedQaUuidRequired')
    return value


def same(actual, expected):
    """JSON equality with no bool/int or int/float coercion at a boundary."""
    if type(actual) is not type(expected): return False
    if type(expected) is dict:
        return actual.keys() == expected.keys() and all(same(actual[key], value) for key, value in expected.items())
    if type(expected) is list:
        return len(actual) == len(expected) and all(same(a, b) for a, b in zip(actual, expected))
    return actual == expected


def valid_kick(value):
    if (type(value) is not dict or set(value) != {'kind', 'applicationId', 'jobId', 'deliveryVersion', 'requestedAt'}
            or value.get('kind') != 'staging_web_mock_delivery' or type(value.get('deliveryVersion')) is not int
            or value['deliveryVersion'] <= 0 or type(value.get('requestedAt')) is not str
            or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z', value['requestedAt'])):
        raise QaError('ExactOpaqueMockKickRequired')
    uuid(value.get('applicationId')); uuid(value.get('jobId'))
    try: datetime.fromisoformat(value['requestedAt'].replace('Z', '+00:00'))
    except ValueError: raise QaError('ValidOpaqueKickTimestampRequired') from None
    return value


def decoded_env(body):
    result = {}
    try:
        for line in body.decode('utf8').splitlines():
            match = re.fullmatch("([A-Z][A-Z0-9_]*)='([^'\\r\\n]*)'", line)
            if not match or match[1] in result:
                raise ValueError()
            result[match[1]] = match[2]
    except Exception:
        raise QaError('OwnedPrivateEnvironmentEncodingRequired') from None
    return result


def seed_jobs_sql():
    """Only six new IDs in the owned clone. No UPSERT/profile/readiness bypass."""
    values = []
    for index, job in enumerate(config.JOBS):
        values.append('(' + ','.join(map(literal, (job, 'IR35 isolated mock contract ' + str(index + 1),
            'ISOLATED STAGING MOCK — NOT AN EMPLOYER', 'Owned QA fixture. No employer is contacted.',
            'London', 'remote', 'outside', 'high', 'daily', 'high',
            'https://mock-ats.invalid/' + config.SCENARIOS[index], 'mock-ats.invalid', job))) + ')')
    ids = ','.join(literal(job) + '::uuid' for job in config.JOBS)
    return ("DO $owned$ BEGIN IF EXISTS(SELECT 1 FROM public.jobs WHERE id IN (" + ids + ")) THEN "
        "RAISE EXCEPTION 'Owned mock IDs already exist'; END IF; END $owned$;\n"
        'INSERT INTO public.jobs(id,title,company_name,description,location,remote_type,ir35_status,'
        'ir35_confidence,rate_type,rate_confidence,apply_url,source_domain,source_identifier) VALUES\n'
        + ',\n'.join(values) + ';')


def queue_baseline_sql():
    """The only exclusion is the separately owned queue; its absence is checked first.

    Original heartbeat timestamps are deliberately not included. They are real
    idle health traffic, not original job/application processing.
    """
    def fingerprint(table, condition='', order='id'):
        return "(SELECT md5(coalesce(string_agg(to_jsonb(x)::text,'' ORDER BY " + order + "),'')) FROM " + table + ' x ' + condition + ')'
    return 'SELECT jsonb_build_object(' + ','.join((
        "'queues'," + fingerprint('pgboss.queue', 'WHERE name<>' + literal(QUEUE), 'name'),
        "'jobs'," + fingerprint('pgboss.job', 'WHERE name<>' + literal(QUEUE), 'name,id'),
        "'applications'," + fingerprint('pgboss.ir35_mock_application'),
        "'schedules'," + fingerprint('pgboss.ir35_mock_schedule'))) + ');'


def terminal_proof(packet, task, submission, ledger, job, index, account_id):
    """Pure strict projection of independently read canonical + durable records."""
    try:
        wanted_job = config.JOBS[index]
        app = uuid(packet['id']); task_id = uuid(task['id'])
        outcome = 'submitted' if index == 0 else 'failed'
        failure = FAILURES[index]
        kick = ledger['kick']; assignment = ledger['assignment']; result = ledger['outcome']
        valid_kick(kick)
        if (packet['job_id'] != wanted_job or packet['user_id'] != account_id
                or packet['delivery_status'] != outcome or packet['failure_reason'] != failure
                or task['application_id'] != app or task['user_id'] != account_id
                or type(task['attempts']) is not int or task['attempts'] != 1 or task['status'] != ('completed' if index == 0 else 'failed')
                or task['destination'] != 'https://mock-ats.invalid/' + config.SCENARIOS[index]
                or submission['application_id'] != app or submission['user_id'] != account_id
                or submission['status'] != ('succeeded' if index == 0 else 'failed')
                or submission['error_code'] != failure
                or submission['provider_name'] != 'ISOLATED STAGING MOCK — NOT AN EMPLOYER'
                or ledger['application_id'] != app or ledger['job_id'] != wanted_job
                or ledger['state'] != 'acknowledged' or type(ledger['callback_failures']) is not int or ledger['callback_failures'] < 0
                or set(kick) != {'kind', 'applicationId', 'jobId', 'deliveryVersion', 'requestedAt'}
                or kick['kind'] != 'staging_web_mock_delivery' or kick['applicationId'] != app
                or kick['jobId'] != wanted_job or type(kick['deliveryVersion']) is not int
                or type(ledger['delivery_version']) is not int or kick['deliveryVersion'] != ledger['delivery_version'] or kick['deliveryVersion'] <= 0
                or not same(assignment, {'applicationId': app, 'taskId': task_id, 'attempt': 1, 'scenario': config.SCENARIOS[index]})
                or not same(result, {'kind': 'staging_web_mock_result', 'applicationId': app, 'taskId': task_id,
                    'attempt': 1, 'outcome': outcome, 'failure': failure, 'mockReceiptConfirmed': index == 0})
                or job['name'] != QUEUE or job['state'] != 'completed' or type(job['retry_count']) is not int or job['retry_count'] != 0
                or not same(job['data'], kick) or not job['started_on'] or not job['completed_on']):
            raise ValueError()
        uuid(job['id'])
        receipt = submission['receipt']
        if (receipt.get('mockOnly') is not True or receipt.get('state') != outcome
                or receipt.get('provider') != 'ISOLATED STAGING MOCK — NOT AN EMPLOYER'
                or receipt.get('receiptId') != 'staging-mock-' + task_id + '-1'
                or receipt.get('destination') != task['destination']):
            raise ValueError()
        if index == 0 and packet.get('receipt') != receipt:
            raise ValueError()
    except (KeyError, TypeError, ValueError, IndexError):
        raise QaError('ExactCanonicalQueueOutcomeRequired_NoReadyFallback') from None
    return {'jobId': wanted_job, 'applicationId': app, 'status': outcome, 'failure': failure,
            'mockReceipts': 1 if index == 0 else 0, 'browserAttempts': 1,
            'realEmailMessages': 0, 'employerPayloads': 0, 'queueAcknowledged': True}


class GuardedQaRuntime(OwnedRuntime):
    """Preserve all existing runtime guards, add an upstream readiness barrier."""
    actions = None

    def _docker(self, args, mutation=None):
        if mutation == 'start-worker':
            if self.actions is None:
                raise QaError('ConcreteOwnedReadinessBarrierRequired')
            self.actions.wait_readiness(partial=True)
        return super()._docker(args, mutation=mutation)


class OwnedQaActions:
    def __init__(self, fixture, owned_runtime, stage_factory, authority):
        if not isinstance(owned_runtime, GuardedQaRuntime) or owned_runtime.fixture is not fixture:
            raise QaError('GuardedOwnedRuntimeRequired')
        self.fixture, self.rt, self.stages, self.authority = fixture, owned_runtime, stage_factory, authority
        self.source_sha = config.source_sha(authority.get('sourceSHA'))
        self.slot = authority.get('slot', '')
        if not re.fullmatch('writable-qa-[0-9]{8}t[0-9]{6}z-[a-f0-9]{8}', self.slot):
            raise QaError('NewOwnedQaSlotRequired')
        self.rt.actions = self
        self.setup_used = False; self.seeded = False; self.started = False
        self.queue_owned = False; self.queue_cleaned = False; self.setup_id = None
        self.original_queue = None; self.terminals = {}; self.queue_jobs = {}; self.sink_seen = set()
        self.mail_seen_at = None; self.magic_requested = False; self.restart_used = False
        self.peak_active = 0; self.cdc = None; self.cdc_token = None; self.cdc_history = []
        self._public_record_number = 0
        self.container_baseline = None; self.setup_guard = None
        self.browser_receipt = None

    def record(self, operation, value):
        self._public_record_number += 1
        stage = self.stages(operation)
        self.fixture.store.put(stage, 'action-' + str(self._public_record_number) + '.json', _json(value))

    def _query(self, sql, *, queue=False, write=False):
        self._clone()
        return self.fixture.recovery.query(sql, 'postgres' if queue else self.fixture.target, readonly=not write)

    def _clone(self):
        fixture = self.fixture
        if (not fixture.database_intent or not fixture.upgrade_verified or not fixture.before
                or fixture.source_sha != self.source_sha or fixture.recovery.database != fixture.target
                or fixture.target != config.database_name(fixture.pristine)):
            raise QaError('VerifiedOwnedUpgradedCloneRequired')
        row = fixture.recovery.query("SELECT coalesce(shobj_description(oid,'pg_database'),'') FROM pg_database WHERE datname="
                                     + literal(fixture.target) + ';', 'postgres').strip()
        if row != fixture.annotation:
            raise QaError('OwnedCloneAnnotationMismatch')

    def _configuration(self):
        self._clone()
        rt = self.rt; conf = rt.configuration
        if (conf.get('status') != 'PASS' or conf.get('realtimeConfigured') is not True
                or conf.get('publicPorts') != 0 or conf.get('servicesStarted') != 0):
            raise QaError('CompleteUnstartedPrivateFixtureRequired')
        rt.source_sha = self.source_sha; rt.slot = self.slot
        rt._verify_images()
        net, rt.subnet, gateway = rt._network(); rt.network_id = net['Id']
        plan = config.compose(self.fixture.images, self.fixture.data['p4']['pins'], expected_source_sha=self.source_sha)
        plan = edge.add_to_compose(realtime.add_to_compose(plan, self.fixture.data['p4']['pins']['realtime']),
                                   self.fixture.data['p4']['pins']['caddy'])
        body = _read_fixed(ROOT / 'p8-webqa01-compose.json', 0, 0o644, conf['composeSHA256'])
        if json.loads(body) != plan or set(plan['services']) != set(ORDER):
            raise QaError('ExactOwnedServicePlanRequired')
        rt.plan = plan
        rt.prepared_files = {str(ROOT / 'p8-webqa01-compose.json'): (0, 0o644, digest(body))}
        files = {}
        for item in conf['environmentFiles']:
            path = str(ROOT / item['name'])
            if path in files or not item['name'].startswith('.env.p8-webqa01-'):
                raise QaError('ExactNewFixtureEnvironmentInventoryRequired')
            files[path] = _read_fixed(Path(path), 1002, 0o600, item['sha256'])
            rt.prepared_files[path] = (1002, 0o600, item['sha256'])
        rt._env_policy(files); rt._mount_custody()
        launcher = _read_fixed(ROOT / 'bin/env-exec', 0, 0o755, maximum=1024 * 1024)
        rt.prepared_files[str(ROOT / 'bin/env-exec')] = (0, 0o755, digest(launcher))
        if files[str(ROOT / '.env.p8-webqa01-caddyfile')] != edge.caddyfile(str(gateway)).encode():
            raise QaError('ExactPrivateCaddySourceRequired')
        ids = json.loads(self._query("SELECT coalesce(jsonb_agg(id::text),'[]') FROM auth.users WHERE email=" + literal(EMAIL) + ';'))
        if len(ids) != 1: raise QaError('ExactlyOneNamedCloneAccountRequired')
        self.account_id = uuid(ids[0])
        denial = clone_denials(self.fixture.recovery, self.fixture.target)
        if denial.get('status') != 'PASS' or denial.get('deniedLogins') != 8:
            raise QaError('ActualEightCloneQueueRoleDenialsRequired')
        self.values = self.fixture.runtime['read_env']()
        self.gate = decoded_env(files[str(ROOT / '.env.p8-webqa01-caddy')])['STAGING_GATE_TOKEN']
        if (not re.fullmatch('[a-f0-9]{64}', self.gate)
                or not re.fullmatch('[a-f0-9]{48}', self.values.get('STAGING_BASIC_PASSWORD', ''))):
            raise QaError('ExistingStagingGateCustodyRequired')
        self.basic = 'Basic ' + base64.b64encode(('ir35:' + self.values['STAGING_BASIC_PASSWORD']).encode()).decode()
        self.data_identity = (ROOT / 'data/p8-webqa01').stat()

    def _original_queue(self):
        return json.loads(self._query(queue_baseline_sql(), queue=True))

    def _queue_unchanged(self):
        if self.original_queue is None or self._original_queue() != self.original_queue:
            raise QaError('OriginalQueueLedgerChanged_HardStop')

    def setup_queue_and_jobs(self):
        if self.setup_used:
            raise QaError('OwnedSetupAttemptConsumed_NoReplay')
        self._configuration()
        absent = json.loads(self._query("SELECT jsonb_build_object('queue',(SELECT count(*) FROM pgboss.queue WHERE name="
            + literal(QUEUE) + "),'ledger',to_regclass('" + LEDGER + "') IS NOT NULL);", queue=True))
        if absent != {'queue': 0, 'ledger': False}:
            raise QaError('OwnedQueueOrLedgerAlreadyExists_NoAdoption')
        self.original_queue = self._original_queue()
        self.setup_used = True
        rt = self.rt; rt.stage = self.stages('queue-setup')
        before = rt._containers(); baseline = rt._original(before)
        self.container_baseline = baseline
        name = config.PROJECT + '-setup-' + self.slot[-8:]
        if any(row['Name'] == '/' + name for row in before.values()):
            raise QaError('SetupContainerAlreadyExists_NoReplay')
        plan = rt.plan['services']['worker'].copy()
        plan['command'] = ['node', '--import', 'tsx', 'services/application-worker/mock-web-main.ts', '--setup']
        args = create_arguments('worker', plan, self.source_sha, self.slot)
        args[args.index('--name') + 1] = name
        # No alias that could shadow the actual fixture worker during setup.
        args[args.index('--network-alias') + 1] = name
        image_rows = rt._json_docker(['image', 'inspect', self.fixture.images['worker']])
        if (len(image_rows) != 1 or image_rows[0].get('Id') != self.fixture.images['worker']
                or image_rows[0].get('Architecture') != 'arm64' or image_rows[0].get('Os') != 'linux'):
            raise QaError('ExactLocalArmSetupImageRequired')
        self.setup_guard = copy.copy(rt)
        self.setup_guard.plan = copy.deepcopy(rt.plan)
        self.setup_guard.plan['services']['worker'] = plan | {'container_name': name}
        self.setup_guard.baseline = baseline
        self.setup_guard.image_ids = {'worker': image_rows[0]['Id']}
        self.setup_guard.image_defaults = {'worker': image_rows[0]['Config']}
        rt._recheck_prepared()
        try:
            raw = rt._docker(args, mutation='owned-queue-setup-create').decode().strip()
            if not re.fullmatch('[a-f0-9]{64}', raw) or raw in before:
                raise QaError('ExactNewSetupContainerReceiptRequired')
            self.setup_id = raw
            self._setup_identity(name)
            rt._recheck_prepared()
            rt._docker(['start', raw], mutation='owned-queue-setup-start')
            deadline = time.monotonic() + 90
            while True:
                row = self._setup_identity(name)
                if row['State']['Running'] is False:
                    if row['State']['ExitCode'] != 0:
                        raise QaError('OwnedQueueSetupFailed_NoRetry')
                    break
                if time.monotonic() >= deadline:
                    raise QaError('OwnedQueueSetupDeadline_NoRetry')
                time.sleep(1)
            # Scope marker is added only after the pinned setup has succeeded.
            self.marker = 'ir35-p8-webqa:' + self.source_sha + ':' + self.slot
            self._query('COMMENT ON TABLE ' + LEDGER + ' IS ' + literal(self.marker) + ';', queue=True, write=True)
            self.queue_owned = True
        finally:
            if self.setup_id is not None:
                row = self._setup_identity(name)
                if row['State']['Running']:
                    rt._docker(['stop', '--time', '30', self.setup_id], mutation='owned-queue-setup-stop')
                row = self._setup_identity(name)
                if row['State']['Running'] is not False:
                    raise QaError('SetupStopUnconfirmed_NoRemoval')
                rt._docker(['rm', self.setup_id], mutation='owned-queue-setup-remove')
                if rt._original(rt._containers()) != baseline:
                    raise QaError('SetupCleanupOriginalContainerMismatch_HardStop')
        self._queue_unchanged()
        self._query(seed_jobs_sql(), write=True)
        self.seeded = True
        # SAME original empty-queue and exact six-job assertions, not a waiver.
        rt._queue_and_jobs()
        self.record('queue-ready', {'status': 'PASS', 'ownedJobs': 6, 'queueSeededOnce': True,
                                   'originalQueuesUnchanged': True, 'realAcceptance': False})
        return {'status': 'PASS', 'jobsSeeded': 6, 'queueSeededOnce': True}

    def _setup_identity(self, name):
        rows = self.rt._containers(); row = rows.get(self.setup_id)
        if row is None:
            raise QaError('SetupContainerMissing_ReconcileNoReplay')
        labels = row.get('Config', {}).get('Labels', {})
        if (row.get('Name') != '/' + name or row.get('Image') != self.fixture.images['worker']
                or labels.get('ir35.qa') != config.PROJECT or labels.get('ir35.qa-run') != self.slot
                or labels.get('ir35.image-source') != self.source_sha
                or row.get('HostConfig', {}).get('PortBindings')
                or set(row.get('NetworkSettings', {}).get('Networks', {})) != {config.NETWORK}):
            raise QaError('ExactOwnedSetupContainerRequired_NoForeignCleanup')
        self.setup_guard.owned = {self.setup_id: 'worker'}
        self.setup_guard._identity(self.setup_id, row, 'worker')
        self.setup_guard._isolation(row, 'worker', row['State']['Running'])
        self.setup_guard._original_unchanged(rows)
        return row

    def owned(self, name):
        if name not in PORTS and name != 'realtime':
            raise QaError('FixedOwnedProbeServiceRequired')
        rows = self.rt._containers()
        identifiers = [key for key, value in self.rt.owned.items() if value == name]
        if len(identifiers) != 1 or identifiers[0] not in rows:
            raise QaError('OneOwnedRunningProbeEndpointRequired')
        row = rows[identifiers[0]]
        self.rt._identity(identifiers[0], row, name); self.rt._isolation(row, name, True)
        self.rt._original_unchanged(rows); self.rt._recheck_prepared(); _memory()
        return row

    def request(self, service, method, path, *, headers=None, body=None):
        if (service not in PORTS or method not in ('GET', 'POST') or type(path) is not str
                or not path.startswith('/') or path.startswith('//') or any(c in path for c in '\\\r\n\0#')):
            raise QaError('FixedOwnedHttpRequestRequired')
        row = self.owned(service)
        address = row['NetworkSettings']['Networks'][config.NETWORK]['IPAddress']
        if ipaddress.IPv4Address(address) not in self.rt.subnet:
            raise QaError('OwnedPrivateIpRequired')
        data = None if body is None else _json(body)
        if data is not None and len(data) > 32768:
            raise QaError('OwnedProbeBodyLimit')
        supplied = {'Host': edge.STAGING_HOST, 'Connection': 'close', 'Accept-Encoding': 'identity', **(headers or {})}
        if data is not None: supplied['Content-Type'] = 'application/json'
        if any(type(key) is not str or type(value) is not str or any(c in key + value for c in '\r\n\0')
               for key, value in supplied.items()):
            raise QaError('OwnedHttpHeaderBoundaryRequired')
        try:
            if service == 'caddy':
                raw = socket.create_connection((address, PORTS[service]), timeout=8)
                try: connection = ssl.create_default_context().wrap_socket(raw, server_hostname=edge.STAGING_HOST)
                except BaseException:
                    raw.close(); raise
                try:
                    head = method + ' ' + path + ' HTTP/1.1\r\n'
                    for key, value in supplied.items(): head += key + ': ' + value + '\r\n'
                    head += 'Content-Length: ' + str(len(data or b'')) + '\r\n\r\n'
                    connection.sendall(head.encode('ascii') + (data or b''))
                    response = http.client.HTTPResponse(connection); response.begin()
                    payload = response.read(MAX_BODY + 1)
                    result = response.status, {key.lower(): value for key, value in response.getheaders()}, payload
                finally: connection.close()
            else:
                connection = http.client.HTTPConnection(address, PORTS[service], timeout=8)
                try:
                    connection.request(method, path, body=data, headers=supplied)
                    response = connection.getresponse(); payload = response.read(MAX_BODY + 1)
                    result = response.status, {key.lower(): value for key, value in response.getheaders()}, payload
                finally: connection.close()
            if len(result[2]) > MAX_BODY:
                raise QaError('OwnedProbeResponseLimit')
            after = self.owned(service)
            if (after['Id'] != row['Id']
                    or after['NetworkSettings']['Networks'][config.NETWORK]['IPAddress'] != address):
                raise QaError('OwnedHttpDestinationChangedDuringRequest_HardStop')
            return result
        except QaError:
            raise
        except Exception:
            raise QaError('OwnedHttpProbeFailed_RawWithheld') from None

    def wait_readiness(self, *, partial=False):
        deadline = time.monotonic() + 90
        while True:
            try:
                status, unused, body = self.request('web', 'GET', '/api/health')
                value = json.loads(body); checks = value.get('checks', {})
                expected = {'database', 'auth', 'storage', 'realtime', 'worker'}
                names = expected - {'worker'} if partial else expected
                if (set(checks) == expected and value.get('buildSHA') == self.source_sha
                        and all(checks[name] == 'ready' for name in names)
                        and (partial or status == 200 and value.get('ok') is True)):
                    return value
            except QaError as error:
                if str(error) not in ('OwnedHttpProbeFailed_RawWithheld', 'OneOwnedRunningProbeEndpointRequired'):
                    raise
            except (ValueError, TypeError):
                pass
            if time.monotonic() >= deadline:
                raise QaError('OwnedAppReadinessDeadline_NoAssertionWaiver')
            time.sleep(1)

    def start_owned(self):
        if self.started:
            raise QaError('OwnedRuntimeAlreadyStarted_NoReplay')
        self.setup_queue_and_jobs()
        observed = self.rt.start(self.stages('runtime-start'))
        if observed.get('status') != 'PROCESSES_STARTED_NOT_QA_SIGNOFF':
            raise QaError('OwnedStartReceiptRequired')
        self.started = True
        self.wait_readiness()
        self.sdk_gate()
        self.sink_baseline = self._messages()
        if self.sink_baseline:
            raise QaError('NewOwnedSinkMustStartEmpty')
        return {'status': 'PASS', 'ownedContainersAttested': True, 'queueSeededOnce': True,
                'jobsSeeded': 6, 'originalQueuesUnchanged': True, 'privateEdgeValidated': True,
                'publicPorts': 0, 'applyRunner': 'mock', 'acceptJobs': False, 'smtpSink': True}

    def sdk_gate(self):
        stage = self.stages('sdk-gate'); observer = Observer(self.fixture.store, stage)
        sdk_cases(observer, lambda method, path, h: self.request('caddy', method, path, headers=h), self.gate,
                  headers={'apikey': self.values['ANON_KEY'], 'Authorization': 'Bearer ' + self.values['ANON_KEY']}, check_path=False)
        if len(observer.records) != 3 or not all(row['passed'] for row in observer.records):
            raise QaError('OwnedSdk401401200Failed')
        status, headers, unused = self.request('caddy', 'GET', '/api/health', headers={'Authorization': self.basic})
        cookie = headers.get('set-cookie', '')
        if (status != 200 or headers.get('cache-control') != 'no-store'
                or 'noindex' not in headers.get('x-robots-tag', '')
                or not cookie.startswith('__Host-ir35-staging=') or 'Secure' not in cookie
                or 'HttpOnly' not in cookie or 'SameSite=Strict' not in cookie or 'Path=/' not in cookie):
            raise QaError('OwnedSecureCookieOrPageHeaderMismatch')
        return {'status': 'PASS', 'missingStatus': 401, 'suffixStatus': 401, 'validStatus': 200,
                'noStore': True, 'noindex': True, 'secureCookie': True}

    def _anchor(self, name, artifact):
        anchor = self.authority.get(name)
        if (type(anchor) is not dict or set(anchor) != {'stage', 'sha256'}
                or not re.fullmatch('[a-f0-9]{64}', anchor.get('sha256', ''))):
            raise QaError('ExternalSealedFixtureAnchorRequired')
        self.fixture.store.verify(anchor['stage'], anchor['sha256'])
        path = self.fixture.store.root / anchor['stage'] / artifact
        return anchor['sha256'], json.loads(_read_fixed(path, 1002, 0o400))

    def browser_attest(self, binding):
        allowed = {'version', 'scope', 'slot', 'sourceSHA', 'fixture', 'origin', 'account', 'database', 'tunnel',
                   'images', 'baselineManifestSHA256', 'fixtureManifestSHA256', 'originalRuntimeReadOnly',
                   'cloneHbaDenials', 'applyRunner', 'smtpSink', 'acceptJobs', 'liveProvidersConfigured', 'publicPorts'}
        if type(binding) is not dict or set(binding) != allowed:
            raise QaError('ExactPublicBindingSubsetRequired_NoCredentials')
        baseline_sha, baseline = self._anchor('baselineAnchor', 'result.json')
        fixture_sha, configuration = self._anchor('fixtureAnchor', 'configuration.json')
        expected = {'version': 1, 'scope': 'OWNED_DISPOSABLE_STAGING_ONLY', 'slot': self.slot,
            'sourceSHA': self.source_sha, 'fixture': 'webqa01', 'origin': 'https://staging.ir35careers.com',
            'account': EMAIL, 'database': self.fixture.target, 'baselineManifestSHA256': baseline_sha,
            'fixtureManifestSHA256': fixture_sha, 'originalRuntimeReadOnly': True, 'cloneHbaDenials': 8,
            'applyRunner': 'mock', 'smtpSink': True, 'acceptJobs': False,
            'liveProvidersConfigured': False, 'publicPorts': 0,
            'images': {kind: {'sourceSHA': self.source_sha, 'digest': self.fixture.images[kind]} for kind in ('web', 'worker')}}
        if (any(type(binding.get(key)) is not type(value) or binding[key] != value for key, value in expected.items())
                or configuration != self.rt.configuration or baseline.get('status') != 'PASS'
                or baseline.get('tablesEach') != 62 or baseline.get('hbaActualLoginChecks') != 112):
            raise QaError('ActualSealedFixtureBindingMismatch')
        tunnel = binding['tunnel']
        if (type(tunnel) is not dict or set(tunnel) != {'host', 'port', 'fixture'}
                or tunnel.get('host') != '127.0.0.1' or type(tunnel.get('port')) is not int
                or not 1024 <= tunnel['port'] <= 65535 or tunnel.get('fixture') != 'webqa01'):
            raise QaError('OwnerAttestedLoopbackTunnelRequired')
        # The host bridge separately pins the held SSH process/known host and
        # this destination. A browser-supplied port alone never attests a tunnel.
        if tunnel != self.authority.get('attestedTunnel'):
            raise QaError('HeldTunnelBindingMismatch')
        self._clone()
        for name in PORTS: self.owned(name)
        old = decoded_env(_read_fixed(ROOT / '.env.p5-web', 1002, 0o600))
        if old.get('IR35_READ_ONLY') != 'true' or old.get('APPLICATION_WORKER_ACCEPT_JOBS') != 'false':
            raise QaError('OriginalRuntimeMustRemainReadOnly')
        self._queue_unchanged(); self.wait_readiness(); self.sdk_gate()
        return {'sourceSHA': self.source_sha, 'slot': self.slot,
                'fixtureManifestSHA256': fixture_sha, 'verified': True}

    def _messages(self):
        status, unused, body = self.request('smtp', 'GET', '/api/v1/messages')
        if status != 200:
            raise QaError('OwnedSinkReadFailed')
        value = json.loads(body); rows = value.get('messages')
        if (type(rows) is not list or len(rows) > 2 or len({row.get('ID') for row in rows}) != len(rows)
                or any([target.get('Address') for target in row.get('To', [])] != [EMAIL] for row in rows)):
            raise QaError('UnexpectedOwnedSinkMessages_HardStop')
        return rows

    def browser_sink_link(self, kind):
        if kind not in ('recovery', 'magiclink') or kind == 'magiclink' and not self.magic_requested:
            raise QaError('ExplicitOwnedSinkFlowRequired')
        if kind in getattr(self, 'mail_kinds', set()):
            raise QaError('SinkLinkAlreadyDelivered_NoReplay')
        deadline = time.monotonic() + 30
        while True:
            fresh = [row for row in self._messages() if row['ID'] not in self.sink_seen]
            if fresh:
                if len(fresh) != 1 or not re.fullmatch('[A-Za-z0-9_-]{8,100}', fresh[0]['ID']):
                    raise QaError('ExactlyOneFreshNamedSinkMessageRequired')
                status, unused, body = self.request('smtp', 'GET', '/api/v1/message/' + fresh[0]['ID'])
                if status != 200: raise QaError('OwnedSinkMessageReadFailed')
                message = json.loads(body); tokens, unused = matching_tokens(message, kind, EMAIL)
                if len(set(tokens)) != 1: raise QaError('OneUniqueOwnedSinkTokenRequired')
                parser = Anchors(); parser.feed(message.get('HTML', ''))
                links = []
                for raw in parser.links:
                    value = unescape(raw); url = urlsplit(value); query = parse_qs(url.query, keep_blank_values=True)
                    if (url.scheme == 'https' and url.netloc == 'api-staging.ir35careers.com'
                            and url.path == '/auth/v1/verify' and not url.fragment
                            and set(query) == {'token', 'type', 'redirect_to'}
                            and query.get('token') == [tokens[0]] and query.get('type') == [kind]
                            and query.get('redirect_to') == ['https://staging.ir35careers.com/auth/callback?next='
                                + ('/account/reset' if kind == 'recovery' else '/dashboard')]):
                        links.append(value)
                if len(set(links)) != 1: raise QaError('ExactOwnedBrowserRedirectLinkRequired')
                self.sink_seen.add(fresh[0]['ID']); self.mail_seen_at = time.monotonic()
                self.mail_kinds = getattr(self, 'mail_kinds', set()) | {kind}
                self.record('sink-' + kind, {'status': 'PASS', **link_metadata(message, kind, EMAIL),
                    'namedRecipient': True, 'smtpSink': True, 'tokenPersisted': False})
                return links[0]  # RAM-only RPC; never journal, print or consume it here.
            if time.monotonic() >= deadline: raise QaError('OwnedSinkMessageDeadline_NoRetry')
            time.sleep(1)

    def browser_request_magic_link(self):
        if self.magic_requested or self.mail_seen_at is None or self.mail_kinds != {'recovery'}:
            raise QaError('OneOrderedMagicLinkRequestRequired')
        handoff = json.loads(_read_fixed(ROOT / '.env.auth-source-handoff.json', 1002, 0o600,
                                        self.fixture.data['sourceAuthHandoffSHA256']))
        p7_auth_profile.validate(handoff)
        cooldown = handoff['settings']['smtp_max_frequency']
        if type(cooldown) is not int or not 0 <= cooldown <= 120:
            raise QaError('SourceMailCooldownOutsideBoundedBrowserWindow')
        while time.monotonic() - self.mail_seen_at < cooldown + 5:
            time.sleep(min(1, cooldown + 5 - (time.monotonic() - self.mail_seen_at)))
        account = json.loads(self._query("SELECT coalesce(jsonb_agg(id::text),'[]') FROM auth.users WHERE email=" + literal(EMAIL) + ';'))
        if len(account) != 1: raise QaError('NamedAccountMustExistExactlyOnce')
        uuid(account[0]); self.magic_requested = True  # Intent before a possibly ambiguous HTTP send.
        self.record('magic-request', {'operation': 'private-owned-otp', 'retryAllowed': False,
                                     'sourceCooldownHonoured': True, 'smtpSink': True})
        path = '/supabase/auth/v1/otp?' + urlencode({'redirect_to': 'https://staging.ir35careers.com/auth/callback?next=/dashboard'})
        status, unused, unused_body = self.request('caddy', 'POST', path,
            headers={'apikey': self.values['ANON_KEY'], 'Cookie': '__Host-ir35-staging=' + self.gate},
            body={'email': EMAIL, 'create_user': False})
        if status != 200: raise QaError('OwnedMagicLinkRequestFailed_NoRetry')
        return {'accepted': True, 'accountVerified': True, 'smtpSink': True}

    def _worker_health(self):
        status, unused, body = self.request('worker', 'GET', '/health'); value = json.loads(body)
        if (status != 200 or value.get('ok') is not True or value.get('browserReady') is not True
                or value.get('databaseReady') is not True or value.get('controlReady') is not True
                or value.get('buildSHA') != self.source_sha or value.get('mode') != 'staging-web-mock-only'
                or value.get('realAcceptance') is not False or type(value.get('active')) is not int
                or value['active'] not in (0, 1)):
            raise QaError('ActualOwnedWorkerReadinessMismatch')
        locks = int(self._query("SELECT count(*) FROM pg_locks WHERE locktype='advisory' AND classid=17335 AND objid=6001 "
            "AND objsubid=2 AND granted AND database=(SELECT oid FROM pg_database WHERE datname='postgres');", queue=True).strip())
        if locks > 1 or locks < 0: raise QaError('GlobalMockBrowserExclusionMismatch')
        self.peak_active = max(self.peak_active, value['active'])
        return value

    def _queue_state(self):
        return json.loads(self._query("SELECT jsonb_build_object('queue',(SELECT to_jsonb(q) FROM pgboss.queue q WHERE name="
            + literal(QUEUE) + "),'jobs',(SELECT coalesce(jsonb_agg(to_jsonb(j) ORDER BY id),'[]') FROM pgboss.job j WHERE name="
            + literal(QUEUE) + "),'ledger',(SELECT coalesce(jsonb_agg(to_jsonb(d) ORDER BY application_id,delivery_version),'[]') FROM "
            + LEDGER + " d),'marker',obj_description('" + LEDGER + "'::regclass,'pg_class'));", queue=True))

    def _packet_rows(self):
        ids = ','.join(literal(value) + '::uuid' for value in config.JOBS)
        return json.loads(self._query("SELECT coalesce(jsonb_agg(jsonb_build_object('packet',to_jsonb(p),'tasks',"
            "(SELECT coalesce(jsonb_agg(to_jsonb(t)),'[]') FROM public.application_worker_tasks t WHERE t.application_id=p.id),"
            "'submissions',(SELECT coalesce(jsonb_agg(to_jsonb(s)),'[]') FROM public.application_submissions s WHERE s.application_id=p.id))"
            " ORDER BY p.job_id),'[]') FROM public.application_packets p WHERE job_id IN (" + ids + ');'))

    def _owned_queue_rows(self, state, packets):
        if state.get('marker') != self.marker or type(state.get('queue')) is not dict:
            raise QaError('SourceAndSlotOwnedQueueMarkerRequired')
        q = state['queue']
        required = {'name': QUEUE, 'policy': 'short', 'retry_limit': 0, 'expire_seconds': 120,
            'retention_seconds': 86400, 'deletion_seconds': 86400, 'heartbeat_seconds': 15, 'dead_letter': None, 'partition': False}
        if any(q.get(key) != value for key, value in required.items()) or q.get('table_name') not in ('job', 'job_common'):
            raise QaError('ExactOwnedShortQueueDefinitionRequired')
        owned = {row['packet']['id']: row['packet'] for row in packets}
        if (len(owned) != len(packets) or len(owned) > 6
                or any(p['user_id'] != self.account_id or p['job_id'] not in config.JOBS for p in owned.values())):
            raise QaError('OnlySixNamedAccountPacketsPermitted')
        for job in state['jobs']:
            data = job.get('data'); app = data.get('applicationId') if type(data) is dict else None
            valid_kick(data)
            if (app not in owned or set(data) != {'kind', 'applicationId', 'jobId', 'deliveryVersion', 'requestedAt'}
                    or data.get('kind') != 'staging_web_mock_delivery' or data.get('jobId') != owned[app]['job_id']
                    or type(data.get('deliveryVersion')) is not int or data['deliveryVersion'] <= 0
                    or job.get('name') != QUEUE or job.get('retry_count') != 0):
                raise QaError('UnexpectedOwnedQueuePayload_HardStop_NoDeletion')
        if (len(state['jobs']) > 6 or len({job['id'] for job in state['jobs']}) != len(state['jobs'])
                or len({job['data']['applicationId'] for job in state['jobs']}) != len(state['jobs'])):
            raise QaError('ExactlyOneQueueJobPerOwnedApplicationRequired')
        if (len(state['ledger']) > 6
                or len({row['application_id'] for row in state['ledger']}) != len(state['ledger'])):
            raise QaError('ExactlyOneLedgerRowPerOwnedApplicationRequired')
        for row in state['ledger']:
            if row['application_id'] not in owned or row['job_id'] != owned[row['application_id']]['job_id']:
                raise QaError('ForeignLedgerRow_HardStop_NoDeletion')
            valid_kick(row.get('kick'))
            if (row['kick']['applicationId'] != row['application_id'] or row['kick']['jobId'] != row['job_id']
                    or type(row.get('delivery_version')) is not int or row['delivery_version'] != row['kick']['deliveryVersion']
                    or not re.fullmatch('staging-web-mock-[a-f0-9-]{36}', row.get('worker_id', ''))
                    or row.get('state') not in ('queued', 'claimed', 'started', 'outcome', 'acknowledged', 'superseded')
                    or type(row.get('callback_failures')) is not int or row['callback_failures'] < 0):
                raise QaError('OwnedDurableLedgerIdentityMismatch')
        return owned

    def browser_terminal(self, job_id):
        if job_id not in config.JOBS or self.cdc is None:
            raise QaError('NamedAuthenticatedCdcBeforeApplicationWritesRequired')
        index = config.JOBS.index(job_id); deadline = time.monotonic() + 90
        while True:
            self._worker_health(); self.cdc.check()
            packets = self._packet_rows(); state = self._queue_state()
            self._owned_queue_rows(state, packets)
            selected = [row for row in packets if row['packet']['job_id'] == job_id]
            if len(selected) > 1: raise QaError('DuplicateCanonicalFixturePacket_HardStop')
            if selected and selected[0]['packet']['delivery_status'] in ('submitted', 'failed', 'needs_info', 'external_only', 'skipped'):
                row = selected[0]; app = row['packet']['id']
                ledgers = [item for item in state['ledger'] if item['application_id'] == app]
                jobs = [item for item in state['jobs'] if item['data']['applicationId'] == app]
                if len(row['tasks']) != 1 or len(row['submissions']) != 1 or len(ledgers) > 1 or len(jobs) > 1:
                    raise QaError('OneCanonicalTaskSubmissionLedgerJobRequired')
                if ledgers and jobs and ledgers[0]['state'] == 'acknowledged' and jobs[0]['state'] == 'completed':
                    proof = terminal_proof(row['packet'], row['tasks'][0], row['submissions'][0], ledgers[0], jobs[0], index, self.account_id)
                    self.cdc.require_terminal(app, job_id, proof['status'])
                    if len(self._messages()) != 2 or len(self.sink_seen) != 2:
                        raise QaError('MockApplicationUnexpectedSinkMail_HardStop')
                    self._queue_unchanged()
                    self.terminals[job_id] = proof; self.queue_jobs[job_id] = jobs[0]['id']
                    self.record('terminal-' + str(index), {'status': 'PASS', 'jobIdSHA256': digest(job_id.encode()),
                        'applicationIdSHA256': digest(app.encode()), 'outcome': proof['status'], 'failure': proof['failure'],
                        'attempts': 1, 'durableQueueAcknowledged': True, 'actualCdcObserved': True,
                        'realEmailMessages': 0, 'employerPayloads': 0})
                    return proof
            if time.monotonic() >= deadline: raise QaError('OwnedTerminalOutcomeDeadline_NoRetry')
            time.sleep(0.5)

    def lifecycle_proof(self):
        if set(self.terminals) != set(config.JOBS) or self.peak_active != 1 or self.browser_receipt is None:
            raise QaError('AllSixActualOutcomesAndObservedSingleBrowserRequired')
        for job_id in config.JOBS: self.browser_terminal(job_id)
        state = self._queue_state()
        if len(state['jobs']) != 6 or len(state['ledger']) != 6:
            raise QaError('EveryOwnedQueueAndLedgerRowMustBeAccountedFor')
        self._observe_idle_heartbeat(state)
        return {'status': 'PASS', 'jobs': [{'jobId': job_id, 'scenario': config.SCENARIOS[index],
            'status': self.terminals[job_id]['status'], 'failure': self.terminals[job_id]['failure'] or '',
            'mockReceipts': self.terminals[job_id]['mockReceipts'], 'browserAttempts': 1, 'visibleAfterReload': True}
            for index, job_id in enumerate(config.JOBS)], 'realtimeCdcObserved': True, 'heartbeatFresh': True,
            'allQueueRowsAccounted': True, 'unexplainedRows': 0, 'realEmailMessages': 0, 'employerPayloads': 0,
            'acceptJobs': False, 'smtpSink': True, 'applyRunner': 'mock', 'maxConcurrentBrowsers': self.peak_active}

    def _observe_idle_heartbeat(self, queue_before):
        """Wait for the existing 15s DB sample, never publish/force a heartbeat.

        Only a fresh, correctly identified latest active=1 sample is transient.
        Live health must already be idle and both owned/original queues stable.
        All original source/count/concurrency/fresh45s/active-zero gates remain.
        """
        queue_before = copy.deepcopy(queue_before)
        deadline = time.monotonic() + 90; samples = 0
        while True:
            heartbeat = json.loads(self._query("SELECT coalesce(jsonb_agg(jsonb_build_object('worker',worker_id,'version',version,"
                "'active',active,'concurrency',concurrency,'fresh',last_seen_at>clock_timestamp()-interval '45 seconds') ORDER BY started_at),'[]') "
                "FROM public.application_worker_heartbeats WHERE worker_id LIKE 'staging-web-mock-%';"))
            samples += 1
            if (type(heartbeat) is not list or len(heartbeat) != (2 if self.restart_used else 1)
                    or any(type(row) is not dict or set(row) != {'worker', 'version', 'active', 'concurrency', 'fresh'}
                        or type(row.get('worker')) is not str or not row['worker'].startswith('staging-web-mock-')
                        or not UUID.fullmatch(row['worker'].removeprefix('staging-web-mock-'))
                        or row.get('version') != self.source_sha or type(row.get('active')) is not int or row['active'] not in (0, 1)
                        or type(row.get('concurrency')) is not int or row['concurrency'] != 1
                        or type(row.get('fresh')) is not bool for row in heartbeat)
                    or len({row['worker'] for row in heartbeat}) != len(heartbeat)
                    or heartbeat[-1]['fresh'] is not True or any(row['active'] != 0 for row in heartbeat[:-1])):
                raise QaError('OwnedHeartbeatIdentityFreshnessMismatch')
            if self._worker_health()['active'] != 0:
                raise QaError('ActualWorkerMustBeIdleDuringHeartbeatObservation')
            if not same(self._queue_state(), queue_before):
                raise QaError('OwnedQueueChangedDuringHeartbeatObservation_HardStop')
            self._queue_unchanged()
            if heartbeat[-1]['active'] == 0:
                self.record('heartbeat-observed', {'status': 'PASS', 'samples': samples,
                    'persistedActiveZero': True, 'latestFreshWithin45Seconds': True,
                    'sourceAndConcurrencyExact': True, 'queueUnchanged': True,
                    'onlyReadOnlyObservations': True, 'newPublications': 0})
                return heartbeat
            if time.monotonic() >= deadline:
                raise QaError('OwnedHeartbeatIdleObservationDeadline_NoPublication')
            time.sleep(1)

    def accept_browser_receipt(self, receipt):
        """Owning operator handoff AFTER held native Node child has completed.

        Not a browser RPC and not a user-supplied attestation. Root must derive
        it from that child's source-bound, exclusive safe journal/transcript.
        """
        if self.browser_receipt is not None:
            raise QaError('BrowserCompletionReceiptAlreadyBound')
        keys = {'sourceSHA', 'slot', 'fixtureManifestSHA256', 'journalSHA256', 'resultSHA256',
                'outcomes', 'cases', 'exitCode', 'jobEmpty', 'closed'}
        journeys = ('recovery', 'password-login', 'magic-link', 'job-search', 'job-page', 'save-job',
                    'mock-apply', 'account', 'dashboard', 'sitemap', 'robots', 'llms')
        if (type(receipt) is not dict or set(receipt) != keys
                or receipt['sourceSHA'] != self.source_sha or receipt['slot'] != self.slot
                or not re.fullmatch('[a-f0-9]{64}', receipt.get('journalSHA256', ''))
                or not re.fullmatch('[a-f0-9]{64}', receipt.get('resultSHA256', ''))
                or receipt.get('fixtureManifestSHA256') != self.authority.get('fixtureAnchor', {}).get('sha256')
                or receipt.get('cases') != [{'name': name, 'status': 'PASS'} for name in journeys]
                or type(receipt.get('exitCode')) is not int or receipt['exitCode'] != 0
                or receipt.get('jobEmpty') is not True or receipt.get('closed') is not True
                or type(receipt['outcomes']) is not list or len(receipt['outcomes']) != 6):
            raise QaError('HeldNativeBrowserCompletionReceiptRequired')
        for index, row in enumerate(receipt['outcomes']):
            expected = {'status': 'PASS', 'jobIdSHA256': digest(config.JOBS[index].encode()),
                'deliveryStatus': 'submitted' if index == 0 else 'failed', 'failure': FAILURES[index],
                'visibleAfterReload': True, 'mockReceipts': 1 if index == 0 else 0, 'browserAttempts': 1,
                'employerPayloads': 0, 'realEmailMessages': 0}
            if not same(row, expected): raise QaError('EveryActualBrowserReloadReceiptRequired')
        self.browser_receipt = copy.deepcopy(receipt)
        self.record('browser-completion', {'status': 'PASS', 'journalSHA256': receipt['journalSHA256'],
            'sixVisibleReloadsObservedByHeldBrowser': True, 'sourceSHA': self.source_sha, 'slot': self.slot})

    def browser_begin_cdc(self, token):
        if self.cdc is not None or self.cdc_token is not None:
            raise QaError('OneNamedAuthenticatedCdcStartRequired')
        if type(token) is not str or not re.fullmatch(r'[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+', token) or len(token) > 8192:
            raise QaError('BoundedUserTokenRequired_RawWithheld')
        headers = {'apikey': self.values['ANON_KEY'], 'Authorization': 'Bearer ' + token,
                   'Cookie': '__Host-ir35-staging=' + self.gate}
        status, unused, body = self.request('caddy', 'GET', '/supabase/auth/v1/user', headers=headers)
        user = json.loads(body)
        if (status != 200 or user.get('id') != self.account_id or user.get('email') != EMAIL
                or user.get('aud') != 'authenticated' or user.get('role') != 'authenticated'):
            raise QaError('ActualNamedGoTrueSessionRequired')
        status, unused, body = self.request('caddy', 'GET', '/supabase/rest/v1/profiles?select=id', headers=headers)
        rows = json.loads(body)
        expected = int(self._query('SELECT count(*) FROM public.profiles WHERE id=' + literal(self.account_id) + '::uuid;').strip())
        if (status != 200 or type(rows) is not list or expected < 1 or len(rows) != expected
                or any(row != {'id': self.account_id} for row in rows)):
            raise QaError('ActualAuthenticatedOwnerRlsReadRequired')
        publication = self._query("SELECT count(*) FROM pg_publication_tables WHERE pubname='supabase_realtime' "
                                  "AND schemaname='public' AND tablename='application_packets';").strip()
        if publication != '1': raise QaError('OwnedCloneCdcPublicationMissing_NoOriginalMutation')
        self.cdc_token = token
        try:
            self.cdc = CdcObserver(self, token); self.cdc.start()
        except BaseException:
            self.cdc_token = None
            if self.cdc is not None: self.cdc.close()
            self.cdc = None
            raise
        return {'subscribed': True, 'namedUserVerified': True, 'rlsRead': True, 'tokenPersisted': False}

    @contextmanager
    def loopback_health(self):
        """One in-process forwarding listener; never the original localhost proxy."""
        actions = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def do_GET(self):
                if self.path != '/health':
                    self.send_response(404); self.end_headers(); return
                try: status, headers, body = actions.request('worker', 'GET', '/health')
                except BaseException:
                    self.send_response(502); self.end_headers(); return
                self.send_response(status); self.send_header('Content-Type', headers.get('content-type', 'application/json'))
                self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
        server = HTTPServer(('127.0.0.1', 0), Handler)
        if server.server_address[0] != '127.0.0.1':
            server.server_close(); raise QaError('LoopbackOnlyHealthListenerRequired')
        thread = threading.Thread(target=server.serve_forever, name='ir35-owned-health-forward', daemon=True)
        started = False
        try:
            thread.start(); started = True
            yield server.server_address[1]
        finally:
            try:
                if started: server.shutdown()
            finally:
                server.server_close()
                if started:
                    thread.join(5)
                    if thread.is_alive(): raise QaError('OwnedLoopbackHealthListenerCleanupFailed')

    def restart_proof(self):
        if self.restart_used or self.browser_receipt is None:
            raise QaError('OneRestartAfterAllBrowserOutcomesRequired')
        self.lifecycle_proof()
        before = self.owned('worker'); queue_before = self._queue_state()
        if self._worker_health()['active'] != 0: raise QaError('OwnedWorkerMustBeIdleBeforeRestart')
        self.cdc_history.extend(self.cdc.records()); self.cdc.close(); self.cdc = None
        self.restart_used = True
        self.rt.stage = self.stages('worker-restart')
        self.rt._docker(['restart', before['Id']], mutation='restart-owned-worker')
        deadline = time.monotonic() + 90
        while True:
            try:
                after = self.owned('worker'); health = self._worker_health()
                if health['active'] == 0: break
            except QaError as error:
                if str(error) not in ('OwnedHttpProbeFailed_RawWithheld', 'ActualOwnedWorkerReadinessMismatch'):
                    raise
            if time.monotonic() >= deadline: raise QaError('OwnedRestartReadinessDeadline')
            time.sleep(1)
        if (after['Id'] != before['Id'] or after['Image'] != before['Image']
                or after['State']['StartedAt'] == before['State']['StartedAt']
                or digest(_json(after['Config'])) != digest(_json(before['Config']))
                or digest(_json(after['HostConfig'])) != digest(_json(before['HostConfig']))):
            raise QaError('OwnedRestartIdentityOrConfigurationMismatch')
        direct = self._worker_health()
        with self.loopback_health() as port:
            connection = http.client.HTTPConnection('127.0.0.1', port, timeout=8)
            try:
                connection.request('GET', '/health'); response = connection.getresponse(); body = response.read(16385)
                if response.status != 200 or len(body) > 16384 or json.loads(body) != direct:
                    raise QaError('DirectOwnedLoopbackHealthMismatch')
            finally: connection.close()
        self.cdc = CdcObserver(self, self.cdc_token); self.cdc.start()
        # Actual new subscription ACK, not a claim of another post-restart row
        # event. The six original actual CDC records remain independently bound.
        self.cdc.history = copy.deepcopy(self.cdc_history)
        process = self.rt._docker(['top', before['Id'], '-eo', 'pid,stat,comm']).decode()
        lines = process.splitlines()
        if not lines or 'PID' not in lines[0].split() or any(re.search(r'\bchrom(?:e|ium)\b', line, re.I) for line in lines[1:]):
            raise QaError('OwnedWorkerHasOrphanBrowserOrInvalidProcessProof')
        if self._queue_state() != queue_before: raise QaError('OwnedQueueLedgerChangedDuringIdleRestart')
        self._queue_unchanged(); self.wait_readiness()
        self.record('restart-observed', {'status': 'PASS', 'sourceSHA': self.source_sha,
            'sameContainerAndConfiguration': True, 'startedAtChanged': True, 'directOwnedLoopbackShaEqual': True,
            'realtimeNewSubscriptionAcknowledged': True, 'newPostRestartCdcEventObserved': False,
            'retainedActualPreRestartCdcEvents': len(self.cdc_history), 'orphanBrowsers': 0})
        return {'status': 'PASS', 'onlyOwnedWorkerRestarted': True, 'directLocalhostShaEqual': True,
            'queueLedgerUnchanged': True, 'realtimeReconnected': True, 'orphanBrowsers': 0,
            'employerPayloads': 0, 'realEmailMessages': 0}

    def stop_owned(self):
        cdc_error = None
        if self.cdc is not None:
            try: self.cdc.close()
            except BaseException: cdc_error = 'OwnedCdcFailurePreservedAfterRuntimeStop'
            finally: self.cdc = None
        self.cdc_token = None
        result = self.rt.stop(self.stages('runtime-stop'))
        if result.get('ownedContainersAbsent') is not True:
            raise QaError('OwnedContainersMustBeRemovedBeforeQueueOrFileCleanup')
        current = self.rt._original(self.rt._containers())
        baseline = self.rt.baseline if self.rt.baseline is not None else self.container_baseline
        if baseline is not None and current != baseline:
            raise QaError('OriginalContainersChangedDuringCleanup_HardStop')
        if cdc_error: raise QaError(cdc_error)
        return {'status': 'PASS', 'ownedContainersAbsent': True, 'originalContainersUnchanged': True}

    def clean_queue(self):
        if self.rt.used and (not self.rt.stop_result or self.rt.stop_result.get('ownedContainersAbsent') is not True):
            raise QaError('OwnedServicesMustStopBeforeQueueCleanup')
        if not self.queue_owned:
            if self.setup_used: raise QaError('SetupOutcomeUnowned_KeepQueueAndLedgerForDiagnosis')
            return {'status': 'PASS', 'ownedRowsAbsent': True, 'preexistingRowsUnchanged': True}
        if self.queue_cleaned: raise QaError('OwnedQueueCleanupConsumed_NoReplay')
        state = self._queue_state(); packets = self._packet_rows()
        self._owned_queue_rows(state, packets); self._queue_unchanged()
        jobs_hash = digest(_json(state['jobs'])); ledger_hash = digest(_json(state['ledger']))
        # Byte-for-byte SQL JSON snapshots bind the DELETE to exactly the rows
        # observed here, including pending rows after a failed browser. No
        # old queue, schedule, partition or shared table is dropped.
        delimiter = '$owned_' + digest(_json({'jobs': state['jobs'], 'ledger': state['ledger']}))[:24] + '$'
        if delimiter in json.dumps(state['jobs']) or delimiter in json.dumps(state['ledger']):
            raise QaError('OwnedCleanupDelimiterCollision_NoMutation')
        sql = """DO {delimiter}
DECLARE j jsonb; d jsonb; marker text; q record;
BEGIN
 LOCK TABLE pgboss.ir35_mock_web_delivery IN ACCESS EXCLUSIVE MODE;
 SELECT * INTO STRICT q FROM pgboss.queue WHERE name={queue} FOR UPDATE;
 IF q.partition OR q.table_name NOT IN ('job','job_common') OR q.policy<>'short' OR q.retry_limit<>0 THEN
   RAISE EXCEPTION 'Owned shared queue definition changed'; END IF;
 SELECT obj_description('pgboss.ir35_mock_web_delivery'::regclass,'pg_class') INTO marker;
 IF marker IS DISTINCT FROM {marker} THEN RAISE EXCEPTION 'Owned marker changed'; END IF;
 SELECT coalesce(jsonb_agg(to_jsonb(x) ORDER BY id),'[]') INTO j FROM pgboss.job x WHERE name={queue};
 SELECT coalesce(jsonb_agg(to_jsonb(x) ORDER BY application_id,delivery_version),'[]') INTO d FROM pgboss.ir35_mock_web_delivery x;
 IF j IS DISTINCT FROM {jobs}::jsonb OR d IS DISTINCT FROM {ledger}::jsonb THEN
   RAISE EXCEPTION 'Owned rows changed'; END IF;
 IF EXISTS(SELECT 1 FROM pgboss.queue WHERE name<>{queue} AND dead_letter={queue})
    OR EXISTS(SELECT 1 FROM pgboss.job WHERE name<>{queue} AND dead_letter={queue})
    OR EXISTS(SELECT 1 FROM pgboss.schedule WHERE name={queue})
    OR EXISTS(SELECT 1 FROM pgboss.queue_stats WHERE name={queue}) THEN
   RAISE EXCEPTION 'Unexpected queue references or maintenance'; END IF;
 DELETE FROM pgboss.job WHERE name={queue};
 DELETE FROM pgboss.queue WHERE name={queue};
 DROP TABLE pgboss.ir35_mock_web_delivery;
END {delimiter};""".format(delimiter=delimiter, queue=literal(QUEUE), marker=literal(self.marker),
                    jobs=literal(json.dumps(state['jobs'], sort_keys=True)),
                    ledger=literal(json.dumps(state['ledger'], sort_keys=True)))
        self.queue_cleaned = True
        self.record('queue-cleanup-intent', {'operation': 'delete-only-owned-queue-and-ledger',
            'jobs': len(state['jobs']), 'ledgerRows': len(state['ledger']), 'jobSnapshotSHA256': jobs_hash,
            'ledgerSnapshotSHA256': ledger_hash, 'retryAllowed': False})
        self._query(sql, queue=True, write=True)
        observed = json.loads(self._query("SELECT jsonb_build_object('queues',(SELECT count(*) FROM pgboss.queue WHERE name="
            + literal(QUEUE) + "),'jobs',(SELECT count(*) FROM pgboss.job WHERE name=" + literal(QUEUE)
            + "),'ledger',to_regclass('" + LEDGER + "') IS NOT NULL);", queue=True))
        if observed != {'queues': 0, 'jobs': 0, 'ledger': False}: raise QaError('OwnedQueueCleanupReadbackMismatch')
        self._queue_unchanged()
        return {'status': 'PASS', 'ownedRowsAbsent': True, 'preexistingRowsUnchanged': True}

    def clean_files(self):
        if not self.queue_cleaned or self.rt.used and not self.rt.stop_result:
            raise QaError('OwnedServicesAndQueueCleanupRequiredBeforeFiles')
        recovery = self.fixture.recovery
        present = recovery.query('SELECT count(*) FROM pg_database WHERE datname=' + literal(self.fixture.target) + ';', 'postgres').strip()
        if present != '0': raise QaError('OwnedCloneMustBeDroppedBeforeFileRemoval')
        paths = []
        for record in self.fixture.files:
            path = ROOT / record['name']
            if not path.name.startswith('.env.p8-webqa01-'): raise QaError('OnlyNewFixtureFilesMayBeRemoved')
            _read_fixed(path, 1002, 0o600, record['sha256']); paths.append(path)
        plan = ROOT / 'p8-webqa01-compose.json'
        _read_fixed(plan, 0, 0o644, self.rt.configuration['composeSHA256']); paths.append(plan)
        root = ROOT / 'data/p8-webqa01'; info = root.lstat()
        if (root.absolute() != root.resolve() or not stat.S_ISDIR(info.st_mode) or info.st_uid != 1002
                or stat.S_IMODE(info.st_mode) != 0o700
                or (info.st_dev, info.st_ino) != (self.data_identity.st_dev, self.data_identity.st_ino)):
            raise QaError('ExactCreatedQaDataDirectoryRequired_NoRecursiveRemoval')
        expected = set()
        for obj in self.fixture.source['storage']['privateObjects']:
            relative = self.fixture.runtime['verifiers']['backend_path'](obj['bucket'], obj['name'], obj['version'])
            path = root / 'storage' / relative; expected.add(path)
            _read_fixed(path, 1002, 0o400, obj['sha256'], maximum=MAX_BODY * 32)
        if {path for path in (root / 'storage').rglob('*') if path.is_file()} != expected:
            raise QaError('OwnedStorageInventoryMismatch_NoRemoval')
        for path in root.rglob('*'):
            item = path.lstat()
            if (stat.S_ISLNK(item.st_mode) or item.st_dev != info.st_dev or item.st_uid != 1002
                    or not (stat.S_ISREG(item.st_mode) or stat.S_ISDIR(item.st_mode))
                    or stat.S_ISREG(item.st_mode) and item.st_nlink != 1):
                raise QaError('ForeignOrLinkedOwnedDataRefused_NoRemoval')
        self.record('files-cleanup-intent', {'ownedEnvironmentFiles': len(paths), 'storageObjects': len(expected),
            'root': '/opt/ir35/data/p8-webqa01', 'privateJournalRemoved': False, 'retryAllowed': False})
        for path in paths: path.unlink()
        shutil.rmtree(root)  # Exact newly-created inode/descendants proven above; never a glob/root fallback.
        if root.exists() or any(path.exists() for path in paths): raise QaError('OwnedFileRemovalReadbackFailed')
        return {'status': 'PASS', 'ownedFilesAbsent': True, 'ownedStorageAbsent': True, 'unrelatedPathsChanged': 0}


def _receive(connection, length, *, idle=False):
    if type(length) is not int or not 0 <= length <= MAX_BODY:
        raise QaError('BoundedOwnedRealtimeFrameRequired')
    value = bytearray(); deadline = time.monotonic() + 8
    while len(value) < length:
        try: part = connection.recv(length - len(value))
        except socket.timeout:
            if idle and not value: raise
            if time.monotonic() >= deadline: raise QaError('OwnedRealtimePartialFrameDeadline') from None
            continue
        if not part: raise QaError('OwnedRealtimeSocketClosed')
        value.extend(part)
    return bytes(value)


def _send_frame(connection, opcode, body):
    if opcode not in (1, 10) or len(body) > MAX_BODY:
        raise QaError('BoundedOwnedRealtimeMessageRequired')
    mask = os.urandom(4); length = len(body)
    size = bytes([0x80 | length]) if length < 126 else bytes([0x80 | 126]) + struct.pack('!H', length) if length < 65536 else bytes([0x80 | 127]) + struct.pack('!Q', length)
    connection.sendall(bytes([0x80 | opcode]) + size + mask + bytes(value ^ mask[index % 4] for index, value in enumerate(body)))


def _receive_message(connection):
    """RFC6455 uncompressed server frames, including bounded fragmentation/ping."""
    parts = bytearray(); started = False
    while True:
        first, second = _receive(connection, 2, idle=not started)
        final, opcode, length = bool(first & 128), first & 15, second & 127
        if first & 112 or second & 128: raise QaError('UnexpectedOwnedRealtimeFrameFlags')
        if length == 126: length = struct.unpack('!H', _receive(connection, 2))[0]
        elif length == 127: length = struct.unpack('!Q', _receive(connection, 8))[0]
        if length > MAX_BODY or len(parts) + length > MAX_BODY:
            raise QaError('OwnedRealtimeMessageLimit')
        body = _receive(connection, length)
        if opcode in (8, 9, 10):
            if not final or length > 125: raise QaError('InvalidOwnedRealtimeControlFrame')
            if opcode == 8: raise QaError('OwnedRealtimeSocketClosed')
            if opcode == 9: _send_frame(connection, 10, body)
            continue
        if opcode == 1 and not started: started = True
        elif opcode != 0 or not started: raise QaError('UnexpectedOwnedRealtimeMessageType')
        parts.extend(body)
        if final:
            try: return json.loads(parts)
            except (ValueError, UnicodeError): raise QaError('OwnedRealtimeJsonInvalid_RawWithheld') from None


class CdcObserver:
    """Actual authenticated PostgreSQL CDC, never a broadcast substitute."""
    def __init__(self, actions, token):
        self.actions, self.token = actions, token
        self.connection = None; self.thread = None; self.stop = threading.Event()
        self.lock = threading.Lock(); self.events = []; self.history = []; self.failure = None
        self.topic = 'realtime:ir35-p8-' + actions.slot[-8:]

    def send(self, value):
        with self.lock: _send_frame(self.connection, 1, _json(value))

    def start(self):
        if self.connection is not None: raise QaError('OwnedCdcStartAlreadyUsed')
        row = self.actions.owned('caddy')
        address = row['NetworkSettings']['Networks'][config.NETWORK]['IPAddress']
        if ipaddress.IPv4Address(address) not in self.actions.rt.subnet:
            raise QaError('OwnedCdcPrivateDestinationRequired')
        raw = socket.create_connection((address, 8443), timeout=8)
        try: self.connection = ssl.create_default_context().wrap_socket(raw, server_hostname=edge.STAGING_HOST)
        except BaseException:
            raw.close(); raise QaError('OwnedCdcTlsHandshakeFailed_RawWithheld') from None
        try:
            self.connection.settimeout(8)
            key = base64.b64encode(os.urandom(16)).decode()
            path = '/supabase/realtime/v1/websocket?' + urlencode({'apikey': self.actions.values['ANON_KEY'], 'vsn': '1.0.0'})
            request = ('GET ' + path + ' HTTP/1.1\r\nHost: ' + edge.STAGING_HOST + '\r\nUpgrade: websocket\r\n'
                'Connection: Upgrade\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: ' + key
                + '\r\nCookie: __Host-ir35-staging=' + self.actions.gate + '\r\n\r\n')
            self.connection.sendall(request.encode('ascii'))
            headers = bytearray()
            while not headers.endswith(b'\r\n\r\n'):
                if len(headers) >= 16384: raise QaError('OwnedCdcHandshakeLimit')
                headers.extend(_receive(self.connection, 1))
            lines = headers.decode('ascii').split('\r\n')
            mapped = {line.split(':', 1)[0].lower(): line.split(':', 1)[1].strip() for line in lines[1:] if ':' in line}
            expected = base64.b64encode(hashlib.sha1((key + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
            if ' 101 ' not in lines[0] or mapped.get('sec-websocket-accept') != expected:
                raise QaError('OwnedCdcUpgradeNotAcknowledged')
            change = {'event': '*', 'schema': 'public', 'table': 'application_packets',
                      'filter': 'user_id=eq.' + self.actions.account_id}
            self.send({'topic': self.topic, 'event': 'phx_join', 'ref': '1', 'join_ref': '1',
                'payload': {'config': {'postgres_changes': [change], 'broadcast': {'self': False},
                    'presence': {'enabled': False}, 'private': False}, 'access_token': self.token}})
            joined, subscribed = False, False
            for unused in range(16):
                row = _receive_message(self.connection)
                if row.get('topic') != self.topic: raise QaError('OwnedCdcUnexpectedTopic')
                if row.get('event') == 'phx_reply' and row.get('ref') == '1':
                    payload = row.get('payload', {}); changes = payload.get('response', {}).get('postgres_changes')
                    joined = (payload.get('status') == 'ok' and type(changes) is list and len(changes) == 1
                        and all(changes[0].get(key) == value for key, value in change.items())
                        and type(changes[0].get('id')) is int)
                elif row.get('event') == 'system':
                    payload = row.get('payload', {})
                    if payload.get('status') != 'ok': raise QaError('OwnedCdcBackendSubscriptionFailed')
                    subscribed = payload.get('extension') == 'postgres_changes'
                elif row.get('event') in ('phx_error', 'phx_close'):
                    raise QaError('OwnedCdcChannelRejected')
                if joined and subscribed: break
            if not joined or not subscribed: raise QaError('ActualPostgresCdcSubscriptionRequired')
            self.connection.settimeout(1)
            self.thread = threading.Thread(target=self._listen, name='ir35-owned-postgres-cdc', daemon=True)
            self.thread.start()
        except BaseException:
            self.connection.close(); self.connection = None
            raise

    def accept(self, row):
        if row.get('topic') != self.topic: raise QaError('OwnedCdcUnexpectedTopic')
        if row.get('event') != 'postgres_changes':
            if row.get('event') in ('phx_close', 'phx_error') or row.get('event') == 'system' and row.get('payload', {}).get('status') != 'ok':
                raise QaError('OwnedCdcChannelFailed')
            return
        data = row.get('payload', {}).get('data', {}); record = data.get('record')
        if (data.get('schema') != 'public' or data.get('table') != 'application_packets'
                or data.get('type') not in ('INSERT', 'UPDATE') or data.get('errors') not in (None, [])
                or type(record) is not dict or record.get('user_id') != self.actions.account_id
                or record.get('job_id') not in config.JOBS or not UUID.fullmatch(record.get('id', ''))
                or record.get('delivery_status') not in ('draft', 'needs_profile', 'awaiting_approval', 'queued', 'submitting', 'submitted', 'needs_info', 'failed', 'external_only', 'skipped')):
            raise QaError('UnexpectedOrCrossOwnerCdcRecord_HardStop')
        safe = {key: record[key] for key in ('id', 'job_id', 'delivery_status')}
        with self.lock:
            if len(self.events) >= 512: raise QaError('OwnedCdcEventBoundExceeded')
            self.events.append(safe)

    def _listen(self):
        heartbeat = time.monotonic()
        while not self.stop.is_set():
            try:
                row = _receive_message(self.connection)
                if row.get('topic') == 'phoenix' and row.get('event') == 'phx_reply':
                    if row.get('payload', {}).get('status') != 'ok': raise QaError('OwnedCdcHeartbeatRejected')
                else: self.accept(row)
            except socket.timeout: pass
            except BaseException:
                if not self.stop.is_set(): self.failure = 'ActualOwnedCdcTransportOrSecurityFailure'
                return
            if time.monotonic() - heartbeat >= 15:
                try: self.send({'topic': 'phoenix', 'event': 'heartbeat', 'payload': {}, 'ref': 'heartbeat'})
                except BaseException:
                    if not self.stop.is_set(): self.failure = 'ActualOwnedCdcHeartbeatFailure'
                    return
                heartbeat = time.monotonic()

    def check(self):
        if self.failure: raise QaError(self.failure)
        if self.thread is None or not self.thread.is_alive(): raise QaError('OwnedCdcObserverNotLive')

    def records(self):
        with self.lock: return copy.deepcopy(self.history + self.events)

    def require_terminal(self, application, job_id, status):
        self.check()
        rows = [row for row in self.records() if row['id'] == application and row['job_id'] == job_id]
        states = {row['delivery_status'] for row in rows}
        if not {'queued', 'submitting', status} <= states:
            raise QaError('ActualQueuedSubmittingAndTerminalCdcRequired')

    def close(self):
        self.stop.set()
        try:
            if self.connection is not None:
                try: self.connection.shutdown(socket.SHUT_RDWR)
                except OSError: pass
                self.connection.close(); self.connection = None
            if self.thread is not None:
                self.thread.join(5)
                if self.thread.is_alive(): raise QaError('OwnedCdcObserverCleanupFailed')
        finally: self.token = None
        if self.failure: raise QaError(self.failure)


class OriginalContainment:
    """Same original full verifier, before creation and after complete cleanup."""
    def __init__(self, data, runtime):
        self.data, self.runtime, self.baseline = data, runtime, None

    def run(self):
        from p6_restart_diagnosis_guest import containment
        observed = containment(self.data, self.runtime)
        summary = observed.get('containment', {})
        hba = observed.get('freshReadOnlyHBAProof', {})
        if (observed.get('status') != 'PASS' or summary.get('status') != 'PASS'
                or summary.get('tablesEach') != 62 or summary.get('orderedMD5Each') is not True
                or summary.get('sequencesEach') != 2 or summary.get('appRolePrivilegesEach') != 552
                or summary.get('approvedSchemaExceptionsEach') != 3 or summary.get('storageObjectsEach') != 73
                or summary.get('storageSHA256Match') is not True or summary.get('approvedP6RolesEach') != 2
                or summary.get('baseline552Unchanged') is not True
                or hba.get('status') != 'PASS' or hba.get('checks') != 112
                or any(observed.get(name, {}).get('passwordHashBytesCoveredByWholeTableFingerprints') is not True
                       for name in ('pristine', 'P5Fixture'))):
            raise QaError('OriginalFullContainmentMismatch_HardStop')
        identifiers = self.runtime['run'](['docker', 'container', 'ls', '--all', '--quiet', '--no-trunc']).splitlines()
        if len(set(identifiers)) != len(identifiers) or any(not re.fullmatch('[a-f0-9]{64}', item) for item in identifiers):
            raise QaError('OriginalContainerInventoryRequired')
        rows = json.loads(self.runtime['run'](['docker', 'inspect', *identifiers])) if identifiers else []
        if {row.get('Id') for row in rows} != set(identifiers): raise QaError('CompleteOriginalContainerReadbackRequired')
        snapshot = OwnedRuntime._original({row['Id']: row for row in rows})
        if self.baseline is None: self.baseline = snapshot
        elif snapshot != self.baseline: raise QaError('OriginalRuntimeIdentityChanged_HardStop')
        return {'status': 'PASS', 'tablesEach': 62, 'orderedMd5Each': True, 'sequencesEach': 2,
            'authHashParity': True, 'storageObjectsEach': 73, 'storageSha256Match': True,
            'appRolePrivilegesEach': 552, 'queueRolesEach': 2, 'hbaActualLoginChecks': 112,
            'approvedSchemaExceptionsEach': 3, 'originalContainersUnchanged': True,
            'sourceWrites': 0, 'pristineWrites': 0, 'fixtureWrites': 0}
