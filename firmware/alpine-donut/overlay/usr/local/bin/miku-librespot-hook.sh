#!/bin/sh
# Event hook invoked by librespot on track change / play / pause / volume events.
# Logs Spotify Connect playback state locally for debugging or LED feedback.

LOG_FILE="/var/log/miku-librespot-events.log"
TS="$(date -Iseconds 2>/dev/null || date)"

case "${PLAYER_EVENT:-}" in
    playing|changed|paused|stopped|volume_set)
        echo "${TS} event=${PLAYER_EVENT} track=${TRACK_ID:-} name=${NAME:-} artists=${ARTISTS:-} volume=${VOLUME:-}" >> "${LOG_FILE}"
        ;;
esac
exit 0
