# Local Logistics integration

Run these commands from the repository root with the project environment selected.
Each offline command uses the destination catalogs, synthetic weather and the recorded flight offers.

| Command | Evidence |
| --- | --- |
| `python -m app.cli --mode fixture --integrated` | Coordinator, revised request, saved preference in a fresh session, Search, Local and validation |
| `python -m app.local_demo` | Lisbon verdicts, backup and full evidence for the recommendation |
| `python -m app.local_demo --city madrid` | Madrid scenario |
| `python -m app.local_demo --city paris` | Paris scenario |
| `python -m app.local_demo --city rome` | Rome scenario |
| `python -m app.local_demo --city barcelona` | Barcelona scenario |
| `python -m app.local_demo --city amsterdam` | Amsterdam scenario |
| `python -m app.local_demo --city berlin` | Berlin scenario |
| `python -m app.local_demo --city vienna` | Vienna scenario |
| `python -m app.local_demo --city athens` | Athens scenario |
| `python -m app.local_demo --require-team` | Fail if the Member 4 validator is unavailable |
| `python -m app.local_demo --live-model` | Constrain flight tool inputs and rank local options with the configured model |
| `python -m app.local_demo --ollama` | Local Ollama on port 11434 using MODEL_NAME or the default Qwen3 demo model |
| `python -m app.cli --mode chat --integrated` | Real model for intake, structured flight search and local ranking, with fixture travel data |
| `python -m pytest -q -rs` | Offline tests and reasons for optional skips |

The original CLI defaults remain unchanged. Live model mode needs MODEL_BASE_URL, MODEL_NAME and MODEL_API_KEY via the environment or an ignored local .env. Never commit credentials. Live demo mode returns failure if no ranking succeeds or any attempted call uses a fallback. Model selection ranks only supplied identifiers. Python retains authority over cost, availability, dietary evidence and transfer timing. No bookings occur.

## Handoff

Use integrated_graph(validator=handler) for an explicit Member 4 callable accepting request, search and plans and returning ValidationResult. Discovery also recognizes validate or validate_itinerary in app.agents.validator and validate_itinerary in app.tools.validate_itinerary. Until then local_validation.validate_fixtures is a separate offline cross-check with a frozen quote clock. It does not replace Member 4's final validation, evaluation or trace export.

The graph accepts up to three offers of each type and nine pairs. Both directions include source-backed party prices in EUR cents. Only primary costs enter totals. A taxi alternative is excluded for public_only. Missing or stale schedules are distinguished from a missed departure. Late arrival, missing prices and incomplete fee data remain explicit. A repair hint from the team validator can trigger the graph's single retry.

Local evidence contains one sample day, activity and restaurant windows, source labels, uncertain dietary tags, the 30-minute planning gap and weather coverage. Same-area matching approximates proximity. The first pair's estimate is separate from the logistics total. Only an explicit user allowance enters that total. The Lisbon fixture should recommend B/H1 at EUR 680 and B/H2 at EUR 700 as backup. A/H1 costs EUR 770. A/H4 misses check-in. C has an unknown baggage fee.
