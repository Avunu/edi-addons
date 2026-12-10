# Copyright 2026 Avunu LLC (avu.nu)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
from odoo import api, models

DOCUMENT_MODEL = "llamaindex.document"
UPLOAD_GROUP = "llamaindex_document_import.group_upload"


class IrAttachment(models.Model):
    _inherit = "ir.attachment"

    @api.model_create_multi
    def create(self, vals_list):
        """Turn a file uploaded for no document in particular into a new document.

        The printer and the Upload button create an attachment with
        res_model="llamaindex.document" and res_id=0. Core lets any internal user create
        an attachment that is linked to no record, so the uploader needs no access to
        the documents: being in the Upload group is enough.
        """
        attachments = super().create(vals_list)
        uploads = attachments.filtered(
            lambda att: (
                att.res_model == DOCUMENT_MODEL and not att.res_id and not att.res_field
            )
        )
        if uploads and self.env.user.has_group(UPLOAD_GROUP):
            documents = self.env[DOCUMENT_MODEL]
            for attachment in uploads:
                documents._llamaindex_intake_upload(attachment)
        return attachments
