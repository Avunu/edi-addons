# Copyright 2026 Avunu LLC (avu.nu)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
from .models.purchase_order import NOTIFY_GROUP_PARAM, REPLY_ALLOWED_PARAM

# The settings of edi_purchase_order_import, which this module replaces.
LEGACY_PARAMS = {
    "edi_purchase_order_import.notify_group_id": NOTIFY_GROUP_PARAM,
    "edi_purchase_order_import.reply_allowed": REPLY_ALLOWED_PARAM,
}


def post_init_hook(env):
    """Keep the settings of edi_purchase_order_import, when it was installed."""
    params = env["ir.config_parameter"].sudo()
    for legacy, current in LEGACY_PARAMS.items():
        value = params.get_param(legacy)
        if value:
            params.set_param(current, value)
