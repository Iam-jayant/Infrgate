import type { ReactNode } from "react"

/** Shared section opener: a big Bebas heading, then a plain-language intro. */
export function SectionHeader({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <header className="mb-16 md:mb-20 max-w-3xl">
      <h2 className="font-[family-name:var(--font-bebas)] text-5xl md:text-7xl tracking-tight leading-[0.95]">{title}</h2>
      {children && (
        <p className="mt-6 max-w-[62ch] text-base md:text-lg leading-relaxed text-foreground/75">{children}</p>
      )}
    </header>
  )
}
