import unittest

from planner import compare


def path(*parts, per=1, approved=False):
    return {"part_id": parts[-1], "parts": list(parts), "qty_per": per,
            "eligible": approved, "sources": [f"{a}/{b}" for a, b in zip(parts, parts[1:])]}


def line(order, date, qty, *paths, line_id="1"):
    product = paths[0]["parts"][0]
    return {"order_id": str(order), "line_id": line_id, "need_date": date,
            "qty": qty, "product_id": product, "product_name": product,
            "source": f"order-{order}-{line_id}", "paths": list(paths)}


def snapshot():
    return {
        "receipt_id": "R1", "primary": "3", "substitute": "S",
        "parts": {"992": "Bike 48", "993": "Bike 52", "994": "Bracket",
                  "3": "Bearing", "S": "Alternate bearing"},
        "stock": {"3": {"qty": 40, "source": "stock-3"}, "S": {"qty": 30, "source": "stock-S"}},
        "receipts": [{"id": "R1", "part_id": "3", "qty": 50, "eta": "2026-12-01",
                      "supplier": "Demo supplier", "part_name": "Bearing", "source": "receipt-R1"}],
        "lines": [line(101, "2026-12-02", 4, path("992", "994", "3", per=10, approved=True)),
                  line(102, "2026-12-03", 3, path("993", "994", "3", per=10, approved=True)),
                  line(103, "2026-12-04", 2, path("992", "994", "3", per=10, approved=True))],
    }


def run(data, eta="2026-12-07", use=True):
    return compare(data, "R1", eta, use)


class AllocationTests(unittest.TestCase):
    def test_published_bearing_scenario(self):
        result = run(snapshot())
        orders = result["orders"]
        self.assertEqual([o["baseline_shortage"] for o in orders], [0, 0, 0])
        self.assertEqual([o["delay_shortage"] for o in orders], [0, 30, 20])
        self.assertEqual([o["shortage"] for o in orders], [0, 0, 20])
        self.assertEqual([o["status"] for o in orders], ["covered", "recovered", "short"])
        self.assertEqual(result["summary"]["affected_orders"], 2)
        self.assertEqual(orders[1]["lines"][0]["allocations"][0]["source"], "stock-S")

    def test_distinct_branches_share_one_pool_and_one_approval(self):
        data = snapshot()
        strict = path("kit", "rigid", "3", per=4)
        flexible = path("kit", "flex", "3", per=4, approved=True)
        data["lines"] = [line(1, "2026-12-02", 1, flexible, strict, strict)]
        data["stock"]["3"]["qty"] = 4
        o = run(data)["orders"][0]
        self.assertEqual((o["required"], o["allocated_primary"], o["allocated_substitute"], o["shortage"]), (8, 4, 4, 0))
        self.assertEqual(len(o["lines"][0]["paths"]), 2)
        data["stock"]["3"]["qty"] = 2
        self.assertEqual(run(data)["orders"][0]["shortage"], 2)

    def test_later_direct_alternate_orders_report_displacement(self):
        data = snapshot()
        data["lines"].extend([line(104, "2026-12-04", 15, path("S")), line(105, "2026-12-04", 15, path("S"))])
        orders = run(data)["orders"][-2:]
        for order in orders:
            self.assertEqual(order["status"], "displaced")
            self.assertEqual(order["displaced_by"], [{"order_id": "102", "part_id": "S", "qty": 15}])

    def test_missing_opening_balance_requires_review(self):
        data = snapshot()
        del data["stock"]["S"]
        orders = run(data)["orders"]
        self.assertEqual(orders[0]["status"], "covered")
        self.assertEqual(orders[1]["status"], "review")
        self.assertIsNone(orders[1]["shortage"])
        self.assertEqual(orders[1]["lines"][0]["missing_stock"], ["S"])
        data["stock"]["S"] = {"qty": 0, "source": "count"}
        self.assertEqual(run(data)["orders"][1]["shortage"], 30)

    def test_same_day_receipt_and_partial_prior_order(self):
        data = snapshot()
        data["lines"] = [line(1, "2026-12-02", 5, path("3")), line(2, "2026-12-03", 3, path("3"))]
        data["stock"]["3"]["qty"] = 2
        result = run(data, "2026-12-03", use=False)
        first, second = result["orders"]
        self.assertEqual((first["allocated_primary"], first["shortage"], second["shortage"]), (2, 3, 0))
        self.assertEqual(second["lines"][0]["allocations"][0]["receipt_id"], "R1")

    def test_reruns_are_deterministic_and_orders_group_lines(self):
        data = snapshot()
        data["lines"].append(line(101, "2026-12-02", 2, path("3"), line_id="2"))
        one = run(data)
        data["lines"].reverse()
        self.assertEqual(run(data), one)
        self.assertEqual(len(one["orders"]), 3)
        self.assertEqual(one["orders"][0]["required"], 42)

    def test_receipt_and_date_are_validated(self):
        for bad_date in ("2026-02-31", "20261204", "", None):
            with self.subTest(bad_date=bad_date), self.assertRaises(ValueError):
                run(snapshot(), bad_date)
        with self.assertRaises(ValueError):
            compare(snapshot(), "missing", "2026-12-01", False)


if __name__ == "__main__":
    unittest.main()
