"""Tests for the shutdown agent. No Proxmox needed and nothing is ever powered off."""
import importlib.util
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

SRC = os.path.join(os.path.dirname(__file__), "..", "src", "graceful-shutdown.py")
TOKEN = "test-token"


def guest(vmid, order=None, onboot=1, status="running", typ="qemu"):
    return {"vmid": vmid, "name": f"g{vmid}", "type": typ, "status": status,
            "onboot": onboot, "order": order, "down": None}


class AgentCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        with mock.patch.dict(os.environ, {"GS_HOME": self.dir, "GS_CONFIG": os.path.join(self.dir, "none.json")}):
            spec = importlib.util.spec_from_file_location("agent", SRC)
            self.gs = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(self.gs)
        with open(os.path.join(self.dir, "token"), "w") as f:
            f.write(TOKEN)
        self.calls = []            # every command the agent tried to run
        self.fail = set()          # (tool, action) pairs that should fail
        self.vzdump = False
        self.guests = []
        self.nfs = set()
        self.gs.C.update(node="node1", role="pve", poweroff_delay=0, poweroff_cmd=["fake-poweroff"],
                         metrics_file=os.path.join(self.dir, "m.prom"))
        self.gs.sh = self.fake_sh  # nothing below this line can reach the real host
        self.gs.list_guests = lambda with_config: list(self.guests)
        self.gs.nfs_clients = lambda: set(self.nfs)
        quiet = mock.patch("builtins.print")
        quiet.start()
        self.addCleanup(quiet.stop)

    def fake_sh(self, cmd, timeout=None):
        self.calls.append(cmd)
        if cmd[0] == "pgrep":
            return (0 if self.vzdump else 1), ""
        return (1, "simulated failure") if tuple(cmd[:2]) in self.fail else (0, "")

    def run_agent(self, **kw):
        run, th, err = self.gs.start_run(**kw)
        self.assertIsNone(err)
        th.join(10)
        self.assertFalse(th.is_alive())
        return run

    def did(self, *prefix):
        return any(c[:len(prefix)] == list(prefix) for c in self.calls)


class Plan(AgentCase):
    def test_tiers_are_reverse_startup_order_with_unset_first(self):
        self.guests = [guest(1, 1), guest(2, 3), guest(3), guest(4, 3), guest(5, 2, status="stopped")]
        tiers = [[g["vmid"] for g in t["guests"]] for t in self.gs.build_plan()["tiers"]]
        self.assertEqual(tiers, [[3], [2, 4], [1]])

    def test_warns_when_a_guest_will_not_come_back(self):
        self.guests = [guest(1, onboot=0)]
        self.assertIn("will NOT start", self.gs.build_plan()["warnings"][0])

    def test_running_backup_needs_force_not_cascade(self):
        self.vzdump = True
        self.assertFalse(self.gs.build_plan()["allowed"])
        self.assertFalse(self.gs.build_plan(cascade=True)["allowed"])
        self.assertTrue(self.gs.build_plan(force=True)["allowed"])

    def test_connected_dependent_is_handled_by_cascade(self):
        self.gs.C["dependents"] = [{"name": "node3", "nfs_client_ip": "192.0.2.30", "agent_url": "http://x"}]
        self.nfs = {"192.0.2.30"}
        self.assertFalse(self.gs.build_plan()["allowed"])
        self.assertTrue(self.gs.build_plan(cascade=True)["allowed"])

    def test_pbs_task_blocks(self):
        self.gs.C["role"] = "pbs"
        self.gs.pbs_active_tasks = lambda: ([{"upid": "x"}], "")
        self.assertEqual(self.gs.build_plan()["blockers"][0]["code"], "pbs_task_running")


class Run(AgentCase):
    def test_clean_run_stops_tiers_in_order_then_powers_off(self):
        self.guests = [guest(1, 1), guest(2, 2, typ="lxc")]
        self.assertEqual(self.run_agent()["result"], "success")
        acts = [c[:3] for c in self.calls if c[0] in ("qm", "pct", "fake-poweroff")]
        self.assertEqual(acts, [["pct", "shutdown", "2"], ["qm", "shutdown", "1"], ["fake-poweroff"]])

    def test_stuck_guest_is_forced_and_run_is_degraded(self):
        self.guests = [guest(1)]
        self.fail = {("qm", "shutdown")}
        run = self.run_agent()
        self.assertEqual((run["result"], run["guests"][0]["result"]), ("degraded", "forced"))
        self.assertTrue(self.did("fake-poweroff"))

    def test_refused_cascade_aborts_before_touching_guests(self):
        self.gs.C["dependents"] = [{"name": "node3", "nfs_client_ip": "192.0.2.30", "agent_url": "http://x"}]
        self.nfs, self.guests = {"192.0.2.30"}, [guest(1)]
        self.gs.http_json = lambda *a, **k: (409, {"error": "blocked"})
        self.assertEqual(self.run_agent(cascade=True)["result"], "aborted")
        self.assertFalse(self.did("qm"))
        self.assertFalse(self.did("fake-poweroff"))

    def test_cascade_waits_for_dependent_then_continues(self):
        self.gs.C["dependents"] = [{"name": "node3", "nfs_client_ip": "192.0.2.30", "agent_url": "http://x"}]
        self.nfs = {"192.0.2.30"}

        def accept(*a, **k):
            self.nfs = set()
            return 202, {"run_id": "abc"}
        self.gs.http_json = accept
        self.assertEqual(self.run_agent(cascade=True)["result"], "success")
        self.assertTrue(self.did("fake-poweroff"))

    def test_second_run_is_refused_while_one_is_active(self):
        fd = self.gs.try_lock()
        self.addCleanup(os.close, fd)
        self.assertEqual(self.gs.start_run()[2][0], 409)

    def test_unfinished_run_is_reported_as_interrupted_after_boot(self):
        self.gs.persist({"id": "dead", "started": time.time(), "events": [], "guests": [],
                         "trigger": "api", "requested_by": "test"})
        self.gs.reconcile()
        st = self.gs.load_state()
        self.assertEqual((st["last"]["result"], st["current"]), ("interrupted", None))
        with open(self.gs.C["metrics_file"]) as f:
            self.assertIn('runs_total{result="interrupted"} 1', f.read())


class Api(AgentCase):
    def setUp(self):
        super().setUp()
        srv = ThreadingHTTPServer(("127.0.0.1", 0), self.gs.Handler)
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.url = f"http://127.0.0.1:{srv.server_port}"

    def req(self, path, body=None, token=TOKEN):
        r = urllib.request.Request(self.url + path, data=None if body is None else json.dumps(body).encode(),
                                   headers={"Authorization": "Bearer " + token})
        try:
            with urllib.request.urlopen(r, timeout=10) as x:
                return x.status, json.loads(x.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_every_api_route_needs_the_token(self):
        for path in ("nodes", "status", "plan", "runs", "runs/x"):
            self.assertEqual(self.req("/api/v1/" + path, token="wrong")[0], 401, path)
        self.assertEqual(self.req("/api/v1/shutdown", {}, token="wrong")[0], 401)
        self.assertEqual(self.calls, [])

    def test_dry_run_changes_nothing(self):
        self.guests = [guest(1)]
        code, body = self.req("/api/v1/shutdown", {"dry_run": True})
        self.assertEqual((code, body["dry_run"], body["plan"]["allowed"]), (200, True, True))
        self.assertFalse(self.did("qm"))

    def test_blocked_shutdown_returns_409_with_reasons(self):
        self.vzdump = True
        code, body = self.req("/api/v1/shutdown", {})
        self.assertEqual((code, body["error"], body["blockers"][0]["code"]), (409, "blocked", "backup_running"))

    def test_accepted_shutdown_can_be_followed(self):
        code, body = self.req("/api/v1/shutdown", {"requested_by": "test"})
        self.assertEqual(code, 202)
        for _ in range(50):
            run = self.req(body["status_url"])[1]
            if run.get("result"):
                break
            time.sleep(0.05)
        self.assertEqual((run["result"], run["requested_by"]), ("success", "test"))


if __name__ == "__main__":
    unittest.main()
