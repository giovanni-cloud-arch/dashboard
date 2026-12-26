#!/usr/bin/env python3
"""graceful-shutdown: ordered, observable shutdown of one Proxmox node (stdlib only).

  serve   run the HTTP API + phone UI (systemd service)
  plan    print what a shutdown would do right now (dry run)
  run     execute a shutdown (used by the API, by the UPS hook, or by hand)
  status  print persisted state (last run, counters)

Every run is persisted phase by phase, so a crash or power loss is detected on the
next boot and reported as "interrupted". Metrics are written for node_exporter's
textfile collector and events as JSON lines for Alloy/Loki.
"""
import argparse
import fcntl
import hmac
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

BASE = os.environ.get("GS_HOME", "/opt/graceful-shutdown")      # everything lives here
CONF_PATH = os.environ.get("GS_CONFIG", os.path.join(BASE, "config.json"))
DEFAULTS = {
    "node": socket.gethostname().split(".")[0],
    "role": "pve",                      # pve = Proxmox VE (guests), pbs = Proxmox Backup Server
    "listen": ["127.0.0.1"],
    "port": 9777,
    "token_file": os.path.join(BASE, "token"),
    "state_dir": os.path.join(BASE, "state"),
    "log_file": os.path.join(BASE, "logs", "events.jsonl"),
    "metrics_file": "/var/lib/node_exporter/textfile_collector/graceful_shutdown.prom",
    "ui_file": os.path.join(BASE, "index.html"),
    "guest_timeout": 120,               # seconds to wait for a guest's ACPI/clean shutdown
    "force_stop": True,                 # hard-stop a guest that did not shut down in time
    "cascade_timeout": 900,             # max wait for a dependent node to release our NFS export
    "poweroff_delay": 3,
    "poweroff_cmd": ["systemctl", "poweroff"],
    "dependents": [],                   # nodes that must be down before this one (NFS clients)
    "nodes": [],                        # node list handed to the UI
    "kuma": {},                         # optional Uptime Kuma muting, see kuma-ctl
}
C = dict(DEFAULTS)
try:
    with open(CONF_PATH) as _f:
        C.update(json.load(_f))
except FileNotFoundError:
    pass

UNSET_ORDER = 10 ** 9                   # guests without startup order stop first (same as Proxmox)
RESULTS = ("success", "degraded", "aborted", "interrupted")
STATE_LOCK = threading.Lock()


class Abort(Exception):
    pass


# ---------------------------------------------------------------- helpers
def sh(cmd, timeout=None):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout + p.stderr).strip()
    except FileNotFoundError:
        return 127, f"{cmd[0]}: not found"
    except subprocess.TimeoutExpired:
        return 124, f"{cmd[0]}: timed out"


def log(ev, /, **kw):
    rec = {"ts": round(time.time(), 3), "node": C["node"], "event": ev, **kw}
    line = json.dumps(rec)
    print(line, flush=True)             # journald
    try:
        os.makedirs(os.path.dirname(C["log_file"]), exist_ok=True)
        with open(C["log_file"], "a") as f:   # Alloy / Loki
            f.write(line + "\n")
    except OSError:
        pass


def event(run, ev, /, **kw):
    run["events"].append({"ts": round(time.time(), 3), "event": ev, **kw})
    log(ev, run_id=run["id"], **kw)


def read_token():
    with open(C["token_file"]) as f:
        return f.read().strip()


def http_json(method, url, token, body=None, timeout=10):
    req = urllib.request.Request(
        url, method=method, data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}
    except Exception as e:  # unreachable, refused, timeout
        return None, {"error": str(e)}


# ---------------------------------------------------------------- state + metrics
def load_state():
    try:
        with open(os.path.join(C["state_dir"], "state.json")) as f:
            st = json.load(f)
    except (FileNotFoundError, ValueError):
        st = {}
    st.setdefault("counters", {})
    st.setdefault("last", None)
    st.setdefault("current", None)
    st.setdefault("history", [])
    st.setdefault("kuma_pending", None)
    return st


def update(fn):
    """Load state, apply fn, save atomically, refresh the metrics file."""
    with STATE_LOCK:
        os.makedirs(C["state_dir"], exist_ok=True)
        st = load_state()
        fn(st)
        p = os.path.join(C["state_dir"], "state.json")
        with open(p + ".tmp", "w") as f:
            json.dump(st, f)
        os.replace(p + ".tmp", p)
        write_metrics(st)


def esc(v):
    return str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def write_metrics(st):
    out = []

    def m(name, typ, help_, samples):    # one HELP/TYPE block per metric, samples grouped under it
        if not samples:
            return
        out.append(f"# HELP graceful_shutdown_{name} {help_}")
        out.append(f"# TYPE graceful_shutdown_{name} {typ}")
        for labels, val in samples:
            lab = ",".join(f'{k}="{esc(v)}"' for k, v in labels.items())
            out.append(f"graceful_shutdown_{name}{{{lab}}} {val}" if lab else f"graceful_shutdown_{name} {val}")

    last = st["last"]
    m("runs_total", "counter", "Completed shutdown runs by result",
      [({"result": r}, st["counters"].get(r, 0)) for r in RESULTS])
    m("in_progress", "gauge", "1 while a shutdown run is executing", [({}, 1 if st["current"] else 0)])
    if kuma_cfg():
        m("kuma_pending", "gauge", "1 while Uptime Kuma monitors muted by a run are not restored yet",
          [({}, 1 if st.get("kuma_pending") else 0)])
    if last:
        m("last_run_timestamp_seconds", "gauge", "Unix time the last run ended (poweroff issued)",
          [({}, int(last["ended"]))])
        m("last_run_duration_seconds", "gauge", "Seconds from start to poweroff for the last run",
          [({}, last["duration"])])
        m("last_run_result", "gauge", "1 for the result of the last run",
          [({"result": r}, 1 if r == last["result"] else 0) for r in RESULTS])
        gs = last.get("guests", [])
        m("last_run_guests", "gauge", "Guests in the last run by outcome",
          [({"outcome": o}, sum(1 for g in gs if g["result"] == o)) for o in ("clean", "forced", "failed")])
        m("last_run_guest_duration_seconds", "gauge", "Seconds each guest took to stop in the last run",
          [({"vmid": g["vmid"], "name": g["name"], "type": g["type"]}, g["seconds"]) for g in gs])
        if last.get("kuma") in ("ok", "failed"):
            m("last_run_kuma_ok", "gauge", "1 if Uptime Kuma was muted successfully before the last run",
              [({}, 1 if last["kuma"] == "ok" else 0)])
        m("last_run_info", "gauge", "Metadata of the last run",
          [({"run_id": last["id"], "trigger": last["trigger"], "requested_by": last["requested_by"]}, 1)])
    p = C["metrics_file"]
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p + ".tmp", "w") as f:
            f.write("\n".join(out) + "\n")
        os.replace(p + ".tmp", p)
    except OSError as e:
        log("metrics_write_failed", error=str(e))


# ---------------------------------------------------------------- run lock
def try_lock():
    os.makedirs(C["state_dir"], exist_ok=True)
    fd = os.open(os.path.join(C["state_dir"], "run.lock"), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except OSError:
        os.close(fd)
        return None


def busy():
    fd = try_lock()
    if fd is None:
        return True
    os.close(fd)
    return False


# ---------------------------------------------------------------- Uptime Kuma (best effort)
def kuma_cfg():
    k = C.get("kuma") or {}
    return k if k.get("monitors") else None


def kuma_call(action, minutes=0, run_id=""):
    k = kuma_cfg()
    cmd = [k.get("python", os.path.join(BASE, "venv", "bin", "python")),
           k.get("helper", os.path.join(BASE, "kuma-ctl")), action]
    if action == "start":
        cmd += ["--minutes", str(minutes), "--run", run_id]
    rc, out = sh(cmd, timeout=int(k.get("timeout", 45)))
    return rc == 0, out[-300:]


def kuma_abort(run):
    """A run that muted Kuma but then aborted must unmute right away."""
    if run.get("kuma") in ("ok", "failed"):
        ok, detail = kuma_call("end")
        event(run, "kuma_unmute", ok=ok, detail=detail)
        if ok:
            update(lambda st: st.__setitem__("kuma_pending", None))


def kuma_resume_loop():
    """After boot: wait for the node's services to come back, then unmute."""
    k = kuma_cfg()
    if not k or not load_state().get("kuma_pending"):
        return
    time.sleep(int(k.get("resume_delay", 420)))
    for attempt in range(1, 61):
        ok, detail = kuma_call("end")
        if ok:
            update(lambda st: st.__setitem__("kuma_pending", None))
            log("kuma_resumed", attempts=attempt)
            return
        log("kuma_resume_retry", attempt=attempt, detail=detail)
        time.sleep(30)
    log("kuma_resume_failed")


# ---------------------------------------------------------------- discovery + plan
def parse_kv(s):
    return dict(p.split("=", 1) for p in str(s).split(",") if "=" in p)


def read_conf(node, typ, vmid):
    """Guest config straight from the Proxmox config files (cheap), pvesh only as fallback.
    Every pvesh call costs ~5 s of CPU on a small box, so keep them to a minimum."""
    sub = "qemu-server" if typ == "qemu" else "lxc"
    path = f"{C.get('pve_conf_dir', '/etc/pve')}/{sub}/{vmid}.conf"
    try:
        cfg = {}
        with open(path) as f:
            for line in f:
                if line.startswith("["):          # snapshot sections start here
                    break
                if line.startswith("#") or ":" not in line:
                    continue
                k, v = line.split(":", 1)
                cfg[k.strip()] = v.strip()
        return cfg
    except OSError:
        rc, o = sh(["pvesh", "get", f"/nodes/{node}/{typ}/{vmid}/config", "--output-format", "json"], timeout=30)
        return json.loads(o) if rc == 0 else {}


def list_guests(with_config):
    node = C.get("pve_node") or socket.gethostname().split(".")[0]
    rc, out = sh(["pvesh", "get", "/cluster/resources", "--type", "vm", "--output-format", "json"], timeout=60)
    if rc:
        raise RuntimeError(f"pvesh resources failed: {out}")
    guests = []
    for g in json.loads(out):
        typ = g.get("type")
        if typ not in ("qemu", "lxc") or g.get("template") or g.get("node", node) != node:
            continue
        vmid = int(g["vmid"])
        item = {"vmid": vmid, "name": g.get("name", str(vmid)), "type": typ, "status": g.get("status")}
        if with_config:
            cfg = read_conf(node, typ, vmid)
            su = parse_kv(cfg.get("startup", ""))
            item.update(onboot=int(cfg.get("onboot", 0)),
                        order=int(su["order"]) if "order" in su else None,
                        down=int(su["down"]) if "down" in su else None)
        guests.append(item)
    guests.sort(key=lambda x: (0 if x["type"] == "qemu" else 1, x["vmid"]))
    return guests


_GCACHE = {"t": 0.0, "v": None, "busy": False}
_GLOCK = threading.Lock()


def _refresh_guests():
    try:
        v = list_guests(False)
        _GCACHE["v"], _GCACHE["t"] = v, time.time()
    except Exception:
        pass
    finally:
        _GCACHE["busy"] = False


def guests_cached(ttl=20):
    """For the status endpoint only (the phone page polls it). Stale-while-revalidate: a request
    never waits for pvesh once a value exists; the refresh runs in a background thread.
    Plans and runs always read fresh."""
    with _GLOCK:
        stale = _GCACHE["v"] is None or time.time() - _GCACHE["t"] > ttl
        first = _GCACHE["v"] is None
        if stale and not _GCACHE["busy"]:
            _GCACHE["busy"] = True
            t = threading.Thread(target=_refresh_guests, daemon=True)
            t.start()
        else:
            t = None
    if first and t is not None:
        t.join(15)
    return _GCACHE["v"] or []


def nfs_clients():
    rc, out = sh(["ss", "-Htn", "state", "established", "( sport = :2049 )"])
    ips = set()
    for line in out.splitlines():
        parts = line.split()
        if parts:
            ips.add(parts[-1].rsplit(":", 1)[0].strip("[]").replace("::ffff:", ""))
    return ips


def pbs_active_tasks():
    """Return (list of running PBS tasks, "") or (None, reason). Reads stdout only, so stderr noise
    cannot break the JSON, and tolerates text around the array."""
    cmd = ["proxmox-backup-manager", "task", "list", "--output-format", "json"]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except FileNotFoundError:
        return None, "proxmox-backup-manager not found"
    except subprocess.TimeoutExpired:
        return None, "timed out after 30 s"
    out = p.stdout.strip()
    a, b = out.find("["), out.rfind("]")
    if a == -1 or b < a:
        return None, f"rc={p.returncode} stdout={out[:120]!r} stderr={p.stderr.strip()[:120]!r}"
    try:
        data = json.loads(out[a:b + 1])
    except ValueError:
        return None, f"rc={p.returncode} bad json: {out[:120]!r}"
    return [t for t in data if not t.get("endtime")], ""


def build_plan(force=False, cascade=False):
    plan = {"node": C["node"], "role": C["role"], "tiers": [], "warnings": [], "blockers": [], "dependents": []}
    if C["role"] == "pve":
        running = [g for g in list_guests(True) if g["status"] == "running"]
        for g in running:
            if not g["onboot"]:
                plan["warnings"].append(f"{g['type']} {g['vmid']} ({g['name']}) has onboot=0 and will NOT start after boot")
        by = {}
        for g in running:
            by.setdefault(UNSET_ORDER if g["order"] is None else g["order"], []).append(g)
        plan["tiers"] = [{"order": None if k == UNSET_ORDER else k, "guests": by[k]} for k in sorted(by, reverse=True)]
        if sh(["pgrep", "-x", "vzdump"])[0] == 0:
            plan["blockers"].append({"code": "backup_running", "override": "force",
                                     "message": "a vzdump backup is running"})
    elif C["role"] == "pbs":
        tasks, why = pbs_active_tasks()
        if tasks is None:
            plan["warnings"].append("could not read the PBS task list; running tasks were not checked (" + why + ")")
        elif tasks:
            plan["blockers"].append({"code": "pbs_task_running", "override": "force",
                                     "message": f"{len(tasks)} PBS task(s) running (backup/GC/verify/sync)"})
    up = nfs_clients()
    for d in C["dependents"]:
        if d["nfs_client_ip"] in up:
            plan["dependents"].append(d["name"])
            plan["blockers"].append({"code": "dependent_up", "override": "cascade",
                                     "message": f"{d['name']} still has this node's NFS export mounted"})
    k = kuma_cfg()
    if k:
        plan["kuma"] = {"monitors": k["monitors"], "mode": k.get("mode", "maintenance"),
                        "default_minutes": int(k.get("window_minutes", 45))}
    plan["allowed"] = not [b for b in plan["blockers"]
                           if not (force or (cascade and b["code"] == "dependent_up"))]
    return plan


# ---------------------------------------------------------------- execution
def stop_guest(g):
    t0 = time.time()
    tool = "qm" if g["type"] == "qemu" else "pct"
    timeout = g.get("down") or C["guest_timeout"]
    rc, out = sh([tool, "shutdown", str(g["vmid"]), "--timeout", str(timeout)], timeout=timeout + 60)
    result = "clean"
    if rc != 0:
        if C["force_stop"]:
            rc2, out2 = sh([tool, "stop", str(g["vmid"])], timeout=120)
            result, out = ("forced" if rc2 == 0 else "failed"), f"{out} | {out2}"
        else:
            result = "failed"
    return {"vmid": g["vmid"], "name": g["name"], "type": g["type"], "order": g.get("order"),
            "result": result, "seconds": round(time.time() - t0, 1),
            "message": "" if result == "clean" else out[-300:]}


def persist(run):
    update(lambda st: st.__setitem__("current", run))


def finish(run, result):
    run.update(ended=time.time(), result=result, phase="finished")
    run["duration"] = round(run["ended"] - run["started"], 1)
    slim = {k: v for k, v in run.items() if k != "events"}

    def fn(st):
        st["counters"][result] = st["counters"].get(result, 0) + 1
        st["last"] = slim
        st["current"] = None
        st["history"] = (st["history"] + [slim])[-50:]
    update(fn)


def cascade_dependents(run, force):
    token = read_token()
    for d in C["dependents"]:
        if d["nfs_client_ip"] not in nfs_clients():
            continue
        run["phase"] = "cascade"
        persist(run)
        event(run, "cascade_request", target=d["name"])
        code, body = http_json("POST", d["agent_url"].rstrip("/") + "/api/v1/shutdown", token,
                               {"cascade": True, "force": force, "trigger": "cascade",
                                "reason": f"cascade from {C['node']}", "requested_by": C["node"]})
        if code == 202 or (code == 409 and body.get("error") == "busy"):
            pass
        elif code is None:
            event(run, "cascade_unreachable", target=d["name"], detail=body.get("error"))
        else:
            raise Abort(f"{d['name']} refused shutdown: HTTP {code} {json.dumps(body)[:200]}")
        deadline = time.time() + C["cascade_timeout"]
        while d["nfs_client_ip"] in nfs_clients():
            if time.time() > deadline:
                if force:
                    event(run, "cascade_timeout_forced", target=d["name"])
                    break
                raise Abort(f"{d['name']} still has the NFS export mounted after {C['cascade_timeout']}s")
            time.sleep(3)
        event(run, "cascade_done", target=d["name"])


def execute(run, force, lock_fd):
    result = "success"
    try:
        if run["cascade"]:
            cascade_dependents(run, force)
        plan = build_plan(force=True)               # re-read after any cascade wait
        if run["kuma_requested"]:
            run["phase"] = "kuma"
            persist(run)
            update(lambda st: st.__setitem__("kuma_pending", {"since": time.time(), "run": run["id"]}))
            ok, detail = kuma_call("start", run["kuma_minutes"], run["id"])
            run["kuma"] = "ok" if ok else "failed"
            event(run, "kuma_mute", ok=ok, monitors=kuma_cfg()["monitors"], minutes=run["kuma_minutes"], detail=detail)
        if C["role"] == "pve":
            run["phase"] = "guests"
            for tier in plan["tiers"]:
                persist(run)
                event(run, "tier_start", order=tier["order"],
                      guests=[f"{g['type']}/{g['vmid']}" for g in tier["guests"]])
                with ThreadPoolExecutor(max_workers=len(tier["guests"])) as ex:
                    for res in ex.map(stop_guest, tier["guests"]):
                        run["guests"].append(res)
                        event(run, "guest_done", **res)
                        if res["result"] != "clean":
                            result = "degraded"
        else:
            run["phase"] = "services"
            persist(run)
            for svc in ("proxmox-backup-proxy", "proxmox-backup"):
                rc, out = sh(["systemctl", "stop", svc], timeout=300)
                event(run, "service_stop", service=svc, rc=rc, detail=out[-200:])
            sh(["sync"])
            rc, out = sh(["umount", "-a", "-t", "nfs,nfs4"], timeout=60)
            event(run, "nfs_umount", rc=rc, detail=out[-200:])
            if rc != 0:
                result = "degraded"
        run["phase"] = "poweroff"
        event(run, "poweroff", result=result, delay=C["poweroff_delay"])
        finish(run, result)
        time.sleep(C["poweroff_delay"])
        rc, out = sh(C["poweroff_cmd"], timeout=60)
        if rc != 0:
            log("poweroff_failed", run_id=run["id"], rc=rc, detail=out[-200:])

            def fn(st):
                st["counters"][result] -= 1
                st["counters"]["degraded"] = st["counters"].get("degraded", 0) + 1
                st["last"]["result"] = "degraded"
            update(fn)
    except Abort as e:
        event(run, "aborted", reason=str(e))
        kuma_abort(run)
        finish(run, "aborted")
    except Exception as e:  # keep the node up and the state consistent
        event(run, "error", reason=repr(e))
        kuma_abort(run)
        finish(run, "aborted")
    finally:
        os.close(lock_fd)


def start_run(trigger="api", force=False, cascade=False, reason="", requested_by="", kuma=True, kuma_minutes=None):
    """-> (run, thread, error). error = (http_code, body)."""
    fd = try_lock()
    if fd is None:
        return None, None, (409, {"error": "busy", "message": "a shutdown run is already in progress"})
    try:
        plan = build_plan(force, cascade)
    except Exception as e:
        os.close(fd)
        return None, None, (500, {"error": "plan_failed", "message": str(e)})
    if not plan["allowed"]:
        os.close(fd)
        return None, None, (409, {"error": "blocked", "blockers": plan["blockers"], "plan": plan})
    run = {"id": uuid.uuid4().hex[:8], "trigger": trigger, "reason": reason, "requested_by": requested_by or "unknown",
           "force": force, "cascade": cascade, "started": time.time(), "phase": "preflight",
           "guests": [], "events": [], "plan_warnings": plan["warnings"],
           "kuma": "skipped" if kuma_cfg() else "disabled", "kuma_requested": bool(kuma and kuma_cfg()),
           "kuma_minutes": max(5, min(int(kuma_minutes or (kuma_cfg() or {}).get("window_minutes", 45)), 10080))}
    event(run, "start", trigger=trigger, force=force, cascade=cascade, reason=reason,
          requested_by=run["requested_by"], warnings=plan["warnings"],
          kuma=run["kuma_requested"])
    persist(run)
    th = threading.Thread(target=execute, args=(run, force, fd))
    th.start()
    return run, th, None


def reconcile():
    """Boot-time: a run still marked 'current' never reached poweroff -> interrupted."""
    def fn(st):
        cur = st["current"]
        if not cur:
            return
        cur["ended"] = cur["events"][-1]["ts"] if cur.get("events") else cur["started"]
        cur["duration"] = round(cur["ended"] - cur["started"], 1)
        cur.update(result="interrupted", phase="interrupted")
        slim = {k: v for k, v in cur.items() if k != "events"}
        st["counters"]["interrupted"] = st["counters"].get("interrupted", 0) + 1
        st["last"], st["current"] = slim, None
        st["history"] = (st["history"] + [slim])[-50:]
        log("reconciled_interrupted", run_id=cur["id"])
    update(fn)


# ---------------------------------------------------------------- HTTP API
def status_payload():
    st = load_state()
    d = {"node": C["node"], "role": C["role"], "state": "running" if busy() else "idle",
         "dependents": [x["name"] for x in C["dependents"]], "last": st["last"],
         "current": st["current"] and {"id": st["current"]["id"], "phase": st["current"]["phase"]}}
    try:
        d["uptime_seconds"] = int(float(open("/proc/uptime").read().split()[0]))
    except OSError:
        pass
    k = kuma_cfg()
    if k:
        d["kuma"] = {"monitors": k["monitors"], "mode": k.get("mode", "maintenance"),
                     "default_minutes": int(k.get("window_minutes", 45)), "pending": bool(st.get("kuma_pending"))}
    if C["role"] == "pve":
        try:
            d["guests"] = guests_cached()
        except Exception as e:
            d["guests_error"] = str(e)
    return d


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _authed(self):
        try:
            want = read_token()
        except OSError:
            return False
        got = self.headers.get("Authorization", "")
        return bool(want) and hmac.compare_digest(got, "Bearer " + want)

    def do_OPTIONS(self):
        self._send(204, b"", "text/plain")

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path in ("/", "/index.html"):
            try:
                with open(C["ui_file"], "rb") as f:
                    return self._send(200, f.read(), "text/html; charset=utf-8")
            except OSError:
                return self._send(404, {"error": "ui_missing"})
        if not self._authed():
            return self._send(401, {"error": "unauthorized"})
        try:
            if u.path == "/api/v1/nodes":
                return self._send(200, {"self": C["node"], "nodes": C["nodes"]})
            if u.path == "/api/v1/status":
                return self._send(200, status_payload())
            if u.path == "/api/v1/plan":
                flag = lambda k: q.get(k, ["0"])[0] in ("1", "true")
                return self._send(200, build_plan(flag("force"), flag("cascade")))
            if u.path == "/api/v1/runs":
                st = load_state()
                return self._send(200, {"current": st["current"], "history": st["history"][::-1]})
            if u.path.startswith("/api/v1/runs/"):
                rid, st = u.path.rsplit("/", 1)[1], load_state()
                for r in [st["current"]] + st["history"][::-1]:
                    if r and r["id"] == rid:
                        return self._send(200, r)
                return self._send(404, {"error": "not_found"})
        except Exception as e:
            return self._send(500, {"error": "internal", "message": str(e)})
        self._send(404, {"error": "not_found"})

    def do_POST(self):
        if urlparse(self.path).path != "/api/v1/shutdown":
            return self._send(404, {"error": "not_found"})
        if not self._authed():
            return self._send(401, {"error": "unauthorized"})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        except ValueError:
            return self._send(400, {"error": "bad_json"})
        force, cascade = bool(body.get("force")), bool(body.get("cascade"))
        if body.get("dry_run"):
            try:
                return self._send(200, {"dry_run": True, "plan": build_plan(force, cascade)})
            except Exception as e:
                return self._send(500, {"error": "plan_failed", "message": str(e)})
        run, _, err = start_run(body.get("trigger", "api"), force, cascade,
                                str(body.get("reason", ""))[:200], str(body.get("requested_by", ""))[:60],
                                kuma=body.get("kuma", True) is not False, kuma_minutes=body.get("kuma_minutes"))
        if err:
            return self._send(*err)
        self._send(202, {"run_id": run["id"], "status_url": f"/api/v1/runs/{run['id']}"})


def bind_loop(addr):
    announced = False
    while True:
        try:
            srv = ThreadingHTTPServer((addr, C["port"]), Handler)
            srv.daemon_threads = True
            log("listening", addr=addr, port=C["port"])
            srv.serve_forever()
        except OSError as e:                      # e.g. VPN mesh interface not up yet
            if not announced:
                log("bind_retry", addr=addr, error=str(e))
                announced = True
            time.sleep(5)


def serve():
    if not busy():
        reconcile()
    update(lambda st: None)                       # (re)write metrics right after boot
    threading.Thread(target=kuma_resume_loop, daemon=True).start()
    for a in C["listen"]:
        threading.Thread(target=bind_loop, args=(a,), daemon=True).start()
    threading.Event().wait()


# ---------------------------------------------------------------- CLI
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve")
    sub.add_parser("status")
    for name in ("plan", "run"):
        p = sub.add_parser(name)
        p.add_argument("--force", action="store_true", help="ignore blockers (running backup, NFS clients...)")
        p.add_argument("--cascade", action="store_true", help="shut dependents down first")
        if name == "run":
            p.add_argument("--yes", action="store_true", help="skip the confirmation prompt")
            p.add_argument("--trigger", default="cli")
            p.add_argument("--reason", default="")
            p.add_argument("--no-kuma", action="store_true", help="do not mute Uptime Kuma (use for UPS emergencies)")
            p.add_argument("--kuma-minutes", type=int, default=None, help="length of the Kuma mute window")
    a = ap.parse_args()
    if a.cmd == "serve":
        serve()
    elif a.cmd == "status":
        print(json.dumps(load_state(), indent=2))
    elif a.cmd == "plan":
        print(json.dumps(build_plan(a.force, a.cascade), indent=2))
    else:
        if not a.yes:
            print(json.dumps(build_plan(a.force, a.cascade), indent=2))
            if input(f"Type the node name ({C['node']}) to shut it down: ").strip() != C["node"]:
                sys.exit(1)
        run, th, err = start_run(a.trigger, a.force, a.cascade, a.reason, os.environ.get("SUDO_USER", "root"),
                                 not a.no_kuma, a.kuma_minutes)
        if err:
            print(json.dumps(err[1], indent=2))
            sys.exit(2)
        th.join()
        sys.exit(0 if run["result"] in ("success", "degraded") else 3)


if __name__ == "__main__":
    main()
