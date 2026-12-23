# Copyright 2026 Avunu LLC (avu.nu)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""A small draft-state order with lines, for the tests. Loaded with odoo-test-helper's
FakeModelLoader.
"""

from odoo import api, fields, models


class LlamaindexTestOrder(models.Model):
    _name = "llamaindex.test.order"
    _description = "Document import test order"

    name = fields.Char(required=True, default="New")
    state = fields.Selection(
        [("draft", "Draft"), ("done", "Done"), ("cancel", "Cancelled")],
        required=True,
        default="draft",
    )
    partner_id = fields.Many2one("res.partner", required=True)
    reference = fields.Char()
    order_date = fields.Date()
    note = fields.Html()
    company_id = fields.Many2one(
        "res.company", required=True, default=lambda self: self.env.company
    )
    line_ids = fields.One2many("llamaindex.test.order.line", "order_id")
    amount_total = fields.Float(compute="_compute_amount_total", store=True)

    @api.depends("line_ids.quantity", "line_ids.price")
    def _compute_amount_total(self):
        for order in self:
            order.amount_total = sum(
                line.quantity * line.price for line in order.line_ids
            )

    def action_done(self):
        self.state = "done"

    def action_explode(self):
        raise ValueError("confirm failed on purpose")


class LlamaindexTestOrderLine(models.Model):
    _name = "llamaindex.test.order.line"
    _description = "Document import test order line"

    order_id = fields.Many2one(
        "llamaindex.test.order", required=True, ondelete="cascade"
    )
    description = fields.Char(required=True)
    category_id = fields.Many2one("res.partner.category")
    quantity = fields.Float(default=1.0)
    price = fields.Float()


class ResPartnerCategory(models.Model):
    _inherit = "res.partner.category"

    # The lines that use the category, as purchase_stock's purchase_order_line_ids on
    # product.product: the category is not the lines' parent.
    test_line_ids = fields.One2many("llamaindex.test.order.line", "category_id")

    @api.model
    def _llamaindex_find(self, value, source):
        # A lookup of its own, as a vendor's product code would be: "CAT-<id>".
        if value.startswith("CAT-") and value[4:].isdigit():
            return self.browse(int(value[4:])).exists()
        return super()._llamaindex_find(value, source)
