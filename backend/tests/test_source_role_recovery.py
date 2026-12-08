import asyncio,hashlib
from io import BytesIO
from unittest.mock import patch
from openpyxl import Workbook
from app.models import Filing,ExtractedField,FormType,ExtractedFieldStatus
from app.repositories import MemoryRepository
from app.services.source_role_recovery import observations_from_pages,workbook_observations,recover_stored_source_roles

PREFIX='schedule_a_part_i_'


def test_repeated_primary_coverage_grid_uses_values_not_column_captions():
    page='''PART I Information Concerning Insurance Contract Coverage
1. Coverage Information (a) Name of insurance carrier: Example Life Company
(b) EIN (c) NAIC Code (d) Contract or identification number Policy or contract year
11-1111111 13573 GROUP-42 100 Persons 1/1/2025 - 12/31/2025
2. Insurance fees and commissions information.'''
    values=observations_from_pages([(1,page),(2,page)])
    assert values[PREFIX+'1d_contract_policy_number']['value']=='GROUP-42'
    assert values[PREFIX+'1b_insurance_carrier_ein']['value']=='11-1111111'
    assert observations_from_pages([(1,page),(2,page.replace('GROUP-42','GROUP-43'))]).get(PREFIX+'1d_contract_policy_number') is None


def test_labelled_identifiers_and_carrier_stop_at_their_own_role():
    values=observations_from_pages([(1,'''Schedule A Insurance Information
Insurance Carrier: Example Vision Company
Insurance Carrier NAIC Code: 13573
Insurance Carrier FEIN: 111111111
Group ID: GROUP-42
Policy or Contract Year: 01/01/2025 - 12/31/2025''')])
    assert values[PREFIX+'1a_name_of_insurance_company']['value']=='Example Vision Company'
    assert values[PREFIX+'1b_insurance_carrier_ein']['value']=='11-1111111'
    assert values[PREFIX+'1d_contract_policy_number']['value']=='GROUP-42'
    assert observations_from_pages([(1,'Schedule A\nGroup #: 7H03  EXAMPLE EMPLOYER')])[PREFIX+'1d_contract_policy_number']['value']=='7H03'
    columns=observations_from_pages([(1,'EMPLOYER ADDRESS    Insurance Carrier: Example Vision Company\nEMPLOYER NAME   Group ID: GROUP-42')])
    assert columns[PREFIX+'1a_name_of_insurance_company']['value']=='Example Vision Company'
    assert columns[PREFIX+'1d_contract_policy_number']['value']=='GROUP-42'


def workbook():
    book=Workbook();old=book.active;old.title='2017-18'
    old.append(['Schedule A Information (May 1, 2017 to April 30, 2018)']);old.append(['Old Example Life']);old.append(['Period Total:',100])
    current=book.create_sheet('2025');current.append(['Schedule A Information (January 1, 2025 to December 31, 2025)']);current.append(['Current Example Life'])
    current.append(['EIN:', '11-1111111']);current.append(['Contract #:', 'N/A']);current.append(['Period Total:',200.009999999])
    current.append(['Employee Count at the end of this period:',42])
    current.append(['Other Retention Charges',-958346.5700000003])
    out=BytesIO();book.save(out);return out.getvalue()


def test_workbook_selects_the_requested_year_and_uses_numeric_cells():
    values,pages=workbook_observations(workbook(),'2025')
    assert pages==[2]
    assert values[PREFIX+'1f_policy_year_beginning_date']['value']=='01/01/2025'
    assert values[PREFIX+'1a_name_of_insurance_company']['value']=='Current Example Life'
    assert PREFIX+'1d_contract_policy_number' not in values
    assert values['schedule_a_part_iii_9c_1_g_other_retention_charges']['value']=='-958346.57'
    assert values[PREFIX+'1e_persons_covered_end_of_policy_year']['value']=='42'
    from app.services.field_rules import DEFAULT_FIELD_RULES
    assert set(values) <= {rule.key for rule in DEFAULT_FIELD_RULES}
    assert values['schedule_a_part_iii_10a_total_premiums_or_subscription_charges_paid_to_carrier']['value']=='200.01'
    assert 'schedule_a_part_iii_9a_premiums_1_amount_received' not in values


def test_real_recovery_saves_source_bound_values_and_preserves_manual_choices():
    async def run():
        content=workbook();repo=MemoryRepository()
        document=dict(document_type='SCHEDULE_A',file_name='source.xlsx',s3_key='stored',source_sha256=hashlib.sha256(content).hexdigest(),filing_year='2025')
        f=await repo.create_filing(Filing(file_name='source.xlsx',content_type='application/octet-stream',file_size=len(content),s3_key='stored',package_documents=[document]))
        def field(key,value,**kw):return ExtractedField(filing_id=f.id,source_field_name=key,normalized_field_name=key,mapped_rule_key=key,
            form_type=FormType.SCHEDULE_A,source_document_type='SCHEDULE_A',value=value,proposed_value=value,page=1,**kw)
        ff=await repo.add_fields([field(PREFIX+'1f_policy_year_beginning_date','05/01/2017'),
            field(PREFIX+'1a_name_of_insurance_company','Reviewer company',status=ExtractedFieldStatus.EDITED),
            field(PREFIX+'1c_naic_code','95281'),
            field('schedule_a_part_iii_9a_premiums_1_amount_received','100').model_copy(update={'page':None}),
            field('schedule_a_part_iii_10a_total_premiums_or_subscription_charges_paid_to_carrier','').model_copy(update={'page':None})])
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):
            saved,after=await recover_stored_source_roles(repo,f,ff)
        assert after[0].value=='01/01/2025' and after[1].value=='Reviewer company'
        assert after[2].value=='' and after[2].status==ExtractedFieldStatus.MISSING
        assert after[3].value==''
        assert after[4].value=='200.01'
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):
            _,again=await recover_stored_source_roles(repo,saved,after)
        assert [x.model_dump() for x in again]==[x.model_dump() for x in after]
    asyncio.run(run())


def test_a_year_tab_name_alone_cannot_promote_an_old_reporting_period():
    from openpyxl import load_workbook
    book=load_workbook(BytesIO(workbook()))
    book['2025']['A1']='Schedule A Information (January 1, 2017 to December 31, 2017)'
    content=BytesIO();book.save(content)
    assert workbook_observations(content.getvalue(),'2025')==({},[])


def test_selected_workbook_year_clears_other_old_sheet_financial_fields_only():
    async def run():
        content=workbook();repo=MemoryRepository()
        document=dict(document_type='SCHEDULE_A',file_name='years.xlsx',s3_key='stored',
            source_sha256=hashlib.sha256(content).hexdigest(),filing_year='2025')
        filing=await repo.create_filing(Filing(file_name='years.xlsx',content_type='application/octet-stream',
            file_size=len(content),s3_key='stored',package_documents=[document]))
        def field(key,value,page=1,**kw):
            return ExtractedField(filing_id=filing.id,source_field_name=key,normalized_field_name=key,
                mapped_rule_key=key,form_type=FormType.SCHEDULE_A,source_document_type='SCHEDULE_A',
                value=value,proposed_value=value,page=page,**kw)
        fields=await repo.add_fields([
            field(PREFIX+'1f_policy_year_beginning_date','05/01/2017'),
            field('schedule_a_part_iii_9c_1_h_total_retention','2759.88',source_text='2017-18 Period Total: 2759.88'),
            field('schedule_a_part_iii_9b_1_claims_paid','17.50'),
            field('schedule_a_part_iii_9c_1_d_other_expenses','30.00',page=2),
            field('schedule_a_part_iii_9b_4_claims_charged','21.00',status=ExtractedFieldStatus.EDITED),
        ])
        with patch('app.services.storage.StorageService.load_pdf',return_value=content):
            _,after=await recover_stored_source_roles(repo,filing,fields)
        assert after[0].value=='01/01/2025'
        for old in after[1:3]:
            assert old.value==old.proposed_value==''
            assert old.status==ExtractedFieldStatus.MISSING
            assert old.page==2 and old.source_text is None
        assert after[3].value=='30.00'  # Already sourced from the selected year.
        assert after[4].value=='21.00'  # Explicit reviewer choice remains intact.
    asyncio.run(run())


def test_one_retained_optical_read_can_recover_a_labelled_group_number_without_claiming_verification():
    from app.services.source_role_recovery import recover_optical_roles,CONTRACT
    async def run():
        content=b'exact immutable source';digest=hashlib.sha256(content).hexdigest()
        class Repo:
            async def source_verification_evidence(self,*args):
                return {'local_ocr_source_reads':[dict(source_sha256=digest,psm=6,page=1,
                    text='Schedule A Reporting\nRe: EXAMPLE EMPLOYER Grp# 73876 - Schedule A Information')]}
        filing=Filing(id='example',file_name='scanned.pdf',content_type='application/pdf',file_size=len(content),s3_key='stored')
        result=await recover_optical_roles(Repo(),filing,dict(file_name='scanned.pdf',s3_key='stored'),content)
        assert result[CONTRACT]['value']=='73876'
        assert 'independent confirmation is unavailable' in result[CONTRACT]['warning']
    asyncio.run(run())
