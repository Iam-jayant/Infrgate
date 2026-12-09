import { SectionHeader } from "@/components/section-header"
import { CodeBlock } from "@/components/code-block"

const providers = ["Gemini", "OpenAI", "Hugging Face"]
const plumbing = ["Provider keys", "Rate limits", "Retries", "Usage tracking"]

/** Two small diagrams, drawn with the page's own tokens so they follow the theme. */
function WithoutDiagram() {
  return (
    <svg viewBox="0 0 420 260" role="img" aria-labelledby="without-title" className="w-full">
      <title id="without-title">
        Without a gateway, your app holds its own keys, limits, retries and usage tracking, and connects to every
        provider directly.
      </title>
      <rect x="10" y="50" width="150" height="160" fill="none" stroke="var(--border)" />
      <text x="26" y="82" className="fill-foreground font-mono" fontSize="13" fontWeight="500">
        Your app
      </text>
      {plumbing.map((item, i) => (
        <text key={item} x="26" y={112 + i * 24} className="fill-muted-foreground font-mono" fontSize="11.5">
          {item}
        </text>
      ))}
      {providers.map((name, i) => {
        const y = 20 + i * 80
        return (
          <g key={name}>
            <line x1="160" y1="130" x2="290" y2={y + 25} stroke="var(--muted-foreground)" strokeOpacity="0.5" />
            <rect x="290" y={y} width="120" height="50" fill="none" stroke="var(--border)" />
            <text x="306" y={y + 30} className="fill-foreground font-mono" fontSize="12">
              {name}
            </text>
          </g>
        )
      })}
    </svg>
  )
}

function WithDiagram() {
  return (
    <svg viewBox="0 0 520 260" role="img" aria-labelledby="with-title" className="w-full">
      <title id="with-title">
        With InfrGate, your app sends one plain request to the gateway, and the gateway holds the keys, limits,
        retries and usage tracking while talking to each provider.
      </title>
      <rect x="10" y="100" width="90" height="60" fill="none" stroke="var(--border)" />
      <text x="26" y="136" className="fill-foreground font-mono" fontSize="13" fontWeight="500">
        Your app
      </text>

      <line x1="100" y1="130" x2="180" y2="130" stroke="var(--accent)" strokeWidth="1.5" />
      <text x="106" y="120" className="fill-accent font-mono" fontSize="10.5">
        one API
      </text>

      <rect x="180" y="30" width="170" height="200" fill="var(--accent)" fillOpacity="0.06" stroke="var(--accent)" />
      <text x="198" y="62" className="fill-accent" fontSize="22" fontFamily="var(--font-bebas)" letterSpacing="1">
        INFRGATE
      </text>
      {plumbing.map((item, i) => (
        <text key={item} x="198" y={96 + i * 26} className="fill-foreground/80 font-mono" fontSize="11.5">
          {item}
        </text>
      ))}
      <text x="198" y="208" className="fill-muted-foreground font-mono" fontSize="10.5">
        in one place
      </text>

      {providers.map((name, i) => {
        const y = 20 + i * 80
        return (
          <g key={name}>
            <line x1="350" y1="130" x2="400" y2={y + 25} stroke="var(--accent)" strokeOpacity="0.55" />
            <rect x="400" y={y} width="112" height="50" fill="none" stroke="var(--border)" />
            <text x="414" y={y + 30} className="fill-foreground font-mono" fontSize="12">
              {name}
            </text>
          </g>
        )
      })}
    </svg>
  )
}

export function IdeaSection() {
  return (
    <section id="idea" className="relative py-28 md:py-36 pl-6 md:pl-28 pr-6 md:pr-12">
      <div className="max-w-6xl">
        <SectionHeader title="Stop rebuilding the same plumbing">
          Every app that calls an AI model ends up building the same things: key management, rate limits, retries for
          when a provider is down, protection from paying twice, and a record of who spent what. InfrGate is that
          plumbing as one service that sits in front of the providers.
        </SectionHeader>

        <div className="grid gap-12 lg:grid-cols-[1fr_1.25fr] lg:gap-16 items-end">
          <figure className="min-w-0">
            <WithoutDiagram />
            <figcaption className="mt-4 max-w-[44ch] text-sm leading-relaxed text-foreground/65">
              Without a gateway, each app carries its own copy of the plumbing, once for every provider it uses.
            </figcaption>
          </figure>
          <figure className="min-w-0">
            <WithDiagram />
            <figcaption className="mt-4 max-w-[44ch] text-sm leading-relaxed text-foreground/65">
              With one, the app sends a plain request. The gateway handles the rest and talks to each provider in its
              own format.
            </figcaption>
          </figure>
        </div>

        <div className="mt-24 grid gap-10 lg:grid-cols-[1fr_1.25fr] lg:gap-16 items-start">
          <div className="min-w-0">
            <h3 className="font-[family-name:var(--font-bebas)] text-3xl md:text-4xl tracking-tight">Switching takes one line</h3>
            <p className="mt-4 max-w-[48ch] leading-relaxed text-foreground/75">
              InfrGate speaks the same request format as OpenAI. Point your existing client at the gateway and use a
              key issued for your tenant. Nothing else in your app changes.
            </p>
          </div>
          <div className="min-w-0">
          <CodeBlock
            label="Python, with the OpenAI client"
            lines={[
              { text: "from openai import OpenAI" },
              { text: "" },
              { text: "client = OpenAI(" },
              { text: '    base_url="https://infrgate.onrender.com/v1",', highlight: true },
              { text: '    api_key="sk-infr_...",  # your tenant key' },
              { text: ")" },
              { text: "" },
              { text: "reply = client.chat.completions.create(" },
              { text: '    model="infrgate/fast",  # served by several providers' },
              { text: '    messages=[{"role": "user", "content": "Hello"}],' },
              { text: ")" },
            ]}
          />
          </div>
        </div>
      </div>
    </section>
  )
}
