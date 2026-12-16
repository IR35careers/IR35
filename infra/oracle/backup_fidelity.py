"""Supplemental PG17 queue contents and database-configuration fidelity.

This is not a native runner, authenticator, ownership receipt, write fence or
replacement for ``verify_full_manifest``. Imports/construction do no I/O. A
native coordinator must supply live, authenticated, owner-bound snapshot
transport, independently attest the disposable cluster, and retain the existing
restore/age/containment gates. Synthetic transport results prove none of these.

Settings/defaults/definitions are hashed inside PostgreSQL, never returned as
raw values. The private manifest contains names, counts, flags and hashes only.
Sequence state is not MVCC: unchanged reads do NOT prove a writer freeze.
PG17 catalog references: postgresql.org/docs/17/catalog-pg-database.html,
catalog-pg-db-role-setting.html and catalog-pg-sequence.html.
"""
from abc import ABC, abstractmethod
from dataclasses import dataclass
import copy
import hashlib
import json
import re

from backup_snapshots import DATABASES, snapshot_command
from data_fingerprint import ALGORITHM, SETTINGS, copy_sql, identifier
from p8_restore_stream import target_names

PROTOCOL = 'pg17-backup-supplement-v1'
MAX_METADATA_BYTES = 16_000_000
MAX_COPY_BYTES = 1_000_000_000
TIMEOUT = 180
SNAPSHOT = r'[0-9A-F]{8}-[0-9A-F]{8}-[1-9][0-9]*'
HASH = r'[0-9a-f]{64}'
KINDS = frozenset(('r', 'p', 'm', 'v', 'c', 'i', 'I', 'S'))
DATA_KINDS = frozenset(('r', 'p', 'm'))
CATALOG_KINDS = ('policies', 'triggers', 'routines', 'defaultPrivileges', 'eventTriggers',
                 'types', 'extensions', 'casts', 'collations')
NON_SYSTEM = ("n.nspname NOT IN ('pg_catalog','information_schema','pg_toast') "
              "AND n.nspname !~ '^pg_(toast_)?temp_[0-9]+$'")


class FidelityError(RuntimeError):
    """Fixed diagnostic code only; never propagate transport/private output."""


@dataclass(frozen=True)
class Endpoint:
    """Fixed command identity, not evidence of native ownership or access."""
    side: str
    part: str
    snapshot: str
    token: str | None = None
    pg_bindir: str | None = None
    admin_role: str | None = None

    def __post_init__(self):
        if (type(self.side) is not str or self.side not in ('source', 'target')
                or type(self.part) is not str or self.part not in DATABASES
                or type(self.snapshot) is not str or not re.fullmatch(SNAPSHOT, self.snapshot)):
            raise FidelityError('FixedEndpointAndLiveExportedSnapshotRequired')
        if self.side == 'source':
            if self.token is not None or self.pg_bindir is not None or self.admin_role is not None:
                raise FidelityError('NoSourceTargetTokenAllowed')
        else:
            try:
                target_names(self.token)
            except Exception:
                raise FidelityError('ExactOwnedTargetTokenRequired') from None
            if (type(self.pg_bindir) is not str
                    or not re.fullmatch('/[A-Za-z0-9_./+-]{1,240}', self.pg_bindir)
                    or any(p in ('', '.', '..') for p in self.pg_bindir.split('/')[1:])
                    or not _name(self.admin_role)):
                raise FidelityError('CapturedTargetPostgresBindirAndAdminRoleRequired')

    @property
    def database(self):
        if self.side == 'source':
            return DATABASES[self.part]
        names = target_names(self.token)
        return names['database' if self.part == 'database' else 'queueDatabase']

    @property
    def command(self):
        if self.side == 'source':
            return snapshot_command(self.part)
        # Same private Unix socket / captured binary and restored admin as
        # restore_target. That fresh container has NO env-exec/env-file mount.
        return ('/usr/bin/docker', 'exec', '-i', target_names(self.token)['container'],
                self.pg_bindir + '/psql', '-XqAt', '--no-password', '-h', '/tmp',
                '-U', self.admin_role, '--dbname=' + self.database,
                '-v', 'ON_ERROR_STOP=1', '-P', 'pager=off', '-f', '-')


class SnapshotQueryTransport(ABC):
    """Integration contract; implementations must not accept arbitrary endpoints.

    ``check`` MUST validate a still-live authenticated snapshot holder AND the
    exact command/container custody AND captured pgBindir/admin role against
    the coordinator's authenticated source metadata or native owned-target
    capability, before and after every request. No boolean/status
    assertion is accepted here as native evidence. Query must execute the exact
    supplied fixed command and SQL, with bounded RAM-only stdout and redacted
    stderr, no shell/inherited credentials/connection URI. Fingerprint must use
    the existing streaming ``data_fingerprint`` algorithm, not raw row results.
    A transport exception must never include private output in this component's
    returned errors. This ABC deliberately performs no native operations.
    """
    @abstractmethod
    def check(self, endpoint):
        raise NotImplementedError

    @abstractmethod
    def query(self, endpoint, command, sql, *, timeout, maximum_bytes):
        raise NotImplementedError

    @abstractmethod
    def fingerprint(self, endpoint, command, sql, *, timeout, maximum_bytes):
        raise NotImplementedError


def _sha(expression):
    return "encode(sha256(convert_to((" + expression + ")::text,'UTF8')),'hex')"


def _acl(expression):
    """Exact NULL state + sorted grants; never hash ACL array insertion order.

    NULL and explicit empty/default ACLs remain distinct. Role OIDs become role
    names, PUBLIC remains NULL, and grantor/grantee/type/grant option all remain.
    """
    return ("jsonb_build_object('isNull'," + expression + " IS NULL,'entries',"
        "(SELECT coalesce(jsonb_agg(jsonb_build_object('grantor',pg_get_userbyid(ax.grantor),"
        "'grantee',CASE WHEN ax.grantee=0 THEN NULL ELSE pg_get_userbyid(ax.grantee) END,"
        "'privilege',ax.privilege_type,'grantable',ax.is_grantable) "
        "ORDER BY pg_get_userbyid(ax.grantor) COLLATE \"C\","
        "CASE WHEN ax.grantee=0 THEN '' ELSE pg_get_userbyid(ax.grantee) END COLLATE \"C\","
        "ax.privilege_type COLLATE \"C\",ax.is_grantable),'[]'::jsonb) "
        "FROM aclexplode(" + expression + ") ax))")


def _catalog_projection(query):
    """Hash complete stable named SQL projections before any native output."""
    rows = "coalesce(jsonb_agg(q.entry ORDER BY q.entry::text COLLATE \"C\"),'[]'::jsonb)"
    return ("(SELECT jsonb_build_object('count',count(*),'sha256'," + _sha(rows) +
            ") FROM (" + query + ") q)")


def _trigger_identity(alias):
    """Logical identity for generated FK triggers, not numeric RI names/OIDs.

    Every internal trigger must resolve to an owning relation constraint or the
    refusal count fails the manifest. Constraint definitions/relationships are
    independently hashed with their relation. User trigger names stay exact.
    """
    return ("jsonb_build_object('userName',CASE WHEN NOT " + alias + ".tgisinternal THEN " + alias + ".tgname END,"
        "'constraint',(SELECT jsonb_build_array(cn.nspname,cc.relname,con.conname) "
        "FROM pg_constraint con JOIN pg_class cc ON cc.oid=con.conrelid "
        "JOIN pg_namespace cn ON cn.oid=cc.relnamespace WHERE con.oid=" + alias + ".tgconstraint),"
        "'type'," + alias + ".tgtype,'function'," + alias + ".tgfoid::regprocedure::text)")


def _regprocedure(expression):
    return 'CASE WHEN ' + expression + '<>0 THEN ' + expression + '::regprocedure::text END'


def _type_catalog_queries():
    """PG17 logical names, never restore-dependent OIDs/physical enum numbers.

    Foundation: supabase/verification/oracle_schema_catalog.sql. Strengthened
    with all ordinary type kinds, type ACLs, domain constraints and range links.
    Generated array/composite names are inventoried, not silently discarded.
    All casts/collations are compared so a user-created cast between builtin
    types (or user-created pg_catalog collation) cannot escape a namespace filter.
    """
    functions = ','.join("'" + field + "'," + _regprocedure('t.' + field) for field in
        ('typinput', 'typoutput', 'typreceive', 'typsend', 'typmodin', 'typmodout', 'typanalyze', 'typsubscript'))
    types = ("SELECT jsonb_build_object('schema',n.nspname,'name',t.typname,'kind',t.typtype,"
        "'owner',pg_get_userbyid(t.typowner),'acl'," + _acl('t.typacl') + ","
        "'length',t.typlen,'byValue',t.typbyval,'category',t.typcategory,'preferred',t.typispreferred,"
        "'defined',t.typisdefined,'delimiter',t.typdelim,'alignment',t.typalign,'storage',t.typstorage,"
        "'notNull',t.typnotnull,'dimensions',t.typndims,'typeModifier',t.typtypmod,"
        "'base',CASE WHEN t.typbasetype<>0 THEN format_type(t.typbasetype,t.typtypmod) END,"
        "'element',CASE WHEN t.typelem<>0 THEN format_type(t.typelem,NULL) END,"
        "'array',CASE WHEN t.typarray<>0 THEN format_type(t.typarray,NULL) END,"
        "'collation',CASE WHEN t.typcollation<>0 THEN t.typcollation::regcollation::text END,"
        "'default',t.typdefault,'defaultExpression',pg_get_expr(t.typdefaultbin,0)," + functions + ","
        "'relation',CASE WHEN t.typrelid<>0 THEN t.typrelid::regclass::text END,"
        "'attributes',(SELECT coalesce(jsonb_agg(jsonb_build_object('name',a.attname,"
        "'type',format_type(a.atttypid,a.atttypmod),'notNull',a.attnotnull,"
        "'collation',CASE WHEN a.attcollation<>0 THEN a.attcollation::regcollation::text END) "
        "ORDER BY a.attnum),'[]'::jsonb) FROM pg_attribute a "
        "WHERE a.attrelid=t.typrelid AND a.attnum>0 AND NOT a.attisdropped),"
        "'labels',(SELECT coalesce(jsonb_agg(e.enumlabel ORDER BY e.enumsortorder),'[]'::jsonb) "
        "FROM pg_enum e WHERE e.enumtypid=t.oid),"
        "'domainConstraints',(SELECT coalesce(jsonb_agg(jsonb_build_object('name',con.conname,"
        "'kind',con.contype,'definition',pg_get_constraintdef(con.oid,false),'validated',con.convalidated,"
        "'deferrable',con.condeferrable,'deferred',con.condeferred,'noInherit',con.connoinherit) "
        "ORDER BY con.conname COLLATE \"C\"),'[]'::jsonb) FROM pg_constraint con WHERE con.contypid=t.oid),"
        "'range',(SELECT jsonb_build_object('range',format_type(r.rngtypid,NULL),"
        "'multirange',format_type(r.rngmultitypid,NULL),'subtype',format_type(r.rngsubtype,NULL),"
        "'collation',CASE WHEN r.rngcollation<>0 THEN r.rngcollation::regcollation::text END,"
        "'operatorClass',jsonb_build_array(onsp.nspname,opc.opcname),"
        "'canonical'," + _regprocedure('r.rngcanonical') + ",'difference'," + _regprocedure('r.rngsubdiff') +
        ") FROM pg_range r JOIN pg_opclass opc ON opc.oid=r.rngsubopc "
        "JOIN pg_namespace onsp ON onsp.oid=opc.opcnamespace WHERE r.rngtypid=t.oid OR r.rngmultitypid=t.oid)) AS entry "
        "FROM pg_type t JOIN pg_namespace n ON n.oid=t.typnamespace "
        "WHERE t.typisdefined AND t.typtype IN ('b','c','d','e','r','m') AND " + NON_SYSTEM)
    extensions = ("SELECT jsonb_build_object('name',e.extname,'version',e.extversion,"
        "'schema',n.nspname,'owner',pg_get_userbyid(e.extowner),'relocatable',e.extrelocatable,"
        "'configIsNull',e.extconfig IS NULL,'config',(SELECT coalesce(jsonb_agg(c.relid::regclass::text "
        "ORDER BY c.ord),'[]'::jsonb) FROM unnest(e.extconfig) WITH ORDINALITY c(relid,ord)),"
        "'conditions',e.extcondition,'members',(SELECT coalesce(jsonb_agg(jsonb_build_object("
        "'type',i.type,'schema',i.schema,'name',i.name,'identity',i.identity) "
        "ORDER BY i.type COLLATE \"C\",i.identity COLLATE \"C\"),'[]'::jsonb) "
        "FROM pg_depend dep CROSS JOIN LATERAL pg_identify_object(dep.classid,dep.objid,dep.objsubid) i "
        "WHERE dep.refclassid='pg_extension'::regclass AND dep.refobjid=e.oid AND dep.deptype='e')) AS entry "
        "FROM pg_extension e JOIN pg_namespace n ON n.oid=e.extnamespace")
    casts = ("SELECT jsonb_build_object('source',format_type(c.castsource,NULL),"
        "'target',format_type(c.casttarget,NULL),'function'," + _regprocedure('c.castfunc') + ","
        "'context',c.castcontext,'method',c.castmethod) AS entry FROM pg_cast c")
    collations = ("SELECT jsonb_build_object('schema',n.nspname,'name',c.collname,'encoding',c.collencoding,"
        "'owner',pg_get_userbyid(c.collowner),'provider',c.collprovider,'deterministic',c.collisdeterministic,"
        "'collate',c.collcollate,'ctype',c.collctype,'locale',c.colllocale,'icuRules',c.collicurules,"
        "'version',c.collversion) AS entry FROM pg_collation c JOIN pg_namespace n ON n.oid=c.collnamespace")
    return types, extensions, casts, collations


def _queue_catalog_sql():
    """Queue DB is NOT covered by the application's 62-table catalog gate.

    Ordinary/procedure/window routines have a reviewed PG17 deparser. Aggregate
    routines, internal triggers without an owning relation constraint, and
    non-null internal trigger WHEN clauses require another exact adapter:
    nonzero refusal counts prevent accepting omission. External trigger WHEN
    clauses are covered by pg_get_triggerdef's OLD/NEW-aware deparser, never a
    standalone pg_get_expr(tgqual,tgrelid) with the wrong relation context.
    No queue policy, trigger, routine, default privilege or event trigger is left to
    an application-only verifier. Expressions/bodies/config remain server-side.
    """
    policies = ("SELECT jsonb_build_object('schema',n.nspname,'relation',c.relname,'name',p.polname,"
        "'command',p.polcmd,'permissive',p.polpermissive,'rolesIsNull',p.polroles IS NULL,"
        "'roles',(SELECT coalesce(jsonb_agg(CASE WHEN roleid=0 THEN NULL ELSE pg_get_userbyid(roleid) END "
        "ORDER BY ord),'[]'::jsonb) FROM unnest(p.polroles) WITH ORDINALITY r(roleid,ord)),"
        "'using',pg_get_expr(p.polqual,p.polrelid),'check',pg_get_expr(p.polwithcheck,p.polrelid)) AS entry "
        "FROM pg_policy p JOIN pg_class c ON c.oid=p.polrelid JOIN pg_namespace n ON n.oid=c.relnamespace "
        "WHERE " + NON_SYSTEM)
    triggers = ("SELECT jsonb_build_object('schema',n.nspname,'relation',c.relname,'identity'," + _trigger_identity('t') + ","
        "'definition',CASE WHEN NOT t.tgisinternal THEN pg_get_triggerdef(t.oid,false) END,"
        "'enabled',t.tgenabled,'internal',t.tgisinternal,'deferrable',t.tgdeferrable,'initiallyDeferred',t.tginitdeferred,"
        "'constraintRelation',CASE WHEN t.tgconstrrelid<>0 THEN t.tgconstrrelid::regclass::text END,"
        "'constraintIndex',CASE WHEN t.tgconstrindid<>0 THEN t.tgconstrindid::regclass::text END,"
        "'parent',(SELECT jsonb_build_object('schema',pn.nspname,'relation',pc.relname,'identity'," + _trigger_identity('pt') + ") "
        "FROM pg_trigger pt JOIN pg_class pc ON pc.oid=pt.tgrelid JOIN pg_namespace pn ON pn.oid=pc.relnamespace "
        "WHERE pt.oid=t.tgparentid),'argumentCount',t.tgnargs,'arguments',encode(t.tgargs,'hex'),"
        "'columns',(SELECT coalesce(jsonb_agg(a.attname ORDER BY k.ord),'[]'::jsonb) "
        "FROM unnest(t.tgattr) WITH ORDINALITY k(num,ord) JOIN pg_attribute a ON a.attrelid=t.tgrelid AND a.attnum=k.num),"
        "'oldTable',t.tgoldtable,'newTable',t.tgnewtable) AS entry "
        "FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace "
        "WHERE " + NON_SYSTEM)
    routines = ("SELECT jsonb_build_object('schema',n.nspname,'name',p.proname,"
        "'identityArguments',pg_get_function_identity_arguments(p.oid),'kind',p.prokind,"
        "'owner',pg_get_userbyid(p.proowner),'definition',pg_get_functiondef(p.oid),"
        "'config',p.proconfig,'acl'," + _acl('p.proacl') + ") AS entry "
        "FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace "
        "WHERE p.prokind IN ('f','p','w') AND " + NON_SYSTEM)
    defaults = ("SELECT jsonb_build_object('schema',n.nspname,'owner',pg_get_userbyid(d.defaclrole),"
        "'type',d.defaclobjtype,'acl'," + _acl('d.defaclacl') + ") AS entry "
        "FROM pg_default_acl d LEFT JOIN pg_namespace n ON n.oid=d.defaclnamespace")
    events = ("SELECT jsonb_build_object('name',e.evtname,'owner',pg_get_userbyid(e.evtowner),"
        "'event',e.evtevent,'enabled',e.evtenabled,'function',e.evtfoid::regprocedure::text,"
        "'tags',e.evttags) AS entry FROM pg_event_trigger e")
    return ("jsonb_build_object(" + ','.join("'" + kind + "'," + _catalog_projection(query)
        for kind, query in zip(CATALOG_KINDS, (policies, triggers, routines, defaults, events) + _type_catalog_queries())) +
        ",'refusals',jsonb_build_object('aggregateOrUnknownRoutines',"
        "(SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace "
        "WHERE (p.prokind IS NULL OR p.prokind NOT IN ('f','p','w')) AND " + NON_SYSTEM + "),'unsupportedInternalTriggers',"
        "(SELECT count(*) FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid "
        "JOIN pg_namespace n ON n.oid=c.relnamespace WHERE t.tgisinternal AND " + NON_SYSTEM +
        " AND (t.tgqual IS NOT NULL OR NOT EXISTS (SELECT 1 FROM pg_constraint con JOIN pg_class cc ON cc.oid=con.conrelid "
        "WHERE con.oid=t.tgconstraint) OR EXISTS (SELECT 1 FROM pg_trigger pt WHERE pt.oid=t.tgparentid "
        "AND pt.tgisinternal AND NOT EXISTS (SELECT 1 FROM pg_constraint con JOIN pg_class cc ON cc.oid=con.conrelid "
        "WHERE con.oid=pt.tgconstraint)))),'unsupportedTypes',"
        "(SELECT count(*) FROM pg_type t JOIN pg_namespace n ON n.oid=t.typnamespace "
        "WHERE " + NON_SYSTEM + " AND (NOT t.typisdefined OR t.typtype NOT IN ('b','c','d','e','r','m') "
        "OR (t.typtype='c' AND NOT EXISTS (SELECT 1 FROM pg_class c WHERE c.oid=t.typrelid)) "
        "OR (t.typtype='d' AND t.typbasetype=0) "
        "OR (t.typtype IN ('r','m') AND NOT EXISTS (SELECT 1 FROM pg_range r "
        "WHERE r.rngtypid=t.oid OR r.rngmultitypid=t.oid)) "
        "OR EXISTS (SELECT 1 FROM pg_range r JOIN pg_opclass opc ON opc.oid=r.rngsubopc "
        "JOIN pg_namespace onsp ON onsp.oid=opc.opcnamespace "
        "WHERE (r.rngtypid=t.oid OR r.rngmultitypid=t.oid) AND onsp.nspname<>'pg_catalog')))))")


def _transaction(endpoint, body):
    if type(endpoint) is not Endpoint:
        raise FidelityError('FixedEndpointRequired')
    return ("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\n"
            "SET TRANSACTION SNAPSHOT '" + endpoint.snapshot + "';\n" + SETTINGS +
            " SET LOCAL row_security=off; SET LOCAL statement_timeout='180s';\n" +
            body + '\nROLLBACK;\n')


def inventory_sql(endpoint):
    """One complete bounded JSON result; no table allowlist or guessed baseline.

    Only queue relations are supplemental here. Existing full-manifest gates
    still cover the application relations; both DB configurations are captured.
    Index/composite/view definitions are inventoried, not queried as row stores.
    Foreign/unknown relation kinds remain visible and are rejected, never skipped.
    """
    if type(endpoint) is not Endpoint:
        raise FidelityError('FixedEndpointRequired')
    relation_filter = NON_SYSTEM if endpoint.part == 'queue' else 'false'
    database_metadata = ("jsonb_build_object('encoding',pg_encoding_to_char(d.encoding),"
        "'localeProvider',d.datlocprovider,'isTemplate',d.datistemplate,"
        "'allowConnections',d.datallowconn,'connectionLimit',d.datconnlimit,"
        "'tablespace',t.spcname,'collate',d.datcollate,'ctype',d.datctype,"
        "'locale',d.datlocale,'icuRules',d.daticurules,'collationVersion',d.datcollversion)")
    column_metadata = ("jsonb_build_object('name',a.attname,'type',format_type(a.atttypid,a.atttypmod),"
        "'notNull',a.attnotnull,'identity',a.attidentity,'generated',a.attgenerated,"
        "'acl'," + _acl('a.attacl') + ","
        "'collation',CASE WHEN co.oid IS NULL THEN NULL ELSE "
        "jsonb_build_array(cn.nspname,co.collname) END,"
        "'default',pg_get_expr(ad.adbin,ad.adrelid))")
    relation_metadata = ("jsonb_build_object('owner',pg_get_userbyid(c.relowner),"
        "'persistence',c.relpersistence,'acl'," + _acl('c.relacl') + ",'options',c.reloptions,"
        "'rowSecurity',c.relrowsecurity,'forceRowSecurity',c.relforcerowsecurity,"
        "'replicaIdentity',c.relreplident,'isPartition',c.relispartition,"
        "'partitionBound',pg_get_expr(c.relpartbound,c.oid),"
        "'partitionKey',CASE WHEN c.relkind='p' THEN pg_get_partkeydef(c.oid) END,"
        "'view',CASE WHEN c.relkind IN ('v','m') THEN pg_get_viewdef(c.oid,false) END,"
        "'index',CASE WHEN c.relkind IN ('i','I') THEN pg_get_indexdef(c.oid) END,"
        "'indexState',(SELECT jsonb_build_object('replicaIdentity',i.indisreplident,"
        "'valid',i.indisvalid,'ready',i.indisready,'live',i.indislive,'checkXmin',i.indcheckxmin,"
        "'primary',i.indisprimary,'unique',i.indisunique,'exclusion',i.indisexclusion,"
        "'immediate',i.indimmediate,'clustered',i.indisclustered,'nullsNotDistinct',i.indnullsnotdistinct,"
        "'attributes',i.indnatts,'keyAttributes',i.indnkeyatts) FROM pg_index i WHERE i.indexrelid=c.oid),"
        "'constraints',(SELECT coalesce(jsonb_agg(jsonb_build_array(con.conname,con.contype,"
        "con.condeferrable,con.condeferred,con.convalidated,pg_get_constraintdef(con.oid,false)) "
        "ORDER BY con.conname COLLATE \"C\"),'[]'::jsonb) FROM pg_constraint con WHERE con.conrelid=c.oid),"
        "'parents',(SELECT coalesce(jsonb_agg(jsonb_build_array(pn.nspname,pc.relname) "
        "ORDER BY pn.nspname COLLATE \"C\",pc.relname COLLATE \"C\"),'[]'::jsonb) "
        "FROM pg_inherits inh JOIN pg_class pc ON pc.oid=inh.inhparent "
        "JOIN pg_namespace pn ON pn.oid=pc.relnamespace WHERE inh.inhrelid=c.oid),"
        "'columns',(SELECT coalesce(jsonb_agg(" + column_metadata + " ORDER BY a.attnum),'[]'::jsonb) "
        "FROM pg_attribute a LEFT JOIN pg_attrdef ad ON ad.adrelid=a.attrelid AND ad.adnum=a.attnum "
        "LEFT JOIN pg_collation co ON co.oid=a.attcollation LEFT JOIN pg_namespace cn ON cn.oid=co.collnamespace "
        "WHERE a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped))")
    return _transaction(endpoint, "WITH db AS (SELECT * FROM pg_database WHERE datname=current_database()),\n"
        "rels AS (SELECT c.*,n.nspname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
        "WHERE " + relation_filter + ")\nSELECT jsonb_build_object("
        "'protocol','" + PROTOCOL + "','part','" + endpoint.part + "',"
        "'witness',jsonb_build_object('database',current_database(),"
        "'clusterSystemIdentifier',(SELECT system_identifier::text FROM pg_control_system()),"
        "'serverVersionNum',current_setting('server_version_num'),"
        "'readOnly',current_setting('transaction_read_only'),"
        "'isolation',current_setting('transaction_isolation'),'snapshotSHA256'," + _sha("'" + endpoint.snapshot + "'") + "),"
        "'database',(SELECT jsonb_build_object('name',d.datname,'owner',pg_get_userbyid(d.datdba),"
        "'metadataSHA256'," + _sha(database_metadata) + ",'aclIsNull',d.datacl IS NULL,'acl',"
        "(SELECT coalesce(jsonb_agg(jsonb_build_object('grantor',pg_get_userbyid(x.grantor),"
        "'grantee',CASE WHEN x.grantee=0 THEN NULL ELSE pg_get_userbyid(x.grantee) END,"
        "'privilege',x.privilege_type,'grantable',x.is_grantable) "
        "ORDER BY pg_get_userbyid(x.grantor) COLLATE \"C\","
        "CASE WHEN x.grantee=0 THEN '' ELSE pg_get_userbyid(x.grantee) END COLLATE \"C\","
        "x.privilege_type COLLATE \"C\",x.is_grantable),'[]'::jsonb) "
        "FROM aclexplode(coalesce(d.datacl,acldefault('d',d.datdba))) x)) "
        "FROM db d JOIN pg_tablespace t ON t.oid=d.dattablespace),"
        "'settings',(SELECT coalesce(jsonb_agg(jsonb_build_object("
        "'database',CASE WHEN s.setdatabase=0 THEN NULL ELSE d.datname END,"
        "'role',CASE WHEN s.setrole=0 THEN NULL ELSE pg_get_userbyid(s.setrole) END,"
        "'valuesIsNull',s.setconfig IS NULL,"
        "'values',(SELECT coalesce(jsonb_agg(jsonb_build_object('position',u.ord,"
        "'name',split_part(u.value,'=',1),'sha256'," + _sha('u.value') + ") ORDER BY u.ord),'[]'::jsonb) "
        "FROM unnest(s.setconfig) WITH ORDINALITY u(value,ord))) "
        "ORDER BY s.setdatabase<>0,CASE WHEN s.setrole=0 THEN '' ELSE pg_get_userbyid(s.setrole) END COLLATE \"C\"),"
        "'[]'::jsonb) FROM pg_db_role_setting s CROSS JOIN db d WHERE s.setdatabase IN (0,d.oid)),"
        "'queueCatalog'," + (_queue_catalog_sql() if endpoint.part == 'queue' else 'NULL') + ","
        "'schemas',(SELECT coalesce(jsonb_agg(jsonb_build_object('schema',n.nspname,"
        "'metadataSHA256'," + _sha("jsonb_build_object('owner',pg_get_userbyid(n.nspowner),'acl'," + _acl('n.nspacl') + ")") + ") "
        "ORDER BY n.nspname COLLATE \"C\"),'[]'::jsonb) FROM pg_namespace n WHERE " + relation_filter + "),"
        "'relations',(SELECT coalesce(jsonb_agg(jsonb_build_object('schema',c.nspname,'name',c.relname,"
        "'kind',c.relkind,'metadataSHA256'," + _sha(relation_metadata) + ","
        "'columns',(SELECT coalesce(jsonb_agg(a.attname ORDER BY a.attnum),'[]'::jsonb) FROM pg_attribute a "
        "WHERE a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped),"
        "'primaryKey',(SELECT coalesce(jsonb_agg(a.attname ORDER BY k.ord),'[]'::jsonb) "
        "FROM pg_constraint p CROSS JOIN LATERAL unnest(p.conkey) WITH ORDINALITY k(num,ord) "
        "JOIN pg_attribute a ON a.attrelid=p.conrelid AND a.attnum=k.num "
        "WHERE p.conrelid=c.oid AND p.contype='p')) "
        "ORDER BY c.nspname COLLATE \"C\",c.relname COLLATE \"C\"),'[]'::jsonb) FROM rels c),"
        "'sequenceDefinitions',(SELECT coalesce(jsonb_agg(jsonb_build_object('schema',c.nspname,'name',c.relname,"
        "'metadataSHA256'," + _sha("jsonb_build_object('type',format_type(s.seqtypid,NULL),'start',s.seqstart,"
        "'increment',s.seqincrement,'max',s.seqmax,'min',s.seqmin,'cache',s.seqcache,'cycle',s.seqcycle,"
        "'ownedBy',(SELECT coalesce(jsonb_agg(jsonb_build_array(pn.nspname,pc.relname,a.attname,dep.deptype) "
        "ORDER BY pn.nspname COLLATE \"C\",pc.relname COLLATE \"C\",a.attname COLLATE \"C\"),'[]'::jsonb) "
        "FROM pg_depend dep JOIN pg_class pc ON pc.oid=dep.refobjid "
        "JOIN pg_namespace pn ON pn.oid=pc.relnamespace JOIN pg_attribute a ON a.attrelid=pc.oid AND a.attnum=dep.refobjsubid "
        "WHERE dep.classid='pg_class'::regclass AND dep.refclassid='pg_class'::regclass "
        "AND dep.objid=c.oid AND dep.deptype IN ('a','i')))") + ") "
        "ORDER BY c.nspname COLLATE \"C\",c.relname COLLATE \"C\"),'[]'::jsonb) "
        "FROM rels c JOIN pg_sequence s ON s.seqrelid=c.oid));")


def _name(value):
    try:
        return type(value) is str and bool(value) and '\x00' not in value and len(value.encode('utf8')) <= 63
    except UnicodeError:
        return False


def _hash(value):
    return type(value) is str and re.fullmatch(HASH, value) is not None


def _keys(row, fields):
    return type(row) is dict and set(row) == set(fields.split())


def _named_rows(rows, fields):
    if type(rows) is not list:
        return False
    keys = []
    for row in rows:
        if not _keys(row, fields) or not _name(row['schema']) or not _name(row['name']):
            return False
        keys.append((row['schema'], row['name']))
    return keys == sorted(set(keys))


def _validate(value, endpoint, *, complete):
    fields = 'protocol part witness database settings schemas relations sequenceDefinitions queueCatalog'
    if complete:
        fields += ' data sequenceStates'
    if not _keys(value, fields) or value['protocol'] != PROTOCOL or value['part'] != endpoint.part:
        raise FidelityError('CompleteSupplementalManifestRequired')
    w = value['witness']
    if (not _keys(w, 'database clusterSystemIdentifier serverVersionNum readOnly isolation snapshotSHA256')
            or w['database'] != endpoint.database
            or type(w['clusterSystemIdentifier']) is not str
            or not re.fullmatch('[0-9]{15,20}', w['clusterSystemIdentifier'])
            or type(w['serverVersionNum']) is not str or not re.fullmatch('17[0-9]{4}', w['serverVersionNum'])
            or w['readOnly'] != 'on' or w['isolation'] != 'repeatable read'
            or w['snapshotSHA256'] != hashlib.sha256(endpoint.snapshot.encode()).hexdigest()):
        raise FidelityError('ActualPg17ReadOnlyImportedSnapshotWitnessRequired')
    db = value['database']
    if (not _keys(db, 'name owner metadataSHA256 aclIsNull acl') or db['name'] != endpoint.database
            or not _name(db['owner']) or not _hash(db['metadataSHA256']) or type(db['aclIsNull']) is not bool
            or type(db['acl']) is not list):
        raise FidelityError('CapturedDatabaseOwnerAclAndMetadataRequired')
    acl_keys = []
    for row in db['acl']:
        if (not _keys(row, 'grantor grantee privilege grantable') or not _name(row['grantor'])
                or row['grantee'] is not None and not _name(row['grantee'])
                or row['privilege'] not in ('CONNECT', 'CREATE', 'TEMPORARY') or type(row['grantable']) is not bool):
            raise FidelityError('ExactDatabaseAclRequired')
        acl_keys.append((row['grantor'], row['grantee'] or '', row['privilege'], row['grantable']))
    if acl_keys != sorted(set(acl_keys)):
        raise FidelityError('UniqueOrderedDatabaseAclRequired')
    if type(value['settings']) is not list:
        raise FidelityError('AllDatabaseAndRoleSettingsRequired')
    setting_keys = []
    for row in value['settings']:
        if (not _keys(row, 'database role valuesIsNull values') or row['database'] not in (None, endpoint.database)
                or row['role'] is not None and not _name(row['role']) or type(row['valuesIsNull']) is not bool
                or type(row['values']) is not list or row['valuesIsNull'] and row['values']):
            raise FidelityError('AllDatabaseAndRoleSettingsRequired')
        setting_keys.append((row['database'] is not None, row['role'] or ''))
        names = []
        for position, setting in enumerate(row['values'], 1):
            if (not _keys(setting, 'position name sha256') or type(setting['position']) is not int
                    or setting['position'] != position or not _name(setting['name'])
                    or '=' in setting['name'] or not _hash(setting['sha256'])):
                raise FidelityError('ExactOrderedHashedSettingValuesRequired')
            names.append(setting['name'])
        if len(names) != len(set(names)):
            raise FidelityError('UniqueSettingNamesRequired')
    if setting_keys != sorted(set(setting_keys)):
        raise FidelityError('UniqueOrderedDatabaseRoleSettingsRequired')
    catalog = value['queueCatalog']
    if endpoint.part == 'database':
        if catalog is not None:
            raise FidelityError('QueueCatalogMustComeFromQueueDatabase')
    else:
        if (not _keys(catalog, ' '.join(CATALOG_KINDS) + ' refusals')
                or not _keys(catalog['refusals'], 'aggregateOrUnknownRoutines unsupportedInternalTriggers unsupportedTypes')
                or any(type(count) is not int or count < 0 for count in catalog['refusals'].values())):
            raise FidelityError('CompleteQueueCatalogProjectionAndRefusalCountsRequired')
        if any(catalog['refusals'].values()):
            raise FidelityError('QueueUnsupportedRoutineTriggerOrTypeRequiresExactAdapter')
        for kind in CATALOG_KINDS:
            if (not _keys(catalog[kind], 'count sha256') or type(catalog[kind]['count']) is not int
                    or catalog[kind]['count'] < 0 or not _hash(catalog[kind]['sha256'])
                    or (catalog[kind]['count'] == 0) !=
                       (catalog[kind]['sha256'] == hashlib.sha256(b'[]').hexdigest())):
                raise FidelityError('EveryQueueCatalogCountAndHashRequired')
    schemas = value['schemas']
    if (type(schemas) is not list or any(not _keys(r, 'schema metadataSHA256')
            or not _name(r['schema']) or not _hash(r['metadataSHA256']) for r in schemas)
            or [r['schema'] for r in schemas] != sorted({r['schema'] for r in schemas})):
        raise FidelityError('CompleteOrderedSchemaInventoryRequired')
    rels = value['relations']
    if not _named_rows(rels, 'schema name kind columns primaryKey metadataSHA256'):
        raise FidelityError('CompleteOrderedRelationInventoryRequired')
    for row in rels:
        if (type(row['kind']) is not str or row['kind'] not in KINDS or row['schema'] not in {s['schema'] for s in schemas}
                or not _hash(row['metadataSHA256']) or type(row['columns']) is not list
                or not row['columns'] or any(not _name(c) for c in row['columns'])
                or len(set(row['columns'])) != len(row['columns']) or type(row['primaryKey']) is not list
                or any(not _name(c) for c in row['primaryKey']) or len(set(row['primaryKey'])) != len(row['primaryKey'])
                or not set(row['primaryKey']) <= set(row['columns'])):
            raise FidelityError('CompleteSupportedRelationColumnsAndPrimaryKeysRequired')
    sequences = {(r['schema'], r['name']) for r in rels if r['kind'] == 'S'}
    definitions = value['sequenceDefinitions']
    if (not _named_rows(definitions, 'schema name metadataSHA256')
            or any(not _hash(r['metadataSHA256']) for r in definitions)
            or {(r['schema'], r['name']) for r in definitions} != sequences):
        raise FidelityError('EveryQueueSequenceDefinitionRequired')
    if endpoint.part == 'database' and (schemas or rels or definitions):
        raise FidelityError('ApplicationRelationsRemainUnderExistingFullManifestGate')
    if complete:
        data = value['data']
        if (not _named_rows(data, 'schema name algorithm rows md5 serializedBytes')
                or {(r['schema'], r['name']) for r in data} !=
                   {(r['schema'], r['name']) for r in rels if r['kind'] in DATA_KINDS}):
            raise FidelityError('EveryQueueDataRelationFingerprintRequired')
        for row in data:
            if (row['algorithm'] != ALGORITHM or type(row['rows']) is not str
                    or not re.fullmatch('0|[1-9][0-9]*', row['rows']) or type(row['md5']) is not str
                    or not re.fullmatch('[0-9a-f]{32}', row['md5']) or type(row['serializedBytes']) is not str
                    or not re.fullmatch('[1-9][0-9]*', row['serializedBytes']) or int(row['serializedBytes']) < 21):
                raise FidelityError('CompleteFramedCopyCountsAndHashesRequired')
        states = value['sequenceStates']
        if (not _named_rows(states, 'schema name lastValueSHA256 isCalled')
                or {(r['schema'], r['name']) for r in states} != sequences
                or any(not _hash(r['lastValueSHA256']) or type(r['isCalled']) is not bool for r in states)):
            raise FidelityError('EveryQueueSequenceValueAndCalledFlagRequired')


def _request(transport, endpoint, body, *, fingerprint=False):
    if not isinstance(transport, SnapshotQueryTransport):
        raise FidelityError('OwnerBoundLiveSnapshotTransportRequired')
    try:
        if transport.check(endpoint) is not None:
            raise FidelityError('TransportCheckMustRaiseNotAssertNativeEvidence')
        method = transport.fingerprint if fingerprint else transport.query
        result = method(endpoint, endpoint.command, body, timeout=TIMEOUT,
                        maximum_bytes=MAX_COPY_BYTES if fingerprint else MAX_METADATA_BYTES)
        if transport.check(endpoint) is not None:
            raise FidelityError('TransportCheckMustRaiseNotAssertNativeEvidence')
        if fingerprint:
            return result
        if type(result) is not bytes or not 0 < len(result) <= MAX_METADATA_BYTES:
            raise FidelityError('BoundedCompleteJsonRequired')
        def unique_pairs(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise FidelityError('DuplicateJsonKeysRefused')
                result[key] = value
            return result
        return json.loads(result, object_pairs_hook=unique_pairs,
                          parse_constant=lambda _: (_ for _ in ()).throw(FidelityError('NonFiniteJsonRefused')))
    except Exception:
        raise FidelityError('SupplementalTransportFailed_RawWithheld') from None


def collect(endpoint, transport):
    """Collect only through the injected contract; returns no native PASS flag."""
    if type(endpoint) is not Endpoint:
        raise FidelityError('FixedEndpointRequired')
    result = _request(transport, endpoint, inventory_sql(endpoint))
    _validate(result, endpoint, complete=False)
    states = []
    for row in result['sequenceDefinitions']:
        relation = identifier(row['schema']) + '.' + identifier(row['name'])
        body = "SELECT jsonb_build_object('lastValueSHA256'," + _sha('last_value::text') + ",'isCalled',is_called) FROM " + relation + ';'
        state = _request(transport, endpoint, _transaction(endpoint, body))
        if not _keys(state, 'lastValueSHA256 isCalled'):
            raise FidelityError('ExactQueueSequenceStateRequired')
        states.append(dict(schema=row['schema'], name=row['name'], **state))
    data = []
    for row in result['relations']:
        if row['kind'] in DATA_KINDS:
            value = _request(transport, endpoint, _transaction(endpoint, copy_sql(row)), fingerprint=True)
            if not _keys(value, 'algorithm rows md5 serializedBytes'):
                raise FidelityError('ExactQueueFingerprintResultRequired')
            data.append(dict(schema=row['schema'], name=row['name'], **value))
    # Same-snapshot metadata drift checks cannot substitute for an external fence.
    if _request(transport, endpoint, inventory_sql(endpoint)) != result:
        raise FidelityError('SupplementalInventoryChangedDuringCollection')
    for expected in states:
        relation = identifier(expected['schema']) + '.' + identifier(expected['name'])
        body = "SELECT jsonb_build_object('lastValueSHA256'," + _sha('last_value::text') + ",'isCalled',is_called) FROM " + relation + ';'
        actual = _request(transport, endpoint, _transaction(endpoint, body))
        if actual != {key: expected[key] for key in ('lastValueSHA256', 'isCalled')}:
            raise FidelityError('NonMvccQueueSequenceChangedDuringCollection')
    result.update(data=data, sequenceStates=states)
    _validate(result, endpoint, complete=True)
    return result


def compare(source, target, *, source_endpoints, target_endpoints):
    """Exact supplemental comparison; no ignored objects/value normalization.

    ONLY the explicitly owned application target database's identity fields map
    to its fixed source name. Settings values, hashes and every object name stay
    byte-exact. Distinct cluster witnesses are mandatory, not ownership proof.
    Existing authenticated full-manifest and native gates remain mandatory.
    """
    if (source is target or type(source) is not dict or type(target) is not dict
            or set(source) != set(DATABASES) or set(target) != set(DATABASES)
            or type(source_endpoints) is not dict or type(target_endpoints) is not dict
            or set(source_endpoints) != set(DATABASES) or set(target_endpoints) != set(DATABASES)):
        raise FidelityError('TwoIndependentCompleteDatabaseSupplementsRequired')
    for side, endpoints, values in (('source', source_endpoints, source), ('target', target_endpoints, target)):
        for part in DATABASES:
            endpoint = endpoints[part]
            if type(endpoint) is not Endpoint or endpoint.side != side or endpoint.part != part:
                raise FidelityError('ExactSourceAndOwnedTargetBindingsRequired')
            _validate(values[part], endpoint, complete=True)
        if len({values[p]['witness']['clusterSystemIdentifier'] for p in DATABASES}) != 1:
            raise FidelityError('OneClusterPerSideRequired')
    if (len({e.token for e in target_endpoints.values()}) != 1
            or len({(e.pg_bindir, e.admin_role) for e in target_endpoints.values()}) != 1
            or source['database']['witness']['clusterSystemIdentifier'] == target['database']['witness']['clusterSystemIdentifier']):
        raise FidelityError('IndependentSingleOwnedTargetClusterRequired')
    reports = {}
    for part in DATABASES:
        expected, actual = copy.deepcopy(source[part]), copy.deepcopy(target[part])
        expected.pop('witness'); actual.pop('witness')
        actual['database']['name'] = source_endpoints[part].database
        for setting in actual['settings']:
            if setting['database'] == target_endpoints[part].database:
                setting['database'] = source_endpoints[part].database
        if expected != actual:
            raise FidelityError('SupplementalMismatch_' + part)
        encoded = json.dumps(expected, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()
        reports[part] = {'database': source_endpoints[part].database,
            'schemas': len(expected['schemas']), 'relations': len(expected['relations']),
            'dataRelations': len(expected['data']), 'sequences': len(expected['sequenceStates']),
            'databaseAclEntries': len(expected['database']['acl']), 'settingScopes': len(expected['settings']),
            'settings': sum(len(row['values']) for row in expected['settings']),
            'queueCatalogObjects': (sum(expected['queueCatalog'][kind]['count'] for kind in CATALOG_KINDS)
                                    if expected['queueCatalog'] is not None else 0),
            'sha256': hashlib.sha256(encoded).hexdigest()}
    return {'status': 'SUPPLEMENTAL_MATCH', 'databases': reports,
            'nativeOwnershipProven': False, 'writerFreezeProven': False,
            'sourceAgeAuthenticityVerified': False, 'fullVerificationPassed': False,
            'phaseComplete': False, 'rawRowsOrSettingValuesPrinted': False}
