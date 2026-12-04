import pytest
from app.services.ftwilliams_tags import values_meaningfully_different


@pytest.mark.parametrize('tag',['FeesPdText1','FeesPdText01','FeesPdText12','FeesPdTextXX'])
@pytest.mark.parametrize('a,b',[('Commission','COMMISSIONS'),('Fee','FEES'),('Commission & Fee','COMMISSIONS AND FEES'),('Service Fees','service fee')])
def test_purpose_number_and_casing_are_equivalent(tag,a,b):
    assert not values_meaningfully_different(a,b,tag=tag)


@pytest.mark.parametrize('a,b',[('Commission','Fees'),('Commission','Commissions and Fees'),('Fees','Bonus'),('Administrative Fee','Service Fee'),('','Commissions')])
def test_substantive_purpose_changes_still_differ(a,b):
    assert values_meaningfully_different(a,b,tag='FeesPdText1')


@pytest.mark.parametrize('tag',['Name1','InsCarrierName','PlanName',None])
def test_recipient_and_other_names_do_not_inherit_purpose_plural_matching(tag):
    assert values_meaningfully_different('Commission Services','Commissions Services',tag=tag)


def test_normal_comparison_skips_equivalent_purpose_and_preserves_source():
    from app.models import ExtractedField,FormType,DocumentType,FTWFieldDecision
    from app.services.ftwilliams_review import FTWilliamsReviewService
    field=ExtractedField(filing_id='test',source_field_name='3d. Purpose',normalized_field_name='purpose',mapped_rule_key='schedule_a_part_i_3d_purpose',form_type=FormType.SCHEDULE_A,source_document_type=DocumentType.SCHEDULE_A,value='Commission',proposed_value='Commission')
    before=field.model_dump(mode='json')
    comparison=FTWilliamsReviewService()._comparison_fields([field],{}, {'FeesPdText01':'COMMISSIONS'},update_fields=[field])
    assert len(comparison)==1 and comparison[0].decision==FTWFieldDecision.NO_CHANGE and not comparison[0].changed
    assert field.model_dump(mode='json')==before
