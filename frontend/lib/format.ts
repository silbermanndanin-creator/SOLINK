// All money arrives as integer cents; never do float arithmetic on it.
export function aud(cents: number | null | undefined, opts: { compact?: boolean } = {}): string {
  if (cents === null || cents === undefined) return "—";
  const neg = cents < 0;
  const abs = Math.abs(cents);
  const dollars = Math.floor(abs / 100);
  const c = String(abs % 100).padStart(2, "0");
  if (opts.compact && dollars >= 10000) return `${neg ? "-" : ""}$${(dollars / 1000).toFixed(1)}k`;
  return `${neg ? "-" : ""}$${dollars.toLocaleString("en-AU")}.${c}`;
}

export const DEFAULT_TZ = "Australia/Sydney";

export function dateTime(iso: string | null | undefined, tz = DEFAULT_TZ, withSeconds = true): string {
  if (!iso) return "—";
  return new Intl.DateTimeFormat("en-AU", {
    timeZone: tz, day: "2-digit", month: "2-digit", year: "numeric", hour: "numeric", minute: "2-digit",
    second: withSeconds ? "2-digit" : undefined, hour12: true,
  }).format(new Date(iso));
}

export function timeOnly(iso: string | null | undefined, tz = DEFAULT_TZ): string {
  if (!iso) return "—";
  return new Intl.DateTimeFormat("en-AU", { timeZone: tz, hour: "numeric", minute: "2-digit", second: "2-digit", hour12: true })
    .format(new Date(iso));
}

export function dateOnly(isoDate: string): string {
  const [y, m, d] = isoDate.split("-");
  return `${d}/${m}/${y}`;
}

export function tzName(iso: string, tz = DEFAULT_TZ): string {
  const parts = new Intl.DateTimeFormat("en-AU", { timeZone: tz, timeZoneName: "short" }).formatToParts(new Date(iso));
  return parts.find((p) => p.type === "timeZoneName")?.value ?? tz;
}

/** Local calendar date (YYYY-MM-DD) in a timezone. */
export function localDate(d: Date = new Date(), tz = DEFAULT_TZ): string {
  return new Intl.DateTimeFormat("en-CA", { timeZone: tz, year: "numeric", month: "2-digit", day: "2-digit" }).format(d);
}

export function addDays(isoDate: string, n: number): string {
  const d = new Date(`${isoDate}T12:00:00Z`);
  d.setUTCDate(d.getUTCDate() + n);
  return d.toISOString().slice(0, 10);
}

export const label = (s: string | null | undefined) =>
  !s ? "—" : s.replace(/_/g, " ").replace(/\b\w/g, (m) => m.toUpperCase());

/** Convert a wall-clock date ("YYYY-MM-DD") and time ("HH:MM[:SS]") in an IANA zone to a UTC Date. */
export function zonedToUtc(date: string, time: string, tz = DEFAULT_TZ): Date {
  const [y, mo, d] = date.split("-").map(Number);
  const [h, mi, s] = time.split(":").map(Number);
  const wanted = Date.UTC(y, mo - 1, d, h, mi, s || 0);
  let guess = wanted;
  for (let i = 0; i < 3; i++) {
    const parts = Object.fromEntries(new Intl.DateTimeFormat("en-AU", { timeZone: tz, hourCycle: "h23", year: "numeric",
      month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" })
      .formatToParts(new Date(guess)).map((p) => [p.type, p.value]));
    const shown = Date.UTC(+parts.year, +parts.month - 1, +parts.day, +parts.hour, +parts.minute, +parts.second);
    guess += wanted - shown;
  }
  return new Date(guess);
}

/** Local "HH:MM:SS" for a UTC instant in a zone. */
export function localTime(d: Date, tz = DEFAULT_TZ): string {
  return new Intl.DateTimeFormat("en-AU", { timeZone: tz, hourCycle: "h23", hour: "2-digit", minute: "2-digit", second: "2-digit" }).format(d);
}
