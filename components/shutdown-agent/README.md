# shutdown-agent

Ordered, observable shutdown of one Proxmox node. It works on its own; the dashboard will be one more client of its API.

State as of 2026-12-22. Addresses, node names and monitor names are placeholders (documentation IP ranges); copy the examples from `config/examples/` to `config/` (git-ignored) and set your own. One small agent (Python standard library only) runs as a systemd service on each Proxmox host. There is no central orchestrator: every node can be shut down on its own. It serves a phone page and an HTTP API, writes Prometheus textfile metrics and JSON-lines events, and can mute Uptime Kuma around a planned shutdown.

## Nodes

| Node | Role | Listens on | Notes |
|---|---|---|---|
| node1 | `pve` | 198.51.100.1, 192.0.2.10 | exports `/backup-pool` over NFS; node3 must be off first |
| node3 | `pbs` | 198.51.100.3, 192.0.2.30 | mounts that export |
| node2 | `pve` | 198.51.100.2 | separate site, independent |

## How a run works

1. **Preflight blockers:** running `vzdump` (pve), running PBS task (pbs), or a dependent node still connected over NFS. `force` overrides all; `cascade` handles the dependent one.
2. **Cascade:** the node asks its dependent's agent to shut down, then waits for the NFS connections to disappear (max `cascade_timeout`, 900 s = 15 min).
3. **Kuma mute** (optional, best effort, 45 s timeout): a maintenance window that expires by itself. After boot the agent waits `resume_delay` (420 s = 7 min) and removes it.
4. **pve:** guests stop in tiers (reverse startup order, parallel within a tier), timeout `down=` or 120 s (2 min), then force stop (`degraded`).
   **pbs:** stop the PBS services, `sync`, unmount NFS.
5. Persist state, write metrics, power off after 3 s.

Results: `success`, `degraded`, `aborted`, `interrupted` (the node never reached poweroff; detected at next boot).

## API

Port 9777, plain HTTP, bearer token. The full contract is in [`docs/api.md`](../../docs/api.md).

## Install

```bash
# as root on the Proxmox host itself, with this folder copied to /usr/local/src/graceful-shutdown
cd /usr/local/src/graceful-shutdown
cp config/examples/node1.json config/node1.json   # first install only; then edit it
bash install.sh node1 [--kuma]
/opt/graceful-shutdown/graceful-shutdown plan     # dry run
```

- The token must be identical on all nodes. `install.sh` generates one if none exists.
- `--kuma` needs the `python3-venv` package. Run `kuma-ctl login` once, then copy `kuma-token` (mode 600) to the other nodes.
- `install.sh` keeps an existing `config.json`, so config changes are edited in `/opt/graceful-shutdown/config.json`.
- VPN mesh policies are one-way: allow your phone to reach TCP 9777 on each agent, and each Kuma-muting node to reach the observer on TCP 3001.
- `"poweroff_cmd": ["true"]` in a config makes a rehearsal that does not power off. Without it the poweroff is real.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

Standard library only, no Proxmox needed. Guest, service and poweroff commands are replaced, so nothing is ever shut down.

## Why it is not a container

It needs the host's `qm`/`pct` and powers that host off. Inside a guest it would be stopped halfway through its own run, and installing Docker on the Proxmox hosts is a bigger change than one folder in `/opt`.

## Tested on real hardware

- node2: real poweroff from the phone (11.2 s), Kuma restored after boot.
- node1 + node3: real cascade (38.2 s = 0.64 min), all guests clean, node3 off 19 s before node1.
- node1 restarts with Wake-on-LAN (arm with `ethtool -s <nic> wol g`; not yet persistent). node3 has no working WoL and is started by hand.

## Pending

- UPS hook: `extras/ups-shutdown.sh` is **written but not yet run or installed**.
- Alloy/Loki shipping, Grafana panels and alerts.
- Persistent WoL on node1.

## Extras

- `extras/wait-nfs.conf`: systemd drop-in for both PBS services on node3.
- `extras/ups-shutdown.sh`: proposed NUT `SHUTDOWNCMD` wrapper, not yet tested.
