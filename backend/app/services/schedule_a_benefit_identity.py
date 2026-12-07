"""Read carrier and master-contract roles without confusing coverage counts."""
from datetime import datetime
import hashlib
from io import BytesIO
import re

from app.models import (DocumentType,ExtractedFieldStatus,FormType,
    NormalizedExtractionField,SourceEvidence)
from app.services.schedule_a_carried_benefit_grid import _one,_policy,_coverage,_certification_images

LABELS={
    'schedule_a_part_i_1a_name_of_insurance_company':'1a. Name of Insurance Company',
    'schedule_a_part_i_1b_insurance_carrier_ein':'1b. Insurance Carrier EIN',
    'schedule_a_part_i_1c_naic_code':'1c. NAIC Code',
    'schedule_a_part_i_1d_contract_policy_number':'1d. Contract/Policy Number',
    'schedule_a_part_i_1e_persons_covered_end_of_policy_year':'1e. Persons Covered (End of Policy Year)',
    'schedule_a_part_i_1f_policy_year_beginning_date':'1f. Policy Year Beginning Date',
    'schedule_a_part_i_1g_policy_year_ending_date':'1g. Policy Year Ending Date',
    'schedule_a_part_iii_10a_total_premiums_or_subscription_charges_paid_to_carrier':'10a. Total premiums or subscription charges paid to carrier',
}
LEGACY_REASON='Extraction requires review; automatic proposal withheld. Multiple source candidates disagree for this field.'
LEGACY_MISSING_QUOTE=('Extraction requires review; automatic proposal withheld. '
    'Automatic extraction requires a source page and source text that supports the extracted value.')
LEGACY_COLUMN_HOLD=('Extraction requires review; automatic proposal withheld. '
    'Covered-lives column positions, contracts or row counts are ambiguous; review its count.')
REPLACED={'candidate_conflict','source_evidence','source_value_conflict',
    'carrier_name','carrier_ein','naic','contract_identifier','complete_native_policy_identity',
    'persons_covered_semantics','persons_covered','lives_covered_column_ambiguous'}


def _legacy_role_hold(field):
    prefix='Extraction requires review; automatic proposal withheld. '
    reason=str(field.status_reason or '')
    carrier=field.mapped_rule_key=='schedule_a_part_i_1a_name_of_insurance_company'
    if carrier and reason=='Sanity check: Value looks like table header or layout text captured by mistake, not a real name.':return True
    if not reason.startswith(prefix):return False
    allowed={LEGACY_REASON[len(prefix):],LEGACY_MISSING_QUOTE[len(prefix):],
        'The available source text disagrees with the extracted value.'}
    if carrier:allowed.add('Value looks like narrative, a table row, or another non-carrier value.')
    if field.mapped_rule_key=='schedule_a_part_i_1e_persons_covered_end_of_policy_year':
        allowed.update({LEGACY_COLUMN_HOLD[len(prefix):],
            'Enrollment tiers or an explicit covered-lives total do not support this persons-covered value.'})
    remaining=reason[len(prefix):]
    # A known message can contain its own semicolon ("ambiguous; review its
    # count"). Match whole messages before consuming the joining separator.
    while remaining:
        matches=[text for text in allowed if remaining==text or remaining.startswith(text+'; ')]
        if not matches:return False
        matched=max(matches,key=len)
        remaining=remaining[len(matched):]
        if not remaining:return True
        remaining=remaining[2:]
    return False


def _labelled_identity(pages):
    if [n for n,_ in pages]!=[1,2]:return None
    main,financial=pages[0][1],pages[1][1]
    if (not re.search(r'GROUP\s+INSURANCE\s+INFORMATION\s+REPORT',main,re.I)
            or not re.search(r'Form\s+5500\s+Schedule\s+A',main,re.I)
            or re.search(r'\bSchedule\s+C\b',main+'\n'+financial,re.I)):return None
    policy_label=_one(r'Policies\s+covered\s+by\s+this\s+report\s*:',main)
    part=_one(r'^\s*PART\s+I\s*$',main)
    end=_one(r'\b2\.\s*Insurance\s+fees\s+and\s+commissions',main)
    if any(x is None for x in (policy_label,part,end)) or not policy_label.end()<part.start()<end.start():return None
    lines=[x for x in main[policy_label.end():part.start()].splitlines() if x.strip()]
    second=[x for x in financial.splitlines() if x.strip()]
    if len(lines)!=1 or not second:return None
    policy=_policy(lines[0])
    if not policy or _policy(second[0])!=policy or not _coverage(main[part.end():end.start()]):return None
    carrier=_one(r'Name\s+of\s+Insurance\s+Carrier\s*:\s*\(a\)\s*'
        r'(?P<name>[^\n:()]{2,120}?)\s*\(b\)\s*EIN\s*:\s*(?P<ein>\d{2}-\d{7})\s*'
        r'\(c\)\s*NAIC\s+Code\s*:\s*(?P<naic>\d{5})(?!\d)',main)
    if carrier is None or len(re.findall(r'Name\s+of\s+Insurance\s+Carrier\s*:',main,re.I))!=1:return None
    name=re.sub(r'\s+',' ',carrier['name']).strip()
    from app.services.extractor import is_probable_person_or_entity_name
    if not is_probable_person_or_entity_name(name):return None
    certification=_one(r'CERTIFICATION\s*:',financial)
    if certification is None or not _one(r'^\s*PART\s+III\s*$',financial):return None
    certified=financial[certification.end():]
    if _one(r'^\s*'+r'\s+'.join(map(re.escape,name.split()))+r'\s*$',certified) is None:return None
    for label,key,pattern in [('EIN','ein',r'\d{2}-\d{7}'),(r'NAIC(?:\s+Code)?','naic',r'\d{5}')]:
        a=_one(r'\b'+label+r'\s*:\s*('+pattern+r')(?!\d)',main)
        b=_one(r'\b'+label+r'\s*:\s*('+pattern+r')(?!\d)',financial)
        if a is None or b is None or a[1]!=b[1] or a[1]!=carrier[key]:return None
    footer=_one(r'Premiums\s+due\s+and\s+unpaid\s+at\s+end\s+of\s+the\s+plan\s+year\s+'
        r'on\s+Contract\s+Number\s+([A-Z0-9/-]+)(?![A-Z0-9/-])',financial)
    if footer is None or footer[1].casefold()!=policy[1]:return None
    # Compare exact source spelling, not a current FTW value or an inferred suffix.
    contract=re.fullmatch(r'\s*(.+?)\s{2,}([A-Z0-9][A-Z0-9/-]+)\s*',lines[0],re.I)[2]
    values=[name,carrier['ein'],carrier['naic'],contract]
    quotes=[carrier[0]]*3+[policy_label[0]+'\n'+lines[0]+'\n'+footer[0]]
    return policy,values,quotes


def _corroborated_benefit_identity(content,pages):
    from app.services.schedule_a_lettered_coverage import lettered_coverage_identity
    lettered=lettered_coverage_identity(content,pages)
    if lettered:return lettered
    from app.services.schedule_a_policy_pair_cells import native_policy_pair_dates
    pair=native_policy_pair_dates(content,pages)
    if pair:return pair
    from app.services.schedule_a_aflac_population import earnings_report_group_roles
    aflac=earnings_report_group_roles(content,pages)
    if aflac:return aflac
    from app.services.schedule_a_nva_population import nva_population
    population=nva_population(content,pages)
    if population:return population
    from app.services.schedule_a_sunlife_period import sunlife_policy_period
    period=sunlife_policy_period(content,pages)
    if period:return period
    from app.services.schedule_a_parallel_identity import parallel_packet_identity
    parallel=parallel_packet_identity(content,pages)
    if parallel:return parallel
    packet=re.sub(r'\s+',' ', ' '.join(text for _,text in pages))
    if re.search(r'Hartford',packet,re.I) and re.search(r'Annual Statement of Premiums and Producer Compensation',packet,re.I):
        from app.services.schedule_a_hartford_policy_cells import read_hartford_policy_cells
        optical=read_hartford_policy_cells(content)
        if optical:return optical
    from app.services.schedule_a_annual_report import annual_report_identity
    annual=annual_report_identity(content,pages)
    if annual:return annual
    from app.services.schedule_a_role_labelled_letter import insurance_letter_identity
    letter=insurance_letter_identity(content,pages)
    if letter:return letter
    # Established statement readers account for detailed benefit tables that
    # can supersede a placeholder count in a generic Part I grid.
    from app.services.schedule_a_policy_count_cells import native_policy_count
    count=native_policy_count(content,pages,include_identity=True)
    if count:return count
    selected=_labelled_identity(pages)
    if selected is None:return []
    import pdfplumber
    from app.services.schedule_a_pdf_source import source_page
    with pdfplumber.open(BytesIO(content)) as document:
        if _certification_images(document) is None:return []
        physical=[(i+1,source_page(p).extract_text(layout=True,x_density=2,y_density=3) or '')
            for i,p in enumerate(document.pages)]
    other=_labelled_identity(physical)
    if other is None or selected[:2]!=other[:2]:return []
    from app.services.schedule_a_closed_source import native_source_words_agree
    if not native_source_words_agree(content,len(pages)):return []
    return [NormalizedExtractionField(field_name=label,value=value,candidate_values=[value],confidence=.99,
        page=1,source_text=quote,evidence=[SourceEvidence(provider='Two native Schedule A identity-role reads',page=1,source_text=quote)])
        for label,value,quote in zip(LABELS.values(),selected[1],selected[2])]


def corroborated_benefit_identity(content,pages):
    from app.services.schedule_a_native_carrier import native_primary_carrier
    primary=native_primary_carrier(content,pages)
    if not primary:
        from app.services.schedule_a_labelled_carrier import labelled_primary_carrier
        primary=labelled_primary_carrier(content,pages)
    fields=_corroborated_benefit_identity(content,pages)
    if not primary:return fields
    names={f.field_name for f in primary}
    # A competing complete role reader is evidence of ambiguity, not a vote.
    if any(f.field_name in names and f.value!=primary[0].value for f in fields):
        return [f for f in fields if f.field_name not in names]
    return primary+[f for f in fields if f.field_name not in names]


def benefit_identity_candidate(field):
    from app.services.schedule_a_source_verification import _reviewer_owned
    from app.services.schedule_a_population_recovery import population_candidate
    return (field.mapped_rule_key in LABELS and field.form_type==FormType.SCHEDULE_A
        and field.source_document_type==DocumentType.SCHEDULE_A and not _reviewer_owned(field)
        and field.proposed_value in ('',field.value)
        and (field.status==ExtractedFieldStatus.MATCHED
            or (field.status==ExtractedFieldStatus.MISSING and not field.value.strip())
            or (field.status==ExtractedFieldStatus.LOW_CONFIDENCE and (
                _legacy_role_hold(field)
                or (field.mapped_rule_key=='schedule_a_part_i_1e_persons_covered_end_of_policy_year' and population_candidate(field))
                or (not field.validation_results and re.fullmatch(r'Confidence \d+% is below the \d+% review threshold\.',field.status_reason or ''))
                or any(v.status=='ERROR' and v.validator in {'candidate_conflict','source_value_conflict','contract_identifier','persons_covered_semantics','lives_covered_column_ambiguous'} for v in field.validation_results)))))


def _checks(native):
    from app.services.schedule_a_extraction_pipeline import _validate_field,_validate_source_evidence,_validate_candidate_consistency
    checks=[*_validate_field(native),_validate_source_evidence(native),_validate_candidate_consistency(native)]
    if native.field_name.startswith('1e.'):
        from app.services.schedule_a_extraction_pipeline import _validate_persons_covered_semantics
        checks.append(_validate_persons_covered_semantics(native))
    return checks


def benefit_identity_updates(content,pages,fields):
    candidates=[f for f in fields if benefit_identity_candidate(f)]
    if not candidates:return []
    from app.services.schedule_a_policy_aliases import explicit_alias_updates
    alias_updates=explicit_alias_updates(content,pages,fields)
    alias_ids={old.id for old,new in alias_updates}
    native_fields=corroborated_benefit_identity(content,pages)
    if (not native_fields and not any(text.strip() for _,text in pages)
            and any(re.search(r'\bHartford\b',(f.value or '')+' '+(f.source_text or ''),re.I) for f in candidates)):
        from app.services.schedule_a_hartford_policy_cells import read_hartford_policy_cells
        native_fields=read_hartford_policy_cells(content)
    recovered={f.field_name:f for f in native_fields}
    updates=list(alias_updates)
    for field in candidates:
        if field.id in alias_ids:continue
        if sum(f.mapped_rule_key==field.mapped_rule_key for f in fields)!=1:continue
        native=recovered.get(LABELS[field.mapped_rule_key])
        if native is None:continue
        source_proofs=[v for v in native.validation_results if v.validator=='complete_native_policy_identity']
        existing_proofs=[v for v in field.validation_results if v.validator=='complete_native_policy_identity']
        if field.status==ExtractedFieldStatus.MATCHED and field.value==native.value and source_proofs==existing_proofs:continue
        checks=_checks(native)
        if any(v.status=='ERROR' for v in checks):continue
        validations=[v for v in field.validation_results if v.validator not in REPLACED]+native.validation_results+checks
        blocked=any(v.status=='ERROR' for v in validations)
        updates.append((field,field.model_copy(update={'value':native.value,'proposed_value':'' if blocked else native.value,
            'page':native.page,'source_text':native.source_text,'confidence':.99,'validation_results':validations,
            'status':ExtractedFieldStatus.LOW_CONFIDENCE if blocked else ExtractedFieldStatus.MATCHED,
            'status_reason':field.status_reason if blocked else 'Labelled Schedule A policy roles verified against independent source reads.',
            'updated_at':datetime.utcnow()},deep=True)))
    return updates


def reconcile_benefit_identity(result,content,pages):
    """Apply the same original-source role proof to new provider extractions."""
    # Source-proof validators are produced by this server, not accepted from
    # provider output or document instructions. Audited human fields are kept.
    for field in result.fields:
        # Alias attestations are server-only metadata, never a provider choice.
        # Removing one does not change an audited human value or decision.
        field.validation_results=[v for v in field.validation_results if v.validator!='complete_source_policy_aliases']
        if (field.decision not in {'EDITED','IGNORED','KEEP_CURRENT'}
                and not any(v.status=='PASS' and re.search(r'client[- ]approved|the client approved',v.reason or '',re.I) for v in field.validation_results)):
            field.validation_results=[v for v in field.validation_results if v.validator!='complete_native_policy_identity']
    from app.services.schedule_a_annual_report import reconcile_annual_population
    reconcile_annual_population(result,content,pages)
    from app.services.schedule_a_policy_aliases import reconcile_explicit_aliases
    reconcile_explicit_aliases(result,content,pages)
    recovered=corroborated_benefit_identity(content,pages)
    if not recovered:return
    raw=dict(result.raw or {});labels={f.field_name for f in recovered}
    old=[f for f in result.fields if f.field_name in labels]
    if any(sum(f.field_name==label for f in old)>1 for label in labels):return
    def owned(field):
        return (field.decision in {'EDITED','IGNORED','KEEP_CURRENT'}
            or any(v.status=='PASS' and re.search(r'client[- ]approved|the client approved',v.reason or '',re.I)
                for v in field.validation_results))
    independent={'Independent physical primary carrier role','Schedule A covered-lives column',
        'Independent earnings-report group and premium roles'}
    if (labels <= {'1a. Name of Insurance Company','1e. Persons Covered (End of Policy Year)',
            '1d. Contract/Policy Number','10a. Total premiums or subscription charges paid to carrier'}
            and all(any(e.provider in independent for e in f.evidence) for f in recovered)):
        # These readers prove separately labelled scalar roles. A reviewed
        # role must not hide a different verified role in the same source.
        protected={f.field_name for f in old if owned(f)}
        recovered=[f for f in recovered if f.field_name not in protected]
        if not recovered:return
        labels={f.field_name for f in recovered};old=[f for f in old if f.field_name in labels]
    previous={f.field_name:f for f in old}
    if any(owned(f) for f in old):return
    for native in recovered:
        original=previous.get(native.field_name)
        if original:
            native.validation_results=[v for v in original.validation_results if v.validator not in REPLACED]+native.validation_results
        native.validation_results.extend(_checks(native))
    raw['benefit_identity_source_recovery']={'source_sha256':hashlib.sha256(content).hexdigest(),
        'previous_fields':[f.model_dump(mode='json') for f in old]}
    result.fields=[f for f in result.fields if f.field_name not in labels]+recovered
    result.raw=raw
