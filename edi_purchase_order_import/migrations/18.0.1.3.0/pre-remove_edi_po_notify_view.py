# Copyright 2026 Avunu LLC (avu.nu)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""Remove the purchase settings view this module no longer ships.

Until purchase_llamaindex_import took over the setting, this module extended the
purchase settings form with the field ``edi_po_notify_group_id``. The field and the
view are gone from the code, but a database that installed the old module keeps the
view. It still references the removed field, so the purchase settings form fails to
validate for every module that loads after this one, and the upgrade stops.

Odoo removes such obsolete records only once all modules have loaded, which a
failed upgrade never reaches. This pre-migrate runs before this module's data
loads, and removes the view only while it still references the removed field.
"""

MODULE = "edi_purchase_order_import"
VIEW_NAME = "res_config_settings_view_form_edi_purchase_order_import"
REMOVED_FIELD = "edi_po_notify_group_id"


def migrate(cr, version):
    cr.execute(
        """
        SELECT imd.id, imd.res_id
          FROM ir_model_data imd
          JOIN ir_ui_view v ON v.id = imd.res_id
         WHERE imd.module = %s
           AND imd.name = %s
           AND imd.model = 'ir.ui.view'
           AND v.arch_db::text LIKE %s
        """,
        (MODULE, VIEW_NAME, f"%{REMOVED_FIELD}%"),
    )
    row = cr.fetchone()
    if not row:
        return
    imd_id, view_id = row
    cr.execute("DELETE FROM ir_ui_view WHERE id = %s", (view_id,))
    cr.execute("DELETE FROM ir_model_data WHERE id = %s", (imd_id,))
