import { Activity, ArrowUpRight, Mic, ScanSearch, Settings2, X } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { NativeSelect, NativeSelectOption } from "@/components/ui/native-select"
import { Separator } from "@/components/ui/separator"
import { Textarea } from "@/components/ui/textarea"

function Header() {
  return (
    <header className="top">
      <div className="top-inner">
        <div className="brand">
          <span className="brand-mark"><Activity className="icon" aria-hidden /></span>
          TraceIT
        </div>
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
            </div>
          </div>
        </details>
      </div>
    </header>
  )
}

function Composer() {
  return (
    <div className="entry">
      <div id="status" className="status" role="status" />
      <form id="compose" className="compose">
        <Textarea id="prompt" rows={2} aria-label="Message" placeholder="Ask about campaign performance…" />
        <div className="compose-footer">
          <div className="entry-tools">
            <label htmlFor="model" className="visually-hidden">AI model</label>
            <NativeSelect id="model" aria-describedby="model-note">
              <NativeSelectOption value="">Server default</NativeSelectOption>
            </NativeSelect>
          </div>
          <div className="send-tools">
            <Button variant="outline" size="icon" id="voice" aria-label="Start dictation" title="Start dictation" aria-pressed="false">
              <Mic className="icon" aria-hidden />
            </Button>
            <Button className="primary" id="send" type="submit">
              Send <ArrowUpRight aria-hidden />
            </Button>
          </div>
        </div>
        <small id="model-note" />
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
        <Button variant="ghost" role="tab" id="tab-review" aria-controls="pane-review" aria-selected="true">Cause Review</Button>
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
        <div id="evidence"><p className="empty">Select a citation to inspect its calculation and source records.</p></div>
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
          <section className="hero" aria-labelledby="title">
            <div>
              <h1 id="title">What moved Search CPA?</h1>
              <p>Follow the change from campaigns to source records.</p>
            </div>
            <img className="hero-object" src="/trace-object.png" alt="" width={480} height={400} />
          </section>
          <section id="comparison" className="summary hidden" aria-label="Verified Search CPA comparison" />
          <section className="conversation" aria-label="Investigation chat">
            <header className="chat-head">
              <h2>Investigation</h2>
              <div className="actions hidden" id="followup-actions">
                <Button variant="outline" id="tuesday">Review Tuesday’s change</Button>
                <Button variant="outline" id="draft">Draft report</Button>
                <Button variant="outline" id="toggle-inspector" aria-controls="sidebar" aria-expanded="false">Evidence</Button>
                <a id="download" className="download hidden">Download draft</a>
              </div>
            </header>
            <div id="starter" className="starter">
              <Button variant="outline" size="sm" id="sample">
                <ScanSearch aria-hidden /> Investigate last week’s Search CPA
              </Button>
            </div>
            <div id="messages" className="messages" role="log" aria-label="Chat messages" />
            <Composer />
          </section>
        </main>
        <EvidencePane />
      </div>
    </>
  )
}
