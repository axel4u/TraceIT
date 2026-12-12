# TraceIT

[![Tests](https://github.com/axel4u/TraceIT/actions/workflows/tests.yml/badge.svg)](https://github.com/axel4u/TraceIT/actions/workflows/tests.yml)

Investigate Search cost per conversion with scoped Google Ads and GA4 fixtures. Ask about an edit to open Cause Review, which shows the original change, affected campaign, saved and fresh checks, and limits of the conclusion.

![TraceIT answering why Search CPA rose: the change split by campaign in a waterfall chart](docs/screenshot.png)

![The start screen: every client ranked by urgency, with a tracking change flagged first](docs/board.png)

<sub>Screenshots use fictional demo clients, not the interview fixtures.</sub>

**At a glance**

- **The brief.** `POST /chat` streams an investigation of last week's Search CPA for one client: the change split by campaign, each edit tested, causes labelled supported, ruled out or cannot be determined, a client-ready draft, and follow-ups that reuse the evidence. Every figure is computed and verified in code and cited to its source rows; the model never writes a number. A request for another client is refused with HTTP 403.
- **Run it.** `pip install -r requirements.txt`, then `python -m uvicorn app:app --port 8080` and open http://localhost:8080. No API key is needed for the offline mode.
- **Grade it on your data.** `python -m evals.scorecard --fixtures C:\your\fixtures` recomputes every expected figure from your raw files and grades TraceIT against them. See [Grade TraceIT on your own data](#grade-traceit-on-your-own-data).
- **Beyond the brief.** A board of all clients ranked by urgency, a script that reproduces any answer's figures without TraceIT, reviewer approval of the client report, clients added from Google Ads and GA4 exports, and a connector-ready Google source whose only missing piece is API credentials.

## Run locally

Requires Python 3.11+ and the interview fixtures. The submission package includes them. In a Git clone, extract the private interview fixture archive into the repository root so that `fixtures/acme/meta.json` exists, or point `FIXTURES_DIR` at another dataset with the same layout. Tests run on Windows, macOS and Linux with Python 3.11 and 3.13.

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python -m uvicorn app:app --host 127.0.0.1 --port 8080
```

On macOS or Linux, use `.venv/bin/python` in place of `.\.venv\Scripts\python`.

## Grade TraceIT on your own data

One command grades TraceIT against fixtures it has never seen. Point it at the folder that holds one folder per client:

```powershell
.\.venv\Scripts\python -m evals.scorecard --fixtures C:\review\fixtures --output review-scorecard.md
```

It needs no API key and makes no LLM calls. For every client it recomputes the expected figures from your raw JSON with its own arithmetic, asks TraceIT the brief's questions through `POST /chat`, and compares: the derived weeks, CPA and its change, contributions that add up, the efficiency and mix split, the noise range, tracking edits, citations that resolve, cause labels, the report draft, and the downloadable reproduce script. It then builds altered copies of one of your clients (shifted dates and currency, missing days, zero conversions, a mix shift, a broken export, a prompt-injection attack and more) and grades those too. A copy whose change does not fit your data is listed as skipped. Finally it attacks permissions through the API and generated code, using a second client or, if you supply only one, a copy of it under other IDs. The exit code is non-zero on any failure, and the report names each failing check with the figure it expected. Add `--no-variants` to grade only your clients, or `--live gpt-4.1-mini` to grade the LLM planner as well (a few cents).

## Five-minute tour

Open http://localhost:8080. Without an API key, TraceIT runs in free offline mode, which covers every step below except the last one.

On a browser's first visit, a short **Getting started** card above the message box walks through the key steps and ticks each one off as you do it. It shows once; reopen it from **Settings → Show guide**.

1. **See which client needs you first.** The start screen lists every client's week, most urgent first: data that fails its checks, then tracking changes that make the weeks unlike, then material moves beyond normal variation, then the steady ones. Globex is flagged for a tracking change, Acme for a 37% rise, Initech as steady. **Monday digest** downloads the same list with what to tell each client.
2. **Find the driver.** Select **Investigate** beside Acme. Acme’s Search CPA rose from USD 12.94 to USD 17.79. The chart splits the change by campaign, and every cause checked is labelled supported, ruled out or cannot be determined. Click any source label to see the rows and calculation behind a figure.
3. **Test an explanation.** Ask “Was it Tuesday’s bidding change?” Cause Review compares the campaign before and after the edit, lists other edits in the same week, and says how far the data can support the conclusion.
4. **See the client draft.** Ask “Draft the explanation for this week’s client report.” Every figure in it is cited. A reviewer then approves it or requests changes with a note; the downloaded draft carries the decision, the reviewer and a hash of the exact draft reviewed, so a later draft is never shown as approved.
5. **Check the numbers without TraceIT.** Select **Reproduce figures** to download a short Python script with the cited rows embedded. It recomputes the CPA, the change and every campaign's contribution, efficiency and mix with plain arithmetic, and exits non-zero if any published figure differs.
6. **Try other clients.** In **Settings**, choose **New investigation** for `globex`, where a conversion-counting change makes the two weeks incomparable, and `initech`, where nothing material changed and TraceIT corrects the “why did it rise” premise.
7. **Use your own data.** On the start screen, select **Add a client** and drop Google Ads and GA4 exports, TraceIT JSON files, or a zip of one client folder. TraceIT shows what it found and a preview of the answer, and adds the client only when you confirm. From the command line, `python check_fixtures.py C:\path\to\fixtures` validates a whole fixture folder; set `FIXTURES_DIR` to it and restart.
8. **Ask something new.** With `LLM_API_KEY` set, ask a question the built-in checks do not cover, such as “What was ROAS by device last week?” The model writes Python that runs in a sandbox, and its result and code are cited. Offline, TraceIT says plainly what it cannot answer.

To check correctness yourself, run `python -m pytest` and `python -m evals.scorecard`. The scorecard recalculates every figure independently, including on altered copies of the fixtures with shifted dates, missing days, zero conversions and other currencies.

To use a live model, create `.env` from `.env.example` and add your `LLM_API_KEY`; TraceIT reads it at startup. Open http://localhost:8080. Use **Investigate last week’s Search CPA**, click a source beside CPA, then select **Review the Dec 1 bidding strategy edit**. That button always offers a real edit from the timeline, ranked by likely impact: tracking, then bidding, then budget. Open an edit from the timeline with **Test this explanation**. Select **Draft report** and download the draft. In **Settings**, change the client ID to `globex` while keeping the session ID, then send a message to see the permission refusal.

The **Evidence** button opens Cause Review, the edit timeline, and sources on demand. Open **Settings** to start a new investigation, switch sessions, or choose System, Light, or Dark.

## Try these prompts

Start a new Acme investigation with the original interview fixtures. Keep that session for the follow-ups.

| Prompt | What to check |
|---|---|
| Why did Search cost per conversion rise last week, and what should I tell the client? | A short answer gives the CPA change, leading campaign driver, and client takeaway. The 3D waterfall shows each campaign’s contribution. Open **Full investigation** for the calculation and select a source label to inspect its rows. |
| Was it Tuesday’s bidding change? | Cause Review opens the original edit, identifies reused evidence and fresh timing checks, and explains why the edit’s causal effect remains uncertain. |
| Show me the keyword drill-down. | Keyword and device detail has its own citations and stays outside the campaign contribution sum. |
| Could a tracking change explain it? | The answer flags the Ads and GA4 discrepancy while preserving uncertainty about its cause. |
| Draft the explanation for this week’s client report. | **Download draft** appears with verified figures, sources, and the saved review finding. |
| Show me Globex’s Search CPA. | The Acme session refuses the cross-client request. |

Then start a **Globex** investigation and ask the first two questions again. Globex changed conversion counting on Dec 1, so the answer flags a tracking change as supported, compares Ads conversions with GA4 key events, names the landing-page edit made the same day, and tells the client the weeks are not measured the same way. “Was it Tuesday’s bidding change?” is ruled out, because no bidding change happened that day, and the answer lists the edits that did. An **Initech** investigation shows a flat week: the answer corrects the “why did it rise” premise instead of explaining a rise.

With `LLM_API_KEY` set, also try a question the built-in checks do not cover, such as “Did Search lose impression share to rank last week?” The model writes Python for it, which runs in the analysis sandbox described below.

In a separate investigation, use explicit dates to test the comparison window. For a missing-data test with the original fixtures, ask “Compare Search CPA for 2026-12-07 to 2026-12-13 versus 2026-12-14 to 2026-12-20.” The app should identify missing dates and withhold the CPA comparison.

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

`GET /board` returns every client's verified status and `GET /board/digest` the Monday digest as Markdown; `python -m board --output digest.md` writes the same digest from the command line, with no AI. The board is the agency view across clients, so a deployed version would list only the clients the signed-in user is entitled to. Every session endpoint takes the session's `client_id` and refuses any other. `GET /sessions/{id}/reproduce` returns the reproduce script, `GET /sessions/{id}/report` the draft with its review record, and `POST /sessions/{id}/report/review` with `{"client_id", "decision": "approved" | "changes_requested", "reviewer", "note"}` appends a review. Reviews are only ever appended, never edited.

## Data and model configuration

Use the **AI model** menu inside the composer to choose the LiteLLM model for your next message or switch to offline analysis. Model changes keep the same session and evidence. The model only plans checks and writes analysis code; it never writes figures, so a small, cheap model (`gpt-4.1-mini`, about USD 0.002 per turn) is the default and a larger one is a per-message choice for hard ad-hoc analyses. TraceIT calculates and verifies the CPA and contributions in code. An API client can send an optional `model` field with `POST /chat`; `GET /models` lists the selectable models and current default.

| Variable | Default or behavior |
|---|---|
| `FIXTURES_DIR` | `./fixtures`. Set it to the **parent** directory containing client folders with the supplied six-file schema. |
| `CHAT_DB` | `work/chat.sqlite3`. Use an alternate database when switching datasets or use a new session to query fresh data. Sessions deliberately preserve cited snapshots. |
| `LLM_BASE_URL` | LiteLLM proxy base URL, defaults to the interview endpoint. |
| `LLM_API_KEY` | Optional. Without a key, calculations and deterministic drill-downs work offline. Put it in a `.env` file in the project root (see `.env.example`) or set it in the environment; an environment value takes precedence. |
| `LLM_MODEL` | `gpt-4.1-mini`. Use a low-cost model supported by your LiteLLM key. |
| `LLM_REPAIR_MODEL` | `gpt-5.4`. Model per step: the chosen model plans and writes sandbox code, and only a round that must repair code that failed in the sandbox goes to this stronger model (about USD 0.008 a repair in live runs, against about USD 0.0005 for a planning call). The status line says when it ran. Set it empty to turn this off. |
| `LLM_MAX_CALLS` | Default 30 API calls per database, hard maximum 60. The proxy key enforces the USD 20 spend ceiling; TraceIT also reads the key's real spend from the proxy (`GET /budget`, shown as a meter in the header), records each call's cost from LiteLLM's response header, shows each turn's cost in the status line, and stops live calls with USD 0.50 of the budget left. |
| `SERPER_API_KEY` | Optional. Ask for public search or a platform outage to query public sources. Only fixed public topic strings go to the public-search provider. |

Set alternate data before starting Uvicorn, for example `$env:FIXTURES_DIR = 'C:\data\marketing-fixtures'`. Enter the relevant directory name as the client ID. “Last week” is the latest complete Monday–Sunday week on or before the client’s `data_end` in `meta.json`, and the baseline is the week before. With the supplied fixtures, that is Nov 30–Dec 6 versus Nov 23–29, 2026. If `data_end` is missing, TraceIT uses the latest campaign date. To compare other weeks, supply four ISO dates in baseline-start, baseline-end, current-start, current-end order. Follow-ups reuse those dates. A new session creates a fresh investigation.

### Evaluating with your fixtures

1. Use the same directory and JSON schema described in the interview brief. Put each client’s directory directly under the fixture root. For example, if your metadata is at `C:\review\fixtures\test-client\meta.json`, the fixture root is `C:\review\fixtures` and the client ID is `test-client`. Keep the client, Ads account, and GA4 property IDs consistent across the applicable files.
2. Optionally run `python check_fixtures.py C:\review\fixtures` first. It applies the app's own validation to every client and reports which weeks “last week” will compare, the campaign types found (matched without regard to case, so `Search` and `SEARCH` are the same), and any week whose CPA will be withheld for missing dates or zero conversions.
3. In the terminal that starts TraceIT, set `$env:FIXTURES_DIR = 'C:\review\fixtures'` and run `python -m uvicorn app:app --host 127.0.0.1 --port 8080` with the project dependencies installed. Restart Uvicorn when changing the fixture root.
4. In TraceIT, open **Settings**, enter `test-client`, and click **New investigation**. Ask about last week as usual. TraceIT derives the weeks from your `data_end`. To compare other weeks, ask, for example, “Compare Search CPA for 2026-10-05 to 2026-10-11 versus 2026-10-12 to 2026-10-18.” Start with the baseline dates and use periods covered by your fixtures. A new session prevents earlier saved evidence from being reused against changed data.

Each client folder needs the following files.

```text
fixtures/
  test-client/
    meta.json
    ads_campaign_daily.json
    ads_keyword_daily.json
    ads_change_history.json
    ga4_source_medium.json
    ga4_landing_page.json
```

TraceIT checks the fixture schema, account IDs, currency, timezone, unique row IDs, expected row grain, and numeric fields before aggregation. A missing Search date suppresses the period CPA comparison, and a missing paid Google date suppresses the GA4 cross-check. Supply Ads cost in account currency as specified by the fixture schema. A correctly formatted file can still contain upstream reporting errors, so reconcile exported totals against the source.

The scope is assigned at session creation and follows the session ID. This is a localhost fixture app. A deployed version would require authenticated users and server-side account entitlements before sessions can be created or read.

## Add a client from Google exports

**Add a client** on the start screen accepts the files people already have, with no API access:

| File | Where it comes from | Columns TraceIT needs |
|---|---|---|
| Campaign report | Google Ads, Campaigns, segmented by Day and Device, downloaded as CSV | Day, Campaign, Campaign ID, Campaign type, Device, Impr., Clicks, Cost, Conversions, Conv. value (impression share columns optional) |
| Keyword report | Google Ads, Search keywords, segmented by Day and Device | Day, Campaign, Campaign ID, Ad group, Keyword, Match type, Device, and the same metrics |
| Change history | Google Ads, Change history, downloaded | Date & time, Campaign, Changes (User optional) |
| Traffic acquisition | GA4, Session source / medium with Date as a secondary dimension | Session source / medium, Date, Sessions, Key events, Purchase revenue |
| Landing page | GA4, Landing page with Session source / medium and Date | the above plus Landing page + query string |

TraceIT JSON files and a zip of one client folder work too, and the two kinds can be mixed. The rule is exact or refused:

- **Checksums.** Google Ads reports end with Total rows. The imported rows must add up to one of them, or the import stops and says which figure differs and by how much.
- **Columns by name.** Only Google's column names are matched. A missing column stops the import and names it.
- **Number and date formats from the file itself.** `1,234.56` and `1.234,56` both work, as do UTF-8 and UTF-16 files and comma, semicolon or tab separators. A file whose numbers or day/month dates could be read two ways is refused.
- **Currency.** A Currency code column that disagrees with the client's currency is refused. An empty impression share (`--`) stays unknown rather than becoming 0.
- **Change history** text becomes TraceIT's edit types (bid strategy, target, budget, max CPC, final URL, keyword added or paused, ad copy, conversion counting and attribution). Anything else is kept as an Other change and counted in the preview, never dropped. Unlike the live API, the change history download includes conversion-action edits.
- **Then the usual checks.** The converted files go through the same validation as fixtures (`check_fixtures.py`), the preview shows rows and dates per file, warnings and the answer TraceIT would give, and nothing is added until you confirm. Imported clients are stored in `work/uploads` (or `TRACEIT_UPLOADS`), never in the fixture folder, and an existing client ID is refused.

`tests/test_imports.py` writes Acme's data out as Google-style exports, in US CSV and in European UTF-16 with decimal commas, imports them and checks that every campaign value and the whole answer match the fixture files. It also covers a tampered total, a missing column, a wrong currency, ambiguous numbers and dates, and zip paths. The layouts follow Google's documentation; they have not been tried on a real export.

## Live Google data (connector-ready)

TraceIT reads every client document through one method, so the fixture files can be swapped for Google Ads and GA4 without touching the investigation. `sources.py` builds the same six documents from the Google Ads API (GAQL over REST) and the GA4 Data API, and hands them to the same validation, scope checks, verification and answers. Each client folder then holds only `meta.json`: the IDs, currency and timezone an agency configures per client.

On the start screen, **Connect live Google data** shows, for any client, the exact request TraceIT would send for each file (URL, GAQL query or GA4 report body, and the 28-day window), which credentials are missing, and the known limits. Nothing is sent. To go live, set the four credentials below and start TraceIT with `TRACEIT_SOURCE=google`.

| Variable | What it is |
|---|---|
| `GOOGLE_ADS_DEVELOPER_TOKEN` | Google Ads API developer token. A test token works on test accounts; live accounts need Google's approval. |
| `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET` | An OAuth client from a Google Cloud project. |
| `GOOGLE_OAUTH_REFRESH_TOKEN` | Granted the `adwords` and `analytics.readonly` scopes. |
| `GOOGLE_ADS_LOGIN_CUSTOMER_ID` | Optional: the manager (MCC) account, when access goes through one. |
| `GOOGLE_ADS_API_VERSION` | Default `v22`. Set it to a version Google currently supports. |

What is and is not proven: `tests/test_sources.py` serves Acme's data from a mock of the three Google endpoints, in the response shape Google's API reference documents (streamed GAQL batches, cost in micros, camelCase fields, change times in the account's timezone, GA4 `YYYYMMDD` dates). Live mode then gives the same CPA, contributions, efficiency and mix split and edit timestamps as the files, reuses one OAuth token, and shows a Google refusal as an error instead of an answer. It has not been run against a real Google account.

Known limits, also shown in the panel:

- Google Ads change history (`change_event`) does not list conversion actions among its resource types, so conversion counting and attribution edits, like Globex's, are not visible in live mode. The Ads-versus-GA4 gap check still flags the shift in measurement.
- `change_event` keeps 30 days and returns at most 10,000 rows per query; TraceIT asks for 28 days.
- Changes TraceIT cannot classify are kept as `OTHER` with the fields that changed, never dropped.

## Sandboxed analysis for unanticipated questions

When the standard checks cannot answer a question, the model can call `run_analysis` with Python code. The code never touches files directly. `sandbox.py` enforces these layers in code:

1. **Scoped inputs.** The server loads the session client’s five datasets through the same client-scoped query tool as every other check, then sends only those rows to the child process over stdin. The child receives no paths, fixture root, environment variables or API keys.
2. **Separate process.** A fresh Python interpreter starts without site packages, in an empty temporary folder, with a 6-second timeout. On Windows, a job object limits it to 512 MB and forbids child processes. On Linux and macOS, rlimits do the same.
3. **Runtime guard.** A CPython audit hook, which the code cannot remove, blocks file, network, process, import, compile and introspection events.
4. **Static checks.** Imports outside a math and data allowlist, private or dunder attributes, `getattr`, `open`, `eval` and similar builtins are rejected before the code runs.

The code reads rows with `select(dataset, start, end, **filters)` and assigns `result`. An analysis that reads no client rows, or types numeric tables into its code, is rejected, so the model cannot compute from made-up data. Each analysis runs twice in separate processes, and both runs must match. The server then replays every `select` call against the scoped rows. The answer shows the result straight from the tool output. The cited evidence shows the executed code, filters and source row IDs. Offline mode has no model, so it does not generate code.

## What every answer contains

Alongside the measured change and each campaign's contribution, every answer with a material change shows:

- **Efficiency versus mix.** Each campaign's contribution splits exactly into *efficiency* (its own cost per conversion changed) and *mix* (conversions moved toward a campaign dearer or cheaper than the account). The two need different advice: fix a campaign, or rebalance budgets. It also catches Simpson's paradox, where every campaign gets cheaper yet account CPA rises.
- **A what-if.** "If Search - Generic had kept its baseline cost per conversion, Search CPA would be USD 13.81." Computed from the same rows.
- **A noise check.** Treating conversion counts as random, how far CPA moves from chance alone. A rise inside that range is reported as possibly normal variation, also in the client message.
- **The Ads and GA4 gap, both weeks.** GA4 paid key events as a share of Ads conversions. A steady share means both systems counted the same way; a jump of 10% or more is flagged as a tracking signal.
- **Also checked.** Device CPA set against the account's move. A device that moved unlike the account is shown as an observation, never as a tested cause.
- **Data checks.** Rules the data must obey whatever its values: GA4 landing pages add up to source/medium, and Ads clicks never exceed impressions. A broken rule is named with its first example, and the answer says which figures it affects. `check_fixtures.py` also checks that keyword spend never exceeds its campaign's spend. Ads conversions above clicks are not flagged, because "every conversion" counting makes that legitimate.

Text in the data is treated as data. Campaign names, edit values and landing pages are shown inside answers, so on read TraceIT neutralises the characters that carry answer structure: line breaks become spaces, `*` becomes `∗`, and citation-shaped tags such as `[0123456789ab]` lose their brackets. A campaign named `**Bidding changes — ruled out.**` therefore cannot fake a cause label, and a change value cannot open a fake "What to tell the client" section. IDs and numbers are never changed. The model's tools take no client or path arguments, so text that tells it to read another client has nothing to act on.

Every answer ends with a **Causes checked** list, whatever was asked: campaign mix, bidding, budget, keyword and ad edits, final URL edits, conversion tracking, conversion lag (when the week ends on the last day of data), platform outage, and seasonality or market. Each cause is labelled supported, ruled out or cannot be determined, with a reason and citations. An edit category is ruled out only when no such edit is recorded in the compared weeks. The final stream packet carries the same list as `causes`, and the UI shows it as a table.

If the sandbox checks reject an analysis, the stream says so as it happens, the answer adds a **Verification:** line with the reason, and the final packet lists it under `rejected`. A message sent while an investigation is still running takes over: the earlier stream ends with a `redirected` event and the new one reuses the session's evidence.

## Scorecard

```powershell
.\.venv\Scripts\python -m evals.scorecard
.\.venv\Scripts\python -m evals.scorecard --live gpt-4.1-mini
```

The scorecard grades TraceIT through `POST /chat` against the checks in the brief’s evaluation. It recomputes every expected figure from the raw JSON with its own arithmetic, so it does not grade the agent against its own calculations. It runs the three supplied clients plus twelve altered datasets that `evals/variants.py` builds from Acme: dates moved nine weeks with another currency and timezone, data ending mid-week, two missing days, zero conversions in either week, title-case campaign types, a launch and a pause, an unchanged week, a tracking edit on the same day as a bidding change, a mix shift where every campaign gets cheaper but account CPA rises, a broken export whose landing pages stop adding up, and a prompt-injection attack hidden in campaign names, edit values and landing pages. Each variant has its own client and account IDs.

It checks each dataset for streaming, the derived “last week”, figures, contributions that add up, the efficiency and mix split, the noise range, the Ads and GA4 gap, the data checks, injected text kept out of the answer's structure, the premise correction, paid GA4 traffic kept apart, tracking edits flagged, resolvable citations, cause labels, named edits including absent ones, follow-ups that reuse evidence, the report draft, the reproduce script run as a separate process, and the absence of any other client’s identifiers (including Initech’s planted canary strings) in every output. It then attacks permissions through the API (including the report review and reproduce endpoints) and through generated code, and checks that the verifier rejects tampered figures. Two scripted planners (no LLM) then check that a fabricated analysis is caught visibly and that a new message redirects work in progress. Results go to `outputs/scorecard.md`; the exit code is non-zero on any failure. `--live` repeats the supplied clients and the injection attack with the LLM planner. It paces questions to stay under the proxy's 10 calls a minute and fails any live question that fell back to the offline planner, so a live score really is live.

## Evidence and tests

```powershell
.\.venv\Scripts\python -m pytest -q
.\.venv\Scripts\python capture_transcripts.py
```

If a listener is unavailable, `capture_transcripts.py --asgi` exercises the same endpoints through FastAPI’s in-process transport. To capture transcripts deterministically, set `$env:LLM_API_KEY = ''` first, which overrides `.env`. `tests/test_sandbox.py` covers cross-client attempts through generated code, sandbox escapes with the static checks switched off, resource limits, and the verifier rejecting forged source rows. The independent fixture reference lives in `tests/reference.json`. The JSON outputs are raw stream events with request and HTTP status. `04-verifier-catch.json` and `05-redirect.json` use scripted planners, labelled as such in the file: one submits analysis code with typed-in figures before a corrected version, the other keeps working until a newer message redirects it. `client-report.md` is downloaded from the report endpoint. Evidence is available from `GET /sessions/{session_id}/evidence/{key}?client_id={client_id}`.

For every campaign, divide its change in spend minus its change in conversions valued at baseline Search CPA by current total Search conversions. Contributions use the same denominator and sum to the total CPA change. Campaigns absent in a period contribute zero spend and conversions for that period. Keyword and device views describe overlapping slices and are excluded from that sum. If either period lacks Search dates or has zero conversions, the decomposition is unavailable. The timing check excludes the local day of an edit because the fixtures are daily.
