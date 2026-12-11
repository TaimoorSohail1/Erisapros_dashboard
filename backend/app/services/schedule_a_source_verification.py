"""Recheck stored, hash-bound evidence before FTW identity and roster matching.

This does not reupload a document, rerun the vendor, or manufacture approval.
Existing source, confidence, payment and complete-list checks remain authoritative.
"""
import asyncio
import hashlib
import logging
import re
from datetime import datetime

from app.models import AuditLog, DocumentType, ExtractedFieldStatus, FormType, NormalizedExtractionField, NormalizedExtractionResult
from app.services.broker_address_policy import apply_address_policy
from app.services.schedule_a_broker_roster import attest_source_broker_roster, broker_roster_is_complete, source_roster_review, _money
from app.services.storage import StorageService

logger = logging.getLogger(__name__)
IDENTITY_KEYS = {
    'schedule_a_part_i_1a_name_of_insurance_company': '1a. Name of Insurance Company',
    'schedule_a_part_i_1b_insurance_carrier_ein': '1b. Insurance Carrier EIN',
    'schedule_a_part_i_1c_naic_code': '1c. NAIC Code',
    'schedule_a_part_i_1d_contract_policy_number': '1d. Contract/Policy Number',
}
PERIOD_ROLES = {
    'schedule_a_part_i_1f_policy_year_beginning_date': 0,
    'schedule_a_part_i_1g_policy_year_ending_date': 1,
}
FROM_TO = re.compile(r'\bFrom\s+To\s+(\d{2}/\d{2}/\d{4})\s+(\d{2}/\d{2}/\d{4})\b', re.I)


def _reviewer_owned(field):
    return bool(field.status in {ExtractedFieldStatus.EDITED,ExtractedFieldStatus.IGNORED}
        or field.keep_current_context
        or re.search(r'reviewer|manual|marked missing|user|client[- ]approved|the client approved',field.status_reason or '',re.I)
        or any(v.status=='PASS' and re.search(r'client[- ]approved|the client approved',v.reason or '',re.I)
               for v in field.validation_results))


def _recoverable(field):
    return (field.mapped_rule_key in IDENTITY_KEYS and field.status == ExtractedFieldStatus.MISSING
        and not field.value.strip() and not field.proposed_value.strip() and not _reviewer_owned(field))


def _period_candidate(field):
    return (field.mapped_rule_key in PERIOD_ROLES and field.form_type == FormType.SCHEDULE_A
        and field.source_document_type == DocumentType.SCHEDULE_A
        and field.status == ExtractedFieldStatus.LOW_CONFIDENCE and not field.proposed_value.strip()
        and field.status_reason == 'Extraction requires review; automatic proposal withheld. Multiple source candidates disagree for this field.'
        and field.page is not None and bool(FROM_TO.search(field.source_text or ''))
        and not any(v.status == 'ERROR' for v in field.validation_results)
        and not _reviewer_owned(field))


def _recover_period_roles(fields, scanned, source_sha):
    """Use complete source proof and printed roles, never the current FTW date."""
    from app.services.schedule_a_closed_source import proof_matches

    pages, rows, coverage, proof = scanned
    period = coverage.get('source_policy_period')
    if not period or len(period) != 2 or not proof_matches(proof, rows, coverage, source_sha):
        return []
    matches = [(page, match) for page, text in pages for match in FROM_TO.finditer(text)]
    if len(matches) != 1 or list(matches[0][1].groups()) != period:
        return []
    page, match = matches[0]
    updates = []
    for field in fields:
        if not _period_candidate(field) or sum(f.mapped_rule_key == field.mapped_rule_key for f in fields) != 1:
            continue
        quoted = list(FROM_TO.finditer(field.source_text or ''))
        if (len(quoted) != 1 or list(quoted[0].groups()) != period or field.page != page
                or field.value not in period):
            continue
        value = period[PERIOD_ROLES[field.mapped_rule_key]]
        updates.append((field, field.model_copy(update={
            'value': value, 'proposed_value': value, 'status': ExtractedFieldStatus.MATCHED,
            'confidence': .99, 'page': page, 'source_text': match.group(),
            'status_reason': 'Recovered the labelled From/To date role from two complete hash-bound source reads for this policy.',
            'updated_at': datetime.utcnow(),
        }, deep=True)))
    return updates


def _source_identity_matches(fields, coverage):
    normalize = lambda value: re.sub(r'[^a-z0-9]', '', str(value).lower())
    contracts = {normalize(f.value) for f in fields
        if f.mapped_rule_key == 'schedule_a_part_i_1d_contract_policy_number' and f.value.strip()}
    eins = {normalize(f.value) for f in fields
        if f.mapped_rule_key == 'schedule_a_part_i_1b_insurance_carrier_ein' and f.value.strip()}
    source_contracts = {normalize(coverage['source_contract'])}
    roles = coverage.get('lincoln_primary_roles') or {}
    if (roles.get('reporting_unit') == '00000' and roles.get('policy_base')
            and coverage['source_contract'] == roles['policy_base'] + '00000'
            and coverage.get('source_read_modes') == [4, 6]
            and coverage.get('source_money_cell_modes') == [6, 7]):
        source_contracts.add(normalize(roles['policy_base']))
    return (len(contracts) == 1 and contracts.issubset(source_contracts)
        and (not coverage.get('source_carrier_ein') or eins == {normalize(coverage['source_carrier_ein'])}))


async def verify_stored_schedule_a_source(repo, filing, fields):
    # Freeze preimages before storage I/O; the in-memory repository returns live models.
    filing = filing.model_copy(deep=True)
    fields = [field.model_copy(deep=True) for field in fields]
    context = filing.schedule_a_source_group
    if context and context.group_key.startswith('contract-table-'):
        from app.services.schedule_a_group_workflow import assert_group_current
        await assert_group_current(filing, repo)
        # These views intentionally contain intact physical pages shared with
        # sibling policies. Reapplying a whole-page scalar reader would undo
        # the recorded contract-column selection and mix the policies again.
        return filing, fields
    from app.services.source_role_recovery import recover_stored_source_roles
    filing, fields = await recover_stored_source_roles(repo, filing, fields)
    documents = [d for d in filing.package_documents if d.get('document_type') == 'SCHEDULE_A']
    if not filing.package_documents and str(filing.document_type) in {'SCHEDULE_A', 'DocumentType.SCHEDULE_A'}:
        documents = [{'document_type': 'SCHEDULE_A', 'file_name': filing.file_name,
            's3_key': filing.s3_key, 's3_bucket': filing.s3_bucket, 'storage_path': filing.storage_path}]
    if len(documents) == 1 and str(documents[0].get('file_name', '')).lower().endswith('.docx'):
        from app.services.schedule_a_word_source import verify_stored_word_source
        try:
            return await verify_stored_word_source(repo, filing, fields, documents[0])
        except Exception as exc:
            logger.warning('Stored Word verification unavailable for %s (%s)', filing.id, type(exc).__name__)
            return filing, fields
    if len(documents) == 1 and str(documents[0].get('file_name','')).lower().endswith('.xlsx'):
        from app.services.schedule_a_workbook_source import verify_stored_workbook_source
        try:
            return await verify_stored_workbook_source(repo,filing,fields,documents[0])
        except Exception as exc:
            logger.warning('Stored workbook verification unavailable for %s (%s)',filing.id,type(exc).__name__)
            return filing,fields
    if len(documents) != 1 or not str(documents[0].get('file_name', '')).lower().endswith('.pdf'):
        return filing, fields
    document = documents[0]
    source_sha = document.get('source_sha256') or getattr(filing.schedule_a_broker_roster, 'source_sha256', None)
    if not re.fullmatch(r'[a-f0-9]{64}', str(source_sha or '')):
        return filing, fields
    missing = [f for f in fields if _recoverable(f)]
    from app.services.schedule_a_literal_evidence import recoverable_parser_field, recover_parser_field_quotes
    parser_fields = [f for f in fields if recoverable_parser_field(f)]
    from app.services.schedule_a_population_recovery import population_candidate,population_updates
    population_fields=[f for f in fields if population_candidate(f)]
    from app.services.schedule_a_annual_report import annual_population_candidate,annual_population_updates
    annual_population_fields=[f for f in fields if annual_population_candidate(f)]
    from app.services.schedule_a_benefit_identity import benefit_identity_candidate,benefit_identity_updates
    identity_fields=[f for f in fields if benefit_identity_candidate(f)]
    from app.services.schedule_a_financial_role_source import financial_role_candidate,financial_role_updates
    financial_fields=[f for f in fields if financial_role_candidate(f)]
    period_fields = [f for f in fields if _period_candidate(f)]
    from app.services.schedule_a_lincoln_primary import candidate as lincoln_primary_candidate, scalar_updates as lincoln_primary_updates
    lincoln_hint = any(f.mapped_rule_key == 'schedule_a_part_i_1a_name_of_insurance_company'
        and re.search(r'\bLincoln\b.*\b(?:Life|Annuity)\b', f.value or '', re.I) for f in fields)
    lincoln_fields = [f for f in fields if lincoln_primary_candidate(f, source_sha) and (lincoln_hint
        or re.search(r'Contract or identification number.*\s00000\b', f.source_text or '', re.I))]
    from app.services.schedule_a_kaiser_statement import (kaiser_scalar_candidate, kaiser_scalar_updates,
        corroborated_kaiser_statement, kaiser_needs_second_read)
    kaiser_fields = [f for f in fields if kaiser_scalar_candidate(f) and re.search(r'\bKaiser\b', f.source_text or '', re.I)]
    roster = filing.schedule_a_broker_roster
    needs_roster = bool(not getattr(roster, 'reviewer_confirmation', None)
        and not (broker_roster_is_complete(filing.schedule_a_broker_rows, roster)
                 and getattr(roster, 'source_sha256', None) == source_sha))
    source_group_errors=any(v.status=='ERROR' and v.validator in
            {'policy_group_isolation','multiple_schedule_a_records','multiple_schedule_a_policy_groups','eyemed_contract_grouping_required'}
            for field in fields for v in field.validation_results)
    needs_group_check=bool(not filing.schedule_a_parent_filing_id and (
        len(filing.schedule_a_worksheet_summaries)>1 or source_group_errors))
    if not missing and not needs_roster and not parser_fields and not population_fields and not needs_group_check and not period_fields and not kaiser_fields and not identity_fields and not annual_population_fields and not lincoln_fields and not financial_fields:
        return filing, fields
    # Evidence must be tied to these exact bytes, never merely the same filename.
    evidence = await repo.source_verification_evidence(filing.id, document['file_name'], source_sha)
    try:
        content = await asyncio.to_thread(StorageService().load_pdf, document['s3_key'],
            document.get('s3_bucket') or filing.s3_bucket, document.get('storage_path'))
        if hashlib.sha256(content).hexdigest() != source_sha:
            return filing, fields
        from app.services.extractor import extract_pdf_layout_text_pages, extract_schedule_a_broker_rows_from_document, extract_schedule_a_acroform
        from app.services.schedule_a_statement_evidence import statement_identity_fields
        pages = await asyncio.to_thread(extract_pdf_layout_text_pages, content)
        recipient_cells_scoped = True
        if not filing.schedule_a_parent_filing_id:
            from app.services.schedule_a_source_groups import partition_schedule_a_pages,potential_mixed_packet
            from app.services.contract_packet_source import contract_packets
            # Worksheet siblings only justify checking the PDF. They do not
            # establish multiple schedules inside its own physical pages.
            scanned_group_check = source_group_errors and not any(text.strip() for _, text in pages)
            if scanned_group_check or contract_packets(pages) or potential_mixed_packet(pages) or len(partition_schedule_a_pages(pages))>1:
                recipient_cells_scoped = False
                if not filing.schedule_a_group_ids and filing.schedule_a_grouping_state not in {'PREPARING','READY'}:
                    # A complete shared-insurer proof remains useful on the
                    # overview. Recover only that legal-name role before the
                    # first group field binding; never pick a policy or count
                    # from a multi-benefit packet or mutate an existing binding.
                    shared_names=await asyncio.to_thread(benefit_identity_updates,content,pages,
                        [f for f in fields if f.mapped_rule_key=='schedule_a_part_i_1a_name_of_insurance_company'])
                    if shared_names:
                        saved=await repo.save_source_verification(filing,shared_names,{})
                        if not saved:
                            return (await repo.get_filing(filing.id)) or filing,await repo.list_fields(filing.id)
                        filing=saved;by_id={old.id:new for old,new in shared_names}
                        fields=[by_id.get(f.id,f) for f in fields]
                        await repo.add_audit(AuditLog(filing_id=filing.id,event='shared_insurer_source_role_recovered',
                            message='The independently verified shared insurer name was recovered before the first source-group binding.',
                            details={'source_sha256':source_sha,'recovered_rule_keys':[old.mapped_rule_key for old,new in shared_names]}))
                from app.services.schedule_a_group_workflow import create_schedule_a_groups
                groups=await create_schedule_a_groups(repo,filing.id,content=content,pages=pages)
                if groups:return await repo.get_validation_filing(filing.id),fields
        if recipient_cells_scoped and not getattr(roster, 'reviewer_confirmation', None):
            from app.services.schedule_a_recipient_cells import recover_recipient_cells
            try:
                recovered_rows = await asyncio.to_thread(recover_recipient_cells, content, pages, filing.schedule_a_broker_rows)
            except Exception as exc:
                # Optional ruled-cell recovery must not disable existing native,
                # independent or scanned source verification for other layouts.
                logger.debug('Recipient cell reader unavailable (%s)', type(exc).__name__)
                recovered_rows = None
            if recovered_rows is not None:
                saved = await repo.save_source_verification(filing, [], {
                    'schedule_a_broker_rows': recovered_rows, 'schedule_a_broker_roster': None})
                if saved is None:
                    return (await repo.get_filing(filing.id)) or filing, await repo.list_fields(filing.id)
                filing = saved
                roster = None
                needs_roster = True
                await repo.add_audit(AuditLog(filing_id=filing.id, event='BROKER_RECIPIENT_CELLS_RECOVERED',
                    message='Recipient payments recovered from labelled original document cells; previous readings retained.',
                    details={'source_sha256':source_sha, 'recipient_count':len(recovered_rows)}))
        from app.services.schedule_a_sunlife_packet import read_sunlife_packet
        sunlife=await asyncio.to_thread(read_sunlife_packet,content,pages)
        if sunlife is not None:
            from app.services.schedule_a_sunlife_source import verify_sunlife_source
            return await verify_sunlife_source(repo,filing,fields,sunlife)
        literal_updates = recover_parser_field_quotes(parser_fields, pages)
        if int((evidence or {}).get('semantic_resolution',{}).get('group_count') or 0)<=1:
            literal_updates += await asyncio.to_thread(population_updates,content,pages,fields)
            annual_updates=await asyncio.to_thread(annual_population_updates,content,pages,fields)
            annual_ids={before.id for before,after in annual_updates}
            literal_updates=[pair for pair in literal_updates if pair[0].id not in annual_ids]+annual_updates
            identity_updates=await asyncio.to_thread(benefit_identity_updates,content,pages,fields)
            identity_ids={before.id for before,after in identity_updates}
            # One original preimage per field is required by the Mongo CAS.
            # A stronger role proof supersedes a generic literal quote repair.
            literal_updates=[pair for pair in literal_updates if pair[0].id not in identity_ids]+identity_updates
            financial_updates=await asyncio.to_thread(financial_role_updates,content,pages,fields)
            financial_ids={old.id for old,new in financial_updates}
            literal_updates=[pair for pair in literal_updates if pair[0].id not in financial_ids]+financial_updates
        if literal_updates:
            saved = await repo.save_source_verification(filing, literal_updates, {})
            if not saved:
                return (await repo.get_filing(filing.id)) or filing, await repo.list_fields(filing.id)
            filing = saved
            by_id = {old.id:new for old,new in literal_updates}
            fields = [by_id.get(field.id, field) for field in fields]
            missing=[f for f in fields if _recoverable(f)]
            await repo.add_audit(AuditLog(filing_id=filing.id, event='stored_parser_source_evidence_recovered',
                message='Stored scalar source evidence and labelled roles re-evaluated against the original PDF; absent quotes remain informational.',
                details={'source_sha256':source_sha, 'recovered_rule_keys':[old.mapped_rule_key for old,new in literal_updates],
                    'literal_quote_count':sum(bool(new.source_text) for old,new in literal_updates),
                    'missing_quote_count':sum(not new.source_text for old,new in literal_updates)}))
        if not missing and not needs_roster and not period_fields and not kaiser_fields and not lincoln_fields:
            return filing, fields
        if (not getattr(filing.schedule_a_broker_roster,'reviewer_confirmation',None)
                and not any(v.validator.startswith('reviewer_') and v.status=='PASS' for r in filing.schedule_a_broker_rows for v in r.validation_results)
                and any(re.search(r'entire\s+account.*not\s+at\s+the\s+group\s+level',text,re.I) for _,text in pages)):
            from app.services.extractor import extract_bcbsma_commission_breakdown_broker_rows
            scoped=[row for page,text in pages for row in extract_bcbsma_commission_breakdown_broker_rows(text,page)]
            if scoped:
                # Repair the category role, but explicitly preserve the source's
                # unresolved allocation. This never attests a replacement list.
                from app.services.schedule_a_broker_roster import note_incomplete_source_roster
                scoped_result=NormalizedExtractionResult(provider='Stored labelled commission source',fields=[],schedule_a_broker_rows=scoped)
                note_incomplete_source_roster(scoped_result,'Account-wide commission allocation requires confirmation; it is not a fee.')
                scoped_result.schedule_a_broker_roster=source_roster_review(scoped,scoped_result.schedule_a_broker_roster)
                saved=await repo.save_source_verification(filing,[],{'schedule_a_broker_rows':scoped,'schedule_a_broker_roster':scoped_result.schedule_a_broker_roster})
                return (saved or filing),fields
        coverage, native_proof, independent, unbound_payment_mismatch = {}, None, None, False
        carried_disputed = None
        period_updates = []
        if ((needs_roster or period_fields or kaiser_fields or lincoln_fields) and not any(text.strip() for _, text in pages)
                and not any(v.validator.startswith('reviewer_') and v.status == 'PASS'
                    for row in filing.schedule_a_broker_rows for v in row.validation_results)):
            from app.services.schedule_a_payee_blocks import corroborated_scanned_payee_blocks
            from app.services.schedule_a_guardian_portal import corroborated_scanned_guardian_portal,guardian_portal_needs_second_read
            reads = list((evidence or {}).get('local_ocr_source_reads') or [])
            scanned = await asyncio.to_thread(corroborated_scanned_payee_blocks, content, reads)
            if scanned is None:
                scanned = await asyncio.to_thread(corroborated_scanned_guardian_portal, content, reads)
            if scanned is None:
                scanned = await asyncio.to_thread(corroborated_kaiser_statement, content, reads)
            needs_second = scanned is None and bool(reads) and (
                await asyncio.to_thread(guardian_portal_needs_second_read,content,reads)
                or await asyncio.to_thread(kaiser_needs_second_read,content,reads))
            if scanned is None and (not reads or needs_second):
                # Legacy scans can lack retained OCR entirely. Read the original
                # bytes locally; this does not reupload or contact a provider.
                from app.services.extractor import extract_image_only_pdf_ocr_pages
                from pypdf import PdfReader
                from io import BytesIO
                if 1 <= len(PdfReader(BytesIO(content)).pages) <= 20:
                    fresh_reads=[]
                    await asyncio.to_thread(extract_image_only_pdf_ocr_pages, content, source_reads=fresh_reads)
                    reads=fresh_reads or reads
                    scanned = await asyncio.to_thread(corroborated_scanned_payee_blocks, content, reads)
                    if scanned is None:
                        scanned = await asyncio.to_thread(corroborated_scanned_guardian_portal, content, reads)
                    if scanned is None:
                        scanned = await asyncio.to_thread(corroborated_kaiser_statement, content, reads)
            if scanned is None:
                from app.services.schedule_a_lincoln_regions import corroborated_scanned_lincoln
                scanned = await asyncio.to_thread(corroborated_scanned_lincoln, content, reads)
            if reads:
                evidence = dict(evidence or {'document_worksheet_summaries': [], 'extraction_stages': []})
                evidence['local_ocr_source_reads'] = reads
            if scanned is not None:
                if _source_identity_matches(fields, scanned[2]):
                    _, independent, coverage, native_proof = scanned
                    period_updates = (_recover_period_roles(fields, scanned, source_sha)
                        + kaiser_scalar_updates(fields, scanned, source_sha)
                        + lincoln_primary_updates(fields, scanned, source_sha))
        if ((needs_roster or kaiser_fields) and any(text.strip() for _, text in pages)
                and any(re.search(r'Kaiser Foundation Health Plan', text, re.I) for _, text in pages)
                and not any(v.validator.startswith('reviewer_') and v.status == 'PASS'
                    for row in filing.schedule_a_broker_rows for v in row.validation_results)):
            complete = await asyncio.to_thread(corroborated_kaiser_statement, content)
            if complete is not None and _source_identity_matches(fields, complete[2]):
                _, independent, coverage, native_proof = complete
                period_updates = kaiser_scalar_updates(fields, complete, source_sha)
                evidence = dict(evidence or {'document_worksheet_summaries': [], 'extraction_stages': []})
        from app.services.schedule_a_three_column_payments import corroborated_grid, apply_compensation_grid
        three_column_proof = await asyncio.to_thread(corroborated_grid, content, pages, (evidence or {}).get('local_ocr_source_reads')) if needs_roster else None
        if not evidence:
            # Old traces without a hash cannot act as a corroborating read.
            # Establish a NEW proof from two separate native source readers.
            from app.services.schedule_a_closed_source import closed_native_roster
            if three_column_proof:
                _, grid, coverage, native_proof = three_column_proof
                independent, closed_rows = grid.rows, grid.rows
            else:
                independent = await asyncio.to_thread(extract_schedule_a_broker_rows_from_document, content, document['file_name'], page_coverage=coverage)
                closed_rows, native_proof = await asyncio.to_thread(closed_native_roster, content, pages, coverage)
            if native_proof is None:
                from app.services.schedule_a_carried_benefit_grid import corroborated_unreconciled_benefit_grid
                carried_disputed = await asyncio.to_thread(corroborated_unreconciled_benefit_grid,content,pages,coverage)
                if carried_disputed:
                    independent=carried_disputed
                from app.services.schedule_a_native_brokers import printed_payment_totals
                if printed_payment_totals(independent) is None:
                    return filing, fields
                unbound_payment_mismatch = True
            else:
                independent = closed_rows
            evidence = {'document_worksheet_summaries': [], 'extraction_stages': []}
        recovered = {f.field_name: f for f in statement_identity_fields(pages)}
        widgets, _ = await asyncio.to_thread(extract_schedule_a_acroform, content)
        recovered.update({f.field_name: f for f in widgets if f.field_name in IDENTITY_KEYS.values()})
        updates = period_updates
        for field in missing:
            native = recovered.get(IDENTITY_KEYS[field.mapped_rule_key])
            if native:
                after = field.model_copy(update={'value': native.value, 'proposed_value': native.value,
                    'status': ExtractedFieldStatus.MATCHED, 'confidence': native.confidence,
                    'page': native.page, 'source_text': native.source_text, 'updated_at': datetime.utcnow(),
                    'status_reason': 'Recovered from explicit carrier identity labels in the hash-verified stored Schedule A PDF.'}, deep=True)
                updates.append((field, after))
        values = {}
        source_summaries = evidence.get('document_worksheet_summaries')
        if needs_roster and isinstance(source_summaries, list):
            final = next((stage for stage in reversed(evidence.get('extraction_stages', []))
                if stage.get('stage') == 'final_normalized'), {})
            result = NormalizedExtractionResult(provider='Stored source verification',
                fields=[NormalizedExtractionField.model_validate(f) for f in final.get('fields', [])],
                schedule_a_broker_rows=[r.model_copy(deep=True) for r in filing.schedule_a_broker_rows],
                schedule_a_broker_roster=roster.model_copy(deep=True) if roster else None,
                schedule_a_worksheet_summaries=source_summaries,
                raw=dict(evidence))
            grid_proof = three_column_proof
            grid_repaired = False
            if grid_proof and apply_compensation_grid(result, grid_proof[0]):
                grid_repaired = True
                _, grid, coverage, native_proof = grid_proof
                independent = grid.rows
                result.schedule_a_broker_rows=[r.model_copy(deep=True) for r in grid.rows]
                from app.services.schedule_a_broker_source_repair import set_corroborated_totals
                set_corroborated_totals(result,grid.rows,corroboration='two source reads of all three payment columns; recipient-address and page-coverage review remain separate')
            if independent is None:
                independent = await asyncio.to_thread(extract_schedule_a_broker_rows_from_document, content, document['file_name'],
                    page_coverage=coverage, retained_ocr_source_reads=evidence.get('local_ocr_source_reads'))
            if native_proof is None:
                from app.services.schedule_a_closed_source import closed_native_roster
                closed_rows, native_proof = await asyncio.to_thread(closed_native_roster, content, pages, coverage)
                if native_proof is not None:
                    independent = closed_rows
            if native_proof is None:
                from app.services.schedule_a_carried_benefit_grid import corroborated_unreconciled_benefit_grid
                if carried_disputed is None:
                    carried_disputed = await asyncio.to_thread(corroborated_unreconciled_benefit_grid,content,pages,coverage)
                if carried_disputed:
                    independent=carried_disputed
                    unbound_payment_mismatch=True
                    result.raw['carried_benefit_source_total_discrepancy']=True
            result.raw['independent_source_page_coverage'] = coverage
            from app.services.schedule_a_broker_roster import separate_service_provider_disclosures
            separate_service_provider_disclosures(result, pages)
            from app.services.schedule_a_broker_source_repair import repair_source_rows
            if unbound_payment_mismatch and not any(v.validator.startswith('reviewer_') and v.status == 'PASS'
                    for row in result.schedule_a_broker_rows for v in row.validation_results):
                # This is review-only recovery of an explicit source mismatch,
                # never independent corroboration or permission to replace.
                result.schedule_a_broker_rows = [row.model_copy(deep=True) for row in independent]
            if native_proof is not None:
                from app.services.schedule_a_broker_source_repair import set_corroborated_totals
                protected_rows = any(v.validator.startswith('reviewer_') and v.status == 'PASS'
                    for row in result.schedule_a_broker_rows for v in row.validation_results)
                if not protected_rows:
                    result.schedule_a_broker_rows = [r.model_copy(deep=True) for r in independent]
                set_corroborated_totals(result, independent, corroboration='two independent complete recipient reads and their reconciled labelled payment cells')
                repaired = not protected_rows
            else:
                repaired = repair_source_rows(result, independent) or unbound_payment_mismatch or grid_repaired
            # A payee/producer identifier accidentally mapped into org code is
            # a role error, not an explicit unsupported organization code.
            # Confirm the role across complete reads of these exact source bytes.
            from app.services.extractor import _broker_page_coverage
            from app.services.schedule_a_broker_source_repair import repair_identifier_organization_codes
            count=coverage.get('page_count');packets=[]
            if count and len(pages)==count and all(p['readable'] for p in _broker_page_coverage(pages)):
                packets.append(pages)
            retained=evidence.get('local_ocr_source_reads') or []
            for mode in {read.get('psm') for read in retained}:
                packet=sorted((read['page'],read['text']) for read in retained if read.get('psm')==mode
                    and read.get('source_sha256')==source_sha and type(read.get('page')) is int and isinstance(read.get('text'),str))
                if count and [p for p,_ in packet]==list(range(1,count+1)) and all(p['readable'] for p in _broker_page_coverage(packet)):
                    packets.append(packet)
            repaired=repair_identifier_organization_codes(result.schedule_a_broker_rows,packets) or repaired
            from app.services.schedule_a_broker_validation import hold_invalid_source_organization_codes, hold_invalid_source_zip_codes
            for rows in (result.schedule_a_broker_rows, independent):
                hold_invalid_source_organization_codes(rows)
                hold_invalid_source_zip_codes(rows)
            result.schedule_a_broker_rows = apply_address_policy(result.schedule_a_broker_rows)
            if native_proof is None:
                attest_source_broker_roster(result, independent, source_sha)
            else:
                attest_source_broker_roster(result, independent, source_sha, native_proof=native_proof)
            checked = source_roster_review(result.schedule_a_broker_rows, result.schedule_a_broker_roster)
            if checked.mode == 'REPLACE' or repaired or (filing.schedule_a_broker_roster is not None and filing.schedule_a_broker_roster != checked):
                values = {'schedule_a_broker_rows': result.schedule_a_broker_rows, 'schedule_a_broker_roster': checked}
            # Keep displayed section totals synchronized only with the separately
            # corroborated category sums, never with unverified nearby numbers.
            for native in result.fields:
                if not native.source_text or not native.source_text.startswith('Verified sum of full labelled recipient payment columns;'):
                    continue
                field = next((f for f in fields if f.form_type and str(f.form_type) in {'SCHEDULE_A', 'FormType.SCHEDULE_A'}
                    and (f.mapped_label or f.source_field_name) == native.field_name), None)
                if field:
                    from app.services.schedule_a_broker_source_repair import verified_payment_total_update
                    after = verified_payment_total_update(field, native)
                    if after and field.model_dump(exclude={'updated_at'}) != after.model_dump(exclude={'updated_at'}):
                        updates.append((field, after))
            # Withdraw summaries made under an older, weaker automatic proof
            # when the current source cannot corroborate the complete amounts.
            # User corrections and explicit Keep Current choices are protected.
            verified = {f.field_name for f in result.fields if f.source_text and f.source_text.startswith(
                'Verified sum of full labelled recipient payment columns;')}
            originals = {f.get('field_name'): f for f in final.get('fields', [])}
            from app.services.schedule_a_native_brokers import printed_payment_totals
            printed = printed_payment_totals(independent)
            for field in fields:
                label = field.mapped_label or field.source_field_name
                owned = (str(field.source_text or '').startswith('Verified sum of full labelled recipient payment columns;')
                    or str(field.status_reason or '').startswith('SOURCE_RECOVERY_PENDING:'))
                printed_value = (format(printed[0 if str(label).startswith('3b.') else 1],'f')
                    if printed is not None and str(label).startswith(('3b.','3c.')) else None)
                wrong_printed_value = printed_value is not None and _money(field.value) != _money(printed_value)
                if ((not owned and not wrong_printed_value) or label in verified or not str(label).startswith(('3b.', '3c.'))
                        or _reviewer_owned(field)):
                    continue
                native = originals.get(label) or {}
                value = printed_value if printed_value is not None else (native.get('value') if native.get('value') is not None else field.value)
                reason = 'SOURCE_RECOVERY_PENDING: payment totals require reconciliation against the complete source.'
                source_text = ('\n'.join(e.source_text for row in independent for e in row.evidence if e.source_text)
                    if printed_value is not None else native.get('source_text') or field.source_text)
                if field.value == value and not field.proposed_value and field.status == ExtractedFieldStatus.LOW_CONFIDENCE and field.status_reason == reason:
                    continue
                updates.append((field, field.model_copy(update={'value':value,'proposed_value':'',
                    'confidence':0,'status':ExtractedFieldStatus.LOW_CONFIDENCE,
                    'source_text':source_text,'status_reason':reason,
                    'updated_at':datetime.utcnow()},deep=True)))
        if not updates and not values:
            return filing, fields
        saved = await repo.save_source_verification(filing, updates, values)
        if not saved:
            return (await repo.get_filing(filing.id)) or filing, await repo.list_fields(filing.id)
        await repo.add_audit(AuditLog(filing_id=filing.id, event='stored_schedule_a_source_verified',
            message='Stored PDF evidence recovered without reupload or manual broker approval.',
            details={'source_sha256': source_sha, 'recovered_rule_keys': [old.mapped_rule_key for old,new in updates],
                'broker_roster_verified': bool(values and values['schedule_a_broker_roster'].mode == 'REPLACE'),
                'broker_mapping_recovered': bool(values), 'broker_count': len(saved.schedule_a_broker_rows)}))
        by_id = {old.id: new for old,new in updates}
        return saved, [by_id.get(f.id, f) for f in fields]
    except Exception as exc:
        # Optional recovery cannot authorize a replacement or break ordinary review.
        logger.warning('Stored Schedule A verification unavailable for %s (%s)', filing.id, type(exc).__name__)
        return filing, fields
