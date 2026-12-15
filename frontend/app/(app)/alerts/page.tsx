"use client";
import Link from "next/link";
import { PageHeader } from "@/components/app-shell";
import { SeverityBadge } from "@/components/domain";
import { useSession } from "@/components/session";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { EmptyState, ErrorState, Loading } from "@/components/ui/states";
import { api } from "@/lib/api";
import { dateTime } from "@/lib/format";
import { useApi } from "@/lib/hooks";

export default function Alerts() {
  const { tz } = useSession();
  const n = useApi<any>("/api/notifications");
  const act = async (id: number, a: string) => { await api(`/api/notifications/${id}/${a}`, { method: "POST" }); n.reload(); };
  return (
    <div>
      <PageHeader title="Alerts" description="In-app notifications, deduplicated per rule and location within each cooldown period."
        actions={<Button size="sm" variant="outline" onClick={async () => { await api("/api/notifications/read-all", { method: "POST" }); n.reload(); }}>Mark all read</Button>} />
      <Card>{n.error ? <ErrorState error={n.error} /> : !n.data ? <Loading /> : n.data.items.length === 0 ?
        <EmptyState title="No alerts">Alerts appear for new exceptions in the last 24 hours, camera faults and scheduled reports.</EmptyState> : (
        <ul className="divide-y">{n.data.items.map((x: any) => (
          <li key={x.id} className={`flex items-start gap-3 px-4 py-3 ${x.read_at ? "opacity-70" : ""}`}>
            <SeverityBadge s={x.severity} />
            <div className="min-w-0 flex-1"><div className="text-sm font-medium">{x.title} {x.escalation_level > 0 && <Badge variant="high">Escalated</Badge>}</div>
              <div className="whitespace-pre-line text-xs text-muted-foreground">{x.body}</div>
              <div className="mt-1 text-[11px] text-muted-foreground">{dateTime(x.created_at, tz, false)}{x.acknowledged_at && ` · acknowledged ${dateTime(x.acknowledged_at, tz, false)}`}</div></div>
            <div className="flex gap-2">{x.link && <Button size="sm" variant="ghost" asChild><Link href={x.link} onClick={() => act(x.id, "read")}>Open</Link></Button>}
              {!x.acknowledged_at && <Button size="sm" variant="outline" onClick={() => act(x.id, "acknowledge")}>Acknowledge</Button>}</div>
          </li>))}</ul>)}</Card>
    </div>
  );
}
