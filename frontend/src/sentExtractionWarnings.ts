import type { FTWilliamsReview } from "./types";

type UpdateResult = NonNullable<FTWilliamsReview["update_results"]>[number];

// Presentation only: never use this annotation to decide whether to send.
export function sentExtractionWarnings(result: UpdateResult, review: FTWilliamsReview): string[] {
  if (result.status !== "VERIFIED") return [];
  const candidates = (review.fields || []).filter((field) => result.field_id
    ? field.field_id === result.field_id
    : Boolean(result.tag && result.form_type && field.ftw_tag === result.tag && field.form_type === result.form_type));
  if (candidates.length !== 1) return [];
  const field = candidates[0];
  // A refreshed comparison may describe a different proposal from the one sent.
  const sentSource = result.source_value ?? result.sent_value;
  if (sentSource == null || ![field.proposed_value, field.validation_normalized_value]
    .some((value) => value != null && value.trim() === sentSource.trim())) return [];
  const warnings = (field.processing_warnings || []).filter((warning) =>
    /confidence|corroborat|competing|candidates? disagree|source.*(?:unavailable|missing|requires|disagrees?|conflict|not.*verified)|(?:incomplete|unclear|ambiguous)|extraction.*review/i.test(warning));
  if (field.confidence < 0.8) warnings.push("Extraction confidence was low.");
  return [...new Set(warnings)];
}
