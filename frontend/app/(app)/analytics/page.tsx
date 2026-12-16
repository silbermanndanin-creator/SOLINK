"use client";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { Bar, CartesianGrid, ComposedChart, Line, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { AlertTriangle, Film, MousePointerSquareDashed, Play, Plus, ScanEye, ShieldCheck, Trash2 } from "lucide-react";
import { PageHeader } from "@/components/app-shell";
import { Stat } from "@/components/domain";
import { useSession } from "@/components/session";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Field, Input, Select } from "@/components/ui/input";
import { EmptyState, ErrorState, Loading } from "@/components/ui/states";
import { Table, TBody, TD, TH, THead, TR } from "@/components/ui/table";
import { api, qs } from "@/lib/api";
import { addDays, dateTime, label, localDate, timeOnly, zonedToUtc } from "@/lib/format";
import { useApi } from "@/lib/hooks";

const tooltipStyle = { background: "hsl(var(--card))", border: "1px solid hsl(var(--border))", borderRadius: 6, fontSize: 12 };
const ZONE_LABEL: Record<string, string> = { occupancy: "Occupancy area", queue: "Queue area", after_hours: "After-hours area", counting_line: "Counting line", table: "Table (dirty-table timing, experimental)", bin: "Bin (overflow and bag changes, experimental)" };
const ZONE_COLOR: Record<string, string> = { occupancy: "#0ea5e9", queue: "#f59e0b", after_hours: "#ef4444", counting_line: "#22c55e", table: "#a855f7", bin: "#dc2626" };
type Tab = "overview" | "detections" | "motion" | "cameras";

export default function AnalyticsPage() {
  const { me, locationId, tz, can } = useSession();
  const [tab, setTab] = useState<Tab>("overview");
  const [loc, setLoc] = useState<number | null>(locationId ?? me.locations[0]?.id ?? null);
  useEffect(() => { if (locationId) setLoc(locationId); }, [locationId]);
  useEffect(() => { if (new URLSearchParams(window.location.search).get("event")) setTab("detections"); }, []);
  const st = useApi<any>(loc ? `/api/analytics/status?location_id=${loc}` : null, [loc]);
  if (!can("analytics.view")) return <EmptyState title="Your role does not include video analytics" />;
  const enabled = (st.data?.cameras ?? []).filter((c: any) => c.analytics_enabled);
  return <div>
    <PageHeader title="Video Analytics" description="On-premises, opt-in counting of people and vehicles from recorded footage. Anonymous: no face recognition, no identification, no tracking between cameras. Detections can be wrong."
      actions={<div role="tablist" className="flex rounded-md border p-0.5 text-xs">{([["overview", "Overview"], ["detections", "Detections"], ["motion", "Motion search"], ["cameras", "Cameras & zones"]] as const).map(([k, v]) =>
        <button key={k} role="tab" aria-selected={tab === k} onClick={() => setTab(k)} className={`rounded px-3 py-1 ${tab === k ? "bg-primary text-primary-foreground" : ""}`}>{v}</button>)}</div>} />
    <Card className="mb-4 flex flex-wrap items-end gap-3 p-4">
      <Field label="Location"><Select value={loc ?? ""} onChange={(e) => setLoc(Number(e.target.value))}>{me.locations.map((l) => <option key={l.id} value={l.id}>{l.name}</option>)}</Select></Field>
      {st.data && <div className="flex flex-wrap items-center gap-2 pb-2 text-xs">
        {st.data.runtime.detector_ready ? <Badge variant="success">Detector ready ({st.data.runtime.detector})</Badge> : <Badge variant="medium">Detection model not installed</Badge>}
        {st.data.runtime.face_detector_ready ? <Badge variant="success">Face blurring ready</Badge> : <Badge variant="outline">Face blurring unavailable</Badge>}
        <span className="text-muted-foreground">{enabled.length} of {st.data.cameras.length} cameras enabled · {st.data.runtime.sample_fps} frames/s sampled</span></div>}
    </Card>
    {st.error ? <ErrorState error={st.error} /> : !st.data || !loc ? <Loading /> :
      tab === "overview" ? <Overview loc={loc} tz={tz} enabledCount={enabled.length} onSetup={() => setTab("cameras")} /> :
      tab === "detections" ? <Detections loc={loc} tz={tz} /> :
      tab === "motion" ? <MotionSearch cams={enabled} tz={tz} /> :
      <Cameras status={st.data} reload={st.reload} />}
  </div>;
}

function Overview({ loc, tz, enabledCount, onSetup }: { loc: number; tz: string; enabledCount: number; onSetup: () => void }) {
  const [day, setDay] = useState(localDate(new Date(), tz));
  const s = useApi<any>(`/api/analytics/summary${qs({ location_id: loc, date: day, bucket_minutes: 15 })}`, [loc, day]);
  if (enabledCount === 0) return <EmptyState title="Analytics is not enabled on any camera here" icon={<ScanEye className="size-6" />}>
    <p>It is off by default. Enable it per camera after checking the privacy conditions.</p><Button className="mt-3" size="sm" onClick={onSetup}>Cameras & zones</Button></EmptyState>;
  const series = s.data?.series ?? [];
  const lines = series.filter((x: any) => x.kind === "counting_line");
  const sum = (k: string) => lines.reduce((a: number, x: any) => a + x.totals[k], 0);
  const peak = Math.max(0, ...series.filter((x: any) => x.kind === "frame" || x.kind === "occupancy").map((x: any) => x.totals.people_max));
  const trim = (b: any[]) => { const i = b.findIndex((r) => r.covered); const j = b.length - [...b].reverse().findIndex((r) => r.covered); return i < 0 ? [] : b.slice(i, j); };
  return <div className="space-y-4">
    <div className="flex items-end gap-3"><Field label="Date"><Input type="date" value={day} max={localDate(new Date(), tz)} onChange={(e) => setDay(e.target.value)} /></Field>
      <Button variant="outline" size="sm" onClick={() => setDay(addDays(day, -1))}>Previous day</Button></div>
    {s.error ? <ErrorState error={s.error} /> : !s.data ? <Loading /> : <>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Stat title="Entries (counting lines)" value={lines.length ? sum("entries") : "—"} sub={lines.length ? undefined : "Draw a counting line"} />
        <Stat title="Exits" value={lines.length ? sum("exits") : "—"} />
        <Stat title="Peak people in view" value={peak} sub="Highest count in one frame" />
        <Stat title="After-hours detections" value={s.data.events.after_hours_person ?? 0} sub="Possible, needs review" />
      </div>
      {series.length === 0 && <EmptyState title="No analysed footage for this day">Analysis runs on recordings made after a camera was enabled, a few minutes behind real time.</EmptyState>}
      <div className="grid gap-4 xl:grid-cols-2">{series.filter((x: any) => x.kind !== "counting_line").map((x: any) => {
        const data = trim(x.buckets);
        return <Card key={`${x.camera_id}-${x.zone_id}`}><CardHeader className="pb-2"><CardTitle className="text-sm">{x.camera_name} · {x.zone_name}</CardTitle>
          <CardDescription>{x.kind === "queue" ? "Average people in the queue area per 15 minutes, with estimated wait (Little's law, rough guide)." : "Average and peak people detected per 15 minutes."}</CardDescription></CardHeader>
          <CardContent className="h-56">{data.length === 0 ? <p className="text-xs text-muted-foreground">No analysed footage.</p> :
            <ResponsiveContainer><ComposedChart data={data}>
              <CartesianGrid strokeDasharray="3 3" stroke="hsl(var(--border))" vertical={false} />
              <XAxis dataKey="t" fontSize={11} stroke="hsl(var(--muted-foreground))" />
              <YAxis yAxisId="l" fontSize={11} stroke="hsl(var(--muted-foreground))" allowDecimals={false} />
              {x.kind === "queue" && <YAxis yAxisId="r" orientation="right" fontSize={11} stroke="hsl(var(--muted-foreground))" unit="m" />}
              <Tooltip contentStyle={tooltipStyle} />
              <Bar yAxisId="l" dataKey="people_max" name="Peak people" fill="hsl(var(--primary) / 0.35)" radius={[3, 3, 0, 0]} />
              <Line yAxisId="l" dataKey="people_avg" name="Average people" stroke="hsl(var(--primary))" dot={false} strokeWidth={2} connectNulls={false} />
              {x.kind === "queue" && <Line yAxisId="r" dataKey="est_wait_minutes" name="Est. wait (min)" stroke="hsl(var(--warning))" dot={false} strokeWidth={2} />}
            </ComposedChart></ResponsiveContainer>}</CardContent></Card>;
      })}</div>
      {(s.data.tables ?? []).length > 0 && <Card><CardHeader className="pb-2"><CardTitle className="text-sm">Tables (experimental)</CardTitle>
        <CardDescription>How long tables stayed not cleared after people left them. Check the footage before relying on a number.</CardDescription></CardHeader><CardContent className="p-0">
        <Table><THead><TR><TH>Table</TH><TH className="text-right">Times left</TH><TH className="text-right">Cleared</TH><TH className="text-right">Avg. to clear</TH><TH className="text-right">Longest</TH><TH className="text-right">Reoccupied first</TH><TH>Now</TH></TR></THead>
          <TBody>{s.data.tables.map((x: any) => <TR key={x.zone_id}><TD>{x.zone_name}<div className="text-xs text-muted-foreground">{x.camera_name}</div></TD>
            <TD className="text-right tabular">{x.marked_clean_at ? x.times_left : "—"}</TD><TD className="text-right tabular">{x.marked_clean_at ? x.cleared : "—"}</TD>
            <TD className="text-right tabular">{x.avg_minutes_to_clear != null ? `${x.avg_minutes_to_clear} min` : "—"}</TD>
            <TD className="text-right tabular">{x.longest_minutes != null ? `${x.longest_minutes} min` : "—"}</TD>
            <TD className="text-right tabular">{x.marked_clean_at ? x.reoccupied : "—"}</TD>
            <TD className="text-xs">{!x.marked_clean_at ? <span className="text-warning">Not marked clean yet</span> : x.not_clear_since ? <span className="text-warning">Not cleared since {timeOnly(x.not_clear_since, tz)}</span> : "OK"}</TD></TR>)}</TBody></Table></CardContent></Card>}
      {(s.data.bins ?? []).length > 0 && <Card><CardHeader className="pb-2"><CardTitle className="text-sm">Bins (experimental)</CardTitle>
        <CardDescription>Rubbish on or around the bin (its fill level inside can't be seen) and likely bag changes (someone at the bin for 30 s or more).</CardDescription></CardHeader><CardContent className="p-0">
        <Table><THead><TR><TH>Bin</TH><TH className="text-right">Times not tidy</TH><TH className="text-right">Avg. to tidy</TH><TH className="text-right">Longest</TH><TH className="text-right">Likely bag changes</TH><TH>Last bag change</TH><TH>Now</TH></TR></THead>
          <TBody>{s.data.bins.map((x: any) => <TR key={x.zone_id}><TD>{x.zone_name}<div className="text-xs text-muted-foreground">{x.camera_name}</div></TD>
            <TD className="text-right tabular">{x.marked_clean_at ? x.times_overflowing : "—"}</TD>
            <TD className="text-right tabular">{x.avg_minutes_to_tidy != null ? `${x.avg_minutes_to_tidy} min` : "—"}</TD>
            <TD className="text-right tabular">{x.longest_minutes != null ? `${x.longest_minutes} min` : "—"}</TD>
            <TD className="text-right tabular">{x.marked_clean_at ? x.bag_changes : "—"}</TD>
            <TD className="text-xs">{x.last_bag_change ? dateTime(x.last_bag_change, tz) : "—"}</TD>
            <TD className="text-xs">{!x.marked_clean_at ? <span className="text-warning">Not marked tidy yet</span> : x.not_tidy_since ? <span className="text-warning">Not tidy since {timeOnly(x.not_tidy_since, tz)}</span> : "OK"}</TD></TR>)}</TBody></Table></CardContent></Card>}
      {lines.length > 0 && <Card><CardHeader className="pb-2"><CardTitle className="text-sm">Counting lines</CardTitle></CardHeader><CardContent className="p-0">
        <Table><THead><TR><TH>Camera</TH><TH>Line</TH><TH className="text-right">Entries</TH><TH className="text-right">Exits</TH></TR></THead>
          <TBody>{lines.map((x: any) => <TR key={x.zone_id}><TD>{x.camera_name}</TD><TD>{x.zone_name}</TD><TD className="text-right tabular">{x.totals.entries}</TD><TD className="text-right tabular">{x.totals.exits}</TD></TR>)}</TBody></Table></CardContent></Card>}
      <ul className="list-disc space-y-0.5 pl-5 text-xs text-muted-foreground">{s.data.notes.map((n: string) => <li key={n}>{n}</li>)}</ul>
    </>}
  </div>;
}

function Detections({ loc, tz }: { loc: number; tz: string }) {
  const { can } = useSession();
  const focus = typeof window !== "undefined" ? Number(new URLSearchParams(window.location.search).get("event")) || null : null;
  const [f, setF] = useState({ event_type: "after_hours_person", review_status: "" });
  const [page, setPage] = useState(1);
  const [thumb, setThumb] = useState<any>(null);
  const ev = useApi<any>(`/api/analytics/events${qs({ location_id: loc, ...f, page, page_size: 50 })}`, [loc, f, page]);
  const review = async (id: number, review_status: string) => { await api(`/api/analytics/events/${id}/review`, { json: { review_status } }); ev.reload(); };
  return <Card>
    <div className="flex flex-wrap items-end gap-3 border-b p-4">
      <Field label="Type"><Select value={f.event_type} onChange={(e) => { setF({ ...f, event_type: e.target.value }); setPage(1); }}>
        <option value="after_hours_person">After hours</option><option value="person">People</option><option value="vehicle">Vehicles</option><option value="table_dirty">Tables not cleared</option><option value="bin_overflow">Bin not tidy</option><option value="bin_service">Bin bag changes</option><option value="">All</option></Select></Field>
      <Field label="Review"><Select value={f.review_status} onChange={(e) => { setF({ ...f, review_status: e.target.value }); setPage(1); }}>
        <option value="">Any</option><option value="unreviewed">Unreviewed</option><option value="valid">Confirmed</option><option value="false_positive">False positive</option></Select></Field>
      <p className="pb-2 text-xs text-muted-foreground">{ev.data?.note}</p>
    </div>
    {ev.error ? <div className="p-4"><ErrorState error={ev.error} /></div> : !ev.data ? <Loading /> : ev.data.items.length === 0 ? <EmptyState title="No detections" /> :
      <Table><THead><TR><TH>When</TH><TH>Detection</TH><TH>Camera / zone</TH><TH className="text-right">Max count</TH><TH className="text-right">Confidence</TH><TH>Review</TH><TH /></TR></THead>
        <TBody>{ev.data.items.map((x: any) => <TR key={x.id} className={focus === x.id ? "bg-muted" : ""}>
          <TD className="whitespace-nowrap text-xs">{dateTime(x.start, tz)}<div className="text-muted-foreground">to {timeOnly(x.end, tz)}</div></TD>
          <TD>{x.event_type === "after_hours_person" ? <span className="inline-flex items-center gap-1 text-destructive"><AlertTriangle className="size-3.5" />{x.label}</span> : x.label}</TD>
          <TD className="text-xs">{x.camera_name}{x.zone_name && <div className="text-muted-foreground">{x.zone_name}</div>}</TD>
          <TD className="text-right tabular">{x.max_count}</TD><TD className="text-right tabular">{x.confidence != null ? `${Math.round(x.confidence * 100)}%` : "—"}</TD>
          <TD>{can("analytics.manage") ? <Select className="h-8 text-xs" value={x.review_status} onChange={(e) => review(x.id, e.target.value)}>
            <option value="unreviewed">Unreviewed</option><option value="valid">Confirmed</option><option value="false_positive">False positive</option></Select> : label(x.review_status)}</TD>
          <TD className="whitespace-nowrap text-right">
            {x.thumbnail_url && can("video.view") && <Button size="sm" variant="ghost" onClick={() => setThumb(x)}>Snapshot</Button>}
            {can("video.view") && <Button size="sm" variant="outline" asChild><Link href={`/playback?camera=${x.camera_id}&t=${encodeURIComponent(x.start)}`}><Play />Footage</Link></Button>}</TD>
        </TR>)}</TBody></Table>}
    {ev.data && ev.data.total > 50 && <div className="flex justify-end gap-2 p-3">
      <Button size="sm" variant="outline" disabled={page <= 1} onClick={() => setPage(page - 1)}>Previous</Button>
      <Button size="sm" variant="outline" disabled={page * 50 >= ev.data.total} onClick={() => setPage(page + 1)}>Next</Button></div>}
    {thumb && <Dialog open onOpenChange={(o) => !o && setThumb(null)}><DialogContent className="max-w-xl" title={`${thumb.label} · ${dateTime(thumb.start, tz)}`}
      description="Faces and heads are blurred in this snapshot. Check the footage before acting on it.">
      <img src={thumb.thumbnail_url} alt="Detection snapshot with faces blurred" className="w-full rounded" /></DialogContent></Dialog>}
  </Card>;
}

/** A camera still with an SVG overlay in normalised (0..1) coordinates. */
function Frame({ cameraId, children, onPoint, onDrag, className = "" }: {
  cameraId: number; children?: React.ReactNode; className?: string;
  onPoint?: (p: [number, number]) => void; onDrag?: (r: { x: number; y: number; w: number; h: number } | null, done: boolean) => void;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const [err, setErr] = useState(false);
  const [start, setStart] = useState<[number, number] | null>(null);
  const [src] = useState(() => `/api/analytics/cameras/${cameraId}/snapshot?ts=${Date.now()}`);
  const pt = (e: React.PointerEvent): [number, number] => {
    const r = ref.current!.getBoundingClientRect();
    return [Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)), Math.min(1, Math.max(0, (e.clientY - r.top) / r.height))];
  };
  const box = (a: [number, number], b: [number, number]) => ({ x: Math.min(a[0], b[0]), y: Math.min(a[1], b[1]), w: Math.abs(a[0] - b[0]), h: Math.abs(a[1] - b[1]) });
  return <div ref={ref} className={`relative aspect-video touch-none select-none overflow-hidden rounded bg-black ${className}`}
    onPointerDown={(e) => { if (onDrag) { (e.target as Element).setPointerCapture(e.pointerId); setStart(pt(e)); } }}
    onPointerMove={(e) => { if (onDrag && start) onDrag(box(start, pt(e)), false); }}
    onPointerUp={(e) => { if (onDrag && start) { const r = box(start, pt(e)); onDrag(r.w > 0.01 && r.h > 0.01 ? r : null, true); setStart(null); } else if (onPoint) onPoint(pt(e)); }}>
    {err ? <div className="flex size-full items-center justify-center p-4 text-center text-xs text-white/70">No recording yet for this camera. Zones can still be drawn on the blank frame.</div>
      : <img src={src} alt="Latest recorded frame" className="pointer-events-none size-full object-fill" onError={() => setErr(true)} />}
    <svg viewBox="0 0 1 1" preserveAspectRatio="none" className="pointer-events-none absolute inset-0 size-full">{children}</svg>
  </div>;
}

function ZoneShape({ z, active }: { z: { zone_type: string; polygon: number[][]; config?: any }; active?: boolean }) {
  const c = ZONE_COLOR[z.zone_type] ?? "#fff";
  if (z.zone_type === "counting_line" && z.polygon.length === 2) {
    const [[x1, y1], [x2, y2]] = z.polygon;
    const mx = (x1 + x2) / 2, my = (y1 + y2) / 2, dx = x2 - x1, dy = y2 - y1, len = Math.hypot(dx, dy) || 1;
    const side = (z.config?.in_side ?? "right") === "left" ? 1 : -1; // screen-left of the arrow (y down)
    const nx = (dy / len) * 0.06 * side, ny = (-dx / len) * 0.06 * side;
    return <g><line x1={x1} y1={y1} x2={x2} y2={y2} stroke={c} strokeWidth={active ? 0.008 : 0.005} />
      <line x1={mx} y1={my} x2={mx - nx} y2={my - ny} stroke={c} strokeWidth={0.004} strokeDasharray="0.01 0.006" />
      <circle cx={mx - nx} cy={my - ny} r={0.008} fill={c} /></g>;
  }
  return <polygon points={z.polygon.map((p) => p.join(",")).join(" ")} fill={`${c}33`} stroke={c} strokeWidth={active ? 0.006 : 0.003} />;
}

function MotionSearch({ cams, tz }: { cams: any[]; tz: string }) {
  const [cam, setCam] = useState<number | null>(cams[0]?.id ?? null);
  const [day, setDay] = useState(localDate(new Date(), tz));
  const [from, setFrom] = useState("00:00");
  const [to, setTo] = useState("23:59");
  const [region, setRegion] = useState<{ x: number; y: number; w: number; h: number } | null>(null);
  const [res, setRes] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  if (!cams.length) return <EmptyState title="No cameras with analytics enabled">Motion search uses the motion index built during analysis.</EmptyState>;
  const search = async () => {
    setBusy(true); setErr(null);
    try {
      setRes(await api("/api/analytics/motion-search", { json: { camera_id: cam, start: zonedToUtc(day, from, tz).toISOString(),
        end: zonedToUtc(day, to, tz).toISOString(), region } }));
    } catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  };
  return <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_380px]">
    <Card><CardHeader className="pb-2"><CardTitle className="text-sm">Area of the picture</CardTitle>
      <CardDescription>Drag a rectangle to search only that area, for example a till drawer or a door. Without a rectangle, the whole picture is searched.</CardDescription></CardHeader>
      <CardContent>{cam && <Frame key={cam} cameraId={cam} onDrag={(r) => setRegion(r)}>
        {region && <rect x={region.x} y={region.y} width={region.w} height={region.h} fill="#f59e0b33" stroke="#f59e0b" strokeWidth={0.004} />}</Frame>}
        {region && <Button className="mt-2" size="sm" variant="ghost" onClick={() => setRegion(null)}>Clear area</Button>}</CardContent></Card>
    <Card><CardContent className="space-y-3 p-4">
      <Field label="Camera"><Select value={cam ?? ""} onChange={(e) => { setCam(Number(e.target.value)); setRegion(null); setRes(null); }}>{cams.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}</Select></Field>
      <div className="grid grid-cols-3 gap-2">
        <Field label="Date"><Input type="date" value={day} onChange={(e) => setDay(e.target.value)} /></Field>
        <Field label="From"><Input type="time" value={from} onChange={(e) => setFrom(e.target.value)} /></Field>
        <Field label="To"><Input type="time" value={to} onChange={(e) => setTo(e.target.value)} /></Field></div>
      <Button onClick={search} disabled={busy || !cam}><MousePointerSquareDashed />{busy ? "Searching…" : "Search for motion"}</Button>
      {err && <p className="text-xs text-destructive">{err}</p>}
      {res && <div className="space-y-2">
        <p className="text-xs text-muted-foreground">{res.results.length} period(s) with motion{res.truncated ? " (first 500)" : ""}. {Math.round(res.analysed_seconds / 60)} min of analysed footage in the window.</p>
        {res.note && <p className="text-xs text-warning">{res.note}</p>}
        <ul className="max-h-96 space-y-1 overflow-y-auto" data-testid="motion-results">{res.results.map((r: any) => <li key={r.start} className="flex items-center justify-between rounded border px-2 py-1 text-xs">
          <span>{timeOnly(r.start, tz)}–{timeOnly(r.end, tz)} <span className="text-muted-foreground">· {r.peak_cells} cell(s)</span></span>
          <Button size="sm" variant="ghost" className="h-7" asChild><Link href={`/playback?camera=${cam}&t=${encodeURIComponent(r.start)}`}><Film />Play</Link></Button></li>)}</ul>
      </div>}
    </CardContent></Card>
  </div>;
}

function Cameras({ status, reload }: { status: any; reload: () => void }) {
  const { can } = useSession();
  const manage = can("analytics.manage");
  const [enable, setEnable] = useState<any>(null);
  const [zones, setZones] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const patch = async (id: number, json: any) => { setErr(null); try { await api(`/api/analytics/cameras/${id}`, { method: "PATCH", json }); reload(); } catch (e: any) { setErr(e.message); } };
  return <div className="space-y-3">
    {!status.runtime.detector_ready && <Card className="border-warning/50 p-4 text-sm">The detection model is not installed on this server, so analytics cannot be enabled. An administrator runs <code>scripts/fetch-models.sh</code> (models are checked against pinned SHA-256 hashes).</Card>}
    {err && <p className="text-xs text-destructive">{err}</p>}
    <div className="grid gap-3 xl:grid-cols-2">{status.cameras.map((c: any) => <Card key={c.id} data-testid={`analytics-camera-${c.id}`}>
      <CardHeader className="flex-row items-start justify-between space-y-0 pb-2">
        <div><CardTitle className="text-sm">{c.name}</CardTitle><CardDescription>{c.area ? label(c.area) : "No area set"} · {c.recording_enabled ? "recording" : "not recording"}</CardDescription></div>
        {c.analytics_enabled ? <Badge variant="success">Analytics on</Badge> : <Badge variant="outline">Off</Badge>}</CardHeader>
      <CardContent className="space-y-3 text-sm">
        {c.analytics_enabled && <p className="text-xs text-muted-foreground"><ShieldCheck className="mr-1 inline size-3.5" />Enabled by {c.acknowledged_by_name} on {dateTime(c.acknowledged_at, undefined, false)}. Only footage recorded since then is analysed.
          {" "}{c.analysed_until ? `Analysed up to ${dateTime(c.analysed_until, undefined, false)}.` : "No footage analysed yet."}{c.pending_segments ? ` ${c.pending_segments} recording(s) waiting.` : ""}{c.failed_segments ? ` ${c.failed_segments} could not be analysed.` : ""}</p>}
        {manage && <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-xs">
          {([["detect_people", "Count people"], ["detect_vehicles", "Count vehicles"], ["after_hours_alerts", "After-hours alerts"]] as const).map(([k, v]) =>
            <label key={k} className="flex items-center gap-1.5"><input type="checkbox" checked={!!c.settings[k]} onChange={(e) => patch(c.id, { [k]: e.target.checked })} />{v}</label>)}
          <label className="flex items-center gap-1.5">Min. confidence <Select className="h-7 w-20 text-xs" value={c.settings.min_confidence} onChange={(e) => patch(c.id, { min_confidence: Number(e.target.value) })}>
            {[0.3, 0.35, 0.4, 0.45, 0.5, 0.6, 0.7].map((v) => <option key={v} value={v}>{Math.round(v * 100)}%</option>)}</Select></label></div>}
        <div className="flex flex-wrap items-center gap-2">
          {c.zones.map((z: any) => <Badge key={z.id} variant="outline"><span className="size-2 rounded-full" style={{ background: ZONE_COLOR[z.zone_type] }} />{z.name}</Badge>)}
          {c.zones.length === 0 && <span className="text-xs text-muted-foreground">No zones: counts cover the whole picture; after-hours alerts use the whole picture.</span>}</div>
        {manage && <div className="flex gap-2">
          {c.analytics_enabled ? <Button size="sm" variant="outline" onClick={() => patch(c.id, { enabled: false })}>Turn off</Button>
            : <Button size="sm" disabled={!status.runtime.detector_ready} onClick={() => setEnable(c)}>Enable analytics</Button>}
          {can("video.view") && <Button size="sm" variant="outline" onClick={() => setZones(c)}>Zones</Button>}</div>}
      </CardContent></Card>)}</div>
    {enable && <EnableDialog cam={enable} conditions={status.privacy_conditions} onClose={() => setEnable(null)} onDone={() => { setEnable(null); reload(); }} />}
    {zones && <ZoneEditor cam={zones} onClose={() => { setZones(null); reload(); }} />}
  </div>;
}

function EnableDialog({ cam, conditions, onClose, onDone }: any) {
  const [ok, setOk] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  return <Dialog open onOpenChange={(o) => !o && onClose()}><DialogContent title={`Enable analytics on ${cam.name}`}
    description="Analysis runs on this server only. Your name and the time are recorded with this confirmation.">
    <ul className="list-disc space-y-1.5 pl-5 text-sm">{conditions.map((c: string) => <li key={c}>{c}</li>)}</ul>
    <label className="mt-3 flex items-start gap-2 text-sm"><input type="checkbox" className="mt-1" checked={ok} onChange={(e) => setOk(e.target.checked)} />I confirm these conditions are met for this camera.</label>
    {err && <p className="text-xs text-destructive">{err}</p>}
    <div className="mt-3 flex justify-end"><Button disabled={!ok} onClick={async () => {
      try { await api(`/api/analytics/cameras/${cam.id}`, { method: "PATCH", json: { enabled: true, acknowledge_privacy: true } }); onDone(); } catch (e: any) { setErr(e.message); } }}>Enable</Button></div>
  </DialogContent></Dialog>;
}

function ZoneEditor({ cam, onClose }: { cam: any; onClose: () => void }) {
  const zones = useApi<any[]>(`/api/analytics/cameras/${cam.id}/zones`);
  const [draft, setDraft] = useState<{ zone_type: string; name: string; in_side: string; polygon: number[][] }>({ zone_type: "queue", name: "", in_side: "left", polygon: [] });
  const [err, setErr] = useState<string | null>(null);
  const [clean, setClean] = useState<{ ok: boolean; text: string } | null>(null);
  const markClean = async (z: any) => {
    setClean(null);
    try { await api(`/api/analytics/zones/${z.id}/mark-clean`, { method: "POST" }); setClean({ ok: true, text: `${z.name}: ${z.zone_type === "bin" ? "tidy" : "clean"} picture saved from the latest recording.` }); zones.reload(); }
    catch (e: any) { setClean({ ok: false, text: `${z.name}: ${e.message}` }); }
  };
  const isLine = draft.zone_type === "counting_line";
  const complete = isLine ? draft.polygon.length === 2 : draft.polygon.length >= 3;
  const add = (p: [number, number]) => setDraft((d) => ({ ...d, polygon: isLine && d.polygon.length >= 2 ? [p] : [...d.polygon, [Number(p[0].toFixed(4)), Number(p[1].toFixed(4))]] }));
  const save = async () => {
    setErr(null);
    try {
      await api(`/api/analytics/cameras/${cam.id}/zones`, { json: { name: draft.name || ZONE_LABEL[draft.zone_type], zone_type: draft.zone_type, polygon: draft.polygon, in_side: isLine ? draft.in_side : undefined } });
      setDraft({ ...draft, name: "", polygon: [] }); zones.reload();
    } catch (e: any) { setErr(e.message); }
  };
  return <Dialog open onOpenChange={(o) => !o && onClose()}><DialogContent className="max-w-4xl" title={`Zones · ${cam.name}`}
    description={isLine ? "Click two points to draw the line. The arrow points to the 'in' side: people crossing towards it count as entries." : "Click to add corner points (at least three). People are counted where their feet are."}>
    <div className="grid gap-4 md:grid-cols-[minmax(0,1fr)_240px]">
      <Frame cameraId={cam.id} onPoint={add}>
        {(zones.data ?? []).map((z) => <ZoneShape key={z.id} z={z} />)}
        {draft.polygon.length > 0 && (draft.polygon.length === 1 ? <circle cx={draft.polygon[0][0]} cy={draft.polygon[0][1]} r={0.008} fill="#fff" />
          : <ZoneShape z={{ zone_type: draft.zone_type, polygon: draft.polygon, config: { in_side: draft.in_side } }} active />)}
      </Frame>
      <div className="space-y-3 text-sm">
        <Field label="Type"><Select value={draft.zone_type} onChange={(e) => setDraft({ ...draft, zone_type: e.target.value, polygon: [] })}>
          {Object.entries(ZONE_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</Select></Field>
        <Field label="Name"><Input value={draft.name} onChange={(e) => setDraft({ ...draft, name: e.target.value })} placeholder={ZONE_LABEL[draft.zone_type]} /></Field>
        {isLine && <Field label="'In' side of the arrow"><Select value={draft.in_side} onChange={(e) => setDraft({ ...draft, in_side: e.target.value })}>
          <option value="left">Left of first → second point</option><option value="right">Right of first → second point</option></Select></Field>}
        <div className="flex gap-2"><Button size="sm" disabled={!complete} onClick={save}><Plus />Save zone</Button>
          {draft.polygon.length > 0 && <Button size="sm" variant="ghost" onClick={() => setDraft({ ...draft, polygon: [] })}>Clear</Button>}</div>
        {err && <p className="text-xs text-destructive">{err}</p>}
        <p className="text-xs text-muted-foreground">{draft.zone_type === "queue" ? "Queue areas give queue length and an estimated wait from POS transactions." :
          draft.zone_type === "after_hours" ? "Only people in this area outside trading hours raise alerts." : draft.zone_type === "occupancy" ? "Counts people standing in the area." :
          draft.zone_type === "table" ? "Outline just the table top (not the chairs). Then, when the table is clean and nobody is at it, press Mark clean: StoreVision times how long the table stays not cleared after people leave." :
          draft.zone_type === "bin" ? "Outline the bin's lid and a little floor around it. Then, with a fresh bag in, the lid shut and nobody there, press Mark tidy: StoreVision flags rubbish left on or around the bin and counts likely bag changes." : ""}</p>
        {clean && <p className={`text-xs ${clean.ok ? "text-success" : "text-destructive"}`}>{clean.text}</p>}
        <ul className="space-y-1">{(zones.data ?? []).map((z) => <li key={z.id} className="flex items-center justify-between rounded border px-2 py-1 text-xs">
          <span><span className="mr-1.5 inline-block size-2 rounded-full" style={{ background: ZONE_COLOR[z.zone_type] }} />{z.name} <span className="text-muted-foreground">({ZONE_LABEL[z.zone_type] ?? z.zone_type})</span>
            {(z.zone_type === "table" || z.zone_type === "bin") && <span className="block text-muted-foreground">{z.config.reference_at ? `${z.zone_type === "bin" ? "Tidy" : "Clean"} picture from ${dateTime(z.config.reference_at, undefined, false)}` : z.zone_type === "bin" ? "Not marked tidy yet" : "Not marked clean yet"}
              {" "}<button className="text-primary underline" onClick={() => markClean(z)}>{z.zone_type === "bin" ? "Mark tidy" : "Mark clean"}</button></span>}</span>
          <Button size="icon" variant="ghost" className="size-7" aria-label={`Delete ${z.name}`} onClick={async () => { await api(`/api/analytics/zones/${z.id}`, { method: "DELETE" }); zones.reload(); }}><Trash2 className="size-3.5" /></Button></li>)}</ul>
      </div>
    </div></DialogContent></Dialog>;
}
