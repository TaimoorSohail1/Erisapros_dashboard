"""Provider recipient codes require their own source column, not name tokens."""
import asyncio
import copy
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app.config import Settings
from app.models import DocumentType, FormType, NormalizedExtractionResult, ScheduleABrokerRow
from app.services import extractor
from app.services.field_rules import DEFAULT_FIELD_RULES
from app.services.mapping import map_extraction_to_rules
from app.services.xml_builder import schedule_a_broker_update_values
from app.services.schedule_a_organization_source import reconcile_source_name_tokens


def extract_provider_name_suffix(monkeypatch, *, suffix='LLC', source_code=None,
                                 provider_code=None, bound=True, provider_overrides=None, empty_local=False,
                                 source_code_label='Organization Code'):
    name = 'Different Advisory (NY) ' + suffix
    clean = f'''INSURANCE DATA FOR SCHEDULE A (FORM 5500)
1. NAME OF CARRIER, SERVICE OR OTHER ORGANIZATION:
First Unum Life Insurance Company
TAX ID: 123456789 NAIC: 12345
2. CONTRACT NUMBER: 009876
3. APPROXIMATE NUMBER OF PERSONS COVERED AT END OF POLICY YEAR: 57
4. DATE FOR PERIOD: FROM 01-01-2025 TO 01-01-2026
5. INSURANCE FEES AND COMMISSION INFORMATION:
NAME AND ADDRESS OF SALES ADDITIONAL
EACH SOLICITING AGENT COMMISSION FEES COMPENSATION
OR BROKER RECEIVING PAID PAID PAID
COMPENSATION:
{name} 1,234.56 .00 .00
PO Box 2100
Mineola NY 11501
6. COVERAGE/BENEFITS PROVIDED: DBL
7. NON-PARTICIPATING CONTRACTS (PREMIUMS):
(A) TOTAL PREMIUM OR SUBSCRIPTION CHARGES PAID TO CARRIER $12,345.67
(B) PREMIUMS DUE AND UNPAID AT END OF THE PLAN YEAR $100.25
(C) IF THE CARRIER INCURRED SPECIFIC COSTS IN CONNECTION WITH THE CONTRACT
REPORT AMOUNT .00
'''
    if source_code is not None:
        clean = clean.replace('6. COVERAGE', f'{source_code_label}: {source_code}\n6. COVERAGE')
    # Reproduce the scanned document's local OCR failure without broadening
    # the parser to guess that an unreadable -00 additional amount means zero.
    local = clean.replace('1,234.56 .00 .00', '1,234.56 .00 -00').replace(
        '\nMineola NY 11501', '').replace('5. INSURANCE FEES', 'Mineola NY 11501\n5. INSURANCE FEES')
    data, filename = local.encode(), 'different-unum.txt'
    if empty_local:
        data = b''
    document = {'documentId': 'qa-document', 'bucketId': 123, 'fileName': filename, 'status': 'complete',
                'sourceUrl': 'https://qa.invalid/current-document'}
    receipt = {'ingest': {'processId': 'qa-process', 'status': 'complete',
                         'progress': {'complete': {'documents': [document]}}}}
    structured = {'broker_rows': [{'name': name, 'address_line_1': 'PO Box 2100',
        'city': 'Mineola', 'state': 'NY', 'zip_code': '11501',
        'commission_total': '1234.56', 'fee_total': '0',
        'organization_code': provider_code if provider_code is not None else suffix}]}
    structured['broker_rows'][0].update(provider_overrides or {})
    xray = {'fileName': filename, 'sourceUrl': document['sourceUrl'] if bound else 'https://qa.invalid/other-document',
            'chunks': [{'pageNumbers': [1], 'text': clean}]}

    class Provider:
        def __init__(self, **kwargs):
            pass

        def ingest(self, **kwargs):
            assert Path(kwargs['documents'][0].file_path).read_bytes() == data
            return SimpleNamespace(model_dump=lambda **kwargs: copy.deepcopy(receipt))

    def respond(request):
        path = request.url.path
        if '/document/extract/' in path:
            return httpx.Response(200, json=structured)
        if '/document/xray/' in path:
            return httpx.Response(200, json=xray)
        if '/ingest/documents/' in path:
            return httpx.Response(200, json={'documents': [document]})
        if path.endswith('/ingest/qa-process'):
            return httpx.Response(200, json=receipt)
        raise AssertionError('Unexpected provider request: ' + path)

    client = httpx.AsyncClient
    monkeypatch.setattr(extractor.httpx, 'AsyncClient', lambda *a, **kw:
                        client(*a, **{**kw, 'transport': httpx.MockTransport(respond)}))
    monkeypatch.setattr(extractor, 'GroundX', Provider)
    settings = Settings(_env_file=None, groundx_api_key='test-placeholder', groundx_bucket_id=123,
        eyelevel_api_key=None, eyelevel_extract_url=None, mongodb_uri=None, ftwlink_key_id=None,
        s3_bucket_name=None, schedule_a_canonical_validation_enabled=True,
        schedule_a_canonical_validation_shadow_enabled=False)
    monkeypatch.setattr(extractor, 'get_settings', lambda: settings)
    return asyncio.run(extractor.ExtractionService(DEFAULT_FIELD_RULES).extract_schedule_a(data, filename))


@pytest.mark.parametrize('suffix', ['LLC', 'LL', 'Inc'])
def test_current_document_name_suffix_is_not_a_printed_recipient_code(monkeypatch, suffix):
    result = extract_provider_name_suffix(monkeypatch, suffix=suffix)
    row = result.schedule_a_broker_rows[0]
    assert row.organization_code == '3' and row.organization_code_defaulted
    assert row.decision == 'AUTOMATIC'
    field = next(f for f in result.fields if f.field_name.startswith('3e.'))
    assert field.value == '3' and field.decision == 'AUTOMATIC'
    mapped = map_extraction_to_rules('qa', result.fields, rules=DEFAULT_FIELD_RULES,
        form_type=FormType.SCHEDULE_A, source_document_type=DocumentType.SCHEDULE_A)
    code = next(f for f in mapped['fields'] if f.source_field_name.startswith('3e.'))
    assert code.proposed_value == '3'
    assert schedule_a_broker_update_values(result.schedule_a_broker_rows)['Code1'] == '3'
    assert result.raw['structured_outputs'][0]['broker_rows'][0]['organization_code'] == suffix
    assert result.raw['source_organization_code_reconciliations'][0]['rejected_provider_candidate'] == suffix


@pytest.mark.parametrize('code', ['LLC', 'ABC', '3', '6', '03'])
def test_explicit_source_code_is_not_erased_when_it_matches_or_conflicts_with_a_name_token(monkeypatch, code):
    result = extract_provider_name_suffix(monkeypatch, source_code=code, provider_code=code)
    row = result.schedule_a_broker_rows[0]
    assert row.organization_code == code and not row.organization_code_defaulted
    assert not result.raw.get('source_organization_code_reconciliations')
    if code.isalpha():
        assert row.decision == 'REVIEW_REQUIRED'
        assert any(v.validator == 'source_organization_code_shape' and v.status == 'ERROR'
                   for v in row.validation_results)


@pytest.mark.parametrize('label', ['Org. Code', 'Org Code', 'Organizational Code',
    'Organisation Code', 'Organisational Code', 'Organization\nCode', 'Org_Code', 'Org: Code', 'Org/Code'])
def test_explicit_code_labels_with_abbreviations_and_wrapping_still_prevent_defaulting(monkeypatch, label):
    result = extract_provider_name_suffix(monkeypatch, source_code='LLC', source_code_label=label)
    row = result.schedule_a_broker_rows[0]
    assert row.organization_code == 'LLC' and row.decision == 'REVIEW_REQUIRED'
    assert not result.raw.get('source_organization_code_reconciliations')


def test_other_documents_source_text_cannot_clear_the_unsupported_code(monkeypatch):
    result = extract_provider_name_suffix(monkeypatch, bound=False)
    row = result.schedule_a_broker_rows[0]
    assert row.organization_code == 'LLC' and row.decision == 'REVIEW_REQUIRED'
    assert not result.raw.get('source_organization_code_reconciliations')


def test_unbound_semantic_fallback_cannot_supply_the_no_code_source_proof(monkeypatch):
    result = extract_provider_name_suffix(monkeypatch, bound=False, empty_local=True)
    # Other existing adapters may propose their own values; this recovery must
    # not claim unbound fallback text as proof for rejecting a source code.
    assert not result.raw.get('source_organization_code_reconciliations')


@pytest.mark.parametrize('overrides', [
    {'address_line_1': 'PO Box 9999'},
    {'commission_total': '1234.57'},
    {'name': 'Another Advisory (NY) LLC'},
    {'zip_code': '11502'},
])
def test_name_token_correction_requires_exact_recipient_and_payment_evidence(monkeypatch, overrides):
    result = extract_provider_name_suffix(monkeypatch, provider_overrides=overrides)
    assert not result.raw.get('source_organization_code_reconciliations')
    assert any(row.organization_code == 'LLC' and row.decision == 'REVIEW_REQUIRED'
               for row in result.schedule_a_broker_rows)


@pytest.mark.parametrize('provider_code,expected_defaulted', [('LLC', True), ('3', False), ('ABC', False), (None, False)])
def test_merged_default_provenance_requires_the_original_provider_name_token(provider_code, expected_defaulted):
    pages = [(1, '''INSURANCE DATA FOR SCHEDULE A (FORM 5500)
First Unum Life Insurance Company
NAME AND ADDRESS OF SALES ADDITIONAL
EACH SOLICITING AGENT COMMISSION FEES COMPENSATION
OR BROKER RECEIVING PAID PAID PAID
Different Advisory LLC 125.25 .00 .00
PO Box 2100
Mineola NY 11501
6. COVERAGE/BENEFITS PROVIDED: DBL
''')]
    provider = ScheduleABrokerRow(name='Different Advisory LLC', address_line_1='PO Box 2100',
        city='Mineola', state='NY', zip_code='11501', commission_total='125.25', fee_total='0',
        organization_code=provider_code, confidence=.99)
    # A later adapter has the right scalar code but lost its blank-source marker.
    current = provider.model_copy(deep=True, update={'organization_code': '3'})
    result = NormalizedExtractionResult(provider='GroundX structured extract', fields=[],
        schedule_a_broker_rows=[current], raw={'extraction_stages': [{
            'stage': 'structured_provider_normalized', 'broker_rows': [provider.model_dump(mode='json')]}]})
    reconcile_source_name_tokens(result, extractor.extract_first_unum_broker_rows(pages), pages)
    assert result.schedule_a_broker_rows[0].organization_code_defaulted is expected_defaulted
    if expected_defaulted:
        assert result.raw['source_organization_code_reconciliations'][0]['rejected_provider_candidate'] == 'LLC'
    else:
        assert not result.raw.get('source_organization_code_reconciliations')


@pytest.mark.parametrize("header, fee, corrected", [
    ("Agent", "0.00", True),
    ("Org. Code", "0.00", False),
    ("Agent", "20.00", False),
])
def test_printed_agent_number_is_only_defaulted_when_complete_source_row_matches(header, fee, corrected):
    from app.models import NormalizedExtractionField
    from app.services.schedule_a_customer_rules import apply_customer_defaults
    from app.services.schedule_a_organization_source import reconcile_source_agent_numbers

    source = f"""Annual Policy Information Report
{header}  Name and Address of Each Recipient of  Amount of  Amount of  Purpose for
Number   Fees and/or Commissions               Commissions Paid  Fees Paid  Which Paid
ABC-010361Example Agency Inc                   $1,091.50   $ {fee}   Standard Commissions
800 EXAMPLE DR
ROCHESTER NY 14625"""
    result = NormalizedExtractionResult(
        provider="fixture",
        fields=[NormalizedExtractionField(field_name="3e. Organizational Code", value="ABC-010361")],
        schedule_a_broker_rows=[ScheduleABrokerRow(
            name="Example Agency Inc", address_line_1="800 EXAMPLE DR", city="ROCHESTER",
            state="NY", zip_code="14625", commission_total="1091.50", fee_total="0",
            organization_code="ABC-010361", source_page=2,
        )],
    )

    reconcile_source_agent_numbers(result, [(2, source)])
    apply_customer_defaults(result)

    assert result.schedule_a_broker_rows[0].organization_code == ("3" if corrected else "ABC-010361")
    assert result.schedule_a_broker_rows[0].organization_code_defaulted is corrected
    code = next(f for f in result.fields if f.field_name.startswith("3e."))
    assert code.value == ("3" if corrected else "ABC-010361")


@pytest.mark.parametrize("condition, corrected", [
    ("exact", True),
    ("printed code", False),
    ("wrong payee", False),
    ("different payment", False),
    ("fee column", False),
    ("multiple recipients", False),
])
def test_contract_column_correction_preserves_contract_and_broker_review(condition, corrected):
    from app.models import NormalizedExtractionField
    from app.services.schedule_a_customer_rules import apply_customer_defaults
    from app.services.schedule_a_organization_source import reconcile_source_contract_numbers

    contract = "1234567HNO"
    source = (
        "Contract or    (a) Name and address of the agents or brokers     (b) Amount of        (c) & (d) Fees Paid\n"
        "Identification    to whom commissions or fees were paid.         commissions paid    Amount  Purpose\n\n"
            + f"{contract}      EXAMPLE BENEFIT SERVICES".ljust(86 if condition == "fee column" else 69)
        + "$26,615.60\n     FINANCE SCOTTSDALE, AZ 85260"
    )
    if condition == "printed code":
        source += "\nOrganization Code: 1"
    row = ScheduleABrokerRow(
        name="OTHER ADVISORY FINANCE" if condition == "wrong payee" else "EXAMPLE BENEFIT SERVICES FINANCE",
        state="AZ", zip_code="85260", commission_total="10" if condition == "different payment" else "26615.60",
        fee_total="0", organization_code=contract, decision="REVIEW_REQUIRED",
    )
    result = NormalizedExtractionResult(
        provider="fixture", raw={},
        fields=[
            NormalizedExtractionField(field_name="3e. Organizational Code", value=contract),
            NormalizedExtractionField(field_name="1d. Contract/Policy Number", value=contract),
        ],
        schedule_a_broker_rows=[row, row.model_copy(deep=True)] if condition == "multiple recipients" else [row],
    )

    reconcile_source_contract_numbers(result, [(3, source)])
    apply_customer_defaults(result)

    assert result.fields[0].value == contract
    assert result.schedule_a_broker_rows[0].organization_code == ("3" if corrected else contract)
    code = next(f for f in result.fields if f.field_name.startswith("3e."))
    assert code.value == ("3" if corrected else contract)
    assert result.schedule_a_broker_rows[0].decision == "REVIEW_REQUIRED"
    assert result.schedule_a_broker_rows[0].source_page is None
    assert bool(result.raw.get("source_organization_code_reconciliations")) is corrected
