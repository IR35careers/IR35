"""Fixed RAM-only browser RPC and local headed-child pump.

Imported only by the future owning native CLI after its existing pinned-SSH,
source, fixture and tunnel attestations. There is no credential acquisition,
SSH launch, default executable entrypoint or native phase signoff here.
"""
from dataclasses import dataclass
import copy
import ctypes
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading
import time
import uuid
from urllib.parse import parse_qs, urlsplit

MAX_FRAME = 32768
SOURCE = re.compile(r'[a-f0-9]{40}')
SLOT = re.compile(r'writable-qa-[0-9]{8}t[0-9]{6}z-[a-f0-9]{8}')
ACCOUNT = 'anvesh.mannuru+ir35test@gmail.com'
ORIGIN = 'https://staging.ir35careers.com'
JOBS = tuple('00000000-0000-4000-8000-00000000a00' + str(i) for i in range(1, 7))
JOURNEYS = ('recovery', 'password-login', 'magic-link', 'job-search', 'job-page',
            'save-job', 'mock-apply', 'account', 'dashboard', 'sitemap', 'robots', 'llms')
FAILURES = (None, 'mock_ats_http_500', 'mock_ats_timeout', 'mock_unknown_outcome',
            'mock_captcha_required', 'mock_input_required')
NODE = r'C:\ir35-tools\node22-20261126\runtime\node-v22.23.5-win-x64\node.exe'
REPO = Path(__file__).resolve().parents[2]


class BrowserBridgeError(RuntimeError):
    """Fixed codes only; never include a request, token, link or raw exception."""


def _exact(value, keys):
    if type(value) is not dict or set(value) != set(keys):
        raise BrowserBridgeError('ExactBrowserFrameFieldsRequired')


def _identity(source, slot):
    if (type(source) is not str or not SOURCE.fullmatch(source)
            or type(slot) is not str or not SLOT.fullmatch(slot)):
        raise BrowserBridgeError('ExactBrowserRunIdentityRequired')


def _sha(value):
    return type(value) is str and re.fullmatch('[a-f0-9]{64}', value)


def _same(value, expected):
    if type(value) is not type(expected):
        return False
    if type(expected) is dict:
        return set(value) == set(expected) and all(_same(value[k], v) for k, v in expected.items())
    return value == expected


def public_binding(value):
    required = ('version', 'scope', 'slot', 'sourceSHA', 'fixture', 'origin', 'account',
                'database', 'tunnel', 'images', 'baselineManifestSHA256', 'fixtureManifestSHA256',
                'originalRuntimeReadOnly', 'cloneHbaDenials', 'applyRunner', 'smtpSink',
                'acceptJobs', 'liveProvidersConfigured', 'publicPorts')
    _exact(value, required)
    _identity(value['sourceSHA'], value['slot'])
    facts = {'version': 1, 'scope': 'OWNED_DISPOSABLE_STAGING_ONLY', 'fixture': 'webqa01',
             'origin': ORIGIN, 'account': ACCOUNT, 'originalRuntimeReadOnly': True,
             'cloneHbaDenials': 8, 'applyRunner': 'mock', 'smtpSink': True,
             'acceptJobs': False, 'liveProvidersConfigured': False, 'publicPorts': 0}
    if any(type(value[k]) is not type(v) or value[k] != v for k, v in facts.items()):
        raise BrowserBridgeError('OwnedPrivateMockBindingRequired')
    if (type(value['database']) is not str
            or not re.fullmatch(r'ir35_p4_[0-9]{8}t[0-9]{6}z_[a-f0-9]{8}_p8_webqa01', value['database'])
            or not _sha(value['baselineManifestSHA256']) or not _sha(value['fixtureManifestSHA256'])):
        raise BrowserBridgeError('ExactOwnedCloneManifestRequired')
    _exact(value['tunnel'], ('host', 'port', 'fixture'))
    tunnel = value['tunnel']
    if (tunnel['host'] != '127.0.0.1' or tunnel['fixture'] != 'webqa01'
            or type(tunnel['port']) is not int or not 1024 <= tunnel['port'] <= 65535):
        raise BrowserBridgeError('AttestedLoopbackTunnelRequired')
    _exact(value['images'], ('web', 'worker'))
    for item in value['images'].values():
        _exact(item, ('sourceSHA', 'digest'))
        if (item['sourceSHA'] != value['sourceSHA'] or type(item['digest']) is not str
                or not re.fullmatch('sha256:[a-f0-9]{64}', item['digest'])):
            raise BrowserBridgeError('ExactSourceImageBindingRequired')
    return value


def private_binding(value):
    if type(value) is not dict or 'credentials' not in value:
        raise BrowserBridgeError('PrivateBindingRequired')
    public_binding({k: v for k, v in value.items() if k != 'credentials'})
    _exact(value['credentials'], ('username', 'password'))
    if (value['credentials']['username'] != 'ir35' or type(value['credentials']['password']) is not str
            or not re.fullmatch('[a-f0-9]{48}', value['credentials']['password'])):
        raise BrowserBridgeError('ExistingBasicCredentialShapeRequired')
    return value


def _pairs(items):
    result = {}
    for name, value in items:
        if name in result:
            raise BrowserBridgeError('DuplicateBrowserJsonFieldRejected')
        result[name] = value
    return result


def decode_frame(body):
    if type(body) is not bytes or not body.endswith(b'\n') or len(body) > MAX_FRAME:
        raise BrowserBridgeError('BoundedBrowserFrameRequired')
    try:
        value = json.loads(body.decode('utf-8'), object_pairs_hook=_pairs,
                           parse_constant=lambda unused: (_ for _ in ()).throw(ValueError()))
    except BrowserBridgeError:
        raise
    except (ValueError, UnicodeError):
        raise BrowserBridgeError('BrowserFrameJsonRejected_RawWithheld') from None
    return value


def encode_frame(value):
    try:
        body = (json.dumps(value, separators=(',', ':'), allow_nan=False) + '\n').encode()
    except (TypeError, ValueError):
        raise BrowserBridgeError('BrowserFrameEncodingRejected') from None
    if len(body) > MAX_FRAME:
        raise BrowserBridgeError('BoundedBrowserFrameRequired')
    return body


def write_all(writer, body):
    """Raw FileIO.write may be short. Complete one bounded frame before read.

    Only exact positive integer byte progress is valid; never assume a boolean,
    None or zero means the bytes were queued. No frame/error value is logged.
    """
    if type(body) is not bytes or not body.endswith(b'\n') or not 0 < len(body) <= MAX_FRAME:
        raise BrowserBridgeError('BoundedPrivateWriteFrameRequired')
    offset = 0
    try:
        while offset < len(body):
            remaining = len(body) - offset
            written = writer.write(memoryview(body)[offset:])
            if type(written) is not int or not 0 < written <= remaining:
                raise BrowserBridgeError('PrivateFrameWriteProgressRejected')
            offset += written
        writer.flush()
    except BaseException:
        raise BrowserBridgeError('PrivateFrameWriteFailed_RawWithheld') from None
    return offset


def request_frame(value, source, slot, next_id):
    _exact(value, ('version', 'type', 'id', 'sourceSHA', 'slot', 'operation', 'args'))
    _identity(source, slot)
    if (value['version'] != 1 or type(value['version']) is not int or value['type'] != 'rpc'
            or type(value['id']) is not int or value['id'] != next_id or not 1 <= next_id <= 16
            or value['sourceSHA'] != source or value['slot'] != slot):
        raise BrowserBridgeError('BrowserRpcIdentityOrSequenceRejected')
    operation, args = value['operation'], value['args']
    if operation == 'attest':
        _exact(args, ('binding',)); public_binding(args['binding'])
        if args['binding']['sourceSHA'] != source or args['binding']['slot'] != slot:
            raise BrowserBridgeError('BrowserAttestationIdentityRejected')
    elif operation == 'sinkLink':
        _exact(args, ('kind',))
        if args['kind'] not in ('recovery', 'magiclink'):
            raise BrowserBridgeError('NamedSinkOperationRequired')
    elif operation == 'requestMagicLink':
        _exact(args, ())
    elif operation == 'beginCdc':
        _exact(args, ('accessToken',))
        token = args['accessToken']
        if (type(token) is not str or not 32 <= len(token) <= 8192
                or not re.fullmatch(r'[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+', token)):
            raise BrowserBridgeError('BoundedOwnedUserJwtRequired')
    elif operation == 'terminal':
        _exact(args, ('jobId',))
        if args['jobId'] not in JOBS:
            raise BrowserBridgeError('CanonicalMockJobRequired')
    else:
        raise BrowserBridgeError('BrowserRpcOperationRejected')
    return operation, args


def _link(value, kind):
    if type(value) is not str or len(value) > 4096 or re.search(r'[\r\n\\\x00]', value):
        raise BrowserBridgeError('OwnedSinkLinkRejected')
    try:
        url = urlsplit(value); params = parse_qs(url.query, keep_blank_values=True, strict_parsing=True)
        if (url.scheme != 'https' or url.netloc != 'api-staging.ir35careers.com'
                or url.path != '/auth/v1/verify' or url.fragment
                or set(params) != {'token', 'type', 'redirect_to'}
                or any(len(item) != 1 for item in params.values())
                or not re.fullmatch('[a-f0-9]{56}', params['token'][0]) or params['type'] != [kind]):
            raise ValueError()
        redirect = urlsplit(params['redirect_to'][0])
        query = parse_qs(redirect.query, keep_blank_values=True, strict_parsing=True)
        if (redirect.scheme != 'https' or redirect.netloc != 'staging.ir35careers.com'
                or redirect.path != '/auth/callback' or redirect.fragment or set(query) != {'next'}
                or query['next'] != ['/account/reset' if kind == 'recovery' else '/dashboard']):
            raise ValueError()
    except ValueError:
        raise BrowserBridgeError('OwnedSinkLinkRejected') from None
    return value


def operation_result(operation, value, args, source, slot):
    if operation == 'attest':
        _exact(value, ('sourceSHA', 'slot', 'fixtureManifestSHA256', 'verified'))
        if (value['sourceSHA'] != source or value['slot'] != slot or value['verified'] is not True
                or value['fixtureManifestSHA256'] != args['binding']['fixtureManifestSHA256']):
            raise BrowserBridgeError('IndependentBrowserAttestationRequired')
    elif operation == 'sinkLink':
        _link(value, args['kind'])
    elif operation == 'requestMagicLink':
        _exact(value, ('accepted', 'accountVerified', 'smtpSink'))
        if any(value[k] is not True for k in value):
            raise BrowserBridgeError('ActualOwnedOtpRequestRequired')
    elif operation == 'beginCdc':
        _exact(value, ('subscribed', 'namedUserVerified', 'rlsRead', 'tokenPersisted'))
        if not _same(value, {'subscribed': True, 'namedUserVerified': True, 'rlsRead': True, 'tokenPersisted': False}):
            raise BrowserBridgeError('ActualNamedUserCdcSubscriptionRequired')
    elif operation == 'terminal':
        _exact(value, ('jobId', 'applicationId', 'status', 'failure', 'mockReceipts',
                       'browserAttempts', 'realEmailMessages', 'employerPayloads', 'queueAcknowledged'))
        index = JOBS.index(args['jobId'])
        try:
            valid_id = str(uuid.UUID(value['applicationId'])) == value['applicationId']
        except (ValueError, TypeError, AttributeError):
            valid_id = False
        expected = {'jobId': JOBS[index], 'status': 'submitted' if index == 0 else 'failed',
                    'failure': FAILURES[index], 'mockReceipts': 1 if index == 0 else 0,
                    'browserAttempts': 1, 'realEmailMessages': 0, 'employerPayloads': 0,
                    'queueAcknowledged': True}
        if not valid_id or any(type(value[k]) is not type(v) or value[k] != v for k, v in expected.items()):
            raise BrowserBridgeError('ActualMockTerminalProofRequired')
    return value


class BrowserSequence:
    def __init__(self):
        self.position = 0
    def accept(self, operation, args):
        expected = [('attest', None), ('sinkLink', 'recovery'), ('requestMagicLink', None),
                    ('sinkLink', 'magiclink'), ('beginCdc', None)] + [('terminal', job) for job in JOBS]
        if self.position >= len(expected):
            raise BrowserBridgeError('BrowserRpcRunAlreadyConsumed')
        name, value = expected[self.position]
        observed = args.get('kind') if name == 'sinkLink' else args.get('jobId') if name == 'terminal' else None
        if operation != name or observed != value:
            raise BrowserBridgeError('BrowserRpcOrderingRejected_NoRetry')
        self.position += 1
    @property
    def complete(self):
        return self.position == 11


class OwnedBrowserRpc:
    """Guest-side fixed dispatcher; Actions methods do actual owned reads/calls.

    A supplied binding is a constraint, NOT attestation. browser_attest must
    independently reobserve sealed fixture/image/ownership/service state.
    No token-bearing response may be sent to an artifact or general stdout log.
    """
    def __init__(self, actions, source, slot):
        _identity(source, slot)
        self.actions, self.source, self.slot = actions, source, slot
        self.sequence, self.next_id, self.failed = BrowserSequence(), 1, False
    def dispatch(self, value):
        if self.failed:
            raise BrowserBridgeError('BrowserRpcClosedAfterFailure')
        try:
            operation, args = request_frame(value, self.source, self.slot, self.next_id)
            self.sequence.accept(operation, args); self.next_id += 1
            if operation == 'attest':
                result = self.actions.browser_attest(args['binding'])
            elif operation == 'sinkLink':
                result = self.actions.browser_sink_link(args['kind'])
            elif operation == 'requestMagicLink':
                result = self.actions.browser_request_magic_link()
            elif operation == 'beginCdc':
                result = self.actions.browser_begin_cdc(args['accessToken'])
            else:
                result = self.actions.browser_terminal(args['jobId'])
            operation_result(operation, result, args, self.source, self.slot)
            return {'version': 1, 'type': 'reply', 'id': value['id'], 'sourceSHA': self.source,
                    'slot': self.slot, 'operation': operation, 'ok': True, 'result': result}
        except BaseException:
            self.failed = True
            raise BrowserBridgeError('OwnedBrowserRpcFailed_RawWithheld_NoRetry') from None
    def serve_one(self, body):
        return encode_frame(self.dispatch(decode_frame(body)))


class PrivateGuestWire:
    """Concrete pipe exchange over ROOT's already verified pinned SSH process.

    The root launcher owns SSH/known-host attestation and these pipes. This
    class never launches SSH or accepts a credential/config/URL/command.
    """
    def __init__(self, writer, reader, source, slot):
        _identity(source, slot)
        self.writer, self.reader, self.source, self.slot = writer, reader, source, slot
        self.next_id, self.sequence, self.failed = 1, BrowserSequence(), False
    def exchange(self, value):
        if self.failed:
            raise BrowserBridgeError('GuestWireClosedAfterFailure')
        try:
            operation, args = request_frame(value, self.source, self.slot, self.next_id)
            self.sequence.accept(operation, args); self.next_id += 1
            write_all(self.writer, encode_frame(value))
            observed = queue.Queue(maxsize=1)
            def bounded_read():
                try: observed.put(self.reader.readline(MAX_FRAME + 1), timeout=1)
                except BaseException: observed.put(None, timeout=1)
            threading.Thread(target=bounded_read, daemon=True).start()
            body = observed.get(timeout=120)
            reply = decode_frame(body)
            _exact(reply, ('version', 'type', 'id', 'sourceSHA', 'slot', 'operation', 'ok', 'result'))
            if (type(reply['version']) is not int or reply['version'] != 1 or reply['type'] != 'reply'
                    or type(reply['id']) is not int or reply['id'] != value['id']
                    or reply['sourceSHA'] != self.source or reply['slot'] != self.slot
                    or reply['operation'] != operation or reply['ok'] is not True):
                raise BrowserBridgeError('ExactGuestReplyRequired')
            operation_result(operation, reply['result'], args, self.source, self.slot)
            return reply
        except BaseException:
            self.failed = True
            raise BrowserBridgeError('PrivateGuestExchangeFailed_RawWithheld_NoRetry') from None


def safe_journal(name, value):
    """Allowlist the actual existing browser journey's public projections."""
    if name == 'browser-failure.json':
        _exact(value, ('status', 'case', 'code'))
        if (value['status'] != 'FAIL' or value['case'] not in (*JOURNEYS, 'launch')
                or value['code'] != 'BrowserWriteFailed_RawWithheld'):
            raise BrowserBridgeError('PublicBrowserFailureProjectionRequired')
    elif re.fullmatch(r'mock-outcome-[0-5]-result\.json', name or ''):
        _exact(value, ('status', 'jobIdSHA256', 'deliveryStatus', 'failure',
                       'visibleAfterReload', 'mockReceipts', 'browserAttempts', 'employerPayloads', 'realEmailMessages'))
        index = int(name.split('-')[2])
        expected = {'status': 'PASS', 'jobIdSHA256': hashlib.sha256(JOBS[index].encode()).hexdigest(),
                    'deliveryStatus': 'submitted' if index == 0 else 'failed', 'failure': FAILURES[index],
                    'visibleAfterReload': True, 'mockReceipts': 1 if index == 0 else 0,
                    'browserAttempts': 1, 'employerPayloads': 0, 'realEmailMessages': 0}
        if not _same(value, expected):
            raise BrowserBridgeError('PublicMockProjectionRequired')
    else:
        match = re.fullmatch('(' + '|'.join(JOURNEYS) + r')-(intent|result)\.json', name or '')
        if not match:
            raise BrowserBridgeError('PublicBrowserJournalNameRequired')
        if match[2] == 'intent':
            _exact(value, ('operation', 'retryAllowed'))
            if not _same(value, {'operation': match[1], 'retryAllowed': False}):
                raise BrowserBridgeError('PublicBrowserIntentRequired')
        elif _same(value, {'status': 'PASS', 'actualServerResponses': True, 'rawValuesPrinted': False}):
            pass
        elif _same(value, {'status': 'FAIL', 'code': 'ActualBrowserJourneyFailed_RawWithheld'}):
            pass
        else:
            raise BrowserBridgeError('PublicBrowserResultRequired')
    return value


def browser_result(value):
    _exact(value, ('status', 'cases', 'headed', 'actualServerResponses', 'namedAccountOnly',
                   'mockOnly', 'credentialsPersisted', 'realEmailMessages', 'employerRequests',
                   'transportErrors', 'nativeExecutionProven', 'phaseComplete', 'signupNewUserProven',
                   'googleLoginProven', 'realSmtpProven', 'magicLinkMode'))
    expected = {'status': 'PASS', 'headed': True, 'actualServerResponses': True,
                'namedAccountOnly': True, 'mockOnly': True, 'credentialsPersisted': False,
                'realEmailMessages': 0, 'employerRequests': 0, 'transportErrors': 0,
                'nativeExecutionProven': True, 'phaseComplete': False, 'signupNewUserProven': False,
                'googleLoginProven': False, 'realSmtpProven': False,
                'magicLinkMode': 'PRIVATE_GOTRUE_REQUEST_AND_BROWSER_CALLBACK'}
    if (any(type(value[k]) is not type(v) or value[k] != v for k, v in expected.items())
            or value['cases'] != [{'name': name, 'status': 'PASS'} for name in JOURNEYS]):
        raise BrowserBridgeError('AllActualBrowserJourneysRequired')
    return value


class _JobBasicLimits(ctypes.Structure):
    _fields_ = [('PerProcessUserTimeLimit', ctypes.c_int64), ('PerJobUserTimeLimit', ctypes.c_int64),
                ('LimitFlags', ctypes.c_uint32), ('MinimumWorkingSetSize', ctypes.c_size_t),
                ('MaximumWorkingSetSize', ctypes.c_size_t), ('ActiveProcessLimit', ctypes.c_uint32),
                ('Affinity', ctypes.c_size_t), ('PriorityClass', ctypes.c_uint32), ('SchedulingClass', ctypes.c_uint32)]


class _JobIoCounters(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint64) for name in ('ReadOperationCount', 'WriteOperationCount',
                'OtherOperationCount', 'ReadTransferCount', 'WriteTransferCount', 'OtherTransferCount')]


class _JobExtendedLimits(ctypes.Structure):
    _fields_ = [('BasicLimitInformation', _JobBasicLimits), ('IoInfo', _JobIoCounters),
                ('ProcessMemoryLimit', ctypes.c_size_t), ('JobMemoryLimit', ctypes.c_size_t),
                ('PeakProcessMemoryUsed', ctypes.c_size_t), ('PeakJobMemoryUsed', ctypes.c_size_t)]


class _JobAccounting(ctypes.Structure):
    _fields_ = [(name, ctypes.c_int64) for name in ('TotalUserTime', 'TotalKernelTime',
                'ThisPeriodTotalUserTime', 'ThisPeriodTotalKernelTime')] + [
                (name, ctypes.c_uint32) for name in ('TotalPageFaultCount', 'TotalProcesses',
                'ActiveProcesses', 'TotalTerminatedProcesses')]


class _KernelJobApi:
    """Lazy Windows API adapter. Imports/tests do not load or call kernel32."""
    def __init__(self):
        if os.name != 'nt':
            raise BrowserBridgeError('WindowsJobApiRequired')
        self.dll = ctypes.WinDLL('kernel32', use_last_error=True)
        handle, dword, pointer = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p
        signatures = {
            'CreateJobObjectW': ([pointer, ctypes.c_wchar_p], handle),
            'SetInformationJobObject': ([handle, ctypes.c_int, pointer, dword], ctypes.c_int),
            'AssignProcessToJobObject': ([handle, handle], ctypes.c_int),
            'QueryInformationJobObject': ([handle, ctypes.c_int, pointer, dword, pointer], ctypes.c_int),
            'TerminateJobObject': ([handle, dword], ctypes.c_int),
            'CloseHandle': ([handle], ctypes.c_int)}
        for name, (args, result) in signatures.items():
            getattr(self.dll, name).argtypes = args; getattr(self.dll, name).restype = result
    def create(self):
        return self.dll.CreateJobObjectW(None, None)  # Unnamed: never adopt another job.
    def configure(self, handle, flags):
        limits = _JobExtendedLimits(); limits.BasicLimitInformation.LimitFlags = flags
        return bool(self.dll.SetInformationJobObject(handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)))
    def assign(self, handle, process_handle):
        return bool(self.dll.AssignProcessToJobObject(handle, process_handle))
    def active(self, handle):
        value = _JobAccounting()
        if not self.dll.QueryInformationJobObject(handle, 1, ctypes.byref(value), ctypes.sizeof(value), None):
            raise BrowserBridgeError('OwnedJobAccountingFailed')
        return value.ActiveProcesses
    def terminate(self, handle):
        return bool(self.dll.TerminateJobObject(handle, 1))
    def close(self, handle):
        return bool(self.dll.CloseHandle(handle))


class WindowsProcessJob:
    """Only our unnamed job and the actual Popen HANDLE; no PID lookup/reuse.

    Assignment precedes the first binding byte, so nested-job refusal cannot
    disclose credentials or start Chromium. KILL_ON_JOB_CLOSE also contains
    descendants after an unexpected fast Node exit.
    """
    KILL_ON_JOB_CLOSE = 0x00002000
    def __init__(self, *, _api=None):
        self.api = _KernelJobApi() if _api is None else _api
        self.handle = self.api.create(); self.assigned = False; self.closed = False
        if type(self.handle) is not int or self.handle <= 0:
            raise BrowserBridgeError('NewUnnamedBrowserJobRequired')
        if not self.api.configure(self.handle, self.KILL_ON_JOB_CLOSE):
            self.api.close(self.handle); self.closed = True
            raise BrowserBridgeError('KillOnCloseBrowserJobRequired')
    def assign(self, process):
        if self.closed or self.assigned or process.poll() is not None:
            raise BrowserBridgeError('LiveOwnedPopenHandleRequired')
        raw_handle = getattr(process, '_handle', None)
        if type(raw_handle) is bool:
            raise BrowserBridgeError('LiveOwnedPopenHandleRequired')
        try: identifier = int(raw_handle)
        except (TypeError, ValueError):
            raise BrowserBridgeError('LiveOwnedPopenHandleRequired') from None
        if identifier <= 0 or not self.api.assign(self.handle, identifier):
            raise BrowserBridgeError('OwnedBrowserJobAssignmentFailed_NoBindingSent')
        self.assigned = True
    def require_empty(self):
        if not self.assigned or self.closed or self.api.active(self.handle) != 0:
            raise BrowserBridgeError('OwnedBrowserJobDescendantsRemain')
    def close(self, *, force=False):
        if self.closed: return
        failure = False
        try:
            if self.assigned:
                active = self.api.active(self.handle)
                if active:
                    if not force or not self.api.terminate(self.handle):
                        raise BrowserBridgeError('OwnedBrowserJobTerminationFailed')
                    deadline = time.monotonic() + 10
                    while self.api.active(self.handle):
                        if time.monotonic() >= deadline:
                            raise BrowserBridgeError('OwnedBrowserJobDrainFailed')
                        time.sleep(0.01)
        except BaseException:
            failure = True
        finally:
            # Closing only this handle invokes its KILL_ON_JOB_CLOSE even when
            # accounting failed; an uncertain result never becomes a PASS.
            try: self.closed = bool(self.api.close(self.handle))
            except BaseException: self.closed = False
        if failure or not self.closed:
            raise BrowserBridgeError('OwnedBrowserJobCleanupUnconfirmed_HardStop') from None


@dataclass
class BrowserChild:
    """Real fixed Node/headed-browser child; SSH/tunnel stay root-owned.

    No CLI exists here. Call only from the owning native controller with an
    actual PrivateGuestWire and verified fixture binding. Fake process injection
    is a unit-test seam, not native attestation.
    """
    wire: PrivateGuestWire
    journal: object

    @property
    def receipt(self):
        return copy.deepcopy(getattr(self, '_receipt', None))

    def require_receipt(self):
        receipt = self.receipt
        if receipt is None:
            raise BrowserBridgeError('ActualSixReloadBrowserReceiptRequired')
        return receipt

    def run(self, binding, *, _popen=subprocess.Popen, _job_factory=WindowsProcessJob, _platform=sys.platform):
        if getattr(self, '_used', False):
            raise BrowserBridgeError('OwnedBrowserChildAttemptUsed_NoReplay')
        self._used, self._receipt = True, None
        private_binding(binding)
        if (_platform != 'win32' or binding['sourceSHA'] != self.wire.source
                or binding['slot'] != self.wire.slot):
            raise BrowserBridgeError('OwnedWindowsBrowserRunRequired')
        command = [NODE, '--import', 'tsx', str(REPO / 'scripts/oracle-staging-browser-write-native.ts'),
                   '--owned-private-stdio']
        system = os.environ.get('SystemRoot', r'C:\Windows')
        environment = {'SystemRoot': system, 'WINDIR': system,
                       'ComSpec': str(Path(system) / 'System32/cmd.exe'),
                       'PATH': str(Path(NODE).parent) + os.pathsep + str(Path(system) / 'System32'),
                       'PLAYWRIGHT_BROWSERS_PATH': r'C:\Users\anves\AppData\Local\ms-playwright',
                       'TEMP': r'C:\Users\anves\AppData\Local\Temp',
                       'TMP': r'C:\Users\anves\AppData\Local\Temp',
                       'NEXT_TELEMETRY_DISABLED': '1', 'NO_COLOR': '1'}
        try:
            process = _popen(command, cwd=str(REPO), env=environment, stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             creationflags=getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0), bufsize=0)
        except BaseException:
            binding['credentials']['password'] = ''
            raise BrowserBridgeError('OwnedBrowserLaunchFailed_RawWithheld') from None
        job = None
        try:
            job = _job_factory(); job.assign(process)
        except BaseException:
            # No binding byte has been sent; the child cannot launch Chromium.
            binding['credentials']['password'] = ''
            try:
                process.stdin.close()
                try: process.wait(timeout=30)
                except BaseException:
                    process.terminate(); process.wait(timeout=10)  # Actual owned Popen HANDLE only.
            finally:
                if job is not None: job.close(force=True)
            raise BrowserBridgeError('OwnedBrowserJobAssignmentFailed_NoBindingSent') from None
        messages = queue.Queue(); errors = {'bytes': 0, 'sha': hashlib.sha256(), 'readErrors': 0}
        def read_stdout():
            count = 0
            try:
                while True:
                    line = process.stdout.readline(MAX_FRAME + 1)
                    if not line: break
                    if len(line) > MAX_FRAME or count >= 64: raise ValueError()
                    count += 1
                    messages.put(line)
            except BaseException:
                messages.put(None)
            finally:
                messages.put(b'')
        def read_stderr():
            try:
                while True:
                    part = process.stderr.read(4096)
                    if not part: return
                    errors['bytes'] += len(part); errors['sha'].update(part)
            except BaseException:
                # Never let threading.excepthook print a private pipe error.
                errors['readErrors'] += 1
        readers = [threading.Thread(target=read_stdout, daemon=True), threading.Thread(target=read_stderr, daemon=True)]
        for thread in readers: thread.start()
        result = None; deadline = time.monotonic() + 900
        journal_records, names, outcomes = [], set(), {}
        successful = False
        try:
            write_all(process.stdin, encode_frame({'version': 1, 'type': 'binding', 'binding': binding}))
            while result is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0: raise BrowserBridgeError('BrowserChildDeadline')
                body = messages.get(timeout=remaining)
                if not body: raise BrowserBridgeError('BrowserChildClosedBeforeResult')
                value = decode_frame(body)
                if type(value) is not dict or type(value.get('version')) is not int or value['version'] != 1:
                    raise BrowserBridgeError('ExactBrowserProtocolVersionRequired')
                if value.get('type') == 'rpc':
                    reply = self.wire.exchange(value)
                    write_all(process.stdin, encode_frame(reply))
                elif value.get('type') == 'journal':
                    _exact(value, ('version', 'type', 'sourceSHA', 'slot', 'name', 'value'))
                    if value['sourceSHA'] != self.wire.source or value['slot'] != self.wire.slot:
                        raise BrowserBridgeError('BrowserJournalIdentityMismatch')
                    name = value['name']; safe = copy.deepcopy(safe_journal(name, value['value']))
                    if name in names:
                        raise BrowserBridgeError('BrowserJournalReplayRejected')
                    names.add(name)
                    self.journal.put(name, safe)
                    journal_records.append({'name': name, 'value': copy.deepcopy(safe)})
                    match = re.fullmatch(r'mock-outcome-([0-5])-result\.json', name)
                    if match: outcomes[int(match[1])] = copy.deepcopy(safe)
                elif value.get('type') == 'complete':
                    _exact(value, ('version', 'type', 'sourceSHA', 'slot', 'result'))
                    if (value['sourceSHA'] != self.wire.source or value['slot'] != self.wire.slot
                            or not self.wire.sequence.complete):
                        raise BrowserBridgeError('BrowserCompletionBeforeActualRpcProof')
                    result = browser_result(value['result'])
                else:
                    raise BrowserBridgeError('BrowserChildMessageRejected')
            process.stdin.close()
            if process.wait(timeout=30) != 0: raise BrowserBridgeError('BrowserChildExitFailed')
            job.require_empty()
            for thread in readers: thread.join(timeout=2)
            if any(thread.is_alive() for thread in readers):
                raise BrowserBridgeError('BrowserChildPipesDidNotClose')
            if errors['readErrors']:
                raise BrowserBridgeError('BrowserChildStderrReadFailed_RawWithheld')
            if errors['bytes'] or not messages.empty():
                # A trailing EOF marker is expected; any further message is not.
                pending = []
                while not messages.empty(): pending.append(messages.get_nowait())
                if errors['bytes'] or any(pending):
                    raise BrowserBridgeError('BrowserChildDiagnosticsWithheld')
            successful = True
            return result
        except BaseException:
            try:
                self.journal.put('browser-child-diagnostics.json', {'status': 'FAIL',
                    'code': 'OwnedBrowserChildFailed_RawWithheld', 'stderrBytes': errors['bytes'],
                    'stderrReadErrors': errors['readErrors'],
                    'stderrSHA256Prefix': errors['sha'].hexdigest()[:16], 'rawOutputWithheld': True,
                    'phaseComplete': False})
            except BaseException:
                raise BrowserBridgeError('OwnedBrowserFailureEvidenceWriteFailed_HardStop') from None
            raise BrowserBridgeError('OwnedBrowserChildFailed_RawWithheld') from None
        finally:
            binding['credentials']['password'] = ''
            try:
                if not process.stdin.closed: process.stdin.close()
            finally: job.close(force=True)
            if process.poll() is None: process.wait(timeout=10)
            for thread in readers: thread.join(timeout=2)
            # The root operator forwards this derived receipt, not browser/user
            # input, to Actions.accept_browser_receipt AFTER run() returns. A
            # successful journey result without six observed reload records is
            # deliberately insufficient for that later lifecycle gate.
            if successful and set(outcomes) == set(range(6)):
                canonical = lambda value: json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()
                self._receipt = {'sourceSHA': self.wire.source, 'slot': self.wire.slot,
                    'fixtureManifestSHA256': binding['fixtureManifestSHA256'],
                    'journalSHA256': hashlib.sha256(canonical(journal_records)).hexdigest(),
                    'resultSHA256': hashlib.sha256(canonical(result)).hexdigest(),
                    'outcomes': [copy.deepcopy(outcomes[index]) for index in range(6)],
                    'cases': copy.deepcopy(result['cases']), 'exitCode': 0, 'jobEmpty': True, 'closed': True}


if __name__ == '__main__':
    raise SystemExit('Imported by the owned native CLI only; no stdin/auth/browser/SSH action.')
