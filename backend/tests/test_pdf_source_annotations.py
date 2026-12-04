from copy import deepcopy
import pytest
from app.services.schedule_a_pdf_annotations import has_unaccounted_annotations


class Reference(dict):
    def get_object(self):return self


def link():
    return Reference({'/Type':'/Annot','/Subtype':'/Link','/F':4,'/Border':[0,0,0],
        '/Rect':[10,20,100,30],'/A':{'/Type':'/Action','/S':'/URI','/URI':'https://example.com/legal'}})


def test_plain_borderless_link_is_not_a_payment_or_appearance():
    assert not has_unaccounted_annotations([{'/Annots':[link()]}])
    assert not has_unaccounted_annotations([{}])


@pytest.mark.parametrize('fault',['appearance','popup','script','extra_action','border','default_border','nonfinite_rectangle','contents','widget','bad_border'])
def test_other_annotation_content_requires_review(fault):
    item=deepcopy(link())
    if fault=='appearance':item['/AP']={'/N':'appearance'}
    if fault=='popup':item['/Popup']='popup'
    if fault=='script':item['/A']={'/S':'/JavaScript','/JS':'script'}
    if fault=='extra_action':item['/A']['/Next']={'/S':'/URI','/URI':'https://example.com/next'}
    if fault=='border':item['/Border']=[0,0,1]
    if fault=='default_border':del item['/Border']
    if fault=='nonfinite_rectangle':item['/Rect'][0]=float('nan')
    if fault=='contents':item['/Contents']='Additional fee 100'
    if fault=='widget':item['/Subtype']='/Widget'
    if fault=='bad_border':item['/Border']=['unknown',0,0]
    assert has_unaccounted_annotations([{'/Annots':[item]}])
