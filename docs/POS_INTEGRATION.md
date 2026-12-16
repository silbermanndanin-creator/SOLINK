# POS integration

StoreVision ingests data through read-only adapters and maps it into one canonical event model. **It never writes to a POS.**
Generic adapters cover any POS. The one vendor preset, **Lightspeed Restaurant O-Series**, reads its report exports (below).
It was built from real exports supplied by the business, not from an API. Further vendor presets are written only against
real exports or documented interfaces the owner is authorised to use.

## Adapters

| Kind | How data arrives | Config keys |
|---|---|---|
| `csv` | Manual upload through the 4-step wizard | `mapping` |
| `folder` | Scheduled scan of a read-only folder (e.g. nightly export dropped by back-office software, or the PC's Downloads folder) | `folder_path`, `pattern` (comma-separated file name patterns, default `*.csv`; Lightspeed preset in the UI: `sales_feed*.csv, list_of_all_deleted_orders*.csv`), `mapping` |
| `email` | Scheduled scan (every 5 min) of a dedicated mailbox over IMAP for CSV report attachments (also inside `.zip`), e.g. back-office scheduled report emails | `imap_host`, `imap_port` (993), `imap_security` (`ssl`/`starttls`), `imap_username`, `mailbox` (`INBOX`), `from_filter`, `lookback_days` (3), `mapping`; password encrypted |
| `webhook` | POS or middleware POSTs signed JSON to StoreVision | `mapping`; secret generated in the UI and shown once |
| `rest` | StoreVision polls a JSON HTTP API (generic pagination) | `base_url`, `path`, `records_path`, `since_param`, `cursor_param`, `next_cursor_path`, `max_pages`, `auth_header`, `auth_prefix`; secret encrypted |
| `database` | Read-only SQL query against a replica/reporting DB | `query` (single `SELECT`, run in a `READ ONLY` transaction), connection URL encrypted |
| `simulator` | Demo data only | — |

All adapters implement `test_connection`, `historical_import`, `incremental_sync` and yield **source rows**; mapping is shared.

## Pipeline guarantees

1. Each source row is stored unmodified in `raw_pos_records` with a SHA-256 hash. The same row from the same integration is
   ignored on re-import, so retries and overlapping exports are safe.
2. Rows are mapped to **canonical events** (`created`, `item_added`, `item_voided`, `completed`, `voided`, `deleted`,
   `refunded`, `discount_applied`, `modified`, `drawer_open`, `no_sale`).
3. Events are appended to `transaction_events` (append-only). Each has a dedupe key, so replays create nothing new.
4. The transaction is recomputed from all its events, so late or out-of-order events are handled.
5. Rows that fail validation are reported with line number and reason and do not block the rest of the file
   (job status `completed_with_errors`). Jobs can be retried.

**Derived events.** Two events may be derived from the fields of a real record, flagged `derived=true`:
an `item_voided` from a row whose "deleted line item" column is truthy, and a `discount_applied` from a completed record
carrying a discount amount. Nothing else is inferred; a missing event is never fabricated.

## Export modes and capabilities

Each integration declares an **export mode**:

- `event_stream`: the source provides lifecycle events (creation, line changes, deletions, voids…)
- `final_only`: the source provides only final completed records

> **Final-only warning.** *This source only provides final transaction records. Deleted orders, removed line items and other
> historical changes made before completion may NOT be detectable.* StoreVision shows this warning on the integration and
> import, and disables the rules that depend on lifecycle events.

Each integration also declares **capabilities**: `completed_transactions`, `line_items`, `deletion_events`, `void_events`,
`line_void_events`, `refund_events`, `discount_events`, `drawer_events`, `manager_auth`, `operator_ids`, `reconciliation`,
`modification_events`. Every rule lists the capabilities it requires; the rules page shows which are unavailable and why.

## CSV mapping wizard

1. **Upload**: CSV (UTF-8, header row). StoreVision shows the columns, a 20-row preview and a suggested mapping based on column names.
2. **Map columns** to target fields:

| Target field | Notes |
|---|---|
| `transaction_id` | **Required.** Unique within the source |
| `order_id` | Ticket / order number |
| `location_id` | Matched to the location *code*; or set a default location |
| `register_id` | Matched to the register code; unknown codes create an unmapped register (no video until linked) |
| `operator_id`, `manager_authorization` | Staff identifiers as the POS provides them (store IDs, not names, where possible) |
| `event_type` | If present, the file is treated as an event stream. Values are mapped with a built-in dictionary (e.g. `VOID`, `Cancelled` → `voided`; `No Sale` → `no_sale`; `Item Deleted` → `item_voided`) plus your overrides |
| `status` | For final-only files |
| `created_time`, `completed_time`, `event_time` | Local times in the location's timezone, or ISO-8601 with offset |
| `payment_method` | Card words (EFTPOS, Visa, tap…) normalise to `card`, cash to `cash`, else `other`/`mixed` |
| `gross_amount`, `net_amount`, `gst_amount`, `discount_amount`, `refund_amount`, `cash_received`, `change_given` | Dollars (`19.70`, `$1,234.50`) or cents; floats and sub-cent values are rejected |
| `product_name`, `product_quantity`, `product_amount`, `product_sku` | Line items, one per row; repeated transaction rows are merged |
| `deleted_line_item`, `void_reason`, `refund_reason`, `discount_reason`, `discount_type`, `drawer_event` | Optional detail |

3. **Settings**: timezone (default `Australia/Sydney`), date format (auto-detects ISO-8601 (with or without offset), `DD/MM/YYYY HH:MM[:SS]`
   and its 12-hour `AM/PM` form; set an explicit `strftime` format if ambiguous), DST ambiguity policy, amount unit, event value overrides.
4. **Validate** (dry run with errors per line) then **Import**.

A sample file is in [`docs/samples/pos-event-stream-sample.csv`](samples/pos-event-stream-sample.csv): T1 is a completed
cash sale, T2 is a cash order created then deleted (triggers rule A), T3 is a card sale.

GST: if the POS provides GST it is used as is. If not, StoreVision can display `gross / 11` rounded half-up, **labelled as derived**
— this is only correct when every item is GST-taxable, which is not true for some food items.

## Webhook format

```
POST /api/webhooks/pos/{integration_id}
Content-Type: application/json
X-StoreVision-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256(secret, "<t>." + raw body)>

{"records": [ {"txn": "T9", "event": "COMPLETED", "time": "2026-03-03T12:01:00+11:00", "total": "19.70", ...} ]}
```

- Records are flat objects using **your** field names; the integration's mapping converts them, exactly as for CSV.
- Signatures older or newer than 300 seconds are rejected (replay protection); bodies over 5 MB are rejected.
- Duplicate deliveries are harmless (row hash + event dedupe).
- Response: `{"job_id", "status", "rows_imported", "rows_duplicate", "rows_failed", "events_created"}`.

Example signer (Python):

```python
import hashlib, hmac, json, time, urllib.request
body = json.dumps({"records": records}).encode()
t = int(time.time())
sig = hmac.new(SECRET.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()
req = urllib.request.Request(URL, body, {"Content-Type": "application/json", "X-StoreVision-Signature": f"t={t},v1={sig}"})
urllib.request.urlopen(req)
```

## Lightspeed Restaurant O-Series (report exports)

Used by the initial deployment. No API: StoreVision reads two CSV reports the business exports from Lightspeed (Insights /
Back Office), uploaded on the Integrations page or dropped into a folder. Each file is recognised by its columns; no column
mapping is needed. Create the source with *Source format → Lightspeed Restaurant O-Series*, kind `csv` (upload) or `folder`
(scheduled pick-up), and the store as the default location.

| Report | Columns used | Becomes |
|---|---|---|
| **Sales Feed** | `SaleID`, `SaleNo`, `SaleDate`, `SiteName`, `TerminalName`, `Operator`, `LinkedSaleID`, `Net Amount`, `Tax Amount`, `Tip`, `Total` | A `completed` event per sale (transaction `SaleID`, gross = `Total` incl. tip, net, GST). A row with a negative `Total` is a refund: a `refunded` event on the sale named by `LinkedSaleID` (its own `SaleID` keeps refunds apart), on the terminal that took the refund |
| **Sales Feed, Insights look** (e.g. a scheduled "Sales Feed - Today Hourly") | `Sale Closed Time`, `Sale Closed Staff Name`, `Site Name`, `Closed Register Name`, `Sale Number`, `Addon Name`, `Total Ex Tax`, `Total Tax`, `Total Inc Tax` (the blank first column is a row number) | A `completed` event per sale on transaction `<Sale Number>` (no sale id in this look). A negative `Total Inc Tax` is a `refunded` event on the transaction with the same Sale Number (no link column; not yet seen in a real file). `Name` is the customer (removed, delivery platforms kept); `Addon Name` (Bite, Deliverect) is the ordering channel |
| **Deleted Orders** ("list of all deleted orders") | `Sale Number`, `Order Opened Time`, `Order Opened Staff Name`, `Register - Order Opened`, `Order Deleted Time`, `Order Deleted Staff Name`, `Register - Order Deleted`, `Deleted Order Value (ex. tax / tax / inc. tax)` | Transaction `deleted:<Sale Number>` with a `created` event (opening time and register; `derived`, because it comes from the deletion record) and a `deleted` event (deletion time, register, value) |

- **Times** are local site time without an offset (`YYYY-MM-DD HH:MM:SS`) and are read as Australia/Sydney; the raw text is kept.
  The `SaleNo` suffix (e.g. `1215061718`) appears to be the order's opening time in UTC (MMDDhhmmss). StoreVision does not rely on it.
- **Locations**: the Deleted Orders report has no site column, so the integration's location is used. For a multi-site
  Sales Feed, set `config.lightspeed.site_codes` (`{"Coogee": "COOGEE"}`); an unmapped site fails that row.
- **Staff**: the business's exports always show `* STAFF *` (confirmed), which is treated as "no operator"; other values
  (e.g. `Admin`) are kept as the operator reference. Staff-based rules (H, G, O) therefore stay off; rule **Q** groups
  deletions by register instead, and the register's camera shows what happened. (The *exports name individual staff*
  option exists for other Lightspeed setups and needs authorisation to use employee data.)
- **Use one sales look per store.** The Back Office export names a transaction by `SaleID`, the Insights look by
  `Sale Number`, so importing both for the same days counts each sale twice. Once the scheduled Insights report arrives,
  stop downloading the Back Office Sales Feed (the deleted orders report is separate and still needed).
- **Customer data is not stored**: `CustomerName` (or `Name` in the Insights look) is replaced by `[customer removed]` unless it is a delivery platform
  (Uber Eats, DoorDash, Menulog, Deliveroo …), and `Notes` by `[removed]`, before the raw row, the stored copy of the file
  or the preview are saved. The business's own export files are never modified.
- **Capabilities**: completed sales, refunds and deleted orders. Not in these reports: payment methods, line items, item
  voids, discounts, manager authorisation, drawer events, cash counts. Rules A (deleted *cash* order), C, D, F, G, I, L, M and N stay
  unavailable. Rule **P (Deleted order, ≥ $10.00 by default)** covers deleted orders without a payment method; rule **Q (Repeated
  deletions on a register, 3 within 60 minutes)** catches bursts; E and J cover refunds; K covers trading hours
  (Coogee: 08:30–22:00 daily, set on the location).
- **Automatic (recommended)**: schedule both reports in Lightspeed Insights to be emailed as CSV to a mailbox used only
  for them, and add the source with type **email** (see *Email inbox sources* below). Re-importing overlapping days never
  duplicates records, so the schedules can overlap (e.g. "today", every hour while trading, plus once after closing).
- **One click a day**: watch the PC's Downloads folder (type `folder`, file names `sales_feed*.csv,
  list_of_all_deleted_orders*.csv`) and download both reports after closing. The Back Office Sales Feed page has no
  schedule (download only), confirmed at the store.
- **Manual**: export both reports and upload them.
- A folder or email file whose import **failed** is tried again on the next check (same job). Under the Lightspeed
  preset a file whose columns aren't recognised is not stored at all (its customer names can't be removed).
- Folder file name patterns are matched ignoring letter case, so `sales_feed*.csv` also picks up
  `Sales_Feed_-_Today_Hourly_….csv`.
- Insights look checked against one real "Today Hourly" file (16 Dec 2026, 327 sales): all rows parsed, no customer names kept.
- Verified on one real trading day (Dec 2026): 449 Sales Feed rows and 5 deleted orders imported with no failures; the four deletions on POS 3 within 20 seconds raised one rule Q exception.
  The test suite uses synthetic rows in the same layout (`tests/test_lightspeed.py`, `frontend/e2e/lightspeed.js`).

## Email inbox sources

For back offices that can only email scheduled reports (Lightspeed Insights schedules offer email, webhook, S3, SFTP and
Google Sheets). Email needs nothing opened on the store's network: StoreVision connects **out** to the mail server.
Webhook or SFTP delivery would need StoreVision reachable from the internet, so they are not used.

- Use a mailbox **only for these reports** (e.g. a new Gmail account). Gmail needs 2-Step Verification and an **app
  password**; personal Outlook.com accounts no longer allow password logins over IMAP, so use Gmail or another provider
  that does.
- Create the source with type **email**, then **Set mailbox password** (stored encrypted, never returned; it is tested
  straight away). **Test connection** and **Check now** are on the source's card; the worker checks every 5 minutes.
- The mailbox is opened **read-only** (`EXAMINE`, `BODY.PEEK`): messages are never marked read, moved or deleted. Messages
  from the last `lookback_days` (default 3) are read, at most 200 per check; set **Only mail from** (e.g.
  `lightspeedhq.com`) so other mail is ignored. CSV attachments and CSVs inside `.zip` attachments are imported; each
  attachment is imported once (SHA-256), and with the Lightspeed preset customer names are removed before anything is
  stored.
- TLS certificates are verified. A failing mailbox (wrong password, server not found, certificate) is recorded once as a
  failed *mailbox check* in the import history, not every 5 minutes.
- Tested against a real IMAP server (pymap) in `tests/test_email_import.py` and `frontend/e2e/email.js`.

## Simulator

`app/seed/simulator.py` generates an event-stream CSV for a quick-service chicken shop (menu, lunch/dinner peaks, cash 5-cent
rounding, catering orders, and controlled rates of deleted orders, voids, refunds, discounts and no-sales, plus one operator
with an elevated anomaly rate). It goes through the **same** CSV mapping and ingestion path as real data.

## Information needed from the store

- POS brand, version and whether it has a documented export or API (and the terms of use) — Lightspeed O-Series: done
- A sample export covering a day with known voids/deletions/refunds (with employee data minimised)
- Whether deleted orders and line-item removals are exported at all — this decides which rules can work
- Register / terminal identifiers and which camera covers each
- How end-of-shift cash counts are recorded
