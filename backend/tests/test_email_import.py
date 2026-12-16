"""Email inbox POS source: scheduled report attachments read from a mailbox over IMAP (TLS, read-only).

Runs against a real IMAP server (pymap, MIT licence, in-memory backend) with a self-signed certificate that the
client verifies. Needs `pymap` on PATH or SV_TEST_PYMAP_BIN, and `openssl`; skipped otherwise.
"""
import imaplib
import io
import os
import shutil
import socket
import ssl
import subprocess
import time
import zipfile
from email.message import EmailMessage
from pathlib import Path

import pytest
from sqlalchemy import select

from app.models import AuditLog, PosImportJob, PosIntegration, Transaction
from tests.test_lightspeed import DELETED as _DELETED, SALES as _SALES

PYMAP = os.environ.get("SV_TEST_PYMAP_BIN") or shutil.which("pymap")
USER, PASSWORD = "reports@example.test", "app-pass-0123"
# own order numbers, so lookups by number in test_lightspeed.py never find these rows
SALES = _SALES.replace("90000000", "91000000")
DELETED = _DELETED.replace("Order-99 ", "Order-77 ").replace("SP-44 ", "SP-77 ").replace("Order-120 ", "Order-177 ")
pytestmark = pytest.mark.skipif(not PYMAP or not shutil.which("openssl"), reason="pymap and openssl needed")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def imap(tmp_path_factory):
    d = tmp_path_factory.mktemp("imap")
    cert, key = d / "cert.pem", d / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=localhost",
                    "-addext", "subjectAltName=DNS:localhost", "-keyout", str(key), "-out", str(cert)],
                   check=True, capture_output=True)
    port = _free_port()
    proc = subprocess.Popen([PYMAP, "--host", "127.0.0.1", "--port", str(port), "--cert", str(cert), "--key", str(key),
                             "dict", "--demo-user", USER, "--demo-password", PASSWORD],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    old = os.environ.get("SSL_CERT_FILE")
    os.environ["SSL_CERT_FILE"] = str(cert)  # the client verifies the server certificate against this CA
    yield {"port": port, "cert": cert}
    if old is None:
        os.environ.pop("SSL_CERT_FILE", None)
    else:
        os.environ["SSL_CERT_FILE"] = old
    proc.terminate()
    proc.wait(timeout=5)


def _client(imap):
    ctx = ssl.create_default_context(cafile=str(imap["cert"]))
    m = imaplib.IMAP4(host="localhost", port=imap["port"])
    m.starttls(ssl_context=ctx)
    m.login(USER, PASSWORD)
    return m


def _deliver(imap, *, sender: str, attachments: list[tuple[str, bytes, str]], subject="Scheduled report"):
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = sender, USER, subject
    msg.set_content("Your scheduled report is attached.")
    for name, data, ctype in attachments:
        main, sub = ctype.split("/")
        msg.add_attachment(data, maintype=main, subtype=sub, filename=name)
    m = _client(imap)
    m.append("INBOX", None, imaplib.Time2Internaldate(time.time()), msg.as_bytes())
    m.logout()


def _create(world, imap, **cfg):
    r = world.client.post("/api/integrations", headers=world.h, json={
        "name": "Lightspeed email", "kind": "email", "location_id": world.loc.id,
        "config": {"preset": "lightspeed_o_series", "imap_host": "localhost", "imap_port": imap["port"],
                   "imap_security": "starttls", "imap_username": USER, **cfg}})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_email_source_imports_report_attachments_read_only(world, db, imap):
    iid = _create(world, imap, from_filter="lightspeed.example")
    c = world.client
    # no password yet
    r = c.post(f"/api/integrations/{iid}/test", headers=world.h)
    assert r.json() == {"ok": False, "message": "set the mailbox password first"}
    # wrong password: a clear reason, nothing about the credentials
    c.post(f"/api/integrations/{iid}/secret", headers=world.h, json={"secret": "wrong-pass"})
    r = c.post(f"/api/integrations/{iid}/test", headers=world.h)
    assert r.json()["ok"] is False and "rejected the username or password" in r.json()["message"]
    r = c.post(f"/api/integrations/{iid}/secret", headers=world.h, json={"secret": PASSWORD})
    assert r.status_code == 200 and PASSWORD not in r.text
    r = c.post(f"/api/integrations/{iid}/test", headers=world.h)
    assert r.json()["ok"] is True and "message(s) in INBOX" in r.json()["message"], r.json()

    # Sales Feed as a CSV attachment, Deleted Orders zipped; a mail from someone else and a non-CSV are ignored
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("list_of_all_deleted_orders.csv", DELETED)
    _deliver(imap, sender="Lightspeed <noreply@lightspeed.example>",
             attachments=[("sales_feed.csv", SALES.encode(), "text/csv"), ("logo.png", b"\x89PNG", "image/png")])
    _deliver(imap, sender="Lightspeed <noreply@lightspeed.example>",
             attachments=[("deleted_orders.zip", buf.getvalue(), "application/zip")])
    _deliver(imap, sender="Someone <someone@else.example>",
             attachments=[("other.csv", b"a,b\n1,2\n", "text/csv")])

    r = c.post(f"/api/integrations/{iid}/sync", headers=world.h)
    assert r.status_code == 200 and r.json() == {"files_imported": 2}, r.text
    jobs = list(db.scalars(select(PosImportJob).where(PosImportJob.integration_id == iid).order_by(PosImportJob.id)))
    assert [j.source_name for j in jobs] == ["email: sales_feed.csv", "email: list_of_all_deleted_orders.csv"]
    assert all(j.status == "completed" for j in jobs), [(j.status, j.errors) for j in jobs]
    assert all("Alex Example" not in Path(j.source_path).read_text() for j in jobs)  # customer names removed
    assert db.scalar(select(Transaction).where(Transaction.organisation_id == world.org.id,
                                                Transaction.external_id == "deleted:Order-77 1210061718"))
    # read-only: nothing was marked read, moved or deleted
    m = _client(imap)
    m.select("INBOX", readonly=True)
    assert m.search(None, "UNSEEN")[1][0].split() == m.search(None, "ALL")[1][0].split()
    m.logout()
    # the next scan finds nothing new; last sync is recorded
    assert c.post(f"/api/integrations/{iid}/sync", headers=world.h).json() == {"files_imported": 0}
    db.expire_all()
    assert db.get(PosIntegration, iid).last_sync_at is not None
    # the password is never returned or audited
    listed = c.get("/api/integrations", headers=world.h).text
    assert PASSWORD not in listed and '"has_secret":true' in listed.replace(" ", "")
    assert all(PASSWORD not in str(a.details) for a in db.scalars(select(AuditLog)))


def test_mailbox_problem_is_reported_once(world, db, imap):
    from app.services.sync import scan_all_folders
    iid = _create(world, imap)
    world.client.post(f"/api/integrations/{iid}/secret", headers=world.h, json={"secret": "wrong-pass"})
    r = world.client.post(f"/api/integrations/{iid}/sync", headers=world.h)
    assert r.status_code == 502 and "rejected the username or password" in r.json()["detail"]
    scan_all_folders(db)  # the scheduled scan keeps failing quietly: one failed "mailbox check" job in total
    scan_all_folders(db)
    jobs = list(db.scalars(select(PosImportJob).where(PosImportJob.integration_id == iid)))
    assert [(j.source_name, j.status) for j in jobs] == [("mailbox check", "failed")]
    assert "rejected the username or password" in jobs[0].errors[0]["error"]


def test_untrusted_certificate_is_refused(world, imap):
    iid = _create(world, imap)
    world.client.post(f"/api/integrations/{iid}/secret", headers=world.h, json={"secret": PASSWORD})
    saved = os.environ.pop("SSL_CERT_FILE")
    try:
        r = world.client.post(f"/api/integrations/{iid}/test", headers=world.h)
    finally:
        os.environ["SSL_CERT_FILE"] = saved
    assert r.json() == {"ok": False, "message": "the mail server's certificate could not be verified"}


def test_email_source_validation(world):
    base = {"name": "Mail", "kind": "email", "location_id": world.loc.id}
    r = world.client.post("/api/integrations", headers=world.h, json={**base, "config": {"imap_host": "imap.example"}})
    assert r.status_code == 422 and "username" in r.text
    r = world.client.post("/api/integrations", headers=world.h, json={
        **base, "config": {"imap_host": "imap.example", "imap_username": "a@b.c", "imap_security": "none"}})
    assert r.status_code == 422
    r = world.client.post("/api/integrations", headers=world.h, json={
        **base, "config": {"imap_host": "imap.example", "imap_username": "a@b.c", "password": "x"}})
    assert r.status_code == 422 and "secret endpoint" in r.text
