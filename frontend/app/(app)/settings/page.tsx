"use client";
import { useState } from "react";
import { PageHeader } from "@/components/app-shell";
import { useSession } from "@/components/session";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Field, Input, Select } from "@/components/ui/input";
import { Loading } from "@/components/ui/states";
import { Table, TBody, TD, TH, THead, TR } from "@/components/ui/table";
import { api } from "@/lib/api";
import { dateTime, label } from "@/lib/format";
import { useApi } from "@/lib/hooks";

export default function Settings() {
  const { me, can, tz, refresh } = useSession();
  return (
    <div>
      <PageHeader title="Settings" />
      <div className="space-y-4">
        <Security me={me} onChange={refresh} />
        {can("users.manage") && <Users />}
        {can("settings.manage") && <Retention />}
        {can("settings.manage") && <Storage />}
        {can("audit.view") && <Audit tz={tz} />}
        {can("demo.manage") && me.organisation.is_demo && <Demo />}
      </div>
    </div>
  );
}

function Security({ me, onChange }: any) {
  const [setup, setSetup] = useState<any>(null);
  const [code, setCode] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  const [pw, setPw] = useState({ current_password: "", new_password: "" });
  return <Card><CardHeader><CardTitle>Your account security</CardTitle><CardDescription>{me.email}</CardDescription></CardHeader>
    <CardContent className="grid gap-6 md:grid-cols-2">
      <div className="space-y-2 text-sm"><div className="font-medium">Multi-factor authentication {me.mfa_enabled ? <Badge variant="success">Enabled</Badge> : <Badge variant="medium">Not enabled</Badge>}</div>
        {!me.mfa_enabled && !setup && <Button size="sm" onClick={async () => setSetup(await api("/api/auth/mfa/setup", { method: "POST" }))}>Set up authenticator app</Button>}
        {setup && <div className="space-y-2"><p className="text-xs text-muted-foreground">Add this key to an authenticator app (TOTP), then enter the 6-digit code.</p>
          <code className="block break-all rounded bg-muted p-2 text-xs">{setup.secret}</code>
          <div className="flex gap-2"><Input value={code} onChange={(e) => setCode(e.target.value)} placeholder="123456" className="w-32" />
            <Button size="sm" onClick={async () => { try { await api("/api/auth/mfa/enable", { json: { code } }); setSetup(null); onChange(); } catch (e: any) { setMsg(e.message); } }}>Verify</Button></div></div>}
      </div>
      <form className="space-y-2" onSubmit={async (e) => { e.preventDefault(); try { await api("/api/auth/change-password", { json: pw }); setMsg("Password changed; other sessions were signed out."); setPw({ current_password: "", new_password: "" }); } catch (err: any) { setMsg(err.message); } }}>
        <div className="text-sm font-medium">Change password</div>
        <Input type="password" placeholder="Current password" autoComplete="current-password" value={pw.current_password} onChange={(e) => setPw({ ...pw, current_password: e.target.value })} />
        <Input type="password" placeholder="New password (min 12 characters)" autoComplete="new-password" value={pw.new_password} onChange={(e) => setPw({ ...pw, new_password: e.target.value })} />
        <Button size="sm" type="submit" disabled={pw.new_password.length < 12}>Update password</Button></form>
      {msg && <p className="text-xs text-muted-foreground md:col-span-2">{msg}</p>}
    </CardContent></Card>;
}

function Users() {
  const { me } = useSession();
  const users = useApi<any[]>("/api/users");
  const roles = useApi<any[]>("/api/roles");
  const [adding, setAdding] = useState(false);
  const [f, setF] = useState({ email: "", full_name: "", role: "store_manager", password: "", all_locations: false, location_ids: [] as number[] });
  const [err, setErr] = useState<string | null>(null);
  const [resetFor, setResetFor] = useState<any | null>(null);
  const [newPw, setNewPw] = useState("");
  const locName = (id: number) => me.locations.find((l) => l.id === id)?.name ?? id;
  return <Card><CardHeader className="flex-row items-center justify-between"><div><CardTitle>Users & access</CardTitle><CardDescription>Role-based permissions plus per-location access.</CardDescription></div>
    <Button size="sm" onClick={() => setAdding(true)}>Add user</Button></CardHeader>
    <CardContent className="p-0">{!users.data ? <Loading /> : <Table><THead><TR><TH>Name</TH><TH>Role</TH><TH>Locations</TH><TH>MFA</TH><TH>Last login</TH><TH>Active</TH><TH><span className="sr-only">Actions</span></TH></TR></THead>
      <TBody>{users.data.map((u) => <TR key={u.id}><TD><div>{u.full_name}</div><div className="text-xs text-muted-foreground">{u.email}</div></TD><TD>{label(u.role)}</TD>
        <TD className="text-xs">{u.all_locations ? "All locations" : u.location_ids.map(locName).join(", ") || "None"}</TD><TD>{u.mfa_enabled ? "Yes" : "No"}</TD>
        <TD className="text-xs">{dateTime(u.last_login_at, undefined, false)}</TD>
        <TD><input type="checkbox" checked={u.is_active} disabled={u.id === me.id} aria-label="Active" onChange={async () => { await api(`/api/users/${u.id}`, { method: "PATCH", json: { is_active: !u.is_active } }); users.reload(); }} /></TD>
        <TD>{u.id !== me.id && <Button size="sm" variant="ghost" onClick={() => { setErr(null); setResetFor(u); }}>Reset password</Button>}</TD></TR>)}</TBody></Table>}</CardContent>
    {resetFor && <Dialog open onOpenChange={(o) => !o && setResetFor(null)}><DialogContent title={`Reset password: ${resetFor.full_name}`} description="Sets a new password, clears any lockout and signs the user out of all sessions. Share it with them securely.">
      <div className="space-y-3"><Field label="New password (min 12)"><Input type="password" autoComplete="new-password" value={newPw} onChange={(e) => setNewPw(e.target.value)} /></Field>
        {err && <p className="text-sm text-destructive">{err}</p>}
        <div className="flex justify-end"><Button disabled={newPw.length < 12} onClick={async () => { try { await api(`/api/users/${resetFor.id}`, { method: "PATCH", json: { new_password: newPw } }); setResetFor(null); setNewPw(""); users.reload(); } catch (e: any) { setErr(e.message); } }}>Reset password</Button></div></div></DialogContent></Dialog>}
    {adding && <Dialog open onOpenChange={(o) => !o && setAdding(false)}><DialogContent title="Add user" description="Grant the minimum access needed. Users must be authorised to view surveillance data.">
      <div className="space-y-3"><Field label="Full name"><Input value={f.full_name} onChange={(e) => setF({ ...f, full_name: e.target.value })} /></Field>
        <Field label="Email"><Input type="email" value={f.email} onChange={(e) => setF({ ...f, email: e.target.value })} /></Field>
        <Field label="Role"><Select value={f.role} onChange={(e) => setF({ ...f, role: e.target.value })}>{(roles.data ?? []).map((r) => <option key={r.name} value={r.name}>{label(r.name)} — {r.description}</option>)}</Select></Field>
        <Field label="Initial password (min 12)"><Input type="password" autoComplete="new-password" value={f.password} onChange={(e) => setF({ ...f, password: e.target.value })} /></Field>
        <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={f.all_locations} onChange={(e) => setF({ ...f, all_locations: e.target.checked })} />Access all locations</label>
        {!f.all_locations && <div className="flex flex-wrap gap-2">{me.locations.map((l) => <label key={l.id} className="flex items-center gap-1 text-xs"><input type="checkbox" checked={f.location_ids.includes(l.id)}
          onChange={() => setF({ ...f, location_ids: f.location_ids.includes(l.id) ? f.location_ids.filter((x) => x !== l.id) : [...f.location_ids, l.id] })} />{l.name}</label>)}</div>}
        {err && <p className="text-xs text-destructive">{err}</p>}
        <div className="flex justify-end"><Button onClick={async () => { try { await api("/api/users", { json: f }); setAdding(false); users.reload(); } catch (e: any) { setErr(e.message); } }}>Create user</Button></div></div></DialogContent></Dialog>}
  </Card>;
}

function Retention() {
  const r = useApi<any[]>("/api/retention-policies");
  const [out, setOut] = useState<any>(null);
  return <Card><CardHeader><CardTitle>Data retention</CardTitle><CardDescription>Data older than these periods is deleted automatically. Footage placed on a retention hold is exempt.</CardDescription></CardHeader>
    <CardContent>{!r.data ? <Loading /> : <div className="grid gap-3 md:grid-cols-5">{r.data.map((p) => <Field key={p.id} label={`${label(p.data_type)} (days)`}>
      <Input type="number" min={1} defaultValue={p.retain_days} onBlur={async (e) => { const v = Number(e.target.value); if (v !== p.retain_days && v >= 1) { await api(`/api/retention-policies/${p.id}`, { method: "PUT", json: { retain_days: v, enabled: p.enabled } }); r.reload(); } }} /></Field>)}</div>}
      <div className="mt-3 flex items-center gap-3"><Button size="sm" variant="outline" onClick={async () => { if (window.confirm("Permanently delete data older than the retention periods now?")) setOut(await api("/api/retention-policies/enforce", { method: "POST" })); }}>Enforce now</Button>
        {out && <span className="text-xs text-muted-foreground">Removed: {Object.entries(out).map(([k, v]) => `${k} ${v}`).join(", ")}</span>}</div></CardContent></Card>;
}

const gb = (b: number | null | undefined) => b == null ? "—" : `${(b / 1024 ** 3).toFixed(b < 10 * 1024 ** 3 ? 1 : 0)} GB`;

function Storage() {
  const s = useApi<any>("/api/media/storage");
  const d = s.data;
  const pct = d?.max_bytes ? Math.min(100, Math.round((d.used_bytes / d.max_bytes) * 100)) : null;
  return <Card><CardHeader><CardTitle>Recording storage</CardTitle><CardDescription>Video recorded by StoreVision on this server. When the size limit is reached or the disk runs low, the oldest footage is deleted first, even before its retention period; footage held for a case is never deleted. The limit is set by the administrator (<span className="font-mono">SV_RECORDING_MAX_GB</span>).</CardDescription></CardHeader>
    <CardContent>{s.error ? <p className="text-xs text-destructive">Could not load storage status.</p> : !d ? <Loading /> : !d.enabled ? <p className="text-sm text-muted-foreground">The video relay is not configured on this server.</p> :
      <div className="space-y-3">
        <div className="grid gap-3 text-sm md:grid-cols-4">
          <div><div className="text-xs text-muted-foreground">Recordings</div><div className="tabular font-medium">{gb(d.used_bytes)}{d.max_bytes ? ` of ${gb(d.max_bytes)}` : ""}</div></div>
          <div><div className="text-xs text-muted-foreground">Free on recordings disk</div><div className="tabular font-medium">{gb(d.free_bytes)} <span className="text-xs text-muted-foreground">(keeps {gb(d.min_free_bytes)} free)</span></div></div>
          <div><div className="text-xs text-muted-foreground">Recorded in the last 24 h</div><div className="tabular font-medium">{gb(d.last_24h_bytes)}</div></div>
          <div><div className="text-xs text-muted-foreground">Roughly fits</div><div className="tabular font-medium">{d.estimated_days != null ? `${d.estimated_days} days` : "—"}</div></div>
        </div>
        {pct != null && <div className="h-2 w-full overflow-hidden rounded bg-muted" role="progressbar" aria-label="Recording storage used" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}><div className={`h-full ${pct >= 90 ? "bg-destructive" : "bg-primary"}`} style={{ width: `${pct}%` }} /></div>}
        {!d.max_bytes && <p className="text-xs text-warning">No size limit is set. On Docker Desktop (Windows) free space cannot be measured reliably, so set <span className="font-mono">SV_RECORDING_MAX_GB</span>.</p>}
        <p className="text-xs text-muted-foreground">Held for cases: {gb(d.held_bytes)}. Cameras set to record during trading hours start {d.trading_margin_minutes} minutes before opening and stop {d.trading_margin_minutes} minutes after closing.</p>
      </div>}</CardContent></Card>;
}

function Audit({ tz }: { tz: string }) {
  const a = useApi<any>("/api/audit-logs?page_size=50");
  return <Card><CardHeader><CardTitle>Audit log</CardTitle><CardDescription>Append-only record of security-relevant actions (latest 50).</CardDescription></CardHeader>
    <CardContent className="max-h-96 overflow-auto p-0">{!a.data ? <Loading /> : <Table><THead><TR><TH>Time</TH><TH>User</TH><TH>Action</TH><TH>Entity</TH><TH>IP</TH></TR></THead>
      <TBody>{a.data.items.map((x: any) => <TR key={x.id}><TD className="whitespace-nowrap text-xs">{dateTime(x.created_at, tz)}</TD><TD className="text-xs">{x.user ?? "—"}</TD>
        <TD className="font-mono text-xs">{x.action}</TD><TD className="text-xs">{x.entity_type ? `${x.entity_type} ${x.entity_id ?? ""}` : "—"}</TD><TD className="text-xs">{x.ip ?? "—"}</TD></TR>)}</TBody></Table>}</CardContent></Card>;
}

function Demo() {
  const [busy, setBusy] = useState(false);
  const [res, setRes] = useState<any>(null);
  return <Card><CardHeader><CardTitle>Demonstration environment</CardTitle><CardDescription>Deletes all demonstration data and regenerates 30 days of synthetic history (about one minute). You will need to sign in again.</CardDescription></CardHeader>
    <CardContent><Button variant="destructive" size="sm" disabled={busy} onClick={async () => {
      if (!window.confirm("Reset the demonstration environment?")) return;
      setBusy(true); try { setRes(await api("/api/demo/reset", { method: "POST" })); window.location.href = "/login"; } catch (e: any) { setRes({ error: e.message }); } finally { setBusy(false); } }}>
      {busy ? "Resetting…" : "Reset demonstration data"}</Button>{res?.error && <p className="mt-2 text-xs text-destructive">{res.error}</p>}</CardContent></Card>;
}
