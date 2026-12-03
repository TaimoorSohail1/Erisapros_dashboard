"""Original Word source verification must close the roster, not bypass it."""
import asyncio
import hashlib
from datetime import datetime
from io import BytesIO
from unittest.mock import patch
import zipfile
from xml.sax.saxutils import escape

import pytest

from app.models import (
    ExtractedField, ExtractedFieldStatus, ExtractionValidationResult, Filing,
    FormType, ScheduleABrokerRosterReview, ScheduleABrokerRow,
    FTWilliamsReview, FTWilliamsUpdateReceipt,
)
from app.repositories import MemoryRepository
from app.services.schedule_a_word_source import closed_word_roster
from app.services.schedule_a_source_verification import verify_stored_schedule_a_source


W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'


def source(*, commission='100.00', fee='0.00', total='100.00', extra='', special=''):
    lines = [
        'May 29, 2026',
        'If received, a 5500 Addendum Report itemizes bonus compensation separately.',
        'Statement furnished pursuant to 29 CFR 2520.103-5(c).',
        'Schedule A (Form 5500) Parts I and III',
        'Part I Information Concerning Insurance Contract Coverage, Fee, and Commissions',
        '1. Coverage',
        '(a) Name of Insurance carrier: Example Insurance Company',
        '(b) EIN: 12-3456789 (c) NAIC code: 12345 (d) Contract or identification number: POLICY-42',
        '(e) Approximate number of persons covered at the end of policy or contract year: * 620',
        '* If the policy holder determines that they have a more accurate count, they should use their figure.',
        'Policy or Contract year (f) From: 03/01/2025 (g) To: 2/28/2026',
        '2. Insurance fees and commissions paid to agents, brokers, and other persons',
        f'Totals: Total amount of commissions paid: ${total}',
        'Total fees paid/amount: $0.00',
        '(a) Name and address of the agents, brokers or other persons to whom commissions or fees were paid:',
        'Example Brokerage LLC', '1 Main Street', 'BOSTON MA 02110',
        f'(b) Amount of commissions paid: ${commission}',
        f'(c) Fees paid / Amount: {"$" + fee if fee else ""}',
        '(d) Fees paid / Purpose: N/A', '(e) Organizational Code: 03',
        'Part III Welfare Benefit Contract Information',
        '7. Benefit and contract type', '(a) Health',
        '9. Non experience-rated contracts',
        '(a) Total premiums or subscription charges paid to carrier: $1000.00',
        'Total Fees paid to carrier: $0.0',
        '(b) Additional costs incurred by carrier, service, or other',
        'Organization not reported in Part 1, item 2 above: $0.00',
        'Specify Nature of cost: None',
    ]
    xml = '<w:document xmlns:w="'+W+'"><w:body>'
    xml += ''.join('<w:p><w:r><w:t xml:space="preserve">'+escape(line)+'</w:t></w:r></w:p>' for line in lines)
    xml += special + ('<w:p><w:r><w:t>'+escape(extra)+'</w:t></w:r></w:p>' if extra else '')
    xml += '</w:body></w:document>'
    out=BytesIO()
    with zipfile.ZipFile(out,'w') as archive:
        archive.writestr('word/document.xml',xml)
    return out.getvalue()


def test_one_closed_word_recipient_has_explicit_category_totals_and_complete_source_proof():
    answer=closed_word_roster(source())
    assert answer is not None
    assert answer.contract=='POLICY-42' and answer.persons=='620'
    assert answer.beginning=='03/01/2025' and answer.ending=='02/28/2026'
    row,=answer.rows
    assert row.name=='Example Brokerage LLC'
    assert float(row.commission_total)==100 and float(row.fee_total)==0
    assert row.organization_code=='3' and not row.organization_code_defaulted
    assert answer.proof.source_sha256==hashlib.sha256(source()).hexdigest()


@pytest.mark.parametrize('kwargs',[
    {'total':'101.00'}, {'fee':''}, {'fee':'1.00'},
    {'extra':'Bonus Amount: $50.00'}, {'extra':'Unassigned amount 50.00'},
    {'extra':'Bonus Amount: $50'}, {'extra':'Unassigned amount 50.001'},
    {'extra':'Part I Information Concerning Insurance Contract Coverage, Fee, and Commissions'},
    {'special':'<w:p><w:r><w:drawing/></w:r></w:p>'},
    {'special':'<w:p><w:r><w:instrText>INCLUDETEXT other.docx</w:instrText></w:r></w:p>'},
    {'special':'<w:del><w:r><w:delText>Unresolved edit</w:delText></w:r></w:del>'},
])
def test_incomplete_money_addenda_competing_policies_or_unreadable_content_cannot_certify(kwargs):
    assert closed_word_roster(source(**kwargs)) is None


def test_word_parser_does_not_read_a_blank_fee_as_zero():
    assert closed_word_roster(source(fee='')) is None


@pytest.mark.parametrize('protection', ['proposal', 'client_approved', 'marked_missing'])
def test_word_roles_preserve_uncommitted_proposals_client_approval_and_intentionally_missing_values(protection):
    from app.services.schedule_a_word_source import _field_updates
    field=ExtractedField(filing_id='filing',source_field_name='Persons',normalized_field_name='persons',
        mapped_rule_key='schedule_a_part_i_1e_persons_covered_end_of_policy_year',value='600',
        form_type=FormType.SCHEDULE_A)
    if protection=='proposal':
        field.proposed_value='610'
    elif protection=='client_approved':
        field.validation_results=[ExtractionValidationResult(validator='client_population',status='PASS',reason='Client-approved replacement population.')]
    else:
        field.status_reason='User marked missing'
    assert not _field_updates([field],closed_word_roster(source()))


def test_stored_word_route_recovers_brokers_without_overwriting_human_fields_or_receipts():
    async def run():
        content=source();repo=MemoryRepository()
        document={'document_type':'SCHEDULE_A','file_name':'carrier.docx','s3_key':'original',
                  'source_sha256':hashlib.sha256(content).hexdigest()}
        filing=await repo.create_filing(Filing(file_name='carrier.docx',content_type='application/octet-stream',
            file_size=len(content),s3_key='original',package_documents=[document],
            schedule_a_broker_rows=[ScheduleABrokerRow(name='May',commission_total='29',fee_total='2026')]))
        fields=await repo.add_fields([
            ExtractedField(filing_id=filing.id,source_field_name='Contract',normalized_field_name='contract',
                mapped_rule_key='schedule_a_part_i_1d_contract_policy_number',value='POLICY-42',form_type=FormType.SCHEDULE_A),
            ExtractedField(filing_id=filing.id,source_field_name='Persons',normalized_field_name='persons',
                mapped_rule_key='schedule_a_part_i_1e_persons_covered_end_of_policy_year',value='620',
                form_type=FormType.SCHEDULE_A,validation_results=[ExtractionValidationResult(
                    validator='persons_covered_semantics',status='ERROR',reason='No subscriber evidence.')]),
            ExtractedField(filing_id=filing.id,source_field_name='Manual field',normalized_field_name='manual',
                value='Human correction',status=ExtractedFieldStatus.EDITED,form_type=FormType.SCHEDULE_A),
        ])
        protected=fields[2].model_dump(mode='json')
        review=await repo.upsert_ftwilliams_review(FTWilliamsReview(filing_id=filing.id,
            update_confirmed_count=4,update_attempted_count=4,
            update_receipt=FTWilliamsUpdateReceipt(receipt_id='existing-receipt',
                action='SCHEDULE_A_UPDATED',verified_at=datetime(2026,11,30))))
        protected_review=review.model_dump(mode='json')
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):
            saved,after=await verify_stored_schedule_a_source(repo,filing,fields)
        assert [r.name for r in saved.schedule_a_broker_rows]==['Example Brokerage LLC']
        assert saved.schedule_a_broker_roster.mode=='REPLACE'
        assert not saved.schedule_a_broker_roster.reviewer_confirmation
        assert saved.package_documents==filing.package_documents
        assert after[2].model_dump(mode='json')==protected
        assert not any(v.status=='ERROR' for v in after[1].validation_results)
        assert after[1].value=='620'
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):
            saved,again=await verify_stored_schedule_a_source(repo,saved,after)
        assert sum(v.validator=='word_source_role' for v in again[1].validation_results)==1
        assert again[2].model_dump(mode='json')==protected
        assert (await repo.get_ftwilliams_review(filing.id)).model_dump(mode='json')==protected_review
    asyncio.run(run())


def test_word_source_hash_and_contract_must_match_and_confirmed_brokers_remain_protected():
    async def run():
        for sha,contract,confirmed in [('0'*64,'POLICY-42',False),
                                       (hashlib.sha256(source()).hexdigest(),'OTHER-POLICY',False),
                                       (hashlib.sha256(source()).hexdigest(),'POLICY-42',True)]:
            repo=MemoryRepository();content=source()
            filing=await repo.create_filing(Filing(file_name='carrier.docx',content_type='application/octet-stream',
                file_size=len(content),s3_key='original',package_documents=[{'document_type':'SCHEDULE_A',
                    'file_name':'carrier.docx','s3_key':'original','source_sha256':sha}],
                schedule_a_broker_rows=[ScheduleABrokerRow(name='Reviewer Broker LLC',commission_total='50',fee_total='0')],
                schedule_a_broker_roster=ScheduleABrokerRosterReview(reviewer_confirmation={'reviewer':'test'} if confirmed else None)))
            fields=await repo.add_fields([ExtractedField(filing_id=filing.id,source_field_name='Contract',normalized_field_name='contract',
                mapped_rule_key='schedule_a_part_i_1d_contract_policy_number',value=contract,form_type=FormType.SCHEDULE_A)])
            before=[r.model_dump(mode='json') for r in filing.schedule_a_broker_rows]
            with patch('app.services.storage.StorageService.load_pdf',return_value=content):
                saved,_=await verify_stored_schedule_a_source(repo,filing,fields)
            assert [r.model_dump(mode='json') for r in saved.schedule_a_broker_rows]==before
    asyncio.run(run())
