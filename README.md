# AstroAssist

BITS Pilani AIMLCZG521 Conversational AI, Group 63. AstroAssist is an observation scheduling assistant for a simulated observatory. This increment covers the telescope catalog, equipment checks, astronomy visibility, and a conversational browser interface.

## Run locally or in BITS Prayogshala

Use Python 3.11 or later with Flask, SQLite, and pytest. The demo uses synthetic data. It can run with Gemini or with the local rule-based parser.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m flask --app src.app run
```

Open http://127.0.0.1:5000. Startup creates and seeds `data/astroassist.db`. The optional settings in `.env.example` cover a different database path and a stable Flask signing key. The default key is generated at startup.

### Enable Gemini

1. Create a key for a free-tier project in [Google AI Studio](https://aistudio.google.com/apikey).
2. Copy `.env.example` to `.env` if you do not have one. Set `GEMINI_API_KEY` in the private `.env` or in the hosting environment. `GEMINI_MODEL` defaults to `gemini-3.5-flash-lite`.
3. Restart Flask with the command above. Run a prompt and check for the **Gemini** badge. **Rules** means the local parser handled that turn.

Google lists free standard input and output for this model, with project-specific limits. Use synthetic demo prompts because Google may use free-tier inputs and outputs to improve its products. [Model and pricing](https://aistudio.google.com/docs/models/gemini-3.5-flash-lite) · [Project rate limits](https://aistudio.google.com/docs/rate-limits)

## Try the demo

The demo clock is **5 Dec 2026 at 18:00 Asia/Kolkata (IST)**. All times in chat use that observatory timezone. The location labels in the original telescope catalog are sample metadata. The Phase I visibility windows and maintenance hours use one simulated observatory clock.

| Example prompts | Expected behavior |
| --- | --- |
| “Show operational optical telescopes” → “Select T03” → “Show me its specifications” | Lists reflectors and refractors, then remembers the Newtonian Reflector. |
| “Can it use a Radio Receiver?” after selecting T03 | Explains the equipment incompatibility. |
| “Is Research Telescope X available tonight at 9 PM for one hour?” → “What about at 9:30 PM?” | Rejects the maintenance overlap and passes the adjacent interval through the equipment check. |
| “Can I observe Jupiter tonight at 11 PM for one hour?” → “When can I see it?” | Rejects the first interval and suggests 20:00–21:00 IST using the remembered target and duration. |
| “Can I observe Moon tonight at 11:45 PM for one hour?” | Validates the full interval from 5 Dec 23:45 to 6 Dec 00:45 IST. |
| “Can I observe Jupiter on 05/12 at 9 PM for one hour?” → “December 5” | Requests an unambiguous date, then uses the time and duration already supplied. |
| “What is M42?” or “What targets are visible tonight?” | Resolves the Orion Nebula alias or lists the visible demo targets. |
| “What is PSR B0531+21?” → “Which telescopes can observe Crab Pulsar?” | Resolves the Crab Pulsar alias and shows radio telescopes T02 and T08. |
| “Can I see Crab Pulsar tomorrow at 7 PM for 90 minutes?” → “When can I see it?” | Rejects a request that crosses the gap in the 6 December visibility windows and suggests 20:00–21:30 IST. |

Use **New chat** to clear the visible conversation and start a fresh session. Use **Copy transcript** to save the conversation text. The browser starts a new conversation on page reload. Server memory lasts for one app process. Flask binds conversation IDs to a signed synthetic user cookie. Booking and reservation changes are pending the M3 and M4 integration.

## Architecture and integration

```mermaid
flowchart LR
    UI[Browser chat] --> API[Flask chat endpoint]
    API --> Context[User-scoped conversation state]
    API --> Gemini[Gemini function calling with a key]
    API --> Router[Local rules without a key]
    Gemini -->|Unavailable or invalid call| Router
    Gemini -->|Validated tool inputs| Handlers[Shared Python handlers]
    Router -->|Parsed intent and fields| Handlers
    Handlers --> M1[Telescope catalog and equipment rules]
    Handlers --> M2[Target catalog and visibility rules]
    Handlers -->|Successful read result| Gemini
    M1 --> DB[(SQLite)]
    M2 --> DB
```

- **M1 scope** covers the Flask endpoint and browser UI plus telescope selection, specifications, search, and equipment and maintenance checks.
- **M2 scope** covers targets and aliases, visibility, alternative times, slot parsing, and conversation context. Both chat paths reuse the same Python checks and SQLite data.
- **M3 and M4 integration** uses the same service results and SQLite rules during booking and rescheduling. Stable keys are the existing integer telescope IDs (for example, `3` is displayed as `T03`) and text target IDs such as `jupiter`.

`POST /api/chat` takes `{"message": "..."}` plus an optional existing `session_id`. Send that ID back with the same cookie on later turns. Responses include `success`, `module`, `status`, `message`, `data`, and `session_id`. Rejections also include an `error_code`. Conversation outcomes use HTTP 200, including clarifications and expected business rejections. Malformed requests, unknown sessions, and database failures use HTTP errors.

With a key, Gemini receives the current message, demo clock, saved fields, and up to four recent turns. It selects one declared function with typed arguments. The backend looks up names, validates the requested interval, and runs the shared handler. Gemini can phrase a successful read result using that tool's response. Python supplies clarification and rejection messages and owns the status, structured data, and all SQLite decisions. A failed tool-selection request falls back to the rules for that turn. A failed wording request keeps the original local reply. Successful tool calls do not create bookings on this branch.

Chat turn responses include `orchestration` (`gemini` or `rules`). `GET /api/health` reports the last observed Gemini status as `available` or `unavailable`, `untested` before the first model request, or `disabled` without a key. Checking health does not send a model request. A successful Gemini turn can use two API requests.

Inside Python, handlers receive a `ChatRequest` with the server-resolved user, intent, and entities. Resolved dates and times are Python `date` and `time` values, durations are integer minutes, and targets and telescopes use their stable IDs. Values returned to the browser use ISO timestamps in the observatory timezone.

| Service | Contract |
| --- | --- |
| `check_equipment(telescope_id, requirements, start_utc, end_utc, connection=db)` | Pass an `EquipmentRequirements` with equipment names and an optional target category. The result checks catalog status, equipment, and maintenance. Omit both times for a catalog-only check. |
| `check_visibility(target_id, start_utc, end_utc, connection=db)` | Checks continuous visibility across the full requested interval. Both checks return `RuleResult.ok` and a stable error code on failure. |
| `find_visibility_windows(target_id, Interval(start, end), connection=db)` | Returns the ordered continuous windows inside the search range. Booking can pass each candidate through its shared validator. |

Use timezone-aware datetimes at the service boundary and the caller's SQLite connection for checks inside a booking transaction. `Interval.sql_bounds()` supplies the canonical UTC text format for SQL comparisons. Stored intervals are half-open, so an observation may end exactly when visibility ends, and a maintenance period may end exactly when an observation starts.

## Tests and evidence

```bash
python -m pytest -q
```

The tests use fresh SQLite files, a fixed clock, and the Flask test client. The Gemini tests simulate provider responses without access to the network. For the final Phase I evidence, record actual transcripts and Prayogshala screenshots against the integrated app and include the tested commit, individual contributions, and AI assistance disclosures in the report.
