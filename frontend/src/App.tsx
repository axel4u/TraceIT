import type { CSSProperties } from "react"
import { ArrowUpRight, Check, Mic, Settings2, Square, X } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { NativeSelect, NativeSelectOption } from "@/components/ui/native-select"
import { Separator } from "@/components/ui/separator"
import { Textarea } from "@/components/ui/textarea"

function Mark() {
  // Three offset sheets: campaign rows, change history and GA4, traced through by one line.
  return (
    <svg className="mark" viewBox="0 0 28 28" aria-hidden>
      <path d="M4 17.5 14 22l10-4.5" />
      <path d="M4 12.5 14 17l10-4.5" />
      <path d="M4 7.5 14 3l10 4.5L14 12z" />
      <path className="mark-trace" d="M14 12v10" />
    </svg>
  )
}

function Header() {
  return (
    <header className="top">
      <div className="top-inner">
        <div className="brand">
          <Mark />
          <span>TraceIT</span>
          <span className="brand-tag">Search investigation</span>
        </div>
        <div className="top-right">
          <span className="spend-chip hidden" id="spend-chip" />
          <span className="scope-chip" id="scope-chip" title="Client bound to this session" />
          <details className="settings" id="settings">
            <summary><Settings2 className="icon" aria-hidden /> Settings</summary>
            <div className="settings-panel">
              <label>
                Theme
                <NativeSelect id="theme" defaultValue="system">
                  <NativeSelectOption value="system">System</NativeSelectOption>
                  <NativeSelectOption value="light">Light</NativeSelectOption>
                  <NativeSelectOption value="dark">Dark</NativeSelectOption>
                </NativeSelect>
              </label>
              <Separator />
              <div className="scope">
                <label>Client <Input id="client" defaultValue="acme" autoComplete="off" /></label>
                <label>Session ID <Input id="session" autoComplete="off" /></label>
                <Button variant="outline" id="open">Open session</Button>
                <Button variant="outline" id="new-session">New investigation</Button>
                <Button variant="outline" id="show-guide">Show guide</Button>
              </div>
              <div className="recent hidden" id="recent-wrap">
                <Separator />
                <h2 className="recent-title">Recent investigations</h2>
                <ul id="recent" className="recent-list" />
              </div>
            </div>
          </details>
        </div>
      </div>
    </header>
  )
}

function SourceStack() {
  const plates = [
    { name: "Google Ads", detail: "campaign × device × day" },
    { name: "Change history", detail: "bid, budget, keyword edits" },
    { name: "GA4", detail: "source / medium × day" },
  ]
  return (
    <div className="stack" id="stack" aria-hidden>
      <div className="stack-stage">
        {plates.map((plate, index) => (
          <div className="plate" key={plate.name} style={{ "--i": index } as CSSProperties}>
            <div className="plate-face">
              <span className="plate-label"><b>{String(index + 1).padStart(2, "0")}</b> {plate.name}</span>
              <span className="plate-detail">{plate.detail}</span>
              <span className="plate-rows" />
              <span className="plate-hit" />
            </div>
            <i className="plate-edge plate-edge-x" />
            <i className="plate-edge plate-edge-y" />
          </div>
        ))}
        <i className="trace" />
      </div>
    </div>
  )
}

function Intro() {
  const steps = [
    {
      title: "Scoped to one client",
      body: "A session is bound to one client, Ads account and GA4 property. Every tool call checks that binding in code before a file is opened, including code the model writes.",
    },
    {
      title: "Computed, never typed",
      body: "Figures come from queries and sandboxed analysis runs over source rows. The model chooses what to check; it does not write numbers into the answer.",
    },
    {
      title: "Checked before it is shown",
      body: "Totals and contributions are recomputed from the rows before an answer renders. Every figure links to its query, filters and row IDs.",
    },
  ]
  return (
    <section className="intro" id="intro" aria-labelledby="title">
      <div className="intro-copy">
        <div className="hero">
          <p className="eyebrow">Google Ads · GA4 · cost per conversion</p>
          <h1 id="title">What moved Search&nbsp;CPA?</h1>
          <p className="lede">
            Ask about a change. TraceIT compares the periods, splits the movement by campaign,
            checks the edit history against GA4, and shows the rows behind every number.
          </p>
          <section className="board hidden" id="board" aria-labelledby="board-title">
            <div className="board-head">
              <h2 id="board-title">This week across clients</h2>
              <span className="board-links">
                <a id="digest" href="/board/digest" className="download">Monday digest</a>
                <button type="button" id="add-client" className="download link-button" aria-expanded="false" aria-controls="importer">Add a client</button>
              </span>
            </div>
            <form className="importer hidden" id="importer" aria-label="Add a client">
              <p className="board-note">Google Ads campaign, keyword and change history reports, GA4 source/medium and landing-page reports with Date added, TraceIT JSON files, or a zip of one client folder. Each file converts exactly or is refused with the reason.</p>
              <label className="drop" id="drop">
                <input type="file" id="import-files" multiple accept=".csv,.tsv,.txt,.json,.zip" />
                <span id="drop-text">Choose or drop files</span>
              </label>
              <div className="import-fields">
                <label>Client ID <Input id="imp-client_id" placeholder="new-client" maxLength={60} /></label>
                <label>Name <Input id="imp-client_name" maxLength={120} /></label>
                <label>Currency <Input id="imp-currency" placeholder="USD" maxLength={3} /></label>
                <label>Timezone <Input id="imp-timezone" placeholder="Europe/London" maxLength={64} /></label>
                <label>Ads customer ID <Input id="imp-google_ads_customer_id" placeholder="123-456-7890" maxLength={20} /></label>
                <label>GA4 property <Input id="imp-ga4_property" placeholder="properties/123456" maxLength={40} /></label>
              </div>
              <p className="board-note">Leave fields empty when a zip or meta.json supplies them.</p>
              <div className="import-actions">
                <Button type="submit" variant="outline" id="import-check">Check files</Button>
                <Button type="button" className="primary hidden" id="import-confirm">Add client</Button>
              </div>
              <div id="import-result" className="import-result" role="status" />
            </form>
            <p className="board-note" id="board-note">Verified offline, most urgent first. No AI is used for this list.</p>
            <ol id="board-rows" className="board-rows" />
            <details className="live-plan" id="live-plan">
              <summary>Connect live Google data: the exact requests</summary>
              <label className="live-client">Client <select id="live-client" /></label>
              <div id="live-body" className="live-body" />
            </details>
          </section>
          <p className="scroll-hint">How answers are checked <span aria-hidden>↓</span></p>
        </div>
        <ol className="steps">
          {steps.map((step, index) => (
            <li className="step" data-step={index} key={step.title}>
              <span className="step-index">{String(index + 1).padStart(2, "0")}</span>
              <h2>{step.title}</h2>
              <p>{step.body}</p>
            </li>
          ))}
        </ol>
      </div>
      <div className="intro-visual">
        <SourceStack />
      </div>
    </section>
  )
}

const GUIDE_STEPS = [
  { id: "investigate", text: "Run the sample investigation", action: "Investigate" },
  { id: "evidence", text: "Click a grey source chip to see the rows behind a figure" },
  { id: "followup", text: "Ask a follow-up, like “Was it the bidding change on Tuesday?”", action: "Ask it" },
  { id: "refusal", text: "Switch the client in Settings, keep the session, and send a message: it is refused", action: "Open Settings" },
]

function Guide() {
  // Shown on the first visit only; investigation.js ticks steps off and remembers that it was seen.
  return (
    <details className="guide hidden" id="guide">
      <summary>
        <span className="guide-title">Getting started</span>
        <span className="guide-progress" id="guide-progress" />
        <span className="guide-next" id="guide-next" />
      </summary>
      <ol className="guide-steps">
        {GUIDE_STEPS.map((step, i) => (
          <li key={step.id} data-step={step.id}>
            <span className="guide-mark" aria-hidden>
              <span className="guide-num">{i + 1}</span>
              <Check className="guide-check" />
            </span>
            <span className="guide-text">{step.text}</span>
            {step.action && <button type="button" className="guide-action" data-action={step.id}>{step.action}</button>}
          </li>
        ))}
      </ol>
      <div className="guide-foot">
        <span>Reopen it any time from Settings.</span>
        <button type="button" id="guide-hide" className="guide-action">Hide guide</button>
      </div>
    </details>
  )
}

function Composer() {
  return (
    <div className="entry">
      <Guide />
      <div id="starter" className="starter">
        <button type="button" id="sample">Investigate last week’s Search CPA</button>
      </div>
      <div id="status" className="status" role="status" />
      <form id="compose" className="compose">
        <Textarea id="prompt" rows={2} aria-label="Message" placeholder="Ask about campaign performance…" />
        <div className="compose-footer">
          <div className="entry-tools">
            <label htmlFor="model" className="visually-hidden">AI model</label>
            <NativeSelect id="model" aria-describedby="model-note">
              <NativeSelectOption value="">Server default</NativeSelectOption>
            </NativeSelect>
            <small id="model-note" />
          </div>
          <div className="send-tools">
            <Button variant="outline" size="icon" id="voice" aria-label="Start dictation" title="Start dictation" aria-pressed="false">
              <Mic className="icon" aria-hidden />
            </Button>
            <Button variant="outline" id="stop" type="button" hidden>
              <Square className="icon" aria-hidden /> Stop
            </Button>
            <Button className="primary" id="send" type="submit">
              Send <ArrowUpRight aria-hidden />
            </Button>
          </div>
        </div>
      </form>
      <p id="voice-status" className="voice-status" role="status" />
    </div>
  )
}

function EvidencePane() {
  return (
    <aside id="sidebar" className="inspector hidden" aria-labelledby="inspect-title">
      <div className="inspector-head">
        <h2 id="inspect-title">Evidence</h2>
        <Button variant="ghost" size="icon" id="close-inspector" aria-label="Close evidence" title="Close evidence">
          <X className="icon" aria-hidden />
        </Button>
      </div>
      <div className="tabs" role="tablist" aria-label="Evidence views">
        <Button variant="ghost" role="tab" id="tab-review" aria-controls="pane-review" aria-selected="true">Cause review</Button>
        <Button variant="ghost" role="tab" id="tab-timeline" aria-controls="pane-timeline" aria-selected="false" tabIndex={-1}>Edit timeline</Button>
        <Button variant="ghost" role="tab" id="tab-evidence" aria-controls="pane-evidence" aria-selected="false" tabIndex={-1}>Sources</Button>
      </div>
      <section className="panel" id="pane-review" role="tabpanel" aria-labelledby="tab-review" tabIndex={0}>
        <div id="review" />
      </section>
      <section className="panel hidden" id="pane-timeline" role="tabpanel" aria-labelledby="tab-timeline" tabIndex={0}>
        <p className="empty" id="timeline-empty">Run an investigation to load account edits.</p>
        <div id="timeline" className="timeline" />
      </section>
      <section className="panel hidden" id="pane-evidence" role="tabpanel" aria-labelledby="tab-evidence" tabIndex={0}>
        <div id="evidence"><p className="empty">Select a source to inspect its query, calculation and rows.</p></div>
      </section>
    </aside>
  )
}

export function App() {
  return (
    <>
      <Header />
      <div className="shell" id="shell">
        <main className="workspace" id="workspace">
          <Intro />
          <section className="conversation" aria-label="Investigation chat">
            <header className="chat-head">
              <h2>Investigation</h2>
              <div className="actions hidden" id="followup-actions">
                <Button variant="outline" id="tuesday" className="hidden">Review an edit</Button>
                <Button variant="outline" id="draft">Draft report</Button>
                <Button variant="outline" id="toggle-inspector" aria-controls="sidebar" aria-expanded="false">Evidence</Button>
                <a id="download" className="download hidden">Download draft</a>
                <a id="reproduce" className="download hidden" title="A Python script that recomputes this answer's CPA figures from the cited rows, with no TraceIT or AI">Reproduce figures</a>
              </div>
            </header>
            <form className="report-review hidden" id="report-review" aria-label="Report review">
              <p id="review-state" role="status">Review status: Pending approval</p>
              <div className="review-fields">
                <label>Reviewer <Input id="reviewer" autoComplete="name" maxLength={80} required /></label>
                <label>Note <Input id="review-note" maxLength={1000} placeholder="Optional for approval" /></label>
                <Button type="submit" id="approve" className="primary" value="approved">Approve report</Button>
                <Button type="submit" variant="outline" id="request-changes" value="changes_requested">Request changes</Button>
              </div>
            </form>
            <div id="messages" className="messages" role="log" aria-live="off" aria-label="Chat messages" />
          </section>
          <Composer />
        </main>
        <EvidencePane />
      </div>
    </>
  )
}
