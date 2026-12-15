"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";
import {
  Bell, Building2, Camera, ChevronsLeft, ChevronsRight, Eye, FileBarChart, FolderSearch, Gauge, LogOut, Plug,
  Receipt, ScanEye, Settings, ShieldAlert, Video,
} from "lucide-react";
import { api } from "@/lib/api";
import { cn } from "@/lib/utils";
import { useSession } from "@/components/session";
import { ThemeToggle } from "@/components/theme";
import { Badge } from "@/components/ui/badge";

export const NAV = [
  { href: "/", label: "Overview", icon: Gauge, perm: "dashboard.view" },
  { href: "/live", label: "Live Cameras", icon: Camera, perm: "video.view" },
  { href: "/playback", label: "Video Playback", icon: Video, perm: "video.view" },
  { href: "/transactions", label: "Transactions", icon: Receipt, perm: "transactions.view" },
  { href: "/exceptions", label: "Exceptions", icon: ShieldAlert, perm: "exceptions.view" },
  { href: "/investigations", label: "Investigations", icon: FolderSearch, perm: "investigations.view" },
  { href: "/analytics", label: "Video Analytics", icon: ScanEye, perm: "dashboard.view" },
  { href: "/reports", label: "Reports", icon: FileBarChart, perm: "reports.view" },
  { href: "/alerts", label: "Alerts", icon: Bell, perm: null },
  { href: "/locations", label: "Locations", icon: Building2, perm: "transactions.view" },
  { href: "/integrations", label: "Integrations", icon: Plug, perm: "pos.import" },
  { href: "/settings", label: "Settings", icon: Settings, perm: null },
] as const;

export function AppShell({ children }: { children: React.ReactNode }) {
  const { me, can, locationId, setLocationId } = useSession();
  const path = usePathname();
  const [collapsed, setCollapsed] = useState(false);
  const [unread, setUnread] = useState(0);
  useEffect(() => { setCollapsed(localStorage.getItem("sv_sidebar") === "1"); }, []);
  useEffect(() => {
    const load = () => api<{ unread: number }>("/api/notifications?unread_only=true").then((r) => setUnread(r.unread)).catch(() => {});
    load();
    const t = setInterval(load, 60000);
    return () => clearInterval(t);
  }, []);
  const toggle = () => { setCollapsed(!collapsed); localStorage.setItem("sv_sidebar", collapsed ? "0" : "1"); };
  const logout = async () => { await api("/api/auth/logout", { method: "POST" }).catch(() => {}); window.location.href = "/login"; };
  const active = (href: string) => (href === "/" ? path === "/" : path.startsWith(href));

  return (
    <div className="flex min-h-screen">
      <aside className={cn("sticky top-0 flex h-screen flex-col bg-sidebar text-sidebar-foreground transition-all", collapsed ? "w-16" : "w-60")}>
        <div className="flex h-14 items-center gap-2 px-4">
          <div className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-primary text-primary-foreground"><Eye className="size-4" /></div>
          {!collapsed && <span className="font-semibold tracking-tight">StoreVision</span>}
        </div>
        <nav className="flex-1 space-y-0.5 overflow-y-auto px-2 py-2" aria-label="Main">
          {NAV.filter((n) => !n.perm || can(n.perm)).map((n) => (
            <Link key={n.href} href={n.href} title={n.label}
                  className={cn("flex items-center gap-3 rounded-md px-3 py-2 text-sm transition-colors",
                    active(n.href) ? "bg-white/10 text-white" : "text-sidebar-muted hover:bg-white/5 hover:text-white")}>
              <n.icon className="size-4 shrink-0" />
              {!collapsed && <span className="flex-1">{n.label}</span>}
              {!collapsed && n.href === "/alerts" && unread > 0 && <span className="rounded-full bg-warning px-1.5 text-[10px] font-semibold text-black">{unread}</span>}
            </Link>
          ))}
        </nav>
        <div className="border-t border-white/10 p-2">
          {!collapsed && <div className="px-3 py-2 text-xs"><div className="truncate font-medium">{me.full_name}</div>
            <div className="truncate text-sidebar-muted">{me.role.replace("_", " ")}</div></div>}
          <button onClick={logout} className="flex w-full items-center gap-3 rounded-md px-3 py-2 text-sm text-sidebar-muted hover:bg-white/5 hover:text-white">
            <LogOut className="size-4" />{!collapsed && "Sign out"}</button>
          <button onClick={toggle} className="flex w-full items-center gap-3 rounded-md px-3 py-2 text-sm text-sidebar-muted hover:bg-white/5 hover:text-white"
                  aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}>
            {collapsed ? <ChevronsRight className="size-4" /> : <><ChevronsLeft className="size-4" />Collapse</>}</button>
        </div>
      </aside>
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-30 flex h-14 items-center gap-3 border-b bg-background/95 px-6 backdrop-blur">
          <div className="text-sm font-medium text-muted-foreground">{me.organisation.name}</div>
          {me.organisation.is_demo && <Badge variant="demo">Demonstration data</Badge>}
          <div className="ml-auto flex items-center gap-2">
            <label className="sr-only" htmlFor="loc">Location</label>
            <select id="loc" value={locationId ?? ""} onChange={(e) => setLocationId(e.target.value ? Number(e.target.value) : null)}
                    className="h-8 rounded-md border bg-card px-2 text-sm">
              {me.locations.length > 1 && <option value="">All locations</option>}
              {me.locations.map((l) => <option key={l.id} value={l.id}>{l.name}</option>)}
            </select>
            <Link href="/alerts" className="relative rounded-md p-2 hover:bg-muted" aria-label={`Alerts (${unread} unread)`}>
              <Bell className="size-4" />
              {unread > 0 && <span className="absolute right-1 top-1 size-2 rounded-full bg-warning" />}
            </Link>
            <ThemeToggle />
          </div>
        </header>
        <main className="flex-1 p-6">{children}</main>
      </div>
    </div>
  );
}

export function PageHeader({ title, description, actions }: { title: string; description?: string; actions?: React.ReactNode }) {
  return (
    <div className="mb-5 flex flex-wrap items-end justify-between gap-3">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">{title}</h1>
        {description && <p className="mt-0.5 text-sm text-muted-foreground">{description}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </div>
  );
}

/** Honest placeholder for modules scheduled in later roadmap phases (no fake controls). */
export function PlannedModule({ title, phase, children }: { title: string; phase: number; children: React.ReactNode }) {
  return (
    <div>
      <PageHeader title={title} />
      <div className="rounded-lg border border-dashed bg-card p-8">
        <Badge variant="secondary">Planned - Phase {phase}</Badge>
        <div className="mt-3 max-w-2xl space-y-2 text-sm text-muted-foreground">{children}</div>
      </div>
    </div>
  );
}
