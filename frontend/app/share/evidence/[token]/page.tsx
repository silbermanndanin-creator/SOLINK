"use client";
import { use, useEffect, useState } from "react";
import { Download, ShieldCheck } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Field, Input } from "@/components/ui/input";
import { dateTime } from "@/lib/format";

/** Public, unauthenticated page for an expiring evidence link. Every view and download is recorded by the server. */
export default function SharePage({ params }: { params: Promise<{ token: string }> }) {
  const { token } = use(params);
  const [info, setInfo] = useState<any>(null);
  const [gone, setGone] = useState<string | null>(null);
  const [passcode, setPasscode] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const base = `/api/share/evidence/${encodeURIComponent(token)}`;
  const load = async () => {
    const r = await fetch(base, { credentials: "omit", cache: "no-store" });
    if (r.ok) setInfo(await r.json());
    else setGone(r.status === 429 ? "Too many requests. Try again in a minute." : "This link is invalid, has expired, has been revoked or has no downloads left.");
  };
  useEffect(() => { load(); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const download = async () => {
    setBusy(true); setMsg(null);
    try {
      const r = await fetch(`${base}/download`, { method: "POST", credentials: "omit", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ passcode: passcode || null }) });
      if (r.status === 403) { setMsg("Incorrect passcode. Repeated failures revoke the link."); return; }
      if (!r.ok) { setGone("This link is no longer available."); return; }
      const blob = await r.blob();
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob); a.download = info.file_name; a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 10000);
      setMsg(`Downloaded. Check the file's SHA-256 matches ${r.headers.get("x-content-sha256") ?? info.sha256}.`);
      load();
    } finally { setBusy(false); }
  };
  return <main className="mx-auto flex min-h-screen max-w-lg flex-col justify-center p-6">
    <div className="mb-6 flex items-center gap-2 text-lg font-semibold"><ShieldCheck className="size-5 text-primary" />Evidence package</div>
    {gone ? <p className="rounded-md border p-4 text-sm">{gone}</p> : !info ? <p className="text-sm text-muted-foreground">Loading…</p> :
      <div className="space-y-4 rounded-lg border bg-card p-5 text-sm">
        <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
          <dt className="text-muted-foreground">Case</dt><dd className="font-mono">{info.case_reference}</dd>
          <dt className="text-muted-foreground">Prepared for</dt><dd>{info.recipient}</dd>
          <dt className="text-muted-foreground">File</dt><dd className="break-all">{info.file_name} ({Math.max(1, Math.round(info.size_bytes / 1000))} kB)</dd>
          <dt className="text-muted-foreground">SHA-256</dt><dd className="break-all font-mono text-[11px]">{info.sha256}</dd>
          <dt className="text-muted-foreground">Expires</dt><dd>{dateTime(info.expires_at)}</dd>
          <dt className="text-muted-foreground">Downloads left</dt><dd>{info.downloads_remaining}</dd>
        </dl>
        {info.contains_original_footage && <p className="rounded border border-amber-300 bg-amber-50 p-2 text-xs dark:bg-amber-950/30">Contains unredacted CCTV footage.</p>}
        <p className="text-xs text-muted-foreground">{info.notice}</p>
        {info.requires_passcode && <Field label="Passcode"><Input type="password" value={passcode} onChange={(e) => setPasscode(e.target.value)} autoComplete="off" /></Field>}
        {msg && <p className="break-all text-xs">{msg}</p>}
        <Button onClick={download} disabled={busy || (info.requires_passcode && !passcode)}><Download />{busy ? "Downloading…" : "Download package"}</Button>
      </div>}
  </main>;
}
