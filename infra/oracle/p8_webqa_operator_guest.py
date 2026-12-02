"""Concrete owned-QA guest operator. Library only; root supplies the held pipe.

Import/construction acquires no credentials and performs no I/O. The fixed
preclaim handshake precedes the non-reusable global family claim. All protocol
arguments/replies containing Basic credentials, links or JWTs remain in RAM.
This is not permission to replay any old native attempt or run against live data.
"""
from contextlib import redirect_stdout, redirect_stderr
import copy
import io
import json
import os
from pathlib import Path
import re
import stat
import types

from immutable_artifacts import Store, digest
from p8_upgrade_guest import MIGRATION_SHA256
from p8_webqa_guest import Fixture
from p8_webqa_controller import Authority, QaError, containment, lifecycle_result
from p8_webqa_actions_guest import (OwnedQaActions, GuardedQaRuntime, OriginalContainment,
    decoded_env, _json, _read_fixed, _memory)
from p8_webqa_runtime_guest import ROOT, ORDER, MIB, create_arguments, _mounts
import p8_webqa_config as config
import p8_webqa_edge as edge
import p8_webqa_realtime as realtime
from p8_webqa_browser_bridge import (OwnedBrowserRpc, decode_frame, encode_frame,
    write_all, private_binding, MAX_FRAME)

FAMILY = ROOT / '.env.p8-webqa-operator-current01'
OPS = ('preflight', 'full-containment', 'prepare-fixture', 'start-owned', 'sdk', 'forward-target',
    'private-binding', 'accept-browser-receipt', 'lifecycle', 'restart', 'stop-owned',
    'clean-queue', 'destroy-clone', 'clean-files', 'finalise')
CLEANUP = ('stop-owned', 'clean-queue', 'destroy-clone', 'clean-files')
SEQUENCE = ('preflight', 'full-containment', 'prepare-fixture', 'start-owned', 'sdk',
    'forward-target', 'private-binding', 'accept-browser-receipt', 'lifecycle', 'restart', 'lifecycle',
    'stop-owned', 'clean-queue', 'destroy-clone', 'clean-files', 'full-containment', 'finalise')


def frame(value, source, slot, expected):
    if (type(value) is not dict or set(value) != {'version', 'type', 'id', 'sourceSHA', 'slot', 'operation', 'args'}
            or type(value.get('version')) is not int or value['version'] != 1 or value.get('type') != 'control'
            or type(value.get('id')) is not int or value['id'] != expected or not 1 <= expected <= 32
            or value.get('sourceSHA') != source or value.get('slot') != slot or value.get('operation') not in OPS
            or type(value.get('args')) is not dict):
        raise QaError('ExactOwnedControlFrameRequired')
    op, args = value['operation'], value['args']
    keys = {'private-binding': {'tunnel'}, 'accept-browser-receipt': {'receipt'}}.get(op, set())
    if set(args) != keys: raise QaError('FixedOwnedControlArgumentsRequired')
    if op == 'private-binding':
        tunnel = args['tunnel']
        if (type(tunnel) is not dict or set(tunnel) != {'host', 'port', 'fixture'}
                or tunnel.get('host') != '127.0.0.1' or tunnel.get('fixture') != 'webqa01'
                or type(tunnel.get('port')) is not int or not 1024 <= tunnel['port'] <= 65535):
            raise QaError('FixedHostAttestedLoopbackDtoRequired')
    if op == 'accept-browser-receipt' and type(args['receipt']) is not dict:
        raise QaError('HeldBrowserReceiptRequired')
    return op, args


def _exclusive(path, body, mode, uid=1002):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    try:
        os.fchown(fd, uid, uid)
        with os.fdopen(fd, 'wb', closefd=False) as output:
            output.write(body); output.flush(); os.fsync(output.fileno())
        os.fchmod(fd, mode)
    finally: os.close(fd)


class Stages:
    """Distinct two-digit exclusive stages; every pending stage is sealed."""
    def __init__(self, store):
        self.store, self.number, self.previous = store, 0, None
        self.pending, self.anchors = [], {}

    def new(self, name):
        if type(name) is not str or not re.fullmatch('[a-z][a-z0-9-]{0,44}', name) or self.number >= 99:
            raise QaError('BoundedExclusiveOperatorStageRequired')
        # Every operation begins with a fresh check of all sealed artifacts,
        # not merely the newest manifest or a cached successful projection.
        for anchor in self.anchors.values(): self.store.verify(anchor['stage'], anchor['sha256'])
        self.number += 1
        stage = self.store.stage(f'{self.number:02d}-' + name)
        self.pending.append(stage)
        return stage

    def seal(self, stage):
        if stage in self.anchors: return self.anchors[stage]
        if stage not in self.pending: raise QaError('KnownOpenOperatorStageRequired')
        sha = self.store.seal(stage, previous=self.previous)
        self.store.verify(stage.name, sha)
        self.previous = sha; self.pending.remove(stage)
        self.anchors[stage] = {'stage': stage.name, 'sha256': sha}
        return self.anchors[stage]

    def seal_pending(self):
        for stage in tuple(self.pending): self.seal(stage)


class GuestSession:
    def __init__(self, data, runtime, authority, migration):
        # Owning root context only, never protocol-supplied programs/data/keys.
        if type(data) is not dict or type(runtime) is not dict or type(authority) is not dict:
            raise QaError('OwningGuestProgramContextRequired')
        self.source, self.slot = authority.get('sourceSHA'), authority.get('slot')
        Authority(self.source, self.slot, authority.get('approval')).validate()
        anchors = authority.get('nativeImageAnchors')
        if (type(anchors) is not dict or set(anchors) != {'web', 'worker', 'post'}
                or any(type(value) is not str or not re.fullmatch('[a-f0-9]{64}', value) for value in anchors.values())):
            raise QaError('ExactSourceImageManifestAnchorsRequired')
        if (data.get('qaSourceSHA') != self.source or self.source == config.BUILD_SHA
                or type(migration) is not str or digest(migration.encode()) != MIGRATION_SHA256):
            raise QaError('CurrentSourceAndExactReviewed025Required')
        self.images = config.image_pair(data['webQaImages'], expected_source_sha=self.source)
        self.data, self.runtime, self.authority, self.migration = data, runtime, copy.deepcopy(authority), migration
        self.store = self.stages = self.fixture = self.actions = self.rpc = None
        self.original = OriginalContainment(data, runtime)
        self.preflight_runtime = None; self.gateway = None
        self.next_id, self.position = 1, 0
        self.failed, self.closed, self.opened = False, False, False
        self.owned_intent = False; self.before = self.after = None
        self.configuration = None; self.forward = self.binding = None
        self.proofs, self.cleanup, self.issues = {}, {}, []
        self.cleanup_attempted = set()
        self.final = None; self.final_anchor = None

    def open(self):
        if self.opened or self.store is not None: raise QaError('GuestSessionAlreadyOpened_NoReplay')
        parent = ROOT.lstat()
        if (ROOT.absolute() != ROOT.resolve() or not stat.S_ISDIR(parent.st_mode)
                or parent.st_uid not in (0, 1002) or stat.S_IMODE(parent.st_mode) & 0o022):
            raise QaError('FixedPrivateOperatorParentRequired')
        # Across ALL SHAs, not merely one source prefix. Never delete/release.
        _exclusive(FAMILY, _json({'version': 1, 'sourceSHA': self.source, 'slot': self.slot,
            'scope': 'ONE_OWNED_QA_FAMILY_ONLY', 'retryAllowed': False}), 0o600)
        Store._sync(ROOT)
        root = ROOT / ('.env.p8-webqa-operator-' + self.source[:12] + '-' + self.slot)
        root.mkdir(mode=0o700); os.chown(root, 1002, 1002)
        self.store = Store(root, uid=1002); self.stages = Stages(self.store); self.opened = True
        stage = self.stages.new('owner-source-slot')
        self.store.put(stage, 'result.json', _json({'version': 1, 'sourceSHA': self.source, 'slot': self.slot,
            'scope': 'OWNED_DISPOSABLE_STAGING_ONLY', 'nativeFamilyClaimedOnce': True,
            'ownerApprovalConstraint': 'NEW_WRITABLE_QA_REHEARSAL_ONLY', 'cutover': False}))
        self.stages.seal(stage)

    def _step(self, operation, action, project=lambda v: v):
        stage = self.stages.new(operation)
        self.store.put(stage, 'intent.json', _json({'operation': operation, 'sourceSHA': self.source,
            'slot': self.slot, 'retryAllowed': False, 'argumentsRecorded': False}))
        stdout, stderr = io.StringIO(), io.StringIO()
        try:
            with redirect_stdout(stdout), redirect_stderr(stderr): value = action()
            safe = project(value)
            self.store.put(stage, 'result.json', _json(safe))
            return value, stage
        except BaseException as error:
            self.store.put(stage, 'result.json', _json({'status': 'FAIL', 'code': str(error)
                if type(error) is QaError else 'OwnedOperatorStepFailed_RawWithheld', 'rawOutputWithheld': True}))
            raise
        finally:
            self.store.put(stage, 'capture.json', _json({'stdoutBytes': len(stdout.getvalue().encode()),
                'stdoutSHA256Prefix': digest(stdout.getvalue().encode())[:16],
                'stderrBytes': len(stderr.getvalue().encode()), 'stderrSHA256Prefix': digest(stderr.getvalue().encode())[:16],
                'rawOutputWithheld': True}))
            stdout.close(); stderr.close(); self.stages.seal_pending()

    def _preflight(self):
        # No Fixture is constructed here: its preflight requires a clone.
        holder = types.SimpleNamespace(data=self.data, images=self.images, source_sha=self.source)
        rt = GuardedQaRuntime(holder, {}, self.authority)
        rt.source_sha, rt.slot = self.source, self.slot
        rt._verify_images()
        network, rt.subnet, gateway = rt._network(); rt.network_id = network['Id']
        rt._certificates()  # Metadata only; no private-key bytes/hash.
        plan = edge.add_to_compose(realtime.add_to_compose(
            config.compose(self.images, self.data['p4']['pins'], expected_source_sha=self.source),
            self.data['p4']['pins']['realtime']), self.data['p4']['pins']['caddy'])
        if set(plan['services']) != set(ORDER): raise QaError('AllTenPrivateOwnedServicesRequired')
        for name, service in plan['services'].items():
            create_arguments(name, service, self.source, self.slot)
            rows = rt._json_docker(['image', 'inspect', service['image']])
            if (type(rows) is not list or len(rows) != 1 or rows[0].get('Os') != 'linux'
                    or rows[0].get('Architecture') != 'arm64'
                    or not re.fullmatch('sha256:[a-f0-9]{64}', rows[0].get('Id', ''))
                    or name in ('web', 'worker') and rows[0]['Id'] != self.images[name]
                    or set(rows[0].get('Config', {}).get('Volumes') or {}) - set(_mounts(service))):
                raise QaError('ActualLocalPinnedArmImagesRequired')
        rows = rt._containers()
        names = {row['container_name'] for row in plan['services'].values()} | {realtime.ALIAS}
        if any(row['Name'].lstrip('/') in names or names & set(
                row['NetworkSettings'].get('Networks', {}).get(config.NETWORK, {}).get('Aliases') or []) for row in rows.values()):
            raise QaError('NoExistingOwnedNameOrAliasMayBeAdopted')
        if ((ROOT / 'data/p8-webqa01').exists() or (ROOT / 'data/p8-webqa01').is_symlink()
                or (ROOT / 'p8-webqa01-compose.json').exists() or tuple(ROOT.glob('.env.p8-webqa01-*'))):
            raise QaError('OwnedFixturePathsMustBeAbsent_NoOverwrite')
        old = decoded_env(_read_fixed(ROOT / '.env.p5-web', 1002, 0o600))
        if (old.get('IR35_READ_ONLY') != 'true' or old.get('APPLICATION_WORKER_ACCEPT_JOBS') != 'false'
                or old.get('APPLY_RUNNER') != 'mock'):
            raise QaError('OriginalReadOnlyMockAcceptanceFalseRequired')
        # Existing read-only native isolation/sink checks, never P6 run_case.
        from p6_restart_diagnosis_guest import external_isolation
        isolation = external_isolation(self.data, self.runtime)
        if (isolation.get('status') != 'PASS' or isolation.get('APPLY_RUNNER') != 'mock'
                or isolation.get('APPLICATION_WORKER_ACCEPT_JOBS') != 'false'
                or isolation.get('smtp', {}).get('status') != 'PASS'):
            raise QaError('ActualOriginalMockAndSmtpSinkIsolationRequired')
        _memory(sum(int(service['mem_limit'][:-1]) * MIB for service in plan['services'].values()))
        self.preflight_runtime, self.gateway = rt, str(gateway)
        return {'status': 'PASS', 'sourceSHA': self.source, 'slot': self.slot,
            'freshOwnerAuthorityVerified': True, 'slotUnused': True, 'immutableImagesVerified': True,
            'networkInternal': True, 'certificateCustodyVerified': True, 'twoGiBHeadroom': True,
            'publicPorts': 0, 'originalRuntimeReadOnly': True, 'acceptJobs': False,
            'applyRunner': 'mock', 'smtpSink': True, 'liveProvidersConfigured': False}

    def _prepare(self):
        self.owned_intent = True  # Before even an ambiguous Fixture constructor.
        self.fixture = Fixture(self.data, self.runtime, self.store)
        stage = self.stages.new('clone')
        clone = self.fixture.create_clone(stage)
        if (clone.get('status') != 'PASS' or clone.get('baselineExact') is not True
                or clone.get('cloneRoleDenials', {}).get('status') != 'PASS'
                or clone['cloneRoleDenials'].get('deniedLogins') != 8):
            raise QaError('ActualCloneBaselineAndEightDenialsRequired')
        stage = self.stages.new('upgrade025')
        upgrade = self.fixture.apply_reviewed_upgrade(stage, self.migration)
        if (upgrade.get('status') != 'PASS' or upgrade.get('queueCloneBoundary', {}).get('status') != 'PASS'
                or upgrade['queueCloneBoundary'].get('deniedLogins') != 8):
            raise QaError('ActualReviewed025AndEightDenialsRequired')
        copied = self.fixture.copy_storage(self.stages.new('storage'))
        if copied.get('status') != 'PASS' or copied.get('objects') != 73 or copied.get('sha256AndHeadersExact') is not True:
            raise QaError('ActualExact73OwnedStorageCopyRequired')
        stage = self.stages.new('configuration')
        conf = self.fixture.write_configuration(stage, private_gateway=self.gateway)
        if (conf.get('status') != 'PASS' or conf.get('realtimeConfigured') is not True
                or conf.get('publicPorts') != 0 or conf.get('servicesStarted') != 0):
            raise QaError('ActualUnstartedPrivateConfigurationRequired')
        # Actions._anchor verifies THIS configuration.json and THIS manifest.
        self.configuration = conf; self.authority['fixtureAnchor'] = self.stages.seal(stage)
        rt = GuardedQaRuntime(self.fixture, conf, self.authority)
        self.actions = OwnedQaActions(self.fixture, rt, self.stages.new, self.authority)
        self.rpc = OwnedBrowserRpc(self.actions, self.source, self.slot)
        return {'status': 'PASS', 'baselineExact': True, 'reviewed025': True, 'storageObjects': 73,
            'queueCloneDenials': 8, 'privateEdge': True, 'realtimeOwnedClone': True}

    def _forward_target(self):
        row = self.actions.owned('caddy')
        network = row['NetworkSettings']['Networks'][config.NETWORK]
        # OwnedQaActions.owned independently validates ID/image/config/IP/network.
        result = {'containerId': row['Id'], 'containerName': row['Name'].lstrip('/'),
            'sourceSHA': self.source, 'network': config.NETWORK, 'ip': network['IPAddress'],
            'port': 8443, 'fixture': 'webqa01'}
        self.forward = copy.deepcopy(result)
        return result

    def _private_binding(self, tunnel):
        before = copy.deepcopy(self.forward)
        if before is None or self._forward_target() != before: raise QaError('OwnedForwardDestinationChanged')
        # Host must have independently held/pinned SSH and verified Windows TLS.
        # Guest accepts only a fixed loopback DTO, never claims those host facts.
        self.authority['attestedTunnel'] = copy.deepcopy(tunnel)
        self.actions.authority['attestedTunnel'] = copy.deepcopy(tunnel)
        value = {'version': 1, 'scope': 'OWNED_DISPOSABLE_STAGING_ONLY', 'sourceSHA': self.source,
            'slot': self.slot, 'fixture': 'webqa01', 'origin': 'https://staging.ir35careers.com',
            'account': 'anvesh.mannuru+ir35test@gmail.com', 'database': self.fixture.target,
            'tunnel': copy.deepcopy(tunnel), 'images': {name: {'sourceSHA': self.source, 'digest': self.images[name]}
                for name in ('web', 'worker')}, 'baselineManifestSHA256': self.authority['baselineAnchor']['sha256'],
            'fixtureManifestSHA256': self.authority['fixtureAnchor']['sha256'], 'originalRuntimeReadOnly': True,
            'cloneHbaDenials': 8, 'applyRunner': 'mock', 'smtpSink': True, 'acceptJobs': False,
            'liveProvidersConfigured': False, 'publicPorts': 0,
            'credentials': {'username': 'ir35', 'password': self.actions.values['STAGING_BASIC_PASSWORD']}}
        private_binding(value)
        self.binding = value
        return value

    def _full_containment(self):
        value = containment(self.original.run())
        if self.before is None:
            if self.fixture is not None: raise QaError('OriginalContainmentMustPrecedeFixture')
            self.before = value
        else:
            if set(self.cleanup) != set(CLEANUP) or any(value.get('status') != 'PASS' for value in self.cleanup.values()):
                raise QaError('EveryOwnedCleanupBeforeOriginalFullContainmentRequired')
            self.after = value
        return value

    def _cleanup_one(self, operation):
        if operation in self.cleanup: return self.cleanup[operation]
        if operation in self.cleanup_attempted: raise QaError('OwnedCleanupAttemptConsumed_NoRetry')
        self.cleanup_attempted.add(operation)
        if not self.owned_intent:
            value = {'status': 'PASS', **{'stop-owned': {'ownedContainersAbsent': True, 'originalContainersUnchanged': True},
                'clean-queue': {'ownedRowsAbsent': True, 'preexistingRowsUnchanged': True},
                'destroy-clone': {'databaseAbsent': True},
                'clean-files': {'ownedFilesAbsent': True, 'ownedStorageAbsent': True, 'unrelatedPathsChanged': 0}}[operation]}
        elif operation == 'stop-owned':
            if self.actions is None:
                # No runtime construction/start/setup before configuration PASS.
                # A failed prepare is retained, not guessed safe for deletion.
                raise QaError('PartialPreparationRetained_NoUnprovenCleanup')
            value = self.actions.stop_owned()
        elif operation == 'clean-queue':
            if self.cleanup.get('stop-owned', {}).get('status') != 'PASS': raise QaError('ActualOwnedStopRequired')
            value = self.actions.clean_queue()
        elif operation == 'destroy-clone':
            if any(self.cleanup.get(name, {}).get('status') != 'PASS' for name in ('stop-owned', 'clean-queue')):
                raise QaError('NoDropWhileRuntimeOrQueueUncertain')
            value = self.fixture.destroy_disconnected_database(self.stages.new('destroy-owned-clone'))
        else:
            if self.cleanup.get('destroy-clone', {}).get('databaseAbsent') is not True: raise QaError('ActualCloneAbsentRequired')
            value = self.actions.clean_files()
        expected = {'stop-owned': ('ownedContainersAbsent', 'originalContainersUnchanged'),
            'clean-queue': ('ownedRowsAbsent', 'preexistingRowsUnchanged'), 'destroy-clone': ('databaseAbsent',),
            'clean-files': ('ownedFilesAbsent', 'ownedStorageAbsent')}[operation]
        if value.get('status') != 'PASS' or any(value.get(key) is not True for key in expected):
            raise QaError('ActualOwnedCleanupProofRequired')
        if operation == 'clean-files' and value.get('unrelatedPathsChanged') != 0:
            raise QaError('UnrelatedPathsChanged_HardStop')
        self.cleanup[operation] = value
        return value

    def _perform(self, operation, args):
        if operation == 'preflight': return self._preflight()
        if operation == 'full-containment': return self._full_containment()
        if operation == 'prepare-fixture': return self._prepare()
        if operation == 'start-owned': return self.actions.start_owned()
        if operation == 'sdk': return self.actions.sdk_gate()
        if operation == 'forward-target': return self._forward_target()
        if operation == 'private-binding': return self._private_binding(args['tunnel'])
        if operation == 'accept-browser-receipt':
            if self.rpc.sequence.position != 11 or self.rpc.failed:
                raise QaError('AllActualBrowserRpcBeforeCompletionReceiptRequired')
            self.actions.accept_browser_receipt(args['receipt'])
            return {'status': 'PASS', 'sixActualBrowserReloads': True, 'heldChildClosed': True}
        if operation == 'lifecycle': return lifecycle_result(self.actions.lifecycle_proof())
        if operation == 'restart': return self.actions.restart_proof()
        if operation in CLEANUP: return self._cleanup_one(operation)
        raise QaError('FixedOperatorOperationRequired')

    @staticmethod
    def _project(operation, value):
        if operation == 'private-binding':
            return {'status': 'PASS', 'bindingValidatedInRam': True, 'credentialsPersisted': False,
                'guestClaimsWindowsTls': False}
        if operation == 'forward-target':
            return {'status': 'PASS', 'ownedCaddyReadBack': True, 'publicPorts': 0, 'originalEdgeRetargeted': False}
        if type(value) is not dict or value.get('status') != 'PASS':
            raise QaError('ConcreteGuestActionDidNotPass')
        return value

    def dispatch(self, request):
        if not self.opened or self.closed or self.failed: raise QaError('OpenUnfailedOwnedSessionRequired')
        if type(request) is dict and request.get('type') == 'rpc':
            if self.binding is None or self.position != SEQUENCE.index('accept-browser-receipt'):
                self.failed = True; self.issues.append('BrowserRpcOutsideOwnedWindow')
                raise QaError('BrowserRpcOnlyInsideHeldBrowserWindow')
            # Only safe operation metadata; token/link/result is never journalled.
            try:
                result, unused = self._step('browser-rpc', lambda: self.rpc.dispatch(request),
                    lambda value: {'status': 'PASS', 'operation': value['operation'], 'privatePayloadPersisted': False})
                return result
            except BaseException:
                self.failed = True; raise
        try:
            operation, args = frame(request, self.source, self.slot, self.next_id)
            self.next_id += 1
            if self.position >= len(SEQUENCE) or operation != SEQUENCE[self.position]:
                raise QaError('OwnedControlOrderingRequired_NoRetry')
        except BaseException:
            self.failed = True; self.issues.append('OwnedControlProtocolRejected'); raise
        self.position += 1
        if operation == 'finalise':
            self._step('finalise', lambda: {'status': 'PASS', 'finalisationRequested': True,
                'separateConcreteAttestationRequired': True})
            result = self.close()
            return self._reply(request, {'attestation': result})
        try:
            value, stage = self._step(operation, lambda: self._perform(operation, args),
                lambda v: self._project(operation, v))
            if operation == 'full-containment' and self.authority.get('baselineAnchor') is None:
                self.authority['baselineAnchor'] = self.stages.anchors[stage]
            if operation not in ('private-binding', 'forward-target'):
                self.proofs[operation + ('-after' if operation == 'full-containment' and self.after else '')] = copy.deepcopy(value)
            return self._reply(request, value)
        except BaseException:
            self.failed = True; self.issues.append('OwnedControlFailed_' + operation); raise

    def _reply(self, request, result):
        return {'version': 1, 'type': 'control-reply', 'id': request['id'], 'sourceSHA': self.source,
            'slot': self.slot, 'operation': request['operation'], 'ok': True, 'result': result}

    def close(self):
        if self.closed: return self.final
        if not self.opened: raise QaError('OpenedOperatorJournalRequired')
        self.closed = True
        try:
            if self.position != len(SEQUENCE): self.issues.append('IncompleteOwnedControlSequence')
            # No force-disconnect, unpause, broad rm or removal of old evidence.
            for operation in CLEANUP:
                if operation in self.cleanup: continue
                if operation in self.cleanup_attempted:
                    self.issues.append('OwnedCleanupAttemptFailed_' + operation); continue
                try: self._step(operation, lambda op=operation: self._cleanup_one(op))
                except BaseException: self.issues.append('OwnedCleanupFailed_' + operation)
            if self.before is not None and self.after is None:
                try: self._step('full-containment-after', self._full_containment)
                except BaseException: self.issues.append('OriginalFullContainmentAfterFailed_HardStop')
            complete = (not self.failed and not self.issues and self.position == len(SEQUENCE)
                and self.before is not None and self.after is not None
                and self.actions is not None and self.actions.browser_receipt is not None
                and self.rpc is not None and not self.rpc.failed and self.rpc.sequence.position == 11
                and all(name in self.proofs for name in ('start-owned', 'sdk', 'accept-browser-receipt', 'lifecycle', 'restart')))
            self.final = {'status': 'PASS' if complete else 'FAIL', 'scope': 'OWNED_DISPOSABLE_STAGING_ONLY',
                'sourceSHA': self.source, 'slot': self.slot, 'nativeActionsCompleted': complete,
                'browserReceiptBound': self.actions is not None and self.actions.browser_receipt is not None,
                'browserRpcOperations': self.rpc.sequence.position if self.rpc else 0,
                'fullOriginalContainmentBefore': self.before is not None,
                'fullOriginalContainmentAfter': self.after is not None,
                'beforeContainment': copy.deepcopy(self.before), 'afterContainment': copy.deepcopy(self.after),
                'baselineAnchor': copy.deepcopy(self.authority.get('baselineAnchor')),
                'fixtureAnchor': copy.deepcopy(self.authority.get('fixtureAnchor')),
                'nativeImageAnchors': copy.deepcopy(self.authority.get('nativeImageAnchors')),
                'sdkGate': copy.deepcopy(self.proofs.get('sdk')), 'lifecycle': copy.deepcopy(self.proofs.get('lifecycle')),
                'restart': copy.deepcopy(self.proofs.get('restart')),
                'browserCompletionSHA256': digest(_json(self.actions.browser_receipt))
                    if self.actions is not None and self.actions.browser_receipt is not None else None,
                'cleanup': {name: value.get('status') for name, value in self.cleanup.items()},
                'issues': list(dict.fromkeys(self.issues)), 'phaseComplete': False, 'cutover': False,
                'googleLoginProven': False, 'realSmtpProven': False, 'signupNewUserProven': False}
            stage = self.stages.new('final-attestation')
            self.store.put(stage, 'result.json', _json(self.final)); self.final_anchor = self.stages.seal(stage)
            self.stages.seal_pending()
            self.final = self.final | {'anchor': self.final_anchor}
            return self.final
        finally:
            self.binding = None
            if self.actions is not None:
                self.actions.cdc_token = None
                # Existing VM protected env files remain under their original
                # custody; remove only RAM copies held for this operator.
                self.actions.values = {}; self.actions.basic = self.actions.gate = None

    def serve(self, reader, writer):
        normal = False
        try:
            while not self.closed:
                body = reader.readline(MAX_FRAME + 1)
                if not body: break
                value = decode_frame(body)
                try: reply = self.dispatch(value)
                except BaseException:
                    self.failed = True
                    if type(value) is dict and value.get('type') == 'control':
                        reply = {'version': 1, 'type': 'control-reply', 'id': value.get('id')
                            if type(value.get('id')) is int and 1 <= value['id'] <= 32 else 0,
                            'sourceSHA': self.source, 'slot': self.slot, 'operation': value.get('operation')
                            if value.get('operation') in OPS else 'rejected', 'ok': False,
                            'code': 'OwnedControlFailed_RawWithheld_NoRetry'}
                        write_all(writer, encode_frame(reply))
                    elif type(value) is dict and value.get('type') == 'rpc':
                        reply = {'version': 1, 'type': 'reply', 'id': value.get('id')
                            if type(value.get('id')) is int and 1 <= value['id'] <= 32 else 0,
                            'sourceSHA': self.source, 'slot': self.slot, 'operation': value.get('operation')
                            if value.get('operation') in ('attest', 'sinkLink', 'requestMagicLink', 'beginCdc', 'terminal') else 'rejected',
                            'ok': False, 'code': 'OwnedBrowserRpcFailed_RawWithheld_NoRetry'}
                        write_all(writer, encode_frame(reply))
                    break
                write_all(writer, encode_frame(reply))
                if self.closed:
                    normal = True
        except BaseException:
            self.failed = True; self.issues.append('OwnedPipeFailed_RawWithheld')
        finally:
            if not normal:
                self.failed = True; self.issues.append('UnexpectedOwnedPipeEnd')
            result = self.close()
            if not normal:
                write_all(writer, encode_frame({'version': 1, 'type': 'attestation', 'sourceSHA': self.source,
                    'slot': self.slot, 'result': result}))
        return result


def serve_preclaimed(session, reader, writer, *, activate_runtime=None):
    """Root's held SSH program calls this only after verified source bootstrap."""
    if activate_runtime is not None and not callable(activate_runtime):
        raise QaError('FixedOriginalCustodyActivatorRequired')
    write_all(writer, encode_frame({'version': 1, 'type': 'preclaim-ready', 'sourceSHA': session.source, 'slot': session.slot}))
    begin = decode_frame(reader.readline(MAX_FRAME + 1))
    if (type(begin) is not dict or set(begin) != {'version', 'type', 'sourceSHA', 'slot'}
            or type(begin.get('version')) is not int or begin['version'] != 1 or begin.get('type') != 'begin'
            or begin.get('sourceSHA') != session.source or begin.get('slot') != session.slot):
        raise QaError('RootLocalClaimThenExactBeginRequired_NoGuestClaim')
    if activate_runtime is not None:
        try: activate_runtime()
        except BaseException:
            raise QaError('OriginalGuestCustodyActivationFailed_RawWithheld') from None
    session.open()
    write_all(writer, encode_frame({'version': 1, 'type': 'begun', 'sourceSHA': session.source, 'slot': session.slot}))
    return session.serve(reader, writer)
