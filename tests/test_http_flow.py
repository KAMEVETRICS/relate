"""Exercise the planner over loopback using an isolated copy of the shipped graph."""

from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from app import PlannerService, RequestHandler, SEED


@contextmanager
def running_planner(graph_file):
    with ThreadingHTTPServer(("127.0.0.1", 0), RequestHandler) as server:
        server.planner = PlannerService(graph_file)
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        worker.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            worker.join()
            server.planner.close()


def request(port, path, payload=None, *, raw=None, method=None):
    body = raw if raw is not None else json.dumps(payload).encode() if payload is not None else None
    connection = HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        verb = method or ("GET" if body is None else "POST")
        if body is None:
            connection.request(verb, path)
        else:
            connection.request(verb, path, body, {"Content-Type": "application/json"})
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


class HttpPlannerTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.graph = Path(temp.name) / "demo-copy.rl"
        shutil.copyfile(SEED, self.graph)
        self.payload = {"receipt_id": "PO-7001", "eta": "2026-12-07", "use_substitute": False}

    def test_delay_recovery_and_saved_replay_after_restart(self):
        with running_planner(self.graph) as port:
            code, catalog = request(port, "/api/catalog")
            self.assertEqual(code, 200)
            self.assertIsInstance(catalog["agent_available"], bool)
            receipt = next(r for r in catalog["receipts"] if r["id"] == self.payload["receipt_id"])
            self.assertEqual(receipt["eta"], "2026-12-01")

            code, delay = request(port, "/api/plan", self.payload)
            self.assertEqual(code, 200, delay)
            rows = {o["order_id"]: o for o in delay["orders"]}
            self.assertEqual({k: o["shortage"] for k, o in rows.items()}, {"101": 0, "102": 30, "103": 20})
            self.assertEqual(rows["102"]["lines"][0]["paths"][0]["parts"], ["993", "994", "3"])

            recovery_request = {**self.payload, "use_substitute": True}
            code, recovered = request(port, "/api/plan", recovery_request)
            self.assertEqual(code, 200, recovered)
            self.assertEqual(recovered["summary"]["recovered_orders"], 1)
            self.assertEqual([(o["order_id"], o["shortage"]) for o in recovered["orders"]],
                             [("101", 0), ("102", 0), ("103", 20)])
            code, saved = request(port, "/api/scenarios", {**recovery_request, "note": "Expedite 103"})
            self.assertEqual(code, 201, saved)
            scenario_id = saved["id"]

        with running_planner(self.graph) as port:
            code, catalog = request(port, "/api/catalog")
            self.assertEqual(code, 200)
            scenario = next(s for s in catalog["scenarios"] if s["id"] == scenario_id)
            self.assertEqual(scenario["note"], "Expedite 103")
            replay_request = {key: scenario[key] for key in recovery_request}
            self.assertEqual(replay_request, recovery_request)
            code, replay = request(port, "/api/plan", replay_request)
            self.assertEqual(code, 200, replay)
            self.assertEqual(replay, recovered)
            code, deleted = request(port, f"/api/scenarios/{scenario_id}", method="DELETE")
            self.assertEqual(code, 200, deleted)
            self.assertEqual(deleted, {"deleted": scenario_id})
            code, missing = request(port, f"/api/scenarios/{scenario_id}", method="DELETE")
            self.assertEqual(code, 404, missing)
            code, catalog_after = request(port, "/api/catalog")
            self.assertEqual(code, 200)
            self.assertFalse(any(s["id"] == scenario_id for s in catalog_after["scenarios"]))

    def test_chain_sample_shows_approval_scope_and_displacement(self):
        chain = {"receipt_id": "PO-7002", "eta": "2026-12-10"}
        with running_planner(self.graph) as port:
            code, catalog = request(port, "/api/catalog")
            self.assertEqual(code, 200)
            self.assertEqual([r["id"] for r in catalog["receipts"]], ["PO-7001", "PO-7002"])

            code, baseline = request(port, "/api/plan", {**chain, "eta": "2026-12-02", "use_substitute": False})
            self.assertEqual(code, 200, baseline)
            self.assertEqual(baseline["summary"]["short_orders"], 0)

            code, delay = request(port, "/api/plan", {**chain, "use_substitute": False})
            self.assertEqual(code, 200, delay)
            self.assertEqual({o["order_id"]: o["shortage"] for o in delay["orders"]},
                             {"201": 0, "202": 4, "203": 8, "204": 0, "205": 10})

            code, recovery = request(port, "/api/plan", {**chain, "use_substitute": True})
            self.assertEqual(code, 200, recovery)
            rows = {o["order_id"]: o for o in recovery["orders"]}
            self.assertEqual({k: (o["shortage"], o["status"]) for k, o in rows.items()},
                             {"201": (0, "covered"), "202": (4, "short"), "203": (4, "improved"),
                              "204": (2, "displaced"), "205": (10, "short")})
            # The touring drivetrain has no approval, so its chain demand never uses the substitute.
            tandem = rows["203"]["lines"][0]
            self.assertEqual([(p["parts"][1], p["eligible"]) for p in tandem["paths"]],
                             [("DT-R", True), ("DT-T", False)])
            self.assertEqual(rows["204"]["displaced_by"], [{"order_id": "203", "part_id": "CH-HD", "qty": 2}])

            code, graph = request(port, "/api/graph?receipt_id=PO-7002&order_id=203")
            self.assertEqual(code, 200, graph)
            self.assertIn("Approval", {n["label"] for n in graph["nodes"]})
            self.assertIn("cypher", graph)
            code, impact = request(port, "/api/impact-graph?receipt_id=PO-7002")
            self.assertEqual(code, 200, impact)
            self.assertEqual(
                {n["properties"]["id"] for n in impact["nodes"] if n["label"] == "CustomerOrder"},
                {"201", "202", "203", "204", "205"},
            )
            for bad in ("/api/graph?receipt_id=PO-7002&order_id=101", "/api/graph?receipt_id=PO-7002",
                        "/api/impact-graph", "/api/impact-graph?receipt_id=absent"):
                with self.subTest(url=bad):
                    code, error = request(port, bad)
                    self.assertEqual(code, 400)
                    self.assertTrue(error["error"])

    def test_invalid_scenario_payloads_do_not_create_saved_scenarios(self):
        with running_planner(self.graph) as port:
            code, before = request(port, "/api/catalog")
            self.assertEqual(code, 200)
            for invalid in ([], {**self.payload, "eta": "2026-02-31"},
                            {**self.payload, "receipt_id": "absent"},
                            {**self.payload, "use_substitute": "false"}):
                with self.subTest(payload=invalid):
                    code, error = request(port, "/api/scenarios", invalid)
                    self.assertEqual(code, 400)
                    self.assertTrue(error["error"])
            code, error = request(port, "/api/plan", raw=b"{malformed")
            self.assertEqual(code, 400)
            self.assertTrue(error["error"])
            for length in ("abc", "-1", "0"):
                with self.subTest(content_length=length):
                    connection = HTTPConnection("127.0.0.1", port, timeout=10)
                    try:
                        connection.putrequest("POST", "/api/plan")
                        connection.putheader("Content-Type", "application/json")
                        connection.putheader("Content-Length", length)
                        connection.endheaders()
                        response = connection.getresponse()
                        error = json.loads(response.read())
                    finally:
                        connection.close()
                    self.assertEqual(response.status, 400)
                    self.assertEqual(error["error"], "The request body must be between 1 and 8192 bytes.")
            code, after = request(port, "/api/catalog")
            self.assertEqual(code, 200)
            self.assertEqual(after["scenarios"], before["scenarios"])

    def test_origin_check_is_case_insensitive_for_local_host_and_blocks_cross_origin(self):
        with running_planner(self.graph) as port:
            body = json.dumps(self.payload).encode()
            for host, origin, expected in (
                (f"LOCALHOST:{port}", f"http://localhost:{port}", 200),
                (f"127.0.0.1:{port}", "http://evil.example", 403),
            ):
                with self.subTest(host=host, origin=origin):
                    connection = HTTPConnection("127.0.0.1", port, timeout=10)
                    try:
                        connection.putrequest("POST", "/api/plan", skip_host=True)
                        connection.putheader("Host", host)
                        connection.putheader("Origin", origin)
                        connection.putheader("Content-Type", "application/json")
                        connection.putheader("Content-Length", str(len(body)))
                        connection.endheaders(body)
                        response = connection.getresponse()
                        response.read()
                    finally:
                        connection.close()
                    self.assertEqual(response.status, expected)

            connection = HTTPConnection("127.0.0.1", port, timeout=10)
            try:
                connection.putrequest("DELETE", "/api/scenarios/any-id", skip_host=True)
                connection.putheader("Host", f"127.0.0.1:{port}")
                connection.putheader("Origin", "http://evil.example")
                connection.endheaders()
                response = connection.getresponse()
                response.read()
            finally:
                connection.close()
            self.assertEqual(response.status, 403)


if __name__ == "__main__":
    unittest.main()
