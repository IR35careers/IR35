# Same-source native image → writable QA handoff

This is an integrity/custody protocol, not native execution or cutover proof.
The image producer and QA consumer must use the **same committed HEAD**. Do not
commit freshly generated image evidence before QA: that would change HEAD. Do
not rebuild under a new SHA to obtain another allowance; the fixed local and
guest image families remain single-use across all SHAs.

1. Run the guarded current-source producer only after all actual source, CI and
   native prerequisites pass. Preserve its returned `manifestSHA256`. The producer
   seals exactly `intent.json`, `native-result.json`, `result.json` and
   `manifest.json` under the fixed `docs/evidence/p8/native-webmock-images-current01`.
2. Before claiming the separate writable-QA journal, call
   `source_snapshot(repo, git, sealed_image_manifest=producer_manifest_sha256)`.
   The argument is only the actual producer return, never a path or directory.
   Default `None` grants no new exemption. Live `active_journal` and a completed
   sealed handoff cannot be combined.
3. Pass that snapshot and the same manifest to
   `validated_context(snapshot, sealed_image_manifest=producer_manifest_sha256)`.
   It repeats verification before private context reads and supplies the verified
   public `webQaImages` proof. Never print the returned private staging context.
4. The public snapshot's `imageBinding` contains only the manifest/archive/native
   result hashes and `nativeImageAnchors`. Use those actual web/worker/post anchors
   for the QA authority. The VM's `OwnedRuntime` must independently verify the
   private source-bound Store and the pinned images before any QA mutation.

The exemption is only the exact fixed four-file producer journal. It requires
the complete artifact set and all hashes, current full source SHA, all eleven
green checks, a freshly recomputed same-HEAD Git archive hash, current patched
image/import probes, exact family/root/claim, and matching web/worker/post step
anchors. A legacy proof, failed/unsealed journal, extra file, wrong family/source,
changed archive, old package version or substituted anchor is a hard refusal.
No generic evidence prefix, caller-selected path or arbitrary QA journal is allowed.

Source validation also checks the actual HEAD Git blobs for every tracked Oracle
helper and these fixed Windows operator scripts, even if Git status hides a change:
`oracle-qa-browser-context.ts`, `oracle-qa-proxy.ts`, `oracle-qa-transport.ts`,
`oracle-staging-browser-write.ts` and `oracle-staging-browser-write-native.ts`.
Unknown untracked source and dirty tracked files remain rejected. Operator scratch
must not be on Python's import path. Preserve the old default guards, old evidence
and human-only publication/release controls.

## Concrete owned writable-QA entry

`infra/oracle/p8_webqa_operator.py` is the Windows owner; default/`--dry-run`
does not authenticate, open a native slot or contact the VM. Its explicit native
path takes public current-head GitHub check metadata on stdin and the producer's
returned `--image-manifest`. Use the pinned Windows Python with `-I`; it launches
only the fixed WSL relay, existing loaded SSH identity and pinned host key.
No token, link, Basic credential or source program belongs in argv or evidence.

The relay verifies the current source/image handoff before compiling the held
guest program. The remote preclaim entry is inert: exactly seven legacy custody
operations are deferred, unchanged and in original order, until an exact `begin`
after the local write-once journal claim. They are mandatory and one-use; this is
not a replacement for their env/state/catalogue/lock or runtime checks.

Success additionally requires actual source-bound images, full original
containment before/after, a uniquely owned disposable clone, eight queue-role
clone denials, the real guest SDK401/401/200 gate, Windows TLS/SNI/header/build
verification, actual held headed-browser reload receipts, CDC/queue/restart
proofs, owned cleanup, current source recheck and zero-exit SSH/WSL closure.
The generic controller's `WORKFLOW_PASS_NATIVE_UNPROVEN` stays unchanged; only
the concrete operator can issue its separately evidenced native QA result.
That result still has `phaseComplete=false`/`cutover=false`: Google login, real
SMTP, new-user signup, backups/restore, reverse-sync, load and final-copy gates
are separate, not inferred from browser mocks.
