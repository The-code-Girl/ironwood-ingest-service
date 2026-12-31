from copy import deepcopy

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from sqlalchemy.orm import sessionmaker

from app.database import Base, get_db
from app.main import app
from app.models import Member, OutreachOutcome, QuarantineRecord
from app.services import ingest_records


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    yield session
    session.close()
    Base.metadata.drop_all(engine)


@pytest.fixture(autouse=True)
def override_database(db, monkeypatch):
    monkeypatch.setenv("APP_API_TOKEN", "local-dev-token")
    monkeypatch.setenv("APP_TENANT_ID", "ironwood-health-alliance")
    app.dependency_overrides[get_db] = lambda: db
    yield
    app.dependency_overrides.clear()


def member(**changes):
    record = {
        "mbr_id": "SYN-1",
        "first_name": "Ada",
        "last_name": "Lovelace",
        "sex": "F",
        "birth_year": 1980,
        "preferred_language": "en",
        "phone": "(317) 555-0100",
        "care_manager": "Care A",
        "risk_score": 2.5,
        "open_gaps": ["BCS"],
        "last_contact_at": "2026-12-20T10:00:00-05:00",
        "last_contact_outcome": "completed",
        "outreach_opt_out": "no",
        "enrollment_status": "active",
    }
    record.update(changes)
    return record


def test_first_ingestion(db):
    result = ingest_records(db, [member()], "2026-12-23")
    assert result["inserted"] == 1
    assert db.query(Member).count() == 1


def test_exact_replay(db):
    record = member()
    first = ingest_records(db, [record], "2026-12-23")
    replay = ingest_records(db, [record], "2026-12-23")
    assert first["inserted"] == 1
    assert replay["duplicates"] == 1
    assert replay["inserted"] == 0
    assert db.query(Member).count() == 1


def test_newer_timestamp_updates_member(db):
    ingest_records(db, [member()], "2026-12-23")
    changed = member(risk_score=3.5, last_contact_at="2026-12-21T10:00:00-05:00")
    result = ingest_records(db, [changed], "2026-12-23")
    assert result["updated"] == 1
    assert db.query(Member).one().risk_score == 3.5


def test_late_older_event_does_not_overwrite(db):
    ingest_records(db, [member(last_contact_at="2026-12-21T10:00:00Z", risk_score=3.0)], "2026-12-23")
    result = ingest_records(db, [member(last_contact_at="2026-12-20T10:00:00Z", risk_score=1.0)], "2026-12-23")
    assert result["stale"] == 1
    assert db.query(Member).one().risk_score == 3.0


def test_future_timestamp_is_quarantined(db):
    result = ingest_records(db, [member(last_contact_at="2026-12-24T10:00:00Z")], "2026-12-23")
    assert result["quarantined"] == 1
    assert db.query(Member).count() == 0


def test_missing_identity_is_quarantined(db):
    result = ingest_records(db, [member(phone="")], "2026-12-23")
    assert result["quarantined"] == 1


def test_null_timestamp_is_valid(db):
    result = ingest_records(db, [member(last_contact_at=None)], "2026-12-23")
    assert result["inserted"] == 1
    assert db.query(Member).one().last_contact_at is None


def test_same_timestamp_conflict_is_quarantined(db):
    ingest_records(db, [member()], "2026-12-23")
    result = ingest_records(db, [member(risk_score=4.0)], "2026-12-23")
    assert result["quarantined"] == 1
    assert db.query(Member).one().risk_score == 2.5


@pytest.mark.parametrize("value,expected", [("Y", True), ("yes", True), ("1", True), ("N", False), ("no", False), ("0", False), ("", None)])
def test_opt_out_normalization(db, value, expected):
    ingest_records(db, [member(outreach_opt_out=value)], "2026-12-23")
    assert db.query(Member).one().outreach_opt_out is expected


def test_outreach_eligibility_and_priority(db):
    records = [
        member(mbr_id="A", phone="111", first_name="A", last_name="Member", enrollment_status="active", outreach_opt_out="no", risk_score=3.0, open_gaps=["A"], last_contact_at=None),
        member(mbr_id="B", phone="222", first_name="B", last_name="Member", enrollment_status="active", outreach_opt_out="yes", risk_score=4.0),
        member(mbr_id="C", phone="333", first_name="C", last_name="Member", enrollment_status="pending", outreach_opt_out="no", risk_score=4.0),
        member(mbr_id="D", phone="444", first_name="D", last_name="Member", enrollment_status="active", outreach_opt_out="", risk_score=4.0),
    ]
    ingest_records(db, records, "2026-12-23")
    client = TestClient(app)
    response = client.get(
        "/care-managers/Care A/outreach",
        headers={"Authorization": "Bearer local-dev-token"},
    )
    assert response.status_code == 200
    assert response.json()["total"] == 1


def test_tenant_isolation(db):
    ingest_records(db, [member()], "2026-12-23", tenant_id="tenant-a")
    ingest_records(db, [member(mbr_id="SYN-2")], "2026-12-23", tenant_id="tenant-b")
    assert db.query(Member).filter_by(tenant_id="tenant-a").count() == 1
    assert db.query(Member).filter_by(tenant_id="tenant-b").count() == 1


def test_outcome_persistence(db, monkeypatch):
    ingest_records(db, [member()], "2026-12-23", tenant_id="tenant-a")
    member_row = db.query(Member).filter_by(tenant_id="tenant-a").one()
    monkeypatch.setenv("APP_TENANT_ID", "tenant-a")
    client = TestClient(app)
    response = client.post(
        "/outcomes",
        headers={"Authorization": "Bearer local-dev-token", "X-Tenant-ID": "tenant-a"},
        json={
            "golden_member_id": member_row.golden_member_id,
            "care_manager": "Care A",
            "outcome": "completed",
            "notes": "Test",
        },
    )
    assert response.status_code == 200
    assert db.query(OutreachOutcome).filter_by(tenant_id="tenant-a").count() == 1


def test_member_search_uses_request_body_and_respects_tenant(db):
    ingest_records(db, [member()], "2026-12-23")
    response = TestClient(app).post(
        "/members/search",
        headers={"Authorization": "Bearer local-dev-token"},
        json={"last_name": "Lovelace", "page": 1, "page_size": 10},
    )
    assert response.status_code == 200
    assert response.json()["total"] == 1


def test_authentication():
    client = TestClient(app)
    assert client.post("/members/search", json={}).status_code == 401
    assert client.get("/health").status_code == 200


def test_protected_route_fails_closed_without_configured_token(monkeypatch):
    monkeypatch.delenv("APP_API_TOKEN")
    response = TestClient(app).post(
        "/members/search",
        headers={"Authorization": "Bearer local-dev-token"},
        json={},
    )
    assert response.status_code == 503


def test_tenant_header_cannot_override_authenticated_tenant():
    response = TestClient(app).post(
        "/members/search",
        headers={
            "Authorization": "Bearer local-dev-token",
            "X-Tenant-ID": "another-tenant",
        },
        json={},
    )
    assert response.status_code == 403


def test_root_endpoint():
    response = TestClient(app).get("/")
    assert response.status_code == 200
    assert response.json() == {
        "service": "Ironwood Ingest Service",
        "docs": "/docs",
        "health": "/health",
    }


def test_ready_endpoint():
    client = TestClient(app)
    response = client.get("/ready")
    assert response.status_code == 200

def test_helio_export_includes_only_eligible_minimum_fields(db, monkeypatch):
    import csv
    import io

    monkeypatch.setenv("HELIO_EXPORT_HMAC_KEY", "test-export-secret")

    records = [
        member(mbr_id="EXPORT-1", first_name="Ada", phone="317-555-0101", preferred_language="en"),
        member(mbr_id="EXPORT-2", first_name="Grace", phone="317-555-0102", preferred_language="es"),
        member(mbr_id="EXPORT-3", phone="317-555-0103", outreach_opt_out="yes"),
        member(mbr_id="EXPORT-4", phone="317-555-0104", outreach_opt_out=""),
        member(mbr_id="EXPORT-5", phone="317-555-0105", enrollment_status="pending"),
        member(mbr_id="EXPORT-6", phone="317-555-0106", enrollment_status="deceased"),
        member(mbr_id="EXPORT-7", phone="317-555-0107", preferred_language="fr"),
    ]
    ingest_records(db, records, "2026-12-23")

    client = TestClient(app)
    response = client.get(
        "/exports/helio/sms.csv",
        headers={"Authorization": "Bearer local-dev-token"},
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]

    reader = csv.DictReader(io.StringIO(response.text))
    rows = list(reader)

    assert reader.fieldnames == [
        "vendor_member_ref", "first_name", "phone", "language_code"
    ]
    assert len(rows) == 2
    assert {row["first_name"] for row in rows} == {"Ada", "Grace"}
    assert {row["language_code"] for row in rows} == {"EN", "ES"}
    assert {row["phone"] for row in rows} == {"317-555-0101", "317-555-0102"}
    assert all(row["vendor_member_ref"].startswith("HLP-") for row in rows)
    member_a = db.query(Member).filter_by(source_mbr_id="EXPORT-1").one()
    import hashlib
    import hmac
    expected_ref = "HLP-" + hmac.new(
        b"test-export-secret",
        f"ironwood-health-alliance:{member_a.golden_member_id}".encode(),
        hashlib.sha256,
    ).hexdigest()[:32]
    assert next(row for row in rows if row["first_name"] == "Ada")["vendor_member_ref"] == expected_ref
    for private_value in (
        "EXPORT-1", "EXPORT-2", "risk_score", "open_gaps",
        "birth_year", "last_name", "last_contact_at",
    ):
        assert private_value not in response.text


def test_helio_export_requires_hmac_secret(monkeypatch):
    monkeypatch.delenv("HELIO_EXPORT_HMAC_KEY", raising=False)

    response = TestClient(app).get(
        "/exports/helio/sms.csv",
        headers={"Authorization": "Bearer local-dev-token"},
    )

    assert response.status_code == 503


def test_helio_export_requires_authentication(monkeypatch):
    monkeypatch.setenv("HELIO_EXPORT_HMAC_KEY", "test-export-secret")
    response = TestClient(app).get("/exports/helio/sms.csv")
    assert response.status_code == 401


def test_helio_export_escapes_spreadsheet_formula_names(db, monkeypatch):
    import csv
    import io

    monkeypatch.setenv("HELIO_EXPORT_HMAC_KEY", "test-export-secret")
    ingest_records(
        db,
        [member(mbr_id="FORMULA-1", first_name="=1+1", phone="317-555-0199")],
        "2026-12-23",
    )

    response = TestClient(app).get(
        "/exports/helio/sms.csv",
        headers={"Authorization": "Bearer local-dev-token"},
    )
    rows = list(csv.DictReader(io.StringIO(response.text)))
    assert response.status_code == 200
    assert rows[0]["first_name"] == "'=1+1"


def test_helio_export_is_tenant_scoped(db, monkeypatch):
    import csv
    import io

    monkeypatch.setenv("HELIO_EXPORT_HMAC_KEY", "test-export-secret")

    ingest_records(
        db,
        [member(mbr_id="TENANT-A", first_name="Visible")],
        "2026-12-23",
        tenant_id="ironwood-health-alliance",
    )
    ingest_records(
        db,
        [member(mbr_id="TENANT-B", first_name="Hidden")],
        "2026-12-23",
        tenant_id="another-tenant",
    )

    response = TestClient(app).get(
        "/exports/helio/sms.csv",
        headers={"Authorization": "Bearer local-dev-token"},
    )

    assert response.status_code == 200
    rows = list(csv.DictReader(io.StringIO(response.text)))
    assert [row["first_name"] for row in rows] == ["Visible"]
    assert "Hidden" not in response.text


def test_helio_export_excludes_missing_phone(db, monkeypatch):
    import csv
    import io

    monkeypatch.setenv("HELIO_EXPORT_HMAC_KEY", "test-export-secret")

    ingest_records(
        db,
        [
            member(mbr_id="PHONE-1", first_name="HasPhone", phone="317-555-0111"),
            member(mbr_id="PHONE-2", first_name="NoPhone", phone="317-555-0112"),
        ],
        "2026-12-23",
    )

    no_phone = db.query(Member).filter_by(source_mbr_id="PHONE-2").one()
    no_phone.phone = ""
    db.commit()

    response = TestClient(app).get(
        "/exports/helio/sms.csv",
        headers={"Authorization": "Bearer local-dev-token"},
    )

    rows = list(csv.DictReader(io.StringIO(response.text)))
    assert [row["first_name"] for row in rows] == ["HasPhone"]
