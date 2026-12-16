"use client";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { Ban, Download, EyeOff, FileArchive, Link2, Plus, X } from "lucide-react";
import { PageHeader } from "@/components/app-shell";
import { CASE_STATUS, CaseStatus, ExportDialog, FINDING_LABEL, PriorityBadge, RedactDialog, ShareDialog } from "@/components/cases";
import { ReviewStatus, SeverityBadge } from "@/components/domain";
import { useSession } from "@/components/session";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Field, Input, Select, Textarea } from "@/components/ui/input";
import { EmptyState, ErrorState, Loading } from "@/components/ui/states";
import { Table, TBody, TD, TH, THead, TR } from "@/components/ui/table";
import { api, qs } from "@/lib/api";
import { aud, dateTime, label } from "@/lib/format";
import { useApi } from "@/lib/hooks";

const bytes = (n?: number | null) => n == null ? "—" : n > 1e6 ? `${(n / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1e3))} kB`;

function InvestigationsInner() {
  const sp = useSearchParams();
  const router = useRouter();
  const { locationId, can } = useSession();
  const [f, setF] = useState({ status: "open,in_review", q: "", assigned_to_me: "" });
  const [page, setPage] = useState(1);
  const [creating, setCreating] = useState(false);
  const selected = sp.get("id") ? Number(sp.get("id")) : null;
  const select = (id: number | null) => router.replace(id ? `/investigations?id=${id}` : "/investigations", { scroll: false });
  const list = useApi<any>(`/api/investigations${qs({ ...f, location_id: locationId, page, page_size: 50 })}`);
  const set = (k: string) => (e: React.ChangeEvent<any>) => { setF({ ...f, [k]: e.target.value }); setPage(1); };
  return <div>
    <PageHeader title="Investigations" description="Cases group transactions, exceptions and clips for review. Opening a case is not an accusation; findings need an authorised reviewer."
      actions={can("investigations.manage") && <Button size="sm" onClick={() => setCreating(true)}><Plus />New investigation</Button>} />
    <Card className="mb-4 grid grid-cols-2 gap-3 p-4 md:grid-cols-4">
      <Field label="Status"><Select value={f.status} onChange={set("status")}>
        <option value="open,in_review">Active (open + in review)</option><option value="">All</option>
        {Object.entries(CASE_STATUS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</Select></Field>
      <Field label="Search"><Input value={f.q} onChange={set("q")} placeholder="Reference or title" /></Field>
      <Field label="Assigned"><Select value={f.assigned_to_me} onChange={set("assigned_to_me")}><option value="">Anyone</option><option value="true">Assigned to me</option></Select></Field>
      {list.data && <div className="flex items-end gap-3 text-xs text-muted-foreground">{Object.entries(CASE_STATUS).map(([k, v]) =>
        <span key={k}>{v} <b className="text-foreground">{list.data.by_status?.[k] ?? 0}</b></span>)}</div>}
    </Card>
    <div className="flex flex-col gap-4 xl:flex-row">
      <Card className={`min-w-0 ${selected ? "xl:w-[38%]" : "flex-1"}`}>
        {list.error ? <div className="p-4"><ErrorState error={list.error} /></div> : list.loading && !list.data ? <Loading /> :
          (list.data?.items ?? []).length === 0 ? <EmptyState title="No investigations">Add a transaction or exception to a case from its detail view, or start a new one.</EmptyState> :
          <Table><THead><TR><TH>Case</TH><TH>Status</TH>{!selected && <><TH>Location</TH><TH>Assignee</TH><TH className="text-right">Evidence</TH></>}<TH>Updated</TH></TR></THead>
            <TBody>{list.data.items.map((c: any) => <TR key={c.id} onClick={() => select(c.id)} className={`cursor-pointer ${selected === c.id ? "bg-muted" : ""}`}>
              <TD><div className="font-mono text-xs">{c.reference}</div><div className="max-w-xs truncate font-medium">{c.title}</div>
                {c.priority === "high" && <PriorityBadge p="high" />}</TD>
              <TD><CaseStatus s={c.status} /></TD>
              {!selected && <><TD>{c.location_name}</TD><TD>{c.assigned_to_name ?? <span className="text-muted-foreground">Unassigned</span>}</TD>
                <TD className="text-right text-xs">{c.counts.transaction} tx · {c.counts.exception} exc · {c.counts.clip} clips</TD></>}
              <TD className="text-xs">{dateTime(c.updated_at, c.timezone, false)}</TD></TR>)}</TBody></Table>}
        {list.data && list.data.total > 50 && <div className="flex justify-end gap-2 p-3">
          <Button size="sm" variant="outline" disabled={page <= 1} onClick={() => setPage(page - 1)}>Previous</Button>
          <Button size="sm" variant="outline" disabled={page * 50 >= list.data.total} onClick={() => setPage(page + 1)}>Next</Button></div>}
      </Card>
      {selected && <CaseDetail id={selected} onClose={() => select(null)} onChanged={list.reload} />}
    </div>
    {creating && <NewCase onClose={() => setCreating(false)} onDone={(id) => { setCreating(false); list.reload(); select(id); }} />}
  </div>;
}

function NewCase({ onClose, onDone }: { onClose: () => void; onDone: (id: number) => void }) {
  const { me, locationId } = useSession();
  const [f, setF] = useState({ location_id: String(locationId ?? me?.locations[0]?.id ?? ""), title: "", description: "", priority: "medium", assigned_to: "" });
  const people = useApi<any[]>(f.location_id ? `/api/investigations/assignees?location_id=${f.location_id}` : null, [f.location_id]);
  const [err, setErr] = useState<string | null>(null);
  const set = (k: string) => (e: React.ChangeEvent<any>) => setF({ ...f, [k]: e.target.value });
  const save = async () => {
    setErr(null);
    try {
      const r = await api<any>("/api/investigations", { json: { ...f, location_id: Number(f.location_id), assigned_to: f.assigned_to ? Number(f.assigned_to) : null } });
      onDone(r.id);
    } catch (e: any) { setErr(e.message); }
  };
  return <Dialog open onOpenChange={(o) => !o && onClose()}><DialogContent title="New investigation" description="Describe what needs looking into in neutral terms. Do not name a suspected person in the title.">
    <div className="space-y-3">
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Location"><Select value={f.location_id} onChange={set("location_id")}>{(me?.locations ?? []).map((l) => <option key={l.id} value={l.id}>{l.name}</option>)}</Select></Field>
        <Field label="Priority"><Select value={f.priority} onChange={set("priority")}>{["low", "medium", "high"].map((p) => <option key={p} value={p}>{label(p)}</option>)}</Select></Field>
      </div>
      <Field label="Title"><Input value={f.title} onChange={set("title")} placeholder="e.g. Refund pattern at register 2, week of 3 March" /></Field>
      <Field label="Description"><Textarea rows={3} value={f.description} onChange={set("description")} /></Field>
      <Field label="Assign to"><Select value={f.assigned_to} onChange={set("assigned_to")}><option value="">Unassigned</option>
        {(people.data ?? []).map((u) => <option key={u.id} value={u.id}>{u.name}</option>)}</Select></Field>
      {err && <p className="text-xs text-destructive">{err}</p>}
      <div className="flex justify-end"><Button onClick={save} disabled={f.title.trim().length < 3 || !f.location_id}>Create</Button></div>
    </div></DialogContent></Dialog>;
}

function CaseDetail({ id, onClose, onChanged }: { id: number; onClose: () => void; onChanged: () => void }) {
  const { can } = useSession();
  const d = useApi<any>(`/api/investigations/${id}`, [id]);
  const [dialog, setDialog] = useState<null | { kind: string; arg?: any }>(null);
  const [note, setNote] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [showRemoved, setShowRemoved] = useState(false);
  const reload = () => { d.reload(); onChanged(); };
  if (d.error) return <Card className="flex-1 p-4"><ErrorState error={d.error} /></Card>;
  if (!d.data) return <Card className="flex-1"><Loading /></Card>;
  const inv = d.data.investigation;
  const tz = inv.timezone;
  const manage = can("investigations.manage") && inv.status !== "closed";
  const run = async (fn: () => Promise<unknown>) => { setErr(null); try { await fn(); reload(); } catch (e: any) { setErr(e.message); } };
  const active = d.data.evidence.filter((e: any) => !e.removed_at);
  const removed = d.data.evidence.filter((e: any) => e.removed_at);
  const clips = active.filter((e: any) => e.type === "clip" && e.target);
  return <Card className="min-w-0 flex-1" data-testid="case-detail">
    <CardHeader className="flex-row items-start justify-between gap-3 space-y-0">
      <div className="min-w-0"><div className="font-mono text-xs text-muted-foreground">{inv.reference} · {inv.location_name}</div>
        <CardTitle className="mt-1">{inv.title}</CardTitle>
        <div className="mt-2 flex flex-wrap items-center gap-2"><CaseStatus s={inv.status} /><PriorityBadge p={inv.priority} />{inv.is_demo && <Badge variant="demo">Demo</Badge>}</div></div>
      <Button size="icon" variant="ghost" onClick={onClose} aria-label="Close"><X /></Button>
    </CardHeader>
    <CardContent className="space-y-5 text-sm">
      {inv.description && <p className="whitespace-pre-wrap text-muted-foreground">{inv.description}</p>}
      {err && <p className="rounded border border-destructive/40 bg-destructive/5 p-2 text-xs text-destructive">{err}</p>}
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Assigned reviewer"><Assignee inv={inv} disabled={!manage} onSave={(v) => run(() => api(`/api/investigations/${id}`, { method: "PATCH", json: v ? { assigned_to: v } : { unassign: true } }))} /></Field>
        <div className="text-xs text-muted-foreground">Opened by {inv.created_by_name} · {dateTime(inv.created_at, tz, false)}
          {inv.resolved_at && <div>Resolved by {inv.resolved_by_name} · {dateTime(inv.resolved_at, tz, false)}</div>}</div>
      </div>
      {inv.finding && <div className="rounded-md border p-3">
        <div className="text-xs font-medium uppercase text-muted-foreground">Finding</div>
        <div className="font-medium">{FINDING_LABEL[inv.finding] ?? label(inv.finding)}</div>
        <p className="mt-1 whitespace-pre-wrap">{inv.finding_summary}</p>
        {inv.substantiated_loss_display && <p className="mt-1 text-xs">Substantiated loss recorded by reviewer: <b>{inv.substantiated_loss_display}</b></p>}
      </div>}
      {can("investigations.manage") && d.data.transitions.length > 0 && <div className="flex flex-wrap gap-2">
        {d.data.transitions.map((t: string) => <Button key={t} size="sm" variant={t === "resolved" ? "default" : "outline"} onClick={() => setDialog({ kind: "status", arg: t })}>
          {t === "resolved" ? "Resolve with finding" : t === "closed" ? "Close case" : inv.status === "resolved" || inv.status === "closed" ? "Reopen" : `Move to ${CASE_STATUS[t].toLowerCase()}`}</Button>)}</div>}

      <section><div className="mb-2 flex items-center justify-between"><h3 className="font-semibold">Evidence ({active.length})</h3>
        <div className="flex gap-2">{removed.length > 0 && <Button size="sm" variant="ghost" onClick={() => setShowRemoved(!showRemoved)}>{showRemoved ? "Hide" : "Show"} removed ({removed.length})</Button>}
          {manage && <Button size="sm" variant="outline" onClick={() => setDialog({ kind: "clip" })}><Plus />Add saved clip</Button>}</div></div>
        {active.length === 0 && <p className="text-xs text-muted-foreground">No evidence yet. Use “Add to investigation” on a transaction, exception or saved clip.</p>}
        <div className="space-y-2">{[...active, ...(showRemoved ? removed : [])].map((e: any) =>
          <EvidenceRow key={e.id} e={e} tz={tz} manage={manage} canRedact={can("video.export") && manage}
            onRemove={() => setDialog({ kind: "remove", arg: e })} onRedact={() => setDialog({ kind: "redact", arg: e.target })} />)}</div>
      </section>

      <section><h3 className="mb-2 font-semibold">Notes</h3>
        <div className="space-y-2">{d.data.notes.map((n: any) => <div key={n.id} className="rounded-md bg-muted/50 p-2.5">
          <div className="text-xs text-muted-foreground">{n.author_name} · {dateTime(n.created_at, tz, false)}</div>
          <p className="whitespace-pre-wrap">{n.body}</p></div>)}</div>
        {d.data.notes.length === 0 && <p className="text-xs text-muted-foreground">No notes. Notes cannot be edited or deleted once added.</p>}
        {manage && <div className="mt-2 flex gap-2"><Textarea rows={2} value={note} onChange={(e) => setNote(e.target.value)} placeholder="Add a factual note (permanent)" />
          <Button size="sm" disabled={!note.trim()} onClick={() => run(async () => { await api(`/api/investigations/${id}/notes`, { json: { body: note } }); setNote(""); })}>Add</Button></div>}
      </section>

      {can("video.export") && <section><div className="mb-2 flex items-center justify-between"><h3 className="font-semibold">Evidence packages</h3>
        {can("investigations.manage") && <Button size="sm" variant="outline" disabled={!active.length} onClick={() => setDialog({ kind: "export" })}><FileArchive />Export package</Button>}</div>
        {d.data.exports.length === 0 && <p className="text-xs text-muted-foreground">No packages exported yet.</p>}
        <div className="space-y-2">{d.data.exports.map((x: any) => <div key={x.id} className="rounded-md border p-2.5">
          <div className="flex flex-wrap items-center gap-2"><span className="font-mono text-xs">{x.file_name}</span>
            {x.contains_original_footage && <Badge variant="medium">Original footage</Badge>}{x.contains_redacted_footage && <Badge variant="secondary">Redacted footage</Badge>}
            <span className="ml-auto flex gap-1">
              <Button size="sm" variant="outline" asChild><a href={x.download_url}><Download />Download</a></Button>
              {can("investigations.manage") && <Button size="sm" variant="outline" onClick={() => setDialog({ kind: "share", arg: x })}><Link2 />Share</Button>}</span></div>
          <div className="mt-1 text-xs text-muted-foreground">{bytes(x.size_bytes)} · by {x.created_by_name} · {dateTime(x.created_at, tz, false)} · purpose “{x.options?.purpose}”</div>
          <div className="mt-0.5 break-all font-mono text-[10px] text-muted-foreground">SHA-256 {x.sha256}</div>
          {x.links.length > 0 && <div className="mt-2 space-y-1">{x.links.map((l: any) => <div key={l.id} className="flex flex-wrap items-center gap-2 text-xs">
            <Badge variant={l.state === "active" ? "success" : "outline"}>{label(l.state)}</Badge>
            <span>{l.recipient} — {l.purpose}</span>
            <span className="text-muted-foreground">{l.download_count}/{l.max_downloads} downloads · expires {dateTime(l.expires_at, tz, false)}{l.requires_passcode ? " · passcode" : ""}</span>
            {l.state === "active" && can("investigations.manage") && <Button size="sm" variant="ghost" className="ml-auto h-6"
              onClick={() => run(() => api(`/api/evidence-links/${l.id}/revoke`, { method: "POST" }))}><Ban />Revoke</Button>}</div>)}</div>}
        </div>)}</div>
      </section>}

      <section><h3 className="mb-2 font-semibold">Chain of custody</h3>
        <ol className="space-y-1 border-l pl-3 text-xs">{d.data.history.map((h: any, i: number) => <li key={i}>
          <span className="text-muted-foreground">{dateTime(h.at, tz)}</span> · <b>{label(h.action.replace("investigation.", "").replace(/\./g, " "))}</b> · {h.user_name ?? "system"}
          {h.details?.reason && <span className="text-muted-foreground"> — {h.details.reason}</span>}</li>)}</ol>
      </section>
    </CardContent>
    {dialog?.kind === "status" && <StatusDialog inv={inv} to={dialog.arg} canFinalize={d.data.can_finalize} findings={d.data.findings}
      onClose={() => setDialog(null)} onDone={() => { setDialog(null); reload(); }} />}
    {dialog?.kind === "remove" && <RemoveDialog caseId={id} e={dialog.arg} onClose={() => setDialog(null)} onDone={() => { setDialog(null); reload(); }} />}
    {dialog?.kind === "clip" && <AddClipDialog caseId={id} locationId={inv.location_id} tz={tz} onClose={() => setDialog(null)} onDone={() => { setDialog(null); reload(); }} />}
    {dialog?.kind === "redact" && <RedactDialog clip={dialog.arg} investigationId={id} onClose={() => setDialog(null)} onDone={() => { setDialog(null); reload(); }} />}
    {dialog?.kind === "export" && <ExportDialog caseId={id} hasRedacted={clips.some((c: any) => c.target.is_redacted)} onClose={() => setDialog(null)} onDone={() => { setDialog(null); reload(); }} />}
    {dialog?.kind === "share" && <ShareDialog caseId={id} exp={dialog.arg} onClose={() => { setDialog(null); reload(); }} onDone={() => d.reload()} />}
  </Card>;
}

function Assignee({ inv, disabled, onSave }: { inv: any; disabled: boolean; onSave: (v: number | null) => void }) {
  const people = useApi<any[]>(disabled ? null : `/api/investigations/assignees?location_id=${inv.location_id}`, [inv.location_id]);
  if (disabled) return <div className="py-1.5">{inv.assigned_to_name ?? "Unassigned"}</div>;
  return <Select value={inv.assigned_to ?? ""} onChange={(e) => onSave(e.target.value ? Number(e.target.value) : null)}>
    <option value="">Unassigned</option>
    {(people.data ?? []).map((u) => <option key={u.id} value={u.id}>{u.name}</option>)}
    {inv.assigned_to && !(people.data ?? []).some((u) => u.id === inv.assigned_to) && <option value={inv.assigned_to}>{inv.assigned_to_name}</option>}
  </Select>;
}

function EvidenceRow({ e, tz, manage, canRedact, onRemove, onRedact }: any) {
  const t = e.target;
  return <div className={`rounded-md border p-2.5 ${e.removed_at ? "opacity-60" : ""}`}>
    <div className="flex flex-wrap items-center gap-2">
      <Badge variant="outline">{label(e.type)}</Badge>
      {e.type === "transaction" && t && <><Link className="font-mono text-xs underline" href={`/transactions?q=${encodeURIComponent(t.external_id)}`}>{t.external_id}</Link>
        <span>{label(t.transaction_type)} · {aud(t.gross_cents)}</span><span className="text-xs text-muted-foreground">{t.register_name} · {t.operator_ref} · {dateTime(t.completed_at ?? t.started_at, tz)}</span></>}
      {e.type === "exception" && t && <><Link className="font-mono text-xs underline" href={`/exceptions?id=${t.id}`}>{t.public_id}</Link>
        <span>{t.rule_name}</span><SeverityBadge s={t.severity} /><ReviewStatus s={t.status} /><span className="text-xs text-muted-foreground">{t.amount_display} flagged (not a loss)</span></>}
      {e.type === "clip" && t && <><span className="font-medium">{t.title}</span>{t.is_redacted ? <Badge variant="secondary"><EyeOff className="size-3" />Redacted copy</Badge> : <Badge variant="outline">Original</Badge>}
        <span className="text-xs text-muted-foreground">{t.camera_name} · {dateTime(t.start, tz)} · {Math.round(t.duration_seconds)}s</span></>}
      {!t && <span className="text-xs text-muted-foreground">Item no longer available</span>}
      {!e.removed_at && <span className="ml-auto flex gap-1">
        {e.type === "clip" && t && !t.is_redacted && t.download_url && canRedact && <Button size="sm" variant="ghost" className="h-7" onClick={onRedact}><EyeOff />Redact</Button>}
        {manage && <Button size="sm" variant="ghost" className="h-7" onClick={onRemove}>Remove</Button>}</span>}
    </div>
    {e.type === "clip" && t?.download_url && !e.removed_at && <video className="mt-2 max-h-56 w-full rounded bg-black" src={t.download_url} controls preload="metadata" />}
    {e.type === "clip" && t?.derivation && <p className="mt-1 text-xs text-muted-foreground">Derived from clip #{t.derived_from_clip_id}: {t.derivation.mode} over {t.derivation.regions?.length} region(s){t.derivation.auto_faces ? " + automatic face blur" : ""}, audio removed. Reason: {t.derivation.reason}</p>}
    {e.notes && <p className="mt-1 text-xs">{e.notes}</p>}
    <div className="mt-1 text-[11px] text-muted-foreground">Added by {e.added_by_name} · {dateTime(e.added_at, tz, false)}
      {e.removed_at && <> · Removed by {e.removed_by_name} · {dateTime(e.removed_at, tz, false)}: {e.removal_reason}</>}</div>
  </div>;
}

function StatusDialog({ inv, to, canFinalize, findings, onClose, onDone }: any) {
  const [f, setF] = useState({ note: "", finding: "", finding_summary: "", loss: "" });
  const [err, setErr] = useState<string | null>(null);
  const reopen = ["resolved", "closed"].includes(inv.status) && !["closed"].includes(to);
  const adverse = f.finding === "substantiated_policy_breach";
  const save = async () => {
    setErr(null);
    try {
      await api(`/api/investigations/${inv.id}/status`, { json: { status: to, note: f.note || undefined,
        ...(to === "resolved" ? { finding: f.finding, finding_summary: f.finding_summary, substantiated_loss: adverse && f.loss.trim() ? f.loss.trim() : null } : {}) } });
      onDone();
    } catch (e: any) { setErr(e.message); }
  };
  const ok = to === "resolved" ? f.finding && f.finding_summary.trim().length >= 10 : reopen ? f.note.trim().length >= 10 : true;
  return <Dialog open onOpenChange={(o) => !o && onClose()}><DialogContent title={to === "resolved" ? "Resolve with a finding" : to === "closed" ? "Close case" : reopen ? "Reopen case" : `Move to ${CASE_STATUS[to]}`}
    description={to === "resolved" ? "Record what the evidence shows. A breach finding requires finalisation permission and does not by itself authorise any action against a person." :
      to === "closed" ? "Closing releases retention holds on this case's footage. The record stays available." : undefined}>
    <div className="space-y-3">
      {to === "resolved" && <>
        <Field label="Finding"><Select value={f.finding} onChange={(e) => setF({ ...f, finding: e.target.value })}><option value="">Select…</option>
          {findings.map((x: string) => <option key={x} value={x} disabled={x === "substantiated_policy_breach" && !canFinalize}>
            {FINDING_LABEL[x] ?? label(x)}{x === "substantiated_policy_breach" && !canFinalize ? " (needs finalisation permission)" : ""}</option>)}</Select></Field>
        <Field label="Summary of evidence (min 10 characters)"><Textarea rows={3} value={f.finding_summary} onChange={(e) => setF({ ...f, finding_summary: e.target.value })} /></Field>
        {adverse && <Field label="Substantiated loss, AUD (optional; only what the evidence verifies)"><Input inputMode="decimal" value={f.loss} onChange={(e) => setF({ ...f, loss: e.target.value })} placeholder="0.00" /></Field>}
      </>}
      <Field label={reopen ? "Reason for reopening (required)" : "Note (optional)"}><Textarea rows={2} value={f.note} onChange={(e) => setF({ ...f, note: e.target.value })} /></Field>
      {err && <p className="text-xs text-destructive">{err}</p>}
      <div className="flex justify-end"><Button onClick={save} disabled={!ok}>Confirm</Button></div>
    </div></DialogContent></Dialog>;
}

function RemoveDialog({ caseId, e, onClose, onDone }: any) {
  const [reason, setReason] = useState("");
  const [err, setErr] = useState<string | null>(null);
  return <Dialog open onOpenChange={(o) => !o && onClose()}><DialogContent title="Remove evidence from case" description="The link is kept in the record as removed, with your reason. The item itself is not deleted.">
    <div className="space-y-3"><Field label="Reason (min 10 characters)"><Textarea rows={2} value={reason} onChange={(ev) => setReason(ev.target.value)} /></Field>
      {err && <p className="text-xs text-destructive">{err}</p>}
      <div className="flex justify-end"><Button variant="destructive" disabled={reason.trim().length < 10}
        onClick={async () => { try { await api(`/api/investigations/${caseId}/evidence/${e.id}/remove`, { json: { reason } }); onDone(); } catch (x: any) { setErr(x.message); } }}>Remove</Button></div>
    </div></DialogContent></Dialog>;
}

function AddClipDialog({ caseId, locationId, tz, onClose, onDone }: any) {
  const clips = useApi<any>(`/api/media/clips${qs({ location_id: locationId, ready_only: true })}`);
  const [err, setErr] = useState<string | null>(null);
  const items = Array.isArray(clips.data) ? clips.data : clips.data?.items ?? [];
  return <Dialog open onOpenChange={(o) => !o && onClose()}><DialogContent className="max-w-2xl" title="Add a saved clip" description="Clips are exported from Playback. Only ready clips from this case's location are listed.">
    {clips.loading && !clips.data ? <Loading /> : items.length === 0 ? <EmptyState title="No saved clips">Export a clip from Playback first.</EmptyState> :
      <div className="max-h-96 space-y-1 overflow-y-auto">{items.map((c: any) => <div key={c.id} className="flex items-center gap-2 rounded border p-2 text-sm">
        <div className="min-w-0 flex-1"><div className="truncate font-medium">{c.title}{c.is_redacted && <Badge variant="secondary" className="ml-2">Redacted</Badge>}</div>
          <div className="text-xs text-muted-foreground">{c.camera_name} · {dateTime(c.start, tz)} · {Math.round(c.duration_seconds)}s</div></div>
        <Button size="sm" variant="outline" onClick={async () => { setErr(null); try { await api(`/api/investigations/${caseId}/evidence`, { json: { type: "clip", id: c.id } }); onDone(); } catch (e: any) { setErr(e.message); } }}>Add</Button>
      </div>)}</div>}
    {err && <p className="mt-2 text-xs text-destructive">{err}</p>}
  </DialogContent></Dialog>;
}

export default function InvestigationsPage() { return <Suspense><InvestigationsInner /></Suspense>; }
