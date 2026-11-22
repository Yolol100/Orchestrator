# Skill - Drive - GitHub integration contract

**Owner:** `webactueel-workflow`. This repository transports and checks approved work; it never owns specialist decisions, source policy, customer data, or release acceptance.

## Active scope for the 2026-11-23 cleanup

- **NO_TOUCH:** Leads, Vacatures, Google Ads, including their Skills, Drive projects, policy sources, registry entries, workflows, runtime data, hashes, and repositories. If a dependency points there, report `[EXCLUDED - NO_TOUCH]` and leave it byte-for-byte intact.
- Allowed: shared controller entrypoint and non-excluded project registries, source-of-truth contract, general repository hygiene, and non-excluded repository checks.
- `scripts/validate_triplet.py` has locked exclusions for these three domains. `--exclude leads,vacatures,google-ads` is the visible audit command; additional exclusions are allowed, removal of the locked exclusions is not.

## Source authority

| Layer | Owns | Must not own |
| --- | --- | --- |
| Skill | Workflow decisions, routing, fail-fast, handoff and QA gates | Client prices, unverified project facts, executable repository implementation |
| Google Drive | Live project facts, requirements, policy, decisions and project manifest | Duplicated controller process, secrets, code that should be tested in GitHub |
| GitHub | Schemas, code, CI, test fixtures and implementation contracts | Live project facts, customer personal data, unrestricted external writes |

The shared repository-hygiene policy and projects' addenda are independent from domain project manifests. One canonical active policy is preferred; older copies stay as read-only historical evidence until every dependency is safely migrated. Do not delete a policy or replace a manifest solely to improve a score.

## Validate and execute

1. Select scope, exact project and domain owner. Resolve excluded domains before any connector reads or writes.
2. Read the canonical Drive manifest and metadata with an authenticated connector; verify exact IDs, owner, root, source-set version and permission list. Block unknown ACL or any public writer.
3. Read GitHub content at an exact commit; obtain the tree and compute SHA-256 from actual UTF-8/binary bytes of each required file.
4. Build a local, private snapshot of the selected Skill entrypoint, canonical Drive manifest and active source files, and GitHub files. Never commit private snapshots or tokens.
5. Generate `triplet-receipt.json` with the `schema_version`, `registry`, `skill`, `drive`, `github`, and `readback` fields expected by the validator. The receipt dates and remote IDs must come from actual connector responses; do not fabricate PASS evidence.
6. Validate offline:

```bash
python3 scripts/validate_triplet.py \
  --input /path/to/private/triplet-receipt.json \
  --root /path/to/private/snapshot \
  --exclude leads,vacatures,google-ads
python3 -m unittest tests/test_validate_triplet.py -v
```

7. Reject `BLOCKED` or `NOT_RUN` as evidence of accepted execution. A `PASS` establishes **only the tested offline snapshot and claimed connector receipt**, not cryptographic proof that a remote connector actually made the claimed observation. Check provenance separately. For writes: explicit target/authorization, branch and pull request, baseline, rollback, readback, relevant tests, and specialist/independent QA if required.

## Non-destructive update rules

- Preserve existing `README.md`, `AGENTS.md`, CI permissions, security rules, current release hashes, and specialist boundaries. Additive files first. Never force-push, bypass branch protection, or merge a draft PR automatically.
- Skill asset snapshots under `assets/github/orchestrator/` are **seed-only**. Never copy them over an existing repository tree. GitHub's current `main` is implementation truth. Inspect and review any differences before constructing a scoped patch.
- Do not mark a generated example as live. An empty JSON text preview does not prove empty content; use raw bytes and authenticated metadata.
- At a verified clean baseline, prefer `NO_CHANGE`. Only fix evidence-backed defects. Preserve excluded entries byte-for-byte even when the rest of a registry changes.
