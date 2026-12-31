import hashlib
import json
import re
from datetime import datetime, timezone


def normalize_name(value):
    return " ".join(str(value or "").strip().casefold().split())


def normalize_phone(value):
    return re.sub(r"\D", "", str(value or ""))


def normalize_opt_out(value):
    value = str(value or "").strip().casefold()

    if value in {"y", "yes", "1", "true"}:
        return True

    if value in {"n", "no", "0", "false"}:
        return False

    return None


def normalize_timestamp(value):
    if not value:
        return None

    parsed = datetime.fromisoformat(
        value.replace("Z", "+00:00")
    )

    if parsed.tzinfo is None:
        raise ValueError("Timestamp must include timezone")

    return parsed.astimezone(timezone.utc).isoformat()


def build_identity_key(record):
    last_name = normalize_name(record.get("last_name"))
    birth_year = record.get("birth_year")
    phone = normalize_phone(record.get("phone"))

    if not last_name or not birth_year or not phone:
        raise ValueError("Missing identity fields")

    return f"{last_name}|{birth_year}|{phone}"


def build_fingerprint(tenant_id, source, record):
    timestamp = normalize_timestamp(record.get("last_contact_at"))
    gaps = record.get("open_gaps") or []
    canonical_record = {
        "mbr_id": str(record.get("mbr_id") or "").strip(),
        "first_name": normalize_name(record.get("first_name")),
        "last_name": normalize_name(record.get("last_name")),
        "sex": str(record.get("sex") or "").strip().casefold(),
        "birth_year": int(record["birth_year"]) if record.get("birth_year") is not None else None,
        "preferred_language": str(record.get("preferred_language") or "").strip().casefold(),
        "phone": normalize_phone(record.get("phone")),
        "care_manager": str(record.get("care_manager") or "").strip(),
        "risk_score": float(record["risk_score"]) if record.get("risk_score") is not None else None,
        "open_gaps": sorted(str(gap).strip() for gap in gaps),
        "last_contact_at": timestamp,
        "last_contact_outcome": str(record.get("last_contact_outcome") or "").strip().casefold(),
        "outreach_opt_out": normalize_opt_out(record.get("outreach_opt_out")),
        "enrollment_status": str(record.get("enrollment_status") or "").strip().casefold(),
    }
    canonical = {"tenant_id": tenant_id, "source": source, "record": canonical_record}

    payload = json.dumps(
        canonical,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )

    return hashlib.sha256(payload.encode()).hexdigest()


def validate_record(record, snapshot_date):
    if not record.get("mbr_id"):
        raise ValueError("Missing source member ID")

    build_identity_key(record)

    if record.get("enrollment_status") not in {
        "active", "pending", "deceased"
    }:
        raise ValueError("Invalid enrollment status")

    risk_score = record.get("risk_score")
    if risk_score is None or float(risk_score) < 0:
        raise ValueError("Invalid risk score")

    timestamp = normalize_timestamp(record.get("last_contact_at"))

    if timestamp:
        contact_date = datetime.fromisoformat(timestamp).date()
        snapshot = datetime.strptime(snapshot_date, "%Y-%m-%d").date()

        if contact_date > snapshot:
            raise ValueError("Contact timestamp is after snapshot date")

    return timestamp


def make_golden_member_id(tenant_id, identity_key):
    value = f"{tenant_id}|{identity_key}"
    digest = hashlib.sha256(value.encode()).hexdigest()[:20].upper()
    return f"GM-{digest}"
