"use client";
import { createContext, useContext, useEffect, useState } from "react";
import { api } from "@/lib/api";

export type Me = {
  id: number; email: string; full_name: string; role: string; permissions: string[]; mfa_enabled: boolean;
  organisation: { id: number; name: string; timezone: string; currency: string; is_demo: boolean };
  locations: { id: number; code: string; name: string; timezone: string; is_demo: boolean }[];
  all_locations: boolean;
};
type Ctx = { me: Me; can: (p: string) => boolean; locationId: number | null; setLocationId: (id: number | null) => void;
             tz: string; refresh: () => void };
const SessionCtx = createContext<Ctx | null>(null);

export function SessionProvider({ children }: { children: React.ReactNode }) {
  const [me, setMe] = useState<Me | null>(null);
  const [failed, setFailed] = useState(false);
  const [locationId, setLoc] = useState<number | null>(null);
  const load = () => api<{ user: Me }>("/api/auth/me").then((r) => {
    setMe(r.user);
    const saved = Number(localStorage.getItem("sv_location") || 0);
    if (saved && r.user.locations.some((l) => l.id === saved)) setLoc(saved);
    else if (r.user.locations.length === 1) setLoc(r.user.locations[0].id);
  }).catch(() => setFailed(true));
  useEffect(() => { load(); }, []);
  useEffect(() => {
    if (failed) window.location.href = `/login?next=${encodeURIComponent(window.location.pathname)}`;
  }, [failed]);
  if (!me) return <div className="flex h-screen items-center justify-center text-sm text-muted-foreground">Loading StoreVision…</div>;
  const setLocationId = (id: number | null) => { setLoc(id); localStorage.setItem("sv_location", id ? String(id) : ""); };
  const tz = me.locations.find((l) => l.id === locationId)?.timezone ?? me.organisation.timezone;
  return <SessionCtx.Provider value={{ me, can: (p) => me.permissions.includes(p), locationId, setLocationId, tz, refresh: load }}>
    {children}
  </SessionCtx.Provider>;
}

export function useSession(): Ctx {
  const c = useContext(SessionCtx);
  if (!c) throw new Error("useSession outside provider");
  return c;
}
