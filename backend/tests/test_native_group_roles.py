import re
from unittest.mock import patch
import pytest

from app.services.extractor import extract_pdf_layout_text_pages
from app.services.schedule_a_group_workflow import _independent_pages
from app.services.schedule_a_source_groups import partition_schedule_a_pages,corroborated_partition,corroborated_native_group_roles
from test_schedule_a_source_groups import pdf_bytes,header


def report(certified=True):
    texts=[]
    for benefit in ['LIFE INSURANCE','TEMPORARY DISABILITY']:
        text=header().replace('Example Insurance Company','Standard Insurance Company').replace('1) COVERAGE -','1) COVERAGE - '+benefit)
        texts.extend([text,'Standard Insurance Company '+('HEREBY CERTIFIES THAT THIS INFORMATION IS COMPLETE AND ACCURATE' if certified else 'UNCONFIRMED')])
    content=pdf_bytes(texts);native=extract_pdf_layout_text_pages(content)
    partial=[(n,re.sub(r'(?m)(CONTRACT NUMBER:)[^\n]*',r'\1',t)) for n,t in native]
    return content,partial,_independent_pages(content)


def test_empty_coverage_label_does_not_consume_the_next_carrier_row():
    groups=partition_schedule_a_pages([(1,header()),(2,'Continuation')])
    assert groups[0].benefit is None


def test_native_proof_fills_only_the_omitted_role_on_the_same_page_boundaries():
    content,partial,independent=report()
    assert not corroborated_partition(partial,independent)
    with patch('app.services.extractor.extract_pdf_layout_text_pages',return_value=partial):
        groups=corroborated_native_group_roles(content,partial,independent)
    assert [g.pages for g in groups]==[(1,2),(3,4)]
    assert [g.contract_number for g in groups]==['POLICY-42']*2
    assert [g.benefit for g in groups]==['LIFE INSURANCE','TEMPORARY DISABILITY']


@pytest.mark.parametrize('fault',['explicit_conflict','unbound_independent','changed_boundary','unbound_primary','missing_certification'])
def test_native_role_recovery_does_not_vote_away_conflicts_or_unbound_reads(fault):
    content,partial,independent=report(certified=fault!='missing_certification')
    if fault=='explicit_conflict':partial=[(n,t.replace('CONTRACT NUMBER:','CONTRACT NUMBER: DIFFERENT')) for n,t in partial]
    if fault=='unbound_independent':independent=[(n,t.replace('POLICY-42','POLICY-99')) for n,t in independent]
    if fault=='changed_boundary':independent=independent[:2]
    if fault=='unbound_primary':
        assert corroborated_native_group_roles(content,partial,independent)==[]
    else:
        with patch('app.services.extractor.extract_pdf_layout_text_pages',return_value=partial):
            assert corroborated_native_group_roles(content,partial,independent)==[]


def test_physical_source_review_keeps_overlong_printed_naic_in_preparing_views():
    from app.models import NormalizedExtractionField,NormalizedExtractionResult
    from app.services.schedule_a_source_review import apply_source_business_review
    field=NormalizedExtractionField(field_name='1c. NAIC Code',value='69019',confidence=.99)
    result=NormalizedExtractionResult(provider='local',fields=[field])
    apply_source_business_review(result,[(1,'c) NAIC CODE: 000-69019')])
    assert field.value=='000-69019' and field.decision=='REVIEW_REQUIRED'
    assert any(v.validator=='business_rule_confirmation' and v.status=='ERROR' for v in field.validation_results)
