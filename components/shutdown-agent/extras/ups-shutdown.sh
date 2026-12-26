#!/bin/bash
# upsmon SHUTDOWNCMD (runs as root): ordered shutdown via the agent, plain shutdown as fallback
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
FALLBACK="${UPS_FALLBACK_CMD:-/sbin/shutdown -h now}"
log() { logger -t ups-shutdown "$1"; echo "$(date '+%F %T') - $1" >> /var/log/nut/ups-monitor.log 2>/dev/null; }
log "SHUTDOWNCMD: ordered shutdown via graceful-shutdown agent"
timeout 480 /opt/graceful-shutdown/graceful-shutdown run --trigger ups --yes --force --no-kuma --reason "UPS forced shutdown"
rc=$?
if [ "$rc" -eq 0 ]; then log "agent finished rc=0"; exit 0; fi
log "agent failed rc=$rc, falling back: $FALLBACK"
exec $FALLBACK
