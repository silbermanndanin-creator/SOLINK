"use client";
import { Grid2x2, Grid3x3, RefreshCw, Square, VideoOff } from "lucide-react";
import Link from "next/link";
import { useMemo, useState } from "react";
import { useSession } from "@/components/session";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { EmptyState, ErrorState, Loading } from "@/components/ui/states";
import { CameraStatusBadge, LivePlayer, useMediaStatus } from "@/components/video";
import { api } from "@/lib/api";
import { useApi } from "@/lib/hooks";
import { cn } from "@/lib/utils";

const LAYOUTS = [{ n: 1, icon: Square }, { n: 4, icon: Grid2x2 }, { n: 9, icon: Grid3x3 }] as const;

export default function LivePage() {
  const { can, locationId } = useSession();
  const media = useMediaStatus();
  const cams = useApi<any[]>(`/api/cameras${locationId ? `?location_id=${locationId}` : ""}`, [locationId]);
  const [layout, setLayout] = useState<number>(4);
  const [page, setPage] = useState(0);
  const [focus, setFocus] = useState<number | null>(null);
  const [syncing, setSyncing] = useState(false);
  const list = useMemo(() => (cams.data ?? []).filter((c) => c.enabled !== false), [cams.data]);
  const shown = focus !== null ? list.filter((c) => c.id === focus) : list.slice(page * layout, page * layout + layout);
  const pages = Math.max(1, Math.ceil(list.length / layout));

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div><h1 className="text-xl font-semibold">Live Cameras</h1>
          <p className="text-sm text-muted-foreground">Video only — audio is not relayed. Viewing is recorded in the audit log.</p></div>
        <div className="flex items-center gap-2">
          {can("cameras.manage") && media?.enabled && <Button size="sm" variant="outline" disabled={syncing} onClick={async () => {
            setSyncing(true); try { await api("/api/media/relay/sync", { method: "POST" }); cams.reload(); } finally { setSyncing(false); } }}>
            <RefreshCw className={cn("size-3.5", syncing && "animate-spin")} />Refresh status</Button>}
          <div className="flex rounded-md border p-0.5" role="group" aria-label="Layout">
            {LAYOUTS.map(({ n, icon: I }) => <button key={n} aria-label={`${n} camera layout`} aria-pressed={layout === n && focus === null}
              onClick={() => { setLayout(n); setFocus(null); setPage(0); }}
              className={cn("rounded p-1.5", layout === n && focus === null ? "bg-primary text-primary-foreground" : "hover:bg-muted")}><I className="size-4" /></button>)}
          </div>
        </div>
      </div>
      {!can("video.view") ? <EmptyState title="Your role does not include viewing video" icon={<VideoOff className="size-6" />} />
        : media && !media.enabled ? <EmptyState title="Video relay not configured" icon={<VideoOff className="size-6" />}>
            Live view needs the MediaMTX relay (see docs/CAMERA_SETUP.md). Browsers cannot play camera RTSP streams directly.</EmptyState>
        : cams.error ? <ErrorState error={cams.error} onRetry={cams.reload} />
        : !cams.data || !media ? <Loading />
        : !list.length ? <EmptyState title="No cameras" icon={<VideoOff className="size-6" />}>Register cameras under <Link className="text-primary" href="/locations">Locations</Link>.</EmptyState>
        : <>
          <div className={cn("grid gap-3", focus !== null || layout === 1 ? "grid-cols-1" : layout === 4 ? "md:grid-cols-2" : "md:grid-cols-3")}>
            {shown.map((c) => (
              <Card key={c.id} className="overflow-hidden">
                <button className="flex w-full items-center justify-between gap-2 border-b px-3 py-2 text-left hover:bg-muted/40"
                  onClick={() => setFocus(focus === c.id ? null : c.id)} title={focus === c.id ? "Back to grid" : "Enlarge"}>
                  <span className="truncate text-sm font-medium">{c.name}{c.area && <span className="ml-2 text-xs text-muted-foreground">{c.area}</span>}</span>
                  <span className="flex items-center gap-1.5">{c.source_type === "simulated" && <Badge variant="outline">Simulated</Badge>}<CameraStatusBadge status={c.status} /></span>
                </button>
                <LivePlayer cameraId={c.id} />
              </Card>))}
          </div>
          {focus === null && pages > 1 && <div className="flex items-center justify-center gap-2 text-sm">
            <Button size="sm" variant="outline" disabled={page === 0} onClick={() => setPage(page - 1)}>Previous</Button>
            <span className="text-muted-foreground">Page {page + 1} of {pages}</span>
            <Button size="sm" variant="outline" disabled={page >= pages - 1} onClick={() => setPage(page + 1)}>Next</Button></div>}
        </>}
    </div>
  );
}
