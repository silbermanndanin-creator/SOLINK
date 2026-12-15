"""Relay helpers that need no running relay."""
from datetime import UTC, datetime

import pytest

from app.api.media import rewrite_playlist
from app.services.media import camera_id_from_path, parse_segment_start


def test_segment_filename_parsing():
    assert parse_segment_start("2026-12-15_22-26-10-656563_Z.mp4") == datetime(2026, 12, 15, 22, 26, 10, 656563, UTC)
    assert parse_segment_start("2026-04-05_02-30-00-000000_+1100.mp4") == datetime(2026, 4, 4, 15, 30, tzinfo=UTC)
    assert parse_segment_start("2026-12-15_22-26-10-656563.mp4") == datetime(2026, 12, 15, 22, 26, 10, 656563, UTC)
    assert parse_segment_start("notes.txt") is None
    assert camera_id_from_path("cam-12") == 12 and camera_id_from_path("ext-1") is None
    assert camera_id_from_path("cam-x") is None


def test_playlist_rewrite_adds_token_everywhere():
    pl = ('#EXTM3U\n#EXT-X-MAP:URI="init.mp4"\n#EXTINF:1.0,\nseg1.mp4\n'
          '#EXT-X-MEDIA:TYPE=AUDIO,URI="audio.m3u8?a=1"\nvideo.m3u8')
    out = rewrite_playlist(pl, "T")
    assert 'URI="init.mp4?token=T"' in out and "seg1.mp4?token=T" in out
    assert 'URI="audio.m3u8?a=1&token=T"' in out and "video.m3u8?token=T" in out


def test_source_url_encodes_credentials_and_rejects_unsafe(db):
    from app.core.security import encrypt_secret
    from app.models import Camera, CameraStream
    from app.services.media import source_url
    cam = Camera(organisation_id=1, location_id=1, name="x", username_enc=encrypt_secret("u ser"),
                 password_enc=encrypt_secret("p@$s/:"))
    cam.id = -1

    class FakeDB:
        def __init__(self, url):
            self.url = url

        def scalars(self, _q):
            return [CameraStream(camera_id=-1, kind="main", url_enc=encrypt_secret(self.url))]

    assert source_url(FakeDB("rtsp://10.0.0.5:554/Streaming/101"), cam) == \
        "rtsp://u%20ser:p%40%24s%2F%3A@10.0.0.5:554/Streaming/101"
    with pytest.raises(ValueError):
        source_url(FakeDB("http://10.0.0.5/stream"), cam)
    with pytest.raises(ValueError):
        source_url(FakeDB("rtsp://10.0.0.5/$(reboot)"), cam)


def test_relay_config_diff_ignores_duration_formatting():
    from app.services.media import _differs
    have = {"recordSegmentDuration": "1m0s", "recordDeleteAfter": "", "record": True}
    assert not _differs({"recordSegmentDuration": "60s", "record": True}, have)
    assert _differs({"recordSegmentDuration": "5m"}, have)
    assert _differs({"record": False}, have)
