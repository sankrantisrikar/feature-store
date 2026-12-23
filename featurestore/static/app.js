"use strict";
// Draws what the store answered. Feature values are never computed here; the page only decides which dots to colour,
// and a browser test checks that the coloured dots add up to the store's numbers.

const $ = (id) => document.getElementById(id);
const REPLAY = document.querySelector('meta[name="page-mode"]').content === "replay";
const HOUR = 3600, DAY = 86400;
const SHARE = 1; // position of the feature the chart explains
const ANSWERS = {
  known: { name: "Known at that moment", honest: true, short: "Known", why: "Happened and arrived before the order. Safe to train on." },
  served: { name: "Served by the online store", honest: true, short: "Served", why: "" },
  event_time: { name: "Event time only", honest: false, short: "Event time only", why: "Ignores when the store heard. Counts deliveries nobody could know about." },
  same_day: { name: "Same-day table", honest: false, short: "Same-day table", why: "Joins on the date. Counts the rest of the day, including this order's own result." },
};
const FEATURES = {
  deliveries_1h: ["Deliveries, last hour", (v) => String(v)],
  late_share_24h: ["Share late, last 24 hours", (v) => percent(v)],
  seconds_late_7d: ["Average lateness, last 7 days", (v) => minutes(v)],
  last_seconds_late: ["Lateness of the last delivery", (v) => minutes(v)],
};
const ACTIONS = {
  late_event: "A delivery from 16:40 arrives after midnight",
  publish: "The next run is published",
  backdate: "Try to add an event with an earlier arrival time",
  tamper: "Change an online value by hand, then check",
};
let recording, state, day, index = 0, shown = "known", results, latestRequest = 0, messages = [], before = null;

// ---------- small helpers ----------
const percent = (v, digits = 0) => `${(v * 100).toFixed(digits)}%`;
const minutes = (s) => Math.abs(s) < 3 ? "on time" : `${Math.abs(s / 60).toFixed(1)} min ${s > 0 ? "late" : "early"}`;
const clock = (t) => new Date(t * 1000).toISOString().slice(11, 16);
const when = (t) => `${t < day.today ? "yesterday " : t >= day.today + DAY ? "after midnight, " : ""}${clock(t)}`;
const count = (n) => n.toLocaleString("en-US");
const order = () => day.orders[index];
function element(tag, text, className) {
  const made = document.createElement(tag);
  if (text !== undefined) made.textContent = text;
  if (className) made.className = className;
  return made;
}
function shape(tag, attributes, text) {
  const made = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [name, value] of Object.entries(attributes)) made.setAttribute(name, value);
  if (text !== undefined) made.textContent = text;
  return made;
}
function fillTable(table, heads, rows) {
  const line = (cells, tag) => {
    const row = element("tr");
    row.append(...cells.map((cell) => typeof cell === "string" ? element(tag, cell) : cell));
    return row;
  };
  const head = element("thead"), body = element("tbody");
  head.append(line(heads, "th"));
  body.append(...rows.map((cells) => line(cells, "td")));
  table.replaceChildren(head, body);
}

// ---------- data ----------
async function get(path, method = "GET") {
  if (REPLAY && path !== "replay.json") {
    if (!(path in recording.responses)) throw new Error("This recording does not include that choice.");
    return recording.responses[path];
  }
  const response = await fetch(path, { method, headers: method === "POST" ? { "X-Demo": "1" } : {} });
  const body = await response.json();
  if (!response.ok) throw new Error(body.error || `The server answered ${response.status}.`);
  return body;
}

/** Show that work is going on, ignore answers that a newer choice has replaced, and explain failures. */
async function during(work) {
  const request = ++latestRequest;
  document.body.dataset.state = "loading";
  $("problem").hidden = true;
  $("guide-next").disabled = true;
  lockButtons(true);
  try {
    await work(() => request === latestRequest);
    if (request !== latestRequest) return;
    document.body.dataset.state = "ready";
  } catch (problem) {
    if (request !== latestRequest) return;
    document.body.dataset.state = "error";
    $("problem").textContent = `${problem.message} Try again, or reload the page.`;
    $("problem").hidden = false;
  }
  $("guide-next").disabled = false;
  lockButtons(false);
}

async function fetchDay(courier, current, keepOrder) {
  const next = await get(`api/day?courier=${courier}&late=${state.done > 0 ? 1 : 0}`);
  if (!current()) return;
  const same = keepOrder && day ? order().id : null;
  day = next;
  index = same ? day.orders.findIndex((o) => o.id === same) : startingOrder();
  $("courier").value = courier;
  renderMoment();
}
const showCourier = (courier) => during((current) => fetchDay(courier, current, false));

/** The first order of the day for which all four answers differ, so there is something to see. */
function startingOrder() {
  const found = day.orders.findIndex((o) => new Set(Object.values(o.answers).map((a) => a.values[SHARE])).size === 4);
  return found >= 0 ? found : Math.floor(day.orders.length / 2);
}

// ---------- which events an answer counts ----------
function region(kind, row = order()) {
  if (kind === "same_day") return { end: day.today + DAY, knownBy: Infinity };
  if (kind === "event_time") return { end: row.placed, knownBy: Infinity };
  if (kind === "served") return { end: row.answers.served.cutoff ?? 0, knownBy: row.answers.served.cutoff ?? 0 };
  return { end: row.placed, knownBy: row.placed };
}
function counted(event, kind) {
  const { end, knownBy } = region(kind);
  return event.happened >= end - day.window && event.happened < end && event.arrived < knownBy;
}
const knownYet = (event) => event.happened < order().placed && event.arrived < order().placed;
const tally = (kind) => {
  const inside = day.events.filter((e) => counted(e, kind));
  return { all: inside.length, late: inside.filter((e) => e.late > 0).length, leaked: inside.filter((e) => !knownYet(e)).length };
};

// ---------- the two clocks ----------
function drawChart() {
  if (!day) return;
  const svg = $("chart"), width = svg.clientWidth || 600, height = Math.round(Math.min(width * 0.86, 520));
  const left = 52, right = 10, top = 26, bottom = 44;
  const from = day.today - 14 * HOUR, to = day.today + 26 * HOUR;
  const x = (t) => left + (Math.max(from, Math.min(to, t)) - from) / (to - from) * (width - left - right);
  const y = (t) => height - bottom - (Math.max(from, Math.min(to, t)) - from) / (to - from) * (height - top - bottom);
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  svg.style.height = `${height}px`;
  const parts = [];
  const step = width < 480 ? 12 : 6;
  for (let t = day.today - 12 * HOUR; t <= day.today + 24 * HOUR; t += step * HOUR) {
    parts.push(shape("line", { class: "grid", x1: x(t), x2: x(t), y1: top, y2: height - bottom }),
      shape("line", { class: "grid", x1: left, x2: width - right, y1: y(t), y2: y(t) }),
      shape("text", { x: x(t), y: height - bottom + 17, "text-anchor": "middle" }, clock(t)),
      shape("text", { x: left - 7, y: y(t) + 4, "text-anchor": "end" }, clock(t)));
  }
  parts.push(shape("text", { x: width - right, y: height - 6, "text-anchor": "end" }, "when it happened →"),
    shape("text", { x: 4, y: 14 }, "↑ when the store heard"));
  parts.push(shape("line", { class: "at-once", x1: x(from), y1: y(from), x2: x(to), y2: y(to) }));

  const { end, knownBy } = region(shown), safe = ANSWERS[shown].honest;
  const roof = y(knownBy), start = x(end - day.window);
  parts.push(shape("rect", { class: `region${safe ? "" : " unsafe"}`, x: start, y: roof, width: Math.max(0, x(end) - start), height: height - bottom - roof }));

  const placed = order().placed;
  parts.push(shape("line", { class: "now-line", x1: x(placed), x2: x(placed), y1: top, y2: height - bottom }),
    shape("line", { class: "now-line", x1: left, x2: width - right, y1: y(placed), y2: y(placed) }));

  const ranked = [...day.events].sort((a, b) => counted(a, shown) - counted(b, shown));
  for (const event of ranked) {
    const cx = x(event.happened), cy = y(event.arrived), inside = counted(event, shown);
    const kind = inside ? (knownYet(event) ? "in" : "leak") : "out";
    const mark = event.late > 0
      ? shape("path", { class: `dot ${kind}`, d: `M${cx} ${cy - 7}l6.5 12h-13z` })
      : shape("circle", { class: `dot ${kind}`, cx, cy, r: 5.5 });
    parts.push(mark);
    if (event.id === order().id) parts.push(shape("circle", { class: "own", cx, cy, r: 11 }));
    const hit = shape("circle", { class: "hit", cx, cy, r: 13 });
    hit.onpointerenter = () => showTip(event, cx, cy, width);
    hit.onpointerleave = () => { $("tip").hidden = true; };
    parts.push(hit);
  }
  const anchor = x(placed) > width * 0.6 ? ["end", -7] : ["start", 7];
  parts.push(shape("text", { class: "strong", x: x(placed) + anchor[1], y: height - bottom - 9, "text-anchor": anchor[0] }, `order placed ${clock(placed)}`));
  svg.replaceChildren(...parts);
  const n = tally(shown);
  $("chart-says").textContent = `Each mark is one delivery, placed by when it happened and when the store heard about it. ${ANSWERS[shown].name}: ${n.all} deliveries counted, ${n.late} of them late, ${n.leaked} not known when the order was placed.`;
}

function showTip(event, cx, cy, width) {
  const own = event.id === order().id ? " This is the result of the chosen order." : "";
  $("tip").textContent = `Happened ${when(event.happened)}, heard ${when(event.arrived)}. ${minutes(event.late)}.${own}`;
  $("tip").hidden = false;
  $("tip").style.left = `${Math.max(4, Math.min(cx - 100, width - 225))}px`;
  $("tip").style.top = `${cy + 22}px`;
}

// ---------- the numbers beside it ----------
const shareText = (answer) => answer.values[SHARE] === null ? "none" : percent(answer.values[SHARE]);

function verdict(kind) {
  if (ANSWERS[kind].honest) return element("span", kind === "known" ? "✓ honest" : "✓ honest, a little old", "verdict good");
  const { leaked } = tally(kind);
  if (!leaked) return element("span", "nothing leaked in this row", "verdict");
  return element("span", `✕ ${leaked} not known yet`, "verdict bad");
}

function renderAnswers() {
  const buttons = Object.entries(ANSWERS).map(([kind, about]) => {
    const answer = order().answers[kind], n = tally(kind);
    const button = element("button", undefined, "answer");
    button.type = "button";
    button.dataset.kind = kind;
    button.setAttribute("role", "radio");
    button.setAttribute("aria-checked", String(kind === shown));
    button.tabIndex = kind === shown ? 0 : -1;
    const name = element("span", `${about.name} `, "name");
    name.append(verdict(kind));
    let why = about.why;
    if (kind === "served") {
      why = answer.cutoff === null ? "No run had been published yet, so the model got nothing."
        : `From the run computed at ${clock(answer.cutoff)}, the last one published before the order.`;
    }
    button.append(name, element("span", shareText(answer), "value"),
      element("span", answer.values[SHARE] === null ? why : `${n.late} of ${n.all} late. ${why}`, "why"));
    button.onclick = () => choose(kind);
    return button;
  });
  $("answers").replaceChildren(...buttons);
}

function choose(kind, focus = false) {
  shown = kind;
  renderAnswers();
  drawChart();
  if (focus) $("answers").querySelector("[aria-checked=true]").focus();
}

function renderMoment() {
  const row = order();
  $("order").max = day.orders.length - 1;
  $("order").value = index;
  $("order").setAttribute("aria-valuetext", `order placed at ${clock(row.placed)}`);
  $("row").textContent = `Order ${index + 1} of ${day.orders.length} that day, placed at ${clock(row.placed)}. It came ${minutes(row.late)}, which is what the model must predict.`;
  const kinds = Object.keys(ANSWERS);
  fillTable($("features"), ["Feature", ...kinds.map((k) => ANSWERS[k].short)], day.features.map((name, i) => {
    const [label, format] = FEATURES[name];
    return [label, ...kinds.map((kind) => {
      const value = row.answers[kind].values[i], off = value !== row.answers.known.values[i];
      return element("td", `${off ? "≠ " : ""}${value === null ? "none" : format(value)}`, off && !ANSWERS[kind].honest ? "off" : "");
    })];
  }));
  fillTable($("events"), ["Delivery", "Happened", "Store heard", "Result", "Known at this moment"],
    day.events.map((e) => [e.id, when(e.happened), when(e.arrived), minutes(e.late), knownYet(e) ? "yes" : "no"]));
  renderAnswers();
  drawChart();
}

// ---------- what the model reads now ----------
function lockButtons(busy) {
  $("guide-start").disabled = busy;
  $("again").disabled = busy || !state || state.done === 0;
  for (const button of $("actions").querySelectorAll("button")) button.disabled = busy || Number(button.dataset.at) !== state.done;
}

function renderLive() {
  $("actions").replaceChildren(...state.actions.map((name, i) => {
    const item = element("li"), button = element("button", `${i < state.done ? "✓ " : `${i + 1}. `}${ACTIONS[name]}`);
    button.type = "button";
    button.dataset.at = i;
    button.disabled = i !== state.done;
    button.onclick = act;
    item.append(button);
    if (messages[i]) item.append(element("p", messages[i]));
    return item;
  }));
  $("again").disabled = state.done === 0;
  if (REPLAY) $("live-about").textContent = "A delivery turned up late, the next run published it, and two mistakes were tried. Each button shows the saved result of one step.";
  const rows = state.features.map((name, i) => {
    const [label, format] = FEATURES[name], online = state.online.values[i], known = state.known[i];
    const off = online !== known, text = (v) => v === null ? "none" : format(v);
    return [label, element("td", `${off ? "≠ " : ""}${text(online)}`), text(known)];
  });
  fillTable($("now"), [state.courier, "Online store", `Known at ${clock(state.now)}`], rows);
  let note = `The online store holds the run computed at ${clock(state.online.cutoff)}.`;
  if (before) {
    const row = order(), named = `the training row from ${clock(row.placed)}`;
    note += ` After the late delivery, ${named} still says ${shareText(row.answers.known)} under "known". Under "event time only" it moved from ${shareText(before)} to ${shareText(row.answers.event_time)}.`;
  }
  $("now-note").textContent = note;
}

async function act() {
  const name = state.actions[state.done];
  await during(async (current) => {
    if (day.courier !== state.courier) await fetchDay(state.courier, current, false);
    if (name === "late_event") {
      if (order().placed < day.today + 17 * HOUR) index = startingOrder();
      before = order().answers.event_time;
    }
    const next = await get(`api/act/${name}`, "POST");
    if (!current()) return;
    messages.push(next.message);
    state = next;
    if (name === "late_event") await fetchDay(state.courier, current, true);
    renderLive();
  });
}

const startOver = () => during(async (current) => {
  const next = await get("api/start-over", "POST");
  if (!current()) return;
  state = next;
  messages = [];
  before = null;
  await fetchDay(state.courier, current, false);
  renderLive();
});

// ---------- results ----------
const JOINS = { same_day: "Same-day table", event_time: "Event time only", known: "Known at that moment", served: "Served", previous_day: "Previous-day table" };
const auc = (v) => v.toFixed(3);

function renderResults() {
  const { leak, consistency } = results, wrong = leak.joins.same_day, right = leak.joins.known;
  $("leak-text").textContent = `One simple model, trained once per join in ${leak.worlds} invented worlds, then used on the next ${leak.days.live} days with what the online store served. The same-day table claimed ${auc(wrong.claimed[0])} and delivered ${auc(wrong.live[0])}. The honest join claimed ${auc(right.claimed[0])} and delivered ${auc(right.live[0])}.`;
  const low = 0.6, high = 0.85, at = (v) => `${(v - low) / (high - low) * 100}%`;
  $("leak").replaceChildren(...Object.entries(JOINS).map(([join, name]) => {
    const claimed = leak.joins[join].claimed[0], live = leak.joins[join].live[0];
    const row = element("div", undefined, "join"), track = element("div", undefined, "track");
    const line = element("i"), claim = element("b", undefined, "claim"), real = element("b");
    line.style.left = at(Math.min(claimed, live));
    line.style.width = `${Math.abs(claimed - live) / (high - low) * 100}%`;
    claim.style.left = at(claimed);
    real.style.left = at(live);
    const label = element("span", `claimed ${auc(claimed)}, live ${auc(live)}`);
    label.style.left = at(Math.min(claimed, live, 0.72));
    track.append(line, claim, real, label);
    row.append(element("span", name), track);
    return row;
  }));
  $("leak-note").textContent = `○ claimed offline, ● live on later orders. AUC: the chance that a late order gets a higher score than one on time; 0.5 is guessing. The scale runs from ${low} to ${high}. Ignoring arrival time alone added only ${auc(leak.joins.event_time.inflation.difference[0])} here.`;
  const usual = consistency.find((r) => r.late_share === 0.15 && r.run_every_minutes === 15);
  $("agree-text").textContent = `Every served value was logged and compared exactly with the offline answers. Against "served" there were no differences in ${count(consistency.reduce((sum, r) => sum + r.compared, 0))} comparisons. With runs every 15 minutes, ${percent(usual.rate.known)} of the served answers were older than what was known, and ${percent(usual.rate.event_time)} differ from a join on event time only.`;
  fillTable($("agree"), ["Deliveries heard late", "Run every", "Compared", "≠ served", "≠ known", "≠ event time only"],
    consistency.map((r) => [percent(r.late_share), `${r.run_every_minutes} min`, count(r.compared), percent(r.rate.served, 1), percent(r.rate.known, 1), percent(r.rate.event_time, 1)]));
}

// ---------- guided demo ----------
const own = () => day.events.find((e) => e.id === order().id);
const STEPS = [
  { show: "known", at: "moment", title: "One order, one training row",
    text: () => `At ${clock(order().placed)} an order is placed with ${day.courier}. Will it be late? Each mark is a delivery. Across: when it happened. Up: when the store heard. Marks far above the dotted line waited in a phone without signal.` },
  { show: "known", at: "moment", title: "What was known",
    text: () => `Only deliveries that had happened and arrived count: left of the line and below it. ${tally("known").late} of ${tally("known").all} were late, so the feature is ${shareText(order().answers.known)}.` },
  { show: "same_day", at: "moment", title: "The tempting shortcut",
    text: () => `Joining on the date counts the whole day: ${tally("same_day").leaked} deliveries nobody knew about yet. The ringed one is this order's own result, at ${clock(own().happened)}. The model would be trained on the answer.` },
  { show: "event_time", at: "moment", title: "A quieter mistake",
    text: () => `This join stops at the right moment but ignores arrival. It counts ${tally("event_time").leaked === 1 ? "a delivery" : `${tally("event_time").leaked} deliveries`} still waiting in a phone. It says ${shareText(order().answers.event_time)} instead of ${shareText(order().answers.known)}.` },
  { act: "late_event", show: "event_time", at: "live", title: "A late delivery rewrites history",
    text: () => `A delivery from 16:40 ${REPLAY ? "arrived" : "just arrived"} at 00:05. "Event time only" now gives ${shareText(order().answers.event_time)} for the same old row, where it said ${shareText(before)}. "Known" still says ${shareText(order().answers.known)}. The online store has not caught up.` },
  { act: "publish", show: "known", at: "live", title: "The next run catches up",
    text: () => `Until a run is published the model reads slightly old values. ${REPLAY ? "In this recording the" : "The"} run at 00:10 brought the online store level with what is known.` },
  { act: "backdate", show: "known", at: "live", title: "Refused: changing the past",
    text: () => "An event that claims it arrived yesterday afternoon is refused. If it were accepted, training rows already built would no longer be reproducible." },
  { show: "known", at: "results", title: "What it costs",
    text: () => `Over ${results.leak.worlds} invented worlds the shortcut claimed ${auc(results.leak.joins.same_day.claimed[0])} and got ${auc(results.leak.joins.same_day.live[0])}. The honest join claimed ${auc(results.leak.joins.known.claimed[0])} and got ${auc(results.leak.joins.known.live[0])}. Ignoring arrival cost almost nothing here, which is worth knowing too.` },
];
let step = -1;

async function showStep(number) {
  step = number;
  const now = STEPS[step];
  document.body.classList.add("guided");
  $("guide").hidden = false;
  $("guide-count").textContent = `${REPLAY ? "Recorded replay. " : ""}Step ${step + 1} of ${STEPS.length}`;
  $("guide-title").textContent = now.title;
  $("guide-text").textContent = "Working…";
  $("guide-next").textContent = step === STEPS.length - 1 ? "Finish" : "Next";
  if (step === 0 && (state.done > 0 || day.courier !== state.courier || index !== startingOrder())) await startOver();
  if (now.act && state.actions[state.done] === now.act) await act();
  if (step !== number) return;
  if (document.body.dataset.state === "error") {
    $("guide-text").textContent = "This step could not load. Close the demo and try again.";
    return;
  }
  choose(now.show);
  $("guide-text").textContent = now.text();
  $("guide-title").focus({ preventScroll: true });
  const narrow = matchMedia("(max-width: 860px)").matches; // there, only one action fits above the guide
  const target = now.act && narrow ? $("actions").children[state.actions.indexOf(now.act)] : $(now.at);
  target.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
}

function closeGuide() {
  step = -1;
  $("guide").hidden = true;
  document.body.classList.remove("guided");
  $("guide-start").focus({ preventScroll: true });
}

// ---------- start ----------
$("guide-start").onclick = () => showStep(0);
$("guide-next").onclick = () => step === STEPS.length - 1 ? closeGuide() : showStep(step + 1);
$("guide-close").onclick = closeGuide;
$("again").onclick = startOver;
$("courier").onchange = (event) => showCourier(event.target.value);
$("order").oninput = (event) => { index = Number(event.target.value); renderMoment(); if (state) renderLive(); };
$("answers").onkeydown = (event) => {
  const move = { ArrowDown: 1, ArrowRight: 1, ArrowUp: -1, ArrowLeft: -1 }[event.key];
  if (!move) return;
  event.preventDefault();
  const kinds = Object.keys(ANSWERS);
  choose(kinds[(kinds.indexOf(shown) + move + kinds.length) % kinds.length], true);
};
new ResizeObserver(drawChart).observe($("view"));

during(async (current) => {
  if (REPLAY) {
    recording = await get("replay.json");
    $("replay-notice").textContent = `Recorded replay of ${recording.recorded_at.slice(0, 10)}. Nothing is computed or stored here.`;
  }
  [state, results] = await Promise.all([get("api/state"), get("api/results")]);
  $("courier").replaceChildren(...state.couriers.map((name) => new Option(name, name)));
  renderResults();
  await fetchDay(state.courier, current, false);
  renderLive();
});
