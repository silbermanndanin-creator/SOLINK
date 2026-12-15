"use client";
import { useState } from "react";
import { Plus, Trash2 } from "lucide-react";
import { PageHeader } from "@/components/app-shell";
import { SeverityBadge } from "@/components/domain";
import { useSession } from "@/components/session";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Field, Input, Select, Textarea } from "@/components/ui/input";
import { ErrorState, Loading } from "@/components/ui/states";
import { Table, TBody, TD, TH, THead, TR } from "@/components/ui/table";
import { api, qs } from "@/lib/api";
import { addDays, label, localDate } from "@/lib/format";
import { useApi } from "@/lib/hooks";

type Cond = { field: string; cmp: string; value: any };
const DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];

export default function RulesPage() {
  const { can } = useSession();
  const rules = useApi<any>("/api/rules");
  const schema = useApi<any>("/api/rules/schema");
  const [editing, setEditing] = useState<any | null>(null);
  const toggle = async (r: any) => { await api(`/api/rules/${r.id}`, { method: "PATCH", json: { enabled: !r.enabled } }); rules.reload(); };
  return (
    <div>
      <PageHeader title="Exception rules" description="Rules only run when the connected POS supplies the data they need."
        actions={can("rules.manage") && <Button size="sm" onClick={() => setEditing({ isNew: true })}><Plus />New rule</Button>} />
      {rules.data && <p className="mb-3 text-xs text-muted-foreground">POS data available: {rules.data.capabilities.length ? rules.data.capabilities.map(label).join(", ") : "none — configure an integration"}</p>}
      <Card>{rules.error ? <ErrorState error={rules.error} /> : !rules.data ? <Loading /> : (
        <Table><THead><TR><TH>Rule</TH><TH>Severity</TH><TH>Availability</TH><TH className="text-right">Last 30 days</TH><TH>Enabled</TH><TH /></TR></THead>
          <TBody>{rules.data.items.map((r: any) => (
            <TR key={r.id}><TD><div className="font-medium">{r.name} {!r.is_builtin && <Badge variant="secondary">Custom</Badge>}</div>
              <div className="text-xs text-muted-foreground">{r.description}</div></TD>
              <TD><SeverityBadge s={r.severity} /></TD>
              <TD>{r.available ? <Badge variant="success">Active data</Badge> :
                <span className="text-xs text-warning">Needs: {r.missing_capability_labels.join(", ")}</span>}</TD>
              <TD className="text-right tabular">{r.exception_count_30d}</TD>
              <TD><input type="checkbox" checked={r.enabled} disabled={!can("rules.manage")} onChange={() => toggle(r)} aria-label={`Enable ${r.name}`} /></TD>
              <TD>{can("rules.manage") && <Button size="sm" variant="ghost" onClick={() => setEditing(r)}>Edit</Button>}</TD></TR>))}</TBody></Table>)}</Card>
      {editing && schema.data && <RuleBuilder rule={editing} schema={schema.data} onClose={() => setEditing(null)} onSaved={() => { setEditing(null); rules.reload(); }} />}
    </div>
  );
}

function RuleBuilder({ rule, schema, onClose, onSaved }: { rule: any; schema: any; onClose: () => void; onSaved: () => void }) {
  const { tz } = useSession();
  const d = rule.definition ?? {};
  const [name, setName] = useState(rule.name ?? "");
  const [description, setDescription] = useState(rule.description ?? "");
  const [severity, setSeverity] = useState(rule.severity ?? "medium");
  const [eventTypes, setEventTypes] = useState<string[]>(d.event_types ?? []);
  const [op, setOp] = useState(d.conditions?.op ?? "and");
  const [conds, setConds] = useState<Cond[]>((d.conditions?.items ?? []).filter((c: any) => "field" in c));
  const [agg, setAgg] = useState<any>(d.aggregate ?? null);
  const [payments, setPayments] = useState<string[]>(d.scope?.payment_methods ?? []);
  const [days, setDays] = useState<string[]>(d.schedule?.days ?? []);
  const [start, setStart] = useState(d.schedule?.start ?? "");
  const [end, setEnd] = useState(d.schedule?.end ?? "");
  const [notify, setNotify] = useState(rule.notify ?? { in_app: true, email: false, cooldown_minutes: 30 });
  const [test, setTest] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const source = d.source ?? "events";

  const toValue = (c: Cond) => {
    const t = schema.fields[c.field];
    if (["is_null", "not_null"].includes(c.cmp)) return null;
    if (t === "bool") return c.value === true || c.value === "true";
    if (["in", "not_in"].includes(c.cmp)) return String(c.value).split(",").map((s) => s.trim()).filter(Boolean);
    if (t === "int" || t === "float") return Number(c.value);
    return c.value;
  };
  const definition = () => ({
    source, event_types: source === "events" ? eventTypes : [], requires: d.requires ?? [],
    conditions: { op, items: conds.map((c) => ({ field: c.field, cmp: c.cmp, value: toValue(c) })) },
    ...(agg ? { aggregate: { group_by: agg.group_by, window_minutes: Number(agg.window_minutes), min_count: Number(agg.min_count) } } : {}),
    scope: { location_ids: d.scope?.location_ids ?? [], register_ids: d.scope?.register_ids ?? [], payment_methods: payments },
    ...(days.length || (start && end) ? { schedule: { days, start: start || null, end: end || null } } : {}),
  });
  const runTest = async () => {
    setErr(null);
    const to = localDate(new Date(), tz);
    try { setTest(await api("/api/rules/test", { json: { date_from: addDays(to, -30), date_to: to, definition: definition(), severity } })); }
    catch (e) { setErr(e instanceof Error ? e.message : String(e)); }
  };
  const save = async () => {
    setErr(null);
    try {
      if (rule.isNew) await api("/api/rules", { json: { name, description, severity, definition: definition(), notify } });
      else await api(`/api/rules/${rule.id}`, { method: "PATCH", json: { name, description, severity, definition: definition(), notify } });
      onSaved();
    } catch (e) { setErr(e instanceof Error ? e.message : String(e)); }
  };
  const toggleIn = (arr: string[], set: (v: string[]) => void, v: string) => set(arr.includes(v) ? arr.filter((x) => x !== v) : [...arr, v]);

  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent title={rule.isNew ? "New rule" : `Edit: ${rule.name}`} description="Thresholds use cents for money fields (e.g. 5000 = $50.00)." className="max-w-2xl">
        <div className="space-y-4 text-sm">
          <div className="grid grid-cols-3 gap-3"><Field label="Name" className="col-span-2"><Input value={name} onChange={(e) => setName(e.target.value)} /></Field>
            <Field label="Severity"><Select value={severity} onChange={(e) => setSeverity(e.target.value)}>{schema.severities.map((s: string) => <option key={s}>{s}</option>)}</Select></Field></div>
          <Field label="Description"><Textarea value={description} onChange={(e) => setDescription(e.target.value)} className="min-h-12" /></Field>
          {source === "events" ? <fieldset><legend className="mb-1 text-xs font-medium text-muted-foreground">Event types</legend>
            <div className="flex flex-wrap gap-2">{schema.event_types.map((t: string) => <label key={t} className="flex items-center gap-1 rounded border px-2 py-1 text-xs">
              <input type="checkbox" checked={eventTypes.includes(t)} onChange={() => toggleIn(eventTypes, setEventTypes, t)} />{label(t)}</label>)}</div></fieldset>
            : <p className="text-xs text-muted-foreground">Source: {source} records</p>}
          <fieldset className="space-y-2"><legend className="mb-1 flex items-center gap-2 text-xs font-medium text-muted-foreground">Conditions — match
            <Select className="h-7 w-20" value={op} onChange={(e) => setOp(e.target.value)}><option value="and">ALL</option><option value="or">ANY</option></Select></legend>
            {conds.map((c, i) => (<div key={i} className="flex gap-2">
              <Select value={c.field} onChange={(e) => setConds(conds.map((x, j) => j === i ? { ...x, field: e.target.value } : x))}>
                {Object.keys(schema.fields).map((f) => <option key={f} value={f}>{label(f)}</option>)}</Select>
              <Select className="w-32" value={c.cmp} onChange={(e) => setConds(conds.map((x, j) => j === i ? { ...x, cmp: e.target.value } : x))}>
                {schema.comparators.map((f: string) => <option key={f}>{f}</option>)}</Select>
              <Input value={Array.isArray(c.value) ? c.value.join(",") : String(c.value ?? "")} onChange={(e) => setConds(conds.map((x, j) => j === i ? { ...x, value: e.target.value } : x))} />
              <Button variant="ghost" size="icon" aria-label="Remove condition" onClick={() => setConds(conds.filter((_, j) => j !== i))}><Trash2 /></Button></div>))}
            <Button variant="outline" size="sm" onClick={() => setConds([...conds, { field: "amount_cents", cmp: "gte", value: 0 }])}><Plus />Add condition</Button></fieldset>
          <fieldset><label className="flex items-center gap-2 text-xs font-medium"><input type="checkbox" checked={!!agg}
            onChange={(e) => setAgg(e.target.checked ? { group_by: "operator_ref", window_minutes: 60, min_count: 3 } : null)} />Only flag repeated occurrences (frequency rule)</label>
            {agg && <div className="mt-2 grid grid-cols-3 gap-2">
              <Field label="Group by"><Select value={agg.group_by} onChange={(e) => setAgg({ ...agg, group_by: e.target.value })}>{schema.group_by.map((g: string) => <option key={g} value={g}>{label(g)}</option>)}</Select></Field>
              <Field label="Within minutes"><Input type="number" min={1} value={agg.window_minutes} onChange={(e) => setAgg({ ...agg, window_minutes: e.target.value })} /></Field>
              <Field label="At least"><Input type="number" min={2} value={agg.min_count} onChange={(e) => setAgg({ ...agg, min_count: e.target.value })} /></Field></div>}</fieldset>
          <div className="grid grid-cols-2 gap-3">
            <fieldset><legend className="mb-1 text-xs font-medium text-muted-foreground">Payment methods (none = any)</legend>
              <div className="flex gap-2">{["cash", "card", "mixed", "other"].map((p) => <label key={p} className="flex items-center gap-1 text-xs">
                <input type="checkbox" checked={payments.includes(p)} onChange={() => toggleIn(payments, setPayments, p)} />{label(p)}</label>)}</div></fieldset>
            <fieldset><legend className="mb-1 text-xs font-medium text-muted-foreground">Active days / hours (local)</legend>
              <div className="flex flex-wrap gap-1">{DAYS.map((dd) => <label key={dd} className="flex items-center gap-0.5 text-xs">
                <input type="checkbox" checked={days.includes(dd)} onChange={() => toggleIn(days, setDays, dd)} />{label(dd)}</label>)}</div>
              <div className="mt-1 flex gap-2"><Input type="time" value={start} onChange={(e) => setStart(e.target.value)} aria-label="Start time" />
                <Input type="time" value={end} onChange={(e) => setEnd(e.target.value)} aria-label="End time" /></div></fieldset></div>
          <fieldset className="flex flex-wrap items-center gap-4 text-xs"><legend className="mb-1 text-xs font-medium text-muted-foreground">Notifications</legend>
            <label className="flex items-center gap-1"><input type="checkbox" checked={notify.in_app} onChange={(e) => setNotify({ ...notify, in_app: e.target.checked })} />In-app</label>
            <label className="flex items-center gap-1"><input type="checkbox" checked={notify.email} onChange={(e) => setNotify({ ...notify, email: e.target.checked })} />Email</label>
            <label className="flex items-center gap-1">Cooldown<Input type="number" className="h-7 w-20" value={notify.cooldown_minutes} onChange={(e) => setNotify({ ...notify, cooldown_minutes: Number(e.target.value) })} />min</label></fieldset>
          {test && <div className="rounded-md bg-muted p-3 text-xs"><b>{test.matches}</b> matches in the last 30 days (dry run, nothing saved).
            <ul className="mt-1 list-disc pl-4">{test.sample.slice(0, 3).map((s: any, i: number) => <li key={i}>{s.explanation}</li>)}</ul></div>}
          {err && <p className="text-xs text-destructive">{err}</p>}
          <div className="flex justify-end gap-2"><Button variant="outline" onClick={runTest}>Test on last 30 days</Button><Button onClick={save} disabled={name.length < 3}>Save rule</Button></div>
        </div>
      </DialogContent>
    </Dialog>
  );
}
