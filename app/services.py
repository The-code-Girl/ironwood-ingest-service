import json
import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy.exc import IntegrityError

from app.models import (
    Member, IngestEvent, IngestBatch, QuarantineRecord
)
from app.ingest import (
    validate_record,
    build_identity_key,
    build_fingerprint,
    make_golden_member_id,
    normalize_opt_out,
)

logger = logging.getLogger("ironwood.ingest")

DEFAULT_TENANT_ID = "ironwood-health-alliance"
SOURCE_ID = "member-export"


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def parse_time(value):
    if not value:
        return None
    return datetime.fromisoformat(value)


def get_tenant_id(db, tenant_id=None):
    return tenant_id or DEFAULT_TENANT_ID


def load_member_exports(base_dir="data"):
    base = Path(base_dir)
    records = []
    snapshots = set()
    for path in sorted(base.glob("members_page_*.json")):
        payload = json.loads(path.read_text())
        snapshots.add(payload["snapshot_date"])
        records.extend(payload["data"])
    if not records:
        raise ValueError("No member export pages found")
    if len(snapshots) != 1:
        raise ValueError("Member export pages have conflicting snapshot dates")
    return records, next(iter(snapshots))


def ingest_records(db, records, snapshot_date, source=SOURCE_ID, tenant_id=None):
    tenant_id = tenant_id or DEFAULT_TENANT_ID
    batch_id = str(uuid.uuid4())

    batch = IngestBatch(
        id=batch_id,
        tenant_id=tenant_id,
        source=source,
        snapshot_date=snapshot_date,
        started_at=utc_now(),
        total_records=len(records),
        status="running",
    )
    db.add(batch)
    db.commit()

    counts = {
        "inserted": 0,
        "updated": 0,
        "duplicates": 0,
        "stale": 0,
        "quarantined": 0,
    }

    for record in records:
        fingerprint = None
        try:
            timestamp = validate_record(record, snapshot_date)
            identity_key = build_identity_key(record)
            fingerprint = build_fingerprint(tenant_id, source, record)

            existing_event = db.query(IngestEvent).filter_by(
                tenant_id=tenant_id,
                fingerprint=fingerprint,
            ).first()

            if existing_event:
                counts["duplicates"] += 1
                continue

            member = db.query(Member).filter_by(
                tenant_id=tenant_id,
                identity_key=identity_key,
            ).first()

            if member is None:
                member = Member(
                    tenant_id=tenant_id,
                    golden_member_id=make_golden_member_id(
                            tenant_id, identity_key
                    ),
                    identity_key=identity_key,
                    first_name=record["first_name"].strip(),
                    last_name=record["last_name"].strip(),
                    sex=record.get("sex"),
                    birth_year=int(record["birth_year"]),
                    preferred_language=record.get("preferred_language"),
                    phone=record["phone"],
                    care_manager=record.get("care_manager"),
                    risk_score=float(record["risk_score"]),
                    open_gaps=json.dumps(record.get("open_gaps") or []),
                    last_contact_at=timestamp,
                    last_contact_outcome=record.get("last_contact_outcome"),
                    outreach_opt_out=normalize_opt_out(
                        record.get("outreach_opt_out")
                    ),
                    enrollment_status=record["enrollment_status"],
                    source_mbr_id=record["mbr_id"],
                    source_snapshot_date=snapshot_date,
                    updated_at=utc_now(),
                )
                db.add(member)
                counts["inserted"] += 1

            else:
                old_time = parse_time(member.last_contact_at)
                new_time = parse_time(timestamp)

                if old_time is not None and (
                    new_time is None or new_time < old_time
                ):
                    counts["stale"] += 1

                elif old_time == new_time and old_time is not None:
                    # Different content at the same event time is ambiguous.
                    raise ValueError(
                        "Conflicting record with identical event timestamp"
                    )

                elif old_time is None and new_time is None:
                    raise ValueError(
                        "Conflicting records without event timestamps"
                    )

                else:
                    member.first_name = record["first_name"].strip()
                    member.last_name = record["last_name"].strip()
                    member.sex = record.get("sex")
                    member.birth_year = int(record["birth_year"])
                    member.preferred_language = record.get(
                        "preferred_language"
                    )
                    member.phone = record["phone"]
                    member.care_manager = record.get("care_manager")
                    member.risk_score = float(record["risk_score"])
                    member.open_gaps = json.dumps(
                        record.get("open_gaps") or []
                    )
                    member.last_contact_at = timestamp
                    member.last_contact_outcome = record.get(
                        "last_contact_outcome"
                    )
                    member.outreach_opt_out = normalize_opt_out(
                        record.get("outreach_opt_out")
                    )
                    member.enrollment_status = record["enrollment_status"]
                    member.source_mbr_id = record["mbr_id"]
                    member.source_snapshot_date = snapshot_date
                    member.updated_at = utc_now()
                    counts["updated"] += 1

            db.add(IngestEvent(
                tenant_id=tenant_id,
                fingerprint=fingerprint,
                source_mbr_id=record["mbr_id"],
                batch_id=batch_id,
                processed_at=utc_now(),
            ))

            db.commit()

        except Exception as exc:
            db.rollback()
            try:
                fingerprint = fingerprint or build_fingerprint(tenant_id, source, record)
            except Exception:
                payload = json.dumps({"tenant_id": tenant_id, "source": source, "record": record}, sort_keys=True, default=str)
                import hashlib
                fingerprint = hashlib.sha256(payload.encode()).hexdigest()

            existing = db.query(QuarantineRecord).filter_by(
                tenant_id=tenant_id,
                fingerprint=fingerprint,
            ).first()
            if not existing:
                db.add(QuarantineRecord(
                    tenant_id=tenant_id,
                    batch_id=batch_id,
                    source_mbr_id=record.get("mbr_id"),
                    fingerprint=fingerprint,
                    reason=str(exc)[:500],
                    raw_record=json.dumps(record, default=str),
                    created_at=utc_now(),
                    status="pending",
                ))
                db.commit()
                counts["quarantined"] += 1

            # Log only non-PHI information.
            logger.warning(
                "Record quarantined",
                extra={"batch_id": batch_id, "reason": str(exc)[:100]},
            )

    batch = db.query(IngestBatch).filter_by(id=batch_id).first()
    batch.completed_at = utc_now()
    batch.inserted_records = counts["inserted"]
    batch.updated_records = counts["updated"]
    batch.duplicate_records = counts["duplicates"]
    batch.quarantined_records = counts["quarantined"]
    batch.status = "completed"
    db.commit()

    return {"batch_id": batch_id, **counts}
