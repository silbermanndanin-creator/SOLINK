import { PlannedModule } from "@/components/app-shell";
export default function Page() {
  return <PlannedModule title="Live Cameras" phase={2}>
    <p>Live viewing requires converting camera RTSP streams into browser formats. Phase 2 adds a MediaMTX relay (WebRTC for low latency, HLS fallback) behind short-lived signed media tokens, with 1/4/9/16 layouts and full-screen view.</p>
    <p>Browsers cannot play RTSP directly, so no preview is shown here until the relay is running. Camera registration and health are available under Locations.</p>
  </PlannedModule>;
}
