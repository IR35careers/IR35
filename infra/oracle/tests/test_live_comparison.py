"""Offline fixtures: no real Docker, database, network, keys or customer bytes."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import live_comparison as lc
import backup_fidelity as f
from test_backup_snapshots import FakeFactory
from test_backup_fidelity import inventory, empty_fingerprint, EMPTY_COPY
from test_target_snapshots import owned, inspected
from test_restore_target import metadata, CID, PRIVATE


class ComparisonTests(unittest.TestCase):
    def test_real_pipe_counter_and_metadata(self):
        def read(raw, binary, limit=1024, exit_code=0, diagnostic=False):
            code = ("import sys; assert sys.stdin.buffer.read()==b'input';"
                    "sys.stdout.buffer.write(" + repr(raw) + ");"
                    + ("sys.stderr.write('PRIVATE');" if diagnostic else "")
                    + "sys.exit(" + str(exit_code) + ")")
            return lc._stream((sys.executable, '-I', '-c', code), 'input', binary, limit)
        self.assertEqual(read(b'{}', False), b'{}')
        self.assertEqual(read(EMPTY_COPY, True), empty_fingerprint())
        for args in [(b'{}',False,1), (b'',False), (EMPTY_COPY[:-1],True),
                     (b'{}',False,16,1), (b'{}',False,16,0,True)]:
            with self.assertRaises((f.FidelityError, ValueError)) as err:
                read(*args)
            self.assertNotIn('PRIVATE', str(err.exception))

    def test_only_captured_statements_and_exact_command(self):
        with FakeFactory().installed(), patch.object(lc,'_source_id',return_value=CID), lc.SnapshotLease() as lease:
            client = lc.LiveComparison(lease, metadata())
            ep = client.endpoint('queue')
            with patch.object(lc,'_stream') as run:
                for command, sql in [(ep.command,'SELECT 1;'), (('other',), f.inventory_sql(ep))]:
                    with self.assertRaises(f.FidelityError):
                        client.query(ep,command,sql,timeout=f.TIMEOUT,maximum_bytes=f.MAX_METADATA_BYTES)
                run.assert_not_called()
                with patch.object(lc,'_source_id',return_value='d'*64):
                    with self.assertRaises(f.FidelityError):
                        client.check(ep)
        with self.assertRaises(f.FidelityError):
            client.check(ep)

    def test_both_sides_stream_the_verified_inventory(self):
        target = owned()
        pairs = []
        def collect(lease):
            live = lc.LiveComparison(lease, metadata())
            def respond(cmd, sql, binary, limit):
                part = 'queue' if '--dbname=postgres' in cmd else 'database'
                ep = live.endpoint(part)
                if ep.side == 'target':
                    self.assertEqual(cmd[3], CID)
                if binary:
                    return empty_fingerprint()
                if 'pg_control_system' in sql:
                    value = inventory(ep)
                    if ep.side == 'source':
                        value['witness']['clusterSystemIdentifier'] = metadata()['clusterSystemIdentifier']
                    return json.dumps(value).encode()
                return json.dumps(dict(lastValueSHA256='0'*64, isCalled=False)).encode()
            with patch.object(lc,'_stream',side_effect=respond):
                pairs.append(live.collect())
        with FakeFactory().installed(), patch.object(lc,'_source_id',return_value='a'*64), lc.SnapshotLease() as lease:
            collect(lease)
        with FakeFactory().installed(), patch.object(target,'_inspect',return_value=inspected(target)), lc.TargetSnapshotLease(target) as lease:
            collect(lease)
        (src, before), (dst, after) = pairs
        self.assertEqual(f.compare(before, after, source_endpoints=src, target_endpoints=dst)['status'], 'SUPPLEMENTAL_MATCH')
        after['queue']['data'][0]['md5'] = 'f'*32
        with self.assertRaises(f.FidelityError):
            f.compare(before, after, source_endpoints=src, target_endpoints=dst)

    def test_wrong_cluster_or_leak_fails_closed(self):
        target = owned()
        with FakeFactory().installed(), patch.object(target,'_inspect',return_value=inspected(target)), lc.TargetSnapshotLease(target) as lease:
            client = lc.LiveComparison(lease, metadata())
            ep = client.endpoint('database')
            value = inventory(ep)
            value['witness']['clusterSystemIdentifier'] = metadata()['clusterSystemIdentifier']
            for response in [json.dumps(value).encode(), PRIVATE.encode()]:
                with patch.object(lc,'_stream',return_value=response), self.assertRaises(f.FidelityError) as err:
                    client.collect()
                self.assertNotIn(PRIVATE, str(err.exception))
