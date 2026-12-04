"""Mixed native/image packets must close all physical pages before grouping."""
import asyncio
import hashlib
from io import BytesIO
from unittest.mock import patch

import pytest
from pypdf import PdfReader, PdfWriter

from app.models import ExtractedField, ExtractionValidationResult, Filing, FormType, NormalizedExtractionResult, ScheduleABrokerRosterReview, ScheduleAWorksheetSummary
from app.repositories import MemoryRepository
from app.services.schedule_a_group_workflow import create_schedule_a_groups
from app.services.schedule_a_source_groups import corroborated_partition, partition_schedule_a_pages
from test_schedule_a_source_groups import pdf_bytes
from test_scanned_guardian_portal import scan


GUARDIAN = """Schedule A/5500 Information
From To
04/01/2025 03/31/2026
Plan Name Plan Number
EXAMPLE COMPANY 00123456
Guardian's EIN Guardian's NAIC
13-5123390 64246
Approximate number of employees covered at the end of the plan year
113
"""
HEALTH_NET = """The following information is for the U.S. Department of Labor form 5500, Schedule A
Name of Service Organization: Health Net Tax ID #: 95-4402957
Data for Period 4/1/2025 through 3/31/2026
Benefits and Coverage
Medical: 52
Premiums received by Health Net
Premiums Received: $100.00
Commission and bonus amounts paid to broker(s)
EXAMPLE BROKER LLC
Total Compensation Paid to Brokers for period indicated above $10.00
"""
KAISER = """INSURANCE INFORMATION
Information to assist you in completing the Schedule A of your Form 5500.
Part |: Information Concerning Insurance Coverage, Fees, and Commissions
Name of Insurance Carrier: Kaiser Foundation Health Plan, Inc.
Information Concerning Insurance Contract Coverage
Insurance Carrier Employer Identification Number: 94-1340523
Insurance Carrier NAIC Code: 00000
Plan Sponsor Contract or Identification Number: 236989
Approximate number of persons covered at end of policy contract year: 34
Contract Year from 04/2025 - 03/2026
Total Amount of Commissions Paid: $10.00
Total Amount of Fees Paid: $1.00
"""


def hybrid_pdf():
    writer = PdfWriter()
    writer.append(PdfReader(BytesIO(pdf_bytes([GUARDIAN, HEALTH_NET]))))
    writer.append(PdfReader(BytesIO(scan())), pages=[0])
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def test_three_carrier_report_families_keep_literal_contracts_and_no_invented_master():
    pages = [(1, GUARDIAN), (2, HEALTH_NET), (3, KAISER)]
    groups = corroborated_partition(pages, pages)
    assert [group.pages for group in groups] == [(1,), (2,), (3,)]
    assert [group.contract_number for group in groups] == ["00123456", None, "236989"]


def test_carrier_header_case_is_formatting_and_not_a_new_identity():
    pages = [(1, GUARDIAN), (2, HEALTH_NET), (3, KAISER)]
    groups = corroborated_partition(pages, [(page, text.upper()) for page, text in pages])
    assert [group.pages for group in groups] == [(1,), (2,), (3,)]


@pytest.mark.parametrize("problem", ["ein", "contract", "missing_identifier", "partial_header"])
def test_incomplete_or_disagreeing_carrier_header_never_merges_into_a_neighbor(problem):
    first = [(1, GUARDIAN), (2, HEALTH_NET), (3, KAISER)]
    other = list(first)
    if problem == "ein":
        other[1] = (2, HEALTH_NET.replace("95-4402957", "95-4402958"))
    elif problem == "contract":
        other[2] = (3, KAISER.replace("236989", "236990"))
    elif problem == "missing_identifier":
        other[1] = (2, HEALTH_NET.replace("95-4402957", ""))
        assert partition_schedule_a_pages(other) == []
    else:
        other[2] = (3, KAISER.replace("Total Amount of Fees Paid: $1.00", ""))
        assert partition_schedule_a_pages(other) == []
    assert corroborated_partition(first, other) == []


@pytest.mark.parametrize("problem", [None, "missing_mode", "duplicate_read", "wrong_hash", "empty_read"])
def test_real_group_workflow_uses_complete_bound_optical_pages_and_preserves_parent(problem):
    async def run():
        repo = MemoryRepository()
        content = hybrid_pdf()
        digest = hashlib.sha256(content).hexdigest()
        parent = await repo.create_filing(Filing(
            file_name="mixed.pdf", content_type="application/pdf", file_size=len(content), s3_key="original",
            package_documents=[{"document_type": "SCHEDULE_A", "file_name": "mixed.pdf",
                                "s3_key": "original", "source_sha256": digest}],
        ))
        reads = [{"source_sha256": digest, "page": 3, "psm": mode, "text": KAISER} for mode in (4, 6)]
        if problem == "missing_mode":
            reads.pop()
        elif problem == "duplicate_read":
            reads.append(dict(reads[0]))
        elif problem == "wrong_hash":
            reads[1]["source_sha256"] = "0" * 64
        elif problem == "empty_read":
            reads[1]["text"] = ""

        async def evidence(*args):
            return {"document_worksheet_summaries": [], "extraction_stages": [], "local_ocr_source_reads": reads}

        repo.source_verification_evidence = evidence
        before = parent.package_documents.copy()
        # The real view/lease/group workflow runs. Payment extraction is a
        # separate gate and these empty fixture results never approve brokers.
        with patch("app.services.storage.StorageService.load_pdf", return_value=content), patch(
            "app.services.extractor.extract_image_only_pdf_ocr_pages", return_value=[],
        ), patch("app.services.extractor.local_schedule_a_pdf_result", return_value=NormalizedExtractionResult(provider="test", fields=[])):
            children = await create_schedule_a_groups(repo, parent.id)
        assert (await repo.get_filing(parent.id)).package_documents == before
        if problem:
            assert children == [] and len(repo.filings) == 1
        else:
            assert [child.schedule_a_source_group.pages for child in children] == [[1], [2], [3]]
            assert [child.schedule_a_source_group.contract_number for child in children] == ["00123456", None, "236989"]
            assert len(await repo.list_dashboard_filings()) == 1
            assert all(child.schedule_a_parent_filing_id == parent.id for child in children)
            assert all(child.schedule_a_broker_roster is None for child in children)
    asyncio.run(run())


@pytest.mark.parametrize("approval", ["reason", "validation"])
def test_source_grouping_never_discards_a_client_approved_schedule_a_choice(approval):
    async def run():
        repo = MemoryRepository()
        content = pdf_bytes([GUARDIAN, HEALTH_NET])
        parent = await repo.create_filing(Filing(
            file_name="packet.pdf", content_type="application/pdf", file_size=len(content), s3_key="original",
            package_documents=[{"document_type": "SCHEDULE_A", "file_name": "packet.pdf", "s3_key": "original",
                                "source_sha256": hashlib.sha256(content).hexdigest()}],
        ))
        field = ExtractedField(filing_id=parent.id, source_field_name="Commission", normalized_field_name="commission",
                               form_type=FormType.SCHEDULE_A, value="42.00", proposed_value="42.00")
        if approval == "reason":
            field.status_reason = "Client-approved amount."
        else:
            field.validation_results = [ExtractionValidationResult(validator="amount", status="PASS", reason="The client approved this value.")]
        await repo.add_fields([field])
        with patch("app.services.storage.StorageService.load_pdf", return_value=content):
            with pytest.raises(ValueError, match="reviewer choices"):
                await create_schedule_a_groups(repo, parent.id)
        assert len(repo.filings) == 1 and (await repo.list_fields(parent.id))[0].value == "42.00"
    asyncio.run(run())


@pytest.mark.parametrize("wrong_hash", [False, True])
def test_fresh_optical_reads_are_bound_to_the_actual_selected_pages(wrong_hash):
    from app.services.schedule_a_hybrid_pages import read_missing_source_pages
    content = hybrid_pdf()
    digest = hashlib.sha256(content).hexdigest()
    observed = []

    def optical(view, *, source_reads):
        pdf = PdfReader(BytesIO(view))
        assert len(pdf.pages) == 1 and not (pdf.pages[0].extract_text() or "").strip()
        assert pdf.pages[0].images[0].data == PdfReader(BytesIO(content)).pages[2].images[0].data
        sha = hashlib.sha256(view).hexdigest()
        observed.append(sha)
        source_reads.extend({"source_sha256": "0" * 64 if wrong_hash else sha,
                             "page": 1, "psm": mode, "text": KAISER} for mode in (4, 6))

    with patch("app.services.extractor.extract_image_only_pdf_ocr_pages", side_effect=optical):
        reads = read_missing_source_pages(content, "original", [3])
    if wrong_hash:
        assert reads == []
    else:
        assert len(reads) == 2 and all(read["page"] == 3 and read["source_sha256"] == digest for read in reads)
        assert all(read["optical_view_sha256"] == observed[0] and read["optical_view_page"] == 1
                   and read["optical_view_pages"] == [3] for read in reads)


def test_a_native_reader_disagreement_cannot_be_replaced_by_optical_text():
    from app.services.schedule_a_hybrid_pages import complete_hybrid_pages
    content = hybrid_pdf()
    primary = [(1, GUARDIAN), (2, HEALTH_NET), (3, "")]
    other = [(1, GUARDIAN), (2, HEALTH_NET), (3, "a different native header")]
    digest = hashlib.sha256(content).hexdigest()
    reads = [{"source_sha256": digest, "page": 3, "psm": mode, "text": KAISER} for mode in (4, 6)]
    assert complete_hybrid_pages(content, primary, other, reads) is None


def test_a_physically_empty_page_keeps_its_position_without_a_manufactured_ocr_hold():
    from app.services.schedule_a_hybrid_pages import complete_hybrid_pages
    content = pdf_bytes([GUARDIAN, HEALTH_NET, ""])
    native = [(1, GUARDIAN), (2, HEALTH_NET), (3, "")]
    completed = complete_hybrid_pages(content, native, native, [])
    assert completed == (native, native)
    assert [group.pages for group in corroborated_partition(*completed)] == [(1,), (2, 3)]


def test_worksheet_siblings_do_not_force_a_single_verified_scan_through_grouping():
    from app.services.schedule_a_source_verification import verify_stored_schedule_a_source

    async def run():
        content = scan()
        sha = hashlib.sha256(content).hexdigest()
        repo = MemoryRepository()
        parent = await repo.create_filing(Filing(
            file_name="single.pdf", content_type="application/pdf", file_size=len(content), s3_key="original",
            package_documents=[{"document_type": "SCHEDULE_A", "file_name": "single.pdf", "s3_key": "original", "source_sha256": sha}],
            schedule_a_broker_roster=ScheduleABrokerRosterReview(mode="REPLACE", source_sha256=sha),
            schedule_a_worksheet_summaries=[ScheduleAWorksheetSummary(source="Plan Worksheet"), ScheduleAWorksheetSummary(source="Plan Worksheet")],
        ))
        with patch("app.services.storage.StorageService.load_pdf", return_value=content), patch(
            "app.services.schedule_a_source_verification.broker_roster_is_complete", return_value=True,
        ), patch("app.services.schedule_a_group_workflow.create_schedule_a_groups") as grouping:
            saved, _ = await verify_stored_schedule_a_source(repo, parent, [])
        assert not grouping.called
        assert saved.schedule_a_broker_roster.mode == "REPLACE"
    asyncio.run(run())
