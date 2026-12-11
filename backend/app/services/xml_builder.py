from datetime import datetime
from decimal import Decimal, InvalidOperation
from html import escape
import re
import xml.etree.ElementTree as ET
from app.config import get_settings
from app.ftw_credentials import replace_ftw_xml_key
from app.models import ExtractedField, ExtractedFieldStatus, FieldPriority, FormType
from app.services.ftwilliams_contract import (
    FTWFieldValidationIssue,
    FTWPayloadValidationError,
    normalize_ftw_update_value,
)
from app.services.ftwilliams_tags import (
    SCHEDULE_A_CURRENT_TAGS_BY_RULE,
    SCHEDULE_A_TAGS_BY_RULE,
    resolve_ftw_current_value,
    resolve_ftw_tag,
    resolve_ftw_update_tag,
    values_meaningfully_different,
)
from app.services.schedule_a_broker_matching import normalize_schedule_a_broker_subparts, broker_identity_is_confirmed
from app.services.schedule_a_customer_rules import canonical_broker_payment_purpose


FTW_DATE_TAGS = {
    "PlanEffDate",
    "InsPolicyFromDate",
    "InsPolicyToDate",
    "PlanYearBeginDate",
    "PlanYearEndDate",
}

FTW_INDICATOR_TAGS = {
    "FundingInsuranceInd",
    "FundingCdSection412Ind",
    "FundingTrustInd",
    "FundingGeneralAssetInd",
    "BenefitInsuranceInd",
    "BenefitCdSection412Ind",
    "BenefitTrustInd",
    "BenefitGeneralAssetInd",
    "OverrideCommissionsAndFees",
}

FTW_ONE_TWO_BOOLEAN_TAGS = {
    "InsFailProvideInfoInd",
}

FORM_5500_INDICATOR_GROUPS = {
    "form_5500_part_ii_9_plan_funding_arrangement": [
        ("FundingInsuranceInd", ("insurance",)),
        ("FundingCdSection412Ind", ("412", "code section")),
        ("FundingTrustInd", ("trust",)),
        ("FundingGeneralAssetInd", ("general assets", "general asset", "sponsor")),
    ],
    "form_5500_part_ii_10a_plan_benefit_arrangement": [
        ("BenefitInsuranceInd", ("insurance",)),
        ("BenefitCdSection412Ind", ("412", "code section")),
        ("BenefitTrustInd", ("trust",)),
        ("BenefitGeneralAssetInd", ("general assets", "general asset", "sponsor")),
    ],
}

SCHEDULE_A_REPLACEMENT_CONTROL_TAGS = {
    "TransactionType",
    "EditCheck",
    "CustomerID",
    "PlanID",
    "FTWCustomerID",
    "FTWPlanID",
    "FTWSeqNo",
    "Year",
    "Type",
    "ErrorCode",
    "ErrorDesc",
    "StatusSuccess",
    "Broker",
    "DOLSubPartData",
}

SCHEDULE_A_BROKER_FIELD_BASES = (
    "ProvinceOrState",
    "AddressLine1",
    "AddressLine2",
    "FeesPdText",
    "CommPdAmt",
    "FeesPdAmt",
    "ForeignAddy",
    "PostalCode",
    "ZipCode",
    "Country",
    "State",
    "City",
    "Code",
    "Name",
)


def build_proposed_ftw_xml(fields: list[ExtractedField]) -> str:
    return replace_ftw_xml_key(build_ftw_update_xml(fields))


def build_ftw_update_xml(
    fields: list[ExtractedField],
    *,
    customer_id: str | None = None,
    plan_id: str | None = None,
    year: str | None = None,
    ftw_customer_id: str | None = None,
    ftw_plan_id: str | None = None,
    ftw_seq_no: str | None = None,
    form_5500_current_values: dict[str, str] | None = None,
    schedule_a_current_values: dict[str, str] | None = None,
    schedule_a_broker_rows: list | None = None,
    include_5500: bool = True,
    include_schedule_a: bool = True,
) -> str:
    settings = get_settings()
    key_id = settings.ftwlink_key_id or "[FTWLINK_KEY_ID]"
    filing_year = year or get_value(fields, "form_5500_part_i_7_plan_year_ending_date") or get_value(fields, "schedule_a_part_iv_4e_plan_year_ending_date") or "[Year]"
    data_batches: list[str] = []
    if include_5500:
        form_5500_xml = _document_xml(
            "DOL5500Data",
            fields,
            FormType.FORM_5500,
            transaction_type="1",
            customer_id=customer_id,
            plan_id=plan_id,
            year=filing_year,
            ftw_customer_id=ftw_customer_id,
            ftw_plan_id=ftw_plan_id,
            current_values=form_5500_current_values,
            ftw_seq_no=None,
        )
        if form_5500_xml:
            data_batches.append(form_5500_xml)
    if include_schedule_a:
        schedule_a_xml = _document_xml(
            "DOLScheduleAData",
            fields,
            FormType.SCHEDULE_A,
            transaction_type="2",
            customer_id=customer_id,
            plan_id=plan_id,
            year=filing_year,
            ftw_customer_id=ftw_customer_id,
            ftw_plan_id=ftw_plan_id,
            current_values=schedule_a_current_values,
            ftw_seq_no=ftw_seq_no,
            preserve_current_values=bool(schedule_a_current_values),
            schedule_a_broker_rows=schedule_a_broker_rows,
        )
        if schedule_a_xml:
            data_batches.append(schedule_a_xml)
    if not data_batches:
        data_batches.append("    <!-- No approved FT Williams fields are available yet. -->")
    documents_xml = "\n".join(data_batches)
    return f'''<?xml version="1.0" encoding="utf-8"?>
<ftwLink>
  <KeyID>{escape(key_id)}</KeyID>
  <DataBatch>
{documents_xml}
  </DataBatch>
</ftwLink>'''


def build_single_document_update_xml(
    data_tag: str,
    fields: list[ExtractedField],
    form_type: FormType,
    *,
    transaction_type: str,
    customer_id: str | None = None,
    plan_id: str | None = None,
    year: str | None = None,
    ftw_customer_id: str | None = None,
    ftw_plan_id: str | None = None,
    ftw_seq_no: str | None = None,
    current_values: dict[str, str] | None = None,
    preserve_current_values: bool = False,
    schedule_a_broker_rows: list | None = None,
) -> str:
    settings = get_settings()
    key_id = settings.ftwlink_key_id or "[FTWLINK_KEY_ID]"
    filing_year = year or get_value(fields, "form_5500_part_i_7_plan_year_ending_date") or get_value(fields, "schedule_a_part_iv_4e_plan_year_ending_date") or "[Year]"
    document_xml = _document_xml(
        data_tag,
        fields,
        form_type,
        transaction_type=transaction_type,
        customer_id=customer_id,
        plan_id=plan_id,
        year=filing_year,
        ftw_customer_id=ftw_customer_id,
        ftw_plan_id=ftw_plan_id,
        current_values=current_values,
        ftw_seq_no=ftw_seq_no,
        preserve_current_values=preserve_current_values,
        schedule_a_broker_rows=schedule_a_broker_rows,
    )
    return f'''<?xml version="1.0" encoding="utf-8"?>
<ftwLink>
  <KeyID>{escape(key_id)}</KeyID>
  <DataBatch>
{document_xml or "    <!-- No approved FT Williams fields are available yet. -->"}
  </DataBatch>
</ftwLink>'''


def build_schedule_a_records_update_xml(
    records: list[dict],
    matched_ftw_seq_no: str | None,
    fields: list[ExtractedField],
    *,
    all_record_fields: list[ExtractedField] | None = None,
    add_new_fields: list[ExtractedField] | None = None,
    new_schedule_desc: str | None = None,
    transaction_type: str = "2",
    customer_id: str | None = None,
    plan_id: str | None = None,
    year: str | None = None,
    ftw_customer_id: str | None = None,
    ftw_plan_id: str | None = None,
    schedule_a_broker_rows: list | None = None,
    form_5500_current_values: dict[str, str] | None = None,
    replace_broker_roster: bool = False,
    merge_broker_roster: bool = False,
) -> str:
    settings = get_settings()
    key_id = settings.ftwlink_key_id or "[FTWLINK_KEY_ID]"
    filing_year = year or get_value(fields, "schedule_a_part_iv_4e_plan_year_ending_date") or get_value(fields, "form_5500_part_i_7_plan_year_ending_date") or "[Year]"
    matched_seq = str(matched_ftw_seq_no or "").strip()
    documents: list[str] = []
    for record in sorted(records, key=lambda item: _record_sort_key(item.get("ftw_seq_no"))):
        record_seq = str(record.get("ftw_seq_no") or "").strip()
        selected_record = bool(matched_seq and record_seq == matched_seq)
        update_fields = _merge_record_update_fields(all_record_fields or [], fields if selected_record else [])
        current_values = record.get("query_results") or {}
        if not isinstance(current_values, dict) or not current_values:
            continue
        document_xml = _schedule_a_record_document_xml(
            update_fields,
            current_values,
            transaction_type=transaction_type,
            customer_id=customer_id,
            plan_id=plan_id,
            year=filing_year,
            ftw_customer_id=ftw_customer_id,
            ftw_plan_id=ftw_plan_id,
            schedule_a_broker_rows=schedule_a_broker_rows if selected_record else None,
            query_subparts=record.get("query_subparts") or {},
            replace_broker_roster=selected_record and replace_broker_roster,
            merge_broker_roster=selected_record and merge_broker_roster,
            # A selected policy/count update is not a compensation decision.
            # Only recompute the no-payment checkbox when payment data is part
            # of this send; preserve even a blank/absent existing checkbox otherwise.
            derive_payment_indicator=selected_record and (
                any(row is not None for row in schedule_a_broker_rows or []) or replace_broker_roster
                or any(
                    tag in {"InsBrokerCommTotAmt", "InsBrokerFeesTotAmt", "OverrideCommissionsAndFees"}
                    or _schedule_a_broker_tag_index(tag) is not None
                    for tag in update_values_for_form(update_fields, FormType.SCHEDULE_A)
                )
            ),
        )
        if document_xml:
            documents.append(document_xml)
    if add_new_fields:
        new_current_values = {"ScheduleDesc": new_schedule_desc or _schedule_desc_from_fields(add_new_fields, records)}
        # The caller supplies the freshly queried parent for this exact plan/year.
        # Never inherit another Schedule A's carrier, policy, broker or header data.
        for target, source in {
            "PlanName": "PlanName", "PlanSponsorName": "SDName", "EIN": "SDEIN",
            "PlanNum": "SponsDfePlanNum", "PlanYearBeginDate": "PlanYearBeginDate",
            "PlanYearEndDate": "PlanYearEndDate",
        }.items():
            value = (form_5500_current_values or {}).get(source)
            if str(value or "").strip():
                new_current_values[target] = normalize_ftw_update_value(
                    FormType.SCHEDULE_A, target, value, uppercase_text=True)
        document_xml = _schedule_a_record_document_xml(
            add_new_fields,
            new_current_values,
            transaction_type=transaction_type,
            customer_id=customer_id,
            plan_id=plan_id,
            year=filing_year,
            ftw_customer_id=ftw_customer_id,
            ftw_plan_id=ftw_plan_id,
            schedule_a_broker_rows=schedule_a_broker_rows,
            derive_payment_indicator=True,
            replace_broker_roster=replace_broker_roster,
            merge_broker_roster=merge_broker_roster,
        )
        if document_xml and len(update_values_for_form(add_new_fields, FormType.SCHEDULE_A)) > 0:
            documents.append(document_xml)
    joined = "\n".join(documents) or "    <!-- No approved FT Williams Schedule A records are available yet. -->"
    return f'''<?xml version="1.0" encoding="utf-8"?>
<ftwLink>
  <KeyID>{escape(key_id)}</KeyID>
  <DataBatch>
{joined}
  </DataBatch>
</ftwLink>'''


def _merge_record_update_fields(
    all_record_fields: list[ExtractedField],
    selected_record_fields: list[ExtractedField],
) -> list[ExtractedField]:
    merged: dict[str, ExtractedField] = {}
    for field in [*all_record_fields, *selected_record_fields]:
        key = str(field.mapped_rule_key or field.id or field.ftw_field or field.xml_tag or id(field))
        merged[key] = field
    return list(merged.values())


def combine_ftw_update_xml(*documents: str | None) -> str:
    data_batches = [
        inner
        for document in documents
        if document and (inner := _data_batch_inner(document)).strip() and "No approved FT Williams" not in inner
    ]
    joined = "\n".join(data_batches) or "    <!-- No approved FT Williams fields are available yet. -->"
    return f'''<?xml version="1.0" encoding="utf-8"?>
<ftwLink>
  <KeyID>***</KeyID>
  <DataBatch>
{joined}
  </DataBatch>
</ftwLink>'''


def _document_xml(
    data_tag: str,
    fields: list[ExtractedField],
    form_type: FormType,
    *,
    transaction_type: str,
    customer_id: str | None,
    plan_id: str | None,
    year: str | None,
    ftw_customer_id: str | None,
    ftw_plan_id: str | None,
    current_values: dict[str, str] | None,
    ftw_seq_no: str | None,
    preserve_current_values: bool = False,
    schedule_a_broker_rows: list | None = None,
) -> str:
    if preserve_current_values and form_type == FormType.SCHEDULE_A and current_values:
        values = full_replace_values_for_schedule_a(fields, current_values)
    else:
        values = update_values_for_form(fields, form_type, current_values=current_values)
    broker_rows: list[dict[str, str]] = []
    if form_type == FormType.SCHEDULE_A:
        field_broker_overrides = {
            tag: value
            for tag, value in values.items()
            if _schedule_a_broker_tag_index(tag) is not None
        }
        for tag in field_broker_overrides:
            values.pop(tag, None)
        broker_overrides: dict[str, str] = {}
        if schedule_a_broker_rows:
            broker_overrides.update(schedule_a_broker_update_values(schedule_a_broker_rows))
        # Reviewer-confirmed field values are authoritative. Structured rows come
        # from extraction and may be stale or less precise than an explicit edit.
        broker_overrides.update(field_broker_overrides)
        broker_rows = schedule_a_broker_multipart_rows(
            current_values or {},
            overrides=broker_overrides,
            preserve_zero_compensation=bool(schedule_a_broker_rows or field_broker_overrides),
        )
        if schedule_a_broker_rows is not None:
            broker_rows = _without_superseded_unpaid_broker_placeholders(
                broker_rows,
                schedule_a_broker_rows,
            )
            broker_rows = _sort_schedule_a_broker_rows_by_payment(broker_rows)
        if preserve_current_values and (values or broker_rows):
            values["OverrideCommissionsAndFees"] = _no_commissions_or_fees_indicator(
                values,
                broker_rows,
            )
    if not values:
        if not broker_rows:
            return ""

    xml_lines = [
        f"      <TransactionType>{escape(transaction_type)}</TransactionType>",
        "      <EditCheck>0</EditCheck>",
        *_identifier_xml(customer_id, plan_id, ftw_customer_id, ftw_plan_id),
        f"      <Year>{escape(str(year or '[Year]'))}</Year>",
    ]
    xml_lines.extend(f"      <{tag}>{escape(value)}</{tag}>" for tag, value in sorted(values.items()))
    xml_lines.extend(_schedule_a_subpart_xml_lines(broker_rows))
    joined = "\n".join(xml_lines)
    return f"""    <{data_tag}>
{joined}
    </{data_tag}>"""


def _schedule_a_record_document_xml(
    fields: list[ExtractedField],
    current_values: dict[str, str],
    *,
    transaction_type: str,
    customer_id: str | None,
    plan_id: str | None,
    year: str | None,
    ftw_customer_id: str | None,
    ftw_plan_id: str | None,
    schedule_a_broker_rows: list | None = None,
    query_subparts: dict[str, list[dict[str, str]]] | None = None,
    derive_payment_indicator: bool = True,
    replace_broker_roster: bool = False,
    merge_broker_roster: bool = False,
) -> str:
    values = full_replace_values_for_schedule_a(fields, current_values, force_current_values=True)
    field_broker_overrides = {
        tag: value
        for tag, value in values.items()
        if _schedule_a_broker_tag_index(tag) is not None
    }
    for tag in field_broker_overrides:
        values.pop(tag, None)
    # QueryResults is intentionally flattened for comparison, so nested broker
    # leaves also appear in current_values. Never echo vendor-only broker fields
    # as top-level Schedule A fields; they belong only inside DOLSubPartData.
    # Known editable broker fields were captured above as authoritative
    # reviewer overrides before being removed from the top level.
    for rows in (query_subparts or {}).values():
        for row in rows:
            for tag in row:
                values.pop(str(tag), None)
    broker_overrides: dict[str, str] = {}
    if schedule_a_broker_rows:
        broker_overrides.update(schedule_a_broker_update_values(
            schedule_a_broker_rows, allow_partial_addresses=merge_broker_roster))
    # Preserve any additional extracted rows, but never let stale extraction
    # replace the reviewer's final values for the selected broker fields.
    broker_overrides.update(field_broker_overrides)
    broker_rows = schedule_a_broker_multipart_rows(
        {} if replace_broker_roster else current_values,
        query_subparts={} if replace_broker_roster else query_subparts,
        overrides=broker_overrides,
        preserve_zero_compensation=not derive_payment_indicator or bool(schedule_a_broker_rows or field_broker_overrides),
        preserve_all_current=merge_broker_roster,
    )
    if not merge_broker_roster and (any(row is not None for row in schedule_a_broker_rows or []) or replace_broker_roster):
        broker_rows = _without_superseded_unpaid_broker_placeholders(
            broker_rows,
            schedule_a_broker_rows,
        )
        broker_rows = _sort_schedule_a_broker_rows_by_payment(broker_rows)
    if replace_broker_roster or merge_broker_roster:
        # Type-2 replacement clears omitted header totals; FTW does not
        # reliably recalculate them from Broker subparts. Use the final wire
        # roster, including explicit zero totals for a verified empty list.
        values.update(_replacement_broker_totals(broker_rows))
    if derive_payment_indicator:
        values["OverrideCommissionsAndFees"] = _no_commissions_or_fees_indicator(
            values,
            broker_rows,
        )
    elif "OverrideCommissionsAndFees" in current_values:
        # A replace-style sibling/restore record is a snapshot, not a new
        # compensation decision. Preserve even an explicit blank; absence
        # must not become a derived "no payments" checkbox.
        original_indicator = current_values["OverrideCommissionsAndFees"]
        values["OverrideCommissionsAndFees"] = (
            "" if original_indicator is None else str(original_indicator).strip()
        )
    if not values and not broker_rows:
        return ""
    xml_lines = [
        f"      <TransactionType>{escape(transaction_type)}</TransactionType>",
        "      <EditCheck>0</EditCheck>",
        *_identifier_xml(customer_id, plan_id, ftw_customer_id, ftw_plan_id),
        f"      <Year>{escape(str(year or '[Year]'))}</Year>",
    ]
    xml_lines.extend(f"      <{tag}>{escape(value)}</{tag}>" for tag, value in sorted(values.items()))
    if replace_broker_roster and not broker_rows:
        # Keep an explicit empty roster in the sent intent so read-back must
        # prove that the vendor removed every previous recipient.
        xml_lines.append("      <DOLSubPartData />")
    else:
        xml_lines.extend(_schedule_a_subpart_xml_lines(broker_rows))
    joined = "\n".join(xml_lines)
    return f"""    <DOLScheduleAData>
{joined}
    </DOLScheduleAData>"""


def _replacement_broker_totals(broker_rows: list[dict[str, str]]) -> dict[str, str]:
    totals: dict[str, str] = {}
    for header, leaf in (("InsBrokerCommTotAmt", "CommPdAmtXX"),
                         ("InsBrokerFeesTotAmt", "FeesPdAmtXX")):
        amount = sum((Decimal(normalize_ftw_update_value(
            FormType.SCHEDULE_A, leaf, row.get(leaf, "0"))) for row in broker_rows), Decimal("0"))
        totals[header] = normalize_ftw_update_value(FormType.SCHEDULE_A, header, format(amount, "f"))
    return totals


def _no_commissions_or_fees_indicator(
    values: dict[str, str],
    broker_rows: list[dict[str, str]],
) -> str:
    """Derive FT Williams' "No commissions or fees paid" checkbox safely.

    The checkbox is selected only when the complete replace payload contains
    no positive or negative commission/fee amount. Unknown non-empty amount
    text is treated conservatively as a payment so automation cannot make a
    false no-payment declaration.
    """

    amount_values = [
        value
        for tag, value in values.items()
        if tag in {"InsBrokerCommTotAmt", "InsBrokerFeesTotAmt"}
        or re.fullmatch(r"(?:CommPdAmt|FeesPdAmt)(?:\d+|XX)", tag)
    ]
    amount_values.extend(
        value
        for row in broker_rows
        for tag, value in row.items()
        if tag in {"CommPdAmtXX", "FeesPdAmtXX"}
    )
    return "0" if any(_has_nonzero_or_unknown_amount(value) for value in amount_values) else "1"


def _has_nonzero_or_unknown_amount(value: object) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    negative_parentheses = text.startswith("(") and text.endswith(")")
    normalized = text[1:-1].strip() if negative_parentheses else text
    normalized = normalized.replace("$", "").replace(",", "").strip()
    if negative_parentheses:
        normalized = f"-{normalized}"
    try:
        return Decimal(normalized) != 0
    except InvalidOperation:
        return True


def update_values_for_form(
    fields: list[ExtractedField],
    form_type: FormType,
    *,
    current_values: dict[str, str] | None = None,
) -> dict[str, str]:
    from app.services.schedule_a_policy_aliases import verified_contract_equivalence
    from app.services.question_11_policy import apply_question_11_policy
    values: dict[str, str] = {}
    for field in fields:
        if field.form_type != form_type or field.priority == FieldPriority.IGNORE:
            continue
        apply_question_11_policy(field)
        indicator_values = _form_5500_indicator_group_values(field, current_values=current_values)
        if indicator_values is not None:
            if current_values is not None:
                current_value = resolve_ftw_current_value(field, current_values)
                proposed_value = _indicator_group_summary(field, indicator_values)
                if not values_meaningfully_different(current_value, proposed_value):
                    continue
            values.update(indicator_values)
            continue
        if (
            form_type == FormType.FORM_5500
            and str(field.mapped_rule_key or "") == "form_5500_part_i_1f_plan_sponsor_address"
            and resolve_ftw_update_tag(field)
        ):
            repair = sponsor_locality_component_repair(field.proposed_value, current_values or {})
            if current_values is not None and not repair and not values_meaningfully_different(
                resolve_ftw_current_value(field, current_values), field.proposed_value, tag="SDAddressLine1",
            ):
                # An unchanged combined address must never be split/repacked as
                # a side effect of updating an unrelated Form 5500 field.
                continue
            address_values = _form_5500_sponsor_address_values(
                field.proposed_value,
                current_values=current_values,
            )
            if repair:
                address_values = {
                    tag: value for tag, value in repair.items()
                    if str((current_values or {}).get(tag) or "").strip() != value
                }
            values.update(address_values)
            continue
        tag = resolve_ftw_update_tag(field)
        if not tag:
            continue
        if current_values is not None and tag=='InsContractNum' and verified_contract_equivalence(field,resolve_ftw_current_value(field,current_values),current_values=current_values):
            continue
        if current_values is not None and tag in {"PlanName", "SDName", "PlanSponsorName"}:
            if not values_meaningfully_different(resolve_ftw_current_value(field, current_values), field.proposed_value, tag=tag):
                continue
        proposed = normalize_ftw_update_value(
            form_type,
            tag,
            field.proposed_value,
            uppercase_text=True,
        )
        if not proposed:
            continue
        if current_values is not None:
            current_value = _normalize_ftw_xml_value(tag, resolve_ftw_current_value(field, current_values))
            if not values_meaningfully_different(current_value, proposed, tag=tag):
                continue
        values[tag] = proposed
        if (
            form_type == FormType.FORM_5500
            and str(field.mapped_rule_key or "") == "form_5500_part_i_2a_plan_administrator_name"
        ):
            sponsor_name = str((current_values or {}).get("SDName") or "").strip()
            if sponsor_name:
                values["AdminNameSameAsPlanSponsInd"] = (
                    "0" if values_meaningfully_different(sponsor_name, proposed, tag="ADMINName") else "1"
                )
    # An explicit empty second street line is emitted only by the exact,
    # lossless repeated-locality repair above. Ordinary blank sources stay out.
    return {tag: str(value or "") for tag, value in values.items()
            if str(value or "").strip() or tag == "SDAddressLine2"}


def sponsor_locality_component_repair(proposed_value: object, current: dict[str, str]) -> dict[str, str]:
    """Return a lossless component correction only for an exactly repeated locality.

    Source and vendor must have the same complete address after removing the
    vendor's structured locality from its street lines. No street, unit, city,
    state or postal difference is approved by this formatting correction.
    """
    proposed = re.sub(r"\s+", " ", str(proposed_value or "")).strip(" ,")
    parsed = _split_form_5500_sponsor_address(proposed, current)
    if not all(parsed.get(key) for key in ("street", "city", "state", "zip")):
        return {}
    plain = lambda value: re.sub(r"[\s,]+", " ", str(value or "")).strip().casefold()
    if any(plain(parsed[key]) != plain(current.get(tag)) for key, tag in (
        ("city", "SDCity"), ("state", "SDState"), ("zip", "SDZipCode"),
    )):
        return {}
    if not re.fullmatch(r"[A-Za-z]{2}", parsed["state"]) or not re.fullmatch(r"\d{5}(?:-\d{4})?", parsed["zip"]):
        return {}
    locality = plain(" ".join(parsed[key] for key in ("city", "state", "zip")))
    vendor_street = plain(" ".join(str(current.get(tag) or "") for tag in ("SDAddressLine1", "SDAddressLine2")))
    suffix = " " + locality
    if not vendor_street.endswith(suffix):
        return {}
    vendor_street = vendor_street[:-len(suffix)].strip()
    source_street = plain(" ".join(parsed.get(key, "") for key in ("street", "line2")))
    if not source_street or vendor_street != source_street:
        return {}
    line1, line2 = _fit_ftw_address_lines(parsed["street"], parsed.get("line2", ""))
    if plain(" ".join((line1, line2))) != source_street:
        return {}
    candidates = {"SDAddressLine1": line1, "SDAddressLine2": line2,
        "SDCity": parsed["city"], "SDState": parsed["state"], "SDZipCode": parsed["zip"]}
    try:
        return {tag: normalize_ftw_update_value(FormType.FORM_5500, tag, value,
                    uppercase_text=True, truncate_text=False) if value else ""
                for tag, value in candidates.items()}
    except FTWPayloadValidationError:
        return {}


def _form_5500_sponsor_address_values(
    proposed_value: object,
    *,
    current_values: dict[str, str] | None,
) -> dict[str, str]:
    """Expand the dashboard's combined sponsor address into documented FTW fields.

    The dashboard currently has one address rule while FTW stores structured
    components. We only emit components that can be identified safely. Existing
    locality values are used to separate the street from un-delimited addresses;
    ambiguous locality text is retained instead of guessed.
    """
    proposed = re.sub(r"\s+", " ", str(proposed_value or "")).strip(" ,")
    if not proposed:
        return {}

    current = current_values or {}
    parsed = _split_form_5500_sponsor_address(proposed, current)
    candidates = {
        "SDAddressLine1": parsed.get("street", ""),
        "SDAddressLine2": parsed.get("line2", ""),
        "SDCity": parsed.get("city", ""),
        "SDState": parsed.get("state", ""),
        "SDZipCode": parsed.get("zip", ""),
    }
    # The splitter leaves unresolved comma-delimited delivery details on line 1.
    # Fit only a street we could separate from those details with confidence.
    can_fit_street = "," not in candidates["SDAddressLine1"]
    if can_fit_street:
        candidates["SDAddressLine1"], candidates["SDAddressLine2"] = _fit_ftw_address_lines(
            candidates["SDAddressLine1"], candidates["SDAddressLine2"],
        )
    current_by_tag = {
        "SDAddressLine1": current.get("SDAddressLine1", ""),
        "SDAddressLine2": current.get("SDAddressLine2", ""),
        "SDCity": current.get("SDCity", ""),
        "SDState": current.get("SDState", ""),
        "SDZipCode": current.get("SDZipCode", ""),
    }
    values: dict[str, str] = {}
    for tag, raw_value in candidates.items():
        if not str(raw_value or "").strip():
            continue
        normalized = normalize_ftw_update_value(
            FormType.FORM_5500,
            tag,
            raw_value,
            uppercase_text=True,
            truncate_text=tag != "SDAddressLine1" or can_fit_street,
        )
        if current_values is not None and not values_meaningfully_different(
            current_by_tag.get(tag, ""),
            normalized,
            tag=tag,
        ):
            continue
        values[tag] = normalized
    if (all(parsed.get(key) for key in ('street','city','state','zip'))
            and not parsed.get('line2') and str(current.get('SDAddressLine2') or '').strip()):
        # A complete source address owns its unit as well as its street. An
        # omitted source unit must not attach an old destination's suite.
        values['SDAddressLine2'] = ''
    return values


def _split_form_5500_sponsor_address(
    proposed: str,
    current_values: dict[str, str],
) -> dict[str, str]:
    current_city = str(current_values.get("SDCity") or "").strip()
    current_state = str(current_values.get("SDState") or "").strip()
    current_zip = str(current_values.get("SDZipCode") or "").strip()
    current_line_2 = str(current_values.get("SDAddressLine2") or "").strip()

    locality_match = re.fullmatch(
        r"(?P<street>.+),\s*(?P<city>[A-Za-z][A-Za-z .'-]*?)(?:\s*,\s*|\s+)(?P<state>[A-Za-z]{2})\s+(?P<zip>\d{5}(?:[- ]?\d{4})?)",
        proposed,
    )
    if locality_match:
        street, line_2 = _split_form_5500_street_and_line_2(
            locality_match.group("street").strip(" ,")
        )
        return {
            "street": street,
            "line2": line_2,
            "city": locality_match.group("city").strip(" ,"),
            "state": locality_match.group("state"),
            "zip": locality_match.group("zip"),
        }

    suffix_match = re.fullmatch(
        r"(?P<body>.+?)(?:\s*,\s*|\s+)(?P<state>[A-Za-z]{2})\s+(?P<zip>\d{5}(?:[- ]?\d{4})?)",
        proposed,
    )
    if suffix_match:
        # The known current city supplies an exact boundary, not source values:
        # the source's own state and ZIP remain authoritative. This also covers
        # streets such as CIRCLE without guessing a postal street-suffix list.
        known_city = re.search(rf"(?:^|[\s,]+){re.escape(current_city)}$",
            suffix_match.group("body"), flags=re.IGNORECASE) if current_city else None
        if known_city:
            street, line2 = _split_form_5500_street_and_line_2(
                suffix_match.group("body")[:known_city.start()].strip(" ,"))
            if street:
                return {"street": street, "line2": line2, "city": current_city,
                    "state": suffix_match.group("state"), "zip": suffix_match.group("zip")}
        secondary = (
            r"(?:\d+(?:ST|ND|RD|TH)\s+(?:FLOOR|FL)"
            r"|(?:FLOOR|FL)\s+\d+[A-Za-z]?"
            r"|(?:SUITE|STE|UNIT|APT|APARTMENT|ROOM|RM|DEPT|BLDG|BUILDING|#)\s*[A-Za-z0-9-]+"
            r"(?:\s+(?:SUITE|STE|UNIT|ROOM|RM|FLOOR|FL)\s*[A-Za-z0-9-]+)?)"
        )
        unit_city_separator = r"(?:[.,]\s*|\s+)"
        street_city_match = re.fullmatch(
            rf"(?P<street>\d[^,]*?)\s+(?P<line2>{secondary}){unit_city_separator}(?P<city>[A-Za-z][A-Za-z .'-]*)",
            suffix_match.group("body"),
            flags=re.IGNORECASE,
        ) or re.fullmatch(
            rf"(?P<street>.+?\b(?:ST(?:REET)?|AVE(?:NUE)?|RD|ROAD|BLVD|BOULEVARD|DR|DRIVE|LN|LANE|CT|COURT|CIR(?:CLE)?|HWY|HIGHWAY|PKWY|PARKWAY|PL|PLACE|SQ|SQUARE|WAY)\.?)(?:,\s*|\s+)(?:(?P<line2>{secondary}){unit_city_separator})?(?P<city>[A-Za-z][A-Za-z .'-]*)",
            suffix_match.group("body"),
            flags=re.IGNORECASE,
        )
        if street_city_match:
            return {
                "street": street_city_match.group("street").strip(" ,"),
                "line2": str(street_city_match.group("line2") or "").strip(" ,"),
                "city": street_city_match.group("city").strip(" ,"),
                "state": suffix_match.group("state"),
                "zip": suffix_match.group("zip"),
            }

    if current_city:
        city_matches = list(re.finditer(rf"\b{re.escape(current_city)}\b", proposed, flags=re.IGNORECASE))
        if city_matches and not proposed[city_matches[-1].end():].strip(" ,"):
            city_match = city_matches[-1]
            street = proposed[: city_match.start()].strip(" ,")
            line_2 = ""
            if current_line_2:
                street_without_line_2 = re.sub(
                    rf"(?:,?\s*){re.escape(current_line_2)}$",
                    "",
                    street,
                    flags=re.IGNORECASE,
                ).strip(" ,")
                if street_without_line_2 != street:
                    street = street_without_line_2
                    line_2 = current_line_2
            if not line_2:
                street, line_2 = _split_form_5500_street_and_line_2(street)
            if street:
                return {
                    "street": street,
                    "line2": line_2,
                    "city": current_city,
                    "state": current_state,
                    "zip": current_zip,
                }

    # With no trustworthy separator, only the street field can be changed.
    # Locality fields are deliberately omitted and therefore preserved by FTW.
    return {"street": proposed}


def _split_form_5500_street_and_line_2(value: str) -> tuple[str, str]:
    # A labelled office/unit can precede the numbered street. Move the entire
    # comma-delimited prefix so the street and office use their own FTW limits.
    prefix_match = re.fullmatch(
        r"(?P<line2>[^,]*\b(?:OFFICE|SUITE|STE|UNIT|ROOM|RM|DEPT|BLDG|BUILDING)"
        r"\s+(?=[A-Za-z0-9-]*\d)[A-Za-z0-9-]+),\s*"
        r"(?P<street>\d+[A-Za-z]?(?:-\d+[A-Za-z]?)?\s+[^,]+)",
        str(value or "").strip(" ,"),
        flags=re.IGNORECASE,
    )
    if prefix_match:
        return prefix_match.group("street").strip(), prefix_match.group("line2").strip()

    secondary = (
        r"(?:\d+(?:ST|ND|RD|TH)\s+(?:FLOOR|FL)"
        r"|(?:FLOOR|FL)\s+\d+[A-Za-z]?"
        r"|(?:SUITE|STE|UNIT|APT|APARTMENT|ROOM|RM|DEPT|BLDG|BUILDING|#)\s*[A-Za-z0-9-]+"
        r"(?:\s+(?:SUITE|STE|UNIT|ROOM|RM|FLOOR|FL)\s*[A-Za-z0-9-]+)?)"
    )
    match = re.fullmatch(
        rf"(?P<street>.+?)\s+(?P<line2>{secondary})",
        str(value or "").strip(" ,"),
        flags=re.IGNORECASE,
    )
    if not match:
        return str(value or "").strip(" ,"), ""
    return match.group("street").strip(" ,"), match.group("line2").strip(" ,")


def full_replace_values_for_schedule_a(
    fields: list[ExtractedField],
    current_values: dict[str, str],
    *,
    force_current_values: bool = False,
) -> dict[str, str]:
    from app.services.schedule_a_policy_aliases import verified_contract_equivalence
    use_canonical_carrier = _schedule_a_identity_matches_current(fields, current_values)
    overlay_fields = [
        field
        for field in fields
        if not (
            use_canonical_carrier
            and str(field.mapped_rule_key or "") == "schedule_a_part_i_1a_name_of_insurance_company"
        )
    ]
    changed_values = update_values_for_form(overlay_fields, FormType.SCHEDULE_A, current_values=current_values)
    if not changed_values and not force_current_values:
        return {}

    values = current_values_for_schedule_a_update(current_values)
    if force_current_values and not fields:
        return values
    proposed_values = update_values_for_form(overlay_fields, FormType.SCHEDULE_A)
    for field in overlay_fields:
        tag = resolve_ftw_update_tag(field)
        if tag=='InsContractNum' and verified_contract_equivalence(field,resolve_ftw_current_value(field,current_values),current_values=current_values):
            proposed_values.pop(tag,None)
        if tag in {"PlanName", "PlanSponsorName"} and not values_meaningfully_different(
            resolve_ftw_current_value(field, current_values), field.proposed_value, tag=tag
        ):
            proposed_values.pop(tag, None)
    if use_canonical_carrier:
        canonical_carrier = str(
            current_values.get("InsCarrierName")
            or current_values.get("INS_CARRIER_NAME")
            or ""
        ).strip()
        if canonical_carrier:
            proposed_values["InsCarrierName"] = canonical_carrier
    values.update(proposed_values)
    return {tag: str(value or "") for tag, value in values.items() if str(value or "").strip()}


def _schedule_a_identity_matches_current(
    fields: list[ExtractedField],
    current_values: dict[str, str],
) -> bool:
    proposed_by_rule = {
        str(field.mapped_rule_key or ""): str(field.proposed_value or field.value or "").strip()
        for field in fields
        if field.form_type == FormType.SCHEDULE_A
    }
    identity_pairs = [
        (
            proposed_by_rule.get("schedule_a_part_i_1b_insurance_carrier_ein"),
            current_values.get("InsCarrierEIN") or current_values.get("INS_CARRIER_EIN"),
            lambda value: re.sub(r"\D", "", str(value or "")),
            True,
        ),
        (
            proposed_by_rule.get("schedule_a_part_i_1c_naic_code"),
            current_values.get("InsCarrierNAICCode") or current_values.get("INS_CARRIER_NAIC_CODE"),
            lambda value: re.sub(r"\D", "", str(value or "")).lstrip("0"),
            True,
        ),
        (
            proposed_by_rule.get("schedule_a_part_i_1d_contract_policy_number"),
            current_values.get("InsContractNum") or current_values.get("INS_CONTRACT_NUM"),
            lambda value: re.sub(r"[^A-Za-z0-9]", "", str(value or "")).upper().lstrip("0"),
            False,
        ),
    ]
    has_carrier_identifier_match = False
    for proposed, current, normalize, carrier_identifier in identity_pairs:
        if not proposed or not current:
            continue
        if normalize(proposed) != normalize(current):
            return False
        if carrier_identifier:
            has_carrier_identifier_match = True
    carrier_fields = [field for field in fields if field.form_type == FormType.SCHEDULE_A
        and field.mapped_rule_key == "schedule_a_part_i_1a_name_of_insurance_company"]
    if has_carrier_identifier_match and len(carrier_fields) == 1:
        carrier = carrier_fields[0]
        from app.services.carrier_spelling import source_verified_carrier_spelling
        if str(carrier.proposed_value or "").strip() and (
            carrier.status == ExtractedFieldStatus.EDITED
            or source_verified_carrier_spelling(carrier, fields, current_values)
        ):
            # Comparison has an actual, authorized name correction. Canonical
            # preservation must not silently replace it with the old spelling,
            # then report a successful payload but an unconfirmed field.
            return False
    return has_carrier_identifier_match


def current_values_for_schedule_a_update(current_values: dict[str, str]) -> dict[str, str]:
    current_to_update_tags = {
        current_tag: SCHEDULE_A_TAGS_BY_RULE[rule_key]
        for rule_key, current_tag in SCHEDULE_A_CURRENT_TAGS_BY_RULE.items()
        if rule_key in SCHEDULE_A_TAGS_BY_RULE
    }
    values: dict[str, str] = {}
    for tag, current_value in current_values.items():
        update_tag = current_to_update_tags.get(tag, tag)
        if update_tag in SCHEDULE_A_REPLACEMENT_CONTROL_TAGS:
            continue
        if _schedule_a_broker_tag_index(update_tag) is not None:
            continue
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*", update_tag):
            raise ValueError(f"FT Williams returned an invalid Schedule A field name: {update_tag}")
        normalized = _normalize_ftw_xml_value(update_tag, current_value)
        if str(normalized or "").strip():
            values[update_tag] = normalized
    return {tag: str(value or "") for tag, value in values.items() if str(value or "").strip()}


def schedule_a_broker_update_values(
    rows: list,
    *,
    require_complete: bool = True,
    allow_partial_addresses: bool = False,
) -> dict[str, str]:
    values: dict[str, str] = {}
    for index, row in enumerate(rows or [], start=1):
        row_values = _schedule_a_broker_row_update_values(
            row,
            index,
            require_complete=require_complete,
            allow_partial_addresses=allow_partial_addresses,
        )
        if row_values:
            values.update(row_values)
    return values


def schedule_a_broker_replacement_expectation(rows: list) -> dict:
    """The approved roster's wire values, independent of a send selection."""
    brokers = schedule_a_broker_multipart_rows({},
        overrides=schedule_a_broker_update_values(rows), preserve_zero_compensation=True)
    brokers = _without_superseded_unpaid_broker_placeholders(brokers, rows)
    brokers = _sort_schedule_a_broker_rows_by_payment(brokers)
    return {**_replacement_broker_totals(brokers), '__subparts__': {'Broker': brokers}}


def schedule_a_broker_multipart_rows(
    current_values: dict[str, str],
    *,
    query_subparts: dict[str, list[dict[str, str]]] | None = None,
    overrides: dict[str, str] | None = None,
    preserve_zero_compensation: bool = False,
    preserve_all_current: bool = False,
) -> list[dict[str, str]]:
    source_rows = normalize_schedule_a_broker_subparts(
        list((query_subparts or {}).get("Broker") or [])
    )
    source_rows_are_vendor_subparts = bool(source_rows)
    if not source_rows:
        source_rows = _broker_rows_from_flat_values(current_values)

    rows: list[dict[str, str]] = []
    for index, source in enumerate(source_rows, start=1):
        multipart: dict[str, str] = {}
        for tag, value in source.items():
            text = str(value or "").strip()
            if not text:
                continue
            parsed = _schedule_a_broker_tag_index(tag)
            if source_rows_are_vendor_subparts:
                # A type-2 Schedule A update replaces the complete schedule.
                # Preserve every broker field returned by FT Williams, even
                # when a newer vendor field is not yet in our editable map.
                multipart[_schedule_a_vendor_multipart_tag(tag)] = text
                continue
            if not parsed:
                continue
            _, field_index = parsed
            # FT's nested Broker records restart their field suffixes inside
            # every row (for example every row may contain Name1). Flat legacy
            # values use the suffix as the row number and still require the
            # strict consistency check.
            if not source_rows_are_vendor_subparts and field_index != index:
                raise ValueError(
                    f"FT Williams broker field {tag} belongs to row {field_index}, not row {index}."
                )
            multipart[_schedule_a_broker_multipart_tag(tag)] = text
        rows.append(multipart)

    for tag, value in (overrides or {}).items():
        parsed = _schedule_a_broker_tag_index(tag)
        if not parsed:
            continue
        _, index = parsed
        while len(rows) < index:
            rows.append({})
        text = str(value or "").strip()
        multipart_tag = _schedule_a_broker_multipart_tag(tag)
        if text:
            rows[index - 1][multipart_tag] = text
        else:
            # An explicit blank is a reviewed clear, unlike an omitted field.
            rows[index - 1][multipart_tag] = ""
    # Only recipients explicitly proposed for this update get the new purpose
    # rule. Current/sibling/restore snapshots must remain byte-value faithful.
    touched = {parsed[1] for tag in (overrides or {}) if (parsed := _schedule_a_broker_tag_index(tag))}
    for index in touched:
        row = rows[index - 1]
        _default_proposed_multipart_brokers([row])
        purpose = canonical_broker_payment_purpose(row.get("CommPdAmtXX"), row.get("FeesPdAmtXX"))
        if purpose and row.get("NameXX"):
            row["FeesPdTextXX"] = purpose
    # Exact duplicate FT Williams subparts are data corruption, not distinct
    # business recipients. Collapse them after applying positional overrides
    # so duplicate removal cannot shift a selected destination index.
    unique_rows: list[dict[str, str]] = []
    seen_rows: set[tuple[tuple[str, str], ...]] = set()
    for index, row in enumerate(rows, start=1):
        if not preserve_all_current and touched and index not in touched and _schedule_a_broker_has_explicit_zero_compensation(row):
            continue
        signature = tuple(sorted((str(tag), str(value).strip()) for tag, value in row.items()))
        if not preserve_all_current and signature in seen_rows:
            continue
        seen_rows.add(signature)
        unique_rows.append(row)
    rows = unique_rows

    return [
        row
        for row in rows
        if row and (preserve_zero_compensation or not _schedule_a_broker_has_explicit_zero_compensation(row))
    ]


def _default_proposed_multipart_brokers(rows: list[dict[str, str]]) -> None:
    """Selected outbound rows only. Never manufacture read-back evidence."""
    for row in rows:
        if not str(row.get("NameXX") or "").strip():
            continue
        for tag, value in (("CommPdAmtXX", "0"), ("FeesPdAmtXX", "0"), ("FeesPdTextXX", "COMMISSION")):
            if not str(row.get(tag) or "").strip():
                row[tag] = value


def _schedule_a_broker_has_explicit_zero_compensation(row: dict[str, str]) -> bool:
    """Exclude only rows where FTW explicitly reports both amounts as zero."""
    amounts: list[Decimal] = []
    for tag in ("CommPdAmtXX", "FeesPdAmtXX"):
        if tag not in row:
            return False
        text = re.sub(r"[^0-9().-]", "", str(row.get(tag) or "")).strip()
        if not text:
            return False
        if text.startswith("(") and text.endswith(")"):
            text = f"-{text[1:-1]}"
        try:
            amounts.append(Decimal(text))
        except InvalidOperation:
            return False
    return all(amount == 0 for amount in amounts)


def _sort_schedule_a_broker_rows_by_payment(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """Meet FT Williams' highest-to-lowest provider ordering requirement."""
    return sorted(rows, key=_schedule_a_broker_payment_total, reverse=True)


def _without_superseded_unpaid_broker_placeholders(
    rows: list[dict[str, str]],
    positional_overrides: list,
) -> list[dict[str, str]]:
    """Drop only unmatched, unpaid ``various brokers`` attachment markers.

    FT Williams may keep a non-payment row such as ``VARIOUS BROKERS (LIST
    ATTACHED)`` next to the actual recipient rows.  Once the attachment has
    been extracted into structured broker rows, preserving that marker can
    exceed FT Williams' broker-row capacity and cause a real recipient to be
    discarded.  A ``None`` override proves the marker was not matched to an
    extracted recipient.  Paid rows and ordinary unmatched brokers continue
    to be preserved.
    """
    kept: list[dict[str, str]] = []
    for index, row in enumerate(rows):
        unmatched = index < len(positional_overrides) and positional_overrides[index] is None
        name_key = re.sub(r"[^A-Z0-9]+", "", str(row.get("NameXX") or "").upper())
        is_attachment_marker = (
            "VARIOUSBROKER" in name_key
            and ("LISTATTACHED" in name_key or "SEEATTACHED" in name_key)
        )
        has_payment = any(
            _has_nonzero_or_unknown_amount(row.get(tag))
            for tag in ("CommPdAmtXX", "FeesPdAmtXX")
        )
        if unmatched and is_attachment_marker and not has_payment:
            continue
        kept.append(row)
    return kept


def _schedule_a_broker_payment_total(row: dict[str, str]) -> Decimal:
    total = Decimal("0")
    for tag in ("CommPdAmtXX", "FeesPdAmtXX"):
        text = re.sub(r"[^0-9.-]", "", str(row.get(tag) or ""))
        if not text:
            continue
        try:
            total += Decimal(text)
        except InvalidOperation:
            continue
    return total


def schedule_a_replacement_data_gaps(
    records: list[dict],
    xml: str | None,
    *,
    matched_ftw_seq_no: str | None = None,
    require_exact_payment_controls: bool = False,
    schedule_a_broker_rows: list | None = None,
    replace_broker_roster: bool = False,
    merge_broker_roster: bool = False,
) -> list[str]:
    if not xml:
        return ["Schedule A replacement XML is missing"]
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return ["Schedule A replacement XML is malformed"]
    documents = root.findall(".//DOLScheduleAData")
    ordered_records = sorted(records or [], key=lambda item: _record_sort_key(item.get("ftw_seq_no")))
    selected_sequence = str(matched_ftw_seq_no or "").strip()
    gaps: list[str] = []
    if len(documents) < len(ordered_records):
        gaps.append(
            f"replacement contains {len(documents)} record(s) for {len(ordered_records)} current record(s)"
        )
    for record, document in zip(ordered_records, documents):
        sequence = str(record.get("ftw_seq_no") or "?").strip() or "?"
        current_values = record.get("query_results") or {}
        if (selected_sequence and sequence != selected_sequence) or (
            require_exact_payment_controls and not selected_sequence
        ):
            # Compare this control with the original vendor snapshot, not
            # another serialized payload that might repeat the same defect.
            indicator_tag = "OverrideCommissionsAndFees"
            indicator = document.find(indicator_tag)
            if indicator_tag not in current_values:
                if indicator is not None:
                    gaps.append(f"sequence {sequence} added field {indicator_tag}")
            elif indicator is None:
                gaps.append(f"sequence {sequence} missing field {indicator_tag}")
            else:
                original = current_values[indicator_tag]
                expected_indicator = "" if original is None else str(original).strip()
                if str(indicator.text or "").strip() != expected_indicator:
                    gaps.append(f"sequence {sequence} changed field {indicator_tag}")
        expected_fields = current_values_for_schedule_a_update(current_values)
        if (replace_broker_roster or merge_broker_roster) and selected_sequence and sequence == selected_sequence:
            expected_fields.pop("InsBrokerCommTotAmt", None)
            expected_fields.pop("InsBrokerFeesTotAmt", None)
        actual_fields = {
            child.tag: str(child.text or "").strip()
            for child in list(document)
            if child.tag != "DOLSubPartData" and str(child.text or "").strip()
        }
        for tag in sorted(set(expected_fields) - set(actual_fields)):
            gaps.append(f"sequence {sequence} missing field {tag}")
        if selected_sequence and sequence != selected_sequence:
            for tag in sorted(set(expected_fields) & set(actual_fields)):
                if actual_fields[tag] != str(expected_fields[tag] or "").strip():
                    gaps.append(f"sequence {sequence} changed field {tag}")

        expected_brokers = schedule_a_broker_multipart_rows(
            current_values,
            query_subparts=record.get("query_subparts") or {},
        )
        if (replace_broker_roster or merge_broker_roster) and selected_sequence and sequence == selected_sequence:
            expected_brokers = schedule_a_broker_multipart_rows(
                current_values if merge_broker_roster else {},
                query_subparts=(record.get("query_subparts") or {}) if merge_broker_roster else {},
                overrides=schedule_a_broker_update_values(
                    schedule_a_broker_rows or [], allow_partial_addresses=merge_broker_roster),
                preserve_zero_compensation=True,preserve_all_current=merge_broker_roster)
            if not merge_broker_roster:
                expected_brokers = _without_superseded_unpaid_broker_placeholders(
                    expected_brokers, schedule_a_broker_rows)
            for tag, expected_total in _replacement_broker_totals(expected_brokers).items():
                if actual_fields.get(tag) != expected_total:
                    gaps.append(f"sequence {sequence} missing or incorrect replacement total {tag}")
        if (
            str(current_values.get("OverrideCommissionsAndFees") or "").strip() == "1"
            and str(actual_fields.get("OverrideCommissionsAndFees") or "").strip() == "1"
        ):
            # FT Williams' no-compensation checkbox is the authoritative
            # representation for this filing.  Old hidden broker fragments do
            # not need to be copied into a replace-style update when both the
            # fresh snapshot and outbound record keep that checkbox selected.
            expected_brokers = []
        actual_brokers = [
            {
                child.tag: str(child.text or "").strip()
                for child in list(broker)
            }
            for broker in document.findall("./DOLSubPartData/Broker")
        ]
        if len(actual_brokers) < len(expected_brokers):
            gaps.append(
                f"sequence {sequence} has {len(actual_brokers)} broker row(s) for {len(expected_brokers)} current row(s)"
            )
        if selected_sequence and sequence == selected_sequence and not merge_broker_roster:
            # The selected Schedule A is intentionally sorted by total payment
            # before send. Validate that every vendor broker field survives the
            # replacement by occurrence count rather than by its former row
            # position; the unselected records below remain byte-for-byte and
            # position checked.
            expected_field_counts = {
                tag: sum(1 for broker in expected_brokers if tag in broker)
                for tag in {tag for broker in expected_brokers for tag in broker}
            }
            actual_field_counts = {
                tag: sum(1 for broker in actual_brokers if tag in broker)
                for tag in {tag for broker in actual_brokers for tag in broker}
            }
            for tag, expected_count in sorted(expected_field_counts.items()):
                # A reviewed blank address is an explicit clear, not a
                # missing XML element. Still reject omitted clears and blank
                # values where the approved roster requires nonempty data.
                expected_nonempty = sum(bool(broker.get(tag)) for broker in expected_brokers)
                actual_nonempty = sum(bool(broker.get(tag)) for broker in actual_brokers)
                missing_count = max(expected_count - actual_field_counts.get(tag, 0),
                    expected_nonempty - actual_nonempty)
                if missing_count > 0:
                    gaps.append(
                        f"sequence {sequence} missing {missing_count} broker field value(s) for {tag}"
                    )
            continue
        for index, expected_broker in enumerate(expected_brokers):
            actual_broker = actual_brokers[index] if index < len(actual_brokers) else {}
            for tag in sorted(expected_broker):
                if tag not in actual_broker or (expected_broker[tag] and not actual_broker[tag]):
                    gaps.append(f"sequence {sequence} missing broker row {index + 1} field {tag}")
            # Automatic merges retain the fresh roster's positions. Compare
            # their intended overrides and every untouched vendor attribute;
            # a line reflow is allowed, but an omitted explicit clear is not.
            if selected_sequence and (sequence != selected_sequence or merge_broker_roster):
                for tag in sorted(set(expected_broker) & set(actual_broker)):
                    if actual_broker[tag] != str(expected_broker[tag] or "").strip():
                        gaps.append(f"sequence {sequence} changed broker row {index + 1} field {tag}")
    return gaps


def _broker_rows_from_flat_values(current_values: dict[str, str]) -> list[dict[str, str]]:
    grouped: dict[int, dict[str, str]] = {}
    for tag, value in current_values.items():
        parsed = _schedule_a_broker_tag_index(tag)
        text = str(value or "").strip()
        if not parsed or not text:
            continue
        _, index = parsed
        grouped.setdefault(index, {})[tag] = text
    if not grouped:
        return []
    rows: list[dict[str, str]] = []
    for index in range(1, max(grouped) + 1):
        rows.append(grouped.get(index, {}))
    return rows


def _schedule_a_broker_tag_index(tag: object) -> tuple[str, int] | None:
    text = str(tag or "").strip()
    for base in SCHEDULE_A_BROKER_FIELD_BASES:
        if not text.startswith(base):
            continue
        suffix = text[len(base):]
        if not re.fullmatch(r"\d{1,2}", suffix):
            continue
        index = int(suffix)
        if index > 0:
            return base, index
    return None


def _schedule_a_broker_multipart_tag(tag: object) -> str:
    parsed = _schedule_a_broker_tag_index(tag)
    if not parsed:
        raise ValueError(f"Unsupported FT Williams Schedule A broker field: {tag}")
    base, _ = parsed
    return f"{base}XX"


def _schedule_a_vendor_multipart_tag(tag: object) -> str:
    """Convert a vendor-returned nested Broker tag to FT's XX wire format.

    The query schema can gain fields before our editable broker map does. A
    replacement must preserve those fields instead of silently deleting them.
    """
    text = str(tag or "").strip()
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*XX", text):
        return text
    parsed = _schedule_a_broker_tag_index(text)
    if parsed:
        base, _ = parsed
        return f"{base}XX"
    match = re.fullmatch(r"(?P<base>[A-Za-z_][A-Za-z0-9_.-]*?)(?P<suffix>\d{1,2})", text)
    if match and int(match.group("suffix")) > 0:
        return f"{match.group('base')}XX"
    raise ValueError(f"FT Williams returned an unsupported Schedule A broker field: {text or tag}")


def _schedule_a_subpart_xml_lines(rows: list[dict[str, str]]) -> list[str]:
    if not rows:
        return []
    lines = ["      <DOLSubPartData>"]
    for row in rows:
        lines.append("        <Broker>")
        lines.extend(
            f"          <{tag}>{escape(value)}</{tag}>"
            for tag, value in sorted(row.items())
        )
        lines.append("        </Broker>")
    lines.append("      </DOLSubPartData>")
    return lines


def _schedule_a_broker_row_update_values(
    row: object,
    index: int,
    *,
    require_complete: bool = True,
    allow_partial_addresses: bool = False,
) -> dict[str, str]:
    # A None slot means "preserve the current FT Williams row at this index".
    # It is produced by the broker matcher and is not an incomplete new row.
    if row is None:
        return {}
    from app.services.broker_address_policy import address_state, partial_address_confirmed
    validations = row.get("validation_results", []) if isinstance(row, dict) else getattr(row, "validation_results", [])
    has_errors = any(
        str(item.get("status", "") if isinstance(item, dict) else getattr(item, "status", "")).upper() == "ERROR"
        for item in (validations or [])
    )
    if require_complete and (_broker_row_attr(row, "decision").upper() == "REVIEW_REQUIRED" or has_errors):
        raise FTWPayloadValidationError([FTWFieldValidationIssue(
            tag=f"Name{index}", value=_broker_row_attr(row, "name"),
            reason="recipient requires review before an automatic update payload can be generated",
        )])
    name = _ftw_broker_name(_broker_row_attr(row, "name"))
    address_line_1, address_line_2 = _fit_ftw_address_lines(
        _broker_row_attr(row, "address_line_1"),
        _broker_row_attr(row, "address_line_2"),
    )
    city = _broker_row_attr(row, "city")
    state = _broker_row_attr(row, "state")
    zip_code = _broker_row_attr(row, "zip_code")
    commission = _broker_row_attr(row, "commission_total")
    fees = _broker_row_attr(row, "fee_total")
    for key, value, parts in (("commission_total", commission, "commission_rows"), ("fee_total", fees, "fee_rows")):
        components = row.get(parts, []) if isinstance(row, dict) else getattr(row, parts, [])
        if require_complete and not value and components:
            raise FTWPayloadValidationError([FTWFieldValidationIssue(
                tag=f"{'CommPdAmt' if key == 'commission_total' else 'FeesPdAmt'}{index}", value="",
                reason="A supplied payment component needs a verified total; missing does not mean zero.",
            )])
    commission = commission or "0"
    fees = fees or "0"
    code = _broker_row_attr(row, "organization_code") or "3"
    purpose = _broker_row_purpose(row, commission, fees)

    required_issues: list[FTWFieldValidationIssue] = []
    if require_complete and not name:
        required_issues.append(
            FTWFieldValidationIssue(
                tag=f"Name{index}",
                value="",
                reason="value is required for every broker row",
            )
        )
    if require_complete and not code:
        required_issues.append(
            FTWFieldValidationIssue(
                tag=f"Code{index}",
                value="",
                reason="organization code is required for every broker row",
            )
        )
    if required_issues:
        raise FTWPayloadValidationError(required_issues)

    values = {
        f"Name{index}": name,
        f"AddressLine1{index}": address_line_1,
        f"AddressLine2{index}": address_line_2,
        f"City{index}": city,
        f"State{index}": state,
        f"ZipCode{index}": zip_code,
        f"CommPdAmt{index}": commission,
        f"FeesPdAmt{index}": fees,
        f"FeesPdText{index}": purpose,
        f"Code{index}": code,
    }
    normalized: dict[str, str] = {}
    for tag, value in values.items():
        text = normalize_ftw_update_value(
            FormType.SCHEDULE_A,
            tag,
            value,
            uppercase_text=True,
        )
        if str(text or "").strip() or re.fullmatch(
            r"(?:AddressLine1|AddressLine2|City|State|ZipCode)\d+", tag):
            normalized[tag] = str(text)
    # The automatic merge policy accepts supplied optional address components.
    # This explicit writer context does not waive recipient/payment or actual
    # vendor-format checks, and does not manufacture reviewer confirmation.
    if require_complete and not allow_partial_addresses and address_state(row) == 'PARTIAL' and (isinstance(row, dict) or not partial_address_confirmed(row)):
        raise FTWPayloadValidationError([FTWFieldValidationIssue(
            tag=f"AddressLine1{index}", value=_broker_row_attr(row, "address_line_1"),
            reason="Partial broker address requires review or explicit Save and send as-is.",
        )])
    return normalized


def _ftw_broker_name(value: str) -> str:
    """Keep source spelling; the FTW contract applies the approved first-35 rule."""
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _fit_ftw_address_lines(address_line_1: str, address_line_2: str) -> tuple[str, str]:
    """Fit a structured address into FT Williams' two 35-character lines."""
    first = re.sub(r"\s+", " ", str(address_line_1 or "")).strip(" ,")
    second = re.sub(r"\s+", " ", str(address_line_2 or "")).strip(" ,")
    if len(first) <= 35 and len(second) <= 35:
        return first, second

    first = re.sub(r"^(?:ATTN|ATTENTION)\s*:\s*", "", first, flags=re.IGNORECASE)
    components: list[str] = []
    for line in (first, second):
        for component in re.split(r"\s*,\s*", line):
            words = component.split()
            current = ""
            for word in words:
                candidate = f"{current} {word}".strip()
                if current and len(candidate) > 35:
                    components.append(current)
                    current = word
                else:
                    current = candidate
            if current:
                components.append(current)

    if len(components) <= 2:
        return (
            components[0] if components else "",
            components[1] if len(components) == 2 else "",
        )

    # Keep an explicitly provided second line. Otherwise use it for overflow
    # before applying the field limits to the outgoing values.
    if second:
        return first, second
    return components[0], ", ".join(components[1:])


def _broker_row_attr(row: object, key: str) -> str:
    if hasattr(row, key):
        value = getattr(row, key)
        return "" if value is None else str(value).strip()
    if isinstance(row, dict):
        value = row.get(key)
        return "" if value is None else str(value).strip()
    return ""


def _broker_row_purpose(row: object, commission: str, fees: str) -> str:
    canonical = canonical_broker_payment_purpose(commission, fees)
    if canonical:
        return canonical
    explicit = _broker_row_attr(row, "purpose")
    if explicit:
        return explicit.upper()
    return _first_money_row_purpose(row, "fee_rows") or "COMMISSION"


def _first_money_row_purpose(row: object, key: str) -> str:
    rows = getattr(row, key, None)
    if rows is None and isinstance(row, dict):
        rows = row.get(key)
    for item in rows or []:
        purpose = getattr(item, "purpose", None)
        if purpose is None and isinstance(item, dict):
            purpose = item.get("purpose")
        text = str(purpose or "").strip()
        if text:
            return text.upper()
    return ""


def _money_to_float(value: object) -> float:
    text = str(value or "").strip()
    if not text or text.upper() in {"N/A", "NA", "NOT APPLICABLE"}:
        return 0.0
    negative = text.startswith("(") and text.endswith(")")
    cleaned = re.sub(r"[^0-9.\-]", "", text)
    if cleaned in {"", "-", "."}:
        return 0.0
    try:
        amount = float(cleaned)
    except ValueError:
        return 0.0
    return -amount if negative else amount


def _record_sort_key(value: object) -> tuple[int, str]:
    text = str(value or "").strip()
    if text.isdigit():
        return int(text), text
    return 10_000, text


def _schedule_desc_from_fields(fields: list[ExtractedField], records: list[dict]) -> str:
    existing = {
        str((record.get("query_results") or {}).get("ScheduleDesc") or "").strip().upper()
        for record in records
        if isinstance(record.get("query_results"), dict)
    }
    carrier = get_value(fields, "schedule_a_part_i_1a_name_of_insurance_company") or "SCHEDULE"
    base = re.sub(r"[^A-Z0-9]", "", str(carrier).upper())[:8] or "SCHEDULE"
    candidate = base[:8]
    if candidate not in existing:
        return candidate
    stem = base[:7] or "SCHEDUL"
    for index in range(1, 10):
        candidate = f"{stem}{index}"[:8]
        if candidate not in existing:
            return candidate
    return base[:6] + "99"


def _data_batch_inner(document: str) -> str:
    match = re.search(r"<DataBatch>\s*(.*?)\s*</DataBatch>", document, flags=re.DOTALL)
    return match.group(1) if match else ""


def _identifier_xml(
    customer_id: str | None,
    plan_id: str | None,
    ftw_customer_id: str | None,
    ftw_plan_id: str | None,
) -> list[str]:
    if ftw_customer_id and ftw_plan_id:
        return [
            f"      <FTWCustomerID>{escape(ftw_customer_id)}</FTWCustomerID>",
            f"      <FTWPlanID>{escape(ftw_plan_id)}</FTWPlanID>",
        ]
    if customer_id and plan_id:
        return [
            f"      <CustomerID>{escape(customer_id)}</CustomerID>",
            f"      <PlanID>{escape(plan_id)}</PlanID>",
        ]
    return ["      <!-- CustomerID/PlanID or FTWCustomerID/FTWPlanID required before sending to FT Williams. -->"]


def get_value(fields: list[ExtractedField], rule_key: str) -> str | None:
    for field in fields:
        if field.mapped_rule_key == rule_key:
            return field.proposed_value
    return None


def _normalize_ftw_xml_value(tag: str, value: object) -> str:
    text = str(value or "").strip()
    if not text:
        return text
    if tag in FTW_ONE_TWO_BOOLEAN_TAGS:
        normalized_text = text.lower()
        if normalized_text in {"1", "y", "yes", "true"}:
            return "1"
        if normalized_text in {"0", "2", "n", "no", "false"}:
            return "2"
    if tag in FTW_INDICATOR_TAGS:
        normalized_text = text.lower()
        if normalized_text in {"1", "y", "yes", "true", "insurance"}:
            return "1"
        if normalized_text in {"0", "n", "no", "false"}:
            return "0"
    if tag in FTW_DATE_TAGS:
        normalized = _normalize_ftw_date(text)
        if normalized:
            return normalized
    return text


def _form_5500_indicator_group_values(
    field: ExtractedField,
    *,
    current_values: dict[str, str] | None = None,
) -> dict[str, str] | None:
    if field.form_type != FormType.FORM_5500:
        return None
    group = FORM_5500_INDICATOR_GROUPS.get(str(field.mapped_rule_key or ""))
    if not group:
        return None
    proposed = str(field.proposed_value or "").strip()
    if not proposed:
        return {}
    normalized = proposed.lower()
    normalized_parts = [
        part.strip()
        for part in normalized.replace(";", ",").split(",")
        if part.strip()
    ]
    values: dict[str, str] = {}
    for tag, needles in group:
        values[tag] = "1" if _indicator_selected(needles, normalized, normalized_parts) else "0"
    return values


def _indicator_selected(needles: tuple[str, ...], normalized: str, normalized_parts: list[str]) -> bool:
    if "insurance" in needles:
        return any(part == "insurance" for part in normalized_parts) or normalized == "insurance"
    if "trust" in needles:
        return any(part == "trust" for part in normalized_parts) or normalized == "trust"
    return any(needle in normalized for needle in needles)


def _indicator_group_summary(field: ExtractedField, values: dict[str, str]) -> str:
    group = FORM_5500_INDICATOR_GROUPS.get(str(field.mapped_rule_key or ""), [])
    labels = []
    for tag, needles in group:
        if values.get(tag) != "1":
            continue
        label = needles[0]
        if "general asset" in label or label == "sponsor":
            label = "General assets of the sponsor"
        elif label == "412":
            label = "Code section 412(e)(3) insurance contracts"
        elif label == "insurance":
            label = "Insurance"
        elif label == "trust":
            label = "Trust"
        labels.append(label)
    return ", ".join(labels)


def _normalize_ftw_date(value: str) -> str | None:
    for pattern in ("%m/%d/%Y", "%m-%d-%Y", "%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(value, pattern).strftime("%m/%d/%Y")
        except ValueError:
            continue
    return None
