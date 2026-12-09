import { HeroSection } from "@/components/hero-section"
import { IdeaSection } from "@/components/idea-section"
import { FeaturesSection } from "@/components/features-section"
import { WalkthroughSection } from "@/components/walkthrough-section"
import { DecisionsSection } from "@/components/decisions-section"
import { StackSection } from "@/components/stack-section"
import { TrySection } from "@/components/try-section"
import { SideNav } from "@/components/side-nav"

export default function Page() {
  return (
    <main className="relative min-h-screen">
      <SideNav />
      <div className="grid-bg fixed inset-0 opacity-30" aria-hidden="true" />

      <div className="relative z-10">
        <HeroSection />
        <IdeaSection />
        <FeaturesSection />
        <WalkthroughSection />
        <DecisionsSection />
        <StackSection />
        <TrySection />
      </div>
    </main>
  )
}
