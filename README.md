# Travel & Flight Logistics Agent — Group J

This project combines flight and hotel offers, local transport, weather, and traveler preferences into a verified itinerary through a four-stage LangGraph workflow (`Coordinator -> Flight & Hotel Search -> Local Logistics -> Validator`, with at most one Validator-requested repair retry).

- **Member 1:** Coordinator, LangGraph runtime integration, shared data contracts, session and PostgreSQL preference memory, and web/CLI entry points.
- **Member 2:** Flight & Hotel Search Agent, strict Responses API flight tool, fixture and Duffel test-mode flight providers, and destination hotel catalogs.
- **Member 3:** Local Logistics Agent covering airport transfers, weather forecasts, and local activity and dining recommendations.
- **Member 4:** Deterministic itinerary validation, OpenTelemetry/Langfuse trace export configuration, and fixture evaluation.

The integrated demo uses a real model with labeled synthetic/fixture travel data for nine European cities. It prepares verified itineraries with structured evidence and does not make reservations or payments.

## Repository layout

- `app/` — Agents (`app/agents/`), LangGraph workflow (`app/workflow.py`), data contracts (`app/contracts.py`), memory stores (`app/memory/`), providers and tools (`app/providers/`, `app/tools/`), tracing (`app/observability.py`, `app/telemetry.py`), CLI (`app/cli.py`, `app/local_demo.py`), and web app (`app/web.py`, `app/web_static/`).
- `data/` — Synthetic destination, hotel, transfer, activity, dining, and `demo_trips.json` catalogs.
- `tests/` — Offline unit/integration tests and flight fixtures (`tests/fixtures/flights/`).
- `evals/` — 30-case deterministic fixture benchmark (`evals.run`, `evals.score`) and live model smoke benchmark (`evals.live_smoke`).
- `migrations/` — PostgreSQL preference schema (`001_preferences.sql`).
- `docs/member3-integration.md` — Local Logistics integration reference.

## Quick start on Windows

Run these commands in **PowerShell** from the repository root (where `compose.yaml` and `requirements.txt` are located). On macOS/Linux, use `.venv/bin/python`, `cp .env.example .env`, and `export VAR=...` instead of PowerShell syntax.

### What you need

- **[uv](https://docs.astral.sh/uv/getting-started/installation/)** to create the Python 3.12+ virtual environment and install dependencies.
- **[Docker Desktop with Docker Compose](https://docs.docker.com/desktop/setup/install/windows-install/)** to run PostgreSQL 17 for persistent traveler preferences (optional; omit `--store postgres` to use in-memory preferences).
- **[Ollama for Windows](https://docs.ollama.com/windows)** for local model inference. The tested model is `qwen3:4b-instruct-2507-q4_K_M`.
- **A web browser** for the HTML, CSS, and JavaScript frontend. The Python server serves all assets directly, so no Node.js or npm setup is required.

Duffel and Langfuse credentials are optional.

### 1. Install dependencies

```powershell
if (-not (Test-Path '.venv\Scripts\python.exe')) { uv venv --python 3.12 }
uv pip install --python .\.venv\Scripts\python.exe -r requirements.txt
```

If `.venv` already exists, start with `uv pip install`. Both `.venv` and `.env` are Git-ignored.

### 2. Start PostgreSQL and apply the migration (optional)

Start Docker Desktop and wait for it to be ready. PostgreSQL listens on `127.0.0.1:55432` by default (change both `POSTGRES_PORT` and `DATABASE_URL` in `.env` if you choose another port).

```powershell
if (-not (Test-Path '.env')) { Copy-Item '.env.example' '.env' }
docker compose up -d --wait postgres
.\.venv\Scripts\python.exe -m app.db
```

The migration creates `user_preferences` and prints `Preference schema is ready.` when it succeeds. Keep your existing `.env` if you already configured credentials. The Compose volume retains preferences across restarts.

### 3. Start Ollama and pull the demo model

Open Ollama from the Windows Start menu, then run:

```powershell
ollama pull qwen3:4b-instruct-2507-q4_K_M
ollama list
```

If PowerShell cannot find `ollama`, reopen PowerShell or run `& "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe" pull qwen3:4b-instruct-2507-q4_K_M`.

### 4. Start the web frontend

```powershell
.\.venv\Scripts\python.exe -m app.web --store postgres
```

Keep the terminal open and go to **[Travel Desk](http://127.0.0.1:8765/)**:

- Click **Try Lisbon** to verify that the itinerary returns **€680** for two adults, then send a budget follow-up (for example, `Reduce the budget to 700 EUR.`).
- Click **Run details** (top-right) to inspect agent stages, candidate verdicts, verified timing, sources, OpenTelemetry trace ID, and **Response JSON** (with **Copy JSON**).
- Click **New trip** to start a fresh conversation with the same browser preference profile. Send `/remember I prefer vegetarian meals.` before trying the next trip to demonstrate persistent preferences.
- The other eight presets are listed under [Presentation trips](#presentation-trips).

Notes:
- The web server runs on loopback with locally stored assets and defaults to Ollama at `http://127.0.0.1:11434/v1` with `qwen3:4b-instruct-2507-q4_K_M` when `MODEL_BASE_URL`, `MODEL_API_KEY`, and `MODEL_NAME` are unset. If you have overrides in `.env` or your shell, set them as shown in [Integrated terminal chat](#integrated-terminal-chat).
- If port `8765` is busy, pass `--port 8780` and open [http://127.0.0.1:8780/](http://127.0.0.1:8780/).
- Omit `--store postgres` to run without Docker (preferences stay in memory until the server stops).
- For local demos, the web server tracks a browser profile with an `HttpOnly` cookie (`groupj_traveler`). A production multi-user deployment should replace it with authenticated server-side user identity.

## Presentation trips

Each preset is a round trip from London Heathrow (`LHR`) for two adults with one carry-on each and a €750 total budget, backed by synthetic catalogs in `data/` and flight fixtures in `tests/fixtures/flights/`.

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

Run any city offline from the CLI by passing its lowercase city ID (for example, `rome`):

```powershell
.\.venv\Scripts\python.exe -m app.local_demo --city rome --require-team
```

`app.local_demo` also accepts `--ollama` (local Ollama) or `--live-model` (using `MODEL_BASE_URL`, `MODEL_API_KEY`, and `MODEL_NAME`) to test model-constrained flight search and local option ranking directly.

## CLI demos and terminal chat

### Offline CLI demos

These run without Ollama or Docker:

```powershell
.\.venv\Scripts\python.exe -m app.cli --mode fixture
.\.venv\Scripts\python.exe -m app.cli --mode fixture --integrated
.\.venv\Scripts\python.exe -m app.local_demo --city madrid --require-team
.\.venv\Scripts\python.exe -m app.cli --mode search-demo
```

- **Coordinator repair demo (`--mode fixture`):** Plans London–Lisbon (March 10–13, 2027) for two adults on sample data. Candidate `A` costs €770 with baggage, hotel, and required transfers, exceeding the €750 budget. The graph retries once with `earlier_arrival` and recommends `B` at €680. A follow-up lowers the budget to €700, and a fresh session recalls the saved vegetarian preference. Add `--store postgres --user demo-user` to test PostgreSQL persistence across runs (use a disposable `--user` ID).
- **Integrated offline demo (`--mode fixture --integrated`):** Runs the real Search, Local Logistics, and Validator modules against fixture flight and weather data.
- **Search demo (`--mode search-demo`):** Prints the strict `search_flights` tool schema and runs `run_search` on the Lisbon trip, comparing flight `B` (€340 fare + €0 included carry-on = €340) against `A` (€300 fare + €80 party carry-on = €380) and `C` (€280 fare + unknown carry-on fee), alongside Lisbon hotels (`H1` €300, `H2` €320 with next-day 01:30 cutoff, `H4` €390). To smoke-test Duffel sandbox mode instead of fixtures, set `DUFFEL_ACCESS_TOKEN` in `.env` and run:

```powershell
.\.venv\Scripts\python.exe -m app.cli --mode search-demo --search-provider duffel
```

Note: Demo trips use synthetic weather fixtures; the live Open-Meteo adapter in `app/tools/weather.py` covers dates inside the active forecast window.

### Integrated terminal chat

Unlike `app.web`, `app.cli --mode chat` requires explicit `MODEL_BASE_URL`, `MODEL_API_KEY`, and `MODEL_NAME` environment variables (in the shell or `.env`):

```powershell
$env:MODEL_BASE_URL = 'http://127.0.0.1:11434/v1'
$env:MODEL_API_KEY = 'ollama'
$env:MODEL_NAME = 'qwen3:4b-instruct-2507-q4_K_M'
$env:MODEL_JSON_MODE = '1'
.\.venv\Scripts\python.exe -m app.cli --mode chat --integrated --store postgres --user presentation-demo
```

Try these messages in order:

1. `Plan a trip for two adults from LHR to Lisbon from 2027-03-10 to 2027-03-13. Our budget is 750 EUR and each person needs one carry-on.`
2. `Reduce the budget to 700 EUR.`
3. `/remember I prefer vegetarian meals.`
4. `/new`, followed by the initial trip request again.
5. `/quit`

`/new` starts a new session for the same `--user` identity; pass a different `--user` value to demonstrate profile isolation.

Integrated chat calls the model for Coordinator intake, Search flight-argument generation, and Local Logistics ranking. Search sends `search_flights`'s closed schema using strict `response_format` ([Ollama structured outputs](https://docs.ollama.com/capabilities/structured-outputs)), verifies the emitted arguments against the active trip, and calls `search_flights`. The Validator independently checks offers, amounts, and timing. To use a course or cloud model, substitute its base URL, API key, and model ID (the endpoint must support strict JSON Schema for integrated Search; `MODEL_JSON_MODE` controls plain JSON mode for intake and local ranking).

## Tests, evaluations, and tracing

### Test suite

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

All offline tests run without external services. Three opt-in integration tests skip by default (`pytest -q -rs` shows the skip reasons):

- **PostgreSQL integration test (`tests/test_postgres.py`):** Set `TEST_DATABASE_URL` against a running database:
  ```powershell
  $env:TEST_DATABASE_URL = .\.venv\Scripts\python.exe -c "from dotenv import dotenv_values; print(dotenv_values('.env')['DATABASE_URL'])"
  .\.venv\Scripts\python.exe -m pytest tests/test_postgres.py -q
  Remove-Item Env:TEST_DATABASE_URL
  ```
- **Live strict-tool tests (`tests/integration/test_strict_tool_call.py`):** Set `RUN_LIVE_STRICT_TOOL_TEST=1` (uses `SEARCH_MODEL_BASE_URL`, `SEARCH_MODEL_API_KEY`, and `SEARCH_MODEL_NAME`, defaulting to local Ollama `llama3.1:8b`):
  ```powershell
  $env:RUN_LIVE_STRICT_TOOL_TEST = '1'
  $env:SEARCH_MODEL_NAME = 'qwen3:4b-instruct-2507-q4_K_M'
  .\.venv\Scripts\python.exe -m pytest tests/integration/test_strict_tool_call.py -k test_opt_in_live_strict -v
  Remove-Item Env:RUN_LIVE_STRICT_TOOL_TEST
  ```

### Fixture evaluation (offline)

```powershell
.\.venv\Scripts\python.exe -m evals.run --mode fixture
.\.venv\Scripts\python.exe -m evals.score
```

`evals.run --mode fixture` reads `evals/cases.jsonl` (30 cases) and writes `evals/results_fixture.csv`, recording `single-agent` and `four-agent` variant runs, fixed clocks, outcomes, latency, unknown-price handling, and explicit limits (6 stage calls, 1 repair, 45 seconds). `evals.score` prints task success, hard-constraint violations, unknown handling, median/p95 latency, sample count, and missing model-token counts (intentionally blank because fixture mode does not call a model).

### Live model smoke benchmark

Runs measured integrated chat workflows across all nine cities using real model inference and fixture travel data (27 runs at `--repetitions 3`). Requires `MODEL_BASE_URL`, `MODEL_API_KEY`, and `MODEL_NAME` in the shell or `.env`, reports candidate IDs, verified costs, latency, and token usage, and exits nonzero if any run fails or lacks token usage:

```powershell
.\.venv\Scripts\python.exe -m evals.live_smoke --repetitions 3
```

### Tracing (Langfuse / OTLP)

`app.observability.configure_tracing` configures OpenTelemetry OTLP/HTTP export automatically for `app.web`, `app.cli`, `app.local_demo`, and `evals.live_smoke`:

- **Langfuse:** Set `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` in `.env` (and `LANGFUSE_BASE_URL` if not using `https://cloud.langfuse.com`). The OTLP/HTTP endpoint and Basic authorization header are derived automatically.
- **Standard OTLP/HTTP collector:** Set `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` to the full trace URL (for example, `http://127.0.0.1:4318/v1/traces`), or set `OTEL_EXPORTER_OTLP_ENDPOINT` to the base collector URL.

In the `trip.request` trace, look for the four `agent.*` spans (`agent.coordinator`, `agent.search`, `agent.local`, `agent.validator`). Model-backed integrated runs (`app.web`, `app.cli --mode chat --integrated`, `evals.live_smoke`) also emit the three model spans (`model.coordinator.intake`, `model.search`, `model.local.rank`).

---

Hero photograph [Alfama by Miguel Vieira](https://commons.wikimedia.org/wiki/File:Alfama-CCBY.jpg), [CC BY 2.0](https://creativecommons.org/licenses/by/2.0/). The page crops and overlays the image.
