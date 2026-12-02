"""Same-head sealed image handoff, fake Git/files only; no native attestation."""
import copy
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import p8_images_current as controller
import p8_image_policy as policy
import test_p8_images_current as previous
import test_p8_webqa_config as config_fixture

SOURCE = 'a' * 40
ARCHIVE = b'PUBLIC_COMMITTED_ARCHIVE_FIXTURE_NOT_NATIVE'


def records():
    native = copy.deepcopy(config_fixture.native_proof())
    native.update(sourceSHA=SOURCE, sourceWrites=0, phaseComplete=False, nativeRetryAllowed=False,
        currentImageFamily=controller.GUEST_FAMILY,
        sourceImageJournal='/opt/ir35/.env.p8-webmock-images-' + SOURCE[:12], sourceClaimSHA256='c' * 64)
    for part in ('web', 'worker'): native[part]['sourceSHA'] = SOURCE
    archive_sha = hashlib.sha256(ARCHIVE).hexdigest()
    steps = {'preflight': {'stage': '01-preflight', 'manifestSHA256': '0' * 64,
        'result': {'status': 'PASS', 'archiveSHA256': archive_sha, 'archiveBytes': len(ARCHIVE)}}}
    anchors = {}
    for number, part, name, stage in ((1, 'web', 'web-build', '02-web-build'),
                                     (2, 'worker', 'worker-build', '03-worker-build'),
                                     (3, 'post', 'post-containment', '04-post-containment')):
        anchors[part] = str(number) * 64
        steps[name] = {'stage': stage, 'manifestSHA256': anchors[part], 'result': copy.deepcopy(native[part])}
    native.update(steps=steps, nativeImageAnchors=anchors)
    intent = {'sourceSHA': SOURCE, 'archiveSHA256': archive_sha,
        'hosted': policy.hosted_checks(previous.checks(), SOURCE), 'publicHostedInputSHA256': 'd' * 64,
        'guestFamily': controller.GUEST_FAMILY, 'oldSlotsReplayed': False, 'nativeRetryAllowed': False,
        'newOCIResources': 0, 'runtimeActivation': False}
    final = {'status': 'PASS', 'sourceSHA': SOURCE, 'runtimeDeployed': False,
             'phaseComplete': False, 'cutover': False, 'nativeRetryAllowed': False}
    return intent, native, final


class ImageHandoffTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack(); self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory(prefix='image-handoff-')))
        (self.root / 'docs/evidence/p8').mkdir(parents=True)
        for name in ('Popen', 'run', 'check_output', 'check_call', 'call'):
            self.stack.enter_context(patch.object(subprocess, name, side_effect=AssertionError('Native process forbidden')))
        for name in ('socket', 'create_connection', 'getaddrinfo'):
            self.stack.enter_context(patch.object(socket, name, side_effect=AssertionError('Network forbidden')))

    def proof(self, *, change=None, extra=False, seal=True):
        intent, native, final = records()
        if change: change(intent, native, final)
        journal = controller.Journal(self.root / 'docs/evidence/p8' / controller.SLOT)
        journal.put('intent.json', intent); journal.put('native-result.json', native)
        if extra: journal.put('extra.json', {'public': 'forged-artifact'})
        if seal: anchor = journal.seal(final)
        else: journal.put('result.json', final); anchor = 'f' * 64
        return journal, anchor, native

    def git(self, *, archive=ARCHIVE, bad_script=False):
        case = previous.CurrentImageTests(); case.root = self.root
        status = b''
        directory = self.root / 'docs/evidence/p8' / controller.SLOT
        if directory.exists():
            status = b''.join(('?? docs/evidence/p8/' + controller.SLOT + '/' + path.name + '\0').encode()
                              for path in sorted(directory.iterdir()))
        original = case.fake_checkout(status)
        def read(command, **options):
            if command[1] == 'archive': return archive
            body = original(command, **options)
            if bad_script and command[1] == 'hash-object':
                rows = body.decode().splitlines()
                rows[sorted(controller.SELF_FILES).index(controller.WINDOWS_OPERATORS[0])] = 'f' * 40
                return ('\n'.join(rows) + '\n').encode()
            return body
        return read

    def reject_before_private(self, anchor, *, read=None):
        original = controller.source_snapshot
        with patch.object(controller.legacy.schema, 'REPO', self.root), patch.object(controller.legacy, 'git_command', return_value=['git']), patch.object(controller, 'source_snapshot', side_effect=lambda repo, git, **options: original(repo, git, read=read or self.git(), **options)), patch.object(controller.legacy.staging.p6_context, 'read_evidence', side_effect=AssertionError('Private context touched')) as private:
            with self.assertRaises(Exception):
                controller.validated_context({'sourceSHA': SOURCE}, sealed_image_manifest=anchor)
            private.assert_not_called()

    def test_same_head_handoff_verifies_all_artifacts_and_returns_only_public_binding(self):
        journal, anchor, native = self.proof()
        snapshot = controller.source_snapshot(self.root, ['git'], sealed_image_manifest=anchor, read=self.git())
        self.assertEqual(snapshot['sourceSHA'], SOURCE)
        self.assertEqual(snapshot['imageBinding']['manifestSHA256'], anchor)
        self.assertEqual(snapshot['imageBinding']['archiveSHA256'], hashlib.sha256(ARCHIVE).hexdigest())
        self.assertEqual(snapshot['imageBinding']['nativeImageAnchors'], native['nativeImageAnchors'])
        self.assertEqual(snapshot['imageBinding']['nativeResultSHA256'], hashlib.sha256((journal.root / 'native-result.json').read_bytes()).hexdigest())
        self.assertNotIn('webQaImages', snapshot); self.assertNotIn('private', snapshot)

    def test_default_does_not_exempt_completed_image_journal_or_grant_another_attempt(self):
        journal, anchor, native = self.proof()
        with self.assertRaisesRegex(RuntimeError, 'UntrackedSourceOrUnapprovedEvidenceRefused'):
            controller.source_snapshot(self.root, ['git'], read=self.git())
        with self.assertRaisesRegex(RuntimeError, 'LocalFamilyAlreadyUsed_NoNewShaRetry'):
            controller.refuse_used(journal.root.parent)

    def test_wrong_full_source_is_rejected_before_private_context(self):
        journal, anchor, native = self.proof(change=lambda intent, native, final: intent.update(sourceSHA='b' * 40))
        self.reject_before_private(anchor)

    def test_forged_extra_even_in_its_manifest_is_rejected_before_private_context(self):
        journal, anchor, native = self.proof(extra=True)
        self.reject_before_private(anchor)

    def test_unsealed_journal_is_rejected_before_private_context(self):
        journal, anchor, native = self.proof(seal=False)
        self.reject_before_private(anchor)

    def test_wrong_family_is_rejected_before_private_context(self):
        journal, anchor, native = self.proof(change=lambda intent, native, final: intent.update(guestFamily='.env.p8-webmock-images-other01'))
        self.reject_before_private(anchor)

    def test_old_legacy_native_proof_cannot_be_relabelled_as_current(self):
        def change(intent, native, final):
            native['sourceSHA'] = controller.image_config.BUILD_SHA
        journal, anchor, native = self.proof(change=change)
        self.reject_before_private(anchor)

    def test_wrong_manifest_or_an_arbitrary_path_never_selects_other_evidence(self):
        journal, anchor, native = self.proof()
        for wrong in ('e' * 64, str(journal.root), '../native-webmock-images-01'):
            self.reject_before_private(wrong)

    def test_archive_must_be_recomputed_from_same_head_not_just_well_formed_sha(self):
        journal, anchor, native = self.proof()
        self.reject_before_private(anchor, read=self.git(archive=b'OTHER_PUBLIC_COMMIT_ARCHIVE'))

    def test_all_eleven_current_green_checks_are_required_inside_the_producer_intent(self):
        def change(intent, native, final): intent['hosted']['checks'][0]['conclusion'] = 'failure'
        journal, anchor, native = self.proof(change=change)
        self.reject_before_private(anchor)

    def test_patched_image_gate_is_not_waived_by_a_matching_public_manifest(self):
        def change(intent, native, final): native['web']['probe']['next'] = '16.4.3'
        journal, anchor, native = self.proof(change=change)
        self.reject_before_private(anchor)

    def test_boolean_source_write_count_is_not_an_integer_zero(self):
        def change(intent, native, final): native['sourceWrites'] = False
        journal, anchor, native = self.proof(change=change)
        self.reject_before_private(anchor)

    def test_private_store_anchors_must_equal_actual_producer_step_anchors(self):
        def change(intent, native, final): native['nativeImageAnchors']['post'] = 'f' * 64
        journal, anchor, native = self.proof(change=change)
        self.reject_before_private(anchor)

    def test_unsealed_artifact_tamper_is_not_accepted_after_a_good_public_handoff(self):
        journal, anchor, native = self.proof()
        (journal.root / 'native-result.json').write_bytes(b'{"status":"FORGED_PUBLIC_FIXTURE"}')
        self.reject_before_private(anchor)

    def test_overwrite_between_manifest_verification_and_parse_is_rejected_before_private(self):
        journal, anchor, native = self.proof()
        original = controller.verified_public_manifest
        def changed_after_check(directory, expected):
            value = original(directory, expected)
            native['sourceClaimSHA256'] = 'e' * 64  # Still well formed; bytes no longer match the seal.
            (directory / 'native-result.json').write_text(json.dumps(native))
            return value
        with patch.object(controller, 'verified_public_manifest', side_effect=changed_after_check):
            self.reject_before_private(anchor)

    def test_live_and_sealed_family_authorities_cannot_be_combined(self):
        journal, anchor, native = self.proof()
        with self.assertRaisesRegex(RuntimeError, 'OneLiveOrSealedCurrentImageAuthorityRequired'):
            controller.source_snapshot(self.root, ['git'], active_journal=journal,
                sealed_image_manifest=anchor, read=self.git())

    def test_hidden_operator_ts_blob_change_fails_even_with_empty_dirty_status(self):
        with self.assertRaisesRegex(RuntimeError, 'WorkingBlobDoesNotMatchHead'):
            controller.source_snapshot(self.root, ['git'], read=self.git(bad_script=True))
        self.assertEqual(set(controller.WINDOWS_OPERATORS), {
            'scripts/oracle-qa-browser-context.ts', 'scripts/oracle-qa-proxy.ts', 'scripts/oracle-qa-transport.ts',
            'scripts/oracle-staging-browser-write.ts', 'scripts/oracle-staging-browser-write-native.ts'})

    def test_validated_context_consumes_bound_public_proof_at_same_head_before_private_reads(self):
        journal, anchor, native = self.proof(); read = self.git()
        snapshot = controller.source_snapshot(self.root, ['git'], sealed_image_manifest=anchor, read=read)
        evidence = self.root / 'docs/evidence'
        (evidence / 'p6/capture-owner3-full').mkdir(parents=True)
        (evidence / 'p7/auth-rehearsal-03').mkdir(parents=True)
        (evidence / 'p6/capture-owner3-full/01-full-result.json').write_text(json.dumps({'status': 'PASS', 'phaseComplete': True}))
        (evidence / 'p7/auth-rehearsal-03/auth-result.json').write_text(json.dumps({'status': 'PASS', 'privateHandoffSHA256': 'a' * 64}))
        original = controller.source_snapshot; stage = controller.legacy.staging
        with patch.object(controller.legacy.schema, 'REPO', self.root), patch.object(controller.legacy, 'git_command', return_value=['git']), patch.object(controller, 'source_snapshot', side_effect=lambda repo, git, **options: original(repo, git, read=read, **options)), patch.object(controller, 'prior_proofs'), patch.object(stage.p6_context, 'read_evidence', return_value={'retainedOriginalPurpose': 'CONTAINMENT_ONLY_NOT_CURRENT_DEPLOYABLE_IMAGE'}) as private, patch.object(stage.p6_resume, 'evidence_context', side_effect=lambda value: value), patch.object(stage.p6_restart_diagnosis, 'evidence_context', side_effect=lambda value: value):
            data = controller.validated_context(snapshot, sealed_image_manifest=anchor)
        self.assertEqual(data['webQaImages'], native); private.assert_called_once_with(retained_original=True)


if __name__ == '__main__': unittest.main()
