"""ONE fresh source-bound native image build; no activation or old-slot replay.

The legacy controller/clean-source policy remain unchanged. This opt-in permits
only non-importable operator scratch and one explicitly sealed public journal;
every tracked Oracle helper must still have its exact HEAD Git blob.
"""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

import p8_images as legacy
import p8_webqa_config as image_config
from p6_audit_log import Journal
from p8_lifecycle_owner23 import verified_public_manifest

SLOT = 'native-webmock-images-current01'
GUEST_FAMILY = '.env.p8-webmock-images-current01'
SEALED_OPERATOR_EVIDENCE = {
    'docs/evidence/p8/backup-lifecycle-owner-20261123-01':
        'd01c66458c1a96b46fcbff35d95bbccf1b4a9e9695adf615d79babbae0b1eee0',
}
PREREQUISITES = {
    'docs/evidence/p6/capture-owner3-full': '5b51ba02d4785d1ddd7dab874c8622a57c163f40adbc9bc26598633259325c24',
    'docs/evidence/p7/auth-rehearsal-03': '67a1051c0930d544a02d86706a0b02fb29bab59de910266a46f0020f5c219595',
    'docs/evidence/p7/storage-readonly-01': 'f0c38ace30f2dc3dc87e2704567014706afb51ed3be60e37b364e721477c3ffe',
    'docs/evidence/p8/disposable-upgrade025-01': '128bea3d6c66e67bdf1b6483503fccf079c6262951dd41654fa6fec2aaf8237d',
    'docs/evidence/p8/native-webmock-images-01': '834f7bc0c620e3030c0890db526ad57f0dd85fbc2ab0309078cdcd71f3933b53',
}
SELF_FILES = {'infra/oracle/p8_images_current.py', 'infra/oracle/p8_images_current_guest.py',
              'infra/oracle/p8_images_guest.py'}
WINDOWS_OPERATORS = ('scripts/oracle-qa-browser-context.ts', 'scripts/oracle-qa-proxy.ts',
    'scripts/oracle-qa-transport.ts', 'scripts/oracle-staging-browser-write.ts',
    'scripts/oracle-staging-browser-write-native.ts')
SELF_FILES = SELF_FILES | set(WINDOWS_OPERATORS)


def sealed_current_images(repo, sha, expected, archive):
    """Consume ONLY the actual fixed producer's public SHA-bound handoff.

    Integrity and shape here are not VM attestation: OwnedRuntime must still
    verify private Store anchors and actual pinned images before any mutation.
    """
    if (type(expected) is not str or not re.fullmatch('[a-f0-9]{64}', expected)
            or type(archive) is not bytes or not 0 < len(archive) <= 100_000_000):
        raise RuntimeError('ExactSealedCurrentImageHandoffRequired')
    directory = repo / 'docs/evidence/p8' / SLOT
    verified_public_manifest(directory, expected)
    if {path.name for path in directory.iterdir()} != {'manifest.json', 'intent.json', 'native-result.json', 'result.json'}:
        raise RuntimeError('ExactFixedCurrentImageArtifactSetRequired')
    manifest_body = (directory / 'manifest.json').read_bytes()
    if hashlib.sha256(manifest_body).hexdigest() != expected:
        raise RuntimeError('CurrentImageManifestChangedBeforeRead')
    entries = {row['name']: row['sha256'] for row in json.loads(manifest_body)['artifacts']}
    bodies = {name: (directory / name).read_bytes() for name in ('intent.json', 'native-result.json', 'result.json')}
    if any(hashlib.sha256(body).hexdigest() != entries.get(name) for name, body in bodies.items()):
        raise RuntimeError('CurrentImageArtifactChangedBeforeRead')
    intent = json.loads(bodies['intent.json'])
    final = json.loads(bodies['result.json'])
    native_body = bodies['native-result.json']
    native = json.loads(native_body)
    archive_sha = hashlib.sha256(archive).hexdigest()
    if (set(intent) != {'sourceSHA', 'archiveSHA256', 'hosted', 'publicHostedInputSHA256', 'guestFamily',
                        'oldSlotsReplayed', 'nativeRetryAllowed', 'newOCIResources', 'runtimeActivation'}
            or intent.get('sourceSHA') != sha or intent.get('archiveSHA256') != archive_sha
            or intent.get('guestFamily') != GUEST_FAMILY or intent.get('oldSlotsReplayed') is not False
            or intent.get('nativeRetryAllowed') is not False or intent.get('runtimeActivation') is not False
            or type(intent.get('newOCIResources')) is not int or intent['newOCIResources'] != 0
            or not re.fullmatch('[a-f0-9]{64}', intent.get('publicHostedInputSHA256', ''))):
        raise RuntimeError('ExactCurrentImageIntentSourceArchiveFamilyRequired')
    hosted = intent.get('hosted')
    if (type(hosted) is not dict or set(hosted) != {'status', 'sourceSHA', 'checks'}
            or hosted.get('sourceSHA') != sha or type(hosted.get('checks')) is not list):
        raise RuntimeError('ExactCurrentImageHostedProofRequired')
    normalized = legacy.hosted_checks({'check_runs': [dict(row, head_sha=sha) for row in hosted['checks']]}, sha)
    if normalized != hosted:
        raise RuntimeError('ExactCurrentImageHostedProofRequired')
    expected_final = {'status': 'PASS', 'sourceSHA': sha, 'runtimeDeployed': False,
                      'phaseComplete': False, 'cutover': False, 'nativeRetryAllowed': False}
    if (type(final) is not dict or set(final) != set(expected_final)
            or any(type(final[key]) is not type(value) or final[key] != value for key, value in expected_final.items())):
        raise RuntimeError('SuccessfulFixedCurrentImageProducerRequired')
    image_config.image_pair(native, expected_source_sha=sha)
    if (native.get('phaseComplete') is not False or type(native.get('sourceWrites')) is not int
            or native.get('sourceWrites') != 0
            or native.get('nativeRetryAllowed') is not False or native.get('currentImageFamily') != GUEST_FAMILY
            or native.get('sourceImageJournal') != '/opt/ir35/.env.p8-webmock-images-' + sha[:12]
            or not re.fullmatch('[a-f0-9]{64}', native.get('sourceClaimSHA256', ''))):
        raise RuntimeError('ExactCurrentNativeImageClaimRequired')
    steps = native.get('steps')
    expected_steps = {'preflight': '01-preflight', 'web-build': '02-web-build',
                      'worker-build': '03-worker-build', 'post-containment': '04-post-containment'}
    if type(steps) is not dict or set(steps) != set(expected_steps):
        raise RuntimeError('CompleteCurrentNativeImageStepsRequired')
    for name, stage in expected_steps.items():
        row = steps[name]
        if (type(row) is not dict or set(row) != {'stage', 'manifestSHA256', 'result'} or row['stage'] != stage
                or not re.fullmatch('[a-f0-9]{64}', row.get('manifestSHA256', ''))
                or row.get('result', {}).get('status') != 'PASS'):
            raise RuntimeError('ExactCurrentNativeImageStageAnchorRequired')
    before = steps['preflight']['result']
    if (before.get('archiveSHA256') != archive_sha or type(before.get('archiveBytes')) is not int
            or before.get('archiveBytes') != len(archive)):
        raise RuntimeError('CurrentNativeImageArchiveBindingRequired')
    anchors = {}
    for part, name in (('web', 'web-build'), ('worker', 'worker-build'), ('post', 'post-containment')):
        if steps[name]['result'] != native[part]:
            raise RuntimeError('CurrentNativeImageStepResultMismatch')
        anchors[part] = steps[name]['manifestSHA256']
    if native.get('nativeImageAnchors') != anchors:
        raise RuntimeError('CurrentNativeImageStoreAnchorsRequired')
    return native, {'manifestSHA256': expected, 'archiveSHA256': archive_sha,
        'nativeResultSHA256': hashlib.sha256(native_body).hexdigest(), 'nativeImageAnchors': anchors}


def refuse_used(parent):
    root = parent / SLOT
    if root.exists() or root.is_symlink():
        raise RuntimeError('CurrentImageLocalFamilyAlreadyUsed_NoNewShaRetry')
    return root


def parse_status(body):
    if type(body) is not bytes or len(body) > 2_000_000 or body and not body.endswith(b'\0'):
        raise RuntimeError('BoundedNulGitStatusRequired')
    result = []
    for row in body.split(b'\0')[:-1]:
        try: text = row.decode('utf-8')
        except UnicodeError: raise RuntimeError('GitStatusEncodingRefused') from None
        # No tracked change (including renames/index changes) is exempted.
        if not text.startswith('?? '):
            raise RuntimeError('DirtyTrackedSourceRefused')
        name = text[3:]
        if (not name or name.startswith('/') or '\\' in name or any(part in ('', '.', '..') for part in name.split('/'))
                or any(character in name for character in '\r\n\0')):
            raise RuntimeError('UnsafeUntrackedPathRefused')
        result.append(name)
    if len(set(result)) != len(result): raise RuntimeError('DuplicateGitStatusPathRefused')
    return result


def source_snapshot(repo, git, *, active_journal=None, sealed_image_manifest=None, read=subprocess.check_output):
    """Public metadata only: sourceSHA plus exact tracked helper Git blob IDs.

    active_journal is only THIS live exclusive image Journal, not a path/slot
    supplied by argv. Its in-memory hashes must verify before any exemption.
    sealed_image_manifest is ONLY the actual producer's completed fixed-slot
    return, consumed at the same HEAD; it never allows another image attempt.
    """
    branch = read(git + ['branch', '--show-current'], text=True).strip()
    sha = read(git + ['rev-parse', 'HEAD'], text=True).strip()
    if branch != 'codex/oracle-migration-p8' or not re.fullmatch('[a-f0-9]{40}', sha):
        raise RuntimeError('ExactCommittedCurrentP8Required')
    scratch = (repo / '.codex-tmp').resolve()
    for entry in sys.path:
        candidate = Path(entry or '.').resolve()
        if candidate == scratch or candidate.is_relative_to(scratch):
            raise RuntimeError('OperatorScratchMustNotBeImportable')
    untracked = parse_status(read(git + ['status', '--porcelain=v1', '--untracked-files=all', '-z']))
    evidence_names = set()
    image_binding = None
    if sealed_image_manifest is not None:
        if active_journal is not None: raise RuntimeError('OneLiveOrSealedCurrentImageAuthorityRequired')
        archive = read(git + ['archive', '--format=tar', sha])
        _, image_binding = sealed_current_images(repo, sha, sealed_image_manifest, archive)
        evidence_names.update('docs/evidence/p8/' + SLOT + '/' + name
                              for name in ('manifest.json', 'intent.json', 'native-result.json', 'result.json'))
    if active_journal is not None:
        if (not isinstance(active_journal, Journal)
                or active_journal.root != repo / 'docs/evidence/p8' / SLOT):
            raise RuntimeError('ExactOwnedInMemoryImageJournalRequired')
        active_journal.verify()
        evidence_names.update('docs/evidence/p8/' + SLOT + '/' + name for name in active_journal.hashes)
    for directory, anchor in SEALED_OPERATOR_EVIDENCE.items():
        if any(name.startswith(directory + '/') for name in untracked):
            verified_public_manifest(repo / directory, anchor)
            evidence_names.update(directory + '/' + item.name for item in (repo / directory).iterdir())
    for name in untracked:
        if not name.startswith('.codex-tmp/') and name not in evidence_names:
            raise RuntimeError('UntrackedSourceOrUnapprovedEvidenceRefused')
    tree = read(git + ['ls-tree', '-r', '-z', sha, '--', 'infra/oracle', *WINDOWS_OPERATORS])
    expected = {}
    for row in tree.split(b'\0'):
        if not row: continue
        try:
            header, name = row.decode('ascii').split('\t')
            mode, kind, blob = header.split(' ')
        except (ValueError, UnicodeError): raise RuntimeError('ExactOracleHelperTreeRequired') from None
        if (mode != '100644' or kind != 'blob' or not re.fullmatch('[a-f0-9]{40}', blob)
                or not (re.fullmatch('infra/oracle/[A-Za-z0-9_./-]+', name) or name in WINDOWS_OPERATORS)
                or '..' in name.split('/')):
            raise RuntimeError('ExactOracleHelperTreeRequired')
        expected[name] = blob
    if not SELF_FILES <= set(expected): raise RuntimeError('CurrentImageHelpersMustBeCommitted')
    names = sorted(expected)
    # Git's own path-specific clean filters account for the existing Windows
    # CRLF checkout; no source rewrite, index refresh or object write occurs.
    observed = read(git + ['hash-object', '--stdin-paths'],
                    input=''.join(json.dumps(name) + '\n' for name in names).encode()).decode('ascii').splitlines()
    if observed != [expected[name] for name in names]:
        raise RuntimeError('OracleHelperWorkingBlobDoesNotMatchHead')
    return {'sourceSHA': sha, 'helperBlobs': expected, **({'imageBinding': image_binding} if image_binding else {})}


def prior_proofs(repo):
    for directory, expected in PREREQUISITES.items():
        if legacy.verified_manifest(repo / directory) != expected:
            raise RuntimeError('ExactOriginalPublicImagePrerequisitesRequired')
        result = json.loads((repo / directory / 'result.json').read_bytes())
        if result.get('status') != 'PASS': raise RuntimeError('ActualPriorPhaseProofRequired')


def validated_context(snapshot, active_journal=None, sealed_image_manifest=None):
    """Private staging context for the verified public snapshot, never printed.

    Call source_snapshot first; this function repeats that proof immediately
    before reading retained private P4 state. The returned historical `build`
    is CONTAINMENT ONLY, not an attestation of any new deployable image.
    """
    # Same public P7/P4/P5/P6 gates as staging.context, after the stricter
    # source_snapshot opt-in. Never modify/call its legacy clean guard.
    stage = legacy.staging
    repo = legacy.schema.REPO
    if source_snapshot(repo, legacy.git_command(repo), active_journal=active_journal,
                       sealed_image_manifest=sealed_image_manifest) != snapshot:
        raise RuntimeError('CurrentImageContextSourceMismatch')
    native_images = None
    if sealed_image_manifest is not None:
        body = (repo / 'docs/evidence/p8' / SLOT / 'native-result.json').read_bytes()
        if hashlib.sha256(body).hexdigest() != snapshot['imageBinding']['nativeResultSHA256']:
            raise RuntimeError('CurrentImageHandoffChangedBeforeContext')
        native_images = json.loads(body)
    prior_proofs(repo)
    passed = json.loads((repo / 'docs/evidence/p6/capture-owner3-full/01-full-result.json').read_bytes())
    auth = json.loads((repo / 'docs/evidence/p7/auth-rehearsal-03/auth-result.json').read_bytes())
    handoff = auth.get('privateHandoffSHA256')
    if (passed.get('status') != 'PASS' or passed.get('phaseComplete') is not True
            or auth.get('status') != 'PASS' or type(handoff) is not str
            or not re.fullmatch('[a-f0-9]{64}', handoff)):
        raise RuntimeError('ExactFullP6AndSourceMappedP7ProofRequired')
    data = stage.p6_restart_diagnosis.evidence_context(
        stage.p6_resume.evidence_context(stage.p6_context.read_evidence(retained_original=True)))
    return data | {'p6Pass': passed, 'sourceAuthHandoffSHA256': handoff,
                   **({'webQaImages': native_images} if native_images is not None else {})}


def program(data):
    code = legacy.p6_capture_repair.bundle()
    for name in ('web_build_guest', 'p8_image_policy', 'p8_images_guest', 'p8_images_current_guest'):
        code += 'module=types.ModuleType(' + repr(name) + ');sys.modules[' + repr(name) + ']=module\nexec(' + repr(
            (legacy.schema.REPO / 'infra/oracle' / (name + '.py')).read_text()) + ',module.__dict__)\n'
    code += "p8_current_images_result=sys.modules['p8_images_current_guest'].run(" + repr(data) + ',runtime)\nprint(json.dumps(p8_current_images_result))\n'
    compile(code, '<p8-current-source-native-images>', 'exec')
    return code


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--build-current-staging-only', action='store_true', required=True)
    parser.add_argument('--hosted-checks-stdin', action='store_true', required=True)
    parser.parse_args(argv)
    repo = legacy.schema.REPO
    root = refuse_used(repo / 'docs/evidence/p8')  # BEFORE any private/native operation.
    git = legacy.git_command(repo)
    snapshot = source_snapshot(repo, git)
    sha = snapshot['sourceSHA']
    checked, input_sha = legacy.public_hosted_input(sys.stdin.buffer, sha)
    prior_proofs(repo)
    body = subprocess.check_output(git + ['archive', '--format=tar', sha])
    if not body or len(body) > 100_000_000: raise RuntimeError('SourceArchiveLimit')
    archive_sha = hashlib.sha256(body).hexdigest()
    journal = Journal(root)  # Fixed local family consumes once, across ALL SHAs.
    journal.put('intent.json', {'sourceSHA': sha, 'archiveSHA256': archive_sha,
        'hosted': checked, 'publicHostedInputSHA256': input_sha,
        'guestFamily': GUEST_FAMILY, 'oldSlotsReplayed': False, 'nativeRetryAllowed': False,
        'newOCIResources': 0, 'runtimeActivation': False})
    result = {'status': 'FAIL', 'sourceSHA': sha, 'runtimeDeployed': False,
              'phaseComplete': False, 'cutover': False, 'nativeRetryAllowed': False}
    try:
        data = validated_context(snapshot, journal)
        data.update(sourceSHA=sha, archive=base64.b64encode(body).decode(), archiveSHA256=archive_sha,
            hostedChecks={'check_runs': [dict(row, head_sha=sha) for row in checked['checks']]},
            currentImageAttempt={'family': GUEST_FAMILY, 'sourceSHA': sha, 'archiveSHA256': archive_sha})
        code = program(data)
        if source_snapshot(repo, git, active_journal=journal) != snapshot:
            raise RuntimeError('CurrentImageSourceChangedBeforeNativeCall')
        observed = legacy.schema.run_guest(code, timeout=3000)
        journal.put('native-result.json', observed)
        if observed.get('sourceSHA') != sha: raise RuntimeError('NativeImageSourceResultMismatch')
        result.update(status=observed['status'])
    except Exception as error:
        result['code'] = type(error).__name__
    finally:
        result['manifestSHA256'] = journal.seal(result)
    print(json.dumps(result))
    if result['status'] != 'PASS': raise SystemExit(1)


if __name__ == '__main__':
    try: main()
    except SystemExit: raise
    except Exception as error:
        code = str(error) if type(error) is RuntimeError and re.fullmatch('[A-Za-z][A-Za-z0-9_]{0,110}', str(error)) else type(error).__name__
        print(json.dumps({'status': 'STOP', 'code': code, 'rawErrorWithheld': True})); raise SystemExit(1)
