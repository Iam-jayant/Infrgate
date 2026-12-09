import { SectionHeader } from "@/components/section-header"

const stack = [
  { layer: "Gateway", tech: "Python, FastAPI", why: "Async from request to database, with one pooled HTTP client shared by every provider call." },
  { layer: "Database", tech: "PostgreSQL on Supabase", why: "Tenants, keys, the usage ledger and the job queue, all behind row-level security." },
  { layer: "Fast state", tech: "Redis on Upstash", why: "Rate-limit windows, circuit breaker state and provider health scores." },
  { layer: "Providers", tech: "Gemini, OpenAI, Hugging Face", why: "One adapter each, behind one interface. Adding a provider means writing one adapter." },
  { layer: "Clients", tech: "Python and TypeScript SDKs", why: "A gateway client with retries for Python, and in-memory versions of the same primitives for TypeScript." },
  { layer: "Hosting", tech: "Render and Vercel", why: "The gateway runs as a container on Render. This page runs on Vercel." },
  { layer: "Checks", tech: "102 gateway tests", why: "Plus 39 for the Python SDK and 34 for the TypeScript SDK. Failure paths were also run against real Postgres and Redis." },
]

export function StackSection() {
  return (
    <section id="stack" className="relative py-28 md:py-36 pl-6 md:pl-28 pr-6 md:pr-12">
      <div className="max-w-6xl">
        <SectionHeader title="Built with" />

        <dl className="border-t border-border">
          {stack.map((row) => (
            <div key={row.layer} className="grid gap-2 border-b border-border py-6 md:grid-cols-12 md:gap-10">
              <dt className="font-mono text-xs text-muted-foreground md:col-span-2 md:pt-1.5">{row.layer}</dt>
              <dd className="font-[family-name:var(--font-bebas)] text-3xl leading-none tracking-tight md:col-span-4">{row.tech}</dd>
              <dd className="max-w-[56ch] leading-relaxed text-foreground/75 md:col-span-6">{row.why}</dd>
            </div>
          ))}
        </dl>
      </div>
    </section>
  )
}
