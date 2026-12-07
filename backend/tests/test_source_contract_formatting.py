"""Printed reporting-unit boundaries survive matching and new-record writes."""
import pytest
from app.models import DocumentType, ExtractedFieldStatus
from app.services.ftwilliams_review import FTWilliamsReviewService
from test_schedule_description_identity import identity, record


def source_identity():
    fields=identity(contract='00001012345000000',ein='35-0472300')
    fields[0].value=fields[0].proposed_value='The Lincoln National Life Insurance Company'
    policy=fields[-1]
    policy.source_document_type=DocumentType.SCHEDULE_A
    policy.page=2
    policy.source_text='(d) Contract or identification number: 000010123450 00000'
    return fields


def test_zero_unit_is_retained_in_original_and_omitted_from_selected_policy():
    from app.services.source_contract_formatting import normalize_source_contract_fields
    fields=source_identity()
    updated=normalize_source_contract_fields(fields)
    assert updated[-1].proposed_value=='000010123450'
    assert updated[-1].value==fields[-1].value=='00001012345000000'
    assert updated[-1].source_text==fields[-1].source_text
    assert fields[-1].proposed_value=='00001012345000000','Do not mutate the preimage.'
    assert updated[-1].processing_warnings


@pytest.mark.parametrize('fault',['manual','keep_current','unseparated','nonzero','other_carrier','other_document','different_proposal','duplicate_ein'])
def test_unsupported_or_reviewer_owned_identifiers_are_not_shortened(fault):
    from app.services.source_contract_formatting import normalize_source_contract_fields
    fields=source_identity();policy=fields[-1]
    if fault=='manual':policy.status=ExtractedFieldStatus.EDITED
    if fault=='keep_current':policy.keep_current_context={'current_value':'CURRENT'}
    if fault=='unseparated':policy.source_text=policy.source_text.replace(' 00000','00000')
    if fault=='nonzero':policy.source_text=policy.source_text.replace(' 00000',' 12345')
    if fault=='other_carrier':fields[0].value=fields[0].proposed_value='Another Company'
    if fault=='other_document':policy.source_document_type=DocumentType.PLAN_WORKSHEET
    if fault=='different_proposal':policy.proposed_value='REVIEWED-123'
    if fault=='duplicate_ein':fields.insert(0,fields[1].model_copy(deep=True))
    assert normalize_source_contract_fields(fields)[-1].proposed_value==policy.proposed_value


@pytest.mark.parametrize('fault',[None,'unknown_outcome','restore_failed','confirmed','manual_field','different_proposal','different_ein'])
def test_only_source_formatted_restored_machine_proposals_are_refreshed(fault):
    from app.models import FTWilliamsReview
    from app.services.source_contract_formatting import refresh_restored_automatic_proposal
    fields=source_identity();raw=fields[-1].value
    review=FTWilliamsReview(filing_id='f',status='UPDATE_FAILED',schedule_a_restore_success=True,
        schedule_a_match={'create_new':True,'source':'AUTO_NEW_SCHEDULE_A','contract':raw,'carrier_ein':'35-0472300'})
    if fault=='unknown_outcome':review.schedule_a_restore_success=None
    if fault=='restore_failed':review.schedule_a_restore_success=False
    if fault=='confirmed':review.schedule_a_match['new_target_confirmed']=True
    if fault=='manual_field':fields[-1].status=ExtractedFieldStatus.EDITED;fields[-1].proposed_value='REVIEWED'
    if fault=='different_proposal':fields[-1].proposed_value='REVIEWED'
    if fault=='different_ein':review.schedule_a_match['carrier_ein']='11-1111111'
    updated=refresh_restored_automatic_proposal(review,fields)
    assert updated.schedule_a_match['contract']==('000010123450' if fault is None else raw)
    assert review.schedule_a_match['contract']==raw,'Keep the original failed-attempt preimage.'


def test_related_suffix_list_prevents_an_unconfirmed_duplicate_new_policy():
    service=FTWilliamsReviewService();fields=identity(contract='88-12345-00 01 02')
    current=record(contract='88-12345-00')
    assert service._automatic_new_schedule_a_match(fields,[],[current]) is None
    selected={'contract':'88-12345-00 01 02','carrier_ein':'22-0832760'}
    assert service._padded_contract_review_error(selected,[current])
    assert service._padded_contract_review_error({**selected,'new_target_confirmed':True},[current]) is None
    assert not service._possible_padded_contract_matches(selected,[record(contract='88-12345-00',ein='11-1111111')])
