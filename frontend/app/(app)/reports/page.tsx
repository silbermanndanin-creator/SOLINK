"use client";
import { useEffect, useState } from "react";
import { Download } from "lucide-react";
import { PageHeader } from "@/components/app-shell";
import { SeverityBadge, Stat, STATUS_LABEL } from "@/components/domain";
import { FINDING_LABEL } from "@/components/cases";
import { useSession } from "@/components/session";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Field, Input, Select } from "@/components/ui/input";
import { EmptyState, ErrorState, Loading } from "@/components/ui/states";
import { Table, TBody, TD, TH, THead, TR } from "@/components/ui/table";
import { qs } from "@/lib/api";
import { addDays, aud, localDate } from "@/lib/format";
import { useApi } from "@/lib/hooks";

export default function Reports() {
  const { me, locationId, tz } = useSession();
  const [loc, setLoc] = useState<number | null>(locationId ?? me.locations[0]?.id ?? null);
  const [date, setDate] = useState(addDays(localDate(new Date(), tz), -1));
  const [days, setDays] = useState(1);
  useEffect(() => { if (locationId) setLoc(locationId); }, [locationId]);
  const params = qs({ location_id: loc, date, days });
  const r = useApi<any>(loc ? `/api/reports/exceptions${params}` : null);
  const rep = r.data;
  return (
    <div>
      <PageHeader title="Reports" description="Daily exception summaries and loss-prevention reports. Suspicious activity is reported separately from verified losses."
        actions={rep && <Button variant="outline" size="sm" asChild><a href={`/api/reports/exceptions${params}&format=text`} download="storevision-report.txt"><Download />Download text</a></Button>} />
      <Card className="mb-4 flex flex-wrap gap-3 p-4">
        <Field label="Location"><Select value={loc ?? ""} onChange={(e) => setLoc(Number(e.target.value))}>{me.locations.map((l) => <option key={l.id} value={l.id}>{l.name}</option>)}</Select></Field>
        <Field label="Report"><Select value={days} onChange={(e) => setDays(Number(e.target.value))}><option value={1}>Daily exception summary</option><option value={7}>Weekly loss prevention (7 days)</option></Select></Field>
        <Field label={days === 1 ? "Date" : "Start date"}><Input type="date" value={date} onChange={(e) => setDate(e.target.value)} /></Field>
      </Card>
      {!loc ? <EmptyState title="Select a location" /> : r.error ? <ErrorState error={r.error} /> : !rep ? <Loading /> : (
        <div className="space-y-4">
          <p className="text-sm text-muted-foreground">{rep.location.name} · {rep.period_start_local}{rep.period_end_local !== rep.period_start_local && ` – ${rep.period_end_local}`} ({rep.location.timezone})</p>
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-7">
            <Stat title="Total sales" value={aud(rep.totals.sales_cents)} /><Stat title="Transactions" value={rep.totals.transactions} />
            <Stat title="Cash sales" value={aud(rep.totals.cash_sales_cents)} /><Stat title="Card sales" value={aud(rep.totals.card_sales_cents)} />
            <Stat title="Refunds" value={aud(rep.totals.refund_cents)} sub={`${rep.totals.refund_count} refunds`} />
            <Stat title="Voids & deletions" value={rep.totals.void_and_deleted_count} sub={aud(rep.totals.void_and_deleted_value_cents)} />
            <Stat title="Discounts" value={aud(rep.totals.discount_cents)} /></div>
          <div className="grid gap-4 lg:grid-cols-2">
            <Card className="border-warning/40"><CardHeader><CardTitle>Suspicious activity</CardTitle><CardDescription>{rep.suspicious_activity.note}</CardDescription></CardHeader>
              <CardContent><div className="text-2xl font-semibold tabular">{aud(rep.suspicious_activity.flagged_value_cents)}</div>
                <div className="mt-1 text-xs text-muted-foreground">{rep.exceptions.total} exceptions · {rep.exceptions.reviewed} reviewed · {rep.exceptions.unreviewed} unreviewed · {rep.exceptions.under_investigation} under investigation</div></CardContent></Card>
            <Card className="border-destructive/40"><CardHeader><CardTitle>Verified losses</CardTitle><CardDescription>{rep.verified_losses.note}</CardDescription></CardHeader>
              <CardContent><div className="text-2xl font-semibold tabular">{aud(rep.verified_losses.substantiated_loss_cents)}</div>
                {rep.investigations && <div className="mt-1 text-xs text-muted-foreground">Plus {aud(rep.investigations.case_substantiated_loss_cents)} recorded on investigations resolved in this period</div>}</CardContent></Card></div>
          {rep.investigations && <Card><CardHeader><CardTitle>Investigations</CardTitle><CardDescription>{rep.investigations.note}</CardDescription></CardHeader>
            <CardContent className="flex flex-wrap gap-x-8 gap-y-2 text-sm">
              <span>Opened <b className="tabular">{rep.investigations.opened}</b></span><span>Resolved <b className="tabular">{rep.investigations.resolved}</b></span>
              <span>Open now <b className="tabular">{rep.investigations.open_at_report_time}</b></span>
              {Object.entries(rep.investigations.resolved_by_finding ?? {}).map(([k, v]) => <span key={k} className="text-muted-foreground">{FINDING_LABEL[k] ?? k}: <b className="text-foreground">{v as number}</b></span>)}
            </CardContent></Card>}
          <div className="grid gap-4 lg:grid-cols-3">
            <Card className="lg:col-span-2"><CardHeader><CardTitle>Exceptions by rule</CardTitle></CardHeader><CardContent className="p-0">
              {rep.exceptions.by_rule.length === 0 ? <EmptyState title="No exceptions" /> : <Table><THead><TR><TH>Rule</TH><TH>Severity</TH><TH className="text-right">Count</TH><TH className="text-right">Unreviewed</TH></TR></THead>
                <TBody>{rep.exceptions.by_rule.map((x: any) => <TR key={x.code + x.severity}><TD>{x.name}</TD><TD><SeverityBadge s={x.severity} /></TD><TD className="text-right tabular">{x.count}</TD><TD className="text-right tabular">{x.unreviewed}</TD></TR>)}</TBody></Table>}</CardContent></Card>
            <Card><CardHeader><CardTitle>Review outcomes</CardTitle></CardHeader><CardContent><ul className="space-y-1 text-sm">{Object.entries(rep.exceptions.by_status).map(([k, v]) =>
              <li key={k} className="flex justify-between"><span>{STATUS_LABEL[k] ?? k}</span><span className="tabular">{v as number}</span></li>)}</ul>
              <h4 className="mb-1 mt-4 text-xs font-semibold uppercase text-muted-foreground">Camera availability</h4>
              <ul className="space-y-1 text-sm">{rep.camera_availability.map((c: any) => <li key={c.camera_id} className="flex justify-between"><span className="truncate">{c.name}</span>
                <span className="tabular">{c.uptime_fraction == null ? "no data" : `${(c.uptime_fraction * 100).toFixed(1)}%`}</span></li>)}</ul></CardContent></Card></div>
        </div>)}
      <Comparison date={date} days={days} />
    </div>
  );
}

const pct = (f: number | null | undefined) => f == null ? "—" : `${(f * 100).toFixed(1)}%`;

/** Side-by-side figures for every location the user can access. */
function Comparison({ date, days }: { date: string; days: number }) {
  const { me } = useSession();
  const params = qs({ date, days });
  const r = useApi<any>(me.locations.length > 1 ? `/api/reports/comparison${params}` : null);
  if (me.locations.length < 2) return null;
  return <Card className="mt-6"><CardHeader className="flex-row items-start justify-between space-y-0">
    <div><CardTitle>Location comparison</CardTitle><CardDescription>All locations you can access, same period. Flagged value is under review and is not a loss.</CardDescription></div>
    <Button variant="outline" size="sm" asChild><a href={`/api/reports/comparison${params}&format=csv`}><Download />CSV</a></Button></CardHeader>
    <CardContent className="overflow-x-auto p-0">{r.error ? <div className="p-4"><ErrorState error={r.error} /></div> : !r.data ? <Loading /> :
      <Table data-testid="comparison"><THead><TR><TH>Location</TH><TH className="text-right">Sales</TH><TH className="text-right">Transactions</TH><TH className="text-right">Cash</TH>
        <TH className="text-right">Refunds</TH><TH className="text-right">Voids/deletions</TH><TH className="text-right">Discounts</TH><TH className="text-right">Exceptions</TH>
        <TH className="text-right">per 100 tx</TH><TH className="text-right">Reviewed</TH><TH className="text-right">Flagged (not loss)</TH><TH className="text-right">Verified loss</TH>
        <TH className="text-right">Open cases</TH><TH className="text-right">Camera uptime</TH></TR></THead>
        <TBody>{r.data.rows.map((x: any) => <TR key={x.location_id}><TD className="whitespace-nowrap">{x.location}</TD>
          <TD className="text-right tabular">{aud(x.sales_cents)}</TD><TD className="text-right tabular">{x.transactions}</TD><TD className="text-right tabular">{aud(x.cash_sales_cents)}</TD>
          <TD className="text-right tabular">{aud(x.refund_cents)}</TD><TD className="text-right tabular">{x.void_and_deleted_count}</TD><TD className="text-right tabular">{aud(x.discount_cents)}</TD>
          <TD className="text-right tabular">{x.exceptions}</TD><TD className="text-right tabular">{x.exceptions_per_100_transactions ?? "—"}</TD><TD className="text-right tabular">{pct(x.reviewed_fraction)}</TD>
          <TD className="text-right tabular">{aud(x.flagged_value_cents)}</TD><TD className="text-right tabular">{aud(x.substantiated_loss_cents + x.case_substantiated_loss_cents)}</TD>
          <TD className="text-right tabular">{x.open_investigations}</TD><TD className="text-right tabular">{pct(x.camera_availability)}</TD></TR>)}</TBody></Table>}
    </CardContent></Card>;
}
