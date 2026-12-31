from typing import Optional
from pydantic import BaseModel, Field


class OutcomeCreate(BaseModel):
    golden_member_id: str
    care_manager: str
    outcome: str = Field(min_length=1, max_length=100)
    notes: Optional[str] = Field(default=None, max_length=1000)
    contacted_at: Optional[str] = None


class MemberSearch(BaseModel):
    last_name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    care_manager: Optional[str] = Field(default=None, min_length=1, max_length=100)
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=50, ge=1, le=100)


class MemberResponse(BaseModel):
    golden_member_id: str
    first_name: str
    last_name: str
    risk_score: float
    open_gaps: list[str]
    care_manager: Optional[str]
    last_contact_at: Optional[str]
    outreach_opt_out: Optional[bool]
    enrollment_status: str
