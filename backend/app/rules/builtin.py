"""Built-in, configurable rule templates (A-O). Thresholds are defaults an administrator can change."""


def c(field, cmp, value=None):
    return {"field": field, "cmp": cmp, "value": value}


def g(op, *items):
    return {"op": op, "items": list(items)}


BUILTIN_RULES: list[dict] = [
    {"code": "A_DELETED_CASH_ORDER", "name": "Deleted cash order", "severity": "high",
     "description": "A cash order was deleted before or after completion.",
     "definition": {"event_types": ["deleted"], "conditions": g("and", c("payment_method", "eq", "cash")),
                    "requires": ["deletion_events"]}},
    {"code": "B_VOIDED_COMPLETED", "name": "Voided completed transaction", "severity": "high",
     "description": "A transaction was voided after it had been completed.",
     "definition": {"event_types": ["voided"], "conditions": g("and", c("transaction_was_completed", "eq", True)),
                    "requires": ["void_events"]}},
    {"code": "C_VOIDED_ITEM", "name": "Voided line item", "severity": "low",
     "description": "An individual line item worth $10.00 or more was voided or removed.",
     "definition": {"event_types": ["item_voided"], "conditions": g("and", c("abs_amount_cents", "gte", 1000)),
                    "requires": ["line_void_events"]}},
    {"code": "D_CASH_REFUND", "name": "Cash refund", "severity": "medium",
     "description": "A refund was paid out in cash.",
     "definition": {"event_types": ["refunded"], "conditions": g("and", c("payment_method", "eq", "cash")),
                    "requires": ["refund_events"]}},
    {"code": "E_LARGE_REFUND", "name": "Refund above threshold", "severity": "high",
     "description": "A refund exceeded the configured threshold (default $50.00).",
     "definition": {"event_types": ["refunded"], "conditions": g("and", c("abs_amount_cents", "gte", 5000)),
                    "requires": ["refund_events"]}},
    {"code": "F_DISCOUNT_OVER_LIMIT", "name": "Discount above authorised limit", "severity": "medium",
     "description": "A discount exceeded the authorised percentage (default 20%) of the transaction.",
     "definition": {"event_types": ["discount_applied"], "conditions": g("and", c("discount_pct", "gt", 20)),
                    "requires": ["discount_events"]}},
    {"code": "G_EXCESSIVE_MANUAL_DISCOUNTS", "name": "Excessive manual discounts", "severity": "medium",
     "description": "An operator applied many manual discounts in a short period (default 5 within 4 hours).",
     "definition": {"event_types": ["discount_applied"], "conditions": g("and", c("discount_kind", "eq", "manual")),
                    "aggregate": {"group_by": "operator_ref", "window_minutes": 240, "min_count": 5},
                    "requires": ["discount_events", "operator_ids"]}},
    {"code": "H_REPEATED_CANCELLATIONS", "name": "Repeated cancellations", "severity": "medium",
     "description": "An operator cancelled, voided or deleted several transactions in a short period (default 3 within 60 minutes).",
     "definition": {"event_types": ["voided", "deleted"],
                    "aggregate": {"group_by": "operator_ref", "window_minutes": 60, "min_count": 3},
                    "requires": ["operator_ids"]}},
    {"code": "I_NO_SALE_DRAWER", "name": "No-sale cash drawer opening", "severity": "medium",
     "description": "The cash drawer was opened without a sale.",
     "definition": {"event_types": ["no_sale", "drawer_open"], "requires": ["drawer_events"]}},
    {"code": "J_REFUND_FREQUENCY", "name": "Unusual refund frequency", "severity": "high",
     "description": "Several refunds on one register in a short period (default 4 within 2 hours).",
     "definition": {"event_types": ["refunded"], "aggregate": {"group_by": "register_id", "window_minutes": 120, "min_count": 4},
                    "requires": ["refund_events"]}},
    {"code": "K_OUTSIDE_TRADING_HOURS", "name": "Transaction outside trading hours", "severity": "medium",
     "description": "A sale, refund or drawer event occurred outside the location's configured trading hours.",
     "definition": {"event_types": ["completed", "refunded", "no_sale", "drawer_open"],
                    "conditions": g("and", c("outside_trading_hours", "eq", True)), "requires": ["completed_transactions"]}},
    {"code": "L_MISSING_MANAGER_AUTH", "name": "Missing manager authorisation", "severity": "high",
     "description": "A refund, void, deletion or discount at or above $20.00 has no manager authorisation recorded.",
     "definition": {"event_types": ["refunded", "voided", "deleted", "discount_applied"],
                    "conditions": g("and", c("has_manager_auth", "eq", False), c("abs_amount_cents", "gte", 2000)),
                    "requires": ["manager_auth"]}},
    {"code": "M_POST_COMPLETION_MODIFICATION", "name": "Modification after completion", "severity": "medium",
     "description": "A transaction was modified, discounted or had items removed after it had been completed.",
     "definition": {"event_types": ["modified", "item_voided", "discount_applied"],
                    "conditions": g("and", c("transaction_was_completed", "eq", True), c("minutes_since_completion", "gt", 0)),
                    "requires": ["modification_events"]}},
    {"code": "N_CASH_RECON_DISCREPANCY", "name": "Cash reconciliation discrepancy", "severity": "high",
     "description": "Counted cash differed from expected cash by more than the threshold (default $10.00).",
     "definition": {"source": "reconciliation", "conditions": g("and", c("abs_variance_cents", "gte", 1000)),
                    "requires": ["reconciliation"]}},
    {"code": "O_REPEATED_PATTERN", "name": "Repeated suspicious pattern", "severity": "high",
     "description": "One operator was associated with several medium-or-higher exceptions within one shift (default 5 within 8 hours). Low-severity flags and exceptions already reviewed as legitimate or operational errors are not counted.",
     "definition": {"source": "exceptions", "aggregate": {"group_by": "operator_ref", "window_minutes": 480, "min_count": 5},
                    "requires": ["operator_ids"]}},
    {"code": "P_DELETED_ORDER", "name": "Deleted order", "severity": "medium",
     "description": "An order worth $10.00 or more was deleted without being paid. Applies when the POS reports deleted "
                    "orders without a payment method (e.g. Lightspeed O-Series Deleted Orders); cash deletions are rule A.",
     "definition": {"event_types": ["deleted"],
                    "conditions": g("and", c("abs_amount_cents", "gte", 1000), c("payment_method", "is_null")),
                    "requires": ["deletion_events"]}},
    {"code": "Q_REPEATED_DELETIONS_REGISTER", "name": "Repeated deletions on a register", "severity": "medium",
     "description": "Several orders were deleted or voided on one register in a short period (default 3 within 60 minutes). "
                    "Groups by register, so it also works when the POS does not identify staff; the register's camera "
                    "shows what happened.",
     "definition": {"event_types": ["deleted", "voided"],
                    "aggregate": {"group_by": "register_id", "window_minutes": 60, "min_count": 3},
                    "requires": ["deletion_events"]}},
    {"code": "R_DRAWER_OPEN_NO_SALE", "name": "Cash drawer opened with no cash sale", "severity": "medium",
     "description": "The POS camera saw a cash drawer open, but no cash sale, refund or no-sale was recorded on that "
                    "drawer's own till(s) within 20 seconds (a real sale lands 0 to 5 seconds from the opening). A sale "
                    "known to be paid by card or app does not count. Needs a cash drawer zone on the POS camera (Video "
                    "Analytics). Checked once POS sales after the opening have been imported. The drawer may have been "
                    "opened for a cash count, change or a float, or the camera may have misread it: check the footage.",
     "definition": {"source": "video_drawer", "drawer": {"window_seconds": 20}}},
]
