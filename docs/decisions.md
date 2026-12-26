# Decisions

| # | Topic | Decision | Why | Status |
|---|---|---|---|---|
| 1 | Approach | Custom app: Express backend, React frontend | Needs its own actions and data mix; Grafana stays for history | Accepted |
| 2 | Repository | One repo, one folder per component | Components share one contract; a folder can be split out later with its history | Accepted |
| 3 | Shutdown agent | Runs on each host, no central controller, not in a container | Must work when the dashboard, the VPN or another node is down | Accepted |
| 4 | Login | Single-user login in the backend, session in an HttpOnly cookie, password asked again before a shutdown | A stored token can be read by page scripts; a separate login service is too much for one app | Proposed |
| 5 | Access and encryption | Plain HTTP, listening only on the VPN address. No reverse proxy for now | The VPN mesh already encrypts the traffic and nothing is exposed to the LAN or the internet | Accepted |
| 6 | Domain | None | It would only provide a browser-trusted certificate, which plain HTTP over the VPN does not need | Accepted |
| 7 | Dashboard location | Two copies, both always running: node1 is the primary, node2 the fallback | The dashboard stays reachable when one site is down; no traffic is balanced between them | Accepted |
| 8 | Container stats | cAdvisor on the monitoring VM only, after the first version | It runs privileged; inside a VM that stays contained | Proposed |
| 9 | Build order | Real data first; recorded, anonymized responses for tests | The first version's sources already exist | Proposed |
| 10 | Stored data | The dashboard keeps no data of its own | Two copies then need no replication. Shutdown history stays in the agents; after a switch you log in again | Accepted |
| 11 | Data while node1 is down | A small Prometheus on node2, always recording, with short retention | The main Prometheus runs on node1, so the fallback would otherwise be almost empty | Accepted |
| 12 | Switching copies | One address per copy first; later a single address through the VPN's own failover | Two addresses need no extra parts. The failover still has to be tested, and it reacts to an unreachable server, not to a crashed app | Accepted |
| 13 | Updates | Show available updates, never install them | Installing belongs to a separate automation project | Accepted |
