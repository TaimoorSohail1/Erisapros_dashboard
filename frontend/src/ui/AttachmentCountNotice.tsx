import type { FTWilliamsReview } from "../types";

export function AttachmentCountNotice({ status }: { status: FTWilliamsReview["schedule_a_attachment_count"] }) {
  if (!status || status.state === "NOT_CHECKED") return null;
  const verified = status.state === "VERIFIED";
  return <div className={`attachment-count-note ${verified ? "verified" : "pending"}`} role="status">
    <strong>{verified ? `Form 5500 · Schedule As attached: ${status.expected_count} — verified` : "Form 5500 · Schedule A attachment count pending"}</strong>
    {!verified ? <span>{status.reason || "The current-year attachment count has not been confirmed."} Other verified updates are retained.</span> : null}
  </div>;
}
