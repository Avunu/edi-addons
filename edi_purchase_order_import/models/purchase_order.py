# Copyright 2026 Avunu LLC (avu.nu)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
from odoo import models

# The subtype of the notices posted before purchase_llamaindex_import took them over.
LEGACY_NOTICE_SUBTYPE = "edi_purchase_order_import.mt_edi_notice"


class PurchaseOrder(models.Model):
    """The notices of purchase_llamaindex_import, for an order an
    edi.exchange.record created (import_from_email).

    The notices themselves are purchase_llamaindex_import's. This module only
    tells them where the inbound email of such an order is, and holds a notice
    back while the mail gateway has not posted that email yet. It goes away with
    import_from_email at the cut-over.
    """

    _inherit = "purchase.order"

    def _edi_post_notice(
        self, body, email=True, outstanding=True, **message_post_kwargs
    ):
        """Hold the notice back while the inbound email is not posted yet.

        With ``quick_exec`` the order is created and confirmed *inside*
        ``message_new()``, so a notice would get a lower ``mail.message`` id
        than the inbound email it replies to, and a reply to it would be routed
        to the exchange record rather than the order (the gateway picks the
        highest id among the ``References``). The notice is posted right after
        the inbound email (`edi.exchange.record._message_post_after_hook()`),
        and the call returns an empty recordset. Notice arguments that cannot
        be stored as JSON are posted at once.
        """
        self.ensure_one()
        exchange = self._edi_exchange_record()
        if (
            email
            and exchange
            and self._edi_reply_addresses()
            and exchange._edi_inbound_message_pending()
            and exchange._edi_defer_notice(
                body, email, outstanding, message_post_kwargs
            )
        ):
            return self.env["mail.message"]
        return super()._edi_post_notice(
            body, email=email, outstanding=outstanding, **message_post_kwargs
        )

    def _edi_exchange_record(self):
        """The (latest) exchange record that created this order, if any."""
        self.ensure_one()
        # sudo: whoever triggers the import (mail gateway, cron, a manager
        # re-processing) is not necessarily allowed to read exchange records.
        return (
            self.env["edi.exchange.record"]
            .sudo()
            .search(
                [("model", "=", self._name), ("res_id", "=", self.id)],
                order="id desc",
                limit=1,
            )
        )

    def _edi_originating_email(self):
        """The inbound email of the exchange record that created this order.

        The Message-Id and subject are read from the exchange record itself
        (``inbound_message_id``/``inbound_subject``, stored by
        ``import_from_email`` when the mail gateway creates it). That is what
        makes this work with ``quick_exec``, where the order is processed
        before the gateway has posted the inbound ``mail.message``. Exchange
        records that predate those fields fall back to the first inbound
        ``mail.message`` posted on the record. An order no exchange record
        created is purchase_llamaindex_import's.
        """
        self.ensure_one()
        exchange = self._edi_exchange_record()
        if not exchange:
            return super()._edi_originating_email()
        message_id, subject = exchange.inbound_message_id, exchange.inbound_subject
        if not message_id:
            inbound = (
                self.env["mail.message"]
                .sudo()
                .search(
                    [
                        ("model", "=", exchange._name),
                        ("res_id", "=", exchange.id),
                        ("message_type", "=", "email"),
                        ("message_id", "!=", False),
                    ],
                    order="id asc",
                    limit=1,
                )
            )
            message_id, subject = inbound.message_id, inbound.subject
        if not message_id:
            return {}
        return {"message_id": message_id, "subject": subject or ""}

    def _edi_inbound_reply_to(self):
        """The reply addresses ``import_from_email`` stored on the exchange
        record (``inbound_reply_to``), for an order an exchange record
        created."""
        self.ensure_one()
        exchange = self._edi_exchange_record()
        if not exchange:
            return super()._edi_inbound_reply_to()
        return exchange.inbound_reply_to

    def message_post(self, **kwargs):
        """The shop's answer to a notice posted before this module built on
        purchase_llamaindex_import is an internal note too (see
        purchase_llamaindex_import's `message_post()`)."""
        parent_id = kwargs.get("parent_id")
        if parent_id and kwargs.get("message_type") == "email":
            legacy = self.env.ref(LEGACY_NOTICE_SUBTYPE, raise_if_not_found=False)
            parent = self.env["mail.message"].sudo().browse(parent_id)
            if legacy and parent.subtype_id == legacy:
                kwargs.pop("subtype_xmlid", None)
                kwargs["subtype_id"] = self.env["ir.model.data"]._xmlid_to_res_id(
                    "mail.mt_note"
                )
        return super().message_post(**kwargs)
