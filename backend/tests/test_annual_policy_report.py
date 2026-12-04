"""Whole-packet annual-report roles; no fuzzy recipient deduplication."""
import asyncio
import hashlib
from io import BytesIO
from unittest.mock import patch

import pytest
from pypdf import PdfReader,PdfWriter
from pypdf.generic import ArrayObject,DictionaryObject,NameObject,NumberObject,TextStringObject

from app.services.schedule_a_annual_report import corroborated_annual_report,_decode
from test_schedule_a_source_groups import pdf_bytes

COVER='''New York Life Group Benefit Solutions
Dear Valued Customer:
The enclosed report provides policy information for your annual report.
We certify that the report is accurate and complete.
'''
REPORT='''Annual Policy Information Report
Name of Insurance Carrier                     Policy or Benefit Type
Example Insurance Company                    BTL Fully Insured Basic Group
EIN                    12-3456789
NAIC Code                   12345
Contract/Policy Number                 POLICY-42
Contract/Policy Year From:             01/01/2025
Contract/Policy Year To:               12/31/2025
Total premiums paid to Insurance Company during the policy year: $1,000.00
Agent Name and Address of Each Recipient of Amount of Amount of Purpose for
Number Fees and/or Commissions Commissions Paid Fees Paid Which Paid
CGI-000001Example Benefits Inc.       $0.00      $25.00 General Agency Fees
100 MAIN STREET
ANYTOWN NY 10001
CGI-000002Other Brokerage LLC        $75.00     $0.00 Standard Commissions
200 OAK AVENUE
ANYTOWN NY 10002
$        $
If you have any questions regarding the information being provided on this Annual Policy Information Report,
please contact the client service center.
'''
CIGNA_COVER='''Cigna Supplemental Health Solutions
Dear Valued Customer:
The enclosed report provides information for your group insurance policy.
'''
CIGNA='''Annual Policy Information Report ("APIR")
Insurer: Example Insurance Company
EIN: 12-3456789
NAIC Code: 12345
Contract/Policy Number: POLICY-42
Contract/Policy Year From: 01/01/2025
Contract/Policy Year To: 12/31/2025
Approximate Number of persons covered: Please refer to your census reports.
Total premiums paid to Cigna during the policy year: $1,000.00
Name and Address of       Amount of      Amount       Purpose
Each Recipient of Fees   Commissions   of Fees Paid   for Which Paid
and/or Commissions           Paid
Example Benefits Inc.
100 MAIN STREET         $0.00    $25.00 Service Fees
Anytown, NY 10001
Other Brokerage LLC
200 OAK AVENUE         $75.00    $0.00 Standard Commissions
Anytown, NY 10002
Notes:
The report is certified as being complete and accurate.
'''


def source(cover=COVER,report=REPORT):
    from app.services.extractor import extract_pdf_layout_text_pages
    content=pdf_bytes([cover,report])
    return content,extract_pdf_layout_text_pages(content)


@pytest.mark.parametrize('cigna',[False,True])
def test_complete_packet_assigns_every_physical_payment_once_and_separates_benefit(cigna):
    content,pages=source(CIGNA_COVER,CIGNA) if cigna else source()
    answer=corroborated_annual_report(content,pages)
    assert answer is not None
    metadata,rows,coverage,proof=answer
    assert metadata=={'name':'Example Insurance Company','ein':'12-3456789','naic':'12345','contract':'POLICY-42','dates':['01/01/2025','12/31/2025']}
    assert [(r.name,r.commission_total,r.fee_total) for r in rows]==[
        ('Example Benefits Inc.','0.00','25.00'),('Other Brokerage LLC','75.00','0.00')]
    assert len({c.component_id for r in rows for c in r.payment_components})==4
    from app.services.schedule_a_closed_source import proof_matches
    assert proof_matches(proof,rows,coverage,hashlib.sha256(content).hexdigest())
    assert not proof_matches(proof,rows,coverage,'0'*64)


@pytest.mark.parametrize('defect',['extra_money','bare_money','integer_payment','cover_money','cover_bare_money','repeated_recipient','repeated_agent','missing_address','unknown_purpose','missing_fee','footer_money','missing_role','duplicate_role','inverted_period','invalid_period','truncated','extra_page','disagreeing_native','unreadable_coverage','hash_mismatch','annotation'])
def test_partial_disagreeing_or_unassigned_packet_is_not_attested(defect):
    cover,report=COVER,REPORT
    if defect=='extra_money':report+='\nUnassigned bonus $4.00'
    if defect=='bare_money':report+='\nUnassigned bonus 4.00'
    if defect=='integer_payment':report+='\nAdditional bonus 4'
    if defect=='cover_money':cover+='\nOther compensation $4.00'
    if defect=='cover_bare_money':cover+='\nOther compensation 4.00'
    if defect=='repeated_recipient':report=report.replace('Other Brokerage LLC','Example Benefits Inc.')
    if defect=='repeated_agent':report=report.replace('CGI-000002','CGI-000001')
    if defect=='missing_address':report=report.replace('ANYTOWN NY 10002','')
    if defect=='unknown_purpose':report=report.replace('General Agency Fees','Unclassified')
    if defect=='missing_fee':report=report.replace('$25.00','')
    if defect=='footer_money':report+='\nAdditional payment $10.00'
    if defect=='missing_role':report=report.replace('EIN                    12-3456789','')
    if defect=='duplicate_role':report+='\nEIN 98-7654321'
    if defect=='inverted_period':report=report.replace('12/31/2025','12/31/2024')
    if defect=='invalid_period':report=report.replace('12/31/2025','09/31/2025')
    if defect=='truncated':report=report.split('If you have any questions')[0]
    content,pages=source(cover,report)
    coverage=None
    if defect=='extra_page':content=pdf_bytes([cover,report,'Another source section']);pages.append((3,'Another source section'))
    if defect in {'unreadable_coverage','hash_mismatch'}:
        from app.services.extractor import _broker_page_coverage
        coverage={'source_sha256':hashlib.sha256(content).hexdigest(),'page_count':2,'pages':_broker_page_coverage(pages)}
        if defect=='unreadable_coverage':coverage['pages'][0]['readable']=False
        else:coverage['source_sha256']='0'*64
    if defect=='annotation':
        writer=PdfWriter();writer.append(PdfReader(BytesIO(content)))
        writer.pages[0][NameObject('/Annots')]=ArrayObject([DictionaryObject({NameObject('/Type'):NameObject('/Annot'),NameObject('/Subtype'):NameObject('/Text'),NameObject('/Rect'):ArrayObject([NumberObject(1)]*4),NameObject('/Contents'):TextStringObject('More money')})])
        out=BytesIO();writer.write(out);content=out.getvalue()
    if defect=='disagreeing_native':
        with patch('pypdfium2.PdfTextPage.get_text_bounded',return_value='different'):
            assert corroborated_annual_report(content,pages,coverage) is None
    else:assert corroborated_annual_report(content,pages,coverage) is None


def test_complete_report_is_used_by_global_closed_roster_dispatch():
    from app.services.schedule_a_closed_source import closed_native_roster
    from app.services.extractor import _broker_page_coverage
    content,pages=source();coverage={'source_sha256':hashlib.sha256(content).hexdigest(),'page_count':2,'pages':_broker_page_coverage(pages)}
    rows,proof=closed_native_roster(content,pages,coverage)
    assert proof is not None and len(rows)==2


def test_wrong_machine_matched_identity_is_repaired_but_human_choice_is_not():
    from app.models import ExtractedFieldStatus
    from app.services.schedule_a_benefit_identity import benefit_identity_updates
    from test_benefit_identity import field
    content,pages=source()
    f=field();f.value='Example Insurance Company BTL Fully Insured Basic Group';f.proposed_value=f.value;f.status=ExtractedFieldStatus.MATCHED;f.status_reason='Matched automatically'
    updates=benefit_identity_updates(content,pages,[f])
    assert len(updates)==1 and updates[0][1].value=='Example Insurance Company'
    assert not benefit_identity_updates(content,pages,[updates[0][1]])
    f.status=ExtractedFieldStatus.EDITED
    assert not benefit_identity_updates(content,pages,[f])


def test_bare_confidence_carrier_error_can_be_replaced_by_complete_role_proof():
    from app.services.schedule_a_benefit_identity import benefit_identity_updates
    from test_benefit_identity import field
    content,pages=source();f=field();f.status_reason='Confidence 50% is below the 80% review threshold.'
    f.value='Example Insurance Company BTL Fully Insured Basic Group';f.proposed_value=f.value
    assert benefit_identity_updates(content,pages,[f])[0][1].value=='Example Insurance Company'


def test_a_premium_is_not_a_headcount_when_both_source_reads_direct_to_a_census():
    from app.models import ExtractedFieldStatus
    from app.services.schedule_a_annual_report import annual_population_updates
    from test_benefit_identity import field
    report=CIGNA.replace('Approximate Number of persons covered: Please refer to your census reports.',
        'Approximate Number of persons covered at the     Please refer to your census reports or billing\nend of the policy year:                  statement for this information.')
    content,pages=source(CIGNA_COVER,report)
    f=field();f.mapped_rule_key='schedule_a_part_i_1e_persons_covered_end_of_policy_year';f.mapped_label='1e. Persons Covered (End of Policy Year)';f.value=f.proposed_value='1000';f.status=ExtractedFieldStatus.MATCHED
    updates=annual_population_updates(content,pages,[f])
    assert len(updates)==1 and updates[0][1].value=='0'
    assert 'configured default' in updates[0][1].source_text and 'printed' in updates[0][1].source_text
    assert not annual_population_updates(content,pages,[updates[0][1]])
    f.status=ExtractedFieldStatus.EDITED
    assert not annual_population_updates(content,pages,[f])


def test_unknown_payment_image_cannot_hide_beside_an_otherwise_complete_report():
    from pypdf.generic import DecodedStreamObject
    content,pages=source();writer=PdfWriter();writer.append(PdfReader(BytesIO(content)))
    picture=DecodedStreamObject();picture.set_data(bytes([255,0,0])*100)
    picture.update({NameObject('/Type'):NameObject('/XObject'),NameObject('/Subtype'):NameObject('/Image'),NameObject('/Width'):NumberObject(10),NameObject('/Height'):NumberObject(10),NameObject('/ColorSpace'):NameObject('/DeviceRGB'),NameObject('/BitsPerComponent'):NumberObject(8)})
    page=writer.pages[1];page['/Resources'][NameObject('/XObject')]=DictionaryObject({NameObject('/HiddenPayment'):writer._add_object(picture)})
    stream=DecodedStreamObject();stream.set_data(page.get_contents().get_data()+b'\nq 30 0 0 30 300 200 cm /HiddenPayment Do Q')
    page[NameObject('/Contents')]=writer._add_object(stream)
    output=BytesIO();writer.write(output)
    assert corroborated_annual_report(output.getvalue(),pages) is None


def test_fresh_population_recovery_preserves_manual_value_and_unknown_validation():
    from app.models import NormalizedExtractionField,NormalizedExtractionResult,ExtractionValidationResult
    from app.services.schedule_a_annual_report import reconcile_annual_population
    report=CIGNA.replace('Approximate Number of persons covered: Please refer to your census reports.',
        'Approximate Number of persons covered at the     Please refer to your census reports or billing\nend of the policy year:                  statement for this information.')
    content,pages=source(CIGNA_COVER,report)
    field=NormalizedExtractionField(field_name='1e. Persons Covered (End of Policy Year)',value='1000',decision='EDITED')
    result=NormalizedExtractionResult(provider='provider',fields=[field]);before=result.model_dump(mode='json')
    reconcile_annual_population(result,content,pages)
    assert result.model_dump(mode='json')==before
    field.decision='AUTOMATIC';field.validation_results=[ExtractionValidationResult(validator='unknown_review',status='ERROR',reason='Unrelated hold')]
    reconcile_annual_population(result,content,pages)
    assert result.fields[0].value=='0' and result.fields[0].validation_results[0].validator=='unknown_review'
    assert result.raw['annual_population_role_recovery']['previous_fields'][0]['value']=='1000'
    before=result.model_dump(mode='json')
    reconcile_annual_population(result,content,pages)
    assert result.model_dump(mode='json')==before


def test_stored_packet_replaces_duplicate_payments_without_touching_choices_receipts_or_q11():
    from app.models import Filing,ScheduleABrokerRow,FTWilliamsReview,ExtractedField,ExtractedFieldStatus,FormType
    from app.repositories import MemoryRepository
    from app.services.schedule_a_source_verification import verify_stored_schedule_a_source
    from test_benefit_identity import field
    async def run():
        content,pages=source();repo=MemoryRepository()
        original=[ScheduleABrokerRow(name=name,commission_total=commission,fee_total=fees) for name,commission,fees in [('Example Benefits Inc.','0','25'),('Other Brokerage LLC','75','0')]]
        filing=await repo.create_filing(Filing(file_name='annual.pdf',content_type='application/pdf',file_size=len(content),s3_key='original',package_documents=[{'document_type':'SCHEDULE_A','file_name':'annual.pdf','s3_key':'original','source_sha256':hashlib.sha256(content).hexdigest()}],schedule_a_broker_rows=original+[r.model_copy(deep=True) for r in original]))
        carrier=field();carrier.filing_id=filing.id;carrier.status_reason='Confidence 50% is below the 80% review threshold.'
        carrier.value=carrier.proposed_value='Example Insurance Company BTL Fully Insured Basic Group'
        protected=ExtractedField(filing_id=filing.id,source_field_name='3c. Amount of Fees',normalized_field_name='fees',mapped_label='3c. Amount of Fees',mapped_rule_key='schedule_a_part_i_3c_amount_of_fees',value='25',proposed_value='25',status=ExtractedFieldStatus.EDITED,form_type=FormType.SCHEDULE_A)
        q11=ExtractedField(filing_id=filing.id,source_field_name='11. Missing information',normalized_field_name='question11',value='No',form_type=FormType.SCHEDULE_A)
        fields=await repo.add_fields([carrier,protected,q11]);before=[f.model_dump(mode='json') for f in fields[1:]]
        review=await repo.upsert_ftwilliams_review(FTWilliamsReview(filing_id=filing.id,update_attempted_count=1,update_confirmed_count=1));receipt=review.model_dump(mode='json')
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):saved,after=await verify_stored_schedule_a_source(repo,filing,fields)
        assert len(saved.schedule_a_broker_rows)==2 and saved.schedule_a_broker_roster.mode=='REPLACE'
        assert after[0].value=='Example Insurance Company' and after[0].status==ExtractedFieldStatus.MATCHED
        assert [f.model_dump(mode='json') for f in after[1:]]==before
        assert saved.package_documents==filing.package_documents
        assert (await repo.get_ftwilliams_review(filing.id)).model_dump(mode='json')==receipt
    asyncio.run(run())
