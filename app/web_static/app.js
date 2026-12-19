const form = document.querySelector("#chat-form");
const input = document.querySelector("#message");
const messages = document.querySelector("#messages");
const result = document.querySelector("#result");
const details = document.querySelector("#details");
const evidence = document.querySelector("#evidence");
const payload = document.querySelector("#payload");
const jsonPanel = document.querySelector("#json-panel");
const evidenceButton = document.querySelector("#show-evidence");
const jsonButton = document.querySelector("#show-json");
const copy = document.querySelector("#copy");
const examples = document.querySelector("#examples");
const initialMessages = messages.firstElementChild.cloneNode(true);
const emptyResult = result.firstElementChild.cloneNode(true);
const currency = new Intl.NumberFormat("en", { style: "currency", currency: "EUR", maximumFractionDigits: 2 });
const monthDay = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", timeZone: "UTC" });
const utcTime = new Intl.DateTimeFormat("en-GB", {
  day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", timeZone: "UTC",
});
const stages = [
  ["Coordinator", "Trip request and follow-ups"],
  ["Flight & hotel search", "Schema-checked search arguments"],
  ["Local logistics", "Transfers, weather and local options"],
  ["Validator", "Cost, timing and source checks"],
];
const priceLabels = {
  flight: "Flights", baggage: "Carry-on baggage", hotel: "Hotel", hotel_fee: "Hotel fee",
  inbound: "Airport to hotel", outbound: "Hotel to airport", allowance: "Food & activity allowance",
};

let session = crypto.randomUUID();
let latest = null;
let latestPlan = null;
let pending = false;
let config = null;

function node(tag, value = "", className = "") {
  const element = document.createElement(tag);
  element.textContent = value;
  if (className) element.className = className;
  return element;
}

function money(amount) {
  return Number.isInteger(amount) ? currency.format(amount / 100) : "Unknown";
}

function label(value) {
  return (value || "").replaceAll("_", " ");
}

function rows(entries) {
  const list = node("ul", "", "rows");
  for (const [name, value] of entries) {
    const row = node("li");
    row.append(node("span", name), node("span", value));
    list.append(row);
  }
  return list;
}

function message(text, role) {
  const item = node("div", "", "message " + role);
  if (role !== "user") {
    const icon = node("span", "✦", "avatar");
    icon.setAttribute("aria-hidden", "true");
    item.append(icon);
  }
  item.append(node("p", text));
  messages.append(item);
  messages.scrollTop = messages.scrollHeight;
  return item;
}

function setPending(value) {
  pending = value;
  for (const control of [input, document.querySelector("#send"), document.querySelector("#new-trip"), ...examples.querySelectorAll("button")]) {
    control.disabled = value;
  }
}

function selected(itinerary) {
  return itinerary?.verdicts.find(
    (verdict) => itinerary.recommended?.[0] === verdict.flight_id && itinerary.recommended?.[1] === verdict.hotel_id,
  );
}

function renderItinerary(data) {
  const { itinerary, local_plan: local, trip } = data;
  if (!itinerary) return;
  const verdict = selected(itinerary);
  if (!verdict) {
    const notice = node("div", "", "empty");
    notice.append(node("div", "↗", "empty-icon"), node("h3", "No verified itinerary"), node("p", data.message));
    result.replaceChildren(notice);
    return;
  }

  const summary = node("div", "", "trip-summary");
  const route = node("div");
  const routeLabel = trip ? trip.origin_iata + " → " + trip.destination_iata : "Recommended itinerary";
  route.append(node("h3", routeLabel));
  if (trip) {
    const dates = monthDay.format(new Date(trip.outbound_date)) + " – " + monthDay.format(new Date(trip.return_date));
    route.append(node("p", dates + " · " + trip.adults + (trip.adults === 1 ? " adult" : " adults")));
  }
  const total = node("div", "", "price");
  total.append(node("strong", money(verdict.total_minor)), node("p", "Whole-party total"));
  summary.append(route, total);

  const priceRows = verdict.price_lines.map((line) => [priceLabels[line.category] || label(line.category), money(line.amount_minor)]);
  result.replaceChildren(summary, node("h4", "Price breakdown"), rows(priceRows));
  const options = local?.local_evidence?.options;
  const activity = options?.activities?.[0];
  const restaurant = options?.restaurants?.[0];
  const extras = [];
  if (activity) extras.push(["Activity", activity.name]);
  if (restaurant) extras.push(["Dining", restaurant.name]);
  if (local?.estimated_extras_minor != null) {
    const withinAllowance = local.budget_allowance_minor != null && local.estimated_extras_minor <= local.budget_allowance_minor;
    extras.push(["Optional extras estimate", money(local.estimated_extras_minor) + (withinAllowance ? " · within allowance" : " · separate")]);
  }
  if (extras.length) result.append(node("h4", "Local recommendations"), rows(extras));
  result.append(node("p", "Flight " + verdict.flight_id + " · Hotel " + verdict.hotel_id +
    (itinerary.backup ? " · Backup " + itinerary.backup.join(" / ") : ""), "result-note"));
}

function renderDetails() {
  const { itinerary, trip, local_plan: local, trace_id: traceId, repairs } = latestPlan || {};
  evidence.replaceChildren();
  if (config) {
    evidence.append(rows([
      ["Model", config.model],
      ["Preference store", config.memory === "postgres" ? "PostgreSQL" : "Process memory"],
      ["Travel sources", "Fixture data"],
    ]));
  }
  if (!itinerary) {
    evidence.append(node("h3", "Waiting for a completed plan"), node("p", "Send a trip request to see the agent stages, validation evidence and JSON."));
  } else {
    evidence.append(node("h3", "Agent workflow"), rows(stages), node("p", "Repair attempts: " + repairs));
    if (traceId) evidence.append(node("p", "OpenTelemetry trace ID: " + traceId));
    if (trip) {
      evidence.append(node("h3", "Request"), rows([
        ["Budget", money(trip.max_total_minor)],
        ["Carry-on per traveler", trip.carry_on_per_person],
        ["Dietary preferences", trip.dietary_preferences.join(", ") || "None"],
      ]));
    }
    evidence.append(node("h3", "Candidate verdicts"));
    if (itinerary.verdicts.length) {
      evidence.append(rows(itinerary.verdicts.map((verdict) => [
        verdict.flight_id + " / " + verdict.hotel_id,
        [verdict.status, verdict.total_minor == null ? "" : money(verdict.total_minor), ...verdict.reason_codes.map(label)].filter(Boolean).join(" · "),
      ])));
    } else {
      evidence.append(node("p", "The search did not return a candidate."));
    }
    const verdict = selected(itinerary);
    if (verdict?.verified_times.length) {
      evidence.append(node("h3", "Verified timing (UTC)"), rows(verdict.verified_times.map(
        ({ label: name, at }) => [label(name), utcTime.format(new Date(at))],
      )));
    }
    if (verdict?.evidence.length) {
      evidence.append(node("h3", "Price and transfer sources"), rows(verdict.evidence.map(
        (source) => [source.kind, source.reference],
      )));
    }
    if (local) {
      evidence.append(node("h3", "Local options"), rows([
        ["Forecast", local.local_evidence.forecast_source + " · " + label(local.weather_status)],
        ["Ranking", label(local.ranking_status)],
      ]));
    }
  }
  payload.textContent = latest ? JSON.stringify(latest, null, 2) : "No response yet.";
  copy.disabled = !latest;
  copy.textContent = "Copy JSON";
}

async function send(text) {
  if (pending || !text.trim()) return;
  input.value = "";
  input.style.height = "";
  message(text, "user");
  const working = message("Checking flights, stays and transfers…", "pending");
  setPending(true);
  try {
    const response = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: text, session_id: session }),
    });
    const data = await response.json();
    if (!response.ok) {
      message(data.error || "The demo could not complete this request.", "error");
      input.value = text;
      return;
    }
    message(data.message, "assistant");
    latest = data;
    if (data.itinerary) latestPlan = data;
    renderItinerary(data);
    renderDetails();
  } catch {
    message("The demo server could not be reached. Check the terminal and try again.", "error");
    input.value = text;
  } finally {
    working.remove();
    messages.scrollTop = messages.scrollHeight;
    setPending(false);
    if (!details.open && matchMedia("(pointer: fine)").matches) input.focus({ preventScroll: true });
  }
}

function showJson(visible) {
  evidence.hidden = visible;
  jsonPanel.hidden = !visible;
  evidenceButton.setAttribute("aria-pressed", String(!visible));
  jsonButton.setAttribute("aria-pressed", String(visible));
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  send(input.value);
});
input.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    form.requestSubmit();
  }
});
input.addEventListener("input", () => {
  input.style.height = "auto";
  input.style.height = Math.min(input.scrollHeight, 96) + "px";
});
function renderExamples(trips) {
  for (const { city, outbound, returning } of trips) {
    const button = node("button", "Try " + city, "example");
    button.type = "button";
    button.disabled = pending;
    button.addEventListener("click", () => {
      startTrip();
      send("Plan a trip for two adults from LHR to " + city + " from " + outbound + " to " + returning +
        ". Our budget is 750 EUR and each person needs one carry-on.");
    });
    examples.append(button);
  }
}
function startTrip() {
  session = crypto.randomUUID();
  latest = null;
  latestPlan = null;
  input.value = "";
  input.style.height = "";
  messages.replaceChildren(initialMessages.cloneNode(true));
  result.replaceChildren(emptyResult.cloneNode(true));
  renderDetails();
}

document.querySelector("#new-trip").addEventListener("click", () => {
  startTrip();
  input.focus({ preventScroll: true });
});
document.querySelector("#open-details").addEventListener("click", () => {
  renderDetails();
  showJson(false);
  details.showModal();
});
document.querySelector("#close-details").addEventListener("click", () => details.close());
details.addEventListener("click", (event) => {
  if (event.target !== details) return;
  const bounds = details.getBoundingClientRect();
  if (event.clientX < bounds.left) details.close();
});
evidenceButton.addEventListener("click", () => showJson(false));
jsonButton.addEventListener("click", () => showJson(true));
copy.addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(payload.textContent);
    copy.textContent = "Copied";
  } catch {
    const selection = window.getSelection();
    const range = document.createRange();
    range.selectNodeContents(payload);
    selection.removeAllRanges();
    selection.addRange(range);
    copy.textContent = "Selected";
  }
});

fetch("/api/config").then((response) => {
  if (!response.ok) throw new Error();
  return response.json();
}).then((data) => {
  config = data;
  renderExamples(config.demo_trips);
  document.querySelector("#runtime").textContent = config.model;
  renderDetails();
}).catch(() => {
  document.querySelector("#runtime").textContent = "Demo server unavailable";
});
