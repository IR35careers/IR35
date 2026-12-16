"""Empty public fixtures only: no private state, network or native processes.

These are contract/SQL/comparison tests, NOT PostgreSQL, authenticated snapshot,
disposable ownership, writer-fence, backup/restore or whole-P8 execution proof.
"""
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import backup_fidelity as fidelity
from data_fingerprint import ALGORITHM, copy_sql

TOKEN = '20261203t120000z_12345678'
SNAPSHOT = '00000004-000000B1-1'
PG_BINDIR = '/usr/lib/postgresql/17/bin'
ADMIN_ROLE = 'public_fixture_admin'
EMPTY_COPY = b'PGCOPY\n\xff\r\n\x00' + b'\x00' * 8 + b'\xff\xff'


def sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


def endpoint(side='source', part='queue'):
    if side == 'target':
        return fidelity.Endpoint(side, part, SNAPSHOT, TOKEN, PG_BINDIR, ADMIN_ROLE)
    return fidelity.Endpoint(side, part, SNAPSHOT)


def empty_catalog():
    value = {kind: {'count': 0, 'sha256': sha('[]')} for kind in fidelity.CATALOG_KINDS}
    value['refusals'] = {'aggregateOrUnknownRoutines': 0, 'unsupportedInternalTriggers': 0,
                         'unsupportedTypes': 0}
    return value


def empty_fingerprint():
    return {'algorithm': ALGORITHM, 'rows': '0', 'md5': hashlib.md5(EMPTY_COPY).hexdigest(),
            'serializedBytes': str(len(EMPTY_COPY))}


def inventory(ep, *, empty=False):
    """Public made-up metadata labels; never represented as captured native data."""
    value = {'protocol': fidelity.PROTOCOL, 'part': ep.part,
        'witness': {'database': ep.database,
            'clusterSystemIdentifier': '12345678901234567' if ep.side == 'source' else '76543210987654321',
            'serverVersionNum': '170006', 'readOnly': 'on', 'isolation': 'repeatable read',
            'snapshotSHA256': sha(ep.snapshot)},
        'database': {'name': ep.database, 'owner': 'supabase_admin', 'metadataSHA256': sha('public DB metadata'),
            'aclIsNull': False, 'acl': [{'grantor': 'supabase_admin', 'grantee': None,
                                       'privilege': 'CONNECT', 'grantable': False}]},
        'settings': [{'database': None, 'role': 'public_fixture_role', 'valuesIsNull': False, 'values': [
                {'position': 1, 'name': 'statement_timeout', 'sha256': sha('statement_timeout=180s')}]},
            {'database': ep.database, 'role': None, 'valuesIsNull': False, 'values': [
                {'position': 1, 'name': 'search_path', 'sha256': sha('search_path=public')}]},
            {'database': ep.database, 'role': 'public_fixture_role', 'valuesIsNull': False, 'values': []}],
        'schemas': [], 'relations': [], 'sequenceDefinitions': [],
        'queueCatalog': empty_catalog() if ep.part == 'queue' else None}
    if ep.part == 'queue' and not empty:
        value.update(schemas=[{'schema': 'public', 'metadataSHA256': sha('public schema metadata')}],
            relations=[{'schema': 'public', 'name': 'empty_jobs', 'kind': 'r',
                'columns': ['id', 'payload'], 'primaryKey': ['id'], 'metadataSHA256': sha('public table metadata')},
                {'schema': 'public', 'name': 'public_sequence', 'kind': 'S',
                 'columns': ['last_value', 'log_cnt', 'is_called'], 'primaryKey': [],
                 'metadataSHA256': sha('public sequence relation metadata')}],
            sequenceDefinitions=[{'schema': 'public', 'name': 'public_sequence',
                                  'metadataSHA256': sha('public sequence definition')}])
    return value


class PublicFixtureTransport(fidelity.SnapshotQueryTransport):
    """Deliberately synthetic implementation; no I/O and no native evidence."""
    def __init__(self, *, empty=False):
        self.calls, self.checks, self.empty = [], [], empty
        self.error = None
        self.check_result = None
        self.metadata_mutation = None
        self.metadata_calls = 0
        self.state_calls = 0
        self.state_mutation = None
        self.output = None

    def check(self, ep):
        self.checks.append(ep)
        if self.error:
            raise RuntimeError(self.error)
        return self.check_result

    def query(self, ep, command, sql, **bounds):
        self.calls.append(('metadata', ep, command, sql, bounds))
        if self.output is not None:
            return self.output
        if 'pg_control_system' in sql:
            self.metadata_calls += 1
            value = inventory(ep, empty=self.empty)
            if self.metadata_mutation:
                self.metadata_mutation(value, self.metadata_calls)
        else:
            self.state_calls += 1
            value = {'lastValueSHA256': sha('1'), 'isCalled': False}
            if self.state_mutation:
                self.state_mutation(value, self.state_calls)
        return json.dumps(value).encode()

    def fingerprint(self, ep, command, sql, **bounds):
        self.calls.append(('fingerprint', ep, command, sql, bounds))
        return empty_fingerprint()


def manifests():
    sources = {part: endpoint('source', part) for part in ('database', 'queue')}
    targets = {part: endpoint('target', part) for part in ('database', 'queue')}
    source = {part: fidelity.collect(ep, PublicFixtureTransport()) for part, ep in sources.items()}
    target = {part: fidelity.collect(ep, PublicFixtureTransport()) for part, ep in targets.items()}
    return source, target, sources, targets


class BackupFidelityTests(unittest.TestCase):
    def compare(self, values):
        source, target, sources, targets = values
        return fidelity.compare(source, target, source_endpoints=sources, target_endpoints=targets)

    def test_import_and_endpoint_construction_have_no_native_or_file_io(self):
        name = '_public_fixture_inert_backup_fidelity'
        spec = importlib.util.spec_from_file_location(name, fidelity.__file__)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        try:
            with patch.object(subprocess, 'Popen', side_effect=AssertionError('No process permitted')), \
                    patch.object(Path, 'read_bytes', side_effect=AssertionError('No state reads permitted')), \
                    patch.object(Path, 'read_text', side_effect=AssertionError('No state reads permitted')):
                spec.loader.exec_module(module)
                module.Endpoint('source', 'queue', SNAPSHOT)
                module.Endpoint('target', 'database', SNAPSHOT, TOKEN, PG_BINDIR, ADMIN_ROLE)
        finally:
            sys.modules.pop(name)

    def test_fixed_command_database_container_and_arguments(self):
        source = endpoint()
        target = endpoint('target', 'database')
        self.assertEqual(source.command, fidelity.snapshot_command('queue'))
        self.assertEqual(source.database, 'postgres')
        self.assertEqual(target.command[:6], ('/usr/bin/docker', 'exec', '-i',
            'ir35-p8-restore-20261203t120000z-12345678', PG_BINDIR + '/psql', '-XqAt'))
        self.assertIn('--dbname=ir35_p8_restore_' + TOKEN, target.command)
        self.assertIn('--no-password', target.command)
        self.assertNotIn('ir35-staging-db-1', target.command)
        for args in [('source', 'other', SNAPSHOT), ('source', 'queue', "x'; SELECT 1;--"),
                     ('source', 'queue', SNAPSHOT, TOKEN), ('target', 'queue', SNAPSHOT, 'arbitrary'),
                     ([], 'queue', SNAPSHOT), ('source', [], SNAPSHOT), ('source', 'queue', True)]:
            with self.subTest(args=args), self.assertRaises(fidelity.FidelityError):
                fidelity.Endpoint(*args)

    def test_pg17_snapshot_sql_has_complete_scopes_and_no_raw_settings(self):
        sql = fidelity.inventory_sql(endpoint())
        self.assertTrue(sql.startswith('BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;'))
        self.assertIn("SET TRANSACTION SNAPSHOT '" + SNAPSHOT + "';", sql)
        self.assertIn('pg_control_system()', sql)
        self.assertIn('SET LOCAL row_security=off', sql)  # Fail on RLS filtering; not an RLS bypass.
        for expected in ('d.datdba', 'd.datacl', 'acldefault', 'd.datlocale', 'd.daticurules',
                         'pg_tablespace', 'pg_db_role_setting', 's.setdatabase IN (0,d.oid)',
                         'FROM pg_class', 'pg_attribute', 'pg_constraint', 'p.conkey',
                         'pg_sequence', 'seqcache', 'seqcycle', 'pg_depend'):
            self.assertIn(expected, sql)
        self.assertIn(fidelity.NON_SYSTEM, sql)
        self.assertNotIn("n.nspname NOT LIKE 'pg_%'", sql)
        self.assertNotIn('relname IN', sql)
        self.assertIn("sha256(convert_to((u.value)::text,'UTF8'))", sql)
        self.assertNotIn("'value',u.value", sql)
        self.assertTrue(sql.endswith('ROLLBACK;\n'))
        self.assertIn('WHERE false', fidelity.inventory_sql(endpoint(part='database')))

    def test_collection_uses_exact_command_snapshot_and_existing_copy_algorithm(self):
        ep, transport = endpoint(), PublicFixtureTransport()
        result = fidelity.collect(ep, transport)
        self.assertEqual(result['data'][0], dict(schema='public', name='empty_jobs', **empty_fingerprint()))
        self.assertEqual(len(transport.checks), len(transport.calls) * 2)
        self.assertEqual([r[0] for r in transport.calls], ['metadata', 'metadata', 'fingerprint', 'metadata', 'metadata'])
        for kind, actual_endpoint, command, sql, bounds in transport.calls:
            self.assertIs(actual_endpoint, ep)
            self.assertEqual(command, ep.command)
            self.assertIn("SET TRANSACTION SNAPSHOT '" + ep.snapshot + "';", sql)
            self.assertEqual(bounds['timeout'], 180)
            self.assertEqual(bounds['maximum_bytes'], fidelity.MAX_COPY_BYTES if kind == 'fingerprint' else fidelity.MAX_METADATA_BYTES)
        copied = next(r[3] for r in transport.calls if r[0] == 'fingerprint')
        self.assertIn(copy_sql(result['relations'][0]), copied)
        self.assertNotIn('status', result)

    def test_no_guessed_relation_or_sequence_counts_and_empty_inventory_is_valid(self):
        for part in ('queue', 'database'):
            transport = PublicFixtureTransport(empty=True)
            result = fidelity.collect(endpoint(part=part), transport)
            self.assertEqual(result['data'], [])
            self.assertEqual(result['sequenceStates'], [])
            self.assertEqual(len(transport.calls), 2)

    def test_non_data_relations_still_participate_in_inventory_and_comparison(self):
        values = manifests()
        for manifest in (values[0]['queue'], values[1]['queue']):
            for kind, name in [('c', 'z_composite'), ('i', 'z_index'), ('I', 'z_partition_index'), ('v', 'z_view')]:
                manifest['relations'].append({'schema': 'public', 'name': name, 'kind': kind,
                    'columns': ['id'], 'primaryKey': [], 'metadataSHA256': sha(name)})
        self.assertEqual(self.compare(values)['databases']['queue']['relations'], 6)
        values[1]['queue']['relations'][-1]['metadataSHA256'] = sha('changed view')
        with self.assertRaisesRegex(fidelity.FidelityError, 'SupplementalMismatch_queue'):
            self.compare(values)

    def test_exact_owned_target_database_name_remap_only(self):
        values = manifests()
        report = self.compare(values)
        self.assertEqual(report['status'], 'SUPPLEMENTAL_MATCH')
        self.assertEqual(report['databases']['queue']['dataRelations'], 1)
        for flag in ('nativeOwnershipProven', 'writerFreezeProven', 'sourceAgeAuthenticityVerified',
                     'fullVerificationPassed', 'phaseComplete', 'rawRowsOrSettingValuesPrinted'):
            self.assertIs(report[flag], False)
        self.assertEqual(report['databases']['database']['database'], 'ir35_p5_app')
        # Hashes/setting payloads containing database-like text are NEVER remapped.
        values[1]['database']['settings'][1]['values'][0]['sha256'] = sha('search_path=' + endpoint('target', 'database').database)
        with self.assertRaisesRegex(fidelity.FidelityError, 'SupplementalMismatch_database'):
            self.compare(values)

    def test_target_names_settings_scopes_and_source_cluster_cannot_be_substituted(self):
        mutations = [
            lambda s, t: t['database']['database'].update(name='some_other_database'),
            lambda s, t: t['database']['settings'][1].update(database='ir35_p5_app'),
            lambda s, t: t['queue']['witness'].update(database='some_other_queue'),
            lambda s, t: t['queue']['witness'].update(clusterSystemIdentifier='99999999999999999'),
            lambda s, t: [t[p]['witness'].update(clusterSystemIdentifier=s[p]['witness']['clusterSystemIdentifier']) for p in t],
        ]
        for mutation in mutations:
            values = manifests()
            mutation(values[0], values[1])
            with self.subTest(mutation=mutation), self.assertRaises(fidelity.FidelityError):
                self.compare(values)
        source, _, sources, targets = manifests()
        with self.assertRaises(fidelity.FidelityError):
            fidelity.compare(source, source, source_endpoints=sources, target_endpoints=targets)

    def test_database_owner_acl_metadata_and_all_setting_hashes_are_exact(self):
        mutations = [lambda v: v['database'].update(owner='different_owner'),
            lambda v: v['database'].update(metadataSHA256=sha('changed collation or flags')),
            lambda v: v['database'].update(aclIsNull=True),
            lambda v: v['database']['acl'][0].update(grantable=True),
            lambda v: v['settings'].pop(),
            lambda v: v['settings'][0]['values'][0].update(sha256=sha('different setting')),
            lambda v: v['settings'][-1].update(valuesIsNull=True),
            lambda v: v['settings'][1]['values'][0].update(name='different_guc')]
        for mutation in mutations:
            values = manifests()
            mutation(values[1]['database'])
            with self.subTest(mutation=mutation), self.assertRaises(fidelity.FidelityError):
                self.compare(values)

    def test_no_omitted_extra_changed_or_duplicated_queue_inventory(self):
        mutations = [lambda v: v['data'].clear(), lambda v: v['sequenceStates'].clear(),
            lambda v: v['sequenceDefinitions'].clear(), lambda v: v['schemas'].clear(),
            lambda v: v['relations'].pop(), lambda v: v['relations'].reverse(),
            lambda v: v['relations'].append(copy.deepcopy(v['relations'][0])),
            lambda v: v['relations'][0]['columns'].append('id'),
            lambda v: v['relations'][0].update(primaryKey=['unlisted']),
            lambda v: v['relations'][0].update(kind='f'), lambda v: v['relations'][0].update(kind='?'),
            lambda v: v['relations'][0].update(kind=['r']),
            lambda v: v['relations'][0].update(metadataSHA256=sha('changed default')),
            lambda v: v['sequenceStates'][0].update(lastValueSHA256=sha('2')),
            lambda v: v['sequenceStates'][0].update(isCalled=True),
            lambda v: v['data'][0].update(md5='0' * 32), lambda v: v['data'][0].update(rows='1'),
            lambda v: v['data'][0].update(algorithm='made-up'), lambda v: v['data'][0].update(rows=True),
            lambda v: v['data'][0].update(serializedBytes='20'),
            lambda v: v.update(uninventoried='not allowed')]
        for mutation in mutations:
            values = manifests()
            mutation(values[1]['queue'])
            with self.subTest(mutation=mutation), self.assertRaises(fidelity.FidelityError):
                self.compare(values)

    def test_missing_bad_or_false_snapshot_metadata_fails_closed(self):
        mutations = [lambda v: v.pop('witness'), lambda v: v['witness'].update(readOnly='off'),
            lambda v: v['witness'].update(serverVersionNum='180001'),
            lambda v: v['witness'].update(isolation='read committed'),
            lambda v: v['witness'].update(snapshotSHA256=sha('other token')),
            lambda v: v['settings'][0]['values'][0].update(position=True),
            lambda v: v['settings'][0]['values'][0].update(value='raw setting prohibited'),
            lambda v: v['settings'][0]['values'][0].update(sha256='missing hash'),
            lambda v: v['settings'].append(copy.deepcopy(v['settings'][0]))]
        for mutation in mutations:
            transport = PublicFixtureTransport()
            transport.metadata_mutation = lambda value, n, mutation=mutation: mutation(value)
            with self.subTest(mutation=mutation), self.assertRaises(fidelity.FidelityError):
                fidelity.collect(endpoint(), transport)
            self.assertFalse(any(r[0] == 'fingerprint' for r in transport.calls))

    def test_inventory_and_non_mvcc_sequence_drift_fail_closed(self):
        transport = PublicFixtureTransport()
        transport.metadata_mutation = lambda value, n: value['database'].update(metadataSHA256=sha('drift')) if n == 2 else None
        with self.assertRaisesRegex(fidelity.FidelityError, 'InventoryChanged'):
            fidelity.collect(endpoint(), transport)
        transport = PublicFixtureTransport()
        transport.state_mutation = lambda value, n: value.update(isCalled=True) if n == 2 else None
        with self.assertRaisesRegex(fidelity.FidelityError, 'NonMvccQueueSequenceChanged'):
            fidelity.collect(endpoint(), transport)

    def test_transport_errors_duplicate_json_and_status_only_checks_are_redacted(self):
        for output in (b'{"protocol":1,"protocol":2}', b'{} trailing', b'{"x":NaN}', b'', '{}'):
            transport = PublicFixtureTransport()
            transport.output = output
            with self.subTest(output=output), self.assertRaisesRegex(fidelity.FidelityError, 'RawWithheld'):
                fidelity.collect(endpoint(), transport)
        transport = PublicFixtureTransport()
        transport.error = 'PRIVATE_OUTPUT_SENTINEL'
        with self.assertRaises(fidelity.FidelityError) as raised:
            fidelity.collect(endpoint(), transport)
        self.assertNotIn('PRIVATE_OUTPUT_SENTINEL', repr(raised.exception))
        for result in (False, True, {'status': 'PASS'}):
            transport = PublicFixtureTransport()
            transport.check_result = result
            with self.subTest(result=result), self.assertRaises(fidelity.FidelityError):
                fidelity.collect(endpoint(), transport)
            self.assertEqual(transport.calls, [])
        with self.assertRaises(fidelity.FidelityError):
            fidelity.collect(endpoint(), lambda: True)

    def test_report_has_only_names_counts_hashes_and_explicit_limit_flags(self):
        report = self.compare(manifests())
        serialized = json.dumps(report)
        for prohibited in ('public_fixture_role', 'statement_timeout', 'search_path', 'payload', 'lastValue', 'password'):
            self.assertNotIn(prohibited, serialized)
        self.assertNotIn('native PASS', serialized)
        for value in report['databases'].values():
            self.assertRegex(value['sha256'], '^[0-9a-f]{64}$')
        self.assertFalse(report['phaseComplete'])

    def test_quoted_relation_and_column_names_are_identifiers_not_sql(self):
        transport = PublicFixtureTransport()
        relation = 'jobs"; SELECT unsafe; --'
        def rename(value, count):
            value['relations'][0].update(name=relation, columns=['id', 'payload"; --'])
        transport.metadata_mutation = rename
        fidelity.collect(endpoint(), transport)
        sql = next(r[3] for r in transport.calls if r[0] == 'fingerprint')
        self.assertIn('FROM "public"."jobs""; SELECT unsafe; --" t', sql)
        self.assertIn('t."payload""; --"', sql)

    def test_captured_target_binary_role_and_unix_socket_replace_legacy_env_wrapper(self):
        captured = fidelity.Endpoint('target', 'queue', SNAPSHOT, TOKEN,
                                     '/usr/local/pgsql-17/bin', 'public captured admin')
        self.assertEqual(captured.command, ('/usr/bin/docker', 'exec', '-i',
            'ir35-p8-restore-20261203t120000z-12345678', '/usr/local/pgsql-17/bin/psql',
            '-XqAt', '--no-password', '-h', '/tmp', '-U', 'public captured admin',
            '--dbname=postgres', '-v', 'ON_ERROR_STOP=1', '-P', 'pager=off', '-f', '-'))
        transport = PublicFixtureTransport()
        fidelity.collect(captured, transport)
        for _, actual_endpoint, command, _, _ in transport.calls:
            self.assertIs(actual_endpoint, captured)
            self.assertEqual(command, captured.command)
            self.assertNotIn('/run/ir35/env-exec', command)
            self.assertNotIn('/opt/ir35/.env.p8-restore', command)
            self.assertNotIn('supabase_admin', command)
        # The old four-argument target form and old env-wrapper tuple are now
        # explicitly rejected, not silently retained as a compatibility path.
        with self.assertRaisesRegex(fidelity.FidelityError, 'CapturedTarget'):
            fidelity.Endpoint('target', 'queue', SNAPSHOT, TOKEN)
        legacy = ('/usr/bin/docker', 'exec', '-i', captured.command[3],
                  '/run/ir35/env-exec', '/opt/ir35/.env.p8-restore', 'psql')
        with self.assertRaisesRegex(fidelity.FidelityError, 'FixedEndpointRequired'):
            fidelity.collect(legacy, transport)

    def test_target_captured_metadata_is_required_not_guessed_or_normalized(self):
        invalid_binaries = (None, '', 'relative/bin', '/usr/../bin', '/usr//bin',
                            '/usr/./bin', '/usr/bin/', '/usr/bin;unsafe', '/usr/bin\x00')
        for bindir in invalid_binaries:
            with self.subTest(bindir=bindir), self.assertRaisesRegex(fidelity.FidelityError, 'CapturedTarget'):
                fidelity.Endpoint('target', 'database', SNAPSHOT, TOKEN, bindir, ADMIN_ROLE)
        for role in (None, '', [], 'a' * 64, 'role\x00'):
            with self.subTest(role=role), self.assertRaisesRegex(fidelity.FidelityError, 'CapturedTarget'):
                fidelity.Endpoint('target', 'queue', SNAPSHOT, TOKEN, PG_BINDIR, role)
        with self.assertRaises(fidelity.FidelityError):
            fidelity.Endpoint('source', 'queue', SNAPSHOT, None, PG_BINDIR, ADMIN_ROLE)
        values = manifests()
        values[3]['queue'] = fidelity.Endpoint('target', 'queue', SNAPSHOT, TOKEN, PG_BINDIR, 'other_admin')
        with self.assertRaisesRegex(fidelity.FidelityError, 'IndependentSingleOwnedTarget'):
            self.compare(values)

    def test_all_acl_projections_keep_null_and_sorted_named_grants(self):
        sql = fidelity.inventory_sql(endpoint())
        for expression in ('c.relacl', 'n.nspacl', 'a.attacl', 'p.proacl', 'd.defaclacl'):
            with self.subTest(expression=expression):
                self.assertIn(fidelity._acl(expression), sql)
                self.assertIn("'isNull'," + expression + ' IS NULL', sql)
                self.assertIn('FROM aclexplode(' + expression + ') ax', sql)
                self.assertNotIn(expression + '::text', sql)
        canonical = fidelity._acl('public_fixture_acl')
        for expected in ("'grantor',pg_get_userbyid(ax.grantor)",
                         "'grantee',CASE WHEN ax.grantee=0 THEN NULL",
                         "'privilege',ax.privilege_type", "'grantable',ax.is_grantable",
                         'ORDER BY pg_get_userbyid(ax.grantor) COLLATE "C"',
                         'ax.privilege_type COLLATE "C",ax.is_grantable'):
            self.assertIn(expected, canonical)
        self.assertNotIn('coalesce(public_fixture_acl', canonical)

    def test_queue_index_state_and_column_acl_cannot_disappear_into_definition_only(self):
        sql = fidelity.inventory_sql(endpoint())
        for field in ('indisreplident', 'indisvalid', 'indisready', 'indislive', 'indcheckxmin',
                      'indisprimary', 'indisunique', 'indisexclusion', 'indimmediate',
                      'indisclustered', 'indnullsnotdistinct', 'indnatts', 'indnkeyatts'):
            self.assertIn('i.' + field, sql)
        self.assertIn('FROM pg_index i WHERE i.indexrelid=c.oid', sql)
        self.assertIn(fidelity._acl('a.attacl'), sql)
        self.assertNotIn('WHERE i.indisvalid', sql)
        self.assertNotIn('WHERE i.indislive', sql)

    def test_queue_catalog_hashes_cover_policies_functions_privileges_and_event_triggers(self):
        sql = fidelity._queue_catalog_sql()
        for expected in ('FROM pg_policy', 'p.polcmd', 'p.polpermissive', 'p.polroles',
                         'pg_get_expr(p.polqual,p.polrelid)', 'pg_get_expr(p.polwithcheck,p.polrelid)',
                         'FROM pg_proc', 'pg_get_functiondef(p.oid)', 'pg_get_function_identity_arguments(p.oid)',
                         'pg_get_userbyid(p.proowner)', 'p.proconfig', fidelity._acl('p.proacl'),
                         'FROM pg_default_acl', 'd.defaclrole', 'd.defaclobjtype', 'd.defaclnamespace',
                         fidelity._acl('d.defaclacl'), 'FROM pg_event_trigger', 'e.evtenabled', 'e.evttags'):
            self.assertIn(expected, sql)
        self.assertNotIn('defaclnamespace<>0', sql)  # Global defaults must remain.
        for kind in fidelity.CATALOG_KINDS:
            self.assertIn("'" + kind + "',(SELECT jsonb_build_object('count',count(*),'sha256',", sql)
        self.assertIn('jsonb_agg(q.entry ORDER BY q.entry::text COLLATE "C")', sql)
        # The queue catalog is independently required, not borrowed from the
        # app's 62-table verifier or populated with guessed nonempty counts.
        self.assertIn("'queueCatalog',jsonb_build_object(", fidelity.inventory_sql(endpoint()))
        self.assertIn("'queueCatalog',NULL", fidelity.inventory_sql(endpoint(part='database')))

    def test_all_internal_fk_triggers_use_constraint_identity_not_generated_ri_names(self):
        sql = fidelity._queue_catalog_sql()
        for expected in ('FROM pg_trigger t JOIN pg_class', 't.tgisinternal',
                         "'userName',CASE WHEN NOT t.tgisinternal THEN t.tgname END",
                         'jsonb_build_array(cn.nspname,cc.relname,con.conname)',
                         'WHERE con.oid=t.tgconstraint', "'type',t.tgtype", 't.tgfoid::regprocedure::text',
                         't.tgenabled', 't.tgdeferrable', 't.tginitdeferred', 't.tgconstrrelid::regclass::text',
                         't.tgconstrindid::regclass::text', 'pt.oid=t.tgparentid', 't.tgnargs',
                         "encode(t.tgargs,'hex')", 'unnest(t.tgattr)',
                         't.tgoldtable', 't.tgnewtable'):
            self.assertIn(expected, sql)
        self.assertIn('CASE WHEN NOT t.tgisinternal THEN pg_get_triggerdef(t.oid,false) END', sql)
        self.assertNotIn('pg_get_expr(t.tgqual,t.tgrelid)', sql)
        self.assertIn('t.tgqual IS NOT NULL OR NOT EXISTS', sql)
        self.assertNotIn('WHERE NOT t.tgisinternal AND', sql)
        self.assertNotIn("'name',t.tgname", sql)
        self.assertNotIn('RI_ConstraintTrigger_', sql)
        self.assertIn("'unsupportedInternalTriggers',(SELECT count(*)", sql)

    def test_each_queue_catalog_category_is_required_and_compared_exactly(self):
        for kind in fidelity.CATALOG_KINDS:
            values = manifests()
            for side in (values[0], values[1]):
                side['queue']['queueCatalog'][kind] = {'count': 1, 'sha256': sha('public ' + kind)}
            self.assertEqual(self.compare(values)['databases']['queue']['queueCatalogObjects'], 1)
            values[1]['queue']['queueCatalog'][kind]['sha256'] = sha('changed public definition or ACL')
            with self.subTest(kind=kind), self.assertRaisesRegex(fidelity.FidelityError, 'SupplementalMismatch_queue'):
                self.compare(values)
            for mutation in (lambda v, k=kind: v['queueCatalog'].pop(k),
                             lambda v, k=kind: v['queueCatalog'][k].update(count=True),
                             lambda v, k=kind: v['queueCatalog'][k].update(sha256='raw body is not a hash'),
                             lambda v, k=kind: v['queueCatalog'][k].update(count=1)):
                transport = PublicFixtureTransport()
                transport.metadata_mutation = lambda v, n, m=mutation: m(v)
                with self.assertRaises(fidelity.FidelityError):
                    fidelity.collect(endpoint(), transport)
                self.assertFalse(any(call[0] == 'fingerprint' for call in transport.calls))
        values = manifests()
        values[1]['queue'].pop('queueCatalog')
        with self.assertRaises(fidelity.FidelityError):
            self.compare(values)
        values = manifests()
        values[1]['database']['queueCatalog'] = empty_catalog()
        with self.assertRaisesRegex(fidelity.FidelityError, 'QueueCatalogMustComeFromQueueDatabase'):
            self.compare(values)

    def test_unsupported_queue_catalog_shapes_refuse_before_any_data_fingerprint(self):
        for refusal in ('aggregateOrUnknownRoutines', 'unsupportedInternalTriggers'):
            for count in (1, -1, True, None):
                transport = PublicFixtureTransport()
                transport.metadata_mutation = lambda v, n, r=refusal, c=count: v['queueCatalog']['refusals'].update({r: c})
                with self.subTest(refusal=refusal, count=count), self.assertRaises(fidelity.FidelityError):
                    fidelity.collect(endpoint(), transport)
                self.assertFalse(any(call[0] == 'fingerprint' for call in transport.calls))
        transport = PublicFixtureTransport()
        transport.metadata_mutation = lambda v, n: v['queueCatalog']['refusals'].clear()
        with self.assertRaisesRegex(fidelity.FidelityError, 'CompleteQueueCatalog'):
            fidelity.collect(endpoint(), transport)

    def test_generated_sql_has_balanced_delimiters_not_native_semantic_proof(self):
        # A tiny lexical regression catches composition mistakes only. It does
        # not parse SQL, launch PostgreSQL or claim native PG17 execution.
        for part in ('database', 'queue'):
            for side in ('source', 'target'):
                sql = fidelity.inventory_sql(endpoint(side, part))
                depth, quote, position = 0, None, 0
                while position < len(sql):
                    char = sql[position]
                    if quote is not None:
                        if char == quote:
                            if position + 1 < len(sql) and sql[position + 1] == quote:
                                position += 1
                            else:
                                quote = None
                    elif char in ("'", '"'):
                        quote = char
                    elif char == '(':
                        depth += 1
                    elif char == ')':
                        depth -= 1
                        self.assertGreaterEqual(depth, 0)
                    position += 1
                self.assertEqual(depth, 0)
                self.assertIsNone(quote)

    def test_type_projection_covers_all_ordinary_kinds_without_oid_or_enum_physical_numbers(self):
        types, _, _, _ = fidelity._type_catalog_queries()
        for expected in ("t.typtype IN ('b','c','d','e','r','m')", 't.typisdefined',
                         "'schema',n.nspname,'name',t.typname", 'pg_get_userbyid(t.typowner)',
                         fidelity._acl('t.typacl'), 't.typbasetype', 't.typtypmod', 't.typnotnull',
                         't.typndims', 't.typelem', 't.typarray', 't.typrelid::regclass::text',
                         'a.attname', 'format_type(a.atttypid,a.atttypmod)', 'NOT a.attisdropped',
                         't.typcollation::regcollation::text', 't.typdefault', 'pg_get_expr(t.typdefaultbin,0)',
                         'jsonb_agg(e.enumlabel ORDER BY e.enumsortorder)', 'e.enumtypid=t.oid',
                         'pg_get_constraintdef(con.oid,false)', 'con.contypid=t.oid', 'con.convalidated',
                         'FROM pg_range r', 'r.rngtypid=t.oid OR r.rngmultitypid=t.oid',
                         'format_type(r.rngsubtype,NULL)', 'r.rngcollation::regcollation::text',
                         'jsonb_build_array(onsp.nspname,opc.opcname)',
                         'r.rngcanonical::regprocedure::text', 'r.rngsubdiff::regprocedure::text'):
            self.assertIn(expected, types)
        for field in ('typinput', 'typoutput', 'typreceive', 'typsend', 'typmodin',
                      'typmodout', 'typanalyze', 'typsubscript'):
            self.assertIn('t.' + field + '::regprocedure::text', types)
        self.assertIn(fidelity.NON_SYSTEM, types)
        self.assertNotIn("'oid',t.oid", types)
        self.assertNotIn("'enumOid',e.oid", types)
        self.assertNotIn("'sortOrder',e.enumsortorder", types)
        self.assertNotIn('typdefaultbin::text', types)
        self.assertNotIn("t.typtype IN ('e','d','r','m')", types)  # No forgotten composite/base/array types.

    def test_extensions_casts_and_collations_keep_logical_identity_configuration_and_versions(self):
        _, extensions, casts, collations = fidelity._type_catalog_queries()
        for expected in ('e.extname', 'e.extversion', 'e.extrelocatable', 'pg_get_userbyid(e.extowner)',
                         'e.extconfig IS NULL', 'c.relid::regclass::text', 'e.extcondition',
                         'pg_identify_object(dep.classid,dep.objid,dep.objsubid)', 'i.identity',
                         "dep.deptype='e'"):
            self.assertIn(expected, extensions)
        for expected in ('format_type(c.castsource,NULL)', 'format_type(c.casttarget,NULL)',
                         'c.castfunc::regprocedure::text', 'c.castcontext', 'c.castmethod'):
            self.assertIn(expected, casts)
        self.assertNotIn('WHERE', casts)  # User casts can have two builtin endpoints and no function.
        for expected in ('c.collname', 'c.collencoding', 'pg_get_userbyid(c.collowner)', 'c.collprovider',
                         'c.collisdeterministic', 'c.collcollate', 'c.collctype', 'c.colllocale',
                         'c.collicurules', 'c.collversion'):
            self.assertIn(expected, collations)
        self.assertNotIn('WHERE', collations)  # Also catches custom collations in pg_catalog.

    def test_same_type_name_extra_enum_label_or_changed_domain_default_constraint_acl_is_not_match(self):
        original = {'schema': 'pgboss', 'name': 'job_state', 'kind': 'e',
                    'labels': ['created', 'active', 'completed'],
                    'acl': {'isNull': True, 'entries': []}}
        variants = []
        changed = copy.deepcopy(original); changed['labels'].append('unexpected_target_label'); variants.append(changed)
        changed = copy.deepcopy(original); changed['labels'].reverse(); variants.append(changed)
        changed = copy.deepcopy(original); changed['acl'] = {'isNull': False, 'entries': []}; variants.append(changed)
        changed = copy.deepcopy(original); changed['acl'] = {'isNull': False, 'entries': [
            {'grantor': 'public_owner', 'grantee': None, 'privilege': 'USAGE', 'grantable': True}]}; variants.append(changed)
        for changed in variants:
            values = manifests()
            for manifest, descriptor in ((values[0]['queue'], original), (values[1]['queue'], changed)):
                # Public synthetic opaque projections only, not a reimplementation
                # of PostgreSQL's JSONB serializer or a native query result.
                manifest['queueCatalog']['types'] = {'count': 1, 'sha256': sha(json.dumps([descriptor], sort_keys=True))}
            self.assertEqual(values[0]['queue']['data'], values[1]['queue']['data'])
            self.assertEqual(original['name'], changed['name'])
            with self.subTest(changed=changed), self.assertRaisesRegex(fidelity.FidelityError, 'SupplementalMismatch_queue'):
                self.compare(values)
        domain = {'schema': 'pgboss', 'name': 'positive_retry', 'kind': 'd', 'base': 'integer',
                  'default': '1', 'notNull': True, 'acl': {'isNull': True, 'entries': []},
                  'domainConstraints': [{'name': 'positive_retry_check', 'definition': 'CHECK ((VALUE > 0))', 'validated': True}]}
        for change in (lambda d: d.update(default='2'), lambda d: d.update(notNull=False),
                       lambda d: d['domainConstraints'][0].update(definition='CHECK ((VALUE >= 0))'),
                       lambda d: d['domainConstraints'][0].update(validated=False),
                       lambda d: d['acl'].update(isNull=False)):
            changed = copy.deepcopy(domain); change(changed)
            values = manifests()
            for manifest, descriptor in ((values[0]['queue'], domain), (values[1]['queue'], changed)):
                manifest['queueCatalog']['types'] = {'count': 1, 'sha256': sha(json.dumps([descriptor], sort_keys=True))}
            with self.assertRaisesRegex(fidelity.FidelityError, 'SupplementalMismatch_queue'):
                self.compare(values)

    def test_same_extension_name_changed_version_and_cast_or_collation_definition_is_not_match(self):
        fixtures = {'extensions': {'name': 'public_fixture_extension', 'version': '1.0', 'schema': 'extensions'},
                    'casts': {'source': 'integer', 'target': 'text', 'method': 'i', 'context': 'e'},
                    'collations': {'schema': 'public', 'name': 'public_order', 'encoding': 6,
                                   'provider': 'i', 'deterministic': True, 'locale': 'en-US', 'version': 'public-v1'}}
        for kind, original in fixtures.items():
            changed = copy.deepcopy(original)
            if kind == 'extensions': changed['version'] = '2.0'
            elif kind == 'casts': changed['context'] = 'i'
            else: changed['deterministic'] = False
            values = manifests()
            for manifest, descriptor in ((values[0]['queue'], original), (values[1]['queue'], changed)):
                manifest['queueCatalog'][kind] = {'count': 1, 'sha256': sha(json.dumps([descriptor], sort_keys=True))}
            with self.subTest(kind=kind), self.assertRaisesRegex(fidelity.FidelityError, 'SupplementalMismatch_queue'):
                self.compare(values)

    def test_unreviewed_type_shapes_are_explicit_refusals_not_normal_queue_enum_refusals(self):
        sql = fidelity._queue_catalog_sql()
        self.assertIn("'unsupportedTypes',(SELECT count(*) FROM pg_type", sql)
        self.assertIn("NOT t.typisdefined OR t.typtype NOT IN ('b','c','d','e','r','m')", sql)
        self.assertIn("onsp.nspname<>'pg_catalog'", sql)  # Custom range operator semantics need an exact adapter.
        self.assertIn("t.typtype='c' AND NOT EXISTS", sql)
        self.assertIn("t.typtype IN ('r','m') AND NOT EXISTS", sql)
        for count in (1, True, -1, None):
            transport = PublicFixtureTransport()
            transport.metadata_mutation = lambda v, n, c=count: v['queueCatalog']['refusals'].update(unsupportedTypes=c)
            with self.subTest(count=count), self.assertRaises(fidelity.FidelityError):
                fidelity.collect(endpoint(), transport)
            self.assertFalse(any(call[0] == 'fingerprint' for call in transport.calls))
        values = manifests()
        for value in (values[0]['queue'], values[1]['queue']):
            value['queueCatalog']['types'] = {'count': 2, 'sha256': sha('public same enum and its generated array')}
        self.assertEqual(self.compare(values)['databases']['queue']['queueCatalogObjects'], 2)


if __name__ == '__main__':
    unittest.main()
