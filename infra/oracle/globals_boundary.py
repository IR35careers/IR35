"""Inert, RAM-only partition of an already authenticated PG17 globals dump.

This is NOT an SQL executor, age authenticator, SQL security sandbox or restore
gate. The caller must independently verify decryptor EOF/exit and source/tool
custody before using these private bytes. Every original byte is retained once
in prefix + suffix. Replaying original session SETs/restrict in a second psql
session is a separate operation, not a replacement or edit of the suffix.

Syntax/order reference: PostgreSQL REL_17_6 pg_dumpall.c (dumpRoles,
dumpRoleMembership, dumpRoleGUCPrivs, dumpTablespaces), dumputils.c and psql's
command.c. No import or function in this module does I/O or runs a process.
"""
from dataclasses import dataclass, field
import hashlib
import re


MAX_BYTES = 16 * 1024 * 1024
MAX_STATEMENTS = 100_000
MAX_TOKENS = 32_768
MAX_COMMENT_DEPTH = 128
_SPACE = b' \t\r\n\f\v'
_DOLLAR = re.compile(rb'\$(?:[A-Za-z_\x80-\xff][A-Za-z_0-9\x80-\xff]*)?\$')
_META = re.compile(rb'\\(restrict|unrestrict) ([A-Za-z0-9]{1,1024})\r?\n\Z')
_VERSION = re.compile(r'pg_dumpall \(PostgreSQL\) 17\.([0-9]+)\Z')
_LOWER = bytes.maketrans(b'ABCDEFGHIJKLMNOPQRSTUVWXYZ', b'abcdefghijklmnopqrstuvwxyz')


class BoundaryError(ValueError):
    """Only fixed codes, never input, keys, SQL, names or native error text."""


def _fail(code):
    raise BoundaryError(code) from None


@dataclass(frozen=True, repr=False)
class GlobalsPartition:
    prefix: bytes = field(repr=False)
    suffix: bytes = field(repr=False)
    restrict_prelude: bytes = field(repr=False)
    session_prelude: bytes = field(repr=False)
    statement_count: int
    role_count: int
    prefix_statement_count: int
    boundary_kind: str
    original_sha256: str

    def __repr__(self):
        return ('GlobalsPartition(bytes=' + str(len(self.prefix) + len(self.suffix))
                + ', sha256=' + self.original_sha256 + ', native_proof=False)')

    @property
    def report(self):
        return self.summary()

    def summary(self):
        """Public metadata only. No role/key/SQL/string values are exported."""
        def projection(body):
            return {'bytes': len(body), 'sha256': hashlib.sha256(body).hexdigest()}
        return {'status': 'PARTITION_ONLY', 'nativeProof': False,
                'original': {'bytes': len(self.prefix) + len(self.suffix), 'sha256': self.original_sha256},
                'prefix': projection(self.prefix), 'suffix': projection(self.suffix),
                'restrictPrelude': projection(self.restrict_prelude),
                'sessionPrelude': projection(self.session_prelude),
                'statements': self.statement_count, 'prefixStatements': self.prefix_statement_count,
                'roles': self.role_count, 'boundaryKind': self.boundary_kind}


@dataclass(frozen=True, repr=False)
class _Token:
    kind: str
    value: bytes = field(repr=False)


def _word(token, value):
    return token.kind == 'word' and token.value.upper() == value


def _words(tokens, *values):
    return len(tokens) >= len(values) and all(_word(token, value) for token, value in zip(tokens, values))


def _identifier(token):
    if token.kind not in ('word', 'identifier'):
        _fail('RoleIdentifierRequired')
    value = token.value if token.kind == 'identifier' else token.value.translate(_LOWER)
    if not value or len(value) > 63:
        _fail('RoleIdentifierLengthInvalid')
    return value.decode('utf-8')  # Entire input UTF8 was validated first.


def _string_end(body, index, *, escaped, quote):
    cursor = index + 1
    while cursor < len(body):
        if escaped and body[cursor] == 92:
            cursor += 2
        elif body[cursor] == quote:
            if cursor + 1 < len(body) and body[cursor + 1] == quote:
                cursor += 2
            else:
                return cursor + 1
        else:
            cursor += 1
    _fail('UnterminatedQuotedValue')


def _scan(body):
    """Yield complete SQL/meta items; literal contents never become tokens."""
    cursor, start, tokens, standard_strings = 0, None, [], True
    while cursor < len(body):
        byte = body[cursor]
        if byte in _SPACE:
            cursor += 1
            continue
        if body.startswith(b'--', cursor):
            end = body.find(b'\n', cursor + 2)
            cursor = len(body) if end < 0 else end + 1
            continue
        if body.startswith(b'/*', cursor):
            depth, cursor = 1, cursor + 2
            while cursor < len(body) and depth:
                if body.startswith(b'/*', cursor):
                    depth, cursor = depth + 1, cursor + 2
                    if depth > MAX_COMMENT_DEPTH:
                        _fail('CommentNestingLimitExceeded')
                elif body.startswith(b'*/', cursor):
                    depth, cursor = depth - 1, cursor + 2
                else:
                    cursor += 1
            if depth:
                _fail('UnterminatedBlockComment')
            continue
        if byte == 92:
            if tokens or cursor and body[cursor - 1] != 10:
                _fail('UnexpectedPsqlMetaCommand')
            end = body.find(b'\n', cursor)
            if end < 0:
                _fail('MalformedRestrictMetaCommand')
            end += 1
            match = _META.fullmatch(body[cursor:end])
            if match is None:
                _fail('UnexpectedPsqlMetaCommand')
            yield ('meta', cursor, end, match.groups())
            cursor = end
            continue
        if start is None:
            start = cursor
        if byte == 59:
            if not tokens:
                _fail('EmptySqlStatement')
            if (_words(tokens, b'SET', b'STANDARD_CONFORMING_STRINGS') and len(tokens) == 4
                    and tokens[2] == _Token('symbol', b'=')):
                standard_strings = _word(tokens[3], b'ON')
            yield ('sql', start, cursor + 1, tuple(tokens))
            cursor, start, tokens = cursor + 1, None, []
            continue
        if byte == 39 or byte in (69, 101) and body[cursor:cursor + 2].lower() == b"e'":
            escape_prefix = byte != 39
            quote_start = cursor + int(escape_prefix)
            cursor = _string_end(body, quote_start, escaped=escape_prefix or not standard_strings, quote=39)
            tokens.append(_Token('string', b''))
        elif byte == 34:
            end = _string_end(body, cursor, escaped=False, quote=34)
            tokens.append(_Token('identifier', body[cursor + 1:end - 1].replace(b'""', b'"')))
            cursor = end
        elif byte == 36 and (match := _DOLLAR.match(body, cursor)) is not None:
            end = body.find(match[0], match.end())
            if end < 0:
                _fail('UnterminatedDollarQuotedValue')
            cursor = end + len(match[0])
            tokens.append(_Token('string', b''))
        elif (65 <= byte <= 90 or 97 <= byte <= 122 or byte == 95 or byte >= 128):
            end = cursor + 1
            while end < len(body) and (65 <= body[end] <= 90 or 97 <= body[end] <= 122
                    or 48 <= body[end] <= 57 or body[end] in (95, 36) or body[end] >= 128):
                end += 1
            tokens.append(_Token('word', body[cursor:end]))
            cursor = end
        else:
            if byte in (58, 36):
                _fail('UnexpectedSqlSubstitution')
            tokens.append(_Token('symbol', body[cursor:cursor + 1]))
            cursor += 1
        if len(tokens) > MAX_TOKENS:
            _fail('StatementTokenLimitExceeded')
    if tokens:
        _fail('IncompleteSqlStatement')


def _role_statement(tokens):
    if _words(tokens, b'CREATE', b'ROLE'):
        if len(tokens) != 3:
            _fail('UnexpectedCreateRoleShape')
        return 'create-role', _identifier(tokens[2])
    if _words(tokens, b'ALTER', b'ROLE'):
        if len(tokens) < 5 or not (_word(tokens[3], b'WITH') or _word(tokens[3], b'SET')):
            _fail('UnexpectedAlterRoleShape')
        return 'alter-role', _identifier(tokens[2])
    if _words(tokens, b'COMMENT', b'ON', b'ROLE'):
        if (len(tokens) != 6 or not _word(tokens[4], b'IS')
                or not (tokens[5].kind == 'string' or _word(tokens[5], b'NULL'))):
            _fail('UnexpectedRoleCommentShape')
        return 'comment-role', _identifier(tokens[3])
    if _words(tokens, b'SECURITY', b'LABEL'):
        index = 2
        if len(tokens) > index and _word(tokens[index], b'FOR'):
            if len(tokens) <= index + 1:
                _fail('UnexpectedSecurityLabelShape')
            _identifier(tokens[index + 1])
            index += 2
        if _words(tokens[index:], b'ON', b'ROLE'):
            if (len(tokens) != index + 5 or not _word(tokens[index + 3], b'IS')
                    or not (tokens[index + 4].kind == 'string' or _word(tokens[index + 4], b'NULL'))):
                _fail('UnexpectedSecurityLabelShape')
            return 'label-role', _identifier(tokens[index + 2])
    return None


def _suffix_kind(tokens):
    if _word(tokens[0], b'GRANT') or _word(tokens[0], b'REVOKE'):
        on = [index for index, token in enumerate(tokens) if _word(token, b'ON')]
        if on:
            index = on[0]
            if index + 2 >= len(tokens) or len(on) != 1:
                _fail('UnexpectedGlobalAclShape')
            if _word(tokens[index + 1], b'PARAMETER'):
                return 'parameter-acl'
            if _word(tokens[index + 1], b'TABLESPACE'):
                return 'tablespace'
            _fail('NonGlobalAclRefused')
        direction = b'TO' if _word(tokens[0], b'GRANT') else b'FROM'
        if len(tokens) < 4 or not any(_word(token, direction) for token in tokens[2:]):
            _fail('UnexpectedMembershipShape')
        return 'membership'
    if _words(tokens, b'SET', b'SESSION', b'AUTHORIZATION') and len(tokens) == 4:
        _identifier(tokens[3])
        return 'acl-session'
    if _words(tokens, b'RESET', b'SESSION', b'AUTHORIZATION') and len(tokens) == 3:
        return 'acl-session'
    if (_words(tokens, b'CREATE', b'TABLESPACE') or _words(tokens, b'ALTER', b'TABLESPACE')
            or _words(tokens, b'COMMENT', b'ON', b'TABLESPACE')
            or _words(tokens, b'SECURITY', b'LABEL')
            and any(_words(tokens[index:], b'ON', b'TABLESPACE') for index in (2, 4))):
        return 'tablespace'
    _fail('UnexpectedGlobalsSqlStatement')


def partition_globals(body, *, bootstrap_role, tool_version):
    """Partition caller-authenticated private bytes; performs no authentication.

    ``restrict_prelude`` and ``session_prelude`` are original slices to send
    before ``suffix`` in its NEW psql session. They must never enter evidence.
    The source role name is supplied by actual OID10 metadata, never inferred.
    """
    if type(body) is not bytes or not body or len(body) > MAX_BYTES or b'\x00' in body:
        _fail('BoundedNonemptyGlobalsBytesRequired')
    try:
        body.decode('utf-8')
        role_bytes = (bootstrap_role.encode('utf-8')
                      if type(bootstrap_role) is str and len(bootstrap_role) <= 63 else b'')
    except (UnicodeError, AttributeError):
        _fail('Utf8GlobalsAndRoleRequired')
    if not role_bytes or len(role_bytes) > 63 or b'\x00' in role_bytes:
        _fail('ExactSourceBootstrapRoleRequired')
    match = (_VERSION.fullmatch(tool_version)
             if type(tool_version) is str and len(tool_version) <= 80 else None)
    if match is None or len(match[1]) > 4 or int(match[1]) < 6:
        _fail('PgDumpall17RestrictCapableToolMetadataRequired')
    restricted, closed, restrict_key = False, False, None
    restrict_prelude, session_start, session_end = b'', None, None
    roles, settings = set(), set()
    count, prefix_count, boundary, boundary_kind = 0, 0, None, None
    for kind, start, end, content in _scan(body):
        if kind == 'meta':
            name, key = content
            if name == b'restrict':
                if restricted or closed or count:
                    _fail('RestrictHeaderOrderInvalid')
                restricted, restrict_key, restrict_prelude = True, key, body[start:end]
            else:
                if not restricted or closed or key != restrict_key:
                    _fail('RestrictPairInvalid')
                closed = True
                if boundary is None:
                    boundary, boundary_kind = start, 'end-of-globals'
            continue
        if not restricted or closed:
            _fail('SqlOutsideRestrictedGlobals')
        count += 1
        if count > MAX_STATEMENTS:
            _fail('StatementCountLimitExceeded')
        role = _role_statement(content)
        if role is not None:
            if boundary is not None:
                _fail('RoleDefinitionAfterGlobalsBoundary')
            action, name = role
            if action == 'create-role':
                if name in roles:
                    _fail('DuplicateRoleDefinition')
                roles.add(name)
            elif name not in roles:
                _fail('RoleDefinitionBeforeCreate')
        elif (_word(content[0], b'SET') and len(content) == 4
              and content[2] == _Token('symbol', b'=')):
            if roles or boundary is not None or content[1].kind != 'word':
                _fail('SessionPreludeOrderInvalid')
            setting = content[1].value.upper()
            if setting in settings:
                _fail('DuplicateSessionPreludeSetting')
            if setting == b'CLIENT_ENCODING':
                valid = content[3].kind == 'string'
            elif setting == b'STANDARD_CONFORMING_STRINGS':
                valid = _word(content[3], b'ON') or _word(content[3], b'OFF')
            elif setting in (b'DEFAULT_TRANSACTION_READ_ONLY', b'ESCAPE_STRING_WARNING'):
                valid = _word(content[3], b'OFF')
            else:
                valid = False
            if not valid:
                _fail('UnexpectedSessionPreludeSetting')
            settings.add(setting)
            session_start = start if session_start is None else session_start
            session_end = end
        else:
            category = _suffix_kind(content)
            if boundary is None:
                boundary, boundary_kind = start, category
        if boundary is None:
            prefix_count += 1
    if not restricted or not closed:
        _fail('CompleteRestrictPairRequired')
    if bootstrap_role not in roles:
        _fail('ExactlyOneSourceBootstrapCreateRequired')
    if not {b'DEFAULT_TRANSACTION_READ_ONLY', b'CLIENT_ENCODING', b'STANDARD_CONFORMING_STRINGS'} <= settings:
        _fail('CompleteOriginalSessionPreludeRequired')
    # Original contiguous SET slice, including its actual LF/CRLF. Even this
    # second-session prelude is not normalised/re-quoted/reconstructed SQL.
    if body[session_end:session_end + 2] == b'\r\n':
        session_end += 2
    elif body[session_end:session_end + 1] == b'\n':
        session_end += 1
    else:
        _fail('OriginalSessionPreludeLineEndingRequired')
    prelude = body[session_start:session_end]
    return GlobalsPartition(body[:boundary], body[boundary:], restrict_prelude, prelude,
                            count, len(roles), prefix_count, boundary_kind,
                            hashlib.sha256(body).hexdigest())
