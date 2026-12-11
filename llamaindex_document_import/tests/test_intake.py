# Copyright 2026 Avunu LLC (avu.nu)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""Raw emails through the mail gateway to the import address."""

import base64

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged
from odoo.tools import email_normalize

from odoo.addons.llamaindex_document_import.services import tasks
from odoo.addons.queue_job.tests.common import trap_jobs

DOMAIN = "import-test.example"
BOUNDARY = "BOUNDARY"


def _raw_email(
    message_id,
    parts,
    body="Please find our confirmation attached.",
    *,
    sender="Acme Sales <sales@acme.example>",
    to=f"documents@{DOMAIN}",
    subject="Order confirmation SO-77",
    headers="",
):
    attachments = "".join(
        f"--{BOUNDARY}\n"
        f'Content-Type: application/octet-stream; name="{name}"\n'
        f'Content-Disposition: attachment; filename="{name}"\n'
        "Content-Transfer-Encoding: base64\n\n"
        f"{base64.b64encode(content).decode()}\n"
        for name, content in parts
    )
    return (
        f"Message-Id: <{message_id}@vendor.example>\n"
        f"{headers}"
        f"Subject: {subject}\n"
        f"From: {sender}\n"
        f"To: {to}\n"
        "Date: Mon, 09 Nov 2026 10:00:00 +0000\n"
        "MIME-Version: 1.0\n"
        f'Content-Type: multipart/mixed; boundary="{BOUNDARY}"\n\n'
        f"--{BOUNDARY}\n"
        'Content-Type: text/plain; charset="utf-8"\n\n'
        f"{body}\n"
        f"{attachments}"
        f"--{BOUNDARY}--\n"
    )


@tagged("post_install", "-at_install")
class TestEmailIntake(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        domain = cls.env["mail.alias.domain"].create({"name": DOMAIN})
        alias = cls.env.ref("llamaindex_document_import.mail_alias_document_import")
        alias.write({"alias_domain_id": domain.id, "alias_name": "documents"})

    def _process(self, raw, subject="Order confirmation SO-77"):
        with trap_jobs() as trap:
            self.env["mail.thread"].message_process(False, raw)
        documents = self.env["llamaindex.document"].search(
            [("email_subject", "=", subject)]
        )
        return documents.sorted("id"), trap

    def test_each_importable_attachment_becomes_a_queued_document(self):
        documents, trap = self._process(
            _raw_email(
                "two-files",
                [
                    ("order.pdf", b"%PDF-1.4 order"),
                    ("notes.txt", b"plain"),
                    ("packing.PDF", b"%PDF-1.4 pack"),
                ],
            )
        )

        self.assertEqual(
            documents.attachment_id.mapped("name"), ["order.pdf", "packing.PDF"]
        )
        for document in documents:
            self.assertEqual(
                document.message_main_attachment_id, document.attachment_id
            )
        self.assertEqual(set(documents.mapped("state")), {"queued"})
        self.assertEqual(
            {email_normalize(sender) for sender in documents.mapped("email_from")},
            {"sales@acme.example"},
        )
        self.assertEqual(len(documents.source_message_id), 1)
        for document in documents:
            self.assertEqual(
                (document.attachment_id.res_model, document.attachment_id.res_id),
                (document._name, document.id),
            )
        trap.assert_jobs_count(2)
        self.assertEqual(
            sorted(job.identity_key for job in trap.enqueued_jobs),
            sorted(tasks._job_id(document.id, 0) for document in documents),
        )

    def _stub_pdf_printing(self, run):
        # The printer is stubbed so the test does not depend on the host's PDF engine.
        report = type(self.env["ir.actions.report"])
        self.patch(report, "get_wkhtmltopdf_state", lambda _self: "ok")
        self.patch(report, "_run_wkhtmltopdf", run)

    def test_an_email_without_attachments_imports_its_body(self):
        self._stub_pdf_printing(lambda _self, pages, **kwargs: b"%PDF-1.4 body")

        documents, trap = self._process(
            _raw_email("body-only", [], body="Order SO-77: 2 x Pads at 5.00")
        )

        self.assertEqual(len(documents), 1)
        self.assertEqual(documents.attachment_id.name, "Order confirmation SO-77.pdf")
        self.assertEqual(documents.attachment_id.raw, b"%PDF-1.4 body")
        trap.assert_jobs_count(1)

<<<<<<< HEAD
    def test_a_body_that_cannot_be_printed_is_imported_as_html(self):
        def fail(_self, pages, **kwargs):
            raise OSError("the PDF engine did not start")

        self._stub_pdf_printing(fail)

        with self.assertLogs(
            "odoo.addons.llamaindex_document_import.models.llamaindex_document",
            "WARNING",
        ):
            documents, trap = self._process(
                _raw_email("body-html", [], body="Order SO-77: 2 x Pads at 5.00")
            )

        self.assertEqual(len(documents), 1)
        self.assertEqual(documents.attachment_id.name, "Order confirmation SO-77.html")
        self.assertIn(b"Order SO-77: 2 x Pads at 5.00", documents.attachment_id.raw)
        trap.assert_jobs_count(1)

=======
>>>>>>> 7162beb (fix(llamaindex_document_import): number emailed documents without a subject (#41))
    def test_emails_are_numbered_with_or_without_a_subject(self):
        # The gateway names a new record after the subject; a phone's photo email
        # often has none, which left the document unnamed and unsaveable.
        with trap_jobs():
            self.env["mail.thread"].message_process(
                False,
                _raw_email("no-subject", [("scan.pdf", b"%PDF-1.4 scan")], subject=""),
            )
        unnamed = self.env["llamaindex.document"].search(
            [("attachment_id.name", "=", "scan.pdf")]
        )
        named, _trap = self._process(
            _raw_email("with-subject", [("order.pdf", b"%PDF-1.4 order")])
        )

        self.assertEqual(len(unnamed), 1)
        for document in unnamed | named:
            self.assertTrue(document.name.startswith("DOC/"), document.name)

    def test_a_second_email_in_the_same_thread_makes_new_documents(self):
        first, _trap = self._process(
            _raw_email("first", [("order.pdf", b"%PDF-1.4 one")])
        )
        reply = _raw_email("second", [("order2.pdf", b"%PDF-1.4 two")]).replace(
            "Subject:",
            "In-Reply-To: <first@vendor.example>\nReferences: "
            "<first@vendor.example>\nSubject:",
        )

        documents, trap = self._process(reply)

        self.assertEqual(len(documents), 2)
        self.assertEqual(first.attachment_id.name, "order.pdf")
        self.assertEqual((documents - first).attachment_id.name, "order2.pdf")
        trap.assert_jobs_count(1)

    def test_a_forwarding_rule_keeps_the_vendor_and_replies_to_the_shop(self):
        # Gmail forwards with the vendor still in From, and names the shop's mailbox in
        # X-Forwarded-For. The top Delivered-To is the import address's server.
        documents, _trap = self._process(
            _raw_email(
                "auto-forward",
                [("order.pdf", b"%PDF-1.4 order")],
                to="orders@shop.example",
                headers=(
                    f"Delivered-To: documents@{DOMAIN}\n"
                    "X-Forwarded-For: orders@shop.example\n"
                    f"X-Forwarded-To: documents@{DOMAIN}\n"
                    "Delivered-To: orders@shop.example\n"
                ),
            )
        )

        self.assertEqual(len(documents), 1)
        self.assertFalse(documents.original_sender_email)
        self.assertEqual(documents.reply_to, "orders@shop.example")
        self.assertEqual(
            email_normalize(documents._llamaindex_sender()), "sales@acme.example"
        )

    def test_a_forward_by_hand_matches_the_quoted_sender(self):
        subject = "Fwd: Order confirmation SO-77"
        body = (
            "See below.\n\n"
            "---------- Forwarded message ---------\n"
            "From: Acme Sales <sales@acme.example>\n"
            "Date: Mon, 9 Nov 2026\n"
            "Subject: Order confirmation SO-77\n"
        )
        documents, _trap = self._process(
            _raw_email(
                "by-hand",
                [("order.pdf", b"%PDF-1.4 order"), ("pack.pdf", b"%PDF-1.4 pack")],
                body,
                sender="Pat Buyer <pat@shop.example>",
                subject=subject,
            ),
            subject=subject,
        )

        self.assertEqual(len(documents), 2)
        self.assertEqual(
            set(documents.mapped("original_sender_email")), {"sales@acme.example"}
        )
        self.assertEqual(set(documents.mapped("reply_to")), {"pat@shop.example"})
        self.assertEqual(documents[0]._llamaindex_sender(), "sales@acme.example")

    def test_a_colleague_is_never_the_sender_to_match(self):
        self.env["res.users"].create(
            {
                "name": "Pat Buyer",
                "login": "pat-forwarder",
                "email": "pat@shop.example",
            }
        )
        subject = "Fwd: Order confirmation SO-77"
        documents, _trap = self._process(
            _raw_email(
                "colleague",
                [("order.pdf", b"%PDF-1.4 order")],
                "The vendor's header got lost.",
                sender="Pat Buyer <pat@shop.example>",
                subject=subject,
            ),
            subject=subject,
        )

        self.assertFalse(documents.original_sender_email)
        self.assertFalse(documents._llamaindex_sender())

    def test_a_from_line_in_a_reply_is_not_a_forwarded_sender(self):
        subject = "Re: Order confirmation SO-77"
        documents, _trap = self._process(
            _raw_email(
                "reply",
                [("order.pdf", b"%PDF-1.4 order")],
                "Confirmed.\n\nFrom: Pat Buyer <pat@shop.example>\nSent: Monday",
                subject=subject,
            ),
            subject=subject,
        )

        self.assertFalse(documents.original_sender_email)
        self.assertEqual(
            email_normalize(documents._llamaindex_sender()), "sales@acme.example"
        )


@tagged("post_install", "-at_install")
class TestUploadIntake(TransactionCase):
    """The printer and the Upload button: attachments linked to no document."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.printer = cls.env["res.users"].create(
            {
                "name": "Shop printer",
                "login": "llamaindex-printer",
                "group_ids": [
                    Command.set(
                        [cls.env.ref("llamaindex_document_import.group_upload").id]
                    )
                ],
            }
        )

    def _upload(self, name="scan.pdf", raw=b"%PDF-1.4 scan", user=None):
        with trap_jobs() as trap:
            attachment = (
                self.env["ir.attachment"]
                .with_user(user or self.printer)
                .create(
                    {
                        "name": name,
                        "raw": raw,
                        "res_model": "llamaindex.document",
                        "res_id": 0,
                    }
                )
            )
        return attachment.sudo(), trap

    def test_an_upload_becomes_a_queued_document(self):
        attachment, trap = self._upload()

        document = self.env["llamaindex.document"].browse(attachment.res_id)
        self.assertTrue(document.exists())
        self.assertEqual(attachment.res_model, "llamaindex.document")
        self.assertRecordValues(
            document,
            [
                {
                    "source": "upload",
                    "state": "queued",
                    "attachment_id": attachment.id,
                    "uploaded_by_id": self.printer.id,
                    "content_hash": attachment.checksum,
                    "email_subject": "scan.pdf",
                }
            ],
        )
        self.assertFalse(document._llamaindex_sender())
        self.assertEqual(document.message_main_attachment_id, attachment)
        trap.assert_jobs_count(1)

    def test_the_same_bytes_again_are_an_outbox_retry(self):
        first, _trap = self._upload()
        second, trap = self._upload()

        document = self.env["llamaindex.document"].browse(second.res_id)
        self.assertNotEqual(first.res_id, second.res_id)
        self.assertEqual(document.state, "ignored")
        trap.assert_jobs_count(0)

    def test_a_file_type_that_is_not_allowed_is_refused(self):
        with self.assertRaises(UserError):
            self._upload(name="notes.exe", raw=b"MZ")

    def test_a_user_outside_the_upload_group_makes_no_document(self):
        user = self.env["res.users"].create(
            {
                "name": "Clerk",
                "login": "llamaindex-clerk",
                "group_ids": [Command.set([self.env.ref("base.group_user").id])],
            }
        )

        attachment, trap = self._upload(user=user)

        self.assertFalse(attachment.res_id)
        trap.assert_jobs_count(0)
