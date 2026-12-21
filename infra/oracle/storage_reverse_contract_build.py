"""Pinned CI-only MinIO build recipe and two-object Storage diagnostic plan.

Import and default planning are inert. The explicit --ci-build operator below
can launch Docker only after public Linux/ARM64 GitHub CI guards. There is no
secret input or cloud adapter. A build/version PASS is not a Storage fixture
or rollback PASS.
Public source metadata was read on 3 December and compiler pins reverified on
15 December 2026 after Go1.27.5 security fixes. The fixed source needs
actual compatibility testing with the newer, supported pinned Go compiler.
"""
import hashlib
import json


MINIO_RELEASE = 'RELEASE.2025-10-15T17-29-55Z'
MINIO_COMMIT = '9e49d5e7a648f00e26f2246f4dc28e6b07f8c84a'
MINIO_ARCHIVE_SHA256 = '45521908307306e925c98d629e1c17d78c8b72b6ee242b1bfb1409f7d8ee5841'
MINIO_GO_MOD_SHA256 = '673f06144e90bc045f0a20050d2874c52e551be5bfbd70dff6e76b66da0db702'
MINIO_GO_SUM_SHA256 = '86e062349c7abdce0465561bb409d410a95b00b0969ba05d5fb5f2e3550a5cd4'
GO_VERSION = '1.27.5'
GO_INDEX_DIGEST = 'sha256:d4287285014a0f2664e06158c254c19ac707abbdc2120e66cf6a5b6b6d29ed8f'
GO_ARM_DIGEST = 'sha256:577fa27958e99c751f628805f89d2b2082411d9a451ee3a4624dfa0972bcd1b8'
GO_CONFIG_DIGEST = 'sha256:85748d6371188f0d940e4ed13d55acf79f4cc80b64c5a58cd0ad2aa316140258'
GO_IMAGE = 'docker.io/library/golang:1.27.5-bookworm@' + GO_ARM_DIGEST
STORAGE_COMMIT = 'db42280506a07a165376219b2d6ac7bc92ccdfcc'
STORAGE_IMAGE = 'supabase/storage-api:v1.80.2@sha256:5e290c10a57893024dea5b41764e2fd81d02b379e5853bdd1da11e74bd58783e'
AUTH_SCHEMA_SHA256 = '128ec1e7013202c44631e20c9ec6dd86a0a735f177458f4cb52a562c39f26c3e'
ARCHIVE_URL = 'https://codeload.github.com/minio/minio/tar.gz/' + MINIO_COMMIT
AUTH_SCHEMA_URL = ('https://raw.githubusercontent.com/supabase/storage/' + STORAGE_COMMIT
                   + '/src/test/db/01-auth-schema.sql')


def minio_dockerfile():
    """Return exact public Dockerfile bytes; NEVER builds or writes them.

    Do not use upstream Dockerfile's floating minio/minio:latest base. This
    builds the unchanged patched source and keeps its module files frozen.
    BuildKit remote ADD verifies the observed archive checksum BEFORE extract.
    The final scratch image contains only the static binary and its license.
    """
    flags = ('-s -w -X github.com/minio/minio/cmd.Version=2025-10-15T17:29:55Z '
             '-X github.com/minio/minio/cmd.ReleaseTag=' + MINIO_RELEASE
             + ' -X github.com/minio/minio/cmd.CommitID=' + MINIO_COMMIT
             + ' -X github.com/minio/minio/cmd.ShortCommitID=' + MINIO_COMMIT[:12]
             + ' -X github.com/minio/minio/cmd.CopyrightYear=2025')
    return (f'''FROM --platform=linux/arm64 {GO_IMAGE} AS build
WORKDIR /src
ENV GOTOOLCHAIN=local CGO_ENABLED=0 GOOS=linux GOARCH=arm64 GOMAXPROCS=2
ENV GOFLAGS=-mod=readonly GOSUMDB=sum.golang.org GOPROXY=https://proxy.golang.org
ENV GIT_TERMINAL_PROMPT=0 GIT_ALLOW_PROTOCOL=https
ADD --checksum=sha256:{MINIO_ARCHIVE_SHA256} {ARCHIVE_URL} /tmp/minio-source.tar.gz
RUN set -eu; tar -xzf /tmp/minio-source.tar.gz --strip-components=1 -C /src; \\
    printf '%s  %s\\n' '{MINIO_GO_MOD_SHA256}' go.mod '{MINIO_GO_SUM_SHA256}' go.sum | sha256sum -c -; \\
    test "$(go env GOVERSION)" = go{GO_VERSION}; \\
    go mod download; go mod verify; \\
    go build -p 2 -trimpath -buildvcs=false -ldflags='{flags}' -o /out/minio .; \\
    printf '%s  %s\\n' '{MINIO_GO_MOD_SHA256}' go.mod '{MINIO_GO_SUM_SHA256}' go.sum | sha256sum -c -
FROM scratch
LABEL org.opencontainers.image.source="https://github.com/minio/minio"
LABEL org.opencontainers.image.revision="{MINIO_COMMIT}"
LABEL org.opencontainers.image.licenses="AGPL-3.0-only"
COPY --from=build /out/minio /minio
COPY --from=build /src/LICENSE /LICENSE
USER 65532:65532
WORKDIR /data
ENV MINIO_BROWSER=off MINIO_UPDATE=off
ENTRYPOINT ["/minio"]
CMD ["server", "--address", ":9000", "/data"]
''').encode('ascii')


def dependency_record():
    """Observed public dependency facts, never runtime/build success evidence."""
    return {'status': 'PUBLIC_DEPENDENCIES_PINNED_BUILD_UNEXECUTED',
            'runtimeProven': False, 'buildPerformed': False, 'phaseComplete': False,
            'managedCloudRollbackProven': False,
            'minio': {'release': MINIO_RELEASE, 'commit': MINIO_COMMIT,
                      'archive': {'url': ARCHIVE_URL, 'bytes': 24_232_282, 'sha256': MINIO_ARCHIVE_SHA256},
                      'goMod': {'bytes': 12_539, 'sha256': MINIO_GO_MOD_SHA256},
                      'goSum': {'bytes': 81_711, 'sha256': MINIO_GO_SUM_SHA256},
                      'declaredGo': '1.24.0', 'declaredToolchain': 'go1.24.8'},
            'compiler': {'image': GO_IMAGE, 'indexDigest': GO_INDEX_DIGEST,
                         'platformDigest': GO_ARM_DIGEST, 'configDigest': GO_CONFIG_DIGEST,
                         'platform': 'linux/arm64', 'version': GO_VERSION,
                         'compatibilityBuildProven': False},
            'supersededCompiler': {'version': '1.27.4',
                                   'platformDigest': 'sha256:7693863f32db8deefca58946315bb63cd8845a48310ddbadff158ece70996eee',
                                   'reason': 'GO_1_27_5_SECURITY_PATCH',
                                   'source': 'https://go.dev/doc/devel/release#go1.27.5'},
            'storage': {'image': STORAGE_IMAGE, 'commit': STORAGE_COMMIT,
                        'authSchema': {'url': AUTH_SCHEMA_URL, 'bytes': 3439, 'sha256': AUTH_SCHEMA_SHA256}},
            'dockerfileSHA256': hashlib.sha256(minio_dockerfile()).hexdigest(),
            'publicSources': ['https://api.github.com/repos/minio/minio/git/ref/tags/' + MINIO_RELEASE,
                              'https://go.dev/dl/?mode=json',
                              'https://hub.docker.com/v2/repositories/library/golang/tags/' + GO_VERSION + '-bookworm',
                              'https://registry-1.docker.io/v2/library/golang/manifests/' + GO_ARM_DIGEST]}


def fixture_plan():
    """Fixed, bounded integration instructions; not a generic I/O controller.

    A future actual CI collector must run these operations and retain their
    real observations. This plan must not be accepted as those observations.
    No copied customer data, production endpoints or original worker are used.
    """
    return {'status': 'CI_FIXTURE_PLAN_ONLY', 'runtimeExecutable': False,
            'runtimeProven': False, 'managedCloudRollbackProven': False, 'phaseComplete': False,
            'platform': 'linux/arm64', 'storageImage': STORAGE_IMAGE,
            'minioBuildDockerfileSHA256': hashlib.sha256(minio_dockerfile()).hexdigest(),
            'buildArgv': ['docker', 'build', '--platform', 'linux/arm64', '--pull=false',
                          '--tag', 'ir35-storage-contract-minio:ci', '-'],
            'isolation': {'ciOnly': True, 'freshOwnedPg17': True, 'internalNetwork': True,
                          'publishedPorts': [], 'noCloudTargets': True, 'imagePublication': False,
                          'namesPrefix': 'ir35-ci-storage-contract-', 'cleanupOnlyAttestedOwnedIDs': True},
            'setup': [
                'Verify actual Linux/ARM64 image IDs and PG17 server version before fixture writes.',
                'Create two owned empty databases; start pinned Storage single-tenant migrations with DB_INSTALL_ROLES=true and DB_ALLOW_MIGRATION_REFRESH=false.',
                'Apply ONLY the exact hash-verified official Auth schema to each fresh database; never load customer or generic vendor dummy rows.',
                'Start owned MinIO from the locally built immutable image ID on an INTERNAL-only network, no published ports.',
                'Create one synthetic backing bucket through signed S3 API; use RAM-only synthetic credentials and JWTs, never print them.',
                'Start target Storage with S3 backend and source Storage with FileBackend. Disable lifecycle, image transforms, external telemetry, webhook and queue workers.',
            ],
            'environmentNames': ['SERVER_HOST', 'SERVER_PORT', 'MULTI_TENANT', 'TENANT_ID',
                                 'AUTH_JWT_SECRET', 'AUTH_JWT_ALGORITHM', 'DATABASE_URL',
                                 'DB_INSTALL_ROLES', 'DB_ALLOW_MIGRATION_REFRESH',
                                 'STORAGE_BACKEND', 'STORAGE_FILE_BACKEND_PATH',
                                 'STORAGE_S3_ENDPOINT', 'STORAGE_S3_FORCE_PATH_STYLE',
                                 'STORAGE_S3_REGION', 'STORAGE_S3_BUCKET',
                                 'AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY',
                                 'PG_QUEUE_ENABLE', 'PG_QUEUE_WORKERS_ENABLE',
                                 'STORAGE_LIFECYCLE_ENABLED', 'IMAGE_TRANSFORMATION_ENABLED',
                                 'TUS_USE_FILE_VERSION_SEPARATOR', 'TRACING_ENABLED'],
            'objects': ['unchanged.txt', 'replaced.txt'], 'bucket': 'ir35-contract',
            'steps': [
                {'operation': 'baseline-api', 'method': 'POST', 'path': '/bucket',
                 'body': {'id': 'ir35-contract', 'name': 'ir35-contract', 'public': False}},
                {'operation': 'baseline-uploads', 'method': 'POST',
                 'paths': ['/object/ir35-contract/unchanged.txt', '/object/ir35-contract/replaced.txt'],
                 'bodyKind': 'two tiny public synthetic byte strings'},
                {'operation': 'baseline-clone',
                 'proof': 'Copy exact target Storage rows and API-downloaded bytes into owned FileBackend source at its exact versioned locators; require row fingerprints and two API SHA256 positives.'},
                {'operation': 'source-replace', 'method': 'PUT', 'path': '/object/ir35-contract/replaced.txt',
                 'bodyKind': 'different tiny public synthetic bytes'},
                {'operation': 'target-replace', 'method': 'PUT', 'path': '/object/ir35-contract/replaced.txt',
                 'bodyKind': 'the exact source-replacement bytes; capture actual API-generated destination version'},
                {'operation': 'sql-replay',
                 'proof': 'In an owned-target transaction delete/reinsert ONLY replaced.txt using every actual non-generated column from pg_attribute and the exact source row in RAM. Keep all generated values, triggers, policies and hashes unchanged; compare the complete final row, including id/version/timestamps/metadata.'},
                {'operation': 'unchanged-positive', 'method': 'GET',
                 'path': '/object/authenticated/ir35-contract/unchanged.txt', 'requiredStatus': 200,
                 'proof': 'Actual API bytes and SHA256 equal baseline.'},
                {'operation': 'replacement-exactness', 'method': 'GET',
                 'path': '/object/authenticated/ir35-contract/replaced.txt',
                 'proof': 'Require exact source-row equality AND actual source-byte SHA256. A missing physical version is ROLLBACK_FAIL, not an accepted rollback result.'},
            ],
            'terminalRule': {'locatorGap': 'ROLLBACK_FAIL', 'unexpectedResult': 'STOP_REVIEW',
                             'diagnosticTestMaySucceed': True, 'rollbackMayBeCalledPass': False,
                             'managedProviderProven': False},
            'remainingImplementation': ['Actual owned CI Docker/API/SQL collector and cleanup',
                                        'Actual Go compiler/source compatibility build',
                                        'Actual MinIO physical-key and deletion-event observations',
                                        'Current managed-provider capability validation']}


class BuildError(RuntimeError):
    """Fixed metadata-only errors. Never native stdout/stderr/argv values."""


class CiBuild:
    """One owned build/version observation on a public GitHub ARM64 runner.

    Construction and execution are EXPLICIT native operations, not import side
    effects. There is no Oracle/VM/cloud mode, credential input or publication.
    New tests replace processes; they are not evidence that this build ran.
    """
    LABEL = 'com.ir35.ci-storage-minio-build'
    SOURCE_LABEL = 'com.ir35.ci-storage-minio-dockerfile'
    IMAGE_FORMAT = ('{"id":{{json .Id}},"architecture":{{json .Architecture}},"os":{{json .Os}},'
                    '"user":{{json .Config.User}},"owner":{{json (index .Config.Labels "com.ir35.ci-storage-minio-build")}},'
                    '"source":{{json (index .Config.Labels "com.ir35.ci-storage-minio-dockerfile")}},'
                    '"revision":{{json (index .Config.Labels "org.opencontainers.image.revision")}}}')
    CONTAINER_FORMAT = ('{"id":{{json .Id}},"name":{{json .Name}},"image":{{json .Image}},'
                        '"owner":{{json (index .Config.Labels "com.ir35.ci-storage-minio-build")}},'
                        '"network":{{json .HostConfig.NetworkMode}},"ports":{{json .HostConfig.PortBindings}},'
                        '"privileged":{{json .HostConfig.Privileged}},"user":{{json .Config.User}},'
                        '"readonly":{{json .HostConfig.ReadonlyRootfs}},"memory":{{json .HostConfig.Memory}},'
                        '"pids":{{json .HostConfig.PidsLimit}},"logging":{{json .HostConfig.LogConfig.Type}},'
                        '"networks":{{json .NetworkSettings.Networks}},"command":{{json .Config.Cmd}},'
                        '"entrypoint":{{json .Config.Entrypoint}},'
                        '"caps":{{json .HostConfig.CapDrop}},"security":{{json .HostConfig.SecurityOpt}},'
                        '"mounts":{{json .Mounts}},"restart":{{json .HostConfig.RestartPolicy.Name}},'
                        '"status":{{json .State.Status}},"exitCode":{{json .State.ExitCode}}}')

    def __init__(self):
        import os
        import platform
        import re
        import stat
        import sys
        import time
        if (os.name != 'posix' or sys.platform != 'linux' or platform.machine() not in ('aarch64', 'arm64')
                or os.environ.get('CI') != 'true' or os.environ.get('GITHUB_ACTIONS') != 'true'
                or os.environ.get('GITHUB_REPOSITORY') != 'IR35careers/IR35'
                or not re.fullmatch('[0-9a-f]{40}', os.environ.get('GITHUB_SHA', ''))):
            raise BuildError('ExplicitPublicGithubArm64CiRequired')
        import uuid
        from pathlib import Path
        temporary = Path(os.environ.get('RUNNER_TEMP', ''))
        if (not temporary.is_absolute() or temporary.resolve() != temporary or temporary.is_symlink()
                or not temporary.is_dir()):
            raise BuildError('PhysicalGithubRunnerTemporaryDirectoryRequired')
        self.identity = 'ir35-ci-storage-contract-' + uuid.uuid4().hex[:16]
        self.root = temporary / self.identity
        self.root.mkdir(mode=0o700)
        self.uid = os.geteuid()
        self.root_identity = self.root.stat().st_ino
        for path in (self.root / 'client-home', self.root / 'client-home' / 'docker'):
            path.mkdir(mode=0o700)
            if stat.S_IMODE(path.stat().st_mode) != 0o700 or path.stat().st_uid != self.uid:
                raise BuildError('EmptyDockerHomeCustodyRequired')
        self.environment = {'PATH': '/usr/bin:/bin:/usr/sbin:/sbin', 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8',
                            'HOME': str(self.root / 'client-home'), 'DOCKER_CONFIG': str(self.root / 'client-home' / 'docker'),
                            'DOCKER_BUILDKIT': '1'}
        self.tag, self.name = self.identity + ':ci', self.identity + '-version'
        self.recipe = minio_dockerfile()
        self.recipe_sha = hashlib.sha256(self.recipe).hexdigest()
        self.records, self.steps = {}, 0
        self.image, self.container, self.observed_image_id = None, None, None
        self.build_started, self.create_started = False, False
        self.started = time.monotonic()
        self.deadline, self.cleanup_deadline = self.started + 570, self.started + 600
        self.put('intent.json', {'status': 'INTENT', 'githubSHA': os.environ['GITHUB_SHA'],
                                 'dockerfileSHA256': self.recipe_sha, 'nativeOracle': False,
                                 'managedCloudRollbackProven': False, 'phaseComplete': False})

    def custody(self):
        import os
        import stat
        value = self.root.lstat()
        if (not stat.S_ISDIR(value.st_mode) or value.st_uid != self.uid
                or stat.S_IMODE(value.st_mode) != 0o700 or value.st_ino != self.root_identity):
            raise BuildError('OwnedJournalDirectoryCustodyMismatch')
        for name, expected in self.records.items():
            path = self.root / name
            value = path.lstat()
            if (not stat.S_ISREG(value.st_mode) or value.st_uid != self.uid or value.st_nlink != 1
                    or stat.S_IMODE(value.st_mode) != 0o600
                    or hashlib.sha256(path.read_bytes()).hexdigest() != expected):
                raise BuildError('WriteOnceJournalChanged')
        config = self.root / 'client-home' / 'docker'
        for path in (config.parent, config):
            value = path.lstat()
            if not stat.S_ISDIR(value.st_mode) or value.st_uid != os.geteuid() or stat.S_IMODE(value.st_mode) != 0o700:
                raise BuildError('OwnedDockerHomeCustodyMismatch')

    def put(self, name, value):
        import os
        import re
        if not re.fullmatch('[a-z0-9][a-z0-9.-]{0,64}', name):
            raise BuildError('FixedJournalNameRequired')
        self.custody()
        body = (json.dumps(value, sort_keys=True, separators=(',', ':')) + '\n').encode()
        descriptor = os.open(self.root / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(body); stream.flush(); os.fsync(stream.fileno())
        self.records[name] = hashlib.sha256(body).hexdigest()
        self.public_log(name, value)

    @staticmethod
    def public_log(name, value):
        # Callers pass ONLY the fixed metadata records sealed by put(): native
        # streams/SQL/env/dump bytes are never inserted into these records.
        print(json.dumps({'ciMinioBuildEvidence': name, 'record': value}, sort_keys=True), flush=True)

    def command(self, operation, arguments, *, body=None, capture=False, cleanup=False):
        import re
        import subprocess
        import threading
        import time
        if not re.fullmatch('[a-z][a-z0-9-]{0,40}', operation):
            raise BuildError('FixedCommandOperationRequired')
        self.custody()
        budget = (self.cleanup_deadline if cleanup else self.deadline) - time.monotonic()
        if budget <= 1:
            raise BuildError('BoundedCiBuildDeadlineReached')
        try:
            child = subprocess.Popen(['/usr/bin/docker', *arguments], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self.environment,
                                     cwd=self.root, close_fds=True, start_new_session=True)
        except BaseException:
            self.steps += 1
            self.put(str(self.steps).zfill(2) + '-' + operation + '.json',
                     {'operation': operation, 'exitCode': None, 'code': 'OwnedProcessSpawnFailed_RawWithheld'})
            raise BuildError('OwnedProcessSpawnFailed_RawWithheld') from None
        streams = [{'sha': hashlib.sha256(), 'bytes': 0, 'body': bytearray(), 'error': False} for _ in range(2)]
        def drain(pipe, record, keep):
            try:
                while chunk := pipe.read(65536):
                    record['sha'].update(chunk); record['bytes'] += len(chunk)
                    if keep:
                        record['body'].extend(chunk[:max(0, 65536 - len(record['body']))])
            except BaseException:
                record['error'] = True
            finally:
                try:
                    pipe.close()
                except BaseException:
                    record['error'] = True
        threads = [threading.Thread(target=drain, args=(pipe, record, capture and index == 0), daemon=True)
                   for index, (pipe, record) in enumerate(zip((child.stdout, child.stderr), streams))]
        for thread in threads:
            thread.start()
        interrupted = False
        try:
            if body is not None:
                offset = 0
                while offset < len(body):
                    count = child.stdin.write(body[offset:])
                    if type(count) is not int or count <= 0 or count > len(body) - offset:
                        raise BuildError('OwnedStdinWriteFailed')
                    offset += count
            child.stdin.close()
            child.wait(timeout=max(0.1, budget - 1))
        except BaseException:
            interrupted = True
            if child.poll() is None:
                child.kill()
            try:
                child.wait(timeout=min(5, max(0.1, self.cleanup_deadline - time.monotonic())))
            except BaseException:
                pass
        for thread in threads:
            thread.join(timeout=min(2, max(0.1, self.cleanup_deadline - time.monotonic())))
        self.steps += 1
        report = {'operation': operation, 'exitCode': child.returncode, 'interrupted': interrupted,
                  'streamErrors': sum(record['error'] for record in streams),
                  'streamsClosed': all(not thread.is_alive() for thread in threads),
                  'stdout': {'bytes': streams[0]['bytes'], 'sha256': streams[0]['sha'].hexdigest()},
                  'stderr': {'bytes': streams[1]['bytes'], 'sha256': streams[1]['sha'].hexdigest()}}
        self.put(str(self.steps).zfill(2) + '-' + operation + '.json', report)
        if (interrupted or child.returncode != 0 or report['streamErrors'] or not report['streamsClosed']
                or capture and streams[0]['bytes'] > 65536):
            raise BuildError('OwnedDockerCommandFailed_RawWithheld')
        return bytes(streams[0]['body']) if capture else b''

    def image_info(self, reference, *, cleanup=False):
        import re
        value = json.loads(self.command('inspect-image', ['image', 'inspect', '--format', self.IMAGE_FORMAT, reference], capture=True, cleanup=cleanup))
        if (type(value) is not dict or value.get('owner') != self.identity or value.get('source') != self.recipe_sha
                or value.get('revision') != MINIO_COMMIT or value.get('architecture') != 'arm64'
                or value.get('os') != 'linux' or value.get('user') != '65532:65532'
                or type(value.get('id')) is not str or not re.fullmatch('sha256:[0-9a-f]{64}', value['id'])):
            raise BuildError('OwnedArm64ImageCustodyMismatch')
        return value

    def container_info(self, reference, *, cleanup=False):
        import re
        value = json.loads(self.command('inspect-container', ['container', 'inspect', '--format', self.CONTAINER_FORMAT, reference], capture=True, cleanup=cleanup))
        if (type(value) is not dict or value.get('owner') != self.identity or value.get('name') != '/' + self.name
                or value.get('image') != self.image or value.get('network') != 'none'
                or value.get('ports') not in (None, {}) or value.get('privileged') is not False
                or value.get('user') != '65532:65532' or value.get('readonly') is not True
                or value.get('memory') != 128 * 1024**2 or value.get('mounts') != []
                or value.get('pids') != 32 or value.get('logging') != 'none'
                or type(value.get('networks')) is not dict or set(value['networks']) != {'none'}
                or value.get('command') != ['--version'] or value.get('entrypoint') != ['/minio']
                or value.get('caps') != ['ALL'] or value.get('security') != ['no-new-privileges']
                or value.get('restart') != 'no'
                or type(value.get('id')) is not str or not re.fullmatch('[0-9a-f]{64}', value['id'])
                or self.container is not None and value.get('id') != self.container):
            raise BuildError('OwnedVersionContainerCustodyMismatch')
        return value

    def cleanup(self):
        issues = []
        if self.create_started:
            try:
                value = self.container_info(self.container or self.name, cleanup=True)
                identifier = value['id']
                if value['status'] == 'running':
                    self.command('stop-owned-version', ['container', 'stop', '--time', '5', identifier], cleanup=True)
                self.command('remove-owned-version', ['container', 'rm', identifier], cleanup=True)
                self.container = None
            except BaseException:
                issues.append('OwnedContainerCleanupUnproven')
        if self.build_started:
            try:
                value = self.image_info(self.image or self.tag, cleanup=True)
                self.command('remove-owned-image', ['image', 'rm', value['id']], cleanup=True)
                self.image = None
            except BaseException:
                issues.append('OwnedImageCleanupUnproven')
        return issues

    def run(self):
        import re
        code, version_verified, issues = None, False, []
        try:
            self.custody()
            if self.command('check-empty-tag', ['image', 'ls', '--filter', 'reference=' + self.tag,
                                                '--format', '{{.ID}}'], capture=True).strip():
                raise BuildError('BuildTagCollision_NoMutation')
            if self.command('check-empty-name', ['container', 'ls', '-a', '--filter', 'name=^/' + self.name + '$',
                                                '--format', '{{.ID}}'], capture=True).strip():
                raise BuildError('VersionNameCollision_NoMutation')
            self.build_started = True
            self.command('build', ['build', '--platform', 'linux/arm64', '--pull=false',
                                  '--label', self.LABEL + '=' + self.identity,
                                  '--label', self.SOURCE_LABEL + '=' + self.recipe_sha,
                                  '--tag', self.tag, '-'], body=self.recipe)
            image = self.image_info(self.tag)['id']
            if not re.fullmatch('sha256:[0-9a-f]{64}', image):
                raise BuildError('ImmutableOwnedImageIdRequired')
            self.image, self.observed_image_id = image, image
            self.create_started = True
            identifier = self.command('create-version', ['container', 'create', '--name', self.name,
                '--label', self.LABEL + '=' + self.identity, '--network', 'none', '--read-only',
                '--user', '65532:65532', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
                '--memory', '128m', '--pids-limit', '32', '--restart', 'no', '--log-driver', 'none', image, '--version'], capture=True).strip().decode('ascii')
            if not re.fullmatch('[0-9a-f]{64}', identifier):
                raise BuildError('ExactCreatedContainerIdRequired')
            self.container = identifier
            if self.container_info(identifier)['id'] != identifier:
                raise BuildError('CreatedContainerReadbackIdMismatch')
            output = self.command('run-version', ['container', 'start', '--attach', identifier], capture=True)
            expected = (MINIO_RELEASE.encode(), ('commit-id=' + MINIO_COMMIT).encode(),
                        ('go' + GO_VERSION).encode(), b'linux/arm64')
            if not all(part in output for part in expected):
                raise BuildError('ExactCompiledVersionIdentityMismatch')
            state = self.container_info(identifier)
            if state['status'] != 'exited' or state['exitCode'] != 0:
                raise BuildError('OwnedVersionContainerDidNotExitCleanly')
            version_verified = True
        except BaseException as failure:
            code = str(failure) if type(failure) is BuildError else 'CiBuildFailed_RawWithheld'
        finally:
            issues = self.cleanup()
        success = code is None and version_verified and not issues
        result = {'status': 'BUILD_VERSION_PASS' if success else 'FAIL', 'code': code,
                  'versionVerified': version_verified, 'cleanupIssues': issues,
                  'dockerfileSHA256': self.recipe_sha, 'builtImageId': self.observed_image_id, 'steps': self.steps,
                  'storageRuntimeFixtureProven': False, 'managedCloudRollbackProven': False,
                  'phaseComplete': False}
        self.put('result.json', result)
        self.custody()
        self.put('manifest.json', {'artifacts': dict(self.records)})
        return result


def main(arguments=None):
    import argparse
    parser = argparse.ArgumentParser(description='Public CI-only MinIO prerequisite; no cloud/Oracle mode')
    parser.add_argument('--ci-build', action='store_true')
    options = parser.parse_args(arguments)
    if not options.ci_build:
        print(json.dumps({'dependencies': dependency_record(), 'fixture': fixture_plan()}, sort_keys=True))
        return 0
    try:
        result = CiBuild().run()
    except BaseException:
        result = {'status': 'STOP', 'code': 'CiBuildGateOrJournalFailed_RawWithheld',
                  'storageRuntimeFixtureProven': False, 'managedCloudRollbackProven': False, 'phaseComplete': False}
    print(json.dumps(result, sort_keys=True))
    return 0 if result['status'] == 'BUILD_VERSION_PASS' else 1


if __name__ == '__main__':
    raise SystemExit(main())
