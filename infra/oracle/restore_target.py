"""Owned fresh PG17 target/bootstrap component, never a migration signoff.

Import and construction do no I/O. Explicit create/restore/cleanup calls require
the caller's already-authenticated source/image/role metadata and exclusive
journal. Native custody, decryptor authentication, resource/cost checks, HBA,
extensions and full data/Storage/sequence verification remain separate gates.
All private globals/role values stay in RAM and SQL stdin, never an env file.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import time

from globals_boundary import partition_globals
from p8_restore_stream import target_names

BASE = Path('/opt/ir35/data/p8-restore')
PINNED_IMAGE = 'supabase/postgres:17.6.1.136@sha256:a9946f08d31e8eb1149229c94e5c26603a9233116807cbbd93d75179cbac516a'
REPO_DIGEST = 'supabase/postgres@sha256:a9946f08d31e8eb1149229c94e5c26603a9233116807cbbd93d75179cbac516a'
LABEL = 'com.ir35.owned-restore'
BOOTSTRAP = 'ir35_restore_bootstrap'
OPERATOR = 'ir35_restore_operator'
ENV = {'PATH':'/usr/sbin:/usr/bin:/sbin:/bin','LANG':'C.UTF-8','LC_ALL':'C.UTF-8'}
ROLE_PROJECTION_SESSION = {'TimeZone':'UTC','DateStyle':'ISO, YMD'}
ROLE_SQL = """SET TIME ZONE 'UTC'; SET DateStyle = 'ISO, YMD';
SELECT coalesce(json_agg(x ORDER BY x.rolname),'[]'::json) FROM (
 SELECT a.rolname,a.rolsuper,a.rolinherit,a.rolcreaterole,a.rolcreatedb,a.rolcanlogin,
 a.rolreplication,a.rolconnlimit,a.rolpassword,a.rolvaliduntil::text,a.rolbypassrls,
 r.rolconfig,shobj_description(a.oid,'pg_authid') AS comment
 FROM pg_authid a JOIN pg_roles r ON r.oid=a.oid) x;"""
GRAPH_SQL = """SELECT coalesce(json_agg(x ORDER BY x.role,x.member,x.grantor),'[]'::json) FROM (
 SELECT r.rolname AS role,m.rolname AS member,g.rolname AS grantor,
 a.admin_option,a.inherit_option,a.set_option FROM pg_auth_members a
 JOIN pg_roles r ON r.oid=a.roleid JOIN pg_roles m ON m.oid=a.member
 JOIN pg_roles g ON g.oid=a.grantor) x;"""
ATTRIBUTES = (('rolsuper','SUPERUSER'),('rolinherit','INHERIT'),('rolcreaterole','CREATEROLE'),
              ('rolcreatedb','CREATEDB'),('rolcanlogin','LOGIN'),('rolreplication','REPLICATION'),
              ('rolbypassrls','BYPASSRLS'))
LOCALE = {'encoding':'UTF8','collation':{'ctype':'en_US.UTF-8','locale':'en-US',
                                      'collate':'en_US.UTF-8','provider':'i'}}


class TargetError(RuntimeError):
    """Fixed codes only; native SQL/output/metadata must never be interpolated."""


def _canonical(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=True).encode()


def _text(value, maximum=16384):
    return type(value) is str and len(value.encode('utf8')) <= maximum and '\x00' not in value


def _identifier(value):
    if not _text(value,63) or not value:
        raise TargetError('BoundedSourceRoleIdentifierRequired')
    return '"'+value.replace('"','""')+'"'


def _literal(value):
    if value is None: return 'NULL'
    if not _text(value): raise TargetError('BoundedSourceRoleValueRequired')
    return "'"+value.replace("'","''")+"'"


def validate_metadata(source):
    fields = {'image','imageId','platform','postgresUid','postgresGid','pgBindir','serverVersionNum',
              'clusterSystemIdentifier','bootstrapRole','appLocale','queueLocale','appOwner','queueOwner',
              'roles','memberships','globalsSHA256','roleSecurityLabels','roleDatabaseSettings','preloadLibraries',
              'roleProjectionSession'}
    if type(source) is not dict or set(source) != fields:
        raise TargetError('CompleteAuthenticatedSourceMetadataRequired')
    if (source['image'] != PINNED_IMAGE or source['platform'] != 'linux/arm64'
            or type(source['imageId']) is not str or not re.fullmatch('sha256:[0-9a-f]{64}',source['imageId'])
            or type(source['serverVersionNum']) is not int or not 170006 <= source['serverVersionNum'] < 180000
            or type(source['globalsSHA256']) is not str or not re.fullmatch('[0-9a-f]{64}',source['globalsSHA256'])
            or type(source['clusterSystemIdentifier']) is not str
            or not re.fullmatch('[0-9]{15,20}',source['clusterSystemIdentifier'])):
        raise TargetError('ExactPinnedPg17SourceImageAndWitnessRequired')
    if any(type(source[key]) is not int or not 1 <= source[key] <= 65535 for key in ('postgresUid','postgresGid')):
        raise TargetError('CapturedNonrootPostgresUidGidRequired')
    bindir = source['pgBindir']
    if (type(bindir) is not str or not re.fullmatch('/[A-Za-z0-9_./+-]{1,240}',bindir)
            or any(part in ('','..','.') for part in bindir.split('/')[1:])):
        raise TargetError('CapturedAbsolutePostgresBindirRequired')
    if source['appLocale'] != LOCALE or source['queueLocale'] != LOCALE:
        raise TargetError('SourceEncodingCollationRequiresReviewedInitdbSyntax')
    if source['roleSecurityLabels'] != [] or source['roleDatabaseSettings'] != []:
        raise TargetError('NonemptyRoleSecurityLabelsOrDatabaseSettingsNeedExactAdapter')
    if source['roleProjectionSession'] != ROLE_PROJECTION_SESSION:
        raise TargetError('SourceRoleProjectionMustUseRecordedUtcIsoSession')
    preload = source['preloadLibraries']
    # PG17's statistics-only built-in is the sole reviewed nonempty preload.
    # pg_cron/pg_net/timescaledb/unreviewed code may modify restored rows even
    # without network access. Never start it, and never silently omit a value.
    if type(preload) is not str or preload not in ('','pg_stat_statements'):
        raise TargetError('UnreviewedOrMutatingSourcePreloadRefusedBeforeCreate')
    if type(source['roles']) is not list or not 1 <= len(source['roles']) <= 4096:
        raise TargetError('CompletePrivateSourceRolesRequired')
    names = set()
    role_fields = {'rolname','rolconnlimit','rolpassword','rolvaliduntil','rolconfig','comment',*(key for key,_ in ATTRIBUTES)}
    for row in source['roles']:
        if type(row) is not dict or set(row) != role_fields:
            raise TargetError('ExactRoleAttributeProjectionRequired')
        _identifier(row['rolname'])
        if row['rolname'] in names or row['rolname'] in (BOOTSTRAP,OPERATOR):
            raise TargetError('UniqueSourceRolesWithoutTemporaryCollisionRequired')
        names.add(row['rolname'])
        if any(type(row[key]) is not bool for key,_ in ATTRIBUTES):
            raise TargetError('ExactRoleBooleanAttributesRequired')
        if (type(row['rolconnlimit']) is not int or not -1 <= row['rolconnlimit'] <= 2**31-1
                or any(row[key] is not None and not _text(row[key]) for key in ('rolpassword','rolvaliduntil','comment'))
                or row['rolconfig'] is not None and (type(row['rolconfig']) is not list
                    or any(not _text(value) or '=' not in value for value in row['rolconfig']))):
            raise TargetError('ExactRolePasswordExpiryConfigCommentTypesRequired')
        if row['rolname'] in ('anon','authenticated','service_role','authenticator') and row['rolsuper']:
            raise TargetError('ApplicationRoleSuperuserRefused')
        for setting in row['rolconfig'] or []:
            if setting.split('=',1)[0].lower() in ('session_preload_libraries','local_preload_libraries','shared_preload_libraries'):
                raise TargetError('UnreviewedRolePreloadConfigurationRefusedBeforeCreate')
    for key in ('bootstrapRole','appOwner','queueOwner'):
        if source[key] not in names: raise TargetError('CapturedSourceOwnerRoleRequired')
    bootstrap = next(row for row in source['roles'] if row['rolname'] == source['bootstrapRole'])
    if not bootstrap['rolsuper'] or not bootstrap['rolcanlogin']:
        raise TargetError('CapturedSourceOid10AdminRequired')
    if type(source['memberships']) is not list:
        raise TargetError('CompletePrivateMembershipGrantorGraphRequired')
    for row in source['memberships']:
        if (type(row) is not dict or set(row) != {'role','member','grantor','admin_option','inherit_option','set_option'}
                or any(row[key] not in names for key in ('role','member','grantor'))
                or any(type(row[key]) is not bool for key in ('admin_option','inherit_option','set_option'))):
            raise TargetError('ExactPrivateMembershipGrantorGraphRequired')
    # Hold our own copy; caller mutation cannot retarget an already-owned run.
    return json.loads(_canonical(source))


class RestoreTarget:
    def __init__(self, token, source_metadata, record):
        names = target_names(token)
        if not callable(record): raise TargetError('ExclusivePrivateJournalWriterRequired')
        self.source = validate_metadata(source_metadata)
        self.token, self.names, self.record = token, names, record
        self.root = BASE/token
        self.data = self.root/'data'
        self.container = None
        self.pending = False
        self.claimed = False
        self.bootstrapped = False
        self.removed = False
        self.cleanup_attempted = False
        self.steps = 0
        self.environment = None
        self._filesystem = None

    def _host_custody(self):
        if self._filesystem is None: raise TargetError('CreatedOwnedHostDirectoriesRequired')
        for path,identity,owner in ((self.root,self._filesystem[0],os.geteuid()),
                                    (self.data,self._filesystem[1],self.source['postgresUid'])):
            info = path.lstat()
            if (path.resolve() != path or not stat.S_ISDIR(info.st_mode) or info.st_uid != owner
                    or stat.S_IMODE(info.st_mode) != 0o700 or (info.st_dev,info.st_ino) != identity):
                raise TargetError('OwnedTargetDirectoryCustodyChanged')

    def _command(self, operation, args, body=None, timeout=60, missing_ok=False):
        self.steps += 1; name = f'restore-target-{self.steps:03d}-{operation}'
        self.record(name+'-intent.json',{'operation':operation,'privateValuesLogged':False})
        try:
            result = subprocess.run(args,input=body,capture_output=True,timeout=timeout,env=self.environment)
        except Exception:
            self.record(name+'-result.json',{'status':'FAIL','code':'ProcessFailed_RawWithheld'})
            raise TargetError('OwnedTargetCommandFailed_RawWithheld') from None
        self.record(name+'-result.json',{'status':'PASS' if result.returncode == 0 else 'FAIL',
            'exitCode':result.returncode,'stdoutBytes':len(result.stdout),
            'stdoutSHA256':hashlib.sha256(result.stdout).hexdigest(),
            'stderrBytes':len(result.stderr),'stderrSHA256':hashlib.sha256(result.stderr).hexdigest()})
        if len(result.stdout) > 16*1024*1024 or len(result.stderr) > 65536:
            raise TargetError('TargetCommandOutputLimitExceeded')
        if result.returncode and not missing_ok: raise TargetError('OwnedTargetCommandNonzero')
        return result

    def _inspect(self):
        self._host_custody()
        if self.container is None: raise TargetError('RecordedOwnedContainerRequired')
        template = '{"id":{{json .Id}},"name":{{json .Name}},"image":{{json .Image}},"labels":{{json .Config.Labels}},"user":{{json .Config.User}},"entrypoint":{{json .Config.Entrypoint}},"cmd":{{json .Config.Cmd}},"network":{{json .HostConfig.NetworkMode}},"ports":{{json .HostConfig.PortBindings}},"readonly":{{json .HostConfig.ReadonlyRootfs}},"memory":{{json .HostConfig.Memory}},"privileged":{{json .HostConfig.Privileged}},"caps":{{json .HostConfig.CapDrop}},"capAdd":{{json .HostConfig.CapAdd}},"security":{{json .HostConfig.SecurityOpt}},"pids":{{json .HostConfig.PidsLimit}},"pidMode":{{json .HostConfig.PidMode}},"ipcMode":{{json .HostConfig.IpcMode}},"utsMode":{{json .HostConfig.UTSMode}},"cgroupMode":{{json .HostConfig.CgroupnsMode}},"devices":{{json .HostConfig.Devices}},"deviceRequests":{{json .HostConfig.DeviceRequests}},"deviceRules":{{json .HostConfig.DeviceCgroupRules}},"tmpfs":{{json .HostConfig.Tmpfs}},"mounts":{{json .Mounts}},"running":{{json .State.Running}}}'
        row = json.loads(self._command('inspect',['/usr/bin/docker','inspect','--format',template,self.container]).stdout)
        mounts = row.get('mounts') if type(row) is dict else None
        binds = [mount for mount in mounts if type(mount) is dict and mount.get('Type') == 'bind'] if type(mounts) is list else []
        temporary = [mount for mount in mounts if type(mount) is dict and mount.get('Type') == 'tmpfs'] if type(mounts) is list else []
        if (type(row) is not dict or row.get('id') != self.container or row.get('name') != '/'+self.names['container']
                or row.get('image') != self.source['imageId'] or row.get('user') != str(self.source['postgresUid'])+':'+str(self.source['postgresGid'])
                or type(row.get('labels')) is not dict or row['labels'].get(LABEL) != self.token
                or row.get('entrypoint') != ['/bin/sleep'] or row.get('cmd') != ['infinity']
                or row.get('network') != 'none' or row.get('ports') not in (None,{})
                or row.get('readonly') is not True or row.get('memory') != 3*1024**3
                or row.get('privileged') is not False or row.get('caps') != ['ALL']
                or row.get('capAdd') not in (None,[]) or row.get('pids') != 128
                or row.get('pidMode') != '' or row.get('ipcMode') != 'private' or row.get('utsMode') != ''
                or row.get('cgroupMode') != 'private' or row.get('devices') not in (None,[])
                or row.get('deviceRequests') not in (None,[]) or row.get('deviceRules') not in (None,[])
                or row.get('security') != ['no-new-privileges:true']
                or row.get('tmpfs') != {'/tmp':'rw,nosuid,nodev,noexec,size=64m,mode=1777'}
                or type(row.get('running')) is not bool or type(mounts) is not list
                or len(binds) != 1 or len(temporary) > 1 or len(mounts) != len(binds)+len(temporary)
                or binds[0].get('Source') != str(self.data) or binds[0].get('Destination') != '/restore/data'
                or binds[0].get('RW') is not True
                or any(mount.get('Destination') != '/tmp' or mount.get('Source') not in (None,'')
                       or mount.get('RW') is not True for mount in temporary)):
            raise TargetError('ExactOwnedFreshTargetCustodyRequired_NoForeignCleanup')
        return row

    def _query(self, role, sql, json_result=False):
        self._inspect()
        if role not in (BOOTSTRAP,OPERATOR,self.source['bootstrapRole']):
            raise TargetError('OnlyOwnedRestoreAdminSessionAllowed')
        body = sql.encode() if type(sql) is str else sql
        if type(body) is not bytes or len(body) > 16*1024*1024:
            raise TargetError('BoundedPrivateSqlStdinRequired')
        result = self._command('sql',['/usr/bin/docker','exec','-i',self.container,
            self.source['pgBindir']+'/psql','-XqAt','--no-password','-h','/tmp','-U',role,
            '-d','postgres','-v','ON_ERROR_STOP=1','-f','-'],body=body)
        return json.loads(result.stdout) if json_result else result.stdout

    def create(self):
        if self.claimed or os.name != 'posix': raise TargetError('SinglePosixOwnedTargetCreationRequired')
        self.claimed = True
        self.record('restore-target-intent.json',{'scope':'FRESH_TARGET_BOOTSTRAP_ONLY',
            'token':self.token,'sourceMetadataSHA256':hashlib.sha256(_canonical(self.source)).hexdigest(),
            'phaseComplete':False,'decryptorAuthenticationProven':False})
        info = BASE.lstat()
        if BASE.resolve() != BASE or BASE.is_symlink() or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise TargetError('ExistingPhysicalOwner700RestoreBaseRequired')
        self.root.mkdir(mode=0o700)
        self.data.mkdir(mode=0o700)
        os.chown(self.data,self.source['postgresUid'],self.source['postgresGid'])
        self._filesystem = tuple((path.stat().st_dev,path.stat().st_ino) for path in (self.root,self.data))
        self._host_custody()
        home = self.root/'client-home'; home.mkdir(mode=0o700)
        config = home/'docker'; config.mkdir(mode=0o700)
        self.environment = ENV|{'HOME':str(home),'DOCKER_CONFIG':str(config)}
        image_template = '{"id":{{json .Id}},"digests":{{json .RepoDigests}},"os":{{json .Os}},"arch":{{json .Architecture}}}'
        image = json.loads(self._command('image',['/usr/bin/docker','image','inspect','--format',image_template,PINNED_IMAGE]).stdout)
        if (image.get('id') != self.source['imageId'] or image.get('os') != 'linux' or image.get('arch') != 'arm64'
                or type(image.get('digests')) is not list or REPO_DIGEST not in image['digests']):
            raise TargetError('ActualExistingPinnedArm64SourceImageRequired_NoPull')
        self.pending = True
        self._host_custody()
        result = self._command('create',['/usr/bin/docker','create','--pull=never','--name',self.names['container'],
            '--label',LABEL+'='+self.token,'--network','none','--read-only','--user',str(self.source['postgresUid'])+':'+str(self.source['postgresGid']),
            '--memory','3g','--pids-limit','128','--cap-drop','ALL','--security-opt','no-new-privileges:true',
            '--ipc','private','--cgroupns','private',
            '--mount','type=bind,src='+str(self.data)+',dst=/restore/data',
            '--tmpfs','/tmp:rw,nosuid,nodev,noexec,size=64m,mode=1777','--entrypoint','/bin/sleep',PINNED_IMAGE,'infinity'])
        identity = result.stdout.decode('ascii').strip()
        if not re.fullmatch('[0-9a-f]{64}',identity): raise TargetError('TargetCreationUnknown_ReconcileOnly')
        self.container = identity
        self._inspect(); self.pending = False
        self._command('start',['/usr/bin/docker','start',self.container]); self._inspect()
        actual_bin = self._command('bindir',['/usr/bin/docker','exec',self.container,'pg_config','--bindir']).stdout.strip()
        if actual_bin != self.source['pgBindir'].encode(): raise TargetError('SourceBindirMismatch')
        self._command('initdb',['/usr/bin/docker','exec',self.container,self.source['pgBindir']+'/initdb',
            '-D','/restore/data','--username='+BOOTSTRAP,'--auth-local=trust','--auth-host=reject','--encoding=UTF8',
            '--locale-provider=icu','--icu-locale=en-US','--lc-collate=en_US.UTF-8','--lc-ctype=en_US.UTF-8'])
        self._command('postgres',['/usr/bin/docker','exec','--detach',self.container,self.source['pgBindir']+'/postgres',
            '-D','/restore/data','-c','listen_addresses=','-c','unix_socket_directories=/tmp','-c','shared_buffers=64MB',
            '-c','max_connections=12','-c','shared_preload_libraries='+self.source['preloadLibraries'],
            '-c','pg_stat_statements.track=none','-c','pg_stat_statements.save=off',
            '-c','log_statement=none','-c','log_min_error_statement=panic'])
        deadline = time.monotonic()+60
        while time.monotonic() < deadline:
            ready = self._command('ready',['/usr/bin/docker','exec',self.container,self.source['pgBindir']+'/pg_isready',
                '-h','/tmp','-U',BOOTSTRAP,'-d','postgres'],missing_ok=True)
            if ready.returncode == 0: break
            time.sleep(0.25)
        else: raise TargetError('OwnedTargetStartupDeadline')
        witness = self._query(BOOTSTRAP,"SELECT json_build_object('version',current_setting('server_version_num')::int,'encoding',current_setting('server_encoding'),'cluster',(SELECT system_identifier::text FROM pg_control_system()),'bootstrap',(SELECT rolname FROM pg_roles WHERE oid=10),'collation',(SELECT json_build_object('ctype',datctype,'locale',datlocale,'collate',datcollate,'provider',datlocprovider) FROM pg_database WHERE datname=current_database()));",True)
        if (witness.get('version') != self.source['serverVersionNum'] or witness.get('encoding') != 'UTF8'
                or witness.get('bootstrap') != BOOTSTRAP or witness.get('collation') != LOCALE['collation']
                or type(witness.get('cluster')) is not str or not re.fullmatch('[0-9]{15,20}',witness['cluster'])
                or witness['cluster'] == self.source['clusterSystemIdentifier']):
            raise TargetError('FreshIndependentMatchingPg17ClusterRequired')
        return {'status':'FRESH_CLUSTER_ONLY','container':self.container,'database':self.names['database'],'phaseComplete':False}

    def restore_globals(self, body, tool_version):
        if self.container is None or self.pending or self.bootstrapped:
            raise TargetError('FreshRecordedTargetBeforeGlobalsRequired')
        if type(body) is not bytes or hashlib.sha256(body).hexdigest() != self.source['globalsSHA256']:
            raise TargetError('AuthenticatedOriginalGlobalsDigestRequired')
        parts = partition_globals(body,bootstrap_role=self.source['bootstrapRole'],tool_version=tool_version)
        if parts.prefix+parts.suffix != body: raise TargetError('EveryOriginalGlobalsByteRequired')
        role = self.source['bootstrapRole']; quoted = _identifier(role)
        expected = next(row for row in self.source['roles'] if row['rolname'] == role)
        self._query(BOOTSTRAP,'CREATE ROLE '+_identifier(OPERATOR)+' SUPERUSER LOGIN;')
        self._query(BOOTSTRAP,parts.prefix)
        before = self._query(OPERATOR,ROLE_SQL,True)
        if next((row for row in before if row['rolname'] == role),None) != expected:
            raise TargetError('OriginalRolePrefixAttributeMismatch')
        if self._query(OPERATOR,'SELECT rolvaliduntil IS NULL FROM pg_authid WHERE oid=10;').strip() != b't':
            raise TargetError('FreshPinnedRoleNullExpiryRequired')
        self._query(OPERATOR,'DROP ROLE '+quoted+'; ALTER ROLE '+_identifier(BOOTSTRAP)+' RENAME TO '+quoted+';')
        options = ' '.join(('' if expected[key] else 'NO')+keyword for key,keyword in ATTRIBUTES)
        sql = 'ALTER ROLE '+quoted+' '+options+' CONNECTION LIMIT '+str(expected['rolconnlimit'])+' PASSWORD '+_literal(expected['rolpassword'])
        if expected['rolvaliduntil'] is not None: sql += ' VALID UNTIL '+_literal(expected['rolvaliduntil'])
        self._query(OPERATOR,sql+'; ALTER ROLE '+quoted+' RESET ALL; COMMENT ON ROLE '+quoted+' IS '+_literal(expected['comment'])+';')
        for setting in expected['rolconfig'] or []:
            key,value = setting.split('=',1)
            self._query(OPERATOR,'BEGIN; SELECT pg_catalog.set_config('+_literal(key)+','+_literal(value)+',true); ALTER ROLE '+quoted+' SET '+_identifier(key)+' FROM CURRENT; COMMIT;')
        self._query(role,parts.restrict_prelude+parts.session_prelude+parts.suffix)
        self._query(role,'DROP ROLE '+_identifier(OPERATOR)+';')
        if self._query(role,ROLE_SQL,True) != self.source['roles'] or self._query(role,GRAPH_SQL,True) != self.source['memberships']:
            raise TargetError('ExactRestoredRoleAttributesAndGrantorGraphRequired')
        self._query(role,'ALTER DATABASE postgres OWNER TO '+_identifier(self.source['queueOwner'])+';')
        self._query(role,'CREATE DATABASE '+_identifier(self.names['database'])+' WITH OWNER '+_identifier(self.source['appOwner'])+" TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'en_US.UTF-8' LC_CTYPE 'en_US.UTF-8' LOCALE_PROVIDER icu ICU_LOCALE 'en-US';")
        self.bootstrapped = True
        return {'status':'ROLE_BOOTSTRAP_ONLY','originalGlobalsSHA256':parts.original_sha256,
            'originalBytesExecutedOnce':True,'dataOrHbaOrStorageRestoreProven':False,'phaseComplete':False}

    def cleanup(self):
        if not self.claimed: raise TargetError('ClaimedOwnedTargetRequiredBeforeCleanup')
        if self.removed or self.cleanup_attempted: raise TargetError('CleanupAlreadyConsumed')
        self.cleanup_attempted = True
        if self.pending and self.container is None:
            result = self._command('reconcile',['/usr/bin/docker','inspect','--format','{{.Id}}',self.names['container']],missing_ok=True)
            if result.returncode:
                if b'No such object: '+self.names['container'].encode() not in result.stderr:
                    raise TargetError('TargetCreationStillUnknown_NoCleanup')
                self.pending = False
            else:
                identity = result.stdout.decode('ascii').strip()
                if not re.fullmatch('[0-9a-f]{64}',identity): raise TargetError('TargetCreationStillUnknown_NoCleanup')
                self.container = identity
        if self.container is not None:
            self._inspect()
            self._command('stop',['/usr/bin/docker','stop','--time','5',self.container])
            if self._inspect()['running']: raise TargetError('OwnedTargetStillRunning_NoRemove')
            self._command('remove',['/usr/bin/docker','rm',self.container])
            absent = self._command('absence',['/usr/bin/docker','inspect','--format','{{.Id}}',self.names['container']],missing_ok=True)
            if absent.returncode == 0 or b'No such object: '+self.names['container'].encode() not in absent.stderr:
                raise TargetError('OwnedTargetRemovalNotProven')
            self.container = None; self.pending = False
        self.removed = True
        return {'status':'OWNED_CONTAINER_REMOVED','privateDataDirectoryRetained':True,
                'sourceOrForeignPathsRemoved':False,'phaseComplete':False}
