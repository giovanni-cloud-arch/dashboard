# backend

**Planned, no code yet.** Node.js / Express service that collects data and serves one JSON API to the frontend.

- Reads Prometheus, Alertmanager, the shutdown agents and the backup and service APIs. Loki comes later.
- Serves the built frontend, so one copy of the dashboard is one address.
- Stores nothing, so two copies can run side by side.
- Holds every credential. The browser never sees the shutdown agent token.
- Each source fails on its own: if one is unreachable, its data is marked stale or missing and the rest still loads.
- Tests run against recorded, anonymized responses, so no homelab access is needed.
