"""Fixed PG17 read-only snapshot leases for the existing backup producers.

Import and construction are inert. Only entering ``exported_snapshots`` starts
the two fixed local Docker/psql commands. The tokens remain valid only while
both owned transactions are alive; callers must keep the lease around every
dump and call ``check`` before accepting the result. These are two independent
database snapshots, NOT a cross-database/Storage/global-role write fence.
No connection string, password, inherited environment or private key is read.
"""
from contextlib import contextmanager
import hashlib
import math
import os
import re
import signal
import subprocess
import threading
import time

from backup_stream import BASE

DATABASES = {'database': 'ir35_p5_app', 'queue': 'postgres'}
TOKEN = re.compile(rb'[0-9A-F]{8}-[0-9A-F]{8}-[1-9][0-9]*')
OPEN_SQL = (b'BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\n'
            b"SELECT current_setting('server_version_num');\n"
            b"SELECT current_setting('transaction_read_only');\n"
            b"SELECT current_setting('transaction_isolation');\n"
            b'SELECT pg_export_snapshot();\n')
CLOSE_SQL = b'ROLLBACK;\n\\q\n'
STDERR_LIMIT = 65_536
STDOUT_LIMIT = 256
ENVIRONMENT = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin',
               'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8'}


class SnapshotError(RuntimeError):
    """Fixed code plus a redacted report; never include native output."""
    def __init__(self, report):
        self.report = report
        super().__init__(report['code'])


def snapshot_command(part):
    if type(part) is not str or part not in DATABASES:
        raise ValueError('FixedBackupDatabaseRequired')
    return BASE + ('psql', '-XqAt', '--no-password', '-U', 'supabase_admin',
                   '--dbname=' + DATABASES[part], '-v', 'ON_ERROR_STOP=1',
                   '-P', 'pager=off')


def _seconds(value, ceiling):
    return type(value) in (int, float) and math.isfinite(value) and 0 < value <= ceiling


class _Holder:
    def __init__(self, part, child, fail):
        self.part, self.child, self.fail = part, child, fail
        self.ready = threading.Event()
        self.stdout_done = threading.Event()
        self.stderr_done = threading.Event()
        self.closing = False
        self.snapshot = None
        self.stdout_bytes = 0
        self.stderr_bytes = 0
        self.stderr_sha = hashlib.sha256()
        self.lock = threading.Lock()
        self.threads = []

    def start(self):
        # The owner records this child BEFORE thread startup, so even a local
        # thread-construction failure cannot orphan an already-started psql.
        for target in (self._stdout, self._stderr):
            thread = threading.Thread(target=target, daemon=True)
            thread.start()
            self.threads.append(thread)

    def _stdout(self):
        pending, lines = b'', []
        try:
            while chunk := self.child.stdout.read(4096):
                with self.lock:
                    self.stdout_bytes += len(chunk)
                    if self.stdout_bytes > STDOUT_LIMIT or self.snapshot is not None:
                        self.fail('UnexpectedSnapshotStdout')
                        continue
                    pending += chunk
                    while b'\n' in pending:
                        line, pending = pending.split(b'\n', 1)
                        lines.append(line)
                    if len(lines) > 4 or (len(lines) == 4 and pending):
                        self.fail('UnexpectedSnapshotStdout')
                    elif len(lines) == 4:
                        if (not re.fullmatch(rb'17[0-9]{4}', lines[0]) or lines[1] != b'on'
                                or lines[2] != b'repeatable read' or not TOKEN.fullmatch(lines[3])):
                            self.fail('Pg17ReadOnlySnapshotProtocolRequired')
                        else:
                            self.snapshot = lines[3].decode('ascii')
                            self.ready.set()
            if pending or not self.closing:
                self.fail('SnapshotStdoutClosedEarly')
        except Exception:
            self.fail('SnapshotStdoutCaptureFailed')
        finally:
            self.stdout_done.set()

    def _stderr(self):
        try:
            while chunk := self.child.stderr.read(4096):
                with self.lock:
                    self.stderr_bytes += len(chunk)
                    self.stderr_sha.update(chunk)
                    if self.stderr_bytes > STDERR_LIMIT:
                        self.fail('SnapshotStderrLimitExceeded')
        except Exception:
            self.fail('SnapshotStderrCaptureFailed')
        finally:
            self.stderr_done.set()

    def diagnostic(self):
        with self.lock:
            return {'part': self.part, 'stdoutBytes': self.stdout_bytes,
                    'stderrBytes': self.stderr_bytes,
                    'stderrSHA256Prefix': self.stderr_sha.copy().hexdigest()[:16],
                    'snapshotSHA256': hashlib.sha256(self.snapshot.encode()).hexdigest()
                        if self.snapshot is not None else None,
                    'exitCode': self.child.returncode,
                    'stdoutClosed': self.stdout_done.is_set(),
                    'stderrClosed': self.stderr_done.is_set()}


class SnapshotLease:
    """No caller-controlled database, SQL, process command or secret input."""
    def __init__(self, *, startup_timeout=10, close_timeout=5, maximum_hold_seconds=1800):
        if (not _seconds(startup_timeout, 10) or not _seconds(close_timeout, 5)
                or not _seconds(maximum_hold_seconds, 1800)):
            raise ValueError('BoundedSnapshotDeadlinesRequired')
        self.startup_timeout, self.close_timeout = startup_timeout, close_timeout
        self.maximum_hold_seconds = maximum_hold_seconds
        self._holders = []
        self._code = None
        self._error_lock = threading.Lock()
        self._close_lock = threading.Lock()
        self._closed = threading.Event()
        self._stop = threading.Event()
        self._monitor = None
        self._started = None
        self._entered = False
        self._cleanup_errors = []
        self._forced_cleanup = False

    def _fail(self, code):
        with self._error_lock:
            if self._code is None:
                self._code = code

    @property
    def report(self):
        passed = (self._entered and self._closed.is_set() and self._code is None
                  and len(self._holders) == 2 and not self._forced_cleanup
                  and all(holder.snapshot is not None and holder.child.returncode == 0
                          and holder.stdout_done.is_set() and holder.stderr_done.is_set()
                          for holder in self._holders))
        reaped = all(holder.child.returncode is not None for holder in self._holders)
        return {'status': 'PASS' if passed else 'FAIL',
                'code': self._code or ('SnapshotLeasesClosed' if self._closed.is_set() else 'SnapshotLeasesHeld'),
                'holders': [holder.diagnostic() for holder in self._holders],
                'childrenReaped': reaped, 'hostClientsReaped': reaped,
                'forcedProcessCleanup': self._forced_cleanup,
                'serverTransactionClosure': ('EXPLICIT_ROLLBACK_PSQL_ZERO_EXIT' if passed else
                    'UNPROVEN_ON_FAILURE_REQUIRES_COORDINATOR_RECONCILIATION'),
                'independentServerClosureProbePerformed': False,
                'cleanupErrors': list(self._cleanup_errors),
                'independentDatabaseSnapshots': True, 'writerFreezeProven': False,
                'storageOrGlobalsConsistencyProven': False, 'phaseComplete': False,
                'rawOutputPrinted': False, 'credentialsInArgumentsOrEnvironment': False}

    def _raise(self):
        raise SnapshotError(self.report) from None

    def _alive(self):
        if self._started is not None and time.monotonic() - self._started > self.maximum_hold_seconds:
            self._fail('SnapshotHoldDeadline')
        for holder in self._holders:
            try:
                if holder.child.poll() is not None and not holder.closing:
                    self._fail('SnapshotHolderExitedEarly')
            except Exception:
                self._fail('SnapshotHolderInspectionFailed_RawWithheld')

    def check(self):
        if not self._entered or self._closed.is_set():
            self._fail('LiveEnteredSnapshotLeasesRequired')
        self._alive()
        if self._code is not None:
            self._raise()
        if len(self._holders) != 2 or any(not holder.ready.is_set() for holder in self._holders):
            self._fail('BothExportedSnapshotsRequired')
            self._raise()
        return True

    @property
    def snapshots(self):
        self.check()
        return {holder.part: holder.snapshot for holder in self._holders}

    def _watch(self):
        while not self._stop.wait(0.02):
            self._alive()
            if self._code is not None:
                self.close()
                return

    def __enter__(self):
        if self._entered or self._closed.is_set() or os.name != 'posix':
            raise ValueError('OnePosixSnapshotLeaseEntryRequired')
        self._entered = True
        self._started = time.monotonic()
        try:
            for part in DATABASES:
                child = subprocess.Popen(snapshot_command(part), stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0, shell=False,
                    env=dict(ENVIRONMENT), start_new_session=True, close_fds=True)
                holder = _Holder(part, child, self._fail)
                self._holders.append(holder)
                holder.start()
                if child.stdin.write(OPEN_SQL) != len(OPEN_SQL):
                    self._fail('SnapshotStartupInputIncomplete')
                child.stdin.flush()
                deadline = time.monotonic() + self.startup_timeout
                while not holder.ready.wait(0.01):
                    self._alive()
                    if self._code is not None:
                        self._raise()
                    if time.monotonic() >= deadline:
                        self._fail('SnapshotStartupDeadline')
                        self._raise()
                self._alive()
                if self._code is not None:
                    self._raise()
            self.check()
            self._monitor = threading.Thread(target=self._watch, daemon=True)
            self._monitor.start()
            return self
        except BaseException as error:
            if not isinstance(error, SnapshotError):
                self._fail('SnapshotStartupFailed_RawWithheld')
            self.close()
            self._raise()

    def _kill(self, holder):
        self._forced_cleanup = True
        try:
            os.killpg(holder.child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except Exception:
            self._cleanup_errors.append('OwnedSnapshotGroupKillFailed')

    def close(self):
        """Send both rollbacks first; bounded exit/drain, then owned kill/reap."""
        with self._close_lock:
            if self._closed.is_set():
                return
            if not self._entered:
                self._fail('EnteredSnapshotLeaseRequired')
            self._stop.set()
            deadline = time.monotonic() + self.close_timeout
            for holder in self._holders:
                holder.closing = True
                try:
                    running = holder.child.poll() is None
                except Exception:
                    running = True
                    self._cleanup_errors.append('SnapshotCloseInspectionFailed_RawWithheld')
                if running:
                    try:
                        if holder.child.stdin.write(CLOSE_SQL) != len(CLOSE_SQL):
                            self._cleanup_errors.append('SnapshotRollbackInputIncomplete')
                        holder.child.stdin.flush()
                    except Exception:
                        self._cleanup_errors.append('SnapshotRollbackInputFailed_RawWithheld')
                try:
                    holder.child.stdin.close()
                except Exception:
                    self._cleanup_errors.append('SnapshotStdinCloseFailed')
            for holder in self._holders:
                try:
                    code = holder.child.wait(timeout=max(0.001, deadline-time.monotonic()))
                    if code != 0:
                        self._cleanup_errors.append('SnapshotRollbackNonzeroExit')
                except subprocess.TimeoutExpired:
                    self._cleanup_errors.append('SnapshotRollbackDeadline')
                    self._kill(holder)
                    try:
                        holder.child.wait(timeout=1)
                    except Exception:
                        self._cleanup_errors.append('OwnedSnapshotChildReapFailed')
                except Exception:
                    self._cleanup_errors.append('OwnedSnapshotChildWaitFailed')
                    self._kill(holder)
                    try:
                        holder.child.wait(timeout=1)
                    except Exception:
                        self._cleanup_errors.append('OwnedSnapshotChildReapFailed')
            for holder in self._holders:
                for thread in holder.threads:
                    thread.join(timeout=max(0.001, deadline-time.monotonic()))
                if any(thread.is_alive() for thread in holder.threads):
                    self._cleanup_errors.append('SnapshotPipeDrainDeadline')
                    self._kill(holder)
                    for thread in holder.threads:
                        thread.join(timeout=1)
                for pipe in (holder.child.stdout, holder.child.stderr):
                    if not any(thread.is_alive() for thread in holder.threads):
                        try:
                            pipe.close()
                        except Exception:
                            self._cleanup_errors.append('SnapshotPipeCloseFailed_RawWithheld')
                if any(thread.is_alive() for thread in holder.threads):
                    self._cleanup_errors.append('OwnedSnapshotPipeReapFailed')
            if self._cleanup_errors:
                self._fail('SnapshotCleanupFailed')
            self._closed.set()

    def __exit__(self, error_type, error, traceback):
        if error_type is None:
            try:
                self.check()
            except SnapshotError:
                pass
        self.close()
        if self._monitor is not None and self._monitor is not threading.current_thread():
            self._monitor.join(timeout=self.close_timeout+3)
            if self._monitor.is_alive():
                self._fail('SnapshotMonitorReapFailed')
        if self._code is not None:
            self._raise()
        return False


@contextmanager
def exported_snapshots(*, startup_timeout=10, close_timeout=5, maximum_hold_seconds=1800):
    """Hold both fixed snapshot tokens until all producer work has finished.

    Caller must separately prove source writers/object/global-role consistency,
    actual owned target/cost/free eligibility, full manifests and restore. This
    context neither claims that evidence nor installs/enables a backup timer.
    """
    with SnapshotLease(startup_timeout=startup_timeout, close_timeout=close_timeout,
                       maximum_hold_seconds=maximum_hold_seconds) as lease:
        yield lease
