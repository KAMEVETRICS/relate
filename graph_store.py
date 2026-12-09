"""Import and query a single-warehouse planning snapshot with embedded Relate."""

from __future__ import annotations

import argparse
import csv
from datetime import date, datetime, timezone
from graphlib import CycleError, TopologicalSorter
from math import prod
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import relate


SCHEMAS = {
    "parts": "id name unit source",
    "bom": "parent child qty unit source",
    "orders": "order_id line_id product_id qty need_date source",
    "stock": "part_id qty source",
    "receipts": "id part_id supplier qty eta source",
    "approvals": "assembly required replacement ratio source",
}
KEYS = {
    "parts": ("id",), "bom": ("parent", "child"), "orders": ("order_id", "line_id"),
    "stock": ("part_id",), "receipts": ("id",), "approvals": ("assembly", "required"),
}


def check_date(value):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("Enter a date as YYYY-MM-DD.")
    return value


def read_table(folder, table):
    expected = SCHEMAS[table].split()
    rows = []
    seen = set()
    with (folder / f"{table}.csv").open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        if sorted(reader.fieldnames or []) != sorted(expected):
            raise ValueError(f"{table}.csv requires columns {', '.join(expected)}")
        for raw in reader:
            context = f"{table}.csv row {reader.line_num}"
            if None in raw or any(value is None or not value.strip() for value in raw.values()):
                raise ValueError(f"{context}: empty or extra field")
            row = {key: value.strip() for key, value in raw.items()}
            for field in ("qty", "ratio"):
                if field in row:
                    if not row[field].isascii() or not row[field].isdigit():
                        raise ValueError(f"{context}: expected whole number for {field}")
                    row[field] = int(row[field])
                    if row[field] > 2**63 - 1 or (row[field] == 0 and table != "stock"):
                        raise ValueError(f"{context}: invalid {field}")
            for field in ("need_date", "eta"):
                if field in row:
                    try:
                        check_date(row[field])
                    except ValueError as exc:
                        raise ValueError(f"{context}: invalid {field}") from exc
            identity = tuple(row[key] for key in KEYS[table])
            if identity in seen:
                raise ValueError(f"{context}: duplicate {identity}")
            seen.add(identity)
            rows.append(row)
    return rows


def load_snapshot(folder):
    tables = {table: read_table(Path(folder), table) for table in SCHEMAS}
    units = {p["id"]: p["unit"] for p in tables["parts"]}
    children = {p: [] for p in units}
    for table, fields in (("bom", ("parent", "child")), ("orders", ("product_id",)),
                          ("stock", ("part_id",)), ("receipts", ("part_id",)),
                          ("approvals", ("assembly", "required", "replacement"))):
        for row in tables[table]:
            for field in fields:
                if row[field] not in units:
                    raise ValueError(f"{table}: unknown part {row[field]} in {row['source']}")
    for row in tables["bom"]:
        if row["unit"] != units[row["child"]]:
            raise ValueError(f"Ambiguous unit for component {row['child']}")
        children[row["parent"]].append(row["child"])
    try:
        TopologicalSorter(children).prepare()
    except CycleError as exc:
        raise ValueError(f"BOM cycle: {exc.args[1]}") from exc
    substitutes = {}
    for row in tables["approvals"]:
        original, replacement = row["required"], row["replacement"]
        if original not in children[row["assembly"]]:
            raise ValueError(f"Approval {row['source']} does not match a BOM component")
        if original == replacement or row["ratio"] != 1 or units[original] != units[replacement]:
            raise ValueError(f"Approval {row['source']} requires distinct parts in matching units at 1:1")
        if substitutes.setdefault(original, replacement) != replacement:
            raise ValueError(f"Multiple replacement parts for {original} in this snapshot")
    return tables


def write_snapshot(conn, tables):
    conn.autocommit = False
    conn.execute("CREATE (:Snapshot {id:'planning-v1'})")
    for row in tables["parts"]:
        conn.execute("CREATE (:Part {id:$id, name:$name, unit:$unit, source:$source})", row)
    for row in tables["bom"]:
        conn.execute("""
            MATCH (a:Part {id:$parent}), (b:Part {id:$child})
            CREATE (a)-[:REQUIRES {qty:$qty, source:$source}]->(b)
        """, row)
    for row in tables["orders"]:
        conn.execute("""
            MATCH (p:Part {id:$product_id}) MERGE (o:CustomerOrder {id:$order_id})
            CREATE (o)-[:HAS_LINE]->(:OrderLine {line_id:$line_id, qty:$qty,
                need_date:$need_date, source:$source})-[:ORDERS]->(p)
        """, row)
    for row in tables["stock"]:
        conn.execute("""
            MATCH (p:Part {id:$part_id})
            CREATE (:Stock {qty:$qty, source:$source})-[:BALANCE_FOR]->(p)
        """, row)
    for row in tables["receipts"]:
        conn.execute("""
            MATCH (p:Part {id:$part_id}) MERGE (s:Supplier {name:$supplier})
            CREATE (s)-[:SENDS]->(:Receipt {id:$id, qty:$qty, eta:$eta, source:$source})-[:DELIVERS]->(p)
        """, row)
    for row in tables["approvals"]:
        conn.execute("""
            MATCH (a:Part {id:$assembly}), (p:Part {id:$required}), (s:Part {id:$replacement})
            CREATE (a)-[:HAS_APPROVAL]->(v:Approval {ratio:$ratio, source:$source}),
                   (v)-[:ORIGINAL]->(p), (v)-[:ALTERNATE]->(s)
        """, row)
    conn.commit()


def import_snapshot(folder, output):
    """Publish a new, complete store, preserving any existing file."""
    output = Path(output)
    if output.suffix != ".rl":
        raise ValueError("Choose a .rl file for the graph")
    if output.exists():
        raise FileExistsError(f"Already exists: {output}")
    tables = load_snapshot(folder)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".supply-import-", dir=output.parent) as tmp:
        staged = Path(tmp) / "snapshot.rl"
        with relate.connect(str(staged)) as conn:
            write_snapshot(conn, tables)
        os.link(staged, output)


RECEIPTS = """
    MATCH (s:Supplier)-[:SENDS]->(r:Receipt)-[:DELIVERS]->(p:Part)
    RETURN r.id AS id, p.id AS part_id, p.name AS part_name, s.name AS supplier,
           r.qty AS qty, r.eta AS eta, r.source AS source ORDER BY eta, id
"""
SCENARIOS = """
    MATCH (s:Scenario)-[:CHANGES]->(r:Receipt)
    RETURN s.id AS id, s.eta AS eta, s.use_substitute AS use_substitute,
           s.note AS note, s.created_at AS created_at, r.id AS receipt_id
    ORDER BY created_at DESC, id
"""
# Start with the scarce stock pools. The imported BOM is acyclic, and length zero
# captures direct sales. Reverse paths for the buyer's product-to-part display.
DEMAND_PATHS = """
    MATCH (leaf:Part) WHERE leaf.id IN $pools
    MATCH route=(leaf)<-[:REQUIRES*0..]-(p:Part)
    MATCH (o:CustomerOrder)-[:HAS_LINE]->(l:OrderLine)-[:ORDERS]->(p)
    RETURN o.id AS order_id, l.line_id AS line_id, p.id AS product_id, p.name AS product_name,
           l.qty AS qty, l.need_date AS need_date, l.source AS source, leaf.id AS part_id,
           [n IN nodes(route) | n.id] AS parts,
           [e IN relationships(route) | e.qty] AS quantities,
           [e IN relationships(route) | e.source] AS sources
    ORDER BY need_date, order_id, line_id, part_id
"""


class Graph:
    def __init__(self, path):
        self.path = Path(path)
        if not self.path.is_file():
            raise FileNotFoundError(self.path)
        self.conn = relate.connect(str(self.path))

    def close(self):
        self.conn.close()

    def catalog(self):
        return {"receipts": self.conn.execute(RECEIPTS).fetchall()}

    def scenarios(self):
        return self.conn.execute(SCENARIOS).fetchall()

    def planning_inputs(self, receipt_id):
        receipts = self.catalog()["receipts"]
        selected = next((r for r in receipts if r["id"] == receipt_id), None)
        if selected is None:
            raise ValueError(f"Unknown receipt: {receipt_id}")
        primary = selected["part_id"]
        approvals = self.conn.execute("""
            MATCH (a:Part)-[:HAS_APPROVAL]->(v:Approval)-[:ORIGINAL]->(:Part {id:$primary}),
                  (v)-[:ALTERNATE]->(s:Part)
            RETURN a.id AS assembly, v.source AS source, s.id AS part
        """, {"primary": primary}).fetchall()
        alternate = approvals[0]["part"] if approvals else None
        eligible_assemblies = {v["assembly"]: v["source"] for v in approvals}
        pools = [primary] + ([alternate] if alternate is not None else [])
        names = self.conn.execute("MATCH (p:Part) RETURN p.id AS id, p.name AS name").fetchall()
        stock = self.conn.execute("""
            MATCH (b:Stock)-[:BALANCE_FOR]->(p:Part) WHERE p.id IN $pools
            RETURN p.id AS id, b.qty AS qty, b.source AS source
        """, {"pools": pools}).fetchall()
        lines = {}
        for record in self.conn.execute(DEMAND_PATHS, {"pools": pools}).fetchall():
            row = dict(record)
            parts, quantities = list(reversed(row.pop("parts"))), row.pop("quantities")
            sources, leaf = list(reversed(row.pop("sources"))), row.pop("part_id")
            approval = eligible_assemblies.get(parts[-2]) if len(parts) >= 2 and leaf == primary else None
            line = lines.setdefault((row["order_id"], row["line_id"]), {**row, "paths": []})
            line["paths"].append({"part_id": leaf, "parts": parts, "qty_per": prod(quantities),
                                  "sources": sources, "eligible": approval is not None,
                                  "approval_source": approval})
        for line in lines.values():
            line["paths"].sort(key=lambda path: path["parts"])
        return {"receipt_id": receipt_id, "primary": primary, "substitute": alternate,
                "parts": {row["id"]: row["name"] for row in names},
                "stock": {row["id"]: {"qty": row["qty"], "source": row["source"]} for row in stock},
                "receipts": [r for r in receipts if r["part_id"] in pools],
                "lines": list(lines.values())}

    def _subgraph(self, receipt_id, demand_cypher, demand_params, empty_error=None):
        receipt = self.conn.execute(
            "MATCH (r:Receipt {id:$id})-[:DELIVERS]->(p:Part) RETURN p.id AS part",
            {"id": receipt_id}).fetchall()
        if not receipt:
            raise ValueError(f"Unknown receipt: {receipt_id}")
        primary = receipt[0]["part"]
        alternates = [row["part"] for row in self.conn.execute("""
            MATCH (:Part {id:$primary})<-[:ORIGINAL]-(:Approval)-[:ALTERNATE]->(s:Part)
            RETURN DISTINCT s.id AS part
        """, {"primary": primary}).fetchall()]
        nodes, relationships = {}, {}

        def add(result):
            found = result.graph()
            for node in found.nodes:
                nodes[node.id] = node
            for rel in found.relationships:
                relationships[rel.id] = rel

        add(self.conn.execute(demand_cypher, {**demand_params, "pools": [primary] + alternates}))
        if not nodes:
            if empty_error is not None:
                raise ValueError(empty_error)
            add(self.conn.execute("""
                MATCH supply=(:Supplier)-[:SENDS]->(:Receipt {id:$id})-[:DELIVERS]->(p:Part)
                OPTIONAL MATCH stock=(p)<-[:BALANCE_FOR]-(:Stock)
                RETURN supply, stock
            """, {"id": receipt_id}))
        else:
            parts = [n.properties["id"] for n in nodes.values() if "Part" in n.labels]
            add(self.conn.execute("""
                MATCH approval=(a:Part)-[:HAS_APPROVAL]->(v:Approval)-[:ORIGINAL]->(:Part {id:$primary})
                WHERE a.id IN $parts
                MATCH alternate=(v)-[:ALTERNATE]->(:Part)
                RETURN approval, alternate
            """, {"primary": primary, "parts": parts}))
            pools = [n.properties["id"] for n in nodes.values()
                     if "Part" in n.labels and n.properties["id"] in [primary] + alternates]
            add(self.conn.execute("""
                MATCH (p:Part) WHERE p.id IN $pools
                OPTIONAL MATCH stock=(p)<-[:BALANCE_FOR]-(:Stock)
                OPTIONAL MATCH supply=(p)<-[:DELIVERS]-(:Receipt)<-[:SENDS]-(:Supplier)
                RETURN stock, supply
            """, {"pools": pools}))

        def caption(node):
            label, props = node.labels[0], node.properties
            if label == "CustomerOrder":
                return f"Order {props['id']}"
            if label == "OrderLine":
                return f"Line {props['line_id']} · {props['qty']} ea"
            if label == "Stock":
                return f"{props['qty']} on hand"
            if label == "Approval":
                return props["source"]
            return str(props.get("name") or props.get("id"))

        return {
            "primary": primary, "alternates": alternates,
            "cypher": demand_cypher.strip(),
            "nodes": [{"id": str(n.id), "label": n.labels[0], "caption": caption(n),
                       "properties": dict(n.properties)} for n in nodes.values()],
            "relationships": [{"id": str(r.id), "type": r.type, "source": str(r.start_node),
                               "target": str(r.end_node), "properties": dict(r.properties)}
                              for r in relationships.values()],
        }

    def order_graph(self, receipt_id, order_id):
        """Return the subgraph that explains one order's demand for a receipt's part.

        The result is Relate's own result graph (``Cursor.graph()``) for the order's
        paths to the scarce part, the approvals on those paths, and the stock,
        receipts and suppliers of every part that appears.
        """
        demand_cypher = """
MATCH (o:CustomerOrder {id:$order})-[h:HAS_LINE]->(l:OrderLine)-[d:ORDERS]->(p:Part)
MATCH route=(p)-[:REQUIRES*0..]->(leaf:Part) WHERE leaf.id IN $pools
RETURN o, h, l, d, route
"""
        return self._subgraph(
            receipt_id, demand_cypher, {"order": order_id},
            empty_error=f"Order {order_id} does not use the part on receipt {receipt_id}.",
        )

    def impact_graph(self, receipt_id):
        """Return the subgraph of all orders competing for a receipt's primary and alternate pools."""
        demand_cypher = """
MATCH (o:CustomerOrder)-[h:HAS_LINE]->(l:OrderLine)-[d:ORDERS]->(p:Part)
MATCH route=(p)-[:REQUIRES*0..]->(leaf:Part) WHERE leaf.id IN $pools
RETURN o, h, l, d, route
"""
        return self._subgraph(receipt_id, demand_cypher, {})

    def save_scenario(self, receipt_id, eta, use_substitute, note=""):
        check_date(eta)
        if not isinstance(use_substitute, bool):
            raise ValueError("use_substitute must be a boolean")
        if note is None:
            note = ""
        if not isinstance(note, str) or len(note.strip()) > 120:
            raise ValueError("Scenario notes must be 120 characters or fewer.")
        clean_note = note.strip()
        scenario_id = uuid4().hex
        result = self.conn.execute("""
            MATCH (s:Snapshot {id:'planning-v1'}), (r:Receipt {id:$receipt_id})
            CREATE (s)-[:HAS_SCENARIO]->(v:Scenario {id:$id, eta:$eta,
                use_substitute:$use_substitute, note:$note, created_at:$created_at})-[:CHANGES]->(r)
            RETURN v.id AS id
        """, {"id": scenario_id, "receipt_id": receipt_id, "eta": eta, "use_substitute": use_substitute,
              "note": clean_note, "created_at": datetime.now(timezone.utc).isoformat()}).fetchall()
        if not result:
            raise ValueError(f"Unknown receipt or snapshot: {receipt_id}")
        return scenario_id

    def delete_scenario(self, scenario_id):
        if not isinstance(scenario_id, str) or not scenario_id.strip():
            raise ValueError("Choose a saved scenario to delete.")
        found = self.conn.execute(
            "MATCH (s:Scenario {id:$id}) RETURN s.id AS id", {"id": scenario_id}
        ).fetchall()
        if not found:
            raise KeyError(scenario_id)
        self.conn.execute("MATCH (s:Scenario {id:$id}) DETACH DELETE s", {"id": scenario_id})
        return scenario_id


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    import_snapshot(args.input, args.output)
    print(f"Imported planning snapshot into {args.output}")
