#!/usr/bin/env python3
"""kuma-ctl: mute / unmute Uptime Kuma monitors around a node shutdown.

Runs inside a venv that has `uptime-kuma-api-v2` (Kuma has no REST API for this, only Socket.IO).
Reads the "kuma" section of /etc/graceful-shutdown/config.json:

  url, token_file, mode ("maintenance" | "pause"), monitors [names], window_minutes, timezone

  login            one-time, interactive: stores a login token (needed because 2FA is on)
  list             show monitors and the maintenance windows this tool created
  start            mute the configured monitors (maintenance window, or pause)
  end              unmute them again (idempotent)
"""
import argparse
import getpass
import json
import os
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

BASE = os.environ.get("GS_HOME", "/opt/graceful-shutdown")
CONF_PATH = os.environ.get("GS_CONFIG", os.path.join(BASE, "config.json"))
CONF = json.load(open(CONF_PATH))
K = CONF.get("kuma", {})
NODE = CONF["node"]
TITLE = f"graceful-shutdown:{NODE}"          # every window we create starts with this
TOKEN_FILE = K.get("token_file", os.path.join(BASE, "kuma-token"))


def api_class():
    from uptime_kuma_api import UptimeKumaApi
    return UptimeKumaApi


def connect():
    try:
        with open(TOKEN_FILE) as f:
            token = f.read().strip()
    except FileNotFoundError:
        sys.exit(f"no token at {TOKEN_FILE}: run `kuma-ctl login` first")
    api = api_class()(K["url"], timeout=int(K.get("connect_timeout", 10)))
    api.login_by_token(token)
    return api


def monitor_ids(api):
    by_name = {m["name"]: m["id"] for m in api.get_monitors()}
    wanted = K.get("monitors", [])
    return [by_name[n] for n in wanted if n in by_name], [n for n in wanted if n not in by_name]


def our_windows(api):
    return [m for m in api.get_maintenances() if str(m.get("title", "")).startswith(TITLE)]


def cmd_login(_):
    api = api_class()(K["url"], timeout=15)
    user = input("Kuma username: ").strip()
    pw = getpass.getpass("Kuma password: ")
    totp = input("2FA code (blank if 2FA is off): ").strip()
    r = api.login(user, pw, totp) if totp else api.login(user, pw)
    api.disconnect()
    fd = os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(r["token"])
    print(f"token stored in {TOKEN_FILE}; copy that file (mode 600) to the other nodes")


def cmd_list(_):
    api = connect()
    try:
        ids, missing = monitor_ids(api)
        for m in api.get_monitors():
            mark = "*" if m["id"] in ids else " "
            print(f"{mark} {m['id']:>3}  {m['name']}  ({m['type']}, active={m.get('active')})")
        print("configured but not found:", missing or "none")
        print("our maintenance windows:", [(w["id"], w["title"]) for w in our_windows(api)] or "none")
    finally:
        api.disconnect()


def cmd_start(a):
    from uptime_kuma_api import MaintenanceStrategy
    api = connect()
    try:
        ids, missing = monitor_ids(api)
        if not ids:
            print(json.dumps({"error": "no configured monitor found", "missing": missing}))
            return 3
        if K.get("mode", "maintenance") == "pause":
            for i in ids:
                api.pause_monitor(i)
        else:
            for w in our_windows(api):                       # never stack stale windows
                api.delete_maintenance(w["id"])
            tz = K.get("timezone", "UTC")
            now = datetime.now(ZoneInfo(tz))
            fmt = "%Y-%m-%d %H:%M:%S"
            r = api.add_maintenance(
                title=f"{TITLE}:{a.run}", description="planned shutdown via graceful-shutdown",
                strategy=MaintenanceStrategy.SINGLE, active=True,
                dateRange=[(now - timedelta(minutes=1)).strftime(fmt), (now + timedelta(minutes=a.minutes)).strftime(fmt)],
                timezoneOption=tz)
            api.add_monitor_maintenance(r["maintenanceID"], [{"id": i} for i in ids])
        print(json.dumps({"muted": ids, "missing": missing, "mode": K.get("mode", "maintenance")}))
        return 3 if missing else 0
    finally:
        api.disconnect()


def cmd_end(_):
    api = connect()
    try:
        ids, _missing = monitor_ids(api)
        if K.get("mode", "maintenance") == "pause":
            for i in ids:
                api.resume_monitor(i)
        else:
            for w in our_windows(api):
                api.delete_maintenance(w["id"])
        print(json.dumps({"unmuted": ids}))
        return 0
    finally:
        api.disconnect()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("login")
    sub.add_parser("list")
    s = sub.add_parser("start")
    s.add_argument("--minutes", type=int, default=int(K.get("window_minutes", 45)))
    s.add_argument("--run", default="manual")
    sub.add_parser("end")
    a = ap.parse_args()
    try:
        sys.exit({"login": cmd_login, "list": cmd_list, "start": cmd_start, "end": cmd_end}[a.cmd](a) or 0)
    except SystemExit:
        raise
    except Exception as e:
        print(json.dumps({"error": repr(e)}))
        sys.exit(2)


if __name__ == "__main__":
    main()
