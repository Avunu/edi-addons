# Copyright 2026 Avunu LLC (avu.nu)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
{
    "name": "Purchase LlamaIndex Import",
    "summary": "Tell people about purchase orders created from a vendor's order "
    "confirmation by LlamaIndex Document Import, and reply to the shop mailbox "
    "that forwarded it.",
    "version": "18.0.1.1.0",
    "category": "Inventory/Purchase",
    "author": "Avunu LLC",
    "website": "https://github.com/Avunu/edi-addons",
    "license": "AGPL-3",
    "installable": True,
    "depends": [
        # llamaindex.document, base._llamaindex_imported()
        "llamaindex_document_import",
        # purchase.order
        "purchase",
    ],
    "data": [
        "data/ir_config_parameter.xml",
        "data/mail_message_subtype_data.xml",
        "views/product_template_views.xml",
        "views/purchase_order_views.xml",
        "views/res_config_settings_views.xml",
    ],
    "post_init_hook": "post_init_hook",
}
