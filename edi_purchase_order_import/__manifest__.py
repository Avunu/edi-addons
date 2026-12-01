# Copyright 2026 Avunu LLC (avu.nu)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
{
    "name": "EDI Purchase Order Import",
    "summary": "Confirm purchase orders created from an inbound EDI/email import "
    "and tell people about them, with the notices of purchase_llamaindex_import.",
    "version": "18.0.1.2.0",
    "category": "Inventory/Purchase",
    "author": "Avunu LLC",
    "website": "https://github.com/Avunu/edi-addons",
    "license": "AGPL-3",
    "installable": True,
    "depends": [
        # edi.input.process.template, edi.exchange.record
        "import_from_email",
        # purchase.order, button_confirm
        "purchase",
        # purchase.order._edi_post_notice() and the notices' settings
        "purchase_llamaindex_import",
    ],
    "data": [
        # the subtype of the notices posted before purchase_llamaindex_import
        "data/mail_message_subtype_data.xml",
    ],
}
