"""Repair scalar roles only after the complete Lincoln original closes.

The source value, source hash, physical reads and complete recipient proof
are required together. No current FTW value supplies a replacement number.
"""
from datetime import datetime
from decimal import Decimal
import json
import re

from app.models import DocumentType, ExtractedFieldStatus, ExtractionValidationResult, FormType

CONTRACT = 'schedule_a_part_i_1d_contract_policy_number'
PREMIUM = 'schedule_a_part_iii_10a_total_premiums_or_subscription_charges_paid_to_carrier'
PREMIUM_LABEL = '10a. Total premiums or subscription charges paid to carrier'
VALIDATOR = 'lincoln_complete_primary_roles'
PREMIUM_PATTERN = re.compile(r'(?im)^\s*\(\s*a\s*\)\s*Total premiums or subscription charges paid to carrier\s*(?::|\.{2,})\s*(\$[\d,]+\.\d{2})\s*$')


def candidate(field, source_sha=None):
    from app.services.schedule_a_source_verification import _reviewer_owned
    verified = False
    for check in field.validation_results:
        if check.validator != VALIDATOR or check.status != 'PASS':
            continue
        try:
            roles = json.loads(check.normalized_value or '')
            expected = roles.get('policy_base' if field.mapped_rule_key == CONTRACT else 'premium_charges')
            verified = bool(source_sha and roles.get('source_sha256') == source_sha and expected == field.value
                and (field.proposed_value == expected or not field.proposed_value and any(v.status == 'ERROR' for v in field.validation_results)))
        except (ValueError, TypeError, AttributeError):
            continue
        if verified:
            break
    return (field.form_type == FormType.SCHEDULE_A and field.source_document_type == DocumentType.SCHEDULE_A
        and not _reviewer_owned(field) and field.status not in {ExtractedFieldStatus.EDITED, ExtractedFieldStatus.IGNORED}
        and field.mapped_rule_key in {CONTRACT, PREMIUM}
        and not verified)


def scalar_updates(fields, scanned, source_sha):
    from app.services.schedule_a_closed_source import proof_matches
    from app.services.schedule_a_source_verification import _reviewer_owned, _source_identity_matches
    pages, rows, coverage, proof = scanned
    roles = coverage.get('lincoln_primary_roles')
    if (not isinstance(roles, dict) or coverage.get('source_sha256') != source_sha
            or not proof_matches(proof, rows, coverage, source_sha)
            or not _source_identity_matches(fields, coverage)
            or coverage.get('source_read_modes') != [4, 6]
            or coverage.get('source_money_cell_modes') != [6, 7]
            or not re.fullmatch(r'[a-f0-9]{64}', coverage.get('optical_geometry_sha256', ''))):
        return []
    base, unit, amount = (roles.get(k) for k in ['policy_base', 'reporting_unit', 'premium_charges'])
    if (base is not None and (unit != '00000' or not re.fullmatch(r'[A-Za-z0-9]+', base)
            or coverage.get('source_contract') != base + unit)):
        return []
    if amount is not None and (not isinstance(amount, str) or not re.fullmatch(r'\d+\.\d{2}', amount)):
        return []
    statement = dict(pages).get(2, '')
    quotes = PREMIUM_PATTERN.findall(statement)
    if amount is not None and (len(quotes) != 1 or Decimal(quotes[0].replace('$', '').replace(',', '')) != Decimal(amount)):
        return []
    updates = []
    for field in fields:
        if (not candidate(field, source_sha) or _reviewer_owned(field)
                or sum(f.mapped_rule_key == field.mapped_rule_key for f in fields) != 1):
            continue
        if field.mapped_rule_key == CONTRACT:
            if base is None or field.value not in {base, coverage['source_contract']}:
                continue
            quote = '(d) Contract or identification number: ' + base + ' 00000'
            cover = re.findall(r'Group\s+Policy\s+Number\s*:\s*([A-Z0-9]+)', dict(pages).get(1, ''), re.I)
            if (roles.get('contract_reporting_quote') != quote or cover != [base]
                    or field.proposed_value and field.proposed_value not in {base, coverage['source_contract']}):
                continue
            value = base
            reason = 'Policy number verified on the cover and completed worksheet; the separately printed zero reporting unit is retained as evidence, not appended to the policy number.'
        else:
            if amount is None:
                continue
            value, quote = amount, '(a) Total premiums or subscription charges paid to carrier: $' + amount
            reason = 'Premium charge verified in both complete lossless source packets and original monetary cells; replaced the older currency-glyph OCR error.'
        # Only validations of the replaced source reading are superseded.
        replace = {'source_evidence', 'source_value_conflict', 'candidate_conflict', VALIDATOR}
        validations = [v for v in field.validation_results if v.validator not in replace]
        validations.append(ExtractionValidationResult(validator=VALIDATOR, status='PASS', reason=reason,
            normalized_value=json.dumps({'source_sha256':source_sha, **roles}, sort_keys=True)))
        blocked = any(v.status == 'ERROR' for v in validations)
        updates.append((field, field.model_copy(update={'value':value, 'proposed_value':'' if blocked else value,
            'source_text':quote, 'page':2, 'confidence':.99, 'validation_results':validations,
            'status':ExtractedFieldStatus.LOW_CONFIDENCE if blocked else ExtractedFieldStatus.MATCHED,
            'status_reason':field.status_reason if blocked else reason, 'updated_at':datetime.utcnow()}, deep=True)))
    return updates
