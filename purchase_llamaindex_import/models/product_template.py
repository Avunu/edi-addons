# Copyright 2026 Avunu LLC (avu.nu)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
from odoo import fields, models


class ProductTemplate(models.Model):
    _inherit = "product.template"

    llamaindex_document_id = fields.Many2one(
        "llamaindex.document",
        string="Created by Import",
        help="The imported document whose purchase order created this product, "
        "from no more than the vendor's line. An automation rule can act on it, "
        "such as one that looks the part up and fills in the rest.",
        readonly=True,
        copy=False,
        index="btree_not_null",
        ondelete="set null",
    )
