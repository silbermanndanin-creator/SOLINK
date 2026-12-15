"""Helpers to run a real MediaMTX relay and FFmpeg publishers in tests."""
import os
import signal
import subprocess
import time
from pathlib import Path

import httpx

CONF = Path(__file__).resolve().parents[2] / "deploy" / "mediamtx" / "mediamtx.yml"


class Relay:
    def __init__(self, binary: str, cfg: dict):
        self.binary, self.cfg, self.proc = binary, cfg, None
        self.log = Path(cfg["recordings"]).parent / f"mediamtx-{cfg['api']}.log"

    @property
    def rtsp(self) -> str:
        return f"rtsp://127.0.0.1:{self.cfg['rtsp']}"

    def start(self) -> None:
        c = self.cfg
        env = {**os.environ, "MTX_AUTHINTERNALUSERS_0_PASS": c["password"],
               "MTX_APIADDRESS": f"127.0.0.1:{c['api']}", "MTX_HLSADDRESS": f"127.0.0.1:{c['hls']}",
               "MTX_PLAYBACKADDRESS": f"127.0.0.1:{c['playback']}", "MTX_RTSPADDRESS": f"127.0.0.1:{c['rtsp']}",
               "MTX_PATHDEFAULTS_RECORDPATH": f"{c['recordings']}/%path/%Y-%m-%d_%H-%M-%S-%f_%z"}
        self.proc = subprocess.Popen([self.binary, str(CONF)], env=env, stdout=self.log.open("ab"),
                                     stderr=subprocess.STDOUT, start_new_session=True)
        for _ in range(100):
            try:
                if httpx.get(f"http://127.0.0.1:{c['api']}/v3/paths/list", auth=("storevision", c["password"]),
                             timeout=1).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.1)
        raise RuntimeError("relay did not start; see " + str(self.log))

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGTERM)  # also stops its FFmpeg children
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                os.killpg(self.proc.pid, signal.SIGKILL)
        self.proc = None

    def api(self, method: str, path: str, **kw) -> httpx.Response:
        return httpx.request(method, f"http://127.0.0.1:{self.cfg['api']}{path}",
                             auth=("storevision", self.cfg["password"]), timeout=10, **kw)


def publish(url: str, *, audio: bool = True) -> subprocess.Popen:
    """Publish a synthetic H.264 (+AAC) stream, standing in for an IP camera."""
    args = ["ffmpeg", "-nostdin", "-loglevel", "error", "-re", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=10"]
    if audio:
        args += ["-f", "lavfi", "-i", "sine=frequency=440"]
    args += ["-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-pix_fmt", "yuv420p", "-g", "20"]
    if audio:
        args += ["-c:a", "aac"]
    args += ["-f", "rtsp", "-rtsp_transport", "tcp", url]
    return subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def wait_until(fn, timeout: float = 30, interval: float = 0.5):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        last = fn()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError(f"condition not met within {timeout}s (last={last!r})")
