import { PlannedModule } from "@/components/app-shell";
export default function Page() {
  return <PlannedModule title="Investigations" phase={3}>
    <p>Phase 3 adds case management: linking transactions, exceptions and saved clips, notes, reviewer assignment, findings, chain-of-custody records and evidence exports with SHA-256 manifests and expiring links.</p>
    <p>The database schema for cases is in place (the demonstration seed contains two example cases). Exception-level review with full history is available now under Exceptions.</p>
  </PlannedModule>;
}
