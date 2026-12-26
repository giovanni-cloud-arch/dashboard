# API contract

## shutdown-agent (v1, in use)

Base URL `http://<node>:9777`. Every route except `/` needs `Authorization: Bearer <token>`; otherwise `401 {"error": "unauthorized"}`.

| Method | Path | Returns |
|---|---|---|
| GET | `/` | phone page (HTML) |
| GET | `/api/v1/nodes` | `{self, nodes: [{name, url}]}` |
| GET | `/api/v1/status` | `{node, role, state, dependents, last, current, uptime_seconds, guests?, kuma?}` |
| GET | `/api/v1/plan?force=0&cascade=1` | dry run: `{node, role, tiers, warnings, blockers, dependents, allowed, kuma?}` |
| POST | `/api/v1/shutdown` | `202 {run_id, status_url}` |
| GET | `/api/v1/runs` | `{current, history}`, newest first, last 50 |
| GET | `/api/v1/runs/<id>` | one run: `phase`, `result`, `guests`, and `events` while it is running |

`state` is `idle` or `running`. `role` is `pve` or `pbs`. `guests` is only sent by `pve` nodes and may be about 20 s old.

### `POST /api/v1/shutdown`

All fields are optional. **An empty body starts a real shutdown.**

| Field | Default | Meaning |
|---|---|---|
| `dry_run` | `false` | return the plan, change nothing (`200 {dry_run, plan}`) |
| `force` | `false` | ignore all blockers |
| `cascade` | `false` | shut dependent nodes down first |
| `kuma` | `true` | mute Uptime Kuma, if configured |
| `kuma_minutes` | from config | integer, limited to 5–10080 |
| `trigger`, `reason`, `requested_by` | `api`, empty, `unknown` | recorded with the run |

| Error | When |
|---|---|
| `400 bad_json` | body is not JSON |
| `409 busy` | a run is already active |
| `409 blocked` | see `blockers`; each has `code`, `message` and `override` (`force` or `cascade`) |
| `500 plan_failed` | the plan could not be built |

Blocker codes: `backup_running`, `pbs_task_running`, `dependent_up`.

Results: `success`, `degraded` (a step needed force or failed, node still powered off), `aborted` (node stayed on), `interrupted` (never reached poweroff; detected at next boot).

### Metrics

Prefix `graceful_shutdown_`, through node_exporter's textfile collector: `runs_total`, `in_progress`, `last_run_timestamp_seconds`, `last_run_duration_seconds`, `last_run_result`, `last_run_guests`, `last_run_guest_duration_seconds`, `last_run_info`, `kuma_pending`, `last_run_kuma_ok`.

## backend (draft)

`/api/nodes`, `/api/services`, `/api/network`, `/api/alerts`, `/api/backups`, `/api/updates`, `/api/shutdown`. Later: `/api/containers`, `/api/vulns`.
