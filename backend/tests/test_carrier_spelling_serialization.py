"""A source-approved correction must survive replace-style serialization."""
import xml.etree.ElementTree as ET
from copy import deepcopy

import pytest

from app.models import FTWilliamsReview, FTWFieldDecision, ExtractedFieldStatus
from app.services.ftwilliams_review import FTWilliamsReviewService
from app.services.xml_builder import full_replace_values_for_schedule_a
from test_carrier_spelling_correction import fields


def current(**changes):
    return {'ScheduleDesc':'LIFE', 'InsCarrierName':'METROPOLITAN LIFE INSUREANCE COMPANY',
        'InsCarrierEIN':'13-5581829','InsContractNum':'VSTD123', **changes}


def test_proved_spelling_correction_survives_whole_record_xml_and_readback():
    source=fields();before=deepcopy([f.model_dump() for f in source])
    service=FTWilliamsReviewService();vendor=current()
    comparison=service._comparison_fields(source,{},vendor,update_fields=source)
    carrier=next(c for c in comparison if c.ftw_tag=='InsCarrierName')
    assert carrier.decision==FTWFieldDecision.WILL_UPDATE
    sibling=current(ScheduleDesc='DENTAL',InsContractNum='OTHER-POLICY')
    xml=service._build_schedule_a_update_xml(source,[
        {'ftw_seq_no':'1','query_results':vendor},
        {'ftw_seq_no':'2','query_results':sibling}], '1',
        {'customer_id':'test','plan_id':'plan','year':'2025'})
    records=service._update_documents(xml,'DOLScheduleAData')
    selected=next(r for r in records if r.get('ScheduleDesc')=='LIFE')
    untouched=next(r for r in records if r.get('ScheduleDesc')=='DENTAL')
    assert selected['InsCarrierName']=='METROPOLITAN LIFE INSURANCE COMPANY'
    assert untouched['InsCarrierName']==sibling['InsCarrierName']
    refreshed=service._comparison_fields(source,{},selected,update_fields=source)
    assert next(c for c in refreshed if c.ftw_tag=='InsCarrierName').decision==FTWFieldDecision.NO_CHANGE
    review=FTWilliamsReview(filing_id='f',fields=refreshed)
    assert not service._remaining_attempted_keys({service._comparison_field_key(carrier)},review)
    assert [f.model_dump() for f in source]==before


@pytest.mark.parametrize('problem',['unquoted','wrong_ein','wrong_contract','low_confidence'])
def test_unproved_spelling_is_not_promoted_to_a_canonical_name_override(problem):
    source=fields();vendor=current()
    if problem=='unquoted':source[0].source_text=None
    if problem=='wrong_ein':vendor['InsCarrierEIN']='13-5581828'
    if problem=='wrong_contract':vendor['InsContractNum']='OTHER'
    if problem=='low_confidence':source[0].status=ExtractedFieldStatus.LOW_CONFIDENCE
    comparison=FTWilliamsReviewService()._comparison_fields(source,{},vendor,update_fields=source)
    carrier=next(c for c in comparison if c.ftw_tag=='InsCarrierName')
    assert carrier.decision!=FTWFieldDecision.WILL_UPDATE


def test_a_reviewer_confirmed_new_name_is_not_replaced_with_the_old_name():
    source=fields()
    source[0].value=source[0].proposed_value='Confirmed Legal Insurance Company'
    source[0].status=ExtractedFieldStatus.EDITED
    values=full_replace_values_for_schedule_a(source,current())
    assert values['InsCarrierName']=='CONFIRMED LEGAL INSURANCE COMPANY'
