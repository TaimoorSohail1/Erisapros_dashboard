from datetime import datetime
import re
from app.config import get_settings
from app.models import DocumentType, ExtractedField, ExtractedFieldStatus, FieldPriority, FieldRule, FieldRuleMappingMode, FilingStatus, FormType, NormalizedExtractionField
from app.services.field_rules import find_rule_for_field, form_type_for_rule, is_retired_field, normalize_name, rules_for_form_type
from app.services.single_value_policy import informational_validation


def map_extraction_to_rules(
    filing_id: str,
    fields: list[NormalizedExtractionField],
    form_type: FormType | None = None,
    source_document_type: DocumentType | None = None,
    rules: list[FieldRule] | None = None,
):
    settings = get_settings()
    low_confidence_threshold = settings.low_confidence_threshold
    now = datetime.utcnow()
    mapped_by_rule: dict[str, ExtractedField] = {}
    unmapped: list[ExtractedField] = []
    field_rules = rules_for_form_type(form_type, rules)

    for field in fields:
        if is_retired_field(field):
            continue
        field_rule = find_rule_for_field(field.field_name, field_rules)
        confidence = normalize_confidence(field.confidence)
        blocking_results = [item for item in field.validation_results
                            if item.status == 'ERROR' and not informational_validation(item)]
        review_required = bool(blocking_results or (
            str(field.decision).upper() == 'REVIEW_REQUIRED' and not field.validation_results))
        status = ExtractedFieldStatus.MATCHED
        extraction_only = bool(field_rule and field_rule.mapping_mode == FieldRuleMappingMode.EXTRACTION_ONLY)
        status_reason = (
            "Matched to extraction-only field rule; never sent to FT Williams."
            if extraction_only
            else "Matched to FT Williams field rule."
        )
        if field_rule and field_rule.priority == FieldPriority.IGNORE:
            status = ExtractedFieldStatus.IGNORED
            status_reason = "Field rule is marked ignore."
        elif not field_rule:
            status = ExtractedFieldStatus.UNMAPPED
            status_reason = "No Field Rules alias matched this extracted field."
        elif (source_document_type == DocumentType.PLAN_WORKSHEET and any(
                item.validator == 'worksheet_participant_source_missing' and item.status == 'ERROR'
                for item in field.validation_results)):
            status = ExtractedFieldStatus.LOW_CONFIDENCE
            status_reason = 'Worksheet participant count is present but unreadable; review required.'
        elif is_placeholder_value(field.value) or is_semantically_invalid_value(field, form_type):
            status = ExtractedFieldStatus.MISSING
            status_reason = (
                "Extractor returned a value that is not semantically valid for this field."
                if is_semantically_invalid_value(field, form_type)
                else "Extractor matched the field name but did not return a value."
            )
        elif review_required:
            status = ExtractedFieldStatus.LOW_CONFIDENCE
            reasons = "; ".join(item.reason for item in field.validation_results
                                if str(item.status).upper() == "ERROR" and item.reason)
            status_reason = "Extraction requires review; automatic proposal withheld." + (" " + reasons if reasons else "")
        elif confidence < low_confidence_threshold:
            status = ExtractedFieldStatus.LOW_CONFIDENCE
            status_reason = f"Confidence {confidence:.0%} is below the {low_confidence_threshold:.0%} review threshold."

        extracted = ExtractedField(
            filing_id=filing_id,
            source_field_name=field_rule.label if field_rule else field.field_name,
            normalized_field_name=normalize_name(field_rule.label if field_rule else field.field_name),
            mapped_rule_key=field_rule.key if field_rule else None,
            mapped_label=field_rule.label if field_rule else None,
            ftw_field=field_rule.ftw_field if field_rule and not extraction_only else None,
            xml_tag=field_rule.xml_tag if field_rule and not extraction_only else None,
            priority=field_rule.priority if field_rule else FieldPriority.LOW,
            value="" if is_placeholder_value(field.value) or is_semantically_invalid_value(field, form_type) else field.value,
            proposed_value="" if review_required or is_placeholder_value(field.value) or is_semantically_invalid_value(field, form_type) else field.value,
            confidence=confidence,
            page=field.page,
            source_text=field.source_text,
            source_document_type=source_document_type,
            form_type=form_type or (form_type_for_rule(field_rule) if field_rule else None),
            status=status,
            status_reason=status_reason,
            validation_results=field.validation_results,
            created_at=now,
            updated_at=now,
        )
        from app.services.schedule_a_scalar_context import normalize_money_proposal
        normalize_money_proposal(extracted)
        if not field_rule:
            unmapped.append(extracted)
            continue

        current = mapped_by_rule.get(field_rule.key)
        if not current or extraction_rank(extracted) > extraction_rank(current):
            mapped_by_rule[field_rule.key] = extracted

    mapped = list(mapped_by_rule.values())
    extracted_rule_keys = {field.mapped_rule_key for field in mapped if field.mapped_rule_key}
    present_keys = {
        field.mapped_rule_key
        for field in mapped
        if field.mapped_rule_key and str(field.proposed_value or "").strip() and field.status != ExtractedFieldStatus.IGNORED
    }
    missing_fields = []
    for field_rule in field_rules:
        if field_rule.priority != FieldPriority.IGNORE and field_rule.key not in present_keys and field_rule.key not in extracted_rule_keys:
            missing_fields.append(
                ExtractedField(
                    filing_id=filing_id,
                    source_field_name=field_rule.label,
                    normalized_field_name=normalize_name(field_rule.label),
                    mapped_rule_key=field_rule.key,
                    mapped_label=field_rule.label,
                    ftw_field=(field_rule.ftw_field if field_rule.mapping_mode != FieldRuleMappingMode.EXTRACTION_ONLY else None),
                    xml_tag=(field_rule.xml_tag if field_rule.mapping_mode != FieldRuleMappingMode.EXTRACTION_ONLY else None),
                    priority=field_rule.priority,
                    source_document_type=source_document_type,
                    form_type=form_type or form_type_for_rule(field_rule),
                    value="",
                    proposed_value="",
                    confidence=0,
                    status=ExtractedFieldStatus.MISSING,
                    status_reason=(
                        f"{field_rule.priority.value} priority extraction-only field was not found in the extraction output."
                        if field_rule.mapping_mode == FieldRuleMappingMode.EXTRACTION_ONLY
                        else f"{field_rule.priority.value} priority FT Williams field was not found in the extraction output."
                    ),
                    created_at=now,
                    updated_at=now,
                )
            )

    all_fields = [*mapped, *missing_fields, *dedupe_unmapped_fields(unmapped)]
    from app.services.question_11_policy import apply_question_11_policy
    for field in all_fields:
        apply_question_11_policy(field)
    low_confidence_count = len([field for field in all_fields if field.status == ExtractedFieldStatus.LOW_CONFIDENCE])
    unmapped_count = len([field for field in all_fields if field.status == ExtractedFieldStatus.UNMAPPED])
    missing_high_priority_count = len([field for field in all_fields if field.status == ExtractedFieldStatus.MISSING and field.priority == FieldPriority.HIGH])
    missing_medium_priority_count = len([field for field in all_fields if field.status == ExtractedFieldStatus.MISSING and field.priority == FieldPriority.MEDIUM])
    missing_low_priority_count = len([field for field in all_fields if field.status == ExtractedFieldStatus.MISSING and field.priority == FieldPriority.LOW])
    scored = [field for field in all_fields if field.status != ExtractedFieldStatus.MISSING and field.priority != FieldPriority.IGNORE]
    overall_confidence = sum(field.confidence for field in scored) / len(scored) if scored else 0
    status = FilingStatus.NEEDS_REVIEW if missing_high_priority_count or low_confidence_count or unmapped_count else FilingStatus.READY_FOR_APPROVAL

    return {
        "fields": all_fields,
        "low_confidence_count": low_confidence_count,
        "missing_high_priority_count": missing_high_priority_count,
        "missing_medium_priority_count": missing_medium_priority_count,
        "missing_low_priority_count": missing_low_priority_count,
        "unmapped_count": unmapped_count,
        "overall_confidence": overall_confidence,
        "status": status,
    }


def normalize_confidence(value: float) -> float:
    if value > 1:
        return min(value / 100, 1)
    if value < 0:
        return 0
    return min(value, 1)


def is_placeholder_value(value: object) -> bool:
    text = str(value or "").strip().lower()
    if text in {"", "missing", "unreadable", "blank", "none", "null", "obscured", "not provided", "not shown", "not visible", "redacted"}:
        return True
    return any(marker in text for marker in ["obscured", "redaction", "redacted", "not visible", "unreadable"])


def is_semantically_invalid_value(
    field: NormalizedExtractionField,
    form_type: FormType | None,
) -> bool:
    """Reject values whose shape cannot represent the mapped business field."""
    if form_type != FormType.SCHEDULE_A:
        return False
    name = normalize_name(field.field_name)
    value = str(field.value or "").strip()
    if name.startswith("3a name of agent broker person"):
        return not bool(re.search(r"[A-Za-z]", value))
    return False


def extraction_rank(field: ExtractedField) -> tuple[int, float, int]:
    status_rank = {
        ExtractedFieldStatus.MATCHED: 3,
        ExtractedFieldStatus.LOW_CONFIDENCE: 2,
        ExtractedFieldStatus.MISSING: 1,
        ExtractedFieldStatus.IGNORED: 0,
        ExtractedFieldStatus.UNMAPPED: 0,
    }.get(field.status, 0)
    return (status_rank, field.confidence, 0)


def dedupe_unmapped_fields(fields: list[ExtractedField]) -> list[ExtractedField]:
    seen: set[tuple[str, str]] = set()
    deduped: list[ExtractedField] = []
    for field in fields:
        key = (field.normalized_field_name, str(field.proposed_value or "").strip().lower())
        if key in seen:
            continue
        seen.add(key)
        deduped.append(field)
    return deduped
