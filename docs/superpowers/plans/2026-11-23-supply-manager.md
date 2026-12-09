# Supply Manager implementation plan

Build the local receipt-delay workflow in the [approved design](../specs/2026-11-21-supply-manager-design.md). The application uses the Python Relate client, one persistent graph, a deterministic allocator, and a browser interface on loopback.

- [x] Import the fixture tables into `data/demo.rl` using `graph_store.py`. Validate references, cycles, quantities and approval scope. Verify that Cypher returns the branches and required component quantities.
- [x] Implement `planner.compare(inputs, receipt_id, eta, use_substitute)`. Test the baseline, the December 7 delay, and the thirty-unit substitute. Test repeated parts in distinct branches, partial coverage, displaced demand, and missing stock.
- [x] Expose catalog, comparison and scenario saving in `app.py`; connect them to the scenario controls and order evidence in `static/`. Keep the graph connection on a single owner thread.
- [x] Run the demo through HTTP, save and reopen a scenario, and compare the results after a restart. Verify the browser workflow and document reproducible startup and import commands.
