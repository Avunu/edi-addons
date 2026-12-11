# Copyright 2026 Avunu LLC (avu.nu) License AGPL-3.0 or later
# (https://www.gnu.org/licenses/agpl.html). Ported from the Frappe app
# Avunu/llamaindex_document_import: llama_document_log.py, api.py and
# email_ingestion.py.
import logging
from datetime import timedelta

from llamaindex_edi.files import is_candidate_file
from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.tools import email_normalize, html2plaintext

from ..services import mail_addresses, tasks
from .mail_thread import HEADERS_KEY

_logger = logging.getLogger(__name__)

STATES = [
    ("queued", "Queued"),
    ("classifying", "Classifying"),
    ("extracting", "Extracting"),
    ("resolving", "Resolving"),
    ("completed", "Completed"),
    ("needs_review", "Needs Review"),
    ("failed", "Failed"),
    ("ignored", "Ignored"),
]
RETRYABLE_STATES = ("failed", "needs_review")
SOURCES = [("email", "Email"), ("upload", "Upload")]

# The printer's outbox sends a file again when it lost the response. Print to PDF
# stamps every new print with its time, so the same bytes within this window are such a
# retry.
UPLOAD_RETRY_WINDOW = timedelta(days=1)

# The page the email body is printed on when an email has no attachment to import.
_BODY_PAGE = Markup(
    '<!DOCTYPE html><html><head><meta charset="utf-8"/><title>%s</title></head>'
    "<body>%s</body></html>"
)


class LlamaindexDocument(models.Model):
    """One document sent to the import address, and what became of it.

    Each attachment an email brings becomes a document of its own. An email with no
    attachment to import has its body printed to PDF, and that PDF is the document.
    """

    _name = "llamaindex.document"
    _description = "Imported Document"
    _inherit = ["mail.thread.main.attachment", "mail.activity.mixin"]
    _order = "id desc"

    name = fields.Char(required=True, readonly=True, copy=False, default="New")
    state = fields.Selection(
        STATES,
        required=True,
        default="queued",
        readonly=True,
        tracking=True,
        index=True,
    )
    company_id = fields.Many2one(
        "res.company", required=True, default=lambda self: self.env.company
    )
    attachment_id = fields.Many2one(
        "ir.attachment", string="File", readonly=True, ondelete="set null"
    )
    source_message_id = fields.Many2one(
        "mail.message", string="Email", readonly=True, ondelete="set null", copy=False
    )
    source = fields.Selection(SOURCES, required=True, default="email", readonly=True)
    uploaded_by_id = fields.Many2one(
        "res.users", string="Uploaded By", readonly=True, ondelete="set null"
    )
    email_from = fields.Char(string="From", readonly=True)
    email_subject = fields.Char(string="Subject", readonly=True)
    original_sender_email = fields.Char(
        string="Original Sender",
        readonly=True,
        help="The sender a forwarded email quotes. Linked partners are matched on it "
        "instead of the person who forwarded the email.",
    )
    reply_to = fields.Char(
        string="Reply Addresses",
        readonly=True,
        help="Comma-separated addresses a reply to the email should go to: the shop's "
        "mailbox that received it or forwarded it, never the vendor.",
    )
    rule_id = fields.Many2one(
        "llamaindex.rule",
        string="Rule",
        readonly=True,
        ondelete="set null",
        tracking=True,
    )
    classification_confidence = fields.Float(readonly=True, digits=(3, 2))
    classification_reasoning = fields.Text(readonly=True)
    res_reference = fields.Reference(
        selection="_selection_target_model",
        string="Created Record",
        readonly=True,
        copy=False,
    )
    resolution_notes = fields.Text(readonly=True, copy=False)
    raw_extracted_json = fields.Text(
        string="Extracted Data",
        readonly=True,
        copy=False,
        groups="llamaindex_document_import.group_manager",
    )
    error_traceback = fields.Text(
        string="Error",
        readonly=True,
        copy=False,
        groups="llamaindex_document_import.group_manager",
    )
    retry_count = fields.Integer(readonly=True, copy=False)
    content_hash = fields.Char(readonly=True, copy=False, index=True)
    llama_file_id = fields.Char(string="LlamaCloud File", readonly=True, copy=False)
    classify_job_id = fields.Char(
        string="LlamaCloud Classify Job", readonly=True, copy=False
    )
    extract_job_id = fields.Char(
        string="LlamaCloud Extract Job", readonly=True, copy=False
    )
    remote_job_started_at = fields.Datetime(readonly=True, copy=False)

    @api.model
    def _selection_target_model(self):
        return [
            (model.model, model.name)
            for model in self.env["ir.model"].sudo().search([])
        ]

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            # An empty name too: the mail gateway names a record after the email's
            # subject, and an email without one would leave the document unnamed.
            if vals.get("name") in (None, False, "", "New"):
                vals["name"] = (
                    self.env["ir.sequence"].next_by_code("llamaindex.document") or "New"
                )
        documents = super().create(vals_list)
        documents.filtered("attachment_id")._llamaindex_show_file()
        return documents

    def write(self, vals):
        result = super().write(vals)
        if vals.get("attachment_id"):
            self._llamaindex_show_file()
        return result

    def _llamaindex_show_file(self):
        """Make each document's file its main attachment, which the form shows
        beside it."""
        for document in self:
            document._message_set_main_attachment_id(
                document.attachment_id, force=True, filter_xml=False
            )

    @api.model
    def message_new(self, msg_dict, custom_values=None):
        """A new email to the import address. Its attachments are assigned once the
        gateway has posted them.
        """
        values = {
            # Numbered by create(), not named after the subject as the gateway would.
            "name": "New",
            "source": "email",
            "email_from": msg_dict.get("email_from") or False,
            "email_subject": (msg_dict.get("subject") or "")[:255] or False,
        }
        values.update(custom_values or {})
        return super().message_new(msg_dict, custom_values=values)

    def _message_post_after_hook(self, message, msg_vals):
        result = super()._message_post_after_hook(message, msg_vals)
        if message.message_type == "email" and not self.env.context.get(
            "llamaindex_no_intake"
        ):
            self._llamaindex_intake(message)
        return result

    def _llamaindex_intake(self, message):
        """Make one document for each attachment of an inbound email that is worth
        importing, and queue each one.

        The first goes to this document when it has no file yet, the rest to new
        documents that keep the email's sender and subject. An email that brings no such
        attachment has its body printed to PDF instead. A reply that the gateway files
        on an existing document (its References name that document's email) is not an
        update: its files become new documents too.
        """
        self.ensure_one()
        settings = tasks.get_settings(self.env)
        sources = message.attachment_ids.filtered(
            lambda att: is_candidate_file(att.name, settings.allowed_extensions)
        ).sorted("id")
        if not sources:
            sources = self._llamaindex_body_attachment(message)
        if not sources:
            if not self.attachment_id:
                self.state = "ignored"
            return
        holder = self.browse() if self.attachment_id else self
        email_values = self._llamaindex_email_values(message)
        for attachment in sources:
            document = holder or self.copy({"company_id": self.company_id.id})
            holder = self.browse()
            attachment.sudo().write({"res_model": self._name, "res_id": document.id})
            document.write(
                {
                    **email_values,
                    "attachment_id": attachment.id,
                    "source_message_id": message.id,
                    "state": "queued",
                }
            )
            tasks.enqueue_processing(document, 0)

    @api.model
    def _llamaindex_email_values(self, message):
        """The sender fields of a document made from an inbound email.

        Read from the posted message, not in message_new(): a reply that the gateway
        files on an earlier document never reaches message_new(). The routing headers
        are in the context during both (see mail_thread.py).
        """
        email_from = message.email_from or False
        headers = self.env.context.get(HEADERS_KEY) or {}
        original = mail_addresses.original_sender(
            html2plaintext(message.body or ""), message.subject
        )
        if original and (
            original == email_normalize(email_from or "")
            or original in mail_addresses.instance_addresses(self.env)
        ):
            original = None
        return {
            "source": "email",
            "email_from": email_from,
            "email_subject": (message.subject or "")[:255] or False,
            "original_sender_email": original or False,
            "reply_to": ", ".join(
                mail_addresses.reply_addresses(self.env, email_from, headers)
            )
            or False,
        }

    def _llamaindex_sender(self):
        """The address linked partners are matched on: the original sender of a
        forwarded email, else the sender, unless the sender is an internal user (a
        colleague who forwarded the email by hand, quoting no sender). False for an
        upload.
        """
        self.ensure_one()
        if self.original_sender_email:
            return self.original_sender_email
        sender = email_normalize(self.email_from or "")
        if not sender:
            return False
        colleague = (
            self.env["res.users"]
            .sudo()
            .with_context(active_test=False)
            .search_count(
                [("share", "=", False), ("partner_id.email_normalized", "=", sender)],
                limit=1,
            )
        )
        return False if colleague else self.email_from

    @api.model
    def _llamaindex_intake_upload(self, attachment):
        """Make a document of a file uploaded for no document in particular (the printer
        and the Upload button), and queue it.

        The same bytes uploaded again within UPLOAD_RETRY_WINDOW are the printer's
        outbox retrying, and the new document is Ignored.
        """
        settings = tasks.get_settings(self.env)
        if not is_candidate_file(attachment.name, settings.allowed_extensions):
            raise UserError(
                self.env._(
                    "%(file)s cannot be imported. The allowed file types are: "
                    "%(types)s.",
                    file=attachment.name,
                    types=settings.allowed_extensions,
                )
            )
        documents = self.sudo()
        original = attachment.checksum and documents.search(
            [
                ("source", "=", "upload"),
                ("content_hash", "=", attachment.checksum),
                ("create_date", ">=", fields.Datetime.now() - UPLOAD_RETRY_WINDOW),
            ],
            limit=1,
        )
        document = documents.create(
            {
                "source": "upload",
                "uploaded_by_id": self.env.uid,
                "company_id": self.env.company.id,
                "attachment_id": attachment.id,
                "content_hash": attachment.checksum or False,
                "email_subject": attachment.name,
                "state": "ignored" if original else "queued",
            }
        )
        attachment.sudo().write({"res_model": self._name, "res_id": document.id})
        if original:
            body = self.env._(
                "Ignored: %s received the same file less than a day ago.",
                original.display_name,
            )
        else:
            body = self.env._("Uploaded by %s.", self.env.user.name)
        document.message_post(body=body, attachment_ids=attachment.ids)
        if not original:
            tasks.enqueue_processing(document, 0)
        return document

    def _llamaindex_body_attachment(self, message):
        """The email body as an attachment of this document: a PDF, or the HTML itself
        when PDF printing is not set up.

        Returns an empty recordset when the body has no text.
        """
        body = message.body or ""
        if not html2plaintext(body).strip():
            return self.env["ir.attachment"]
        title = self.email_subject or self.name
        page = _BODY_PAGE % (title, Markup(body))
        report = self.env["ir.actions.report"]
        if report.get_wkhtmltopdf_state() in ("ok", "upgrade"):
            try:
                content, name = report._run_wkhtmltopdf([page]), f"{title}.pdf"
            except Exception:
                _logger.warning(
                    "document=%s could not print the email body to PDF",
                    self.id,
                    exc_info=True,
                )
                content, name = str(page).encode(), f"{title}.html"
        else:
            content, name = str(page).encode(), f"{title}.html"
        return (
            self.env["ir.attachment"]
            .sudo()
            .create(
                {
                    "name": name.replace("/", "-"),
                    "raw": content,
                    "res_model": self._name,
                    "res_id": self.id,
                }
            )
        )

    def _llamaindex_process(self, attempt=None):
        """The queue job of one attempt. queue_job_data.xml allows it to commit."""
        self.ensure_one()
        tasks.process_document_log(self, attempt)

    def action_retry(self):
        """Queue a document that is Failed or Needs Review again, as a new attempt.

        Refused when the document already created a record, so a retry never creates a
        second one. The uploaded file id is cleared, because LlamaCloud may have expired
        it. A LlamaCloud job id that is still stored is kept, so the retry reads that
        job instead of paying for another.
        """
        for document in self:
            if document.res_reference:
                raise UserError(
                    self.env._(
                        "%(document)s already created %(record)s, so it cannot be "
                        "retried.",
                        document=document.display_name,
                        record=document.res_reference.display_name,
                    )
                )
            if document.state not in RETRYABLE_STATES:
                raise UserError(
                    self.env._(
                        "Only a document that failed or needs review can be retried. "
                        "%s is not one.",
                        document.display_name,
                    )
                )
            document.write(
                {
                    "retry_count": document.retry_count + 1,
                    "llama_file_id": False,
                    "state": "queued",
                }
            )
            tasks.enqueue_processing(document, document.retry_count)
        return True

    def action_open_record(self):
        self.ensure_one()
        record = self.res_reference
        if not record:
            return False
        return {
            "type": "ir.actions.act_window",
            "res_model": record._name,
            "res_id": record.id,
            "view_mode": "form",
            "target": "current",
        }

    @api.model
    def _cron_fail_stale(self):
        return tasks.fail_stale_logs(self.env)
