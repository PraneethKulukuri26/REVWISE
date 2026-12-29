from datetime import date, datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints


class Place(BaseModel):
    """Where a document says it."""

    evidence_id: str
    page: int
    row: int | None = None
    procedure: str | None = None
    step: int | None = None
    quote: str


class Side(BaseModel):
    says: str
    document_id: str
    document: str
    differs: bool  # from the highest-ranked source, so this is where to look first
    places: list[Place]


class Discrepancy(BaseModel):
    id: str
    product_family: str
    part_number: str
    attribute: str
    sides: list[Side]
    machines: list[str]
    machine_count: int
    first_seen_at: datetime
    changed_at: datetime
    resolved_at: datetime | None
    owner_id: str | None
    owner: str | None
    due_on: date | None
    note: str | None


class Plan(BaseModel):
    """Only what is given is changed. `mine` takes the entry or gives it back."""

    model_config = ConfigDict(extra="forbid")
    mine: bool | None = None
    due_on: date | None = None
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] | None = None


class CheckResult(BaseModel):
    opened: int
    closed: int
    open: int
