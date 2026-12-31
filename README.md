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
export DATABASE_URL='sqlite:///./ironwood.db'
```

## Endpoints

- `GET /health` - unauthenticated liveness check
- `GET /ready` - database readiness check
- `POST /ingest` - load `data/members_page_*.json`
- `GET /members/{golden_member_id}` - tenant-scoped member lookup
- `GET /members/search?last_name=&care_manager=&page=1&page_size=50`
- `GET /care-managers/{care_manager}/outreach?page=1&page_size=50`
- `POST /outcomes`
- `GET /admin/status`

All endpoints except `/health` and `/ready` require `Authorization: Bearer <APP_API_TOKEN>`. Tenant isolation is selected with `X-Tenant-ID`; the default tenant is `ironwood-health-alliance`.

Example:

```bash
curl -H "Authorization: Bearer local-dev-token" \
     -H "X-Tenant-ID: ironwood-health-alliance" \
     http://127.0.0.1:8000/admin/status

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
  -e DATABASE_URL='sqlite:///./data/ironwood.db' \
  -v ironwood-data:/app/data \
  ironwood-ingest
```

For a public deployment, replace the SQLite volume with a persistent PostgreSQL `DATABASE_URL` and configure a secret for `APP_API_TOKEN`.

## Architecture note (300 words maximum)

For 5 million records per tenant, ingestion should move to durable queue-backed jobs with one batch or page per message. Producers should apply rate limits and backpressure from queue depth, database latency, and worker capacity. Each record can be validated and fingerprinted independently, then committed with a tenant-scoped transaction; PostgreSQL unique constraints on `(tenant_id, fingerprint)` and `(tenant_id, identity_key)` provide replay and identity race protection. Store golden members and source provenance separately, and partition append-heavy quarantine and event tables by tenant or time, with indexes on `(tenant_id, identity_key)`, `(tenant_id, golden_member_id)`, and outreach filters. Tenant ID must be required in every primary query and guard every foreign key. PostgreSQL row locking or transaction retry can serialize concurrent updates for the same identity.

Use dead-letter queues for poison records and retryable failures separately. Retries must remain safe because event fingerprints and database transactions make repeated delivery idempotent. Scale API reads with read replicas and short-lived Redis caching for admin/search responses, with cache keys always tenant-prefixed and invalidation after successful ingestion. Keep member writes on the primary.

Observability should include batch ID, tenant ID, counts, durations, queue lag, and quarantine rate, never names or other PHI. Use health for process liveness and readiness for database/queue readiness. Keep encrypted backups and object storage for original quarantined records. Migration to PostgreSQL also enables stronger concurrency, partition maintenance, connection pooling, and operational recovery.

## AI usage note (150 words maximum)

AI assistance was used to structure the implementation plan, reason about identity matching and idempotency, review merge edge cases, draft tests and documentation, and debug failing code. I reviewed the resulting implementation and test behavior, and I am responsible for validating it in this project and explaining the design decisions.