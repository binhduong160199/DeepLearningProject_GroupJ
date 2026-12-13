# Travel & Flight Logistics Agent — Group J

This project combines flight and hotel offers, local transport, weather, and travel preferences into an itinerary. Member 1 owns the Coordinator, runtime integration, shared data contracts, and memory. The app includes a credential-free fixture demo and a terminal chat that can use the course model endpoint. Both currently use fixture offers and sample local plans.

## 1. What Member 1 delivered

- **Trip Coordinator** converts a conversation into validated trip updates. It asks for missing or ambiguous information, checks allowed routes and date order, and preserves the active trip across follow-ups.
- **LangGraph workflow** dispatches Search, Local Logistics, and Validation. It checks request IDs and revisions at each handoff, limits candidate counts, and uses at most one Validator-requested repair.
- **Session memory** retains the typed draft, the latest six user/assistant exchanges, bounded excerpts from older exchanges, and the most recent result. Session data lives in the current app process.
- **Postgres memory** saves baggage, hotel, dietary, and transport preferences by user. The app writes persistent preferences when the traveler uses `/remember`. Temporary trip details stay in the session.
- **Model and tracing foundation** provides an OpenAI-compatible Chat Completions adapter with typed response validation, timeouts, safe error messages, model token counts when supplied, and OpenTelemetry spans. Member 4 configures the exporter and Langfuse dashboard.
- **Integration tests and fixture adapters** let each teammate implement and test their own component against the shared contracts.

## 2. Install and run

From PowerShell in the cloned repository with [uv](https://docs.astral.sh/uv/guides/install-python/) available:

```powershell
uv venv --python 3.12
uv pip install --python .venv/Scripts/python.exe -r requirements.txt
.\.venv\Scripts\python.exe -m app.cli --mode fixture
.\.venv\Scripts\python.exe -m pytest -q
```

If the repository already has a working `.venv`, start with `uv pip install`. The standalone `python` command is unnecessary. The development environment and local `.env` are Git-ignored.

**Expected demo.** Two adults travel London–Lisbon from March 10 to March 13, 2027 on sample data. Candidate A costs €770 with baggage, hotel and the required transfers. The €750 budget rules it out. The graph retries with `earlier_arrival` and recommends B at €680. A follow-up changes the active budget to €700. A fresh session recalls the saved vegetarian preference. The sample supports that route, date range and party size. Supply your own adapters and route configuration to cover more trips.

## 3. Use Postgres

Start Docker Desktop, then run:

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
docker compose up -d --wait postgres
.\.venv\Scripts\python.exe -m app.db
.\.venv\Scripts\python.exe -m app.cli --mode fixture --store postgres --user demo-user
```

The development service listens on localhost, port `55432` by default. Change the matching port and connection URL in `.env` if you choose a different port. The migration creates `user_preferences`. Running the demo again prints the saved profile before planning. Use a disposable user ID for demos. The Compose volume retains preferences between restarts.

## 4. Run the chat with the course model

Add the following settings to your existing `.env`, using the URL, model ID, and key supplied for your course account. `MODEL_BASE_URL` is the base URL up to the API prefix advertised by the provider. The client appends `/chat/completions`. Set `MODEL_JSON_MODE=0` if the course endpoint rejects the optional JSON-mode parameter. Local validation still applies.

```dotenv
MODEL_BASE_URL=
MODEL_API_KEY=
MODEL_NAME=
MODEL_JSON_MODE=1
```

```powershell
.\.venv\Scripts\python.exe -m app.cli --mode chat --store postgres --user demo-user
```

Try these messages in order:

1. `Plan a trip for two adults from LHR to Lisbon from 2027-03-10 to 2027-03-13. Our budget is 750 EUR and each person needs one carry-on.`
2. `Reduce the budget to 700 EUR.`
3. `/remember I prefer vegetarian meals.`
4. `/new`, followed by the initial trip request again.
5. `/quit`.

`/new` starts a new session for the same local demo identity. Use a different `--user` to demonstrate profile isolation. The CLI identity is supplied by the local caller. A future web app should supply an authenticated identity from server context. The app uses the model for intake and uses the selected adapters for travel data. Fixture prices are displayed as sample data.

## 5. Team handoff

| Owner | Implement this callable | Read first |
| --- | --- | --- |
| Member 2 | `search(request, repair_hint) -> SearchResult` | `TripRequest`, `Repair`, `FlightOffer`, `HotelOffer` and sample `search` in `app/fixtures.py` |
| Member 3 | `local(request, search_result) -> tuple[LocalPlan, ...]` | `SearchResult`, `LocalPlan`, `TransferPlan` and sample `local` in `app/fixtures.py` |
| Member 4 | `validate(request, search_result, plans) -> ValidationResult` | `CandidateVerdict`, `ValidationResult`, sample `validate`, and `app/telemetry.py` |

Import shared types from `app.contracts`. Implement each teammate’s own agent prompt, tools, adapters, and tests in their module. Use `build_workflow(your_search, your_local, your_validate).invoke` at the application entry point to inject the implementations. Keep the fixture path available for offline integration tests.

### Contract rules

- Copy `request_id` and `revision` from `TripRequest` to each `SearchResult`, `LocalPlan` and `ValidationResult`. Use stable flight and hotel IDs across stages.
- Store whole-party costs as integer EUR cents. Use `None` for an unknown amount and `0` for a confirmed zero. Provide a `SourceRef` with source kind, reference, retrieval time, and quote expiry where available.
- Use timezone-aware timestamps for arrivals, departures, and hotel check-in deadlines. Use calendar dates for the trip itself.
- Search returns at most three flights and three hotels. Local Logistics returns at most nine candidate combinations. Stay within those limits in the adapters.
- On the first search, `repair_hint` is `None`. On a single permitted retry, the Validator can ask for `earlier_arrival` or `late_check_in`. Return structured statuses or reason codes for unavailable data.
- The application checks its request deadline at stage boundaries. Providers and tools need their own network timeout and bounded retries. The Coordinator model call uses a timeout of at most 15 seconds per HTTP phase and makes one model request per turn.
- Member 2 demonstrates provider-enforced structured or constrained arguments for `search_flights`. Coordinator JSON intake is a separate model call and validates the returned object locally.

### Where to add tracing

Wrap tool calls in `with observe("tool.your_tool"):` using `app.telemetry.observe`. The runtime starts `trip.request` plus agent spans and emits a repair span if needed. The Coordinator’s model span adds `gen_ai.usage.input_tokens` and `gen_ai.usage.output_tokens` when the provider supplies them. The wrapper records error type without raw provider error text. Member 4 should install the OpenTelemetry SDK/exporter and configure it before running the app or benchmark. Keep prompts, credentials, personal details, and raw provider payloads out of trace attributes.

## 6. Run acceptance checks

Run tests without provider credentials with `.\.venv\Scripts\python.exe -m pytest -q`. The Postgres integration test skips unless `TEST_DATABASE_URL` is set. To run it against the development database:

```powershell
$env:TEST_DATABASE_URL = .\.venv\Scripts\python.exe -c "from dotenv import dotenv_values; print(dotenv_values('.env')['DATABASE_URL'])"
.\.venv\Scripts\python.exe -m pytest -q
Remove-Item Env:TEST_DATABASE_URL
```

The suite covers multi-turn updates, ambiguous-date clarification, saved preferences, cross-user isolation, invalid model responses, deadline and repair limits, stale handoffs, and Postgres persistence. Model tests use mocked provider responses. A live smoke test requires the course credentials in `.env`.

## 7. Repository map

```text
app/
  cli.py                  Entry point for the fixture demo and terminal chat
  service.py              TravelAssistant.handle_turn and plan_trip
  agents/coordinator.py   Validated draft updates and clarification
  agents/intake.py        System prompt and structured intake
  contracts.py            Shared handoff models
  workflow.py             LangGraph dispatch, limits, and repair
  model_client.py         OpenAI-compatible model adapter
  telemetry.py            Shared OpenTelemetry span helper
  memory/                 Session and preference repositories
  db.py                   Initial migration command
  fixtures.py             Temporary adapters used by the demo and tests
migrations/               Postgres schema
tests/                    Member 1 acceptance and integration tests
```

[LangGraph Graph API](https://docs.langchain.com/oss/python/langgraph/graph-api) · [LiteLLM JSON mode](https://docs.litellm.ai/docs/completion/json_mode) · [OpenTelemetry Python instrumentation](https://opentelemetry.io/docs/languages/python/instrumentation/)
