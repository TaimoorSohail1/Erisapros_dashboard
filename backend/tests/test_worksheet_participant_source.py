import asyncio
import hashlib
from html import escape
from io import BytesIO
from unittest.mock import patch
import zipfile
import pytest

from app.models import DocumentType, ExtractedField, ExtractedFieldStatus, ExtractionValidationResult, Filing, FormType
from app.repositories import MemoryRepository
from app.services.extractor import parse_plan_worksheet_text
from app.services.worksheet_participant_source import native_answer_cells, recover_stored_participants

KEY='form_5500_part_ii_11_total_participants_at_beginning_of_year'
ACTIVE='form_5500_part_ii_13_active_participants_at_beginning'
TOTAL='Total number of participants at the beginning of the plan year'
FIRST='Total number of active participants on the first day of the plan year'


def source(value='121', *, ordinal='6', fault=None):
    def cell(text): return '<w:tc>'+''.join('<w:p><w:r><w:t>'+escape(p)+'</w:t></w:r></w:p>' for p in text.split('\n'))+'</w:tc>'
    def row(cells): return '<w:tr>'+''.join(cell(c) for c in cells)+'</w:tr>'
    main_row=row(['5',TOTAL+'\n[used previous year count from 6(d)]',value])
    if fault=='duplicate': main_row+=main_row
    if fault=='wrong_ordinal': main_row=row(['99',TOTAL,value])
    body='<w:p><w:r><w:t>Participant Counts:</w:t></w:r></w:p><w:tbl>'+main_row+row([ordinal,FIRST,'104'])+row(['6(a)(2)','Total number of active participants on the last day of the plan year','110'])+'</w:tbl>'
    if fault=='hidden': body=body.replace('<w:t>121</w:t>','<w:rPr><w:vanish/></w:rPr><w:t>121</w:t>')
    if fault=='struck': body=body.replace('<w:t>121</w:t>','<w:rPr><w:strike/></w:rPr><w:t>121</w:t>')
    if fault=='image': body+='<w:p><w:r><w:drawing/></w:r></w:p>'
    if fault=='revision': body='<w:ins>'+body+'</w:ins>'
    output=BytesIO()
    with zipfile.ZipFile(output,'w') as archive:
        archive.writestr('word/document.xml','<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'+body+'</w:body></w:document>')
        archive.writestr('word/header1.xml','<w:hdr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:p><w:r><w:drawing/></w:r></w:p></w:hdr>')
    return output.getvalue()


@pytest.mark.parametrize('ordinal',['6','6(a)(1)'])
def test_answer_cells_retain_roles_independent_of_the_following_row_number(ordinal):
    content=source(ordinal=ordinal); answer=native_answer_cells(content)
    assert answer[KEY]['value']=='121' and answer[ACTIVE]['value']=='104'
    assert answer[KEY]['source_sha256']==hashlib.sha256(content).hexdigest()
    assert answer[KEY]['answer_cell']==3


@pytest.mark.parametrize('value',['0','1,234'])
def test_explicit_zero_and_comma_grouped_counts_are_native_whole_numbers(value):
    assert native_answer_cells(source(value))[KEY]['value']==value.replace(',','')


@pytest.mark.parametrize('value',['','unknown','121 122','121.5','-1'])
def test_blank_or_unclear_answer_never_uses_the_footnote_or_row_ordinal(value):
    assert KEY not in (native_answer_cells(source(value)) or {})


@pytest.mark.parametrize('fault',['duplicate','wrong_ordinal','hidden','image','revision','struck'])
def test_unreadable_or_ambiguous_native_count_is_not_confirmed(fault):
    assert KEY not in (native_answer_cells(source(fault=fault)) or {})


def test_plain_text_parser_handles_both_intake_numbering_forms():
    for ordinal in ['6','6(a)(1)']:
        text='Form 5500 Information: Participant Counts: 5 '+TOTAL+' [used previous year count from 6(d)] 121 '+ordinal+' '+FIRST+' 104 6(a)(2) Total number of active participants on the last day of the plan year 110 6(b) Total number of retired or COBRA participants on benefits as of last day of the plan year 5 6(c) Total number of retired or COBRA participants entitled to benefits as of last day of the plan year 0'
        values={f.field_name:f.value for f in parse_plan_worksheet_text(text)}
        assert values['11. Total participants at beginning of year']=='121'
        assert values['13. Active participants at beginning']=='104'


@pytest.mark.parametrize('fault',[None,'wrong_hash','edited','keep_current','other_error','concurrent_edit'])
def test_existing_field_recovery_uses_original_source_and_preserves_ownership(fault):
    async def run():
        content=source();sha=hashlib.sha256(content).hexdigest();repo=MemoryRepository()
        document={'document_type':'PLAN_WORKSHEET','file_name':'intake.docx','s3_key':'worksheet','source_sha256':'c'*64 if fault=='wrong_hash' else sha}
        filing=await repo.create_filing(Filing(file_name='packet.pdf',content_type='application/pdf',file_size=10,s3_key='original',package_documents=[document]))
        field=ExtractedField(filing_id=filing.id,source_field_name='11. Total participants at beginning of year',normalized_field_name='participants',mapped_rule_key=KEY,
            form_type=FormType.FORM_5500,source_document_type=DocumentType.PLAN_WORKSHEET,value='',proposed_value='',status=ExtractedFieldStatus.LOW_CONFIDENCE,
            validation_results=[ExtractionValidationResult(validator='worksheet_participant_source_missing',status='ERROR',reason='Value not read.')])
        if fault=='edited': field.status=ExtractedFieldStatus.EDITED
        if fault=='keep_current': field.keep_current_context={'current_value':'121'}
        if fault=='other_error': field.validation_results.append(ExtractionValidationResult(validator='other_source_conflict',status='ERROR',reason='Unrelated conflict.'))
        field=(await repo.add_fields([field]))[0]
        def load(*args):
            if fault=='concurrent_edit':
                repo.fields[field.id].status=ExtractedFieldStatus.EDITED
                repo.fields[field.id].value=repo.fields[field.id].proposed_value='122'
            return content
        before=filing.package_documents.copy()
        with patch('app.services.storage.StorageService.load_pdf',side_effect=load): saved,fields=await recover_stored_participants(repo,filing,[field])
        assert saved.package_documents==before
        after=fields[0]
        if fault in {'wrong_hash','edited','keep_current'}: assert after.value==after.proposed_value==''
        elif fault=='concurrent_edit': assert after.status==ExtractedFieldStatus.EDITED and after.value=='122'
        else:
            assert after.value=='121'
            assert after.proposed_value==('' if fault=='other_error' else '121')
            assert after.status==(ExtractedFieldStatus.LOW_CONFIDENCE if fault=='other_error' else ExtractedFieldStatus.MATCHED)
    asyncio.run(run())
