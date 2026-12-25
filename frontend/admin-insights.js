// Admin dashboard: shop insights, stock alerts and conversation review.
// Uses api(), cell() and statusBox from admin.js. Customer text is only ever
// inserted with textContent, never as HTML.

const SVG_NS = "http://www.w3.org/2000/svg";
const rupees = value => `₹${Math.round(Number(value) || 0).toLocaleString("en-IN")}`;
const CHANNEL_NAMES = {web: "Web chat", voice: "Web voice", whatsapp: "WhatsApp", phone: "Phone"};
const LANGUAGE_NAMES = {english: "English", hindi: "Hindi", hinglish: "Hinglish"};

function fillTable(id, rows, columns, emptyText) {
  const body = document.getElementById(id);
  body.replaceChildren();
  if (!rows.length) {
    const tr = document.createElement("tr");
    const td = cell(emptyText); td.colSpan = columns.length; td.className = "note";
    tr.append(td); body.append(tr); return;
  }
  rows.forEach(row => {
    const tr = document.createElement("tr");
    columns.forEach(column => tr.append(cell(column(row))));
    body.append(tr);
  });
}

function shortDate(isoDay) {
  return new Date(isoDay + "T00:00:00").toLocaleDateString("en-IN", {day: "numeric", month: "short"});
}

function niceStep(max) {
  const rough = max / 4;
  const power = 10 ** Math.floor(Math.log10(rough));
  return [1, 2, 2.5, 5, 10].map(m => m * power).find(step => step >= rough);
}

function compactRupees(value) {
  if (value >= 100000) return `₹${(value / 100000).toFixed(value % 100000 ? 1 : 0)}L`;
  if (value >= 1000) return `₹${(value / 1000).toFixed(value % 1000 ? 1 : 0)}k`;
  return `₹${value}`;
}

// One series (sales per day): single hue, columns <= 24px with a rounded top and a
// square base, hairline grid, the best day labelled, a tooltip on hover/focus.
function drawSalesChart(days) {
  const box = document.getElementById("sales-chart");
  box.replaceChildren();
  const max = Math.max(...days.map(d => d.revenue));
  if (!max) {
    const empty = document.createElement("p");
    empty.className = "note"; empty.textContent = "No sales in this period yet.";
    box.append(empty); return;
  }
  const W = 760, H = 220, left = 52, right = 8, top = 20, bottom = 26;
  const plotW = W - left - right, plotH = H - top - bottom;
  const step = niceStep(max), yMax = Math.ceil(max / step) * step;
  const y = value => top + plotH - (value / yMax) * plotH;
  const band = plotW / days.length;
  const barW = Math.max(1, Math.min(24, band - 2));

  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", `Sales per day, highest ${rupees(max)}. A table version follows the chart.`);
  const add = (tag, attrs, parent = svg) => {
    const el = document.createElementNS(SVG_NS, tag);
    Object.entries(attrs).forEach(([k, v]) => el.setAttribute(k, v));
    parent.append(el); return el;
  };

  for (let value = 0; value <= yMax; value += step) {
    add("line", {x1: left, x2: W - right, y1: y(value), y2: y(value), class: "grid"});
    add("text", {x: left - 8, y: y(value) + 4, "text-anchor": "end", class: "axis-text"}).textContent = compactRupees(value);
  }
  const labelEvery = Math.ceil(days.length / 7);
  const tooltip = document.createElement("div");
  tooltip.className = "chart-tooltip"; tooltip.hidden = true;
  const bestIndex = days.findIndex(d => d.revenue === max);

  days.forEach((d, i) => {
    const cx = left + band * i + band / 2;
    if (i % labelEvery === 0 || i === days.length - 1 && days.length <= 7) {
      add("text", {x: cx, y: H - 6, "text-anchor": "middle", class: "axis-text"}).textContent = shortDate(d.day);
    }
    // Hit target: the whole column of the band, bigger than the bar.
    const hit = add("rect", {x: left + band * i, y: top, width: band, height: plotH, class: "hit", tabindex: 0,
      "aria-label": `${shortDate(d.day)}: ${rupees(d.revenue)} from ${d.orders} order${d.orders === 1 ? "" : "s"}`});
    if (d.revenue > 0) {
      const x0 = cx - barW / 2, yTop = y(d.revenue), base = top + plotH;
      const r = Math.min(4, barW / 2, base - yTop);
      add("path", {class: "bar", d: `M${x0},${base} V${yTop + r} Q${x0},${yTop} ${x0 + r},${yTop} ` +
        `H${x0 + barW - r} Q${x0 + barW},${yTop} ${x0 + barW},${yTop + r} V${base} Z`});
    } else {
      add("path", {class: "bar", d: ""});        // keeps the hit + bar pairing for the hover style
    }
    if (i === bestIndex) {
      add("text", {x: cx, y: y(d.revenue) - 6, "text-anchor": "middle", class: "value-label"}).textContent = compactRupees(d.revenue);
    }
    const show = () => {
      tooltip.textContent = `${shortDate(d.day)} · ${rupees(d.revenue)} · ${d.orders} order${d.orders === 1 ? "" : "s"}`;
      const width = svg.getBoundingClientRect().width, scale = width / W;
      tooltip.hidden = false;
      // Keep the tooltip inside the chart at the first and last days.
      const half = tooltip.offsetWidth / 2;
      tooltip.style.left = `${Math.min(Math.max(cx * scale, half), width - half)}px`;
      tooltip.style.top = `${(d.revenue ? y(d.revenue) - 18 : top + plotH) * scale - 8}px`;
    };
    hit.addEventListener("mouseenter", show); hit.addEventListener("focus", show);
    hit.addEventListener("mouseleave", () => { tooltip.hidden = true; });
    hit.addEventListener("blur", () => { tooltip.hidden = true; });
  });
  add("line", {x1: left, x2: W - right, y1: top + plotH, y2: top + plotH, class: "grid"});
  box.append(svg, tooltip);
}

async function loadAnalytics() {
  const days = document.getElementById("analytics-days").value;
  const a = await api(`/api/admin/analytics?days=${days}`);
  const t = a.totals, s = a.assistant;
  document.getElementById("a-conversations").textContent = t.conversations;
  document.getElementById("a-turns").textContent = `${t.turns} messages`;
  document.getElementById("a-cart-rate").textContent = `${t.cart_rate}%`;
  document.getElementById("a-order-rate").textContent = `${t.order_rate}%`;
  document.getElementById("a-orders-after-chat").textContent = `${t.orders_after_chat} conversations led to an order`;
  document.getElementById("a-revenue").textContent = rupees(t.revenue);
  document.getElementById("a-orders").textContent = `${t.orders} orders`;
  document.getElementById("a-response").textContent = s.avg_response_ms ? `${(s.avg_response_ms / 1000).toFixed(1)} s` : "—";
  document.getElementById("a-response-detail").textContent =
    `slowest 5%: ${(s.p95_response_ms / 1000).toFixed(1)} s · AI answered ${s.agent_share}%` +
    (s.errors ? ` · ${s.errors} Gemini errors` : "");

  drawSalesChart(a.sales_by_day);
  fillTable("sales-table", a.sales_by_day.filter(d => d.orders), [d => shortDate(d.day), d => d.orders, d => rupees(d.revenue)], "No sales in this period.");
  fillTable("topics-table", a.topics, [r => r.topic, r => r.count], "No conversations yet.");
  fillTable("questions-table", a.top_questions, [r => r.question, r => r.count], "No conversations yet.");
  fillTable("unmatched-table", a.unmatched_searches, [r => r.search, r => r.count], "Every product search found something.");
  fillTable("conversion-table", a.conversion, [
    r => CHANNEL_NAMES[r.channel] || r.channel, r => r.conversations,
    r => `${r.with_cart} (${r.cart_rate}%)`, r => `${r.with_order} (${r.order_rate}%)`], "No conversations yet.");
  fillTable("top-products-table", a.top_products, [r => r.name, r => r.quantity, r => rupees(r.revenue)], "No sales in this period.");
  const totalTurns = a.languages.reduce((sum, r) => sum + r.count, 0);
  fillTable("languages-table", a.languages, [r => LANGUAGE_NAMES[r.language] || r.language, r => r.count,
    r => `${Math.round(100 * r.count / totalTurns)}%`], "No conversations yet.");

  fillTable("low-stock-table", a.low_stock, [r => r.name, r => r.stock === 0 ? "Sold out" : r.stock],
    "Everything is well stocked.");
  fillTable("waiting-table", a.back_in_stock_waiting, [r => r.name, r => r.requests], "Nobody is waiting.");
  fillTable("wished-table", a.most_wished, [r => r.name, r => r.saves, r => r.stock === 0 ? "Sold out" : r.stock],
    "No wishlist saves yet.");
}

async function loadStockNote() {
  const s = await api("/api/admin/stock-alerts");
  document.getElementById("stock-alert-note").textContent =
    `Products at ${s.threshold} or fewer are listed under "Needs restocking". ` +
    (s.owner_alerts_enabled ? "You also get a WhatsApp/SMS alert when a product becomes low."
                            : "Set OWNER_ALERT_PHONE in .env to also get a WhatsApp/SMS alert.") +
    " Customers waiting for a sold-out product are messaged automatically when you restock it.";
}

// ----------------------------- conversation review -----------------------------

function conversationFilters() {
  const form = document.getElementById("conversation-filters");
  const params = new URLSearchParams({days: document.getElementById("analytics-days").value});
  if (form.elements.channel.value) params.set("channel", form.elements.channel.value);
  if (form.elements.q.value.trim()) params.set("q", form.elements.q.value.trim());
  if (form.elements.flagged.checked) params.set("flagged", "true");
  return params;
}

async function loadConversations() {
  const data = await api(`/api/admin/conversations?${conversationFilters()}`);
  const body = document.getElementById("conversations-table");
  body.replaceChildren();
  if (!data.conversations.length) {
    const tr = document.createElement("tr"); const td = cell("No conversations match."); td.colSpan = 7;
    tr.append(td); body.append(tr); return;
  }
  data.conversations.forEach(c => {
    const tr = document.createElement("tr");
    const outcome = c.orders ? "Ordered" : c.cart_changed ? "Added to cart" : c.unmatched ? "Product not found" : "—";
    const open = document.createElement("button"); open.className = "secondary"; open.textContent = "Read";
    open.addEventListener("click", () => showTranscript(c.session_id).catch(e => { statusBox.textContent = e.message; }));
    const action = document.createElement("td"); action.append(open);
    tr.append(cell((c.last_message || "").slice(0, 90)), cell(CHANNEL_NAMES[c.channel] || c.channel), cell(c.turns),
      cell(outcome), cell(c.open_flags || ""), cell(new Date(c.last_at).toLocaleString()), action);
    body.append(tr);
  });
}

function flagForm(sessionId, eventId) {
  const form = document.createElement("form"); form.className = "flag-form";
  const input = document.createElement("input");
  input.placeholder = "What was wrong? e.g. wrong price, missed the size"; input.required = true; input.maxLength = 1000;
  const save = document.createElement("button"); save.type = "submit"; save.textContent = "Save flag";
  form.append(input, save);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    try {
      await api(`/api/admin/conversations/${encodeURIComponent(sessionId)}/reviews`, {method: "POST",
        headers: {"Content-Type": "application/json"}, body: JSON.stringify({note: input.value, event_id: eventId})});
      statusBox.textContent = "Answer flagged.";
      await Promise.all([showTranscript(sessionId), loadReviews(), loadConversations()]);
    } catch (e) { statusBox.textContent = e.message; }
  });
  return form;
}

async function showTranscript(sessionId) {
  const data = await api(`/api/admin/conversations/${encodeURIComponent(sessionId)}`);
  const box = document.getElementById("transcript");
  box.replaceChildren();
  const heading = document.createElement("h3");
  heading.textContent = `Conversation (${CHANNEL_NAMES[data.turns[0].channel] || data.turns[0].channel})`;
  const close = document.createElement("button"); close.className = "secondary"; close.textContent = "Close";
  close.addEventListener("click", () => { box.hidden = true; });
  box.append(heading, close);
  const flaggedNotes = {};
  data.reviews.forEach(r => { if (r.event_id) (flaggedNotes[r.event_id] ||= []).push(r); });
  data.turns.forEach(turn => {
    const div = document.createElement("div");
    div.className = "turn" + (flaggedNotes[turn.id] ? " flagged" : "");
    const line = (who, text) => {
      const label = document.createElement("p"); label.className = "who"; label.textContent = who;
      const p = document.createElement("p"); p.textContent = text;
      div.append(label, p);
    };
    line(`Customer · ${new Date(turn.created_at).toLocaleString()}`, turn.message);
    line("Assistant", turn.reply);
    const meta = document.createElement("p"); meta.className = "meta";
    meta.textContent = [turn.topic, LANGUAGE_NAMES[turn.language] || turn.language,
      turn.mode === "agent" ? "AI" : "rule-based fallback", `${(turn.response_ms / 1000).toFixed(1)} s`,
      turn.tools.length ? `tools: ${turn.tools.join(", ")}` : "",
      turn.unmatched_search ? `no product for: ${turn.unmatched_search}` : "",
      turn.error ? `error: ${turn.error}` : ""].filter(Boolean).join(" · ");
    div.append(meta);
    (flaggedNotes[turn.id] || []).forEach(r => {
      const note = document.createElement("p"); note.className = "meta";
      note.textContent = `⚑ ${r.status === "open" ? "Flagged" : "Resolved"}: ${r.note}`;
      div.append(note);
    });
    const flagButton = document.createElement("button"); flagButton.className = "secondary";
    flagButton.textContent = "Flag this answer";
    flagButton.addEventListener("click", () => { flagButton.replaceWith(flagForm(sessionId, turn.id)); });
    div.append(flagButton);
    box.append(div);
  });
  box.hidden = false;
  box.scrollIntoView({behavior: "smooth", block: "nearest"});
}

async function loadReviews() {
  const data = await api("/api/admin/reviews?status=open");
  const body = document.getElementById("reviews-table");
  body.replaceChildren();
  if (!data.reviews.length) {
    const tr = document.createElement("tr"); const td = cell("No open flags."); td.colSpan = 4;
    tr.append(td); body.append(tr); return;
  }
  data.reviews.forEach(r => {
    const tr = document.createElement("tr");
    const actions = document.createElement("td");
    const read = document.createElement("button"); read.className = "secondary"; read.textContent = "Read";
    read.addEventListener("click", () => showTranscript(r.session_id).catch(e => { statusBox.textContent = e.message; }));
    const resolve = document.createElement("button"); resolve.textContent = "Resolved";
    resolve.addEventListener("click", async () => {
      try {
        await api(`/api/admin/reviews/${r.id}`, {method: "PATCH", headers: {"Content-Type": "application/json"},
          body: JSON.stringify({status: "resolved"})});
        await Promise.all([loadReviews(), loadConversations()]);
      } catch (e) { statusBox.textContent = e.message; }
    });
    actions.append(read, " ", resolve);
    tr.append(cell(r.message || "(whole conversation)"), cell((r.reply || "").slice(0, 200)), cell(r.note), actions);
    body.append(tr);
  });
}

window.loadInsights = () => Promise.all([loadAnalytics(), loadStockNote(), loadConversations(), loadReviews()]);

document.getElementById("analytics-days").addEventListener("change", () =>
  Promise.all([loadAnalytics(), loadConversations()]).catch(e => { statusBox.textContent = e.message; }));
document.getElementById("conversation-filters").addEventListener("submit", event => {
  event.preventDefault();
  loadConversations().catch(e => { statusBox.textContent = e.message; });
});
