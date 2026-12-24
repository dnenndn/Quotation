"use strict";
// All text from documents is inserted with textContent, never as HTML.
const $ = id => document.getElementById(id);

function h(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (value !== undefined && value !== null && value !== false) node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...children.flat().filter(c => c !== null && c !== undefined && c !== false));
  return node;
}

const panel = (title, ...children) => h("section", { class: "panel" }, title && h("h2", {}, title), ...children);
const table = (heads, rows, empty = "Nothing here yet.") => rows.length
  ? h("table", {}, h("thead", {}, h("tr", {}, heads.map(t => h("th", {}, t)))), h("tbody", {}, rows))
  : h("p", { class: "muted" }, empty);
const row = (...cells) => h("tr", {}, cells.map(c => c instanceof HTMLTableCellElement ? c : h("td", {}, c)));
const num = value => h("td", { class: "num" }, value);
const money = (value, currency) => value == null || value === "" ? "—"
  : `${Number(value).toLocaleString("en-US", { minimumFractionDigits: 3 })} ${currency}`;
const status = q => h("span", { class: q.status === "expired" ? "bad" : q.status === "expiring" ? "warn" : "muted" },
  q.status === "unknown" ? "no validity stated" : `${q.status} (${q.expires_on})`);
const today = () => new Date().toLocaleDateString("en-CA");

function say(text) {
  $("message").textContent = text;
  $("message").hidden = !text;
  if (text) window.scrollTo(0, 0);
}

async function api(path, { method = "GET", json, form } = {}) {
  const options = { method, headers: { "X-IBB": "1" } };
  if (json) { options.body = JSON.stringify(json); options.headers["Content-Type"] = "application/json"; }
  if (form) options.body = form;
  const response = await fetch(path, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    if (response.status === 401 && path !== "/api/login") setTimeout(start, 0);
    const problems = data.errors ? [...data.errors, ...data.warnings] : [data.detail || "Something went wrong"];
    throw new Error(problems.join(" · "));
  }
  return data;
}

// Runs an action and shows its error instead of failing silently.
const run = fn => async event => {
  if (event) event.preventDefault();
  try { say(""); await fn(event); } catch (error) { say(error.message); }
};

const field = (label, value = "", props = {}) => {
  const input = h(props.rows ? "textarea" : "input", props);
  input.value = value ?? "";
  return { input, node: h("label", {}, label, input) };
};

function signInView(setup) {
  const name = field("Your name", "", { autocomplete: "username", required: true });
  const password = field("Password (8 characters or more)", "", { type: "password", required: true });
  $("view").replaceChildren(h("section", { class: "panel login" },
    h("h2", {}, setup ? "Create the first user" : "Sign in"),
    h("form", { onsubmit: run(async () => {
      await api(setup ? "/api/setup" : "/api/login",
        { method: "POST", json: { name: name.input.value, password: password.input.value } });
      await start();
    }) }, name.node, password.node, h("button", { class: "primary" }, setup ? "Create" : "Sign in"))));
}

async function dashboard() {
  const d = await api("/api/dashboard");
  const card = (label, value) => h("section", { class: "panel" }, h("div", { class: "muted" }, label), h("div", { class: "metric" }, value));
  return [
    h("div", { class: "cards" }, card("Quotations", d.quotations),
      card("Waiting for review", h("a", { href: "#import" }, d.to_review)), card("Suppliers", d.suppliers),
      card("Expiring within 7 days", d.expiring.length), card("Expired", d.expired)),
    panel("Possible savings (per unit)",
      table(["Cheapest", "Price", "Compared with", "Price", "Difference", ""], d.savings.map(s => row(
        `${s.cheapest.reference || s.cheapest.name} · ${s.cheapest.supplier}`, num(money(s.cheapest.unit_price, s.currency)),
        `${s.highest.reference || s.highest.name} · ${s.highest.supplier}`, num(money(s.highest.unit_price, s.currency)),
        h("span", { class: "good" }, `${money(s.per_unit, s.currency)} (${s.percent}%)`),
        s.expired ? h("span", { class: "bad" }, "a quote has expired") : "")),
        "No two comparable offers yet. Approve equivalent products in Compare prices.")),
    panel("Quotes expiring soon", table(["Quotation", "Supplier", "Validity"],
      d.expiring.map(q => row(q.number, q.supplier, status(q))), "None.")),
    panel("Actual purchases", table(["Currency", "Spent HT", "Below quoted price"],
      d.spend.map(s => row(s.currency, num(money(s.total, s.currency)), num(money(s.below_quote, s.currency)))),
      "Open a quotation and record what you really ordered."))];
}

async function openReview(id) {
  review(await api(`/api/documents/${id}/review`));
}

async function importView() {
  const file = h("input", { type: "file", required: true, multiple: true, accept: ".pdf,.xlsx,.png,.jpg,.jpeg" });
  const progress = h("div", { "aria-live": "polite" });
  const waiting = h("div");

  async function refresh() {
    const [data, model] = await Promise.all([api("/api/documents"), api("/api/ai")]);
    const ready = model.running && model.installed;
    // While the model works, update the list by itself for as long as this screen is open.
    if (data.waiting.some(d => d.ai === "pending"))
      setTimeout(() => { if (waiting.isConnected) run(refresh)(); }, 15000);
    waiting.replaceChildren(
      h("p", { class: ready ? "good" : "warn" }, ready ? `Local AI ready (${model.model}). It can take several minutes per document.`
        : model.running ? `Ollama is running, but the model is missing. Run: ollama pull ${model.model}`
        : "Local AI is off: start Ollama to read unknown layouts."),
      h("p", { class: "muted" }, `Automatic folder on the server PC: ${data.inbox}`),
      table(["File", "Why it needs you", ""], data.waiting.map(d => row(d.original_name, d.message,
        h("div", { class: "row" }, h("button", { onclick: run(() => openReview(d.document_id)) }, "Review"),
          d.ai !== "pending" && h("button", { onclick: run(async () => {
            await api(`/api/documents/${d.document_id}/ai`, { method: "POST" });
            await refresh();
          }) }, "Read with AI"),
          h("button", { onclick: run(async () => {
            if (!confirm(`Discard ${d.original_name}?`)) return;
            await api(`/api/documents/${d.document_id}`, { method: "DELETE" });
            await refresh();
          }) }, "Discard")))), "Nothing is waiting."));
  }

  const button = h("button", { class: "primary" }, "Import");
  const send = run(async () => {
    button.disabled = true;
    try {
      for (const one of [...file.files]) {
        const line = h("p", {}, `${one.name}: reading… (scans take longer)`);
        progress.append(line);
        const form = new FormData();
        form.append("file", one);
        try {
          const result = await api("/api/documents", { method: "POST", form });
          line.className = result.status === "review" ? "warn" : "good";
          line.replaceChildren(`${one.name}: ${result.message}. `, result.quotation_id
            ? h("a", { href: `#quotation/${result.quotation_id}` }, "Open")
            : h("button", { onclick: run(() => openReview(result.document_id)) }, "Review"));
        } catch (error) {
          line.className = "bad";
          line.textContent = `${one.name}: ${error.message}`;
        }
      }
      file.value = "";
      await refresh();
    } finally { button.disabled = false; }
  });

  const watched = h("div");
  async function watchPanel() {
    const w = await api("/api/watch");
    const path = field("Full path of your quotations folder", w.folder, { placeholder: "C:\\Users\\...\\Quotations" });
    path.input.disabled = !w.can_change;
    const state = !w.folder ? "No folder chosen yet." : !w.found ? "Folder not found: check that the drive is connected."
      : `Watching. ${w.processed} file(s) processed. New files are picked up within a few seconds.`;
    watched.replaceChildren(
      h("form", { onsubmit: run(async () => {
        await api("/api/watch", { method: "PUT", json: { folder: path.input.value } });
        await watchPanel();
      }) }, path.node, h("div", { class: "row" },
        w.can_change ? h("button", { class: "primary" }, "Watch this folder")
          : h("span", { class: "muted" }, "Change this on the server PC."))),
      h("p", { class: w.folder && !w.found ? "bad" : "muted" }, state),
      ...w.failed.map(f => h("p", { class: "bad" }, `${f.file}: ${f.error}`)));
  }

  await watchPanel();
  await refresh();
  return [panel("Watched folder",
    h("p", { class: "muted" }, "Your files stay where they are. Subfolders are included."), watched),
  panel("Import quotations",
    h("p", { class: "muted" }, "Select one or many files. A quotation saves itself when all checks pass."),
    h("form", { class: "row", onsubmit: send }, file, button), progress),
  panel("Waiting for review", waiting, h("div", { class: "row" }, h("button", { onclick: run(refresh) }, "Refresh")))];
}

function review({ document_id, ext, pages, draft, notes }) {
  const heads = [["supplier", "Supplier"], ["supplier_tax_id", "Supplier tax number"], ["number", "Quotation number"],
    ["date", "Date", { type: "date" }], ["currency", "Currency"], ["validity_days", "Validity (days)"],
    ["total_ht", "Total HT"], ["total_vat", "Total VAT"], ["stamp_duty", "Stamp duty"], ["total_ttc", "Total TTC"],
    ["transport_terms", "Transport"], ["payment_terms", "Payment terms"]];
  const inputs = Object.fromEntries(heads.map(([key, label, props]) => [key, field(label, draft[key], props)]));
  const lines = [];
  const list = h("div");
  const result = h("div", { "aria-live": "polite" });
  const accept = h("input", { type: "checkbox" });

  function addLine(item = { quantity: "1", unit: "pcs" }) {
    const keys = [["reference", "Reference"], ["brand", "Brand"], ["quantity", "Quantity"], ["unit", "Unit"],
      ["list_price", "List price HT"], ["discount", "Discount %"], ["unit_price", "Net unit price HT"],
      ["line_total", "Line total HT"], ["vat_rate", "VAT %"], ["availability", "Availability"]];
    const set = { description: field("Description (as the supplier wrote it)", item.description, { rows: 3 }) };
    keys.forEach(([key, label]) => set[key] = field(label, item[key]));
    const box = h("div", { class: "line" }, set.description.node,
      h("div", { class: "fields" }, keys.map(([key]) => set[key].node)),
      h("div", { class: "row" }, h("button", { type: "button", onclick: () => {
        lines.splice(lines.indexOf(set), 1); box.remove(); accept.checked = false;
      } }, "Remove line")));
    lines.push(set);
    list.append(box);
  }
  draft.items.forEach(addLine);

  const values = set => Object.fromEntries(Object.entries(set).map(([k, f]) => [k, f.input.value]));
  const current = () => ({ ...values(inputs), items: lines.map(values) });
  const show = ({ errors, warnings }) => result.replaceChildren(
    ...errors.map(e => h("p", { class: "bad" }, `Fix: ${e}`)),
    ...warnings.map(w => h("p", { class: "warn" }, `Check: ${w}`)),
    ...(errors.length || warnings.length ? [] : [h("p", { class: "good" }, "All checks pass.")]));
  const check = run(async () => show(await api("/api/check", { method: "POST", json: current() })));

  const url = `/api/documents/${document_id}`;
  const original = ext === ".pdf" ? h("div", { class: "pages" },
      h("a", { href: url, target: "_blank" }, "Open the PDF"),
      Array.from({ length: pages }, (_, n) => h("img", { src: `${url}/pages/${n + 1}`, alt: `Page ${n + 1}`, loading: "lazy" })))
    : ext === ".xlsx" ? h("a", { href: url }, "Download the original Excel file")
    : h("img", { src: url, alt: "Original document" });

  const form = h("form", { oninput: e => { if (e.target !== accept) accept.checked = false; }, onsubmit: run(async () => {
    const saved = await api("/api/quotations", { method: "POST", json: { document_id, draft: current(), accept_warnings: accept.checked } });
    location.hash = `quotation/${saved.id}`;
  }) },
    h("div", { class: "fields" }, heads.map(([key]) => inputs[key].node)),
    h("h3", { class: "row" }, "Lines"), list,
    h("div", { class: "row" }, h("button", { type: "button", onclick: () => addLine() }, "Add line"),
      h("button", { type: "button", onclick: check }, "Check again")),
    result,
    h("label", { class: "row" }, accept, "I compared any warnings with the original and accept them"),
    h("div", { class: "row" }, h("button", { class: "primary" }, "Save quotation")));

  $("view").replaceChildren(
    ...notes.map(n => panel("", h("p", { class: "warn" }, n))),
    h("div", { class: "review" }, panel("Original", original), panel("Check the values", form)));
  check();
}

async function quotationsView() {
  const quotes = await api("/api/quotations");
  return [panel("Quotations", table(["Number", "Date", "Supplier", "Lines", "Total TTC", "Validity"], quotes.map(q => row(
    h("div", {}, h("a", { href: `#quotation/${q.id}` }, q.number),
      q.auto ? h("div", { class: "muted" }, q.ocr ? "auto, from scan" : "auto") : null), q.date, q.supplier, q.lines,
    num(money(q.total_ttc, q.currency)), status(q))), "No quotations. Start with Import."))];
}

async function quotationView(id) {
  const q = await api(`/api/quotations/${id}`);
  const buy = h("div");
  function purchaseForm(item) {
    const date = field("Order date", today(), { type: "date", required: true });
    const quantity = field("Quantity", item.quantity, { required: true });
    const price = field("Price paid per unit HT", item.unit_price, { required: true });
    const po = field("Purchase order number", "");
    buy.replaceChildren(panel(`Record purchase: ${item.reference || item.description}`,
      h("form", { onsubmit: run(async () => {
        await api("/api/purchases", { method: "POST", json: { item_id: item.id, ordered_on: date.input.value,
          quantity: quantity.input.value, unit_price: price.input.value, po_number: po.input.value } });
        location.hash = "purchases";
      }) }, h("div", { class: "fields" }, date.node, quantity.node, price.node, po.node),
      h("div", { class: "row" }, h("button", { class: "primary" }, "Save purchase")))));
    buy.scrollIntoView();
  }
  return [panel(`${q.supplier} · ${q.number}`,
    h("p", {}, `${q.date} · `, status(q)),
    table(["Reference", "Description", "Qty", "Net unit HT", "Line HT", "Availability", ""], q.items.map(i => row(
      i.reference, h("div", { class: "pre" }, i.description), `${Number(i.quantity)} ${i.unit}`,
      num(money(i.unit_price, q.currency)), num(money(i.line_total, q.currency)), i.availability,
      h("button", { onclick: () => purchaseForm(i) }, "Record purchase")))),
    h("p", {}, `HT ${money(q.total_ht, q.currency)} · VAT ${money(q.total_vat, q.currency)}${q.stamp_duty ? ` · Stamp ${money(q.stamp_duty, q.currency)}` : ""} · TTC ${money(q.total_ttc, q.currency)}`),
    h("p", { class: "muted" }, `Transport: ${q.transport_terms || "not stated"} · Payment: ${q.payment_terms || "not stated"}`),
    h("div", { class: "row" },
      q.document_id && h("a", { href: `/api/documents/${q.document_id}`, target: "_blank" }, "Open original"),
      h("button", { onclick: run(async () => {
        if (!confirm(`Delete quotation ${q.number}? You can import the file again.`)) return;
        await api(`/api/quotations/${id}`, { method: "DELETE" });
        location.hash = "quotations";
      }) }, "Delete quotation"))), buy];
}

async function comparisonView() {
  const blocks = await api("/api/comparison");
  const selected = new Set();
  const note = field("Why are these equivalent? Who checked compatibility?", "");
  const approve = panel("Approve equivalent products",
    h("p", { class: "muted" }, "Tick two or more products below, only after their technical compatibility is confirmed."),
    note.node, h("div", { class: "row" }, h("button", { class: "primary", onclick: run(async () => {
      await api("/api/equivalents", { method: "POST", json: { product_ids: [...selected], note: note.input.value } });
      await route();
    }) }, "Mark ticked products as equivalent")));
  const sections = blocks.map(block => panel("",
    block.products.map(p => h("div", { class: "row" },
      h("label", { class: "pick" }, h("input", { type: "checkbox", onchange: e => e.target.checked ? selected.add(p.id) : selected.delete(p.id) }),
        ` ${p.reference && !p.name.startsWith(p.reference) ? p.reference + " " : ""}${p.name}`),
      block.products.length > 1 && h("button", { onclick: run(async () => {
        await api(`/api/equivalents/${p.id}`, { method: "DELETE" });
        await route();
      }) }, "Not equivalent"))),
    block.approved_by && h("p", { class: "muted" }, `Approved by ${block.approved_by}. ${block.group_note || ""}`),
    table(["Reference", "Supplier", "Quotation", "Net unit HT", "Change", "Availability", "Transport / payment", "Validity"],
      block.offers.map(o => row(o.reference, o.supplier, h("a", { href: `#quotation/${o.quotation_id}` }, `${o.number} · ${o.date}`),
        num(money(o.unit_price, `${o.currency} / ${o.unit}`)),
        o.change_percent == null ? "—" : h("span", { class: Number(o.change_percent) > 0 ? "bad" : "good" }, `${o.change_percent}%`),
        o.availability || "—", `${o.transport_terms || "not stated"} / ${o.payment_terms || "not stated"}`, status(o)))),
    block.savings.map(s => h("p", { class: "good" },
      `${s.cheapest.reference || s.cheapest.name} is ${money(s.per_unit, s.currency)} (${s.percent}%) cheaper per ${s.unit}.`,
      s.expired ? " At least one quote has expired." : ""))));
  return blocks.length ? [approve, ...sections] : [panel("Compare prices", h("p", { class: "muted" }, "Import quotations first."))];
}

async function purchasesView() {
  const list = await api("/api/purchases");
  return [panel("Actual purchases", table(["Date", "PO", "Supplier", "Item", "Qty", "Paid per unit", "Total HT", "Below quote", ""],
    list.map(p => row(p.ordered_on, p.po_number, p.supplier, p.reference || p.description, Number(p.quantity),
      num(money(p.unit_price, p.currency)), num(money(p.total, p.currency)), num(money(p.below_quote, p.currency)),
      h("button", { onclick: run(async () => {
        if (!confirm("Delete this purchase?")) return;
        await api(`/api/purchases/${p.id}`, { method: "DELETE" });
        await route();
      }) }, "Delete"))), "Open a quotation and use Record purchase."))];
}

async function usersView() {
  const name = field("Name", "", { required: true, autocomplete: "off" });
  const password = field("Password (8 characters or more)", "", { type: "password", required: true, autocomplete: "new-password" });
  return [panel("Add a user", h("form", { onsubmit: run(async () => {
    await api("/api/users", { method: "POST", json: { name: name.input.value, password: password.input.value } });
    say(`User ${name.input.value} added.`);
    name.input.value = password.input.value = "";
  }) }, h("div", { class: "fields" }, name.node, password.node), h("div", { class: "row" }, h("button", { class: "primary" }, "Add"))))];
}

const views = { dashboard, import: importView, quotations: quotationsView, quotation: quotationView,
  comparison: comparisonView, purchases: purchasesView, users: usersView };
let turn = 0;

async function route() {
  if ($("tabs").hidden) return;  // signed out
  const [name, id] = (location.hash.slice(1) || "dashboard").split("/");
  const mine = ++turn;
  document.querySelectorAll("nav a").forEach(a => a.classList.toggle("active", a.hash === `#${name}`));
  const content = await (views[name] || dashboard)(id);
  if (mine === turn) $("view").replaceChildren(...content);
}

async function start() {
  const session = await api("/api/session");
  $("tabs").hidden = !session.user;
  $("who").replaceChildren(...(session.user ? [`${session.user} `, h("button", { onclick: run(async () => {
    await api("/api/logout", { method: "POST" });
    await start();
  }) }, "Sign out")] : []));
  if (session.user) return route();
  if (session.needs_setup && !session.local) return say("Create the first user on the server PC, at http://localhost:8088");
  signInView(session.needs_setup);
}

window.addEventListener("hashchange", run(route));
// Clicking the current tab redraws it, for example to leave a review screen.
document.querySelectorAll("nav a").forEach(a => a.addEventListener("click", () => {
  if (a.hash === location.hash) run(route)();
}));
run(start)();
