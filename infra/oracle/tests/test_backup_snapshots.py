"""Public fake processes and harmless owned subprocesses; no DB/native proof."""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import backup_snapshots as snapshots
import backup_stream

PUBLIC_TOKEN = b'00000004-000000B1-1'
PUBLIC_PROTOCOL = b'170006\non\nrepeatable read\n' + PUBLIC_TOKEN + b'\n'


class FakeInput:
    def __init__(self, owner):
        self.owner, self.closed, self.writes = owner, False, []
    def write(self, body):
        self.writes.append(body)
        if body == snapshots.OPEN_SQL:
            if self.owner.startup_error:
                raise OSError('PRIVATE_STARTUP_SENTINEL')
            if self.owner.protocol is not None:
                self.owner.feed_stdout(self.owner.protocol)
            if self.owner.diagnostic:
                os.write(self.owner.stderr_write, self.owner.diagnostic)
            if self.owner.early_exit is not None:
                self.owner.finish(self.owner.early_exit)
        elif body == snapshots.CLOSE_SQL:
            self.owner.rollback = True
            if not self.owner.ignore_close:
                self.owner.finish(self.owner.close_code)
        else:
            raise AssertionError('Only fixed transaction SQL is allowed')
        return len(body)
    def flush(self):
        pass
    def close(self):
        self.closed = True


class FakeChild:
    _next_pid = 900_000
    def __init__(self, *, protocol=PUBLIC_PROTOCOL, diagnostic=b'', early_exit=None,
                 close_code=0, ignore_close=False, startup_error=False):
        self.pid = FakeChild._next_pid
        FakeChild._next_pid += 1
        self.returncode = None
        self.protocol, self.diagnostic = protocol, diagnostic
        self.early_exit, self.close_code, self.ignore_close = early_exit, close_code, ignore_close
        self.startup_error, self.rollback = startup_error, False
        out, self.stdout_write = os.pipe()
        err, self.stderr_write = os.pipe()
        self.stdout = os.fdopen(out, 'rb', buffering=0)
        self.stderr = os.fdopen(err, 'rb', buffering=0)
        self.stdin = FakeInput(self)
        self._writes_closed = False
    def feed_stdout(self, value):
        os.write(self.stdout_write, value)
    def finish(self, code):
        self.returncode = code
        if not self._writes_closed:
            self._writes_closed = True
            os.close(self.stdout_write); os.close(self.stderr_write)
    def poll(self):
        return self.returncode
    def wait(self, timeout=None):
        deadline = time.monotonic() + timeout if timeout is not None else float('inf')
        while self.returncode is None:
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired('public-owned-fixture', timeout)
            time.sleep(0.001)
        return self.returncode


class FakeFactory:
    def __init__(self, *behaviours):
        self.behaviours, self.children, self.calls, self.killed = list(behaviours), [], [], []
    def popen(self, args, **kwargs):
        self.calls.append((args, kwargs))
        value = self.behaviours.pop(0) if self.behaviours else {}
        if isinstance(value, Exception):
            raise value
        child = FakeChild(**value)
        self.children.append(child)
        return child
    def killpg(self, pid, signum):
        self.killed.append((pid, signum))
        matches = [child for child in self.children if child.pid == pid]
        if len(matches) != 1 or signum != signal.SIGKILL:
            raise AssertionError('Only this factory owned groups may be killed')
        matches[0].finish(-signal.SIGKILL)
    @contextlib.contextmanager
    def installed(self):
        with patch.object(snapshots.subprocess, 'Popen', side_effect=self.popen), \
                patch.object(snapshots.os, 'killpg', side_effect=self.killpg):
            yield self
        for child in self.children:
            child.finish(child.returncode if child.returncode is not None else -9)
            for pipe in (child.stdout, child.stderr):
                if not pipe.closed:
                    pipe.close()


def wait_for(predicate, seconds=1):
    deadline = time.monotonic() + seconds
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError('Public fixture condition not observed')
        time.sleep(0.005)


class BackupSnapshotTests(unittest.TestCase):
    def test_fixed_commands_and_no_caller_sql_database_or_dsn(self):
        for part, database in (('database', 'ir35_p5_app'), ('queue', 'postgres')):
            command = snapshots.snapshot_command(part)
            self.assertEqual(command, backup_stream.BASE + ('psql', '-XqAt', '--no-password', '-U',
                'supabase_admin', '--dbname=' + database, '-v', 'ON_ERROR_STOP=1', '-P', 'pager=off'))
            self.assertNotIn('--no-owner', command)
        for invalid in ('production', 'ir35_p5_app', 'postgres://PRIVATE_PASS@host/db', '', None, True, []):
            with self.assertRaises(ValueError) as failure:
                snapshots.snapshot_command(invalid)
            self.assertNotIn('PRIVATE_PASS', str(failure.exception))
        self.assertEqual(snapshots.OPEN_SQL, b'BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\n'
            b"SELECT current_setting('server_version_num');\nSELECT current_setting('transaction_read_only');\n"
            b"SELECT current_setting('transaction_isolation');\nSELECT pg_export_snapshot();\n")
        self.assertEqual(snapshots.CLOSE_SQL, b'ROLLBACK;\n\\q\n')

    def test_import_and_lease_construction_are_inert(self):
        spec = importlib.util.spec_from_file_location('snapshot_import_fixture', snapshots.__file__)
        module = importlib.util.module_from_spec(spec)
        with patch.object(subprocess, 'Popen', side_effect=AssertionError('No spawn on import')) as spawn, \
                patch.object(os, 'open', side_effect=AssertionError('No file on import')) as opened:
            spec.loader.exec_module(module)
            lease = module.SnapshotLease()
            self.assertFalse(lease._entered)
            spawn.assert_not_called(); opened.assert_not_called()

    def test_invalid_deadlines_refused_before_process_start(self):
        with patch.object(subprocess, 'Popen') as spawn:
            for key, values in (('startup_timeout', (True, 0, -1, 11, float('nan'), float('inf'), '1')),
                                ('close_timeout', (True, 0, 6)), ('maximum_hold_seconds', (True, 0, 1801))):
                for value in values:
                    with self.assertRaises(ValueError):
                        snapshots.SnapshotLease(**{key: value})
            spawn.assert_not_called()

    def test_closing_an_inert_lease_cannot_pass_or_later_start_children(self):
        lease = snapshots.SnapshotLease()
        with patch.object(subprocess, 'Popen') as spawn:
            lease.close()
            self.assertEqual(lease.report['status'], 'FAIL')
            self.assertEqual(lease.report['code'], 'EnteredSnapshotLeaseRequired')
            with self.assertRaises(ValueError):
                with lease:
                    self.fail('A closed lease cannot be reused')
            spawn.assert_not_called()

    def test_both_snapshots_live_through_body_then_both_rollback_and_exit_zero(self):
        with FakeFactory().installed() as factory:
            with snapshots.exported_snapshots() as lease:
                self.assertTrue(lease.check())
                self.assertEqual(lease.snapshots, {'database': PUBLIC_TOKEN.decode(), 'queue': PUBLIC_TOKEN.decode()})
                supplied = lease.snapshots; supplied['queue'] = 'CHANGED_ONLY_CALLER_COPY'
                self.assertEqual(lease.snapshots['queue'], PUBLIC_TOKEN.decode())
                self.assertTrue(all(child.poll() is None and not child.rollback for child in factory.children))
            self.assertTrue(all(child.rollback and child.returncode == 0 for child in factory.children))
            self.assertTrue(all(child.stdin.writes == [snapshots.OPEN_SQL, snapshots.CLOSE_SQL] for child in factory.children))
            self.assertEqual(factory.killed, [])
            self.assertEqual(lease.report['status'], 'PASS')
            self.assertTrue(lease.report['childrenReaped'])
            self.assertFalse(lease.report['writerFreezeProven'])
            self.assertFalse(lease.report['storageOrGlobalsConsistencyProven'])
            self.assertNotIn(PUBLIC_TOKEN.decode(), json.dumps(lease.report))

    def test_no_inherited_environment_or_secrets_and_exact_process_ownership(self):
        with patch.dict(os.environ, {'PGPASSWORD': 'PRIVATE_ENV_SENTINEL', 'TOKEN': 'PRIVATE_TOKEN'}), \
                FakeFactory().installed() as factory:
            with snapshots.exported_snapshots():
                pass
        self.assertEqual(len(factory.calls), 2)
        for args, kwargs in factory.calls:
            self.assertEqual(kwargs['env'], {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8'})
            self.assertFalse(kwargs['shell'])
            self.assertTrue(kwargs['start_new_session']); self.assertTrue(kwargs['close_fds'])
            self.assertEqual(kwargs['bufsize'], 0)
            self.assertNotIn('PRIVATE_', repr((args, kwargs)))

    def test_wrong_server_transaction_or_snapshot_protocol_refused(self):
        protocols = (PUBLIC_PROTOCOL.replace(b'170006', b'160011'),
            PUBLIC_PROTOCOL.replace(b'170006', b'180001'), PUBLIC_PROTOCOL.replace(b'\non\n', b'\noff\n'),
            PUBLIC_PROTOCOL.replace(b'repeatable read', b'read committed'),
            PUBLIC_PROTOCOL.replace(PUBLIC_TOKEN, b'postgres://PRIVATE_PASS@host/db'),
            PUBLIC_PROTOCOL + b'PRIVATE_EXTRA\n', b'x'*257)
        for protocol in protocols:
            with self.subTest(shape=len(protocol)), FakeFactory({'protocol': protocol}).installed() as factory:
                with self.assertRaises(snapshots.SnapshotError) as failure:
                    with snapshots.exported_snapshots(startup_timeout=0.1):
                        self.fail('Invalid source protocol cannot enter caller')
                self.assertTrue(failure.exception.report['childrenReaped'])
                self.assertNotIn('PRIVATE_', str(failure.exception) + json.dumps(failure.exception.report))
                self.assertTrue(all(child.rollback for child in factory.children))

    def test_second_holder_spawn_failure_rolls_back_first_and_redacts_exception(self):
        with FakeFactory({}, OSError('PRIVATE_SPAWN_SENTINEL')).installed() as factory:
            with self.assertRaises(snapshots.SnapshotError) as failure:
                with snapshots.exported_snapshots():
                    self.fail('Both holders must exist')
            self.assertEqual(failure.exception.report['code'], 'SnapshotStartupFailed_RawWithheld')
            self.assertEqual(len(factory.children), 1)
            self.assertTrue(factory.children[0].rollback)
            self.assertEqual(factory.children[0].returncode, 0)
            self.assertNotIn('PRIVATE_SPAWN', str(failure.exception) + json.dumps(failure.exception.report))

    def test_startup_stdin_failure_closes_the_already_owned_child(self):
        with FakeFactory({'startup_error': True}).installed() as factory:
            with self.assertRaises(snapshots.SnapshotError):
                with snapshots.exported_snapshots():
                    self.fail('Failed stdin cannot yield a snapshot')
            self.assertTrue(factory.children[0].rollback)
            self.assertEqual(factory.children[0].returncode, 0)

    def test_startup_timeout_is_failure_even_when_cleanup_rolls_back_successfully(self):
        with FakeFactory({'protocol': None}).installed() as factory:
            with self.assertRaises(snapshots.SnapshotError) as failure:
                with snapshots.exported_snapshots(startup_timeout=0.03, close_timeout=0.2):
                    self.fail('A missing token cannot enter caller')
            self.assertEqual(failure.exception.report['code'], 'SnapshotStartupDeadline')
            self.assertTrue(factory.children[0].rollback)
            self.assertEqual(factory.children[0].returncode, 0)

    def test_early_zero_exit_does_not_prove_a_held_transaction(self):
        with FakeFactory({'early_exit': 0}).installed():
            with self.assertRaises(snapshots.SnapshotError) as failure:
                with snapshots.exported_snapshots(startup_timeout=0.1):
                    self.fail('Closed snapshot cannot enter caller')
            self.assertIn(failure.exception.report['code'], ('SnapshotHolderExitedEarly', 'SnapshotStdoutClosedEarly'))

    def test_late_unexpected_stdout_is_reported_and_closes_both_leases(self):
        with FakeFactory().installed() as factory:
            with self.assertRaises(snapshots.SnapshotError) as failure:
                with snapshots.exported_snapshots() as lease:
                    factory.children[0].feed_stdout(b'PRIVATE_LATE_OUTPUT\n')
                    wait_for(lambda: lease._code is not None)
                    lease.check()
            self.assertEqual(failure.exception.report['code'], 'UnexpectedSnapshotStdout')
            self.assertTrue(all(child.rollback for child in factory.children))
            self.assertNotIn('PRIVATE_LATE', json.dumps(failure.exception.report))

    def test_stderr_is_hash_and_length_only_and_never_printed(self):
        secret = b'password=PRIVATE_STDERR_SENTINEL\n'
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output), \
                FakeFactory({'diagnostic': secret}).installed():
            with snapshots.exported_snapshots() as lease:
                pass
        self.assertEqual(output.getvalue(), '')
        first = lease.report['holders'][0]
        self.assertEqual(first['stderrBytes'], len(secret))
        self.assertEqual(first['stderrSHA256Prefix'], hashlib.sha256(secret).hexdigest()[:16])
        self.assertNotIn(secret.decode(), json.dumps(lease.report))

    def test_stderr_overflow_fails_closed_without_unbounded_raw_capture(self):
        with FakeFactory({'diagnostic': b'S'*(snapshots.STDERR_LIMIT+1)}).installed():
            with self.assertRaises(snapshots.SnapshotError) as failure:
                with snapshots.exported_snapshots():
                    self.fail('Overlong stderr must fail before yielding')
            self.assertEqual(failure.exception.report['code'], 'SnapshotStderrLimitExceeded')
            self.assertNotIn('SSSS', json.dumps(failure.exception.report))

    def test_caller_failure_still_rolls_back_and_closes_both(self):
        with FakeFactory().installed() as factory:
            with self.assertRaisesRegex(LookupError, '^public caller fixture$'):
                with snapshots.exported_snapshots():
                    raise LookupError('public caller fixture')
            self.assertTrue(all(child.rollback and child.returncode == 0 for child in factory.children))

    def test_nonzero_rollback_is_never_success(self):
        with FakeFactory({}, {'close_code': 7}).installed():
            with self.assertRaises(snapshots.SnapshotError) as failure:
                with snapshots.exported_snapshots():
                    pass
            self.assertEqual(failure.exception.report['code'], 'SnapshotCleanupFailed')
            self.assertIn('SnapshotRollbackNonzeroExit', failure.exception.report['cleanupErrors'])
            self.assertTrue(failure.exception.report['childrenReaped'])

    def test_rollback_timeout_kills_and_reaps_only_owned_groups(self):
        with FakeFactory({'ignore_close': True}, {'ignore_close': True}).installed() as factory:
            with self.assertRaises(snapshots.SnapshotError) as failure:
                with snapshots.exported_snapshots(close_timeout=0.03):
                    pass
            self.assertEqual(factory.killed, [(child.pid, signal.SIGKILL) for child in factory.children])
            self.assertTrue(failure.exception.report['childrenReaped'])
            self.assertIn('SnapshotRollbackDeadline', failure.exception.report['cleanupErrors'])
            self.assertTrue(failure.exception.report['forcedProcessCleanup'])
            self.assertEqual(failure.exception.report['serverTransactionClosure'],
                             'UNPROVEN_ON_FAILURE_REQUIRES_COORDINATOR_RECONCILIATION')
            self.assertFalse(failure.exception.report['independentServerClosureProbePerformed'])

    def test_background_deadline_failure_cannot_be_hidden_from_caller(self):
        with FakeFactory().installed() as factory:
            with self.assertRaises(snapshots.SnapshotError) as failure:
                with snapshots.exported_snapshots(maximum_hold_seconds=0.1) as lease:
                    wait_for(lease._closed.is_set)
                    self.assertTrue(all(child.rollback for child in factory.children))
                    lease.check()
            self.assertEqual(failure.exception.report['code'], 'SnapshotHoldDeadline')

    def test_thread_start_failure_cannot_orphan_the_recorded_child(self):
        with FakeFactory().installed() as factory, \
                patch.object(threading.Thread, 'start', side_effect=RuntimeError('PRIVATE_THREAD_SENTINEL')):
            with self.assertRaises(snapshots.SnapshotError) as failure:
                with snapshots.exported_snapshots():
                    self.fail('No live reader means no lease')
            self.assertEqual(len(factory.children), 1)
            self.assertTrue(factory.children[0].rollback)
            self.assertEqual(factory.children[0].returncode, 0)
            self.assertNotIn('PRIVATE_THREAD', json.dumps(failure.exception.report))


REAL_FIXTURE = r'''
import sys, time
opening = %r
closing = %r
if sys.stdin.buffer.read(len(opening)) != opening: sys.exit(7)
sys.stdout.buffer.write(%r); sys.stdout.buffer.flush()
sys.stderr.buffer.write(b'PUBLIC_OWNED_FIXTURE\n'); sys.stderr.buffer.flush()
if sys.stdin.buffer.read(len(closing)) != closing: sys.exit(8)
sys.stderr.buffer.write(b'PUBLIC_ROLLBACK_CONFIRMED\n'); sys.stderr.buffer.flush()
sys.exit(0)
''' % (snapshots.OPEN_SQL, snapshots.CLOSE_SQL, PUBLIC_PROTOCOL)


@unittest.skipUnless(os.name == 'posix', 'Real process-group fixture requires POSIX')
class RealOwnedSnapshotProcessTests(unittest.TestCase):
    def test_real_owned_subprocesses_hold_then_rollback_with_no_docker_or_network(self):
        original = subprocess.Popen
        children, fixed_calls = [], []
        def spawn(args, **kwargs):
            fixed_calls.append(args)
            child = original((sys.executable, '-I', '-u', '-c', REAL_FIXTURE), **kwargs)
            children.append(child)
            return child
        with patch.object(snapshots.subprocess, 'Popen', side_effect=spawn):
            with snapshots.exported_snapshots() as lease:
                self.assertEqual(lease.snapshots, {'database': PUBLIC_TOKEN.decode(), 'queue': PUBLIC_TOKEN.decode()})
                self.assertTrue(all(child.poll() is None for child in children))
                time.sleep(0.03)
                self.assertTrue(lease.check())
            self.assertTrue(all(child.returncode == 0 for child in children))
            self.assertEqual(fixed_calls, [snapshots.snapshot_command('database'), snapshots.snapshot_command('queue')])
            self.assertTrue(all(row['stdoutClosed'] and row['stderrClosed'] for row in lease.report['holders']))
            self.assertEqual(lease.report['status'], 'PASS')

    def test_real_nonresponsive_owned_children_killed_not_an_unrelated_process(self):
        original = subprocess.Popen
        children = []
        foreign = original(('/bin/sleep', '20'), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, start_new_session=True)
        fixture = REAL_FIXTURE.replace("sys.stderr.buffer.write(b'PUBLIC_ROLLBACK_CONFIRMED\\n'); sys.stderr.buffer.flush()",
                                       "time.sleep(20)")
        def spawn(args, **kwargs):
            child = original((sys.executable, '-I', '-u', '-c', fixture), **kwargs)
            children.append(child)
            return child
        try:
            with patch.object(snapshots.subprocess, 'Popen', side_effect=spawn):
                with self.assertRaises(snapshots.SnapshotError) as failure:
                    with snapshots.exported_snapshots(close_timeout=0.1):
                        pass
            self.assertTrue(failure.exception.report['childrenReaped'])
            self.assertTrue(all(child.returncode == -signal.SIGKILL for child in children))
            self.assertIsNone(foreign.poll())
        finally:
            foreign.terminate(); foreign.wait(timeout=2)
            for child in children:
                if child.poll() is None:
                    os.killpg(child.pid, signal.SIGKILL); child.wait(timeout=2)


if __name__ == '__main__':
    unittest.main()
