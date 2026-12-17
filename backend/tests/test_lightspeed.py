"""Lightspeed Restaurant O-Series report exports (Sales Feed + Deleted Orders).

The rows below are synthetic. Only the column layout and value formats were copied from real exports (Dec 2026).
"""
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select

from app.models import ExceptionEvent, PosImportJob, RawPosRecord, Transaction, TransactionEvent

SALES = '''"SaleID","SaleNo","SaleDate","SiteName","TerminalName","CustomerName","Operator","Notes","LinkedSaleID","Net Amount","Tax Amount","Tip","Total"
9000000001,"Order-1 1209221746","2026-12-10 09:18:02","Store One","R1","","* STAFF *","","",166.56,16.64,0,183.2
9000000002,"Order-2 1209231134","2026-12-10 10:11:49","Store One","POS 2","Uber Eats","Admin","UBER: Order number: 1A2B3. Customer: Pat Q. Pat Q.","",15.24,1.52,0,16.76
9000000003,"900000003 1210084235","2026-12-10 19:42:35","Store One","POS 2","Alex Example","Admin","Alex Example. Red Status","",93.24,9.31,0,102.55
9000000004,"Order-37 1210082118","2026-12-10 19:22:01","Store One","R1","","* STAFF *","","9000000005",295.45,29.55,0,325
9000000005,"RP-37 1210082118","2026-12-10 19:24:48","Store One","R1","","* STAFF *","","9000000004",-295.45,-29.55,0,-325
9000000006,"Order-90 1210045207","2026-12-10 15:52:15","Store One","POS 2","","* STAFF *","","9000000007",17.72,1.78,0,19.5
9000000007,"Order-90 1210045207","2026-12-10 15:52:38","Store One","R1","","* STAFF *","","9000000006",-17.72,-1.78,0,-19.5
9000000008,"Order-50 1210050000","2026-12-10 16:00:00","Store One","R1","","* STAFF *","","",9.59,0.81,1.00,11.40
'''
DELETED = '''Sale Number,Table Number,Order Opened Time,Order Opened Staff Name,Register - Order Opened,Order Deleted Time,Order Deleted Staff Name,Register - Order Deleted,Deleted Order Value (ex. tax),Deleted Order Value (tax),Deleted Order Value (inc. tax)
Order-99 1210061718,,2026-12-10 17:17:18,* STAFF *,POS 3,2026-12-10 17:23:26,* STAFF *,R1,$16.27,$1.63,$17.90
SP-44 1209065936,,2026-12-09 17:59:36,* STAFF *,R1,2026-12-10 17:23:11,* STAFF *,POS 3,$20.82,$2.08,$22.90
Order-120 1209065847,,2026-12-09 17:58:47,* STAFF *,POS 2,2026-12-10 17:23:06,* STAFF *,POS 3,$8.09,$0.81,$8.90
'''


def _integration(world, **extra):
    r = world.client.post("/api/integrations", headers=world.h, json={
        "name": "Lightspeed", "kind": "csv", "location_id": world.loc.id, "export_mode": "event_stream",
        "capabilities": ["line_items", "void_events"], "config": {"preset": "lightspeed_o_series", **extra}})
    assert r.status_code == 201, r.text
    world.integration_id = r.json()["id"]
    return r.json()


def _upload(world, content: str, name="report.csv"):
    r = world.client.post(f"/api/integrations/{world.integration_id}/uploads", headers=world.h,
                          files={"file": (name, content.encode(), "text/csv")})
    return r


def _run(world, content: str):
    r = _upload(world, content)
    assert r.status_code == 201, r.text
    up = r.json()
    v = world.client.post(f"/api/imports/{up['job']['id']}/validate", headers=world.h, json={})
    assert v.status_code == 200 and v.json()["ok"], v.text
    r = world.client.post(f"/api/imports/{up['job']['id']}/run", headers=world.h, json={})
    assert r.status_code == 200, r.text
    return up, r.json()


def test_preset_integration_claims_only_what_the_reports_contain(world, client):
    i = _integration(world)
    assert i["export_mode"] == "final_only"
    assert sorted(i["capabilities"]) == ["completed_transactions", "deletion_events", "refund_events"]
    assert "Customer names and notes are removed" in i["warning"]
    r = client.post("/api/integrations", headers=world.h, json={
        "name": "no store", "kind": "csv", "config": {"preset": "lightspeed_o_series"}})
    assert r.status_code == 422 and "store" in r.text  # Deleted Orders has no site column
    r = client.post("/api/integrations", headers=world.h, json={
        "name": "bad", "kind": "rest", "location_id": world.loc.id, "config": {"preset": "lightspeed_o_series"}})
    assert r.status_code == 422
    rules = {r["code"]: r for r in client.get("/api/rules", headers=world.h).json()["items"]}
    assert rules["P_DELETED_ORDER"]["available"] and rules["E_LARGE_REFUND"]["available"]
    assert not rules["C_VOIDED_ITEM"]["available"] and not rules["L_MISSING_MANAGER_AUTH"]["available"]


def test_sales_feed_sales_refunds_and_time(world, db):
    _integration(world)
    up, job = _run(world, SALES)
    assert up["preview"]["report"] == "sales_feed"
    assert job["status"] == "completed" and job["rows_inserted"] == 8, job
    txs = {t.external_id: t for t in db.scalars(select(Transaction).where(Transaction.organisation_id == world.org.id))}
    assert set(txs) == {f"900000000{n}" for n in (1, 2, 3, 4, 6, 8)}  # refund rows belong to their sales
    t1 = txs["9000000001"]
    assert (t1.gross_cents, t1.net_cents, t1.gst_cents, t1.status) == (18320, 16656, 1664, "completed")
    assert t1.completed_at == datetime(2026, 12, 9, 22, 18, 2, tzinfo=timezone.utc)  # 09:18 AEDT
    assert t1.register_id == world.reg.id and t1.location_id == world.loc.id
    assert t1.operator_ref is None  # "* STAFF *" identifies nobody
    assert txs["9000000002"].operator_ref == "Admin" and txs["9000000002"].order_id == "Order-2 1209231134"
    big = txs["9000000004"]
    assert big.status == "refunded" and big.refund_cents == 32500
    ref = db.scalar(select(TransactionEvent).where(TransactionEvent.transaction_id == big.id,
                                                   TransactionEvent.event_type == "refunded"))
    assert ref.amount_cents == 32500 and ref.source_event_time_raw == "2026-12-10 19:24:48"
    # a refund taken on another terminal stays on that terminal's event
    r90 = db.scalar(select(TransactionEvent).where(TransactionEvent.transaction_id == txs["9000000006"].id,
                                                   TransactionEvent.event_type == "refunded"))
    assert r90.register_id == world.reg.id and txs["9000000006"].register_id != world.reg.id
    assert txs["9000000008"].gross_cents == 1140  # total includes the tip
    x = db.scalar(select(ExceptionEvent).where(ExceptionEvent.organisation_id == world.org.id,
                                               ExceptionEvent.rule_code == "E_LARGE_REFUND"))
    assert x is not None and x.amount_cents == 32500
    # idempotent re-import
    _, again = _run(world, SALES)
    assert again["rows_duplicate"] == 8 and again["events_created"] == 0


def test_deleted_orders_become_opened_and_deleted(world, db):
    _integration(world)
    up, job = _run(world, DELETED)
    assert up["preview"]["report"] == "deleted_orders" and job["status"] == "completed", job
    tx = db.scalar(select(Transaction).where(Transaction.external_id == "deleted:Order-99 1210061718"))
    assert tx.status == "deleted" and tx.gross_cents == 1790 and tx.location_id == world.loc.id
    evs = {e.event_type: e for e in db.scalars(select(TransactionEvent).where(TransactionEvent.transaction_id == tx.id))}
    assert set(evs) == {"created", "deleted"}
    assert evs["created"].details.get("derived") and not evs["deleted"].details.get("derived")
    assert evs["created"].source_event_time == datetime(2026, 12, 10, 6, 17, 18, tzinfo=timezone.utc)
    assert evs["deleted"].register_id == world.reg.id and evs["created"].register_id != world.reg.id
    xs = {x.transaction_id: x for x in db.scalars(select(ExceptionEvent).where(
        ExceptionEvent.organisation_id == world.org.id, ExceptionEvent.rule_code == "P_DELETED_ORDER"))}
    small = db.scalar(select(Transaction).where(Transaction.external_id == "deleted:Order-120 1209065847"))
    assert tx.id in xs and small.id not in xs and len(xs) == 2  # $17.90 and $22.90; $8.90 is under $10
    assert "not a finding of wrongdoing" in xs[tx.id].explanation


def test_customer_details_are_not_stored(world, db):
    _integration(world)
    up, _ = _run(world, SALES)
    assert "Alex Example" not in str(up["preview"]["sample"])
    payloads = [r.payload for r in db.scalars(select(RawPosRecord).where(RawPosRecord.integration_id == world.integration_id))]
    flat = str(payloads)
    assert "Alex Example" not in flat and "Pat Q" not in flat and "Red Status" not in flat
    assert {p["CustomerName"] for p in payloads} == {"", "Uber Eats", "[customer removed]"}
    for j in db.scalars(select(PosImportJob).where(PosImportJob.integration_id == world.integration_id)):
        stored = Path(j.source_path).read_text()
        assert "Alex Example" not in stored and "Uber Eats" in stored


def test_wrong_file_and_bad_rows(world, db):
    _integration(world)
    r = _upload(world, "a,b\n1,2\n")
    assert r.status_code == 422 and "Lightspeed" in r.text
    bad = DELETED.splitlines()[0] + "\nOrder-1 1,,not a time,* STAFF *,R1,2026-12-10 17:23:26,* STAFF *,R1,$1.00,$0.10,$1.10\n"
    _, job = _run_unvalidated(world, bad)
    assert job["status"] == "completed_with_errors" and "Order Opened Time" in job["errors"][0]["error"]


def _run_unvalidated(world, content):
    up = _upload(world, content).json()
    r = world.client.post(f"/api/imports/{up['job']['id']}/run", headers=world.h, json={})
    return up, r.json()


def test_folder_import_keeps_no_customer_names(world, db, tmp_path):
    from app.models import PosIntegration
    from app.services.sync import scan_folder
    (tmp_path / "sales_feed.csv").write_text(SALES)
    (tmp_path / "list_of_all_deleted_orders.csv").write_text(DELETED)
    r = world.client.post("/api/integrations", headers=world.h, json={
        "name": "LS folder", "kind": "folder", "location_id": world.loc.id,
        "config": {"preset": "lightspeed_o_series", "folder_path": str(tmp_path)}})
    assert r.status_code == 201, r.text
    integ = db.get(PosIntegration, r.json()["id"])
    assert scan_folder(db, integ) == 2
    jobs = list(db.scalars(select(PosImportJob).where(PosImportJob.integration_id == integ.id)))
    assert all(j.status == "completed" for j in jobs), [(j.status, j.errors) for j in jobs]
    assert all("Alex Example" not in Path(j.source_path).read_text() for j in jobs)
    assert "Alex Example" in (tmp_path / "sales_feed.csv").read_text()  # the source folder is never modified
    assert scan_folder(db, integ) == 0


def test_upgrade_adds_new_builtin_rules_to_existing_organisations(world, db):
    from app.models import ExceptionRule
    from app.seed.bootstrap import ensure_reference_data
    rule = db.scalar(select(ExceptionRule).where(ExceptionRule.organisation_id == world.org.id,
                                                 ExceptionRule.code == "P_DELETED_ORDER"))
    db.delete(rule)  # as if the organisation was created before the rule existed
    db.commit()
    ensure_reference_data(db)
    db.commit()
    assert db.scalar(select(ExceptionRule.id).where(ExceptionRule.organisation_id == world.org.id,
                                                    ExceptionRule.code == "P_DELETED_ORDER")) is not None


def test_repeated_deletions_on_one_register(world, db):
    """Staff are not identified in these exports, so bursts of deletions are grouped by register."""
    _integration(world)
    burst = DELETED + "\n".join(
        f"Order-{n} 12100623{n},,2026-12-10 1{n}:00:00,* STAFF *,R1,2026-12-10 17:2{n}:00,* STAFF *,POS 3,$5.00,$0.50,$5.50"
        for n in (4, 5)) + "\n"
    _run(world, burst)  # POS 3: deletions at 17:23:06, 17:23:11, 17:24:00, 17:25:00; R1: one
    xs = list(db.scalars(select(ExceptionEvent).where(ExceptionEvent.organisation_id == world.org.id,
                                                      ExceptionEvent.rule_code == "Q_REPEATED_DELETIONS_REGISTER")))
    assert len(xs) == 1 and xs[0].register_id != world.reg.id
    assert xs[0].operator_ref is None and "not a finding of wrongdoing" in xs[0].explanation


def test_watched_downloads_folder_imports_only_lightspeed_files(world, db, tmp_path):
    """A shared folder such as Downloads: only the Lightspeed report names are read; other files are never copied."""
    from app.models import PosIntegration
    from app.services.sync import scan_folder
    (tmp_path / "sales_feed_20261210_export_3.csv").write_text(SALES)
    (tmp_path / "list_of_all_deleted_orders (1).csv").write_text(DELETED)
    (tmp_path / "bank_statement.csv").write_text("date,amount\n2026-12-10,5\n")
    (tmp_path / "photo.jpg").write_bytes(b"\xff\xd8")
    r = world.client.post("/api/integrations", headers=world.h, json={
        "name": "LS downloads", "kind": "folder", "location_id": world.loc.id,
        "config": {"preset": "lightspeed_o_series", "folder_path": str(tmp_path),
                   "pattern": "sales_feed*.csv, list_of_all_deleted_orders*.csv"}})
    assert r.status_code == 201, r.text
    iid = r.json()["id"]
    assert world.client.post(f"/api/integrations/{iid}/test", headers=world.h).json()["message"] == "2 matching file(s)"
    integ = db.get(PosIntegration, iid)
    assert scan_folder(db, integ) == 2
    names = sorted(j.source_name for j in db.scalars(select(PosImportJob).where(PosImportJob.integration_id == iid)))
    assert names == ["list_of_all_deleted_orders (1).csv", "sales_feed_20261210_export_3.csv"]
    # downloading the same report again (new name, same content) imports nothing new
    (tmp_path / "list_of_all_deleted_orders (2).csv").write_text(DELETED)
    assert scan_folder(db, integ) == 0
    r = world.client.post("/api/integrations", headers=world.h, json={
        "name": "bad", "kind": "folder", "location_id": world.loc.id,
        "config": {"folder_path": str(tmp_path), "pattern": "../*.csv"}})
    assert r.status_code == 422


# The Insights look of the Sales Feed, as a scheduled "Sales Feed - Today Hourly" sends it (synthetic rows, same layout).
HOURLY_1 = ''',Sale Closed Time,Sale Closed Staff Name,Site Name,Name,Closed Register Name,Sale Number,Addon Name,Total Ex Tax,Total Tax,Total Inc Tax
1,2026-12-11 12:02:45,* STAFF *,Store One,,R1,SP-81 1211010229,,$17.09,$1.71,$18.80
2,2026-12-11 12:02:35,Admin ,Store One,Sam Sample,POS 3,8800000001 1211010235,Bite,$14.09,$1.41,$15.50
3,2026-12-11 11:59:02,Admin ,Store One,Uber Eats,POS 2,8800000002 1211005902,Deliverect,$27.56,$2.75,$30.31
4,2026-12-11 11:58:51,* STAFF *,Store One,,R1,Order-881 1211005832,,$136.36,$13.64,$150.00
'''
HOURLY_2 = HOURLY_1.replace(",Total Inc Tax\n", ",Total Inc Tax\n0,2026-12-11 13:10:00,* STAFF *,Store One,,R1,"
                            "Order-881 1211005832,,-$136.36,-$13.64,-$150.00\n"
                            "5,2026-12-11 13:05:00,* STAFF *,Store One,Jo Example,R1,Order-882 1211020400,,$0.00,$0.00,$0.00\n")


def test_insights_hourly_sales_feed(world, db, tmp_path):
    _integration(world)
    up, job = _run(world, HOURLY_1)
    assert up["preview"]["report"] == "sales_insights" and job["rows_inserted"] == 4, job
    assert "Sam Sample" not in str(up["preview"])
    txs = {t.external_id: t for t in db.scalars(select(Transaction).where(Transaction.organisation_id == world.org.id))}
    assert set(txs) == {"SP-81 1211010229", "8800000001 1211010235", "8800000002 1211005902", "Order-881 1211005832"}
    t = txs["SP-81 1211010229"]
    assert (t.gross_cents, t.net_cents, t.gst_cents, t.status) == (1880, 1709, 171, "completed")
    assert t.completed_at == datetime(2026, 12, 11, 1, 2, 45, tzinfo=timezone.utc)  # 12:02 AEDT
    assert t.register_id == world.reg.id and t.operator_ref is None and t.order_id == "SP-81 1211010229"
    assert txs["8800000001 1211010235"].operator_ref == "Admin"
    # the overview says payment methods and discounts aren't in these reports, instead of showing $0
    ov = world.client.get("/api/dashboard/overview?date_from=2026-12-11&date_to=2026-12-11", headers=world.h).json()
    assert ov["pos_data"] == {"payment_methods": False, "discounts": False}
    # the next hour's file repeats the day so far: only the new rows are imported
    _, again = _run(world, HOURLY_2)
    assert again["rows_duplicate"] == 4 and again["rows_inserted"] == 2, again
    db.expire_all()
    big = db.scalar(select(Transaction).where(Transaction.external_id == "Order-881 1211005832"))
    assert big.status == "refunded" and big.refund_cents == 15000
    assert db.scalar(select(Transaction).where(Transaction.external_id == "Order-882 1211020400")).gross_cents == 0
    raws = " ".join(str(r.payload) for r in db.scalars(select(RawPosRecord).where(
        RawPosRecord.integration_id == world.integration_id)))
    assert "Sam Sample" not in raws and "Jo Example" not in raws and "Uber Eats" in raws and "Deliverect" in raws
    # a downloaded copy is found by the default Lightspeed pattern whatever the letter case
    from app.models import PosIntegration
    from app.services.sync import scan_folder
    (tmp_path / "Sales_Feed_-_Today_Hourly_2026-12-11T1308.csv").write_text(HOURLY_2)
    r = world.client.post("/api/integrations", headers=world.h, json={
        "name": "LS hourly", "kind": "folder", "location_id": world.loc.id,
        "config": {"preset": "lightspeed_o_series", "folder_path": str(tmp_path),
                   "pattern": "sales_feed*.csv, list_of_all_deleted_orders*.csv"}})
    assert r.status_code == 201, r.text
    assert scan_folder(db, db.get(PosIntegration, r.json()["id"])) == 1


def test_failed_file_is_retried_and_unrecognised_files_are_not_kept(world, db, tmp_path):
    """A file that failed (e.g. before an update could read it) is imported on the next check, on the same job, and
    its old copy is replaced by one without customer names. A file that still can't be read is never stored."""
    import hashlib
    from pathlib import Path
    from app.models import PosIntegration
    from app.services.sync import scan_folder
    drop = tmp_path / "drop"
    drop.mkdir()
    r = world.client.post("/api/integrations", headers=world.h, json={
        "name": "LS retry", "kind": "folder", "location_id": world.loc.id,
        "config": {"preset": "lightspeed_o_series", "folder_path": str(drop), "pattern": "sales_feed*.csv"}})
    iid = r.json()["id"]
    integ = db.get(PosIntegration, iid)
    hourly = HOURLY_1.replace("SP-81 ", "SP-91 ").replace("Order-881 ", "Order-891 ").replace("88000000", "88100000")
    # what an older version left behind: a failed job and a full copy of the file
    old_copy = tmp_path / "old_copy.csv"
    old_copy.write_text(hourly)
    sha = hashlib.sha256(hourly.encode()).hexdigest()
    old = PosImportJob(organisation_id=world.org.id, integration_id=iid, status="failed", source_name="email: x.csv",
                       source_path=str(old_copy), file_sha256=sha, errors=[{"line": None, "error": "columns not recognised"}])
    db.add(old)
    db.commit()
    (drop / "Sales_Feed_-_Today_Hourly_2026-12-11T1218.csv").write_text(hourly)
    assert scan_folder(db, integ) == 1
    jobs = db.scalars(select(PosImportJob).where(PosImportJob.integration_id == iid)).all()
    assert len(jobs) == 1 and jobs[0].id == old.id
    db.refresh(jobs[0])
    assert jobs[0].status == "completed" and jobs[0].rows_inserted == 4, jobs[0].errors
    assert "Sam Sample" not in Path(jobs[0].source_path).read_text()
    assert scan_folder(db, integ) == 0  # imported files are not read again
    # a file the preset doesn't recognise: one failed job, no copy, the same job on every later check
    (drop / "sales_feed_other.csv").write_text("Customer,Phone\nSam Sample,0400000000\n")
    scan_folder(db, integ)
    scan_folder(db, integ)
    bad = db.scalars(select(PosImportJob).where(PosImportJob.integration_id == iid,
                                                PosImportJob.status == "failed")).all()
    assert len(bad) == 1 and bad[0].source_path is None and "columns not recognised" in bad[0].errors[0]["error"]
    from app.core.config import get_settings
    stored = " ".join(p.read_text() for p in (Path(get_settings().data_dir) / "imports").rglob("*.csv"))
    assert "0400000000" not in stored


def test_overview_shows_payments_and_discounts_when_the_pos_has_them(world, db):
    _integration(world)
    at = datetime(2026, 12, 12, 2, 0, tzinfo=timezone.utc)
    db.add(Transaction(organisation_id=world.org.id, location_id=world.loc.id, integration_id=world.integration_id,
                       external_id="pay-1", status="completed", payment_method="card", gross_cents=1000,
                       discount_cents=200, refund_cents=0, first_event_at=at, completed_at=at))
    db.commit()
    ov = world.client.get("/api/dashboard/overview?date_from=2026-12-12&date_to=2026-12-12", headers=world.h).json()
    assert ov["pos_data"] == {"payment_methods": True, "discounts": True}


def test_payment_column_when_the_report_has_one():
    from app.pos.lightspeed import SALES_FEED, LightspeedConfig, LightspeedParser
    p = LightspeedParser(LightspeedConfig())
    base = {"SaleID": "1", "SaleNo": "Order-1 1203010000", "SaleDate": "2026-12-03 12:00:00", "SiteName": "S",
            "TerminalName": "POS 1", "Operator": "* STAFF *", "LinkedSaleID": "", "Net Amount": "9.09",
            "Tax Amount": "0.91", "Total": "10.00"}
    got = [p.parse(SALES_FEED, {**base, "PaymentMethod": v}, 2, None)[0].payment_method
           for v in ("CASH", "TYRO", "App", "CASH, TYRO", "")]
    assert got == ["cash", "card", "other", "mixed", None]
    assert p.parse(SALES_FEED, base, 2, None)[0].payment_method is None  # the usual export has no payment column
