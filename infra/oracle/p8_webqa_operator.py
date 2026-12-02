"""Windows owner of ONE protected disposable writable-QA invocation.

Default execution is a pure plan. The explicit native path owns a single WSL
relay and headed Node JobObject, never a public staging edge or old QA slot.
Private frames are RAM-only; only validated public projections enter evidence.
This adapter's native signoff is NOT completion of the whole P8 migration.
"""
import argparse
import base64
import copy
import ctypes
from datetime import datetime, timezone
import hashlib
import http.client
import json
import os
from pathlib import Path
import queue
import re
import socket
import ssl
import stat
import subprocess
import sys
import threading
import uuid

if __name__ == '__main__':
    # Python -I deliberately excludes cwd/the script directory. Trust only
    # this fixed source sibling directory, never PYTHONPATH or an env path.
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from p8_image_policy import hosted_checks
from p8_webqa_browser_bridge import (BrowserChild, PrivateGuestWire, MAX_FRAME,
    SOURCE, SLOT, REPO, decode_frame, encode_frame, write_all, private_binding)
from p8_webqa_controller import (Authority, BoundedQaController, QaError, containment,
    lifecycle_result, exact, plan)

FAMILY = REPO / 'docs/evidence/p8/writable-qa-current01'
HOST = 'staging.ir35careers.com'
WSL_ARGV = ('wsl.exe', '--distribution', 'Ubuntu', '--user', 'anvesh', '--cd',
    '/mnt/c/Users/anves/.codex/worktrees/bot-handoff/ir35careers', '--exec',
    '/home/anvesh/.ir35/oci/bin/python', '-I',
    '/mnt/c/Users/anves/.codex/worktrees/bot-handoff/ir35careers/infra/oracle/p8_webqa_pipe.py',
    '--owned-staging-pipe')
OPERATIONS = frozenset(('preflight', 'full-containment', 'prepare-fixture', 'start-owned',
    'sdk', 'forward-target', 'private-binding', 'accept-browser-receipt', 'lifecycle',
    'restart', 'stop-owned', 'clean-queue', 'destroy-clone', 'clean-files', 'finalise'))
SHA = re.compile('[a-f0-9]{64}')
IMAGE_FAMILY = 'docs/evidence/p8/native-webmock-images-current01'
IMAGE_FILES = frozenset(('manifest.json', 'intent.json', 'native-result.json', 'result.json'))


def _keys(value, names):
    if type(value) is not dict or set(value) != set(names):
        raise QaError('ExactOwnedOperatorFieldsRequired')


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def _safe(value):
    """Additional guard; private replies are never passed to this function."""
    if value is None or type(value) in (bool, int): return
    if type(value) is str:
        if len(value) > 400 or any(ord(c) < 32 or ord(c) > 126 for c in value):
            raise QaError('BoundedPublicEvidenceTextRequired')
        return
    if type(value) is list:
        if len(value) > 200: raise QaError('BoundedPublicEvidenceListRequired')
        for part in value: _safe(part)
        return
    if type(value) is dict:
        if len(value) > 100: raise QaError('BoundedPublicEvidenceObjectRequired')
        for name, part in value.items():
            if (type(name) is not str or not re.fullmatch('[A-Za-z0-9_-]{1,100}', name)
                    or name.lower() in {'password', 'credentials', 'accesstoken', 'refreshtoken',
                        'authorization', 'secret', 'apikey', 'headers', 'body', 'url'}):
                raise QaError('PrivateEvidenceFieldRejected')
            _safe(part)
        return
    raise QaError('PublicEvidenceTypeRequired')


class DirectoryLease:
    """Deny Windows directory deletion/replacement while evidence FDs are held."""
    def __init__(self, path):
        if sys.platform != 'win32': raise QaError('OwnedWindowsJournalRequired')
        from ctypes import wintypes
        api = ctypes.WinDLL('kernel32', use_last_error=True)
        api.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
            ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
        api.CreateFileW.restype = wintypes.HANDLE
        api.CloseHandle.argtypes = (wintypes.HANDLE,)
        api.CloseHandle.restype = wintypes.BOOL
        class Info(ctypes.Structure):
            _fields_ = [('attributes', wintypes.DWORD), ('created', wintypes.FILETIME),
                ('accessed', wintypes.FILETIME), ('written', wintypes.FILETIME),
                ('volume', wintypes.DWORD), ('sizeHigh', wintypes.DWORD), ('sizeLow', wintypes.DWORD),
                ('links', wintypes.DWORD), ('indexHigh', wintypes.DWORD), ('indexLow', wintypes.DWORD)]
        api.GetFileInformationByHandle.argtypes = (wintypes.HANDLE, ctypes.POINTER(Info))
        api.GetFileInformationByHandle.restype = wintypes.BOOL
        self.api = api
        self.handle = api.CreateFileW(str(path), 0x80, 3, None, 3, 0x02200000, None)
        if self.handle in (None, ctypes.c_void_p(-1).value):
            raise QaError('ExclusiveDirectoryCustodyRequired')
        try:
            info = Info()
            if (not api.GetFileInformationByHandle(self.handle, ctypes.byref(info))
                    or not info.attributes & 0x10 or info.attributes & 0x400
                    or (info.indexHigh << 32 | info.indexLow) != path.lstat().st_ino):
                raise QaError('ActualHeldDirectoryIdentityRequired')
        except BaseException:
            self.close()
            raise QaError('ActualHeldDirectoryIdentityRequired') from None
    def close(self):
        if self.handle is not None:
            handle, self.handle = self.handle, None
            if not self.api.CloseHandle(handle): raise QaError('JournalDirectoryCloseFailed')


class PublicJournal:
    """Portable O_EXCL, held-FD/identity/hash/fsync custody; never O_NOFOLLOW."""
    def __init__(self, path=FAMILY, *, _lease=DirectoryLease):
        self.root, self.entries, self.leases, self.sealed = Path(path), {}, [], False
        parent = self.root.parent
        if not parent.is_dir(): raise QaError('PhaseEvidenceParentRequired')
        self._path_guard(parent)
        try:
            self.leases.append(_lease(parent))
            os.mkdir(self.root)
            self._path_guard(self.root)
            self.leases.append(_lease(self.root))
            self.identity = self._identity(self.root.lstat())
        except BaseException:
            self.close()
            raise QaError('ExclusiveCurrentQaFamilyRequired_NoReplay') from None

    @staticmethod
    def _identity(info): return (info.st_dev, info.st_ino)

    @staticmethod
    def _path_guard(path):
        for item in (path, *path.parents):
            info = item.lstat()
            if (not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)
                    or getattr(info, 'st_file_attributes', 0) & 0x400):
                raise QaError('NonReparseEvidenceDirectoriesRequired')

    def verify(self):
        self._path_guard(self.root)
        if self._identity(self.root.lstat()) != self.identity:
            raise QaError('EvidenceDirectoryIdentityChanged')
        if {path.name for path in self.root.iterdir()} != set(self.entries):
            raise QaError('UnexpectedOwnedEvidenceArtifact')
        for name, (fd, identity, digest) in self.entries.items():
            info, at = os.fstat(fd), (self.root / name).lstat()
            if (not stat.S_ISREG(at.st_mode) or at.st_nlink != 1
                    or getattr(at, 'st_file_attributes', 0) & 0x400
                    or self._identity(info) != identity or self._identity(at) != identity):
                raise QaError('EvidenceFileIdentityChanged')
            os.lseek(fd, 0, os.SEEK_SET)
            observed = hashlib.sha256()
            while True:
                part = os.read(fd, 8192)
                if not part: break
                observed.update(part)
            if observed.hexdigest() != digest: raise QaError('EvidenceHashMismatch_HardStop')

    def put(self, name, value):
        if (self.sealed or type(name) is not str or not re.fullmatch(r'[a-z][a-z0-9-]{0,90}\.json', name)
                or name in self.entries): raise QaError('ExclusiveEvidenceNameRequired')
        _safe(value); self.verify(); body = _canonical(value)
        if len(body) > 1000000: raise QaError('BoundedPublicEvidenceRequired')
        fd = os.open(self.root / name, os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0), 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1: raise QaError('ExclusiveRegularEvidenceRequired')
            position = 0
            while position < len(body):
                count = os.write(fd, body[position:])
                if type(count) is not int or count <= 0: raise QaError('EvidenceWriteFailed')
                position += count
            os.fsync(fd)
            self.entries[name] = (fd, self._identity(info), hashlib.sha256(body).hexdigest())
            fd = None
            self.verify()
        finally:
            if fd is not None: os.close(fd)

    def seal(self):
        if self.sealed: raise QaError('EvidenceAlreadySealed_NoOverwrite')
        self.verify()
        self.put('manifest.json', {'version': 1, 'files':
            {name.removesuffix('.json'): digest for name, (unused, identity, digest) in sorted(self.entries.items())}})
        digest = self.entries['manifest.json'][2]
        self.verify(); self.sealed = True
        for name in self.entries: os.chmod(self.root / name, stat.S_IREAD)
        return digest

    def close(self):
        for fd, unused, digest in self.entries.values(): os.close(fd)
        self.entries = {}
        while self.leases: self.leases.pop().close()


class BoundedReader:
    """One raw pipe reader; no text-buffer read-ahead or thread raw errors."""
    def __init__(self, stream):
        self.queue = queue.Queue(maxsize=2); self.error = False; self.closed = False
        def drain():
            try:
                while True:
                    part = stream.readline(MAX_FRAME + 1)
                    self.queue.put(part)
                    if not part: return
            except BaseException:
                self.error = True; self.queue.put(None)
        self.thread = threading.Thread(target=drain, daemon=True); self.thread.start()
    def readline(self, limit):
        if limit != MAX_FRAME + 1 or self.closed: raise QaError('BoundedPrivateReadRequired')
        try: value = self.queue.get(timeout=700)
        except queue.Empty: raise QaError('OwnedRelayResponseDeadline') from None
        if value is None: raise QaError('OwnedRelayReadFailed_RawWithheld')
        if not value: self.closed = True
        return value


class Relay:
    def __init__(self, source, slot, *, _popen=subprocess.Popen):
        self.source, self.slot, self.ids = source, slot, {'control': 0, 'host-control': 0}
        self.finalised, self.close_attempted = False, False
        system = os.environ.get('SystemRoot', r'C:\Windows')
        env = {'SystemRoot': system, 'WINDIR': system,
            'PATH': str(Path(system) / 'System32'), 'WSL_UTF8': '1', 'NO_COLOR': '1'}
        self.process = _popen(WSL_ARGV, cwd=str(REPO), env=env, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
        self.reader = BoundedReader(self.process.stdout)
        self.stderr = {'bytes': 0, 'sha': hashlib.sha256(), 'readErrors': 0}
        def drain():
            try:
                while True:
                    part = self.process.stderr.read(4096)
                    if not part: return
                    self.stderr['bytes'] += len(part); self.stderr['sha'].update(part)
            except BaseException: self.stderr['readErrors'] += 1
        self.error_thread = threading.Thread(target=drain, daemon=True); self.error_thread.start()
        self.wire = PrivateGuestWire(self.process.stdin, self.reader, source, slot)

    def send(self, value): write_all(self.process.stdin, encode_frame(value))
    def read(self): return decode_frame(self.reader.readline(MAX_FRAME + 1))

    def preclaim(self, checks, image_manifest):
        self.send({'version': 1, 'type': 'hello', 'sourceSHA': self.source, 'slot': self.slot,
            'hostedChecks': checks, 'imageManifest': image_manifest})
        value = self.read()
        keys = {'version', 'type', 'sourceSHA', 'slot', 'sourceVerified', 'hostKeyVerified',
            'identityLoaded', 'imageManifest'}
        if type(value) is dict and 'operatorBlobs' in value:
            blobs = value['operatorBlobs']
            if (type(blobs) is not dict or len(blobs) > 30 or any(type(k) is not str
                    or not re.fullmatch(r'[A-Za-z0-9_-]+\.py', k) or type(v) is not str
                    or not SHA.fullmatch(v) for k, v in blobs.items())):
                raise QaError('ExactPublicOperatorBlobProofRequired')
            keys.add('operatorBlobs')
        _keys(value, keys)
        expected = {'version': 1, 'type': 'preclaim-ready', 'sourceSHA': self.source, 'slot': self.slot,
            'sourceVerified': True, 'hostKeyVerified': True, 'identityLoaded': True, 'imageManifest': image_manifest}
        if any(type(value.get(k)) is not type(v) or value[k] != v for k, v in expected.items()):
            raise QaError('PinnedSourceImagePreclaimRequired')

    def begin(self):
        self.send({'version': 1, 'type': 'begin', 'sourceSHA': self.source, 'slot': self.slot})
        if self.read() != {'version': 1, 'type': 'begun', 'sourceSHA': self.source, 'slot': self.slot}:
            raise QaError('ExactOwnedGuestBeginRequired')

    def call(self, operation, args=None, *, host=False):
        kind = 'host-control' if host else 'control'
        if operation not in (('open-forward', 'close-forward') if host else OPERATIONS):
            raise QaError('FixedOwnedOperationRequired')
        self.ids[kind] += 1; identifier = self.ids[kind]
        if identifier > (3 if host else 32): raise QaError('BoundedOwnedControlCountRequired')
        self.send({'version': 1, 'type': kind, 'id': identifier, 'sourceSHA': self.source,
            'slot': self.slot, 'operation': operation, 'args': {} if args is None else args})
        value = self.read()
        _keys(value, ('version', 'type', 'id', 'sourceSHA', 'slot', 'operation', 'ok', 'result'))
        expected = {'version': 1, 'type': 'host-reply' if host else 'control-reply', 'id': identifier,
            'sourceSHA': self.source, 'slot': self.slot, 'operation': operation, 'ok': True}
        if any(type(value.get(k)) is not type(v) or value[k] != v for k, v in expected.items()):
            raise QaError('ExactOwnedControlReplyRequired')
        if not host and operation == 'finalise': self.finalised = True
        return value['result']

    def close(self):
        if self.close_attempted: raise QaError('OwnedRelayCloseAttemptUsed_NoRetry')
        self.close_attempted = True
        if not self.process.stdin.closed: self.process.stdin.close()
        failed = False
        if self.finalised:
            expected = {'version': 1, 'type': 'closed', 'sourceSHA': self.source,
                'slot': self.slot, 'sshExitVerified': True, 'forwardClosed': True}
            try:
                observed = self.read()
                if (type(observed) is not dict or set(observed) != set(expected)
                        or any(type(observed[k]) is not type(v) or observed[k] != v for k, v in expected.items())):
                    failed = True
            except BaseException: failed = True
        try:
            if self.process.wait(timeout=720) != 0: failed = True
        except BaseException:
            failed = True
            if self.process.poll() is None:
                self.process.terminate()
                try: self.process.wait(timeout=15)
                except BaseException: pass
        self.error_thread.join(timeout=10); self.reader.thread.join(timeout=10)
        if (failed or self.error_thread.is_alive() or self.reader.thread.is_alive()
                or self.stderr['bytes'] or self.stderr['readErrors'] or self.reader.error):
            raise QaError('OwnedRelayClosureUnproven_RawWithheld')
        # Success must have no unsolicited/trailing private protocol frame.
        remaining = []
        while not self.reader.queue.empty(): remaining.append(self.reader.queue.get_nowait())
        if any(part for part in remaining): raise QaError('UnexpectedOwnedRelayTrailingFrame')
        return {'exitCode': 0, 'closed': True, 'stderrBytes': 0, 'stderrReadErrors': 0}


def _tunnel(value):
    _keys(value, ('host', 'port', 'fixture'))
    if (value['host'] != '127.0.0.1' or value['fixture'] != 'webqa01'
            or type(value['port']) is not int or not 1024 <= value['port'] <= 65535):
        raise QaError('ExactWindowsLoopbackTunnelRequired')
    return value


def tls_request(tunnel, path, headers):
    """Verified TLS bytes on Windows localhost; no proxy, redirects or bypass."""
    _tunnel(tunnel)
    if path not in ('/api/health', '/supabase/auth/v1/health'):
        raise QaError('FixedWindowsTlsProbePathRequired')
    raw = connection = None
    try:
        raw = socket.create_connection(('127.0.0.1', tunnel['port']), timeout=10)
        if raw.getpeername()[0] != '127.0.0.1': raise QaError('ActualLoopbackPeerRequired')
        context = ssl.create_default_context()
        if context.verify_mode != ssl.CERT_REQUIRED or context.check_hostname is not True:
            raise QaError('CertificateAndHostnameVerificationRequired')
        connection = context.wrap_socket(raw, server_hostname=HOST)
        request = 'GET ' + path + ' HTTP/1.1\r\nHost: ' + HOST + '\r\nConnection: close\r\nAccept-Encoding: identity\r\n'
        for key, value in headers.items():
            if key not in ('Authorization', 'Cookie') or type(value) is not str or any(c in value for c in '\r\n\0'):
                raise QaError('FixedPrivateProbeHeadersRequired')
            request += key + ': ' + value + '\r\n'
        connection.sendall((request + '\r\n').encode('ascii'))
        response = http.client.HTTPResponse(connection); response.begin()
        body = response.read(32769)
        pairs = response.getheaders()
        names = [key.lower() for key, value in pairs]
        if len(body) > 32768 or any(names.count(name) != 1 for name in
                ('cache-control', 'x-robots-tag', 'x-ir35-matched-route')):
            raise QaError('BoundedExactTlsProbeResponseRequired')
        return response.status, {key.lower(): value for key, value in pairs}, body
    except QaError: raise
    except BaseException: raise QaError('WindowsOwnedTlsProbeFailed_RawWithheld') from None
    finally:
        if connection is not None: connection.close()
        elif raw is not None: raw.close()


def verify_windows_tls(tunnel, binding, source, *, _request=tls_request):
    private_binding(binding)
    if binding['sourceSHA'] != source or binding['tunnel'] != tunnel:
        raise QaError('ExactPrivateBindingTunnelRequired')
    credentials = binding['credentials']
    basic = 'Basic ' + base64.b64encode((credentials['username'] + ':' + credentials['password']).encode()).decode()
    try:
        status, headers, body = _request(tunnel, '/api/health', {'Authorization': basic})
        cookie = headers.get('set-cookie', '')
        value = json.loads(body)
        if (status != 200 or value.get('buildSHA') != source or value.get('ok') is not True
                or set(value.get('checks', {})) != {'database', 'auth', 'storage', 'realtime', 'worker'}
                or any(v != 'ready' for v in value['checks'].values())
                or headers.get('x-ir35-matched-route') != 'page-proxy'
                or not re.fullmatch(r'__Host-ir35-staging=[a-f0-9]{64}; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age=1800', cookie)):
            raise QaError('ActualOwnedHealthBuildAndCookieRequired')
        for item in (headers,):
            if item.get('cache-control') != 'no-store' or 'noindex' not in item.get('x-robots-tag', ''):
                raise QaError('ActualOwnedTlsHeadersRequired')
        gate = cookie.split(';', 1)[0]
        for extra in ({}, {'Cookie': gate + 'extra'}):
            code, observed, unused = _request(tunnel, '/supabase/auth/v1/health', extra)
            if (code != 401 or observed.get('x-ir35-matched-route') != 'sdk-guard'
                    or observed.get('cache-control') != 'no-store'
                    or 'noindex' not in observed.get('x-robots-tag', '')):
                raise QaError('ActualWindowsSdkGuardRequired')
        return {'status': 'PASS', 'tlsVerified': True, 'certificateVerified': True,
            'loopbackOnly': True, 'sourceBuildVerified': True, 'windowsMissingStatus': 401,
            'windowsSuffixStatus': 401, 'windowsValidSdkTested': False, 'guestValidSdkRequired': True}
    except QaError: raise
    except BaseException: raise QaError('WindowsOwnedTlsResponseRejected_RawWithheld') from None
    finally: basic = gate = None


class RemoteAdapter:
    def __init__(self, relay, journal, source, slot, *, _browser=BrowserChild, _tls=verify_windows_tls):
        self.relay, self.journal, self.source, self.slot = relay, journal, source, slot
        self.browser = _browser(relay.wire, journal); self.tls = _tls
        self.sdk = self.tunnel = self.binding = self.browser_receipt = self.tls_proof = None
        self.baseline_manifest = None
        self.forward_attempted, self.forward_closed = False, False

    def preflight(self): return self.relay.call('preflight')
    def full_containment(self): return self.relay.call('full-containment')
    def prepare_fixture(self): return self.relay.call('prepare-fixture')
    def start_owned(self): return self.relay.call('start-owned')
    def sdk_gate(self):
        value = self.relay.call('sdk')
        self.sdk = exact(value, {'missingStatus': 401, 'suffixStatus': 401, 'validStatus': 200,
            'noStore': True, 'noindex': True, 'secureCookie': True})
        return self.sdk
    def open_tunnel(self):
        if self.sdk is None: raise QaError('ActualGuestSdkGateRequiredBeforeWindowsForward')
        target = self.relay.call('forward-target')
        from p8_webqa_ssh import forward_target
        forward_target(target, self.source)
        self.forward_attempted = True
        opened = self.relay.call('open-forward', {'target': target}, host=True)
        _keys(opened, ('tunnel', 'ownedDestinationAttested', 'loopbackOnly', 'originalEdgeRetargeted'))
        if (opened['ownedDestinationAttested'] is not True or opened['loopbackOnly'] is not True
                or opened['originalEdgeRetargeted'] is not False): raise QaError('ActualOwnedForwardRequired')
        self.tunnel = copy.deepcopy(_tunnel(opened['tunnel']))
        self.binding = self.relay.call('private-binding', {'tunnel': self.tunnel})
        private_binding(self.binding)
        if self.binding['slot'] != self.slot: raise QaError('SameOwnedSlotBindingRequired')
        self.baseline_manifest = self.binding['baselineManifestSHA256']
        self.tls_proof = self.tls(self.tunnel, self.binding, self.source)
        if self.tls_proof.get('tlsVerified') is not True: raise QaError('WindowsActualTlsRequired')
        self.journal.put('windows-private-tls-proof.json', self.tls_proof)
        return {'status': 'PASS', 'ownedDestinationAttested': True, 'loopbackOnly': True,
            'tlsVerified': True, 'originalEdgeRetargeted': False}
    def browser_journeys(self):
        if self.tls_proof is None or self.binding is None: raise QaError('ActualWindowsTlsBeforeBrowserRequired')
        try: result = self.browser.run(self.binding)
        finally: self.binding = None
        self.browser_receipt = self.browser.require_receipt()
        reply = self.relay.call('accept-browser-receipt', {'receipt': self.browser_receipt})
        exact(reply, {'sixActualBrowserReloads': True, 'heldChildClosed': True})
        return result
    def lifecycle_proof(self): return self.relay.call('lifecycle')
    def restart_proof(self): return self.relay.call('restart')
    def close_browser(self):
        if self.binding is not None:
            self.binding['credentials']['password'] = ''; self.binding = None
        # run() owns synchronous JobObject cleanup even on exception. An unused
        # child launched nothing; a used child needs its actual closed receipt.
        if getattr(self.browser, '_used', False) and self.browser.receipt is None:
            raise QaError('ActualOwnedBrowserClosureReceiptRequired')
        return {'status': 'PASS', 'browserClosed': True}
    def close_tunnel(self):
        if self.forward_attempted:
            value = self.relay.call('close-forward', {}, host=True)
            exact(value, {'tunnelClosed': True})
        self.forward_closed = True; self.tunnel = None
        return {'status': 'PASS', 'tunnelClosed': True}
    def stop_owned(self): return self.relay.call('stop-owned')
    def clean_queue(self): return self.relay.call('clean-queue')
    def destroy_clone(self): return self.relay.call('destroy-clone')
    def clean_files(self): return self.relay.call('clean-files')


def final_attestation(value, source, slot, receipt, baseline_manifest, image_anchors):
    required = {'status', 'scope', 'sourceSHA', 'slot', 'nativeActionsCompleted', 'browserReceiptBound',
        'browserRpcOperations', 'fullOriginalContainmentBefore', 'fullOriginalContainmentAfter', 'cleanup',
        'issues', 'phaseComplete', 'cutover', 'googleLoginProven', 'realSmtpProven', 'signupNewUserProven', 'anchor',
        'beforeContainment', 'afterContainment', 'baselineAnchor', 'fixtureAnchor', 'nativeImageAnchors',
        'sdkGate', 'lifecycle', 'restart', 'browserCompletionSHA256'}
    _keys(value, required)
    facts = {'status': 'PASS', 'scope': 'OWNED_DISPOSABLE_STAGING_ONLY', 'sourceSHA': source, 'slot': slot,
        'nativeActionsCompleted': True, 'browserReceiptBound': True, 'browserRpcOperations': 11,
        'fullOriginalContainmentBefore': True, 'fullOriginalContainmentAfter': True, 'issues': [],
        'phaseComplete': False, 'cutover': False, 'googleLoginProven': False, 'realSmtpProven': False,
        'signupNewUserProven': False}
    if any(type(value.get(k)) is not type(v) or value[k] != v for k, v in facts.items()):
        raise QaError('ActualSealedOwnedNativeAttestationRequired')
    if value['cleanup'] != {key: 'PASS' for key in ('stop-owned', 'clean-queue', 'destroy-clone', 'clean-files')}:
        raise QaError('AllOwnedGuestCleanupRequired')
    before, after = containment(value['beforeContainment']), containment(value['afterContainment'])
    if before != after: raise QaError('ExactBeforeAfterContainmentRequired')
    exact(value['sdkGate'], {'missingStatus': 401, 'suffixStatus': 401, 'validStatus': 200,
        'noStore': True, 'noindex': True, 'secureCookie': True})
    lifecycle_result(value['lifecycle'])
    exact(value['restart'], {'onlyOwnedWorkerRestarted': True, 'directLocalhostShaEqual': True,
        'queueLedgerUnchanged': True, 'realtimeReconnected': True, 'orphanBrowsers': 0,
        'employerPayloads': 0, 'realEmailMessages': 0})
    if (type(receipt) is not dict or receipt.get('sourceSHA') != source or receipt.get('slot') != slot
            or value['browserCompletionSHA256'] != hashlib.sha256(_canonical(receipt)).hexdigest()):
        raise QaError('HeldBrowserReceiptHashMustMatchGuest')
    for key, stage_name, wanted in (('baselineAnchor', 'full-containment', baseline_manifest),
            ('fixtureAnchor', 'configuration', receipt.get('fixtureManifestSHA256'))):
        _keys(value[key], ('stage', 'sha256'))
        if (type(wanted) is not str or not SHA.fullmatch(wanted)
                or value[key]['sha256'] != wanted or type(value[key]['stage']) is not str
                or not re.fullmatch('[0-9]{2}-' + stage_name, value[key]['stage'])):
            raise QaError('ActualBrowserSourceFixtureAnchorsRequired')
    _keys(image_anchors, ('web', 'worker', 'post'))
    if (any(type(part) is not str or not SHA.fullmatch(part) for part in image_anchors.values())
            or value['nativeImageAnchors'] != image_anchors):
        raise QaError('ActualCurrentImageAnchorsRequired')
    _keys(value['anchor'], ('stage', 'sha256'))
    if (not re.fullmatch('[0-9]{2}-final-attestation', value['anchor']['stage'] or '')
            or type(value['anchor']['sha256']) is not str or not SHA.fullmatch(value['anchor']['sha256'])):
        raise QaError('ActualGuestSealedAnchorRequired')
    return copy.deepcopy(value)


def run_owned(source, slot, checks, image_manifest, *, _relay=Relay, _journal=PublicJournal,
              _adapter=RemoteAdapter, _source_recheck=None, _image_handoff=None):
    Authority(source, slot, 'NEW_WRITABLE_QA_REHEARSAL_ONLY').validate()
    checked = hosted_checks(checks, source)
    # GitHub's full response contains unused URLs/metadata and can exceed one
    # private IPC frame. Send only the already validated public check contract.
    checks = {'check_runs': [dict(row, head_sha=source) for row in checked['checks']]}
    if type(image_manifest) is not str or not SHA.fullmatch(image_manifest): raise QaError('ExactImageManifestRequired')
    image_proof = public_image_handoff(REPO, source, image_manifest) if _image_handoff is None else _image_handoff(source, image_manifest)
    relay = journal = adapter = None
    result = {'status': 'STOP', 'code': 'OwnedQaFailed_RawWithheld', 'sourceSHA': source, 'slot': slot,
        'nativeExecutionProven': False, 'phaseComplete': False, 'cutover': False}
    try:
        relay = _relay(source, slot)
        relay.preclaim(checks, image_manifest)  # No local family claimed on access/image/source failure.
        journal = _journal()
        journal.put('intent.json', {'operation': 'one-owned-staging-writable-qa', 'sourceSHA': source,
            'slot': slot, 'imageManifestSHA256': image_manifest, 'retryAllowed': False,
            'oldSlotsReplayed': False, 'phaseComplete': False, 'cutover': False})
        relay.begin()
        adapter = _adapter(relay, journal, source, slot)
        workflow = BoundedQaController(adapter, journal,
            Authority(source, slot, 'NEW_WRITABLE_QA_REHEARSAL_ONLY')).run()
        journal.put('workflow-result.json', workflow)  # Preserve its NATIVE_UNPROVEN status exactly.
        reply = relay.call('finalise'); _keys(reply, ('attestation',))
        receipt = adapter.browser.require_receipt()
        attestation = final_attestation(reply['attestation'], source, slot, receipt,
            adapter.baseline_manifest, image_proof['nativeImageAnchors'])
        journal.put('guest-attestation.json', attestation)
        if (workflow['status'] != 'WORKFLOW_PASS_NATIVE_UNPROVEN' or adapter.tls_proof is None
                or not adapter.forward_closed or adapter.browser_receipt != receipt
                or receipt['sourceSHA'] != source or receipt['slot'] != slot):
            raise QaError('ActualWorkflowBrowserTlsAndCleanupRequired')
        closing, relay = relay, None
        closed = closing.close()
        journal.verify()
        if _source_recheck is None or _source_recheck(source, journal) is not True:
            raise QaError('CurrentSourceRecheckRequired')
        journal.put('owned-browser-receipt.json', receipt)
        journal.put('relay-closed.json', closed)
        result.update(status='PASS', code='OwnedWritableQaNativeProofOnly', nativeExecutionProven=True,
            guestManifestSHA256=attestation['anchor']['sha256'], sourceRechecked=True,
            googleLoginProven=False, realSmtpProven=False, signupNewUserProven=False)
    except BaseException:
        # Never serialize private protocol frames or raw exception messages.
        result.update(status='STOP', code='OwnedQaFailed_RawWithheld', nativeExecutionProven=False)
    finally:
        if relay is not None:
            try: relay.close()
            except BaseException: result.update(status='STOP', code='OwnedQaCleanupUnknown_HardStop', nativeExecutionProven=False)
        if journal is not None:
            try:
                journal.put('result.json', result)
                result['manifestSHA256'] = journal.seal()
            except BaseException:
                result.update(status='STOP', code='OwnedEvidenceSealFailed_HardStop', nativeExecutionProven=False)
            finally:
                try: journal.close()
                except BaseException: result.update(status='STOP', code='OwnedEvidenceCloseFailed_HardStop', nativeExecutionProven=False)
    return result


def _public_file(path, maximum=16000000):
    before = path.lstat()
    if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or stat.S_ISLNK(before.st_mode)
            or getattr(before, 'st_file_attributes', 0) & 0x400 or before.st_size > maximum):
        raise QaError('RegularPublicImageArtifactRequired')
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_BINARY', 0))
    try:
        held = os.fstat(fd)
        if PublicJournal._identity(held) != PublicJournal._identity(before): raise QaError('ImageArtifactIdentityChanged')
        chunks, size = [], 0
        while True:
            part = os.read(fd, 8192)
            if not part: break
            size += len(part)
            if size > maximum: raise QaError('PublicImageArtifactLimit')
            chunks.append(part)
        if PublicJournal._identity(path.lstat()) != PublicJournal._identity(held): raise QaError('ImageArtifactIdentityChanged')
        return b''.join(chunks)
    finally: os.close(fd)


def public_image_handoff(repo, source, expected):
    """Exact local public handoff only. WSL must still verify archive/VM Store."""
    if type(expected) is not str or not SHA.fullmatch(expected): raise QaError('ExactImageManifestRequired')
    root = Path(repo) / IMAGE_FAMILY
    try:
        PublicJournal._path_guard(root)
        if {item.name for item in root.iterdir()} != IMAGE_FILES: raise QaError('ExactFourImageArtifactsRequired')
        body = _public_file(root / 'manifest.json')
        if hashlib.sha256(body).hexdigest() != expected: raise QaError('CurrentImageManifestHashMismatch')
        manifest = json.loads(body)
        _keys(manifest, ('version', 'artifacts'))
        rows = manifest['artifacts']
        if (type(manifest['version']) is not int or manifest['version'] != 1 or type(rows) is not list
                or len(rows) != 3 or any(type(row) is not dict or set(row) != {'name', 'sha256'} for row in rows)
                or {row['name'] for row in rows} != IMAGE_FILES - {'manifest.json'}
                or any(type(row['sha256']) is not str or not SHA.fullmatch(row['sha256']) for row in rows)):
            raise QaError('ExactThreeImageManifestEntriesRequired')
        contents = {name: _public_file(root / name) for name in IMAGE_FILES - {'manifest.json'}}
        if any(hashlib.sha256(contents[row['name']]).hexdigest() != row['sha256'] for row in rows):
            raise QaError('CurrentImageArtifactHashMismatch')
        values = {name: json.loads(content) for name, content in contents.items()}
        intent, native, result = (values[name] for name in ('intent.json', 'native-result.json', 'result.json'))
        if (any(type(value) is not dict or value.get('sourceSHA') != source for value in values.values())
                or result.get('status') != 'PASS' or result.get('runtimeDeployed') is not False
                or result.get('phaseComplete') is not False or result.get('cutover') is not False
                or result.get('nativeRetryAllowed') is not False
                or intent.get('guestFamily') != '.env.p8-webmock-images-current01'
                or intent.get('oldSlotsReplayed') is not False or intent.get('runtimeActivation') is not False):
            raise QaError('SameHeadCompletedImageProducerRequired')
        from p8_webqa_config import image_pair
        image_pair(native, expected_source_sha=source)
        anchors = native.get('nativeImageAnchors')
        _keys(anchors, ('web', 'worker', 'post'))
        if any(type(part) is not str or not SHA.fullmatch(part) for part in anchors.values()):
            raise QaError('CurrentImagePublicAnchorsRequired')
        if _public_file(root / 'manifest.json') != body: raise QaError('CurrentImageManifestChanged')
        return {'manifestSHA256': expected, 'nativeImageAnchors': copy.deepcopy(anchors)}
    except QaError: raise
    except BaseException: raise QaError('PublicImageHandoffRejected_RawWithheld') from None


def source_identity(image_manifest, *, journal=None, _read=None, _repo=REPO):
    system = os.environ.get('SystemRoot', r'C:\Windows')
    env = {'SystemRoot': system, 'WINDIR': system, 'PATH': str(Path(system) / 'System32'),
        'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull}
    git = r'C:\Program Files\Git\cmd\git.exe'
    def read(args):
        try:
            if _read is not None: return _read(args)
            return subprocess.check_output([git, '-C', str(_repo), *args], env=env,
                stderr=subprocess.DEVNULL, timeout=30)
        except BaseException: raise QaError('PublicCommittedSourceReadFailed_RawWithheld') from None
    if read(['branch', '--show-current']).decode().strip() != 'codex/oracle-migration-p8': raise QaError('CommittedP8BranchRequired')
    sha = read(['rev-parse', 'HEAD']).decode().strip()
    if not SOURCE.fullmatch(sha): raise QaError('ExactCommittedSourceRequired')
    public_image_handoff(_repo, sha, image_manifest)
    scratch = (Path(_repo) / '.codex-tmp').resolve()
    for entry in sys.path:
        path = Path(entry or '.').resolve()
        if path == scratch or path.is_relative_to(scratch): raise QaError('ScratchMustNotBeImportable')
    allowed = {IMAGE_FAMILY + '/' + name for name in IMAGE_FILES}
    if journal is not None:
        if not isinstance(journal, PublicJournal) or journal.root != Path(_repo) / 'docs/evidence/p8/writable-qa-current01':
            raise QaError('ActualHeldCurrentQaJournalRequired')
        journal.verify()
        allowed.update('docs/evidence/p8/writable-qa-current01/' + name for name in journal.entries)
    body = read(['status', '--porcelain=v1', '--untracked-files=all', '-z'])
    if type(body) is not bytes or len(body) > 2000000 or body and not body.endswith(b'\0'):
        raise QaError('BoundedNulGitStatusRequired')
    seen = set()
    for row in body.split(b'\0')[:-1]:
        try: text = row.decode('utf-8')
        except UnicodeError: raise QaError('GitStatusEncodingRejected') from None
        if not text.startswith('?? '): raise QaError('DirtyTrackedSourceRefused')
        name = text[3:]
        if (not name or name.startswith('/') or '\\' in name or any(part in ('', '.', '..') for part in name.split('/'))
                or any(c in name for c in '\r\n\0') or name in seen): raise QaError('UnsafeUntrackedPathRefused')
        seen.add(name)
        if not name.startswith('.codex-tmp/') and name not in allowed:
            raise QaError('UntrackedSourceOrUnapprovedEvidenceRefused')
    return sha


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if args in ([], ['--dry-run']):
        print(json.dumps(plan() | {'operator': 'WINDOWS_OWNED_PRIVATE_QA', 'localFamilyClaimed': False}, sort_keys=True)); return 0
    parser = argparse.ArgumentParser()
    parser.add_argument('--run-owned-staging-only', action='store_true', required=True)
    parser.add_argument('--hosted-checks-stdin', action='store_true', required=True)
    parser.add_argument('--image-manifest', required=True)
    parsed = parser.parse_args(args)
    if sys.platform != 'win32' or not SHA.fullmatch(parsed.image_manifest): raise QaError('ExplicitWindowsOwnedInvocationRequired')
    source = source_identity(parsed.image_manifest)
    body = sys.stdin.buffer.read(1000001)
    if not body or len(body) > 1000000: raise QaError('BoundedPublicHostedInputRequired')
    try: checks = json.loads(body)
    except (ValueError, UnicodeError): raise QaError('PublicHostedInputRejected') from None
    hosted_checks(checks, source)
    slot = 'writable-qa-' + datetime.now(timezone.utc).strftime('%Y%m%dt%H%M%Sz') + '-' + uuid.uuid4().hex[:8]
    result = run_owned(source, slot, checks, parsed.image_manifest,
        _source_recheck=lambda expected, journal: source_identity(parsed.image_manifest, journal=journal) == expected)
    print(json.dumps(result, sort_keys=True)); return 0 if result['status'] == 'PASS' else 1


if __name__ == '__main__':
    try: raise SystemExit(main())
    except QaError:
        print(json.dumps({'status': 'STOP', 'code': 'OwnedOperatorPrerequisiteFailed_RawWithheld',
            'nativeExecutionProven': False, 'phaseComplete': False, 'cutover': False})); raise SystemExit(1)
