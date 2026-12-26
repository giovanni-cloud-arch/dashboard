# deploy

**Planned.** Will hold the Compose file and `.env.example` for the dashboard. The same files are used for both copies, on node1 and node2; only the settings differ. The port is published on the VPN address only.

The shutdown agent is not deployed from here. It is installed directly on each Proxmox host; see its [README](../components/shutdown-agent/README.md).
