# Supply Manager

When a supplier moves a delivery date, see which customer orders go short and whether an approved substitute part can save them.

## Use case

A buyer at a small manufacturer gets a revised arrival date for a purchased part. Before calling customers or expediting, they need to know which orders will lack material on their need dates, by how much, and which orders an approved replacement part can cover without starving another order.

The answer depends on relationships, not on a single table:

- a **customer order** has **order lines**, each ordering a **product**
- a product **requires** assemblies, which require components, with a quantity at each step
- a **supplier** sends a **receipt** that delivers a part on a date
- **stock** records the opening balance of a part
- an **approval** lets one assembly use a replacement part instead of the original

A late bearing is three hops away from the bicycle a customer ordered. Supply Manager follows those hops, multiplies the quantities along each path, and allocates the shared stock in need-date order. Every number on screen can be expanded into the assembly path and source records behind it.

## How it uses Relate

- **Mode:** single file (`.rl`), opened in process through the `relate-db` Python package.
- **Why this mode:** the whole planning snapshot and every saved scenario live in one file that ships in this repository. Judges can open it, query it, and replay saved decisions without running a server. The app works on a copy, so the shipped file stays clean.
- **What the graph models:** `Part`, `CustomerOrder`, `OrderLine`, `Supplier`, `Receipt`, `Stock`, `Approval`, `Snapshot` and `Scenario` nodes, joined by `REQUIRES {qty}`, `HAS_LINE`, `ORDERS`, `SENDS`, `DELIVERS`, `BALANCE_FOR`, `HAS_APPROVAL`, `ORIGINAL`, `ALTERNATE`, `HAS_SCENARIO` and `CHANGES`.

The key query is a variable-length traversal from the scarce part back up the bill of materials to every order line that needs it, including direct sales of the part itself:

```cypher
MATCH (leaf:Part) WHERE leaf.id IN $pools
MATCH route=(leaf)<-[:REQUIRES*0..]-(p:Part)
MATCH (o:CustomerOrder)-[:HAS_LINE]->(l:OrderLine)-[:ORDERS]->(p)
RETURN o.id AS order_id, l.qty AS qty, l.need_date AS need_date,
       [n IN nodes(route) | n.id] AS parts,
       [e IN relationships(route) | e.qty] AS quantities
```

Python then allocates stock across those paths ([planner.py](planner.py)). The evidence graph is drawn from Relate's own result graph: `Graph.order_graph` and `Graph.impact_graph` in [graph_store.py](graph_store.py) run path queries for a single order or all competing orders, their approvals, and their parts' stock and supply, collecting nodes and relationships with `cursor.graph()`. The browser renders them interactively (click or hover any node or edge to inspect its stored properties, toggle between a single order and all competing orders, and expand the live Cypher query). Saving a scenario writes a `Scenario` node (with optional buyer notes) linked to its `Receipt` and `Snapshot`, so decisions survive restarts and can be replayed or removed from the graph.

## Setup and run

Prerequisites: Python 3.10 or later with `venv`, on macOS or Linux (amd64 or arm64). On Windows, use WSL (see below).

```sh
git clone https://github.com/KAMEVETRICS/relate.git
cd relate
./setup.sh
```

`setup.sh` creates `.venv` and installs the requirements on first run (and updates them if `requirements.txt` changes), then starts the app; later runs start it straight away. Pass `--reset` (`./setup.sh --reset`) to refresh `instance/supply.rl` from `data/demo.rl`. Open http://127.0.0.1:8765 and stop the server with Ctrl+C. To do the same steps by hand:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python app.py
```

**Windows:** run inside WSL (`wsl ./setup.sh`). Windows Application Control can block the Relate native library in a native Windows virtual environment.

### First result (about one minute)

You can click the **Try a sample** presets at the top of the screen, or step through manually:

1. Receipt **PO-7001** is selected. At its original December 1 arrival, all three orders are covered.
2. Change **Modeled arrival** to December 7. Order 102 is short 30 bearings and order 103 is short 20.
3. Select order 102. **Order evidence** draws the Relate subgraph behind it: order → line → bike → bottom bracket → bearing, the approval that allows the alternate bearing, and each part's stock, receipt and supplier. Click or hover any node or edge to inspect its stored properties, or expand **Relate Cypher query**.
4. Turn on **Use approved substitute**. The approval and alternate path light up in the graph, order 102 recovers, and order 103 still needs 20.
5. Add an optional note, click **Save scenario**, restart the app, and reopen (or delete) it from **Saved scenarios**. The same numbers come back from the graph.

### Second sample: when a substitute has a cost

Select receipt **PO-7002** (bike chains from Rivet Chainworks, due December 2) and move it to December 10. Then turn on the substitute.

| Order | Product | Delayed | With substitute | Why |
| --- | --- | ---: | ---: | --- |
| 201 | Commuter Road Bike | 0 short | Covered | Served from stock before the delay matters. |
| 202 | Touring Bike | 4 short | **Short** 4 | The heavy-duty chain is approved for the road drivetrain only, so the touring drivetrain can't use it. |
| 203 | Tandem Bike | 8 short | **Improved** to 4 | It has both drivetrains. Only the road branch may use the substitute. |
| 204 | Heavy-Duty Bike Chain | 0 short | **Displaced**, 2 short | A service order for the heavy-duty chain itself. Order 203 used 2 of the units it was counting on. |
| 205 | Commuter Road Bike | 10 short | Short 10 | No substitute stock is left. |

Select order 203 to see both branches in the graph, with the approval on only one of them — or switch the graph to **All competing orders** to see all five orders converging on `Bike Chain` and `Heavy-Duty Bike Chain` simultaneously. The order table and graph show the trade-off a buyer has to weigh: the substitute helps the tandem but takes chains promised to a service customer.

### Optional: purchasing agent

The **Purchasing agent** panel takes a plain-language delay ("Northline moved PO-7001 to December 7") and picks the receipt, date and substitution choice for you. It needs the [Codex CLI](https://github.com/openai/codex) installed and signed in on the machine running the server. Everything else in the app works without it.

The agent makes up to two model calls. It only chooses among read-only planner tools; all calculations run locally against Relate, and its choices are validated before use. Model inputs are your question, the receipt list, and for the chosen receipt the order IDs, need dates, shortages and approval references.

### Run the tests

```sh
.venv/bin/python -m unittest discover -s tests -v
```

## Where the data lives

- **`data/demo.rl`**: the shipped graph. Open it read-only to inspect it.
- **`instance/supply.rl`**: the working copy, created from `data/demo.rl` on first launch. Saved scenarios are written here. It is not committed.
- **`data/input/`**: the six CSV tables the graph was built from.

Inspect the shipped graph from Python:

```sh
.venv/bin/python -c "import relate; c = relate.connect('data/demo.rl'); print(c.execute('MATCH (n) RETURN labels(n)[0] AS label, count(*) AS n ORDER BY label').fetchall())"
```

Or with the [Relate CLI](https://relatedb.ai/docs/get-started/install):

```sh
relate --database data/demo.rl --read-only "MATCH path=(:Part {id:'3'})<-[:REQUIRES*]-(:Part)<-[:ORDERS]-(:OrderLine)<-[:HAS_LINE]-(o:CustomerOrder) RETURN o.id, [n IN nodes(path) | n.id]"
```

To explore it from an MCP-capable agent, serve it read-only:

```sh
relate serve --mcp stdio --database data/demo.rl --read-only
```

### Import your own snapshot

Use the six CSV headers in `data/input/`. Use outstanding build quantities, already adjusted for completed goods and subassemblies.

```sh
.venv/bin/python graph_store.py --input data/input --output instance/rebuilt.rl
.venv/bin/python app.py --db instance/rebuilt.rl --port 8766
```

The importer requires a new output path. It rejects duplicate records, inconsistent units, unknown part IDs, invalid approvals and BOM cycles before writing the graph.

### Limits

Coverage is calculated for the selected part and its one approved replacement, in one warehouse. Production scheduling and carrier transit are out of scope. Orders whose stock record is missing are flagged for review instead of being given a number.

## Data

In the bearing sample, the bicycle, bottom bracket and bearing names and their component relationships come from Microsoft's AdventureWorks sample (MIT license). Its orders, inventory, supplier, receipt dates and substitution approval are simulated. The chain sample is fully simulated. See [data/NOTICE.md](data/NOTICE.md).

## Tools used

- **Relate** (`relate-db` 1.2.0): embedded single-file store, Cypher variable-length traversal and path queries, result graphs (`cursor.graph()`) for the evidence view, parameterized queries, transactions for the import.
- **Python standard library**: HTTP server, CSV parsing, tests. No other runtime dependencies.
- **Codex CLI** (optional, at runtime): model calls for the purchasing agent.
- **AI-assisted development:** Claude Code was used to help design, write, test and review this project.

## License

[MIT](LICENSE)
