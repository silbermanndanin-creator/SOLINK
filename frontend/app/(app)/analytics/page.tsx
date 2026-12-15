import { PlannedModule } from "@/components/app-shell";
export default function Page() {
  return <PlannedModule title="Video Analytics" phase={4}>
    <p>Phase 4 adds on-premises computer vision on camera sub-streams: motion, anonymous person and vehicle detection, zones, line crossing, occupancy, queue and dwell estimates, and after-hours alerts.</p>
    <p>No facial recognition, biometric identification, emotion recognition or cross-camera identity tracking will be implemented. Camera-derived waiting times will be labelled as estimates.</p>
  </PlannedModule>;
}
