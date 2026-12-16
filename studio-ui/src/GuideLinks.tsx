import { ArrowUpRight, BookOpen } from "lucide-react";
import { buttonVariants } from "@/components/ui/button";
import {
  guideLink,
  guideLinks,
  guidesIndex,
  type GuideId,
} from "./guide-links";

// Both guides, on the API & SDK screen beside the API reference.
export function GuideLinks() {
  return (
    <section
      className="contract-card guide-links"
      aria-labelledby="guide-links-heading"
    >
      <h3 className="contract-card-heading" id="guide-links-heading">
        <BookOpen size={18} aria-hidden="true" /> Guides
      </h3>
      {guideLinks.map((guide) => (
        <div className="contract-actions items-center" key={guide.id}>
          <a
            className={buttonVariants({ variant: "outline", size: "sm" })}
            href={guide.href}
            target="_blank"
            rel="noopener"
          >
            Open the {guide.name}
            <span className="sr-only"> (opens in a new tab)</span>{" "}
            <ArrowUpRight size={15} aria-hidden="true" />
          </a>
          <span className="section-description">{guide.summary}</span>
        </div>
      ))}
      <p className="section-description">
        <a href={guidesIndex} target="_blank" rel="noopener">
          All guides (opens in a new tab)
        </a>
      </p>
    </section>
  );
}

// One line for the place where a person starts, such as the New workflow dialog.
export function GuideHint({ guide }: { guide: GuideId }) {
  const link = guideLink(guide);
  return (
    <p className="field-hint">
      New to this? Read the{" "}
      <a href={link.href} target="_blank" rel="noopener">
        {link.name} (opens in a new tab)
      </a>
      .
    </p>
  );
}
