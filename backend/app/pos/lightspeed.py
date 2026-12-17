"""Lightspeed Restaurant O-Series (formerly Kounta) report exports -> canonical events.

Built from real exports supplied by the business (Dec 2026), not from an API. Two reports are understood:

* **Sales Feed** (Insights / Back Office, CSV): one row per completed sale or refund.
  Columns: SaleID, SaleNo, SaleDate, SiteName, TerminalName, CustomerName, Operator, Notes, LinkedSaleID,
  Net Amount, Tax Amount, Tip, Total. Amounts are dollars; times are local site time without an offset.
  A refund is its own row with negative amounts and LinkedSaleID pointing at the original sale (and vice versa).
* **Sales Feed (Insights look, e.g. a scheduled "Sales Feed - Today Hourly")**: one row per closed sale.
  Columns: (blank row number), Sale Closed Time, Sale Closed Staff Name, Site Name, Name, Closed Register Name,
  Sale Number, Addon Name, Total Ex Tax, Total Tax, Total Inc Tax. No sale id: the Sale Number (order number plus a
  timestamp, the same value as the Back Office SaleNo) identifies the transaction. "Name" is the customer and is removed;
  "Addon Name" (e.g. Bite, Deliverect) is the ordering channel and kept. A schedule such as "Today Hourly" resends the
  whole day each time; rows already imported are recognised and skipped.
* **Deleted Orders** ("list of all deleted orders", CSV): one row per deleted order.
  Columns: Sale Number, Table Number, Order Opened Time, Order Opened Staff Name, Register - Order Opened,
  Order Deleted Time, Order Deleted Staff Name, Register - Order Deleted, Deleted Order Value (ex. tax),
  Deleted Order Value (tax), Deleted Order Value (inc. tax). No site column: the integration's location is used.

Neither report has payment methods, line items, discounts, line voids or manager authorisation, so rules that need them
stay unavailable. Customer names and free-text notes are personal information that loss prevention does not need: they
are removed before the raw row is stored (delivery platforms such as "Uber Eats" are kept as the order channel).
"""
import re
from dataclasses import dataclass

from app.core.money import MoneyParseError, parse_money_to_cents
from app.core.timeutil import LocalTimeError, parse_timestamp
from app.pos.canonical import CanonicalEvent
from app.pos.mapping import RowError

PRESET = "lightspeed_o_series"
LABEL = "Lightspeed Restaurant O-Series (report exports)"
SALES_FEED, SALES_INSIGHTS, DELETED_ORDERS = "sales_feed", "sales_insights", "deleted_orders"
# Optional payment column (Back Office exports can include PaymentMethod; Insights looks may add a payment column).
PAYMENT_COLUMNS = ("PaymentMethod", "Payment Method", "Payment Type", "Payment Types", "Payment Name", "Payment Names")
CARD_WORDS = ("tyro", "card", "eftpos", "visa", "master", "amex", "american express", "credit", "debit", "contactless",
              "apple pay", "google pay")
SALES_COLUMNS = {"SaleID", "SaleNo", "SaleDate", "TerminalName", "Operator", "LinkedSaleID", "Net Amount", "Tax Amount", "Total"}
INSIGHTS_COLUMNS = {"Sale Closed Time", "Sale Number", "Closed Register Name", "Total Ex Tax", "Total Tax", "Total Inc Tax"}
DELETED_COLUMNS = {"Sale Number", "Order Opened Time", "Order Deleted Time", "Register - Order Deleted",
                   "Deleted Order Value (inc. tax)"}
CAPABILITIES = ["completed_transactions", "refund_events", "deletion_events"]
DELIVERY_CHANNELS = ("uber eats", "doordash", "menulog", "deliveroo", "hungrypanda", "easi")
# Placeholders Lightspeed (or the person exporting) uses instead of a staff name; they identify nobody.
DEFAULT_OPERATOR_PLACEHOLDERS = ("* STAFF *",)
WARNING = ("Lightspeed O-Series report exports contain completed sales, refunds and deleted orders only. Payment "
           "methods, line items, item voids, discounts and manager authorisations are not in these reports, so rules "
           "that need them are unavailable. Customer names and notes are removed on import.")


def detect(headers: list[str]) -> str | None:
    hs = {h.strip() for h in headers}
    if SALES_COLUMNS <= hs:
        return SALES_FEED
    if INSIGHTS_COLUMNS <= hs:
        return SALES_INSIGHTS
    if DELETED_COLUMNS <= hs:
        return DELETED_ORDERS
    return None


def minimise(row: dict) -> dict:
    """Drop customer personal information before the row is stored. Delivery platforms are kept as a channel."""
    out = dict(row)
    # "CustomerName" in the Back Office export; "Name" in the Insights look (where the site is "Site Name").
    for col in ("CustomerName", "Name"):
        if col in out:
            name = (out[col] or "").strip()
            out[col] = name if name.lower() in DELIVERY_CHANNELS else ("[customer removed]" if name else "")
    if "Notes" in out:
        out["Notes"] = "[removed]" if (out["Notes"] or "").strip() else ""
    return out


@dataclass
class LightspeedConfig:
    timezone: str = "Australia/Sydney"
    ambiguous: str = "earlier"
    operator_placeholders: tuple[str, ...] = DEFAULT_OPERATOR_PLACEHOLDERS
    site_codes: dict | None = None  # SiteName -> StoreVision location code; else the integration's location

    @classmethod
    def from_integration(cls, config: dict) -> "LightspeedConfig":
        c = (config or {}).get("lightspeed") or {}
        return cls(timezone=c.get("timezone") or "Australia/Sydney", ambiguous=c.get("ambiguous") or "earlier",
                   operator_placeholders=tuple(c.get("operator_placeholders") or DEFAULT_OPERATOR_PLACEHOLDERS),
                   site_codes=c.get("site_codes") or None)


class LightspeedParser:
    def __init__(self, cfg: LightspeedConfig):
        self.cfg = cfg
        self.placeholders = {p.strip().lower() for p in cfg.operator_placeholders}
        self.ambiguous_seen = False

    # ---- field helpers
    @staticmethod
    def _s(row: dict, col: str) -> str | None:
        v = (row.get(col) or "").strip()
        return v or None

    def _money(self, row: dict, col: str) -> int | None:
        try:
            return parse_money_to_cents(self._s(row, col))
        except MoneyParseError as exc:
            raise RowError(f"{col}: {exc}") from exc

    def _time(self, row: dict, col: str):
        raw = self._s(row, col)
        if not raw:
            raise RowError(f"{col} is empty")
        try:
            pt = parse_timestamp(raw, self.cfg.timezone, "%Y-%m-%d %H:%M:%S", ambiguous=self.cfg.ambiguous)
        except LocalTimeError as exc:
            raise RowError(f"{col}: {exc}") from exc
        self.ambiguous_seen |= pt.ambiguous
        return raw, pt

    def _operator(self, row: dict, col: str) -> str | None:
        v = self._s(row, col)
        return None if v is None or v.lower() in self.placeholders else v

    @staticmethod
    def _payment(row: dict) -> str | None:
        """cash | card | mixed | other from a payment column, when the report has one (the usual exports don't)."""
        raw = next((row[c] for c in PAYMENT_COLUMNS if c in row and (row[c] or "").strip()), None)
        if raw is None:
            return None
        kinds = set()
        for part in re.split(r"[,;/+&]| and ", raw.lower()):
            part = part.strip()
            if not part:
                continue
            kinds.add("cash" if "cash" in part else "card" if any(k in part for k in CARD_WORDS) else "other")
        return None if not kinds else kinds.pop() if len(kinds) == 1 else "mixed"

    def _site(self, row: dict, col: str = "SiteName") -> str | None:
        site = self._s(row, col)
        if site and self.cfg.site_codes:
            if site not in self.cfg.site_codes:
                raise RowError(f"site {site!r} is not mapped to a location (Lightspeed settings of this integration)")
            return self.cfg.site_codes[site]
        return None  # the integration's own location

    # ---- reports
    def parse(self, kind: str, row: dict, line: int, raw_id: int | None) -> list[CanonicalEvent]:
        if kind == SALES_FEED:
            return self._sale(row, line, raw_id)
        if kind == SALES_INSIGHTS:
            return self._insights_sale(row, line, raw_id)
        return self._deleted(row, line, raw_id)

    def _sale(self, row: dict, line: int, raw_id: int | None) -> list[CanonicalEvent]:
        sale_id = self._s(row, "SaleID")
        if not sale_id:
            raise RowError("SaleID is empty")
        raw_t, pt = self._time(row, "SaleDate")
        total, net, tax = self._money(row, "Total"), self._money(row, "Net Amount"), self._money(row, "Tax Amount")
        if total is None:
            raise RowError("Total is empty")
        linked = self._s(row, "LinkedSaleID")
        base = dict(event_time=pt.utc, event_time_raw=raw_t, time_ambiguous=pt.ambiguous, order_id=self._s(row, "SaleNo"),
                    location_code=self._site(row), register_code=self._s(row, "TerminalName"),
                    operator_ref=self._operator(row, "Operator"), raw_record_ids=[raw_id] if raw_id else [],
                    source_line=line, payment_method=self._payment(row))
        if total < 0:
            # A refund row. It belongs to the sale it is linked to (the refund's own SaleID tells refunds apart).
            amount = -total
            return [CanonicalEvent(event_type="refunded", external_transaction_id=linked or sale_id, amount_cents=amount,
                                   refund_cents=amount, gross_cents=None, net_cents=-net if net is not None else None,
                                   gst_cents=-tax if tax is not None else None, discriminator=f"refund:{sale_id}", **base)]
        return [CanonicalEvent(event_type="completed", external_transaction_id=sale_id, completed_at=pt.utc,
                               gross_cents=total, net_cents=net, gst_cents=tax, amount_cents=total, **base)]

    def _insights_sale(self, row: dict, line: int, raw_id: int | None) -> list[CanonicalEvent]:
        number = self._s(row, "Sale Number")
        if not number:
            raise RowError("Sale Number is empty")
        raw_t, pt = self._time(row, "Sale Closed Time")
        total, net, tax = (self._money(row, "Total Inc Tax"), self._money(row, "Total Ex Tax"),
                           self._money(row, "Total Tax"))
        if total is None:
            raise RowError("Total Inc Tax is empty")
        base = dict(external_transaction_id=number, event_time=pt.utc, event_time_raw=raw_t, time_ambiguous=pt.ambiguous,
                    order_id=number, location_code=self._site(row, "Site Name"),
                    register_code=self._s(row, "Closed Register Name"),
                    operator_ref=self._operator(row, "Sale Closed Staff Name"), raw_record_ids=[raw_id] if raw_id else [],
                    source_line=line, payment_method=self._payment(row))
        if total < 0:
            # This look has no link to the original sale: a refund is recorded on the transaction with the same Sale
            # Number (its own closed time keeps several refunds apart).
            amount = -total
            return [CanonicalEvent(event_type="refunded", amount_cents=amount, refund_cents=amount, gross_cents=None,
                                   net_cents=-net if net is not None else None, gst_cents=-tax if tax is not None else None,
                                   discriminator=f"refund:{raw_t}", **base)]
        return [CanonicalEvent(event_type="completed", completed_at=pt.utc, gross_cents=total, net_cents=net, gst_cents=tax,
                               amount_cents=total, **base)]

    def _deleted(self, row: dict, line: int, raw_id: int | None) -> list[CanonicalEvent]:
        number = self._s(row, "Sale Number")
        if not number:
            raise RowError("Sale Number is empty")
        raw_o, opened = self._time(row, "Order Opened Time")
        raw_d, deleted = self._time(row, "Order Deleted Time")
        gross = self._money(row, "Deleted Order Value (inc. tax)")
        common = dict(external_transaction_id=f"deleted:{number}", order_id=number,
                      raw_record_ids=[raw_id] if raw_id else [], source_line=line, created_at=opened.utc)
        return [
            # The report states when and where the order was opened; recorded as a derived event from this row.
            CanonicalEvent(event_type="created", event_time=opened.utc, event_time_raw=raw_o, time_ambiguous=opened.ambiguous,
                           register_code=self._s(row, "Register - Order Opened"),
                           operator_ref=self._operator(row, "Order Opened Staff Name"), derived=True, **common),
            CanonicalEvent(event_type="deleted", event_time=deleted.utc, event_time_raw=raw_d, time_ambiguous=deleted.ambiguous,
                           register_code=self._s(row, "Register - Order Deleted"),
                           operator_ref=self._operator(row, "Order Deleted Staff Name"), gross_cents=gross,
                           net_cents=self._money(row, "Deleted Order Value (ex. tax)"),
                           gst_cents=self._money(row, "Deleted Order Value (tax)"), amount_cents=gross, **common),
        ]


def minimise_csv_bytes(content: bytes) -> bytes:
    """Copy of a Lightspeed export with customer names and notes removed (for the stored import copy)."""
    import csv
    import io

    from app.pos.adapters import read_csv_bytes
    headers, rows = read_csv_bytes(content)
    if detect(headers) is None:
        return content
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=headers, lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow(minimise(r.data))
    return buf.getvalue().encode("utf-8")
