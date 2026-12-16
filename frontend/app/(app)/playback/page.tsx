"use client";
import { Scissors, VideoOff } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { useSession } from "@/components/session";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Field, Input, Select } from "@/components/ui/input";
import { EmptyState, ErrorState, Loading } from "@/components/ui/states";
import { ClipList, RecordedPlayer, useMediaStatus } from "@/components/video";
import { api } from "@/lib/api";
import { useApi } from "@/lib/hooks";
import { addDays, localDate, localTime, timeOnly, zonedToUtc } from "@/lib/format";

const DURATIONS = [2, 5, 15, 30, 60];

export default function PlaybackPage() {
  const { can, locationId, tz } = useSession();
  const media = useMediaStatus();
  const cams = useApi<any[]>(`/api/cameras${locationId ? `?location_id=${locationId}` : ""}`, [locationId]);
  const [camId, setCamId] = useState<number | null>(null);
  const [day, setDay] = useState(localDate(new Date(), tz));
  const [time, setTime] = useState(() => localTime(new Date(Date.now() - 10 * 60000), tz).slice(0, 5));
  const [timeTouched, setTimeTouched] = useState(false);
  const [minutes, setMinutes] = useState(5);
  const [win, setWin] = useState<{ start: string; end: string } | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  const cam = cams.data?.find((c) => c.id === camId);
  useEffect(() => { if (camId === null && cams.data?.length) setCamId(cams.data[0].id); }, [cams.data, camId]);
  // Deep link from Video Analytics: /playback?camera=<id>&t=<ISO time>
  const [link, setLink] = useState<{ camera: number; t: Date } | null>(null);
  useEffect(() => {
    const q = new URLSearchParams(window.location.search);
    const c = Number(q.get("camera")), t = q.get("t") ? new Date(q.get("t")!) : null;
    if (c && t && !isNaN(t.getTime())) setLink({ camera: c, t });
  }, []);
  useEffect(() => {
    if (!link || !cams.data?.some((c) => c.id === link.camera)) return;
    const s = new Date(link.t.getTime() - 15000);
    setCamId(link.camera); setDay(localDate(s, tz)); setTime(localTime(s, tz).slice(0, 5)); setTimeTouched(true);
    setWin({ start: s.toISOString(), end: new Date(s.getTime() + minutes * 60000).toISOString() });
    setLink(null);
  }, [link, cams.data, tz, minutes]);

  const dayStart = useMemo(() => zonedToUtc(day, "00:00", tz), [day, tz]);
  const dayEnd = useMemo(() => zonedToUtc(addDays(day, 1), "00:00", tz), [day, tz]);
  const rec = useApi<any>(camId && can("video.view") && media?.enabled
    ? `/api/media/cameras/${camId}/recordings?start=${encodeURIComponent(dayStart.toISOString())}&end=${encodeURIComponent(dayEnd.toISOString())}` : null, [camId, day, reload]);
  const excs = useApi<any>(cam && can("exceptions.view")
    ? `/api/exceptions?location_id=${cam.location_id}&date_from=${day}&date_to=${day}&page_size=200&status=unreviewed,under_investigation,legitimate,operational_error,substantiated_policy_breach,insufficient_evidence` : null, [cam?.location_id, day]);

  const dets = useApi<any>(camId && can("analytics.view")
    ? `/api/analytics/events?camera_id=${camId}&start=${encodeURIComponent(dayStart.toISOString())}&end=${encodeURIComponent(dayEnd.toISOString())}&page_size=500` : null, [camId, day]);

  // Until the user picks a time, default the start to the most recent recorded footage of the day.
  useEffect(() => {
    const last = rec.data?.spans?.[rec.data.spans.length - 1];
    if (timeTouched || !last) return;
    const start = Math.max(new Date(last.start).getTime(), new Date(last.end).getTime() - minutes * 60000);
    setTime(localTime(new Date(start), tz).slice(0, 5));
  }, [rec.data, timeTouched, minutes, tz]);

  const span = dayEnd.getTime() - dayStart.getTime();
  const pct = (iso: string) => ((new Date(iso).getTime() - dayStart.getTime()) / span) * 100;
  const load = (startD?: Date) => {
    const s = startD ?? zonedToUtc(day, time, tz);
    setWin({ start: s.toISOString(), end: new Date(s.getTime() + minutes * 60000).toISOString() });
    setNote(null);
  };

  if (!can("video.view")) return <EmptyState title="Your role does not include viewing video" icon={<VideoOff className="size-6" />} />;
  if (media && !media.enabled) return <EmptyState title="Video relay not configured" icon={<VideoOff className="size-6" />}>Recorded playback needs the MediaMTX relay (docs/CAMERA_SETUP.md).</EmptyState>;
  if (cams.error) return <ErrorState error={cams.error} onRetry={cams.reload} />;
  if (!cams.data || !media) return <Loading />;
  if (!cams.data.length) return <EmptyState title="No cameras" icon={<VideoOff className="size-6" />} />;

  return (
    <div className="space-y-4">
      <div><h1 className="text-xl font-semibold">Video Playback</h1>
        <p className="text-sm text-muted-foreground">Recorded footage with gaps shown explicitly. Times are {tz}. Viewing and exports are audited.</p></div>
      <Card><CardContent className="flex flex-wrap items-end gap-3 p-4">
        <Field label="Camera"><Select value={camId ?? ""} onChange={(e) => { setCamId(Number(e.target.value)); setWin(null); }}>
          {cams.data.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}</Select></Field>
        <Field label="Date"><Input type="date" value={day} max={localDate(new Date(), tz)} onChange={(e) => { setDay(e.target.value); setTimeTouched(false); }} /></Field>
        <Field label="Start time"><Input type="time" value={time} onChange={(e) => { setTime(e.target.value); setTimeTouched(true); }} /></Field>
        <Field label="Length"><Select value={minutes} onChange={(e) => setMinutes(Number(e.target.value))}>
          {DURATIONS.map((d) => <option key={d} value={d}>{d} min</option>)}</Select></Field>
        <Button onClick={() => load()}>Play</Button>
      </CardContent></Card>

      <Card><CardHeader className="pb-2"><CardTitle className="text-sm">Recording timeline</CardTitle>
        <CardDescription>{rec.data ? `${Math.round(rec.data.recorded_seconds / 60)} min recorded on ${day}. Grey = no footage. Orange ticks = exceptions at this location${dets.data?.items.length ? ", blue ticks = analytics detections" : ""}. Click to play from that time.` : "Loading…"}</CardDescription></CardHeader>
        <CardContent>
          <div className="relative h-10 cursor-pointer rounded bg-muted" role="slider" aria-label="Recording timeline" aria-valuemin={0} aria-valuemax={24} aria-valuenow={0}
            onClick={(e) => { const r = e.currentTarget.getBoundingClientRect(); const t = new Date(dayStart.getTime() + ((e.clientX - r.left) / r.width) * span - 30000);
              setTime(localTime(t, tz).slice(0, 5)); load(t); }}>
            {rec.data?.spans.map((s: any) => <div key={s.start} className="absolute inset-y-0 bg-primary/70" style={{ left: `${pct(s.start)}%`, width: `${Math.max(0.15, pct(s.end) - pct(s.start))}%` }} title={`${timeOnly(s.start, tz)}–${timeOnly(s.end, tz)}`} />)}
            {excs.data?.items.map((x: any) => <div key={x.id} className="absolute -top-1 h-3 w-0.5 bg-orange-500" style={{ left: `${pct(x.occurred_at)}%` }} title={`${x.public_id} ${x.rule_name} ${timeOnly(x.occurred_at, tz)}`} />)}
            {dets.data?.items.map((x: any) => <div key={`d${x.id}`} className={`absolute -bottom-1 h-2.5 w-0.5 ${x.event_type === "after_hours_person" ? "bg-destructive" : "bg-sky-500"}`}
              style={{ left: `${pct(x.start)}%` }} title={`${x.label}${x.zone_name ? ` (${x.zone_name})` : ""} ${timeOnly(x.start, tz)}`} />)}
            {win && <div className="absolute inset-y-0 border-x-2 border-foreground/80" style={{ left: `${pct(win.start)}%`, width: `${Math.max(0.3, pct(win.end) - pct(win.start))}%` }} />}
          </div>
          <div className="mt-1 flex justify-between text-[10px] text-muted-foreground">{[0, 3, 6, 9, 12, 15, 18, 21, 24].map((h) => <span key={h}>{String(h).padStart(2, "0")}:00</span>)}</div>
        </CardContent></Card>

      {win && cam && <Card className="overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b px-4 py-2 text-sm">
          <span className="font-medium">{cam.name} · {timeOnly(win.start, tz)}–{timeOnly(win.end, tz)}</span>
          {can("video.export") && <Button size="sm" variant="outline" onClick={async () => {
            try { const c = await api<any>("/api/media/clips", { json: { camera_id: cam.id, start: win.start, end: win.end, title: `${cam.name} ${day} ${timeOnly(win.start, tz)}` } });
              setNote(c.reason ? `Clip saved. ${c.reason}` : "Clip saved with SHA-256 manifest."); setReload((n) => n + 1);
            } catch (e: any) { setNote(e.message); } }}><Scissors className="size-3.5" />Export clip</Button>}
        </div>
        <RecordedPlayer key={`${cam.id}-${win.start}`} cameraId={cam.id} start={win.start} end={win.end} tz={tz} purpose="playback page" className="max-h-[70vh]" />
        {note && <p className="px-4 py-2 text-xs text-muted-foreground">{note}</p>}
      </Card>}

      {cam && <Card><CardHeader className="pb-2"><CardTitle className="text-sm">Saved clips — {cam.name}</CardTitle>
        <CardDescription>Exported MP4 files are stream copies (no re-encoding) with a SHA-256 evidence manifest.</CardDescription></CardHeader>
        <CardContent><ClipList query={`camera_id=${cam.id}`} tz={tz} reloadKey={reload} /></CardContent></Card>}
    </div>
  );
}
