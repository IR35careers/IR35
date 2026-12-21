"""Owned snapshot tests. All Docker and PG interactions are public fakes."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import backup_snapshots as source
from restore_target import RestoreTarget
from target_snapshots import TargetSnapshotLease, exported_target_snapshots
from test_backup_snapshots import FakeFactory, PUBLIC_TOKEN
from test_restore_target import TOKEN, CID, PRIVATE, metadata


def owned():
    owner = RestoreTarget(TOKEN, metadata(), lambda *_: None)
    owner.container = CID
    owner.claimed = owner.bootstrapped = True
    return owner


def inspected(owner):
    return {'running': True, 'id': CID, 'name': '/' + owner.names['container']}


class TargetSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.target = owned()
        self.row = inspected(self.target)
        self.inspect = patch.object(self.target, '_inspect', return_value=self.row)
        self.calls = self.inspect.start()
        self.addCleanup(self.inspect.stop)

    def test_inert_no_arbitrary_target_and_no_replay(self):
        with FakeFactory().installed() as factory:
            with self.assertRaises(ValueError):
                TargetSnapshotLease(object())
            lease = TargetSnapshotLease(self.target)
            self.calls.assert_not_called()
            self.assertFalse(factory.calls)
            with lease:
                self.assertEqual(lease.snapshots, dict.fromkeys(('database', 'queue'), PUBLIC_TOKEN.decode()))
            with self.assertRaises(ValueError):
                with lease:
                    self.fail()
            self.assertEqual(len(factory.calls), 2)
            for (cmd, opts), db, child in zip(factory.calls, [self.target.names['database'], 'postgres'], factory.children):
                self.assertEqual(cmd, ('/usr/bin/docker','exec','-i',CID,'/usr/lib/postgresql/17/bin/psql',
                    '-XqAt','--no-password','-h','/tmp','-U','postgres','--dbname='+db,
                    '-v','ON_ERROR_STOP=1','-P','pager=off'))
                self.assertEqual(opts['env'], source.ENVIRONMENT)
                self.assertFalse(opts['shell'])
                self.assertEqual(child.stdin.writes, [source.OPEN_SQL, source.CLOSE_SQL])
            self.assertEqual(lease.report['status'], 'PASS')
            self.assertNotIn(PRIVATE, json.dumps(lease.report))
            self.assertFalse(lease.report['fullVerificationPassed'])
            self.assertTrue(lease.report['callerTargetCleanupRequired'])
            self.assertFalse(self.target.cleanup_attempted)

    def test_missing_custody_before_entry_never_spawns(self):
        for key in ('claimed', 'bootstrapped', 'pending', 'removed', 'cleanup_attempted'):
            with self.subTest(key=key), patch.object(self.target, key, not getattr(self.target, key)), FakeFactory().installed() as factory:
                with self.assertRaises(source.SnapshotError):
                    with exported_target_snapshots(self.target):
                        self.fail()
                self.assertFalse(factory.calls)

    def test_replacement_detected_even_after_both_tokens_are_ready(self):
        with FakeFactory().installed() as factory:
            with self.assertRaises(source.SnapshotError):
                with exported_target_snapshots(self.target) as lease:
                    self.row['id'] = 'c'*64
                    lease.check()
            self.assertTrue(all(c.rollback for c in factory.children))
            self.assertEqual(lease.report['status'], 'FAIL')

    def test_revoked_custody_before_second_holder(self):
        self.calls.side_effect = [self.row, RuntimeError(PRIVATE)]
        with FakeFactory().installed() as factory:
            with self.assertRaises(source.SnapshotError) as failure:
                with exported_target_snapshots(self.target):
                    self.fail()
            self.assertNotIn(PRIVATE, str(failure.exception))
            self.assertEqual(len(factory.calls), 1)
            self.assertTrue(factory.children[0].rollback)
