import hashlib, os, unittest
from pathlib import Path
from decimal import Decimal

STATEMENT = """The following information is for the U.S. Department of Labor form 5500, Schedule A
Name of Service Organization: Health Net Tax ID #: 95-4402957
Data for Period 4/1/2025 through 3/31/2026
Benefits and Coverage
Benefit Active Employees
Medical: 52
Dental: 0
Vision: 0
Life: 0
Premiums received by Health Net
Premiums for period indicated above Premiums Received: $519,197.49
(excludes COBRA premiums)
Commission and bonus amounts paid to broker(s)
EXAMPLE BROKER LLC
200 Example Parkway
Suite 1950
Atlanta, GA 30339 $35,180.62
Bonuses and miscellaneous compensation paid to broker for period indicated above $0.00
Total Compensation Paid to Brokers for period indicated above $35,180.62
If you have any questions regarding information contained in this document, please contact your Health Net Sales Representative
"""
DETAIL = """Detail of premiums received
Group Suffix Medical Dental Vision Life Premiums Paid
S4743C 0 0 0 0 $0.00
S4743A 12 0 0 0 $98,589.90
N8895A 7 0 0 0 $101,030.16
GX148A* 32 0 0 0 $308,219.15
18827A 1 0 0 0 $11,358.28
Total for period indicated above $519,197.49
If you have any questions regarding information contained in this document, please contact your Health Net Sales Representative
"""

class HealthNetStatementTests(unittest.TestCase):
    def decode(self, pages=None):
        from app.services.schedule_a_health_net_statement import closed_health_net_rows
        return closed_health_net_rows(pages or [(1,STATEMENT),(2,DETAIL)])

    def test_source_reconciles_payments_and_premium_detail_without_inventing_master_contract(self):
        rows=self.decode()
        self.assertEqual(len(rows),1)
        self.assertEqual((rows[0].commission_total,rows[0].fee_total),("35180.62","0.00"))
        self.assertEqual(rows[0].name,"EXAMPLE BROKER LLC")
        self.assertEqual(len(rows[0].payment_components),2)
        self.assertTrue(all(c.source_text for c in rows[0].payment_components))

    def test_bonus_maps_to_fees_and_retains_its_own_physical_component(self):
        from app.services.schedule_a_statement_evidence import statement_broker_rows
        text=STATEMENT.replace("above $0.00","above $50.00").replace("above $35,180.62","above $35,230.62")
        row=statement_broker_rows([(1,text)])[0]
        self.assertEqual((Decimal(row.commission_total),Decimal(row.fee_total)),(Decimal("35180.62"),Decimal("50")))
        self.assertEqual([c.source_label for c in row.payment_components],["Commission","Bonuses and miscellaneous compensation"])

    def test_positive_bonus_is_one_fee_and_overall_total_is_not_a_payment(self):
        text=STATEMENT.replace("above $0.00","above $50.00").replace("above $35,180.62","above $35,230.62")
        row=self.decode([(1,text),(2,DETAIL)])[0]
        self.assertEqual((row.commission_total,row.fee_total),("35180.62","50.00"))
        self.assertEqual(len(row.payment_components),2)
        self.assertEqual(sum(Decimal(c.amount) for c in row.payment_components),Decimal("35230.62"))

    def test_missing_or_conflicting_cells_do_not_close_a_roster(self):
        variants=[
            (STATEMENT.replace("above $35,180.62","above $35,180.63"),DETAIL),
            (STATEMENT.replace("above $0.00","above $1.00"),DETAIL),
            (STATEMENT.replace("$35,180.62","$35,180.621",1),DETAIL),
            (STATEMENT+"\nAnother recipient $7",DETAIL),
            ("Unallocated $7\n"+STATEMENT,DETAIL),
            (STATEMENT.replace("Total Compensation","UNCONFIRMED RECIPIENT\nTotal Compensation"),DETAIL),
            (STATEMENT.replace("Bonuses and miscellaneous compensation paid to broker for period indicated above $0.00\n", ""),DETAIL),
            (STATEMENT.replace("Health Net Tax ID", "Other Carrier Tax ID"),DETAIL),
            (STATEMENT.replace("Atlanta, GA 30339 $35,180.62","Atlanta, GA 30339"),DETAIL),
            (STATEMENT,DETAIL.replace("$98,589.90","$98,589.91")),
            (STATEMENT,DETAIL+"\nAdditional fee $1.00"),
            (STATEMENT,DETAIL.replace("18827A 1 0 0 0 $11,358.28","S4743A 1 0 0 0 $11,358.28")),
            (STATEMENT,DETAIL.replace("Total for period indicated above $519,197.49", "Total for period indicated above $519,197.48")),
            (STATEMENT,"Detail of premiums received"),
        ]
        for statement,detail in variants:
            with self.subTest(statement=statement[-100:],detail=detail[-100:]):
                self.assertEqual(self.decode([(1,statement),(2,detail)]),[])

    def test_unassigned_bonus_with_two_recipients_is_reviewable(self):
        second='SECOND BROKER LLC\n100 Other St\nBoston, MA 02110 $20.00\n'
        text=STATEMENT.replace('Bonuses and miscellaneous',second+'Bonuses and miscellaneous').replace('above $0.00','above $10.00').replace('above $35,180.62','above $35,210.62')
        self.assertEqual(self.decode([(1,text),(2,DETAIL)]),[])

    def test_zero_shared_bonus_keeps_two_recipients_separate(self):
        second='SECOND BROKER LLC\n100 Other St\nBoston, MA 02110 $20.00\n'
        text=STATEMENT.replace('Bonuses and miscellaneous',second+'Bonuses and miscellaneous').replace('above $35,180.62','above $35,200.62')
        rows=self.decode([(1,text),(2,DETAIL)])
        self.assertEqual(len(rows),2)
        self.assertEqual([r.name for r in rows],['EXAMPLE BROKER LLC','SECOND BROKER LLC'])
        self.assertEqual([r.commission_total for r in rows],['35180.62','20.00'])

    def test_missing_extra_or_reordered_pages_are_not_complete_source_proof(self):
        from app.services.schedule_a_health_net_statement import closed_health_net_rows
        for pages in [[],[(2,STATEMENT)],[(1,DETAIL),(2,STATEMENT)],[(1,STATEMENT),(3,DETAIL)],[(1,STATEMENT),(2,DETAIL),(3,'More')]]:
            self.assertEqual(closed_health_net_rows(pages),[])

    def test_summary_only_packet_does_not_require_an_unprovided_detail_page(self):
        self.assertEqual(len(self.decode([(1,STATEMENT)])),1)

    def test_same_recipient_bonus_cannot_hide_unknown_extra_compensation(self):
        text=STATEMENT.replace('above $0.00','above $0.00\nOther compensation: $2.00')
        self.assertEqual(self.decode([(1,text),(2,DETAIL)]),[])

    def test_two_native_readers_prove_all_cells_and_keep_the_source_contract_absent(self):
        from test_guardian_portal_payments import pdf
        from app.services.extractor import extract_pdf_layout_text_pages,_broker_page_coverage
        from app.services.schedule_a_closed_source import closed_native_roster,proof_matches
        content=pdf([(1,STATEMENT),(2,DETAIL)],header_logo=True)
        pages=extract_pdf_layout_text_pages(content)
        coverage={'source_sha256':hashlib.sha256(content).hexdigest(),'page_count':2,'pages':_broker_page_coverage(pages)}
        rows,proof=closed_native_roster(content,pages,coverage)
        self.assertEqual(len(rows),1)
        self.assertTrue(proof_matches(proof,rows,coverage,coverage['source_sha256']))
        self.assertFalse(proof_matches(proof,rows,coverage,'0'*64))
        self.assertNotIn('source_contract',coverage)

    def test_native_words_cannot_close_an_unread_payment_image(self):
        from test_guardian_portal_payments import pdf
        from app.services.extractor import extract_pdf_layout_text_pages,_broker_page_coverage
        from app.services.schedule_a_closed_source import closed_native_roster
        content=pdf([(1,STATEMENT),(2,DETAIL)],payment_image=True)
        pages=extract_pdf_layout_text_pages(content)
        coverage={'source_sha256':hashlib.sha256(content).hexdigest(),'page_count':2,'pages':_broker_page_coverage(pages)}
        self.assertEqual(closed_native_roster(content,pages,coverage),([],None))

    def test_stored_source_verifies_brokers_without_approving_or_inventing_a_destination(self):
        import asyncio
        from unittest.mock import patch
        from test_guardian_portal_payments import pdf
        from app.models import Filing,ExtractedField,ExtractedFieldStatus,FormType,FTWilliamsReview
        from app.repositories import MemoryRepository
        from app.services.schedule_a_source_verification import verify_stored_schedule_a_source
        async def run():
            content=pdf([(1,STATEMENT),(2,DETAIL)])
            repo=MemoryRepository()
            filing=await repo.create_filing(Filing(file_name='health.pdf',content_type='application/pdf',file_size=len(content),s3_key='original',
                package_documents=[{'file_name':'health.pdf','document_type':'SCHEDULE_A','s3_key':'original','source_sha256':hashlib.sha256(content).hexdigest()}]))
            fields=await repo.add_fields([ExtractedField(filing_id=filing.id,source_field_name='Contract',normalized_field_name='contract',
                mapped_rule_key='schedule_a_part_i_1d_contract_policy_number',mapped_label='1d. Contract/Policy Number',
                value='',status=ExtractedFieldStatus.MISSING,form_type=FormType.SCHEDULE_A)])
            archived=await repo.upsert_ftwilliams_review(FTWilliamsReview(filing_id=filing.id,update_attempted_count=2,update_confirmed_count=2))
            previous=archived.model_dump(mode='json');before=[f.model_dump(mode='json') for f in fields]
            async def evidence(*args):return {'document_worksheet_summaries':[],'extraction_stages':[]}
            repo.source_verification_evidence=evidence
            with patch('app.services.storage.StorageService.load_pdf',return_value=content):
                saved,after=await verify_stored_schedule_a_source(repo,filing,fields)
            self.assertIsNotNone(saved.schedule_a_broker_roster)
            self.assertEqual(saved.schedule_a_broker_roster.mode,'REPLACE')
            self.assertIsNone(saved.schedule_a_broker_roster.reviewer_confirmation)
            self.assertEqual([(r.name,r.commission_total,r.fee_total) for r in saved.schedule_a_broker_rows],[('EXAMPLE BROKER LLC','35180.62','0.00')])
            self.assertEqual([f.model_dump(mode='json') for f in after],before)
            self.assertEqual((await repo.get_ftwilliams_review(filing.id)).model_dump(mode='json'),previous)
            self.assertEqual(saved.package_documents,filing.package_documents)
        asyncio.run(run())

    @unittest.skipUnless(os.environ.get("QA_HEALTH_NET_ORIGINAL"),"Private original-source diagnostic is opt-in")
    def test_original_two_page_native_source_has_closed_payment_proof(self):
        from app.services.extractor import extract_pdf_layout_text_pages,_broker_page_coverage
        from app.services.schedule_a_closed_source import closed_native_roster,proof_matches
        content=Path(os.environ["QA_HEALTH_NET_ORIGINAL"]).read_bytes()
        pages=extract_pdf_layout_text_pages(content)
        coverage={"source_sha256":hashlib.sha256(content).hexdigest(),"page_count":2,"pages":_broker_page_coverage(pages)}
        rows,proof=closed_native_roster(content,pages,coverage)
        self.assertEqual(len(rows),1)
        self.assertTrue(proof_matches(proof,rows,coverage,coverage["source_sha256"]))
        self.assertEqual((rows[0].commission_total,rows[0].fee_total),("35180.62","0.00"))
