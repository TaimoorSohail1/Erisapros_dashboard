"""Printed attention punctuation must not cause a partial vendor replacement."""
import copy
import xml.etree.ElementTree as ET

import pytest

from app.models import FormType
from app.services.ftwilliams_contract import normalize_ftw_update_value
from app.services.ftwilliams_schema import FTWilliamsSchemaService
from app.services.xml_builder import build_schedule_a_records_update_xml


@pytest.mark.parametrize('tag',['AddressLine13','AddressLine14','AddressLine2XX'])
@pytest.mark.parametrize('text,expected',[
    ('1787 SENTRY PKWY W ATTN:', '1787 SENTRY PKWY W ATTN'),
    ('ATTN: Accounts Receivable','ATTN Accounts Receivable'),
    ('10 MAIN ST Attention: Jane Doe','10 MAIN ST Attention Jane Doe'),
    ('10 Main St, Suite 4','10 Main St, Suite 4'),
])
def test_attention_label_normalization_keeps_every_word(tag,text,expected):
    assert normalize_ftw_update_value(FormType.SCHEDULE_A,tag,text)==expected
    assert normalize_ftw_update_value(FormType.SCHEDULE_A,tag,expected)==expected


def test_address_normalization_agrees_with_schema_and_preserves_source_and_payment():
    row={'name':'Example Brokerage','address_line_1':'1787 SENTRY PKWY W ATTN:',
        'address_line_2':'ACCOUNTS RECEIVABLE','city':'BLUE BELL','state':'PA','zip_code':'19422',
        'commission_total':'1200.00','fee_total':'50.00','organization_code':'3'}
    before=copy.deepcopy(row)
    xml=build_schedule_a_records_update_xml(
        [{'ftw_seq_no':'1','query_results':{'InsCarrierName':'Existing Carrier'}}],
        '1',[],year='2025',ftw_customer_id='customer',ftw_plan_id='plan',schedule_a_broker_rows=[row])
    broker=ET.fromstring(xml).find('.//Broker')
    assert broker.findtext('AddressLine1XX')=='1787 SENTRY PKWY W ATTN'
    assert broker.findtext('AddressLine2XX')=='ACCOUNTS RECEIVABLE'
    assert broker.findtext('CommPdAmtXX')=='1200'
    assert broker.findtext('FeesPdAmtXX')=='50'
    assert row==before
    assert FTWilliamsSchemaService().validate_outgoing_xml(FormType.SCHEDULE_A,'2025',xml).valid


def test_other_colons_are_not_silently_rewritten():
    # This narrowly observed vendor rejection does not authorize rewriting
    # arbitrary punctuation in identities or other address contents.
    assert normalize_ftw_update_value(FormType.SCHEDULE_A,'NameXX','Broker dba: Branch')=='Broker dba: Branch'
    assert normalize_ftw_update_value(FormType.SCHEDULE_A,'AddressLine11','SITE: NORTH')=='SITE: NORTH'


def test_original_attention_address_wraps_without_losing_the_department():
    row={'name':'Example Brokerage',
        'address_line_1':'1787 SENTRY PKWY W ATTN: COMMISSIONS DEPARTMENT',
        'city':'BLUE BELL','state':'PA','zip_code':'19422',
        'commission_total':'250.00','fee_total':'0.00','organization_code':'3'}
    before=copy.deepcopy(row)
    xml=build_schedule_a_records_update_xml(
        [{'ftw_seq_no':'1','query_results':{'InsCarrierName':'Existing Carrier'}}],
        '1',[],year='2025',ftw_customer_id='customer',ftw_plan_id='plan',schedule_a_broker_rows=[row])
    broker=ET.fromstring(xml).find('.//Broker')
    assert broker.findtext('AddressLine1XX')=='1787 SENTRY PKWY W ATTN'
    assert broker.findtext('AddressLine2XX')=='COMMISSIONS DEPARTMENT'
    assert row==before
