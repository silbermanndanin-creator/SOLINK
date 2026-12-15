# Camera setup and transaction-video sync

> **Phase status.** Phase 1 stores cameras, streams (encrypted), health events, register↔camera mappings and clock
> calibrations, and computes evidence windows and coverage. **Live view, recording, playback and MP4 export are Phase 2**
> (MediaMTX relay). Browsers cannot play RTSP; StoreVision will never hand an RTSP URL to a browser.

## 1. Inventory (needed from the store)

For each camera: location in the store, make/model, NVR or direct, RTSP main and sub-stream URLs, resolution/fps/codec
(H.264 strongly preferred for browser compatibility; H.265 needs transcoding), whether it covers a register or cash area,
and whether it records audio (**audio must stay disabled** unless legal advice says otherwise).

Camera/NVR models at the pilot site are **not yet known**. ONVIF discovery is planned for Phase 2 and is optional; many NVRs
expose per-channel RTSP URLs instead.

## 2. Add a camera

Locations → Register camera. Enter the RTSP URL and, separately, the username/password. StoreVision:
- strips any `user:pass@` from the URL, encrypts the URL and credentials with `SV_CREDENTIAL_ENCRYPTION_KEY` (Fernet),
- never returns them in API responses (only `has_credentials: true` and the host),
- redacts credentials from logs.

Use a dedicated **read-only / viewer** account on each camera or NVR. Do not change live camera or NVR settings from StoreVision.

## 3. Map registers to cameras

Locations → a register → Link camera. Each link has:
- **primary** flag (shown first),
- **camera offset** (seconds, for cameras whose own clock differs from the NVR's),
- **pre / post seconds** (default 30 s before and 60 s after the POS event).

A register with no linked camera shows "No camera linked to this register" on every transaction — never a guess.

## 4. Calibrate the clocks

POS and NVR clocks drift. To calibrate a register:
1. Find a transaction you can see on video (e.g. the drawer opening, or a receipt printing).
2. Locations → register → **Calibrate**: enter the POS event time and the time shown on the footage when it happened.
3. StoreVision stores the sample and sets the register offset to the **median of the last 10 samples**.

Offsets apply at view time, so a new calibration corrects all historical evidence windows without altering stored events.
Recalibrate monthly and after DST changes, NVR replacement or POS updates.

**Sync confidence** shown on every evidence panel:

| Level | Meaning |
|---|---|
| High | Calibrated, samples agree within 5 s, last calibration < 30 days, footage covers the window |
| Medium | Samples disagree by > 5 s, calibration older than 30 days, or footage partially missing |
| Low | Never calibrated, or the event fell in the repeated DST hour |

## 5. Network guidance

- Keep cameras on a separate VLAN with no internet access; allow only the StoreVision host to reach RTSP (554) / ONVIF (80/443).
- Do not port-forward cameras or NVRs. Remote access is through the StoreVision web UI only.
- Use sub-streams for live grids and analytics; main streams for recording/evidence.

## 6. Health monitoring

Camera status (online / offline / degraded) and health events are stored now and shown on the overview. Automated probing
(RTSP reachability, frame freshness, recording gaps) and offline alerts arrive with the Phase 2 relay.
