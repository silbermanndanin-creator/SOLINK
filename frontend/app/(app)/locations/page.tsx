"use client";
import { useState } from "react";
import { Plus } from "lucide-react";
import { PageHeader } from "@/components/app-shell";
import { useSession } from "@/components/session";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Field, Input, Select } from "@/components/ui/input";
import { ErrorState, Loading } from "@/components/ui/states";
import { Table, TBody, TD, TH, THead, TR } from "@/components/ui/table";
import { api, qs } from "@/lib/api";
import { dateTime, label } from "@/lib/format";
import { useApi } from "@/lib/hooks";

export default function Locations() {
  const { locationId, tz, can } = useSession();
  const locs = useApi<any[]>("/api/locations");
  const regs = useApi<any[]>(`/api/registers${qs({ location_id: locationId })}`);
  const cams = useApi<any[]>(can("cameras.view") ? `/api/cameras${qs({ location_id: locationId })}` : null);
  const [mapFor, setMapFor] = useState<any>(null);
  const [calFor, setCalFor] = useState<any>(null);
  const [addCam, setAddCam] = useState(false);
  const [editCam, setEditCam] = useState<any>(null);
  const [camErr, setCamErr] = useState<string | null>(null);
  const patchCam = async (id: number, body: Record<string, unknown>) => {
    setCamErr(null);
    try { await api(`/api/cameras/${id}`, { method: "PATCH", json: body }); cams.reload(); }
    catch (e: any) { setCamErr(e.message); }
  };
  const removeCam = async (c: any) => {
    if (!window.confirm(`Remove camera "${c.name}"? This only works for cameras with no recorded footage; otherwise disable it instead.`)) return;
    setCamErr(null);
    try { await api(`/api/cameras/${c.id}`, { method: "DELETE" }); cams.reload(); regs.reload(); }
    catch (e: any) { setCamErr(e.message); }
  };
  return (
    <div>
      <PageHeader title="Locations" description="Stores, POS registers, cameras and the register-to-camera links used for evidence playback." />
      <div className="space-y-4">
        <Card><CardHeader><CardTitle>Locations</CardTitle></CardHeader><CardContent className="p-0">
          {!locs.data ? <Loading /> : <Table><THead><TR><TH>Code</TH><TH>Name</TH><TH>Timezone</TH><TH>Trading hours</TH></TR></THead>
            <TBody>{locs.data.map((l) => <TR key={l.id}><TD className="font-mono text-xs">{l.code}</TD><TD>{l.name} {l.is_demo && <Badge variant="demo">Demo</Badge>}</TD>
              <TD className="text-xs">{l.timezone}</TD><TD className="text-xs">{Object.keys(l.trading_hours).length ? Object.entries(l.trading_hours).map(([d, s]: any) => `${label(d)} ${s.map((x: string[]) => x.join("–")).join(", ") || "closed"}`).join(" · ") : "Not configured (after-hours rule inactive)"}</TD></TR>)}</TBody></Table>}
        </CardContent></Card>
        <Card><CardHeader><CardTitle>Registers & linked cameras</CardTitle><CardDescription>Clock offset is added to POS time to match CCTV time. Calibrate by matching a POS event to the moment it is visible on video.</CardDescription></CardHeader>
          <CardContent className="p-0">{regs.error ? <ErrorState error={regs.error} /> : !regs.data ? <Loading /> : (
            <Table><THead><TR><TH>Register</TH><TH>Clock offset</TH><TH>Calibration</TH><TH>Cameras</TH><TH /></TR></THead>
              <TBody>{regs.data.map((r) => <TR key={r.id}>
                <TD><div className="font-medium">{r.name}</div><div className="font-mono text-xs text-muted-foreground">{r.code}{r.auto_created && " · created from POS data"}</div></TD>
                <TD className="tabular">{r.clock_offset_seconds >= 0 ? "+" : ""}{r.clock_offset_seconds}s</TD>
                <TD className="text-xs">{r.calibration.count ? `${r.calibration.count} samples, spread ${r.calibration.spread?.toFixed(1)}s` : <span className="text-warning">Never calibrated</span>}</TD>
                <TD className="text-xs">{r.cameras.length === 0 ? <span className="text-warning">No cameras linked</span> : r.cameras.map((c: any) =>
                  <div key={c.camera_id}>{c.camera_name}{c.is_primary && " (primary)"} {c.camera_offset_seconds ? `${c.camera_offset_seconds > 0 ? "+" : ""}${c.camera_offset_seconds}s` : ""}</div>)}</TD>
                <TD className="space-x-2 whitespace-nowrap">{can("cameras.manage") && <><Button size="sm" variant="outline" onClick={() => setMapFor(r)}>Link camera</Button>
                  <Button size="sm" variant="outline" onClick={() => setCalFor(r)}>Calibrate</Button></>}</TD></TR>)}</TBody></Table>)}</CardContent></Card>
        {can("cameras.view") && <Card><CardHeader className="flex-row items-center justify-between"><div><CardTitle>Cameras</CardTitle>
          <CardDescription>Credentials are encrypted at rest and never returned. Video is relayed and recorded by the media relay; audio is off unless explicitly enabled.</CardDescription></div>
          {can("cameras.manage") && locationId && <Button size="sm" onClick={() => setAddCam(true)}><Plus />Register camera</Button>}</CardHeader>
          <CardContent className="p-0">{camErr && <p className="px-4 py-2 text-xs text-destructive">{camErr}</p>}{!cams.data ? <Loading /> : <Table><THead><TR><TH>Name</TH><TH>Area</TH><TH>Source</TH><TH>Status</TH><TH>Last seen</TH><TH>Streams</TH><TH>Recording</TH><TH>Audio</TH>{can("cameras.manage") && <TH />}</TR></THead>
            <TBody>{cams.data.map((c) => <TR key={c.id}><TD>{c.name} {c.is_demo && <Badge variant="demo">Simulated</Badge>}</TD><TD className="text-xs">{label(c.area)}</TD>
              <TD className="text-xs">{c.source_type}</TD><TD><Badge variant={c.status === "online" ? "success" : c.status === "offline" ? "high" : "secondary"}>{label(c.status)}</Badge></TD>
              <TD className="text-xs">{dateTime(c.last_seen_at, tz, false)}</TD><TD className="text-xs">{c.streams.map((s: any) => `${s.kind} ${s.width ?? "?"}×${s.height ?? "?"}`).join(", ")}</TD>
              <TD className="text-xs">{!c.recording_enabled ? "Off" : can("cameras.manage") ?
                <Select aria-label={`Recording schedule for ${c.name}`} className="h-7 w-40 text-xs" value={c.record_schedule} onChange={(e) => patchCam(c.id, { record_schedule: e.target.value })}>
                  <option value="always">Always</option><option value="trading_hours">Trading hours only</option></Select>
                : c.record_schedule === "trading_hours" ? "Trading hours only" : "Always"}</TD>
              <TD className="text-xs">{c.audio_enabled ? "On" : "Off"}</TD>
              {can("cameras.manage") && <TD className="space-x-1 whitespace-nowrap">
                <Button size="sm" variant="outline" onClick={() => setEditCam(c)}>Edit</Button>
                <Button size="sm" variant="outline" onClick={() => patchCam(c.id, { enabled: !c.enabled })}>{c.enabled ? "Disable" : "Enable"}</Button>
                <Button size="sm" variant="outline" onClick={() => patchCam(c.id, { recording_enabled: !c.recording_enabled })}>{c.recording_enabled ? "Stop recording" : "Record"}</Button>
                <Button size="sm" variant="ghost" className="text-destructive" onClick={() => removeCam(c)}>Remove</Button>
                <Button size="sm" variant="ghost" onClick={() => {
                  if (c.audio_enabled) return patchCam(c.id, { audio_enabled: false });
                  if (window.confirm("Recording audio can be unlawful (for example under the NSW Surveillance Devices Act 2007) and needs signage, consent and legal advice. Confirm you have obtained legal advice and that this camera is not in a private area.")) patchCam(c.id, { audio_enabled: true, audio_legal_acknowledgement: true });
                }}>{c.audio_enabled ? "Audio off" : "Audio on…"}</Button></TD>}</TR>)}</TBody></Table>}</CardContent></Card>}
      </div>
      {mapFor && <MapCamera reg={mapFor} cams={(cams.data ?? []).filter((c) => c.location_id === mapFor.location_id)} onClose={() => setMapFor(null)} onSaved={() => { setMapFor(null); regs.reload(); }} />}
      {calFor && <Calibrate reg={calFor} onClose={() => setCalFor(null)} onSaved={() => { setCalFor(null); regs.reload(); }} />}
      {editCam && <EditCamera cam={editCam} onClose={() => setEditCam(null)} onSaved={() => { setEditCam(null); cams.reload(); }} />}
      {addCam && locationId && <AddCamera locationId={locationId} onClose={() => setAddCam(false)} onSaved={() => { setAddCam(false); cams.reload(); }} />}
    </div>
  );
}

function MapCamera({ reg, cams, onClose, onSaved }: any) {
  const [f, setF] = useState({ camera_id: cams[0]?.id ?? "", is_primary: reg.cameras.length === 0, camera_offset_seconds: "0", pre_event_seconds: "", post_event_seconds: "" });
  const [err, setErr] = useState<string | null>(null);
  const save = async () => {
    try {
      await api(`/api/registers/${reg.id}/cameras`, { json: { camera_id: Number(f.camera_id), is_primary: f.is_primary, camera_offset_seconds: Number(f.camera_offset_seconds),
        pre_event_seconds: f.pre_event_seconds ? Number(f.pre_event_seconds) : null, post_event_seconds: f.post_event_seconds ? Number(f.post_event_seconds) : null } });
      onSaved();
    } catch (e) { setErr(e instanceof Error ? e.message : String(e)); }
  };
  return <Dialog open onOpenChange={(o) => !o && onClose()}><DialogContent title={`Link camera to ${reg.name}`} description="Default evidence window is 30 s before and 60 s after the event.">
    <div className="space-y-3">
      <Field label="Camera"><Select value={f.camera_id} onChange={(e) => setF({ ...f, camera_id: e.target.value })}>{cams.map((c: any) => <option key={c.id} value={c.id}>{c.name}</option>)}</Select></Field>
      <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={f.is_primary} onChange={(e) => setF({ ...f, is_primary: e.target.checked })} />Primary angle</label>
      <div className="grid grid-cols-3 gap-2"><Field label="Camera clock offset (s)"><Input value={f.camera_offset_seconds} onChange={(e) => setF({ ...f, camera_offset_seconds: e.target.value })} /></Field>
        <Field label="Seconds before"><Input placeholder="30" value={f.pre_event_seconds} onChange={(e) => setF({ ...f, pre_event_seconds: e.target.value })} /></Field>
        <Field label="Seconds after"><Input placeholder="60" value={f.post_event_seconds} onChange={(e) => setF({ ...f, post_event_seconds: e.target.value })} /></Field></div>
      {err && <p className="text-xs text-destructive">{err}</p>}<div className="flex justify-end"><Button onClick={save} disabled={!f.camera_id}>Save link</Button></div></div></DialogContent></Dialog>;
}

function Calibrate({ reg, onClose, onSaved }: any) {
  const [pos, setPos] = useState("");
  const [video, setVideo] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const toIso = (local: string) => new Date(local).toISOString(); // browser-local → UTC
  const save = async () => {
    try { await api(`/api/registers/${reg.id}/calibrations`, { json: { pos_time: toIso(pos), video_time: toIso(video) } }); onSaved(); }
    catch (e) { setErr(e instanceof Error ? e.message : String(e)); }
  };
  return <Dialog open onOpenChange={(o) => !o && onClose()}><DialogContent title={`Calibrate ${reg.name}`} description="Pick a distinctive POS event (e.g. a no-sale drawer opening). Enter the time the POS recorded and the time the drawer is seen opening on the CCTV timestamp. The register offset becomes the median of recent samples.">
    <div className="space-y-3">
      <Field label="POS recorded time (your browser's local time, with seconds)"><Input type="datetime-local" step={1} value={pos} onChange={(e) => setPos(e.target.value)} /></Field>
      <Field label="Time visible on CCTV"><Input type="datetime-local" step={1} value={video} onChange={(e) => setVideo(e.target.value)} /></Field>
      {pos && video && <p className="text-xs text-muted-foreground">Sample offset: {((new Date(video).getTime() - new Date(pos).getTime()) / 1000).toFixed(1)} s</p>}
      {err && <p className="text-xs text-destructive">{err}</p>}<div className="flex justify-end"><Button onClick={save} disabled={!pos || !video}>Add sample</Button></div></div></DialogContent></Dialog>;
}

function EditCamera({ cam, onClose, onSaved }: any) {
  const url = (kind: string) => cam.streams.find((s: any) => s.kind === kind)?.url ?? "";
  const [f, setF] = useState({ name: cam.name, main: url("main"), sub: url("sub"), username: "", password: "" });
  const [err, setErr] = useState<string | null>(null);
  const save = async () => {
    const body: Record<string, unknown> = {};
    if (f.name !== cam.name) body.name = f.name;
    if (f.main !== url("main") || f.sub !== url("sub"))
      body.streams = [f.main && { kind: "main", url: f.main }, f.sub && { kind: "sub", url: f.sub }].filter(Boolean);
    if (f.username) body.username = f.username;
    if (f.password) body.password = f.password;
    if (!Object.keys(body).length) return onClose();
    try { await api(`/api/cameras/${cam.id}`, { method: "PATCH", json: body }); onSaved(); }
    catch (e) { setErr(e instanceof Error ? e.message : String(e)); }
  };
  return <Dialog open onOpenChange={(o) => !o && onClose()}><DialogContent title={`Edit camera: ${cam.name}`} description="Leave username or password empty to keep the saved one. Saving reconnects the camera straight away.">
    <div className="space-y-3">
      <Field label="Name"><Input value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
      <Field label="Main stream RTSP URL (recorded)"><Input value={f.main} onChange={(e) => setF({ ...f, main: e.target.value })} /></Field>
      <Field label="Sub stream RTSP URL (optional)"><Input value={f.sub} onChange={(e) => setF({ ...f, sub: e.target.value })} /></Field>
      <div className="grid grid-cols-2 gap-2"><Field label="New username"><Input autoComplete="off" placeholder={cam.has_credentials ? "unchanged" : ""} value={f.username} onChange={(e) => setF({ ...f, username: e.target.value })} /></Field>
        <Field label="New password"><Input type="password" autoComplete="new-password" placeholder={cam.has_credentials ? "unchanged" : ""} value={f.password} onChange={(e) => setF({ ...f, password: e.target.value })} /></Field></div>
      <p className="text-xs text-muted-foreground">If the camera or NVR rejects the login, StoreVision waits an hour before trying again, so a wrong password cannot lock you out. Check the password works in the NVR&apos;s own app first.</p>
      {err && <p className="text-xs text-destructive">{err}</p>}<div className="flex justify-end"><Button onClick={save} disabled={!f.name || !f.main}>Save</Button></div></div></DialogContent></Dialog>;
}

function AddCamera({ locationId, onClose, onSaved }: any) {
  const [f, setF] = useState({ name: "", area: "front_counter", main: "", sub: "", username: "", password: "", record_schedule: "always" });
  const [err, setErr] = useState<string | null>(null);
  const save = async () => {
    const streams = [f.main && { kind: "main", url: f.main }, f.sub && { kind: "sub", url: f.sub }].filter(Boolean);
    try { await api("/api/cameras", { json: { location_id: locationId, name: f.name, area: f.area, username: f.username || null, password: f.password || null, record_schedule: f.record_schedule, streams } }); onSaved(); }
    catch (e) { setErr(e instanceof Error ? e.message : String(e)); }
  };
  return <Dialog open onOpenChange={(o) => !o && onClose()}><DialogContent title="Register camera" description="Only register cameras you are authorised to access. Do not place cameras in toilets, change rooms or other private areas.">
    <div className="space-y-3">
      <div className="grid grid-cols-2 gap-2"><Field label="Name"><Input value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
        <Field label="Area"><Select value={f.area} onChange={(e) => setF({ ...f, area: e.target.value })}>{["front_counter", "entrance", "waiting_area", "kitchen", "storage", "restricted"].map((a) => <option key={a} value={a}>{label(a)}</option>)}</Select></Field></div>
      <Field label="Main stream RTSP URL"><Input placeholder="rtsp://192.168.1.20:554/stream1" value={f.main} onChange={(e) => setF({ ...f, main: e.target.value })} /></Field>
      <Field label="Sub stream RTSP URL (for AI / previews)"><Input value={f.sub} onChange={(e) => setF({ ...f, sub: e.target.value })} /></Field>
      <p className="text-xs text-muted-foreground">The main stream is the one recorded. To save disk space, enter the camera&apos;s lower-resolution sub stream (e.g. Hikvision <span className="font-mono">…/Channels/102</span>) as the main stream.</p>
      <Field label="Record"><Select value={f.record_schedule} onChange={(e) => setF({ ...f, record_schedule: e.target.value })}>
        <option value="always">Always</option><option value="trading_hours">During trading hours only (plus a margin before opening and after closing)</option></Select></Field>
      <div className="grid grid-cols-2 gap-2"><Field label="Username"><Input autoComplete="off" value={f.username} onChange={(e) => setF({ ...f, username: e.target.value })} /></Field>
        <Field label="Password"><Input type="password" autoComplete="new-password" value={f.password} onChange={(e) => setF({ ...f, password: e.target.value })} /></Field></div>
      {err && <p className="text-xs text-destructive">{err}</p>}<div className="flex justify-end"><Button onClick={save} disabled={!f.name}>Register</Button></div></div></DialogContent></Dialog>;
}
