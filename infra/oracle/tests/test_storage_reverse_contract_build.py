"""Only public immutable build recipe/fixture-plan guards, never runtime proof."""
import contextlib
import hashlib
import json
from pathlib import Path
import sys
import types
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import storage_reverse_contract_build as contract

SOURCE = Path(contract.__file__).read_bytes()
GUARD = [False]
BLOCKED = []


def audit(event, args):
    if GUARD[0] and (event == 'open' or event.startswith(('socket.', 'subprocess.'))
                     or event in ('os.system', 'os.fork', 'os.exec', 'os.spawn',
                                  'os.mkdir', 'os.remove', 'os.rename', 'os.putenv')):
        BLOCKED.append(event)
        raise AssertionError('InertPublicRecipeMustNotPerformIO')


sys.addaudithook(audit)


@contextlib.contextmanager
def pure():
    GUARD[0] = True
    try:
        yield
    finally:
        GUARD[0] = False


class StorageReverseBuildTests(unittest.TestCase):
    def test_exact_patched_source_commit_and_archive_are_pinned(self):
        with pure():
            record = contract.dependency_record()
            recipe = contract.minio_dockerfile()
        self.assertEqual(record['minio']['commit'], '9e49d5e7a648f00e26f2246f4dc28e6b07f8c84a')
        self.assertEqual(record['minio']['archive']['bytes'], 24_232_282)
        self.assertIn(b'ADD --checksum=sha256:45521908307306e925c98d629e1c17d78c8b72b6ee242b1bfb1409f7d8ee5841 ', recipe)
        self.assertIn(contract.ARCHIVE_URL.encode(), recipe)
        self.assertNotIn(b'latest', recipe)
        self.assertNotIn(b'git clone', recipe)

    def test_actual_official_go_arm_manifest_and_config_recorded(self):
        with pure():
            compiler = contract.dependency_record()['compiler']
            recipe = contract.minio_dockerfile()
        self.assertEqual(compiler['platform'], 'linux/arm64')
        self.assertEqual(compiler['version'], '1.27.5')
        self.assertEqual(compiler['platformDigest'], 'sha256:577fa27958e99c751f628805f89d2b2082411d9a451ee3a4624dfa0972bcd1b8')
        self.assertIn(contract.GO_IMAGE.encode(), recipe)
        self.assertIn(b'GOTOOLCHAIN=local', recipe)
        self.assertNotIn(b'GOTOOLCHAIN=auto', recipe)
        self.assertIs(compiler['compatibilityBuildProven'], False)

    def test_module_hashes_checked_before_and_after_actual_build(self):
        with pure():
            recipe = contract.minio_dockerfile()
        self.assertEqual(recipe.count(contract.MINIO_GO_MOD_SHA256.encode()), 2)
        self.assertEqual(recipe.count(contract.MINIO_GO_SUM_SHA256.encode()), 2)
        self.assertIn(b'GOFLAGS=-mod=readonly', recipe)
        self.assertIn(b'go mod download; go mod verify;', recipe)
        self.assertNotIn(b'go get', recipe)
        self.assertIn(b'go build -p 2 -trimpath -buildvcs=false', recipe)

    def test_runtime_binary_static_nonroot_and_no_publication_command(self):
        with pure():
            recipe = contract.minio_dockerfile()
            plan = contract.fixture_plan()
        self.assertIn(b'CGO_ENABLED=0', recipe)
        self.assertIn(b'FROM scratch', recipe)
        self.assertIn(b'USER 65532:65532', recipe)
        self.assertIn(b'COPY --from=build /src/LICENSE /LICENSE', recipe)
        self.assertIn(b'ENTRYPOINT ["/minio"]', recipe)
        self.assertFalse(plan['isolation']['imagePublication'])
        self.assertEqual(plan['isolation']['publishedPorts'], [])
        self.assertNotIn('push', plan['buildArgv'])

    def test_plan_does_not_claim_build_fixture_provider_or_phase_pass(self):
        with pure():
            record, plan = contract.dependency_record(), contract.fixture_plan()
        self.assertFalse(record['buildPerformed'])
        for value in (record, plan):
            for flag in ('runtimeProven', 'managedCloudRollbackProven', 'phaseComplete'):
                self.assertIs(value[flag], False)
        self.assertIs(plan['runtimeExecutable'], False)
        self.assertEqual(plan['terminalRule']['locatorGap'], 'ROLLBACK_FAIL')
        self.assertFalse(plan['terminalRule']['rollbackMayBeCalledPass'])
        self.assertEqual(len(plan['remainingImplementation']), 4)

    def test_exact_storage_and_vendor_auth_setup_pins_no_history_rewrites(self):
        with pure():
            record, plan = contract.dependency_record(), contract.fixture_plan()
        self.assertEqual(record['storage']['commit'], 'db42280506a07a165376219b2d6ac7bc92ccdfcc')
        self.assertEqual(record['storage']['authSchema']['sha256'], '128ec1e7013202c44631e20c9ec6dd86a0a735f177458f4cb52a562c39f26c3e')
        self.assertIn('@sha256:5e290c10', plan['storageImage'])
        self.assertIn('DB_ALLOW_MIGRATION_REFRESH=false', ' '.join(plan['setup']))
        self.assertNotIn('UPDATE storage.migrations', json.dumps(plan))

    def test_exact_two_owned_objects_and_unchanged_positive_required(self):
        with pure():
            plan = contract.fixture_plan()
        self.assertEqual(plan['objects'], ['unchanged.txt', 'replaced.txt'])
        steps = {step['operation']: step for step in plan['steps']}
        self.assertEqual(steps['unchanged-positive']['requiredStatus'], 200)
        self.assertEqual(steps['source-replace']['method'], 'PUT')
        self.assertEqual(steps['target-replace']['method'], 'PUT')
        self.assertIn('complete final row', steps['sql-replay']['proof'])
        self.assertIn('actual source-byte SHA256', steps['replacement-exactness']['proof'])
        self.assertIn('ROLLBACK_FAIL', steps['replacement-exactness']['proof'])

    def test_returned_records_are_fresh_and_do_not_mutate_pins(self):
        with pure():
            a, b = contract.fixture_plan(), contract.fixture_plan()
            a['objects'].append('forbidden')
            self.assertEqual(b['objects'], ['unchanged.txt', 'replaced.txt'])
            self.assertEqual(contract.dependency_record()['dockerfileSHA256'], hashlib.sha256(contract.minio_dockerfile()).hexdigest())

    def test_import_and_all_functions_are_file_network_process_free(self):
        module = types.ModuleType('public_inert_storage_reverse_recipe')
        sys.modules[module.__name__] = module
        before = len(BLOCKED)
        try:
            code = compile(SOURCE, '<public-inert-build-recipe>', 'exec')
            with pure():
                exec(code, module.__dict__)
                module.minio_dockerfile()
                module.dependency_record()
                module.fixture_plan()
            self.assertEqual(BLOCKED[before:], [])
            for name in ('socket', 'subprocess', 'os', 'urllib'):
                self.assertNotIn(name, module.__dict__)
        finally:
            del sys.modules[module.__name__]


class CiOperatorTests(unittest.TestCase):
    IMAGE = 'sha256:' + 'a' * 64
    CONTAINER = 'b' * 64

    def fixture(self):
        import time
        from pathlib import Path
        value = contract.CiBuild.__new__(contract.CiBuild)
        value.identity = 'ir35-ci-storage-contract-publicfixture'
        value.tag, value.name = value.identity + ':ci', value.identity + '-version'
        value.recipe = contract.minio_dockerfile()
        value.recipe_sha = hashlib.sha256(value.recipe).hexdigest()
        value.root = Path('public-owned-fake-root')
        value.environment = {'PATH': '/usr/bin:/bin', 'HOME': 'public-empty-home', 'DOCKER_CONFIG': 'public-empty-config'}
        value.image = value.container = value.observed_image_id = None
        value.build_started = value.create_started = False
        value.records, value.steps, value.saved, value.calls = {}, 0, {}, []
        value.started = time.monotonic()
        value.deadline, value.cleanup_deadline = value.started + 570, value.started + 600
        value.custody = lambda: None
        value.put = lambda name, body: value.saved.setdefault(name, body)
        return value

    def processes(self, owner, *, collision=False, partial=False, wrong_version=False,
                  partial_create=False, foreign_container=False, stream_error=False, timeout=False):
        import io
        import subprocess
        state = {'status': 'created', 'children': []}
        class Input(io.BytesIO):
            def close(self):
                pass
            def write(self, body):
                return super().write(body[:3] if partial else body)
        class Broken(io.BytesIO):
            def read(self, size=-1):
                raise OSError('PUBLIC_FAKE_PRIVATE_STDERR')
        class Child:
            def __init__(self, body=b'', code=0, *, slow=False, broken=False):
                self.stdin, self.stdout = Input(), io.BytesIO(body)
                self.stderr = Broken() if broken else io.BytesIO(b'PUBLIC_FAKE_PRIVATE_STDERR')
                self.returncode, self.slow, self.killed = code, slow, False
            def wait(self, timeout=None):
                if self.slow and not self.killed:
                    raise subprocess.TimeoutExpired('fixed-public-fixture', timeout)
                return self.returncode
            def poll(self):
                return None if self.slow and not self.killed else self.returncode
            def kill(self):
                self.killed, self.returncode = True, -9
        def factory(args, **options):
            owner.calls.append((args, options))
            action = args[1:3]
            body, code = b'', 0
            if action in (['image', 'ls'], ['container', 'ls']):
                body = b'foreign-existing-id\n' if collision else b''
            elif action == ['image', 'inspect']:
                body = json.dumps({'id': self.IMAGE, 'architecture': 'arm64', 'os': 'linux',
                    'user': '65532:65532', 'owner': owner.identity, 'source': owner.recipe_sha,
                    'revision': contract.MINIO_COMMIT}).encode()
            elif action == ['container', 'create']:
                body, code = self.CONTAINER.encode() + b'\n', 1 if partial_create else 0
            elif action == ['container', 'inspect']:
                body = json.dumps({'id': self.CONTAINER, 'name': '/' + owner.name, 'image': self.IMAGE,
                    'owner': 'foreign' if foreign_container else owner.identity, 'network': 'none',
                    'ports': {}, 'privileged': False, 'user': '65532:65532', 'readonly': True,
                    'memory': 128 * 1024**2, 'pids': 32, 'logging': 'none', 'networks': {'none': {}},
                    'command': ['--version'], 'entrypoint': ['/minio'], 'caps': ['ALL'],
                    'security': ['no-new-privileges'], 'mounts': [], 'restart': 'no',
                    'status': state['status'], 'exitCode': 0}).encode()
            elif action == ['container', 'start']:
                body = (b'minio version ' + contract.MINIO_RELEASE.encode() + b' (commit-id='
                        + contract.MINIO_COMMIT.encode() + b')\nRuntime: go' + contract.GO_VERSION.encode() + b' linux/arm64\n')
                if wrong_version:
                    body = b'PUBLIC_FAKE_WRONG_VERSION'
                state['status'] = 'exited'
            child = Child(body, code, slow=timeout and args[1] == 'build', broken=stream_error and args[1] == 'build')
            state['children'].append(child)
            return child
        return factory, state

    def run_fake(self, value, **options):
        import subprocess
        from unittest.mock import patch
        factory, state = self.processes(value, **options)
        with patch.object(subprocess, 'Popen', side_effect=factory):
            result = value.run()
        return result, state

    def test_build_and_version_only_success_all_original_proof_flags_false(self):
        value = self.fixture()
        result, _ = self.run_fake(value)
        self.assertEqual(result['status'], 'BUILD_VERSION_PASS')
        self.assertTrue(result['versionVerified'])
        self.assertEqual(result['builtImageId'], self.IMAGE)
        self.assertEqual(result['cleanupIssues'], [])
        for flag in ('storageRuntimeFixtureProven', 'managedCloudRollbackProven', 'phaseComplete'):
            self.assertIs(result[flag], False)
        self.assertIn('manifest.json', value.saved)
        self.assertNotIn('PUBLIC_FAKE_PRIVATE_STDERR', json.dumps(value.saved))
        self.assertTrue(any(args[1:3] == ['container', 'rm'] and args[-1] == self.CONTAINER for args, _ in value.calls))
        self.assertTrue(any(args[1:3] == ['image', 'rm'] and args[-1] == self.IMAGE for args, _ in value.calls))

    def test_build_uses_stdin_only_unique_labels_and_no_inherited_credentials(self):
        value = self.fixture()
        result, state = self.run_fake(value, partial=True)
        self.assertEqual(result['status'], 'BUILD_VERSION_PASS')
        args, options = next(row for row in value.calls if row[0][1] == 'build')
        index = next(index for index, row in enumerate(value.calls) if row[0][1] == 'build')
        self.assertEqual(state['children'][index].stdin.getvalue(), contract.minio_dockerfile())
        self.assertEqual(args[-1], '-')
        self.assertIn(value.LABEL + '=' + value.identity, args)
        self.assertEqual(options['env'], value.environment)
        self.assertNotIn('shell', options)
        self.assertNotIn('push', args)

    def test_version_container_has_no_ports_mounts_egress_or_capabilities(self):
        value = self.fixture()
        self.run_fake(value)
        args, _ = next(row for row in value.calls if row[0][1:3] == ['container', 'create'])
        for flag, expected in (('--network', 'none'), ('--memory', '128m'), ('--pids-limit', '32'),
                               ('--cap-drop', 'ALL'), ('--user', '65532:65532')):
            self.assertEqual(args[args.index(flag) + 1], expected)
        self.assertNotIn('--publish', args)
        self.assertNotIn('--mount', args)
        self.assertEqual(args[-2:], [self.IMAGE, '--version'])

    def test_wrong_version_fails_and_still_cleans_proven_owned_resources(self):
        value = self.fixture()
        result, _ = self.run_fake(value, wrong_version=True)
        self.assertEqual(result['status'], 'FAIL')
        self.assertEqual(result['code'], 'ExactCompiledVersionIdentityMismatch')
        self.assertEqual(result['cleanupIssues'], [])

    def test_name_collision_never_builds_or_deletes_foreign_image(self):
        value = self.fixture()
        result, _ = self.run_fake(value, collision=True)
        self.assertEqual(result['status'], 'FAIL')
        self.assertFalse(value.build_started)
        self.assertFalse(any(args[1] == 'build' or 'rm' in args for args, _ in value.calls))

    def test_uncertain_create_reconciles_only_owned_container_id(self):
        value = self.fixture()
        result, _ = self.run_fake(value, partial_create=True)
        self.assertEqual(result['status'], 'FAIL')
        self.assertEqual(result['cleanupIssues'], [])
        self.assertTrue(any(args[1:3] == ['container', 'rm'] and args[-1] == self.CONTAINER for args, _ in value.calls))
        self.assertEqual(sum(args[1:3] == ['container', 'create'] for args, _ in value.calls), 1)

    def test_foreign_replacement_never_deleted_other_owned_image_still_cleaned(self):
        value = self.fixture()
        result, _ = self.run_fake(value, partial_create=True, foreign_container=True)
        self.assertEqual(result['status'], 'FAIL')
        self.assertIn('OwnedContainerCleanupUnproven', result['cleanupIssues'])
        self.assertFalse(any(args[1:3] in (['container', 'rm'], ['container', 'stop']) for args, _ in value.calls))
        self.assertTrue(any(args[1:3] == ['image', 'rm'] for args, _ in value.calls))

    def test_stderr_read_error_is_fixed_failure_no_thread_excepthook(self):
        import threading
        from unittest.mock import patch
        value = self.fixture()
        with patch.object(threading, 'excepthook') as hook:
            result, _ = self.run_fake(value, stream_error=True)
        self.assertEqual(result['status'], 'FAIL')
        hook.assert_not_called()
        self.assertNotIn('PUBLIC_FAKE_PRIVATE_STDERR', json.dumps(value.saved))
        self.assertTrue(any(row.get('streamErrors') == 1 for row in value.saved.values()))

    def test_timeout_kills_only_owned_child_and_does_not_retry_build(self):
        value = self.fixture()
        result, state = self.run_fake(value, timeout=True)
        self.assertEqual(result['status'], 'FAIL')
        self.assertEqual(sum(args[1] == 'build' for args, _ in value.calls), 1)
        self.assertTrue(any(child.killed for child in state['children']))

    def test_spawn_error_is_sealed_without_raw_native_error(self):
        import subprocess
        from unittest.mock import patch
        value = self.fixture()
        with patch.object(subprocess, 'Popen', side_effect=OSError('PUBLIC_FAKE_PRIVATE_SPAWN')):
            with self.assertRaisesRegex(contract.BuildError, '^OwnedProcessSpawnFailed_RawWithheld$'):
                value.command('public-spawn', ['version'])
        self.assertNotIn('PUBLIC_FAKE_PRIVATE_SPAWN', json.dumps(value.saved))
        self.assertEqual(value.saved['01-public-spawn.json']['exitCode'], None)

    def test_expired_budget_refuses_before_process_creation(self):
        import subprocess
        import time
        from unittest.mock import patch
        value = self.fixture()
        value.deadline = time.monotonic() - 1
        with patch.object(subprocess, 'Popen') as process:
            with self.assertRaisesRegex(contract.BuildError, '^BoundedCiBuildDeadlineReached$'):
                value.command('public-deadline', ['version'])
            process.assert_not_called()

    def test_constructor_refuses_non_ci_wrong_repository_and_amd64_before_io(self):
        import os
        import platform
        from unittest.mock import patch
        cases = [('false', 'IR35careers/IR35', 'arm64'), ('true', 'other/project', 'arm64'),
                 ('true', 'IR35careers/IR35', 'x86_64')]
        for ci, repo, arch in cases:
            with self.subTest(repo=repo, arch=arch), patch.dict(os.environ, {
                    'CI': ci, 'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': repo,
                    'GITHUB_SHA': 'a' * 40}, clear=True), patch.object(os, 'name', 'posix'), \
                    patch.object(sys, 'platform', 'linux'), patch.object(platform, 'machine', return_value=arch):
                with self.assertRaisesRegex(contract.BuildError, '^ExplicitPublicGithubArm64CiRequired$'):
                    contract.CiBuild()

    def test_custody_rejects_symlink_or_changed_manifest_file(self):
        import os
        import stat
        from unittest.mock import patch
        value = self.fixture()
        value.uid, value.root_identity = 1000, 10
        bodies = {'root/sealed.json': b'original'}
        modes = {'root': stat.S_IFDIR | 0o700, 'root/sealed.json': stat.S_IFREG | 0o600,
                 'root/client-home': stat.S_IFDIR | 0o700, 'root/client-home/docker': stat.S_IFDIR | 0o700}
        class Path:
            def __init__(self, name): self.name = name
            def __truediv__(self, name): return Path(self.name + '/' + name)
            @property
            def parent(self): return Path(self.name.rsplit('/', 1)[0])
            def lstat(self): return types.SimpleNamespace(st_mode=modes[self.name], st_uid=1000, st_nlink=1, st_ino=10)
            def read_bytes(self): return bodies[self.name]
        value.root = Path('root')
        value.records = {'sealed.json': hashlib.sha256(b'original').hexdigest()}
        # Use the real custody method rather than the fake process fixture's stub.
        with patch.object(os, 'geteuid', return_value=1000, create=True):
            contract.CiBuild.custody(value)
            bodies['root/sealed.json'] = b'changed'
            with self.assertRaisesRegex(contract.BuildError, '^WriteOnceJournalChanged$'):
                contract.CiBuild.custody(value)
            bodies['root/sealed.json'] = b'original'
            modes['root/client-home/docker'] = stat.S_IFLNK | 0o777
            with self.assertRaisesRegex(contract.BuildError, '^OwnedDockerHomeCustodyMismatch$'):
                contract.CiBuild.custody(value)

    def test_ci_log_mirrors_only_supplied_sealed_metadata(self):
        import io
        output = io.StringIO()
        record = {'operation': 'run-version', 'exitCode': 0,
                  'stdout': {'bytes': 100, 'sha256': 'a' * 64}}
        with contextlib.redirect_stdout(output):
            contract.CiBuild.public_log('01-run-version.json', record)
        self.assertEqual(json.loads(output.getvalue()),
                         {'ciMinioBuildEvidence': '01-run-version.json', 'record': record})
        self.assertNotIn('PUBLIC_FAKE_PRIVATE_STDERR', output.getvalue())

    def test_superseded_immutable_compiler_is_historical_not_a_floating_fallback(self):
        record = contract.dependency_record()
        self.assertEqual(record['supersededCompiler']['version'], '1.27.4')
        self.assertEqual(record['supersededCompiler']['reason'], 'GO_1_27_5_SECURITY_PATCH')
        self.assertIn('#go1.27.5', record['supersededCompiler']['source'])
        self.assertNotIn(record['supersededCompiler']['platformDigest'].encode(), contract.minio_dockerfile())


if __name__ == '__main__':
    unittest.main()
