"use strict";

const el = id => document.getElementById(id);
const state = {
  catalog: {receipts: [], scenarios: [], agent_available: false},
  plan: null, version: 0, savedKey: "", selected: null,
  affectedOnly: false, saving: false, graphScope: "order", inspectedKey: null,
};
const labels = {covered: "Covered", short: "Short", recovered: "Recovered", improved: "Improved", displaced: "Displaced", review: "Needs review"};
const dates = new Intl.DateTimeFormat("en-US", {month:"short", day:"numeric", year:"numeric", timeZone:"UTC"});
const number = value => value == null ? "Unknown" : new Intl.NumberFormat("en-US").format(value);
const dateValue = date => Date.parse(date + "T00:00:00.000Z");
const niceDate = date => Number.isFinite(dateValue(date)) ? dates.format(dateValue(date)) : "Unknown";

function node(tag, cls, content) {
  const item = document.createElement(tag);
  if (cls) item.className = cls;
  if (content != null) item.textContent = content;
  return item;
}
function replace(id, ...items) { el(id).replaceChildren(...items); }
function announce(message = "", error = false) {
  el("notice").className = error ? "error" : "";
  el("notice").textContent = message;
}
async function api(url, body, method) {
  const reqMethod = method || (body === undefined ? "GET" : "POST");
  const options = {method: reqMethod, cache: "no-store"};
  if (body !== undefined) {
    options.headers = {"Content-Type": "application/json"};
    options.body = JSON.stringify(body);
  }
  const response = await fetch(url, options);
  let data = null;
  try { data = await response.json(); } catch {}
  if (!response.ok) throw new Error(data?.error || "The request could not be completed.");
  if (data == null) throw new Error("The planner returned an unreadable response.");
  return data;
}
function controls() {
  return {
    receipt_id: el("receipt").value,
    eta: el("eta").value,
    use_substitute: el("substitute").checked,
    note: el("scenarioNote").value.trim(),
  };
}
function planPayload() {
  const c = controls();
  return {receipt_id: c.receipt_id, eta: c.eta, use_substitute: c.use_substitute};
}
function activeReceipt() {
  return state.catalog.receipts.find(item => String(item.id) === el("receipt").value);
}
function scenarioKey() { return JSON.stringify(controls()); }
function saveState() {
  const saved = state.savedKey === scenarioKey();
  el("save").disabled = !state.plan || saved || state.saving;
  el("save").textContent = state.saving ? "Saving…" : saved ? "Scenario saved" : "Save scenario";
}
function updateDateLabel() {
  const start = activeReceipt()?.eta;
  const days = Math.round((dateValue(el("eta").value) - dateValue(start)) / 86400000);
  el("dateDiff").textContent = !Number.isFinite(days) ? "" : days === 0 ? "Original arrival date" :
    Math.abs(days) + (Math.abs(days) === 1 ? " day " : " days ") + (days > 0 ? "later" : "earlier");
  el("resetDate").hidden = days === 0 || !Number.isFinite(days);
}
function renderFacts() {
  const r = activeReceipt();
  if (!r) return;
  const facts = [["Part",r.part_name], ["Supplier",r.supplier], ["Incoming units",number(r.qty)], ["Original arrival",niceDate(r.eta)]];
  replace("receiptFacts", ...facts.map(([label,value]) => {
    const pair = node("div"); pair.append(node("dt","",label), node("dd","",value)); return pair;
  }));
  updateDateLabel();
}
function updateFilter() {
  el("allOrders").setAttribute("aria-pressed", String(!state.affectedOnly));
  el("affectedOrders").setAttribute("aria-pressed", String(state.affectedOnly));
}
function renderOverview(p) {
  const s = p.summary;
  replace("metrics", ...[["Orders reviewed",s.orders],[s.unknown_orders ? "Confirmed short orders" : "Orders short",s.short_orders],[s.unknown_orders ? "Known units short" : "Units short",s.short_qty]].map(([label,count], i) => {
    const metric = node("dl", "metric" + (i && count > 0 ? " warning" : ""));
    metric.append(node("dt","",label), node("dd","",number(count))); return metric;
  }));
  const series = [["Original plan","baseline_shortage"],["Modeled arrival","delay_shortage"]];
  if (p.use_substitute) series.push(["With substitute","shortage"]);
  let anyUnknown = false;
  const rows = series.map(([label,key]) => {
    const counts = {covered:0,short:0,review:0};
    p.orders.forEach(order => counts[order[key] == null ? "review" : order[key] > 0 ? "short" : "covered"]++);
    anyUnknown ||= counts.review > 0;
    const row = node("div","chart-row");
    const bar = node("div","bar");
    const description = label + ": " + counts.covered + " covered, " + counts.short + " short, " + counts.review + " need review";
    bar.setAttribute("role","img"); bar.setAttribute("aria-label",description);bar.title = description;
    for (const [kind,count] of Object.entries(counts)) {
      if (count === 0) continue;
      const segment = node("span","bar-" + kind);
      segment.style.flexGrow = count; segment.style.flexBasis = "0";
      bar.append(segment);
    }
    row.append(node("span","",label),bar,node("span","chart-value",counts.covered + "/" + p.orders.length + " covered"));
    return row;
  });
  replace("coverageChart", ...rows);
  el("reviewKey").hidden = !anyUnknown;
  el("coverageKey").hidden = false;
}

function setSelected(id, reveal) {
  state.selected = id; renderOrders();
  if (reveal) {
    el("evidenceTitle").tabIndex = -1;
    el("evidenceTitle").focus({preventScroll:true});
    el("evidence").scrollIntoView({block:"nearest"});
  }
}
function renderOrders() {
  const p = state.plan;
  if (!p) return;
  updateFilter();
  const orders = p.orders.filter(order => !state.affectedOnly || order.affected || order.status === "review" || order.status === "displaced");
  if (!orders.some(o => o.order_id === state.selected)) {
    state.selected = (orders.find(o => o.status !== "covered") || orders[0])?.order_id;
  }
  if (!orders.length) {
    replace("orderTable", node("p","placeholder",state.affectedOnly ? "No orders affected by this scenario." : "No orders use these parts."));
    el("evidence").hidden = true;
    return;
  }
  const table = node("table"), head = node("thead"), headings = node("tr"), body = node("tbody");
  table.setAttribute("aria-label","Order shortages by scenario");
  const columns = [["Order",""],["Need by",""],["Required","numeric"],["Original short","numeric"],["Modeled short","numeric"]];
  if (p.use_substitute) columns.push(["After substitute","numeric"]);
  columns.push(["Status",""]);
  for (const [title,cls] of columns) {
    const th = node("th",cls,title); th.scope = "col"; headings.append(th);
  }
  head.append(headings);
  for (const order of orders) {
    const current = order.order_id === state.selected;
    const row = node("tr",current ? "selected" : "");
    const button = node("button","order-button",String(order.order_id));
    button.type = "button";button.setAttribute("aria-label","Show evidence for order " + order.order_id);
    button.setAttribute("aria-controls","evidence");if (current) button.setAttribute("aria-current","true");
    button.addEventListener("click",() => setSelected(order.order_id,true));
    const item = node("td"); item.append(button,node("small","",order.products.join(", ")));
    row.append(item,node("td","date-cell",niceDate(order.need_date)),node("td","numeric",number(order.required)));
    const values = [order.baseline_shortage, order.delay_shortage];
    if (p.use_substitute) values.push(order.shortage);
    for (const qty of values) row.append(node("td","numeric" + (qty > 0 ? " risk-text" : ""),number(qty)));
    const status = node("td");status.append(node("span","status " + order.status,labels[order.status] || order.status));row.append(status);
    body.append(row);
  }
  table.append(head, body); replace("orderTable",table);
  renderEvidence(orders.find(o => o.order_id === state.selected));
}
function stockFact(label,value) {
  const pair = node("span");pair.append(label + " ",node("strong","",number(value)));return pair;
}
const graphCache = new Map();
const EDGE_LABELS = {HAS_LINE: "line", ORDERS: "orders", HAS_APPROVAL: "approval", ORIGINAL: "original",
  ALTERNATE: "alternate", BALANCE_FOR: "balance", DELIVERS: "delivers", SENDS: "sends"};
const SVG = "http://www.w3.org/2000/svg";
function svg(tag, attrs = {}, text) {
  const item = document.createElementNS(SVG, tag);
  for (const [key, value] of Object.entries(attrs)) item.setAttribute(key, value);
  if (text != null) item.textContent = text;
  return item;
}
function describe(heading, properties) {
  return heading + Object.entries(properties).map(([key, value]) => "\n" + key + ": " + value).join("");
}
function layoutGraph(g) {
  const nodes = new Map(g.nodes.map(n => [n.id, {...n, col: null}]));
  const pools = new Set([g.primary, ...g.alternates]);
  const isPool = n => n.label === "Part" && pools.has(n.properties.id);
  const depth = new Map();
  const ordered = g.relationships.filter(r => r.type === "ORDERS").map(r => r.target);
  ordered.forEach(id => depth.set(id, 0));
  for (let changed = true, guard = 0; changed && guard < nodes.size; guard++) {
    changed = false;
    for (const r of g.relationships) {
      if (r.type === "REQUIRES" && depth.has(r.source) && (depth.get(r.target) ?? -1) < depth.get(r.source) + 1) {
        depth.set(r.target, depth.get(r.source) + 1); changed = true;
      }
    }
  }
  let lastAssembly = 1;
  for (const n of nodes.values()) {
    if (n.label === "CustomerOrder") n.col = 0;
    else if (n.label === "OrderLine") n.col = 1;
    else if (n.label === "Part" && !isPool(n)) { n.col = 2 + (depth.get(n.id) ?? 0); lastAssembly = Math.max(lastAssembly, n.col); }
  }
  const approvals = [...nodes.values()].some(n => n.label === "Approval");
  const poolCol = lastAssembly + 1 + (approvals ? 1 : 0);
  for (const n of nodes.values()) {
    if (n.label === "Approval") n.col = lastAssembly + 1;
    else if (isPool(n)) n.col = poolCol;
    else if (n.label === "Stock" || n.label === "Receipt") n.col = poolCol + 1;
    else if (n.label === "Supplier") n.col = poolCol + 2;
    else if (n.col == null) n.col = poolCol + 3;
  }
  const columns = [];
  for (const n of nodes.values()) (columns[n.col] ||= []).push(n);
  const neighbours = id => g.relationships.flatMap(r => r.source === id ? [r.target] : r.target === id ? [r.source] : []);
  columns.forEach((column = [], col) => {
    const score = n => {
      const placed = neighbours(n.id).map(id => nodes.get(id)).filter(m => m.col < col && m.row != null);
      const primaryFirst = isPool(n) && n.properties.id === g.primary ? -0.5 : 0;
      return (placed.length ? placed.reduce((sum, m) => sum + m.row, 0) / placed.length : 0) + primaryFirst;
    };
    column.sort((a, b) => score(a) - score(b) || a.caption.localeCompare(b.caption)).forEach((n, row) => { n.row = row; });
  });
  return {nodes, columns: columns.length, rows: Math.max(1, ...columns.map(c => c?.length || 0)), pools};
}
function drawGraph(g, plan) {
  const {nodes, columns, rows} = layoutGraph(g);
  const W = 138, H = 46, X = 198, Y = 66, PAD = 12;
  const width = PAD * 2 + (columns - 1) * X + W, height = PAD * 2 + (rows - 1) * Y + H;
  const pos = n => ({x: PAD + n.col * X, y: PAD + n.row * Y});
  const orderStatuses = new Map((plan?.orders || []).map(o => [String(o.order_id), o.status]));
  const hasApproval = g.nodes.some(n => n.label === "Approval");
  const subClass = hasApproval ? (plan?.use_substitute ? " sub-active" : " sub-inactive") : "";
  // Shrink to the panel by up to 20 percent, then scroll, so labels stay legible.
  const root = svg("svg", {
    viewBox: `0 0 ${width} ${height}`,
    class: "relate-svg" + subClass,
    style: `width:100%;height:auto;max-width:${width}px;min-width:${Math.round(width * 0.8)}px`,
    role: "img",
    "aria-label": `Graph with ${g.nodes.length} nodes and ${g.relationships.length} relationships`,
  });
  const defs = svg("defs"), marker = svg("marker", {id: "arrow", viewBox: "0 0 10 10", refX: 9, refY: 5, markerWidth: 7, markerHeight: 7, orient: "auto-start-reverse"});
  marker.append(svg("path", {d: "M0 0L10 5L0 10z", class: "graph-arrow"})); defs.append(marker); root.append(defs);
  const selectItem = (elGroup, key, kind, title, props, orderId) => {
    root.querySelectorAll(".is-selected").forEach(item => item.classList.remove("is-selected"));
    elGroup.classList.add("is-selected");
    state.inspectedKey = key;
    renderInspector(kind, title, props, orderId);
  };
  const wireInspect = (elGroup, key, kind, title, props, orderId = null) => {
    elGroup.setAttribute("tabindex", "0");
    elGroup.setAttribute("role", "button");
    elGroup.setAttribute("aria-label", `${kind} ${title}`);
    const activate = () => selectItem(elGroup, key, kind, title, props, orderId);
    elGroup.addEventListener("click", activate);
    elGroup.addEventListener("keydown", event => {
      if (event.key === "Enter" || event.key === " ") { event.preventDefault(); activate(); }
    });
    if (state.inspectedKey === key) selectItem(elGroup, key, kind, title, props, orderId);
  };
  for (const r of g.relationships) {
    const a = nodes.get(r.source), b = nodes.get(r.target);
    if (!a || !b) continue;
    const pa = pos(a), pb = pos(b), forward = a.col <= b.col;
    const x1 = forward ? pa.x + W : pa.x, x2 = forward ? pb.x : pb.x + W;
    const y1 = pa.y + H / 2, y2 = pb.y + H / 2, bend = Math.max(30, Math.abs(x2 - x1) / 2) * (forward ? 1 : -1);
    const edge = svg("g", {class: "graph-edge edge-" + r.type});
    edge.append(svg("title", {}, describe(r.type, r.properties)));
    const d = `M${x1} ${y1}C${x1 + bend} ${y1} ${x2 - bend} ${y2} ${x2} ${y2}`;
    edge.append(svg("path", {d, class: "edge-hit"}));
    edge.append(svg("path", {d, class: "edge-line", "marker-end": "url(#arrow)"}));
    const label = r.type === "REQUIRES" ? "×" + r.properties.qty : EDGE_LABELS[r.type] || r.type.toLowerCase();
    edge.append(svg("text", {x: (x1 + x2) / 2, y: (y1 + y2) / 2 - 5, "text-anchor": "middle"}, label));
    wireInspect(edge, "rel:" + r.id, "RELATIONSHIP", `${a.caption} —[:${r.type}]→ ${b.caption}`, r.properties);
    root.append(edge);
  }
  for (const n of nodes.values()) {
    const {x, y} = pos(n);
    const role = n.label === "Part" && n.properties.id === g.primary ? " graph-primary" : n.label === "Part" && g.alternates.includes(n.properties.id) ? " graph-alternate" : "";
    const orderId = n.label === "CustomerOrder" ? String(n.properties.id) : null;
    const orderStatus = orderId ? orderStatuses.get(orderId) : null;
    const statusCls = orderStatus ? " order-status-" + orderStatus : "";
    const focusCls = orderId && orderId === String(state.selected) ? " order-focused" : "";
    const item = svg("g", {class: "graph-node node-" + n.label + role + statusCls + focusCls, transform: `translate(${x} ${y})`});
    item.append(svg("title", {}, describe(n.label, n.properties)));
    item.append(svg("rect", {width: W, height: H, rx: 5}));
    const kindText = n.label === "CustomerOrder"
      ? (orderStatus ? `ORDER · ${(labels[orderStatus] || orderStatus).toUpperCase()}` : "ORDER")
      : n.label.toUpperCase();
    item.append(svg("text", {x: 10, y: 16, class: "graph-kind"}, kindText));
    // An approval's record name ends in its reference (e.g. EC-24); the full name is in the tooltip.
    const caption = n.label === "Approval" ? n.caption.split(/\s+/).pop() : n.caption;
    item.append(svg("text", {x: 10, y: 34, class: "graph-caption"}, caption.length > 19 ? caption.slice(0, 18) + "…" : caption));
    wireInspect(item, "node:" + n.id, n.label.toUpperCase(), n.caption, n.properties, orderId);
    root.append(item);
  }
  return root;
}
function resetInspector() {
  state.inspectedKey = null;
  replace("graphInspector", node("span", "muted", "Select any node or edge in the Relate graph to inspect its stored properties."));
}
function renderInspector(kind, title, properties, orderId) {
  const head = node("div", "inspector-head");
  head.append(node("span", "inspector-kind", kind), node("strong", "inspector-title", title));
  if (orderId && orderId !== String(state.selected) && state.plan?.orders.some(o => String(o.order_id) === orderId)) {
    const jump = node("button", "text-button inspector-jump", "Focus order " + orderId);
    jump.type = "button";
    jump.addEventListener("click", () => {
      if (state.affectedOnly) state.affectedOnly = false;
      setSelected(orderId, false);
    });
    head.append(jump);
  }
  const entries = Object.entries(properties || {});
  const props = node("div", "inspector-props");
  if (!entries.length) {
    props.append(node("span", "muted", "No stored properties on this graph element."));
  } else {
    for (const [key, value] of entries) {
      const chip = node("span", "prop-chip");
      chip.append(node("span", "prop-key", key), node("span", "prop-val", String(value)));
      props.append(chip);
    }
  }
  replace("graphInspector", head, props);
}
function updateGraphScopeButtons() {
  const isImpact = state.graphScope === "impact";
  el("graphScopeOrder").setAttribute("aria-pressed", String(!isImpact));
  el("graphScopeImpact").setAttribute("aria-pressed", String(isImpact));
  const caption = el("graphCaption");
  caption.replaceChildren(
    isImpact ? "All competing orders in Relate" : "Relate graph behind this order",
    " ",
    node("span", "", "Click or hover any node or edge for stored properties.")
  );
}
async function renderGraph(receiptId, orderId) {
  updateGraphScopeButtons();
  const isImpact = state.graphScope === "impact";
  const key = (isImpact ? "impact" : "order") + "\u0000" + receiptId + "\u0000" + (isImpact ? "" : orderId);
  if (state.graphKey !== key) resetInspector();
  state.graphKey = key;
  let graph = graphCache.get(key);
  if (!graph) {
    replace("orderGraph", node("p","placeholder", isImpact ? "Loading competing-orders graph…" : "Loading the order graph…"));
    el("graphCypher").hidden = true;
    try {
      const url = isImpact
        ? "/api/impact-graph?" + new URLSearchParams({receipt_id: receiptId})
        : "/api/graph?" + new URLSearchParams({receipt_id: receiptId, order_id: orderId});
      graph = await api(url);
      graphCache.set(key, graph);
    } catch (error) {
      if (state.graphKey === key) replace("orderGraph", node("p","risk-text",error.message));
      return;
    }
  }
  if (state.graphKey === key) {
    replace("orderGraph", drawGraph(graph, state.plan));
    if (graph.cypher) {
      el("graphMeta").textContent = `${graph.nodes.length} nodes · ${graph.relationships.length} relationships · cursor.graph()`;
      el("graphCypherCode").textContent = graph.cypher;
      el("graphCypher").hidden = false;
    }
  }
}
function renderEvidence(order) {
  el("evidence").hidden = !order;
  if (!order) return;
  const p = state.plan;
  renderGraph(p.receipt_id, order.order_id);
  el("selectedOrder").textContent = "Order " + order.order_id;
  const sections = order.lines.map(line => {
    const section = node("div","line-evidence");
    const title = node("div","line-title");title.append(node("h3","",line.product_name),node("span","","Line " + line.line_id + " · " + niceDate(line.need_date)));
    section.append(title);
    for (const path of line.paths) {
      const branch = node("div","branch");branch.setAttribute("aria-label","Assembly path");
      path.names.forEach((name,i) => {
        if (i) { const arrow = node("span","arrow","→");arrow.setAttribute("aria-hidden","true");branch.append(arrow); }
        branch.append(node("span","path-node",name));
      });
      branch.append(node("span","path-qty",number(path.qty_per) + " per unit · " + number(path.required) + " required"));
      section.append(branch);
    }
    const facts = node("div","evidence-facts");
    facts.append(stockFact("Primary available",line.available_primary),stockFact("Primary used",line.allocated_primary));
    if (p.substitute && (p.use_substitute || line.allocated_direct_alternate)) {
      facts.append(stockFact("Alternate available",line.available_substitute));
      if (line.allocated_direct_alternate) facts.append(stockFact("Direct alternate demand filled",line.allocated_direct_alternate));
      if (p.use_substitute) facts.append(stockFact("Used as substitute",line.replacement_used));
    }
    facts.append(stockFact("Short",line.shortage));section.append(facts);
    if (line.missing_stock.length) section.append(node("p","evidence-message risk-text","Balance needs review for " + line.missing_stock.join(", ") + "."));
    const details = node("details");details.append(node("summary","","Allocation and source records"));
    const records = new Set();
    if (line.source) records.add("Order line · " + line.source);
    for (const path of line.paths) {
      for (const source of path.sources) records.add("Assembly path · " + source);
      if (path.approval_source) records.add("Substitution approval · " + path.approval_source);
    }
    for (const stock of p.stock) records.add(stock.name + " · Opening balance " + number(stock.qty) + (stock.source ? " · " + stock.source : ""));
    for (const receipt of p.receipts) records.add(receipt.id + " · " + receipt.part_name + " · " + number(receipt.qty) + " units · Modeled arrival " + niceDate(receipt.scenario_eta) + (receipt.source ? " · " + receipt.source : ""));
    for (const a of line.allocations) records.add("Allocated " + number(a.qty) + " of " + a.part_id + " from " + (a.receipt_id || a.kind) + (a.source ? " · " + a.source : ""));
    const list = node("ul","record-list");
    for (const r of records) list.append(node("li","",r));
    details.append(list);section.append(details);
    return section;
  });
  for (const move of order.displaced_by) sections.push(node("p","evidence-message risk-text","Order " + move.order_id + " used " + number(move.qty) + " units of " + move.part_id + " from the shared substitute stock."));
  replace("evidenceBody",...sections);
}
function renderPlan(p) {
  state.plan = p;
  el("substitute").disabled = !p.substitute;
  el("subNote").textContent = p.substitute ? p.substitute.name + " · " + number(p.stock.find(s => s.part_id === p.substitute.id)?.qty) + " units in opening stock" : "No approved replacement for this part.";
  renderOverview(p);renderOrders();saveState();
}
function clearResults(message) {
  replace("metrics");replace("coverageChart");el("coverageKey").hidden=true;el("evidence").hidden=true;
  replace("orderTable",node("p","placeholder",message));
}
async function run() {
  replace("agentReply");
  const version = ++state.version;
  state.plan = null;saveState();updateDateLabel();announce();
  if (!el("eta").value || !el("eta").validity.valid) {clearResults("Enter a valid arrival date to compare orders.");el("results").setAttribute("aria-busy","false");return;}
  el("results").setAttribute("aria-busy","true");
  try {
    const p = await api("/api/plan", planPayload());
    if (version === state.version) renderPlan(p);
  } catch (error) {
    if (version === state.version) { clearResults("Comparison unavailable.");announce(error.message,true); }
  } finally { if (version === state.version) el("results").setAttribute("aria-busy","false"); }
}
function showLibrary(open) {
  el("libraryButton").setAttribute("aria-expanded",String(open));
  el("libraryPanel").hidden = !open;
  if (open) el("closeLibrary").focus();
}
async function deleteScenario(sc, button) {
  if (button) button.disabled = true;
  try {
    await api("/api/scenarios/" + encodeURIComponent(sc.id), undefined, "DELETE");
    state.catalog.scenarios = state.catalog.scenarios.filter(item => item.id !== sc.id);
    if (state.savedKey === JSON.stringify({receipt_id: String(sc.receipt_id), eta: sc.eta, use_substitute: sc.use_substitute, note: (sc.note || "").trim()})) {
      state.savedKey = "";
      saveState();
    }
    renderLibrary();
    announce("Removed saved scenario for receipt " + sc.receipt_id + ".");
  } catch (error) {
    if (button) button.disabled = false;
    announce(error.message, true);
  }
}
function renderLibrary() {
  const scenarios = state.catalog.scenarios || [];
  el("libraryCount").textContent = scenarios.length;
  if (!scenarios.length) {replace("libraryList",node("p","empty","Saved receipt scenarios will appear here."));return;}
  replace("libraryList", ...scenarios.map(sc => {
    const row = node("div", "saved-row");
    const button = node("button","saved-entry");button.type = "button";
    button.append(
      node("strong","",String(sc.receipt_id) + " · " + niceDate(sc.eta)),
      node("small","",sc.use_substitute ? "Approved substitute enabled" : "Original part only")
    );
    if (sc.note) button.append(node("small", "saved-note", sc.note));
    button.addEventListener("click", async () => {
      showLibrary(false);el("libraryButton").focus();state.selected=null;
      el("receipt").value=String(sc.receipt_id);el("eta").value=sc.eta;
      el("substitute").checked=sc.use_substitute;el("scenarioNote").value=sc.note || "";
      state.savedKey=scenarioKey();renderFacts();await run();
    });
    const remove = node("button", "delete-scenario", "×");
    remove.type = "button";
    remove.setAttribute("aria-label", `Delete saved scenario for ${sc.receipt_id} on ${niceDate(sc.eta)}`);
    remove.addEventListener("click", () => deleteScenario(sc, remove));
    row.append(button, remove);
    return row;
  }));
}
function configureAgent(available) {
  const badge = el("agentStatus");
  badge.textContent = available ? "Codex CLI ready" : "Optional · Codex CLI not detected";
  badge.className = "agent-badge" + (available ? " ready" : "");
  el("agentDetails").open = Boolean(available);
  el("agentNote").hidden = Boolean(available);
  const canRun = Boolean(available) && Boolean(state.catalog.receipts.length);
  el("agentQuestion").disabled = !canRun;
  el("investigate").disabled = !canRun;
}
function configureDemoStrip() {
  const ids = new Set(state.catalog.receipts.map(r => String(r.id)));
  const hasBearing = ids.has("PO-7001"), hasChain = ids.has("PO-7002");
  el("presetBearing").hidden = !hasBearing;
  el("presetChain").hidden = !hasChain;
  el("demoStrip").hidden = !(hasBearing || hasChain);
}
async function applyPreset({receiptId, eta, useSubstitute, scope, orderId, note}) {
  el("receipt").value = receiptId;
  el("eta").value = eta;
  el("substitute").checked = useSubstitute;
  el("scenarioNote").value = note || "";
  state.affectedOnly = false;
  state.selected = orderId || null;
  state.savedKey = "";
  state.graphScope = scope || "order";
  renderFacts();
  await run();
}
async function save() {
  if (!state.plan || state.saving) return;
  const key = scenarioKey(), body = controls();
  state.saving=true;saveState();
  try {
    const saved = await api("/api/scenarios",body);
    state.savedKey = key;
    const item = {...body,id:saved.id};
    state.catalog.scenarios = [item,...state.catalog.scenarios.filter(s => s.id !== saved.id)];
    renderLibrary();announce("Scenario saved for receipt " + body.receipt_id + ".");
  } catch (error) {announce(error.message,true);}
  finally { state.saving=false;saveState(); }
}
async function start() {
  try {
    state.catalog = await api("/api/catalog");renderLibrary();
    configureAgent(Boolean(state.catalog.agent_available));
    configureDemoStrip();
    if (!state.catalog.receipts.length) {replace("receipt",new Option("No incoming receipts",""));clearResults("No receipts in this snapshot.");el("results").setAttribute("aria-busy","false");return;}
    replace("receipt", ...state.catalog.receipts.map(r => new Option(String(r.id), String(r.id))));
    el("inputs").disabled=false;
    el("eta").value=activeReceipt().eta;
    renderFacts();await run();
  } catch (error) {announce(error.message,true);clearResults("Planner data could not be loaded.");el("results").setAttribute("aria-busy","false");}
}
el("receipt").addEventListener("change",() => {
  el("eta").value=activeReceipt().eta;el("substitute").checked=false;el("scenarioNote").value="";
  state.selected=null;state.savedKey="";
  renderFacts();run();
});
el("eta").addEventListener("change",run);el("substitute").addEventListener("change",run);
el("scenarioNote").addEventListener("input",saveState);
el("resetDate").addEventListener("click",() => {el("eta").value=activeReceipt().eta;run();});
el("scenarioForm").addEventListener("submit",event => {
  event.preventDefault();
  if (document.activeElement !== el("scenarioNote")) run();
});
el("save").addEventListener("click",save);
el("allOrders").addEventListener("click",() => {state.affectedOnly=false;renderOrders();});
el("affectedOrders").addEventListener("click",() => {state.affectedOnly=true;renderOrders();});
el("graphScopeOrder").addEventListener("click",() => {
  if (state.graphScope === "order") return;
  state.graphScope = "order";
  if (state.plan && state.selected != null) renderGraph(state.plan.receipt_id, state.selected);
});
el("graphScopeImpact").addEventListener("click",() => {
  if (state.graphScope === "impact") return;
  state.graphScope = "impact";
  if (state.plan && state.selected != null) renderGraph(state.plan.receipt_id, state.selected);
});
el("presetBearing").addEventListener("click",() => applyPreset({
  receiptId: "PO-7001", eta: "2026-12-07", useSubstitute: false, scope: "order", orderId: "102",
}));
el("presetChain").addEventListener("click",() => applyPreset({
  receiptId: "PO-7002", eta: "2026-12-10", useSubstitute: true, scope: "impact", orderId: "203",
}));
el("libraryButton").addEventListener("click",() => showLibrary(el("libraryPanel").hidden));
el("closeLibrary").addEventListener("click",() => {showLibrary(false);el("libraryButton").focus();});
document.addEventListener("keydown",event => {if(event.key === "Escape" && !el("libraryPanel").hidden){showLibrary(false);el("libraryButton").focus();}});
document.addEventListener("click",event => {if(!event.target.closest(".saved-wrap") && !el("libraryPanel").hidden)showLibrary(false);});
el("agentForm").addEventListener("submit", async event => {
  event.preventDefault();
  const button = el("investigate"), version = state.version;
  button.disabled = true;
  replace("agentReply", node("p","","Investigating the receipt and comparing recovery options…"));
  try {
    const response = await api("/api/investigate",{question:el("agentQuestion").value});
    if (version !== state.version) return;
    if (typeof response.clarification === "string" && response.clarification.trim()) {
      replace("agentReply",node("p","",response.clarification));
      el("agentQuestion").focus(); return;
    }
    const choice = response.selection;
    ++state.version;
    el("receipt").value=choice.receipt_id;el("eta").value=choice.eta;
    el("substitute").checked=choice.use_substitute;el("scenarioNote").value="";
    state.savedKey="";state.selected=null;renderFacts();renderPlan(response.plan);
    el("results").setAttribute("aria-busy","false");
    const trace=node("details"), steps=node("ol");
    trace.append(node("summary","","Investigation steps"));
    response.trace.forEach(step=>steps.append(node("li","",step)));
    trace.append(steps);replace("agentReply",node("p","",response.advice),trace);
  } catch(error) {
    if(version===state.version) replace("agentReply",node("p","risk-text",error.message));
  } finally { button.disabled = !state.catalog.agent_available || !state.catalog.receipts.length; }
});
start();
