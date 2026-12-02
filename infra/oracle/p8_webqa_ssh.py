"""Pinned duplex SSH for the owned QA operator, not a standalone native CLI.

Only the existing agent and console-verified host key are usable. The public
bootstrap is argv; the complete program and every subsequent RPC use pipes.
Import/construction performs no credential lookup, process or network action.
"""
from dataclasses import dataclass
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import socket
import stat
import subprocess
import threading

IP = '132.145.28.134'
MAX_PROGRAM = 16_000_000
BOOTSTRAP = r'''import hashlib,json,sys
try:
 stream=sys.stdin.buffer
 header=stream.readline(100)
 if not header.endswith(b'\n') or len(header)>99:raise ValueError()
 fields=header[:-1].split(b' ')
 if len(fields)!=2 or not fields[0].isdigit():raise ValueError()
 length=int(fields[0]);expected=fields[1].decode('ascii')
 if not 0<length<=16000000 or len(expected)!=64 or any(c not in '0123456789abcdef' for c in expected):raise ValueError()
 chunks=[];remaining=length
 while remaining:
  part=stream.read(min(65536,remaining))
  if not part:raise ValueError()
  chunks.append(part);remaining-=len(part)
 source=b''.join(chunks)
 if hashlib.sha256(source).hexdigest()!=expected:raise ValueError()
 exec(compile(source,'<owned-qa-pinned-guest>','exec'),{'__name__':'__main__'})
except BaseException:
 sys.stdout.write(json.dumps({'version':1,'type':'fatal','code':'OwnedQaGuestStopped_RawWithheld'})+'\n');sys.stdout.flush();sys.exit(1)
'''


class SshBoundaryError(RuntimeError):
    """Fixed codes only; no native stderr/arguments/source/RPC in exceptions."""


def write_all(stream, body):
    if type(body) is not bytes or not body or len(body) > MAX_PROGRAM:
        raise SshBoundaryError('BoundedQaPipeBytesRequired')
    position = 0
    while position < len(body):
        count = stream.write(memoryview(body)[position:])
        if type(count) is not int or not 0 < count <= len(body) - position:
            raise SshBoundaryError('QaPipeWriteIncomplete_RawWithheld')
        position += count


@dataclass(frozen=True)
class Identity:
    known_hosts: Path
    key: Path
    agent_socket: Path
    private_directory: Path
    fingerprint: str


def local_identity():
    """No prompt, enrollment, key replacement, OCI call or transport fallback."""
    import host_ssh
    from security_session import private_file
    from ssh_agent_session import ensure_agent, boot_directory, expected_fingerprint
    state = json.loads(private_file(host_ssh.HOST_JOURNAL))
    if (state.get('verified') is not True or state.get('publicIP') != IP
            or private_file(host_ssh.KNOWN_HOSTS) != state.get('knownHostsLine')):
        raise SshBoundaryError('ExistingConsoleVerifiedQaHostRequired')
    agent = ensure_agent()
    if agent.get('keyLoaded') is not True or agent.get('keyFingerprint') != expected_fingerprint():
        raise SshBoundaryError('ExistingQaSshIdentityNotLoaded_NoPrompt')
    return Identity(host_ssh.KNOWN_HOSTS, host_ssh.KEY_DIRECTORY / 'ssh_ed25519',
                    Path(agent['socket']), boot_directory(), agent['keyFingerprint'])


def identity_fields(identity):
    if (type(identity) is not Identity or any(not path.is_absolute() or '\n' in str(path)
            or '\r' in str(path) for path in (identity.known_hosts, identity.key,
                identity.agent_socket, identity.private_directory))
            or not re.fullmatch(r'SHA256:[A-Za-z0-9+/]{43}', identity.fingerprint)):
        raise SshBoundaryError('ExactQaSshIdentityRequired')


def command(identity, source_sha, slot, *, bastion_port=None):
    identity_fields(identity)
    if (type(source_sha) is not str or not re.fullmatch('[a-f0-9]{40}', source_sha)
            or type(slot) is not str or not re.fullmatch('writable-qa-[0-9]{8}t[0-9]{6}z-[a-f0-9]{8}', slot)
            or bastion_port is not None and (type(bastion_port) is not int or not 1024 <= bastion_port <= 65535)):
        raise SshBoundaryError('ExactQaTransportIdentityRequired')
    name = 'qa-' + hashlib.sha256((source_sha + ':' + slot).encode()).hexdigest()[:12] + '.sock'
    control = identity.private_directory / name
    if len(os.fsencode(control)) >= 104:
        raise SshBoundaryError('BoundedPrivateQaControlSocketRequired')
    options = ('BatchMode=yes', 'IdentitiesOnly=yes', 'StrictHostKeyChecking=yes',
        'PasswordAuthentication=no', 'KbdInteractiveAuthentication=no', 'ForwardAgent=no',
        'ClearAllForwardings=yes', 'SendEnv=-*', 'ConnectTimeout=10', 'ServerAliveInterval=10',
        'ServerAliveCountMax=3', 'GlobalKnownHostsFile=/dev/null',
        'UserKnownHostsFile=' + str(identity.known_hosts), 'IdentityAgent=' + str(identity.agent_socket),
        'ControlPersist=no', 'HostKeyAlias=' + IP)
    args = ['/usr/bin/ssh', '-T', '-F', '/dev/null', '-M', '-S', str(control)]
    args += [part for option in options for part in ('-o', option)]
    if bastion_port is not None:
        args += ['-p', str(bastion_port)]
    args += ['-i', str(identity.key), 'ubuntu@' + ('127.0.0.1' if bastion_port is not None else IP),
             shlex.join(['sudo', '-n', '/usr/bin/python3', '-I', '-u', '-c', BOOTSTRAP])]
    return args, control


def forward_target(value, source_sha):
    expected = {'containerId', 'containerName', 'sourceSHA', 'network', 'ip', 'port', 'fixture'}
    if (type(value) is not dict or set(value) != expected
            or type(value.get('containerId')) is not str
            or not re.fullmatch('[a-f0-9]{64}', value.get('containerId', ''))
            or value.get('containerName') != 'ir35-p8-webqa01-caddy'
            or value.get('sourceSHA') != source_sha or value.get('network') != 'ir35-staging_backend'
            or value.get('fixture') != 'webqa01' or type(value.get('port')) is not int or value['port'] != 8443):
        raise SshBoundaryError('ExactOwnedQaForwardTargetRequired')
    try:
        address = ipaddress.IPv4Address(value['ip'])
        if address not in ipaddress.IPv4Network('172.18.0.0/16') or address in (
                ipaddress.IPv4Address('172.18.0.0'), ipaddress.IPv4Address('172.18.0.1'),
                ipaddress.IPv4Address('172.18.255.255')):
            raise ValueError()
    except (ValueError, TypeError):
        raise SshBoundaryError('OwnedPrivateQaAddressRequired') from None
    return str(address)


class PinnedDuplex:
    def __init__(self, identity, source_sha, slot, *, bastion_port=None, popen=subprocess.Popen,
                 run=subprocess.run):
        self.args, self.control = command(identity, source_sha, slot, bastion_port=bastion_port)
        self.identity, self.source_sha, self.slot = identity, source_sha, slot
        self.popen, self.run, self.process, self.forward = popen, run, None, None
        self.close_attempted = self.forward_cancel_attempted = False
        self.stderr_bytes, self.stderr_hash = 0, hashlib.sha256()
        self.stderr_failed = False
        self.environment = {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8',
                            'TERM': 'dumb', 'SSH_AUTH_SOCK': str(identity.agent_socket)}

    def start(self, program):
        if self.close_attempted or self.process is not None or type(program) is not bytes or not 0 < len(program) <= MAX_PROGRAM:
            raise SshBoundaryError('NewBoundedQaProgramRequired_NoReplay')
        if self.control.exists() or self.control.is_symlink():
            raise SshBoundaryError('QaControlSocketAlreadyExists_NoOverwrite')
        info = self.identity.private_directory.lstat()
        if (not stat.S_ISDIR(info.st_mode) or self.identity.private_directory.is_symlink()
                or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700):
            raise SshBoundaryError('OwnerOnlyQaControlDirectoryRequired')
        try:
            self.process = self.popen(self.args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, env=self.environment, bufsize=0, start_new_session=True)
            if any(getattr(self.process, name, None) is None for name in ('stdin', 'stdout', 'stderr')):
                raise SshBoundaryError('PrivateQaProcessPipesRequired')
            def consume():
                try:
                    while True:
                        part = self.process.stderr.read(65536)
                        if not part: break
                        self.stderr_bytes += len(part); self.stderr_hash.update(part)
                except BaseException:
                    self.stderr_failed = True
            self.error_thread = threading.Thread(target=consume, daemon=True)
            self.error_thread.start()
            header = (str(len(program)) + ' ' + hashlib.sha256(program).hexdigest() + '\n').encode()
            write_all(self.process.stdin, header); write_all(self.process.stdin, program)
            self.process.stdin.flush()
            return self.process.stdin, self.process.stdout
        except BaseException:
            self.close()
            raise SshBoundaryError('PinnedQaChannelStartFailed_RawWithheld') from None

    def _control_call(self, operation, specification):
        if (operation not in ('forward', 'cancel') or specification != self.forward
                or type(specification) is not str
                or not re.fullmatch(r'127\.0\.0\.1:[0-9]{4,5}:172\.18\.[0-9]{1,3}\.[0-9]{1,3}:8443', specification)):
            raise SshBoundaryError('FixedOwnedQaForwardOperationRequired')
        args = ['/usr/bin/ssh', '-T', '-F', '/dev/null', '-S', str(self.control), '-O', operation,
            '-o', 'BatchMode=yes', '-o', 'ExitOnForwardFailure=yes', '-o', 'ClearAllForwardings=no',
            '-L', specification, 'ubuntu@' + IP]
        try:
            reply = self.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, env=self.environment, timeout=15, check=False)
        except Exception:
            raise SshBoundaryError('OwnedQaForwardOperationFailed_RawWithheld') from None
        if type(reply.stderr) is bytes:
            self.stderr_bytes += len(reply.stderr); self.stderr_hash.update(reply.stderr)
        if reply.returncode:
            raise SshBoundaryError('OwnedQaForwardOperationFailed_RawWithheld')

    def open_forward(self, attestation):
        if self.process is None or self.process.poll() is not None or self.forward is not None:
            raise SshBoundaryError('OneLiveOwnedQaForwardRequired')
        address = forward_target(attestation, self.source_sha)
        # Reserve a loopback port, then require OpenSSH to bind that exact port.
        # A bind race fails; it never falls back or selects another destination.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reservation:
            reservation.bind(('127.0.0.1', 0)); port = reservation.getsockname()[1]
        specification = '127.0.0.1:' + str(port) + ':' + address + ':8443'
        self.forward = specification  # Record intent before an ambiguous control call.
        self._control_call('forward', specification)
        return {'host': '127.0.0.1', 'port': port, 'fixture': 'webqa01'}

    def close_forward(self):
        if self.forward is None:
            return {'tunnelClosed': True}
        if self.forward_cancel_attempted:
            raise SshBoundaryError('OwnedQaForwardCancelConsumed_NoRetry')
        self.forward_cancel_attempted = True
        specification = self.forward
        self._control_call('cancel', specification)
        self.forward = None
        return {'tunnelClosed': True}

    def close(self):
        if self.close_attempted:
            raise SshBoundaryError('OwnedQaChannelCloseConsumed_NoRetry')
        self.close_attempted = True
        if self.process is None:
            return
        try:
            if self.forward is not None and self.process.poll() is None:
                self.close_forward()
        finally:
            if self.process.stdin is not None:
                try: self.process.stdin.close()
                except OSError: pass
            try:
                exit_code = self.process.wait(timeout=700)
                if type(exit_code) is not int or exit_code != 0:
                    raise SshBoundaryError('QaGuestExitFailed_CleanupUnconfirmed_NoRetry')
            except subprocess.TimeoutExpired:
                try:
                    self.process.terminate(); self.process.wait(timeout=15)
                except Exception:
                    raise SshBoundaryError('QaGuestCleanupUnconfirmed_NoRetry') from None
                raise SshBoundaryError('QaGuestCleanupUnconfirmed_NoRetry') from None
            except SshBoundaryError:
                raise
            except Exception:
                raise SshBoundaryError('QaGuestCleanupUnconfirmed_NoRetry') from None
            finally:
                if hasattr(self, 'error_thread'):
                    try:
                        self.error_thread.join(timeout=10)
                        alive = self.error_thread.is_alive()
                    except BaseException:
                        raise SshBoundaryError('QaStderrDrainUnconfirmed_NoRetry') from None
                    if alive:
                        raise SshBoundaryError('QaStderrDrainUnconfirmed_NoRetry')
                    if self.stderr_failed:
                        raise SshBoundaryError('QaStderrDrainFailed_RawWithheld_NoRetry')

    def diagnostic(self):
        return {'stderrBytes': self.stderr_bytes, 'stderrSha256Prefix': self.stderr_hash.hexdigest()[:16],
                'stderrDrainFailed': self.stderr_failed, 'rawStderrPublished': False, 'phaseComplete': False}
