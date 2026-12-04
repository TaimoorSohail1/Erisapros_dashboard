import pytest
from app.services.schedule_a_hartford_policy_cells import HEADERS,_confirmed_values


def readings():
    return [[value,value,value] for value in ['HARTFORD LIFE AND ACCIDENT','12-3456789','12345','POLICY-42']]


def test_only_complete_matching_physical_roles_recover_identity():
    result=_confirmed_values(HEADERS,HEADERS,readings())
    assert result==['HARTFORD LIFE AND ACCIDENT','12-3456789','12345','POLICY-42']


def test_decorative_header_glyph_does_not_change_a_role_or_any_value():
    other=list(HEADERS);other[0]=', Name of Insurance Carrier'
    assert _confirmed_values(HEADERS,other,readings())==[v[0] for v in readings()]


@pytest.mark.parametrize('problem',['header','other_header','carrier','ein','naic','policy','missing_mode','misaligned_roles'])
def test_unclear_or_competing_identity_reads_do_not_recover(problem):
    headers=list(HEADERS);other=list(HEADERS);reads=readings()
    if problem=='header':headers[0]='Policyholder'
    if problem=='other_header':other[3]='Producer number'
    if problem in {'carrier','ein','naic','policy'}:reads[{'carrier':0,'ein':1,'naic':2,'policy':3}[problem]][0]='DIFFERENT'
    if problem=='missing_mode':reads[0].pop()
    if problem=='misaligned_roles':reads[1],reads[2]=reads[2],reads[1]
    assert _confirmed_values(headers,other,reads) is None


def test_absent_optical_runtime_keeps_the_original_review(monkeypatch):
    from app.services.schedule_a_hartford_policy_cells import read_hartford_policy_cells
    monkeypatch.setattr('app.services.schedule_a_hartford_policy_cells.shutil.which',lambda _:None)
    assert read_hartford_policy_cells(b'%PDF test')==[]
