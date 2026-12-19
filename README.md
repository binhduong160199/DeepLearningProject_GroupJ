# Travel & Flight Logistics Agent — Group J

This project combines flight and hotel offers, local transport, weather, and travel preferences into an itinerary. Member 1 delivered the Coordinator, runtime integration, shared data contracts, and memory. Member 2 delivered the Flight & Hotel Search Agent, strict Responses API flight tool, fixture and Duffel test-mode flight providers, and destination hotel catalogs. Member 3 delivered airport transfers, weather, local activity and dining recommendations. Member 4 delivered deterministic itinerary validation, trace export configuration, and fixture evaluation. The integrated demo uses a real model with sample travel data for nine European cities.

## Quick start on Windows

Run these commands in **PowerShell** from the cloned repository, where `compose.yaml` and `requirements.txt` are located.

### What you need

- **[uv](https://docs.astral.sh/uv/getting-started/installation/)** to create the Python 3.12 environment and install dependencies.
- **[Docker Desktop with Docker Compose](https://docs.docker.com/desktop/setup/install/windows-install/)** to run PostgreSQL 17 for persistent traveler preferences.
- **[Ollama for Windows](https://docs.ollama.com/windows)** for local model inference. The tested model is `qwen3:4b-instruct-2507-q4_K_M`.
- **A web browser** for the HTML, CSS, and JavaScript frontend. The Python server serves the frontend directly, so there is no separate Node.js or npm setup.

The presentation demo uses Ollama for inference and labeled sample travel data for nine European destinations. Duffel and Langfuse credentials are optional.

### 1. Install the project dependencies

```powershell
if (-not (Test-Path '.venv\Scripts\python.exe')) { uv venv --python 3.12 }
uv pip install --python .venv/Scripts/python.exe -r requirements.txt
```

### 2. Start PostgreSQL and apply the migration

Open Docker Desktop and wait for it to start. The database uses local port `55432` by default.

```powershell
if (-not (Test-Path '.env')) { Copy-Item '.env.example' '.env' }
docker compose up -d --wait postgres
.\.venv\Scripts\python.exe -m app.db
```

The migration prints `Preference schema is ready.` when it succeeds. Keep the existing `.env` if you already configured the project.

### 3. Start Ollama and download the demo model

Open Ollama from the Windows Start menu, then run:

```powershell
ollama pull qwen3:4b-instruct-2507-q4_K_M
ollama list
```

If PowerShell cannot find `ollama`, reopen PowerShell or run `& "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe" pull qwen3:4b-instruct-2507-q4_K_M`. The web app defaults to the local Ollama endpoint at `127.0.0.1:11434`. If you have existing model overrides in your shell or `.env`, use the [Ollama settings below](#4-run-the-integrated-chat-with-ollama) to point the app to the local model.

### 4. Start the frontend

```powershell
.\.venv\Scripts\python.exe -m app.web --store postgres
```

Keep this terminal open and go to **[Travel Desk](http://127.0.0.1:8765/)**. Click **Try Lisbon** to check that the itinerary returns **€680** for two adults, then open **Run details** to show the validator evidence and response JSON. The other [presentation presets](#presentation-trips) cover eight more cities.

If another process is already using port 8765, stop the old server or start a fresh copy with `--port 8780` and open [port 8780](http://127.0.0.1:8780/). To run the web demo without Docker, omit `--store postgres`. Ollama still runs the agents, and preferences last until the app process stops.

## 1. Delivered components

### Member 1 — Trip Coordinator, runtime, and memory

- **Trip Coordinator** converts a conversation into validated trip updates. It asks for missing or ambiguous information, checks allowed routes and date order, and preserves the active trip across follow-ups.
- **LangGraph workflow** dispatches Search, Local Logistics, and Validation. It checks request IDs and revisions at each handoff, limits candidate counts, and uses at most one Validator-requested repair.
- **Session memory** retains the typed draft, the latest six user/assistant exchanges, bounded excerpts from older exchanges, and the most recent result. Session data lives in the current app process.
- **Postgres memory** saves baggage, hotel, dietary, and transport preferences by user. The app writes persistent preferences when the traveler uses `/remember`. Temporary trip details stay in the session.
- **Model and tracing foundation** provides an OpenAI-compatible Chat Completions adapter with typed response validation, timeouts, safe error messages, model token counts when supplied, and OpenTelemetry spans. Member 4 configures the exporter and Langfuse dashboard.
- **Integration tests and fixture adapters** let each teammate implement and test their own component against the shared contracts.

### Member 2 — Flight & Hotel Search Agent

- **Strict flight tool (`search_flights`)** registers a closed, `strict: True` Responses API tool schema (`FLIGHT_TOOL`) and validates emitted arguments locally before any provider call. Unexpected keys, string-encoded integers, invalid date order, unsupported airports, disallowed tool names, and disagreements with the active trip are rejected without calling the provider.
- **Search Agent & Responses API loop** (`app/agents/search.py`) dispatches only allowlisted tools (`search_flights`, `search_hotels`), preserves response items across tool turns, returns JSON-string `function_call_output` items with matching `call_id`, bounds tool rounds, and exposes `run_search(request, repair_hint=None) -> SearchResult` (aliased as `search`) for workflow injection.
- **Flight providers** include an offline fixture adapter (`app/providers/fixture_flights.py`) keyed by route, dates, and party size with a fixed clock, and a Duffel test-mode adapter (`app/providers/duffel.py`) with outbound/return slices, connect/read timeouts, bounded retries, `Decimal` EUR-cent normalization, airport-timezone fallback, `sandbox` provenance, and expiry refresh (`refresh_if_expired`).
- **Hotel catalog & filtering** (`app/tools/hotels.py`, `data/hotels/`) includes fictional hotels in all demo destinations with full-stay date coverage, `per_stay` / `per_night` / `per_traveler` fee bases, unknown mandatory fee visibility, room-capacity and amenity filtering, `late_check_in` repair support, and destination-timezone check-in cutoffs (including explicit next-calendar-date resolution for after-midnight cutoffs).
- **Shortlisting & pricing transparency** separates fare and mandatory baggage lines, multiplies per-traveler charges by covered travelers once, surfaces unknown required fees as `None` with `unknown_reason`, caps results at three flights and three hotels, and preserves an earlier arrival option when available.

### Member 3 — Local Logistics Agent

- **Transfers** choose scheduled routes and use city-specific airport buffers, hotel areas, and check-in cutoffs. Taxi alternatives and missing schedule data stay visible.
- **Weather and local options** use fixture or live Open-Meteo forecasts and destination catalogs to filter sample activities and restaurants by weather, schedule and dietary preferences.
- **Model-assisted ranking** chooses only IDs from the filtered options. The integrated chat displays evidence and the optional extras estimate for the recommended candidate.

### Member 4 — Validation, tracing, and evaluation

- **Itinerary validator** checks handoff revisions and candidate IDs, EUR pricing, whole-party totals, required price lines, duplicate line IDs, quote expiry, trip dates, room capacity, airport timing buffers, check-in cutoffs, and return-airport targets. It reports partial subtotals for unknown fees and ranks only complete candidates that meet hard constraints.
- **Evidence-backed verdicts** include price lines, source references, verified timestamps, stable reason codes, and repair hints. The chat clarifies that a verified itinerary is not a reservation.
- **OpenTelemetry tracing** configures OTLP/HTTP export to Langfuse from environment variables, records safe component/outcome/duration attributes, and maps model usage tokens when providers supply them. Tests use an in-memory exporter; prompts and personal details are excluded from span attributes.
- **Fixture evaluation** compares a one-pass baseline with a four-stage workflow that can repair once, using the same deterministic adapters and validator on 30 fixed-clock cases. Fixture scores use each variant’s expected result. The separate live benchmark across all demo cities measures model tokens, latency, and itinerary success.

## 2. Install and run

From PowerShell in the cloned repository with [uv](https://docs.astral.sh/uv/guides/install-python/) available:

```powershell
uv venv --python 3.12
uv pip install --python .venv/Scripts/python.exe -r requirements.txt
.\.venv\Scripts\python.exe -m app.cli --mode fixture --integrated
.\.venv\Scripts\python.exe -m app.local_demo --city madrid --require-team
.\.venv\Scripts\python.exe -m app.cli --mode search-demo
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m evals.run --mode fixture
.\.venv\Scripts\python.exe -m evals.score
```

If the repository already has a working `.venv`, start with `uv pip install`. The standalone `python` command is unnecessary. The development environment and local `.env` are Git-ignored.

**Coordinator repair demo (`--mode fixture` without `--integrated`).** Two adults travel London–Lisbon from March 10 to March 13, 2027 on sample data. Candidate A costs €770 with baggage, hotel and the required transfers. The €750 budget rules it out. The graph retries with `earlier_arrival` and recommends B at €680. A follow-up changes the active budget to €700. A fresh session recalls the saved vegetarian preference. The sample supports that route, date range and party size. Supply your own adapters and route configuration to cover more trips.

**Validation and tracing.** A verified itinerary is not a reservation. The CLI reports a verified itinerary and structured evidence; booking is not implemented. To enable Langfuse export, set the two Langfuse keys in `.env`, then run the CLI or chat normally. The standard OTLP/HTTP endpoint and Basic authorization header are derived by `app.observability.configure_tracing`. For a standard OTLP/HTTP collector, set `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` to the full trace endpoint, for example `http://127.0.0.1:4318/v1/traces`. Look for the four `agent.*` spans and the three model roles in the `trip.request` trace.

**Fixture evaluation.** `python -m evals.run --mode fixture` reads `evals/cases.jsonl` and writes `evals/results_fixture.csv`. It records the 30-case single-agent and four-stage runs, fixed clocks, variant outcomes, latency, unknown-price handling, and explicit limits (six stage calls, one repair, 45 seconds). `python -m evals.score` reports task success, hard-constraint violations, unknown handling, median/p95 latency, sample count, and missing model-token usage. Since fixture mode does not call a model, token counts are intentionally blank.

**Expected search demo (`--mode search-demo`).** Prints the strict `search_flights` tool schema and runs `run_search` on the London–Lisbon trip, comparing offer `B` (€340 fare + €0 included carry-on = €340) against offer `A` (€300 fare + €80 party carry-on = €380) and offer `C` (€280 fare + unknown carry-on fee), alongside shortlisted Lisbon catalog hotels (`H1` €300, `H2` €320 with next-day 01:30 cutoff, `H4` €390). To smoke-test Duffel sandbox mode instead of fixtures, set `DUFFEL_ACCESS_TOKEN` in `.env` and run `.\.venv\Scripts\python.exe -m app.cli --mode search-demo --search-provider duffel`.

## 3. Use Postgres

Start Docker Desktop, then run:

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
docker compose up -d --wait postgres
.\.venv\Scripts\python.exe -m app.db
.\.venv\Scripts\python.exe -m app.cli --mode fixture --store postgres --user demo-user
```

The development service listens on localhost, port `55432` by default. Change the matching port and connection URL in `.env` if you choose a different port. The migration creates `user_preferences`. Running the demo again prints the saved profile before planning. Use a disposable user ID for demos. The Compose volume retains preferences between restarts.

## 4. Run the integrated chat with Ollama

Start Ollama and run these commands from the cloned repository. If PowerShell cannot find `ollama`, reopen PowerShell after installation or use the executable under `$env:LOCALAPPDATA\Programs\Ollama`.

```powershell
ollama pull qwen3:4b-instruct-2507-q4_K_M
$env:MODEL_BASE_URL = 'http://127.0.0.1:11434/v1'
$env:MODEL_API_KEY = 'ollama'
$env:MODEL_NAME = 'qwen3:4b-instruct-2507-q4_K_M'
$env:MODEL_JSON_MODE = '1'
.\.venv\Scripts\python.exe -m app.cli --mode chat --integrated --store postgres --user presentation-demo
```

Integrated chat calls the model for Coordinator intake, Search tool input generation, and Local Logistics ranking. Search sends the flight tool's closed schema using strict `response_format`, checks the resulting values against the active trip, and passes those arguments to `search_flights`. The Validator independently checks the offers, amounts and timing. For a course or cloud model, substitute its API prefix, key and model ID. That endpoint must support strict JSON Schema for integrated Search. `MODEL_JSON_MODE` controls plain JSON mode for Coordinator intake and Local Logistics ranking. [Ollama structured outputs](https://docs.ollama.com/capabilities/structured-outputs)

Run three measured chats per city with real model inference and fixture travel data. The benchmark reports candidate IDs, verified costs, per-run latency and token usage. A failed result or missing token evidence gives a nonzero exit code.

```powershell
.\.venv\Scripts\python.exe -m evals.live_smoke --repetitions 3
```

Try these messages in order:

1. `Plan a trip for two adults from LHR to Lisbon from 2027-03-10 to 2027-03-13. Our budget is 750 EUR and each person needs one carry-on.`
2. `Reduce the budget to 700 EUR.`
3. `/remember I prefer vegetarian meals.`
4. `/new`, followed by the initial trip request again.
5. `/quit`.

`/new` starts a new session for the same local demo identity. Use a different `--user` to demonstrate profile isolation. The CLI identity is supplied by the local caller. A future web app should supply an authenticated identity from server context. The integrated demo uses sample prices, hotel availability, schedules and forecasts. Duffel sandbox can run separately with a test token. The live weather adapter in `app/tools/weather.py` covers dates inside the forecast window. The project prepares itineraries and does not make reservations or payments.

### Browser presentation demo

Launch the web app using the [Windows quick start](#quick-start-on-windows). Choose any **Try …** preset listed below, then send a budget follow-up. **Run details** in the top-right corner opens the latest plan’s agent steps, candidate verdicts, timing and sources. **Response JSON** shows the structured backend response and has a copy button. Use **New trip** to start a fresh conversation with the same browser preference profile. To demonstrate persistent preferences, send `/remember I prefer vegetarian meals.`, then try the next trip.

The web demo runs on loopback. With no model settings in `.env` or the shell, it uses Ollama on port 11434 with `qwen3:4b-instruct-2507-q4_K_M`. Omit `--store postgres` for temporary preferences in memory. An optional `--port` changes the web port. The interface uses locally stored assets and the same fixture travel data as integrated CLI chat.

#### Presentation trips

Each preset is a round trip from London Heathrow (LHR) for two adults with one carry-on each and a €750 total budget. Dates, prices, schedules and forecasts are synthetic fixtures. Destination, hotel, transfer and local-option catalogs live in `data/`. Flight offers live under `tests/fixtures/flights/`. PostgreSQL stores traveler preferences.

| Destination | Dates in 2027 | Expected total |
| --- | --- | ---: |
| Lisbon, Portugal (LIS) | March 10–13 | €680 |
| Madrid, Spain (MAD) | April 14–17 | €672 |
| Paris, France (CDG) | May 12–15 | €667 |
| Rome, Italy (FCO) | June 9–12 | €662 |
| Barcelona, Spain (BCN) | May 26–29 | €611 |
| Amsterdam, Netherlands (AMS) | May 5–8 | €670 |
| Berlin, Germany (BER) | June 16–19 | €602 |
| Vienna, Austria (VIE) | June 23–26 | €651 |
| Athens, Greece (ATH) | July 7–10 | €660 |

For example, the offline command `python -m app.local_demo --city rome --require-team` runs the full Rome fixture. Replace `rome` with another lowercase destination to run its scenario.

Hero photograph [Alfama by Miguel Vieira](https://commons.wikimedia.org/wiki/File:Alfama-CCBY.jpg), [CC BY 2.0](https://creativecommons.org/licenses/by/2.0/). The page crops and overlays the image.

## 5. Team handoff

| Owner |Callable / Entry Point | Read first |
| Member 1 | `TravelAssistant.handle_turn`, `plan_trip`, `build_workflow` | `app/contracts.py`, `app/workflow.py`, `app/service.py` |
| Member 2 | `run_search(request, repair_hint) -> SearchResult` (`app/agents/search.py`) | `app/tools/flights.py`, `app/tools/hotels.py`, `tests/fixtures/flights/`, `data/hotels/` |
| Member 3 | `local(request, search_result) -> tuple[LocalPlan, ...]` | `app/agents/local.py`, `app/tools/transfers.py`, `app/tools/weather.py`, `app/tools/local_options.py` |
| Member 4 | `validate(request, search_result, plans) -> ValidationResult` | `app/agents/validator.py`, `app/tools/validate_itinerary.py`, `app/observability.py`, and `app/telemetry.py` |

Import shared types from `app.contracts`. Implement each teammate’s own agent prompt, tools, adapters, and tests in their module. Use `build_workflow(your_search, your_local, your_validate).invoke` at the application entry point to inject the implementations. Keep the fixture path available for offline integration tests.

- **For Member 3:** Supported airports, timezones and hotel areas are listed in `data/destinations/*.json`. Flight arrival/departure timestamps and hotel `latest_check_in_at` cutoffs are offset-aware (after-midnight cutoffs resolve explicitly to `check_in_date + 1 day`).
- **For Member 4:** Flight and hotel offers include `SourceRef` provenance (`fixture`, `catalog`, `sandbox`), `expires_at` on flight quotes, separate `flight`/`baggage`/`hotel`/`hotel_fee` price lines, and explicit unknown-fee examples (`C` in flights, `H5`/`M5` in hotels) with `amount_minor=None` and `unknown_reason`.
- For the validator’s airport-target check, `TransferPlan.origin_iata` and `destination_iata` identify the airport boundary when applicable. Local Logistics should populate the arrival-side origin and return-side destination.

### Contract rules

- Copy `request_id` and `revision` from `TripRequest` to each `SearchResult`, `LocalPlan` and `ValidationResult`. Use stable flight and hotel IDs across stages.
- Store whole-party costs as integer EUR cents. Use `None` for an unknown amount and `0` for a confirmed zero. Provide a `SourceRef` with source kind, reference, retrieval time, and quote expiry where available.
- Use timezone-aware timestamps for arrivals, departures, and hotel check-in deadlines. Use calendar dates for the trip itself.
- Search returns at most three flights and three hotels. Local Logistics returns at most nine candidate combinations. Stay within those limits in the adapters.
- On the first search, `repair_hint` is `None`. On a single permitted retry, the Validator can ask for `earlier_arrival` or `late_check_in`. Return structured statuses or reason codes for unavailable data.
- The application checks its request deadline at stage boundaries. Providers and tools need their own network timeout and bounded retries. The Coordinator model call uses a timeout of at most 15 seconds per HTTP phase and makes one model request per turn.
- Member 2 demonstrates provider-enforced structured or constrained arguments for `search_flights`. Coordinator JSON intake is a separate model call and validates the returned object locally.

### Where to add tracing

Wrap tool calls in `with observe("tool.your_tool"):` using `app.telemetry.observe`. The runtime starts `trip.request` plus agent spans and emits a repair span if needed. Model spans map provider usage to `gen_ai.usage.input_tokens` and `gen_ai.usage.output_tokens` when supplied. The wrapper records component name, error type, and duration without raw provider error text. Configure the SDK/exporter via `app.observability.configure_tracing`; tests use an in-memory exporter. Keep prompts, credentials, personal details, and raw provider payloads out of trace attributes.

## 6. Run acceptance checks

Run all offline tests without provider credentials:

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

Run Member 2's component tests directly:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_flights.py tests/test_hotels.py -q
```

Run the opt-in live tests for the Responses API tool loop and constrained Chat Completions (defaults to local Ollama `http://localhost:11434/v1` with `llama3.1:8b`, or set `SEARCH_MODEL_BASE_URL`, `SEARCH_MODEL_API_KEY`, and `SEARCH_MODEL_NAME`):

```powershell
$env:RUN_LIVE_STRICT_TOOL_TEST = "1"
$env:SEARCH_MODEL_NAME = "qwen3:4b-instruct-2507-q4_K_M"
.\.venv\Scripts\python.exe -m pytest tests/integration/test_strict_tool_call.py -k test_opt_in_live_strict -v
Remove-Item Env:RUN_LIVE_STRICT_TOOL_TEST
```

The Postgres integration test skips unless `TEST_DATABASE_URL` is set. To run it against the development database:

```powershell
$env:TEST_DATABASE_URL = .\.venv\Scripts\python.exe -c "from dotenv import dotenv_values; print(dotenv_values('.env')['DATABASE_URL'])"
.\.venv\Scripts\python.exe -m pytest -q
Remove-Item Env:TEST_DATABASE_URL
```

The suite covers multi-turn updates, ambiguous-date clarification, saved preferences, cross-user isolation, invalid model responses, deadline and repair limits, stale handoffs, Postgres persistence, flight/baggage normalization (€300+€80 vs €340 included, unknown baggage fees, expired/non-EUR offers, airport-timezone fallback, Duffel timeout retries and expiry refresh), hotel catalog fee bases (`per_stay`, `per_night`, `per_traveler`), capacity/amenity filtering, after-midnight check-in cutoffs, and strict flight tool rejection paths. Model and Duffel tests use mocked responses by default; live smoke tests are opt-in.

## 7. Repository map

```text
app/
  cli.py                       Entry point for fixture demo, search demo, and terminal chat
  service.py                   TravelAssistant.handle_turn and plan_trip
  agents/coordinator.py        Validated draft updates and clarification
  agents/intake.py             Coordinator system prompt and structured intake
  agents/search.py             Search Agent, Responses API tool loop, and run_search
  agents/validator.py          Structured evidence-backed Validator entry point
  tools/flights.py             Strict FLIGHT_TOOL schema, validation, and flight shortlisting
  tools/hotels.py              Hotel catalog loader, fee normalization, and filtering
  tools/validate_itinerary.py  Whole-party cost, timing, coverage, and ranking checks
  observability.py             OTLP/HTTP and Langfuse trace exporter configuration
  providers/fixture_flights.py Offline fixture flight provider with fixed clock
  providers/duffel.py          Duffel test-mode offer-request provider and normalizer
  contracts.py                 Shared handoff models
  workflow.py                  LangGraph dispatch, limits, and repair
  model_client.py              OpenAI-compatible model adapter
  telemetry.py                 Shared OpenTelemetry span helper
  memory/                      Session and preference repositories
  db.py                        Initial migration command
  fixtures.py                  Temporary adapters used by the demo and tests
data/
  hotels/                      Seeded hotel catalogs for the demo destinations
migrations/                    Postgres schema
tests/
  test_validation.py          Member 4 feasibility and evidence tests
  test_tracing.py              Member 4 in-memory trace/export tests
  fixtures/flights/            Flight route, edge-case, and Duffel response fixtures
  integration/                 Strict Responses API tool-call integration tests
  test_member1.py              Member 1 coordinator and workflow tests
  test_chat.py                 Member 1 chat and model-client tests
  test_postgres.py             Member 1 Postgres preference persistence tests
  test_flights.py              Member 2 flight normalization, Duffel, and workflow tests
  test_hotels.py               Member 2 hotel catalog, fee, and check-in cutoff tests
evals/
  cases.jsonl                  Fixed-clock 30-case evaluation inputs
  run.py                       Single-agent vs four-stage fixture runner
  score.py                     Evaluation CSV metrics
  live_smoke.py                Full model-backed chat latency, tokens, and itinerary checks
  results_fixture.csv          Measured fixture run
```

[LangGraph Graph API](https://docs.langchain.com/oss/python/langgraph/graph-api) · [OpenAI function calling](https://developers.openai.com/api/docs/guides/function-calling) · [Duffel offer requests](https://duffel.com/docs/api/offer-requests/create-offer-request) · [LiteLLM JSON mode](https://docs.litellm.ai/docs/completion/json_mode) · [OpenTelemetry Python instrumentation](https://opentelemetry.io/docs/languages/python/instrumentation/)
