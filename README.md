# Ironwood Ingest Service

FastAPI ingestion and care-outreach service for the Ironwood Health Alliance assessment.

## Overview

The service ingests three JSON member pages, normalizes identity and export fields, creates stable tenant-scoped golden member IDs, quarantines bad records, and serves authenticated member/outreach APIs.

## Local setup

```bash
cd ~/ironwood-ingest-service
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

Set `APP_API_TOKEN` and optionally `DATABASE_URL`:

```bash
export APP_API_TOKEN='local-dev-token'
export APP_TENANT_ID='ironwood-health-alliance'
export DATABASE_URL='sqlite:///./ironwood.db'
```

For deployment, `APP_API_TOKEN` is required; requests fail closed if it is missing. Each service instance is bound to `APP_TENANT_ID`. An optional `X-Tenant-ID` must match that configured tenant, so changing the header cannot grant access to another tenant. To host multiple tenants, deploy an instance with a distinct credential and tenant configuration for each, or replace this prototype authentication with an identity provider that issues tenant-scoped claims.

## Endpoints

- `GET /health` - unauthenticated liveness check
- `GET /ready` - database readiness check
- `POST /ingest` - load `data/members_page_*.json`
- `GET /members/{golden_member_id}` - tenant-scoped member lookup
- `POST /members/search` - search criteria and pagination in a JSON body (avoids placing member names in URLs)
- `GET /care-managers/{care_manager}/outreach?page=1&page_size=50`
- `POST /outcomes`
- `GET /admin/status`

All endpoints except `/`, `/health`, and `/ready` require `Authorization: Bearer <APP_API_TOKEN>`. The authenticated service instance determines the tenant; a mismatching `X-Tenant-ID` is rejected.

Example:

```bash
curl -H "Authorization: Bearer local-dev-token" \
     http://127.0.0.1:8000/admin/status

curl -X POST http://127.0.0.1:8000/members/search \
  -H "Authorization: Bearer local-dev-token" \
  -H "Content-Type: application/json" \
  -d '{"last_name":"Example","page":1,"page_size":20}'

curl -X POST http://127.0.0.1:8000/outcomes \
  -H "Authorization: Bearer local-dev-token" \
  -H "Content-Type: application/json" \
  -d '{"golden_member_id":"GM-...","care_manager":"Huang J.","outcome":"completed","notes":"Reached member"}'
```

## Ingestion behavior

The export snapshot is loaded from all `members_page_*.json` files. Exact replay is detected with a canonical, SHA-256 fingerprint stored per tenant. The canonical value normalizes names, phone digits, timestamps, consent, enrollment, language, and care-gap order. Harmless formatting changes may therefore replay cleanly, while semantic field changes create a new event.

Identity is normalized last name + birth year + phone. Missing identity fields are quarantined. `mbr_id` is source provenance, not the permanent golden identity. The golden ID is stable and opaque for API routes.

`last_contact_at` is the event timestamp and timezone offsets are converted to UTC. A newer timestamp wins. A late older event is marked stale and does not overwrite the member. Missing timestamps are valid for initial records. Records with timestamps after the snapshot date are quarantined. At equal timestamps, changed content is ambiguous and quarantined; exact replay is handled first.

Member attributes may change independently of `last_contact_at`; the service cannot detect field versions that lack a timestamp or source event ID. If a newer export omits a timestamp while changing another field, it is conservatively quarantined rather than guessed.

Invalid records are quarantined individually with batch ID, source reference, reason, fingerprint, and original JSON; processing continues. Valid and invalid replay behavior is isolated through deterministic fingerprints.

## Consent and outreach

Outreach includes only active, explicitly unopted-out members assigned to the requested care manager. Blank consent and all opted-out values are excluded. Outreach ordering is risk score descending, open-gap count descending, then oldest/never-contacted first. Ties preserve member ID/database order. An outcome cannot be persisted for opted-out or unknown-consent members and must match the member's care manager.

When an outcome's contact timestamp is newer than or equal to the member timestamp, it updates `last_contact_at` and `last_contact_outcome`.

## Claims and data assumptions

Care gaps come only from `open_gaps` in the member exports. `recent_claims.json` is not applied. A future claims extension should use claim-event IDs, claim dates, and separately audited care-gap merge rules.

## Data issues found and handling

I inspected all three pages (115 records total), checked the field values, then verified the ingestion and quarantine counts. Twenty records have null `last_contact_at`; these are valid, retained, and ranked as never contacted. Seventeen records have blank consent; they are stored as unknown and excluded from outreach. Two records have UTC contact dates after the export snapshot and are quarantined so a source timestamp error cannot make them appear current. Three records conflict at the same identity and event time; those are quarantined rather than resolved by arrival order. Risk scores reach 4.01, so imposing a presumed 0–1 cap would incorrectly reject higher-risk records; validation rejects missing or negative scores instead. This run inserted 110 records and quarantined five. Care gaps are taken from the member export; claims are deliberately not merged.

## Testing

```bash
pytest -v
```

The suite covers replay, merge ordering, quarantine, consent, tenant isolation, outcomes, authentication, and health/readiness.

## Docker

```bash
docker build -t ironwood-ingest .
docker run --rm -p 8000:8000 \
  -e APP_API_TOKEN='local-dev-token' \
  -e APP_TENANT_ID='ironwood-health-alliance' \
  -e DATABASE_URL='sqlite:////app/db/ironwood.db' \
  -v ironwood-db:/app/db \
  ironwood-ingest
```

The database volume is separate from `/app/data`, preserving the copied JSON exports. For public deployment, configure `APP_API_TOKEN`, `APP_TENANT_ID`, and a persistent PostgreSQL `DATABASE_URL` through the host's secret settings.

## Deployment

Live service: https://ironwood-ingest-service.onrender.com

## Cut list

- Queue-backed ingestion, worker backpressure, retries, and a dead-letter queue are future scale work; the current import runs synchronously.
- `recent_claims.json` is not merged into care gaps.
- Independent source versions for member attributes are unavailable; the current merge uses `last_contact_at` as the event ordering timestamp.
- Production multi-tenant identity-provider claims, per-role authorization, rate limiting, and concurrent-write retry/locking need further hardening.
- Metrics endpoint, query-plan evidence, and a worklist UI were not implemented; the UI is outside this assessment scope.

## Architecture note
For 5 million records per tenant, ingestion should move to durable queue-backed jobs with one batch or page per message. Producers should apply rate limits and backpressure from queue depth, database latency, and worker capacity. Each record can be validated and fingerprinted independently, then committed with a tenant-scoped transaction; PostgreSQL unique constraints on `(tenant_id, fingerprint)` and `(tenant_id, identity_key)` provide replay and identity race protection. Store golden members and source provenance separately, and partition append-heavy quarantine and event tables by tenant or time, with indexes on `(tenant_id, identity_key)`, `(tenant_id, golden_member_id)`, and outreach filters. Tenant ID must be required in every primary query and guard every foreign key. PostgreSQL row locking or transaction retry can serialize concurrent updates for the same identity.

Use dead-letter queues for poison records and retryable failures separately. Retries must remain safe because event fingerprints and database transactions make repeated delivery idempotent. Scale API reads with read replicas and short-lived Redis caching for admin/search responses, with cache keys always tenant-prefixed and invalidation after successful ingestion. Keep member writes on the primary.

Observability should include batch ID, tenant ID, counts, durations, queue lag, and quarantine rate, never names or other PHI. Use health for process liveness and readiness for database/queue readiness. Keep encrypted backups and object storage for original quarantined records. Migration to PostgreSQL also enables stronger concurrency, partition maintenance, connection pooling, and operational recovery.

## AI usage note

I used GitHub Copilot to help structure the work, review merge/idempotency logic, draft tests and documentation, and troubleshoot deployment. An early AI-assisted validation assumed risk scores were capped at 1.0; I noticed valid supplied values exceeded that range and that the first import quarantined many otherwise valid rows, inspected the actual data, and changed validation to reject only missing or negative scores. I reviewed the code and tests, ran the test suite, configured the Render database and service, and verified health, readiness, ingestion, and replay responses. The queue architecture and claims exclusion are documented as future work and an explicit assumption, not completed features.