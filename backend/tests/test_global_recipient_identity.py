"""Recipient identity is established without payment amounts or row order."""
import unittest
from copy import deepcopy
from app.models import ScheduleABrokerRow
from app.services.automatic_broker_merge import merge_brokers


def source(name='NFP Corporate Services NY - New York, NY', street='200 Park Avenue STE 3202',
           city='New York', state='NY', zipcode='10166'):
    return ScheduleABrokerRow(name=name, address_line_1=street, city=city, state=state,
                             zip_code=zipcode, commission_total='733.57', fee_total='0')


def existing(name, street='', city='', state='', zipcode=''):
    return dict(NameXX=name, AddressLine1XX=street, CityXX=city, StateXX=state, ZipCodeXX=zipcode,
                CommPdAmtXX='', FeesPdAmtXX='', CodeXX='3')


class GlobalRecipientIdentityTests(unittest.TestCase):
    def test_flat_source_city_and_unit_are_split_without_copying_vendor_address(self):
        row=source(street='200 Park Avenue, Suite 3202 New York',city=None)
        _,merged,actions=merge_brokers([row],[existing('NFP')])
        self.assertEqual(actions[0]['action'],'UPDATE')
        self.assertEqual(merged[0].address_line_1,'200 Park Avenue')
        self.assertEqual(merged[0].address_line_2,'Suite 3202')
        self.assertEqual(merged[0].city,'New York')
        self.assertIsNone(row.city)

    def test_unique_remaining_brand_placeholder_reuses_row_after_other_office_is_matched(self):
        rows = [source(), source(street='PO Box 786677', city='Philadelphia', state='PA', zipcode='19178-6677')]
        current = [existing('NFP'), existing('NFP CORPORATE SERVICES NY - NEW YOR',
            'PO BOX 786677', 'PHILADELPHIA', 'PA', '19178-6677')]
        before = deepcopy(current)
        for ordered in [rows, list(reversed(rows))]:
            matches, merged, actions = merge_brokers(ordered, current)
            self.assertEqual({a['action'] for a in actions}, {'UPDATE'}, actions)
            self.assertEqual(merged[0].city, 'New York')
            self.assertEqual(merged[1].city, 'Philadelphia')
            self.assertEqual(len(merged), 2)
        self.assertEqual(current, before)

    def test_shortened_suffix_cannot_match_unrelated_broker_at_same_address(self):
        row = source(name='EXAMPLE BENEFITS LL')
        _, merged, actions = merge_brokers([row], [existing('DIFFERENT BENEFITS LLC',
            row.address_line_1, row.city, row.state, row.zip_code)])
        self.assertNotEqual(actions[0]['action'], 'UPDATE')
        self.assertIsNone(merged[0])

    def test_same_brand_placeholder_with_multiple_source_offices_remains_unresolved(self):
        rows = [source(), source(street='PO BOX 786677', city='Philadelphia', state='PA', zipcode='19178')]
        _, merged, actions = merge_brokers(rows, [existing('NFP')])
        self.assertEqual([a['action'] for a in actions], ['SKIPPED', 'SKIPPED'])
        self.assertEqual(merged, [None])

    def test_truncated_suffix_does_not_combine_same_name_different_offices(self):
        rows = [source(name='EXAMPLE BENEFITS LL'), source(name='EXAMPLE BENEFITS LL',
            street='PO BOX 786677', city='Philadelphia', state='PA', zipcode='19178')]
        current = [existing('EXAMPLE BENEFITS LLC', 'PO BOX 786677', 'PHILADELPHIA','PA','19178'),
            existing('EXAMPLE BENEFITS LLC', '200 Park Avenue STE 3202','New York','NY','10166')]
        _, merged, actions = merge_brokers(rows, current)
        self.assertEqual([a['ftw_index'] for a in actions], [1, 0])
        self.assertEqual(len(merged), 2)
