"use client";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { Copy, FolderPlus, Link2, ShieldCheck } from "lucide-react";
import { useSession } from "@/components/session";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Field, Input, Select, Textarea } from "@/components/ui/input";
import { api, qs } from "@/lib/api";
import { useApi } from "@/lib/hooks";
import { label } from "@/lib/format";

export const CASE_STATUS: Record<string, string> = { open: "Open", in_review: "In review", resolved: "Resolved", closed: "Closed" };
export const FINDING_LABEL: Record<string, string> = {
  legitimate: "Legitimate transaction", operational_error: "Operational error",
  substantiated_policy_breach: "Substantiated policy breach", insufficient_evidence: "Insufficient evidence",
};

export function CaseStatus({ s }: { s: string }) {
  const v = s === "open" ? "secondary" : s === "in_review" ? "medium" : s === "resolved" ? "success" : "outline";
  return <Badge variant={v as any}>{CASE_STATUS[s] ?? label(s)}</Badge>;
}

export function PriorityBadge({ p }: { p: string }) {
  return <Badge variant={(p === "high" ? "high" : p === "medium" ? "medium" : "secondary") as any}>{label(p)} priority</Badge>;
}

/** "Add to investigation": link a transaction, exception or clip to an open case at its location, or start a new case. */
export function AddToCase({ type, id, locationId, defaultTitle, onDone }: {
  type: "transaction" | "exception" | "clip"; id: number; locationId: number; defaultTitle: string; onDone?: () => void;
}) {
  const { can } = useSession();
  const [open, setOpen] = useState(false);
  const linked = useApi<any>(can("investigations.view") ? `/api/investigations${qs({ [`${type}_id`]: type === "clip" ? undefined : id, location_id: locationId, page_size: 10 })}` : null, [open]);
  if (!can("investigations.view")) return null;
  const already = type !== "clip" ? (linked.data?.items ?? []) : [];
  return <>
    <div className="flex flex-wrap items-center gap-2 text-xs">
      {already.map((c: any) => <Link key={c.id} href={`/investigations?id=${c.id}`} className="inline-flex items-center gap-1 rounded border px-2 py-0.5 hover:bg-muted">
        <ShieldCheck className="size-3" />{c.reference}<CaseStatus s={c.status} /></Link>)}
      {can("investigations.manage") && <Button size="sm" variant="outline" onClick={() => setOpen(true)}><FolderPlus />Add to investigation</Button>}
    </div>
    {open && <AddToCaseDialog type={type} id={id} locationId={locationId} defaultTitle={defaultTitle}
      onClose={() => setOpen(false)} onDone={() => { setOpen(false); linked.reload(); onDone?.(); }} />}
  </>;
}

function AddToCaseDialog({ type, id, locationId, defaultTitle, onClose, onDone }: any) {
  const cases = useApi<any>(`/api/investigations${qs({ location_id: locationId, status: "open,in_review,resolved", page_size: 100 })}`);
  const [mode, setMode] = useState<"existing" | "new">("existing");
  const [caseId, setCaseId] = useState("");
  const [title, setTitle] = useState(defaultTitle);
  const [notes, setNotes] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => { if (cases.data && !cases.data.items.length) setMode("new"); }, [cases.data]);
  const save = async () => {
    setBusy(true); setErr(null);
    try {
      const ev = { type, id, notes: notes || undefined };
      if (mode === "new") await api("/api/investigations", { json: { location_id: locationId, title, evidence: [ev] } });
      else await api(`/api/investigations/${caseId}/evidence`, { json: ev });
      onDone();
    } catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  };
  return <Dialog open onOpenChange={(o) => !o && onClose()}><DialogContent title="Add to investigation"
    description="Linking an item to a case records who added it and when. It is not a finding.">
    <div className="space-y-3">
      <div className="flex rounded-md border p-0.5 text-xs">{(["existing", "new"] as const).map((m) =>
        <button key={m} onClick={() => setMode(m)} className={`flex-1 rounded px-3 py-1 ${mode === m ? "bg-primary text-primary-foreground" : ""}`}>
          {m === "existing" ? "Existing case" : "New case"}</button>)}</div>
      {mode === "existing" ? <Field label="Case"><Select value={caseId} onChange={(e) => setCaseId(e.target.value)}>
        <option value="">Select…</option>{(cases.data?.items ?? []).map((c: any) => <option key={c.id} value={c.id}>{c.reference} — {c.title}</option>)}
      </Select></Field> : <Field label="Case title"><Input value={title} onChange={(e) => setTitle(e.target.value)} /></Field>}
      <Field label="Why is this relevant? (optional)"><Textarea rows={2} value={notes} onChange={(e) => setNotes(e.target.value)} /></Field>
      {err && <p className="text-xs text-destructive">{err}</p>}
      <div className="flex justify-end"><Button onClick={save} disabled={busy || (mode === "existing" ? !caseId : title.trim().length < 3)}>
        {mode === "new" ? "Create case" : "Add"}</Button></div>
    </div></DialogContent></Dialog>;
}

type Rect = { x: number; y: number; w: number; h: number };

/** Draw rectangles over a clip to produce a redacted (re-encoded) copy. The original clip is never changed. */
export function RedactDialog({ clip, investigationId, onClose, onDone }: { clip: any; investigationId?: number; onClose: () => void; onDone: () => void }) {
  const box = useRef<HTMLDivElement>(null);
  const [rects, setRects] = useState<Rect[]>([]);
  const [draft, setDraft] = useState<Rect | null>(null);
  const [start, setStart] = useState<{ x: number; y: number } | null>(null);
  const [mode, setMode] = useState("blur");
  const [faces, setFaces] = useState(false);
  const [reason, setReason] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const pt = (e: React.PointerEvent) => {
    const r = box.current!.getBoundingClientRect();
    return { x: Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)), y: Math.min(1, Math.max(0, (e.clientY - r.top) / r.height)) };
  };
  const down = (e: React.PointerEvent) => { (e.target as Element).setPointerCapture(e.pointerId); setStart(pt(e)); };
  const move = (e: React.PointerEvent) => {
    if (!start) return;
    const p = pt(e);
    setDraft({ x: Math.min(start.x, p.x), y: Math.min(start.y, p.y), w: Math.abs(p.x - start.x), h: Math.abs(p.y - start.y) });
  };
  const up = () => { if (draft && draft.w > 0.01 && draft.h > 0.01) setRects([...rects, draft]); setDraft(null); setStart(null); };
  const save = async () => {
    setBusy(true); setErr(null);
    try {
      await api(`/api/media/clips/${clip.id}/redact`, { json: { regions: rects, mode, reason, auto_faces: faces, investigation_id: investigationId } });
      onDone();
    } catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  };
  return <Dialog open onOpenChange={(o) => !o && onClose()}><DialogContent className="max-w-3xl" title="Create a redacted copy"
    description="Drag on the video to mark areas to obscure, and/or blur faces automatically. Drawn regions apply to the whole clip. The copy is re-encoded without audio and labelled as a derivative; the original stays unchanged.">
    <div className="space-y-3">
      <div ref={box} className="relative aspect-video touch-none select-none overflow-hidden rounded bg-black" onPointerDown={down} onPointerMove={move} onPointerUp={up}>
        <video src={clip.download_url} className="pointer-events-none size-full object-contain" muted controls={false} autoPlay loop playsInline />
        {[...rects, ...(draft ? [draft] : [])].map((r, i) => <div key={i} className="absolute border-2 border-amber-400 bg-amber-400/30"
          style={{ left: `${r.x * 100}%`, top: `${r.y * 100}%`, width: `${r.w * 100}%`, height: `${r.h * 100}%` }} />)}
      </div>
      <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
        <span>{rects.length} region(s)</span>
        {rects.length > 0 && <Button size="sm" variant="ghost" onClick={() => setRects(rects.slice(0, -1))}>Undo last</Button>}
        {rects.length > 0 && <Button size="sm" variant="ghost" onClick={() => setRects([])}>Clear</Button>}
        <label className="ml-auto flex items-center gap-1.5 text-foreground"><input type="checkbox" checked={faces} onChange={(e) => setFaces(e.target.checked)} />
          Also blur faces automatically (on-premises detector; check the result, it can miss faces)</label>
      </div>
      <div className="grid gap-3 sm:grid-cols-3">
        <Field label="Method"><Select value={mode} onChange={(e) => setMode(e.target.value)}><option value="blur">Blur</option><option value="box">Solid box</option></Select></Field>
        <Field label="Reason (recorded)" className="sm:col-span-2"><Input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="e.g. Customer faces obscured for insurer" /></Field>
      </div>
      {err && <p className="text-xs text-destructive">{err}</p>}
      <div className="flex justify-end"><Button onClick={save} disabled={busy || (!rects.length && !faces) || reason.trim().length < 5}>{busy ? "Encoding…" : "Create redacted copy"}</Button></div>
    </div></DialogContent></Dialog>;
}

export function ExportDialog({ caseId, hasRedacted, onClose, onDone }: { caseId: number; hasRedacted: boolean; onClose: () => void; onDone: () => void }) {
  const [f, setF] = useState({ purpose: "", include_notes: true, include_original_clips: true });
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const save = async () => {
    setBusy(true); setErr(null);
    try { await api(`/api/investigations/${caseId}/exports`, { json: f }); onDone(); }
    catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  };
  return <Dialog open onOpenChange={(o) => !o && onClose()}><DialogContent title="Export evidence package"
    description="A zip of the case record, POS transactions with all event timestamps, exceptions and review history, camera details, clips, notes and the chain of custody, with a SHA-256 manifest.">
    <div className="space-y-3 text-sm">
      <Field label="Purpose (recorded in the audit log)"><Input value={f.purpose} onChange={(e) => setF({ ...f, purpose: e.target.value })} placeholder="e.g. Internal review, police request #…" /></Field>
      <label className="flex items-center gap-2"><input type="checkbox" checked={f.include_notes} onChange={(e) => setF({ ...f, include_notes: e.target.checked })} />Include investigation notes</label>
      <label className="flex items-center gap-2"><input type="checkbox" checked={f.include_original_clips} onChange={(e) => setF({ ...f, include_original_clips: e.target.checked })} />Include original (unredacted) clips</label>
      {!f.include_original_clips && !hasRedacted && <p className="text-xs text-warning">This case has no redacted clips, so the package will contain no video.</p>}
      {err && <p className="text-xs text-destructive">{err}</p>}
      <div className="flex justify-end"><Button onClick={save} disabled={busy || f.purpose.trim().length < 3}>{busy ? "Building…" : "Export"}</Button></div>
    </div></DialogContent></Dialog>;
}

export function ShareDialog({ caseId, exp, onClose, onDone }: { caseId: number; exp: any; onClose: () => void; onDone: () => void }) {
  const [f, setF] = useState({ recipient: "", purpose: "", expires_in_hours: 72, max_downloads: 3, passcode: "", acknowledge_unredacted: false });
  const [made, setMade] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const save = async () => {
    setErr(null);
    try {
      const r = await api(`/api/investigations/${caseId}/exports/${exp.id}/links`, { json: { ...f, passcode: f.passcode || null } });
      setMade(r); onDone();
    } catch (e: any) { setErr(e.message); }
  };
  const url = made ? (made.url.startsWith("http") ? made.url : `${window.location.origin}${made.url}`) : "";
  return <Dialog open onOpenChange={(o) => !o && onClose()}><DialogContent title="Share with an external recipient"
    description="Creates an expiring link to this package. Every download is recorded. Share only for a lawful purpose and only what the recipient needs.">
    {made ? <div className="space-y-3 text-sm">
      <p className="font-medium">Link created. It is shown only once.</p>
      <div className="flex gap-2"><Input readOnly value={url} onFocus={(e) => e.target.select()} />
        <Button variant="outline" onClick={() => navigator.clipboard?.writeText(url)}><Copy />Copy</Button></div>
      {f.passcode && <p className="text-xs text-muted-foreground">Send the passcode by a different channel (for example by phone).</p>}
      <div className="flex justify-end"><Button onClick={onClose}>Done</Button></div>
    </div> : <div className="space-y-3 text-sm">
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Recipient"><Input value={f.recipient} onChange={(e) => setF({ ...f, recipient: e.target.value })} placeholder="Organisation and person" /></Field>
        <Field label="Purpose / reference"><Input value={f.purpose} onChange={(e) => setF({ ...f, purpose: e.target.value })} placeholder="e.g. Police event number" /></Field>
        <Field label="Expires after (hours)"><Input type="number" min={1} max={168} value={f.expires_in_hours} onChange={(e) => setF({ ...f, expires_in_hours: Number(e.target.value) })} /></Field>
        <Field label="Maximum downloads"><Input type="number" min={1} max={20} value={f.max_downloads} onChange={(e) => setF({ ...f, max_downloads: Number(e.target.value) })} /></Field>
        <Field label="Passcode (recommended, min 8)" className="sm:col-span-2"><Input type="password" autoComplete="new-password" value={f.passcode} onChange={(e) => setF({ ...f, passcode: e.target.value })} /></Field>
      </div>
      {exp.contains_original_footage && <label className="flex items-start gap-2 rounded border border-amber-300 bg-amber-50 p-2 text-xs dark:bg-amber-950/30">
        <input type="checkbox" className="mt-0.5" checked={f.acknowledge_unredacted} onChange={(e) => setF({ ...f, acknowledge_unredacted: e.target.checked })} />
        This package contains unredacted footage of people. I confirm sharing it is necessary and lawful for this purpose (or export a redacted-only package instead).</label>}
      {err && <p className="text-xs text-destructive">{err}</p>}
      <div className="flex justify-end"><Button onClick={save} disabled={f.recipient.trim().length < 2 || f.purpose.trim().length < 5 || (f.passcode !== "" && f.passcode.length < 8) || (exp.contains_original_footage && !f.acknowledge_unredacted)}>
        <Link2 />Create link</Button></div>
    </div>}
  </DialogContent></Dialog>;
}
