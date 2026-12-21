"""Real exported PG17 snapshot leases on an already-bootstrapped owned target.

Import and construction are inert. Entering checks RestoreTarget's actual
custody and starts two fixed, private-Unix-socket psql holders by immutable
container ID. The original read-only protocol, monitor, rollback, deadline,
redaction and forced-cleanup semantics are reused without changing their module.
No source .env, env-exec mount, connection URI or inherited secrets are used.

This is only a target snapshot component, not authentication/full restore proof.
The caller MUST close the lease before RestoreTarget.cleanup(), in a finally
block even after startup/rollback failure: killing a Docker client does not
prove its server transaction ended. No target is created or removed here.
"""
from contextlib import contextmanager
import hashlib
import json
import os
import re
import subprocess
import threading
import time

import backup_snapshots as original
from p8_restore_stream import target_names
from restore_target import RestoreTarget, validate_metadata

PARTS = ('database', 'queue')


class TargetSnapshotLease(original.SnapshotLease):
    """Only the actual RestoreTarget capability, never arbitrary command hooks."""
    def __init__(self, target, *, startup_timeout=10, close_timeout=5, maximum_hold_seconds=1800):
        if type(target) is not RestoreTarget:
            raise ValueError('ActualOwnedRestoreTargetRequired')
        super().__init__(startup_timeout=startup_timeout, close_timeout=close_timeout,
                         maximum_hold_seconds=maximum_hold_seconds)
        self._target = target
        self._bound = None

    def _custody(self):
        """Native custody on entry/check; pin the capability, never retarget it."""
        try:
            target = self._target
            if (type(target) is not RestoreTarget or target.claimed is not True
                    or target.bootstrapped is not True or target.pending is not False
                    or target.removed is not False or target.cleanup_attempted is not False
                    or type(target.container) is not str or not re.fullmatch('[0-9a-f]{64}', target.container)):
                raise ValueError('BootstrappedOwnedTargetRequired')
            names = target_names(target.token)
            if target.names != names:
                raise ValueError('OriginalOwnedTargetNamesRequired')
            source = validate_metadata(target.source)  # Validates RAM data only, never credentials/files.
            state = (target.token, target.container, source['pgBindir'], source['bootstrapRole'],
                     names['container'], names['database'], names['queueDatabase'],
                     str(target.root), str(target.data),
                     hashlib.sha256(json.dumps(source, sort_keys=True, separators=(',', ':')).encode()).hexdigest())
            if self._bound is not None and state != self._bound:
                raise ValueError('OwnedTargetBindingChanged')
            row = target._inspect()  # Existing exact labels/image/user/mount/host-inode/network guard.
            if (type(row) is not dict or row.get('running') is not True
                    or row.get('id') != target.container or row.get('name') != '/' + names['container']):
                raise ValueError('RunningExactOwnedTargetRequired')
            if self._bound is None:
                self._bound = state
        except Exception:
            self._fail('OwnedTargetSnapshotCustodyFailed_RawWithheld')
            self._raise()

    def _command(self, part):
        if part not in PARTS or self._bound is None:
            raise ValueError('BoundOwnedTargetSnapshotPartRequired')
        _, container, bindir, admin, _, app_database, queue_database, *_ = self._bound
        database = app_database if part == 'database' else queue_database
        return ('/usr/bin/docker', 'exec', '-i', container, bindir + '/psql', '-XqAt',
                '--no-password', '-h', '/tmp', '-U', admin, '--dbname=' + database,
                '-v', 'ON_ERROR_STOP=1', '-P', 'pager=off')

    @property
    def report(self):
        report = super().report
        report.update(scope='OWNED_TARGET_EXPORTED_SNAPSHOTS_ONLY',
                      targetBindingSHA256=(hashlib.sha256(json.dumps(self._bound).encode()).hexdigest()
                                           if self._bound is not None else None),
                      callerTargetCleanupRequired=True, targetCleanupPerformedByLease=False,
                      sourceAgeAuthenticityVerified=False, fullVerificationPassed=False)
        return report

    def check(self):
        if self._entered and not self._closed.is_set():
            self._custody()
        return super().check()

    def __enter__(self):
        if self._entered or self._closed.is_set() or os.name != 'posix':
            raise ValueError('OnePosixTargetSnapshotLeaseEntryRequired')
        self._entered = True
        self._started = time.monotonic()
        try:
            # Same lifecycle as original.SnapshotLease.__enter__, with no
            # monkeypatch/global command callback: only target-bound startup.
            for part in PARTS:
                self._custody()
                child = subprocess.Popen(self._command(part), stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0, shell=False,
                    env=dict(original.ENVIRONMENT), start_new_session=True, close_fds=True)
                holder = original._Holder(part, child, self._fail)
                self._holders.append(holder)
                holder.start()
                if child.stdin.write(original.OPEN_SQL) != len(original.OPEN_SQL):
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
            if not isinstance(error, original.SnapshotError):
                self._fail('SnapshotStartupFailed_RawWithheld')
            self.close()
            self._raise()


@contextmanager
def exported_target_snapshots(target, *, startup_timeout=10, close_timeout=5, maximum_hold_seconds=1800):
    """Hold BOTH tokens through target comparisons, then require explicit close.

    Always use inside try/finally with caller-owned target.cleanup() in finally.
    These independent DB snapshots prove no write fence, age authentication,
    source/Storage/globals consistency, containment or full restore readiness.
    """
    with TargetSnapshotLease(target, startup_timeout=startup_timeout, close_timeout=close_timeout,
                             maximum_hold_seconds=maximum_hold_seconds) as lease:
        yield lease
