from app.services.contract_packet_source import contract_packets


def vision_packet():
    return '''Vision Insurance Information For Form 5500
Information Compiled By: Administrator on behalf of the Example Insurance Company
Report Start Date    Report End Date
3/1/25              2/28/26
Payments Received by carrier from plan or plan sponsor:
Name of Plan  Contract or ID #  Enrollment Group  subscribers  subscribers and dependents  EIN  NAIC  Amount
EMPLOYER  10011001  EMPLOYER  10  20  111111111  13573  $100.00
EMPLOYER COBRA  10021001  COBRA  1  2  111111111  13573  $10.00
Total: $110.00
Commissions or fees paid by carrier to agents, brokers or other persons:
Payee Name  Contract or ID #  Address Line 1  City  State  Zip Code  Amount
Example Broker  10011001  10 MAIN ST  NEW YORK  NY  10001  $5.00
Example Broker  10021001  10 MAIN ST  NEW YORK  NY  10001  $1.00
Total: $6.00'''


def test_contract_table_keeps_each_policy_population_premium_and_payment():
    groups=contract_packets([(1,vision_packet())])
    assert len(groups)==2
    assert [(g.contract,g.persons,g.premium) for g in groups]==[('10011001','20','100.00'),('10021001','2','10.00')]
    assert [g.brokers[0].fee_total for g in groups]==['5.00','1.00']
    assert groups[0].begin=='03/01/2025' and groups[0].end=='02/28/2026'


def test_an_unowned_payment_or_duplicate_policy_row_cannot_be_silently_allocated():
    assert not contract_packets([(1,vision_packet().replace('Example Broker  10021001','Example Broker  90091001'))])
    assert not contract_packets([(1,vision_packet().replace('10021001','10011001'))])


def test_premium_statement_does_not_assign_all_policy_payments_to_one_contract():
    pages=[(1,'''Annual Statement of Premiums and Producer Compensation
Plan/Policy Year - 01/01/2025 to 12/31/2025
Name of Insurance Carrier  EIN  NAIC Code  Policy Number
EXAMPLE LIFE INSURANCE COMPANY  11-1111111  13573  123456T
654321D
Premium was applied as follows during the Plan/Policy Year -
Policy Number  Type of Benefit  Premium Applied  Approximate # of Lives Covered
123456T  PFL-STAT  $100.00  10
123456T  WD-STAT  $20.00  5
654321D  PFL-STAT  $80.00  8
Total  $200.00'''),(2,'''Insurer paid the following compensation during the Plan/Policy Year -
                    Org     Policy       Commissions                (1)Bonus       (2)Additional
Producer and Address Code    Number       Paid       Fees Paid       Paid           Compensation Paid
EXAMPLE BROKER      3       123456-LNJ      $0.00      $0.00          $6.00          $0.00
INC
PO BOX 10                  654321-LNY      $0.00      $0.00          $2.00          $0.00
CITY, NY 10001
Total  $0.00  $0.00  $8.00  $0.00''')]
    groups=contract_packets(pages)
    assert [(g.contract,g.premium) for g in groups]==[('123456T','120.00'),('654321D','80.00')]
    assert groups[0].persons is None, 'Different benefit populations cannot be silently added'
    assert [g.brokers[0].fee_total for g in groups]==['6.00','2.00']


def test_same_page_contract_views_keep_the_selection_on_refresh_and_preserve_parent():
    import asyncio, hashlib
    from unittest.mock import patch
    from app.models import Filing, FormType
    from app.repositories import MemoryRepository
    from app.services.schedule_a_group_workflow import create_schedule_a_groups
    from app.services.schedule_a_source_verification import verify_stored_schedule_a_source
    from test_schedule_a_source_groups import pdf_bytes
    async def run():
        content=pdf_bytes([vision_packet()]);repo=MemoryRepository()
        parent=await repo.create_filing(Filing(file_name='table.pdf',content_type='application/pdf',file_size=len(content),
            s3_key='original',package_documents=[dict(document_type='SCHEDULE_A',file_name='table.pdf',s3_key='original',
                source_sha256=hashlib.sha256(content).hexdigest(),filing_year='2025')]))
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):
            children=await create_schedule_a_groups(repo,parent.id)
        assert len(children)==2
        assert len({child.s3_key for child in children})==1, 'Physical source pages remain intact'
        for child,contract,persons,premium,fee in zip(children,['10011001','10021001'],['20','2'],['100.00','10.00'],['5.00','1.00']):
            fields=await repo.list_fields(child.id)
            selected={f.mapped_rule_key:f for f in fields if f.form_type==FormType.SCHEDULE_A}
            assert selected['schedule_a_part_i_1d_contract_policy_number'].value==contract
            assert selected['schedule_a_part_i_1e_persons_covered_end_of_policy_year'].value==persons
            assert selected['schedule_a_part_iii_10a_total_premiums_or_subscription_charges_paid_to_carrier'].value==premium
            assert child.schedule_a_broker_rows[0].fee_total==fee
            before=[f.model_dump() for f in fields]
            _,after=await verify_stored_schedule_a_source(repo,child,fields)
            assert before==[f.model_dump() for f in after]
        assert (await repo.get_filing(parent.id)).package_documents==parent.package_documents
    asyncio.run(run())
