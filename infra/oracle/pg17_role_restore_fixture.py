"""Real PostgreSQL17 globals restore on owned, network-none CI fixtures only.

No production/Oracle adapter or native restore signoff is provided here. The
source contains only roles created below, with a public dummy password. No dump,
password/hash value or SQL body is written to disk or printed. The original
pg_dumpall bytes are partitioned but never changed or skipped.
"""
from datetime import datetime, timezone
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid

from globals_boundary import BoundaryError, partition_globals

LABEL = 'com.ir35.ci-globals-fixture'
ENV = {'PATH': '/usr/bin:/bin:/usr/sbin:/sbin', 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8'}
ROLE_SQL = """SELECT coalesce(json_agg(x ORDER BY x.rolname),'[]'::json) FROM (
 SELECT a.rolname,a.rolsuper,a.rolinherit,a.rolcreaterole,a.rolcreatedb,a.rolcanlogin,
 a.rolreplication,a.rolconnlimit,a.rolpassword,a.rolvaliduntil::text,a.rolbypassrls,
 r.rolconfig,shobj_description(a.oid,'pg_authid') AS comment
 FROM pg_authid a JOIN pg_roles r ON r.oid=a.oid) x;"""
GRAPH_SQL = """SELECT coalesce(json_agg(x ORDER BY x.role,x.member,x.grantor),'[]'::json) FROM (
 SELECT r.rolname AS role,m.rolname AS member,g.rolname AS grantor,
 a.admin_option,a.inherit_option,a.set_option FROM pg_auth_members a
 JOIN pg_roles r ON r.oid=a.roleid JOIN pg_roles m ON m.oid=a.member
 JOIN pg_roles g ON g.oid=a.grantor) x;"""


class FixtureError(RuntimeError):
    """Fixed non-secret codes only."""


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode()


def literal(value):
    if value is None:
        return 'NULL'
    if type(value) is not str or '\x00' in value:
        raise FixtureError('TypedFixtureSqlLiteralRequired')
    return "'" + value.replace("'", "''") + "'"


class Fixture:
    def __init__(self, image):
        if (os.name != 'posix' or sys.platform != 'linux' or os.environ.get('CI') != 'true'
                or os.environ.get('GITHUB_ACTIONS') != 'true'
                or type(image) is not str
                or not re.fullmatch(r'sha256:[0-9a-f]{64}', image)):
            raise FixtureError('ExplicitPublicGithubLinuxFixtureRequired_NoNativeFallback')
        temporary = Path(os.environ.get('RUNNER_TEMP', ''))
        if not temporary.is_absolute() or temporary.resolve() != temporary or not temporary.is_dir():
            raise FixtureError('PhysicalGithubRunnerTemporaryDirectoryRequired')
        self.identity = 'ir35-pg17-globals-' + uuid.uuid4().hex[:16]
        self.root = temporary / self.identity
        self.root.mkdir(mode=0o700)
        home = self.root/'client-home'
        home.mkdir(mode=0o700)
        config = home/'docker'
        config.mkdir(mode=0o700)
        self.environment = ENV | {'HOME':str(home),'DOCKER_CONFIG':str(config)}
        self.image = image
        self.containers = []
        self.pending_names = []
        self.steps = 0
        self.cases = []
        self.finished = False

    def put(self, name, value):
        if type(name) is not str or not re.fullmatch('[a-z0-9][a-z0-9.-]{0,100}',name):
            raise FixtureError('FixedEvidenceFileNameRequired')
        fd = os.open(self.root/name, os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(canonical(value)+b'\n');stream.flush();os.fsync(stream.fileno())

    def command(self, operation, args, *, body=None, timeout=30, allow_failure=False):
        if type(operation) is not str or not re.fullmatch('[a-z0-9-]{1,48}',operation):
            raise FixtureError('FixedFixtureOperationNameRequired')
        self.steps += 1
        name = f'{self.steps:03d}-{operation}'
        self.put(name+'-intent.json', {'operation': operation, 'method': 'owned-ci-fixture',
            'privateSqlLogged': False, 'realCredentials': 0})
        try:
            result = subprocess.run(args, input=body, capture_output=True, env=self.environment, timeout=timeout)
        except Exception as error:
            observation = {'status': 'FAIL', 'code': type(error).__name__, 'rawWithheld': True}
            self.put(name+'-result.json', observation)
            print(json.dumps({'fixtureStep':name,**observation},sort_keys=True),flush=True)
            raise FixtureError('OwnedFixtureProcessFailed_RawWithheld') from None
        observation = {'status': 'PASS' if result.returncode == 0 else 'NOT_READY' if allow_failure else 'FAIL',
            'exitCode': result.returncode, 'stdoutBytes': len(result.stdout),
            'stdoutSHA256': hashlib.sha256(result.stdout).hexdigest(),
            'stderrBytes': len(result.stderr), 'stderrSHA256': hashlib.sha256(result.stderr).hexdigest(),
            'sqlstates': sorted({match.decode('ascii') for match in re.findall(
                rb'(?:ERROR|FATAL):\s+([0-9A-Z]{5})(?=\s|$)',result.stderr)})}
        self.put(name+'-result.json', observation)
        # Persist redacted step evidence in ordinary CI logs too; no paid artifact
        # storage/upload, raw diagnostics, SQL, dump or password values.
        print(json.dumps({'fixtureStep':name,**observation},sort_keys=True),flush=True)
        if result.returncode and not allow_failure:
            raise FixtureError('OwnedFixtureCommandFailed_'+operation)
        return result

    def image_check(self):
        tags = json.loads(self.command('image-tags', ['docker','image','inspect','--format','{{json .RepoTags}}',self.image]).stdout)
        if type(tags) is not list or 'postgres:17-alpine' not in tags:
            raise FixtureError('ExistingOfficialPg17CiImageRequired_NoPull')

    def inspect_owned(self, container):
        if type(container) is not str or not re.fullmatch('[0-9a-f]{64}',container):
            raise FixtureError('FullRecordedContainerIdentityRequired')
        # Request only selected metadata, never Config.Env or a raw inspection.
        template = '{"id":{{json .Id}},"image":{{json .Image}},"labels":{{json .Config.Labels}},"network":{{json .HostConfig.NetworkMode}},"ports":{{json .HostConfig.PortBindings}},"running":{{json .State.Running}}}'
        row = json.loads(self.command('inspect-owned', ['docker','inspect','--format',template,container]).stdout)
        if (type(row) is not dict or row.get('id') != container or row.get('image') != self.image
                or type(row.get('labels')) is not dict
                or row['labels'].get(LABEL) != self.identity or row.get('network') != 'none'
                or type(row.get('running')) is not bool
                or row['ports'] not in (None, {})):
            raise FixtureError('ExactOwnedNetworkNoneFixtureRequired')
        return row

    def start(self, kind, bootstrap):
        if kind not in ('source','target-null','target-timestamp') or bootstrap not in ('source_admin','ir35_restore_bootstrap'):
            raise FixtureError('FixedFixtureNamesRequired')
        name = self.identity+'-'+kind
        self.pending_names.append(name)
        reply = self.command('create-'+kind, ['docker','run','--pull=never','--detach','--name',name,
            '--label',LABEL+'='+self.identity,'--network','none','--memory','256m','--pids-limit','64',
            '--security-opt','no-new-privileges:true','-e','POSTGRES_USER='+bootstrap,
            '-e','POSTGRES_HOST_AUTH_METHOD=trust','-e','POSTGRES_INITDB_ARGS=--auth-local=trust --auth-host=reject',
            self.image,'postgres','-c','shared_buffers=32MB','-c','max_connections=12',
            '-c','shared_preload_libraries=','-c','autovacuum=off','-c','max_worker_processes=0',
            '-c','max_parallel_workers=0','-c','log_statement=none','-c','log_min_error_statement=panic'])
        container = reply.stdout.decode('ascii').strip()
        if not re.fullmatch('[0-9a-f]{64}', container):
            raise FixtureError('CreatedFixtureIdUnavailable_NoBlindRecreate')
        self.containers.append(container)
        self.inspect_owned(container)
        self.pending_names.remove(name)
        deadline = time.monotonic()+60
        while time.monotonic() < deadline:
            # Entry-point's temporary init server must have finished: PID1 is postgres.
            ready = self.command('pid1-ready', ['docker','exec',container,'cat','/proc/1/comm'], allow_failure=True)
            if ready.returncode == 0 and ready.stdout.strip() == b'postgres':
                accepting = self.command('pg-ready', ['docker','exec',container,'pg_isready',
                    '-U',bootstrap,'-d','postgres'],allow_failure=True)
                if accepting.returncode == 0:
                    version = self.query(container, bootstrap, "SELECT current_setting('server_version_num')")
                    if not re.fullmatch(rb'17[0-9]{4}\n?', version):
                        raise FixtureError('ActualPg17ServerRequired')
                    return container
            time.sleep(0.25)
        raise FixtureError('OwnedFixtureStartupDeadline')

    def reconcile_pending(self, name):
        if name not in self.pending_names or not re.fullmatch(re.escape(self.identity)+'-(source|target-null|target-timestamp)',name):
            raise FixtureError('OnlyThisRunPendingCreationMayBeReconciled')
        found = self.command('reconcile-create', ['docker','inspect','--format','{{.Id}}',name],allow_failure=True)
        if found.returncode:
            if b'No such object: '+name.encode() not in found.stderr:
                raise FixtureError('PendingFixtureCreationStillUnknown')
        else:
            container = found.stdout.decode('ascii').strip()
            if not re.fullmatch('[0-9a-f]{64}',container):
                raise FixtureError('PendingFixtureIdStillUnknown')
            self.inspect_owned(container)
            if container not in self.containers:
                self.containers.append(container)
        self.pending_names.remove(name)

    def query(self, container, role, sql, *, json_result=False):
        if container not in self.containers or role not in ('source_admin','ir35_restore_bootstrap','ir35_fixture_operator'):
            raise FixtureError('OnlyRecordedFixtureConnectionAllowed')
        body = sql.encode() if type(sql) is str else sql
        if type(body) is not bytes or len(body) > 16*1024*1024:
            raise FixtureError('BoundedFixtureSqlRequired')
        result = self.command('sql', ['docker','exec','-i',container,'psql','-XqAt','--no-password',
            '-U',role,'-d','postgres','-v','ON_ERROR_STOP=1','-v','VERBOSITY=sqlstate','-f','-'], body=body)
        return json.loads(result.stdout) if json_result else result.stdout

    def remove(self, container):
        if container not in self.containers:
            raise FixtureError('NoForeignContainerCleanup')
        self.inspect_owned(container)
        self.command('stop-owned', ['docker','stop','--time','5',container])
        row = self.inspect_owned(container)
        if row['running']:
            raise FixtureError('OwnedFixtureNotStopped_NoRemove')
        self.command('remove-owned', ['docker','rm','--volumes',container])
        self.containers.remove(container)

    def run(self):
        self.put('intent.json', {'scope':'REAL_PG17_DUMMY_ROLE_RESTORE_ONLY','image':self.image,
            'recordedAt':datetime.now(timezone.utc).isoformat(),'network':'none','publishedPorts':0,
            'realCredentials':0,'productionRequests':0,'fullMigrationProof':False})
        try:
            self.image_check()
            source = self.start('source','source_admin')
            self.query(source,'source_admin',"CREATE ROLE postgres LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS; CREATE ROLE ir35_fixture_group NOLOGIN; CREATE ROLE ir35_fixture_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS; GRANT ir35_fixture_group TO ir35_fixture_app WITH ADMIN FALSE, INHERIT TRUE, SET FALSE GRANTED BY source_admin; ALTER ROLE source_admin SET search_path TO \"$user\", public; COMMENT ON ROLE source_admin IS 'public fixture comment';")
            fake_password = 'md5'+hashlib.md5(b'PUBLIC_FAKE_FIXTURE_ONLYsource_admin').hexdigest()
            self.query(source,'source_admin','ALTER ROLE source_admin PASSWORD '+literal(fake_password)+';')
            version = self.command('dump-version', ['docker','exec',source,'pg_dumpall','--version']).stdout.decode().strip()
            for expiry in (None, '2028-12-01 00:00:00+00'):
                kind = 'null' if expiry is None else 'timestamp'
                if expiry is not None:
                    self.query(source,'source_admin','ALTER ROLE source_admin VALID UNTIL '+literal(expiry)+';')
                expected = self.query(source,'source_admin',ROLE_SQL,json_result=True)
                graph = self.query(source,'source_admin',GRAPH_SQL,json_result=True)
                dump = self.command('globals-dump', ['docker','exec',source,'pg_dumpall','--no-password','--globals-only','-U','source_admin']).stdout
                parts = partition_globals(dump, bootstrap_role='source_admin', tool_version=version)
                if parts.prefix+parts.suffix != dump:
                    raise FixtureError('EveryOriginalGlobalsByteRequired')
                target = self.start('target-'+kind,'ir35_restore_bootstrap')
                self.query(target,'ir35_restore_bootstrap', 'CREATE ROLE ir35_fixture_operator SUPERUSER LOGIN;')
                # Every original prefix byte executes once. No role statement is skipped.
                self.query(target,'ir35_restore_bootstrap',parts.prefix)
                private = self.query(target,'ir35_fixture_operator',ROLE_SQL,json_result=True)
                initial = next(row for row in private if row['rolname']=='source_admin')
                fresh = self.query(target,'ir35_fixture_operator',"SELECT rolvaliduntil IS NULL AS fresh FROM pg_authid WHERE oid=10;",json_result=False)
                if fresh.strip() != b't':
                    raise FixtureError('FreshPinnedRoleNullExpiryRequired')
                self.query(target,'ir35_fixture_operator','DROP ROLE source_admin; ALTER ROLE ir35_restore_bootstrap RENAME TO source_admin;')
                options = ' '.join(('' if initial[key] else 'NO')+keyword for key,keyword in (
                    ('rolsuper','SUPERUSER'),('rolinherit','INHERIT'),('rolcreaterole','CREATEROLE'),
                    ('rolcreatedb','CREATEDB'),('rolcanlogin','LOGIN'),('rolreplication','REPLICATION'),('rolbypassrls','BYPASSRLS')))
                sql = 'ALTER ROLE source_admin '+options+' CONNECTION LIMIT '+str(initial['rolconnlimit'])+' PASSWORD '+literal(initial['rolpassword'])
                if initial['rolvaliduntil'] is not None:
                    sql += ' VALID UNTIL '+literal(initial['rolvaliduntil'])
                sql += '; ALTER ROLE source_admin RESET ALL; COMMENT ON ROLE source_admin IS '+literal(initial['comment'])+';'
                self.query(target,'ir35_fixture_operator',sql)
                for setting in initial['rolconfig'] or []:
                    key,value = setting.split('=',1)
                    if key != 'search_path':
                        raise FixtureError('OnlyOwnedFixtureSettingExpected')
                    self.query(target,'ir35_fixture_operator',"BEGIN; SELECT pg_catalog.set_config('search_path',"+literal(value)+",true); ALTER ROLE source_admin SET search_path FROM CURRENT; COMMIT;")
                # A new psql session needs the same fixed session/restriction prelude.
                self.query(target,'source_admin',parts.restrict_prelude+parts.session_prelude+parts.suffix)
                self.query(target,'source_admin','DROP ROLE ir35_fixture_operator;')
                actual = self.query(target,'source_admin',ROLE_SQL,json_result=True)
                target_graph = self.query(target,'source_admin',GRAPH_SQL,json_result=True)
                pinned = self.query(target,'source_admin',"SELECT rolname FROM pg_roles WHERE oid=10;")
                if actual != expected or target_graph != graph or pinned.strip() != b'source_admin':
                    raise FixtureError('ExactFixtureRolesPasswordsExpiryConfigCommentsGraphRequired')
                self.cases.append({'expiry':kind,'status':'PASS','rolesCompared':len(expected),
                    'dumpToolVersion':version,'actualServerMajor':17,
                    'membershipEdgesCompared':len(graph),'globalsBytes':len(dump),
                    'globalsSHA256':hashlib.sha256(dump).hexdigest(),'originalBytesExecutedOnce':True,
                    'temporaryRolesAbsent':True,'pinnedRoleMatches':True,
                    'passwordValuesPrinted':False,'fullDataOrSecurityLabelOrOracleProof':False})
                self.remove(target)
            self.remove(source)
            self.finished = True
        finally:
            cleanup_errors = []
            for name in list(self.pending_names):
                try:
                    self.reconcile_pending(name)
                except Exception as error:
                    cleanup_errors.append(type(error).__name__)
            for container in list(reversed(self.containers)):
                try:
                    self.remove(container)
                except Exception as error:
                    cleanup_errors.append(type(error).__name__)
            result = {'status':'PASS_ROLE_FIXTURE_ONLY' if self.finished and not cleanup_errors else 'FAIL',
                'cases':self.cases,'cleanupErrors':cleanup_errors,'containersRemaining':len(self.containers),
                'pendingCreationsRemaining':len(self.pending_names),
                'realCredentials':0,'productionRequests':0,'fullRestoreProven':False}
            self.put('result.json',result)
            self.put('manifest.json',{'version':1,'artifacts':[{'name':path.name,
                'sha256':hashlib.sha256(path.read_bytes()).hexdigest()} for path in sorted(self.root.iterdir()) if path.is_file()]})
            print(json.dumps(result,sort_keys=True))
            if cleanup_errors:
                raise FixtureError('OwnedFixtureCleanupFailed')


def main():
    parser = argparse.ArgumentParser(description='Owned GitHub PostgreSQL17 fixture only')
    parser.add_argument('--image',required=True)
    args = parser.parse_args()
    try:
        Fixture(args.image).run()
    except Exception as error:
        # Never print SQL, dump bytes, passwords, native diagnostics or locals.
        print(json.dumps({'status':'FAIL','code':str(error) if type(error) in (FixtureError,BoundaryError) else type(error).__name__,
            'rawWithheld':True,'productionRequests':0}),file=sys.stderr)
        return 1
    return 0


if __name__=='__main__':
    raise SystemExit(main())
