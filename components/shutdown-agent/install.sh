#!/bin/bash
# Usage: ./install.sh <node-name> [--kuma]   (node1 | node3 | node2) — run as root on that Proxmox host
# Everything goes into /opt/graceful-shutdown. Outside it only two things exist:
#   /etc/systemd/system/graceful-shutdown.service  (symlink into /opt, created by `systemctl enable`)
#   <textfile_collector>/graceful_shutdown.prom     (metrics, written by the agent)
# --kuma also builds a venv for the Uptime Kuma helper (needs the python3-venv package + internet for pip).
set -euo pipefail
NODE="${1:?usage: $0 <node-name> [--kuma]}"
WITH_KUMA="${2:-}"
BASE=/opt/graceful-shutdown
cd "$(dirname "$0")"
[ -f "$BASE/config.json" ] || [ -f "config/$NODE.json" ] || {
  echo "no config/$NODE.json: copy config/examples/<node>.json there and set your own values"; exit 1; }
install -d -m 755 "$BASE"
install -m 755 src/graceful-shutdown.py "$BASE/graceful-shutdown"
install -m 644 src/index.html "$BASE/index.html"
install -m 755 uninstall.sh "$BASE/uninstall.sh"
install -m 644 src/graceful-shutdown.service "$BASE/graceful-shutdown.service"
if [ ! -f "$BASE/config.json" ]; then
  install -m 640 "config/$NODE.json" "$BASE/config.json"
  if [ "$WITH_KUMA" != "--kuma" ]; then   # no Kuma helper installed: don't keep monitors that cannot be muted
    python3 - "$BASE/config.json" <<'PY'
import json, sys
p = sys.argv[1]; c = json.load(open(p)); c.setdefault("kuma", {})["monitors"] = []
json.dump(c, open(p, "w"), indent=2)
PY
  fi
fi
if [ ! -s "$BASE/token" ]; then
  ( umask 077; openssl rand -hex 24 > "$BASE/token" )
  echo "Generated a new token in $BASE/token — copy the SAME value to the other nodes."
fi
if [ "$WITH_KUMA" = "--kuma" ]; then
  install -m 755 src/kuma-ctl.py "$BASE/kuma-ctl"
  [ -x "$BASE/venv/bin/python" ] || python3 -m venv "$BASE/venv" || { echo "python3-venv missing: apt install python3-venv"; exit 1; }
  "$BASE/venv/bin/pip" install --quiet uptime-kuma-api-v2
  "$BASE/venv/bin/python" -c "from uptime_kuma_api import UptimeKumaApi" && echo "kuma client OK"
  echo "Next: $BASE/venv/bin/python $BASE/kuma-ctl login   then   ... kuma-ctl list"
fi
mkdir -p /var/lib/node_exporter/textfile_collector
systemctl daemon-reload
systemctl enable --now "$BASE/graceful-shutdown.service"
systemctl restart graceful-shutdown.service
echo "Done. Try: $BASE/graceful-shutdown plan     Remove everything: $BASE/uninstall.sh"
