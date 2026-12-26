# Homelab dashboard

One private page that shows the state of a two-site homelab (nodes, UPS, alerts, backups, services) and will be able to shut nodes down safely. It runs as two copies, one per site, so it stays reachable when one is down. Single user, reachable only over a VPN mesh, never exposed to the internet.

## Components

| Component | What it does | Status |
|---|---|---|
| [`shutdown-agent`](components/shutdown-agent) | Ordered shutdown of a Proxmox node, with API, phone page and metrics | In use on 3 nodes |
| [`backend`](components/backend) | Collects data from every source and serves one JSON API | Planned |
| [`frontend`](components/frontend) | The dashboard page | Planned |

```
components/   one folder per component: own README, code and tests
deploy/       the only place that wires components together
docs/         architecture, API contract, decisions
```

## Rules

1. A component can be built, tested and run without the others.
2. Components talk only through the interfaces in [`docs/api.md`](docs/api.md). No imports between them.
3. Real addresses, tokens and node settings are never committed. Examples use documentation IP ranges.

## Docs

- [Architecture](docs/architecture.md)
- [API contract](docs/api.md)
- [Decisions](docs/decisions.md)

## Roadmap

1. Read-only dashboard: nodes, UPS, services, network, alerts, backups, shutdown status, AdGuard and Karakeep updates
2. Deployment with login on node1, then the fallback copy on node2
3. Shutdown actions from the dashboard
4. Containers, logs and other updates
5. Vulnerabilities
