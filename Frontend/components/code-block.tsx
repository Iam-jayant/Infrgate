"use client"

import { useState } from "react"
import { cn } from "@/lib/utils"

export type CodeLine = { text: string; highlight?: boolean }

/** A copyable code sample. Highlighted lines mark the part that matters. */
export function CodeBlock({ label, lines }: { label: string; lines: CodeLine[] }) {
  const [copied, setCopied] = useState(false)

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(lines.map((l) => l.text).join("\n"))
      setCopied(true)
      setTimeout(() => setCopied(false), 1800)
    } catch {
      /* Clipboard can be blocked; the text is still selectable. */
    }
  }

  return (
    <figure className="border border-border bg-card">
      <figcaption className="flex items-center justify-between border-b border-border px-4 py-2">
        <span className="font-mono text-xs text-muted-foreground">{label}</span>
        <button
          type="button"
          onClick={copy}
          className="font-mono text-xs text-muted-foreground transition-colors hover:text-accent focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
        >
          {copied ? "Copied" : "Copy"}
        </button>
      </figcaption>
      <pre className="overflow-x-auto px-4 py-4 font-mono text-[12.5px] leading-relaxed">
        <code>
          {lines.map((line, i) => (
            <span key={i} className={cn("block", line.highlight ? "text-accent" : "text-foreground/80")}>
              {line.text || " "}
            </span>
          ))}
        </code>
      </pre>
    </figure>
  )
}
