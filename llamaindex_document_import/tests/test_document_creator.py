# Copyright 2026 Avunu LLC (avu.nu)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
from odoo.exceptions import ValidationError
from odoo.tests import tagged

from odoo.addons.llamaindex_document_import.services import document_creator
from odoo.addons.llamaindex_document_import.services.document_creator import (
    DuplicateDocumentError,
    TotalsMismatchError,
    create_draft_document,
)
from odoo.addons.llamaindex_document_import.services.entity_resolver import Resolution

from .common import ORDER, FakeOrderCase


@tagged("post_install", "-at_install")
class TestCreateDraft(FakeOrderCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.partner = cls.env["res.partner"].create({"name": "Acme"})

    def _resolution(self, **lines):
        return Resolution(values={"partner_id": self.partner.id}, child_rows=lines)

    def test_creates_the_draft_with_its_lines(self):
        record = create_draft_document(
            self.env,
            ORDER,
            {"reference": "PO-1", "amount_total": 999},
            self._resolution(
                line_ids=[
                    {"description": "Pads", "quantity": 2, "price": 5, "unknown": 1}
                ]
            ),
        )

        self.assertEqual(record.state, "draft")
        self.assertEqual(record.reference, "PO-1")
        self.assertEqual(record.partner_id, self.partner)
        self.assertEqual(record.line_ids.description, "Pads")
        # A read-only extracted value is never written: the total is the computed one.
        self.assertEqual(record.amount_total, 10)

    def test_default_values_fill_empty_header_and_line_fields(self):
        record = create_draft_document(
            self.env,
            ORDER,
            {},
            self._resolution(line_ids=[{"description": "Pads"}]),
            default_values={"reference": "DEFAULT", "line_ids.price": 3},
        )

        self.assertEqual(record.reference, "DEFAULT")
        self.assertEqual(record.line_ids.price, 3)

    def test_unknown_default_key_raises(self):
        with self.assertRaises(ValidationError):
            create_draft_document(
                self.env, ORDER, {}, self._resolution(), default_values={"nope": 1}
            )

    def test_duplicate_key_finds_an_existing_record(self):
        self.env[ORDER].create({"partner_id": self.partner.id, "reference": "PO-1"})

        with self.assertRaises(DuplicateDocumentError):
            create_draft_document(
                self.env,
                ORDER,
                {"reference": " PO-1 "},
                self._resolution(),
                duplicate_key_fields=("partner_id", "reference"),
            )

    def test_a_cancelled_record_is_not_a_duplicate(self):
        self.env[ORDER].create(
            {"partner_id": self.partner.id, "reference": "PO-1", "state": "cancel"}
        )

        record = create_draft_document(
            self.env,
            ORDER,
            {"reference": "PO-1"},
            self._resolution(),
            duplicate_key_fields=("reference",),
        )

        self.assertTrue(record)

    def test_blank_key_skips_the_check_and_flags_review(self):
        resolution = self._resolution()

        create_draft_document(
            self.env, ORDER, {}, resolution, duplicate_key_fields=("reference",)
        )

        self.assertTrue(resolution.needs_review)
        self.assertIn("reference", resolution.notes[0])

    def test_totals_must_reconcile(self):
        lines = [{"description": "Pads", "quantity": 2, "price": 5}]
        create_draft_document(
            self.env,
            ORDER,
            {"amount_total": "10.00"},
            self._resolution(line_ids=lines),
            reconciliation_field="amount_total",
        )

        with self.assertRaises(TotalsMismatchError):
            create_draft_document(
                self.env,
                ORDER,
                {"amount_total": 11},
                self._resolution(line_ids=lines),
                reconciliation_field="amount_total",
            )

    def test_missing_extracted_total_flags_review(self):
        resolution = self._resolution()

        create_draft_document(
            self.env, ORDER, {}, resolution, reconciliation_field="amount_total"
        )

        self.assertEqual(resolution.notes, [document_creator.MISSING_TOTAL_NOTE])

    def test_writable_reconciliation_field_is_refused(self):
        with self.assertRaises(ValidationError):
            create_draft_document(
                self.env,
                ORDER,
                {},
                self._resolution(),
                reconciliation_field="reference",
            )

    def test_attach_source_file_copies_the_attachment(self):
        record = create_draft_document(self.env, ORDER, {}, self._resolution())
        attachment = self.env["ir.attachment"].create(
            {"name": "order.pdf", "raw": b"%PDF-1.4"}
        )

        copy = document_creator.attach_source_file(attachment, record)

        self.assertEqual((copy.res_model, copy.res_id), (ORDER, record.id))
        self.assertEqual(copy.checksum, attachment.checksum)
