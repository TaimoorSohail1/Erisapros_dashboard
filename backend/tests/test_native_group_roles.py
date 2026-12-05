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


def test_shared_name_is_recovered_before_the_first_group_binding_without_choosing_a_count():
    import asyncio,hashlib
    from app.models import Filing,ExtractedField,ExtractedFieldStatus,FormType,DocumentType
    from app.repositories import MemoryRepository
    from app.services.schedule_a_source_verification import verify_stored_schedule_a_source
    async def run():
        content,_,_=report();repo=MemoryRepository()
        parent=await repo.create_filing(Filing(file_name='original.pdf',content_type='application/pdf',file_size=len(content),s3_key='original',
            package_documents=[{'document_type':'SCHEDULE_A','file_name':'original.pdf','s3_key':'original','source_sha256':hashlib.sha256(content).hexdigest()}]))
        def field(key,value):
            return ExtractedField(filing_id=parent.id,normalized_field_name=key,source_field_name=key,mapped_rule_key=key,
                form_type=FormType.SCHEDULE_A,source_document_type=DocumentType.SCHEDULE_A,value=value,proposed_value='',
                status=ExtractedFieldStatus.LOW_CONFIDENCE,status_reason='Extraction requires review; automatic proposal withheld. Multiple source candidates disagree for this field.')
        fields=await repo.add_fields([field('schedule_a_part_i_1a_name_of_insurance_company','HEREBY CERTIFIES THAT THIS INFORMATION IS COMPLETE AND ACCURATE'),
            field('schedule_a_part_i_1e_persons_covered_end_of_policy_year','999')])
        count_before=fields[1].model_dump()
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):
            saved,after=await verify_stored_schedule_a_source(repo,parent,fields)
        assert len(saved.schedule_a_group_ids)==2
        assert after[0].value=='Standard Insurance Company' and after[0].status==ExtractedFieldStatus.MATCHED
        assert after[1].model_dump()==count_before
        assert any(a.event=='shared_insurer_source_role_recovered' for a in await repo.list_audit_logs(parent.id))
    asyncio.run(run())
