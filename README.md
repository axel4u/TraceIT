# TraceIT

Investigate Search cost per conversion with scoped Google Ads and GA4 fixtures. Ask about an edit to open Cause Review, which shows the original change, affected campaign, saved and fresh checks, and limits of the conclusion.

## Run locally

Requires Python 3.11+ and the private interview fixture archive. Extract it into the repository root so that `fixtures/acme/meta.json` exists, or point `FIXTURES_DIR` at another dataset with the same layout.

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python -m uvicorn app:app --host 127.0.0.1 --port 8080
```

Open http://localhost:8080. Use **Investigate last week’s Search CPA**, click a source beside CPA, then select **Review Tuesday’s change**. Open an edit from the timeline with **Test this explanation**. Select **Draft report** and download the draft. In **Settings**, change the client ID to `globex` while keeping the session ID, then send a message to see the permission refusal.

The **Evidence** button opens Cause Review, the edit timeline, and sources on demand. Open **Settings** to start a new investigation, switch sessions, or choose System, Light, or Dark.

## Voice input

Click the microphone, speak in English, and click it again to stop. TraceIT puts the transcript in the message box for review before sending. For local transcription, install the optional speech dependency and extract the [small English Vosk model](https://alphacephei.com/vosk/models) into a local folder. Set `TRACEIT_VOICE_MODEL_DIR` to the extracted model folder before starting Uvicorn.

```powershell
.\.venv\Scripts\python -m pip install -r requirements-voice.txt
$env:TRACEIT_VOICE_MODEL_DIR = 'C:\models\vosk-model-small-en-us-0.15'
```

Local dictation uses the browser microphone on localhost or HTTPS, transcribes up to 20 seconds at a time on the TraceIT server, and keeps recordings in memory. Without the optional model, TraceIT uses browser speech recognition where available. On Windows, you can also focus the message box and use **Win + H**.

## Frontend development

The React, TypeScript, and shadcn/ui source lives in `frontend/`. FastAPI serves the checked-in Vite build from `static/frontend/`, so running the interview build only requires Python. To rebuild after editing the frontend, run these commands from the project root with Node.js installed.

```powershell
npm --prefix frontend ci
npm --prefix frontend run build
```

For live frontend editing, start FastAPI on port 8080 and run `npm --prefix frontend run dev`. Open the URL printed by Vite. To add another shadcn component, run `npx shadcn@latest add <component>` from `frontend/`.

## Chat API

```powershell
curl.exe -N http://localhost:8080/chat -H "Content-Type: application/json" -d '{"client_id":"acme","session_id":"s-123","message":"What happened to Search CPA last week?"}'
```

The response uses newline-delimited JSON. Progress, final, refusal, error, and redirection are distinct event types. A newer accepted turn for the same session supersedes an in-flight turn before publication. The original investigation remains available until the newer one publishes.

## Data and model configuration

Use the **AI model** menu beside the chat input to choose the LiteLLM model for your next message or switch to offline analysis. Model changes keep the same session and evidence. An API client can send an optional `model` field with `POST /chat`; `GET /models` lists the selectable models and current default.

| Variable | Default or behavior |
|---|---|
| `FIXTURES_DIR` | `./fixtures`. Set it to the **parent** directory containing client folders with the supplied six-file schema. |
| `CHAT_DB` | `work/chat.sqlite3`. Use an alternate database when switching datasets or use a new session to query fresh data. Sessions deliberately preserve cited snapshots. |
| `LLM_BASE_URL` | LiteLLM proxy base URL, defaults to the interview endpoint. |
| `LLM_API_KEY` | Optional. Without a key, calculations and deterministic drill-downs work offline. Read the key from the environment. |
| `LLM_MODEL` | `gpt-4.1-mini`. Use a low-cost model supported by your LiteLLM key. |
| `LLM_MAX_CALLS` | Default 30 API calls per database, hard maximum 60. The proxy key is responsible for enforcing the USD 20 spend ceiling. |
| `SERPER_API_KEY` | Optional. Ask for public search or a platform outage to query public sources. Only fixed public topic strings go to the public-search provider. |

Set alternate data before starting Uvicorn, for example `$env:FIXTURES_DIR = 'C:\data\marketing-fixtures'`. Enter the relevant directory name as the client ID. The interview’s fixed comparison is Nov 23–29 versus Nov 30–Dec 6, 2026. To change it, supply four ISO dates in baseline-start, baseline-end, current-start, current-end order. Follow-ups reuse those dates. A new session creates a fresh investigation.

The scope is assigned at session creation and follows the session ID. This is a localhost fixture app. A deployed version would require authenticated users and server-side account entitlements before sessions can be created or read.

### Evaluating with your fixtures

1. Use the same directory and JSON schema described in the interview brief. Put each client’s directory directly under the fixture root. For example, if your metadata is at `C:\review\fixtures\test-client\meta.json`, the fixture root is `C:\review\fixtures` and the client ID is `test-client`. Keep the client, Ads account, and GA4 property IDs consistent across the applicable files.
2. In the terminal that starts TraceIT, set `$env:FIXTURES_DIR = 'C:\review\fixtures'` and run `python -m uvicorn app:app --host 127.0.0.1 --port 8080` with the project dependencies installed. Restart Uvicorn when changing the fixture root.
3. In TraceIT, open **Settings**, enter `test-client`, and click **New investigation**. If the replacement data uses a different reporting window, ask, for example, “Compare Search CPA for 2026-10-05 to 2026-10-11 versus 2026-10-12 to 2026-10-18.” Start with the baseline dates and use periods covered by your fixtures. A new session prevents earlier saved evidence from being reused against changed data.

TraceIT checks the fixture schema, account IDs, currency, timezone, unique row IDs, expected row grain, and numeric fields before aggregation. A missing Search date suppresses the period CPA comparison, and a missing paid Google date suppresses the GA4 cross-check. Supply Ads cost in account currency as specified by the fixture schema. A correctly formatted file can still contain upstream reporting errors, so reconcile exported totals against the source.

## Evidence and tests

```powershell
.\.venv\Scripts\python -m pytest -q
.\.venv\Scripts\python capture_transcripts.py
```

If a listener is unavailable, `capture_transcripts.py --asgi` exercises the same endpoints through FastAPI’s in-process transport. Run transcript capture without a model key to keep it deterministic. The quota and synthetic fixture-validation tests run in a public checkout. To run the full suite, copy the original fixtures and `tests/reference.json` from the private interview package into this checkout. The recording, three HTTP transcripts, saved draft, and one-page write-up are provided separately for interview review. Evidence is available from `GET /sessions/{session_id}/evidence/{key}?client_id={client_id}`.

For every campaign, divide its change in spend minus its change in conversions valued at baseline Search CPA by current total Search conversions. Contributions use the same denominator and sum to the total CPA change. Campaigns absent in a period contribute zero spend and conversions for that period. Keyword and device views describe overlapping slices and are excluded from that sum. If either period lacks Search dates or has zero conversions, the decomposition is unavailable. The timing check excludes the local day of an edit because the fixtures are daily.
