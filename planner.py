"""Allocate material across the order paths returned by Relate."""

from collections import defaultdict, deque
from datetime import date


def _date_string(value):
    try:
        if date.fromisoformat(value).isoformat() == value:
            return value
    except (ValueError, TypeError):
        pass
    raise ValueError("Choose a valid receipt date in YYYY-MM-DD format.")


class _Pool:
    """Dated, FIFO lots for one material in the planning snapshot."""

    def __init__(self, part, stock, receipts):
        self.part = part
        self.lots = deque()
        self.available = 0
        self.unknown = set()
        if stock is None:
            self.unknown.add(part)
        elif stock["qty"]:
            self.available = stock["qty"]
            self.lots.append({"qty": stock["qty"], "kind": "stock", "source": stock["source"]})
        self.incoming = deque(sorted(receipts, key=lambda r: (r["scenario_eta"], r["id"])))

    def advance(self, need_date):
        while self.incoming and self.incoming[0]["scenario_eta"] <= need_date:
            r = self.incoming.popleft()
            if r["qty"]:
                self.lots.append({"qty": r["qty"], "kind": "receipt", "source": r["source"],
                                  "receipt_id": r["id"], "date": r["scenario_eta"]})
                self.available += r["qty"]

    def draw(self, qty, purpose, allocations):
        taken = 0
        while self.lots and taken < qty:
            lot = self.lots[0]
            amount = min(qty - taken, lot["qty"])
            allocations.append({**lot, "part_id": self.part, "qty": amount, "use": purpose})
            lot["qty"] -= amount
            self.available -= amount
            taken += amount
            if lot["qty"] == 0:
                self.lots.popleft()
        return taken


def _order_lines(inputs):
    lines = []
    for line in sorted(inputs["lines"], key=lambda x: (x["need_date"], x["order_id"], x["line_id"])):
        paths = {}
        for path in line["paths"]:
            key = (tuple(path["parts"]), tuple(path["sources"]))
            if key not in paths:
                paths[key] = {**path, "names": [inputs["parts"].get(p, p) for p in path["parts"]],
                              "required": line["qty"] * path["qty_per"]}
        if paths:
            ordered = [paths[k] for k in sorted(paths)]
            lines.append({**line, "paths": ordered, "required": sum(p["required"] for p in ordered)})
    return lines


def _receipts(inputs, receipt_id, eta):
    return [{**r, "scenario_eta": eta if r["id"] == receipt_id else r["eta"]}
            for r in inputs["receipts"]]


def _allocate(inputs, lines, receipts, use_substitute):
    primary, alt = inputs["primary"], inputs["substitute"]
    pools = {part: _Pool(part, inputs["stock"].get(part),
                         [r for r in receipts if r["part_id"] == part])
             for part in (primary, alt) if part is not None}
    results = []
    for line in lines:
        for pool in pools.values():
            pool.advance(line["need_date"])
        original = pools[primary]
        replacement = pools.get(alt)
        available_primary = None if original.unknown else original.available
        available_substitute = None if not replacement or replacement.unknown else replacement.available
        missing = set()
        allocations = []
        strict = flexible = direct_alt = 0
        for path in line["paths"]:
            if path["part_id"] == alt:
                direct_alt += path["required"]
            elif path["part_id"] == primary:
                if path["eligible"]:
                    flexible += path["required"]
                else:
                    strict += path["required"]
            else:
                raise ValueError("Demand path ends outside the selected material pools.")

        used_primary = own_alt = substitute_used = 0
        if direct_alt:
            if replacement.unknown:
                missing.update(replacement.unknown)
            else:
                own_alt = replacement.draw(direct_alt, "original", allocations)
        if strict or flexible:
            if original.unknown:
                missing.update(original.unknown)
                # Earlier unverified primary stock can change how much alternate
                # remains for a later order, even one that orders it directly.
                if use_substitute and flexible:
                    replacement.unknown.update(original.unknown)
            else:
                strict_fill = original.draw(strict, "original", allocations)
                flexible_fill = original.draw(flexible, "original", allocations)
                used_primary = strict_fill + flexible_fill
                flexible_gap = flexible - flexible_fill
                if flexible_gap and use_substitute:
                    if replacement.unknown:
                        missing.update(replacement.unknown)
                    else:
                        substitute_used = replacement.draw(flexible_gap, "replacement", allocations)
        covered = used_primary + own_alt + substitute_used
        results.append({
            **line, "available_primary": available_primary, "available_substitute": available_substitute,
            "allocated_primary": used_primary, "allocated_substitute": own_alt + substitute_used,
            "allocated_direct_alternate": own_alt, "replacement_used": substitute_used,
            "shortage": None if missing else line["required"] - covered,
            "allocations": allocations, "missing_stock": sorted(missing),
        })
    return results


def _quantity_sum(rows, key):
    values = [r[key] for r in rows]
    return None if None in values else sum(values)


def _status(current, delay):
    if current is None:
        return "review"
    if delay is not None:
        if current > delay:
            return "displaced"
        if current < delay:
            return "improved" if current else "recovered"
    return "short" if current else "covered"


def _order_results(baseline, delay, selected, alt):
    orders = defaultdict(list)
    replacement_claims = deque()
    for before, late, after in zip(baseline, delay, selected):
        # Account for optional replacements as they compete with direct
        # orders on the same stock pool. A unit explains at most one loss.
        lost = late["allocated_direct_alternate"] - after["allocated_direct_alternate"]
        displaced = []
        while lost > 0 and replacement_claims:
            claim = replacement_claims[0]
            units = min(lost, claim["qty"])
            displaced.append({"order_id": claim["order_id"], "part_id": alt, "qty": units})
            claim["qty"] -= units
            lost -= units
            if not claim["qty"]:
                replacement_claims.popleft()
        if after["replacement_used"]:
            replacement_claims.append({"order_id": after["order_id"], "qty": after["replacement_used"]})
        orders[after["order_id"]].append({**after, "baseline_shortage": before["shortage"],
                                          "delay_shortage": late["shortage"], "displaced_by": displaced})

    result = []
    for order_id, rows in orders.items():
        short = _quantity_sum(rows, "shortage")
        baseline_short = _quantity_sum(rows, "baseline_shortage")
        delay_short = _quantity_sum(rows, "delay_shortage")
        consumers = defaultdict(int)
        for row in rows:
            for claim in row["displaced_by"]:
                consumers[claim["order_id"]] += claim["qty"]
        result.append({
            "order_id": order_id, "need_date": rows[0]["need_date"], "required": _quantity_sum(rows, "required"),
            "allocated_primary": _quantity_sum(rows, "allocated_primary"),
            "allocated_substitute": _quantity_sum(rows, "allocated_substitute"), "shortage": short,
            "baseline_shortage": baseline_short, "delay_shortage": delay_short, "status": _status(short, delay_short),
            "affected": any(r["baseline_shortage"] != r["delay_shortage"] or
                            r["delay_shortage"] != r["shortage"] for r in rows),
            "products": list(dict.fromkeys(r["product_name"] for r in rows)), "lines": rows,
            "displaced_by": [{"order_id": who, "part_id": alt, "qty": qty} for who, qty in consumers.items()],
        })
    return result


def compare(inputs, receipt_id, eta, use_substitute):
    """Compare the unmodified snapshot, proposed date, and optional recovery."""
    eta = _date_string(eta)
    if type(use_substitute) is not bool:
        raise ValueError("The substitution choice must be true or false.")
    receipt = next((r for r in inputs["receipts"] if r["id"] == receipt_id), None)
    if not receipt or receipt_id != inputs["receipt_id"] or receipt["part_id"] != inputs["primary"]:
        raise ValueError("Choose a receipt in the planning snapshot.")
    primary, alt = inputs["primary"], inputs["substitute"]
    if use_substitute and alt is None:
        raise ValueError("This part has no approved replacement.")
    lines = _order_lines(inputs)
    original_receipts = _receipts(inputs, receipt_id, receipt["eta"])
    revised_receipts = _receipts(inputs, receipt_id, eta)
    baseline = _allocate(inputs, lines, original_receipts, False)
    delay = _allocate(inputs, lines, revised_receipts, False) if eta != receipt["eta"] else baseline
    selected = _allocate(inputs, lines, revised_receipts, True) if use_substitute else delay
    orders = _order_results(baseline, delay, selected, alt)
    stock = []
    for part in (primary, alt):
        if part is not None:
            row = inputs["stock"].get(part, {})
            stock.append({"part_id": part, "name": inputs["parts"].get(part, part),
                          "qty": row.get("qty"), "source": row.get("source")})
    return {
        "receipt_id": receipt_id, "eta": eta, "use_substitute": use_substitute,
        "primary": {"id": primary, "name": inputs["parts"].get(primary, primary)},
        "substitute": {"id": alt, "name": inputs["parts"].get(alt, alt)} if alt is not None else None,
        "orders": orders, "stock": stock, "receipts": revised_receipts,
        "summary": {
            "orders": len(orders), "affected_orders": sum(o["affected"] for o in orders),
            "short_orders": sum((o["shortage"] or 0) > 0 for o in orders),
            "recovered_orders": sum(o["status"] == "recovered" for o in orders),
            "displaced_orders": sum(o["status"] == "displaced" for o in orders),
            "short_qty": sum(o["shortage"] or 0 for o in orders),
            "unknown_orders": sum(o["shortage"] is None for o in orders),
        },
    }
