# Copyright 2026 Avunu LLC (avu.nu)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
from odoo import api, models

# The extracted value that names the vendor of a purchase order. A line's lookup
# reads it from the header, which the resolver passes along with the line's values.
VENDOR_KEY = "partner_id"


class ProductProduct(models.Model):
    _inherit = "product.product"

    @api.model
    def _llamaindex_find(self, value, source):
        """The products whose vendor product code
        (``product.supplierinfo.product_code``) is ``value``, ignoring case.

        When the document names a vendor that exists (its exact name, ignoring
        case), only that vendor's codes count; otherwise every vendor's do. A
        code on a template counts for each of its variants. More than one
        product is ambiguous, and left for review by the import.
        """
        found = super()._llamaindex_find(value, source)
        if found or not value:
            return found
        domain = [("product_code", "=ilike", value)]
        vendors = self._llamaindex_vendors(source.get(VENDOR_KEY))
        if vendors:
            domain.append(("partner_id", "child_of", vendors.ids))
        products = self.browse()
        for info in self.env["product.supplierinfo"].search(domain):
            products |= info.product_id or info.product_tmpl_id.product_variant_ids
        return products

    @api.model
    def _llamaindex_vendors(self, name):
        """The commercial partners of the partners named ``name`` exactly,
        ignoring case."""
        if not name or not isinstance(name, str):
            return self.env["res.partner"]
        return (
            self.env["res.partner"]
            .search([("name", "=ilike", name.strip())])
            .commercial_partner_id
        )
