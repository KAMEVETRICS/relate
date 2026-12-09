# Supply Manager — supplier delay and order recovery

Design draft, November 21, 2026

A buyer at a small manufacturer gets a revised arrival date for a purchased part. Before calling customers or expediting stock, they need to know which orders will be short of material on their required dates and which orders an approved replacement can cover.

## First workflow

Open a local planner with a saved Relate graph. Select an incoming receipt, change its expected date, and compare the original order list with the revised one. Each affected order shows its material need date, required quantity, quantity available after earlier orders, and remaining shortage. Expanding the order shows the assembly paths and stock records behind those numbers. The buyer can try available approved replacements and save the scenario for another planner to inspect.

We considered a Flusso content review tool, a checker linking promotions to inventory, and a standalone supply manager. The selected direction is the supply manager. Its first decision is which orders a buyer can recover from a shortage. The result measures material availability. Production scheduling and carrier transit would require additional inputs.

## How Relate earns its place

- Store products, assemblies, purchased parts, orders, suppliers, receipts, stock, and substitution approvals in a single `.rl` file. Preserve the source row identifier on each imported record.
- Connect an order line to its product. Connect each parent to its components with a quantity per parent. A substitute approval records the assembly, required part, replacement part, and permitted ratio. Start with one-for-one approvals.
- Use Cypher to walk from the delayed part back through assemblies and products to candidate order lines. Return the paths. For each line, multiply quantities along each path and add demand across distinct paths, including branches that use the same part. List each customer order once.
- Allocate the shared stock in application code by material need date, then order ID and line ID. Use unreserved on-hand stock and receipts arriving on or before the need date. Consume primary stock first, then eligible substitute stock if enabled. Reserve available units even when a line is partially covered. Compute allocations over **all** demand for the shared primary and substitute pools, including orders for the substitute itself.
- Save the revised receipt date and substitution choice as a scenario linked to the original snapshot. Reopening the file and replaying a scenario should reproduce its order list, quantities and paths. Comparisons are local planning actions.

For the first release, coverage means coverage of the selected part and its one approved replacement in the scenario. Import outstanding build quantities already adjusted for completed bikes and subassemblies. Within each order line, allocate scarce primary stock first to assembly branches that require the original part, then to branches that permit the replacement. Compare the substitution run with the delay-only run and include any order newly short because the replacement stock went to another order. Show the consuming order, part and quantity so the buyer can see the tradeoff.

## Demonstration with a known answer

Use two Mountain-500 Black bicycle variants from Microsoft's fictional AdventureWorks manufacturing dataset. Products 992 and 993 each use one LL Bottom Bracket (994), and the bracket uses ten BB Ball Bearings (3). Preserve those BOM relationships. Model a single warehouse with zero completed bikes or brackets on hand and sufficient quantities of every other component. The orders, balances, supplier delay, and replacement approval below are simulated. [AdventureWorks source tables](https://github.com/microsoft/sql-server-samples/tree/master/samples/databases/adventure-works/oltp-install-script) · [Sample license](https://github.com/microsoft/sql-server-samples/blob/master/license.txt)

| Order | Material need date | Demand | Bearings required |
| --- | --- | --- | ---: |
| 101 | Dec 2 | 4 size-48 bikes | 40 |
| 102 | Dec 3 | 3 size-52 bikes | 30 |
| 103 | Dec 4 | 2 size-48 bikes | 20 |

Forty bearings are free now and fifty are expected December 1. All three orders have material coverage. Move the receipt to December 7. Order 101 consumes the forty available bearings, order 102 is short thirty, and order 103 is short twenty. Enable thirty units of an approved replacement. Order 102 recovers and order 103 still needs twenty. Reopen the scenario and verify those same quantities. A second fixture should exercise a component used along two distinct branches and an alternate that is approved for only one assembly.

## First build and data

The proposed implementation is a local Python app with embedded Relate and one browser screen. Ship a populated graph, its input tables and a repeatable import command. The initial inputs cover assembly quantities, outstanding order lines, material need dates, unreserved stock, dated incoming receipts, and assembly-specific approved substitutes. Use a single planning snapshot, warehouse, unit of measure per part, and effective bill of materials per product. Reject cycles, missing referenced items, or ambiguous units on import. Distinguish an explicit zero stock balance from a missing balance that needs buyer review.

The fixture above establishes expected results. For a real-world evaluation, replay a dated shortage using records from the same business if available. With a public engineering parts list, label demonstration orders, stock, dates and approvals as simulated. The builder can choose screen layout and CSV column names. Relevant workflow references include [multi-level bills of materials](https://docs.frappe.io/erpnext/managing-multi-level-bom) and [approved alternative items](https://docs.frappe.io/erpnext/item-alternative).
