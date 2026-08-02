#!/usr/bin/env bash
# Packet capture wrapper for MusicCast Link protocol research.
#
# Records a raw pcap of a receiver's traffic — SSDP multicast, YXC control, and
# the MCST audio stream. Run it alongside scripts/link_probe.py (or
# codec_test.py), which drive the receiver into a Link group, to get a complete
# packet-level record of an experiment.
#
# Usage:
#   sudo ./scripts/capture.sh -i eth0 -r 192.168.1.20 -o captures/
#
#   -i  interface to capture on (required)
#   -r  receiver IP, to narrow the filter (optional but recommended)
#   -o  output directory (default: ./captures)
#   -p  YXC HTTP port to include in the filter (default: 8080)

set -euo pipefail

INTERFACE=""
RECEIVER=""
OUTDIR="./captures"
HTTP_PORT=8080

while getopts "i:r:o:p:h" opt; do
  case "$opt" in
    i) INTERFACE="$OPTARG" ;;
    r) RECEIVER="$OPTARG" ;;
    o) OUTDIR="$OPTARG" ;;
    p) HTTP_PORT="$OPTARG" ;;
    h) sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "Unknown option. Use -h for help." >&2; exit 2 ;;
  esac
done

if [[ -z "$INTERFACE" ]]; then
  echo "error: -i <interface> is required. Available:" >&2
  ip -o link show 2>/dev/null | awk -F': ' '{print "  " $2}' >&2 || true
  exit 2
fi

if ! command -v tcpdump >/dev/null 2>&1; then
  echo "error: tcpdump not found. Install it (apt install tcpdump)." >&2
  exit 1
fi

if [[ "$(id -u)" -ne 0 ]]; then
  echo "error: packet capture needs root. Re-run with sudo." >&2
  exit 1
fi

mkdir -p "$OUTDIR"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUTFILE="${OUTDIR}/castbridge-${STAMP}.pcap"

# SSDP discovery, the YXC control channel, the YXC UDP event channel, and a
# generous UDP range for whatever port the receiver negotiates for audio.
FILTER="port 1900 or port ${HTTP_PORT} or port 80 or portrange 41000-42000 or (udp and portrange 5000-65535)"
if [[ -n "$RECEIVER" ]]; then
  FILTER="host ${RECEIVER} and (${FILTER})"
fi

echo "Interface : ${INTERFACE}"
echo "Receiver  : ${RECEIVER:-<any>}"
echo "Output    : ${OUTFILE}"
echo "Filter    : ${FILTER}"
echo
echo "Now drive the receiver into a Link group (e.g. scripts/link_probe.py)."
echo "Press Ctrl-C when the experiment is done."
echo

# -s 0 captures whole packets: truncated audio payloads are useless for
# identifying the container format later.
exec tcpdump -i "$INTERFACE" -s 0 -w "$OUTFILE" -v "$FILTER"
