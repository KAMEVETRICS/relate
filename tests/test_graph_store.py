import shutil
import tempfile
import unittest
from pathlib import Path

from graph_store import Graph, import_snapshot


SOURCE = Path(__file__).resolve().parents[1] / "data" / "input"


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "tables"
        self.output = Path(tmp.name) / "check.rl"
        shutil.copytree(SOURCE, self.folder)

    def append(self, table, text):
        with (self.folder / f"{table}.csv").open("a", encoding="utf8") as stream:
            stream.write(text + "\n")

    def test_diamond_paths_approval_scope_and_direct_order_for_replacement(self):
        self.append("parts", "A2,Second assembly,ea,test")
        self.append("bom", "992,A2,2,ea,branch 2\nA2,3,3,ea,only originals")
        self.append("orders", "104,1,3-ALT,2,2026-12-05,direct sale")
        import_snapshot(self.folder, self.output)
        graph = Graph(self.output)
        self.addCleanup(graph.close)
        data = graph.planning_inputs("PO-7001")
        lines = {row["order_id"]: row for row in data["lines"]}
        paths = lines["101"]["paths"]
        self.assertEqual([(10, True), (6, False)], [(p["qty_per"], p["eligible"]) for p in paths])
        self.assertEqual(["direct sale"], [lines["104"]["source"]])
        self.assertEqual(["3-ALT"], lines["104"]["paths"][0]["parts"])
        self.assertEqual(1, lines["104"]["paths"][0]["qty_per"])

    def test_missing_balance_survives_import_and_scenarios_survive_reopen(self):
        (self.folder / "stock.csv").write_text("part_id,qty,source\n3,0,count 1\n", encoding="utf8")
        import_snapshot(self.folder, self.output)
        graph = Graph(self.output)
        try:
            stock = graph.planning_inputs("PO-7001")["stock"]
            self.assertEqual({"3": {"qty": 0, "source": "count 1"}}, stock)
            saved = graph.save_scenario("PO-7001", "2026-12-07", True, note="Cover order 102 with alt")
        finally:
            graph.close()
        reopened = Graph(self.output)
        self.addCleanup(reopened.close)
        self.assertEqual(saved, reopened.scenarios()[0]["id"])
        self.assertTrue(reopened.scenarios()[0]["use_substitute"])
        self.assertEqual("Cover order 102 with alt", reopened.scenarios()[0]["note"])
        self.assertEqual("2026-12-01", reopened.catalog()["receipts"][0]["eta"])
        reopened.delete_scenario(saved)
        self.assertEqual([], reopened.scenarios())
        with self.assertRaises(KeyError):
            reopened.delete_scenario(saved)

    def test_invalid_reference_cycle_and_units_never_publish_partial_graph(self):
        bom = self.folder / "bom.csv"
        original = bom.read_bytes()
        for extra in ("994,992,1,ea,cycle", "992,MISSING,1,ea,bad", "993,3,1,kg,wrong unit"):
            with self.subTest(extra=extra):
                bom.write_bytes(original)
                self.append("bom", extra)
                with self.assertRaises(ValueError):
                    import_snapshot(self.folder, self.output)
                self.assertFalse(self.output.exists())

    def test_order_graph_returns_the_evidence_subgraph(self):
        import_snapshot(self.folder, self.output)
        graph = Graph(self.output)
        self.addCleanup(graph.close)

        tandem = graph.order_graph("PO-7002", "203")
        captions = {(n["label"], n["caption"]) for n in tandem["nodes"]}
        self.assertLessEqual({("CustomerOrder", "Order 203"), ("Part", "Tandem Bike"),
                              ("Part", "Road Drivetrain Kit"), ("Part", "Touring Drivetrain Kit"),
                              ("Part", "Bike Chain"), ("Part", "Heavy-Duty Bike Chain"),
                              ("Approval", "Demo engineering approval EC-24"),
                              ("Receipt", "PO-7002"), ("Supplier", "Rivet Chainworks")}, captions)
        ids = {n["id"] for n in tandem["nodes"]}
        self.assertTrue(all(r["source"] in ids and r["target"] in ids for r in tandem["relationships"]))
        self.assertEqual({"HAS_LINE", "ORDERS", "REQUIRES", "HAS_APPROVAL", "ORIGINAL", "ALTERNATE",
                          "BALANCE_FOR", "DELIVERS", "SENDS"},
                         {r["type"] for r in tandem["relationships"]})
        # The two REQUIRES edges into the shared chain keep their quantities.
        chain = next(n["id"] for n in tandem["nodes"] if n["caption"] == "Bike Chain")
        self.assertEqual(2, sum(r["type"] == "REQUIRES" and r["target"] == chain for r in tandem["relationships"]))

        # The touring bike's assembly has no approval, so neither the approval nor the alternate appears.
        touring = graph.order_graph("PO-7002", "202")
        self.assertNotIn("Approval", {n["label"] for n in touring["nodes"]})
        self.assertNotIn("Heavy-Duty Bike Chain", {n["caption"] for n in touring["nodes"]})

        with self.assertRaises(ValueError):
            graph.order_graph("PO-7002", "101")
        with self.assertRaises(ValueError):
            graph.order_graph("absent", "203")

        impact = graph.impact_graph("PO-7002")
        self.assertIn("MATCH route=", impact["cypher"])
        order_ids = {n["properties"]["id"] for n in impact["nodes"] if n["label"] == "CustomerOrder"}
        self.assertEqual({"201", "202", "203", "204", "205"}, order_ids)
        self.assertIn("Approval", {n["label"] for n in impact["nodes"]})
        with self.assertRaises(ValueError):
            graph.impact_graph("absent")

    def test_refuses_to_overwrite_even_when_source_is_valid(self):
        self.output.write_bytes(b"existing store")
        with self.assertRaises(FileExistsError):
            import_snapshot(self.folder, self.output)
        self.assertEqual(b"existing store", self.output.read_bytes())
