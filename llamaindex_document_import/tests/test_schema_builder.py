# Copyright 2026 Avunu LLC (avu.nu)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
from odoo.tests import tagged

from odoo.addons.llamaindex_document_import.services import schema_builder
from odoo.addons.llamaindex_document_import.services.meta import get_meta

from .common import ORDER, FakeOrderCase


@tagged("post_install", "-at_install")
class TestMeta(FakeOrderCase):
    def test_odoo_fields_read_as_frappe_fieldtypes(self):
        meta = get_meta(self.env, ORDER)

        self.assertEqual(meta.get_field("partner_id").fieldtype, "Link")
        self.assertEqual(meta.get_field("partner_id").options, "res.partner")
        self.assertEqual(meta.get_field("line_ids").fieldtype, "Table")
        self.assertEqual(meta.get_field("amount_total").fieldtype, "Float")
        self.assertEqual(meta.get_field("note").fieldtype, "Text Editor")
        self.assertTrue(meta.is_submittable)
        self.assertTrue(meta.has_cancel_state)

    def test_a_required_field_with_a_default_is_not_required_from_the_document(self):
        meta = get_meta(self.env, ORDER)

        self.assertTrue(meta.get_field("partner_id").reqd)
        self.assertFalse(meta.get_field("name").reqd)
        self.assertFalse(meta.get_field("company_id").reqd)

    def test_computed_totals_and_the_line_parent_are_read_only(self):
        self.assertTrue(get_meta(self.env, ORDER).get_field("amount_total").read_only)
        self.assertFalse(get_meta(self.env, ORDER).get_field("line_ids").read_only)
        self.assertTrue(
            get_meta(self.env, "llamaindex.test.order.line")
            .get_field("order_id")
            .read_only
        )

    def test_a_link_with_a_one2many_back_to_the_lines_is_not_their_parent(self):
        line = get_meta(self.env, "llamaindex.test.order.line")

        self.assertFalse(line.get_field("category_id").read_only)
        schema = schema_builder.build_json_schema_for_doctype(
            self.env, ORDER, ["line_ids", "category_id", "price"]
        )
        self.assertEqual(
            set(schema["properties"]["line_ids"]["items"]["properties"]),
            {"category_id", "price"},
        )

    def test_title_falls_back_to_the_id_when_the_model_has_no_stored_name(self):
        self.assertEqual(get_meta(self.env, ORDER).get_title_field(), "name")
        self.assertEqual(get_meta(self.env, "mail.followers").get_title_field(), "id")


@tagged("post_install", "-at_install")
class TestBuildJsonSchema(FakeOrderCase):
    def test_default_selection_is_the_required_fields_without_a_default(self):
        schema = schema_builder.build_json_schema_for_doctype(self.env, ORDER)

        self.assertEqual(set(schema["properties"]), {"partner_id"})
        self.assertEqual(schema["properties"]["partner_id"]["type"], "string")

    def test_listed_fields_and_line_columns(self):
        schema = schema_builder.build_json_schema_for_doctype(
            self.env,
            ORDER,
            [
                "partner_id",
                "reference",
                "order_date",
                "line_ids",
                "description",
                "price",
            ],
        )

        properties = schema["properties"]
        self.assertEqual(
            set(properties), {"partner_id", "reference", "order_date", "line_ids"}
        )
        self.assertEqual(properties["order_date"]["format"], "date")
        self.assertEqual(
            set(properties["line_ids"]["items"]["properties"]), {"description", "price"}
        )

    def test_a_listed_table_without_columns_gets_its_required_columns(self):
        schema = schema_builder.build_json_schema_for_doctype(
            self.env, ORDER, ["line_ids"]
        )

        self.assertEqual(
            set(schema["properties"]["line_ids"]["items"]["properties"]),
            {"description"},
        )

    def test_company_state_and_read_only_fields_are_never_extracted(self):
        schema = schema_builder.build_json_schema_for_doctype(
            self.env, ORDER, ["partner_id", "company_id", "state", "amount_total"]
        )

        self.assertEqual(set(schema["properties"]), {"partner_id"})

    def test_unknown_listed_field_raises(self):
        with self.assertRaises(schema_builder.SchemaError):
            schema_builder.build_json_schema_for_doctype(
                self.env, ORDER, ["partner_id", "nope"]
            )

    def test_reconciliation_field_is_added_with_its_own_description(self):
        schema = schema_builder.build_json_schema_for_doctype(
            self.env, ORDER, reconciliation_field="amount_total"
        )

        total = schema["properties"]["amount_total"]
        self.assertEqual(total["type"], "number")
        self.assertEqual(
            total["description"], schema_builder.RECONCILIATION_DESCRIPTION
        )

    def test_match_keys_are_added_at_their_level(self):
        schema = schema_builder.build_json_schema_for_doctype(
            self.env,
            ORDER,
            ["partner_id", "line_ids"],
            match_keys={
                "": {"vat": {"fieldtype": "Data", "label": "Tax ID", "options": None}},
                "line_ids": {
                    "code": {"fieldtype": None, "label": "code", "options": None}
                },
            },
        )

        self.assertIn(
            "Tax ID. Used to match", schema["properties"]["vat"]["description"]
        )
        self.assertEqual(
            schema["properties"]["line_ids"]["items"]["properties"]["code"]["type"],
            "string",
        )
