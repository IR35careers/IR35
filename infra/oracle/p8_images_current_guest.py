"""One source-bound image allowance; reuse the unchanged guarded build body.

No native operation occurs on import. The fixed family claim is consumed even
on a crash/failure, regardless of a later commit SHA. Old proof is never copied.
"""
import base64
import json
import os
from pathlib import Path
import re

from immutable_artifacts import Store, digest
import p8_image_policy
import p8_images_guest as legacy

ROOT = Path('/opt/ir35')
FAMILY = '.env.p8-webmock-images-current01'
CLAIM_STAGE = '01-source-claim'


def binding(data):
    sha = data.get('sourceSHA')
    archive_sha = data.get('archiveSHA256')
    expected = {'family': FAMILY, 'sourceSHA': sha, 'archiveSHA256': archive_sha}
    if (type(sha) is not str or not re.fullmatch('[a-f0-9]{40}', sha)
            or type(archive_sha) is not str or not re.fullmatch('[a-f0-9]{64}', archive_sha)
            or data.get('currentImageAttempt') != expected):
        raise RuntimeError('ExactCurrentImageSourceArchiveAuthorityRequired')
    p8_image_policy.hosted_checks(data.get('hostedChecks'), sha)
    try:
        body = base64.b64decode(data['archive'], validate=True)
    except (KeyError, ValueError, TypeError):
        raise RuntimeError('ExactCurrentImageArchiveRequired') from None
    if not body or len(body) > 100_000_000 or digest(body) != archive_sha:
        raise RuntimeError('ExactCurrentImageArchiveHashRequired')
    return expected | {'proofRoot': str(ROOT / ('.env.p8-webmock-images-' + sha[:12])),
                       'oldSlotsReplayed': False, 'nativeRetryAllowed': False}


def verified_root(data, anchor):
    """The legacy opt-in accepts a sealed claim anchor, never an arbitrary path."""
    expected = binding(data)
    if type(anchor) is not str or not re.fullmatch('[a-f0-9]{64}', anchor):
        raise RuntimeError('SealedFixedCurrentImageClaimRequired')
    store = Store(ROOT / FAMILY, uid=1002)
    store.verify(CLAIM_STAGE, anchor)
    observed = json.loads((store.root / CLAIM_STAGE / 'intent.json').read_bytes())
    if observed != expected or {item.name for item in store.root.iterdir()} != {CLAIM_STAGE}:
        raise RuntimeError('ExactUnusedSourceBoundImageClaimRequired')
    return Path(expected['proofRoot'])


def run(data, runtime):
    expected = binding(data)
    family, proof = ROOT / FAMILY, Path(expected['proofRoot'])
    if family.exists() or family.is_symlink():
        raise RuntimeError('CurrentImageFamilyAlreadyUsed_NoNewShaRetry')
    if proof.exists() or proof.is_symlink():
        raise RuntimeError('SourceBoundImageJournalAlreadyExists_NoOverwrite')
    legacy.prepared(data); legacy.require_prepared(data)
    family.mkdir(mode=0o700); os.chown(family, 1002, 1002)
    store = Store(family, uid=1002)
    stage = store.stage(CLAIM_STAGE)
    store.put(stage, 'intent.json', json.dumps(expected, sort_keys=True).encode())
    anchor = store.seal(stage)
    result = {'status': 'FAIL', 'sourceSHA': data['sourceSHA'], 'runtimeDeployed': False,
              'phaseComplete': False, 'cutover': False, 'nativeRetryAllowed': False}
    try:
        # All original preflight, memory, image, deadlines and final containment
        # checks run in the legacy body, selecting only the verified new root.
        result = legacy.run(data, runtime, source_claim=anchor)
        if result.get('sourceSHA') != data['sourceSHA']:
            raise RuntimeError('CurrentImageResultSourceMismatch')
        if result.get('status') == 'PASS':
            result['nativeImageAnchors'] = {part: result['steps'][name]['manifestSHA256']
                for part, name in (('web', 'web-build'), ('worker', 'worker-build'), ('post', 'post-containment'))}
        result.update(sourceImageJournal=expected['proofRoot'], currentImageFamily=FAMILY,
                      sourceClaimSHA256=anchor, nativeRetryAllowed=False)
    except Exception as error:
        result = {'status': 'FAIL', 'sourceSHA': data['sourceSHA'], 'code': type(error).__name__,
                  'rawErrorWithheld': True, 'runtimeDeployed': False, 'phaseComplete': False,
                  'cutover': False, 'nativeRetryAllowed': False}
    finally:
        terminal = store.stage('02-terminal')
        store.put(terminal, 'result.json', json.dumps(result, sort_keys=True).encode())
        store.seal(terminal, previous=anchor)
    return result
