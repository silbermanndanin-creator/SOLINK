#!/bin/sh
# StoreVision camera pull, run by MediaMTX as a path's runOnInit: sh sv-pull.sh <camera-rtsp-url>
# Re-publishes the camera's first video track only (audio is never relayed or recorded) to this relay path, and
# retries with backoff. NVRs such as Hikvision lock out a user, or the whole client IP, after a few failed logins, so
# a rejected login (401/403) waits an hour and other failures back off from 5 s to 15 min. A connection that ran for
# over 2 minutes resets the backoff. StoreVision restarts this script at once when the camera is changed (e.g. its
# password is fixed). Kept in a file because MediaMTX expands $VARIABLES inside runOnInit command strings.
url="$1"
target="rtsp://127.0.0.1:${RTSP_PORT:-8554}/${MTX_PATH}"
log="/tmp/sv-pull-${MTX_PATH}.log"
n=0
p=
trap '[ -n "$p" ] && kill "$p" 2>/dev/null; exit 0' INT TERM
while :; do
  s=$(date +%s)
  ffmpeg -nostdin -loglevel error -rtsp_transport tcp -timeout 10000000 -i "$url" \
    -map 0:v:0 -c copy -f rtsp -rtsp_transport tcp "$target" 2>"$log" &
  p=$!
  wait "$p"
  p=
  cat "$log" >&2
  if [ $(( $(date +%s) - s )) -gt 120 ]; then n=0; fi
  n=$((n + 1))
  if grep -Eq 'Server returned 40[13] ' "$log"; then
    d=3600
  else
    case $n in 1) d=5 ;; 2) d=30 ;; 3) d=60 ;; 4) d=300 ;; *) d=900 ;; esac
  fi
  echo "storevision: camera connection ended (attempt $n), retrying in ${d}s" >&2
  sleep "$d" &
  p=$!
  wait "$p"
  p=
done
