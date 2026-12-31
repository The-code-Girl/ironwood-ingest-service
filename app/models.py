from sqlalchemy import (
    Column, String, Integer, Float, Boolean, Text,
    UniqueConstraint, Index
)
from app.database import Base


class Member(Base):
    __tablename__ = "members"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(String, nullable=False, index=True)
    golden_member_id = Column(String, nullable=False)
    identity_key = Column(String, nullable=False)

    first_name = Column(String, nullable=False)
    last_name = Column(String, nullable=False)
    sex = Column(String)
    birth_year = Column(Integer)
    preferred_language = Column(String)
    phone = Column(String, nullable=False)
    care_manager = Column(String)

    risk_score = Column(Float, nullable=False, default=0)
    open_gaps = Column(Text, nullable=False, default="[]")

    last_contact_at = Column(String, nullable=True)
    last_contact_outcome = Column(String, nullable=True)

    outreach_opt_out = Column(Boolean, nullable=True)
    enrollment_status = Column(String, nullable=False)

    source_mbr_id = Column(String, nullable=False)
    source_snapshot_date = Column(String, nullable=False)
    updated_at = Column(String, nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "golden_member_id",
            name="uq_member_tenant_golden_id"
        ),
        UniqueConstraint(
            "tenant_id", "identity_key",
            name="uq_member_tenant_identity"
        ),
    )


class IngestEvent(Base):
    __tablename__ = "ingest_events"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(String, nullable=False)
    fingerprint = Column(String, nullable=False)
    source_mbr_id = Column(String, nullable=False)
    batch_id = Column(String, nullable=False)
    processed_at = Column(String, nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "fingerprint",
            name="uq_event_tenant_fingerprint"
        ),
    )


class IngestBatch(Base):
    __tablename__ = "ingest_batches"

    id = Column(String, primary_key=True)
    tenant_id = Column(String, nullable=False, index=True)
    source = Column(String, nullable=False)
    snapshot_date = Column(String, nullable=False)
    started_at = Column(String, nullable=False)
    completed_at = Column(String, nullable=True)
    total_records = Column(Integer, default=0)
    inserted_records = Column(Integer, default=0)
    updated_records = Column(Integer, default=0)
    duplicate_records = Column(Integer, default=0)
    quarantined_records = Column(Integer, default=0)
    status = Column(String, nullable=False, default="running")


class QuarantineRecord(Base):
    __tablename__ = "quarantine_records"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(String, nullable=False, index=True)
    batch_id = Column(String, nullable=False)
    source_mbr_id = Column(String, nullable=True)
    fingerprint = Column(String, nullable=True)
    reason = Column(String, nullable=False)
    raw_record = Column(Text, nullable=False)
    created_at = Column(String, nullable=False)
    status = Column(String, nullable=False, default="pending")


class OutreachOutcome(Base):
    __tablename__ = "outreach_outcomes"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(String, nullable=False, index=True)
    golden_member_id = Column(String, nullable=False)
    care_manager = Column(String, nullable=False)
    outcome = Column(String, nullable=False)
    notes = Column(Text, nullable=True)
    contacted_at = Column(String, nullable=False)
    created_at = Column(String, nullable=False)


Index("ix_member_tenant_care_manager", Member.tenant_id, Member.care_manager)
Index("ix_member_tenant_risk", Member.tenant_id, Member.risk_score)
