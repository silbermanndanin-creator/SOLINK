# Installing StoreVision on the Coogee store PC (Windows) and linking the Hikvision NVR

This guide covers running StoreVision on the Windows PC in the store. That PC can already reach the Hikvision NVR, and
StoreVision runs on it under Docker Desktop. It **only reads** video from the NVR over RTSP: it never changes NVR
settings, and the NVR keeps recording exactly as it does today.

Known details for Coogee:

| | |
|---|---|
| NVR address | `192.168.1.6` (gateway `192.168.1.1`, from the NVR's network page) |
| NVR user for StoreVision | `coogee` (the existing account; a separate user cannot be created on this NVR) |
| Trading hours | 08:30–22:00 every day |

What was tested: on 16 Dec 2026, this exact Compose stack was built and run on Linux with Docker 29 and Compose v5. The
test used a simulated Hikvision NVR serving `rtsp://…:554/Streaming/Channels/101` with username `coogee` and a
password. The camera was registered through the web page, live view played in Chromium at `http://localhost:3000`, and
recordings were indexed. No API response or container log contained the camera password. The stack has **not** yet run
on Windows/Docker Desktop or against the real NVR; that is what the steps below do.

## 1. Before you start (10 minutes)

1. **Keep the NVR's address fixed.** The NVR gets `192.168.1.6` by DHCP, so after a router restart it could get a
   different address and StoreVision would lose the cameras. In the router (`192.168.1.1`), add a *DHCP reservation*
   for MAC `98:df:82:b3:46:e3` → `192.168.1.6`. This changes the router, not the NVR.
2. **Check that RTSP works from the PC with VLC** (free). Go to *Media → Open Network Stream*, enter
   `rtsp://192.168.1.6:554/Streaming/Channels/101`, and enter `coogee` and its password when asked. If you see camera 1,
   StoreVision will be able to see it too. Then:
   - Camera N is `N01` for the main stream and `N02` for the sub stream: `201`/`202` is camera 2, and so on.
   - "Invalid data found when processing input" can mean a wrong password (this NVR reports it that way), a
     locked-out PC or an empty channel. At Coogee the counter camera plays on channel 2 (`202`/`201`).
   - In VLC, *Tools → Codec Information* shows the codec. **H264** plays in the browser. **H265/HEVC** records, but
     live view and playback in the browser will not work. Switching that camera's stream to H.264 is a change to the
     NVR, so decide on it deliberately.
   - If VLC cannot connect, RTSP may be turned off on the NVR (*Configuration → Network → Advanced → Integration
     Protocol / Port*, RTSP port 554).
3. **Keep the PC on.** In Windows *Power settings*, set sleep to *Never*. StoreVision only runs while the PC is on
   and signed in, and Docker Desktop is running.
4. **Plan disk space.** StoreVision keeps its *own* copy of the video, separate from the NVR. A 1080p H.264 main
   stream at about 4 Mbit/s uses roughly **40 GB per camera per day**; the sub stream (`N02`) uses about 5–11 GB. With
   about 315 GB free, plan on giving StoreVision **200 GB** (step 3) and:
   - record the **sub stream** (put `…/Channels/N02` in the *Main stream* box),
   - set cameras to **Record: trading hours only**,
   - record only the counter/register cameras,
   - set *Settings → Data retention → Video* to about **7 days** (the default 30 days would not fit).

   Example: 3 cameras on the sub stream at ~1 Mbit/s for 14.5 h a day ≈ 20 GB/day, so 7 days ≈ 140 GB. Check
   *Settings → Recording storage* after the first day and adjust.

## 2. Install Docker Desktop

1. Download Docker Desktop for Windows from docker.com and install it, keeping *Use WSL 2* ticked. Restart if asked.
   Docker Desktop is free for businesses under 250 employees and under US$10M revenue; check its licence terms.
2. In Docker Desktop *Settings → General*, tick **Start Docker Desktop when you sign in**.
3. Optional: under *Settings → Resources → Disk image location*, move Docker's disk to a larger drive. Recordings are
   stored there.

## 3. Get StoreVision and create its settings

Open **PowerShell** and run these commands one at a time:

```powershell
cd $HOME
```

```powershell
git clone https://github.com/silbermanndanin-creator/SOLINK.git storevision
```

(Git for Windows opens a browser to sign in to GitHub. Instead of cloning, you can download the repository as a ZIP
from GitHub and unzip it to `C:\Users\<you>\storevision`.)

```powershell
cd storevision
```

Create `.env` with new random secrets. This uses Docker, so Python is not needed:

```powershell
docker run --rm -v "${PWD}:/w" -w /w python:3.12-slim python scripts/make-env.py
```

Open `.env` in Notepad (`notepad .env`) and set the recording size limit. StoreVision deletes the oldest footage once
recordings reach it (never footage held for a case):

```
SV_RECORDING_MAX_GB=200
```

**Back up `.env`** (for example to a USB stick kept in the office). Without the `SV_CREDENTIAL_ENCRYPTION_KEY` in it,
the stored NVR password cannot be read. Never upload `.env` to GitHub; it is ignored by git.

## 4. Start StoreVision

```powershell
docker compose up -d --build
```

The first build downloads and builds everything and takes 10–20 minutes. Then check the services:

```powershell
docker compose ps
```

`api` and `worker` should become *healthy* within about two minutes. `recordings-init` shows *Exited (0)*, which is
normal.

Create the owner login and the Coogee location with its trading hours. Use your own email and name; you will be asked
for a password of at least 12 characters:

```powershell
docker compose exec -it api python -m app.cli create-org --name "Coogee" --slug coogee --email you@example.com --admin-name "Your Name" --location-code COOGEE --location-name "Coogee" --hours 08:30-22:00
```

**Nothing appears while you type the password.** That's deliberate; type it (or right-click to paste) and press Enter.
It asks twice. If the command says the organisation already exists, an earlier attempt worked; reset the password
instead (see Troubleshooting).

Open **http://localhost:3000** in Edge or Chrome on the PC and sign in.

## 5. Add the cameras

For each camera, go to **Locations → Register camera**:

| Field | Value |
|---|---|
| Name | e.g. `Front counter` |
| Area | Front counter / Entrance / … |
| Main stream RTSP URL | the stream that gets **recorded**: `rtsp://192.168.1.6:554/Streaming/Channels/102` (sub stream, saves space) or `…/101` (full quality). Camera 2: `202`/`201`, … |
| Sub stream RTSP URL | leave empty |
| Record | *During trading hours only* (8:00am–10:30pm with the default 30-minute margin) |
| Username | `coogee` |
| Password | the `coogee` password, typed into the form (never into chat or the URL) |

Within about a minute the camera should show **online**, and **Live** should play it. Then:

- **Map registers to cameras.** Registers appear after the first Lightspeed import, named after the terminals in
  the Sales Feed (e.g. `POS 3`). Then use *Locations → a register → Link camera* to link each one to the camera that
  covers it.
- **Calibrate the clock.** Follow [CAMERA_SETUP.md §4](CAMERA_SETUP.md#4-calibrate-the-clocks): compare a receipt time
  with the time on the video.
- **Lightspeed.** Add the Lightspeed O-Series source under **Integrations** ([POS_INTEGRATION.md](POS_INTEGRATION.md)).
  Do this before mapping registers.

## 5a. Lightspeed reports with one click a day (Downloads folder)

The Back Office **Sales Feed** page only downloads (no schedule). StoreVision can watch the PC's **Downloads** folder
and import just the Lightspeed reports from it, so the daily job is one click on the download icon.

1. Add this line to `.env` in the StoreVision folder (your Windows user name in the path), then run
   `docker compose up -d`:
   ```
   SV_IMPORT_FOLDER=C:/Users/marks/Downloads
   ```
   StoreVision gets **read-only** access to that folder and only ever reads files named like the Lightspeed reports.
2. **Integrations → Add POS source**: Source format *Lightspeed Restaurant O-Series*, Type *folder (scheduled
   pick-up)*, Default location Coogee. Leave *Folder path* as `/pos-drop` and *File names* empty (it uses
   `sales_feed*.csv, list_of_all_deleted_orders*.csv`). Create, then **Test connection**: it lists how many report files
   it can see.
3. **Every day after closing:** Back Office → Reports → **Sales Feed** (today) → cloud icon; and the **deleted orders**
   report → download. Within 5 minutes the import history shows both files. Downloading the same report twice never
   imports anything twice; report files already in Downloads are imported on the first check.

## 5b. Lightspeed reports by email (fully automatic, if Lightspeed can schedule them)

1. **A mailbox for the reports.** Create a new Gmail account used only for this (e.g. `coogee.reports@…`). Turn on
   2-Step Verification, then create an **app password** (Google Account → Security → App passwords). Keep it for step 3.
2. **Schedule the reports in Lightspeed.** In Insights, open the report, choose **Schedule**, send it by
   **email** to the new address as **CSV**, with all results, for **today**, daily at 10:30 pm (after closing). Do the
   same for **List of all deleted orders**. For sales to arrive during the day too, add an hourly schedule while open
   (the *Sales Feed - Today Hourly* look works); repeats are never imported twice. Make the last run after closing
   (e.g. 10:30 pm) so late sales are included. Once this arrives, stop downloading the Back Office Sales Feed, or each
   sale is counted twice. At Coogee the Back Office Sales Feed page has no schedule (download only); the
   deleted orders report looks like an Insights report and may be schedulable. Use 5a for anything that is not.
3. **In StoreVision:** **Integrations → Add POS source**: Source format *Lightspeed Restaurant O-Series*, Type
   *email*, Mail server `imap.gmail.com`, Port `993`, Security *TLS*, username = the new Gmail address, Only mail from
   `lightspeed` (or the sender address the report emails show). Create, then **Set mailbox password** and paste the app
   password. It should say *Connected*.
4. After the first scheduled email arrives, **Check now** (or wait 5 minutes): the import history shows
   `email: <file>.csv` rows. StoreVision never changes or deletes anything in the mailbox.

## 5c. Video analytics: queue, wait time, tables and bin

Analytics run on the store PC only and are off for every camera until you turn them on. Turn them on only for the
cameras you need (each one uses CPU):

1. **Video Analytics → Cameras & zones.** On **COUNTER** (or **FRONT ENTRY**, whichever sees the queue): **Enable
   analytics** (read and tick the conditions), then **Zones** → Type *Queue area* → click the corners of the floor where
   customers queue → **Save zone**. The Overview then shows people in the queue per 15 minutes (line length) and an
   estimated wait from the till sales (rough; online orders make it read low).
2. **DINING**: enable analytics, **Zones** → Type *Table* → outline one table top (not the chairs) → **Save zone**; repeat
   for each table you want timed. Then, when the tables are clean and empty, press **Mark clean** on each.
3. Results appear a few minutes behind real time, from footage recorded after step 1. **Overview** → *Tables
   (experimental)* shows how often each table was left, how long until it was cleared, and any table not cleared now.
   If a table shows "not cleared" when it is clean (chairs moved, tablecloth, lights), press **Mark clean** again.
4. **Bin** (on the camera that sees it, e.g. **COUNTER**): **Zones** → Type *Bin* → outline the bin's lid plus a little
   floor around it → **Save zone**. With a fresh bag in, the lid shut and nobody near it, press **Mark tidy**.
   **Overview** → *Bins (experimental)* shows how often the bin area looked overfull and likely bag changes.

Staff should know about camera analytics as part of your workplace surveillance notice.

## 6. Things to know

- **Footage from before StoreVision was installed stays on the NVR only.** StoreVision records from the moment a camera
  is added; to look at older footage, keep using iVMS-4200 or Hik-Connect.
- **The `coogee` password is stored encrypted** and is never shown again or sent to the browser. If someone changes
  that password on the NVR, the cameras go *offline* in StoreVision. Edit each camera and enter the new password.
  Because `coogee` may have more rights than viewing, keep the PC's Windows account password-protected.
- **Only this PC can open StoreVision.** The web page listens on `localhost` only. Do not forward ports on the router.
  For access from elsewhere, see the remote access section in [DEPLOYMENT.md](DEPLOYMENT.md#tls-and-remote-access) and
  decide deliberately.
- **Updating:** run `git pull`, then `docker compose up -d --build`.
- **Backups:** see [DEPLOYMENT.md](DEPLOYMENT.md#backups); also keep the `.env` copy.

## Troubleshooting

| Symptom | Check |
|---|---|
| Camera stays *offline* | Does VLC on the PC play the same URL with the same login? Is the NVR still at `192.168.1.6`? Did the `coogee` password change? Run `docker compose logs mediamtx --tail 50` |
| Can't log in to the NVR's website from the PC after adding a camera | The NVR locked the PC out after failed logins (usually ~30 min). Run `docker compose stop mediamtx`, wait, check the `coogee` password in the NVR app, fix it with **Edit** on the camera, then `docker compose start mediamtx`. Current versions wait an hour after a rejected login, so this should not happen again |
| Live view is black but the camera is online | The stream is probably H.265 (see step 1.2) |
| `docker compose` says a variable is not set | `.env` is missing; run step 3 again |
| "Oldest recordings deleted to free disk space" notification | Storage reached `SV_RECORDING_MAX_GB`; lower video retention, record fewer cameras or the sub stream |
| Forgot the owner password, or "slug already exists" | `docker compose exec -it api python -m app.cli reset-password --email you@example.com` (on versions before 16 Dec 2026, `git pull` and `docker compose up -d --build` first) |
| Page not loading | Is Docker Desktop running? Run `docker compose ps` |
