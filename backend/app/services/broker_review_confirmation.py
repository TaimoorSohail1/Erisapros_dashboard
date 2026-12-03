"""Explicit human roster confirmation; never an automatic extraction attestation."""
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import re
from app.models import SourceEvidence
from app.services.schedule_a_broker_roster import _fingerprint, _money
from app.services.schedule_a_customer_rules import canonical_broker_payment_purpose
from app.services.xml_builder import schedule_a_broker_update_values
from app.services.broker_address_policy import ADDRESS_REVIEW, address_state, acknowledge_partial_address
from app.services.broker_payment_reconciliation import PAYMENT_REVIEW_VALIDATORS

MANUAL_SOURCE_VALIDATORS={'source_evidence',*(PAYMENT_REVIEW_VALIDATORS-{'broker_total_reconciliation'})}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str, separators=(',', ':')).encode()).hexdigest()


def disclosure_items(status):
    """IDs depend only on immutable extracted evidence, never array position."""
    result = []
    for raw in status.other_disclosures if status else []:
        item = {k: v for k, v in raw.items() if k != 'id'}
        item['id'] = digest(item)
        if not any(previous['id'] == item['id'] for previous in result): result.append(item)
    return result


def review_token(rows, status, source_context, snapshot):
    return digest({'source': source_context, 'rows': [r.model_dump(mode='json') for r in rows],
        'source_pdf_sha256': status.source_sha256 if status else None,
        'disclosures': disclosure_items(status), 'snapshot': snapshot,
        'identity_reviews': status.identity_reviews if status else [],
        'confirmation': status.reviewer_confirmation if status else None})


def confirmation_matches(rows, status):
    confirmation = status.reviewer_confirmation if status else None
    return bool(confirmation and confirmation.get('actor') and confirmation.get('reason')
        and confirmation.get('complete_list_confirmed') is True
        and confirmation.get('roster_sha256') == _fingerprint(rows)
        and (rows or confirmation.get('empty_list_evidence'))
        and all(_money(r.commission_total) is not None and _money(r.fee_total) is not None
                and r.decision != 'REVIEW_REQUIRED'
                and not any(v.status == 'ERROR' for v in r.validation_results) for r in rows))


def confirm_broker_review(rows, original_rows, status, request, *, actor, source_context, snapshot, expected_payment_totals=None):
    if not status or request.expected_context != review_token(original_rows, status, source_context, snapshot):
        raise ValueError('Broker source or FTWilliam data changed. Refresh and review again.')
    if not actor or not source_context or not snapshot:
        raise ValueError('Authenticated reviewer, source and current FTWilliam destination are required.')
    if not request.complete_list_confirmed or not request.reason.strip():
        raise ValueError('Confirm the complete broker list and provide the client instruction or review reason.')
    if not rows and not request.empty_list_evidence.strip():
        raise ValueError('An empty replacement requires explicit evidence of no reportable brokers; a blank table is insufficient.')
    if len(rows) != len(request.row_sources):
        raise ValueError('Each proposed broker must reference its source or an explicit new-entry confirmation.')
    disclosures = {item['id']: item for item in disclosure_items(status)}
    decisions = {d.disclosure_id: d.treatment for d in request.disclosure_decisions}
    if len(decisions) != len(request.disclosure_decisions) or set(decisions) != set(disclosures):
        raise ValueError('Review every service-provider disclosure exactly once.')
    if 'UNRESOLVED' in decisions.values():
        raise ValueError('Unclassified disclosures remain unresolved. Complete their review before replacing brokers.')
    sources = request.row_sources
    if len(set(s for s in sources if s != 'NEW')) != len([s for s in sources if s != 'NEW']):
        raise ValueError('A source recipient cannot be counted twice.')
    used_indexes = set()
    used_disclosures = set()
    verified = []
    requires_reconciliation = any(
        issue.validator in PAYMENT_REVIEW_VALIDATORS and issue.status == 'ERROR'
        for row in original_rows for issue in row.validation_results
    )
    from app.services.schedule_a_native_brokers import printed_payment_totals
    source_totals = printed_payment_totals(original_rows)
    if source_totals is not None:
        expected_payment_totals = source_totals
    # Known source totals are authoritative even if an earlier normalization
    # cleared the old discrepancy flag. A clean validation list is not proof
    # that every printed payment was allocated to a recipient.
    if expected_payment_totals is not None and all(v is not None for v in expected_payment_totals):
        requires_reconciliation = True
    from app.services.broker_identity_review import confirmed_identity_decisions, apply_identity_decisions
    identity_decisions=confirmed_identity_decisions(rows,original_rows,sources,status,source_context,snapshot)
    identity_indexes={i for group in identity_decisions for i in group['source_indexes']}
    for draft, source in zip(rows, sources):
        row = draft.model_copy(deep=True)
        # The browser cannot supply proofs, confidence or evidence.
        row.validation_results = []
        row.evidence = []
        row.confidence = 0
        row.decision = 'UNASSESSED'
        row.commission_rows, row.fee_rows = [], []
        row.commission_source_text = row.fee_source_text = None
        row.payment_components=[]
        row.printed_commission_total=row.printed_fee_total=row.payment_rule_version=None
        if source.startswith('SOURCE:'):
            try: index = int(source[7:]); original = original_rows[index] if index >= 0 else None
            except (ValueError, IndexError): original = None
            if original is None: raise ValueError('The original broker row changed. Refresh and try again.')
            used_indexes.add(index)
            row.evidence = deepcopy(original.evidence)
            row.source_page = original.source_page
            row.payment_components=deepcopy(original.payment_components)
            row.printed_commission_total=original.printed_commission_total
            row.printed_fee_total=original.printed_fee_total
            row.payment_rule_version=original.payment_rule_version
            # Full-list acknowledgement does not silently clear unrelated source errors.
            row.validation_results = [v.model_copy(deep=True) for v in original.validation_results
                if v.status == 'ERROR' and not (v.validator=='recipient_identity_ambiguity' and index in identity_indexes) and v.validator not in {
                    'complete_source_broker_roster', 'payment_classification_ambiguity',
                    'business_rule_confirmation', 'source_section_ambiguity', 'broker_total_reconciliation', ADDRESS_REVIEW,
                    'source_zip_shape', 'printed_recipient_address_unreadable', 'broker_address_semantics'}]
            proposed_code=str(row.organization_code or '').strip() or '3'
            org_corrected=bool(re.fullmatch(r'0?\d',proposed_code) and proposed_code!=str(original.organization_code or '').strip())
            acknowledged=[];remaining=[]
            for issue in row.validation_results:
                if ((issue.validator in MANUAL_SOURCE_VALIDATORS and request.source_verified)
                        or (issue.validator=='source_organization_code_shape' and org_corrected)):
                    issue.status='WARN';issue.reason+=' Resolved by explicit source-bound reviewer confirmation.'
                    acknowledged.append(issue)
                else:remaining.append(issue)
            row.validation_results=remaining
            if row.validation_results: raise ValueError('Unresolved source issues require correction before roster confirmation.')
            row.validation_results=acknowledged
            if acknowledged:
                from app.models import ExtractionValidationResult
                row.validation_results.append(ExtractionValidationResult(validator='reviewer_source_confirmation',status='PASS',
                    reason=request.reason.strip(),normalized_value=source_context))
                row.evidence.append(SourceEvidence(provider='Reviewer verification',page=original.source_page,source_text=request.reason.strip()))
        elif source.startswith('DISCLOSURE:'):
            key = source[11:]; disclosure = disclosures.get(key)
            if disclosure is None or decisions.get(key) != 'INCLUDED':
                raise ValueError('Confirm that this disclosure belongs on the selected Schedule A.')
            used_disclosures.add(key)
            commission, fee, amount = _money(row.commission_total), _money(row.fee_total), _money(disclosure.get('amount'))
            if None in (commission, fee, amount) or Decimal(commission) + Decimal(fee) != Decimal(amount):
                raise ValueError('Classified commission plus fees must equal the original amount exactly.')
            row.source_page = disclosure.get('page')
            row.evidence = [SourceEvidence(page=disclosure.get('page'), provider='Reviewer-classified disclosure',
                source_text=disclosure.get('source_text') or disclosure.get('address'))]
        elif source == 'NEW':
            row.source_page = None
            row.evidence = [SourceEvidence(provider='Reviewer instruction', source_text=request.reason.strip())]
        else: raise ValueError('Unknown broker source reference.')
        if _money(row.commission_total) is None or _money(row.fee_total) is None:
            raise ValueError('Commission and fee amounts must be classified; unknown is not zero.')
        if not row.name.strip():
            raise ValueError('Broker name is required.')
        if address_state(row) == 'PARTIAL':
            if not request.accept_partial_addresses:
                raise ValueError('Broker address is incomplete. Complete it or choose Save and send as-is.')
            acknowledge_partial_address(row)
        row.organization_code = str(row.organization_code or '').strip() or '3'
        row.purpose = canonical_broker_payment_purpose(row.commission_total,row.fee_total)
        verified.append(row)
    if used_disclosures != {k for k,v in decisions.items() if v == 'INCLUDED'}:
        raise ValueError('Every included disclosure requires one classified broker row.')
    excluded = request.excluded_source_indexes
    if len(set(excluded)) != len(excluded) or used_indexes & set(excluded) or used_indexes | set(excluded) != set(range(len(original_rows))):
        raise ValueError('Review or explicitly exclude every original broker row.')
    verified,final_sources=apply_identity_decisions(verified,sources,identity_decisions)
    if requires_reconciliation:
        # The three-column source's printed fee total excludes separately
        # disclosed additional compensation. Only a source-bound explicit
        # reviewer classification may add that exact amount to either category.
        if expected_payment_totals is not None and all(v is not None for v in expected_payment_totals):
            expected_payment_totals=list(expected_payment_totals)
            for draft,source in zip(rows,sources):
                disclosure=disclosures.get(source[11:]) if source.startswith('DISCLOSURE:') else None
                if disclosure and disclosure.get('payment_category')=='ADDITIONAL_COMPENSATION':
                    for index,key in enumerate(('commission_total','fee_total')):
                        expected_payment_totals[index]+=Decimal(_money(getattr(draft,key)))
            expected_payment_totals=tuple(expected_payment_totals)
        actual_totals = tuple(sum((Decimal(_money(getattr(row, field))) for row in verified), Decimal(0))
                              for field in ('commission_total', 'fee_total'))
        if actual_totals != expected_payment_totals:
            detail = (' Source commission and fee totals are unavailable; verify the source totals before approval.'
                if expected_payment_totals is None or any(v is None for v in expected_payment_totals) else
                ' '+ ' '.join(f'{label}: source {expected:.2f}, allocated {actual:.2f}, remaining {expected-actual:.2f}.'
                    for label,expected,actual in zip(('Commission','Fees'),expected_payment_totals,actual_totals)))
            raise ValueError('The complete broker list must match both Schedule A commission and fee totals before approval.'+detail)
    schedule_a_broker_update_values(verified, require_complete=True)
    reviewed = status.model_copy(deep=True)
    reviewed.reviewer_confirmation = {'actor': actor, 'at': datetime.now(timezone.utc).isoformat(),
        'reason': request.reason.strip(), 'complete_list_confirmed': True,
        'source_verified': request.source_verified,
        'partial_addresses_accepted': request.accept_partial_addresses,
        'empty_list_evidence': request.empty_list_evidence.strip(), 'source_context_sha256': source_context,
        'snapshot_sha256': snapshot, 'roster_sha256': _fingerprint(verified),
        'disclosure_decisions': decisions, 'row_sources': final_sources, 'excluded_source_indexes': excluded,
        'identity_decisions': identity_decisions,
        'original_rows': [r.model_dump(mode='json') for r in original_rows]}
    reviewed.reasons = []
    return verified, reviewed
