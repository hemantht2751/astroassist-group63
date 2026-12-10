# AstroAssist

BITS Pilani AIMLCZG521 Conversational AI, Group 63. AstroAssist is an observation scheduling assistant for a simulated observatory. The browser chat covers telescope search, equipment checks, visibility, booking, and saved reservation management.

## Run locally or in BITS Prayogshala

Use Python 3.11 or later with Flask, SQLite, and pytest. The demo uses synthetic data. It can run with Gemini or with the local rule-based parser.

### macOS / Linux (and BITS Prayogshala)

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m flask --app src.app run
```

### Windows (PowerShell)

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m flask --app src.app run
```

*(If PowerShell blocks script execution, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once, or use Command Prompt below.)*

### Windows (Command Prompt)

```cmd
py -3 -m venv .venv
.venv\Scripts\activate.bat
python -m pip install -r requirements.txt
python -m flask --app src.app run
```

Open http://127.0.0.1:5000. Startup creates and seeds `data/astroassist.db` and upgrades existing reservation tables in place.

### Enable Gemini

1. Create a key for a free-tier project in [Google AI Studio](https://aistudio.google.com/apikey).
2. Copy `.env.example` to `.env` (`cp .env.example .env` on macOS/Linux, or `copy .env.example .env` on Windows) if you do not have one. Set `GEMINI_API_KEY` in the private `.env` or in the hosting environment. `GEMINI_MODEL` defaults to `gemini-3.5-flash-lite`.
3. Restart Flask with the command above. Run a prompt and check for the **Gemini** badge. **Rules** means the local parser handled that turn.

Google lists free standard input and output for this model, with project-specific limits. Use synthetic demo prompts because Google may use free-tier inputs and outputs to improve its products. [Model and pricing](https://aistudio.google.com/docs/models/gemini-3.5-flash-lite) · [Project rate limits](https://aistudio.google.com/docs/rate-limits)

## Try the demo

The demo clock is **11 Dec 2026 at 18:00 Asia/Kolkata (IST)**. All times in chat use that observatory timezone. The location labels in the original telescope catalog are sample metadata. The Phase I visibility windows and maintenance hours use one simulated observatory clock.

| Example prompts | Expected behavior |
| --- | --- |
| “Show operational optical telescopes” → “Select T03” → “Show me its specifications” | Lists reflectors and refractors, then remembers the Newtonian Reflector. |
| Ask for operational optical telescopes, click **Select T03**, then click **Book Moon**. | Opens targets observable with T03 directly. Choosing the Moon continues the same booking draft. |
| “Can it use a Radio Receiver?” after selecting T03 | Explains the equipment incompatibility. |
| “Is Research Telescope X available tonight at 9 PM for one hour?” → “What about at 9:30 PM?” | Rejects the maintenance overlap and passes the adjacent interval through the equipment check. |
| “Can I observe Jupiter tonight at 11 PM for one hour?” → “When can I see it?” | Rejects the first interval and suggests 20:00–21:00 IST using the remembered target and duration. |
| “Can I observe Moon tonight at 11:45 PM for one hour?” | Validates the full interval from 11 Dec 23:45 to 12 Dec 00:45 IST. |
| “Can I observe Jupiter on 11/12 at 9 PM for one hour?” → “December 11” | Requests an unambiguous date, then uses the time and duration already supplied. |
| “What is M42?” or “What targets are visible tonight?” | Resolves the Orion Nebula alias or lists the visible demo targets. |
| “What is PSR B0531+21?” → “Which telescopes can observe Crab Pulsar?” | Resolves the Crab Pulsar alias and shows radio telescopes T02 and T08. |
| “Can I see Crab Pulsar tomorrow at 7 PM for 90 minutes?” → “When can I see it?” | Rejects a request that crosses the gap in the 12 December visibility windows and suggests 20:00–21:30 IST. |
| “Book Crab Pulsar on T08” → “6:30 PM” | Uses the target's next observing night, 12 December, and prepares a one-hour slot. An explicit date takes precedence. |
| “Book Orion Nebula” → “Select T05” → “8:30 PM” → “Demo Observer” | Uses a one-hour default when you give only a start time. The request conflicts with the seeded T05 reservation from 20:00 to 21:00 IST. |
| “Book Jupiter on T03 at 9 PM with Radio Receiver” → “Use CCD Camera instead” | Rejects the unsupported accessory, then shows compatible telescope choices for the corrected equipment. |
| “Book Moon on T03” → “Tonight” → “12 AM” | Treats midnight as the start of 12 December and keeps that date in the draft. |
| After that conflict, ask “Any other telescope available at the same time?” → “Select T01” → “Confirm booking” | Keeps the target, interval, and observer. Shows bookable alternatives, previews the selected telescope, and saves the reservation after confirmation. Use “Discard draft” to abandon a preview. |
| “Simulate booking Jupiter on T03 tonight at 9 PM for one hour under Demo Observer” | Checks the proposed booking and returns a simulation result without saving it. |
| “Book Jupiter on T03 at 8 PM under Demo Observer” → **Confirm booking** → **My bookings** | Saves an owned reservation and shows it with its ID, time, and status. You can open it with “View reservation” followed by the ID. |
| Click **Reschedule** → “Show available slots” | Searches the saved reservation's telescope and target using the booked duration. The move stays pending. |
| Click **Reschedule** on that booking → “8:30 PM” or “8:30 PM–9:30 PM” → **Confirm reschedule** | Reviews the old and new time, then moves the booking to 8:30–9:30 PM IST with the same ID. |
| Click **Reschedule** → “11 PM” → “What about 9:30 PM?” | Rejects the slot outside Jupiter’s visibility and keeps the original booking. The follow-up can prepare a new time. |
| Click **Cancel** → **Confirm cancellation** | Marks the booking as cancelled and frees its time. **Discard change** leaves the booking as it was. |

Use **New chat** to start a fresh conversation and **Copy transcript** to save the conversation text. Chat drafts live in Flask memory. Confirmed reservations live in SQLite and follow the signed demo identity in the browser cookie across new conversations. Earlier bookings and seeded reservations have no owner. They still block occupied slots and are excluded from **My bookings**.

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
    Handlers --> M1[Kalidindi Geeta Naga Sai Prabha: Telescope catalog and equipment rules]
    Handlers --> M2[Hemanth Tamarani: Target catalog and visibility rules]
    Handlers --> M3[Kommineni Greeshma: Booking drafts and confirmation]
    Handlers --> M4[Santhoshi Guttula: Saved reservation management]
    Handlers -->|Successful read result| Gemini
    M1 --> DB[(SQLite)]
    M2 --> DB
    M3 --> DB
    M4 --> DB
```

- **Kalidindi Geeta Naga Sai Prabha** covers the Flask endpoint and browser UI foundation plus telescope selection, specifications, search, and equipment and maintenance checks.
- **Hemanth Tamarani** covers targets and aliases, visibility, alternative times, slot parsing, conversation context, browser chat UI upgrades, and Gemini routing with local fallback. Both chat paths reuse the same Python checks and SQLite data.
- **Kommineni Greeshma** covers booking drafts, alternatives for a conflicting slot, dry runs, and confirmed writes. Booking carries requested equipment through the draft, telescope choices, and final SQLite write. The transaction checks equipment, visibility, and overlaps before saving.
- **Santhoshi Guttula** covers listing and viewing owned reservations, previewing changes, and confirming cancellation or rescheduling. A move changes the time while preserving the reservation ID, telescope, target, and observer. It reuses the booking checks and excludes its own row from the overlap check inside the write transaction.

`POST /api/chat` takes `{"message": "..."}` plus an optional existing `session_id`. Send that ID back with the same cookie on later turns. Responses include `success`, `module`, `status`, `message`, `data`, and `session_id`. Rejections also include an `error_code`. Conversation outcomes use HTTP 200, including clarifications and expected business rejections. Malformed requests, unknown sessions, and database failures use HTTP errors.

With a key, Gemini receives the current message, demo clock, saved fields, and up to four recent turns. It selects a declared tool. Python runs the shared handler and owns booking and reservation responses. For saved reservation management (**Santhoshi Guttula**), Python reads the reservation ID and proposed time from the user's message, checks ownership, and applies an update only after an explicit confirmation. Gemini can phrase successful telescope and astronomy results. A failed model request falls back to the local rules or the original local reply.

Chat turn responses include `orchestration` (`gemini` or `rules`). `GET /api/health` reports the last observed Gemini status as `available` or `unavailable`, `untested` before the first model request, or `disabled` without a key. Checking health does not send a model request. A successful Gemini turn can use two API requests.

Inside Python, handlers receive a `ChatRequest` with the server-resolved user, intent, and entities. Resolved dates and times are Python `date` and `time` values, durations are integer minutes, and targets and telescopes use their stable IDs. Values returned to the browser use ISO timestamps in the observatory timezone.

| Service | Contract |
| --- | --- |
| `check_equipment(telescope_id, requirements, start_utc, end_utc, connection=db)` | Pass an `EquipmentRequirements` with equipment names and an optional target category. The result checks catalog status, equipment, and maintenance. Omit both times for a catalog-only check. |
| `check_visibility(target_id, start_utc, end_utc, connection=db)` | Checks continuous visibility across the full requested interval. Both checks return `RuleResult.ok` and a stable error code on failure. |
| `find_visibility_windows(target_id, Interval(start, end), connection=db)` | Returns the ordered continuous windows inside the search range. Booking can pass each candidate through its shared validator. |

Use timezone-aware datetimes at the service boundary and the caller's SQLite connection for checks inside a booking transaction. Telescope maintenance and target visibility windows (**Kalidindi Geeta Naga Sai Prabha** / **Hemanth Tamarani**) use `Interval.sql_bounds()` for UTC storage. Reservation rows store ISO timestamps with the IST offset, and booking compares those timestamps by instant. Intervals are half-open, so an observation may end exactly when visibility ends, and a maintenance period may end exactly when an observation starts.

## Tests and evidence

With the virtual environment activated (macOS, Linux, or Windows):

```bash
python -m pytest -q
```

The tests use fresh SQLite files, a fixed clock, and the Flask test client. The Gemini tests simulate provider responses without access to the network. For the final Phase I evidence, record actual transcripts and Prayogshala screenshots against the integrated app and include the tested commit, individual contributions (`CONTRIBUTIONS.md`), and AI assistance disclosures in the report.