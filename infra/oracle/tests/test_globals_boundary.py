"""Public PG17-shaped fixtures only; no SQL executor or native restore proof."""
import contextlib
import dataclasses
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import sys
import types
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import globals_boundary as boundary


KEY = b'PublicRecordedFixtureKey0123456789'
ROLE = 'source_admin'
VERSION = 'pg_dumpall (PostgreSQL) 17.6'
SOURCE = Path(boundary.__file__).read_bytes()
BLOCKED = []
GUARD = [False]


def _audit(event, args):
    if GUARD[0] and (event == 'open' or event.startswith(('socket.', 'subprocess.'))
                     or event in ('os.system', 'os.fork', 'os.exec', 'os.spawn', 'os.remove',
                                  'os.mkdir', 'os.rename', 'os.rmdir', 'os.chdir', 'os.putenv')):
        BLOCKED.append(event)
        raise AssertionError('PurePartitionMustNotPerformIO')


sys.addaudithook(_audit)


@contextlib.contextmanager
def pure():
    previous = GUARD[0]
    GUARD[0] = True
    try:
        yield
    finally:
        GUARD[0] = previous


def fixture(roles=None, suffix=None, *, key=KEY, newline=b'\n', settings=None):
    if roles is None:
        roles = (b'CREATE ROLE source_admin;\n'
                 b"ALTER ROLE source_admin WITH SUPERUSER INHERIT CREATEROLE CREATEDB LOGIN REPLICATION BYPASSRLS PASSWORD 'PUBLIC_FAKE_HASH';\n"
                 b'CREATE ROLE app_user;\n'
                 b'ALTER ROLE app_user WITH NOSUPERUSER INHERIT NOCREATEROLE NOCREATEDB LOGIN NOREPLICATION NOBYPASSRLS;\n')
    if suffix is None:
        suffix = b'GRANT app_user TO source_admin WITH ADMIN OPTION, INHERIT TRUE GRANTED BY source_admin;\n'
    if settings is None:
        settings = (b'SET default_transaction_read_only = off;\n'
                    b"SET client_encoding = 'UTF8';\n"
                    b'SET standard_conforming_strings = on;\n')
    body = (b'--\n-- PostgreSQL database cluster dump\n--\n\n'
            + b'\\restrict ' + key + b'\n\n' + settings + b'\n-- Roles\n' + roles
            + b'\n-- Role memberships\n' + suffix + b'\n\\unrestrict ' + key
            + b'\n\n--\n-- PostgreSQL database cluster dump complete\n--\n')
    return body.replace(b'\n', newline)


class GlobalsBoundaryTests(unittest.TestCase):
    def partition(self, body, role=ROLE, version=VERSION):
        with pure():
            return boundary.partition_globals(body, bootstrap_role=role, tool_version=version)

    def rejected(self, body, code=None, role=ROLE, version=VERSION):
        with self.assertRaises(boundary.BoundaryError) as error:
            self.partition(body, role, version)
        if code:
            self.assertEqual(str(error.exception), code)
        self.assertNotIn('PUBLIC_FAKE', str(error.exception))
        self.assertNotIn(KEY.decode(), repr(error.exception))
        return error.exception

    def test_actual_pg17_order_splits_before_first_membership(self):
        body = fixture()
        result = self.partition(body)
        self.assertEqual(result.prefix + result.suffix, body)
        self.assertTrue(result.suffix.startswith(b'GRANT app_user'))
        self.assertEqual(result.role_count, 2)
        self.assertEqual(result.boundary_kind, 'membership')
        self.assertEqual(result.statement_count, 8)
        self.assertEqual(result.prefix_statement_count, 7)
        self.assertEqual(result.original_sha256, hashlib.sha256(body).hexdigest())

    def test_result_is_partition_only_not_native_or_authentication_proof(self):
        result = self.partition(fixture())
        summary = result.summary()
        self.assertEqual(summary['status'], 'PARTITION_ONLY')
        self.assertIs(summary['nativeProof'], False)
        self.assertNotIn('authenticated', summary)
        self.assertEqual(summary['original']['bytes'], len(fixture()))
        self.assertEqual(set(summary), {'status', 'nativeProof', 'original', 'prefix', 'suffix',
                                       'restrictPrelude', 'sessionPrelude', 'statements',
                                       'prefixStatements', 'roles', 'boundaryKind'})

    def test_restrict_and_original_sets_available_for_second_session(self):
        result = self.partition(fixture())
        self.assertEqual(result.restrict_prelude, b'\\restrict ' + KEY + b'\n')
        self.assertEqual(result.session_prelude,
                         b"SET default_transaction_read_only = off;\nSET client_encoding = 'UTF8';\n"
                         b'SET standard_conforming_strings = on;\n')
        self.assertNotIn(b'CREATE', result.session_prelude)
        self.assertTrue(result.suffix.endswith(b'--\n'))

    def test_comment_markers_and_grant_text_do_not_split(self):
        roles = (b'/* GRANT evil TO source_admin; /* nested ; */ still comment */\n'
                 b'CREATE ROLE source_admin;\n'
                 b"ALTER ROLE source_admin SET application_name TO 'GRANT x TO y; -- Role memberships';\n"
                 b"COMMENT ON ROLE source_admin IS 'poisoned marker\n-- Role memberships\nGRANT x TO y;';\n")
        result = self.partition(fixture(roles))
        self.assertIn(b'poisoned marker', result.prefix)
        self.assertTrue(result.suffix.startswith(b'GRANT app_user'))

    def test_quoted_role_and_doubled_quotes_and_semicolon(self):
        role = 'a"b;GRANT user'
        result = self.partition(fixture(b'CREATE ROLE "a""b;GRANT user";\n'
                                        b'ALTER ROLE "a""b;GRANT user" WITH SUPERUSER;\n'), role)
        self.assertEqual(result.role_count, 1)
        self.assertTrue(result.suffix.startswith(b'GRANT'))

    def test_ascii_unquoted_identifier_folding_not_unicode_casefold(self):
        result = self.partition(fixture(b'CREATE ROLE SOURCE_ADMIN;\n'))
        self.assertEqual(result.role_count, 1)
        self.partition(fixture('CREATE ROLE "İ";\n'.encode()), 'İ')

    def test_doubled_ordinary_quotes_do_not_end_statement(self):
        roles = b"CREATE ROLE source_admin;\nCOMMENT ON ROLE source_admin IS 'it''s ; GRANT x TO y;';\n"
        self.partition(fixture(roles))

    def test_e_strings_and_escaped_backslashes_and_quotes(self):
        roles = (b'CREATE ROLE source_admin;\n'
                 + rb"COMMENT ON ROLE source_admin IS E'backslash \\ quote \' ; GRANT x TO y;';" + b'\n')
        self.partition(fixture(roles))

    def test_standard_strings_off_backslash_quoted_semicolon(self):
        settings = (b'SET default_transaction_read_only = off;\n'
                    b"SET client_encoding = 'UTF8';\n"
                    b'SET standard_conforming_strings = off;\nSET escape_string_warning = off;\n')
        roles = (b'CREATE ROLE source_admin;\n'
                 + rb"COMMENT ON ROLE source_admin IS 'quote \' ; GRANT x TO y;';" + b'\n')
        result = self.partition(fixture(roles, settings=settings))
        self.assertIn(b'SET standard_conforming_strings = off;', result.session_prelude)

    def test_dollar_quoted_literals_with_quoted_fake_meta(self):
        for quote in (b'$$', b'$tag$', b'$_tag9$'):
            with self.subTest(quote=quote):
                roles = (b'CREATE ROLE source_admin;\nCOMMENT ON ROLE source_admin IS ' + quote
                         + b"; ' \\! PUBLIC_FAKE_TOKEN\nGRANT x TO y;" + quote + b';\n')
                self.partition(fixture(roles))

    def test_crlf_dump_bytes_are_exact_and_restrict_line_keeps_crlf(self):
        body = fixture(newline=b'\r\n')
        result = self.partition(body)
        self.assertEqual(result.prefix + result.suffix, body)
        self.assertEqual(result.restrict_prelude, b'\\restrict ' + KEY + b'\r\n')
        self.assertIn(b'\r\n', result.prefix)

    def test_no_memberships_boundary_is_original_unrestrict(self):
        result = self.partition(fixture(suffix=b''))
        self.assertEqual(result.boundary_kind, 'end-of-globals')
        self.assertTrue(result.suffix.startswith(b'\\unrestrict '))

    def test_parameter_acl_and_table_space_boundaries(self):
        examples = [(b'REVOKE ALL ON PARAMETER "a.b" FROM PUBLIC;\n', 'parameter-acl'),
                    (b'GRANT SET ON PARAMETER "a.b" TO source_admin;\n', 'parameter-acl'),
                    (b"CREATE TABLESPACE owned_space OWNER source_admin LOCATION '/public/synthetic';\n", 'tablespace'),
                    (b'SET SESSION AUTHORIZATION source_admin;\nGRANT SET ON PARAMETER "a.b" TO app_user;\nRESET SESSION AUTHORIZATION;\n', 'acl-session')]
        for suffix, kind in examples:
            with self.subTest(kind=kind):
                result = self.partition(fixture(suffix=suffix))
                self.assertEqual(result.boundary_kind, kind)
                self.assertTrue(result.suffix.startswith(suffix))

    def test_role_security_labels_and_global_tablespace_suffix(self):
        roles = (b'CREATE ROLE source_admin;\n'
                 b"SECURITY LABEL FOR public_provider ON ROLE source_admin IS 'public; GRANT';\n")
        suffix = (b"CREATE TABLESPACE own OWNER source_admin LOCATION '/public/synthetic';\n"
                  b'ALTER TABLESPACE own SET (random_page_cost=1);\n'
                  b"COMMENT ON TABLESPACE own IS 'public';\n"
                  b"SECURITY LABEL FOR public_provider ON TABLESPACE own IS 'public';\n"
                  b'GRANT ALL ON TABLESPACE own TO app_user;\n')
        self.partition(fixture(roles, suffix))

    def test_extra_role_definition_after_boundary_rejected(self):
        for statement in (b'CREATE ROLE later;', b'ALTER ROLE source_admin WITH LOGIN;',
                          b"COMMENT ON ROLE source_admin IS 'late';",
                          b"SECURITY LABEL FOR p ON ROLE source_admin IS 'late';"):
            with self.subTest(statement=statement[:10]):
                self.rejected(fixture(suffix=b'GRANT app_user TO source_admin;\n' + statement + b'\n'),
                              'RoleDefinitionAfterGlobalsBoundary')

    def test_premature_boundary_before_bootstrap_cannot_be_accepted(self):
        self.rejected(fixture(b'GRANT app_user TO source_admin;\nCREATE ROLE source_admin;\n'),
                      'RoleDefinitionAfterGlobalsBoundary')

    def test_duplicate_bootstrap_or_other_role_rejected(self):
        self.rejected(fixture(b'CREATE ROLE source_admin;\nCREATE ROLE SOURCE_ADMIN;\n'), 'DuplicateRoleDefinition')
        self.rejected(fixture(b'CREATE ROLE source_admin;\nCREATE ROLE app_user;\nCREATE ROLE app_user;\n'),
                      'DuplicateRoleDefinition')

    def test_missing_bootstrap_or_definition_before_create_rejected(self):
        self.rejected(fixture(b'CREATE ROLE other;\n'), 'ExactlyOneSourceBootstrapCreateRequired')
        self.rejected(fixture(b'ALTER ROLE source_admin WITH SUPERUSER;\n'), 'RoleDefinitionBeforeCreate')

    def test_malformed_restrict_pairs_and_unknown_meta_are_rejected(self):
        original = fixture()
        cases = [original.replace(b'\\unrestrict ' + KEY, b'\\unrestrict DifferentKey'),
                 original.replace(b'\\restrict ' + KEY, b'\\restrict bad-key'),
                 original.replace(b'\\restrict ' + KEY, b'\\restrict '),
                 original.replace(b'\\unrestrict ' + KEY, b'\\unrestrict ' + KEY + b' extra'),
                 original.replace(b'\\restrict ' + KEY + b'\n', b'\\restrict ' + KEY + b'\n\\restrict ' + KEY + b'\n'),
                 original.replace(b'\\unrestrict ' + KEY + b'\n', b''),
                 original.replace(b'\\restrict ' + KEY + b'\n', b''),
                 original + b'\\! echo PUBLIC_FAKE_TOKEN\n',
                 original.replace(b'-- Roles\n', b'-- Roles\n\\connect postgres\n'),
                 original.replace(b'-- Roles\n', b'-- Roles\n\\set arbitrary PUBLIC_FAKE_TOKEN\n')]
        for body in cases:
            with self.subTest(length=len(body)):
                self.rejected(body)

    def test_unterminated_quotes_comments_and_meta_fail_with_fixed_errors(self):
        for text in (b"COMMENT ON ROLE source_admin IS 'unterminated;",
                     b'COMMENT ON ROLE source_admin IS $tag$unterminated;',
                     b'CREATE ROLE "unterminated;', b'/* unclosed /* nested */',
                     b"COMMENT ON ROLE source_admin IS E'trailing\\"):
            with self.subTest(prefix=text[:12]):
                self.rejected(fixture(b'CREATE ROLE source_admin;\n' + text))

    def test_unknown_sql_and_psql_substitution_fail_closed(self):
        for statement in (b'SELECT 1;', b'DROP ROLE app_user;', b'CREATE DATABASE unexpected;',
                          b'GRANT SELECT ON TABLE public.x TO app_user;',
                          b'ALTER ROLE source_admin SET x TO :PUBLIC_FAKE_TOKEN;',
                          b'GRANT app_user;', b';'):
            with self.subTest(prefix=statement[:12]):
                self.rejected(fixture(suffix=statement + b'\n'))

    def test_sql_after_unrestrict_and_non_header_meta_rejected(self):
        self.rejected(fixture() + b'CREATE ROLE x;\n', 'SqlOutsideRestrictedGlobals')
        self.rejected(fixture().replace(b'CREATE ROLE source_admin;', b'CREATE ROLE source_admin \\unrestrict ' + KEY + b'\n;'))

    def test_tool_and_input_bounds_are_fixed_failures(self):
        for version in ('pg_dumpall (PostgreSQL) 18.6', 'pg_dumpall (PostgreSQL) 17.5',
                        'pg_dump (PostgreSQL) 17.6', 'PUBLIC_FAKE_TOKEN', None):
            with self.subTest(version=version):
                self.rejected(fixture(), version=version)
        for body in (b'', bytearray(fixture()), fixture() + b'\x00', b'\xff', b'x' * (boundary.MAX_BYTES + 1)):
            with self.subTest(size=len(body)):
                self.rejected(body)
        for name in ('', 'x' * 64, 'x\x00y', None):
            self.rejected(fixture(), role=name)

    def test_complete_preamble_required_no_hidden_setting_changes(self):
        for settings in (b"SET client_encoding = 'UTF8';\n",
                         b"SET default_transaction_read_only = off;\nSET client_encoding = 'UTF8';\nSET standard_conforming_strings = on;\nSET role = source_admin;\n"):
            self.rejected(fixture(settings=settings))
        self.rejected(fixture(suffix=b'SET standard_conforming_strings = off;\n'), 'SessionPreludeOrderInvalid')

    def test_literal_secret_values_never_in_repr_summary_or_errors(self):
        sentinel = b'PUBLIC_FAKE_PASSWORD_TOKEN'
        body = fixture(b"CREATE ROLE source_admin;\nALTER ROLE source_admin WITH PASSWORD '" + sentinel + b"';\n")
        result = self.partition(body)
        public = repr(result) + json.dumps(result.summary(), sort_keys=True)
        self.assertNotIn(sentinel.decode(), public)
        self.assertNotIn(KEY.decode(), public)
        self.assertNotIn(ROLE, public)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            result.prefix = b'changed'
        error = self.rejected(body + b"SELECT '" + sentinel + b"';\n")
        self.assertNotIn(sentinel.decode(), repr(error))

    def test_reimport_and_partition_perform_no_file_network_or_process_io(self):
        module = types.ModuleType('public_inert_globals_boundary_fixture')
        sys.modules[module.__name__] = module
        before = len(BLOCKED)
        try:
            code = compile(SOURCE, '<public-inert-source>', 'exec')
            with pure():
                exec(code, module.__dict__)
                result = module.partition_globals(fixture(), bootstrap_role=ROLE, tool_version=VERSION)
            self.assertEqual(result.summary()['status'], 'PARTITION_ONLY')
            self.assertEqual(BLOCKED[before:], [])
            self.assertNotIn('subprocess', module.__dict__)
            self.assertNotIn('socket', module.__dict__)
        finally:
            del sys.modules[module.__name__]


if __name__ == '__main__':
    unittest.main()
