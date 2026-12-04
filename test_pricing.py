import unittest
from decimal import Decimal
from unittest.mock import patch

from pricing import estimate, price_remodel


class PricingTests(unittest.TestCase):
    def test_single_family_with_garage_and_services(self):
        self.assertEqual(estimate("single_family", 2500, 300, True, True)["total"],
                         Decimal("5720.00"))

    def test_detached_garage_rate(self):
        self.assertEqual(estimate("detached_garage", 1000)["total"], Decimal("1100.00"))

    def test_fractional_area_rounds_to_cents(self):
        self.assertEqual(estimate("single_family", "2500.01")["total"], Decimal("4125.02"))

    def test_separate_area_lines_keep_the_original_combined_rounding(self):
        result = estimate("single_family", "1.01", "1.01")
        self.assertEqual([amount for _, amount in result["items"]], [Decimal("1.67"), Decimal("1.66")])
        self.assertEqual(result["total"], Decimal("3.33"))

    def test_multifamily_attached_garage_uses_building_rate(self):
        self.assertEqual(estimate("multi_family", 2000, 300)["total"], Decimal("3220.00"))

    def test_remodel_does_not_invent_total(self):
        self.assertIsNone(estimate("remodel")["total"])

    def test_remodel_ranges_at_and_above_bracket_thresholds(self):
        cases = (
            ("500", ["2500.00"], ("2422.50", "3277.50")),
            ("500.01", ["2500.00", "0.02"], ("2422.52", "3277.52")),
            ("1000", ["2500.00", "1250.00"], ("3485.00", "4715.00")),
            ("1000.01", ["2500.00", "1250.00", "0.02"], ("3485.02", "4715.02")),
        )
        for area, charges, endpoints in cases:
            with self.subTest(area=area):
                result = price_remodel({"enclosed_sqft": Decimal(area)})
                self.assertEqual(result["items"][0], ("Project setup", Decimal("350.00")))
                self.assertEqual([amount for _, amount in result["items"][1:]], list(map(Decimal, charges)))
                self.assertEqual((result["estimate_range"]["low"], result["estimate_range"]["high"]), endpoints)

    def test_mixed_remodel_keeps_area_order_and_rounds_shared_brackets(self):
        result = price_remodel({
            "porch_sqft": Decimal("0.01"), "affected_sqft": Decimal("0.015"),
            "enclosed_sqft": Decimal("499.995"),
        })
        self.assertEqual(result["items"], [
            ("Project setup", Decimal("350.00")),
            ("Add enclosed space · 499.995 sq ft × $5.00/sq ft", Decimal("2499.98")),
            ("Remodel interior space · 0.005 sq ft × $5.00/sq ft", Decimal("0.02")),
            ("Remodel interior space · 0.010 sq ft × $2.50/sq ft", Decimal("0.02")),
            ("Add a porch or deck · 0.01 sq ft × $1.50/sq ft", Decimal("0.02")),
        ])
        self.assertEqual((result["estimate_range"]["low"], result["estimate_range"]["high"]), ("2422.53", "3277.55"))

    def test_remodel_fixed_fees_are_added_to_each_drafting_endpoint(self):
        areas = {"enclosed_sqft": Decimal("500")}
        only_wsec = price_remodel(areas, wsec=True)["estimate_range"]
        result = price_remodel(areas, site_plan=True, wsec=True)
        self.assertEqual(result["drafting_item_count"], 2)
        self.assertEqual(result["items"][2:], [
            ("Standard residential site plan", Decimal("750.00")),
            ("Energy code documents (WSEC)", Decimal("350.00")),
        ])
        self.assertEqual(result["estimate_range"], {
            "version": "addition-remodel-v2",
            "drafting_low": "2422.50", "drafting_high": "3277.50",
            "low": "3522.50", "high": "4377.50",
        })
        for endpoint in ("low", "high"):
            with self.subTest(endpoint=endpoint):
                added = Decimal(result["estimate_range"][endpoint]) - Decimal(only_wsec[endpoint])
                self.assertEqual(added, Decimal("750.00"))

    def test_new_pricing_notes_use_the_active_hourly_rate(self):
        with patch("pricing.HOURLY_RATE", Decimal("125.50")):
            for project_type in ("single_family", "remodel"):
                with self.subTest(project_type=project_type):
                    result = estimate(project_type, 100)
                    self.assertIn("$125.50/hour", " ".join(result["notes"]))

    def test_invalid_area(self):
        for value in (-1, 0, "NaN", "Infinity", "invalid"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                estimate("single_family", value)

    def test_detached_garage_prevents_double_entry(self):
        with self.assertRaises(ValueError):
            estimate("detached_garage", 1000, 200)


if __name__ == "__main__":
    unittest.main()
