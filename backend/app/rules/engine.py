"""Explainable, event-level exception rules engine.

Every exception records *why* it fired (matched conditions, score breakdown) and how complete the
underlying data was. Exceptions are flags for human review - never findings of theft.
"""
import secrets
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.money import format_aud
from app.core.timeutil import utcnow
from app.models import (Camera, CameraZone, ExceptionEvent, ExceptionRule, Location, PosIntegration, ReconciliationRecord,
                        Register, RegisterCameraMapping, Transaction, TransactionEvent, VideoEvent)
from app.rules.builtin import BUILTIN_RULES
from app.rules.schema import Condition, Group, RuleDefinition

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
SEVERITY_BASE = {"low": 20, "medium": 40, "high": 60, "critical": 80}
SENSITIVE = {"refunded", "voided", "deleted", "discount_applied", "item_voided", "no_sale", "drawer_open"}
EVENT_LABEL = {"deleted": "Order deletion", "voided": "Transaction void", "item_voided": "Line-item void",
               "refunded": "Refund", "discount_applied": "Discount", "no_sale": "No-sale drawer opening",
               "drawer_open": "Cash drawer opening", "completed": "Sale", "modified": "Modification",
               "created": "Order created", "item_added": "Item added"}
CMP_LABEL = {"eq": "=", "ne": "≠", "gt": ">", "gte": "≥", "lt": "<", "lte": "≤", "in": "in", "not_in": "not in",
             "contains": "contains", "is_null": "is empty", "not_null": "is present"}


# ---------------------------------------------------------------- capabilities
def org_capabilities(db: Session, org_id: int) -> set[str]:
    caps: set[str] = set()
    for integ in db.scalars(select(PosIntegration).where(PosIntegration.organisation_id == org_id,
                                                         PosIntegration.enabled.is_(True))):
        caps |= set(integ.capabilities or [])
    return caps


def rule_availability(rule: ExceptionRule, caps: set[str]) -> tuple[bool, list[str]]:
    missing = [c for c in (rule.definition or {}).get("requires", []) if c not in caps]
    return (not missing, missing)


def ensure_builtin_rules(db: Session, org_id: int) -> None:
    have = set(db.scalars(select(ExceptionRule.code).where(ExceptionRule.organisation_id == org_id)).all())
    for r in BUILTIN_RULES:
        if r["code"] not in have:
            RuleDefinition.model_validate(r["definition"])
            db.add(ExceptionRule(organisation_id=org_id, code=r["code"], name=r["name"], description=r["description"],
                                 is_builtin=True, definition=r["definition"], severity=r["severity"], enabled=True,
                                 notify={"in_app": True, "email": False, "cooldown_minutes": 30}))
    db.flush()


# ---------------------------------------------------------------- condition evaluation
def _cmp(actual, cmp: str, expected) -> bool:
    if cmp == "is_null":
        return actual is None
    if cmp == "not_null":
        return actual is not None
    if actual is None:
        return False
    try:
        if cmp == "eq":
            return actual == expected
        if cmp == "ne":
            return actual != expected
        if cmp == "gt":
            return actual > expected
        if cmp == "gte":
            return actual >= expected
        if cmp == "lt":
            return actual < expected
        if cmp == "lte":
            return actual <= expected
        if cmp == "in":
            return actual in (expected or [])
        if cmp == "not_in":
            return actual not in (expected or [])
        if cmp == "contains":
            return str(expected).lower() in str(actual).lower()
    except TypeError:
        return False
    return False


def eval_group(group: Group, ctx: dict, matched: list[str]) -> bool:
    if not group.items:
        return True
    results = []
    for item in group.items:
        if isinstance(item, Condition):
            ok = _cmp(ctx.get(item.field), item.cmp, item.value)
            if ok:
                matched.append(_describe(item, ctx))
            results.append(ok)
        else:
            results.append(eval_group(item, ctx, matched))
    return all(results) if group.op == "and" else any(results)


def _describe(cond: Condition, ctx: dict) -> str:
    v = cond.value
    if cond.field.endswith("_cents") and isinstance(v, int):
        v = format_aud(v)
    actual = ctx.get(cond.field)
    if cond.field.endswith("_cents") and isinstance(actual, int):
        actual = format_aud(actual)
    label = cond.field.replace("_", " ")
    if cond.cmp in ("is_null", "not_null"):
        return f"{label} {CMP_LABEL[cond.cmp]}"
    return f"{label} {CMP_LABEL[cond.cmp]} {v} (actual: {actual})"


# ---------------------------------------------------------------- context
@dataclass
class EvalEnv:
    locations: dict[int, Location]
    registers: dict[int, Register]
    final_only_integrations: set[int]


def _outside_hours(loc: Location, local: datetime) -> bool | None:
    hours = loc.trading_hours or {}
    if not hours:
        return None
    day = WEEKDAYS[local.weekday()]
    spans = hours.get(day, [])
    hm = local.strftime("%H:%M")
    for start, end in spans:
        if end > start and start <= hm < end:
            return False
        if end <= start and (hm >= start or hm < end):  # spans midnight
            return False
    return True


def build_event_context(e: TransactionEvent, tx: Transaction | None, completed_at: datetime | None, env: EvalEnv) -> dict:
    loc = env.locations[e.location_id]
    local = e.normalized_event_time.astimezone(ZoneInfo(loc.timezone))
    d = e.details or {}
    gross = tx.gross_cents if tx else d.get("gross_cents")
    pct = None
    if e.event_type == "discount_applied" and e.amount_cents and gross is not None:
        base = gross + e.amount_cents  # POS totals are after discount; percentage is of the pre-discount value
        pct = round(100.0 * e.amount_cents / base, 2) if base > 0 else None
    was_completed = completed_at is not None and completed_at < e.normalized_event_time
    return {
        "event_type": e.event_type, "amount_cents": e.amount_cents,
        "abs_amount_cents": abs(e.amount_cents) if e.amount_cents is not None else None,
        "payment_method": e.payment_method or (tx.payment_method if tx else None),
        "operator_ref": e.operator_ref or (tx.operator_ref if tx else None), "manager_ref": e.manager_ref,
        "has_manager_auth": bool(e.manager_ref), "register_id": e.register_id, "location_id": e.location_id,
        "hour_local": local.hour, "weekday_local": WEEKDAYS[local.weekday()],
        "outside_trading_hours": _outside_hours(loc, local),
        "transaction_status": tx.status if tx else None, "transaction_was_completed": was_completed,
        "minutes_since_completion": round((e.normalized_event_time - completed_at).total_seconds() / 60, 2)
        if was_completed else None,
        "discount_pct": pct, "discount_kind": d.get("discount_kind"), "reason": e.reason, "has_reason": bool(e.reason),
        "transaction_gross_cents": gross, "item_count": len(tx.items) if tx is not None and "items" in tx.__dict__ else None,
        "_local": local, "_final_only": tx is not None and tx.integration_id in env.final_only_integrations,
    }


def _in_schedule(defn: RuleDefinition, ctx: dict) -> bool:
    s = defn.schedule
    if s is None:
        return True
    local: datetime = ctx["_local"]
    if s.days and WEEKDAYS[local.weekday()] not in s.days:
        return False
    hm = local.strftime("%H:%M")
    if s.start and s.end:
        return (s.start <= hm < s.end) if s.start < s.end else (hm >= s.start or hm < s.end)
    return True


def _in_scope(defn: RuleDefinition, ctx: dict) -> bool:
    sc = defn.scope
    if sc.location_ids and ctx["location_id"] not in sc.location_ids:
        return False
    if sc.register_ids and ctx["register_id"] not in sc.register_ids:
        return False
    if sc.payment_methods and ctx["payment_method"] not in sc.payment_methods:
        return False
    return True


# ---------------------------------------------------------------- scoring & completeness
def score_event(rule: ExceptionRule, ctx: dict, caps: set[str], agg_count: int | None = None,
                agg_min: int | None = None) -> tuple[int, list[dict]]:
    parts = [{"factor": "rule_severity", "points": SEVERITY_BASE[rule.severity],
              "reason": f"Base score for a {rule.severity}-severity rule"}]
    amt = ctx.get("abs_amount_cents") or ctx.get("abs_variance_cents")
    if amt is not None:
        if amt >= 10000:
            parts.append({"factor": "amount", "points": 15, "reason": f"Amount {format_aud(amt)} is $100.00 or more"})
        elif amt >= 5000:
            parts.append({"factor": "amount", "points": 10, "reason": f"Amount {format_aud(amt)} is $50.00 or more"})
    if "manager_auth" in caps and ctx.get("event_type") in SENSITIVE and ctx.get("has_manager_auth") is False:
        parts.append({"factor": "no_manager_auth", "points": 10, "reason": "No manager authorisation recorded"})
    if ctx.get("payment_method") == "cash" and ctx.get("event_type") in {"refunded", "voided", "deleted"}:
        parts.append({"factor": "cash", "points": 5, "reason": "Cash involved"})
    if ctx.get("outside_trading_hours") is True:
        parts.append({"factor": "after_hours", "points": 10, "reason": "Outside configured trading hours"})
    if agg_count and agg_min and agg_count > agg_min:
        extra = min(15, 5 * (agg_count - agg_min))
        parts.append({"factor": "frequency", "points": extra, "reason": f"{agg_count} occurrences (threshold {agg_min})"})
    return min(100, sum(p["points"] for p in parts)), parts


def completeness(ctx: dict, caps: set[str]) -> tuple[str, list[str]]:
    missing = []
    if not ctx.get("operator_ref"):
        missing.append("operator identifier not supplied by POS")
    if ctx.get("register_id") is None and ctx.get("event_type") is not None:
        missing.append("register unknown - footage cannot be linked automatically")
    if "manager_auth" not in caps:
        missing.append("POS does not supply manager authorisation data")
    if ctx.get("_final_only"):
        missing.append("source exports final records only - lifecycle history may be incomplete")
    level = "complete" if not missing else "partial" if len(missing) == 1 else "limited"
    return level, missing


def _public_id() -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "EXC-" + "".join(secrets.choice(alphabet) for _ in range(8))


# ---------------------------------------------------------------- evaluation
@dataclass
class Candidate:
    rule: ExceptionRule
    dedupe_key: str
    occurred_at: datetime
    location_id: int
    register_id: int | None
    transaction_id: int | None
    transaction_event_id: int | None
    reconciliation_id: int | None
    operator_ref: str | None
    amount_cents: int | None
    explanation: str
    score: int
    breakdown: list[dict]
    completeness: str
    missing: list[str]
    is_demo: bool


def _explain_event(rule: ExceptionRule, ctx: dict, reg: Register | None, tx: Transaction | None, matched: list[str]) -> str:
    label = EVENT_LABEL.get(ctx["event_type"], ctx["event_type"])
    parts = [f"{label}"]
    if ctx.get("amount_cents") is not None:
        parts.append(f"of {format_aud(ctx['amount_cents'])}")
    if tx is not None:
        parts.append(f"on transaction {tx.external_id}")
    if reg is not None:
        parts.append(f"at {reg.name}")
    parts.append(f"by operator {ctx.get('operator_ref') or 'unknown'}")
    parts.append(f"at {ctx['_local'].strftime('%d/%m/%Y %I:%M:%S %p %Z')}")
    text = " ".join(parts) + "."
    if ctx.get("payment_method"):
        text += f" Payment method: {ctx['payment_method']}."
    if matched:
        text += " Matched: " + "; ".join(matched) + "."
    return f"{rule.name}: {text} This is a flag for review, not a finding of wrongdoing."


def _load_events(db: Session, org_id: int, start: datetime, end: datetime, event_types: set[str]):
    q = (select(TransactionEvent).where(TransactionEvent.organisation_id == org_id,
                                        TransactionEvent.normalized_event_time >= start,
                                        TransactionEvent.normalized_event_time < end)
         .order_by(TransactionEvent.normalized_event_time, TransactionEvent.id))
    if event_types:
        q = q.where(TransactionEvent.event_type.in_(event_types))
    return list(db.scalars(q))


def evaluate_range(db: Session, org_id: int, start: datetime, end: datetime, *, rule_ids: list[int] | None = None,
                   dry_run_rule: ExceptionRule | None = None, notify: bool = True) -> int | list[Candidate]:
    caps = org_capabilities(db, org_id)
    if dry_run_rule is not None:
        rules = [dry_run_rule]
    else:
        q = select(ExceptionRule).where(ExceptionRule.organisation_id == org_id, ExceptionRule.enabled.is_(True))
        if rule_ids:
            q = q.where(ExceptionRule.id.in_(rule_ids))
        rules = [r for r in db.scalars(q) if rule_availability(r, caps)[0]]
    if not rules:
        return [] if dry_run_rule is not None else 0
    defs = {r.id: RuleDefinition.model_validate(r.definition) for r in rules}
    max_window = max([d.aggregate.window_minutes for d in defs.values() if d.aggregate] + [0])
    lookback = timedelta(minutes=max_window)
    env = EvalEnv(
        locations={l.id: l for l in db.scalars(select(Location).where(Location.organisation_id == org_id))},
        registers={r.id: r for r in db.scalars(select(Register).where(Register.organisation_id == org_id))},
        final_only_integrations=set(db.scalars(select(PosIntegration.id).where(
            PosIntegration.organisation_id == org_id, PosIntegration.export_mode == "final_only")).all()),
    )
    event_rules = [r for r in rules if defs[r.id].source == "events"]
    candidates: list[Candidate] = []
    if event_rules:
        types: set[str] = set()
        for r in event_rules:
            types |= set(defs[r.id].event_types) if defs[r.id].event_types else set()
        if any(not defs[r.id].event_types for r in event_rules):
            types = set()
        events = _load_events(db, org_id, start - lookback, end, types)
        tx_ids = {e.transaction_id for e in events if e.transaction_id}
        txs: dict[int, Transaction] = {}
        completed_at: dict[int, datetime] = {}
        ids = list(tx_ids)
        for i in range(0, len(ids), 5000):
            chunk = ids[i:i + 5000]
            for t in db.scalars(select(Transaction).where(Transaction.id.in_(chunk))):
                txs[t.id] = t
            for tid, t in db.execute(select(TransactionEvent.transaction_id, TransactionEvent.normalized_event_time)
                                     .where(TransactionEvent.transaction_id.in_(chunk),
                                            TransactionEvent.event_type == "completed")
                                     .order_by(TransactionEvent.normalized_event_time)):
                completed_at.setdefault(tid, t)
        ctxs = {}
        for e in events:
            tx = txs.get(e.transaction_id) if e.transaction_id else None
            ctxs[e.id] = build_event_context(e, tx, completed_at.get(e.transaction_id), env)
        for rule in event_rules:
            defn = defs[rule.id]
            matches = []
            for e in events:
                if defn.event_types and e.event_type not in defn.event_types:
                    continue
                ctx = ctxs[e.id]
                if not _in_scope(defn, ctx) or not _in_schedule(defn, ctx):
                    continue
                matched: list[str] = []
                if not eval_group(defn.conditions, ctx, matched):
                    continue
                matches.append((e, ctx, matched))
            if defn.aggregate is None:
                for e, ctx, matched in matches:
                    if e.normalized_event_time < start:
                        continue
                    tx = txs.get(e.transaction_id) if e.transaction_id else None
                    sc, br = score_event(rule, ctx, caps)
                    lvl, miss = completeness(ctx, caps)
                    candidates.append(Candidate(rule, f"r{rule.id}:e{e.id}", e.normalized_event_time, e.location_id,
                                                e.register_id, e.transaction_id, e.id, None, ctx.get("operator_ref"),
                                                e.amount_cents, _explain_event(rule, ctx, env.registers.get(e.register_id), tx, matched),
                                                sc, br, lvl, miss, e.is_demo))
            else:
                candidates.extend(_aggregate(rule, defn, matches, start, caps, env, txs))
    for rule in [r for r in rules if defs[r.id].source == "reconciliation"]:
        candidates.extend(_reconciliation(db, rule, defs[rule.id], org_id, start, end, caps, env))
    for rule in [r for r in rules if defs[r.id].source == "video_drawer"]:
        candidates.extend(_drawer_openings(db, rule, defs[rule.id], org_id, start, end, caps, env,
                                           record=dry_run_rule is None))
    if dry_run_rule is not None:
        return candidates
    created = _persist(db, org_id, candidates)
    for rule in [r for r in rules if defs[r.id].source == "exceptions"]:
        created += _persist(db, org_id, _pattern(db, rule, defs[rule.id], org_id, start - lookback, end, caps, env))
    if notify and created:
        from app.services.notifications import notify_new_exceptions
        notify_new_exceptions(db, org_id)
    return created


def _aggregate(rule, defn: RuleDefinition, matches, start, caps, env, txs) -> list[Candidate]:
    agg = defn.aggregate
    window = timedelta(minutes=agg.window_minutes)
    groups: dict[object, list] = defaultdict(list)
    for e, ctx, matched in matches:
        key = ctx.get(agg.group_by)
        if key is None:
            continue
        groups[key].append((e, ctx, matched))
    out = []
    for key, items in groups.items():
        lo = 0
        for hi in range(len(items)):
            t_hi = items[hi][0].normalized_event_time
            while items[lo][0].normalized_event_time < t_hi - window:
                lo += 1
            count = hi - lo + 1
            total = sum(abs(i[0].amount_cents or 0) for i in items[lo:hi + 1])
            if count >= agg.min_count and (agg.min_sum_cents is None or total >= agg.min_sum_cents):
                e, ctx, _ = items[hi]
                if t_hi >= start:
                    contributing = [i[0] for i in items[lo:hi + 1]]
                    sc, br = score_event(rule, ctx, caps, count, agg.min_count)
                    lvl, miss = completeness(ctx, caps)
                    who = {"operator_ref": f"Operator {key}", "register_id": env.registers[key].name if key in env.registers
                           else f"Register {key}", "location_id": env.locations[key].name if key in env.locations else str(key)}[agg.group_by]
                    expl = (f"{rule.name}: {who} had {count} matching events "
                            f"({', '.join(sorted({EVENT_LABEL.get(c.event_type, c.event_type) for c in contributing}))}) "
                            f"within {agg.window_minutes} minutes (threshold {agg.min_count}), totalling {format_aud(total)}. "
                            f"Last at {ctx['_local'].strftime('%d/%m/%Y %I:%M:%S %p %Z')}. "
                            "This is a flag for review, not a finding of wrongdoing.")
                    out.append(Candidate(rule, f"r{rule.id}:agg:{key}:e{e.id}", t_hi, e.location_id, e.register_id,
                                         e.transaction_id, e.id, None, ctx.get("operator_ref"), total, expl, sc,
                                         br + [{"factor": "contributing_events", "points": 0,
                                                "reason": ",".join(str(c.id) for c in contributing)}],
                                         lvl, miss, e.is_demo))
                lo = hi + 1  # non-overlapping windows: start counting afresh after a trigger
    return out


def _reconciliation(db, rule, defn, org_id, start, end, caps, env) -> list[Candidate]:
    out = []
    for rec in db.scalars(select(ReconciliationRecord).where(ReconciliationRecord.organisation_id == org_id,
                                                             ReconciliationRecord.counted_at >= start,
                                                             ReconciliationRecord.counted_at < end)):
        loc = env.locations[rec.location_id]
        ctx = {"variance_cents": rec.variance_cents, "abs_variance_cents": abs(rec.variance_cents),
               "location_id": rec.location_id, "register_id": rec.register_id, "operator_ref": rec.counted_by,
               "payment_method": "cash", "_local": rec.counted_at.astimezone(ZoneInfo(loc.timezone))}
        matched: list[str] = []
        if not eval_group(defn.conditions, ctx, matched):
            continue
        sc, br = score_event(rule, ctx, caps)
        lvl, miss = completeness({**ctx, "event_type": None}, caps)
        reg = env.registers.get(rec.register_id)
        expl = (f"{rule.name}: {reg.name if reg else 'register'} on {rec.business_date.strftime('%d/%m/%Y')} "
                f"expected {format_aud(rec.expected_cash_cents)}, counted {format_aud(rec.counted_cash_cents)} "
                f"(variance {format_aud(rec.variance_cents)}). Matched: {'; '.join(matched)}. "
                "Variances can arise from counting or operational errors; review required.")
        out.append(Candidate(rule, f"r{rule.id}:recon{rec.id}", rec.counted_at, rec.location_id, rec.register_id, None, None,
                             rec.id, rec.counted_by, rec.variance_cents, expl, sc, br, lvl, miss, rec.is_demo))
    return out


DRAWER_EXPLAINED_BY = ("completed", "refunded", "no_sale", "drawer_open")


def _drawer_openings(db, rule, defn, org_id, start, end, caps, env, *, record: bool) -> list[Candidate]:
    """Cash drawer openings seen on camera (VideoEvent drawer_open from a cash_drawer zone) with no POS sale, refund or
    no-sale on that register within the window. An opening is only judged once the POS has reported a sale after the
    window (reports arrive in batches), so a late report never causes a flag. Openings are marked in their details:
    pos_check = sale | flagged."""
    window = timedelta(seconds=(defn.drawer.window_seconds if defn.drawer else 120))
    zones = {z.id: z for z in db.scalars(select(CameraZone).join(VideoEvent, VideoEvent.zone_id == CameraZone.id)
                                         .where(VideoEvent.organisation_id == org_id,
                                                VideoEvent.event_type == "drawer_open",
                                                VideoEvent.start_at >= start - window, VideoEvent.start_at < end))}
    out: list[Candidate] = []
    for ev in db.scalars(select(VideoEvent).where(VideoEvent.organisation_id == org_id,
                                                  VideoEvent.event_type == "drawer_open",
                                                  VideoEvent.start_at >= start - window, VideoEvent.start_at < end)
                         .order_by(VideoEvent.start_at)):
        if (ev.details or {}).get("pos_check") or ev.review_status == "false_positive":
            continue
        z = zones.get(ev.zone_id)
        if z is None or z.zone_type != "cash_drawer":
            continue
        cam = db.get(Camera, ev.camera_id)
        loc = env.locations.get(cam.location_id)
        reg = env.registers.get((z.config or {}).get("register_id"))
        offset = 0.0
        if reg is not None:
            m = db.scalar(select(RegisterCameraMapping).where(RegisterCameraMapping.register_id == reg.id,
                                                              RegisterCameraMapping.camera_id == cam.id))
            offset = m.camera_offset_seconds if m is not None else 0.0
        at = ev.start_at - timedelta(seconds=offset)  # on the register's (calibrated) clock
        base = select(TransactionEvent.normalized_event_time).where(
            TransactionEvent.organisation_id == org_id, TransactionEvent.location_id == cam.location_id,
            TransactionEvent.event_type.in_(DRAWER_EXPLAINED_BY))
        latest = db.scalar(select(TransactionEvent.normalized_event_time).where(
            TransactionEvent.organisation_id == org_id, TransactionEvent.location_id == cam.location_id,
            TransactionEvent.event_type == "completed").order_by(TransactionEvent.normalized_event_time.desc()).limit(1))
        if latest is None or latest < at + window:
            continue  # the POS has not reported this far yet
        reg_q = base.where(TransactionEvent.register_id == reg.id) if reg is not None else base
        near = db.scalar(reg_q.where(TransactionEvent.normalized_event_time >= at - window,
                                     TransactionEvent.normalized_event_time <= at + window).limit(1))
        if record:
            ev.details = {**(ev.details or {}), "pos_check": "sale" if near is not None else "flagged"}
        if near is not None:
            continue
        local = at.astimezone(ZoneInfo(loc.timezone))
        before = db.scalar(reg_q.where(TransactionEvent.normalized_event_time < at)
                           .order_by(TransactionEvent.normalized_event_time.desc()).limit(1))
        after = db.scalar(reg_q.where(TransactionEvent.normalized_event_time > at)
                          .order_by(TransactionEvent.normalized_event_time).limit(1))

        def _gap(t):
            mins = abs((t - at).total_seconds()) / 60
            return f"{t.astimezone(ZoneInfo(loc.timezone)):%H:%M:%S} ({mins:.0f} min {'before' if t < at else 'after'})"
        nearest = " and ".join(_gap(t) for t in (before, after) if t is not None) or "none that day"
        secs = int(round(((ev.end_at or ev.start_at) - ev.start_at).total_seconds()))
        where = reg.name if reg is not None else "this location"
        ctx = {"location_id": cam.location_id, "register_id": reg.id if reg else None, "operator_ref": None,
               "event_type": "drawer_open", "outside_trading_hours": _outside_hours(loc, local), "_local": local}
        sc, br = score_event(rule, ctx, caps)
        lvl, miss = completeness(ctx, caps)
        miss = [m for m in miss if "manager" not in m] + ["drawer opening detected on camera, not reported by the POS"]
        expl = (f"{rule.name}: the {z.name} zone on {cam.name} looked open at {local:%d/%m/%Y %H:%M:%S} "
                f"(about {secs} s), and no sale, refund or no-sale was recorded on {where} within "
                f"{int(window.total_seconds() // 60) or 1} min. Nearest POS activity there: {nearest}. "
                "Check the footage: the drawer may have been opened for change or a cash-up, or the camera may have "
                "misread hands or objects over the drawer. This is a prompt for review, not a finding.")
        out.append(Candidate(rule, f"r{rule.id}:drawer{ev.id}", at, cam.location_id, reg.id if reg else None, None, None,
                             None, None, None, expl, sc, br, "limited" if len(miss) > 1 else "partial", miss,
                             cam.is_demo))
    return out


def evaluate_drawers(db: Session, org_id: int | None = None, start: datetime | None = None,
                     end: datetime | None = None) -> int:
    """Judge drawer openings against the POS (run after video analysis and after POS imports). Default: the last
    7 days."""
    n = utcnow()
    start, end = start or n - timedelta(days=7), end or n
    orgs = [org_id] if org_id is not None else list(db.scalars(
        select(VideoEvent.organisation_id).where(VideoEvent.event_type == "drawer_open",
                                                 VideoEvent.start_at >= start).distinct()))
    created = 0
    for oid in orgs:
        ids = [r.id for r in db.scalars(select(ExceptionRule).where(ExceptionRule.organisation_id == oid,
                                                                       ExceptionRule.enabled.is_(True)))
               if (r.definition or {}).get("source") == "video_drawer"]
        if ids:
            created += evaluate_range(db, oid, start, end, rule_ids=ids)
    return created


def _pattern(db, rule, defn, org_id, start, end, caps, env) -> list[Candidate]:
    agg = defn.aggregate
    window = timedelta(minutes=agg.window_minutes)
    excs = list(db.scalars(select(ExceptionEvent).where(
        ExceptionEvent.organisation_id == org_id, ExceptionEvent.rule_id != rule.id,
        ExceptionEvent.rule_code != rule.code, ExceptionEvent.occurred_at >= start, ExceptionEvent.occurred_at < end,
        ExceptionEvent.operator_ref.is_not(None), ExceptionEvent.severity != "low",
        # outcomes already judged benign by a reviewer do not count towards a pattern
        ExceptionEvent.status.not_in(["legitimate", "operational_error"])).order_by(ExceptionEvent.occurred_at)))
    groups = defaultdict(list)
    for x in excs:
        groups[x.operator_ref].append(x)
    out = []
    for op_ref, items in groups.items():
        lo = 0
        for hi in range(len(items)):
            while items[lo].occurred_at < items[hi].occurred_at - window:
                lo += 1
            if hi - lo + 1 >= agg.min_count:
                x = items[hi]
                cluster = items[lo:hi + 1]
                loc = env.locations[x.location_id]
                local = x.occurred_at.astimezone(ZoneInfo(loc.timezone))
                codes = sorted({c.rule_code for c in cluster})
                ctx = {"operator_ref": op_ref, "register_id": x.register_id, "location_id": x.location_id,
                       "event_type": None, "_local": local}
                sc, br = score_event(rule, ctx, caps, len(cluster), agg.min_count)
                lvl, miss = completeness(ctx, caps)
                expl = (f"{rule.name}: operator {op_ref} was associated with {len(cluster)} exceptions "
                        f"({', '.join(codes)}) within {agg.window_minutes // 60} hours, the last at "
                        f"{local.strftime('%d/%m/%Y %I:%M %p %Z')}. Patterns can have legitimate explanations "
                        "(training, busy periods, POS issues); review required.")
                out.append(Candidate(rule, f"r{rule.id}:pat:{op_ref}:x{x.id}", x.occurred_at, x.location_id, x.register_id,
                                     x.transaction_id, x.transaction_event_id, None, op_ref, None, expl, sc,
                                     br + [{"factor": "related_exceptions", "points": 0,
                                            "reason": ",".join(c.public_id for c in cluster)}], lvl, miss, x.is_demo))
                lo = hi + 1
    return out


def _persist(db: Session, org_id: int, candidates: list[Candidate]) -> int:
    if not candidates:
        return 0
    keys = [c.dedupe_key for c in candidates]
    existing: set[str] = set()
    for i in range(0, len(keys), 5000):
        existing |= set(db.scalars(select(ExceptionEvent.dedupe_key).where(
            ExceptionEvent.organisation_id == org_id, ExceptionEvent.dedupe_key.in_(keys[i:i + 5000]))).all())
    created = 0
    for c in candidates:
        if c.dedupe_key in existing:
            continue
        # Cooldown for aggregate rules: one exception per group per window, even across separate imports.
        if ":agg:" in c.dedupe_key or ":pat:" in c.dedupe_key:
            defn = RuleDefinition.model_validate(c.rule.definition)
            window = timedelta(minutes=defn.aggregate.window_minutes)
            q = select(ExceptionEvent.id).where(ExceptionEvent.rule_id == c.rule.id,
                                                ExceptionEvent.occurred_at > c.occurred_at - window,
                                                ExceptionEvent.occurred_at <= c.occurred_at + window)
            q = q.where(ExceptionEvent.operator_ref == c.operator_ref) if defn.aggregate.group_by == "operator_ref" or \
                defn.source == "exceptions" else q.where(ExceptionEvent.register_id == c.register_id) \
                if defn.aggregate.group_by == "register_id" else q.where(ExceptionEvent.location_id == c.location_id)
            if db.scalar(q.limit(1)) is not None:
                existing.add(c.dedupe_key)
                continue
        db.add(ExceptionEvent(public_id=_public_id(), organisation_id=org_id, rule_id=c.rule.id, rule_code=c.rule.code,
                              location_id=c.location_id, register_id=c.register_id, transaction_id=c.transaction_id,
                              transaction_event_id=c.transaction_event_id, reconciliation_id=c.reconciliation_id,
                              operator_ref=c.operator_ref, occurred_at=c.occurred_at, amount_cents=c.amount_cents,
                              severity=c.rule.severity, score=c.score, score_breakdown=c.breakdown,
                              explanation=c.explanation, data_completeness=c.completeness, missing_data=c.missing,
                              status="unreviewed", dedupe_key=c.dedupe_key, is_demo=c.is_demo))
        existing.add(c.dedupe_key)
        created += 1
        if ":agg:" in c.dedupe_key or ":pat:" in c.dedupe_key:
            db.flush()
    db.flush()
    return created


def evaluate_after_ingest(db: Session, org_id: int, ingest_result) -> int:
    if ingest_result.min_time is None:
        return 0
    n = evaluate_range(db, org_id, ingest_result.min_time, ingest_result.max_time + timedelta(seconds=1))
    # new sales can settle drawer openings seen earlier (recently, or during the period this import covers)
    return n + evaluate_drawers(db, org_id) + evaluate_drawers(db, org_id, ingest_result.min_time - timedelta(days=1),
                                                                ingest_result.max_time)


def evaluate_reconciliation(db: Session, org_id: int, start: datetime, end: datetime) -> int:
    return evaluate_range(db, org_id, start, end)


def now_window(days: int = 1) -> tuple[datetime, datetime]:
    n = utcnow()
    return n - timedelta(days=days), n
