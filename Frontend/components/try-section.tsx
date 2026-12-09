import { SectionHeader } from "@/components/section-header"
import { CodeBlock } from "@/components/code-block"

const DEMO_URL = "https://infrgate.onrender.com/"
const DOCS_URL = "https://infrgate.onrender.com/docs"
const REPO_URL = "https://github.com/Iam-jayant/Infrgate"

const linkClass =
  "inline-flex items-center border px-6 py-3 font-mono text-xs uppercase tracking-widest transition-all duration-200 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"

export function TrySection() {
  return (
    <section id="try" className="relative py-28 md:py-36 pl-6 md:pl-28 pr-6 md:pr-12">
      <div className="max-w-6xl">
        <SectionHeader title="Try it">
          Run the whole thing on your machine, or open the hosted demo. It is open source, so the code behind every
          section above is in the repository.
        </SectionHeader>

        <div className="grid gap-12 lg:grid-cols-2 lg:gap-16">
          <div className="min-w-0 space-y-6">
            <h3 className="font-[family-name:var(--font-bebas)] text-3xl tracking-tight">Run it yourself</h3>
            <p className="max-w-[52ch] leading-relaxed text-foreground/75">
              You need Docker and one provider key. Copy the example settings, add the key, and start the gateway,
              the worker, Postgres and Redis together.
            </p>
            <CodeBlock
              label="Terminal"
              lines={[
                { text: "git clone https://github.com/Iam-jayant/Infrgate" },
                { text: "cd Infrgate" },
                { text: "cp .env.example .env   # add ADMIN_API_KEY and a provider key" },
                { text: "docker compose up -d --build", highlight: true },
              ]}
            />
          </div>

          <div className="min-w-0 space-y-6">
            <h3 className="font-[family-name:var(--font-bebas)] text-3xl tracking-tight">Use the hosted demo</h3>
            <p className="max-w-[52ch] leading-relaxed text-foreground/75">
              The demo page streams a real answer and walks through the request as it happens. It needs a tenant key,
              which is limited to a few requests a minute and a small spend cap. It runs on a free tier, so the first
              request after a quiet spell can take about a minute while the server wakes up.
            </p>
            <div className="flex flex-wrap items-center gap-4">
              <a
                href={DEMO_URL}
                target="_blank"
                rel="noopener noreferrer"
                className={`${linkClass} border-accent text-accent hover:bg-accent hover:text-accent-foreground`}
              >
                Open the demo
              </a>
              <a
                href={DOCS_URL}
                target="_blank"
                rel="noopener noreferrer"
                className={`${linkClass} border-foreground/20 text-foreground hover:border-accent hover:text-accent`}
              >
                API reference
              </a>
              <a
                href={REPO_URL}
                target="_blank"
                rel="noopener noreferrer"
                className={`${linkClass} border-transparent px-0 text-muted-foreground hover:text-foreground`}
              >
                Source on GitHub
              </a>
            </div>
          </div>
        </div>

        <footer className="mt-28 flex flex-col gap-3 border-t border-border/40 pt-8 md:flex-row md:items-baseline md:justify-between">
          <p className="font-mono text-xs text-muted-foreground">InfrGate, built by Iam-jayant. MIT licensed.</p>
          <p className="font-mono text-xs text-muted-foreground">A portfolio project: designed, built and deployed end to end.</p>
        </footer>
      </div>
    </section>
  )
}
