import pytest
from app.services.schedule_a_hartford_population_cells import stable_maximum


def test_selected_maximum_is_invariant_when_an_unwritten_lower_count_differs():
    assert stable_maximum([['10','25','108'],['10','29','108'],['10','29','108']])=='108'


def test_formatted_counts_preserve_the_same_whole_number():
    assert stable_maximum([['1,086','12'],['1086','12'],['1,086','12']])=='1086'


@pytest.mark.parametrize('readings',[
    [],[['1']], [['1'],['1']], [[],[],[]],
    [['10','108'],['10','180'],['10','108']],
    [['10','108'],['10'],['10','108']],
    [['10','108'],['unknown','108'],['10','108']],
    [['10','108'],['10.5','108'],['10','108']],
    [['10','108'],['-10','108'],['10','108']],
])
def test_incomplete_or_ambiguous_maxima_remain_unapproved(readings):
    assert stable_maximum(readings) is None


class _Image:
    def crop(self,box):return self
    def save(self,path):pass


def _read_grid(tmp_path, rows, independent_count=None, independent_policy=None, header=None):
    from app.services.schedule_a_hartford_population_cells import read_population_grid, HEADERS
    horizontal=list(range(0,(len(rows)+2)*100,100));vertical=[0,100,200,300,400]
    def words(box):
        left,top,_,_=box
        return rows[int(top//100)-1][int(left//100)]
    def run(args):
        name=__import__('pathlib').Path(args[1]).stem
        if name.startswith('population-header-'):
            i=int(name.rsplit('-',1)[1]);return (header or HEADERS)[i]
        _,row,column=name.split('-');row=int(row);column=int(column)
        if column==0:return independent_policy if independent_policy is not None else rows[row][0]
        return independent_count if independent_count is not None else rows[row][3]
    return read_population_grid(_Image(),words,horizontal,0,vertical,run,'ocr',tmp_path)


def test_closed_policy_owned_column_recovers_covered_maximum(tmp_path):
    proof=_read_grid(tmp_path,[['P42','LIFE','10.00','22'],['P42','LTD','20.00','108'],['','Total','30.00','']])
    assert proof['value']=='108' and proof['contracts']=={'P42'}


@pytest.mark.parametrize('problem',['other_policy','unclosed','bad_total','explicit_total_count','missing_count','policy_disagreement','count_disagreement','wrong_header'])
def test_partial_or_competing_population_source_cannot_clear_a_review(tmp_path,problem):
    rows=[['P42','LIFE','10.00','22'],['P42','LTD','20.00','108'],['','Total','30.00','']]
    kwargs={}
    if problem=='other_policy':rows[1][0]='P43'
    if problem=='unclosed':rows.pop()
    if problem=='bad_total':rows[-1][2]='31.00'
    if problem=='explicit_total_count':rows[-1][3]='130'
    if problem=='missing_count':rows[0][3]=''
    if problem=='policy_disagreement':kwargs['independent_policy']='P43'
    if problem=='count_disagreement':kwargs['independent_count']='180'
    if problem=='wrong_header':kwargs['header']=['Policy Number','Type of Benefit','Premium Applied','Employees']
    assert _read_grid(tmp_path,rows,**kwargs) is None
