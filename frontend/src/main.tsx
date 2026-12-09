import { flushSync } from "react-dom"
import { createRoot } from "react-dom/client"
import { App } from "./App"
import { connectInvestigation } from "./investigation.js"
import "./index.css"
import "./workspace.css"

const container = document.getElementById("root")
if (!container) throw new Error("TraceIT root element is missing.")
const root = createRoot(container)
flushSync(() => root.render(<App />))
connectInvestigation()
