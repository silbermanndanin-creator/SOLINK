#!/bin/sh
# StoreVision camera pull, run by MediaMTX as a path's runOnInit: sh sv-pull.sh <camera-rtsp-url>
# Re-publishes the camera's first video track only (audio is never relayed or recorded) to this relay path.
#
# NVRs such as Hikvision lock out the whole client IP after a few failed logins (about 30 min, including the NVR's own
# web page and other viewers on this computer). A wrong password is not always reported as "401": some Hikvision NVRs
# make ffmpeg say "Invalid data found when processing input". So any connection that fails to start counts as a
# possible failed login. Failures are counted per NVR host and login (username + password), shared by every camera
# using that login, so a changed login (e.g. the password fixed with Edit) gets an attempt straight away:
#   - one camera at a time logs in to an NVR; the others wait until it is streaming or has failed;
#   - after the 1st, 2nd and 3rd+ consecutive failure the next attempt waits SV_PULL_FAIL_DELAYS (30 s, 5 min, 1 h);
#   - a 401/403 waits the longest delay straight away;
#   - "404 Not Found" (no such channel; the login was accepted) backs off that camera only, with the same delays;
#   - when the NVR cannot be reached at all (connection refused, timed out, no route) no login happened, so that is
#     retried like a dropped stream instead, and recording resumes quickly after a power cut or NVR reboot.
# A stream that ran (over SV_PULL_OK_SECONDS) proves the login works: that login's failure count is cleared and a dropped
# stream reconnects quickly (5 s → 30 s → 1 min → 5 min, reset after 2 minutes of streaming).
# Camera credentials are blanked from everything logged. StoreVision restarts this script at once when the camera is
# changed. Kept in a file because MediaMTX expands $VARIABLES inside runOnInit strings.
url="$1"
target="rtsp://127.0.0.1:${RTSP_PORT:-8554}/${MTX_PATH}"
log="/tmp/sv-pull-${MTX_PATH}.log"
delays="${SV_PULL_FAIL_DELAYS:-30 300 3600}"
ok_after="${SV_PULL_OK_SECONDS:-12}"
host=$(printf '%s' "$url" | sed -E 's#^[A-Za-z]+://([^@/]*@)?##; s#[/?].*##; s#[^A-Za-z0-9.-]#_#g')
lock="/tmp/sv-nvr-${host}.login"  # one camera logs in to an NVR at a time; holds the epoch it was taken
n=0
m=0
p=
mine=

redact() { sed -E 's#(rtsps?://)[^/@[:space:]]*@#\1***@#g'; }
say() { echo "storevision: $*" >&2; }
now() { date +%s; }
creds=$(printf '%s' "$url" | sed -nE 's#^[A-Za-z]+://([^@/]*)@.*#\1#p' | cksum | cut -d" " -f1)
state="/tmp/sv-nvr-${host}-${creds}"  # this login on this NVR: "<consecutive failures> <next attempt epoch>"
read_state() { f=0; next=0; [ -f "$state" ] && read -r f next < "$state"; f=${f:-0}; next=${next:-0}; }
delay_for() {  # Nth consecutive failure -> delay
  i=0; d=
  for x in $delays; do i=$((i + 1)); d=$x; [ "$i" -ge "$1" ] && break; done
  echo "${d:-3600}"
}
nap() { sleep "$1" & p=$!; wait "$p"; p=; }
take() { ( set -C; now > "$lock" ) 2>/dev/null && mine=1; }
release() { [ -n "$mine" ] && rm -f "$lock"; mine=; }
# Stop the camera's ffmpeg (the rest of the pipeline then ends by itself) or the nap, and reap it, so no defunct
# processes are left in the relay container.
stop_pull() { [ -n "$p" ] && { pkill -x ffmpeg -P "$p" 2>/dev/null || kill "$p" 2>/dev/null; wait "$p" 2>/dev/null; }; }
trap 'stop_pull; release; exit 0' INT TERM

while :; do
  # Wait while the NVR is backing off, then take the NVR's login slot.
  while :; do
    read_state
    t=$(now)
    if [ "$t" -lt "$next" ]; then nap $(( next - t < 60 ? next - t : 60 )); continue; fi
    take && break
    held=$(cat "$lock" 2>/dev/null)
    if [ -n "$held" ] && [ $((t - held)) -gt 120 ]; then rm -f "$lock"; fi  # left by a killed script
    nap 2
  done

  s=$(now)
  ( ffmpeg -nostdin -loglevel error -rtsp_transport tcp -timeout 10000000 -i "$url" \
      -map 0:v:0 -c copy -f rtsp -rtsp_transport tcp "$target" 2>&1 >/dev/null | redact > "$log" ) &
  p=$!
  # Once the stream has run for a while the login worked: clear the NVR's failures and free the login slot.
  while kill -0 "$p" 2>/dev/null; do
    if [ -n "$mine" ] && [ $(( $(now) - s )) -ge "$ok_after" ]; then echo "0 0" > "$state"; release; fi
    sleep 1
  done
  wait "$p"
  p=
  cat "$log" >&2
  ran=$(( $(now) - s ))

  if [ "$ran" -ge "$ok_after" ]; then
    release
    m=0
    if [ "$ran" -gt 120 ]; then n=0; fi
    n=$((n + 1))
    case $n in 1) d=5 ;; 2) d=30 ;; 3) d=60 ;; *) d=300 ;; esac
    say "camera stream ended after ${ran}s (attempt $n), reconnecting in ${d}s"
    nap "$d"
    continue
  fi

  if grep -Eqi 'connection refused|timed out|no route to host|network is unreachable|host is unreachable' "$log" \
     && ! grep -Eq 'Server returned' "$log"; then
    release
    n=$((n + 1))
    case $n in 1) d=5 ;; 2) d=30 ;; 3) d=60 ;; *) d=300 ;; esac
    say "camera unreachable (attempt $n), retrying in ${d}s"
    nap "$d"
    continue
  fi

  if grep -Eq 'Server returned 404 ' "$log"; then
    # The NVR has no such channel (the login was accepted): back off this camera only.
    release
    m=$((m + 1))
    d=$(delay_for "$m")
    say "the NVR has no stream at this address (attempt $m); check the channel number with Edit. Retrying in ${d}s"
    nap "$d"
    continue
  fi

  read_state
  f=$((f + 1))
  if grep -Eq 'Server returned 40[13] ' "$log"; then d=$(delay_for 99); else d=$(delay_for "$f"); fi
  echo "$f $(( $(now) + d ))" > "$state"
  release
  say "could not connect to the camera (${f} failed attempt(s) in a row with this login). NVRs lock this computer out after repeated failed logins, so the next attempt is in ${d}s. Check the camera address and password with Edit."
done
