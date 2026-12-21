"""Only the two live PG17 leases may feed supplemental catalog/row comparisons.

No arguments select a database, SQL file, command, connection URI or role.
Secrets and raw output never enter the report. Clients are bounded and reaped;
failure still requires the coordinator to check server cleanup and containment.
"""
import hashlib
import json
import os
import re
import selectors
import signal
import subprocess
import time

import backup_fidelity as f
from backup_snapshots import SnapshotLease, ENVIRONMENT
from backup_stream import BASE
from data_fingerprint import BinaryCounter, ALGORITHM, copy_sql, identifier
from restore_target import validate_metadata
from target_snapshots import TargetSnapshotLease


def _stream(command, sql, binary, maximum):
    """Drain all pipes concurrently, keeping only bounded JSON or a COPY digest."""
    deadline = time.monotonic() + f.TIMEOUT
    buf = bytearray()
    counter, digest, size = BinaryCounter(), hashlib.md5(), 0
    pending = memoryview(sql.encode('utf-8'))
    child = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, shell=False, bufsize=0, env=dict(ENVIRONMENT),
        close_fds=True, start_new_session=True)
    try:
        with selectors.DefaultSelector() as selector:
            for stream in (child.stdin, child.stdout, child.stderr):
                os.set_blocking(stream.fileno(), False)
                selector.register(stream, selectors.EVENT_WRITE if stream is child.stdin else selectors.EVENT_READ)
            while selector.get_map():
                left = deadline - time.monotonic()
                if left <= 0:
                    raise f.FidelityError('ComparisonDeadline')
                for key, _ in selector.select(left):
                    pipe = key.fileobj
                    if pipe is child.stdin:
                        sent = os.write(key.fd, pending[:4096])
                        if sent <= 0:
                            raise f.FidelityError('IncompleteSqlInput')
                        pending = pending[sent:]
                        if not pending:
                            selector.unregister(pipe)
                            pipe.close()
                        continue
                    block = os.read(key.fd, 65536)
                    if not block:
                        selector.unregister(pipe)
                        continue
                    if pipe is child.stderr:
                        raise f.FidelityError('UnexpectedDiagnostics_RawWithheld')
                    size += len(block)
                    if size > maximum:
                        raise f.FidelityError('ComparisonByteLimit')
                    if binary:
                        counter.update(block)
                        digest.update(block)
                    else:
                        buf.extend(block)
        if pending or not size or child.wait(timeout=max(0, deadline-time.monotonic())):
            raise f.FidelityError('IncompleteComparison')
        if binary:
            return dict(algorithm=ALGORITHM, rows=str(counter.finish()), md5=digest.hexdigest(),
                        serializedBytes=str(size))
        return bytes(buf)
    finally:
        for stream in (child.stdin, child.stdout, child.stderr):
            stream.close()
        if child.poll() is None:
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            child.wait(timeout=5)


def _source_id(image):
    args = BASE[:6] + ('ps', '--quiet', '--no-trunc', 'db')
    def read(command):
        result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True,
                                timeout=10, check=True, env=dict(ENVIRONMENT))
        if result.stderr or len(result.stdout) > 512:
            raise f.FidelityError('SourceInspectionFailed')
        return result.stdout.decode('ascii').strip()
    cid = read(args)
    if not re.fullmatch('[a-f0-9]{64}', cid):
        raise f.FidelityError('OneSourceContainerRequired')
    actual = read(('/usr/bin/docker', 'inspect', '--format',
        '{{.Id}} {{.Image}} {{.State.Running}} {{.State.Paused}}', cid))
    if actual != cid + ' ' + image + ' true false':
        raise f.FidelityError('SourceImageOrStateChanged')
    return cid


class LiveComparison(f.SnapshotQueryTransport):
    """Only permit generated inventory SQL and queries derived from that inventory."""
    def __init__(self, lease, metadata):
        self._meta = validate_metadata(metadata)
        self._lease = lease
        self._allowed = {}
        if type(lease) is SnapshotLease:
            self._source = True
            self._id = _source_id(self._meta['imageId'])
        elif type(lease) is TargetSnapshotLease:
            self._source = False
            if self._meta != lease._target.source:
                raise f.FidelityError('WrongTargetProvenance')
            self._id = lease._target.container
        else:
            raise f.FidelityError('RealSnapshotCapabilityRequired')
        self._tokens = lease.snapshots

    def endpoint(self, part):
        if self._source:
            return f.Endpoint('source', part, self._tokens[part])
        return f.Endpoint('target', part, self._tokens[part], self._lease._target.token,
                          self._meta['pgBindir'], self._meta['bootstrapRole'])

    def check(self, endpoint):
        try:
            if (type(endpoint) is not f.Endpoint or endpoint != self.endpoint(endpoint.part)
                    or self._tokens != self._lease.snapshots):
                raise ValueError()
            if self._source:
                if self._id != _source_id(self._meta['imageId']):
                    raise ValueError()
            elif (self._lease._target.container != self._id
                    or self._lease._target.source != self._meta):
                raise ValueError()
        except Exception:
            raise f.FidelityError('ComparisonCustodyChanged_RawWithheld') from None

    def _bind(self, endpoint, raw):
        data = json.loads(raw)
        f._validate(data, endpoint, complete=False)
        witness = data['witness']
        if (self._source != (witness['clusterSystemIdentifier'] == self._meta['clusterSystemIdentifier'])
                or witness['serverVersionNum'] != str(self._meta['serverVersionNum'])):
            raise f.FidelityError('WrongComparisonCluster')
        commands = set()
        for seq in data['sequenceDefinitions']:
            relation = identifier(seq['schema']) + '.' + identifier(seq['name'])
            statement = ("SELECT jsonb_build_object('lastValueSHA256'," + f._sha('last_value::text')
                         + ",'isCalled',is_called) FROM " + relation + ';')
            commands.add((False, f._transaction(endpoint, statement)))
        for row in data['relations']:
            if row['kind'] in f.DATA_KINDS:
                commands.add((True, f._transaction(endpoint, copy_sql(row))))
        if commands != self._allowed.setdefault(endpoint, commands):
            raise f.FidelityError('InventoryChanged')

    def _execute(self, endpoint, command, sql, binary, timeout, maximum_bytes):
        self.check(endpoint)
        try:
            if (type(command) is not tuple or command != endpoint.command or type(sql) is not str
                    or timeout != f.TIMEOUT or maximum_bytes != (f.MAX_COPY_BYTES if binary else f.MAX_METADATA_BYTES)):
                raise ValueError()
            inventory = not binary and sql == f.inventory_sql(endpoint)
            if not inventory and (binary, sql) not in self._allowed.get(endpoint, ()):
                raise ValueError()
            # Resolve the attested target name to its pinned immutable ID.
            args = command if self._source else command[:3] + (self._id,) + command[4:]
            raw = _stream(args, sql, binary, maximum_bytes)
            if inventory:
                self._bind(endpoint, raw)
            return raw
        except Exception:
            raise f.FidelityError('BoundComparisonFailed_RawWithheld') from None
        finally:
            self.check(endpoint)

    def query(self, endpoint, command, sql, *, timeout, maximum_bytes):
        return self._execute(endpoint, command, sql, False, timeout, maximum_bytes)

    def fingerprint(self, endpoint, command, sql, *, timeout, maximum_bytes):
        return self._execute(endpoint, command, sql, True, timeout, maximum_bytes)

    def collect(self):
        endpoints = {part: self.endpoint(part) for part in f.DATABASES}
        values = {part: f.collect(endpoint, self) for part, endpoint in endpoints.items()}
        if len({row['witness']['clusterSystemIdentifier'] for row in values.values()}) != 1:
            raise f.FidelityError('ExpectedOneClusterForBothDatabases')
        return endpoints, values
