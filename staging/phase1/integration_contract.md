# Staging interface contract and acceptance criteria

This is a **proposed v1 contract**, not a claim that the endpoints already exist in CMIS or Trace. The local reference uses direct Python method calls. Do not expose an unauthenticated staging API or use any production service credentials.

## Sync envelopes and ownership

Each event carries `source_system` (CMIS or TRACE), a stable event ID (required idempotency key), operation, schema version and payload. The sender must be authenticated and authorized for the referenced business and operation. Authenticate service-to-service with short-lived scoped credentials over TLS; mobile users must not possess privileged integration credentials. Reject changed retries, stale source revisions, ambiguous matches and invalid references. Use durable outbox/inbox processing and deduplication constraints in production; retries must not duplicate purchases, custody, or shipments. For intentionally identical new transactions, use separately assigned, auditable operation IDs and verified receipt IDs; source revisions and request hashes alone cannot infer that two different event IDs describe the same physical purchase.

| Entity | Authoritative source | Required identifiers and evidence |
|---|---|---|
| Farmer | CMIS | Farmer ID, identity verification, source revision; min necessary data |
| Plot | CMIS | Farmer ID, farm ID, plot ID, GeoID, commodity, validated GeoJSON geometry, geometry version/hash, consent, review state, reviewed date, risk and legality evidence references, source revision |
| Business credential | CMIS | Business ID, category, license/permit ID and type, status, validity period, authorized commodities, source revision |
| Purchase/source lot | Trace | Event ID, business ID, contributing CMIS plot ID, commodity, quantity kg, production/harvest date and purchase date; server assigns lot and batch IDs, snapshots source geometry |
| Allocation / batch split or merge | Trace | Event ID, holder business, exact input batch and source lot IDs and quantities, operation date; child batch identity, source allocation and genealogy |
| Dispatch | Trace | Event ID, sender/recipient business, source-lot allocations, date, transfer ID and pending status |
| Receipt | Trace | Event ID referencing transfer ID, authenticated intended recipient, receipt date; never a second purchase |
| Shipment evidence | CMIS | Event ID, authorized exporter ID, exact source-lot allocations from available stock, destination, date, immutable draft evidence hash; no official DDS or clearance |

`source_revision` means an authoritative monotonic record revision, not the mobile timestamp. A server-side adapter must establish this revision or implement equivalent versioning before out-of-order events can be accepted. Distinct credentials on one business need a normalized production model; the prototype intentionally uses one credential per business.

## Example synthetic requests

```json
{
  "source_system": "TRACE",
  "event_id": "PILOT-PURCHASE-A",
  "operation": "purchase",
  "schema_version": 1,
  "payload": {
    "buyer": "PILOT-BUYER",
    "plot_id": "PILOT-PLOT-COCOA-A",
    "commodity": "COCOA",
    "weight_kg": "300.000",
    "harvest_on": "2026-12-20",
    "purchased_on": "2026-12-25"
  }
}
```

```json
{
  "source_system": "TRACE",
  "event_id": "PILOT-DISPATCH-1",
  "operation": "dispatch",
  "schema_version": 1,
  "payload": {
    "sender": "PILOT-BUYER",
    "recipient": "PILOT-AGENCY",
    "sent_on": "2026-12-25",
    "lines": [
      {"batch_id":"PILOT-BATCH-EXAMPLE","lot_id":"PILOT-LOT-COCOA-A","weight_kg":"300.000"},
      {"batch_id":"PILOT-BATCH-EXAMPLE","lot_id":"PILOT-LOT-COCOA-B","weight_kg":"200.000"}
    ]
  }
}
```

## Code integration sequence

1. **Secure baseline first:** private source-only snapshot of the deployed Trace revision and any local source changes, redacted for secrets. Fetch CMIS and Trace source independently, compare working tree and deployment commit, verify actual startup/migrations and dependency manifests. No production checkout, git reset/pull, overwrite or restart. GitHub main is public and must not receive production credentials.
2. Create isolated staging branches in the two repositories; verify production deployment triggers and CI cannot deploy these branches. Create staging PostgreSQL/PostGIS database(s), storage, workers and service accounts entirely separate from live infrastructure. Fail closed if staging configuration is missing or points to a non-staging service.
3. Add explicit, additive CMIS migrations to establish a normalized business/license association, stable plot sourcing and immutable shipment evidence. Review existing `BatchController.ts`, `TransferController.ts`, `ShipmentController.ts`, and corresponding entities/routes. Do not rely on TypeORM auto-synchronization to create critical constraints. Preserve backwards-compatible read routes while introducing versioned write contracts. Require a migration rollback plan and an isolated schema verification.
4. Add Trace adapters to the verified production-derived source branch (not blindly to an unverified baseline). In staging review the deployed transaction service and its transaction schema, confirm incoming source lot/geometry references, quantity reservation, event/receipt IDs, accepted stock, split/merge relationships and existing local fixes. Add durable inbox/outbox, retry limits, conflict reporting and transactions. Only share source IDs/geospatial/evidence fields necessary for compliance; avoid unrestricted PII replication.
5. Ensure transfer custody validation is by holder + source lot + batch. A 500 kg lot may move through several businesses over its lifetime; do **not** subtract every historical handover from the original supply (that would incorrectly block legitimate sequential transfer). Preserve mass through the ledger: purchased quantity = available stock + pending transit + reserved shipment + approved loss/adjustments. Use row locks or atomic conditional updates in PostgreSQL and test concurrent races. Production must include supervised corrections/reversals and record release/cancellation logic.
6. Snapshot only source plots with an explicit positive contributing allocation, at draft creation. Use version/hash and exact quantities; freeze the evidence and revalidate at clearance if source status changed. Do not replace missing geodata with a guessed farm origin. Internal staging draft must never claim official DDS issuance. Quality inspection, approvals and official operator filing/reference are distinct.
7. Test the two real applications and APIs in staging, not just this in-process reference. Add tests for role-based access, malformed payloads and quantities, expired/revoked credentials, ambiguous duplicate origins, replay and out-of-order sync, concurrency, repeated movement, backdated custody, incomplete evidence, failed risk checks, multi-farm source exclusion, mobile offline replay, rollback, backup recovery, upload validation and failures without rate/PII leaks. Then conduct user acceptance with synthetic cocoa and coffee cases.
8. Production release is a separate and explicitly approved gate. Confirm hosting/price and backup plan before procuring resources. Preserve all verified production identifiers and do not launch migrations or tests against any QuickPick or real LACRA database.

## Pilot acceptance evidence

The executable test suite validates the reference semantics only. Passing it does not prove the current CMIS, actual deployed Trace service, mobile applications, or PostgreSQL implementations pass. Actual acceptance requires the source adapters and separate staging environment described above.
