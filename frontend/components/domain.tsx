"use client";
import { AlertTriangle, CameraOff, CheckCircle2, Clock, Info, VideoOff } from "lucide-react";
import { aud, dateTime, label, timeOnly } from "@/lib/format";
import { cn } from "@/lib/utils";
import { Badge } from "@/components/ui/badge";
import { useSession } from "@/components/session";
import { EvidencePlayer, useMediaStatus } from "@/components/video";

export const STATUS_LABEL: Record<string, string> = {
  unreviewed: "Unreviewed", under_investigation: "Under investigation", legitimate: "Legitimate transaction",
  operational_error: "Operational error", substantiated_policy_breach: "Substantiated policy breach",
  insufficient_evidence: "Insufficient evidence",
};

export function SeverityBadge({ s }: { s: string }) {
  return <Badge variant={s as any}>{label(s)}</Badge>;
}

export function ReviewStatus({ s }: { s: string }) {
  const v = s === "unreviewed" ? "secondary" : s === "under_investigation" ? "medium" : s === "substantiated_policy_breach" ? "high" : "success";
  return <Badge variant={v as any}>{STATUS_LABEL[s] ?? label(s)}</Badge>;
}

export function TxStatus({ s }: { s: string }) {
  const v = s === "completed" ? "success" : s === "deleted" || s === "voided" ? "high" : s.includes("refund") ? "medium" : "secondary";
  return <Badge variant={v as any}>{label(s)}</Badge>;
}

export function Stat({ title, value, sub, tone, icon }: { title: string; value: React.ReactNode; sub?: React.ReactNode;
  tone?: "warn" | "bad" | "good"; icon?: React.ReactNode }) {
  return (
    <div className="rounded-lg border bg-card p-4 shadow-sm">
      <div className="flex items-center justify-between text-xs font-medium text-muted-foreground">{title}{icon}</div>
      <div className={cn("mt-1 text-2xl font-semibold tabular", tone === "bad" && "text-destructive", tone === "warn" && "text-warning",
        tone === "good" && "text-success")}>{value}</div>
      {sub && <div className="mt-0.5 text-xs text-muted-foreground">{sub}</div>}
    </div>
  );
}

export function Receipt({ data, tz }: { data: any; tz: string }) {
  const t = data.transaction;
  return (
    <div className="rounded-md border bg-card font-mono text-xs">
      <div className="border-b p-3 text-center">
        <div className="font-sans text-sm font-semibold">{data.location.name}</div>
        <div className="text-muted-foreground">{data.register?.name ?? "Unknown register"} · Operator {t.operator_ref ?? "—"}</div>
        <div className="text-muted-foreground">Txn {t.external_id}{t.order_id ? ` · Order ${t.order_id}` : ""}</div>
        <div className="text-muted-foreground">{dateTime(t.completed_at ?? t.first_event_at, tz)}</div>
      </div>
      <div className="space-y-1 p-3">
        {data.items.length === 0 && <div className="text-muted-foreground">No line items supplied by POS</div>}
        {data.items.map((i: any) => (
          <div key={i.id} className={cn("flex justify-between gap-2", i.is_voided && "text-destructive line-through")}>
            <span>{Number(i.quantity)} × {i.product_name}</span><span>{aud(i.line_total_cents)}</span>
          </div>
        ))}
      </div>
      <div className="space-y-1 border-t p-3">
        {t.discount_cents > 0 && <Row k="Discount" v={`-${aud(t.discount_cents)}`} />}
        <Row k="Total (incl. GST)" v={aud(t.gross_cents)} bold />
        <Row k="GST" v={t.gst_cents != null ? aud(t.gst_cents) : data.gst_derived_cents != null ? `${aud(data.gst_derived_cents)}*` : "—"} />
        {data.payments.map((p: any, n: number) => (
          <div key={n}>
            <Row k={`Paid ${label(p.method)}`} v={aud(p.amount_cents)} />
            {p.tendered_cents != null && <Row k="Tendered" v={aud(p.tendered_cents)} />}
            {p.change_cents != null && <Row k="Change" v={aud(p.change_cents)} />}
          </div>
        ))}
        {t.refund_cents > 0 && <Row k="Refunded" v={`-${aud(t.refund_cents)}`} />}
        <div className="pt-1 text-center"><TxStatus s={t.status} /></div>
        {data.gst_note && <p className="pt-1 font-sans text-[10px] text-muted-foreground">* {data.gst_note}</p>}
      </div>
    </div>
  );
}
const Row = ({ k, v, bold }: { k: string; v: string; bold?: boolean }) =>
  <div className={cn("flex justify-between", bold && "font-semibold")}><span>{k}</span><span>{v}</span></div>;

export function EventTimeline({ events, tz, onSelect, selected }: { events: any[]; tz: string; onSelect?: (id: number) => void; selected?: number }) {
  return (
    <ol className="space-y-1">
      {events.map((e) => (
        <li key={e.id}>
          <button onClick={() => onSelect?.(e.id)} disabled={!onSelect}
                  className={cn("w-full rounded-md border px-3 py-2 text-left text-xs transition-colors hover:bg-muted",
                    selected === e.id && "border-primary bg-accent")}>
            <div className="flex items-center justify-between gap-2">
              <span className="font-medium">{label(e.event_type)}{e.derived && <span className="ml-1 text-muted-foreground">(from final record)</span>}</span>
              <span className="tabular text-muted-foreground">{timeOnly(e.normalized_event_time, tz)}</span>
            </div>
            <div className="mt-0.5 flex flex-wrap gap-x-3 text-muted-foreground">
              {e.amount_cents != null && <span>{aud(e.amount_cents)}</span>}
              {e.operator_ref && <span>Op {e.operator_ref}</span>}
              {e.manager_ref && <span>Mgr {e.manager_ref}</span>}
              {e.reason && <span>“{e.reason}”</span>}
              {e.time_ambiguous && <span className="text-warning">DST-ambiguous time</span>}
            </div>
            <div className="mt-0.5 text-[10px] text-muted-foreground">POS raw: {e.source_event_time_raw ?? "—"} · received {dateTime(e.ingested_at, tz)}</div>
          </button>
        </li>
      ))}
    </ol>
  );
}

const COVERAGE = {
  available: { icon: CheckCircle2, cls: "text-success", text: "Footage covers the full evidence window" },
  partial: { icon: AlertTriangle, cls: "text-warning", text: "Footage only partly covers the window" },
  missing: { icon: VideoOff, cls: "text-destructive", text: "No recorded footage for this window" },
} as const;

/** Evidence-window resolution per linked camera. Shows real availability; never a fake preview. */
export function VideoEvidence({ video, tz, context = {}, onChanged }: {
  video: any; tz: string; context?: { transactionId?: number; exceptionId?: number; eventId?: number }; onChanged?: () => void;
}) {
  const media = useMediaStatus();
  const { can } = useSession();
  if (!video) return null;
  if (video.status === "no_register" || video.status === "no_camera_mapped") {
    return <div className="flex items-start gap-2 rounded-md border border-dashed p-4 text-sm text-muted-foreground"><CameraOff className="mt-0.5 size-4" />{video.message}</div>;
  }
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground">
        <span>POS time {timeOnly(video.pos_time, tz)}</span>
        <span>Register clock offset {video.register.clock_offset_seconds >= 0 ? "+" : ""}{video.register.clock_offset_seconds}s</span>
        <span>Calibration samples {video.calibration.count}</span>
      </div>
      {video.cameras.map((c: any) => {
        const cov = COVERAGE[c.coverage.status as keyof typeof COVERAGE];
        return (
          <div key={c.camera_id} className="rounded-md border">
            <div className="flex items-center justify-between gap-2 border-b px-3 py-2">
              <div className="text-sm font-medium">{c.camera_name} {c.is_primary && <Badge variant="secondary">Primary</Badge>}</div>
              <div className="flex items-center gap-1.5">{c.coverage.status === "partial" && <Badge variant="medium">Partial footage</Badge>}<ConfidenceBadge level={c.confidence.level} /></div>
            </div>
            {c.coverage.status !== "missing" && media?.enabled && can("video.view")
              ? <EvidencePlayer cam={c} video={video} tz={tz} context={context} onCalibrated={onChanged} />
              : <div className="flex aspect-video items-center justify-center bg-black/90 text-center text-xs text-white/80">
                <div className="flex max-w-xs flex-col items-center gap-2 p-4">
                  <cov.icon className={cn("size-6", cov.cls)} />
                  <div>{cov.text}</div>
                  {c.coverage.status !== "missing" && !media?.enabled && <div className="text-white/60">Footage is indexed but the video relay is not configured, so it cannot be played here.</div>}
                  {c.coverage.status !== "missing" && media?.enabled && !can("video.view") && <div className="text-white/60">Your role does not include viewing video.</div>}
                </div>
              </div>}
            <div className="space-y-1 px-3 py-2 text-xs">
              <div className="flex flex-wrap gap-x-4 text-muted-foreground">
                <span><Clock className="mr-1 inline size-3" />Seek {timeOnly(c.seek_time, tz)}</span>
                <span>Window {timeOnly(c.window_start, tz)} – {timeOnly(c.window_end, tz)} (−{c.pre_seconds}s / +{c.post_seconds}s)</span>
                <span>Covered {c.coverage.covered_seconds}s of {c.coverage.window_seconds}s</span>
              </div>
              {c.coverage.gaps.length > 0 && <div className="text-warning">Gaps: {c.coverage.gaps.map((g: any) => `${timeOnly(g.start, tz)}–${timeOnly(g.end, tz)}`).join(", ")}</div>}
              <ul className="text-muted-foreground">{c.confidence.reasons.map((r: string) => <li key={r} className="flex gap-1"><Info className="mt-0.5 size-3 shrink-0" />{r}</li>)}</ul>
            </div>
          </div>
        );
      })}
    </div>
  );
}

export function ConfidenceBadge({ level }: { level: string }) {
  return <Badge variant={level === "high" ? "success" : level === "medium" ? "medium" : "high"}>Sync confidence: {level}</Badge>;
}
