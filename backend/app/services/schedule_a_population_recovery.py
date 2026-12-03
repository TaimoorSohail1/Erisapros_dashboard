"""Recover a labelled covered-population column from two original source reads."""
from datetime import datetime
from io import BytesIO
import re

from app.models import ExtractedFieldStatus,NormalizedExtractionField,SourceEvidence
from app.services.schedule_a_lives_column import lives_column_selections,beginning_ending_counts


def population_candidate(field):
    pairs=beginning_ending_counts(field.source_text or '')
    wrong_period=bool(pairs and any(str(field.value).replace(',','').strip()!=end for _,end in pairs))
    return (field.mapped_rule_key=='schedule_a_part_i_1e_persons_covered_end_of_policy_year'
        and field.status not in {ExtractedFieldStatus.EDITED,ExtractedFieldStatus.IGNORED}
        and not field.keep_current_context and not re.search(r'reviewer|manual|marked missing|user',field.status_reason or '',re.I)
        and field.proposed_value in ('',field.value)
        and not any(v.status=='PASS' and re.search(r'client[- ]approved|the client approved',v.reason or '',re.I) for v in field.validation_results)
        and (wrong_period or any(v.status=='ERROR' and v.validator in {'source_value_conflict','persons_covered_semantics','candidate_conflict'}
            for v in field.validation_results)))


def independent_population_pages(content):
    import pdfplumber
    from app.services.schedule_a_pdf_source import source_page
    with pdfplumber.open(BytesIO(content)) as pdf:
        return [(i+1,source_page(p).extract_text(layout=True) or '') for i,p in enumerate(pdf.pages)]


def population_updates(content,pages,fields):
    candidates=[f for f in fields if population_candidate(f)]
    if not candidates:return []
    from app.services.schedule_a_semantic_layer import SemanticDocument
    if len(SemanticDocument.from_page_texts(pages).groups)>1:return []
    native=lives_column_selections(pages)
    if not native or any(s.ambiguous for s in native):return []
    physical=lives_column_selections(independent_population_pages(content))
    signature=lambda selections:sorted(set((s.page,s.value,s.counts,s.contracts) for s in selections))
    if not physical or any(s.ambiguous for s in physical) or signature(native)!=signature(physical):return []
    if len({s.value for s in native})!=1:return []
    selected=native[0]
    from app.services.schedule_a_extraction_pipeline import (
        _validate_source_evidence,_validate_candidate_consistency,_validate_persons_covered_semantics,_validate_field)
    updates=[]
    for field in candidates:
        source=NormalizedExtractionField(field_name=field.mapped_label or field.source_field_name,value=selected.value,
            candidate_values=[selected.value],page=selected.page,source_text=selected.source_text,confidence=.99,
            evidence=[SourceEvidence(provider='Schedule A covered-lives column',page=selected.page,source_text=selected.source_text)])
        checks=[*_validate_field(source),_validate_source_evidence(source),_validate_candidate_consistency(source),_validate_persons_covered_semantics(source)]
        if any(c.status=='ERROR' for c in checks):continue
        replaced={'source_evidence','source_value_conflict','candidate_conflict','persons_covered_semantics','persons_covered'}
        validations=[v for v in field.validation_results if v.validator not in replaced]+checks
        blocked=any(v.status=='ERROR' for v in validations)
        updates.append((field,field.model_copy(update={'value':selected.value,'proposed_value':'' if blocked else selected.value,
            'page':selected.page,'source_text':selected.source_text,'confidence':max(field.confidence,.99),
            'validation_results':validations,'status':ExtractedFieldStatus.LOW_CONFIDENCE if blocked else ExtractedFieldStatus.MATCHED,
            'status_reason':field.status_reason if blocked else 'Covered-population column verified against two source readers; participants and explanatory factors excluded.',
            'updated_at':datetime.utcnow()},deep=True)))
    return updates
