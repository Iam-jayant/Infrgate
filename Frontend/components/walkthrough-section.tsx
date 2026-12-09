"use client"

import { useCallback, useEffect, useRef, useState } from "react"
import { cn } from "@/lib/utils"
import { SectionHeader } from "@/components/section-header"

/** The stages a request passes through, in order. This one really is a sequence. */
const STAGES = ["Identify", "Limits", "Claim", "Budget", "Route", "Call", "Record"] as const

type Tone = "ok" | "warn" | "err" | "info"
type Line = { stage: number; text: string; tone?: Tone; code?: string }
type Scenario = { id: string; title: string; blurb: string; lines: Line[]; seen: string }

const SCENARIOS: Scenario[] = [
  {
    id: "outage",
    title: "A provider goes down",
    blurb: "Gemini starts returning errors while a request for infrgate/fast is in flight.",
    lines: [
      { stage: 0, text: "Tenant key checked and loaded", tone: "ok" },
      { stage: 1, text: "Requests per minute counted in Redis, under the tenant's limit", tone: "ok" },
      { stage: 2, text: "Request claimed with a pending ledger row", tone: "info" },
      { stage: 3, text: "Model is on the tenant's list and spend is under the cap", tone: "ok" },
      { stage: 4, text: "Providers ranked by health, latency and price: gemini first, openai second", tone: "info" },
      { stage: 5, text: "gemini answers with an error, retried up to 3 times with backoff", tone: "err", code: "503" },
      { stage: 4, text: "Failure counted. Five in 60 seconds opens the breaker for gemini", tone: "warn" },
      { stage: 5, text: "Next provider, openai, answers", tone: "ok", code: "200" },
      { stage: 6, text: "Ledger row settled: provider openai, fallback used, tokens and cost saved", tone: "ok" },
    ],
    seen: "A normal 200 response. Later requests skip gemini until a 30 second cooldown ends, then three probe requests test it.",
  },
  {
    id: "retry",
    title: "The client retries",
    blurb: "A network blip makes the client send the same request twice with the same Idempotency-Key.",
    lines: [
      { stage: 2, text: "Request 1 inserts a pending row for key k1 and commits it", tone: "info" },
      { stage: 5, text: "Request 1 calls the provider", tone: "info" },
      { stage: 2, text: "Request 2 arrives with key k1 while request 1 is still running", tone: "warn", code: "409" },
      { stage: 6, text: "Request 1 finishes. The row becomes completed and the response is stored", tone: "ok", code: "200" },
      { stage: 2, text: "Request 3 arrives with key k1. The stored response is returned", tone: "ok", code: "200" },
      { stage: 2, text: "Request 4 reuses k1 for a different prompt and is refused", tone: "err", code: "422" },
    ],
    seen: "One provider call and one charge. The replay carries an Idempotency-Replayed header.",
  },
  {
    id: "hangup",
    title: "The client hangs up mid-stream",
    blurb: "A user closes the tab while tokens are still streaming.",
    lines: [
      { stage: 5, text: "Tokens stream to the client as server-sent events", tone: "info" },
      { stage: 5, text: "The client disconnects. The request is cancelled", tone: "warn" },
      { stage: 6, text: "The final write is shielded from the cancellation and uses its own database session", tone: "info" },
      { stage: 6, text: "Row saved as partial, with tokens estimated from what was sent", tone: "ok" },
      { stage: 6, text: "Cost added to the tenant's spend in the same transaction", tone: "ok" },
      { stage: 2, text: "The idempotency key is released, so a retry runs for real", tone: "info" },
    ],
    seen: "The provider generated those tokens, so they are recorded and billed even though nobody read them.",
  },
  {
    id: "cap",
    title: "A tenant reaches its cap",
    blurb: "A tenant with a 50 cent monthly cap makes the request that takes it past the line.",
    lines: [
      { stage: 3, text: "Spend is 44 cents of 50, so the request is allowed", tone: "ok" },
      { stage: 5, text: "Provider answers", tone: "ok", code: "200" },
      { stage: 6, text: "Cost added. Spend crosses 90 and 100 percent in one step", tone: "warn" },
      { stage: 6, text: "Two alert jobs are queued in the same transaction as the spend update", tone: "ok" },
      { stage: 6, text: "A worker delivers each webhook once, after checking the URL is not an internal address", tone: "info" },
      { stage: 3, text: "The next request is stopped before any provider is called", tone: "err", code: "403" },
    ],
    seen: "No further spend. At the start of next month the total begins again from zero.",
  },
]

const TONE: Record<Tone, string> = {
  ok: "text-foreground",
  info: "text-foreground/70",
  warn: "text-accent",
  err: "text-[oklch(0.75_0.15_27)]",
}

export function WalkthroughSection() {
  const [active, setActive] = useState(0)
  const [shown, setShown] = useState(0)
  const [started, setStarted] = useState(false)
  const [run, setRun] = useState(0)
  const sectionRef = useRef<HTMLElement>(null)
  const scenario = SCENARIOS[active]

  const reducedMotion = useCallback(
    () => typeof window !== "undefined" && window.matchMedia("(prefers-reduced-motion: reduce)").matches,
    [],
  )

  // Play the first scenario once, when the section scrolls into view.
  useEffect(() => {
    const el = sectionRef.current
    if (!el) return
    const observer = new IntersectionObserver(
      ([entry]) => {
        if (entry.isIntersecting) {
          setStarted(true)
          observer.disconnect()
        }
      },
      { threshold: 0.35 },
    )
    observer.observe(el)
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    if (!started) return
    if (reducedMotion()) {
      setShown(scenario.lines.length)
      return
    }
    setShown(0)
    let count = 0
    const timer = setInterval(() => {
      count += 1
      setShown(count)
      if (count >= scenario.lines.length) clearInterval(timer)
    }, 750)
    return () => clearInterval(timer)
  }, [active, run, started, scenario.lines.length, reducedMotion])

  const visible = scenario.lines.slice(0, shown)
  const current = visible.length ? visible[visible.length - 1].stage : -1
  const reached = new Set(visible.map((l) => l.stage))
  const done = shown >= scenario.lines.length

  return (
    <section id="walkthrough" ref={sectionRef} className="relative py-28 md:py-36 pl-6 md:pl-28 pr-6 md:pr-12">
      <div className="max-w-6xl">
        <SectionHeader title="What happens to a request">
          Every request passes the same seven stages. The interesting part is what each stage does when something goes
          wrong, so pick a failure and watch it play out. These are illustrative walkthroughs of the behaviour in the
          code.
        </SectionHeader>

        <ol className="grid grid-cols-4 gap-px border border-border bg-border md:grid-cols-7" aria-label="Request stages">
          {STAGES.map((stage, i) => (
            <li
              key={stage}
              className={cn(
                "bg-background px-3 py-4 transition-colors duration-300",
                i === STAGES.length - 1 && "col-span-2 md:col-span-1",
                current === i && "bg-accent/10",
              )}
              aria-current={current === i ? "step" : undefined}
            >
              <span
                className={cn(
                  "block font-mono text-[11px] transition-colors duration-300",
                  reached.has(i) ? "text-accent" : "text-muted-foreground/60",
                )}
              >
                {i + 1}
              </span>
              <span
                className={cn(
                  "mt-1 block text-sm transition-colors duration-300",
                  current === i ? "text-accent" : reached.has(i) ? "text-foreground" : "text-muted-foreground",
                )}
              >
                {stage}
              </span>
            </li>
          ))}
        </ol>

        <div className="mt-10 grid gap-10 lg:grid-cols-[18rem_1fr] lg:gap-12">
          <div role="tablist" aria-label="Failure scenarios" className="flex flex-col border-t border-border">
            {SCENARIOS.map((s, i) => (
              <button
                key={s.id}
                role="tab"
                id={`tab-${s.id}`}
                aria-selected={active === i}
                aria-controls="scenario-panel"
                onClick={() => {
                  setStarted(true)
                  setActive(i)
                }}
                className={cn(
                  "border-b border-border py-4 pl-4 pr-2 text-left transition-colors focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-accent",
                  active === i ? "border-l-2 border-l-accent bg-accent/5" : "border-l-2 border-l-transparent hover:bg-foreground/[0.03]",
                )}
              >
                <span
                  className={cn(
                    "block font-[family-name:var(--font-bebas)] text-2xl tracking-tight",
                    active === i ? "text-accent" : "text-foreground",
                  )}
                >
                  {s.title}
                </span>
                <span className="mt-1 block text-sm leading-snug text-muted-foreground">{s.blurb}</span>
              </button>
            ))}
          </div>

          <div id="scenario-panel" role="tabpanel" aria-labelledby={`tab-${scenario.id}`}>
            <div className="min-h-[29rem] border border-border bg-card p-5 md:p-6">
              <ol className="space-y-3" aria-live="polite">
                {visible.map((line, i) => (
                  <li key={`${scenario.id}-${i}`} className="grid grid-cols-[4.5rem_1fr_auto] items-baseline gap-4">
                    <span className="font-mono text-xs text-muted-foreground">{STAGES[line.stage]}</span>
                    <span className={cn("text-sm leading-relaxed", TONE[line.tone ?? "info"])}>{line.text}</span>
                    {line.code ? (
                      <span
                        className={cn(
                          "border px-1.5 py-0.5 font-mono text-[11px]",
                          line.code.startsWith("2") ? "border-foreground/30 text-foreground" : "border-accent/60 text-accent",
                        )}
                      >
                        {line.code}
                      </span>
                    ) : (
                      <span />
                    )}
                  </li>
                ))}
              </ol>
              {!started && <p className="font-mono text-xs text-muted-foreground">Scroll here to start.</p>}
            </div>

            <div className="mt-4 flex flex-wrap items-start justify-between gap-4 border-l-2 border-accent/60 pl-4">
              <p
                className={cn(
                  "max-w-[58ch] text-sm leading-relaxed transition-opacity duration-500",
                  done ? "opacity-100 text-foreground/80" : "opacity-0",
                )}
              >
                <span className="font-medium text-foreground">The client sees: </span>
                {scenario.seen}
              </p>
              {done && (
                <button
                  type="button"
                  onClick={() => setRun((r) => r + 1)}
                  className="font-mono text-xs text-muted-foreground transition-colors hover:text-accent focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
                >
                  Replay
                </button>
              )}
            </div>
          </div>
        </div>
      </div>
    </section>
  )
}
