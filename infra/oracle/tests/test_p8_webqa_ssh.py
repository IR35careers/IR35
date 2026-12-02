"""Pinned QA SSH boundary with fake processes/sockets and synthetic streams."""
from contextlib import ExitStack, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import shlex
import socket
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import p8_webqa_ssh as ssh

SOURCE = 'a' * 40
SLOT = 'writable-qa-20261130t110000z-0123abcd'
FINGERPRINT = 'SHA256:' + 'A' * 43
SENTINEL = 'SYNTHETIC_PRIVATE_FIXTURE_NEVER_A_REAL_SECRET'


class Writer:
    def __init__(self, *, maximum=None, outcome=None):
        self.body = bytearray(); self.maximum = maximum; self.outcome = outcome
        self.closed = False; self.flushed = 0
    def write(self, body):
        if self.outcome is not None: return self.outcome(body)
        count = len(body) if self.maximum is None else min(len(body), self.maximum)
        self.body.extend(body[:count]); return count
    def flush(self): self.flushed += 1
    def close(self): self.closed = True


class Process:
    def __init__(self, *, writer=None, stderr=b'', exits=(0,)):
        self.stdin = writer or Writer(); self.stdout = io.BytesIO(); self.stderr = io.BytesIO(stderr)
        self.exits = list(exits); self.returncode = None; self.waits = []; self.terminated = False
    def poll(self): return self.returncode
    def wait(self, timeout):
        self.waits.append(timeout)
        result = self.exits.pop(0) if self.exits else self.returncode
        if isinstance(result, BaseException): raise result
        self.returncode = result; return result
    def terminate(self): self.terminated = True


class Reservation:
    def __init__(self): self.bound = None; self.closed = False
    def __enter__(self): return self
    def __exit__(self, *unused): self.closed = True
    def bind(self, address): self.bound = address
    def getsockname(self): return ('127.0.0.1', 45678)


def target(**changes):
    return {'containerId': 'b' * 64, 'containerName': 'ir35-p8-webqa01-caddy',
        'sourceSHA': SOURCE, 'network': 'ir35-staging_backend', 'ip': '172.18.0.250',
        'port': 8443, 'fixture': 'webqa01'} | changes


class QaSshTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack(); self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory(prefix='ssh-')))
        self.directory = self.root / 'a'; self.directory.mkdir(mode=0o700)
        self.identity = ssh.Identity(self.root / 'known', self.root / 'encrypted-key',
            self.root / 'agent.sock', self.directory, FINGERPRINT)
        for name in ('Popen', 'run', 'check_output', 'check_call', 'call'):
            self.stack.enter_context(patch.object(subprocess, name, side_effect=AssertionError('Native process forbidden')))
        for name in ('socket', 'create_connection', 'getaddrinfo'):
            self.stack.enter_context(patch.object(socket, name, side_effect=AssertionError('Network forbidden')))

    def channel(self, process=None, run=None, **options):
        process = process or Process()
        spawn = Mock(return_value=process)
        control = run or Mock(return_value=types.SimpleNamespace(returncode=0, stdout=b'', stderr=b''))
        value = ssh.PinnedDuplex(self.identity, SOURCE, SLOT, popen=spawn, run=control, **options)
        return value, process, spawn, control

    def execute_bootstrap(self, packet):
        # BufferedReader may prefetch RPC bytes. The guest must keep using that
        # same stdin buffer after reading exactly the declared program length.
        output = io.StringIO(); stream = io.BufferedReader(io.BytesIO(packet), buffer_size=65536)
        with patch.object(sys, 'stdin', types.SimpleNamespace(buffer=stream)), redirect_stdout(output):
            try: exec(compile(ssh.BOOTSTRAP, '<synthetic-public-bootstrap>', 'exec'), {})
            except SystemExit as error: return error.code, output.getvalue()
        return 0, output.getvalue()

    def packet(self, source, *, digest=None, length=None, suffix=b''):
        expected = digest or hashlib.sha256(source).hexdigest()
        return (str(len(source) if length is None else length) + ' ' + expected + '\n').encode() + source + suffix

    def test_constructor_has_no_private_lookup_process_or_network_action(self):
        with patch.object(ssh, 'local_identity', side_effect=AssertionError('Identity lookup forbidden')):
            channel, process, spawn, run = self.channel()
        spawn.assert_not_called(); run.assert_not_called(); self.assertIsNone(channel.process)

    def test_pinned_flags_alias_public_bootstrap_and_private_program_only_on_stdin(self):
        channel, process, spawn, run = self.channel(Process(writer=Writer(maximum=7)))
        program = ('print(' + repr(SENTINEL) + ')\n').encode()
        writer, reader = channel.start(program)
        args, options = spawn.call_args.args[0], spawn.call_args.kwargs
        for option in ('BatchMode=yes', 'StrictHostKeyChecking=yes', 'IdentitiesOnly=yes',
                       'PasswordAuthentication=no', 'KbdInteractiveAuthentication=no',
                       'ForwardAgent=no', 'ClearAllForwardings=yes', 'GlobalKnownHostsFile=/dev/null',
                       'HostKeyAlias=' + ssh.IP, 'ControlPersist=no'):
            self.assertIn(option, args)
        self.assertEqual(args[:5], ['/usr/bin/ssh', '-T', '-F', '/dev/null', '-M'])
        self.assertEqual(shlex.split(args[-1]), ['sudo', '-n', '/usr/bin/python3', '-I', '-u', '-c', ssh.BOOTSTRAP])
        self.assertNotIn(SENTINEL, repr(args)); self.assertNotIn(SENTINEL, repr(options['env']))
        self.assertEqual(bytes(writer.body), self.packet(program))
        self.assertIs(reader, process.stdout); self.assertEqual(options['bufsize'], 0)
        self.assertIs(options['stdin'], subprocess.PIPE); self.assertTrue(options['start_new_session'])
        channel.close(); run.assert_not_called()

    def test_bastion_transport_keeps_original_public_host_alias_and_has_no_proxy_fallback(self):
        args, control = ssh.command(self.identity, SOURCE, SLOT, bastion_port=45679)
        self.assertIn('ubuntu@127.0.0.1', args); self.assertIn('HostKeyAlias=' + ssh.IP, args)
        self.assertEqual(args[args.index('-p') + 1], '45679')
        self.assertNotIn('ProxyCommand', repr(args)); self.assertNotIn('ProxyJump', repr(args))

    def test_identity_relative_newline_and_transport_path_port_inputs_are_rejected(self):
        for replacement in (Path('relative'), Path('/tmp/foreign\npath')):
            identity = ssh.Identity(replacement, self.identity.key, self.identity.agent_socket,
                                    self.directory, FINGERPRINT)
            with self.assertRaises(ssh.SshBoundaryError): ssh.command(identity, SOURCE, SLOT)
        for sha, slot, port in (('../bad', SLOT, None), (SOURCE, '../path', None),
                               (SOURCE, SLOT, 22), (SOURCE, SLOT, True), (SOURCE, SLOT, 65536)):
            with self.assertRaises(ssh.SshBoundaryError): ssh.command(self.identity, sha, slot, bastion_port=port)

    def test_buffered_program_frame_leaves_following_rpc_intact(self):
        program = b'import json,sys\nprint(json.dumps({"rpc":sys.stdin.buffer.readline().decode()}))\n'
        code, output = self.execute_bootstrap(self.packet(program, suffix=b'{"public":"rpc"}\n'))
        self.assertEqual(code, 0); self.assertEqual(json.loads(output), {'rpc': '{"public":"rpc"}\n'})

    def test_digest_oversize_truncation_and_source_errors_are_redacted(self):
        source = ('raise ValueError(' + repr(SENTINEL) + ')\n').encode()
        for packet in (self.packet(source, digest='0' * 64), self.packet(source, length=ssh.MAX_PROGRAM + 1),
                       self.packet(source, length=len(source) + 10), self.packet(source),
                       b'NOT_A_VALID_HEADER\n' + source):
            code, output = self.execute_bootstrap(packet)
            self.assertEqual(code, 1); self.assertNotIn(SENTINEL, output)
            self.assertEqual(json.loads(output), {'version': 1, 'type': 'fatal', 'code': 'OwnedQaGuestStopped_RawWithheld'})

    def test_write_all_handles_short_writes_without_duplicate_or_lost_bytes(self):
        writer = Writer(maximum=3); body = b'public-frame-and-next-rpc'
        ssh.write_all(writer, body); self.assertEqual(bytes(writer.body), body)

    def test_write_all_rejects_zero_boolean_none_negative_and_overreported_progress(self):
        for count in (0, False, True, None, -1, 10):
            writer = Writer(outcome=lambda body, result=count: result)
            with self.assertRaisesRegex(ssh.SshBoundaryError, 'QaPipeWriteIncomplete'):
                ssh.write_all(writer, b'abc')

    def test_empty_nonbytes_and_oversize_programs_never_spawn(self):
        channel, process, spawn, run = self.channel()
        for program in (b'', SENTINEL, b'x' * (ssh.MAX_PROGRAM + 1)):
            with self.assertRaises(ssh.SshBoundaryError): channel.start(program)
        spawn.assert_not_called(); run.assert_not_called()

    def test_stale_control_file_or_symlink_is_retained_and_never_overwritten(self):
        channel, process, spawn, run = self.channel()
        channel.control.write_bytes(b'RETAINED_PUBLIC_FIXTURE')
        with self.assertRaisesRegex(ssh.SshBoundaryError, 'ControlSocketAlreadyExists'):
            channel.start(b'pass\n')
        self.assertEqual(channel.control.read_bytes(), b'RETAINED_PUBLIC_FIXTURE'); spawn.assert_not_called()
        other = self.directory / 'different.sock'; other.symlink_to(self.root / 'missing')
        channel.control = other
        with self.assertRaisesRegex(ssh.SshBoundaryError, 'ControlSocketAlreadyExists'): channel.start(b'pass\n')
        self.assertTrue(other.is_symlink()); spawn.assert_not_called()

    def test_private_control_directory_mode_owner_and_symlink_guards_precede_spawn(self):
        channel, process, spawn, run = self.channel(); self.directory.chmod(0o755)
        with self.assertRaisesRegex(ssh.SshBoundaryError, 'OwnerOnlyQaControlDirectory'): channel.start(b'pass\n')
        self.directory.chmod(0o700)
        with patch.object(ssh.os, 'getuid', return_value=os.getuid() + 1):
            with self.assertRaisesRegex(ssh.SshBoundaryError, 'OwnerOnlyQaControlDirectory'): channel.start(b'pass\n')
        link = self.root / 'link'; link.symlink_to(self.directory, target_is_directory=True)
        identity = ssh.Identity(self.identity.known_hosts, self.identity.key, self.identity.agent_socket, link, FINGERPRINT)
        linked = ssh.PinnedDuplex(identity, SOURCE, SLOT, popen=spawn, run=run)
        with self.assertRaisesRegex(ssh.SshBoundaryError, 'OwnerOnlyQaControlDirectory'): linked.start(b'pass\n')
        spawn.assert_not_called()

    def identity_modules(self, *, loaded=True, matching=True, verified=True):
        host = types.ModuleType('host_ssh'); host.HOST_JOURNAL = self.root / 'public-host-pin-state'
        host.KNOWN_HOSTS = self.identity.known_hosts; host.KEY_DIRECTORY = self.root
        agent = types.ModuleType('ssh_agent_session')
        agent.ensure_agent = Mock(return_value={'keyLoaded': loaded, 'keyFingerprint': FINGERPRINT if matching else 'SHA256:' + 'B' * 43,
                                                'socket': str(self.identity.agent_socket)})
        agent.boot_directory = Mock(return_value=self.directory); agent.expected_fingerprint = Mock(return_value=FINGERPRINT)
        session = types.ModuleType('security_session')
        line = 'SYNTHETIC_PUBLIC_HOST_KEY\n'
        def private(path):
            if path == host.HOST_JOURNAL: return json.dumps({'verified': verified, 'publicIP': ssh.IP, 'knownHostsLine': line})
            if path == host.KNOWN_HOSTS: return line
            raise AssertionError('Private file outside explicit fake fixture')
        session.private_file = Mock(side_effect=private)
        return {'host_ssh': host, 'ssh_agent_session': agent, 'security_session': session}, agent

    def test_local_identity_uses_existing_matching_agent_and_pinned_known_host_only(self):
        modules, agent = self.identity_modules()
        with patch.dict(sys.modules, modules): observed = ssh.local_identity()
        self.assertEqual(observed.fingerprint, FINGERPRINT); self.assertEqual(observed.private_directory, self.directory)
        agent.ensure_agent.assert_called_once_with(); self.assertFalse(self.identity.key.exists())

    def test_agent_not_loaded_or_wrong_fingerprint_stops_without_prompt_or_retry(self):
        for loaded, matching in ((False, True), (True, False)):
            modules, agent = self.identity_modules(loaded=loaded, matching=matching)
            with patch.dict(sys.modules, modules):
                with self.assertRaisesRegex(ssh.SshBoundaryError, 'NotLoaded_NoPrompt'): ssh.local_identity()
            agent.ensure_agent.assert_called_once_with(); agent.boot_directory.assert_not_called()

    def test_unverified_host_stops_before_even_an_agent_probe(self):
        modules, agent = self.identity_modules(verified=False)
        with patch.dict(sys.modules, modules):
            with self.assertRaisesRegex(ssh.SshBoundaryError, 'ConsoleVerifiedQaHostRequired'): ssh.local_identity()
        agent.ensure_agent.assert_not_called()

    def test_foreign_network_address_public_port_path_and_source_are_rejected(self):
        for address in ('132.145.28.134', '127.0.0.1', '10.0.0.2', '172.19.0.2', '172.18.0.0', '172.18.0.1', '172.18.255.255', '::1'):
            with self.assertRaises(ssh.SshBoundaryError): ssh.forward_target(target(ip=address), SOURCE)
        for change in ({'port': 443}, {'port': 5432}, {'port': True}, {'sourceSHA': 'f' * 40},
                       {'containerName': 'original-caddy'}, {'network': 'foreign'}, {'path': '/admin'}, {'containerId': None}):
            with self.assertRaises(ssh.SshBoundaryError): ssh.forward_target(target(**change), SOURCE)

    def test_forward_and_cancel_are_same_exact_loopback_spec_without_native_tls_claim(self):
        channel, process, spawn, run = self.channel(); channel.start(b'pass\n')
        reservation = Reservation()
        with patch.object(socket, 'socket', return_value=reservation) as factory:
            observed = channel.open_forward(target())
        self.assertEqual(reservation.bound, ('127.0.0.1', 0)); self.assertTrue(reservation.closed)
        self.assertEqual(observed, {'host': '127.0.0.1', 'port': 45678, 'fixture': 'webqa01'})
        self.assertNotIn('tlsVerified', observed); self.assertNotIn('windowsReachable', observed)
        self.assertEqual(channel.close_forward(), {'tunnelClosed': True}); channel.close()
        operations = [item.args[0][item.args[0].index('-O') + 1] for item in run.call_args_list]
        self.assertEqual(operations, ['forward', 'cancel'])
        for item in run.call_args_list:
            args = item.args[0]; self.assertEqual(args[args.index('-L') + 1], '127.0.0.1:45678:172.18.0.250:8443')
            self.assertIn('ExitOnForwardFailure=yes', args); self.assertEqual(item.kwargs['timeout'], 15)

    def test_ambiguous_forward_failure_keeps_intent_then_cleanup_cancels_same_destination(self):
        run = Mock(side_effect=[types.SimpleNamespace(returncode=1, stderr=SENTINEL.encode()), types.SimpleNamespace(returncode=0, stderr=b'')])
        channel, process, spawn, run = self.channel(run=run); channel.start(b'pass\n')
        with patch.object(socket, 'socket', return_value=Reservation()):
            with self.assertRaisesRegex(ssh.SshBoundaryError, 'ForwardOperationFailed') as raised:
                channel.open_forward(target())
        self.assertNotIn(SENTINEL, str(raised.exception)); self.assertIsNotNone(channel.forward)
        channel.close(); self.assertIsNone(channel.forward); self.assertTrue(process.stdin.closed)
        self.assertEqual(run.call_args_list[0].args[0][run.call_args_list[0].args[0].index('-L') + 1],
                         run.call_args_list[1].args[0][run.call_args_list[1].args[0].index('-L') + 1])

    def test_cancel_failure_never_claims_tunnel_closed_but_still_shuts_down_channel(self):
        run = Mock(side_effect=[types.SimpleNamespace(returncode=0, stderr=b''), types.SimpleNamespace(returncode=1, stderr=b'')])
        channel, process, spawn, run = self.channel(run=run); channel.start(b'pass\n')
        with patch.object(socket, 'socket', return_value=Reservation()): channel.open_forward(target())
        with self.assertRaisesRegex(ssh.SshBoundaryError, 'ForwardOperationFailed'): channel.close()
        self.assertTrue(process.stdin.closed); self.assertEqual(process.waits, [700]); self.assertIsNotNone(channel.forward)

    def test_nonzero_exit_is_cleanup_failure_not_success(self):
        for code in (1, 255, True, None):
            channel, process, spawn, run = self.channel(Process(exits=(code,)))
            channel.start(b'pass\n')
            with self.assertRaisesRegex(ssh.SshBoundaryError, 'GuestExitFailed_CleanupUnconfirmed'): channel.close()
            self.assertTrue(process.stdin.closed)

    def test_guest_wait_timeout_terminates_only_owned_process_and_stays_fail_closed(self):
        error = subprocess.TimeoutExpired(SENTINEL, 700)
        channel, process, spawn, run = self.channel(Process(exits=(error, 0)))
        channel.start(b'pass\n')
        with self.assertRaisesRegex(ssh.SshBoundaryError, 'GuestCleanupUnconfirmed_NoRetry') as raised: channel.close()
        self.assertTrue(process.terminated); self.assertEqual(process.waits, [700, 15])
        self.assertNotIn(SENTINEL, str(raised.exception))

    def test_start_write_failure_closes_once_and_refuses_any_second_cleanup(self):
        process = Process(writer=Writer(outcome=lambda unused: 0))
        channel, process, spawn, run = self.channel(process)
        with self.assertRaisesRegex(ssh.SshBoundaryError, 'ChannelStartFailed'): channel.start(b'pass\n')
        self.assertTrue(channel.close_attempted); self.assertEqual(process.waits, [700])
        with self.assertRaisesRegex(ssh.SshBoundaryError, 'CloseConsumed_NoRetry'): channel.close()
        self.assertEqual(process.waits, [700]); run.assert_not_called()

    def test_failed_explicit_cancel_is_not_retried_by_channel_cleanup(self):
        run = Mock(side_effect=[types.SimpleNamespace(returncode=0, stderr=b''), types.SimpleNamespace(returncode=1, stderr=b'')])
        channel, process, spawn, run = self.channel(run=run); channel.start(b'pass\n')
        with patch.object(socket, 'socket', return_value=Reservation()): channel.open_forward(target())
        with self.assertRaisesRegex(ssh.SshBoundaryError, 'ForwardOperationFailed'): channel.close_forward()
        with self.assertRaisesRegex(ssh.SshBoundaryError, 'CancelConsumed_NoRetry'): channel.close()
        self.assertEqual(run.call_count, 2); self.assertEqual(process.waits, [700])
        self.assertTrue(process.stdin.closed)

    def test_failed_start_cleanup_remains_one_attempt_and_preserves_failure(self):
        for exit_code in (1, OSError(SENTINEL)):
            process = Process(writer=Writer(outcome=lambda unused: 0), exits=(exit_code,))
            channel, process, spawn, run = self.channel(process)
            with self.assertRaises(ssh.SshBoundaryError): channel.start(b'pass\n')
            self.assertEqual(process.waits,[700]); self.assertTrue(channel.close_attempted)
            with self.assertRaisesRegex(ssh.SshBoundaryError,'CloseConsumed_NoRetry') as error: channel.close()
            self.assertNotIn(SENTINEL,str(error.exception)); self.assertEqual(process.waits,[700])

    def test_secondary_wait_timeout_and_oserror_have_only_fixed_cleanup_error(self):
        for second in (subprocess.TimeoutExpired(SENTINEL, 15), OSError(SENTINEL)):
            process = Process(exits=(subprocess.TimeoutExpired(SENTINEL, 700), second))
            channel, process, spawn, run = self.channel(process); channel.start(b'pass\n')
            with self.assertRaisesRegex(ssh.SshBoundaryError, 'CleanupUnconfirmed_NoRetry') as raised: channel.close()
            self.assertTrue(process.terminated); self.assertEqual(process.waits, [700, 15])
            self.assertNotIn(SENTINEL, str(raised.exception))

    def test_immediate_wait_oserror_is_redacted_and_never_a_success(self):
        channel, process, spawn, run = self.channel(Process(exits=(OSError(SENTINEL),)))
        channel.start(b'pass\n')
        with self.assertRaisesRegex(ssh.SshBoundaryError, 'CleanupUnconfirmed_NoRetry') as raised: channel.close()
        self.assertNotIn(SENTINEL, str(raised.exception))

    def test_control_timeout_or_oserror_is_fixed_and_never_leaks_command_or_stderr(self):
        for error in (subprocess.TimeoutExpired(SENTINEL, 15, stderr=SENTINEL.encode()), OSError(SENTINEL)):
            run = Mock(side_effect=error); channel, process, spawn, run = self.channel(run=run)
            channel.forward = '127.0.0.1:45678:172.18.0.250:8443'
            with self.assertRaisesRegex(ssh.SshBoundaryError, 'ForwardOperationFailed_RawWithheld') as raised:
                channel._control_call('forward', channel.forward)
            self.assertNotIn(SENTINEL, str(raised.exception)); self.assertEqual(run.call_count, 1)

    def test_foreign_control_operation_or_unowned_spec_fails_before_control_process(self):
        channel, process, spawn, run = self.channel()
        channel.forward = '127.0.0.1:45678:172.18.0.250:8443'
        for operation, specification in (('exit', channel.forward), ('cancel', '0.0.0.0:45678:172.18.0.250:8443'),
                                         ('forward', '127.0.0.1:45678:132.145.28.134:443')):
            with self.assertRaisesRegex(ssh.SshBoundaryError, 'FixedOwnedQaForwardOperationRequired'):
                channel._control_call(operation, specification)
        run.assert_not_called()

    def test_still_live_stderr_drain_never_counts_as_confirmed_cleanup(self):
        channel, process, spawn, run = self.channel(); channel.start(b'pass\n')
        channel.error_thread.join(timeout=1)
        thread = Mock(); thread.is_alive.return_value = True; channel.error_thread = thread
        with self.assertRaisesRegex(ssh.SshBoundaryError, 'StderrDrainUnconfirmed_NoRetry'): channel.close()
        thread.join.assert_called_once_with(timeout=10)

    def test_stderr_read_failure_is_fixed_not_printed_by_thread_excepthook(self):
        class BrokenRead:
            def read(self, maximum): raise OSError(SENTINEL)
        process = Process(); process.stderr = BrokenRead()
        channel, process, spawn, run = self.channel(process)
        with patch.object(threading, 'excepthook') as hook:
            channel.start(b'pass\n'); channel.error_thread.join(timeout=1)
            with self.assertRaisesRegex(ssh.SshBoundaryError, 'StderrDrainFailed_RawWithheld_NoRetry') as raised: channel.close()
        hook.assert_not_called(); self.assertNotIn(SENTINEL, str(raised.exception))

    def test_stderr_join_failure_is_fixed_without_raw_thread_exception(self):
        channel, process, spawn, run = self.channel(); channel.start(b'pass\n'); channel.error_thread.join(timeout=1)
        thread = Mock(); thread.join.side_effect = RuntimeError(SENTINEL); channel.error_thread = thread
        with self.assertRaisesRegex(ssh.SshBoundaryError, 'StderrDrainUnconfirmed_NoRetry') as raised: channel.close()
        self.assertNotIn(SENTINEL, str(raised.exception))

    def test_control_stderr_contributes_only_count_and_hash_to_diagnostic(self):
        first, second = b'SYNTHETIC_STREAM_ERROR', b'SYNTHETIC_CONTROL_ERROR'
        run = Mock(return_value=types.SimpleNamespace(returncode=0, stderr=second))
        channel, process, spawn, run = self.channel(Process(stderr=first), run=run)
        channel.start(b'pass\n'); channel.error_thread.join(timeout=1)
        channel.forward = '127.0.0.1:45678:172.18.0.250:8443'; channel.close_forward(); channel.close()
        self.assertEqual(channel.diagnostic()['stderrBytes'], len(first) + len(second))
        self.assertEqual(channel.diagnostic()['stderrSha256Prefix'], hashlib.sha256(first + second).hexdigest()[:16])

    def test_diagnostic_keeps_only_stderr_length_hash_prefix_and_no_phase_pass(self):
        body = (SENTINEL * 3).encode()
        channel, process, spawn, run = self.channel(Process(stderr=body)); channel.start(b'pass\n'); channel.close()
        observed = channel.diagnostic()
        self.assertEqual(observed, {'stderrBytes': len(body), 'stderrSha256Prefix': hashlib.sha256(body).hexdigest()[:16],
                                   'stderrDrainFailed': False, 'rawStderrPublished': False, 'phaseComplete': False})
        self.assertNotIn(SENTINEL, json.dumps(observed))

    def test_second_start_or_forward_without_live_process_never_replays(self):
        channel, process, spawn, run = self.channel()
        with self.assertRaises(ssh.SshBoundaryError): channel.open_forward(target())
        channel.start(b'pass\n')
        with self.assertRaisesRegex(ssh.SshBoundaryError, 'NewBoundedQaProgramRequired_NoReplay'): channel.start(b'pass\n')
        channel.close(); self.assertEqual(spawn.call_count, 1)


if __name__ == '__main__': unittest.main()
