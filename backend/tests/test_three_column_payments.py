"""Regress the real scanned Unum table through source recovery and its guard."""
from copy import deepcopy
import hashlib
import unittest

from app.models import NormalizedExtractionResult, ScheduleABrokerRow
from app.services.schedule_a_three_column_payments import read_compensation_grid, apply_compensation_grid

SOURCE = '''First Unum Life Insurance Company
INSURANCE DATA FOR SCHEDULE A (FORM 5500)
5. INSURANCE FEES AND COMMISSION INFORMATION:
NAME AND ADDRESS OF SALES ADDITIONAL
EACH SOLICITING AGENT COMMISSION FEES COMPENSATION
OR BROKER RECEIVING PAID PAID PAID
COMPENSATION:
NFP Insurance Services, Inc . 00 . 00 .00
Bldg 2, Ste 125
1250 Capital of Texas Hwy
Austin TX 78746
NFP Corporate Services (NY) LL 3,415.63 . 00 170.64
PO Box 9101
Plainview NY 11803
6. COVERAGE/BENEFITS PROVIDED: LIFE
'''


class ThreeColumnPayments(unittest.TestCase):
    def test_real_ocr_spacing_preserves_all_three_categories_and_recipients(self):
        grid = read_compensation_grid([(1, SOURCE)])
        self.assertTrue(grid.complete)
        self.assertEqual(len(grid.rows), 2)
        row = grid.rows[1]
        self.assertEqual(row.name, 'NFP Corporate Services (NY) LL')
        self.assertEqual(row.commission_total, '3415.63')
        self.assertEqual(row.fee_total, '170.64')
        self.assertEqual(row.printed_fee_total, '0.00')
        self.assertEqual(grid.additional[0]['amount'], '170.64')
        self.assertEqual(grid.additional[0]['payment_category'], 'ADDITIONAL_COMPENSATION')

    def test_apply_classifies_additional_as_fees_and_retains_original_source_categories(self):
        result = NormalizedExtractionResult(provider='captured provider', fields=[], schedule_a_broker_rows=[
            ScheduleABrokerRow(name='NFP Corporate Services (NY) LL', commission_total='3415.63', fee_total='0', purpose='170.64')])
        self.assertTrue(apply_compensation_grid(result, [(1, SOURCE)]))
        self.assertEqual(result.schedule_a_broker_rows[1].purpose, 'COMMISSIONS AND FEES')
        self.assertEqual(result.schedule_a_broker_rows[1].fee_total, '170.64')
        self.assertEqual(result.schedule_a_broker_rows[1].printed_fee_total, '0.00')
        self.assertFalse(result.schedule_a_broker_roster.other_disclosures)
        self.assertEqual(result.raw['three_column_compensation_recovery']['additional_compensation'][0]['amount'], '170.64')
        self.assertTrue(any(f.value == '170.64' for f in result.fields if f.field_name.startswith('3c.')))

    def test_zero_additional_needs_no_classification_review(self):
        result = NormalizedExtractionResult(provider='source', fields=[])
        apply_compensation_grid(result, [(1, SOURCE.replace('170.64', '.00'))])
        self.assertFalse(result.schedule_a_broker_roster.other_disclosures)
        self.assertTrue(all(row.decision != 'REVIEW_REQUIRED' for row in result.schedule_a_broker_rows))

    def test_incomplete_money_row_is_not_a_complete_grid(self):
        self.assertFalse(read_compensation_grid([(1, SOURCE.replace('3,415.63 . 00 170.64', '3,415.63 . 00'))]).complete)

    def test_missing_required_heading_does_not_capture_two_column_layout(self):
        self.assertIsNone(read_compensation_grid([(1, SOURCE.replace('ADDITIONAL', 'OTHER'))]))

    def test_manual_confirmation_is_preserved(self):
        result = NormalizedExtractionResult(provider='source', fields=[])
        apply_compensation_grid(result, [(1, SOURCE)])
        result.schedule_a_broker_roster.reviewer_confirmation = {'actor': 'reviewer'}
        before = deepcopy(result.model_dump())
        self.assertFalse(apply_compensation_grid(result, [(1, SOURCE.replace('3415.63', '100.00'))]))
        self.assertEqual(result.model_dump(), before)

    def test_fourth_money_cell_and_missing_name_fail_closed(self):
        for value in ('3,415.63 .00 10.00 170.64', '3,415.63 .00'):
            self.assertFalse(read_compensation_grid([(1,SOURCE.replace('3,415.63 . 00 170.64',value))]).complete)
        self.assertFalse(read_compensation_grid([(1,SOURCE.replace('NFP Corporate Services (NY) LL 3,415.63','3,415.63'))]).complete)

    def test_signed_cells_are_preserved(self):
        grid=read_compensation_grid([(1,SOURCE.replace('3,415.63 . 00 170.64','-3,415.63 -10.00 -170.64'))])
        self.assertTrue(grid.complete)
        self.assertEqual(grid.rows[1].commission_total,'-3415.63')
        self.assertEqual(grid.rows[1].fee_total,'-180.64')
        self.assertEqual(grid.rows[1].printed_fee_total,'-10.00')
        self.assertEqual(grid.additional[0]['amount'],'-170.64')

    def test_literal_zero_is_a_zero_cell_not_a_missing_decimal_guess(self):
        grid=read_compensation_grid([(1,SOURCE.replace('3,415.63 . 00 170.64','3,415.63 00 170.64'))])
        self.assertTrue(grid.complete)
        self.assertEqual(grid.rows[1].fee_total,'170.64')
        self.assertEqual(grid.rows[1].printed_fee_total,'0.00')

    def test_supplemental_heading_does_not_hide_primary_grid_or_hide_unknown_payments(self):
        supplement='SUPPLEMENTAL COMPENSATION DATA\nName and Address of\nAgent Broker or entity\nNo Additional Compensation\n'
        self.assertTrue(read_compensation_grid([(1,supplement),(2,SOURCE)]).complete)
        self.assertFalse(read_compensation_grid([(1,supplement.replace('No Additional Compensation','Additional payment $500.00')),(2,SOURCE)]).complete)

    def test_hash_bound_complete_ocr_reads_must_agree_on_every_column(self):
        from io import BytesIO
        from pypdf import PdfWriter
        from app.services.schedule_a_three_column_payments import corroborated_grid
        writer=PdfWriter();writer.add_blank_page(width=612,height=792)
        target=BytesIO();writer.write(target);content=target.getvalue();sha=hashlib.sha256(content).hexdigest()
        reads=[{'page':1,'psm':mode,'text':SOURCE,'source_sha256':sha} for mode in (4,6)]
        self.assertIsNotNone(corroborated_grid(content,[(1,'')],reads))
        self.assertIsNone(corroborated_grid(content,[(1,'')],reads[:1]))
        wrong=deepcopy(reads);wrong[1]['source_sha256']='0'*64
        self.assertIsNone(corroborated_grid(content,[(1,'')],wrong))
        wrong=deepcopy(reads);wrong[1]['text']=SOURCE.replace('3,415.63 . 00 170.64','3,415.63 170.64 .00')
        self.assertIsNone(corroborated_grid(content,[(1,'')],wrong))

    def test_classification_alone_cannot_replace_complete_source_verification(self):
        from app.services.schedule_a_broker_roster import attest_source_broker_roster
        result=NormalizedExtractionResult(provider='source',fields=[])
        apply_compensation_grid(result,[(1,SOURCE)])
        attest_source_broker_roster(result,result.schedule_a_broker_rows,'a'*64)
        self.assertEqual(result.schedule_a_broker_roster.mode,'PRESERVE')
        self.assertIn('page coverage',result.schedule_a_broker_roster.reasons[0])

    def test_two_complete_reads_allow_client_classified_fees_without_manual_approval(self):
        from io import BytesIO
        from pypdf import PdfWriter
        from app.services.schedule_a_three_column_payments import corroborated_grid
        from app.services.schedule_a_broker_roster import attest_source_broker_roster, source_roster_review
        from app.services.xml_builder import schedule_a_broker_update_values
        writer=PdfWriter();writer.add_blank_page(width=612,height=792)
        out=BytesIO();writer.write(out);content=out.getvalue();sha=hashlib.sha256(content).hexdigest()
        reads=[{'page':1,'psm':mode,'text':SOURCE,'source_sha256':sha} for mode in (4,6)]
        _,grid,coverage,proof=corroborated_grid(content,[(1,'')],reads)
        result=NormalizedExtractionResult(provider='source',fields=[])
        apply_compensation_grid(result,[(1,SOURCE)])
        result.raw['independent_source_page_coverage']=coverage
        attest_source_broker_roster(result,grid.rows,sha,native_proof=proof)
        status=source_roster_review(result.schedule_a_broker_rows,result.schedule_a_broker_roster)
        self.assertEqual(status.mode,'REPLACE')
        self.assertIsNone(status.reviewer_confirmation)
        self.assertEqual(result.schedule_a_broker_rows[1].fee_total,'170.64')
        values=schedule_a_broker_update_values(result.schedule_a_broker_rows)
        self.assertIn('170.64',str(values))

    def test_manual_review_does_not_add_already_classified_compensation_twice(self):
        from decimal import Decimal
        from app.models import BrokerRosterReviewRequest
        from app.services.broker_review_confirmation import disclosure_items,review_token,confirm_broker_review
        result=NormalizedExtractionResult(provider='source',fields=[])
        apply_compensation_grid(result,[(1,SOURCE)])
        originals=result.schedule_a_broker_rows;status=result.schedule_a_broker_roster
        self.assertFalse(disclosure_items(status));context='a'*64;snapshot='b'*64
        request=BrokerRosterReviewRequest(expected_context=review_token(originals,status,context,snapshot),
            complete_list_confirmed=True,reason='Confirmed additional compensation treatment from client instructions',
            row_sources=['SOURCE:0','SOURCE:1'],disclosure_decisions=[])
        drafts=[r.model_copy(deep=True) for r in originals]
        drafts[1].payment_components=[];drafts[1].printed_fee_total='999';drafts[1].payment_rule_version='untrusted-browser-value'
        verified,confirmed=confirm_broker_review(drafts,originals,status,request,actor='reviewer',
            source_context=context,snapshot=snapshot,expected_payment_totals=(Decimal('3415.63'),Decimal('170.64')))
        self.assertEqual(sum(Decimal(r.fee_total) for r in verified),Decimal('170.64'))
        self.assertEqual(originals[1].printed_fee_total,'0.00')
        self.assertEqual(confirmed.reviewer_confirmation['actor'],'reviewer')
        checked=next(r for r in verified if r.name==originals[1].name)
        self.assertEqual(checked.payment_components,originals[1].payment_components)
        self.assertEqual(checked.printed_fee_total,'0.00')


if __name__ == '__main__': unittest.main()


class StoredThreeColumnRecovery(unittest.IsolatedAsyncioTestCase):
    async def test_mapping_is_saved_without_old_roster_or_provider_stage_when_address_still_needs_review(self):
        from io import BytesIO
        from unittest.mock import AsyncMock,patch
        from pypdf import PdfWriter
        from app.models import Filing,DocumentType
        from app.repositories import MemoryRepository
        from app.services.storage import StorageService
        from app.services.schedule_a_source_verification import verify_stored_schedule_a_source
        writer=PdfWriter();writer.add_blank_page(width=612,height=792);out=BytesIO();writer.write(out)
        content=out.getvalue();sha=hashlib.sha256(content).hexdigest()
        filing=Filing(id='legacy',file_name='statement.pdf',content_type='application/pdf',file_size=len(content),
            document_type=DocumentType.SCHEDULE_A,s3_key='stored/statement.pdf',
            package_documents=[{'document_type':'SCHEDULE_A','file_name':'statement.pdf','s3_key':'stored/statement.pdf','source_sha256':sha}],
            schedule_a_broker_rows=[ScheduleABrokerRow(name='NFP Corporate Services (NY) LL',commission_total='3415.63',fee_total='0',purpose='170.64')])
        repo=MemoryRepository();repo.filings['legacy']=filing
        reads=[{'page':1,'psm':mode,'text':SOURCE if mode==6 else SOURCE.replace('PO Box 9101','PO Box 2100'),'source_sha256':sha} for mode in (4,6)]
        repo.source_verification_evidence=AsyncMock(return_value={'local_ocr_source_reads':reads,'extraction_stages':[],'document_worksheet_summaries':[]})
        with patch.object(StorageService,'load_pdf',return_value=content):
            updated,_=await verify_stored_schedule_a_source(repo,filing,[])
        self.assertIsNotNone(updated.schedule_a_broker_roster)
        self.assertFalse(updated.schedule_a_broker_roster.other_disclosures)
        self.assertEqual(updated.schedule_a_broker_rows[1].fee_total,'170.64')
        self.assertEqual(updated.schedule_a_broker_rows[1].printed_fee_total,'0.00')
        self.assertEqual(updated.schedule_a_broker_rows[1].commission_total,'3415.63')
        self.assertEqual(updated.schedule_a_broker_roster.mode,'PRESERVE')
