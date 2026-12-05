from datetime import datetime
from decimal import Decimal
from io import BytesIO
import xml.etree.ElementTree as ET
from zipfile import ZipFile

from openpyxl import Workbook
import pytest

from app.services.schedule_a_allied_ledger import allied_ledger, MONEY_FORMAT, NS


def source(fault=None):
    book=Workbook();sheet=book.active
    labels={'A1':'Allied Administrators','G1':"preparer's initials",'G2':'date prepared',
        'A6':'Group #','A7':'Broker:','A8':'TIN:','A10':'For the Period of',
        'A12':'Premium','C12':'Premium','E12':'Commission','G12':'Commission','I12':'Date of',
        'A13':'Payment','C13':'Received','E13':'Paid','G13':'Month','I13':'Comm.',
        'A14':'Date','I14':'Check','A42':'Total Amount Paid','A2':'501 14TH Street, 2ND FL','A3':'Oakland, CA 94612',
        'I1':'BT','I2':datetime(2026,5,19),'B6':'2197 EMPLOYER INC','B7':'NAMED BROKER LLC','B8':'36-4291971',
        'C10':'01/01/2025 - 12/31/2025','A44':'Total employees as of 01-01-25 = 56 EE',
        'A46':'Total employees as of 12-31-25 = 39 EE + 28 DP',
        'C47':'(Cobra participants = 0 EE + 0 DP included above)','A49':'Delta Dental of California - TIN: 94-1461312'}
    for key,value in labels.items():sheet[key]=value
    caches={}
    for month,row in enumerate(range(17,40,2),1):
        sheet[f'A{row}']=datetime(2025,month,10)
        sheet[f'C{row}']=333.37;sheet[f'E{row}']=f'=+C{row}*0.1'
        following=datetime(2025+(month==12),month%12+1,1)
        sheet[f'G{row}']=following;sheet[f'I{row}']=following.replace(day=15)
        caches[f'E{row}']='33.337'
        for col in 'CE':sheet[f'{col}{row}'].number_format=MONEY_FORMAT
    sheet['C42']='=SUM(C17:C40)';caches['C42']='4000.44'
    sheet['E42']='=SUM(E16:E40)';caches['E42']='400.044'
    for key in ['C42','E42']:sheet[key].number_format=MONEY_FORMAT
    if fault=='extra_fee':sheet['B50']='Additional fee $10'
    if fault=='extra_sheet':book.create_sheet('Other recipients')['A1']='BROKER TWO'
    if fault=='outside_period':sheet['A25']=datetime(2012,5,9)
    if fault=='wrong_month':sheet['G25']=datetime(2025,5,1)
    if fault=='wrong_format':sheet['E42'].number_format='General'
    if fault=='hidden':sheet.row_dimensions[17].hidden=True
    if fault=='blank_broker':sheet['B7']=''
    if fault=='missing_month':sheet['C17']=None
    if fault=='wrong_formula':sheet['E17']='=+C17*0.2'
    if fault=='wrong_cache':caches['E17']='34.337'
    if fault=='wrong_total':caches['E42']='400.08'
    if fault=='missing_cache':caches.pop('E17')
    output=BytesIO();book.save(output);result=BytesIO()
    with ZipFile(output) as original,ZipFile(result,'w') as changed:
        for name in original.namelist():
            data=original.read(name)
            if name=='xl/worksheets/sheet1.xml':
                root=ET.fromstring(data)
                for cell in root.findall('x:sheetData/x:row/x:c',NS):
                    if cell.get('r') in caches:cell.find('x:v',NS).text=caches[cell.get('r')]
                data=ET.tostring(root)
            changed.writestr(name,data)
    return result.getvalue()


def test_complete_ledger_uses_aggregate_display_precision_not_sum_of_rounded_months():
    contract,rows,proof,coverage=allied_ledger(source())
    assert contract=='2197' and len(rows)==1
    assert rows[0].commission_total=='400.04' and rows[0].fee_total=='0'
    assert Decimal(rows[0].commission_total)!=12*Decimal('33.34')
    assert coverage['source_period']==['01/01/2025','12/31/2025']
    assert coverage['carrier_ein']=='94-1461312' and coverage['complete_ledger']


@pytest.mark.parametrize('fault',['extra_fee','extra_sheet','outside_period','wrong_month','wrong_format','hidden',
    'blank_broker','missing_month','wrong_formula','wrong_cache','wrong_total','missing_cache'])
def test_unclear_incomplete_or_inconsistent_ledger_remains_held(fault):
    assert allied_ledger(source(fault)) is None


@pytest.mark.parametrize('fault',[None,'edited','keep_current','nonempty','other_error','duplicate'])
def test_missing_identity_recovery_preserves_manual_values_errors_and_distinct_period_roles(fault):
    from app.models import ExtractedField, ExtractedFieldStatus, FormType, DocumentType, ExtractionValidationResult
    from app.services.schedule_a_allied_ledger import missing_ledger_scalar_updates
    coverage=allied_ledger(source())[3]
    key='schedule_a_part_i_1d_contract_policy_number'
    field=ExtractedField(filing_id='filing',source_field_name='1d',normalized_field_name='policy',mapped_rule_key=key,
        form_type=FormType.SCHEDULE_A,source_document_type=DocumentType.SCHEDULE_A,status=ExtractedFieldStatus.MISSING)
    if fault=='edited':field.status=ExtractedFieldStatus.EDITED
    if fault=='keep_current':field.keep_current_context='verified-current-2197'
    if fault=='nonempty':field.value='OTHER'
    if fault=='other_error':field.validation_results=[ExtractionValidationResult(validator='other_source_conflict',status='ERROR',reason='Unrelated hold')]
    fields=[field]
    if fault=='duplicate':fields.append(field.model_copy(update={'id':'second'}))
    before=[f.model_dump(mode='json') for f in fields]
    updates=missing_ledger_scalar_updates(fields,coverage)
    assert [f.model_dump(mode='json') for f in fields]==before
    if fault in {'edited','keep_current','nonempty','duplicate'}:assert not updates
    else:
        assert len(updates)==1 and updates[0][1].value=='2197'
        assert updates[0][1].proposed_value==('' if fault=='other_error' else '2197')
    assert not any('policy_year_' in old.mapped_rule_key for old,new in updates)


@pytest.mark.parametrize('fault',[None,'wrong_hash','wrong_contract','wrong_ein'])
def test_normal_recovery_requires_original_binding_and_preserves_unrelated_fields(fault):
    import asyncio
    import hashlib
    from unittest.mock import patch, AsyncMock
    from app.models import Filing,ExtractedField,ExtractedFieldStatus,FormType,DocumentType
    from app.repositories import MemoryRepository
    from app.services.schedule_a_workbook_source import verify_stored_workbook_source
    async def run():
        content=source();repo=MemoryRepository()
        document={'document_type':'SCHEDULE_A','file_name':'original.xlsx','s3_key':'original',
            'source_sha256':'0'*64 if fault=='wrong_hash' else hashlib.sha256(content).hexdigest()}
        filing=await repo.create_filing(Filing(file_name='original.xlsx',content_type='application/octet-stream',
            file_size=len(content),s3_key='original',package_documents=[document]))
        keys=['schedule_a_part_i_1a_name_of_insurance_company','schedule_a_part_i_1b_insurance_carrier_ein',
            'schedule_a_part_i_1d_contract_policy_number','schedule_a_part_iii_9a_premiums_1_amount_received',
            'schedule_a_part_i_1f_policy_year_beginning_date']
        fields=await repo.add_fields([ExtractedField(filing_id=filing.id,source_field_name=k,normalized_field_name=k,mapped_rule_key=k,
            form_type=FormType.SCHEDULE_A,source_document_type=DocumentType.SCHEDULE_A,status=ExtractedFieldStatus.MISSING) for k in keys])
        if fault=='wrong_contract':fields[2].value='DIFFERENT'
        if fault=='wrong_ein':fields[1].value='12-3456789'
        before=[f.model_dump(mode='json') for f in fields]
        with patch('app.services.storage.StorageService.load_pdf',return_value=content),patch('app.services.ftwilliams.FTWilliamsService._post_xml',new=AsyncMock(side_effect=AssertionError('No vendor transport'))) as send:
            saved,after=await verify_stored_workbook_source(repo,filing,fields,document)
        send.assert_not_awaited();assert saved.package_documents==filing.package_documents
        if fault:
            assert [f.model_dump(mode='json') for f in after]==before
            assert saved.schedule_a_broker_roster is None
        else:
            assert saved.schedule_a_broker_roster.mode=='REPLACE'
            values={f.mapped_rule_key:f.value for f in after}
            assert [values[k] for k in keys]==['Delta Dental of California','94-1461312','2197','4000.44','']
            assert saved.schedule_a_broker_rows[0].commission_total=='400.04'
    asyncio.run(run())
