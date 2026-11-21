# Preparation rounds: controller and transport boundary

Status: **design contract only** (21 November 2026). The public Orchestrator repository does not own live Google Sheets data, a CAS backend, approvals, or a new deployment.

## Contract synchronized with the Workflow owner

- One persistent `ronde_id` and `scope_ref` per preparation round.
- At most **five unique companies ever admitted** per round, shared by video and design. Two materials for the same company consume one company slot but separate time reservations.
- For **new rounds**, an aggregate round budget is **optional**. The pair `time_limit_minutes` and `budget_confirmation_ref` may both be absent/null.
- For rounds with an **existing confirmed aggregate budget**, enforce that same non-revoked decision; never remove or invent it. A supplied but invalid or mismatched budget blocks.
- Every material requires positive bounded `reserved_minutes`, a verified `worker_ref`, a stable `company_ref`, and measured elapsed time. A budget-free round does **not** mean unlimited execution.
- Retain idempotent `request_id`, server-side lock, compare-and-swap, monotonically increasing registry version, fencing, separate readback, and crash reconciliation. Do not clear historical reservations on close or timeout.

## Ownership and gates

1. `webactueel-workflow` is the sole controller; `leads` owns official company verification; `video` owns creative suitability and video evidence.
2. Source authority is authenticated, current Drive policy and manifest readback, checked against SHA-256/ACL and bound to the **same request**. Source receipts expire after at most 900 seconds. The current source set is `2026-11-21.4-optional-round-budget-alignment`.
3. `VerifiedAtomicRegistry` requires a genuine trusted invocation path and fresh runtime attestation: exact target identity, private ACL, single lock owner, CAS conflict, readback, crash reconciliation, and exclusive writer.
4. Actual company, worker, artifact, time, and (when applicable) existing budget records must be independently resolved by trusted controller capabilities. A boolean or JSON string supplied by a request is not authorization.
5. The existing Google Apps Script private registry dispatcher remains **QA-only** until the production gates are independently satisfied. Green simulated tests or GitHub Actions are not approval to reserve real companies.
6. Contact consent, privacy, commercial pricing, mail drafts, and sending are **separate gates**. This repository must never receive prospect data, tokens, lead history, suppression records, or private runtime attestations.

## What Orchestrator may do

Orchestrator transports a controller-approved, non-sensitive request through registered adapters and returns traceable metadata. It must not create or own another preparation register, replace the existing Apps Script, bypass the CAS lock, grant contact rights, or auto-open a real preparation round.

Keep release/transport acceptance separate from downstream domain acceptance. A successful workflow run is **not** proof that real preparation is authorized or completed. Runtime writes require explicit per-target approval and independent readback.

## Current release boundary

The active Drive Leads/Video policies and manifests have been aligned to optional new-round aggregate budget semantics. Local QA for the existing CAS route and readback is not proof of a live production transport/attestation. **Production remains NO-GO** until all live authority and evidence conditions pass.

Do not close historical PRs, delete runtime branches, or modify rights automatically for this documentation change. Follow existing branch cleanup guard and independent release validation.
