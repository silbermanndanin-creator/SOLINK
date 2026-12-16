"""POS adapter interface and vendor-independent adapter implementations.

No vendor API is assumed. REST and database adapters are *generic* and only run against endpoints /
queries that an administrator has configured from the vendor's official documentation.
"""
import csv
import fnmatch
import hashlib
import io
import json
import logging
from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from app.core.security import decrypt_secret
from app.models import PosIntegration

log = logging.getLogger(__name__)
MAX_CSV_BYTES = 50 * 1024 * 1024


@dataclass
class SourceRow:
    line: int
    data: dict


@dataclass
class ConnectionTest:
    ok: bool
    message: str


class PosAdapter(ABC):
    """Standard interface every POS source implements."""

    kind: str = "abstract"

    def __init__(self, integration: PosIntegration):
        self.integration = integration
        self.config = integration.config or {}

    def authenticate(self) -> None:  # noqa: B027  (optional hook)
        """Establish credentials/session with the source if needed."""

    @abstractmethod
    def test_connection(self) -> ConnectionTest: ...

    @abstractmethod
    def fetch_rows(self, *, since: datetime | None = None) -> Iterator[SourceRow]:
        """Yield raw source rows. `since` enables incremental synchronisation where supported."""

    def historical_import(self) -> Iterator[SourceRow]:
        return self.fetch_rows(since=None)

    def incremental_sync(self) -> Iterator[SourceRow]:
        return self.fetch_rows(since=self.integration.last_sync_at)


def read_csv_bytes(content: bytes) -> tuple[list[str], list[SourceRow]]:
    if len(content) > MAX_CSV_BYTES:
        raise ValueError("CSV file too large (50 MB limit)")
    text = content.decode("utf-8-sig", errors="strict") if content else ""
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|") if sample else csv.excel
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    headers = [h.strip() for h in (reader.fieldnames or [])]
    reader.fieldnames = headers
    rows = []
    for i, r in enumerate(reader, start=2):  # line 1 is the header
        rows.append(SourceRow(i, {k: (v if v is not None else "") for k, v in r.items() if k is not None}))
    return headers, rows


class CsvFileAdapter(PosAdapter):
    kind = "csv"

    def __init__(self, integration: PosIntegration, path: Path | None = None):
        super().__init__(integration)
        self.path = path

    def test_connection(self) -> ConnectionTest:
        return ConnectionTest(True, "CSV uploads need no connection")

    def fetch_rows(self, *, since=None):
        assert self.path is not None
        _, rows = read_csv_bytes(Path(self.path).read_bytes())
        yield from rows


class FolderAdapter(PosAdapter):
    """Scheduled import of CSV exports dropped into a folder (read-only; files are never modified)."""
    kind = "folder"

    def folder(self) -> Path:
        return Path(self.config.get("folder_path", ""))

    def patterns(self) -> list[str]:
        """File name patterns, comma-separated (e.g. "sales_feed*.csv, list_of_all_deleted_orders*.csv"), so a shared
        folder such as Downloads can be watched without touching other files. Names only: no sub-folders."""
        return [x.strip() for x in str(self.config.get("pattern") or "*.csv").split(",") if x.strip()] or ["*.csv"]

    def _matches(self) -> list[Path]:
        # Case-insensitive, so "sales_feed*.csv" also finds "Sales_Feed_-_Today_Hourly_….csv" (as on Windows).
        pats = [p.lower() for p in self.patterns()]
        folder = self.folder()
        if not folder.is_dir():
            return []
        return sorted((f for f in folder.iterdir() if any(fnmatch.fnmatchcase(f.name.lower(), p) for p in pats)
                       and f.is_file()), key=lambda f: f.name)

    def test_connection(self) -> ConnectionTest:
        p = self.folder()
        if not str(p) or not p.is_dir():
            return ConnectionTest(False, f"folder not found: {p}")
        return ConnectionTest(True, f"{len(self._matches())} matching file(s)")

    def candidate_files(self) -> list[tuple[Path, str]]:
        out = []
        for f in self._matches():
            if f.stat().st_size > MAX_CSV_BYTES:
                log.warning("skipping %s: larger than 50 MB", f.name)
                continue
            out.append((f, hashlib.sha256(f.read_bytes()).hexdigest()))
        return out

    def fetch_rows(self, *, since=None):
        raise NotImplementedError("folder imports run per file via CsvFileAdapter")


class EmailInboxAdapter(PosAdapter):
    """Scheduled import of CSV report attachments from a dedicated mailbox, read over IMAP (TLS, read-only).

    Built for POS back offices that can only email scheduled reports (e.g. Lightspeed Insights). StoreVision only
    connects out to the mail server; the mailbox is opened read-only (EXAMINE, BODY.PEEK), so messages are never
    marked read, moved or deleted. config: {"imap_host", "imap_port": 993, "imap_security": "ssl"|"starttls",
    "imap_username", "mailbox": "INBOX", "from_filter": "lightspeedhq.com" (optional), "lookback_days": 3};
    the mailbox password (an app password) is stored encrypted in secret_enc.
    """
    kind = "email"
    MAX_MESSAGES = 200

    def _connect(self):
        import imaplib
        import ssl
        host = self.config.get("imap_host", "")
        if not host or not self.config.get("imap_username"):
            raise ValueError("mail server and username must be configured")
        port = int(self.config.get("imap_port") or 993)
        ctx = ssl.create_default_context()  # certificates are verified
        if self.config.get("imap_security", "ssl") == "starttls":
            m = imaplib.IMAP4(host, port, timeout=30)
            m.starttls(ssl_context=ctx)
        else:
            m = imaplib.IMAP4_SSL(host, port, ssl_context=ctx, timeout=30)
        try:
            m.login(self.config["imap_username"], decrypt_secret(self.integration.secret_enc) or "")
        except imaplib.IMAP4.error as exc:
            m.shutdown()
            raise PermissionError("the mail server rejected the username or password") from exc
        typ, data = m.select(self._mailbox(), readonly=True)
        if typ != "OK":
            m.logout()
            raise ValueError(f"mailbox {self.config.get('mailbox', 'INBOX')!r} not found")
        return m, int((data or [b"0"])[0] or 0)

    def _mailbox(self) -> str:
        name = self.config.get("mailbox") or "INBOX"
        return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'

    def test_connection(self) -> ConnectionTest:
        if not self.integration.secret_enc:
            return ConnectionTest(False, "set the mailbox password first")
        try:
            m, count = self._connect()
            m.logout()
            return ConnectionTest(True, f"connected; {count} message(s) in {self.config.get('mailbox') or 'INBOX'}")
        except Exception as exc:  # noqa: BLE001
            return ConnectionTest(False, _mail_error(exc))

    def attachments(self) -> Iterator[tuple[str, bytes]]:
        """CSV attachments (also inside .zip attachments) of recent messages, oldest first."""
        import email
        import email.policy
        from datetime import timedelta

        from app.core.timeutil import utcnow
        since = (utcnow() - timedelta(days=int(self.config.get("lookback_days") or 3))).strftime("%d-%b-%Y")
        m, _ = self._connect()
        try:
            criteria = ["SINCE", since]
            sender = (self.config.get("from_filter") or "").strip()
            if sender:
                criteria += ["FROM", '"' + sender.replace('"', "") + '"']
            typ, data = m.uid("SEARCH", None, *criteria)
            uids = (data[0] or b"").split()[-self.MAX_MESSAGES:] if typ == "OK" else []
            for uid in uids:
                typ, sz = m.uid("FETCH", uid, "(RFC822.SIZE)")
                size = _imap_size(sz)
                if size is None or size > MAX_CSV_BYTES * 2:
                    log.warning("skipping mail uid %s: size %s", uid.decode(), size)
                    continue
                typ, msg_data = m.uid("FETCH", uid, "(BODY.PEEK[])")
                raw = next((p[1] for p in msg_data or [] if isinstance(p, tuple)), None)
                if typ != "OK" or raw is None:
                    continue
                msg = email.message_from_bytes(raw, policy=email.policy.default)
                for part in msg.iter_attachments():
                    yield from _csv_payloads(part.get_filename() or "", part.get_payload(decode=True) or b"")
        finally:
            try:
                m.logout()
            except Exception:  # noqa: BLE001
                pass

    def fetch_rows(self, *, since=None):
        raise NotImplementedError("mailbox imports run per attachment via CsvFileAdapter")


def _imap_size(data) -> int | None:
    import re
    for item in data or []:
        raw = item[0] if isinstance(item, tuple) else item
        mm = re.search(rb"RFC822\.SIZE (\d+)", raw or b"")
        if mm:
            return int(mm.group(1))
    return None


def _csv_payloads(name: str, payload: bytes) -> Iterator[tuple[str, bytes]]:
    import zipfile
    low = name.lower()
    if low.endswith(".csv") and len(payload) <= MAX_CSV_BYTES:
        yield Path(name).name, payload
    elif low.endswith(".zip"):
        try:
            with zipfile.ZipFile(io.BytesIO(payload)) as z:
                for info in z.infolist():
                    if info.filename.lower().endswith(".csv") and not info.is_dir() and info.file_size <= MAX_CSV_BYTES:
                        yield Path(info.filename).name, z.read(info)
        except zipfile.BadZipFile:
            log.warning("skipping unreadable zip attachment %s", name)


def _mail_error(exc: Exception) -> str:
    """A short reason for the UI; never includes credentials."""
    import socket
    import ssl
    if isinstance(exc, ssl.SSLCertVerificationError):  # also a ValueError: check first
        return "the mail server's certificate could not be verified"
    if isinstance(exc, PermissionError | ValueError):
        return str(exc)
    if isinstance(exc, socket.gaierror):
        return "mail server not found (check the server name)"
    if isinstance(exc, TimeoutError | ConnectionError | OSError):
        return f"could not connect to the mail server ({type(exc).__name__})"
    return f"mail error ({type(exc).__name__})"


class WebhookAdapter(PosAdapter):
    """Push-based: records arrive at /api/webhooks/pos/{id} signed with HMAC-SHA256."""
    kind = "webhook"

    def test_connection(self) -> ConnectionTest:
        return ConnectionTest(bool(self.integration.secret_enc), "webhook secret configured" if self.integration.secret_enc
                              else "no webhook secret configured")

    def fetch_rows(self, *, since=None):
        return iter(())


class RestApiAdapter(PosAdapter):
    """Generic paginated JSON REST client configured from the vendor's documented API.

    config: {"base_url", "path", "records_path": "data.items", "since_param": "updated_since",
             "cursor_param": "cursor", "next_cursor_path": "meta.next", "auth_header": "Authorization",
             "auth_prefix": "Bearer "}; credential stored encrypted in secret_enc.
    """
    kind = "rest"

    def _client(self):
        import httpx
        headers = {"Accept": "application/json"}
        secret = decrypt_secret(self.integration.secret_enc)
        if secret:
            headers[self.config.get("auth_header", "Authorization")] = self.config.get("auth_prefix", "Bearer ") + secret
        return httpx.Client(base_url=self.config["base_url"], headers=headers, timeout=30)

    def test_connection(self) -> ConnectionTest:
        if not self.config.get("base_url") or not self.config.get("path"):
            return ConnectionTest(False, "base_url and path must be configured from the vendor's API documentation")
        try:
            with self._client() as c:
                r = c.get(self.config["path"], params={"limit": 1})
            return ConnectionTest(r.status_code < 400, f"HTTP {r.status_code}")
        except Exception as exc:  # noqa: BLE001
            return ConnectionTest(False, f"connection failed: {type(exc).__name__}")

    @staticmethod
    def _dig(obj, path: str):
        for part in [p for p in (path or "").split(".") if p]:
            obj = obj.get(part) if isinstance(obj, dict) else None
        return obj

    def fetch_rows(self, *, since=None):
        params = {}
        if since and self.config.get("since_param"):
            params[self.config["since_param"]] = since.isoformat()
        line = 0
        with self._client() as c:
            for _page in range(int(self.config.get("max_pages", 1000))):
                r = c.get(self.config["path"], params=params)
                r.raise_for_status()
                body = r.json()
                records = self._dig(body, self.config.get("records_path", "")) if self.config.get("records_path") else body
                for rec in records or []:
                    line += 1
                    yield SourceRow(line, {k: v if isinstance(v, (str, int)) or v is None else json.dumps(v)
                                           for k, v in rec.items()})
                nxt = self._dig(body, self.config.get("next_cursor_path", ""))
                if not nxt or not self.config.get("cursor_param"):
                    break
                params[self.config["cursor_param"]] = nxt


class ReadOnlyDatabaseAdapter(PosAdapter):
    """Authorised read-only SQL access. Only a single SELECT is allowed and it runs in a READ ONLY
    transaction. The connection URL is stored encrypted. config: {"query": "SELECT ... WHERE updated > :since"}"""
    kind = "database"
    FORBIDDEN = ("insert", "update", "delete", "drop", "alter", "create", "truncate", "grant", "revoke", "merge", "call", "copy")

    def _validate_query(self) -> str:
        q = (self.config.get("query") or "").strip().rstrip(";")
        low = q.lower()
        if not low.startswith(("select", "with")) or ";" in q or any(f" {w} " in f" {low} " for w in self.FORBIDDEN):
            raise ValueError("only a single read-only SELECT statement is permitted")
        return q

    def _engine(self):
        from sqlalchemy import create_engine
        url = decrypt_secret(self.integration.secret_enc)
        if not url:
            raise ValueError("database connection URL not configured")
        return create_engine(url, pool_pre_ping=True)

    def test_connection(self) -> ConnectionTest:
        from sqlalchemy import text
        try:
            self._validate_query()
            with self._engine().connect() as conn:
                conn.execute(text("SELECT 1"))
            return ConnectionTest(True, "connected (read-only)")
        except Exception as exc:  # noqa: BLE001
            return ConnectionTest(False, f"{type(exc).__name__}: {str(exc)[:120]}")

    def fetch_rows(self, *, since=None):
        from sqlalchemy import text
        q = self._validate_query()
        eng = self._engine()
        with eng.connect() as conn:
            if eng.dialect.name == "postgresql":
                conn.execute(text("SET TRANSACTION READ ONLY"))
            params = {"since": since} if ":since" in q else {}
            for i, row in enumerate(conn.execute(text(q), params).mappings(), start=1):
                yield SourceRow(i, {k: (None if v is None else str(v)) for k, v in row.items()})


ADAPTERS = {"csv": CsvFileAdapter, "folder": FolderAdapter, "email": EmailInboxAdapter, "webhook": WebhookAdapter, "rest": RestApiAdapter,
            "database": ReadOnlyDatabaseAdapter}


def adapter_for(integration: PosIntegration) -> PosAdapter:
    cls = ADAPTERS.get(integration.kind)
    if cls is None:
        raise ValueError(f"no adapter for kind {integration.kind!r}")
    return cls(integration)
