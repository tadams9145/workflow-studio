import { ReviewInbox } from "@/ReviewInbox";
import { PricingV2Inbox } from "@/PricingV2Inbox";
import { isPricingV2Run } from "@/pricing-v2";
import type { WorkspaceState } from "@/useStudioWorkspace";

export default function ReviewInboxView({
  active,
  api,
  busy,
  canReview,
  openRunHistory,
  reviewIdentity,
  routeReviewId,
  selectReview,
  subject,
  work,
}: WorkspaceState["reviews"]) {
  // A pricing review version 2 run opens in its own packet (lane 9B); every other review ID
  // stays with the review inbox.
  const pricingV2Run = isPricingV2Run(routeReviewId) ? routeReviewId : undefined;
  return (
    <div hidden={!active}>
      <PricingV2Inbox
        key={`pricing-v2:${reviewIdentity}`}
        api={api}
        canReview={canReview}
        runId={pricingV2Run}
        onSelect={selectReview}
        busy={busy}
        work={work}
      />
      <ReviewInbox
        key={reviewIdentity}
        activeView={active}
        reviewId={pricingV2Run ? undefined : routeReviewId}
        onSelect={selectReview}
        api={api}
        subject={subject}
        canReview={canReview}
        busy={busy}
        work={work}
        openRun={openRunHistory}
        selectFirst={!pricingV2Run}
      />
    </div>
  );
}
