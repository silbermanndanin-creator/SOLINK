"use client";
import Link from "next/link";
import { useState } from "react";
import { Bar, BarChart, CartesianGrid, Line, ComposedChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { Camera, ShieldAlert } from "lucide-react";
import { PageHeader } from "@/components/app-shell";
import { ReviewStatus, SeverityBadge, Stat } from "@/components/domain";
import { useSession } from "@/components/session";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { EmptyState, ErrorState, Loading } from "@/components/ui/states";
import { qs } from "@/lib/api";
import { aud, dateOnly, dateTime, label } from "@/lib/format";
import { useApi } from "@/lib/hooks";

const tooltipStyle = { background: "hsl(var(--card))", border: "1px solid hsl(var(--border))", borderRadius: 6, fontSize: 12 };

export default function Overview() {
  const { locationId, tz } = useSession();
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const { data, error, loading, reload } = useApi(`/api/dashboard/overview${qs({ location_id: locationId, date_from: from, date_to: to })}`);
  const k = data?.kpis;
  const pay = data?.pos_data?.payment_methods ?? true;
  const disc = data?.pos_data?.discounts ?? true;
  const period = data ? (data.period.date_from === data.period.date_to ? dateOnly(data.period.date_to)
    : `${dateOnly(data.period.date_from)} – ${dateOnly(data.period.date_to)}`) : "";

  return (
    <div>
      <PageHeader title="Overview" description={data ? `${period} · ${data.period.timezone}` : undefined}
        actions={<>
          <Input type="date" aria-label="From date" value={from} onChange={(e) => setFrom(e.target.value)} className="h-8 w-36" />
          <span className="text-xs text-muted-foreground">to</span>
          <Input type="date" aria-label="To date" value={to} onChange={(e) => setTo(e.target.value)} className="h-8 w-36" />
          {(from || to) && <button className="text-xs text-primary" onClick={() => { setFrom(""); setTo(""); }}>Latest day</button>}
        </>} />
      {error ? <ErrorState error={error} onRetry={reload} /> : loading && !data ? <Loading /> : k && (
        <div className="space-y-4">
          {data.contains_demo_data && <p className="text-xs text-warning">Figures below are calculated from synthetic demonstration records.</p>}
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-6">
            <Stat title="Sales (incl. GST)" value={aud(k.sales_cents)} sub={`Avg ${aud(k.average_transaction_cents)}`} />
            <Stat title="Transactions" value={k.transaction_count.toLocaleString("en-AU")} sub={pay ? `${k.cash_transaction_count} cash` : undefined} />
            {pay ? <Stat title="Cash sales" value={aud(k.cash_sales_cents)} sub={k.sales_cents ? `${Math.round((100 * k.cash_sales_cents) / k.sales_cents)}% of sales` : undefined} />
              : <Stat title="Cash sales" value="—" sub="Not in your POS reports (no payment method)" />}
            {pay ? <Stat title="Card sales" value={aud(k.card_sales_cents)} /> : <Stat title="Card sales" value="—" sub="Not in your POS reports" />}
            <Stat title="Deleted / voided" value={`${k.deleted_count} / ${k.voided_count}`} sub={aud(k.deleted_voided_value_cents)} tone={k.deleted_count + k.voided_count ? "warn" : undefined} />
            <Stat title="Refunds" value={aud(k.refund_cents)} sub={`${k.refund_count} refunds`} />
            <Stat title="Open exceptions" value={k.open_exception_count} sub={`${k.exception_count} raised · ${k.exceptions_per_100_transactions ?? "—"} per 100 txns`} tone={k.open_exception_count ? "warn" : "good"} icon={<ShieldAlert className="size-4" />} />
            <Stat title="Flagged value" value={aud(k.flagged_value_cents)} sub="Under review — not a confirmed loss" />
            <Stat title="Substantiated losses" value={aud(k.substantiated_loss_cents)} sub="Recorded by authorised reviewers" />
            {disc ? <Stat title="Discounts" value={aud(k.discount_cents)} /> : <Stat title="Discounts" value="—" sub="Not in your POS reports" />}
            <Stat title="Camera health" value={`${data.camera_health.online}/${data.camera_health.total}`} sub={data.camera_health.offline ? `${data.camera_health.offline} offline` : "All reporting"} tone={data.camera_health.offline ? "bad" : "good"} icon={<Camera className="size-4" />} />
            <Stat title="GST reported by POS" value={aud(k.gst_reported_cents)} />
          </div>

          <div className="grid gap-4 xl:grid-cols-3">
            <Card className="xl:col-span-2">
              <CardHeader><CardTitle>Transactions by hour</CardTitle><CardDescription>Completed sales, local time</CardDescription></CardHeader>
              <CardContent className="h-64">
                <ResponsiveContainer>
                  <ComposedChart data={data.hourly.filter((h: any) => h.hour >= 9 && h.hour <= 22)}>
                    <CartesianGrid strokeDasharray="3 3" stroke="hsl(var(--border))" vertical={false} />
                    <XAxis dataKey="label" fontSize={11} stroke="hsl(var(--muted-foreground))" />
                    <YAxis yAxisId="l" fontSize={11} stroke="hsl(var(--muted-foreground))" />
                    <YAxis yAxisId="r" orientation="right" fontSize={11} stroke="hsl(var(--muted-foreground))" tickFormatter={(v) => `$${Math.round(v / 100)}`} />
                    <Tooltip contentStyle={tooltipStyle} formatter={(v: number, n: string) => (n === "Sales" ? aud(v) : v)} />
                    <Bar yAxisId="l" dataKey="transactions" name="Transactions" fill="hsl(var(--primary))" radius={[3, 3, 0, 0]} />
                    <Line yAxisId="r" dataKey="sales_cents" name="Sales" stroke="hsl(var(--warning))" dot={false} strokeWidth={2} />
                  </ComposedChart>
                </ResponsiveContainer>
              </CardContent>
            </Card>
            <Card>
              <CardHeader><CardTitle>Weekly exception trend</CardTitle><CardDescription>Exceptions per 100 transactions (volume-normalised)</CardDescription></CardHeader>
              <CardContent className="h-64">
                <ResponsiveContainer>
                  <BarChart data={data.weekly_exceptions}>
                    <CartesianGrid strokeDasharray="3 3" stroke="hsl(var(--border))" vertical={false} />
                    <XAxis dataKey="label" fontSize={11} stroke="hsl(var(--muted-foreground))" />
                    <YAxis fontSize={11} stroke="hsl(var(--muted-foreground))" />
                    <Tooltip contentStyle={tooltipStyle} />
                    <Bar dataKey="exceptions_per_100" name="Per 100 txns" fill="hsl(var(--info))" radius={[3, 3, 0, 0]} />
                  </BarChart>
                </ResponsiveContainer>
              </CardContent>
            </Card>
          </div>

          <div className="grid gap-4 xl:grid-cols-3">
            <Card className="xl:col-span-2">
              <CardHeader className="flex-row items-center justify-between"><CardTitle>Recent exceptions</CardTitle>
                <Link href="/exceptions" className="text-xs text-primary">View all</Link></CardHeader>
              <CardContent className="p-0">
                {data.recent_exceptions.length === 0 ? <EmptyState title="No exceptions in this period" /> : (
                  <ul className="divide-y">
                    {data.recent_exceptions.map((x: any) => (
                      <li key={x.id}><Link href={`/exceptions?id=${x.id}`} className="flex items-center gap-3 px-4 py-2.5 text-sm hover:bg-muted/50">
                        <SeverityBadge s={x.severity} />
                        <div className="min-w-0 flex-1"><div className="truncate font-medium">{x.rule_name}</div>
                          <div className="text-xs text-muted-foreground">{x.register_name ?? "—"} · Op {x.operator_ref ?? "—"} · {dateTime(x.occurred_at, tz, false)}</div></div>
                        <span className="tabular text-sm">{aud(x.amount_cents)}</span><ReviewStatus s={x.status} />
                      </Link></li>))}
                  </ul>)}
              </CardContent>
            </Card>
            <Card>
              <CardHeader><CardTitle>Camera health</CardTitle><CardDescription>Live previews arrive with the Phase 2 media relay</CardDescription></CardHeader>
              <CardContent>
                {data.camera_health.total === 0 ? <EmptyState title="No cameras registered" /> : (
                  <ul className="space-y-1.5">{data.camera_health.cameras.map((c: any) => (
                    <li key={c.id} className="flex items-center justify-between gap-2 text-sm">
                      <span className="truncate">{c.name}</span>
                      <Badge variant={c.status === "online" ? "success" : c.status === "offline" ? "high" : "secondary"}>{label(c.status)}</Badge>
                    </li>))}</ul>)}
              </CardContent>
            </Card>
          </div>
        </div>
      )}
    </div>
  );
}
