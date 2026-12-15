"use client";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";
import { SlidersHorizontal, X } from "lucide-react";
import { PageHeader } from "@/components/app-shell";
import { EventTimeline, ReviewStatus, SeverityBadge, STATUS_LABEL, VideoEvidence } from "@/components/domain";
import { AddToCase } from "@/components/cases";
import { useSession } from "@/components/session";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Field, Input, Select, Textarea } from "@/components/ui/input";
import { EmptyState, ErrorState, Loading } from "@/components/ui/states";
import { Table, TBody, TD, TH, THead, TR } from "@/components/ui/table";
import { api, qs } from "@/lib/api";
import { aud, dateTime, label } from "@/lib/format";
import { useApi } from "@/lib/hooks";

function ExceptionsInner() {
  const sp = useSearchParams();
  const { locationId, tz, can } = useSession();
  const [f, setF] = useState({ status: "unreviewed,under_investigation", severity: "", rule: sp.get("rule") ?? "", date_from: "", date_to: "", operator: "" });
  const [page, setPage] = useState(1);
  const [tab, setTab] = useState<"queue" | "rates">("queue");
  const [selected, setSelected] = useState<number | null>(sp.get("id") ? Number(sp.get("id")) : null);
  const list = useApi<any>(`/api/exceptions${qs({ ...f, location_id: locationId, page, page_size: 50 })}`);
  const rules = useApi<any>("/api/rules");
  const set = (k: string) => (e: React.ChangeEvent<any>) => { setF({ ...f, [k]: e.target.value }); setPage(1); };
  useEffect(() => {
    const h = (e: KeyboardEvent) => { if (e.key === "Escape" && !["INPUT", "TEXTAREA", "SELECT"].includes((e.target as HTMLElement).tagName)) setSelected(null); };
    window.addEventListener("keydown", h); return () => window.removeEventListener("keydown", h);
  }, []);

  return (
    <div>
      <PageHeader title="Exceptions" description="Flags raised by configurable rules for human review. An exception is not a finding of wrongdoing."
        actions={<>
          <div className="flex rounded-md border p-0.5 text-xs">{(["queue", "rates"] as const).map((t) =>
            <button key={t} onClick={() => setTab(t)} className={`rounded px-3 py-1 ${tab === t ? "bg-primary text-primary-foreground" : ""}`}>{t === "queue" ? "Review queue" : "Normalised rates"}</button>)}</div>
          <Button variant="outline" size="sm" asChild><Link href="/exceptions/rules"><SlidersHorizontal />Rules</Link></Button></>} />
      {tab === "rates" ? <Rates /> : <>
        <Card className="mb-4 grid grid-cols-2 gap-3 p-4 md:grid-cols-6">
          <Field label="Status"><Select value={f.status} onChange={set("status")}>
            <option value="unreviewed,under_investigation">Open (unreviewed + investigating)</option><option value="">All</option>
            {Object.entries(STATUS_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</Select></Field>
          <Field label="Severity"><Select value={f.severity} onChange={set("severity")}><option value="">Any</option>
            {["critical", "high", "medium", "low"].map((s) => <option key={s} value={s}>{label(s)}</option>)}</Select></Field>
          <Field label="Rule"><Select value={f.rule} onChange={set("rule")}><option value="">Any</option>
            {(rules.data?.items ?? []).map((r: any) => <option key={r.code} value={r.code}>{r.name}</option>)}</Select></Field>
          <Field label="Operator"><Input value={f.operator} onChange={set("operator")} /></Field>
          <Field label="From"><Input type="date" value={f.date_from} onChange={set("date_from")} /></Field>
          <Field label="To"><Input type="date" value={f.date_to} onChange={set("date_to")} /></Field>
        </Card>
        <div className="flex gap-4">
          <Card className="min-w-0 flex-1">
            {list.data && <div className="flex flex-wrap gap-x-6 border-b px-4 py-2.5 text-xs text-muted-foreground">
              <span><b className="text-foreground">{list.data.total}</b> exceptions</span>
              <span>Flagged value <b className="text-foreground">{aud(list.data.flagged_value_cents)}</b> (not a loss)</span></div>}
            {list.error ? <div className="p-4"><ErrorState error={list.error} /></div> : list.loading && !list.data ? <Loading /> :
              (list.data?.items ?? []).length === 0 ? <EmptyState title="No exceptions match">Adjust filters or check rule availability.</EmptyState> : (
              <Table><THead><TR><TH>Occurred</TH><TH>ID</TH><TH>Rule</TH><TH>Severity</TH><TH>Score</TH><TH>Register</TH><TH>Operator</TH><TH className="text-right">Amount</TH><TH>Data</TH><TH>Status</TH></TR></THead>
                <TBody>{list.data.items.map((x: any) => (
                  <TR key={x.id} data-selected={selected === x.id} className="cursor-pointer" onClick={() => setSelected(x.id)}>
                    <TD className="whitespace-nowrap text-xs tabular">{dateTime(x.occurred_at, tz, false)}</TD>
                    <TD className="font-mono text-xs">{x.public_id}</TD><TD className="text-xs">{x.rule_name}</TD>
                    <TD><SeverityBadge s={x.severity} /></TD><TD className="tabular text-xs">{x.score}</TD>
                    <TD className="text-xs">{x.register_name ?? "—"}</TD><TD className="text-xs">{x.operator_ref ?? "—"}</TD>
                    <TD className="text-right tabular">{aud(x.amount_cents)}</TD>
                    <TD><Badge variant={x.data_completeness === "complete" ? "success" : "medium"}>{label(x.data_completeness)}</Badge></TD>
                    <TD><ReviewStatus s={x.status} /></TD></TR>))}</TBody></Table>)}
            {list.data && list.data.total > 50 && <div className="flex justify-between border-t px-4 py-2 text-xs"><span>Page {page} of {Math.ceil(list.data.total / 50)}</span>
              <div className="flex gap-2"><Button size="sm" variant="outline" disabled={page === 1} onClick={() => setPage(page - 1)}>Previous</Button>
                <Button size="sm" variant="outline" disabled={page * 50 >= list.data.total} onClick={() => setPage(page + 1)}>Next</Button></div></div>}
          </Card>
          {selected && <ExceptionPane id={selected} tz={tz} canReview={can("exceptions.review")} canFinalize={can("exceptions.finalize")}
                                      onClose={() => setSelected(null)} onChanged={list.reload} />}
        </div></>}
    </div>
  );
}

function ExceptionPane({ id, tz, canReview, canFinalize, onClose, onChanged }:
  { id: number; tz: string; canReview: boolean; canFinalize: boolean; onClose: () => void; onChanged: () => void }) {
  const d = useApi<any>(`/api/exceptions/${id}`);
  const tx = useApi<any>(d.data?.transaction ? `/api/transactions/${d.data.transaction.id}` : null);
  const [status, setStatus] = useState("under_investigation");
  const [note, setNote] = useState("");
  const [loss, setLoss] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    setBusy(true); setErr(null);
    try {
      await api(`/api/exceptions/${id}/review`, { json: { status, note: note || null, substantiated_loss: status === "substantiated_policy_breach" ? loss || null : null } });
      setNote(""); setLoss(""); d.reload(); onChanged();
    } catch (e) { setErr(e instanceof Error ? e.message : String(e)); } finally { setBusy(false); }
  };
  const x = d.data?.exception;
  return (
    <Card className="sticky top-20 h-[calc(100vh-6rem)] w-[480px] shrink-0 overflow-y-auto">
      <div className="sticky top-0 z-10 flex items-center justify-between border-b bg-card px-4 py-2.5">
        <div className="text-sm font-semibold">{x?.public_id ?? "Exception"}</div>
        <button onClick={onClose} aria-label="Close" className="rounded p-1 hover:bg-muted"><X className="size-4" /></button></div>
      {d.error ? <div className="p-4"><ErrorState error={d.error} /></div> : !x ? <Loading /> : (
        <div className="space-y-4 p-4 text-sm">
          <div className="flex flex-wrap gap-2"><SeverityBadge s={x.severity} /><ReviewStatus s={x.status} /><Badge variant="outline">Score {x.score}/100</Badge>
            <Badge variant={x.data_completeness === "complete" ? "success" : "medium"}>Data {x.data_completeness}</Badge></div>
          <p className="leading-relaxed">{x.explanation}</p>
          <AddToCase type="exception" id={x.id} locationId={x.location_id} defaultTitle={`${x.rule_name ?? "Exception"} ${x.public_id}`} onDone={() => { d.reload(); onChanged(); }} />
          <div><h4 className="mb-1 text-xs font-semibold uppercase text-muted-foreground">Why this score</h4>
            <ul className="space-y-0.5 text-xs">{x.score_breakdown.filter((b: any) => b.points > 0).map((b: any, i: number) =>
              <li key={i} className="flex justify-between"><span>{b.reason}</span><span className="tabular">+{b.points}</span></li>)}</ul>
            <p className="mt-1 text-[11px] text-muted-foreground">The score ranks events for review. It is not an assessment of any person.</p></div>
          {x.missing_data.length > 0 && <div className="rounded-md bg-warning/10 p-2 text-xs text-warning"><b>Data limitations:</b> {x.missing_data.join("; ")}</div>}
          {d.data.transaction && <Link className="text-xs text-primary" href={`/transactions?q=${d.data.transaction.external_id}`}>Open transaction {d.data.transaction.external_id}</Link>}
          <section><h4 className="mb-2 text-xs font-semibold uppercase text-muted-foreground">Linked footage</h4>
            {d.data.video ? <VideoEvidence video={d.data.video} tz={tz} onChanged={d.reload}
              context={{ exceptionId: x.id, transactionId: d.data.transaction?.id, eventId: d.data.event?.id }} /> : <p className="text-xs text-muted-foreground">No register-linked event.</p>}</section>
          {tx.data && <section><h4 className="mb-2 text-xs font-semibold uppercase text-muted-foreground">Transaction lifecycle</h4><EventTimeline events={tx.data.events} tz={tz} /></section>}
          <section><h4 className="mb-2 text-xs font-semibold uppercase text-muted-foreground">Review history</h4>
            {d.data.reviews.length === 0 ? <p className="text-xs text-muted-foreground">Not yet reviewed.</p> :
              <ol className="space-y-1 text-xs">{d.data.reviews.map((r: any) => <li key={r.id} className="rounded border p-2">
                <div className="flex justify-between"><span>{STATUS_LABEL[r.from_status]} → <b>{STATUS_LABEL[r.to_status]}</b></span><span className="text-muted-foreground">{dateTime(r.created_at, tz, false)}</span></div>
                {r.note && <div className="mt-1 text-muted-foreground">{r.note}</div>}
                {r.substantiated_loss_cents != null && <div className="mt-1">Substantiated loss: {aud(r.substantiated_loss_cents)}</div>}</li>)}</ol>}</section>
          {canReview && <section className="space-y-2 rounded-md border p-3"><h4 className="text-xs font-semibold uppercase text-muted-foreground">Record review</h4>
            <Select value={status} onChange={(e) => setStatus(e.target.value)} aria-label="Outcome">
              {Object.entries(STATUS_LABEL).filter(([k]) => k !== "substantiated_policy_breach" || canFinalize).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</Select>
            <Textarea placeholder={status === "substantiated_policy_breach" ? "Required: evidence reviewed and basis for the finding" : "Note (required for an outcome)"} value={note} onChange={(e) => setNote(e.target.value)} />
            {status === "substantiated_policy_breach" && <>
              <Field label="Substantiated loss in AUD (optional)"><Input inputMode="decimal" value={loss} onChange={(e) => setLoss(e.target.value)} placeholder="0.00" /></Field>
              <p className="text-[11px] text-muted-foreground">Adverse findings require authorised human review. StoreVision never takes disciplinary action automatically. Follow your workplace procedures and give the employee an opportunity to respond.</p></>}
            {err && <p className="text-xs text-destructive">{err}</p>}
            <Button size="sm" onClick={submit} disabled={busy}>Save review</Button></section>}
        </div>)}
    </Card>
  );
}

function Rates() {
  const { locationId } = useSession();
  const [by, setBy] = useState("register");
  const r = useApi<any>(`/api/exceptions/rates${qs({ group_by: by, location_id: locationId })}`);
  return (
    <Card><CardHeader className="flex-row items-center justify-between"><CardTitle>Exceptions per 100 transactions — last 30 days</CardTitle>
      <Select className="h-8 w-40" value={by} onChange={(e) => setBy(e.target.value)}><option value="register">By register</option><option value="operator">By operator</option></Select></CardHeader>
      <CardContent>
        <p className="mb-3 text-xs text-muted-foreground">{r.data?.note}</p>
        {r.error ? <ErrorState error={r.error} /> : !r.data ? <Loading /> : (
          <Table><THead><TR><TH>{by === "register" ? "Register" : "Operator"}</TH><TH className="text-right">Transactions</TH><TH className="text-right">Exceptions</TH><TH className="text-right">Per 100</TH><TH /></TR></THead>
            <TBody>{r.data.items.map((i: any) => <TR key={String(i.key)}><TD>{i.label}</TD><TD className="text-right tabular">{i.transactions}</TD>
              <TD className="text-right tabular">{i.exceptions}</TD><TD className="text-right tabular">{i.per_100_transactions ?? "—"}</TD>
              <TD>{i.low_volume && <Badge variant="secondary">Low volume — unreliable</Badge>}</TD></TR>)}</TBody></Table>)}
      </CardContent></Card>
  );
}

export default function ExceptionsPage() { return <Suspense><ExceptionsInner /></Suspense>; }
