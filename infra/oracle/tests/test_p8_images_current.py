"""Fresh source image allowance: fake files/git/runtime only, never a build."""
import base64
import copy
from contextlib import ExitStack, redirect_stdout
import hashlib
import inspect
import io
import json
import os
from pathlib import Path
import socket
import sys
import tarfile
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import p8_images_current as controller
import p8_image_policy as policy
import p6_context
import web_security
from immutable_artifacts import Store, digest
from offline_bundle_fixture import public_bootstrap
import test_p8_images as legacy_fixture

SHA = 'a' * 40


def checks(sha=SHA):
    return {'check_runs': [{'name': name, 'id': index + 1, 'head_sha': sha,
        'status': 'completed', 'conclusion': 'success'} for index, name in enumerate(sorted(policy.REQUIRED_CHECKS))]}


def payload(sha=SHA):
    versions = {'next': '16.4.6', 'react': '19.2.9', 'react-dom': '19.2.9',
                'eslint-config-next': '16.4.6', 'sharp': '0.35.5'}
    lock = {'packages': {'': {'dependencies': {key: value for key, value in versions.items()
        if key not in ('sharp', 'eslint-config-next')}, 'devDependencies': {'eslint-config-next': '16.4.6'}},
        **{'node_modules/' + key: {'version': value, 'integrity': 'sha512-UFVCTElDX0ZJWFRVUkU='}
           for key, value in versions.items()}}}
    output = io.BytesIO()
    body = json.dumps(lock).encode()
    with tarfile.open(fileobj=output, mode='w') as archive:
        entry = tarfile.TarInfo('package-lock.json'); entry.size = len(body)
        archive.addfile(entry, io.BytesIO(body))
    body = output.getvalue(); archive_sha = digest(body)
    return {'sourceSHA': sha, 'archiveSHA256': archive_sha, 'archive': base64.b64encode(body).decode(),
        'hostedChecks': checks(sha), 'currentImageAttempt': {'family': controller.GUEST_FAMILY,
            'sourceSHA': sha, 'archiveSHA256': archive_sha}}


def guest_modules():
    legacy = legacy_fixture.ImageTests().guest_module()
    module = types.ModuleType('p8_images_current_guest')
    path = controller.legacy.schema.REPO / 'infra/oracle/p8_images_current_guest.py'
    with patch.dict(sys.modules, {'p8_images_guest': legacy}):
        exec(compile(path.read_text(), str(path), 'exec'), module.__dict__)
    return module, legacy


class CurrentImageTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack(); self.addCleanup(self.stack.close)
        self.temporary = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.root = Path(self.temporary)
        for name in ('socket', 'create_connection', 'getaddrinfo'):
            self.stack.enter_context(patch.object(socket, name, side_effect=AssertionError('Network forbidden')))

    def fixture_guest(self):
        guest, legacy = guest_modules()
        self.stack.enter_context(patch.dict(sys.modules, {'p8_images_current_guest': guest}))
        for module in (guest, legacy):
            self.stack.enter_context(patch.object(module, 'ROOT', self.root))
            self.stack.enter_context(patch.object(module, 'Store', side_effect=lambda root, uid: Store(root, uid=os.getuid())))
        self.stack.enter_context(patch.object(os, 'chown', return_value=None))
        self.stack.enter_context(patch.object(os, 'fchown', return_value=None))
        return guest, legacy

    def fake_checkout(self, status=b'', *, bad_blob=False, missing_self=False):
        expected = {name: str(index + 1) * 40 for index, name in enumerate(sorted(controller.SELF_FILES))}
        if missing_self: expected.pop(sorted(expected)[0])
        def read(command, **options):
            args = command[1:]
            if args == ['branch', '--show-current']: return 'codex/oracle-migration-p8\n'
            if args == ['rev-parse', 'HEAD']: return SHA + '\n'
            if args[0] == 'status': return status
            if args[0] == 'ls-tree': return b''.join(('100644 blob ' + value + '\t' + name + '\0').encode() for name, value in expected.items())
            if args[0] == 'hash-object':
                self.assertNotIn('-w', args)
                self.assertEqual(options['input'], ''.join(json.dumps(name) + '\n' for name in sorted(expected)).encode())
                values = [expected[name] for name in sorted(expected)]
                if bad_blob: values[0] = 'f' * 40
                return ('\n'.join(values) + '\n').encode()
            self.fail('Unexpected Git/native operation')
        return read

    def test_explicit_nonimportable_scratch_does_not_hide_helper_blob_changes(self):
        snapshot = controller.source_snapshot(self.root, ['git'], read=self.fake_checkout(b'?? .codex-tmp/operator.py\0'))
        self.assertEqual(snapshot['sourceSHA'], SHA)
        with self.assertRaisesRegex(RuntimeError, 'WorkingBlobDoesNotMatchHead'):
            controller.source_snapshot(self.root, ['git'], read=self.fake_checkout(b'?? .codex-tmp/output.json\0', bad_blob=True))

    def test_dirty_tracked_unknown_untracked_and_missing_committed_helper_fail(self):
        for status in (b' M infra/oracle/p8_images_guest.py\0', b'?? infra/oracle/new.py\0', b'?? cloud_schema.py\0',
                       b'?? docs/evidence/forged/result.json\0', b'?? .codex-tmp-other/fixture.json\0'):
            with self.assertRaises(RuntimeError): controller.source_snapshot(self.root, ['git'], read=self.fake_checkout(status))
        with self.assertRaisesRegex(RuntimeError, 'HelpersMustBeCommitted'):
            controller.source_snapshot(self.root, ['git'], read=self.fake_checkout(missing_self=True))

    def test_importable_scratch_is_refused_even_when_worktree_blobs_match(self):
        with patch.object(sys, 'path', [str(self.root / '.codex-tmp/helper')]):
            with self.assertRaisesRegex(RuntimeError, 'MustNotBeImportable'):
                controller.source_snapshot(self.root, ['git'], read=self.fake_checkout())

    def test_only_known_hash_verified_complete_public_journal_is_exempt(self):
        directory, expected = next(iter(controller.SEALED_OPERATOR_EVIDENCE.items()))
        parent = self.root / directory; parent.mkdir(parents=True)
        (parent / 'manifest.json').write_text('{}')
        status = ('?? ' + directory + '/manifest.json\0').encode()
        with patch.object(controller, 'verified_public_manifest', return_value=expected) as verify:
            controller.source_snapshot(self.root, ['git'], read=self.fake_checkout(status))
            verify.assert_called_once_with(parent, expected)
        with patch.object(controller, 'verified_public_manifest', side_effect=RuntimeError('HashMismatch')):
            with self.assertRaisesRegex(RuntimeError, 'HashMismatch'):
                controller.source_snapshot(self.root, ['git'], read=self.fake_checkout(status))

    def test_active_journal_requires_exact_owned_slot_and_current_hashes(self):
        parent = self.root / 'docs/evidence/p8'; parent.mkdir(parents=True)
        journal = controller.Journal(parent / controller.SLOT); journal.put('intent.json', {'fixture': True})
        status = ('?? docs/evidence/p8/' + controller.SLOT + '/intent.json\0').encode()
        controller.source_snapshot(self.root, ['git'], active_journal=journal, read=self.fake_checkout(status))
        (journal.root / 'intent.json').write_text('{}')
        with self.assertRaises(RuntimeError): controller.source_snapshot(self.root, ['git'], active_journal=journal, read=self.fake_checkout(status))
        with self.assertRaisesRegex(RuntimeError, 'ExactOwnedInMemory'):
            controller.source_snapshot(self.root, ['git'], active_journal=types.SimpleNamespace(root=journal.root), read=self.fake_checkout())

    def test_fixed_local_family_refuses_second_sha_before_private_or_native_access(self):
        parent = self.root / 'docs/evidence/p8'; parent.mkdir(parents=True)
        slot = parent / controller.SLOT; slot.mkdir(); (slot / 'failure.json').write_text('{"status":"FAIL"}')
        with patch.object(controller.legacy.schema, 'REPO', self.root), patch.object(controller, 'source_snapshot', side_effect=AssertionError('source touched')), patch.object(controller, 'validated_context', side_effect=AssertionError('private touched')), patch.object(controller.legacy.schema, 'run_guest', side_effect=AssertionError('VM touched')):
            with self.assertRaisesRegex(RuntimeError, 'LocalFamilyAlreadyUsed'):
                controller.main(['--build-current-staging-only', '--hosted-checks-stdin'])
        self.assertEqual((slot / 'failure.json').read_text(), '{"status":"FAIL"}')

    def test_invalid_cli_never_reads_private_or_calls_vm(self):
        with patch.object(controller, 'validated_context', side_effect=AssertionError('private touched')), patch.object(controller.legacy.schema, 'run_guest', side_effect=AssertionError('VM touched')), redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit): controller.main(['--production'])

    def test_current_bundle_compiles_with_public_fixture_and_calls_new_wrapper_only(self):
        with public_bootstrap(): code = controller.program({'fixture': True})
        compile(code, '<current-public-only>', 'exec')
        self.assertIn("sys.modules['p8_images_current_guest'].run(", code)
        self.assertNotIn("p8_native_images_result=sys.modules['p8_images_guest'].run(", code)

    def test_invalid_source_archive_or_family_fails_before_any_guest_claim(self):
        guest, legacy = self.fixture_guest()
        for change in ({'sourceSHA': '../../bad'}, {'archive': 'not base64'}, {'archiveSHA256': '0' * 64},
                       {'currentImageAttempt': {'family': 'arbitrary'}}):
            data = payload(); data.update(change)
            with self.assertRaises(RuntimeError): guest.run(data, {})
            self.assertEqual(list(self.root.iterdir()), [])

    def test_forged_claim_and_arbitrary_path_never_select_a_build_root(self):
        guest, legacy = self.fixture_guest()
        for forged in ('/opt/ir35/.env.arbitrary', {}, '', 'f' * 64):
            with self.assertRaises(RuntimeError): guest.verified_root(payload(), forged)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_existing_sealed_claim_rejects_wrong_full_sha_arbitrary_root_and_custody_tamper(self):
        guest, legacy = self.fixture_guest()
        for index, mutation in enumerate(('wrong-full-sha', 'arbitrary-root', 'tampered-custody')):
            case = self.root / str(index); case.mkdir()
            with patch.object(guest, 'ROOT', case):
                data = payload(); claim = guest.binding(data)
                if mutation == 'wrong-full-sha': claim = guest.binding(payload('d' * 40))
                if mutation == 'arbitrary-root': claim['proofRoot'] = str(case / '.env.arbitrary')
                family = case / guest.FAMILY; family.mkdir(mode=0o700)
                store = Store(family, uid=os.getuid()); stage = store.stage(guest.CLAIM_STAGE)
                store.put(stage, 'intent.json', json.dumps(claim).encode()); anchor = store.seal(stage)
                if mutation == 'tampered-custody': os.chmod(stage / 'intent.json', 0o600)
                with self.assertRaises(RuntimeError): guest.verified_root(data, anchor)
                self.assertFalse((case / ('.env.p8-webmock-images-' + SHA[:12])).exists())

    def test_actual_source_bound_writer_keeps_all_original_build_and_containment_guards(self):
        guest, legacy = self.fixture_guest(); data = payload(); calls = []
        (self.root / 'data').mkdir()
        old = self.root / '.env.p8-webmock-images01'; old.mkdir(); (old / 'retained').write_bytes(b'UNCHANGED')
        original = {'original': {'Id': 'public-fixture', 'RestartCount': 0}}
        def probe(runtime, tag, kind):
            calls.append('probe-' + kind)
            return {'image': 'sha256:' + ('b' if kind == 'web' else 'c') * 64, 'architecture': 'linux/arm64', 'nonroot': True}
        def build(command, store, stage):
            calls.append(stage.name); return {'exitCode': 0}
        values = {'APPLY_RUNNER': 'mock', 'APPLICATION_WORKER_ACCEPT_JOBS': 'false'}
        runtime = {'read_env': lambda: values, 'env_text': lambda value: 'PUBLIC_FIXTURE=only\n',
                   'run': lambda command: str(self.root / 'data/docker')}
        with patch.object(legacy, 'prepared', side_effect=lambda value: calls.append('prepared')), patch.object(legacy, 'require_prepared', side_effect=lambda value: calls.append('require-prepared')), patch.object(legacy, 'private_env', return_value=values | {'IR35_READ_ONLY': 'true'}), patch.object(legacy, 'memory', return_value={'MemTotal': 12 * 1024 ** 2, 'MemAvailable': 5 * 1024 ** 2}), patch.object(os, 'uname', return_value=types.SimpleNamespace(machine='aarch64')), patch.object(os, 'cpu_count', return_value=2), patch.object(legacy.shutil, 'disk_usage', return_value=types.SimpleNamespace(free=20 * 1024 ** 3)), patch.object(legacy, 'original_state', return_value=original) as state, patch.object(legacy, 'containment', return_value={'status': 'PASS'}) as containment, patch.object(legacy, 'public_build_env', return_value={'PUBLIC_FIXTURE': 'only'}), patch.object(legacy, 'build_command', side_effect=build), patch.object(legacy, 'image_probe', side_effect=probe):
            observed = guest.run(data, runtime)
        self.assertEqual(observed['status'], 'PASS')
        proof = self.root / ('.env.p8-webmock-images-' + SHA[:12])
        self.assertEqual(observed['sourceImageJournal'], str(proof))
        self.assertEqual(set(observed['nativeImageAnchors']), {'web', 'worker', 'post'})
        store = Store(proof, uid=os.getuid())
        for part, stage in (('web', '02-web-build'), ('worker', '03-worker-build'), ('post', '04-post-containment')):
            store.verify(stage, observed['nativeImageAnchors'][part])
            self.assertEqual(json.loads((proof / stage / 'result.json').read_bytes()), observed[part])
        self.assertEqual(containment.call_count, 2); self.assertEqual(state.call_count, 2)
        self.assertIn('02-web-build', calls); self.assertIn('03-worker-build', calls)
        self.assertEqual((old / 'retained').read_bytes(), b'UNCHANGED')
        with patch.object(legacy, 'prepared', side_effect=AssertionError('used allowance touched private state')):
            with self.assertRaisesRegex(RuntimeError, 'FamilyAlreadyUsed_NoNewShaRetry'): guest.run(payload('d' * 40), {})

    def test_legacy_default_root_refusal_and_deadlines_are_unchanged(self):
        guest, legacy = self.fixture_guest(); (self.root / '.env.p8-webmock-images01').mkdir()
        with patch.object(legacy, 'prepared'), patch.object(legacy, 'require_prepared'):
            with self.assertRaisesRegex(RuntimeError, 'P8ImageJournalAlreadyExists_NoReplay'): legacy.run(payload(), {})
        self.assertIsNone(inspect.signature(legacy.run).parameters['source_claim'].default)
        source = inspect.getsource(legacy.build_command)
        self.assertIn('> 1200', source); self.assertIn('2 * 1024 * 1024', source)

    def test_fixed_family_remains_consumed_when_original_builder_fails(self):
        guest, legacy = self.fixture_guest()
        with patch.object(legacy, 'prepared'), patch.object(legacy, 'require_prepared'), patch.object(legacy, 'run', side_effect=ValueError('PRIVATE_FIXTURE_NOT_FOR_LOGS')):
            result = guest.run(payload(), {})
        self.assertEqual(result['status'], 'FAIL'); self.assertNotIn('PRIVATE_FIXTURE', json.dumps(result))
        self.assertTrue((self.root / guest.FAMILY / '02-terminal/manifest.json').is_file())
        with self.assertRaisesRegex(RuntimeError, 'FamilyAlreadyUsed'): guest.run(payload('e' * 40), {})

    def test_retained_historical_p5_requires_exact_full_git_dictionary_and_fixed_hash(self):
        original = json.loads((controller.legacy.schema.REPO / 'docs/evidence/p5/build-3.json').read_bytes())
        p6_context.retained_original_build(copy.deepcopy(original), original)
        for key in ('sourceSHA', 'image', 'sourceArchiveSHA256', 'manifestSHA256', 'elapsedSeconds'):
            changed = copy.deepcopy(original); changed[key] = 'FORGED_PUBLIC_FIXTURE'
            with self.assertRaisesRegex(RuntimeError, 'ExactArchivedOriginal'):
                p6_context.retained_original_build(changed, original)
            with self.assertRaisesRegex(RuntimeError, 'ExactArchivedOriginal'):
                p6_context.retained_original_build(changed, changed)
        with self.assertRaisesRegex(RuntimeError, 'PatchedNativeBuildRequired_NoHistoricalImage'):
            web_security.deployable_build(original)

    def test_retained_mode_is_explicit_boolean_before_any_private_read(self):
        for bad in (None, 'true', 1, {}):
            with patch.object(p6_context.p4_recovery, 'reports', side_effect=AssertionError('private touched')):
                with self.assertRaisesRegex(RuntimeError, 'ExplicitRetainedOriginalBoolean'):
                    p6_context.read_evidence(retained_original=bad)

    def test_actual_default_evidence_reader_still_rejects_historical_image(self):
        original = json.loads((controller.legacy.schema.REPO / 'docs/evidence/p5/build-3.json').read_bytes())
        evidence = self.root / 'docs/evidence'; (evidence / 'p5').mkdir(parents=True)
        (evidence / 'p5-sdk-owner1').mkdir()
        rows = [{'case': name, 'passed': True, 'expectedStatus': status, 'actualStatus': status}
                for name, status in (('sdk-missing', 401), ('sdk-suffix', 401), ('sdk-valid', 200))]
        (evidence / 'p5-sdk-owner1/edge-summary.json').write_text(json.dumps({'status': 'PASS',
            'containment': {'status': 'PASS'}, 'activation': {'activationAttempts': 1, 'cases': rows}}))
        (evidence / 'p5-runtime-audit.json').write_text(json.dumps({'status': 'PASS', 'containment': {'status': 'PASS'}}))
        (evidence / 'p5/build-3.json').write_text(json.dumps(original))
        with patch.object(p6_context.schema, 'REPO', self.root), patch.object(p6_context, 'git_command', return_value=['git']), patch.object(p6_context.p4_recovery, 'reports', return_value={'revised_signoff': {'status': 'PASS', 'phaseComplete': True}}), patch.object(p6_context.p4_recovery, 'payload', side_effect=AssertionError('private payload touched')), patch.object(p6_context.subprocess, 'check_output', side_effect=AssertionError('unexpected Git/native operation')):
            with self.assertRaisesRegex(RuntimeError, 'PatchedNativeBuildRequired_NoHistoricalImage'):
                p6_context.read_evidence()

    def test_new_source_still_requires_current_versions_and_all_eleven_green_checks(self):
        guest, legacy = self.fixture_guest()
        data = payload(); data['hostedChecks']['check_runs'][0]['conclusion'] = 'failure'
        with self.assertRaisesRegex(RuntimeError, 'HostedChecksNotGreenForExactSource'): guest.run(data, {})
        self.assertEqual(list(self.root.iterdir()), [])
        versions = {'packages': {'node_modules/next': {'version': '16.4.3'}}}
        with self.assertRaisesRegex(RuntimeError, 'PatchedDependencyLockRequired'): legacy.security_versions(versions)

    def test_validated_context_uses_verified_p6_and_handoff_hash_without_reading_auth_values(self):
        parent = self.root / 'docs/evidence'
        (parent / 'p6/capture-owner3-full').mkdir(parents=True)
        (parent / 'p7/auth-rehearsal-03').mkdir(parents=True)
        passed = {'status': 'PASS', 'phaseComplete': True, 'stage': 'PUBLIC_FIXTURE'}
        (parent / 'p6/capture-owner3-full/01-full-result.json').write_text(json.dumps(passed))
        (parent / 'p7/auth-rehearsal-03/auth-result.json').write_text(json.dumps({'status': 'PASS', 'privateHandoffSHA256': 'f' * 64}))
        snapshot = {'sourceSHA': SHA, 'helperBlobs': {'public': 'fixture'}}
        stage = controller.legacy.staging
        with patch.object(controller.legacy.schema, 'REPO', self.root), patch.object(controller.legacy, 'git_command', return_value=['git']), patch.object(controller, 'source_snapshot', return_value=snapshot), patch.object(controller, 'prior_proofs') as proof, patch.object(stage.p6_context, 'read_evidence', return_value={'retainedOriginalPurpose': 'CONTAINMENT_ONLY_NOT_CURRENT_DEPLOYABLE_IMAGE'}) as reader, patch.object(stage.p6_resume, 'evidence_context', side_effect=lambda data: data), patch.object(stage.p6_restart_diagnosis, 'evidence_context', side_effect=lambda data: data):
            data = controller.validated_context(snapshot)
            self.assertEqual(data['p6Pass'], passed); self.assertEqual(data['sourceAuthHandoffSHA256'], 'f' * 64)
            proof.assert_called_once_with(self.root); reader.assert_called_once_with(retained_original=True)
        self.assertIn('CONTAINMENT_ONLY', data['retainedOriginalPurpose'])

    def test_validated_context_refuses_source_mismatch_before_private_context(self):
        with patch.object(controller, 'source_snapshot', return_value={'sourceSHA': 'b' * 40}), patch.object(controller.legacy.staging.p6_context, 'read_evidence', side_effect=AssertionError('private touched')):
            with self.assertRaisesRegex(RuntimeError, 'ContextSourceMismatch'):
                controller.validated_context({'sourceSHA': SHA})


if __name__ == '__main__': unittest.main()
