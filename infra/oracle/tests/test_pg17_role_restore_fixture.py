"""Mock Docker only; real PostgreSQL role semantics remain a separate CI gate."""
import contextlib
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_SOURCE = (ROOT/'pg17_role_restore_fixture.py').read_bytes()
GLOBALS_SOURCE = (ROOT/'globals_boundary.py').read_bytes()
IMAGE = 'sha256:' + 'a'*64
CONTAINER = 'b'*64
OTHER_CONTAINER = 'c'*64
PUBLIC_SQL = b"SELECT 'PUBLIC_SQL_SENTINEL';"
PUBLIC_OUTPUT = b'PUBLIC_RESPONSE_SENTINEL'
PUBLIC_ERROR = b'PUBLIC_ERROR_SENTINEL'


def load_ram():
    # Compile exact public source bytes in RAM; no import writes a pyc file.
    globals_module = types.ModuleType('globals_boundary')
    globals_module.__file__ = str(ROOT/'globals_boundary.py')
    module = types.ModuleType('pg17_role_restore_fixture_unit')
    module.__file__ = str(ROOT/'pg17_role_restore_fixture.py')
    with patch.dict(sys.modules, {'globals_boundary': globals_module}):
        exec(compile(GLOBALS_SOURCE, globals_module.__file__, 'exec'), globals_module.__dict__)
        exec(compile(FIXTURE_SOURCE, module.__file__, 'exec'), module.__dict__)
    return module


fixture_module = load_ram()


def response(stdout=b'', stderr=b'', code=0):
    return subprocess.CompletedProcess(('mock-docker-only',), code, stdout, stderr)


class FixtureTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name).resolve()
        self.environment = {'CI': 'true', 'GITHUB_ACTIONS': 'true', 'RUNNER_TEMP': str(self.root)}

    @contextlib.contextmanager
    def env(self, **changed):
        with patch.dict(os.environ, self.environment | changed, clear=True):
            yield

    def fixture(self):
        with self.env():
            return fixture_module.Fixture(IMAGE)

    def metadata(self, owner, **changed):
        return {'id': CONTAINER, 'image': IMAGE, 'labels': {fixture_module.LABEL: owner.identity},
                'network': 'none', 'ports': {}, 'running': True} | changed

    def test_import_is_inert_with_process_network_and_filesystem_actions_blocked(self):
        with patch.object(subprocess, 'run', side_effect=AssertionError('No process on import')) as run, \
                patch.object(Path, 'mkdir', side_effect=AssertionError('No directory on import')) as mkdir, \
                patch.object(os, 'open', side_effect=AssertionError('No file on import')) as opened:
            loaded = load_ram()
            self.assertEqual(loaded.LABEL, fixture_module.LABEL)
            run.assert_not_called(); mkdir.assert_not_called(); opened.assert_not_called()

    def test_non_github_non_linux_and_invalid_images_refused_before_actions(self):
        invalid = ('postgres:17-alpine', 'sha256:'+'A'*64, 'sha256:'+'a'*63,
                   'sha256:'+'a'*64+'\n', None, 1, [])
        with patch.object(subprocess, 'run') as run, patch.object(Path, 'mkdir') as mkdir:
            for image in invalid:
                with self.subTest(image_type=type(image).__name__), self.env():
                    with self.assertRaises(fixture_module.FixtureError):
                        fixture_module.Fixture(image)
            for changed in ({'CI': 'false'}, {'GITHUB_ACTIONS': 'false'}, {'CI': ''}):
                with self.env(**changed), self.assertRaises(fixture_module.FixtureError):
                    fixture_module.Fixture(IMAGE)
            with self.env(), patch.object(sys, 'platform', 'darwin'), self.assertRaises(fixture_module.FixtureError):
                fixture_module.Fixture(IMAGE)
            with self.env(), patch.object(os, 'name', 'nt'), self.assertRaises(fixture_module.FixtureError):
                fixture_module.Fixture(IMAGE)
            run.assert_not_called(); mkdir.assert_not_called()

    def test_runner_temp_must_be_an_existing_physical_absolute_directory(self):
        link = self.root/'public-link'
        link.symlink_to(self.root, target_is_directory=True)
        for value in ('', 'relative-path', str(self.root/'absent'), str(link)):
            with self.subTest(shape=value), self.env(RUNNER_TEMP=value), \
                    patch.object(subprocess, 'run') as run, self.assertRaises(fixture_module.FixtureError):
                fixture_module.Fixture(IMAGE)
            run.assert_not_called()

    def test_exclusive_root_and_evidence_slot_are_never_overwritten(self):
        fixed = types.SimpleNamespace(hex='d'*32)
        with self.env(), patch.object(fixture_module.uuid, 'uuid4', return_value=fixed):
            owner = fixture_module.Fixture(IMAGE)
            with self.assertRaises(FileExistsError):
                fixture_module.Fixture(IMAGE)
        owner.put('slot.json', {'status': 'PUBLIC'})
        original = (owner.root/'slot.json').read_bytes()
        with self.assertRaises(FileExistsError):
            owner.put('slot.json', {'status': 'REPLACEMENT'})
        self.assertEqual((owner.root/'slot.json').read_bytes(), original)
        self.assertEqual((owner.root/'slot.json').stat().st_mode & 0o777, 0o600)
        self.assertEqual(owner.root.stat().st_mode & 0o777, 0o700)

    def test_evidence_names_cannot_escape_or_follow_a_symlink(self):
        owner = self.fixture()
        for name in ('../other', '/absolute', 'path/leaf', '.env', 'UPPER', 'a\nb', 'x'*102, None):
            with self.subTest(name_type=type(name).__name__), self.assertRaises(fixture_module.FixtureError):
                owner.put(name, {})
        outside = self.root/'untouched'
        outside.write_bytes(b'PUBLIC_UNTOUCHED')
        (owner.root/'link.json').symlink_to(outside)
        with self.assertRaises(OSError):
            owner.put('link.json', {})
        self.assertEqual(outside.read_bytes(), b'PUBLIC_UNTOUCHED')

    def test_command_clears_environment_and_journals_lengths_hashes_not_values(self):
        owner = self.fixture()
        with patch.dict(os.environ, {'TOKEN': 'PUBLIC_ENV_SENTINEL'}), \
                patch.object(subprocess, 'run', return_value=response(PUBLIC_OUTPUT, PUBLIC_ERROR)) as run:
            result = owner.command('public-step', ['docker', 'exec', CONTAINER, 'psql'], body=PUBLIC_SQL)
        self.assertEqual(result.stdout, PUBLIC_OUTPUT)
        args, kwargs = run.call_args
        self.assertEqual(args[0], ['docker', 'exec', CONTAINER, 'psql'])
        self.assertEqual(kwargs['input'], PUBLIC_SQL)
        self.assertEqual(kwargs['timeout'], 30)
        self.assertTrue(kwargs['capture_output'])
        self.assertEqual(kwargs['env'], fixture_module.ENV | {
            'HOME': str(owner.root/'client-home'), 'DOCKER_CONFIG': str(owner.root/'client-home/docker')})
        self.assertNotIn('TOKEN', kwargs['env'])
        records = b''.join(path.read_bytes() for path in owner.root.iterdir() if path.is_file())
        for forbidden in (PUBLIC_SQL, PUBLIC_OUTPUT, PUBLIC_ERROR, b'PUBLIC_ENV_SENTINEL'):
            self.assertNotIn(forbidden, records)
        report = json.loads((owner.root/'001-public-step-result.json').read_bytes())
        self.assertEqual(report['stdoutBytes'], len(PUBLIC_OUTPUT))
        self.assertEqual(report['stdoutSHA256'], hashlib.sha256(PUBLIC_OUTPUT).hexdigest())

    def test_visible_ci_observations_equal_sealed_metadata_without_private_values(self):
        owner = self.fixture()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            with patch.object(subprocess, 'run', return_value=response(PUBLIC_OUTPUT, PUBLIC_ERROR)):
                owner.command('visible-pass', ['docker', 'PUBLIC_ARGUMENT_SENTINEL'], body=PUBLIC_SQL)
            with patch.object(subprocess, 'run', return_value=response(PUBLIC_OUTPUT, PUBLIC_ERROR, 7)):
                with self.assertRaises(fixture_module.FixtureError):
                    owner.command('visible-fail', ['docker', 'PUBLIC_ARGUMENT_SENTINEL'], body=PUBLIC_SQL)
            with patch.object(subprocess, 'run', side_effect=OSError('PUBLIC_EXCEPTION_SENTINEL')):
                with self.assertRaises(fixture_module.FixtureError):
                    owner.command('visible-exception', ['docker', 'PUBLIC_ARGUMENT_SENTINEL'], body=PUBLIC_SQL)
        lines = output.getvalue().splitlines()
        self.assertEqual(len(lines), 3)
        names = ('001-visible-pass', '002-visible-fail', '003-visible-exception')
        for line, name in zip(lines, names):
            observed = json.loads(line)
            sealed = json.loads((owner.root/(name+'-result.json')).read_bytes())
            self.assertEqual(observed, {'fixtureStep': name} | sealed)
        observed = json.loads(lines[0])
        self.assertEqual(observed['status'], 'PASS')
        self.assertEqual(observed['stdoutBytes'], len(PUBLIC_OUTPUT))
        self.assertEqual(observed['stderrSHA256'], hashlib.sha256(PUBLIC_ERROR).hexdigest())
        self.assertEqual(json.loads(lines[1])['status'], 'FAIL')
        self.assertEqual(json.loads(lines[2]), {'fixtureStep':'003-visible-exception',
            'status':'FAIL', 'code':'OSError', 'rawWithheld':True})
        for forbidden in (PUBLIC_SQL.decode(), PUBLIC_OUTPUT.decode(), PUBLIC_ERROR.decode(),
                          'PUBLIC_ARGUMENT_SENTINEL', 'PUBLIC_EXCEPTION_SENTINEL', str(owner.root)):
            self.assertNotIn(forbidden, output.getvalue())

    def test_invalid_operation_refused_before_journal_or_process(self):
        owner = self.fixture()
        for operation in ('../x', 'Upper', '', 'a\nb', 'x'*49, None):
            with patch.object(owner, 'put') as put, patch.object(subprocess, 'run') as run:
                with self.assertRaises(fixture_module.FixtureError):
                    owner.command(operation, ['docker'])
                put.assert_not_called(); run.assert_not_called()
        self.assertEqual(owner.steps, 0)

    def test_process_exception_and_nonzero_are_redacted_and_sealed(self):
        owner = self.fixture()
        with patch.object(subprocess, 'run', side_effect=OSError('PUBLIC_NATIVE_ERROR_SENTINEL')):
            with self.assertRaisesRegex(fixture_module.FixtureError, '^OwnedFixtureProcessFailed_RawWithheld$'):
                owner.command('public-error', ['docker'])
        report = (owner.root/'001-public-error-result.json').read_bytes()
        self.assertNotIn(b'PUBLIC_NATIVE_ERROR_SENTINEL', report)
        self.assertEqual(json.loads(report)['code'], 'OSError')
        with patch.object(subprocess, 'run', return_value=response(PUBLIC_OUTPUT, PUBLIC_ERROR, 9)):
            with self.assertRaisesRegex(fixture_module.FixtureError, '^OwnedFixtureCommandFailed_public-fail$'):
                owner.command('public-fail', ['docker'])
            allowed = owner.command('public-not-ready', ['docker'], allow_failure=True)
        self.assertEqual(allowed.returncode, 9)
        self.assertEqual(json.loads((owner.root/'003-public-not-ready-result.json').read_bytes())['status'], 'NOT_READY')

    def test_image_check_never_pulls_and_requires_recorded_official_tag(self):
        owner = self.fixture()
        with patch.object(owner, 'command', return_value=response(b'["postgres:17-alpine"]')) as command:
            owner.image_check()
        self.assertEqual(command.call_args.args,
            ('image-tags', ['docker', 'image', 'inspect', '--format', '{{json .RepoTags}}', IMAGE]))
        for value in (b'[]', b'null', b'["postgres:18-alpine"]', b'"postgres:17-alpine"'):
            with patch.object(owner, 'command', return_value=response(value)), self.assertRaises(fixture_module.FixtureError):
                owner.image_check()

    def test_inspection_selects_only_metadata_and_checks_exact_ownership_boundary(self):
        owner = self.fixture()
        with patch.object(owner, 'command', return_value=response(json.dumps(self.metadata(owner)).encode())) as command:
            self.assertTrue(owner.inspect_owned(CONTAINER)['running'])
        operation, args = command.call_args.args
        self.assertEqual(operation, 'inspect-owned')
        self.assertEqual(args[:3], ['docker', 'inspect', '--format'])
        self.assertEqual(args[-1], CONTAINER)
        for forbidden in ('.Config.Env', '.Mounts', '.Volumes', '{{json .}}'):
            self.assertNotIn(forbidden, args[3])
        for change in ({'id': OTHER_CONTAINER}, {'image': 'sha256:'+'d'*64}, {'labels': {}},
                       {'labels': {fixture_module.LABEL: 'other-run'}}, {'network': 'bridge'},
                       {'ports': {'5432/tcp': [{'HostPort': '5432'}]}}, {'running': 0}, {'running': 'false'}):
            with self.subTest(change=next(iter(change))), \
                    patch.object(owner, 'command', return_value=response(json.dumps(self.metadata(owner, **change)).encode())), \
                    self.assertRaises(fixture_module.FixtureError):
                owner.inspect_owned(CONTAINER)
        for invalid in ('short', 'B'*64, None, []):
            with patch.object(owner, 'command') as command, self.assertRaises(fixture_module.FixtureError):
                owner.inspect_owned(invalid)
            command.assert_not_called()

    def test_no_foreign_cleanup_or_sql_connection(self):
        owner = self.fixture()
        with patch.object(owner, 'command') as command, patch.object(owner, 'inspect_owned') as inspect:
            with self.assertRaisesRegex(fixture_module.FixtureError, '^NoForeignContainerCleanup$'):
                owner.remove(CONTAINER)
            with self.assertRaises(fixture_module.FixtureError):
                owner.query(CONTAINER, 'source_admin', PUBLIC_SQL)
            command.assert_not_called(); inspect.assert_not_called()
        owner.containers.append(CONTAINER)
        with patch.object(owner, 'command') as command, self.assertRaises(fixture_module.FixtureError):
            owner.query(CONTAINER, 'postgres', PUBLIC_SQL)
        command.assert_not_called()

    def test_remove_rechecks_metadata_and_stopped_state_before_owned_volume_cleanup(self):
        owner = self.fixture(); owner.containers.append(CONTAINER)
        rows = [self.metadata(owner), self.metadata(owner, running=False)]
        with patch.object(owner, 'inspect_owned', side_effect=rows) as inspect, \
                patch.object(owner, 'command', return_value=response()) as command:
            owner.remove(CONTAINER)
        self.assertEqual(inspect.call_args_list[0].args, (CONTAINER,))
        self.assertEqual(command.call_args_list[0].args, ('stop-owned', ['docker', 'stop', '--time', '5', CONTAINER]))
        self.assertEqual(command.call_args_list[1].args, ('remove-owned', ['docker', 'rm', '--volumes', CONTAINER]))
        self.assertEqual(owner.containers, [])
        owner.containers.append(CONTAINER)
        with patch.object(owner, 'inspect_owned', return_value=self.metadata(owner)), \
                patch.object(owner, 'command', return_value=response()) as command:
            with self.assertRaisesRegex(fixture_module.FixtureError, '^OwnedFixtureNotStopped_NoRemove$'):
                owner.remove(CONTAINER)
        self.assertEqual([call.args[0] for call in command.call_args_list], ['stop-owned'])
        self.assertEqual(owner.containers, [CONTAINER])

    def test_create_uses_no_pull_network_ports_or_host_mounts_and_waits_for_pg17(self):
        owner = self.fixture()
        def reply(operation, args, **kwargs):
            if operation == 'create-source': return response(CONTAINER.encode()+b'\n')
            if operation == 'inspect-owned': return response(json.dumps(self.metadata(owner)).encode())
            if operation == 'pid1-ready': return response(b'postgres\n')
            if operation == 'pg-ready': return response()
            if operation == 'sql': return response(b'170006\n')
            raise AssertionError('Unexpected mock operation')
        with patch.object(owner, 'command', side_effect=reply) as command:
            self.assertEqual(owner.start('source', 'source_admin'), CONTAINER)
        create = command.call_args_list[0].args[1]
        self.assertEqual(create[:3], ['docker', 'run', '--pull=never'])
        self.assertIn('--network', create); self.assertEqual(create[create.index('--network')+1], 'none')
        self.assertIn('--memory', create); self.assertEqual(create[create.index('--memory')+1], '256m')
        for forbidden in ('--publish', '-p', '--volume', '-v', '--mount', '--privileged', '--env-file'):
            self.assertNotIn(forbidden, create)
        self.assertIn(IMAGE, create)
        self.assertEqual(owner.pending_names, [])
        self.assertEqual(owner.containers, [CONTAINER])

    def test_ambiguous_create_stays_pending_and_reconciles_exact_name_without_recreate(self):
        owner = self.fixture()
        with patch.object(owner, 'command', side_effect=fixture_module.FixtureError('OwnedFixtureProcessFailed_RawWithheld')) as command:
            with self.assertRaises(fixture_module.FixtureError): owner.start('source', 'source_admin')
        self.assertEqual(len(command.call_args_list), 1)
        name = owner.identity+'-source'
        self.assertEqual(owner.pending_names, [name]); self.assertEqual(owner.containers, [])
        with patch.object(owner, 'command', return_value=response(CONTAINER.encode())) as command, \
                patch.object(owner, 'inspect_owned', return_value=self.metadata(owner)) as inspect:
            owner.reconcile_pending(name)
        self.assertEqual(command.call_args.args, ('reconcile-create', ['docker', 'inspect', '--format', '{{.Id}}', name]))
        inspect.assert_called_once_with(CONTAINER)
        self.assertEqual(owner.pending_names, []); self.assertEqual(owner.containers, [CONTAINER])

    def test_unknown_pending_absence_retained_and_known_absence_does_not_create(self):
        owner = self.fixture(); name = owner.identity+'-source'; owner.pending_names.append(name)
        with patch.object(owner, 'command', return_value=response(stderr=b'PUBLIC_UNKNOWN_ERROR', code=1)) as command:
            with self.assertRaisesRegex(fixture_module.FixtureError, '^PendingFixtureCreationStillUnknown$'):
                owner.reconcile_pending(name)
        self.assertEqual(owner.pending_names, [name])
        self.assertNotIn('run', command.call_args.args[1])
        with patch.object(owner, 'command', return_value=response(stderr=b'Error: No such object: '+name.encode(), code=1)) as command:
            owner.reconcile_pending(name)
        self.assertEqual(owner.pending_names, []); self.assertEqual(owner.containers, [])
        self.assertEqual(len(command.call_args_list), 1)

    def test_foreign_or_corrupt_pending_identity_cannot_be_reconciled_or_deleted(self):
        owner = self.fixture(); name = owner.identity+'-source'; owner.pending_names.append(name)
        for invalid in ('other-run-source', owner.identity+'-other', name+'\n'):
            with patch.object(owner, 'command') as command, self.assertRaises(fixture_module.FixtureError):
                owner.reconcile_pending(invalid)
            command.assert_not_called()
        with patch.object(owner, 'command', return_value=response(b'not-a-full-id')), self.assertRaises(fixture_module.FixtureError):
            owner.reconcile_pending(name)
        self.assertEqual(owner.pending_names, [name]); self.assertEqual(owner.containers, [])
        with patch.object(owner, 'command', return_value=response(CONTAINER.encode())), \
                patch.object(owner, 'inspect_owned', side_effect=fixture_module.FixtureError('ExactOwnedNetworkNoneFixtureRequired')), \
                self.assertRaises(fixture_module.FixtureError):
            owner.reconcile_pending(name)
        self.assertEqual(owner.pending_names, [name]); self.assertEqual(owner.containers, [])

    def test_existing_recorded_pending_identity_is_not_duplicated(self):
        owner = self.fixture(); name = owner.identity+'-source'
        owner.pending_names.append(name); owner.containers.append(CONTAINER)
        with patch.object(owner, 'command', return_value=response(CONTAINER.encode())), \
                patch.object(owner, 'inspect_owned', return_value=self.metadata(owner)):
            owner.reconcile_pending(name)
        self.assertEqual(owner.containers, [CONTAINER]); self.assertEqual(owner.pending_names, [])

    def test_query_keeps_all_sql_in_stdin_and_checks_role_size_and_container(self):
        owner = self.fixture(); owner.containers.append(CONTAINER)
        with patch.object(owner, 'command', return_value=response(b'{"public":true}')) as command:
            self.assertEqual(owner.query(CONTAINER, 'source_admin', PUBLIC_SQL, json_result=True), {'public':True})
        operation, args = command.call_args.args
        self.assertEqual(operation, 'sql')
        self.assertEqual(command.call_args.kwargs['body'], PUBLIC_SQL)
        self.assertNotIn(PUBLIC_SQL.decode(), repr(args))
        self.assertEqual(args[-4:], ['-v', 'VERBOSITY=sqlstate', '-f', '-'])
        self.assertIn('ON_ERROR_STOP=1', args); self.assertIn('--no-password', args)
        for sql in (None, bytearray(b'bad'), b'x'*(16*1024*1024+1)):
            with patch.object(owner, 'command') as command, self.assertRaises(fixture_module.FixtureError):
                owner.query(CONTAINER, 'source_admin', sql)
            command.assert_not_called()

    def test_typed_literal_handles_null_quotes_and_rejects_untyped_or_nul(self):
        self.assertEqual(fixture_module.literal(None), 'NULL')
        self.assertEqual(fixture_module.literal("public ' value"), "'public '' value'")
        for value in (1, b'bytes', 'bad\x00value', []):
            with self.assertRaises(fixture_module.FixtureError): fixture_module.literal(value)

    def test_actual_pg17_version_required_after_owned_startup(self):
        owner = self.fixture()
        with patch.object(owner, 'command', side_effect=[response(CONTAINER.encode()), response(b'postgres\n'), response()]), \
                patch.object(owner, 'inspect_owned', return_value=self.metadata(owner)), \
                patch.object(owner, 'query', return_value=b'180001\n'), \
                self.assertRaisesRegex(fixture_module.FixtureError, '^ActualPg17ServerRequired$'):
            owner.start('source', 'source_admin')
        self.assertEqual(owner.containers, [CONTAINER])

    def test_pid1_alone_does_not_allow_queries_until_postgres_accepts_connections(self):
        owner = self.fixture()
        attempts = []
        def reply(operation, args, **kwargs):
            if operation == 'create-source': return response(CONTAINER.encode())
            if operation == 'pid1-ready': return response(b'postgres\n')
            if operation == 'pg-ready':
                attempts.append(operation)
                return response(code=1 if len(attempts)==1 else 0)
            raise AssertionError('Unexpected readiness operation')
        with patch.object(owner,'command',side_effect=reply), \
                patch.object(owner,'inspect_owned',return_value=self.metadata(owner)), \
                patch.object(owner,'query',return_value=b'170011\n') as query, \
                patch.object(fixture_module.time,'sleep'):
            self.assertEqual(owner.start('source','source_admin'),CONTAINER)
        self.assertEqual(len(attempts),2)
        query.assert_called_once()

    def test_sqlstate_diagnostics_keep_codes_without_exposing_native_error_values(self):
        owner = self.fixture()
        error = b'ERROR: 42501 PRIVATE_PASSWORD_SENTINEL\nFATAL: 42703 PRIVATE_SQL_SENTINEL\n'
        with patch.object(subprocess,'run',return_value=response(PUBLIC_OUTPUT,error,1)), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            with self.assertRaises(fixture_module.FixtureError):
                owner.command('sql', ['docker','PUBLIC_ARGUMENT_SENTINEL'],body=PUBLIC_SQL)
        observed = json.loads(output.getvalue())
        self.assertEqual(observed['sqlstates'],['42501','42703'])
        self.assertEqual(observed, {'fixtureStep':'001-sql'} | json.loads((owner.root/'001-sql-result.json').read_bytes()))
        for forbidden in ('PRIVATE_PASSWORD_SENTINEL','PRIVATE_SQL_SENTINEL','PUBLIC_ARGUMENT_SENTINEL',PUBLIC_SQL.decode()):
            self.assertNotIn(forbidden,output.getvalue())

    def test_run_failure_reconciles_pending_and_cleans_only_verified_owned_ids(self):
        owner = self.fixture(); name = owner.identity+'-source'
        def ambiguous(kind, bootstrap):
            owner.pending_names.append(name)
            raise fixture_module.FixtureError('CreatedFixtureIdUnavailable_NoBlindRecreate')
        def reconcile(value):
            self.assertEqual(value, name)
            owner.pending_names.remove(name); owner.containers.append(CONTAINER)
        def remove(value):
            self.assertEqual(value, CONTAINER); owner.containers.remove(value)
        with patch.object(owner, 'image_check'), patch.object(owner, 'start', side_effect=ambiguous), \
                patch.object(owner, 'reconcile_pending', side_effect=reconcile) as observed, \
                patch.object(owner, 'remove', side_effect=remove) as removed, contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(fixture_module.FixtureError, '^CreatedFixtureIdUnavailable_NoBlindRecreate$'):
                owner.run()
        observed.assert_called_once_with(name); removed.assert_called_once_with(CONTAINER)
        report = json.loads((owner.root/'result.json').read_bytes())
        self.assertEqual(report['status'], 'FAIL')
        self.assertEqual(report['containersRemaining'], 0)
        self.assertEqual(report['pendingCreationsRemaining'], 0)
        self.assertFalse(report['fullRestoreProven'])
        seal = json.loads((owner.root/'manifest.json').read_bytes())
        for row in seal['artifacts']:
            self.assertEqual(hashlib.sha256((owner.root/row['name']).read_bytes()).hexdigest(), row['sha256'])

    def test_unknown_cleanup_is_recorded_as_failure_not_hidden_or_recreated(self):
        owner = self.fixture(); name = owner.identity+'-source'
        def ambiguous(kind, bootstrap):
            owner.pending_names.append(name)
            raise fixture_module.FixtureError('CreatedFixtureIdUnavailable_NoBlindRecreate')
        with patch.object(owner, 'image_check'), patch.object(owner, 'start', side_effect=ambiguous) as start, \
                patch.object(owner, 'reconcile_pending', side_effect=fixture_module.FixtureError('PendingFixtureCreationStillUnknown')), \
                patch.object(owner, 'remove') as remove, contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(fixture_module.FixtureError, '^OwnedFixtureCleanupFailed$'): owner.run()
        self.assertEqual(start.call_count, 1); remove.assert_not_called()
        report = json.loads((owner.root/'result.json').read_bytes())
        self.assertEqual(report['pendingCreationsRemaining'], 1)
        self.assertEqual(report['cleanupErrors'], ['FixtureError'])


if __name__ == '__main__':
    unittest.main()
