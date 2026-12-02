"""Read-only public image/source and full guest-attestation contract fakes."""
import copy
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import p8_webqa_operator as operator
import test_p8_webqa_operator as fixtures


def handoff(repo):
    """Explicit synthetic producer output; never native or actual image proof."""
    source = fixtures.SOURCE
    native = {'status': 'PASS', 'sourceSHA': source, 'runtimeDeployed': False,
        'newOCIResources': 0, 'newSecrets': 0, 'cutover': False,
        'nativeImageAnchors': fixtures.image_anchors(), 'post': {'status': 'PASS',
            'originalContainersUnchanged': True, 'fullContainment': {'status': 'PASS'}}}
    for name in ('web', 'worker'):
        native[name] = {'status': 'PASS', 'architecture': 'linux/arm64', 'sourceSHA': source,
            'nonroot': True, 'runtimeDeployed': False, 'networkNoneProbe': True,
            'image': 'sha256:' + ('4' if name == 'web' else '5') * 64,
            'probe': {'next': '16.4.6', 'react': '19.2.9', 'react-dom': '19.2.9', 'sharp': '0.35.5'}
                if name == 'web' else {'exports': ['runWebMockWorker', 'setupWebMockQueue', 'webMockOwnerOptions'],
                    'versions': {'playwright-core': '1.61.0', 'pg-boss': '12.38.0'}, 'importOnly': True}}
    values = {'intent.json': {'sourceSHA': source, 'guestFamily': '.env.p8-webmock-images-current01',
                'oldSlotsReplayed': False, 'runtimeActivation': False}, 'native-result.json': native,
        'result.json': {'status': 'PASS', 'sourceSHA': source, 'runtimeDeployed': False,
            'phaseComplete': False, 'cutover': False, 'nativeRetryAllowed': False}}
    root = Path(repo) / operator.IMAGE_FAMILY; root.mkdir(parents=True)
    artifacts = []
    for name, value in values.items():
        body = operator._canonical(value); (root / name).write_bytes(body)
        artifacts.append({'name': name, 'sha256': hashlib.sha256(body).hexdigest()})
    body = operator._canonical({'version': 1, 'artifacts': artifacts})
    (root / 'manifest.json').write_bytes(body)
    return root, hashlib.sha256(body).hexdigest()


def git_read(status=b''):
    def read(args):
        if args == ['branch', '--show-current']: return b'codex/oracle-migration-p8\n'
        if args == ['rev-parse', 'HEAD']: return fixtures.SOURCE.encode() + b'\n'
        if args == ['status', '--porcelain=v1', '--untracked-files=all', '-z']: return status
        raise AssertionError('FIXED_READ_ONLY_GIT_ONLY')
    return read


class OperatorContractTests(unittest.TestCase):
    def test_every_native_attestation_detail_is_validated_not_dropped(self):
        value = fixtures.attestation()
        args = (fixtures.SOURCE, fixtures.SLOT, fixtures.receipt(), 'd' * 64, fixtures.image_anchors())
        self.assertEqual(operator.final_attestation(value, *args), value)
        mutations = [
            ('beforeContainment', lambda row: row.update(authHashParity=False)),
            ('afterContainment', lambda row: row.update(hbaActualLoginChecks=111)),
            ('sdkGate', lambda row: row.update(validStatus=401)),
            ('lifecycle', lambda row: row['jobs'][0].update(status='ready')),
            ('restart', lambda row: row.update(realtimeReconnected=False)),
            ('baselineAnchor', lambda row: row.update(sha256='c' * 64)),
            ('fixtureAnchor', lambda row: row.update(sha256='c' * 64)),
            ('nativeImageAnchors', lambda row: row.update(web='c' * 64)),
        ]
        for key, mutate in mutations:
            changed = copy.deepcopy(value); mutate(changed[key])
            with self.subTest(field=key), self.assertRaises(operator.QaError):
                operator.final_attestation(changed, *args)
        changed = copy.deepcopy(value); changed['browserCompletionSHA256'] = 'c' * 64
        with self.assertRaises(operator.QaError): operator.final_attestation(changed, *args)

    def test_public_image_handoff_has_exact_four_files_and_hashes_at_same_head(self):
        with tempfile.TemporaryDirectory() as repo:
            root, expected = handoff(repo)
            proof = operator.public_image_handoff(Path(repo), fixtures.SOURCE, expected)
            self.assertEqual(proof['nativeImageAnchors'], fixtures.image_anchors())
            for action in ('extra', 'changed', 'wrong-head', 'wrong-manifest'):
                with self.subTest(action=action):
                    if action == 'extra': (root / 'extra.json').write_bytes(b'{}')
                    if action == 'changed': (root / 'intent.json').write_bytes(b'{}')
                    with self.assertRaises(operator.QaError):
                        operator.public_image_handoff(Path(repo), 'b' * 40 if action == 'wrong-head' else fixtures.SOURCE,
                            'b' * 64 if action == 'wrong-manifest' else expected)
                    if action == 'extra': (root / 'extra.json').unlink()

    def test_only_exact_hashed_image_files_and_nonimportable_scratch_are_exempted(self):
        with tempfile.TemporaryDirectory() as repo:
            root, expected = handoff(repo)
            names = ['.codex-tmp/public-package/cache.json'] + [operator.IMAGE_FAMILY + '/' + name for name in operator.IMAGE_FILES]
            status = b''.join(('?? ' + name).encode() + b'\0' for name in names)
            self.assertEqual(operator.source_identity(expected, _read=git_read(status), _repo=Path(repo)), fixtures.SOURCE)
            for name in ('infra/oracle/new_helper.py', 'docs/evidence/p8/arbitrary/result.json', operator.IMAGE_FAMILY + '/extra.json'):
                with self.subTest(name=name), self.assertRaises(operator.QaError):
                    operator.source_identity(expected, _read=git_read(status + ('?? ' + name).encode() + b'\0'), _repo=Path(repo))
            for status in (b' M infra/oracle/p8_webqa_operator.py\0', b'M  .codex-tmp/file.py\0', b'?? ../outside\0'):
                with self.subTest(status=status), self.assertRaises(operator.QaError):
                    operator.source_identity(expected, _read=git_read(status), _repo=Path(repo))
            with patch.object(sys, 'path', list(sys.path) + [str(Path(repo) / '.codex-tmp')]):
                with self.assertRaisesRegex(operator.QaError, 'ScratchMustNotBeImportable'):
                    operator.source_identity(expected, _read=git_read(), _repo=Path(repo))

    def test_final_qa_exemption_requires_actual_held_journal_and_exact_artifact_set(self):
        with tempfile.TemporaryDirectory() as repo:
            root, expected = handoff(repo)
            qa = Path(repo) / 'docs/evidence/p8/writable-qa-current01'
            journal = operator.PublicJournal(qa, _lease=fixtures.NoopLease)
            journal.put('intent.json', {'status': 'PASS'})
            status = b'?? docs/evidence/p8/writable-qa-current01/intent.json\0'
            self.assertEqual(operator.source_identity(expected, journal=journal, _read=git_read(status), _repo=Path(repo)), fixtures.SOURCE)
            with self.assertRaises(operator.QaError):
                operator.source_identity(expected, _read=git_read(status), _repo=Path(repo))
            (qa / 'unowned.json').write_bytes(b'{}')
            with self.assertRaisesRegex(operator.QaError, 'UnexpectedOwnedEvidenceArtifact'): journal.verify()
            with self.assertRaises(operator.QaError):
                operator.source_identity(expected, journal=journal, _read=git_read(status), _repo=Path(repo))
            journal.close()


if __name__ == '__main__':
    unittest.main()
