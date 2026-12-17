# Shared claim gateway: isolated staging candidate

This is a separate, default-disabled acceptance harness for the shared transport
claim originally proven in the Webactueel B1 prototype. It does not change the
dispatcher, request schema, runtime protection rules or live project adapters.
There is no deployed endpoint, OAuth/IAM change, scope registration or client
configuration in this change. Existing transports cannot call this implicitly.

## Contract and safety

- One single-host SQLite WAL ledger. A transaction covers acquisition, lease
  expiry/heartbeat, fencing, checkpoint update or rollback, and the audit record.
  The accepted state is read back within the same lock. A restart preserves the
  fence and previous checkpoint. A detected backwards clock fails closed.
- Two distinct credentials authenticate two distinct server-configured subjects.
  Each credential authorizes exact staging scopes and operations and expires
  within 15 minutes of issuance; a lease may not outlive its credential.
  A caller cannot nominate an owner, even with another holder's fence. The
  HTTP listener binds only to 127.0.0.1 on a dynamically allocated port, also
  rejects a nonloopback Host header, and does not log request bodies or headers.
- Lease heartbeat at or before TTL/3. The current subject, current fencing token
  and unexpired lease are required for write, commit, rollback and heartbeat.
  An authorized operator can sweep expiry; if a new claim comes first it
  discards expired working state atomically and inherits the committed checkpoint.
- The isolated routes are POST /seed, /status, /claim, /heartbeat, /sweep,
  /write, /rollback and /commit. Seed and write require opaque SHA-256 checkpoint
  references, never raw content, destinations, credentials, or executable actions.
  The controller keeps the corresponding bytes in its own authorized storage; the
  ledger neither stores nor sends them. Do not retry uncertain writes without
  reconciling the state and audit record. A receipt is not downstream acceptance.
- No external write route exists. A downstream adapter remains ineligible until
  it can reject stale tokens at the actual write and verify the target under the
  same fence. The SQLite lock by itself cannot protect a different API.

## Readback and gates

Run python -m unittest discover -s tests -p test_staging_claim_gateway.py -v
alongside the documented repository CI. The staging fixture uses independent OS
processes with separate ephemeral credentials on one listener, a temporary
ledger, controlled expiry, unauthorized/duplicate requests and restart
readback. Simulated subjects are not identity evidence for Muse or Cody.

Before a private NovaCloud integration, owner approval must pin the actual
distinct authenticated subject bindings, exact one staging scope and operations,
private transport or gateway and audit visibility. No cleartext Bearer over a
network; independent short-lived credentials must not be shared across clients.
Verify both identities against the same ledger from both actual runtimes, without
publishing a listener or enabling dispatch. Use a dedicated low-privilege service
and storage; fail closed for unavailable auth or lost state. Keep this callback
disabled unless the specific route and trust are approved. To revert the test
candidate, close the draft PR; no service or existing workflow needs rollback.
