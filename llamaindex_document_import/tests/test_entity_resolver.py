# Copyright 2026 Avunu LLC (avu.nu)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
from odoo.tests import tagged

from odoo.addons.llamaindex_document_import.services import entity_resolver
from odoo.addons.llamaindex_document_import.services.entity_resolver import (
    resolve_entities,
)

from .common import ORDER, FakeOrderCase


@tagged("post_install", "-at_install")
class TestResolveEntities(FakeOrderCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.acme = cls.env["res.partner"].create(
            {"name": "Acme Supplies Ltd", "is_company": True, "vat": "US-ACME-1"}
        )
        cls.contact = cls.env["res.partner"].create(
            {"name": "Ann Acme", "parent_id": cls.acme.id, "email": "Ann@Acme.example"}
        )
        cls.tag = cls.env["res.partner.category"].create({"name": "Brake Parts"})

    def test_exact_title_ignoring_case_is_not_flagged(self):
        res = resolve_entities(
            self.env, ORDER, {"partner_id": "acme supplies ltd"}, self.settings()
        )

        self.assertEqual(res.values["partner_id"], self.acme.id)
        self.assertFalse(res.needs_review)

    def test_identifier_match_is_flagged(self):
        settings = self.settings(
            [
                {
                    "link_doctype": "res.partner",
                    "identifier_fields": "vat",
                    "domain": "[('parent_id', '=', False)]",
                }
            ]
        )

        res = resolve_entities(
            self.env, ORDER, {"partner_id": "ACME", "vat": "US-ACME-1"}, settings
        )

        self.assertEqual(res.values["partner_id"], self.acme.id)
        # An exact identifier match is trusted: noted, not flagged.
        self.assertFalse(res.needs_review)
        self.assertIn("matched by vat", res.notes[0])

    def test_without_a_domain_the_contacts_sharing_the_tax_id_are_ambiguous(self):
        settings = self.settings(
            [{"link_doctype": "res.partner", "identifier_fields": "vat"}]
        )

        res = resolve_entities(
            self.env, ORDER, {"partner_id": "ACME", "vat": "US-ACME-1"}, settings
        )

        self.assertNotIn("partner_id", res.values)
        self.assertIn("several res.partner records match vat", res.notes[0])

    def test_identifier_that_disagrees_with_the_title_is_flagged(self):
        other = self.env["res.partner"].create({"name": "Other", "vat": "US-OTHER"})
        settings = self.settings(
            [{"link_doctype": "res.partner", "identifier_fields": "vat"}]
        )

        res = resolve_entities(
            self.env,
            ORDER,
            {"partner_id": "Acme Supplies Ltd", "vat": "US-OTHER"},
            settings,
        )

        self.assertEqual(res.values["partner_id"], self.acme.id)
        self.assertIn(f"#{other.id}", res.notes[0])

    def test_sender_partner_matches_the_company(self):
        settings = self.settings(
            [{"link_doctype": "res.partner", "match_sender_contact": 1}]
        )

        res = resolve_entities(
            self.env,
            ORDER,
            {"partner_id": "Unknown name"},
            settings,
            sender_email="Ann <ann@acme.example>",
        )

        self.assertEqual(res.values["partner_id"], self.acme.id)
        self.assertTrue(res.needs_review)

    def test_fuzzy_match_when_allowed(self):
        settings = self.settings(
            [{"link_doctype": "res.partner", "fuzzy": 1}], fuzzy_match_threshold=80
        )

        res = resolve_entities(
            self.env, ORDER, {"partner_id": "Acme Supplies Limited"}, settings
        )

        self.assertEqual(res.values["partner_id"], self.acme.id)
        self.assertIn("fuzzy-matched", res.notes[0])

    def test_no_match_is_left_blank_and_flagged(self):
        res = resolve_entities(
            self.env, ORDER, {"partner_id": "Nobody Inc"}, self.settings()
        )

        self.assertNotIn("partner_id", res.values)
        self.assertIn("no res.partner matches 'Nobody Inc'", res.notes[0])

    def test_ambiguous_title_is_left_blank(self):
        self.env["res.partner"].create({"name": "Acme Supplies Ltd"})

        res = resolve_entities(
            self.env, ORDER, {"partner_id": "Acme Supplies Ltd"}, self.settings()
        )

        self.assertNotIn("partner_id", res.values)
        self.assertIn("several res.partner records", res.notes[0])

    def test_auto_create_with_the_required_values(self):
        settings = self.settings(
            [
                {
                    "link_doctype": "res.partner",
                    "auto_create": 1,
                    "default_values": '{"is_company": true}',
                }
            ]
        )

        res = resolve_entities(self.env, ORDER, {"partner_id": "New Vendor"}, settings)

        created = self.env["res.partner"].browse(res.values["partner_id"])
        self.assertEqual(created.name, "New Vendor")
        self.assertTrue(created.is_company)
        self.assertEqual(res.created, [("res.partner", created.id)])
        self.assertTrue(res.needs_review)

    def test_lines_resolve_their_own_links_and_use_the_comodel_lookup(self):
        data = {
            "partner_id": "Acme Supplies Ltd",
            "line_ids": [
                {
                    "description": "Pads",
                    "category_id": "brake parts",
                    "quantity": 2,
                    "price": 5.5,
                },
                {"description": "Rotor", "category_id": f"CAT-{self.tag.id}"},
                "not a line",
            ],
        }

        res = resolve_entities(self.env, ORDER, data, self.settings())

        lines = res.child_rows["line_ids"]
        self.assertEqual(len(lines), 2)
        self.assertEqual(
            lines[0],
            {
                "description": "Pads",
                "category_id": self.tag.id,
                "quantity": 2,
                "price": 5.5,
            },
        )
        self.assertEqual(lines[1]["category_id"], self.tag.id)
        self.assertTrue(
            any("res.partner.category lookup" in note for note in res.notes)
        )
        self.assertTrue(any("Line 3 was dropped" in note for note in res.notes))

    def test_invalid_rule_json_is_flagged_not_raised(self):
        settings = self.settings(
            [{"link_doctype": "res.partner", "field_map": "not json"}]
        )

        res = resolve_entities(
            self.env, ORDER, {"partner_id": "Acme Supplies Ltd"}, settings
        )

        self.assertIn("is invalid", res.notes[0])

    def test_match_keys_name_the_identifiers_the_resolver_reads(self):
        settings = self.settings(
            [
                {
                    "link_doctype": "res.partner",
                    "identifier_fields": "vat",
                    "field_map": '{"vendor_vat": "vat"}',
                }
            ]
        )

        keys = entity_resolver.match_keys(self.env, ORDER, settings)

        self.assertEqual(
            keys,
            {
                "": {
                    "vendor_vat": {
                        "fieldtype": "Data",
                        "label": "Tax ID",
                        "options": None,
                    }
                }
            },
        )
