import json
import re
import sqlite3
import tempfile
import unittest
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from app import create_app


class AppTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / "test.sqlite3"
        self.app = create_app(self.db)
        self.client = self.app.test_client()

    def tearDown(self):
        self.temp.cleanup()

    def submit(self, path="/new", **changes):
        page = self.client.get(path)
        csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
        data = {"csrf": csrf, "name": "Sample Client", "email": "sample@example.com", "title": "Sample house",
                    "project_type": "single_family", "main_sqft": "2500", "attached_garage_sqft": "300",
                    "site_plan": "on", "wsec": "on"}
        data.update(changes)
        data = {key: value for key, value in data.items() if value is not None}
        return self.client.post(path, data=data)

    def test_revision_uses_current_rules_and_preserves_original(self):
        original = self.submit(wsec=None)
        path = f"{original.location}/revise"
        form = self.client.get(path)
        self.assertIn('value="2500"', form.text)
        self.assertRegex(form.text, r'name="site_plan"\s+checked')
        self.assertNotRegex(form.text, r'name="wsec"\s+checked')
        self.assertIn("Saved estimates <small>(1)", self.client.get("/").text)
        with patch.dict("pricing.RATES", single_family=Decimal("2.00")), patch(
                "pricing.NEW_BUILD_RULES_VERSION", "new-build-v3"):
            revision = self.submit(path, main_sqft="3000", wsec=None)
        self.assertEqual(revision.status_code, 302)
        self.assertNotEqual(revision.location, original.location)

        client = create_app(self.db).test_client()
        for url, total, version, area, linked in (
            (original.location, "$5,370.00", "new-build-v2", "2,500", revision.location),
            (revision.location, "$7,350.00", "new-build-v3", "3,000", original.location),
        ):
            page = client.get(url)
            self.assertIn(total, page.text)
            self.assertIn(version, page.text)
            self.assertIn(f"{area} sq ft", page.text)
            self.assertIn(f'href="{linked}"', page.text)

    def test_revision_prefills_known_and_unknown_selected_areas(self):
        original = self.submit(project_type="remodel", enclosed_sqft_included="on",
                               complexity="complex", scope="Add living space and a porch",
                               enclosed_sqft="250", porch_sqft_included="on",
                               project_address="")
        form = self.client.get(f"{original.location}/revise")
        self.assertIn("Add living space and a porch", form.text)
        self.assertRegex(form.text, r'name="enclosed_sqft"[^>]*value="250"')
        self.assertRegex(form.text, r'name="porch_sqft_included"[^>]*checked')
        self.assertRegex(form.text, r'name="porch_sqft"[^>]*value=""')

    def test_owner_forms_show_rates_used_for_new_calculations(self):
        scope = {"main_sqft": "100", "attached_garage_sqft": None, "site_plan": None, "wsec": None}
        original = self.submit(**scope)
        self.assertEqual(original.status_code, 302)

        with (
            patch.dict("pricing.RATES", single_family=Decimal("2.00"),
                       multi_family=Decimal("1.55"), detached_garage=Decimal("1.25")),
            patch("pricing.HOURLY_RATE", Decimal("125.50")),
        ):
            for path in ("/new", f"{original.location}/revise"):
                with self.subTest(path=path):
                    form = self.client.get(path)
                    self.assertEqual(form.status_code, 200)
                    self.assertIn("Single-family $2.00/sq ft", form.text)
                    self.assertIn("Multi-family $1.55/sq ft", form.text)
                    self.assertIn("Detached garage/shop $1.25/sq ft", form.text)
                    self.assertIn("Hourly services $125.50/hour", form.text)
            fresh = self.preview(**scope)
            self.assertEqual(fresh.status_code, 200)
            self.assertIn("$200.00", fresh.text)
            self.assertIn("$125.50/hr", fresh.text)
            self.assert_saved_headline(original.location, "$165.00")

    def test_revision_requires_an_existing_parent(self):
        self.assertEqual(self.client.get("/estimates/999/revise").status_code, 404)

    def test_legacy_revision_retains_prior_scope_note_after_validation_error(self):
        self.assert_legacy_revision_keeps_prior_scope_note("a" * 3000, "b" * 3000)

    def test_short_legacy_scope_keeps_recorded_area_read_only(self):
        self.assert_legacy_revision_keeps_prior_scope_note("Add a room.", "Keep the porch.")

    def assert_legacy_revision_keeps_prior_scope_note(self, description, edited_scope):
        scope = {
            "description": description,
            "quantities": {
                "addition_sqft": {"label": "Addition area", "value": "75", "unit": "sq ft"},
                "garage_sqft": {"label": "Garage area", "value": None, "unit": "sq ft"},
            },
        }
        original = self.submit(project_type="remodel", enclosed_sqft_included="on", enclosed_sqft="250")
        self.assertEqual(original.status_code, 302)
        with closing(sqlite3.connect(self.db)) as db, db:
            snapshot = json.loads(db.execute("SELECT snapshot FROM estimates WHERE id = 1").fetchone()[0])
            snapshot["review"]["scope"] = scope
            db.execute("UPDATE estimates SET snapshot = ? WHERE id = 1", (json.dumps(snapshot),))

        path = f"{original.location}/revise"
        note = "Recorded area from prior estimate: Addition area: 75 sq ft"
        opened = self.client.get(path)
        self.assertEqual(opened.status_code, 200)
        self.assertRegex(opened.text, rf'<textarea name="scope"[^>]*>{re.escape(description)}</textarea>')
        self.assertRegex(opened.text, rf'<p[^>]*>{re.escape(note)}</p>')
        self.assertRegex(opened.text, r'name="enclosed_sqft"[^>]*value=""')

        edits = {
            "project_type": "remodel",
            "scope": edited_scope,
            "details": "Edited project notes",
            "enclosed_sqft_included": "on",
            "enclosed_sqft": "120",
        }
        rejected = self.submit(path, **edits, email="bad")
        self.assertEqual(rejected.status_code, 400)
        self.assertIn("Enter a valid email address.", rejected.text)
        self.assertIn(note, rejected.text)
        self.assertIn(edits["scope"], rejected.text)
        self.assertIn(edits["details"], rejected.text)
        self.assertRegex(rejected.text, r'name="enclosed_sqft"[^>]*value="120"')

        changed_type = self.submit(path, project_type="single_family", email="bad", details=edits["details"])
        self.assertEqual(changed_type.status_code, 400)
        self.assertIn("Enter a valid email address.", changed_type.text)
        self.assertIn('<option value="single_family" selected>', changed_type.text)
        self.assertIn(edits["details"], changed_type.text)
        self.assertLess(changed_type.text.index(note), changed_type.text.index('data-projects='))
        self.assertIn("Saved estimates <small>(1)", self.client.get("/").text)

        revision = self.submit(path, **edits)
        self.assertEqual(revision.status_code, 302)
        revised_detail = self.client.get(revision.location)
        self.assertIn(edits["scope"], revised_detail.text)
        self.assertNotIn(note, revised_detail.text)
        self.assertIn(description, self.client.get(original.location).text)

    def test_revision_can_correct_an_area_too_large_to_prefill(self):
        original = self.submit(project_type="remodel", enclosed_sqft_included="on",
                               enclosed_sqft="1e1000000", porch_sqft_included="on",
                               affected_sqft_included="on", affected_sqft="250")
        self.assertEqual(original.status_code, 302)
        path = f"{original.location}/revise"
        note = "Add enclosed space: 1E+1000000 sq ft"
        opened = self.client.get(path)
        self.assertEqual(opened.status_code, 200)
        self.assertRegex(opened.text, r'name="enclosed_sqft_included"[^>]*checked')
        self.assertRegex(opened.text, r'name="enclosed_sqft"[^>]*value=""')
        self.assertRegex(opened.text, r'name="affected_sqft"[^>]*value="250"')
        self.assertRegex(opened.text, r'name="porch_sqft_included"[^>]*checked')
        self.assertIn(note, opened.text)
        self.assertNotRegex(opened.text, r'<textarea[^>]*>[^<]*1E\+1000000')

        edits = {
            "project_type": "remodel", "enclosed_sqft_included": "on", "enclosed_sqft": "120",
            "affected_sqft_included": "on", "affected_sqft": "250", "scope": "Edited scope",
        }
        rejected = self.submit(path, email="bad", **edits)
        self.assertEqual(rejected.status_code, 400)
        self.assertIn("Enter a valid email address.", rejected.text)
        self.assertIn("Edited scope", rejected.text)
        self.assertIn(note, rejected.text)
        self.assertRegex(rejected.text, r'name="enclosed_sqft"[^>]*value="120"')

        saved = self.submit(path, **edits)
        self.assertEqual(saved.status_code, 302)
        detail = self.client.get(saved.location)
        self.assertEqual(detail.status_code, 200)
        self.assertIn("120 sq ft", detail.text)
        self.assertNotIn("1E+1000000", detail.text)
        self.assertIn("1E+1000000", self.client.get(original.location).text)

    def test_save_reopen_and_keep_original_pricing(self):
        preview = self.preview()
        self.assertEqual(preview.status_code, 200)
        self.assertIn("Your first estimate", self.client.get("/").text)
        response = self.submit()
        self.assertEqual(response.status_code, 302)
        saved = self.client.get(response.location)
        for page in (preview, saved):
            self.assertIn("$5,720.00", page.text)
            self.assert_pricing_line(page, "Main enclosed area · 2500 sq ft × $1.65/sq ft", "$4,125.00")
            self.assert_pricing_line(page, "Attached garage area · 300 sq ft × $1.65/sq ft", "$495.00")
            self.assert_pricing_line(page, "Standard residential site plan", "$750.00")
            self.assert_pricing_line(page, "Energy code documents (WSEC)", "$350.00")
        self.assertIn("<h3>Drafting</h3>", preview.text)
        self.assertNotIn('class="pricing-basis"', preview.text)
        self.assertNotIn("new-build-v2", preview.text)
        self.assertIn("new-build-v2", self.pricing_basis(saved))

        with patch.dict("pricing.RATES", single_family=Decimal("2.00")), patch(
                "pricing.NEW_BUILD_RULES_VERSION", "new-build-v3"):
            # A fresh app instance demonstrates data survives application restart.
            self.client = create_app(self.db).test_client()
            updated_preview = self.preview()
            reopened = self.client.get(response.location)
        self.assertIn("$6,700.00", updated_preview.text)
        self.assertIn("$5,720.00", reopened.text)
        self.assertEqual(self.pricing_basis(saved), self.pricing_basis(reopened))
        self.assertIn("Sample house", self.client.get("/").text)

    def pricing_basis(self, response):
        match = re.search(r'<section class="pricing-basis"[^>]*>.*?</section>',
                          response.text, re.S)
        self.assertIsNotNone(match, "Missing pricing basis")
        return match.group()

    def assert_pricing_line(self, response, description, amount):
        self.assertRegex(
            response.text,
            rf"<span>{re.escape(description)}</span>\s*<strong>{re.escape(amount)}</strong>",
        )

    def test_legacy_estimate_reopens_without_assigned_version(self):
        inquiry = {"title": "Legacy house", "name": "Sample Client", "email": "sample@example.com",
                       "project_type": "single_family", "main_sqft": "1000", "attached_garage_sqft": "200",
                       "site_plan": True, "wsec": False}
        snapshot = {
            "items": [["Original drafting", "1234.56"], {"description": "Other recorded work", "amount": "50.25"}],
            "total": "1284.81", "notes": [],
        }
        legacy_db = Path(self.temp.name) / "legacy.sqlite3"
        with closing(sqlite3.connect(legacy_db)) as connection, connection:
            connection.execute("""CREATE TABLE estimates (
                id INTEGER PRIMARY KEY, created_at TEXT NOT NULL,
                inquiry TEXT NOT NULL, snapshot TEXT NOT NULL)""")
            connection.execute("INSERT INTO estimates (created_at, inquiry, snapshot) VALUES (?, ?, ?)",
                               ("2026-01-01T00:00:00+00:00", json.dumps(inquiry), json.dumps(snapshot)))
        client = create_app(legacy_db).test_client()
        page = client.get("/estimates/1")
        self.assertEqual(page.status_code, 200)
        self.assertIn("$1,284.81", page.text)
        self.assert_pricing_line(page, "Original drafting", "$1,234.56")
        self.assert_pricing_line(page, "Other recorded work", "$50.25")
        self.assertLess(page.text.index("Original drafting"), page.text.index("Other recorded work"))
        self.assertIn("Legacy estimate", page.text)
        self.assertIn("1000 sq ft", page.text)
        self.assertIn("200 sq ft", page.text)
        self.assertIn("Site plan requested</dt><dd>Yes", page.text)
        self.assertNotIn("new-build-v2", page.text)
        self.assertIn('href="/estimates/1/revise"', page.text)

    def test_invalid_request_does_not_save(self):
        self.assertEqual(self.submit(main_sqft="-4").status_code, 400)
        self.assertIn("Your first estimate", self.client.get("/").text)

    def test_unrepresentable_price_is_rejected_in_preview_and_save(self):
        self.assertEqual(self.preview(main_sqft="1e1000000").status_code, 400)
        self.assertEqual(self.submit(main_sqft="1e1000000").status_code, 400)
        self.assertIn("Your first estimate", self.client.get("/").text)

    def test_remodel_has_no_total_and_keeps_addon_request(self):
        response = self.submit(project_type="remodel", main_sqft="")
        page = self.client.get(response.location)
        self.assertIn("Needs review", page.text)
        self.assertIn("Partial subtotal", page.text)
        self.assertIn("$1,100.00", page.text)
        self.assertNotIn("$5,720", page.text)

    def test_notes_are_escaped(self):
        response = self.submit(details="<script>alert(1)</script>")
        page = self.client.get(response.location)
        self.assertNotIn("<script>", page.text)
        self.assertIn("&lt;script&gt;", page.text)

    def test_missing_token_is_rejected(self):
        self.assertEqual(self.client.post("/new", data={}).status_code, 400)

    def test_preview_can_be_refreshed_after_server_restart(self):
        page = self.client.get("/new")
        csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
        data = {"csrf": csrf, "project_type": "single_family", "main_sqft": "1000"}
        self.assertEqual(self.client.post("/section-preview", data=data).status_code, 200)

        restarted = create_app(self.db).test_client()
        cookie = self.client.get_cookie(self.app.config["SESSION_COOKIE_NAME"])
        restarted.set_cookie(cookie.key, cookie.value)
        refreshed = restarted.post("/section-preview", data=data)
        self.assertEqual(refreshed.status_code, 200)
        self.assertIn("$1,650.00", refreshed.text)
        self.assertEqual(restarted.post("/new", data=data).status_code, 400)
        self.assertIn("Your first estimate starts here.", restarted.get("/").text)

    def test_unknown_estimate(self):
        self.assertEqual(self.client.get("/estimates/999").status_code, 404)

    def preview(self, **changes):
        data = {
            "project_type": "single_family",
            "main_sqft": "2500", "attached_garage_sqft": "300", "site_plan": "on", "wsec": "on"}
        data.update(changes)
        data = {key: value for key, value in data.items() if value is not None}
        return self.client.post("/section-preview", data=data)

    def test_zero_attached_garage_area_is_omitted_from_pricing_basis(self):
        result = self.submit(attached_garage_sqft="0e-1000")
        self.assertEqual(result.status_code, 302)
        self.assertNotIn("Attached garage area", self.pricing_basis(self.client.get(result.location)))

    def test_section_preview_calculates_without_creating_lead(self):
        response = self.preview()
        self.assertEqual(response.status_code, 200)
        self.assertIn("$5,720.00", response.text)
        self.assertIn("Your first estimate", self.client.get("/").text)

    def test_remodel_has_same_range_in_preview_and_saved_estimate(self):
        scope = {"project_type": "remodel", "affected_sqft_included": "on",
                     "site_plan": "on", "wsec": None, "affected_sqft": "220"}
        preview = self.preview(**scope)
        self.assertIn("Your first estimate", self.client.get("/").text)
        saved = self.submit(**scope)
        self.assertEqual(saved.status_code, 302)
        reopened = self.client.get(saved.location)
        self.assert_saved_headline(saved.location, "$1,982.50–$2,417.50")
        for page in (preview, reopened):
            for expected in ("$1,232.50–$1,667.50", "$1,982.50–$2,417.50",
                             "Estimated total range", "Remodel interior space", "220 sq ft"):
                self.assertIn(expected, page.text)
            self.assertNotIn("Draft total", page.text)
            self.assert_pricing_line(page, "Project setup", "$350.00")
            self.assert_pricing_line(page, "Remodel interior space · 220 sq ft × $5.00/sq ft", "$1,100.00")
            self.assert_pricing_line(page, "Standard residential site plan", "$750.00")
        self.assertIn("<h3>Drafting</h3>", preview.text)
        self.assertIn("<span>Standard residential site plan</span>", preview.text)
        self.assertIn("Project setup", preview.text)
        self.assertIn("Project setup", reopened.text)
        self.assertIn("Rates include on-site measurements", preview.text)
        self.assertIn("addition-remodel-v2", reopened.text)

    def test_drawing_availability_is_not_asked_or_used_for_new_estimates(self):
        for route in ("/section-preview", "/new"):
            self.assertNotIn('name="drawing_source"', self.client.get(route).text)
        scope = {"project_type": "remodel", "affected_sqft_included": "on", "affected_sqft": "220",
                     "complexity": "simple", "drawing_source": "obsolete"}
        preview = self.preview(**scope)
        saved = self.submit(**scope)
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(saved.status_code, 302)
        for page in (preview, self.client.get(saved.location)):
            self.assertNotIn("Existing drawings", page.text)
            self.assertNotIn("Confirm what existing drawings are available.", page.text)

    def test_mixed_addition_fills_brackets_with_enclosed_area_first(self):
        scope = {"project_type": "remodel", "enclosed_sqft_included": "on",
                     "enclosed_sqft": "800", "porch_sqft": "400", "porch_sqft_included": "on"}
        preview = self.preview(**scope)
        self.assertEqual(preview.status_code, 200)
        self.assertIn("$3,570.00–$4,830.00", preview.text)
        saved = self.client.get(self.submit(**scope).location)
        self.assertEqual(saved.text.count("Add a porch or deck · 200 sq ft × $1.50/sq ft"), 2)

    def test_area_labels_and_quantities_match_in_preview_and_saved_snapshot(self):
        scope = {"project_type": "remodel", "enclosed_sqft_included": "on", "enclosed_sqft": "125",
                     "affected_sqft_included": "on", "affected_sqft": "375",
                     "porch_sqft_included": "on", "porch_sqft": "120"}
        expected = {
            "enclosed_sqft": ("Add enclosed space", "125", "5.00", "625.00"),
            "affected_sqft": ("Remodel interior space", "375", "5.00", "1875.00"),
            "porch_sqft": ("Add a porch or deck", "120", "1.50", "180.00"),
        }
        preview = self.preview(**scope)
        saved = self.submit(**scope)
        self.assertEqual(saved.status_code, 302)
        with closing(sqlite3.connect(self.db)) as db:
            inquiry, snapshot = map(json.loads, db.execute("SELECT inquiry, snapshot FROM estimates").fetchone())
        self.assertNotIn("main_sqft", inquiry)
        self.assertNotIn("attached_garage_sqft", inquiry)
        reopened = self.client.get(saved.location)
        for key, (label, quantity, rate, amount) in expected.items():
            line = f"{label} · {quantity} sq ft × ${rate}/sq ft"
            self.assertIn(line, preview.text)
            self.assertIn(line, reopened.text)
            self.assertIn({"description": line, "amount": amount}, snapshot["items"])
            self.assertEqual(snapshot["review"]["scope"]["quantities"][key],
                             {"label": label, "unit": "sq ft", "value": quantity})

    def test_unselected_area_does_not_affect_price(self):
        page = self.preview(project_type="remodel", enclosed_sqft_included="on",
                            enclosed_sqft="250", porch_sqft="160")
        self.assertIn("$1,360.00–$1,840.00", page.text)
        self.assertNotIn('name="work_type"', page.text)
        self.assertNotIn('name="complexity"', page.text)

    def test_detached_garage_has_one_area_input_and_preserves_rate(self):
        garage = {"project_type": "detached_garage", "main_sqft": "800",
                      "attached_garage_sqft": None, "site_plan": None, "wsec": None}
        page = self.preview(**garage)
        self.assertEqual(page.status_code, 200)
        self.assertIn("$880.00", page.text)
        self.assertIn("Enter the total enclosed square footage of the detached garage or shop.", page.text)
        self.assertRegex(page.text, r'name="attached_garage_sqft"[^>]*\sdisabled')
        saved = self.client.get(self.submit(**garage).location)
        self.assertNotIn('class="pricing-basis"', page.text)
        basis = self.pricing_basis(saved)
        self.assertIn("Enclosed garage or shop area</dt><dd>800 sq ft", basis)
        self.assertNotIn("Main enclosed area", basis)
        self.assertNotIn("Attached garage area", basis)

    def test_addition_with_unknown_selected_area_shows_only_known_fees(self):
        scope = {"project_type": "remodel", "enclosed_sqft_included": "on", "enclosed_sqft": "250",
                     "porch_sqft_included": "on", "porch_sqft": "", "complexity": "simple",
                     "scope": "Extend the living room."}
        saved = self.submit(**scope)
        self.assertEqual(saved.status_code, 302)
        self.assert_saved_headline(saved.location, "Needs review")
        for page in (self.preview(**scope), self.client.get(saved.location)):
            self.assertIn("<strong>Needs review</strong>", page.text)
            for expected in ("250 sq ft", "Not yet known", "Enter approximate square footage for “Add a porch or deck.”",
                             "Extend the living room.", "Partial subtotal: $1,100.00"):
                self.assertIn(expected, page.text)
            self.assert_pricing_line(page, "Standard residential site plan", "$750.00")
            self.assert_pricing_line(page, "Energy code documents (WSEC)", "$350.00")
            self.assertNotIn("Estimated total range", page.text)

    def test_exterior_only_project_has_a_range(self):
        page = self.preview(project_type="remodel", porch_sqft_included="on", porch_sqft="160")
        self.assertEqual(page.status_code, 200)
        self.assertIn("$705.50–$954.50", page.text)

    def test_other_keeps_scope_for_review(self):
        scope = {"project_type": "other", "scope": "Review a residential drawing set."}
        for page in (self.preview(**scope), self.client.get(self.submit(**scope).location)):
            self.assertEqual(page.status_code, 200)
            self.assertIn("Review a residential drawing set.", page.text)
            self.assertIn("Confirm the services needed", page.text)

    def test_old_travel_charge_remains_visible_when_reopened(self):
        saved = self.submit()
        self.assertEqual(saved.status_code, 302)
        with closing(sqlite3.connect(self.db)) as db, db:
            inquiry, snapshot = map(json.loads, db.execute(
                "SELECT inquiry, snapshot FROM estimates WHERE id = 1").fetchone())
            inquiry["project_address"] = "101 Example Lane, Example, WA"
            snapshot.pop("drafting_item_count")
            snapshot["travel"] = {"origin": "Laurel, WA", "minutes": "60", "rate": "90.00",
                                      "amount": "90.00", "total": "5810.00"}
            db.execute("UPDATE estimates SET inquiry = ?, snapshot = ? WHERE id = 1",
                       (json.dumps(inquiry), json.dumps(snapshot)))

        reopened = self.client.get(saved.location)
        self.assert_saved_headline(saved.location, "$5,810.00", "including driving")
        self.assertIn("101 Example Lane", reopened.text)
        revision = self.client.get(saved.location + "/revise")
        self.assertNotIn("101 Example Lane", revision.text)

    def test_saved_headlines_retain_exact_cents(self):
        saved = self.submit(main_sqft="100000000000000.01", attached_garage_sqft=None,
                            site_plan=None, wsec=None)
        self.assertEqual(saved.status_code, 302)
        self.assert_saved_headline(saved.location, "$165,000,000,000,000.02")

    def test_saved_headlines_show_legacy_range_and_pending_driving(self):
        saved = self.submit()
        self.assertEqual(saved.status_code, 302)
        estimate_range = {
            "low": "1982.50", "high": "2417.50", "drafting_low": "1232.50",
            "drafting_high": "1667.50", "version": "addition-remodel-v2",
        }
        recorded_driving = {
            "origin": "Laurel, WA", "minutes": "60", "rate": "90.00",
            "amount": "90.00", "low": "2072.50", "high": "2507.50",
        }
        pending_driving = {"pending": "Driving time unavailable."}
        cases = (
            (None, estimate_range, recorded_driving, "$2,072.50–$2,507.50", "including driving"),
            (None, estimate_range, pending_driving, "$1,982.50–$2,417.50", "driving pending"),
            ("5720.00", None, pending_driving, "$5,720.00", "driving pending"),
        )
        with closing(sqlite3.connect(self.db)) as db:
            snapshot = json.loads(db.execute("SELECT snapshot FROM estimates").fetchone()[0])
            for total, price_range, travel, amount, qualifier in cases:
                with self.subTest(amount=amount, qualifier=qualifier):
                    snapshot.update(total=total, estimate_range=price_range, travel=travel)
                    with db:
                        db.execute("UPDATE estimates SET snapshot = ?", (json.dumps(snapshot),))
                    self.assert_saved_headline(saved.location, amount, qualifier)

    def assert_saved_headline(self, location, amount, qualifier=""):
        listing = self.client.get("/")
        detail = self.client.get(location)
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(detail.status_code, 200)
        list_entry = re.search(
            rf'<a class="record" href="{re.escape(location)}">(.*?)</a>', listing.text, re.S
        )
        self.assertIsNotNone(list_entry)
        list_headline = re.search(r'<strong>([^<]*)</strong>\s*$', list_entry.group(1))
        detail_headline = re.search(r'<div class="total">(.*?)</div>', detail.text, re.S)
        for name, match in (("list", list_headline), ("detail", detail_headline)):
            with self.subTest(view=name):
                self.assertIsNotNone(match)
                headline = re.sub(r"<[^>]+>", " ", match.group(1))
                self.assertIn(amount, headline)
                for driving_label in ("including driving", "driving pending"):
                    self.assertEqual(driving_label in headline.lower(), driving_label == qualifier)

    def test_new_estimates_ignore_address_from_older_forms(self):
        address = "101 Example Lane, Example, WA"
        preview = self.preview(project_address=address)
        saved = self.client.get(self.submit(project_address=address).location)
        for page in (preview, saved):
            self.assertIn("$5,720.00", page.text)
            self.assertIn("$90.00/hr", page.text)
            self.assertNotIn("Round-trip driving", page.text)
            self.assertNotIn(address, page.text)


if __name__ == "__main__":
    unittest.main()
