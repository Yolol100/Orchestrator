# Google Ads support boundary: Orchestrator is transport, not an Ads API engine

Reviewed 2026-11-24. This document is a routing and safety contract for **supporting** Google Ads workflows; it does not establish an Ads account connection or production capability.

- Owner: `google-ads-operator` handles Ads-domain strategy, planning, research and risk.
- Controller: `webactueel-workflow` chooses the smallest authorized evidence/execution route and makes final acceptance decisions.
- Canonical policies: authenticated Google Drive `Projectbronnen/Google Ads`, after project-manifest, ACL and source-integrity checks.
- This repository is **multi-repository request transport** for adapters currently in `config/adapter-registry.json`; it has no registered `google-ads` campaign adapter and must reject unknown nodes before any GitHub token-scope output.
- A site-bound `wordpressconnector` or read-only `Designchecker` flow is only for independently approved website/tracking evidence. Neither publishes Google Ads.
- Any future Ads campaign/budget/bid mutation requires a separately approved, validated direct Google Ads API engine. Do not infer it from this dispatcher, GitHub CI, the ChatGPT Ads Manager, or the official Google Ads MCP.
- Official Google Ads MCP (as reviewed 2026-11-24) can read data and perform limited asset/video/label mutations; it does not manage campaign lifecycle or budgets. v0.0.6 defaults to category-prefixed tool names, so do not embed outdated tool aliases.

## Acceptance for the support boundary

1. No `google-ads` entry in the adapter registry unless a *new* independently authorized contract has been reviewed.
2. Unsupported `google-ads` request nodes fail with `unknown_repo:google-ads`, without emitting any token scope.
3. Google Ads planning, account access and production approvals remain outside Orchestrator.
4. A green CI job is evidence of the tests **at that commit**, never of Google Ads account access, a production rollout or a working budget watchdog.

Official change tracking:
- https://developers.google.com/google-ads/api/docs/developer-toolkit/mcp-server
- https://developers.google.com/google-ads/api/docs/release-notes
- https://docs.github.com/en/actions/how-tos/secure-your-work/use-artifact-attestations
