"use client";
import Link from "next/link";
import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import { ArrowDown, ArrowUp, Download, Keyboard, Save, X } from "lucide-react";
import { PageHeader } from "@/components/app-shell";
import { EventTimeline, Receipt, ReviewStatus, SeverityBadge, TxStatus, VideoEvidence } from "@/components/domain";
import { AddToCase } from "@/components/cases";
import { useSession } from "@/components/session";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Field, Input, Select } from "@/components/ui/input";
import { EmptyState, ErrorState, Loading } from "@/components/ui/states";
import { Table, TBody, TD, TH, THead, TR } from "@/components/ui/table";
import { api, qs } from "@/lib/api";
import { aud, dateTime, label } from "@/lib/format";
import { useApi } from "@/lib/hooks";

const EMPTY: Record<string, string> = {
  date_from: "", date_to: "", time_from: "", time_to: "", register_id: "", operator: "", payment_method: "", status: "",
  transaction_type: "", amount_min: "", amount_max: "", product: "", discount_min: "", refund_min: "",
  exception_rule: "", exception_status: "", has_exceptions: "", q: "",
};

export default function TransactionsPage() { return <Suspense><Transactions /></Suspense>; }

function Transactions() {
  const { locationId, tz, can } = useSession();
  const sp = useSearchParams();
  const initial: Record<string, string> = { ...EMPTY, q: sp.get("q") ?? "" };
  const [draft, setDraft] = useState(initial);
  const [filters, setFilters] = useState(initial);
  const [sort, setSort] = useState({ key: "time", dir: "desc" });
  const [page, setPage] = useState(1);
  const [selected, setSelected] = useState<number | null>(null);
  const [cursor, setCursor] = useState(0);
  const searchRef = useRef<HTMLInputElement>(null);
  const params = useMemo(() => ({ ...filters, location_id: locationId, sort: sort.key, direction: sort.dir, page, page_size: 50 }),
    [filters, locationId, sort, page]);
  const list = useApi(`/api/transactions${qs(params)}`);
  const regs = useApi<any[]>(`/api/registers${qs({ location_id: locationId })}`);
  const rules = useApi<any>("/api/rules");
  const saved = useApi<any[]>("/api/transactions/saved-searches");
  const items: any[] = list.data?.items ?? [];

  const apply = () => { setFilters({ ...draft }); setPage(1); };
  const reset = () => { setDraft({ ...EMPTY }); setFilters({ ...EMPTY }); setPage(1); };
  const toggleSort = (key: string) => setSort((s) => ({ key, dir: s.key === key && s.dir === "desc" ? "asc" : "desc" }));

  const onKey = useCallback((e: KeyboardEvent) => {
    const tag = (e.target as HTMLElement)?.tagName;
    if (["INPUT", "SELECT", "TEXTAREA"].includes(tag)) { if (e.key === "Escape") (e.target as HTMLElement).blur(); return; }
    if (e.key === "j" || e.key === "ArrowDown") { e.preventDefault(); setCursor((c) => Math.min(items.length - 1, c + 1)); }
    else if (e.key === "k" || e.key === "ArrowUp") { e.preventDefault(); setCursor((c) => Math.max(0, c - 1)); }
    else if (e.key === "Enter" && items[cursor]) setSelected(items[cursor].id);
    else if (e.key === "Escape") setSelected(null);
    else if (e.key === "/") { e.preventDefault(); searchRef.current?.focus(); }
    else if (e.key === "n" && list.data && page * 50 < list.data.total) setPage((p) => p + 1);
    else if (e.key === "p" && page > 1) setPage((p) => p - 1);
  }, [items, cursor, page, list.data]);
  useEffect(() => { window.addEventListener("keydown", onKey); return () => window.removeEventListener("keydown", onKey); }, [onKey]);
  useEffect(() => { setCursor(0); }, [list.data]);
  useEffect(() => { if (selected !== null && items[cursor]) setSelected(items[cursor].id); /* follow cursor when pane open */ // eslint-disable-next-line
  }, [cursor]);

  const saveSearch = async () => {
    const name = window.prompt("Name for this saved search");
    if (!name) return;
    await api("/api/transactions/saved-searches", { json: { name, filters: Object.fromEntries(Object.entries(filters).filter(([, v]) => v)) } });
    saved.reload();
  };
  const exportUrl = `/api/transactions/export.csv${qs({ ...filters, location_id: locationId })}`;
  const set = (k: string) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) => setDraft({ ...draft, [k]: e.target.value });
  const SortH = ({ k, children, className }: { k: string; children: React.ReactNode; className?: string }) => (
    <TH className={className}><button className="inline-flex items-center gap-1" onClick={() => toggleSort(k)} aria-label={`Sort by ${k}`}>{children}
      {sort.key === k && (sort.dir === "desc" ? <ArrowDown className="size-3" /> : <ArrowUp className="size-3" />)}</button></TH>);

  return (
    <div>
      <PageHeader title="Transactions" description="Search POS records and review linked footage without leaving the page."
        actions={<>
          <span className="hidden items-center gap-1 text-xs text-muted-foreground lg:flex"><Keyboard className="size-3.5" />j/k move · Enter open · Esc close · / search · n/p page</span>
          <Button variant="outline" size="sm" onClick={saveSearch}><Save />Save search</Button>
          {can("transactions.export") && <Button variant="outline" size="sm" asChild><a href={exportUrl}><Download />Export CSV</a></Button>}
        </>} />
      <Card className="mb-4 p-4">
        <form onSubmit={(e) => { e.preventDefault(); apply(); }} className="grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-8">
          <Field label="Transaction / order"><Input ref={searchRef} value={draft.q} onChange={set("q")} placeholder="ID…" /></Field>
          <Field label="From date"><Input type="date" value={draft.date_from} onChange={set("date_from")} /></Field>
          <Field label="To date"><Input type="date" value={draft.date_to} onChange={set("date_to")} /></Field>
          <Field label="From time"><Input type="time" value={draft.time_from} onChange={set("time_from")} /></Field>
          <Field label="To time"><Input type="time" value={draft.time_to} onChange={set("time_to")} /></Field>
          <Field label="Register"><Select value={draft.register_id} onChange={set("register_id")}><option value="">Any</option>
            {(regs.data ?? []).map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}</Select></Field>
          <Field label="Operator"><Input value={draft.operator} onChange={set("operator")} placeholder="e.g. E107" /></Field>
          <Field label="Payment"><Select value={draft.payment_method} onChange={set("payment_method")}><option value="">Any</option>
            {["cash", "card", "mixed", "other"].map((p) => <option key={p} value={p}>{label(p)}</option>)}</Select></Field>
          <Field label="Status"><Select value={draft.status} onChange={set("status")}><option value="">Any</option>
            {["completed", "deleted", "voided", "refunded", "partially_refunded", "open"].map((s) => <option key={s} value={s}>{label(s)}</option>)}</Select></Field>
          <Field label="Type"><Select value={draft.transaction_type} onChange={set("transaction_type")}><option value="">Any</option>
            {["sale", "no_sale"].map((s) => <option key={s} value={s}>{label(s)}</option>)}</Select></Field>
          <Field label="Min amount ($)"><Input inputMode="decimal" value={draft.amount_min} onChange={set("amount_min")} /></Field>
          <Field label="Max amount ($)"><Input inputMode="decimal" value={draft.amount_max} onChange={set("amount_max")} /></Field>
          <Field label="Product"><Input value={draft.product} onChange={set("product")} placeholder="Chicken…" /></Field>
          <Field label="Min discount ($)"><Input inputMode="decimal" value={draft.discount_min} onChange={set("discount_min")} /></Field>
          <Field label="Min refund ($)"><Input inputMode="decimal" value={draft.refund_min} onChange={set("refund_min")} /></Field>
          <Field label="Exception type"><Select value={draft.exception_rule} onChange={set("exception_rule")}><option value="">Any</option>
            {(rules.data?.items ?? []).map((r: any) => <option key={r.code} value={r.code}>{r.name}</option>)}</Select></Field>
          <Field label="Investigation status"><Select value={draft.exception_status} onChange={set("exception_status")}><option value="">Any</option>
            {["unreviewed", "under_investigation", "legitimate", "operational_error", "substantiated_policy_breach", "insufficient_evidence"].map((s) => <option key={s} value={s}>{label(s)}</option>)}</Select></Field>
          <Field label="Has exceptions"><Select value={draft.has_exceptions} onChange={set("has_exceptions")}><option value="">Any</option>
            <option value="true">Yes</option><option value="false">No</option></Select></Field>
          <div className="col-span-2 flex items-end gap-2 md:col-span-4 xl:col-span-6">
            <Button type="submit" size="sm">Search</Button><Button type="button" variant="ghost" size="sm" onClick={reset}>Clear</Button>
            {(saved.data ?? []).length > 0 && <Select className="h-8 w-56" value="" aria-label="Saved searches" onChange={(e) => {
              const s = saved.data!.find((x) => String(x.id) === e.target.value);
              if (s) { const f = { ...EMPTY, ...s.filters }; setDraft(f); setFilters(f); setPage(1); }
            }}><option value="">Saved searches…</option>{saved.data!.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}</Select>}
          </div>
        </form>
      </Card>

      <div className="flex gap-4">
        <Card className="min-w-0 flex-1">
          {list.data && <div className="flex flex-wrap gap-x-6 gap-y-1 border-b px-4 py-2.5 text-xs text-muted-foreground">
            <span><b className="text-foreground">{list.data.total.toLocaleString("en-AU")}</b> transactions</span>
            <span>Total value <b className="text-foreground">{aud(list.data.total_value_cents)}</b></span>
            <span><b className="text-foreground">{list.data.exception_count}</b> exceptions</span></div>}
          {list.error ? <div className="p-4"><ErrorState error={list.error} onRetry={list.reload} /></div>
            : list.loading && !list.data ? <Loading /> : items.length === 0 ? <EmptyState title="No transactions match these filters" /> : (
            <Table>
              <THead><TR><SortH k="time">Time</SortH><SortH k="external_id">Transaction</SortH><SortH k="register">Register</SortH>
                <SortH k="operator">Operator</SortH><SortH k="payment_method">Payment</SortH><SortH k="status">Status</SortH>
                <SortH k="amount" className="text-right">Amount</SortH><TH>Flags</TH></TR></THead>
              <TBody>{items.map((t, i) => (
                <TR key={t.id} data-selected={selected === t.id || cursor === i} className="cursor-pointer"
                    onClick={() => { setCursor(i); setSelected(t.id); }}>
                  <TD className="tabular whitespace-nowrap text-xs">{dateTime(t.first_event_at, tz)}</TD>
                  <TD className="font-mono text-xs">{t.external_id}</TD><TD className="text-xs">{t.register_name ?? "—"}</TD>
                  <TD className="text-xs">{t.operator_ref ?? "—"}</TD><TD className="text-xs">{label(t.payment_method)}</TD>
                  <TD><TxStatus s={t.status} /></TD><TD className="tabular text-right">{aud(t.gross_cents)}</TD>
                  <TD>{t.exception_count > 0 && <span className="rounded bg-warning/15 px-1.5 text-xs font-medium text-warning">{t.exception_count}</span>}</TD>
                </TR>))}</TBody>
            </Table>)}
          {list.data && list.data.total > 50 && <div className="flex items-center justify-between border-t px-4 py-2 text-xs">
            <span>Page {page} of {Math.ceil(list.data.total / 50)}</span>
            <div className="flex gap-2"><Button size="sm" variant="outline" disabled={page === 1} onClick={() => setPage(page - 1)}>Previous</Button>
              <Button size="sm" variant="outline" disabled={page * 50 >= list.data.total} onClick={() => setPage(page + 1)}>Next</Button></div></div>}
        </Card>
        {selected !== null && <TransactionPane id={selected} tz={tz} onClose={() => setSelected(null)} />}
      </div>
    </div>
  );
}

function TransactionPane({ id, tz, onClose }: { id: number; tz: string; onClose: () => void }) {
  const { can } = useSession();
  const detail = useApi<any>(`/api/transactions/${id}`);
  const [eventId, setEventId] = useState<number | null>(null);
  useEffect(() => { setEventId(null); }, [id]);
  const evs: any[] = detail.data?.events ?? [];
  const focus = eventId ?? (evs.find((e) => ["deleted", "voided", "refunded"].includes(e.event_type)) ?? evs[evs.length - 1])?.id;
  const video = useApi<any>(can("video.view") && focus ? `/api/transactions/${id}/playback?event_id=${focus}` : null);
  return (
    <Card className="sticky top-20 h-[calc(100vh-6rem)] w-[460px] shrink-0 overflow-y-auto">
      <div className="sticky top-0 z-10 flex items-center justify-between border-b bg-card px-4 py-2.5">
        <div className="text-sm font-semibold">Transaction {detail.data?.transaction.external_id}</div>
        <button onClick={onClose} aria-label="Close details" className="rounded p-1 hover:bg-muted"><X className="size-4" /></button>
      </div>
      {detail.error ? <div className="p-4"><ErrorState error={detail.error} /></div> : !detail.data ? <Loading /> : (
        <div className="space-y-4 p-4">
          <AddToCase type="transaction" id={detail.data.transaction.id} locationId={detail.data.transaction.location_id}
            defaultTitle={`Review of transaction ${detail.data.transaction.external_id}`} />
          {can("video.view") && <section><h4 className="mb-2 text-xs font-semibold uppercase text-muted-foreground">Linked footage</h4>
            {video.loading ? <Loading label="Resolving recordings…" /> : video.error ? <ErrorState error={video.error} /> : <VideoEvidence video={video.data} tz={tz} onChanged={video.reload}
              context={{ transactionId: detail.data.transaction.id, eventId: video.data?.event?.id }} />}</section>}
          <section><h4 className="mb-2 text-xs font-semibold uppercase text-muted-foreground">Digital receipt</h4><Receipt data={detail.data} tz={tz} /></section>
          <section><h4 className="mb-2 text-xs font-semibold uppercase text-muted-foreground">Lifecycle events <span className="font-normal normal-case">(select to seek)</span></h4>
            <EventTimeline events={evs} tz={tz} onSelect={setEventId} selected={focus} /></section>
          <section><h4 className="mb-2 text-xs font-semibold uppercase text-muted-foreground">Related exceptions</h4>
            {detail.data.exceptions.length === 0 ? <p className="text-xs text-muted-foreground">None</p> : (
              <ul className="space-y-1">{detail.data.exceptions.map((x: any) => (
                <li key={x.id}><Link href={`/exceptions?id=${x.id}`} className="flex items-center gap-2 rounded border px-2 py-1.5 text-xs hover:bg-muted">
                  <SeverityBadge s={x.severity} /><span className="flex-1">{x.rule_name}</span><ReviewStatus s={x.status} /></Link></li>))}</ul>)}</section>
        </div>)}
    </Card>
  );
}
