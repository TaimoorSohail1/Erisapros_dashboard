import asyncio
from datetime import datetime
import hashlib
from unittest.mock import patch
import pytest

from app.models import Filing, FTWilliamsReview, FTWilliamsUpdateReceipt
from app.repositories import MemoryRepository
from app.services.schedule_a_group_workflow import create_schedule_a_groups, verified_form_only_outcome
from app.services.schedule_a_source_groups import corroborated_partition
from test_schedule_a_source_groups import pdf_bytes


def statement(contract, carrier='Example Life Company', ein='11-1111111', benefit='TERM LIFE', persons='20'):
    return f'''SUPPORT FOR FORM 5500, SCHEDULE A, INSURANCE INFORMATION
INFORMATION FOR COMPLETION OF PART I
EXAMPLE EMPLOYER
Name of Carrier: {carrier} - NAIC Code 13573
EIN Number: {ein}
Group Identification Number: GROUP-10 Data for Period: 06-01-2025 to 06-01-2026
Legacy Group ID: {contract}
Type of Contract: NON-RETENTION
Benefits Provided  Persons Covered
{benefit}  {persons}
Name of Each Recipient  Amount of Commission Paid  Amount of Fees Paid
Example Broker  10  0
INFORMATION FOR COMPLETION OF PART III
10. Non-experience Rated Contracts:
Premiums . . . . . . . . . . . . . . . . . . 100
'''


def test_each_completed_statement_keeps_its_own_carrier_and_legacy_contract():
    pages=[(1,statement('LIFE-10')),(2,statement('LTD-10','Other Insurance Company','22-2222222','LONG TERM DISABILITY','5'))]
    groups=corroborated_partition(pages,pages)
    assert [g.contract_number for g in groups]==['LIFE-10','LTD-10']
    assert [g.benefit for g in groups]==['TERM LIFE','LONG TERM DISABILITY']


def receipt_review(**changes):
    review=FTWilliamsReview(filing_id='parent',status='UPDATE_SENT',update_attempted_count=1,
        update_verification_success=True,update_receipt=FTWilliamsUpdateReceipt(
            receipt_id='verified-parent',action='FORM_5500_UPDATED',verified_at=datetime.utcnow(),year='2025'))
    return review.model_copy(deep=True,update=changes)


@pytest.mark.parametrize('changes',[
    {'active_failure':True},{'update_verification_success':False},{'status':'UPDATE_UNKNOWN'},
    {'update_xml_schedule_a':'<DOLScheduleAData />'},{'update_verification_mismatches':[{'tag':'AnyTag'}]},
])
def test_unknown_or_schedule_a_outcomes_still_block_grouping(changes):
    assert not verified_form_only_outcome(receipt_review(**changes))


def test_verified_shared_form_receipt_is_preserved_while_source_statements_are_separated():
    async def run():
        repo=MemoryRepository();content=pdf_bytes([statement('LIFE-10'),statement('LTD-10',benefit='LONG TERM DISABILITY',persons='5')])
        parent=await repo.create_filing(Filing(file_name='packet.pdf',content_type='application/pdf',file_size=len(content),s3_key='original',
            package_documents=[dict(document_type='SCHEDULE_A',file_name='packet.pdf',s3_key='original',
                source_sha256=hashlib.sha256(content).hexdigest(),filing_year='2025')]))
        review=receipt_review().model_copy(update={'filing_id':parent.id})
        await repo.upsert_ftwilliams_review(review)
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):
            children=await create_schedule_a_groups(repo,parent.id)
        assert len(children)==2
        for child,contract,persons in zip(children,['LIFE-10','LTD-10'],['20','5']):
            fields={field.mapped_rule_key:field for field in await repo.list_fields(child.id)}
            assert fields['schedule_a_part_i_1d_contract_policy_number'].value==contract
            assert fields['schedule_a_part_i_1e_persons_covered_end_of_policy_year'].value==persons
        assert (await repo.get_ftwilliams_review(parent.id)).update_receipt==review.update_receipt
    asyncio.run(run())
