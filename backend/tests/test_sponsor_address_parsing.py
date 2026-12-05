"""Sponsor-address review and serialization regressions; no external services."""

from pathlib import Path
import sys
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.models import ExtractedField, FieldPriority, FormType
from app.services.ftwilliams_contract import FTWPayloadValidationError
from app.services.ftwilliams_review import FTWilliamsReviewService
from app.services.xml_builder import build_single_document_update_xml, update_values_for_form


class SponsorAddressParsingTests(unittest.TestCase):
    def test_source_zip_five_does_not_repack_current_zip_plus_four_during_other_update(self):
        source = '10631 Vinedale Street, Sun Valley, CA 91352'
        field = self.field(source)
        current = {'SDAddressLine1': '10631 VINEDALE STREET', 'SDCity': 'SUN VALLEY',
                   'SDState': 'CA', 'SDZipCode': '91352-2825', 'SDName': 'OLD SPONSOR'}
        original = current.copy()
        other = field.model_copy(update={'mapped_rule_key': 'form_5500_part_i_1d_plan_sponsor_name',
                                         'value': 'NEW SPONSOR', 'proposed_value': 'NEW SPONSOR'})
        actual = update_values_for_form([field, other], FormType.FORM_5500, current_values=current)
        self.assertEqual(actual, {'SDName': 'NEW SPONSOR'})
        self.assertEqual(current, original)
        self.assertEqual(field.value, source)
        self.assertEqual(field.proposed_value, source)
        comparison = FTWilliamsReviewService()._comparison_fields([field], current, {}, update_fields=[field])
        self.assertEqual(comparison[0].decision.value, 'NO_CHANGE')
        self.assertFalse(comparison[0].changed)

    def field(self, value):
        return ExtractedField(
            filing_id="local-address-test",
            source_field_name="1f. Plan Sponsor Address",
            normalized_field_name="sponsor_address",
            mapped_rule_key="form_5500_part_i_1f_plan_sponsor_address",
            mapped_label="1f. Plan Sponsor Address",
            form_type=FormType.FORM_5500,
            priority=FieldPriority.HIGH,
            value=value,
            proposed_value=value,
        )

    def payload(self, field, current=None):
        xml = build_single_document_update_xml(
            "DOL5500Data", [field], FormType.FORM_5500,
            transaction_type="1", customer_id="local-test-customer",
            plan_id="local-test-plan", year="2025", current_values=current,
        )
        root = ET.fromstring(xml)
        return {
            node.tag: node.text for node in root.iter()
            if node.tag.startswith("SD")
        }, xml

    def test_office_prefix_is_losslessly_split_at_review_and_xml_boundaries(self):
        source = "WEWORK OFFICE 20-110, 625 WEST ADAMS STREET, CHICAGO,IL 60661"
        field = self.field(source)
        self.assertEqual(FTWilliamsReviewService._validated_field_value(field), source)
        actual, xml = self.payload(field)
        self.assertEqual(actual, {
            "SDAddressLine1": "625 WEST ADAMS STREET",
            "SDAddressLine2": "WEWORK OFFICE 20-110",
            "SDCity": "CHICAGO", "SDState": "IL", "SDZipCode": "60661",
        })
        self.assertEqual(field.value, source)
        self.assertEqual(field.proposed_value, source)
        self.assertNotIn("PlanYearBeginDate", xml)
        self.assertNotIn("PlanYearEndDate", xml)

    def test_same_split_with_current_locality_emits_only_changed_components(self):
        field = self.field("WEWORK OFFICE 20-110, 625 WEST ADAMS STREET, CHICAGO,IL 60661")
        actual, _ = self.payload(field, {
            "SDAddressLine1": "OLD STREET", "SDAddressLine2": "OLD OFFICE",
            "SDCity": "CHICAGO", "SDState": "IL", "SDZipCode": "60661",
        })
        self.assertEqual(actual, {
            "SDAddressLine1": "625 WEST ADAMS STREET",
            "SDAddressLine2": "WEWORK OFFICE 20-110",
        })

    def test_office_split_is_generic_and_preserves_identifier_zeros(self):
        field = self.field("EXAMPLE OFFICE 003-B, 42 OAK ROAD, BOSTON,MA 02129")
        actual, _ = self.payload(field)
        self.assertEqual(actual, {
            "SDAddressLine1": "42 OAK ROAD", "SDAddressLine2": "EXAMPLE OFFICE 003-B",
            "SDCity": "BOSTON", "SDState": "MA", "SDZipCode": "02129",
        })

    def test_comma_spacing_does_not_change_address_components(self):
        for locality in ("CHICAGO,IL", "CHICAGO, IL", "CHICAGO , IL", "CHICAGO IL"):
            with self.subTest(locality=locality):
                actual, _ = self.payload(self.field(f"625 WEST ADAMS STREET, {locality} 60661"))
                self.assertEqual(actual, {
                    "SDAddressLine1": "625 WEST ADAMS STREET", "SDCity": "CHICAGO",
                    "SDState": "IL", "SDZipCode": "60661",
                })

    def test_existing_suite_floor_po_box_and_simple_layouts_remain_correct(self):
        cases = [
            ("18 CHESTNUT ST. SUITE 500 WORCESTER MA 01608", "18 CHESTNUT ST.", "SUITE 500", "WORCESTER", "MA", "01608"),
            ("815 2ND AVENUE 9TH FLOOR NEW YORK NY 100174503", "815 2ND AVENUE", "9TH FLOOR", "NEW YORK", "NY", "10017-4503"),
            ("36 COOPER SQUARE 3RD FLOOR NEW YORK CITY NY 10003", "36 COOPER SQUARE", "3RD FLOOR", "NEW YORK CITY", "NY", "10003"),
            ("3625 DEL AMO AVENUE, SUITE 260 TORRANCE CA 90503", "3625 DEL AMO AVENUE", "SUITE 260", "TORRANCE", "CA", "90503"),
            ("PO BOX 42, BOSTON, MA 02129", "PO BOX 42", "", "BOSTON", "MA", "02129"),
            ("625 WEST ADAMS STREET, CHICAGO, IL 60661", "625 WEST ADAMS STREET", "", "CHICAGO", "IL", "60661"),
        ]
        for source, street, line2, city, state, zip_code in cases:
            with self.subTest(source=source):
                field = self.field(source)
                FTWilliamsReviewService._validated_field_value(field)
                actual, _ = self.payload(field)
                expected = {"SDAddressLine1": street, "SDCity": city, "SDState": state, "SDZipCode": zip_code}
                if line2:
                    expected["SDAddressLine2"] = line2
                self.assertEqual(actual, expected)

    def test_worksheet_address_with_suite_and_comma_before_state(self):
        source = "180 Via Verde Suite 100 San Dimas, CA 91773"
        field = self.field(source)
        self.assertEqual(FTWilliamsReviewService._validated_field_value(field), source)
        actual, _ = self.payload(field)
        self.assertEqual(actual, {
            "SDAddressLine1": "180 VIA VERDE", "SDAddressLine2": "SUITE 100",
            "SDCity": "SAN DIMAS", "SDState": "CA", "SDZipCode": "91773",
        })

    def test_period_separates_suite_from_city_before_validation(self):
        source = "1800 N HIGHLAND AVE, SUITE 300. LOS ANGELES CA 90028"
        field = self.field(source)
        self.assertEqual(FTWilliamsReviewService._validated_field_value(field), source)
        actual, _ = self.payload(field)
        self.assertEqual(actual, {
            "SDAddressLine1": "1800 N HIGHLAND AVE", "SDAddressLine2": "SUITE 300",
            "SDCity": "LOS ANGELES", "SDState": "CA", "SDZipCode": "90028",
        })

    def test_source_zip_is_not_replaced_by_current_zip_when_city_matches(self):
        actual, _ = self.payload(self.field("625 WEST ADAMS STREET, CHICAGO, IL 60661"), {
            "SDAddressLine1": "625 WEST ADAMS STREET", "SDCity": "CHICAGO",
            "SDState": "IL", "SDZipCode": "60660",
        })
        self.assertEqual(actual, {"SDZipCode": "60661"})

    def test_structured_overlength_address_is_fitted_before_validation(self):
        source = "WEWORK OFFICE 20-110, 625 VERY VERY VERY LONG WEST ADAMS STREET, CHICAGO,IL 60661"
        field = self.field(source)
        self.assertEqual(FTWilliamsReviewService._validated_field_value(field), source)
        actual, _ = self.payload(field)
        self.assertEqual(actual, {
            "SDAddressLine1": "625 VERY VERY VERY LONG WEST ADAMS",
            "SDAddressLine2": "WEWORK OFFICE 20-110",
            "SDCity": "CHICAGO", "SDState": "IL", "SDZipCode": "60661",
        })
        self.assertEqual(field.value, source)

    def test_unstructured_overlength_address_stays_blocked(self):
        source = "UNKNOWN DELIVERY DETAILS, 625 WEST ADAMS STREET, CHICAGO,IL 60661"
        with self.assertRaises(FTWPayloadValidationError):
            self.payload(self.field(source))


if __name__ == "__main__":
    unittest.main()
