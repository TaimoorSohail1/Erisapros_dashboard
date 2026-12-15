import { RefreshCw } from "lucide-react";
import type { FilingDetail } from "../types";
import { processingLabel } from "../filingProcessing";
import { formatDate } from "../utils";

function time(value?: string | null) {
  if (!value) return "Not available";
  return formatDate(/(?:Z|[+-]\d\d:\d\d)$/i.test(value) ? value : value + "Z");
}

export function FilingProcessingNotice({ filing, busy, onRetry }: {
  filing: FilingDetail; busy: boolean; onRetry: () => void;
}) {
  const summary = filing.processing_summary;
  const skipped = summary?.skipped_broker_count || 0;
  const actions = filing.ftw_review?.schedule_a_broker_roster?.merge_actions || [];
  return <section className="filing-processing-notice card" aria-label="Processing history and retry">
    <div className="filing-processing-heading">
      <div><strong role="status">{processingLabel(filing)}</strong>
        <p>Uploaded {time(filing.created_at)} · Last processed {time(summary?.last_processed_at)} · Last verified {time(summary?.last_verified_at)}</p></div>
      <button className="button secondary" type="button" disabled={busy || !summary?.retry_available}
        title={summary?.retry_unavailable_reason || "Retest this Schedule A using its stored documents"} onClick={onRetry}>
        <RefreshCw size={15} /> {busy ? "Queuing retry…" : "Retry extraction"}
      </button>
    </div>
    {summary?.last_duplicate_detected_at ? <p className="filing-processing-detail">
      Duplicate detected {time(summary.last_duplicate_detected_at)} — existing record reused; processing was not restarted.
    </p> : null}
    {skipped > 0 ? <details className="filing-processing-detail">
      <summary>Some broker payments were skipped ({skipped} {skipped === 1 ? "entry" : "entries"})</summary>
      <p>Eligible updates continue automatically. Skipped payments are not included in the verified update.</p>
      <ul>{actions.filter(action => action.action === "SKIPPED").map((action,index) => <li key={index}>
        {filing.schedule_a_broker_rows?.[action.extracted_index]?.name || `Broker entry ${action.extracted_index + 1}`}: {action.reason || "Recipient could not be uniquely matched."}
      </li>)}</ul>
    </details> : null}
  </section>;
}
