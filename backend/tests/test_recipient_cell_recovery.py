import hashlib
import unittest
from io import BytesIO
from unittest.mock import patch,AsyncMock
from pypdf import PdfWriter
from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject
from app.models import Filing, ScheduleABrokerRow, ExtractionValidationResult
from app.repositories import MemoryRepository
from app.services.schedule_a_source_verification import verify_stored_schedule_a_source


def recipient_pdf():
    writer=PdfWriter();page=writer.add_blank_page(width=650,height=600)
    font=DictionaryObject({NameObject('/Type'):NameObject('/Font'),NameObject('/Subtype'):NameObject('/Type1'),NameObject('/BaseFont'):NameObject('/Helvetica')})
    page[NameObject('/Resources')]=DictionaryObject({NameObject('/Font'):DictionaryObject({NameObject('/F1'):writer._add_object(font)})})
    xs=[30,300,430,610];ys=[550,480,380]
    text=''.join(f'{x} 380 m {x} 550 l S\n' for x in xs)+''.join(f'30 {y} m 610 {y} l S\n' for y in ys)
    cells=[['3. Persons receiving commissions and fees\n(a) Name and address of agent broker', '(b) Amount of sales and\nbase commissions paid', 'Fees and commissions paid\n(c) Amount'],
           ['EXAMPLE BROKER LLC\nPO BOX 786677\nPHILADELPHIA PA 19178','$13,304','$118,433']]
    for row,values in enumerate(cells):
        for col,value in enumerate(values):
            for line,s in enumerate(value.splitlines()):
                s=s.replace('(','\\(').replace(')','\\)')
                text+=f'BT /F1 8 Tf {xs[col]+4} {ys[row]-15-line*12} Td ({s}) Tj ET\n'
    stream=DecodedStreamObject();stream.set_data(text.encode());page[NameObject('/Contents')]=writer._add_object(stream)
    out=BytesIO();writer.write(out);return out.getvalue()


class RecipientCellRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_recipient_recovery_preserves_reviewer_owned_payments_and_ambiguous_occurrences(self):
        from app.services.schedule_a_recipient_cells import recover_recipient_cells
        from app.services.extractor import extract_pdf_layout_text_pages
        from pypdf import PdfReader
        body=recipient_pdf()
        row=ScheduleABrokerRow(name='EXAMPLE BROKER LLC',address_line_1='PO BOX 786677',
            city='PHILADELPHIA',state='PA',zip_code='19178',commission_total='1304',fee_total='118433')
        reviewer=row.model_copy(deep=True)
        reviewer.validation_results=[ExtractionValidationResult(validator='reviewer_edit',status='PASS',reason='Saved reviewer value')]
        self.assertIsNone(recover_recipient_cells(body,extract_pdf_layout_text_pages(body),[reviewer]))
        writer=PdfWriter()
        for _ in range(2):writer.add_page(PdfReader(BytesIO(body)).pages[0])
        output=BytesIO();writer.write(output);duplicated=output.getvalue()
        self.assertIsNone(recover_recipient_cells(duplicated,extract_pdf_layout_text_pages(duplicated),[row]))
        self.assertEqual(row.commission_total,'1304')

    async def test_group_ownership_is_checked_before_any_payment_cell_recovery(self):
        body=recipient_pdf();repo=MemoryRepository()
        filing=await repo.create_filing(Filing(file_name='source.pdf',content_type='application/pdf',file_size=len(body),
            s3_key='source',package_documents=[{'file_name':'source.pdf','document_type':'SCHEDULE_A','s3_key':'source',
                'source_sha256':hashlib.sha256(body).hexdigest()}],schedule_a_broker_rows=[ScheduleABrokerRow(name='EXAMPLE BROKER LLC')]))
        with patch('app.services.storage.StorageService.load_pdf',return_value=body), \
             patch('app.services.schedule_a_source_groups.potential_mixed_packet',return_value=True), \
             patch('app.services.schedule_a_group_workflow.create_schedule_a_groups',AsyncMock(return_value=[])), \
             patch('app.services.schedule_a_recipient_cells.recover_recipient_cells') as recover:
            await verify_stored_schedule_a_source(repo,filing,[])
        recover.assert_not_called()

    async def test_original_recipient_cells_correct_missed_digit_without_total_reconciliation(self):
        body=recipient_pdf();repo=MemoryRepository()
        original=ScheduleABrokerRow(name='EXAMPLE BROKER LLC',address_line_1='PO BOX 786677',
            city='PHILADELPHIA',state='PA',zip_code='19178',commission_total='1304',fee_total='118433')
        filing=await repo.create_filing(Filing(file_name='source.pdf',content_type='application/pdf',file_size=len(body),
            s3_key='source',package_documents=[{'file_name':'source.pdf','document_type':'SCHEDULE_A','s3_key':'source',
                'source_sha256':hashlib.sha256(body).hexdigest()}],schedule_a_broker_rows=[original]))
        with patch('app.services.storage.StorageService.load_pdf',return_value=body):
            result,_=await verify_stored_schedule_a_source(repo,filing,[])
        self.assertEqual(result.schedule_a_broker_rows[0].commission_total,'13304')
        self.assertEqual(result.schedule_a_broker_rows[0].fee_total,'118433')
        self.assertEqual(original.commission_total,'1304')
        self.assertIsNone(result.schedule_a_broker_roster)

