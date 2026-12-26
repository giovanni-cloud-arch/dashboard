#!/bin/bash
# Removes the agent completely: service, /opt/graceful-shutdown and the metrics file. Packages are never touched.
set -uo pipefail
BASE=/opt/graceful-shutdown
if [ -x "$BASE/venv/bin/python" ] && [ -f "$BASE/kuma-ctl" ] && grep -q 'kuma_pending": {' "$BASE/state/state.json" 2>/dev/null; then
  echo "Un-muting Uptime Kuma first..."; "$BASE/venv/bin/python" "$BASE/kuma-ctl" end || echo "WARNING: could not un-mute Kuma, check the monitors by hand"
fi
systemctl disable --now graceful-shutdown.service 2>/dev/null
rm -f /etc/systemd/system/graceful-shutdown.service
systemctl daemon-reload
rm -f /var/lib/node_exporter/textfile_collector/graceful_shutdown.prom
rm -rf "$BASE"
echo "graceful-shutdown removed."
