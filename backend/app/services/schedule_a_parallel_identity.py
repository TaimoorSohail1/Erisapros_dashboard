"""Use completed policy roles after independent full-packet corroboration."""
import hashlib
from app.models import NormalizedExtractionField,SourceEvidence


def parallel_packet_identity(content,pages):
    if not pages or 'Sales & Broker Compensation Services' not in ' '.join(pages[0][1].split()):return []
    from app.services.schedule_a_parallel_packet import corroborated_parallel_packet
    from app.services.schedule_a_closed_source import proof_matches
    coverage={'page_count':len(pages),'pages':[{'page':n,'readable':bool(t.strip())} for n,t in pages]}
    rows,proof=corroborated_parallel_packet(content,pages,coverage)
    if not proof_matches(proof,rows,coverage,hashlib.sha256(content).hexdigest()):return []
    start,end=coverage['source_policy_period']
    items=[('1a. Name of Insurance Company',coverage['source_carrier_name'],'Name of insurance carrier'),
        ('1b. Insurance Carrier EIN',coverage['source_carrier_ein'],'EIN'),
        ('1c. NAIC Code',coverage['source_naic'],'NAIC code'),
        ('1d. Contract/Policy Number',coverage['source_contract'],'Contract or identification number'),
        ('1e. Persons Covered (End of Policy Year)',coverage['source_persons_covered'],
            'Approximate number of persons covered at end of policy or contract year'),
        ('1f. Policy Year Beginning Date',start,'Policy or contract year From'),
        ('1g. Policy Year Ending Date',end,'Policy or contract year To')]
    return [NormalizedExtractionField(field_name=label,value=value,candidate_values=[value],confidence=.99,page=3,
        source_text=role+' '+value,evidence=[SourceEvidence(provider='Completed native policy cells and independent full-packet proof',page=3,source_text=role+' '+value)])
        for label,value,role in items]
