import csv
import io
from datetime import date, datetime, time, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import and_, asc, cast, desc, exists, func, or_, select, Time
from sqlalchemy.orm import Session, selectinload

from app.api.deps import Scope, require, resolve_location_ids
from app.api.serializers import event_out, exception_out, iso, tx_summary
from app.core.db import get_db
from app.core.money import MoneyParseError, format_aud, parse_money_to_cents
from app.core.timeutil import local_day_bounds_utc
from app.models import (ExceptionEvent, ExceptionRule, Location, Organisation, Payment, Refund, Discount, Register,
                        SavedSearch, Transaction, TransactionEvent, TransactionItem)
from app.services.audit import audit
from app.services.playback import resolve_for_event

router = APIRouter(prefix="/api/transactions", tags=["transactions"])
SORTABLE = {"time": Transaction.first_event_at, "amount": Transaction.gross_cents, "status": Transaction.status,
            "register": Transaction.register_id, "operator": Transaction.operator_ref,
            "payment_method": Transaction.payment_method, "external_id": Transaction.external_id,
            "discount": Transaction.discount_cents, "refund": Transaction.refund_cents}


class TxFilters(BaseModel):
    date_from: date | None = None
    date_to: date | None = None
    time_from: str | None = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    time_to: str | None = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    location_id: int | None = None
    register_id: int | None = None
    operator: str | None = None
    payment_method: str | None = None
    transaction_type: str | None = None
    status: str | None = None
    amount_min: str | None = None
    amount_max: str | None = None
    product: str | None = None
    discount_min: str | None = None
    refund_min: str | None = None
    exception_rule: str | None = None
    exception_status: str | None = None
    has_exceptions: bool | None = None
    q: str | None = None


def _money_str(c: int | None) -> str:
    """Integer cents -> '12.50' without floating point."""
    if c is None:
        return ""
    return f"{'-' if c < 0 else ''}{abs(c) // 100}.{abs(c) % 100:02d}"


def _cents(v: str | None, name: str) -> int | None:
    try:
        return parse_money_to_cents(v) if v not in (None, "") else None
    except MoneyParseError as exc:
        raise HTTPException(422, f"{name}: {exc}") from exc


def build_query(db: Session, scope: Scope, f: TxFilters):
    loc_ids = resolve_location_ids(scope, db, f.location_id)
    tz = db.get(Organisation, scope.org_id).timezone
    if f.location_id:
        tz = db.get(Location, f.location_id).timezone
    conds = [Transaction.organisation_id == scope.org_id, Transaction.location_id.in_(loc_ids)]
    if f.date_from:
        conds.append(Transaction.first_event_at >= local_day_bounds_utc(f.date_from, tz)[0])
    if f.date_to:
        conds.append(Transaction.first_event_at < local_day_bounds_utc(f.date_to, tz)[1])
    local_time = cast(func.timezone(tz, Transaction.first_event_at), Time)
    if f.time_from:
        conds.append(local_time >= time.fromisoformat(f.time_from))
    if f.time_to:
        conds.append(local_time <= time.fromisoformat(f.time_to))
    if f.register_id:
        conds.append(Transaction.register_id == f.register_id)
    if f.operator:
        conds.append(Transaction.operator_ref == f.operator)
    if f.payment_method:
        conds.append(Transaction.payment_method == f.payment_method)
    if f.transaction_type:
        conds.append(Transaction.transaction_type == f.transaction_type)
    if f.status:
        conds.append(Transaction.status.in_(f.status.split(",")))
    if (v := _cents(f.amount_min, "amount_min")) is not None:
        conds.append(Transaction.gross_cents >= v)
    if (v := _cents(f.amount_max, "amount_max")) is not None:
        conds.append(Transaction.gross_cents <= v)
    if (v := _cents(f.discount_min, "discount_min")) is not None:
        conds.append(Transaction.discount_cents >= v)
    if (v := _cents(f.refund_min, "refund_min")) is not None:
        conds.append(Transaction.refund_cents >= v)
    if f.product:
        conds.append(exists().where(TransactionItem.transaction_id == Transaction.id,
                                    TransactionItem.product_name.ilike(f"%{f.product}%")))
    if f.exception_rule or f.exception_status or f.has_exceptions is not None:
        ex_conds = [ExceptionEvent.transaction_id == Transaction.id]
        if f.exception_rule:
            ex_conds.append(ExceptionEvent.rule_code == f.exception_rule)
        if f.exception_status:
            ex_conds.append(ExceptionEvent.status == f.exception_status)
        e = exists().where(*ex_conds)
        conds.append(~e if f.has_exceptions is False else e)
    if f.q:
        conds.append(or_(Transaction.external_id.ilike(f"%{f.q}%"), Transaction.order_id.ilike(f"%{f.q}%")))
    return and_(*conds)


def _filters(date_from: date | None = None, date_to: date | None = None, time_from: str | None = None,
             time_to: str | None = None, location_id: int | None = None, register_id: int | None = None,
             operator: str | None = None, payment_method: str | None = None, transaction_type: str | None = None,
             status: str | None = None, amount_min: str | None = None, amount_max: str | None = None,
             product: str | None = None, discount_min: str | None = None, refund_min: str | None = None,
             exception_rule: str | None = None, exception_status: str | None = None,
             has_exceptions: bool | None = None, q: str | None = None) -> TxFilters:
    return TxFilters(**{k: v for k, v in locals().items()})


@router.get("")
def list_transactions(f: TxFilters = Depends(_filters), sort: str = "time", direction: str = "desc",
                      page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200),
                      scope: Scope = Depends(require("transactions.view")), db: Session = Depends(get_db)):
    where = build_query(db, scope, f)
    col = SORTABLE.get(sort)
    if col is None:
        raise HTTPException(422, f"cannot sort by {sort}")
    order = desc(col) if direction == "desc" else asc(col)
    agg = db.execute(select(func.count(Transaction.id), func.coalesce(func.sum(Transaction.gross_cents), 0))
                     .where(where)).one()
    exc_count = db.scalar(select(func.count(ExceptionEvent.id)).join(Transaction, Transaction.id == ExceptionEvent.transaction_id)
                          .where(where))
    rows = list(db.scalars(select(Transaction).where(where).order_by(order, desc(Transaction.id))
                           .offset((page - 1) * page_size).limit(page_size)))
    ids = [t.id for t in rows]
    counts = dict(db.execute(select(ExceptionEvent.transaction_id, func.count()).where(
        ExceptionEvent.transaction_id.in_(ids)).group_by(ExceptionEvent.transaction_id)).all()) if ids else {}
    regs = {r.id: r.name for r in db.scalars(select(Register).where(Register.organisation_id == scope.org_id))}
    return {"items": [tx_summary(t, register_name=regs.get(t.register_id), exception_count=counts.get(t.id, 0)) for t in rows],
            "page": page, "page_size": page_size, "total": int(agg[0]), "total_value_cents": int(agg[1]),
            "exception_count": int(exc_count or 0)}


@router.get("/export.csv")
def export_csv(f: TxFilters = Depends(_filters), scope: Scope = Depends(require("transactions.export")),
               db: Session = Depends(get_db)):
    where = build_query(db, scope, f)
    regs = {r.id: r.code for r in db.scalars(select(Register).where(Register.organisation_id == scope.org_id))}
    tz = db.get(Organisation, scope.org_id).timezone
    n = db.scalar(select(func.count(Transaction.id)).where(where))
    if n > 100_000:
        raise HTTPException(413, "export limited to 100,000 rows; narrow the filters")
    audit(db, action="transactions.export", org_id=scope.org_id, user_id=scope.user.id, ip=scope.ip,
          details={"filters": f.model_dump(mode="json", exclude_none=True), "rows": n})
    db.commit()

    def gen():
        from zoneinfo import ZoneInfo
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["transaction_id", "order_id", "register", "operator", "status", "type", "payment_method",
                    "first_event_local", "completed_local", "gross_aud", "discount_aud", "refund_aud", "gst_aud"])
        yield buf.getvalue()
        for t in db.scalars(select(Transaction).where(where).order_by(Transaction.first_event_at).execution_options(yield_per=1000)):
            buf.seek(0)
            buf.truncate()
            fmt = lambda d: d.astimezone(ZoneInfo(tz)).strftime("%d/%m/%Y %H:%M:%S") if d else ""  # noqa: E731
            money = _money_str  # noqa: E731
            w.writerow([t.external_id, t.order_id or "", regs.get(t.register_id, ""), t.operator_ref or "", t.status,
                        t.transaction_type, t.payment_method or "", fmt(t.first_event_at), fmt(t.completed_at),
                        money(t.gross_cents), money(t.discount_cents), money(t.refund_cents), money(t.gst_cents)])
            yield buf.getvalue()
    return StreamingResponse(gen(), media_type="text/csv",
                             headers={"Content-Disposition": "attachment; filename=transactions.csv"})


@router.get("/saved-searches")
def list_saved(scope: Scope = Depends(require("transactions.view")), db: Session = Depends(get_db)):
    rows = db.scalars(select(SavedSearch).where(SavedSearch.user_id == scope.user.id).order_by(SavedSearch.name))
    return [{"id": s.id, "name": s.name, "filters": s.filters, "scope": s.scope} for s in rows]


class SavedIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    filters: dict
    scope: str = "transactions"


@router.post("/saved-searches", status_code=201)
def create_saved(body: SavedIn, scope: Scope = Depends(require("transactions.view")), db: Session = Depends(get_db)):
    TxFilters.model_validate(body.filters) if body.scope == "transactions" else None
    s = SavedSearch(organisation_id=scope.org_id, user_id=scope.user.id, name=body.name, filters=body.filters, scope=body.scope)
    db.add(s)
    db.commit()
    return {"id": s.id, "name": s.name, "filters": s.filters, "scope": s.scope}


@router.delete("/saved-searches/{sid}")
def delete_saved(sid: int, scope: Scope = Depends(require("transactions.view")), db: Session = Depends(get_db)):
    s = db.get(SavedSearch, sid)
    if s is None or s.user_id != scope.user.id:
        raise HTTPException(404, "not found")
    db.delete(s)
    db.commit()
    return {"ok": True}


def _get_tx(db: Session, scope: Scope, tx_id: int) -> Transaction:
    t = db.get(Transaction, tx_id)
    scope.check_object(t)
    return t


@router.get("/{tx_id}")
def get_transaction(tx_id: int, scope: Scope = Depends(require("transactions.view")), db: Session = Depends(get_db)):
    t = _get_tx(db, scope, tx_id)
    reg = db.get(Register, t.register_id) if t.register_id else None
    loc = db.get(Location, t.location_id)
    items = list(db.scalars(select(TransactionItem).where(TransactionItem.transaction_id == t.id).order_by(TransactionItem.line_no)))
    events = list(db.scalars(select(TransactionEvent).where(TransactionEvent.transaction_id == t.id)
                             .order_by(TransactionEvent.normalized_event_time, TransactionEvent.id)))
    payments = list(db.scalars(select(Payment).where(Payment.transaction_id == t.id)))
    excs = list(db.scalars(select(ExceptionEvent).where(ExceptionEvent.transaction_id == t.id).order_by(ExceptionEvent.occurred_at)))
    rules = {r.id: r.name for r in db.scalars(select(ExceptionRule).where(ExceptionRule.organisation_id == scope.org_id))}
    gst_derived = None
    if t.gst_cents is None and t.gross_cents is not None:
        from app.core.money import gst_from_inclusive_cents
        gst_derived = gst_from_inclusive_cents(t.gross_cents)
    audit(db, action="transaction.viewed", org_id=scope.org_id, user_id=scope.user.id, entity_type="transaction",
          entity_id=t.id, ip=scope.ip)
    db.commit()
    return {
        "transaction": tx_summary(t, register_name=reg.name if reg else None, exception_count=len(excs)),
        "location": {"id": loc.id, "name": loc.name, "timezone": loc.timezone},
        "register": {"id": reg.id, "code": reg.code, "name": reg.name, "clock_offset_seconds": reg.clock_offset_seconds}
        if reg else None,
        "items": [{"id": i.id, "line_no": i.line_no, "product_name": i.product_name, "sku": i.sku,
                   "quantity": str(i.quantity), "line_total_cents": i.line_total_cents, "is_voided": i.is_voided,
                   "voided_at": iso(i.voided_at), "void_reason": i.void_reason} for i in items],
        "payments": [{"method": p.method, "amount_cents": p.amount_cents, "tendered_cents": p.tendered_cents,
                      "change_cents": p.change_cents, "card_scheme": p.card_scheme} for p in payments],
        "events": [event_out(e) for e in events],
        "exceptions": [exception_out(x, rule_name=rules.get(x.rule_id)) for x in excs],
        "gst_derived_cents": gst_derived,
        "gst_note": "GST not supplied by POS; shown value is derived as 1/11 of the GST-inclusive total."
        if gst_derived is not None else None,
    }


@router.get("/{tx_id}/playback")
def transaction_playback(tx_id: int, event_id: int | None = None, pre_seconds: int | None = Query(None, ge=0, le=3600),
                         post_seconds: int | None = Query(None, ge=0, le=3600),
                         scope: Scope = Depends(require("video.view")), db: Session = Depends(get_db)):
    t = _get_tx(db, scope, tx_id)
    q = select(TransactionEvent).where(TransactionEvent.transaction_id == t.id)
    if event_id:
        q = q.where(TransactionEvent.id == event_id)
    else:
        q = q.order_by(TransactionEvent.normalized_event_time.desc())
    ev = db.scalars(q.limit(1)).first()
    if ev is None:
        raise HTTPException(404, "event not found")
    out = resolve_for_event(db, register_id=ev.register_id or t.register_id, source_time=ev.source_event_time,
                            time_ambiguous=ev.time_ambiguous, ingested_at=ev.ingested_at, pre_seconds=pre_seconds,
                            post_seconds=post_seconds)
    out["event"] = event_out(ev)
    return out
