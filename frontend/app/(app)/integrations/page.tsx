"use client";
import { useState } from "react";
import { AlertTriangle, CheckCircle2, Plus, Upload } from "lucide-react";
import { PageHeader } from "@/components/app-shell";
import { useSession } from "@/components/session";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Field, Input, Select } from "@/components/ui/input";
import { EmptyState, ErrorState, Loading } from "@/components/ui/states";
import { Table, TBody, TD, TH, THead, TR } from "@/components/ui/table";
import { api } from "@/lib/api";
import { dateTime, label } from "@/lib/format";
import { useApi } from "@/lib/hooks";

const EVENT_TYPES = ["completed", "created", "item_added", "item_voided", "voided", "deleted", "refunded", "discount_applied", "modified", "drawer_open", "no_sale"];

export default function Integrations() {
  const { can, tz } = useSession();
  const integ = useApi<any[]>("/api/integrations");
  const jobs = useApi<any[]>("/api/imports");
  const meta = useApi<any>("/api/pos/meta");
  const [creating, setCreating] = useState(false);
  const [wizard, setWizard] = useState<any | null>(null);
  const [secret, setSecret] = useState<{ id: number; value: string } | null>(null);
  const [mailPw, setMailPw] = useState<any | null>(null);
  const genSecret = async (id: number) => {
    if (!window.confirm("Generate a new webhook secret? The previous secret will stop working.")) return;
    const r = await api<any>(`/api/integrations/${id}/secret`, { json: { generate: true } });
    setSecret({ id, value: r.secret });
  };
  const test = async (id: number) => {
    const r = await api<any>(`/api/integrations/${id}/test`, { method: "POST" });
    window.alert(`${r.ok ? "OK" : "Failed"}: ${r.message}`);
  };
  return (
    <div>
      <PageHeader title="Integrations" description="Connect POS data sources. StoreVision never writes to your POS."
        actions={can("integrations.manage") && <Button size="sm" onClick={() => setCreating(true)}><Plus />Add POS source</Button>} />
      {wizard ? <CsvWizard integration={wizard} meta={meta.data} onDone={() => { setWizard(null); jobs.reload(); integ.reload(); }} /> : <>
        <div className="mb-4 grid gap-4 lg:grid-cols-2">
          {integ.error ? <ErrorState error={integ.error} /> : !integ.data ? <Loading /> : integ.data.length === 0 ?
            <Card className="lg:col-span-2"><EmptyState title="No POS sources yet">Add a CSV, scheduled folder, webhook, REST or read-only database source. No vendor API is assumed — configure from your POS vendor&apos;s official documentation.</EmptyState></Card> :
            integ.data.map((i) => (
              <Card key={i.id}><CardHeader><CardTitle className="flex items-center gap-2">{i.name}<Badge variant="secondary">{i.kind.toUpperCase()}</Badge>{i.config?.preset === "lightspeed_o_series" && <Badge variant="outline">Lightspeed O-Series</Badge>}
                {i.is_demo && <Badge variant="demo">Demo</Badge>}{!i.enabled && <Badge variant="outline">Disabled</Badge>}</CardTitle>
                <CardDescription>{i.export_mode === "event_stream" ? "Lifecycle event stream" : "Final transactions only"} · last sync {dateTime(i.last_sync_at, tz, false)}</CardDescription></CardHeader>
                <CardContent className="space-y-3">
                  {i.warning && <div className="flex gap-2 rounded-md bg-warning/10 p-2 text-xs text-warning"><AlertTriangle className="size-4 shrink-0" />{i.warning}</div>}
                  <div className="flex flex-wrap gap-1">{i.capabilities.map((c: string) => <Badge key={c} variant="outline">{meta.data?.capabilities[c] ?? c}</Badge>)}</div>
                  {i.kind === "webhook" && <div className="text-xs text-muted-foreground">POST <code className="rounded bg-muted px-1">/api/webhooks/pos/{i.id}</code> with header
                    <code className="mx-1 rounded bg-muted px-1">X-StoreVision-Signature: t=&lt;unix&gt;,v1=&lt;hex HMAC-SHA256(secret, t + &quot;.&quot; + body)&gt;</code>
                    {secret && secret.id === i.id && <div className="mt-2 rounded border border-warning bg-warning/10 p-2 text-foreground">New secret (shown once): <code className="break-all">{secret.value}</code></div>}</div>}
                  <div className="flex flex-wrap gap-2">
                    {i.kind === "folder" && <div className="w-full text-xs text-muted-foreground">Checks <code>{i.config?.folder_path}</code> every 5 minutes for <b>{i.config?.pattern || "*.csv"}</b>. Files are only read, never changed or moved.</div>}
                    {i.kind === "email" && <div className="w-full text-xs text-muted-foreground">Checks <b>{i.config?.imap_username}</b> on {i.config?.imap_host} every 5 minutes{i.config?.from_filter ? <> for mail from <b>{i.config.from_filter}</b></> : null} and imports CSV attachments (also inside .zip). The mailbox is only read: nothing is marked read, moved or deleted.{!i.has_secret && <span className="text-warning"> Set the mailbox password to start.</span>}</div>}
                    {["csv", "folder", "email"].includes(i.kind) && can("pos.import") && <Button size="sm" onClick={() => setWizard(i)}><Upload />Import CSV</Button>}
                    {i.kind === "email" && can("integrations.manage") && <Button size="sm" variant="outline" onClick={() => setMailPw(i)}>{i.has_secret ? "Change mailbox password" : "Set mailbox password"}</Button>}
                    {i.kind === "webhook" && can("integrations.manage") && <Button size="sm" variant="outline" onClick={() => genSecret(i.id)}>{i.has_secret ? "Rotate secret" : "Generate secret"}</Button>}
                    {["folder", "email", "rest", "database"].includes(i.kind) && can("integrations.manage") && <>
                      <Button size="sm" variant="outline" onClick={() => test(i.id)}>Test connection</Button>
                      <Button size="sm" variant="outline" onClick={async () => {
                        try { await api(`/api/integrations/${i.id}/sync`, { method: "POST" }); }
                        catch (e: any) { window.alert(`Failed: ${e.message}`); }
                        jobs.reload(); integ.reload();
                      }}>{i.kind === "email" ? "Check now" : "Sync now"}</Button></>}
                  </div>
                </CardContent></Card>))}
        </div>
        <Card><CardHeader><CardTitle>Import history</CardTitle><CardDescription>Every import is audited. Re-importing the same records never duplicates them.</CardDescription></CardHeader>
          <CardContent className="p-0">{!jobs.data ? <Loading /> : jobs.data.length === 0 ? <EmptyState title="No imports yet" /> : (
            <Table><THead><TR><TH>Started</TH><TH>Source</TH><TH>Status</TH><TH className="text-right">Rows</TH><TH className="text-right">New</TH><TH className="text-right">Duplicates</TH><TH className="text-right">Failed</TH><TH className="text-right">Exceptions</TH></TR></THead>
              <TBody>{jobs.data.map((j) => <TR key={j.id}><TD className="text-xs">{dateTime(j.started_at ?? j.created_at, tz, false)}</TD><TD className="text-xs">{j.source_name}</TD>
                <TD><Badge variant={j.status === "completed" ? "success" : j.status === "failed" ? "high" : "medium"}>{label(j.status)}</Badge>
                  {j.status === "failed" && j.errors?.[0]?.error && <div className="mt-1 max-w-sm text-xs text-destructive">{j.errors[0].error}</div>}</TD>
                <TD className="text-right tabular">{j.rows_total}</TD><TD className="text-right tabular">{j.rows_inserted}</TD><TD className="text-right tabular">{j.rows_duplicate}</TD>
                <TD className="text-right tabular">{j.rows_failed}</TD><TD className="text-right tabular">{j.exceptions_created}</TD></TR>)}</TBody></Table>)}</CardContent></Card>
      </>}
      {mailPw && <MailboxPassword integration={mailPw} onClose={() => setMailPw(null)} onSaved={() => { setMailPw(null); integ.reload(); }} />}
      {creating && meta.data && <CreateIntegration meta={meta.data} onClose={() => setCreating(false)} onCreated={() => { setCreating(false); integ.reload(); }} />}
    </div>
  );
}

const LS_PATTERN = "sales_feed*.csv, list_of_all_deleted_orders*.csv";

function CreateIntegration({ meta, onClose, onCreated }: { meta: any; onClose: () => void; onCreated: () => void }) {
  const { me } = useSession();
  const [f, setF] = useState<any>({ preset: "", staff_names: false, name: "", kind: "csv", location_id: me.locations[0]?.id ?? "", export_mode: "final_only", capabilities: ["completed_transactions"], folder_path: "/pos-drop", pattern: "", base_url: "", path: "", query: "", imap_host: "imap.gmail.com", imap_port: "993", imap_security: "ssl", imap_username: "", from_filter: "", mailbox: "INBOX" });
  const [err, setErr] = useState<string | null>(null);
  const lifecycle = ["deletion_events", "void_events", "line_void_events", "modification_events"];
  const save = async () => {
    const config: any = f.preset ? { preset: f.preset } : {};
    if (f.kind === "folder") Object.assign(config, { folder_path: f.folder_path, pattern: f.pattern.trim() || (f.preset ? LS_PATTERN : "*.csv") });
    if (f.kind === "rest") Object.assign(config, { base_url: f.base_url, path: f.path });
    if (f.kind === "database") config.query = f.query;
    if (f.kind === "email") Object.assign(config, { imap_host: f.imap_host.trim(), imap_port: Number(f.imap_port) || 993, imap_security: f.imap_security,
      imap_username: f.imap_username.trim(), mailbox: f.mailbox.trim() || "INBOX", ...(f.from_filter.trim() ? { from_filter: f.from_filter.trim() } : {}) });
    try {
      await api("/api/integrations", { json: { name: f.name, kind: f.kind, location_id: f.location_id || null, export_mode: f.export_mode, capabilities: f.preset ? (f.staff_names ? ["operator_ids"] : []) : f.capabilities, config } });
      onCreated();
    } catch (e) { setErr(e instanceof Error ? e.message : String(e)); }
  };
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent title="Add POS source" description="Declare only the data your POS actually exports. Rules that need missing data stay disabled.">
        <div className="space-y-3">
          <Field label="Source format"><Select value={f.preset} onChange={(e) => setF({ ...f, preset: e.target.value, kind: e.target.value && !["csv", "folder", "email"].includes(f.kind) ? "csv" : f.kind })}>
            <option value="">Generic (map the columns yourself)</option>{(meta.presets ?? []).map((p: any) => <option key={p.key} value={p.key}>{p.label}</option>)}</Select></Field>
          <Field label="Name"><Input value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
          <div className="grid grid-cols-2 gap-3">
            <Field label="Type"><Select value={f.kind} onChange={(e) => setF({ ...f, kind: e.target.value })}>{meta.kinds.filter((k: string) => !f.preset || ["csv", "folder", "email"].includes(k)).map((k: string) => <option key={k} value={k}>{k === "csv" ? "csv (upload files)" : k === "folder" ? "folder (scheduled pick-up)" : k === "email" ? "email (scheduled reports to a mailbox)" : k}</option>)}</Select></Field>
            <Field label="Default location"><Select value={f.location_id} onChange={(e) => setF({ ...f, location_id: e.target.value })}>{me.locations.map((l) => <option key={l.id} value={l.id}>{l.name}</option>)}</Select></Field></div>
          {f.preset ? <div className="space-y-2 text-xs">
            <p className="text-muted-foreground">Upload or drop the <b>Sales Feed</b> and <b>Deleted Orders</b> CSV exports. Each file is recognised by its columns. The default location is used for Deleted Orders, which have no site column.</p>
            <p className="text-warning">{(meta.presets ?? []).find((p: any) => p.key === f.preset)?.warning}</p>
            <label className="flex items-start gap-1.5"><input type="checkbox" className="mt-0.5" checked={f.staff_names} onChange={(e) => setF({ ...f, staff_names: e.target.checked })} />
              The exports name individual staff (not &ldquo;* STAFF *&rdquo;), and their use is authorised. This enables staff-based rules, which treat the staff name as the operator ID.</label>
          </div> : <>
          <Field label="What does the POS export?"><Select value={f.export_mode} onChange={(e) => setF({ ...f, export_mode: e.target.value,
            capabilities: e.target.value === "final_only" ? f.capabilities.filter((c: string) => !lifecycle.includes(c)) : f.capabilities })}>
            <option value="final_only">Only final completed transactions</option><option value="event_stream">Lifecycle events (deletions, voids, edits)</option></Select></Field>
          {f.export_mode === "final_only" && <p className="text-xs text-warning">{meta.final_only_warning}</p>}
          </>}
          {f.kind === "folder" && <div className="space-y-3 rounded-md border p-3">
            <p className="text-xs text-muted-foreground">Checked every 5 minutes; files are only read, never changed or moved. In Docker the folder set as <code>SV_IMPORT_FOLDER</code> in <code>.env</code> (for example your Downloads folder) appears as <code>/pos-drop</code>. Only files matching the names below are imported, so other files in the folder are never touched.</p>
            <div className="grid grid-cols-2 gap-3">
              <Field label="Folder path on the server (read-only)"><Input value={f.folder_path} onChange={(e) => setF({ ...f, folder_path: e.target.value })} /></Field>
              <Field label="File names (comma-separated)"><Input placeholder={f.preset ? LS_PATTERN : "*.csv"} value={f.pattern} onChange={(e) => setF({ ...f, pattern: e.target.value })} /></Field></div>
          </div>}
          {f.kind === "rest" && <div className="grid grid-cols-2 gap-3"><Field label="Base URL"><Input value={f.base_url} onChange={(e) => setF({ ...f, base_url: e.target.value })} /></Field>
            <Field label="Records path"><Input value={f.path} onChange={(e) => setF({ ...f, path: e.target.value })} /></Field></div>}
          {f.kind === "email" && <div className="space-y-3 rounded-md border p-3">
            <p className="text-xs text-muted-foreground">Use a mailbox only for these reports. StoreVision connects out to it over IMAP (TLS) every 5 minutes and reads it without changing anything. You set its password after creating the source; for Gmail that is an <b>app password</b>.</p>
            <div className="grid grid-cols-3 gap-3">
              <div className="col-span-2"><Field label="Mail server (IMAP)"><Input value={f.imap_host} onChange={(e) => setF({ ...f, imap_host: e.target.value })} /></Field></div>
              <Field label="Port"><Input inputMode="numeric" value={f.imap_port} onChange={(e) => setF({ ...f, imap_port: e.target.value })} /></Field></div>
            <div className="grid grid-cols-2 gap-3">
              <Field label="Mailbox username (email address)"><Input autoComplete="off" value={f.imap_username} onChange={(e) => setF({ ...f, imap_username: e.target.value })} /></Field>
              <Field label="Security"><Select value={f.imap_security} onChange={(e) => setF({ ...f, imap_security: e.target.value, imap_port: e.target.value === "ssl" ? "993" : "143" })}>
                <option value="ssl">TLS (port 993)</option><option value="starttls">STARTTLS (port 143)</option></Select></Field></div>
            <div className="grid grid-cols-2 gap-3">
              <Field label="Only mail from (optional)"><Input placeholder="e.g. lightspeedhq.com" value={f.from_filter} onChange={(e) => setF({ ...f, from_filter: e.target.value })} /></Field>
              <Field label="Folder"><Input value={f.mailbox} onChange={(e) => setF({ ...f, mailbox: e.target.value })} /></Field></div>
          </div>}
          {f.kind === "database" && <Field label="Read-only SELECT query"><Input value={f.query} onChange={(e) => setF({ ...f, query: e.target.value })} /></Field>}
          {!f.preset && <fieldset><legend className="mb-1 text-xs font-medium text-muted-foreground">Data supplied</legend>
            <div className="grid grid-cols-2 gap-1">{Object.entries(meta.capabilities).map(([k, v]) => (
              <label key={k} className="flex items-center gap-1.5 text-xs"><input type="checkbox" disabled={f.export_mode === "final_only" && lifecycle.includes(k)}
                checked={f.capabilities.includes(k)} onChange={() => setF({ ...f, capabilities: f.capabilities.includes(k) ? f.capabilities.filter((c: string) => c !== k) : [...f.capabilities, k] })} />{v as string}</label>))}</div></fieldset>}
          {err && <p className="text-xs text-destructive">{err}</p>}
          <div className="flex justify-end"><Button onClick={save} disabled={f.name.length < 2 || (f.kind === "email" && (!f.imap_host.trim() || !f.imap_username.trim()))}>Create</Button></div>
        </div>
      </DialogContent>
    </Dialog>
  );
}

function MailboxPassword({ integration, onClose, onSaved }: { integration: any; onClose: () => void; onSaved: () => void }) {
  const [pw, setPw] = useState("");
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const save = async () => {
    setBusy(true); setMsg(null);
    try {
      await api(`/api/integrations/${integration.id}/secret`, { json: { secret: pw } });
      setPw("");
      const r = await api<any>(`/api/integrations/${integration.id}/test`, { method: "POST" });
      setMsg({ ok: r.ok, text: r.message });
      if (r.ok) setTimeout(onSaved, 1200);
    } catch (e: any) { setMsg({ ok: false, text: e.message }); }
    setBusy(false);
  };
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent title="Mailbox password" description={`For ${integration.config?.imap_username}. Stored encrypted and never shown again. For Gmail, create an app password (Google Account → Security → App passwords) and paste it here.`}>
        <div className="space-y-3">
          <Field label="Password or app password"><Input type="password" autoComplete="new-password" value={pw} onChange={(e) => setPw(e.target.value)} /></Field>
          {msg && <p className={`text-xs ${msg.ok ? "text-success" : "text-destructive"}`}>{msg.ok ? "Connected: " : "Not connected: "}{msg.text}</p>}
          <div className="flex justify-end"><Button onClick={save} disabled={!pw || busy}>{busy ? "Checking…" : "Save and test"}</Button></div>
        </div>
      </DialogContent>
    </Dialog>
  );
}

function CsvWizard({ integration, meta, onDone }: { integration: any; meta: any; onDone: () => void }) {
  const [step, setStep] = useState(1);
  const [upload, setUpload] = useState<any>(null);
  const saved = integration.config?.mapping ?? {};
  const [cols, setCols] = useState<Record<string, string>>({});
  const [opts, setOpts] = useState({ timezone: saved.timezone ?? "Australia/Sydney", datetime_format: saved.datetime_format ?? "", amount_unit: saved.amount_unit ?? "dollars", ambiguous: saved.ambiguous ?? "earlier" });
  const [values, setValues] = useState<Record<string, string>>(saved.event_values ?? {});
  const [check, setCheck] = useState<any>(null);
  const [result, setResult] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const mapping = () => ({ columns: Object.fromEntries(Object.entries(cols).filter(([, v]) => v)), ...opts, datetime_format: opts.datetime_format || null, event_values: values });

  const onFile = async (file: File) => {
    setBusy(true); setErr(null);
    const fd = new FormData(); fd.append("file", file);
    try {
      const r = await api<any>(`/api/integrations/${integration.id}/uploads`, { method: "POST", body: fd });
      setUpload(r); setCols(r.preview.suggested_mapping); setStep(2);
    } catch (e) { setErr(e instanceof Error ? e.message : String(e)); } finally { setBusy(false); }
  };
  const validate = async () => {
    setBusy(true); setErr(null);
    try { setCheck(await api(`/api/imports/${upload.job.id}/validate`, { json: { mapping: mapping() } })); setStep(3); }
    catch (e) { setErr(e instanceof Error ? e.message : String(e)); } finally { setBusy(false); }
  };
  const run = async () => {
    setBusy(true); setErr(null);
    try { setResult(await api(`/api/imports/${upload.job.id}/run`, { json: { mapping: mapping() } })); setStep(4); }
    catch (e) { setErr(e instanceof Error ? e.message : String(e)); } finally { setBusy(false); }
  };
  const distinct: string[] = [...new Set([...(upload?.preview.distinct_values.event_type ?? []), ...(upload?.preview.distinct_values.status ?? []), ...(upload?.preview.distinct_values.drawer_event ?? [])])];
  const autoValue = (v: string) => meta?.default_event_values[v.trim().toLowerCase()] ?? "";

  return (
    <Card>
      <CardHeader className="flex-row items-center justify-between"><div><CardTitle>CSV import — {integration.name}</CardTitle>
        <CardDescription>Step {step} of 4: {["Upload", integration.config?.preset ? "Check file" : "Map columns", "Validate", "Result"][step - 1]}</CardDescription></div>
        <Button variant="ghost" size="sm" onClick={onDone}>Close</Button></CardHeader>
      <CardContent className="space-y-4 text-sm">
        {step === 1 && <label className="flex cursor-pointer flex-col items-center gap-2 rounded-lg border-2 border-dashed p-10 text-center hover:bg-muted/40">
          <Upload className="size-6 text-muted-foreground" /><span className="font-medium">Choose a CSV export</span>
          <span className="text-xs text-muted-foreground">UTF-8, header row required, up to 50 MB. {integration.config?.preset ? "Sales Feed or Deleted Orders export from Lightspeed O-Series. Customer names are removed on import." : "Raw rows are stored verbatim and separately from normalised data."}</span>
          <input type="file" accept=".csv,text/csv" className="sr-only" disabled={busy} onChange={(e) => e.target.files?.[0] && onFile(e.target.files[0])} /></label>}
        {step === 2 && upload?.preview.preset && <>
          <div className="flex items-center gap-2 text-success"><CheckCircle2 className="size-4" />Recognised a Lightspeed O-Series <b>{upload.preview.report === "sales_feed" ? "Sales Feed" : "Deleted Orders"}</b> export · {upload.preview.row_count} rows. {upload.note}</div>
          <p className="text-xs text-muted-foreground">No column mapping is needed. Customer names and notes are removed before anything is stored; delivery platforms are kept as the channel.</p>
          <div className="max-h-64 overflow-auto"><Table><THead><TR>{upload.preview.headers.map((h: string) => <TH key={h}>{h}</TH>)}</TR></THead>
            <TBody>{upload.preview.sample.slice(0, 8).map((r: any, i: number) => <TR key={i}>{upload.preview.headers.map((h: string) => <TD key={h} className="whitespace-nowrap text-xs">{r[h]}</TD>)}</TR>)}</TBody></Table></div>
          <div className="flex justify-end"><Button onClick={validate} disabled={busy}>Check rows</Button></div></>}
        {step === 2 && upload && !upload.preview.preset && <>
          <p className="text-xs text-muted-foreground">{upload.preview.row_count} rows · {upload.preview.headers.length} columns. {upload.note}</p>
          {!cols.event_type && <div className="flex gap-2 rounded-md bg-warning/10 p-2 text-xs text-warning"><AlertTriangle className="size-4 shrink-0" />No event-type column mapped: {meta?.final_only_warning}</div>}
          <div className="grid gap-x-6 gap-y-2 md:grid-cols-2 xl:grid-cols-3">{Object.entries(meta?.target_fields ?? {}).map(([k, desc]) => (
            <Field key={k} label={desc as string}><Select value={cols[k] ?? ""} onChange={(e) => setCols({ ...cols, [k]: e.target.value })}>
              <option value="">— not in file —</option>{upload.preview.headers.map((h: string) => <option key={h} value={h}>{h}</option>)}</Select></Field>))}</div>
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
            <Field label="Timestamps are in"><Input value={opts.timezone} onChange={(e) => setOpts({ ...opts, timezone: e.target.value })} /></Field>
            <Field label="Date format (blank = auto, DD/MM/YYYY)"><Input placeholder="%d/%m/%Y %H:%M:%S" value={opts.datetime_format} onChange={(e) => setOpts({ ...opts, datetime_format: e.target.value })} /></Field>
            <Field label="Amounts are in"><Select value={opts.amount_unit} onChange={(e) => setOpts({ ...opts, amount_unit: e.target.value })}><option value="dollars">Dollars (12.50)</option><option value="cents">Cents (1250)</option></Select></Field>
            <Field label="Repeated DST hour"><Select value={opts.ambiguous} onChange={(e) => setOpts({ ...opts, ambiguous: e.target.value })}><option value="earlier">First occurrence (AEDT)</option><option value="later">Second occurrence (AEST)</option></Select></Field></div>
          {distinct.length > 0 && <div><h4 className="mb-1 text-xs font-semibold uppercase text-muted-foreground">Event / status values</h4>
            <div className="grid gap-2 md:grid-cols-3">{distinct.map((v) => <div key={v} className="flex items-center gap-2 text-xs"><code className="w-40 truncate rounded bg-muted px-1">{v}</code>→
              <Select className="h-8" value={values[v] ?? autoValue(v)} onChange={(e) => setValues({ ...values, [v]: e.target.value })}>
                <option value="">(unrecognised — row will fail)</option>{EVENT_TYPES.map((t) => <option key={t} value={t}>{label(t)}</option>)}</Select></div>)}</div></div>}
          <details><summary className="cursor-pointer text-xs text-muted-foreground">Sample rows</summary>
            <div className="mt-2 max-h-64 overflow-auto"><Table><THead><TR>{upload.preview.headers.map((h: string) => <TH key={h}>{h}</TH>)}</TR></THead>
              <TBody>{upload.preview.sample.slice(0, 8).map((r: any, i: number) => <TR key={i}>{upload.preview.headers.map((h: string) => <TD key={h} className="text-xs">{r[h]}</TD>)}</TR>)}</TBody></Table></div></details>
          <div className="flex justify-end"><Button onClick={validate} disabled={busy}>Validate mapping</Button></div></>}
        {step === 3 && check && <>
          <div className={`flex items-center gap-2 ${check.ok ? "text-success" : "text-warning"}`}>{check.ok ? <CheckCircle2 className="size-4" /> : <AlertTriangle className="size-4" />}
            {check.ok ? "First rows parsed successfully." : `${check.errors.length} problem(s) in the first 50 rows. Failed rows are reported, never guessed.`}</div>
          {check.warnings.map((w: string) => <p key={w} className="text-xs text-warning">{w}</p>)}
          {check.errors.length > 0 && <ul className="max-h-40 overflow-auto text-xs text-destructive">{check.errors.map((e: any, i: number) => <li key={i}>Line {e.line ?? "—"}: {e.error}</li>)}</ul>}
          <Table><THead><TR><TH>Line</TH><TH>Transaction</TH><TH>Event</TH><TH>Time (UTC)</TH><TH>Amount (cents)</TH><TH>Payment</TH><TH>Product</TH></TR></THead>
            <TBody>{check.parsed.map((p: any, n: number) => <TR key={`${p.line}-${n}`}><TD>{p.line}</TD><TD>{p.transaction_id}</TD><TD>{p.event_type}</TD><TD className="text-xs">{p.event_time_utc}{p.ambiguous_time && " ⚠"}</TD>
              <TD className="tabular">{p.gross_cents ?? "—"}</TD><TD>{p.payment_method ?? "—"}</TD><TD>{p.product ?? "—"}</TD></TR>)}</TBody></Table>
          <div className="flex justify-end gap-2"><Button variant="outline" onClick={() => setStep(2)}>Back</Button><Button onClick={run} disabled={busy}>{busy ? "Importing…" : "Import all rows"}</Button></div></>}
        {step === 4 && result && <>
          <div className="grid grid-cols-2 gap-3 md:grid-cols-6">{[["Status", label(result.status)], ["Rows", result.rows_total], ["New", result.rows_inserted], ["Duplicates", result.rows_duplicate], ["Failed", result.rows_failed], ["Exceptions raised", result.exceptions_created]].map(([k, v]) =>
            <div key={k as string} className="rounded-md border p-3"><div className="text-xs text-muted-foreground">{k}</div><div className="text-lg font-semibold">{v}</div></div>)}</div>
          {result.warnings.map((w: string) => <p key={w} className="text-xs text-warning">{w}</p>)}
          {result.errors.length > 0 && <ul className="max-h-48 overflow-auto text-xs text-destructive">{result.errors.map((e: any, i: number) => <li key={i}>Line {e.line ?? "—"}: {e.error}</li>)}</ul>}
          <div className="flex justify-end"><Button onClick={onDone}>Done</Button></div></>}
        {err && <p className="text-sm text-destructive">{err}</p>}
      </CardContent>
    </Card>
  );
}
