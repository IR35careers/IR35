"""Mock-only owned target/bootstrap checks; no Docker, data or restore proof."""
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import restore_target as target
from globals_boundary import partition_globals

TOKEN = '20261203t010203z_1234abcd'
CID = 'b'*64
IMAGE_ID = 'sha256:'+'c'*64
PRIVATE = 'PUBLIC_PRIVATE_ROLE_HASH_SENTINEL'


def globals_body(expiry=None):
    validity = b'' if expiry is None else b" VALID UNTIL '"+expiry.encode()+b"'"
    return (b'\\restrict PublicOnlyKey123\nSET default_transaction_read_only = off;\n'
            b"SET client_encoding = 'UTF8';\nSET standard_conforming_strings = on;\n"
            b'CREATE ROLE anon;\nALTER ROLE anon WITH NOSUPERUSER NOLOGIN;\n'
            b'CREATE ROLE postgres;\nALTER ROLE postgres WITH SUPERUSER LOGIN PASSWORD '
            + b"'"+PRIVATE.encode()+b"'"+validity+b';\n'
            b'GRANT anon TO postgres WITH ADMIN FALSE, INHERIT TRUE, SET TRUE GRANTED BY postgres;\n'
            b'\\unrestrict PublicOnlyKey123\n')


def metadata(expiry=None):
    def role(name, admin):
        return {'rolname':name,'rolsuper':admin,'rolinherit':True,'rolcreaterole':admin,
            'rolcreatedb':admin,'rolcanlogin':admin,'rolreplication':admin,'rolbypassrls':admin,
            'rolconnlimit':-1,'rolpassword':PRIVATE if admin else None,
            'rolvaliduntil':expiry if admin else None,'rolconfig':['search_path=$user, public'] if admin else None,
            'comment':"public ' role comment" if admin else None}
    return {'image':target.PINNED_IMAGE,'imageId':IMAGE_ID,'platform':'linux/arm64',
        'postgresUid':os.getuid(),'postgresGid':os.getgid(),'pgBindir':'/usr/lib/postgresql/17/bin',
        'serverVersionNum':170006,'clusterSystemIdentifier':'1234567890123456789','bootstrapRole':'postgres',
        'appLocale':copy.deepcopy(target.LOCALE),'queueLocale':copy.deepcopy(target.LOCALE),
        'appOwner':'postgres','queueOwner':'postgres','roles':[role('anon',False),role('postgres',True)],
        'memberships':[{'role':'anon','member':'postgres','grantor':'postgres','admin_option':False,
                        'inherit_option':True,'set_option':True}],
        'globalsSHA256':hashlib.sha256(globals_body(expiry)).hexdigest(),
        'roleSecurityLabels':[],'roleDatabaseSettings':[],'preloadLibraries':'pg_stat_statements',
        'roleProjectionSession':copy.deepcopy(target.ROLE_PROJECTION_SESSION)}


class Docker:
    def __init__(self, owner):
        self.owner=owner;self.calls=[];self.exists=False;self.running=False
        self.override={};self.ambiguous=False;self.graph_mismatch=False
    def inspect(self):
        source=self.owner.source
        return {'id':CID,'name':'/'+self.owner.names['container'],'image':IMAGE_ID,
            'labels':{target.LABEL:TOKEN},'user':str(source['postgresUid'])+':'+str(source['postgresGid']),
            'entrypoint':['/bin/sleep'],'cmd':['infinity'],'network':'none','ports':{},'readonly':True,
            'privileged':False,'caps':['ALL'],'security':['no-new-privileges:true'],
            'capAdd':None,'pids':128,'pidMode':'','ipcMode':'private','utsMode':'','cgroupMode':'private',
            'devices':None,'deviceRequests':None,'deviceRules':None,
            'tmpfs':{'/tmp':'rw,nosuid,nodev,noexec,size=64m,mode=1777'},
            'memory':3*1024**3,'mounts':[{'Type':'bind','Source':str(self.owner.data),
                'Destination':'/restore/data','RW':True}],'running':self.running}|self.override
    def run(self,args,*,input=None,**kwargs):
        self.calls.append((args,input,kwargs))
        stdout=b'';stderr=b'';code=0
        if args[1:3] == ['image','inspect']:
            stdout=json.dumps({'id':IMAGE_ID,'digests':[target.REPO_DIGEST],'os':'linux','arch':'arm64'}).encode()
        elif args[1] == 'create':
            self.exists=True
            if self.ambiguous: raise subprocess.TimeoutExpired('public-creation-fixture',1)
            stdout=CID.encode()+b'\n'
        elif args[1] == 'inspect':
            if not self.exists: code=1;stderr=b'No such object: '+self.owner.names['container'].encode()
            elif args[3] == '{{.Id}}': stdout=CID.encode()
            else: stdout=json.dumps(self.inspect()).encode()
        elif args[1] == 'start': self.running=True
        elif args[1] == 'stop': self.running=False
        elif args[1] == 'rm': self.exists=False
        elif args[1] == 'exec':
            if args[-2:] == ['pg_config','--bindir']: stdout=self.owner.source['pgBindir'].encode()
            elif input is not None:
                text=input.decode()
                if "json_build_object('version'" in text:
                    stdout=json.dumps({'version':170006,'encoding':'UTF8','cluster':'9876543210123456789',
                        'bootstrap':target.BOOTSTRAP,'collation':target.LOCALE['collation']}).encode()
                elif text == target.ROLE_SQL: stdout=json.dumps(self.owner.source['roles']).encode()
                elif text == target.GRAPH_SQL:
                    stdout=json.dumps([] if self.graph_mismatch else self.owner.source['memberships']).encode()
                elif text.startswith('SELECT rolvaliduntil IS NULL'): stdout=b't\n'
        else: raise AssertionError('Unexpected mock-only Docker action')
        return subprocess.CompletedProcess(args,code,stdout,stderr)


class RestoreTargetTests(unittest.TestCase):
    def setUp(self):
        self.temporary=tempfile.TemporaryDirectory();self.addCleanup(self.temporary.cleanup)
        self.base=Path(self.temporary.name).resolve();self.base.chmod(0o700)
        self.base_patch=patch.object(target,'BASE',self.base);self.base_patch.start();self.addCleanup(self.base_patch.stop)
        self.records={}
    def record(self,name,value):
        if name in self.records: raise FileExistsError('Exclusive public test journal')
        self.records[name]=copy.deepcopy(value)
    def owner(self,expiry=None):
        return target.RestoreTarget(TOKEN,metadata(expiry),self.record)
    def create(self,expiry=None):
        owner=self.owner(expiry);docker=Docker(owner)
        with patch.object(subprocess,'run',side_effect=docker.run): owner.create()
        return owner,docker

    def test_constructor_is_inert_and_copies_source_metadata(self):
        source=metadata()
        with patch.object(subprocess,'run') as run,patch.object(Path,'mkdir') as mkdir:
            owner=target.RestoreTarget(TOKEN,source,self.record)
            source['roles'][1]['rolpassword']='changed only caller'
            self.assertEqual(owner.source['roles'][1]['rolpassword'],PRIVATE)
            run.assert_not_called();mkdir.assert_not_called()

    def test_missing_metadata_locale_uid_image_and_unsupported_role_metadata_refused(self):
        variations=({'image':'postgres:17'},{'platform':'linux/amd64'},{'postgresUid':0},
            {'postgresGid':True},{'pgBindir':'/usr/../bin'},{'roleSecurityLabels':[{'x':'unsupported'}]},
            {'roleDatabaseSettings':[{'x':'unsupported'}]},{'appLocale':{}},{'serverVersionNum':180001},
            {'preloadLibraries':'bad; /bin/sh'})
        with patch.object(subprocess,'run') as run,patch.object(Path,'mkdir') as mkdir:
            for changes in variations:
                with self.subTest(field=next(iter(changes))),self.assertRaises(target.TargetError):
                    target.RestoreTarget(TOKEN,metadata()|changes,self.record)
            source=metadata();source.pop('queueLocale')
            with self.assertRaises(target.TargetError): target.RestoreTarget(TOKEN,source,self.record)
            source=metadata();source['roles'][0]['rolsuper']=True
            with self.assertRaises(target.TargetError): target.RestoreTarget(TOKEN,source,self.record)
            run.assert_not_called();mkdir.assert_not_called()

    def test_fresh_creation_matches_locale_source_uid_and_does_not_use_vendor_entrypoint(self):
        owner,docker=self.create()
        create=next(args for args,_,_ in docker.calls if args[1]=='create')
        self.assertIn('--pull=never',create)
        self.assertEqual(create[create.index('--entrypoint')+1],'/bin/sleep')
        self.assertEqual(create[create.index('--network')+1],'none')
        self.assertEqual(create[create.index('--memory')+1],'3g')
        self.assertEqual(create.count('--mount'),1)
        self.assertEqual(create[create.index('--mount')+1],'type=bind,src='+str(owner.data)+',dst=/restore/data')
        for forbidden in ('--env-file','--publish','-p','--privileged','/var/run/docker.sock'):
            self.assertNotIn(forbidden,create)
        init=next(args for args,_,_ in docker.calls if any(value.endswith('/initdb') for value in args))
        for option in ('--encoding=UTF8','--locale-provider=icu','--icu-locale=en-US',
                       '--lc-collate=en_US.UTF-8','--lc-ctype=en_US.UTF-8','--auth-local=trust','--auth-host=reject'):
            self.assertIn(option,init)
        self.assertEqual(list((owner.root/'client-home/docker').iterdir()),[])
        self.assertEqual(owner.container,CID)
        for args,body,kwargs in docker.calls:
            self.assertEqual(set(kwargs['env']),{'PATH','LANG','LC_ALL','HOME','DOCKER_CONFIG'})
            self.assertNotIn(PRIVATE,repr(args))

    def test_existing_target_path_or_repeated_create_cannot_be_replayed(self):
        owner=self.owner();owner.root.mkdir()
        with patch.object(subprocess,'run') as run:
            with self.assertRaises(FileExistsError): owner.create()
            with self.assertRaises(target.TargetError): owner.create()
            run.assert_not_called()

    def test_ambiguous_create_is_reconciled_by_name_without_second_create(self):
        owner=self.owner();docker=Docker(owner);docker.ambiguous=True
        with patch.object(subprocess,'run',side_effect=docker.run):
            with self.assertRaises(target.TargetError): owner.create()
            self.assertTrue(owner.pending);self.assertIsNone(owner.container)
            report=owner.cleanup()
        self.assertEqual(sum(args[1]=='create' for args,_,_ in docker.calls),1)
        self.assertTrue(report['privateDataDirectoryRetained'])
        self.assertTrue(owner.data.exists())
        self.assertFalse(docker.exists)

    def test_foreign_image_mount_or_label_never_gets_stopped_or_removed(self):
        owner,docker=self.create();docker.override={'labels':{target.LABEL:'foreign'}}
        before=len(docker.calls)
        with patch.object(subprocess,'run',side_effect=docker.run),self.assertRaises(target.TargetError): owner.cleanup()
        self.assertFalse(any(args[1] in ('stop','rm') for args,_,_ in docker.calls[before:]))
        self.assertTrue(docker.exists)

    def test_host_symlink_replacement_refused_before_any_cleanup_command(self):
        owner,docker=self.create()
        owner.data.rename(owner.root/'original-data')
        owner.data.symlink_to(owner.root/'original-data',target_is_directory=True)
        with patch.object(subprocess,'run') as run,self.assertRaises(target.TargetError): owner.cleanup()
        run.assert_not_called()

    def test_globals_prefix_swap_and_suffix_preserve_bytes_roles_and_null_expiry(self):
        owner,docker=self.create();body=globals_body()
        parts=partition_globals(body,bootstrap_role='postgres',tool_version='pg_dumpall (PostgreSQL) 17.6')
        with patch.object(subprocess,'run',side_effect=docker.run): report=owner.restore_globals(body,'pg_dumpall (PostgreSQL) 17.6')
        sql=[value for _,value,_ in docker.calls if value is not None]
        self.assertEqual(sql.count(parts.prefix),1)
        self.assertEqual(sql.count(parts.restrict_prelude+parts.session_prelude+parts.suffix),1)
        swap=next(value for value in sql if b'DROP ROLE "postgres";' in value)
        self.assertIn(b'ALTER ROLE "ir35_restore_bootstrap" RENAME TO "postgres";',swap)
        reapply=next(value for value in sql if b'CONNECTION LIMIT' in value)
        self.assertNotIn(b'VALID UNTIL',reapply)
        self.assertIn(PRIVATE.encode(),reapply)
        self.assertFalse(report['phaseComplete']);self.assertFalse(report['dataOrHbaOrStorageRestoreProven'])
        self.assertNotIn(PRIVATE,json.dumps(self.records))
        self.assertTrue(owner.bootstrapped)
        for value in sql:
            for forbidden in (b'UPDATE pg_authid',b'UPDATE pg_roles',b'DROP OWNED',b'CASCADE'):
                self.assertNotIn(forbidden,value)

    def test_timestamp_expiry_is_reapplied_exactly_and_no_second_globals_restore(self):
        expiry='2028-12-01 00:00:00+00';owner,docker=self.create(expiry)
        with patch.object(subprocess,'run',side_effect=docker.run):
            owner.restore_globals(globals_body(expiry),'pg_dumpall (PostgreSQL) 17.6')
            with self.assertRaises(target.TargetError): owner.restore_globals(globals_body(expiry),'pg_dumpall (PostgreSQL) 17.6')
        reapply=next(value for _,value,_ in docker.calls if value is not None and b'CONNECTION LIMIT' in value)
        self.assertIn(b"VALID UNTIL '2028-12-01 00:00:00+00'",reapply)

    def test_digest_or_membership_mismatch_is_hard_failure_not_a_restored_pass(self):
        owner,docker=self.create()
        with patch.object(subprocess,'run') as run,self.assertRaises(target.TargetError): owner.restore_globals(b'changed','pg_dumpall (PostgreSQL) 17.6')
        run.assert_not_called()
        docker.graph_mismatch=True
        with patch.object(subprocess,'run',side_effect=docker.run),self.assertRaises(target.TargetError):
            owner.restore_globals(globals_body(),'pg_dumpall (PostgreSQL) 17.6')
        self.assertFalse(owner.bootstrapped)

    def test_cleanup_checks_absence_and_keeps_private_data_for_separate_disposal(self):
        owner,docker=self.create()
        with patch.object(subprocess,'run',side_effect=docker.run): report=owner.cleanup()
        self.assertEqual(report['status'],'OWNED_CONTAINER_REMOVED')
        self.assertTrue(owner.root.exists());self.assertTrue(owner.data.exists())
        self.assertIsNone(owner.container)
        with self.assertRaises(target.TargetError): owner.cleanup()

    def test_unexpected_privileges_or_tmpfs_refuse_cleanup_without_stopping(self):
        for override in ({'privileged':True},{'caps':[]},{'security':[]},
                         {'tmpfs':{'/tmp':'size=1g'}},{'memory':4*1024**3}):
            with self.subTest(field=next(iter(override))):
                self.records={}
                owner,docker=self.create()
                docker.override=override;before=len(docker.calls)
                with patch.object(subprocess,'run',side_effect=docker.run),self.assertRaises(target.TargetError): owner.cleanup()
                self.assertFalse(any(args[1] in ('stop','rm') for args,_,_ in docker.calls[before:]))
                # Each subcase owns a different physical base; no failed native
                # target is silently reused or deleted to obtain another slot.
                self.base_patch.stop()
                new=tempfile.TemporaryDirectory();self.addCleanup(new.cleanup)
                self.base=Path(new.name).resolve();self.base.chmod(0o700)
                self.base_patch=patch.object(target,'BASE',self.base);self.base_patch.start();self.addCleanup(self.base_patch.stop)

    def test_only_owned_bind_and_optional_explicit_private_tmpfs_mount_are_accepted(self):
        owner,docker=self.create();original=docker.inspect()['mounts']
        docker.override={'mounts':original+[{'Type':'tmpfs','Source':'','Destination':'/tmp','RW':True}]}
        with patch.object(subprocess,'run',side_effect=docker.run): self.assertTrue(owner._inspect()['running'])
        for mounts in (original+[{'Type':'bind','Source':'/var/run/docker.sock','Destination':'/socket','RW':True}],
                       [{'Type':'bind','Source':'/opt/ir35/data/postgres','Destination':'/restore/data','RW':True}],
                       original+[{'Type':'tmpfs','Source':'','Destination':'/run/shared','RW':True}]):
            docker.override={'mounts':mounts}
            with patch.object(subprocess,'run',side_effect=docker.run),self.assertRaises(target.TargetError): owner._inspect()

    def test_wrong_native_image_metadata_prevents_container_creation(self):
        owner=self.owner();docker=Docker(owner)
        def respond(args,**kwargs):
            if args[1:3] == ['image','inspect']:
                return subprocess.CompletedProcess(args,0,json.dumps({'id':IMAGE_ID,'digests':[target.REPO_DIGEST],
                    'os':'linux','arch':'amd64'}).encode(),b'')
            return docker.run(args,**kwargs)
        with patch.object(subprocess,'run',side_effect=respond),self.assertRaises(target.TargetError): owner.create()
        self.assertFalse(any(args[1]=='create' for args,_,_ in docker.calls))
        self.assertFalse(owner.pending)

    def test_removal_must_be_read_back_absent_and_failed_cleanup_is_not_replayed(self):
        owner,docker=self.create()
        def respond(args,**kwargs):
            if args[1] == 'rm':
                docker.calls.append((args,None,kwargs))
                return subprocess.CompletedProcess(args,0,b'',b'')
            return docker.run(args,**kwargs)
        with patch.object(subprocess,'run',side_effect=respond):
            with self.assertRaisesRegex(target.TargetError,'^OwnedTargetRemovalNotProven$'): owner.cleanup()
            with self.assertRaisesRegex(target.TargetError,'^CleanupAlreadyConsumed$'): owner.cleanup()
        self.assertFalse(owner.removed)
        self.assertEqual(sum(args[1]=='rm' for args,_,_ in docker.calls),1)

    def test_mutating_source_or_role_preloads_are_refused_before_io(self):
        with patch.object(subprocess,'run') as run,patch.object(Path,'mkdir') as mkdir:
            for preload in ('pg_cron','pg_net','timescaledb','pg_stat_statements,pg_cron','pgaudit'):
                with self.subTest(preload=preload),self.assertRaises(target.TargetError):
                    target.RestoreTarget(TOKEN,metadata()|{'preloadLibraries':preload},self.record)
            for key in ('session_preload_libraries','local_preload_libraries','shared_preload_libraries'):
                source=metadata();source['roles'][1]['rolconfig']=[key+'=pg_cron']
                with self.assertRaises(target.TargetError): target.RestoreTarget(TOKEN,source,self.record)
            run.assert_not_called();mkdir.assert_not_called()

    def test_role_projection_requires_source_utc_iso_and_statistics_do_not_record_private_sql(self):
        source=metadata();source['roleProjectionSession']={'TimeZone':'Europe/London','DateStyle':'SQL, DMY'}
        with patch.object(subprocess,'run') as run,self.assertRaises(target.TargetError): target.RestoreTarget(TOKEN,source,self.record)
        run.assert_not_called()
        self.assertTrue(target.ROLE_SQL.startswith("SET TIME ZONE 'UTC'; SET DateStyle = 'ISO, YMD';"))
        owner,docker=self.create()
        postgres=next(args for args,_,_ in docker.calls if any(value.endswith('/postgres') for value in args))
        self.assertIn('pg_stat_statements.track=none',postgres)
        self.assertIn('pg_stat_statements.save=off',postgres)

    def test_host_namespace_capability_device_or_pid_escape_metadata_is_rejected(self):
        owner,docker=self.create()
        for override in ({'pidMode':'host'},{'ipcMode':'host'},{'utsMode':'host'},{'cgroupMode':'host'},
                         {'pids':0},{'capAdd':['SYS_ADMIN']},{'devices':[{'PathOnHost':'/dev/sda'}]},
                         {'deviceRequests':[{}]},{'deviceRules':['a *:* rwm']}):
            docker.override=override
            with self.subTest(field=next(iter(override))),patch.object(subprocess,'run',side_effect=docker.run),self.assertRaises(target.TargetError):
                owner._inspect()


if __name__=='__main__': unittest.main()
