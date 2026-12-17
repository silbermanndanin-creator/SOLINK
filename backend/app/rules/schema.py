"""Rule definition schema (validated JSON stored on exception_rules.definition)."""
from typing import Literal, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")

from app.pos.canonical import EVENT_TYPES
from app.models.pos import POS_CAPABILITIES

FIELDS: dict[str, str] = {
    "event_type": "str", "amount_cents": "int", "abs_amount_cents": "int", "payment_method": "str",
    "operator_ref": "str", "manager_ref": "str", "has_manager_auth": "bool", "register_id": "int",
    "location_id": "int", "hour_local": "int", "weekday_local": "str", "outside_trading_hours": "bool",
    "transaction_status": "str", "transaction_was_completed": "bool", "minutes_since_completion": "float",
    "discount_pct": "float", "discount_kind": "str", "reason": "str", "has_reason": "bool",
    "transaction_gross_cents": "int", "item_count": "int",
    # reconciliation source
    "variance_cents": "int", "abs_variance_cents": "int",
}
CMPS = ("eq", "ne", "gt", "gte", "lt", "lte", "in", "not_in", "contains", "is_null", "not_null")


class Condition(_Strict):
    field: str
    cmp: Literal["eq", "ne", "gt", "gte", "lt", "lte", "in", "not_in", "contains", "is_null", "not_null"]
    value: object = None

    @field_validator("field")
    @classmethod
    def _f(cls, v: str) -> str:
        if v not in FIELDS:
            raise ValueError(f"unknown field {v!r}")
        return v


class Group(_Strict):
    op: Literal["and", "or"] = "and"
    items: list[Union["Group", Condition]] = Field(default_factory=list)


class Aggregate(_Strict):
    group_by: Literal["operator_ref", "register_id", "location_id"] = "operator_ref"
    window_minutes: int = Field(ge=1, le=7 * 24 * 60)
    min_count: int = Field(ge=2, le=1000)
    min_sum_cents: int | None = None


class RuleScope(_Strict):
    location_ids: list[int] = Field(default_factory=list)
    register_ids: list[int] = Field(default_factory=list)
    payment_methods: list[str] = Field(default_factory=list)


class Schedule(_Strict):
    days: list[Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]] = Field(default_factory=list)
    start: str | None = None  # HH:MM local
    end: str | None = None


class DrawerMatch(_Strict):
    """source=video_drawer: a drawer opening seen on camera needs a POS sale on that register within this window."""
    window_seconds: int = Field(default=120, ge=10, le=1800)


class RuleDefinition(_Strict):
    source: Literal["events", "reconciliation", "exceptions", "video_drawer"] = "events"
    event_types: list[str] = Field(default_factory=list)
    conditions: Group = Field(default_factory=Group)
    aggregate: Aggregate | None = None
    drawer: DrawerMatch | None = None
    scope: RuleScope = Field(default_factory=RuleScope)
    schedule: Schedule | None = None
    requires: list[str] = Field(default_factory=list)
    summary: str | None = None  # human description of what is being matched

    @field_validator("event_types")
    @classmethod
    def _et(cls, v: list[str]) -> list[str]:
        bad = [e for e in v if e not in EVENT_TYPES]
        if bad:
            raise ValueError(f"unknown event types {bad}")
        return v

    @field_validator("requires")
    @classmethod
    def _req(cls, v: list[str]) -> list[str]:
        bad = [c for c in v if c not in POS_CAPABILITIES]
        if bad:
            raise ValueError(f"unknown capabilities {bad}")
        return v


Group.model_rebuild()
