import { SectionHeader } from "@/components/section-header"

const decisions = [
  {
    title: "Claim before calling",
    choice:
      "The request is recorded as pending, and committed, before the provider is called. The database's unique constraint picks the winner of a race, so no application lock is needed and it works across several gateway instances.",
    cost: "It stops duplicate calls through the gateway. If the process dies after the provider answers but before the result is saved, a retry will call the provider again.",
  },
  {
    title: "Money in micro-cents",
    choice:
      "One request often costs a fraction of a cent, so costs are stored as whole micro-cents. Integers do not drift, and small requests no longer round down to zero. The ledger row and the tenant's spend change in one transaction.",
    cost: "Spend caps are checked before a call and charged after it, so concurrent requests can overshoot a cap slightly.",
  },
  {
    title: "Redis for speed, Postgres for truth",
    choice:
      "Rate-limit windows, breaker state and health scores live in Redis and can be rebuilt. Anything that costs money lives in Postgres, which is the source of record.",
    cost: "If Redis is unreachable the gateway keeps serving, with limits and breaking switched off. That favours availability over strictness.",
  },
  {
    title: "A breaker that blames the right party",
    choice:
      "Only provider faults count towards opening the breaker: timeouts, rate limits, server errors, bad credentials and unpaid accounts. One tenant's malformed request cannot cut a provider off for everyone.",
    cost: "It trips on a failure count within a time window, so it ignores traffic volume. An error-rate threshold would suit high volume better.",
  },
  {
    title: "Streams that survive a disconnect",
    choice:
      "When a client hangs up, the request is cancelled and so is any cleanup that follows. The final ledger write is shielded from that and runs in its own database session, so usage is still recorded.",
    cost: "Token counts for interrupted streams are estimates based on the text that was sent.",
  },
  {
    title: "A job queue inside Postgres",
    choice:
      "Spend alerts are queued in the same transaction as the spend that triggers them, and workers claim jobs with FOR UPDATE SKIP LOCKED. There is one less system to run, and an alert exists exactly when its spend does.",
    cost: "Webhooks are delivered at least once and are not signed. At high job volume, a dedicated broker is the better tool.",
  },
]

export function DecisionsSection() {
  return (
    <section id="decisions" className="relative py-28 md:py-36 pl-6 md:pl-28 pr-6 md:pr-12">
      <div className="max-w-6xl">
        <SectionHeader title="Decisions and their costs">
          The hard part of a gateway is the edge cases: races, outages, disconnects, rounding. Each choice below says
          what it protects against and what it gives up.
        </SectionHeader>

        <div className="border-t border-border">
          {decisions.map((d) => (
            <article key={d.title} className="grid gap-5 border-b border-border py-9 md:grid-cols-12 md:gap-10 md:py-11">
              <h3 className="font-[family-name:var(--font-bebas)] text-3xl leading-none tracking-tight md:col-span-4 md:text-4xl">
                {d.title}
              </h3>
              <div className="md:col-span-8">
                <p className="max-w-[64ch] leading-relaxed text-foreground/80">{d.choice}</p>
                <p className="mt-4 max-w-[64ch] border-l-2 border-accent/60 pl-4 text-sm leading-relaxed text-foreground/65">
                  <span className="font-medium text-accent">Gives up: </span>
                  {d.cost}
                </p>
              </div>
            </article>
          ))}
        </div>
      </div>
    </section>
  )
}
