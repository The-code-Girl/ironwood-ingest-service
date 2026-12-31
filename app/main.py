import json
from datetime import datetime, timezone
from typing import Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.auth import verify_token
from app.database import Base, engine, get_db
from app.ingest import normalize_timestamp
from app.models import (
    IngestBatch,
    Member,
    OutreachOutcome,
    QuarantineRecord,
)
from app.schemas import MemberResponse, MemberSearch, OutcomeCreate
from app.services import (
    ingest_records,
    load_member_exports,
    utc_now,
)

app = FastAPI(title="Ironwood Ingest Service", version="1.0.0")


@app.on_event("startup")
def startup():
    Base.metadata.create_all(bind=engine)


@app.get("/")
def root():
    return {
        "service": "Ironwood Ingest Service",
        "docs": "/docs",
        "health": "/health",
    }


def tenant_id_header(
    x_tenant_id: Optional[str] = Header(default=None),
    authenticated_tenant: str = Depends(verify_token),
):
    if x_tenant_id and x_tenant_id != authenticated_tenant:
        raise HTTPException(status_code=403, detail="Tenant access denied")
    return authenticated_tenant


def parse_utc(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    try:
        normalized = normalize_timestamp(value)
        return normalized
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Invalid timestamp") from exc


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/ready")
def ready(db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
        return {"status": "ready"}
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Database unavailable") from exc


@app.post("/ingest", dependencies=[Depends(verify_token)])
def ingest(
    db: Session = Depends(get_db),
    tenant_id: str = Depends(tenant_id_header),
):
    try:
        records, snapshot_date = load_member_exports()
        return ingest_records(
            db,
            records,
            snapshot_date,
            tenant_id=tenant_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/members/search", dependencies=[Depends(verify_token)])
def search_members(
    criteria: MemberSearch,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(tenant_id_header),
):
    query = db.query(Member).filter(Member.tenant_id == tenant_id)
    if criteria.last_name:
        query = query.filter(Member.last_name.ilike(f"%{criteria.last_name.strip()}%"))
    if criteria.care_manager:
        query = query.filter(Member.care_manager.ilike(f"%{criteria.care_manager.strip()}%"))
    total = query.count()
    rows = query.order_by(Member.last_name, Member.first_name).offset(
        (criteria.page - 1) * criteria.page_size
    ).limit(criteria.page_size).all()
    return {
        "items": [member_response(row) for row in rows],
        "page": criteria.page,
        "page_size": criteria.page_size,
        "total": total,
    }


@app.get("/members/{golden_member_id}", dependencies=[Depends(verify_token)])
def get_member(
    golden_member_id: str,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(tenant_id_header),
):
    member = db.query(Member).filter_by(
        tenant_id=tenant_id,
        golden_member_id=golden_member_id,
    ).first()
    if not member:
        raise HTTPException(status_code=404, detail="Member not found")
    return member_response(member)


def member_response(member: Member) -> dict:
    return {
        "golden_member_id": member.golden_member_id,
        "first_name": member.first_name,
        "last_name": member.last_name,
        "risk_score": member.risk_score,
        "open_gaps": json.loads(member.open_gaps),
        "care_manager": member.care_manager,
        "last_contact_at": member.last_contact_at,
        "outreach_opt_out": member.outreach_opt_out,
        "enrollment_status": member.enrollment_status,
    }


@app.get("/care-managers/{care_manager}/outreach", dependencies=[Depends(verify_token)])
def outreach(
    care_manager: str,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
    db: Session = Depends(get_db),
    tenant_id: str = Depends(tenant_id_header),
):
    query = db.query(Member).filter(
        Member.tenant_id == tenant_id,
        Member.care_manager == care_manager,
        Member.enrollment_status == "active",
        Member.outreach_opt_out.is_(False),
    )
    total = query.count()
    rows = query.all()

    def priority(member: Member):
        gaps = len(json.loads(member.open_gaps))
        contact = member.last_contact_at
        contact_key = datetime.min.replace(tzinfo=timezone.utc)
        if contact:
            contact_key = datetime.fromisoformat(contact)
        return (-member.risk_score, -gaps, contact_key)

    rows = sorted(rows, key=priority)
    rows = rows[(page - 1) * page_size:(page - 1) * page_size + page_size]
    return {
        "items": [member_response(row) for row in rows],
        "page": page,
        "page_size": page_size,
        "total": total,
    }


@app.post("/outcomes", dependencies=[Depends(verify_token)])
def create_outcome(
    payload: OutcomeCreate,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(tenant_id_header),
):
    member = db.query(Member).filter_by(
        tenant_id=tenant_id,
        golden_member_id=payload.golden_member_id,
    ).first()
    if not member:
        raise HTTPException(status_code=404, detail="Member not found")
    if member.outreach_opt_out is not False:
        raise HTTPException(status_code=409, detail="Member is not eligible for outreach")
    if member.care_manager != payload.care_manager:
        raise HTTPException(status_code=409, detail="Outcome care manager does not match member")

    contacted_at = parse_utc(payload.contacted_at) or utc_now()
    outcome = OutreachOutcome(
        tenant_id=tenant_id,
        golden_member_id=member.golden_member_id,
        care_manager=payload.care_manager,
        outcome=payload.outcome,
        notes=payload.notes,
        contacted_at=contacted_at,
        created_at=utc_now(),
    )
    db.add(outcome)

    existing = parse_utc(member.last_contact_at)
    new_time = datetime.fromisoformat(contacted_at)
    if existing is None or new_time >= datetime.fromisoformat(existing):
        member.last_contact_at = contacted_at
        member.last_contact_outcome = payload.outcome
        member.updated_at = utc_now()
    db.commit()
    db.refresh(outcome)
    return {
        "id": outcome.id,
        "golden_member_id": outcome.golden_member_id,
        "care_manager": outcome.care_manager,
        "outcome": outcome.outcome,
        "contacted_at": outcome.contacted_at,
        "created_at": outcome.created_at,
    }


@app.get("/admin/status", dependencies=[Depends(verify_token)])
def admin_status(
    db: Session = Depends(get_db),
    tenant_id: str = Depends(tenant_id_header),
):
    total = db.query(Member).filter_by(tenant_id=tenant_id).count()
    eligible = db.query(Member).filter_by(
        tenant_id=tenant_id,
        enrollment_status="active",
        outreach_opt_out=False,
    ).count()
    opted_out = db.query(Member).filter_by(
        tenant_id=tenant_id,
        outreach_opt_out=True,
    ).count()
    unknown = db.query(Member).filter(
        Member.tenant_id == tenant_id,
        Member.outreach_opt_out.is_(None),
    ).count()
    quarantined = db.query(QuarantineRecord).filter_by(tenant_id=tenant_id).count()
    batch_count = db.query(IngestBatch).filter_by(tenant_id=tenant_id).count()
    last = db.query(IngestBatch).filter_by(tenant_id=tenant_id).order_by(
        IngestBatch.started_at.desc()
    ).first()
    latest_counts = None
    if last:
        latest_counts = {
            "inserted": last.inserted_records,
            "updated": last.updated_records,
            "duplicates": last.duplicate_records,
            "quarantined": last.quarantined_records,
        }
    return {
        "total_members": total,
        "eligible_members": eligible,
        "opted_out_members": opted_out,
        "unknown_consent_members": unknown,
        "quarantined_records": quarantined,
        "total_ingestion_batches": batch_count,
        "last_ingestion_timestamp": last.completed_at if last else None,
        "last_ingestion_status": last.status if last else None,
        "latest_batch_counts": latest_counts,
    }

@app.get("/exports/helio/sms.csv", dependencies=[Depends(verify_token)])
def export_helio_sms(
    db: Session = Depends(get_db),
    tenant_id: str = Depends(tenant_id_header),
):
    import csv
    import hashlib
    import hmac
    import io
    import os

    from fastapi.responses import Response

    secret = os.getenv("HELIO_EXPORT_HMAC_KEY")
    if not secret:
        raise HTTPException(
            status_code=503,
            detail="Helio export is not configured",
        )

    members = db.query(Member).filter(
        Member.tenant_id == tenant_id,
        Member.enrollment_status == "active",
        Member.outreach_opt_out.is_(False),
    ).order_by(Member.golden_member_id).all()

    output = io.StringIO()
    writer = csv.writer(output)

    writer.writerow([
        "vendor_member_ref",
        "first_name",
        "phone",
        "language_code",
    ])

    for member in members:
        phone = (member.phone or "").strip()
        language = (member.preferred_language or "").strip().lower()
        first_name = (member.first_name or "").strip()
        if first_name.startswith(("=", "+", "-", "@")):
            first_name = "'" + first_name

        if not phone or not first_name:
            continue

        if language not in {"en", "es"}:
            continue

        reference_input = (
            f"{tenant_id}:{member.golden_member_id}"
        ).encode("utf-8")

        vendor_ref = hmac.new(
            secret.encode("utf-8"),
            reference_input,
            hashlib.sha256,
        ).hexdigest()[:32]

        writer.writerow([
            f"HLP-{vendor_ref}",
            first_name,
            phone,
            language.upper(),
        ])

    return Response(
        content=output.getvalue(),
        media_type="text/csv",
        headers={
            "Content-Disposition":
                'attachment; filename="helio_sms_export.csv"'
        },
    )
