from app.core.money import format_aud
from app.models import ExceptionEvent, Transaction, TransactionEvent


def iso(dt):
    return dt.isoformat() if dt else None


def tx_summary(t: Transaction, *, register_name: str | None = None, exception_count: int = 0) -> dict:
    return {"id": t.id, "external_id": t.external_id, "order_id": t.order_id, "location_id": t.location_id,
            "register_id": t.register_id, "register_name": register_name, "operator_ref": t.operator_ref,
            "status": t.status, "transaction_type": t.transaction_type, "payment_method": t.payment_method,
            "gross_cents": t.gross_cents, "net_cents": t.net_cents, "gst_cents": t.gst_cents,
            "discount_cents": t.discount_cents, "refund_cents": t.refund_cents,
            "cash_received_cents": t.cash_received_cents, "change_given_cents": t.change_given_cents,
            "started_at": iso(t.started_at), "completed_at": iso(t.completed_at), "first_event_at": iso(t.first_event_at),
            "ingested_at": iso(t.ingested_at), "exception_count": exception_count, "is_demo": t.is_demo}


def event_out(e: TransactionEvent) -> dict:
    return {"id": e.id, "event_type": e.event_type, "source_event_time_raw": e.source_event_time_raw,
            "source_event_time": iso(e.source_event_time), "normalized_event_time": iso(e.normalized_event_time),
            "ingested_at": iso(e.ingested_at), "time_ambiguous": e.time_ambiguous, "amount_cents": e.amount_cents,
            "payment_method": e.payment_method, "operator_ref": e.operator_ref, "manager_ref": e.manager_ref,
            "reason": e.reason, "register_id": e.register_id, "transaction_id": e.transaction_id,
            "raw_record_id": e.raw_record_id, "derived": bool((e.details or {}).get("derived")),
            "details": {k: v for k, v in (e.details or {}).items() if k != "items"}}


def exception_out(x: ExceptionEvent, *, rule_name: str | None = None, register_name: str | None = None,
                  location_name: str | None = None, transaction_external_id: str | None = None) -> dict:
    return {"id": x.id, "public_id": x.public_id, "rule_id": x.rule_id, "rule_code": x.rule_code, "rule_name": rule_name,
            "location_id": x.location_id, "location_name": location_name, "register_id": x.register_id,
            "register_name": register_name, "transaction_id": x.transaction_id,
            "transaction_external_id": transaction_external_id, "transaction_event_id": x.transaction_event_id,
            "operator_ref": x.operator_ref, "occurred_at": iso(x.occurred_at), "amount_cents": x.amount_cents,
            "amount_display": format_aud(x.amount_cents), "severity": x.severity, "score": x.score,
            "score_breakdown": x.score_breakdown, "explanation": x.explanation,
            "data_completeness": x.data_completeness, "missing_data": x.missing_data, "status": x.status,
            "substantiated_loss_cents": x.substantiated_loss_cents, "reviewed_by": x.reviewed_by,
            "reviewed_at": iso(x.reviewed_at), "created_at": iso(x.created_at), "is_demo": x.is_demo}
