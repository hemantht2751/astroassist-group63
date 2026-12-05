# AstroAssist

BITS Pilani AIMLCZG521 Conversational AI, Group 63. AstroAssist is an observation scheduling assistant for a simulated observatory. This increment covers the telescope catalog, equipment checks, astronomy visibility, and a conversational browser interface.

## Run locally or in BITS Prayogshala

Use Python 3.11 or later with Flask, SQLite, and pytest. The demo uses synthetic data and runs without a model, API key, or external data service.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m flask --app src.app run
```

Open http://127.0.0.1:5000. Startup creates and seeds `data/astroassist.db`. The optional settings in `.env.example` cover a different database path and a stable Flask signing key. The default key is generated at startup.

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
    API --> Router[Intent and entity routing]
    Router --> Context[User-scoped conversation state]
    Router --> M1[Telescope catalog and equipment rules]
    Router --> M2[Target catalog and visibility rules]
    M1 --> DB[(SQLite)]
    M2 --> DB
```

- **M1 scope** covers the Flask endpoint and browser UI plus telescope selection, specifications, search, and equipment and maintenance checks.
- **M2 scope** covers targets and aliases, visibility, alternative times, slot parsing, and conversation context. The rule-based parser keeps the supported demo language predictable and asks for clarification on ambiguous input.
- **M3 and M4 integration** uses the same service results and SQLite rules during booking and rescheduling. Stable keys are the existing integer telescope IDs (for example, `3` is displayed as `T03`) and text target IDs such as `jupiter`.

`POST /api/chat` takes `{"message": "..."}` plus an optional existing `session_id`. Send that ID back with the same cookie on later turns. Responses include `success`, `module`, `status`, `message`, `data`, and `session_id`. Rejections also include an `error_code`. Conversation outcomes use HTTP 200, including clarifications and expected business rejections. Malformed requests, unknown sessions, and database failures use HTTP errors.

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

The tests use fresh SQLite files, a fixed clock, and the Flask test client. They cover setup, telescope follow-ups, compatibility, maintenance, full-interval visibility, midnight, alternatives, input recovery, and session isolation. For the final Phase I evidence, record actual transcripts and Prayogshala screenshots against the integrated app and include the tested commit, individual contributions, and AI assistance disclosures in the report.
