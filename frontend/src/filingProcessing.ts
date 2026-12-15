import type { Filing } from "./types";

export function activeExtraction(filing: Filing) {
  return ["QUEUED", "SENT_TO_GROUNDX", "EXTRACTING", "RAW_EXTRACTION_SAVED", "MAPPING"]
    .includes(filing.processing_summary?.extraction_status || "");
}

export function processingLabel(filing: Filing) {
  const summary = filing.processing_summary;
  if (activeExtraction(filing)) {
    if (summary?.extraction_status === "QUEUED") return summary.is_reprocessing ? "Reprocessing queued" : "Extraction queued";
    if (summary?.extraction_status === "MAPPING" || summary?.extraction_status === "RAW_EXTRACTION_SAVED") return "Preparing extracted values";
    return summary?.is_reprocessing ? "Reprocessing — extracting" : "Extracting";
  }
  if (summary?.extraction_status === "FAILED" || filing.automation_status === "FAILED" || filing.status === "FAILED") return "Processing failed";
  if (filing.ftw_send_operation_state === "VERIFYING") return "Verifying FT Williams update";
  if (filing.ftw_send_operation_state === "RUNNING") return "Updating FT Williams";
  if (filing.automation_status === "COMPLETED") return "Completed";
  if (filing.automation_status === "SAFE_TO_SEND") return "Preparing FT Williams update";
  if (filing.automation_status === "PROCESSING") return "Checking FT Williams and processing updates";
  return "Processing history";
}
