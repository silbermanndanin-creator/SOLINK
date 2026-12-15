import { PlannedModule } from "@/components/app-shell";
export default function Page() {
  return <PlannedModule title="Video Playback" phase={2}>
    <p>Phase 2 adds continuous recording, a recording-availability timeline with gaps, motion and transaction markers, speed controls, synchronised multi-camera playback and MP4 export.</p>
    <p>Already available: every transaction and exception resolves its linked cameras, the calibrated seek time, the evidence window and real footage coverage (including explicit missing-footage states).</p>
  </PlannedModule>;
}
