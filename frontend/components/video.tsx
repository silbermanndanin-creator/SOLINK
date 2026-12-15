"use client";
import Hls from "hls.js";
import { CameraOff, Crosshair, Download, FileCheck2, Loader2, Radio, Scissors } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { useSession } from "@/components/session";
import { api } from "@/lib/api";
import { useApi } from "@/lib/hooks";
import { timeOnly } from "@/lib/format";
import { cn } from "@/lib/utils";

export type MediaStatus = { enabled: boolean; token_ttl_seconds: number; max_clip_seconds: number };

let statusCache: Promise<MediaStatus> | null = null;
export function useMediaStatus(): MediaStatus | null {
  const [s, setS] = useState<MediaStatus | null>(null);
  useEffect(() => {
    statusCache ??= api<MediaStatus>("/api/media/status").catch(() => ({ enabled: false, token_ttl_seconds: 300, max_clip_seconds: 900 }));
    statusCache.then(setS);
  }, []);
  return s;
}

export function CameraStatusBadge({ status }: { status: string }) {
  const v = status === "online" ? "success" : status === "offline" ? "high" : status === "degraded" ? "medium" : "secondary";
  return <Badge variant={v as any}>{status[0].toUpperCase() + status.slice(1)}</Badge>;
}

/** Live HLS view. The camera token is refreshed before it expires; every request carries the current token. */
export function LivePlayer({ cameraId, className, muted = true }: { cameraId: number; className?: string; muted?: boolean }) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const tokenRef = useRef<string>("");
  const [state, setState] = useState<"loading" | "playing" | "unavailable" | "error">("loading");
  const [msg, setMsg] = useState("");

  useEffect(() => {
    let hls: Hls | null = null;
    let refresh: ReturnType<typeof setInterval> | undefined;
    let retry: ReturnType<typeof setTimeout> | undefined;
    let cancelled = false;
    const withToken = (url: string) => url.replace(/token=[^&]+/, `token=${tokenRef.current}`);

    async function start() {
      try {
        const s = await api<{ hls_url: string; token: string; expires_in: number }>(`/api/media/cameras/${cameraId}/session`, { json: { kind: "live" } });
        if (cancelled) return;
        tokenRef.current = s.token;
        refresh = setInterval(async () => {
          try { tokenRef.current = (await api<{ token: string }>(`/api/media/cameras/${cameraId}/session`, { json: { kind: "live" } })).token; } catch { /* next tick */ }
        }, Math.max(30, s.expires_in * 0.6) * 1000);
        const video = videoRef.current!;
        if (Hls.isSupported()) {
          hls = new Hls({ liveSyncDurationCount: 2, xhrSetup: (xhr, url) => { xhr.open("GET", withToken(url), true); } });
          hls.on(Hls.Events.MANIFEST_PARSED, () => { setState("playing"); video.play().catch(() => undefined); });
          hls.on(Hls.Events.ERROR, (_e, data) => {
            if (!data.fatal) return;
            const code = (data.response as any)?.code;
            setState(code === 404 ? "unavailable" : "error");
            setMsg(code === 404 ? "Live stream not available — the camera may be offline or starting." : "Live stream interrupted. Retrying…");
            hls?.destroy(); hls = null; clearInterval(refresh);
            retry = setTimeout(() => { if (!cancelled) { setState("loading"); start(); } }, 8000);
          });
          hls.loadSource(s.hls_url);
          hls.attachMedia(video);
        } else if (video.canPlayType("application/vnd.apple.mpegurl")) {
          video.src = s.hls_url; // Safari: native HLS (token refresh not applied mid-stream; page reload renews)
          video.onloadedmetadata = () => { setState("playing"); video.play().catch(() => undefined); };
          video.onerror = () => { setState("error"); setMsg("Live stream could not be played."); };
        } else {
          setState("error"); setMsg("This browser cannot play HLS video.");
        }
      } catch (e: any) {
        setState("error"); setMsg(e.message || "Could not open the live stream.");
      }
    }
    start();
    return () => { cancelled = true; hls?.destroy(); clearInterval(refresh); clearTimeout(retry); };
  }, [cameraId]);

  return (
    <div className={cn("relative aspect-video overflow-hidden bg-black", className)}>
      <video ref={videoRef} muted={muted} playsInline className="size-full object-contain" aria-label="Live camera view" />
      {state !== "playing" && <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 p-4 text-center text-xs text-white/80">
        {state === "loading" ? <Loader2 className="size-5 animate-spin" /> : <CameraOff className="size-5 text-red-400" />}
        <span>{state === "loading" ? "Connecting…" : msg}</span></div>}
      {state === "playing" && <span className="absolute left-2 top-2 flex items-center gap-1 rounded bg-red-600/90 px-1.5 py-0.5 text-[10px] font-semibold uppercase text-white"><Radio className="size-3" />Live</span>}
    </div>
  );
}

type Span = { start: string; end: string; seconds: number };

/** Recorded footage for [start, end]. Reports the wall-clock time of the current frame. */
export function RecordedPlayer({ cameraId, start, end, seek, tz, onTime, purpose, className }: {
  cameraId: number; start: string; end: string; seek?: string; tz: string; onTime?: (d: Date) => void; purpose?: string; className?: string;
}) {
  // The relay serves one contiguous recording at a time, so recorded spans are played in order and gaps are
  // skipped visibly (never padded or hidden).
  const ref = useRef<HTMLVideoElement>(null);
  const [session, setSession] = useState<{ url: string; spans: Span[] } | null>(null);
  const [idx, setIdx] = useState(0);
  const [offset, setOffset] = useState(0);
  const [err, setErr] = useState<string | null>(null);
  const [now, setNow] = useState<Date | null>(null);
  const [gapNote, setGapNote] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    setSession(null); setErr(null); setNow(null); setGapNote(null);
    api<{ playback_url: string; recordings: Span[] }>(`/api/media/cameras/${cameraId}/session`, { json: { kind: "playback", start, end, purpose } })
      .then((s) => {
        if (cancelled) return;
        if (!s.recordings.length) { setErr("No recorded footage for this time."); return; }
        const t = seek ? new Date(seek).getTime() : 0;
        let i = s.recordings.findIndex((r) => new Date(r.end).getTime() > t);
        if (i < 0) i = s.recordings.length - 1;
        const spanStart = new Date(s.recordings[i].start).getTime();
        if (seek && t < spanStart) setGapNote(`No footage at ${timeOnly(seek, tz)} — playing from ${timeOnly(s.recordings[i].start, tz)}`);
        setIdx(i); setOffset(Math.max(0, (t - spanStart) / 1000));
        setSession({ url: s.playback_url, spans: s.recordings });
      })
      .catch((e) => !cancelled && setErr(e.message));
    return () => { cancelled = true; };
  }, [cameraId, start, end, seek, purpose, tz]);

  const span = session?.spans[idx];
  const base = span ? new Date(span.start).getTime() : 0;
  const src = useMemo(() => {
    if (!session || !span) return null;
    const url = new URL(session.url, window.location.origin);
    // Pass the span start exactly (microseconds): rounding it down to milliseconds lands before the recording.
    url.searchParams.set("start", span.start);
    url.searchParams.set("duration", String(Math.max(1, (new Date(span.end).getTime() - base) / 1000)));
    return url.pathname + url.search;
  }, [session, span, base]);

  const onLoaded = () => { const v = ref.current; if (v && offset) v.currentTime = offset; };
  const onTimeUpdate = () => {
    const v = ref.current;
    if (!v) return;
    const d = new Date(base + v.currentTime * 1000);
    setNow(d); onTime?.(d);
  };
  const onEnded = () => {
    if (!session || idx + 1 >= session.spans.length) return;
    const next = session.spans[idx + 1];
    setGapNote(`No footage ${timeOnly(session.spans[idx].end, tz)}–${timeOnly(next.start, tz)} (gap skipped)`);
    setOffset(0); setIdx(idx + 1);
  };
  useEffect(() => { if (!gapNote) return; const t = setTimeout(() => setGapNote(null), 6000); return () => clearTimeout(t); }, [gapNote]);

  return (
    <div className={cn("relative aspect-video bg-black", className)}>
      {src && <video key={src} ref={ref} src={src} controls playsInline muted autoPlay className="size-full object-contain" onLoadedMetadata={onLoaded}
        onTimeUpdate={onTimeUpdate} onEnded={onEnded} onError={() => setErr("Recorded footage could not be played.")} aria-label="Recorded footage" />}
      {!src && !err && <div className="absolute inset-0 flex items-center justify-center text-white/80"><Loader2 className="size-5 animate-spin" /></div>}
      {err && <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 p-4 text-center text-xs text-white/80"><CameraOff className="size-5 text-red-400" />{err}</div>}
      {now && <span className="absolute right-2 top-2 rounded bg-black/70 px-1.5 py-0.5 font-mono text-[11px] text-white">{timeOnly(now.toISOString(), tz)}</span>}
      {session && session.spans.length > 1 && <span className="absolute left-2 top-2 rounded bg-black/70 px-1.5 py-0.5 text-[11px] text-white">Part {idx + 1}/{session.spans.length}</span>}
      {gapNote && <span className="absolute inset-x-2 bottom-12 rounded bg-amber-500/90 px-2 py-1 text-center text-xs font-medium text-black">{gapNote}</span>}
    </div>
  );
}

export type Clip = { id: number; camera_name: string | null; title: string | null; start: string; end: string; duration_seconds: number | null;
  status: string; reason: string | null; sha256: string | null; size_bytes: number | null; download_url: string | null; manifest_url: string | null; created_at: string };

export function ClipList({ query, tz, reloadKey }: { query: string; tz: string; reloadKey?: number }) {
  const { can } = useSession();
  const clips = useApi<Clip[]>(`/api/media/clips?${query}`, [reloadKey]);
  if (!clips.data?.length) return null;
  return (
    <ul className="space-y-1 text-xs">
      {clips.data.map((c) => (
        <li key={c.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded border px-2 py-1.5">
          <FileCheck2 className="size-3.5 text-muted-foreground" />
          <span className="font-medium">{c.title || `Clip ${c.id}`}</span>
          <span className="text-muted-foreground">{c.camera_name} · {timeOnly(c.start, tz)}–{timeOnly(c.end, tz)}{c.duration_seconds ? ` · ${c.duration_seconds.toFixed(0)}s` : ""}</span>
          {c.status !== "ready" ? <Badge variant="medium">{c.status.replace("_", " ")}</Badge> : <>
            <span className="font-mono text-muted-foreground" title={c.sha256 ?? ""}>SHA-256 {c.sha256?.slice(0, 12)}…</span>
            {can("video.export") && c.download_url && <a className="text-primary hover:underline" href={c.download_url}><Download className="mr-0.5 inline size-3" />MP4</a>}
            {c.manifest_url && <a className="text-primary hover:underline" href={c.manifest_url}>Manifest</a>}</>}
          {c.reason && <span className="w-full text-muted-foreground">{c.reason}</span>}
        </li>))}
    </ul>
  );
}

/** Evidence player for one linked camera with clip export and calibrate-from-video. */
export function EvidencePlayer({ cam, video, tz, context, onCalibrated }: {
  cam: any; video: any; tz: string; context: { transactionId?: number; exceptionId?: number; eventId?: number };
  onCalibrated?: () => void;
}) {
  const { can } = useSession();
  const [current, setCurrent] = useState<Date | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  const query = context.exceptionId ? `exception_id=${context.exceptionId}` : context.transactionId ? `transaction_id=${context.transactionId}` : `camera_id=${cam.camera_id}`;

  const saveClip = useCallback(async () => {
    setBusy("clip"); setNote(null);
    try {
      const c = await api<Clip>("/api/media/clips", { json: { camera_id: cam.camera_id, start: cam.window_start, end: cam.window_end,
        transaction_id: context.transactionId, exception_id: context.exceptionId, title: `${cam.camera_name} evidence` } });
      setNote(c.reason ? `Clip saved. ${c.reason}` : "Clip saved with SHA-256 manifest.");
      setReload((n) => n + 1);
    } catch (e: any) { setNote(e.message); } finally { setBusy(null); }
  }, [cam, context]);

  const calibrate = useCallback(async () => {
    if (!current) return;
    setBusy("cal"); setNote(null);
    try {
      // The operator paused on the frame where the POS event happens: the difference becomes a calibration sample.
      const corrected = current.getTime() - cam.camera_offset_seconds * 1000;
      await api(`/api/registers/${video.register.id}/calibrations`, { json: { pos_time: video.pos_time,
        video_time: new Date(corrected).toISOString(), camera_id: cam.camera_id, transaction_event_id: context.eventId } });
      setNote("Calibration sample recorded. Offsets update for all evidence on this register.");
      onCalibrated?.();
    } catch (e: any) { setNote(e.message); } finally { setBusy(null); }
  }, [current, cam, video, context, onCalibrated]);

  return (
    <div>
      <RecordedPlayer cameraId={cam.camera_id} start={cam.window_start} end={cam.window_end} seek={cam.seek_time} tz={tz} onTime={setCurrent}
        purpose={context.exceptionId ? `exception ${context.exceptionId}` : context.transactionId ? `transaction ${context.transactionId}` : undefined} />
      <div className="flex flex-wrap items-center gap-2 border-t px-3 py-2">
        {can("video.export") && <Button size="sm" variant="outline" disabled={busy !== null} onClick={saveClip}>
          {busy === "clip" ? <Loader2 className="size-3.5 animate-spin" /> : <Scissors className="size-3.5" />}Save clip</Button>}
        {can("cameras.manage") && <Button size="sm" variant="outline" disabled={busy !== null || !current} onClick={calibrate}
          title="Pause on the frame where this POS event happens, then click to record a clock calibration sample">
          <Crosshair className="size-3.5" />Event happens here</Button>}
        {note && <span className="text-xs text-muted-foreground">{note}</span>}
      </div>
      <div className="px-3 pb-2"><ClipList query={query} tz={tz} reloadKey={reload} /></div>
    </div>
  );
}
