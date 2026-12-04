"""Recover a labelled covered-population column from two original source reads."""
from datetime import datetime
from io import BytesIO
import re

from app.models import ExtractedFieldStatus,NormalizedExtractionField,SourceEvidence,FormType,DocumentType
from app.services.schedule_a_lives_column import lives_column_selections,beginning_ending_counts,LivesColumnSelection

LEGACY_POPULATION_HOLD = ('Extraction requires review; automatic proposal withheld. '
    'Enrollment tiers or an explicit covered-lives total do not support this persons-covered value.')
ZERO_PREMIUM_HOLD = ('Source count is zero while premiums are reported. Retain zero; '
    'confirm any proposed replacement using a verified source, never an invented Form 5500 count.')
LITERAL_ENDING = re.compile(r'(?:approximate\s+number\s+of\s+)?(?:persons?|people|lives?)\s+covered\s+at\s+'
    r'(?:the\s+)?end\s+of\s+(?:the\s+)?(?:policy(?:\s+(?:or\s+)?contract)?|contract|plan)\s+year\s*:?\s*'
    r'(?P<count>\d+(?:,\d{3})*)(?![\d,.])',re.I)


def _legacy_population_hold(field):
    reasons = {LEGACY_POPULATION_HOLD}
    if str(field.value).strip() == '0':
        reasons.add('Extraction requires review; automatic proposal withheld. '+ZERO_PREMIUM_HOLD+'; '
            + LEGACY_POPULATION_HOLD.split('withheld. ',1)[1])
    return (field.status == ExtractedFieldStatus.LOW_CONFIDENCE
        and field.form_type == FormType.SCHEDULE_A and field.source_document_type == DocumentType.SCHEDULE_A
        and not field.validation_results and field.status_reason in reasons
        and bool(field.page and str(field.source_text or '').strip()))


def population_candidate(field):
    pairs=beginning_ending_counts(field.source_text or '')
    wrong_period=bool(pairs and any(str(field.value).replace(',','').strip()!=end for _,end in pairs))
    return (field.mapped_rule_key=='schedule_a_part_i_1e_persons_covered_end_of_policy_year'
        and field.status not in {ExtractedFieldStatus.EDITED,ExtractedFieldStatus.IGNORED}
        and not field.keep_current_context and not re.search(r'reviewer|manual|marked missing|user|client[- ]approved|the client approved',field.status_reason or '',re.I)
        and field.proposed_value in ('',field.value)
        and not any(v.status=='PASS' and re.search(r'client[- ]approved|the client approved',v.reason or '',re.I) for v in field.validation_results)
        and (wrong_period or _legacy_population_hold(field) or any(v.status=='ERROR' and (
            v.validator in {'source_value_conflict','persons_covered_semantics','candidate_conflict'}
            or (str(field.value).strip()=='0' and v.validator=='business_rule_confirmation' and v.reason==ZERO_PREMIUM_HOLD))
            for v in field.validation_results)))


def independent_population_pages(content):
    import pdfplumber
    from app.services.schedule_a_pdf_source import source_page
    with pdfplumber.open(BytesIO(content)) as pdf:
        return [(i+1,source_page(p).extract_text(layout=True) or '') for i,p in enumerate(pdf.pages)]


def population_updates(content,pages,fields):
    candidates=[f for f in fields if population_candidate(f)]
    if not candidates:return []
    if sum(f.mapped_rule_key=='schedule_a_part_i_1e_persons_covered_end_of_policy_year' for f in fields)>1:return []
    from app.services.schedule_a_semantic_layer import SemanticDocument
    if len(SemanticDocument.from_page_texts(pages).groups)>1:return []
    native=lives_column_selections(pages)
    literal = not native
    if literal:
        native=_literal_ending_selections(pages)
    if not native or any(s.ambiguous for s in native):return []
    independent=independent_population_pages(content)
    physical=_literal_ending_selections(independent) if literal else lives_column_selections(independent)
    signature=lambda selections:sorted(set((s.page,s.value,s.counts,s.contracts) for s in selections))
    if not physical or any(s.ambiguous for s in physical) or signature(native)!=signature(physical):return []
    if len({s.value for s in native})!=1:return []
    selected=native[0]
    if literal:
        import pdfplumber
        # Native words alone cannot resolve competing population information
        # inside an unread image on the same source page.
        with pdfplumber.open(BytesIO(content)) as pdf:
            if any(pdf.pages[s.page-1].images for s in native):return []
    from app.services.schedule_a_extraction_pipeline import (
        _validate_source_evidence,_validate_candidate_consistency,_validate_persons_covered_semantics,_validate_field)
    updates=[]
    for field in candidates:
        zero_hold=any(v.validator=='business_rule_confirmation' and v.status=='ERROR'
            and v.reason==ZERO_PREMIUM_HOLD for v in field.validation_results)
        if (literal or _legacy_population_hold(field) or zero_hold) and str(field.value).strip()!=selected.value:continue
        source=NormalizedExtractionField(field_name=field.mapped_label or field.source_field_name,value=selected.value,
            candidate_values=[selected.value],page=selected.page,source_text=selected.source_text,confidence=.99,
            evidence=[SourceEvidence(provider='Schedule A literal ending population' if literal else 'Schedule A covered-lives column',page=selected.page,source_text=selected.source_text)])
        checks=[*_validate_field(source),_validate_source_evidence(source),_validate_candidate_consistency(source),_validate_persons_covered_semantics(source)]
        if any(c.status=='ERROR' for c in checks):continue
        replaced={'source_evidence','source_value_conflict','candidate_conflict','persons_covered_semantics','persons_covered'}
        validations=[v for v in field.validation_results if v.validator not in replaced
            and not (str(field.value).strip()==selected.value=='0' and v.validator=='business_rule_confirmation'
                     and v.reason==ZERO_PREMIUM_HOLD)]+checks
        blocked=any(v.status=='ERROR' for v in validations)
        updates.append((field,field.model_copy(update={'value':selected.value,'proposed_value':'' if blocked else selected.value,
            'page':selected.page,'source_text':selected.source_text,'confidence':max(field.confidence,.99),
            'validation_results':validations,'status':ExtractedFieldStatus.LOW_CONFIDENCE if blocked else ExtractedFieldStatus.MATCHED,
            'status_reason':field.status_reason if blocked else ('Ending covered-population label verified against two source readers; extracted value retained.' if literal else 'Covered-population column verified against two source readers; participants and explanatory factors excluded.'),
            'updated_at':datetime.utcnow()},deep=True)))
    return updates


def _literal_ending_selections(pages):
    selections=[]
    for page,text in pages:
        flat=re.sub(r'\s+',' ',text)
        for match in LITERAL_ENDING.finditer(flat):
            count=match['count'].replace(',','')
            selections.append(LivesColumnSelection(count,page,0,match[0],(count,),()))
    return selections
