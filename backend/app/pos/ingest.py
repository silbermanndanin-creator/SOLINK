"""Idempotent ingestion of canonical events into the append-only event log, plus projection of
transaction state (status, totals, items, payments, refunds, discounts, drawer events) from events."""
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timeutil import utcnow
from app.models import (CashDrawerEvent, Discount, Location, Payment, PosIntegration, Refund, Register, Transaction,
                        TransactionEvent, TransactionItem)
from app.pos.canonical import EVENT_TYPES, CanonicalEvent


class IngestError(ValueError):
    pass


@dataclass
class IngestResult:
    events_created: int = 0
    events_duplicate: int = 0
    transactions_touched: set[int] = field(default_factory=set)
    new_event_ids: list[int] = field(default_factory=list)
    errors: list[dict] = field(default_factory=list)
    min_time: datetime | None = None
    max_time: datetime | None = None


class Ingestor:
    def __init__(self, db: Session, integration: PosIntegration, *, is_demo: bool = False):
        self.db = db
        self.integration = integration
        self.org_id = integration.organisation_id
        self.is_demo = is_demo or integration.is_demo
        self._locations: dict[str, Location] = {}
        self._registers: dict[tuple[int, str], Register] = {}
        self._tx: dict[str, Transaction] = {}
        for loc in db.scalars(select(Location).where(Location.organisation_id == self.org_id)):
            self._locations[loc.code.lower()] = loc
        for reg in db.scalars(select(Register).where(Register.organisation_id == self.org_id)):
            self._registers[(reg.location_id, reg.code.lower())] = reg
        self.default_location = db.get(Location, integration.location_id) if integration.location_id else None

    # ---- lookups ----
    def _location(self, code: str | None) -> Location:
        if code:
            loc = self._locations.get(code.strip().lower())
            if loc is None:
                raise IngestError(f"unknown location code {code!r} (create the location first)")
            return loc
        if self.default_location is None:
            raise IngestError("record has no location and the integration has no default location")
        return self.default_location

    def _register(self, loc: Location, code: str | None) -> Register | None:
        if not code:
            return None
        key = (loc.id, code.strip().lower())
        reg = self._registers.get(key)
        if reg is None:
            # The POS reported a terminal we have not seen. Record it (flagged) so data is not lost.
            reg = Register(organisation_id=self.org_id, location_id=loc.id, code=code.strip(), name=f"Register {code.strip()}",
                           auto_created=True)
            self.db.add(reg)
            self.db.flush()
            self._registers[key] = reg
        return reg

    def _transaction(self, ev: CanonicalEvent, loc: Location, reg: Register | None, norm_time: datetime) -> Transaction:
        ext = ev.external_transaction_id
        tx = self._tx.get(ext)
        if tx is None:
            tx = self.db.scalar(select(Transaction).where(Transaction.integration_id == self.integration.id,
                                                          Transaction.external_id == ext))
        if tx is None:
            tx = Transaction(organisation_id=self.org_id, location_id=loc.id, register_id=reg.id if reg else None,
                             integration_id=self.integration.id, external_id=ext, order_id=ev.order_id,
                             operator_ref=ev.operator_ref, status="open", first_event_at=norm_time,
                             is_demo=self.is_demo, discount_cents=0, refund_cents=0)
            self.db.add(tx)
            self.db.flush()
        self._tx[ext] = tx
        return tx

    # ---- main entry ----
    def ingest(self, events: list[CanonicalEvent]) -> IngestResult:
        res = IngestResult()
        keys = [e.dedupe_key(self.integration.id) for e in events]
        existing: set[str] = set()
        for i in range(0, len(keys), 5000):
            chunk = keys[i:i + 5000]
            existing |= set(self.db.scalars(select(TransactionEvent.dedupe_key).where(
                TransactionEvent.organisation_id == self.org_id, TransactionEvent.dedupe_key.in_(chunk))).all())
        now = utcnow()
        pending: list[tuple[TransactionEvent, CanonicalEvent, Transaction | None]] = []
        for ev, key in zip(events, keys):
            if key in existing:
                res.events_duplicate += 1
                continue
            existing.add(key)
            try:
                if ev.event_type not in EVENT_TYPES:
                    raise IngestError(f"unsupported event type {ev.event_type!r}")
                loc = self._location(ev.location_code)
                reg = self._register(loc, ev.register_code)
                offset = timedelta(seconds=reg.clock_offset_seconds if reg else 0)
                norm = ev.event_time + offset
                tx = self._transaction(ev, loc, reg, norm) if ev.external_transaction_id else None
            except IngestError as exc:
                res.errors.append({"line": ev.source_line, "error": str(exc)})
                continue
            details = {k: v for k, v in {
                "gross_cents": ev.gross_cents, "net_cents": ev.net_cents, "gst_cents": ev.gst_cents,
                "discount_cents": ev.discount_cents, "refund_cents": ev.refund_cents,
                "cash_received_cents": ev.cash_received_cents, "change_given_cents": ev.change_given_cents,
                "created_at": ev.created_at.isoformat() if ev.created_at else None,
                "completed_at": ev.completed_at.isoformat() if ev.completed_at else None,
                "order_id": ev.order_id, "discount_kind": ev.discount_kind, "drawer_event": ev.drawer_event,
                "derived": ev.derived or None, "register_code": ev.register_code,
                "items": [{"name": i.product_name, "qty": str(i.quantity), "line_total_cents": i.line_total_cents,
                           "sku": i.sku, "line_key": i.line_key, "voided": i.voided} for i in ev.items] or None,
            }.items() if v is not None}
            te = TransactionEvent(organisation_id=self.org_id, location_id=loc.id, register_id=reg.id if reg else None,
                                  transaction_id=tx.id if tx else None,
                                  raw_record_id=ev.raw_record_ids[0] if ev.raw_record_ids else None,
                                  event_type=ev.event_type, source_event_time_raw=(ev.event_time_raw or "")[:80] or None,
                                  source_event_time=ev.event_time, ingested_at=now, normalized_event_time=norm,
                                  time_ambiguous=ev.time_ambiguous, amount_cents=ev.amount_cents,
                                  payment_method=ev.payment_method, operator_ref=ev.operator_ref,
                                  manager_ref=ev.manager_ref, reason=ev.reason, details=details, dedupe_key=key,
                                  is_demo=self.is_demo)
            self.db.add(te)
            pending.append((te, ev, tx))
            if tx is not None:
                res.transactions_touched.add(tx.id)
            res.min_time = norm if res.min_time is None or norm < res.min_time else res.min_time
            res.max_time = norm if res.max_time is None or norm > res.max_time else res.max_time
        self.db.flush()
        for te, ev, tx in pending:
            res.new_event_ids.append(te.id)
            self._apply_side_records(te, ev, tx)
        res.events_created = len(pending)
        self.db.flush()
        project_transactions(self.db, list(res.transactions_touched))
        self.integration.last_sync_at = now
        return res

    def _apply_side_records(self, te: TransactionEvent, ev: CanonicalEvent, tx: Transaction | None) -> None:
        if tx is not None and ev.items and ev.event_type in ("created", "item_added", "completed", "modified", "item_voided"):
            existing = {i.line_key: i for i in self.db.scalars(select(TransactionItem).where(TransactionItem.transaction_id == tx.id))}
            for n, it in enumerate(ev.items, start=1):
                row = existing.get(it.line_key)
                if row is None:
                    row = TransactionItem(transaction_id=tx.id, line_no=it.line_no or n, line_key=it.line_key,
                                          product_name=it.product_name, sku=it.sku, quantity=it.quantity,
                                          unit_price_cents=it.unit_price_cents, line_total_cents=it.line_total_cents,
                                          is_voided=False)
                    self.db.add(row)
                    existing[it.line_key] = row
                if it.voided and not row.is_voided:
                    row.is_voided, row.voided_at, row.void_reason = True, te.normalized_event_time, it.void_reason
        if tx is not None and ev.event_type == "completed":
            method = ev.payment_method or "other"
            if ev.gross_cents is not None and method != "mixed":
                pay = self.db.scalar(select(Payment).where(Payment.transaction_id == tx.id, Payment.method == method,
                                                           Payment.line_key == "1"))
                if pay is None:
                    self.db.add(Payment(transaction_id=tx.id, method=method, line_key="1", amount_cents=ev.gross_cents,
                                        tendered_cents=ev.cash_received_cents, change_cents=ev.change_given_cents))
        if tx is not None and ev.event_type == "refunded":
            self.db.add(Refund(transaction_id=tx.id, event_id=te.id, amount_cents=ev.amount_cents or 0,
                               method=ev.payment_method, reason=ev.reason, manager_ref=ev.manager_ref,
                               occurred_at=te.normalized_event_time))
        if tx is not None and ev.event_type == "discount_applied" and ev.amount_cents:
            self.db.add(Discount(transaction_id=tx.id, event_id=te.id, amount_cents=ev.amount_cents,
                                 kind=ev.discount_kind or "manual", reason=ev.reason, manager_ref=ev.manager_ref,
                                 occurred_at=te.normalized_event_time))
        if ev.event_type in ("drawer_open", "no_sale"):
            self.db.add(CashDrawerEvent(organisation_id=self.org_id, location_id=te.location_id, register_id=te.register_id,
                                        transaction_id=tx.id if tx else None, event_id=te.id,
                                        event_type="no_sale" if ev.event_type == "no_sale" else "open",
                                        occurred_at=te.normalized_event_time, operator_ref=ev.operator_ref,
                                        amount_cents=ev.amount_cents))


def project_transactions(db: Session, tx_ids: list[int]) -> None:
    """Recompute transaction summary state from its full event history (order-independent)."""
    if not tx_ids:
        return
    by_tx: dict[int, list[TransactionEvent]] = defaultdict(list)
    for i in range(0, len(tx_ids), 2000):
        chunk = tx_ids[i:i + 2000]
        for e in db.scalars(select(TransactionEvent).where(TransactionEvent.transaction_id.in_(chunk))
                            .order_by(TransactionEvent.normalized_event_time, TransactionEvent.id)):
            by_tx[e.transaction_id].append(e)
    txs = {t.id: t for i in range(0, len(tx_ids), 2000)
           for t in db.scalars(select(Transaction).where(Transaction.id.in_(tx_ids[i:i + 2000])))}
    now = utcnow()
    for tx_id, evs in by_tx.items():
        tx = txs.get(tx_id)
        if tx is None:
            continue
        status, completed, refund, disc_events, explicit_disc = "open", None, 0, 0, None
        ttype = "sale"
        for e in evs:
            d = e.details or {}
            if e.event_type == "created":
                tx.started_at = min(tx.started_at, e.normalized_event_time) if tx.started_at else e.normalized_event_time
            elif e.event_type == "completed":
                status, completed = "completed", e
            elif e.event_type == "voided":
                status = "voided"
            elif e.event_type == "deleted":
                status = "deleted"
            elif e.event_type == "refunded":
                refund += e.amount_cents or 0
            elif e.event_type == "discount_applied" and not d.get("derived"):
                disc_events += e.amount_cents or 0
            elif e.event_type == "no_sale":
                ttype = "no_sale"
            if e.operator_ref and not tx.operator_ref:
                tx.operator_ref = e.operator_ref
            if e.payment_method:
                tx.payment_method = e.payment_method
            if d.get("order_id") and not tx.order_id:
                tx.order_id = d["order_id"]
        if completed is not None:
            d = completed.details or {}
            tx.completed_at = completed.normalized_event_time
            tx.gross_cents = d.get("gross_cents", tx.gross_cents)
            tx.net_cents = d.get("net_cents", tx.net_cents)
            tx.gst_cents = d.get("gst_cents", tx.gst_cents)
            tx.cash_received_cents = d.get("cash_received_cents", tx.cash_received_cents)
            tx.change_given_cents = d.get("change_given_cents", tx.change_given_cents)
            explicit_disc = d.get("discount_cents")
        elif tx.gross_cents is None:
            # Not completed: keep the latest amount seen (e.g. on a deleted/voided order) for context.
            for e in reversed(evs):
                if (e.details or {}).get("gross_cents") is not None:
                    tx.gross_cents = e.details["gross_cents"]
                    break
        tx.discount_cents = explicit_disc if explicit_disc is not None else disc_events
        tx.refund_cents = refund
        if refund and status == "completed":
            status = "refunded" if tx.gross_cents is not None and refund >= tx.gross_cents else "partially_refunded"
        tx.status = status
        tx.transaction_type = ttype
        tx.first_event_at = evs[0].normalized_event_time
        tx.updated_at = now
