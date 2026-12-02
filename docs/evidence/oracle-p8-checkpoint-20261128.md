# P8 checkpoint — 28 November 2026

Production has not moved. YES CUTOVER is received; it does not replace the remaining zero-loss and native staging checks. All phase PRs remain draft and unmerged.

## Exact-source CI: PASS

Commit `1215e91a1736d89ee674eda6236828dc37d100c0`, tree `9a9e0d8bfd6b9d676c65abd007259fc8b6059eff`, [draft PR62](https://github.com/IR35careers/IR35/pull/62):11GitHub checks SUCCESS, zero failed/pending/skipped, all workflow attempt1.

- [Release quality](https://github.com/IR35careers/IR35/actions/runs/46037014673):1,312unit tests across178files; inventory12tests/1,496ms; Python1,008tests/16.640s; production build, SDK routing, standby and all three browser projects passed. Last browser completed27November17:01:41UTC.
- [CodeQL](https://github.com/IR35careers/IR35/actions/runs/46037014656):SUCCESS.
- [Native ARM verification](https://github.com/IR35careers/IR35/actions/runs/46037014557):SUCCESS.

The unchanged RLS test gate is closed for this exact commit. Earlier local failures remain FAIL and preserved. No assertion/deadline/skip/workflow exception was introduced to obtain this result. Subsequent edits do not inherit this CI proof. The separate external Vercel check reports `Account is blocked`; no Vercel success, upgrade or live deployment is claimed.

## Backup control plane: scoped PASS, not a backup/restore PASS

The ONE approved native run `backup-lifecycle-owner-20261123-01` completed27November17:17:33UTC. [Native result](p8/backup-lifecycle-owner-20261123-01/result.json), [sealed manifest](p8/backup-lifecycle-owner-20261123-01/manifest.json), SHA256 `d01c66458c1a96b46fcbff35d95bbccf1b4a9e9695adf615d79babbae0b1eee0`.

Independent offline review: all696referenced artifacts match their hashes; exact697-file set, no unlisted/reparse artifacts. The original root policy definition remains `41836268722951511409c9ba1dd2a8b2d293f06e16a9beb7bb694f2302842e9a`. Exactly these additions were created:

| Resource | OCID |
| --- | --- |
| `ir35-backup-vm` dynamic group | `ocid1.dynamicgroup.oc1..aaaaaaaaibpseuq4l5bjkwzxmervdblzbqmqjf7zjezxxzsfd3ugssp6ugxq` |
| `ir35-backup-object-access` policy | `ocid1.policy.oc1..aaaaaaaakode3x4c7h4gnik2snbqrnxs6mg7eg6agpwc5ikdvt24g5uomhoa` |
| `ir35-backup-lifecycle-service` policy | `ocid1.policy.oc1..aaaaaaaa55o4s3lgv34cq2e6f5jk33m5mkys46evjim6usyxfhmxwo4x57hq` |

The group matches ONLY the existing VM. Its exact rule is bound by the CREATE receipt and mandatory GET validation; IAM's group LIST omitted the rule, so the null LIST-projection hash is not presented as rule evidence.

Exact installed policy statements:

```text
Allow dynamic-group ir35-backup-vm to manage objects in compartment id ocid1.compartment.oc1..aaaaaaaa3k65nsyhjrq3gcjs5gvdvdnpdty3x4ktk6m3drs7dfgnsdmwh3nq where all {target.bucket.name='ir35-backups', any {request.permission='OBJECT_CREATE', request.permission='OBJECT_INSPECT', request.permission='OBJECT_READ'}}
Allow service objectstorage-uk-london-1 to manage object-family in compartment id ocid1.compartment.oc1..aaaaaaaa3k65nsyhjrq3gcjs5gvdvdnpdty3x4ktk6m3drs7dfgnsdmwh3nq where request.permission='BUCKET_INSPECT'
Allow service objectstorage-uk-london-1 to manage object-family in compartment id ocid1.compartment.oc1..aaaaaaaa3k65nsyhjrq3gcjs5gvdvdnpdty3x4ktk6m3drs7dfgnsdmwh3nq where all {target.bucket.name='ir35-backups', any {request.permission='BUCKET_READ', request.permission='OBJECT_INSPECT', request.permission='OBJECT_DELETE'}}
```

Only the owned daily/weekly prefixes have7-day/28-day deletion rules. No tier transition or replication was enabled; VM DELETE is not granted. Actual expiry/deletion execution is not yet proven.

Each of the four creates had its own fresh account/shape/quota/cost/exact-storage measurement, recorded inventory timestamp and hash. Each recorded2OCPU/12GB,150GB live volumes, zero volume backups and0object bytes. The fail-closed300-second check executes after authentication immediately before mutation intent. Numeric mutation timestamps/ages were not separately recorded, so independently calculated ages are not claimed. These are27November observations, not fresh28November create authority or a real-time invoice/zero-bill proof.

The allowance is USED: do not replay it. No backup object was uploaded; no timer or restore drill ran. No VM, production, DNS, customer data or real-secret value was changed by this run.

## Remaining work

Concrete owned native QA and current source-bound images, encrypted backup/restore, reverse-sync drill, monitoring and fresh final source verification remain incomplete. Original full containment must pass around actual VM rehearsal; the metadata-only IAM run is not a substitute.

Unattended capacity observation is still fail-closed: the approved VM writer cannot GET bucket metadata or list unfinished uploads without `BUCKET_READ`, per the [official permissions matrix](https://docs.oracle.com/en-us/iaas/Content/Identity/Reference/objectstoragepolicyreference.htm). No broader observer permission, exact global request count or unattended completion has been inferred. The SMTP sink and mock-only restrictions remain.

Owner reminder, not a blocker: store an offline copy of the existing age key file in the password manager or on a USB drive. No key was regenerated or copied to the VM.
