import { SectionHeader } from "@/components/section-header"

const features = [
  {
    title: "One endpoint",
    body: "Send OpenAI-style requests to a single URL. InfrGate talks to Gemini, OpenAI and Hugging Face in their own formats and answers in one.",
    behind: "Provider adapters",
  },
  {
    title: "Keys and tenants",
    body: "Every customer or app gets its own key, its own list of allowed models and its own limits. Keys are stored as hashes, so a leaked database does not leak keys.",
    behind: "SHA-256, constant-time check",
  },
  {
    title: "Limits that hold",
    body: "Requests and tokens per minute for each tenant, plus a monthly spend cap. Over a rate limit, the answer is a 429 with a Retry-After header. Over the cap, a 403 comes back before any provider is called.",
    behind: "Redis sliding window",
  },
  {
    title: "Safe retries",
    body: "Send an Idempotency-Key and a retry never pays twice. A duplicate that arrives mid-request gets a 409. Once the first one finishes, the duplicate gets the saved answer.",
    behind: "Unique claim in Postgres",
  },
  {
    title: "Failover",
    body: "A failing provider is retried, then skipped, and a circuit breaker stops sending it traffic for a while. Models that several providers offer, like infrgate/fast, move to the next one on their own.",
    behind: "Breaker state in Redis",
  },
  {
    title: "Usage you can trust",
    body: "Every request becomes a ledger row with tokens and cost, even if the client hangs up mid-stream. A webhook fires when a tenant passes 50, 75, 90 and 100 percent of its cap.",
    behind: "Postgres ledger and job queue",
  },
]

export function FeaturesSection() {
  return (
    <section id="features" className="relative py-28 md:py-36 pl-6 md:pl-28 pr-6 md:pr-12">
      <div className="max-w-6xl">
        <SectionHeader title="What you get">
          Six things a team would otherwise write and maintain itself, each one checked against the failure it exists
          to prevent.
        </SectionHeader>

        <ul className="border-t border-border">
          {features.map((feature) => (
            <li key={feature.title} className="group border-b border-border">
              <div className="grid gap-4 py-8 md:grid-cols-12 md:gap-10 md:py-10">
                <h3 className="font-[family-name:var(--font-bebas)] text-4xl tracking-tight transition-colors duration-300 group-hover:text-accent md:col-span-4">
                  {feature.title}
                </h3>
                <p className="max-w-[60ch] leading-relaxed text-foreground/75 md:col-span-5">{feature.body}</p>
                <p className="font-mono text-xs leading-relaxed text-muted-foreground md:col-span-3 md:text-right">
                  {feature.behind}
                </p>
              </div>
              <div className="h-px w-12 bg-accent/60 transition-all duration-500 group-hover:w-full" aria-hidden="true" />
            </li>
          ))}
        </ul>

        <p className="mt-10 max-w-[62ch] text-sm leading-relaxed text-muted-foreground">
          Scope: text chat completions, with streaming. Tool calling, images and embeddings are not supported.
        </p>
      </div>
    </section>
  )
}
