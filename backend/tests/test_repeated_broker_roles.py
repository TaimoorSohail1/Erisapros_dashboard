"""Repeated-identity payments must resolve by explicit role, never amounts/order."""
import unittest
from copy import deepcopy
from decimal import Decimal

from app.models import ScheduleABrokerRow
from app.services.automatic_broker_merge import merge_brokers


def source(commission, fees, purpose, **extra):
    return ScheduleABrokerRow(name='EXAMPLE BROKER INC', address_line_1='PO BOX 786677',
        city='PHILADELPHIA', state='PA', zip_code='19178-6677', organization_code='3',
        commission_total=str(commission), fee_total=str(fees), purpose=purpose, **extra)


def current(code, purpose, **extra):
    return {'NameXX': 'EXAMPLE BROKER INC', 'AddressLine1XX': 'PO BOX 786677',
        'CityXX': 'PHILADELPHIA', 'StateXX': 'PA', 'ZipCodeXX': '19178',
        'CodeXX': code, 'FeesPdTextXX': purpose, 'CommPdAmtXX': '', 'FeesPdAmtXX': '', **extra}


class RepeatedBrokerRolesTest(unittest.TestCase):
    def test_woodland_shapes_are_order_independent_and_preserve_other_role(self):
        for commission, supplemental, admin in [(1065,94,266),(906,128,302),(1013,69,253),(269,93,719)]:
            for reverse_source in [False,True]:
                for reverse_current in [False,True]:
                    rows=[source(commission,supplemental,'COMMISSIONS AND FEES'),source(0,admin,'FEES')]
                    currents=[current('3','COMMISSIONS'),current('5','FEES')]
                    if reverse_source:rows.reverse()
                    if reverse_current:currents.reverse()
                    before=deepcopy([r.model_dump() for r in rows])
                    matches,merged,actions=merge_brokers(rows,currents)
                    index=next(i for i,r in enumerate(currents) if r['CodeXX']=='3')
                    self.assertTrue(all(a['action']=='UPDATE' for a in actions))
                    self.assertTrue(all(m.ftw_index==index for m in matches))
                    self.assertEqual(Decimal(merged[index].commission_total),Decimal(commission))
                    self.assertEqual(Decimal(merged[index].fee_total),Decimal(supplemental+admin))
                    self.assertIsNone(merged[1-index])
                    self.assertEqual([r.model_dump() for r in rows],before)

    def test_defaulted_code_cannot_break_a_same_role_tie(self):
        rows=[source(123,0,'COMMISSIONS',organization_code_defaulted=True)]
        _,merged,actions=merge_brokers(rows,[current('3','COMMISSIONS'),current('5','COMMISSIONS')])
        self.assertEqual(actions[0]['action'],'SKIPPED')
        self.assertEqual(merged,[None,None])

    def test_payment_amount_cannot_break_an_identical_role_tie(self):
        _,merged,actions=merge_brokers([source(123,0,'COMMISSIONS')],[
            current('3','COMMISSIONS',CommPdAmtXX='123'),current('3','COMMISSIONS',CommPdAmtXX='999')])
        self.assertEqual(actions[0]['action'],'SKIPPED')
        self.assertEqual(merged,[None,None])

    def test_explicit_purpose_can_resolve_equal_codes_without_payment_identity(self):
        _,merged,actions=merge_brokers([source(0,50,'FEES')],[current('3','COMMISSIONS'),current('3','FEES')])
        self.assertEqual(actions[0]['ftw_index'],1)
        self.assertEqual(Decimal(merged[1].fee_total),Decimal(50))
        self.assertIsNone(merged[0])

    def test_defaulted_member_does_not_hide_explicit_code_in_a_group(self):
        rows=[source(0,10,'FEES',organization_code_defaulted=True),source(100,5,'COMMISSIONS AND FEES')]
        _,merged,actions=merge_brokers(rows,[current('3','COMMISSIONS'),current('5','FEES')])
        self.assertTrue(all(a['action']=='UPDATE' for a in actions))
        self.assertEqual(Decimal(merged[0].fee_total),Decimal(15))

    def test_missing_first_code_does_not_hide_a_later_explicit_code(self):
        first = source(0,10,'FEES').model_copy(update={'organization_code':None})
        _,merged,actions=merge_brokers([first,source(100,5,'COMMISSIONS AND FEES')],
            [current('3','COMMISSIONS'),current('5','FEES')])
        self.assertTrue(all(a['action']=='UPDATE' for a in actions))
        self.assertEqual(merged[0].organization_code,'3')
        self.assertEqual(Decimal(merged[0].fee_total),Decimal(15))


if __name__=='__main__':unittest.main()
