"""Fixed WSL side of the owned Windows QA operator. No standalone deployment.

Public hello/checks are validated before private context or SSH. The remote
preclaim handshake precedes BOTH native family claims. All later traffic is
bounded RAM-only NDJSON on one pinned SSH connection; no token-bearing log.
"""
import ast
import hashlib
import json
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading

MAX_FRAME = 32768
MAX_HELLO = 1_000_000
REPO = Path(__file__).resolve().parents[2]
SOURCE = re.compile('[a-f0-9]{40}')
SLOT = re.compile('writable-qa-[0-9]{8}t[0-9]{6}z-[a-f0-9]{8}')


class PipeError(RuntimeError):
    """Fixed codes only. No arbitrary native response or exception is printed."""


def pairs(items):
    result = {}
    for key, value in items:
        if key in result: raise PipeError('DuplicateOwnedPipeFieldRejected')
        result[key] = value
    return result


def decode(body, maximum=MAX_FRAME):
    if type(body) is not bytes or not body.endswith(b'\n') or not 0 < len(body) <= maximum:
        raise PipeError('BoundedOwnedPipeFrameRequired')
    try:
        value = json.loads(body.decode('utf8'), object_pairs_hook=pairs,
            parse_constant=lambda unused: (_ for _ in ()).throw(ValueError()))
    except Exception:
        raise PipeError('OwnedPipeJsonRejected_RawWithheld') from None
    if type(value) is not dict: raise PipeError('OwnedPipeObjectRequired')
    return value


def encode(value):
    try: body = (json.dumps(value, separators=(',', ':'), allow_nan=False) + '\n').encode()
    except Exception: raise PipeError('OwnedPipeFrameEncodingRejected') from None
    if len(body) > MAX_FRAME: raise PipeError('OwnedPipeResponseBoundExceeded')
    return body


def hello(value):
    if (type(value) is not dict or set(value) != {'version', 'type', 'sourceSHA', 'slot', 'hostedChecks', 'imageManifest'}
            or type(value['version']) is not int or value['version'] != 1 or value['type'] != 'hello'
            or type(value['sourceSHA']) is not str or not SOURCE.fullmatch(value['sourceSHA'])
            or type(value['slot']) is not str or not SLOT.fullmatch(value['slot'])
            or type(value['hostedChecks']) is not dict or type(value['imageManifest']) is not str
            or not re.fullmatch('[a-f0-9]{64}', value['imageManifest'])):
        raise PipeError('ExactOwnedPipeHelloRequired')
    return value


def expect_identity(value, source, slot, kind):
    if (type(value) is not dict or type(value.get('version')) is not int or value['version'] != 1
            or value.get('type') != kind or value.get('sourceSHA') != source or value.get('slot') != slot):
        raise PipeError('OwnedPipePeerIdentityMismatch')


def bounded_read(stream, maximum=MAX_FRAME, timeout=660):
    received = queue.Queue(maxsize=1)
    def read():
        try: received.put(stream.readline(maximum + 1))
        except BaseException: received.put(None)
    threading.Thread(target=read, daemon=True).start()
    try: body = received.get(timeout=timeout)
    except queue.Empty: raise PipeError('OwnedPipeReplyDeadline_Unconfirmed_NoRetry') from None
    return decode(body, maximum)


def inert_prefix(source):
    """Defer exactly the original seven custody operations, never waive them.

    Existing runtime/verification functions and library module bodies remain
    byte-for-byte. Only their former eager bootstrap is moved behind the
    parent's begin handshake. A changed bootstrap shape fails compilation.
    """
    tree = ast.parse(source)
    statements = source.splitlines(keepends=True)
    fixed = {
        'read-env': 'read_env()',
        'state': 'state=json.loads(STATE.read_text())',
        'state-guard': "if state.get('purpose')!='ir35-disposable-staging' or (state.get('dataRehearsalStarted') and not True) or state.get('promotedToProduction'):\n raise RuntimeError('Disposable pre-rehearsal target only')",
        'lock': "lock=os.open(ROOT/'config/p3-owner-parity.lock',os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)",
        'flock': 'fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)',
    }
    shapes = {name: ast.dump(ast.parse(body).body[0], include_attributes=False) for name, body in fixed.items()}
    found = []
    for node in tree.body:
        shape = ast.dump(node, include_attributes=False)
        name = next((key for key, expected in shapes.items() if shape == expected), None)
        if (isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Name) and node.value.func.id == 'prerequisites'):
            if node.value.keywords or len(node.value.args) != 1 or not isinstance(node.value.args[0], ast.Dict):
                raise PipeError('OriginalPrerequisitesShapeChanged')
            name = 'prerequisites'
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) and node.targets[0].id == 'cloud':
            valid = False
            for catalog in ('.env.p3-source-catalog.json', '.env.p3-source-catalog-v2.json'):
                expected = ast.parse('cloud=json.loads((ROOT/'+repr(catalog)+').read_text())').body[0]
                valid |= shape == ast.dump(expected, include_attributes=False)
            if not valid: raise PipeError('OriginalCatalogCustodyShapeChanged')
            name = 'cloud'
        if name is not None: found.append((name, node))
    order = [name for name, unused in found]
    if order != ['prerequisites', 'read-env', 'state', 'state-guard', 'cloud', 'lock', 'flock']:
        raise PipeError('ExactOriginalSevenCustodyOperationsRequired')
    deferred = []
    for unused, node in found:
        deferred.append(''.join(statements[node.lineno-1:node.end_lineno]))
        for index in range(node.lineno-1, node.end_lineno): statements[index] = '\n'
    # Claim the one-use activator before the first custody operation. A failed
    # activation cannot be called a second time in this held program.
    activation = ("\n_original_custody_attempted=False\n"
        "def activate_original_custody():\n"
        " global state,cloud,lock,_original_custody_attempted\n"
        " if _original_custody_attempted:raise RuntimeError('OriginalCustodyActivationConsumed_NoRetry')\n"
        " _original_custody_attempted=True\n")
    for part in deferred:
        activation += ''.join(' '+line if line.strip() else line for line in part.splitlines(keepends=True))
        if not activation.endswith('\n'): activation += '\n'
    inert = ''.join(statements) + activation
    compile(inert, '<owned-inert-original-runtime>', 'exec')
    return inert


def guest_program(data, authority, migration, prefix, modules):
    """Called only with source-verified public modules and RAM-only context."""
    names = ('p8_webqa_controller', 'p8_webqa_browser_bridge', 'p8_webqa_actions_guest', 'p8_webqa_operator_guest')
    if set(modules) != set(names): raise PipeError('CompleteOwnedGuestModulesRequired')
    source = inert_prefix(prefix)
    for name in names:
        # Logical bundle location for Python module metadata, not a file write
        # or a claim that operator files exist on the remote filesystem.
        logical = '/opt/ir35/.env.p8-owned-source/' + authority['sourceSHA'] + '/infra/oracle/' + name + '.py'
        source += '\nmodule=types.ModuleType(' + repr(name) + ');module.__file__=' + repr(logical)
        source += ';sys.modules[' + repr(name) + ']=module\nexec(' + repr(modules[name]) + ',module.__dict__)\n'
    source += '\ndata=' + repr(data) + '\nauthority=' + repr(authority) + '\nmigration=' + repr(migration) + '\n'
    source += ("owned_session=sys.modules['p8_webqa_operator_guest'].GuestSession(data,runtime,authority,migration)\n"
               "owned_result=sys.modules['p8_webqa_operator_guest'].serve_preclaimed(owned_session,sys.stdin.buffer,sys.stdout.buffer,activate_runtime=activate_original_custody)\n"
               "if owned_result.get('status')!='PASS':raise RuntimeError('OwnedQaRunDidNotPass')\n")
    compile(source, '<owned-qa-source-bound-program>', 'exec')
    body = source.encode('utf8')
    if not 0 < len(body) <= 16_000_000: raise PipeError('OwnedGuestProgramBoundExceeded')
    return body


class Peer:
    def __init__(self, channel, reader, writer, snapshot):
        self.channel, self.reader, self.writer, self.snapshot = channel, reader, writer, snapshot
        self.forward_target = None

    def exchange(self, value):
        from p8_webqa_ssh import write_all
        write_all(self.writer, encode(value)); self.writer.flush()
        return bounded_read(self.reader)

    def read(self):
        return bounded_read(self.reader, timeout=180)

    def open_forward(self, target):
        if self.forward_target is None or target != self.forward_target:
            raise PipeError('ActualGuestForwardTargetRequired')
        tunnel = self.channel.open_forward(target)
        return {'tunnel': tunnel, 'ownedDestinationAttested': True, 'loopbackOnly': True,
                'originalEdgeRetargeted': False}

    def close_forward(self):
        return self.channel.close_forward()

    def close(self):
        self.channel.close()


def prepare(value):
    # This path is never called by import, --dry-run, or failed public framing.
    import p8_images_current as images
    import p8_webqa_bundle
    from p8_webqa_ssh import local_identity, PinnedDuplex
    git = images.legacy.git_command(REPO)
    snapshot = images.source_snapshot(REPO, git, sealed_image_manifest=value['imageManifest'])
    if snapshot['sourceSHA'] != value['sourceSHA']: raise PipeError('CurrentCommittedQaSourceRequired')
    images.legacy.hosted_checks(value['hostedChecks'], value['sourceSHA'])
    identity = local_identity()  # Fingerprint check only; never load/prompt.
    data = images.validated_context(snapshot, sealed_image_manifest=value['imageManifest'])
    data = dict(data) | {'qaSourceSHA': value['sourceSHA']}
    authority = {'sourceSHA': value['sourceSHA'], 'slot': value['slot'],
        'approval': 'NEW_WRITABLE_QA_REHEARSAL_ONLY',
        'nativeImageAnchors': snapshot['imageBinding']['nativeImageAnchors']}
    public_names = ('p8_webqa_controller', 'p8_webqa_browser_bridge', 'p8_webqa_actions_guest', 'p8_webqa_operator_guest')
    modules = {name: subprocess.check_output(git + ['show', value['sourceSHA'] + ':infra/oracle/' + name + '.py']).decode('utf8')
               for name in public_names}
    migration = subprocess.check_output(git + ['show', value['sourceSHA'] + ':supabase/migrations/025_application_delivery_lifecycle.sql']).decode('utf8')
    program = guest_program(data, authority, migration, p8_webqa_bundle.bundle(), modules)
    if images.source_snapshot(REPO, git, sealed_image_manifest=value['imageManifest']) != snapshot:
        raise PipeError('OwnedQaSourceChangedWhileBundling')
    channel = PinnedDuplex(identity, value['sourceSHA'], value['slot'])
    try:
        writer, reader = channel.start(program)
        return Peer(channel, reader, writer, snapshot)
    except BaseException:
        # start() owns cleanup after a partial spawn/write. Never consume a
        # second cancel/wait attempt after its uncertain first close.
        if not channel.close_attempted: channel.close()
        raise


def host_operation(value, source, slot, next_id, peer):
    if (set(value) != {'version', 'type', 'id', 'sourceSHA', 'slot', 'operation', 'args'}
            or type(value.get('id')) is not int or value['id'] != next_id or not 1 <= next_id <= 3
            or type(value.get('args')) is not dict or value.get('operation') not in ('open-forward', 'close-forward')):
        raise PipeError('FixedOwnedHostControlRequired')
    expect_identity(value, source, slot, 'host-control')
    op, args = value['operation'], value['args']
    if op == 'open-forward':
        if set(args) != {'target'}: raise PipeError('ActualGuestForwardTargetRequired')
        result = peer.open_forward(args['target'])
    else:
        if args: raise PipeError('NoHostCloseArgumentsAllowed')
        result = peer.close_forward()
    return {'version': 1, 'type': 'host-reply', 'id': value['id'], 'sourceSHA': source,
            'slot': slot, 'operation': op, 'ok': True, 'result': result}


def relay(incoming, outgoing, prepare_peer=prepare):
    from p8_webqa_ssh import write_all
    peer, begun, failure, source, slot = None, False, None, None, None
    try:
        initial = hello(decode(incoming.readline(MAX_HELLO + 1), MAX_HELLO))
        source, slot = initial['sourceSHA'], initial['slot']
        peer = prepare_peer(initial)
        ready = peer.read(); expect_identity(ready, source, slot, 'preclaim-ready')
        if set(ready) != {'version', 'type', 'sourceSHA', 'slot'}:
            raise PipeError('ExactGuestPreclaimRequired')
        write_all(outgoing, encode(ready | {'sourceVerified': True, 'hostKeyVerified': True,
            'identityLoaded': True, 'imageManifest': initial['imageManifest']})); outgoing.flush()
        begin = decode(incoming.readline(MAX_FRAME + 1)); expect_identity(begin, source, slot, 'begin')
        if set(begin) != {'version', 'type', 'sourceSHA', 'slot'}:
            raise PipeError('ExactBeginAfterLocalClaimRequired')
        reply = peer.exchange(begin); expect_identity(reply, source, slot, 'begun')
        if set(reply) != {'version', 'type', 'sourceSHA', 'slot'}: raise PipeError('ExactGuestBeginRequired')
        begun = True
        write_all(outgoing, encode(reply)); outgoing.flush()
        host_id, control_id, finalised = 1, 1, False
        while not finalised:
            body = incoming.readline(MAX_FRAME + 1)
            if not body: raise PipeError('OwnedParentPipeEnded_Unconfirmed_NoRetry')
            request = decode(body)
            kind = request.get('type')
            if kind == 'host-control':
                reply = host_operation(request, source, slot, host_id, peer); host_id += 1
            elif kind in ('control', 'rpc'):
                expect_identity(request, source, slot, kind)
                if kind == 'control':
                    if type(request.get('id')) is not int or request['id'] != control_id or control_id > 32:
                        raise PipeError('MonotonicOwnedControlRequired')
                    control_id += 1
                reply = peer.exchange(request)
                expected_type = 'control-reply' if kind == 'control' else 'reply'
                expect_identity(reply, source, slot, expected_type)
                fields = {'version', 'type', 'id', 'sourceSHA', 'slot', 'operation', 'ok'}
                if (type(reply.get('ok')) is not bool or set(reply) != fields | ({'result'} if reply['ok'] else {'code'})
                        or type(reply.get('id')) is not int or reply.get('id') != request.get('id') or reply.get('operation') != request.get('operation')
                        or type(reply.get('ok')) is not bool):
                    raise PipeError('ExactOwnedReplyCorrelationRequired')
                if kind == 'control' and request.get('operation') == 'forward-target' and reply['ok']:
                    peer.forward_target = reply['result']
                if kind == 'control' and request.get('operation') == 'finalise' and reply['ok']:
                    finalised = True
            else:
                raise PipeError('OwnedPipeMessageKindRejected')
            write_all(outgoing, encode(reply)); outgoing.flush()
        closing, peer = peer, None
        closing.close()  # One close attempt, including if SSH closure fails.
        write_all(outgoing, encode({'version': 1, 'type': 'closed', 'sourceSHA': source,
            'slot': slot, 'sshExitVerified': True, 'forwardClosed': True})); outgoing.flush()
        return 0
    except BaseException as error:
        # Fixed transport codes may be retained; arbitrary exception text never.
        from p8_webqa_ssh import SshBoundaryError
        failure = str(error) if type(error) in (PipeError, SshBoundaryError) else 'OwnedQaPipeStopped_RawWithheld'
        if not re.fullmatch('[A-Za-z0-9_]{1,140}', failure): failure = 'OwnedQaPipeStopped_RawWithheld'
        if peer is not None:
            try: peer.close()
            except BaseException: failure = 'OwnedQaCloseUnconfirmed_NoRetry'
        write_all(outgoing, encode({'version': 1, 'type': 'gate', 'status': 'STOP', 'code': failure,
            'sourceSHA': source, 'slot': slot, 'guestBegan': begun, 'phaseComplete': False})); outgoing.flush()
        return 1


def main(argv=None):
    if (sys.argv[1:] if argv is None else argv) != ['--owned-staging-pipe']:
        raise PipeError('OwningWindowsPipeOnly_NoStandaloneExecution')
    if sys.stdin.isatty() or sys.stdout.isatty(): raise PipeError('PrivateOwnedPipesRequired')
    return relay(sys.stdin.buffer, sys.stdout.buffer)


if __name__ == '__main__':
    # -I execution does not add the script directory. Add only this fixed
    # committed helper directory after importing standard-library parsers.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        raise SystemExit(main())
    except PipeError:
        raise SystemExit(1)
