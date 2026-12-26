# Architecture

Prometheus and Alertmanager on node1 and the shutdown agents exist today. Both dashboard copies and the Prometheus on node2 are planned.

```mermaid
flowchart TD
  U["Browser or phone<br/>over the VPN mesh"] -->|primary| D1["Dashboard on node1<br/>frontend + backend"]
  U -.->|"if node1 is down"| D2["Dashboard on node2<br/>frontend + backend"]
  D1 --> P1["Prometheus on node1<br/>full history"]
  D1 --> AM["Alertmanager on node1"]
  D2 --> P1
  D2 -->|"if node1 is down"| P2["Prometheus on node2<br/>short history"]
  D1 --> GS["shutdown-agent<br/>on each node"]
  D2 --> GS
  D1 --> API["Backup and service APIs"]
  D2 --> API
```

## Two copies

- Both copies are identical and always running. They do not talk to each other.
- The backend also serves the frontend, so each copy is one address.
- Each copy reads the main Prometheus and changes to the one on node2 when the main one does not answer. The page says which one it is using.
- Two active copies cannot start the same shutdown twice: an agent accepts one run at a time and answers `409 busy` to the second.
- While node1 is down there are no alerts from Alertmanager and no full history. The page says so instead of showing an empty list.

## Principles

- **Each node works alone.** The shutdown agent has no central controller, and its own phone page still works when the dashboard is down.
- **Missing data is a state, not an error.** The two sites can lose contact, so every value carries its age.
- **Credentials stay in the backend.**
- **Read first, act later.** The first version only reads. Shutdown actions come after login works.

## Data model (draft)

```
Node       { id, name, network, role, cpu, mem, disk, ups_status, uptime }
Service    { id, name, node_id, type, status, url, container_id? }
Container  { id, name, node_id, cpu, mem, restart_count, status }
BackupJob  { id, target, type (pbs|rclone), last_run, status, size }
Alert      { id, source, severity, message, created_at, resolved_at }
Vuln       { id, host, severity, cve?, first_seen, status }
```
