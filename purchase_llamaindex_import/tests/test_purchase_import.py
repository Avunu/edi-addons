# Copyright 2026 Avunu LLC (avu.nu)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
import ast
import base64
import json
from unittest import mock

from llamaindex_edi.client import Classification, ExtractionResult
from markupsafe import Markup

from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, tagged

from odoo.addons.llamaindex_document_import.services import tasks
from odoo.addons.purchase_llamaindex_import.hooks import post_init_hook
from odoo.addons.purchase_llamaindex_import.models.purchase_order import (
    NOTIFY_GROUP_PARAM,
    REPLY_ALLOWED_PARAM,
)
from odoo.addons.queue_job.tests.common import trap_jobs

ALIAS_NAME = "documents"
ALIAS_DOMAIN = "po-notice-test.example"
ALIAS_EMAIL = f"{ALIAS_NAME}@{ALIAS_DOMAIN}"
SHOP_EMAIL = "orders@shop.example"
VENDOR_NAME = "PO NOTICE TEST VENDOR"
VENDOR_EMAIL = "sales@vendor.example"
SUBJECT = "Order confirmation ORD-1"
PARAM = "llamaindex_document_import."
NOTICE = "purchase_llamaindex_import.mt_edi_notice"

RAW_EMAIL = """\
Delivered-To: {alias}
Message-Id: {message_id}
Subject: {subject}
From: {sender}
To: {to}
{extra_headers}Date: Mon, 09 Nov 2026 10:00:00 +0000
MIME-Version: 1.0
Content-Type: multipart/mixed; boundary="BOUNDARY"

--BOUNDARY
Content-Type: text/plain; charset="utf-8"

Please find our order confirmation attached.
--BOUNDARY
Content-Type: application/pdf; name="order.pdf"
Content-Disposition: attachment; filename="order.pdf"
Content-Transfer-Encoding: base64

{pdf}
--BOUNDARY--
"""

GMAIL_FORWARD_HEADERS = (
    f"X-Forwarded-For: {SHOP_EMAIL} {ALIAS_EMAIL}\nX-Forwarded-To: {ALIAS_EMAIL}\n"
)

RAW_REPLY = """\
Message-Id: <shop-reply-{n}@shop.example>
In-Reply-To: {notice_id}
References: {inbound_id} {notice_id}
Subject: Re: {subject}
From: Shop Orders <{shop_email}>
To: {reply_to}
Date: Mon, 09 Nov 2026 11:00:00 +0000
MIME-Version: 1.0
Content-Type: text/plain; charset="utf-8"

Thanks, noted.
"""


@tagged("post_install", "-at_install")
class TestPurchaseImportNotice(TransactionCase):
    """The notices of a purchase order a document import created: internal
    note, inbox notification for the notify group (never an email), and one
    threaded email to the shop mailbox that forwarded the vendor's email (never
    the vendor).

    Inbound emails go through the real mail gateway
    (`mail.thread.message_process()`) to the import address, then the import's
    queue job runs with LlamaCloud mocked, so the headers a mail server really
    adds and the order of the messages are exercised for real.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # leave the emails queued ("outgoing") instead of sending - and, being
        # auto_delete, deleting - them on the spot
        cls.env = cls.env(context=dict(cls.env.context, mail_notify_force_send=False))
        ref = cls.env.ref
        cls.vendor = cls.env["res.partner"].create(
            {"name": VENDOR_NAME, "email": VENDOR_EMAIL}
        )
        # A group of its own, so only the users below are notified
        cls.group = cls.env["res.groups"].create({"name": "PO notice test notify"})
        cls.manager = cls.env["res.users"].create(
            {
                "name": "PO Notice Manager",
                "login": "po_notice_manager",
                "email": "po.notice.manager@example.com",
                "notification_type": "email",
                "groups_id": [(6, 0, [ref("base.group_user").id, cls.group.id])],
            }
        )
        params = cls.env["ir.config_parameter"].sudo()
        params.set_param(NOTIFY_GROUP_PARAM, cls.group.id)
        # the shop mailboxes notices may be emailed to
        params.set_param(REPLY_ALLOWED_PARAM, "@shop.example")
        params.set_param(PARAM + "enabled", "True")
        params.set_param(PARAM + "api_key", "test-key")
        params.set_param(PARAM + "import_user_id", str(ref("base.user_root").id))
        # an internal user who follows the order (emails by preference) and a
        # portal user: neither may get anything
        cls.follower = cls.env["res.users"].create(
            {
                "name": "PO Notice Follower",
                "login": "po_notice_follower",
                "email": "po.notice.follower@example.com",
                "notification_type": "email",
                "groups_id": [(6, 0, [ref("base.group_user").id])],
            }
        )
        cls.portal = cls.env["res.users"].create(
            {
                "name": "PO Notice Portal",
                "login": "po_notice_portal",
                "email": "po.notice.portal@example.com",
                "groups_id": [(6, 0, [ref("base.group_portal").id])],
            }
        )
        cls.rule = cls.env["llamaindex.rule"].create(
            {
                "name": "Vendor order confirmation",
                "code": "purchase_order",
                "model_id": cls.env["ir.model"]._get_id("purchase.order"),
                "classification_description": "A vendor's order confirmation",
                "included_fields": "partner_id, partner_ref, order_line, "
                "product_id, product_qty, price_unit",
                "duplicate_key_fields": "partner_id, partner_ref",
                "confirm_method": "button_confirm",
            }
        )
        domain = cls.env["mail.alias.domain"].create({"name": ALIAS_DOMAIN})
        ref("llamaindex_document_import.mail_alias_document_import").write(
            {"alias_domain_id": domain.id, "alias_name": ALIAS_NAME}
        )

    # -- helpers -----------------------------------------------------------

    def _receive_email(
        self,
        n,
        sender=f"Vendor Sales <{VENDOR_EMAIL}>",
        to=SHOP_EMAIL,
        extra_headers=GMAIL_FORWARD_HEADERS,
        subject=SUBJECT,
        vendor=VENDOR_NAME,
        lines=None,
        expect_record=True,
    ):
        """Feed an inbound email through the mail gateway and run the import
        of its file; return the llamaindex.document."""
        message_id = f"<inbound-order-{n}@vendor.example>"
        with trap_jobs():
            self.env["mail.thread"].message_process(
                None,
                RAW_EMAIL.format(
                    alias=ALIAS_EMAIL,
                    message_id=message_id,
                    subject=subject,
                    sender=sender,
                    to=to,
                    extra_headers=extra_headers,
                    pdf=base64.b64encode(f"%PDF-1.4 order {n}".encode()).decode(),
                ),
            )
        document = self.env["llamaindex.document"].search(
            [("source_message_id.message_id", "=", message_id)]
        )
        self.assertEqual(len(document), 1)
        data = {"partner_id": vendor, "partner_ref": f"ORD-{n}"}
        if lines:
            data["order_line"] = lines
        self._import(document, data)
        if expect_record:
            self.assertTrue(document.res_reference, document.resolution_notes)
        return document

    def _import(self, document, data):
        """Run the import's queue job, LlamaCloud and commits mocked."""
        llama = {
            "upload": "dfl-1",
            "start_classify": "cls-1",
            "poll_classify": Classification("purchase_order", 0.95, "an order"),
            "start_extract": "ext-1",
            "poll_extract": ExtractionResult(data=data, raw_json=json.dumps(data)),
        }
        patchers = [
            mock.patch.object(tasks.llama_client, name, return_value=value)
            for name, value in llama.items()
        ] + [
            mock.patch.object(tasks, name, side_effect=lambda env: env.flush_all())
            for name in ("_commit", "_rollback")
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        with trap_jobs():
            document._llamaindex_process(0)
        document.invalidate_recordset()

    def _receive_with_followers(self, n, **kwargs):
        """`_receive_email()`, with the vendor and other people following the
        order before it is confirmed and notified (as they would be)."""
        original = self.env.registry["purchase.order"]._edi_confirm_and_notify
        test = self

        def subscribe_then_notify(order):
            order.message_subscribe(
                partner_ids=(
                    test.vendor | test.follower.partner_id | test.portal.partner_id
                ).ids,
            )
            # even explicitly subscribed to the notice subtype
            order.message_follower_ids.filtered(
                lambda f: (
                    f.partner_id in test.follower.partner_id | test.portal.partner_id
                )
            ).sudo().subtype_ids |= test.env.ref(NOTICE)
            return original(order)

        with mock.patch.object(
            self.env.registry["purchase.order"],
            "_edi_confirm_and_notify",
            subscribe_then_notify,
        ):
            return self._receive_email(n, **kwargs)

    def _notices(self, order):
        return order.message_ids.filtered(
            lambda m: m.subtype_id == self.env.ref(NOTICE)
        ).sorted("id")

    def _notice(self, order):
        notice = self._notices(order)
        self.assertEqual(len(notice), 1)
        return notice

    def _mails(self, message):
        return self.env["mail.mail"].search([("mail_message_id", "=", message.id)])

    def _inbox(self, user, message):
        return self.env["mail.notification"].search(
            [
                ("mail_message_id", "=", message.id),
                ("res_partner_id", "=", user.partner_id.id),
            ]
        )

    def _rfc822(self, mail):
        values = mail._prepare_outgoing_list()[0]
        return self.env["ir.mail_server"].build_email(
            email_from=values["email_from"],
            email_to=values["email_to"],
            subject=values["subject"],
            body=values["body"],
            references=values["references"],
            message_id=values["message_id"],
            headers=values["headers"],
        )

    def _all_mail_to(self, partner_or_email):
        mails = self.env["mail.mail"].search([])
        if isinstance(partner_or_email, str):
            return mails.filtered(lambda m: partner_or_email in (m.email_to or ""))
        return mails.filtered(lambda m: partner_or_email in m.recipient_ids)

    # -- tests -------------------------------------------------------------

    def test_gmail_forward_replies_to_the_shop_mailbox_only(self):
        mails_before = self.env["mail.mail"].search([]).ids
        document = self._receive_with_followers(1)
        # the shop address, not the vendor, not the Odoo alias
        self.assertEqual(document.reply_to, SHOP_EMAIL)
        order = document.res_reference
        self.assertEqual(order._name, "purchase.order")
        self.assertEqual(order.state, "purchase")
        self.assertEqual(order._llamaindex_document(), document)
        # the vendor is a follower with an email address, as are others
        self.assertIn(self.vendor, order.message_partner_ids)
        self.assertIn(self.follower.partner_id, order.message_partner_ids)

        notice = self._notice(order)
        inbound = document.source_message_id
        self.assertEqual(notice.subject, "Re: " + SUBJECT)
        self.assertTrue(notice.subtype_id.internal)
        self.assertTrue(notice.edi_notice_outstanding)
        self.assertGreater(notice.id, inbound.id)

        # exactly one email, to the shop mailbox only
        mails = self._mails(notice)
        self.assertEqual(len(mails), 1)
        self.assertEqual(mails.email_to, SHOP_EMAIL)
        self.assertFalse(mails.recipient_ids)
        self.assertFalse(mails.email_cc)
        # and no other email went out at all from this order
        new_mails = self.env["mail.mail"].search([("id", "not in", mails_before)])
        self.assertEqual(new_mails, mails)
        for nobody in (
            self.vendor,
            self.follower.partner_id,
            self.portal.partner_id,
            self.manager.partner_id,
        ):
            self.assertFalse(self._all_mail_to(nobody))
        self.assertFalse(self._all_mail_to(VENDOR_EMAIL))

        # threaded as a reply, with the note's own Message-Id
        rfc822 = self._rfc822(mails)
        self.assertEqual(rfc822["Subject"], "Re: " + SUBJECT)
        self.assertEqual(rfc822["In-Reply-To"], inbound.message_id)
        references = rfc822["References"].split()
        self.assertEqual(references[0], inbound.message_id)
        self.assertEqual(references[-1], notice.message_id)
        self.assertEqual(rfc822["Message-Id"], notice.message_id)
        self.assertEqual(mails.message_id, notice.message_id)
        self.assertEqual(
            ast.literal_eval(mails.headers)["In-Reply-To"], inbound.message_id
        )
        self.assertEqual(mails.state, "outgoing")

    def test_group_gets_the_inbox_notification_but_no_email(self):
        document = self._receive_with_followers(2)
        notice = self._notice(document.res_reference)
        # notification preference is "email", yet inbox only
        self.assertEqual(self.manager.notification_type, "email")
        notifications = self._inbox(self.manager, notice)
        self.assertEqual(len(notifications), 1)
        self.assertEqual(notifications.notification_type, "inbox")
        self.assertFalse(notifications.is_read)
        self.assertEqual(self.manager.partner_id._get_needaction_count(), 1)
        # internal follower subscribed to the notice subtype: inbox as well,
        # still no email; the portal follower gets nothing at all
        self.assertEqual(self._inbox(self.follower, notice).notification_type, "inbox")
        self.assertFalse(self._inbox(self.portal, notice))
        self.assertFalse(
            self.env["mail.notification"].search(
                [
                    ("mail_message_id", "=", notice.id),
                    ("notification_type", "=", "email"),
                ]
            )
        )

    def test_manual_forward_replies_to_the_forwarder(self):
        document = self._receive_email(
            3,
            sender="Shop Person <person@shop.example>",
            to=ALIAS_EMAIL,
            extra_headers="",
            subject="Fwd: " + SUBJECT,
        )
        self.assertEqual(document.reply_to, "person@shop.example")
        notice = self._notice(document.res_reference)
        self.assertEqual(notice.subject, "Re: Fwd: " + SUBJECT)
        mails = self._mails(notice)
        self.assertEqual(len(mails), 1)
        self.assertEqual(mails.email_to, "person@shop.example")

    def test_existing_re_prefix_is_not_doubled(self):
        document = self._receive_email(4, subject="RE:  Order  ORD-4")
        self.assertEqual(
            self._notice(document.res_reference).subject, "RE: Order ORD-4"
        )

    def test_vendor_writing_to_the_alias_is_not_answered(self):
        # no forwarding: only the vendor's own address is known (as the
        # sender, the fallback), and the vendor must never be emailed
        document = self._receive_email(
            5, to=ALIAS_EMAIL, extra_headers="", sender=VENDOR_EMAIL
        )
        self.assertEqual(document.reply_to, VENDOR_EMAIL)
        order = document.res_reference
        self.assertEqual(order._edi_reply_addresses(), [])
        notice = self._notice(order)
        self.assertFalse(self._mails(notice))
        self.assertFalse(self._all_mail_to(VENDOR_EMAIL))
        self.assertTrue(self._inbox(self.manager, notice))

    def test_no_reply_addresses_sends_nothing_but_notifies_the_inbox(self):
        document = self._receive_email(
            6,
            sender="Vendor <no-reply@vendor.example>",
            to=ALIAS_EMAIL,
            extra_headers="",
        )
        self.assertFalse(document.reply_to)
        order = document.res_reference
        self.assertEqual(order.state, "purchase")
        notice = self._notice(order)
        self.assertFalse(self._mails(notice))
        self.assertEqual(self._inbox(self.manager, notice).notification_type, "inbox")
        self.assertFalse(self._all_mail_to(self.manager.partner_id))

    def test_an_imported_order_shows_its_source_file(self):
        document = self._receive_email(40)
        order = document.res_reference

        source = self.env["ir.attachment"].search(
            [
                ("res_model", "=", "purchase.order"),
                ("res_id", "=", order.id),
                ("checksum", "=", document.attachment_id.checksum),
            ]
        )
        self.assertEqual(len(source), 1)
        self.assertEqual(order.message_main_attachment_id, source)
        self.assertTrue(order.llamaindex_imported)

    def test_order_without_email_origin(self):
        # e.g. created by hand
        order = self.env["purchase.order"].create({"partner_id": self.vendor.id})
        self.assertEqual(order._edi_originating_email(), {})
        order._edi_confirm_and_notify()
        self.assertEqual(order.state, "purchase")
        notice = self._notice(order)
        self.assertFalse(notice.subject and notice.subject.startswith("Re:"))
        self.assertFalse(self._mails(notice))
        self.assertEqual(self._inbox(self.manager, notice).notification_type, "inbox")
        # same through a document that does not come from an email (an upload)
        self.env["llamaindex.document"].create(
            {"source": "upload", "res_reference": f"purchase.order,{order.id}"}
        )
        self.assertEqual(order._edi_originating_email(), {})
        self.assertEqual(order._edi_reply_addresses(), [])
        self.assertFalse(self._mails(order._edi_post_notice("again")))

    def test_an_order_that_needs_review_stays_a_request_for_quotation(self):
        # a fuzzy vendor match is flagged, so the rule's confirm does not run
        self.env["llamaindex.entity.match"].create(
            {"model_id": self.env["ir.model"]._get_id("res.partner"), "fuzzy": True}
        )
        self.env["ir.config_parameter"].sudo().set_param(
            PARAM + "fuzzy_match_threshold", "60"
        )
        with mock.patch.object(
            self.env.registry["purchase.order"], "_edi_confirm_and_notify"
        ) as confirm:
            document = self._receive_email(7, vendor="PO NOTICE TEST VENDR")
        confirm.assert_not_called()
        self.assertEqual(document.state, "needs_review")
        order = document.res_reference
        self.assertEqual((order.partner_id, order.state), (self.vendor, "draft"))
        notice = self._notice(order)
        self.assertIn("needs review", notice.body)
        self.assertIn(f'data-oe-id="{document.id}"', notice.body)
        self.assertFalse(notice.edi_notice_outstanding)
        self.assertTrue(self._inbox(self.manager, notice))
        self.assertEqual(self._mails(notice).email_to, SHOP_EMAIL)

    def test_post_notice_options(self):
        document = self._receive_email(8)
        order = document.res_reference
        inbound_id = document.source_message_id.message_id
        # email=False: note + inbox only
        note = order._edi_post_notice("Only here", email=False, outstanding=False)
        self.assertFalse(self._mails(note))
        self.assertTrue(self._inbox(self.manager, note))
        self.assertFalse(note.edi_notice_outstanding)
        self.assertEqual(note.subject, "Re: " + SUBJECT)
        # a later one: emailed once, own subject honoured
        later = order._edi_post_notice(
            "Another thing", subject="Different", author_id=self.follower.partner_id.id
        )
        self.assertEqual(later.subject, "Different")
        self.assertEqual(later.author_id, self.follower.partner_id)
        mails = self._mails(later)
        self.assertEqual(mails.mapped("email_to"), [SHOP_EMAIL])
        self.assertEqual(self._rfc822(mails)["In-Reply-To"], inbound_id)
        self.assertEqual(self._rfc822(mails)["References"].split()[0], inbound_id)

    def test_reply_from_the_shop_mailbox_lands_on_the_purchase_order(self):
        document = self._receive_email(9)
        order = document.res_reference
        notice = self._notice(order)
        documents = self.env["llamaindex.document"].search_count([])
        with trap_jobs() as trap:
            self.env["mail.thread"].message_process(
                None,
                RAW_REPLY.format(
                    n=9,
                    notice_id=notice.message_id,
                    inbound_id=document.source_message_id.message_id,
                    subject=SUBJECT,
                    shop_email=SHOP_EMAIL,
                    reply_to=notice.reply_to or ALIAS_EMAIL,
                ),
            )
        reply = self.env["mail.message"].search(
            [("message_id", "=", "<shop-reply-9@shop.example>")]
        )
        self.assertEqual((reply.model, reply.res_id), ("purchase.order", order.id))
        self.assertEqual(self.env["llamaindex.document"].search_count([]), documents)
        trap.assert_jobs_count(0)

    def test_clear_notices_marks_the_inbox_read_for_everybody(self):
        document = self._receive_with_followers(10)
        order = document.res_reference
        notice = self._notice(order)
        other = order._edi_post_notice("Not clearable", email=False, outstanding=False)
        for message in (notice, other):
            self.assertFalse(self._inbox(self.manager, message).is_read)
        self.assertEqual(self.manager.partner_id._get_needaction_count(), 2)
        self.assertEqual(self.follower.partner_id._get_needaction_count(), 2)

        # a user who is not the recipient, with no business with purchases
        outsider = self.env["res.users"].create(
            {
                "name": "PO Notice Outsider",
                "login": "po_notice_outsider",
                "email": "outsider@example.com",
                "groups_id": [(6, 0, [self.env.ref("base.group_user").id])],
            }
        )
        cleared = order.with_user(outsider)._edi_clear_notices()
        self.assertEqual(cleared, notice)
        self.assertTrue(self._inbox(self.manager, notice).is_read)
        self.assertTrue(self._inbox(self.follower, notice).is_read)
        # the other one was not an outstanding notice
        self.assertFalse(self._inbox(self.manager, other).is_read)
        self.assertEqual(self.manager.partner_id._get_needaction_count(), 1)
        self.assertEqual(self.follower.partner_id._get_needaction_count(), 1)
        # idempotent
        order._edi_clear_notices()
        self.assertEqual(self.manager.partner_id._get_needaction_count(), 1)

    def test_clear_notices_tells_the_client_through_the_bus(self):
        order = self.env["purchase.order"].create({"partner_id": self.vendor.id})
        order._edi_post_notice("Look", email=False)
        with mock.patch(
            "odoo.addons.bus.models.bus_listener_mixin.BusListenerMixin._bus_send"
        ) as bus_send:
            order._edi_clear_notices()
        self.assertTrue(
            [
                call
                for call in bus_send.call_args_list
                if call.args[0] == "mail.message/mark_as_read"
                and call.args[1]["needaction_inbox_counter"] == 0
            ]
        )

    def test_hook_can_say_the_notice_is_no_longer_needed(self):
        calls = []

        def not_needed(order):
            calls.append(order.id)
            return False

        with mock.patch.object(
            self.env.registry["purchase.order"], "_edi_notice_still_needed", not_needed
        ):
            document = self._receive_email(11)
        order = document.res_reference
        self.assertEqual(calls, [order.id])
        notice = self._notice(order)
        # posted and emailed all the same, but nobody has anything to do
        self.assertEqual(self._mails(notice).email_to, SHOP_EMAIL)
        self.assertFalse(self._inbox(self.manager, notice))
        self.assertFalse(notice.edi_notice_outstanding)
        self.assertEqual(self.manager.partner_id._get_needaction_count(), 0)
        # not consulted for a notice that is not outstanding
        calls.clear()
        with mock.patch.object(
            self.env.registry["purchase.order"], "_edi_notice_still_needed", not_needed
        ):
            note = order._edi_post_notice("Info", email=False, outstanding=False)
        self.assertEqual(calls, [])
        self.assertTrue(self._inbox(self.manager, note))
        # default: still needed
        self.assertTrue(order._edi_notice_still_needed())

    def test_runs_as_a_low_privilege_user(self):
        # the import may run as a portal-ish user: the notice is posted
        # anyway, without widening what that user can read
        order = self.env["purchase.order"].create({"partner_id": self.vendor.id})
        notice = order.with_user(self.portal)._edi_post_notice("From a portal user")
        self.assertTrue(notice.sudo().edi_notice_outstanding)
        self.assertEqual(notice.sudo().author_id, self.env.ref("base.partner_root"))
        self.assertTrue(self._inbox(self.manager, notice.sudo()))
        self.assertEqual(
            order.with_user(self.portal)._edi_notify_partners(),
            self.manager.partner_id,
        )
        # the portal user can neither read the order nor its notices
        self.assertFalse(
            self.env["mail.message"]
            .with_user(self.portal)
            .search([("id", "=", notice.id)])
        )

    def test_confirmation_is_idempotent(self):
        document = self._receive_email(12)
        order = document.res_reference
        order._edi_confirm_and_notify()
        self.assertEqual(order.state, "purchase")

    # -- where the notice may go ----------------------------------------------

    def test_gmail_forward_keeps_the_shop_mailbox_of_the_second_delivered_to(self):
        # A Gmail forwarding rule keeps the shop mailbox's own Delivered-To
        # (lower in the header block); only the top-most one is the Odoo side.
        document = self._receive_email(
            13,
            to="Orders <orders@shop.example>",
            extra_headers=(
                GMAIL_FORWARD_HEADERS + f"Delivered-To: {SHOP_EMAIL}\n"
                f"X-Original-To: {SHOP_EMAIL}\n"
            ),
        )
        self.assertEqual(document.reply_to, SHOP_EMAIL)
        notice = self._notice(document.res_reference)
        self.assertEqual(self._mails(notice).email_to, SHOP_EMAIL)

    def test_a_colleague_of_the_vendor_in_to_is_not_emailed(self):
        document = self._receive_email(
            14,
            to=f"{SHOP_EMAIL}, accounting@vendor.example, big@customer.example",
            extra_headers="",
        )
        # the vendor's colleague is out at intake; the third party is let
        # through by intake but the allowed addresses keep it out
        self.assertIn(SHOP_EMAIL, document.reply_to)
        self.assertNotIn("accounting@vendor.example", document.reply_to)
        order = document.res_reference
        self.assertEqual(order._edi_reply_addresses(), [SHOP_EMAIL])
        self.assertEqual(self._mails(self._notice(order)).email_to, SHOP_EMAIL)

    def test_addresses_nobody_vouched_for_are_never_emailed(self):
        # whoever can write to the alias chooses To and X-Forwarded-For
        evil = ", ".join(f"v{i}@evil.example" for i in range(20))
        document = self._receive_email(
            15,
            to=f"{evil}, {SHOP_EMAIL}",
            sender="Somebody <somebody@elsewhere.example>",
            extra_headers="",
        )
        self.assertLessEqual(len(document.reply_to.split(",")), 5)
        order = document.res_reference
        self.assertEqual(order._edi_reply_addresses(), [])
        notice = self._notice(order)
        self.assertFalse(self._mails(notice))
        self.assertFalse(self._all_mail_to("evil.example"))
        # the inbox notification still happens
        self.assertTrue(self._inbox(self.manager, notice))

    def test_allowed_addresses_are_addresses_domains_and_known_emails(self):
        order = self.env["purchase.order"].create({"partner_id": self.vendor.id})
        params = self.env["ir.config_parameter"].sudo()
        params.set_param(REPLY_ALLOWED_PARAM, "a@x.example, @y.example\nz.example")
        allowed = order._edi_reply_address_allowed()
        for address in ("a@x.example", "b@y.example", "c@z.example"):
            self.assertTrue(allowed(address), address)
        for address in ("b@x.example", "a@sub.y.example", "c@other.example"):
            self.assertFalse(allowed(address), address)
        # internal users' and companies' emails are always allowed, portal
        # users' are not
        self.assertTrue(allowed(self.manager.partner_id.email))
        self.env.company.sudo().email = "shop@company.example"
        allowed = order._edi_reply_address_allowed()
        self.assertTrue(allowed("shop@company.example"))
        self.assertFalse(allowed(self.portal.partner_id.email))
        params.set_param(REPLY_ALLOWED_PARAM, False)
        allowed = order._edi_reply_address_allowed()
        self.assertFalse(allowed(SHOP_EMAIL))
        self.assertTrue(allowed(self.manager.partner_id.email))

    def test_internal_user_mailbox_is_emailed_without_any_setting(self):
        self.env["ir.config_parameter"].sudo().set_param(REPLY_ALLOWED_PARAM, False)
        document = self._receive_email(
            16,
            to=self.manager.partner_id.email,
            extra_headers="",
        )
        notice = self._notice(document.res_reference)
        self.assertEqual(self._mails(notice).email_to, self.manager.partner_id.email)

    # -- the emailed copy --------------------------------------------------------

    def test_notices_name_the_order_and_its_vendor(self):
        order = self.env["purchase.order"].create({"partner_id": self.vendor.id})
        reference = f"{order.name} – {VENDOR_NAME}"
        self.assertEqual(order._edi_reference(), reference)
        order._edi_confirm_and_notify()
        notice = self._notice(order)
        # in the text, and as the title of the inbox notification
        self.assertIn(reference, notice.body)
        self.assertIn("confirmed automatically by Odoo", notice.body)
        self.assertEqual(notice.record_name, reference)
        # a caller can still name it otherwise
        other = order._edi_post_notice("x", outstanding=False, record_name="Other")
        self.assertEqual(other.record_name, "Other")

    def test_emailed_links_to_records_are_absolute(self):
        document = self._receive_email(17)
        order = document.res_reference
        notice = order._edi_post_notice(
            Markup("<p>See %s</p>") % order._get_html_link(), outstanding=False
        )
        mail = self._mails(notice)
        self.assertEqual(len(mail), 1)
        body = mail._prepare_outgoing_body()
        base_url = order.get_base_url()
        self.assertIn(f'href="{base_url}/odoo/purchase.order/{order.id}"', body)
        self.assertNotIn('href="#"', body)
        # the note in the chatter is untouched
        self.assertIn('href="#"', notice.body)

    # -- the shop's answer ----------------------------------------------------

    def test_the_shops_answer_is_an_internal_note_the_vendor_does_not_get(self):
        document = self._receive_with_followers(18)
        order = document.res_reference
        notice = self._notice(order)
        self.assertIn(self.vendor, order.message_partner_ids)
        self.env["mail.thread"].message_process(
            None,
            RAW_REPLY.format(
                n=18,
                notice_id=notice.message_id,
                inbound_id=document.source_message_id.message_id,
                subject=SUBJECT,
                shop_email=SHOP_EMAIL,
                reply_to=notice.reply_to or ALIAS_EMAIL,
            ),
        )
        reply = self.env["mail.message"].search(
            [("message_id", "=", "<shop-reply-18@shop.example>")]
        )
        self.assertEqual((reply.model, reply.res_id), ("purchase.order", order.id))
        self.assertEqual(reply.subtype_id, self.env.ref("mail.mt_note"))
        self.assertFalse(self._all_mail_to(self.vendor))
        self.assertFalse(self._all_mail_to(VENDOR_EMAIL))
        self.assertFalse(self._all_mail_to(self.portal.partner_id))
        # a plain discussion message on the order still reaches the vendor
        order.message_post(body="Hello", subtype_xmlid="mail.mt_comment")
        self.assertTrue(self._all_mail_to(self.vendor))

    # -- an email in the thread of an earlier one -----------------------------

    def test_an_email_replying_to_an_earlier_one_threads_to_its_own_email(self):
        first = self._receive_email(19)
        second = self._receive_email(
            20,
            extra_headers=(
                GMAIL_FORWARD_HEADERS
                + f"In-Reply-To: {first.source_message_id.message_id}\n"
                + f"References: {first.source_message_id.message_id}\n"
            ),
        )
        self.assertNotEqual(first, second)
        self.assertNotEqual(first.res_reference, second.res_reference)
        # the routing headers reached the new document all the same
        self.assertEqual(second.reply_to, SHOP_EMAIL)
        notice = self._notice(second.res_reference)
        mails = self._mails(notice)
        self.assertEqual(mails.email_to, SHOP_EMAIL)
        self.assertEqual(
            self._rfc822(mails)["In-Reply-To"], second.source_message_id.message_id
        )
        self.assertGreater(notice.id, second.source_message_id.id)

    # -- the flag is the system's -------------------------------------------------

    def test_users_cannot_flag_messages_as_outstanding_notices(self):
        order = self.env["purchase.order"].create({"partner_id": self.vendor.id})
        message = order.message_post(
            body="Mine", partner_ids=[self.manager.partner_id.id]
        )
        # the manager is a recipient of the message and may write to it, but
        # not to the field that decides whose notifications get cleared
        message = message.with_user(self.manager)
        with self.assertRaises(AccessError):
            message.write({"edi_notice_outstanding": True})
        self.assertFalse(message.sudo().edi_notice_outstanding)

    # -- which orders were imported -------------------------------------------

    def test_imported_orders_can_be_told_apart_and_searched(self):
        document = self._receive_email(21)
        imported = document.res_reference
        by_hand = self.env["purchase.order"].create({"partner_id": self.vendor.id})
        self.assertEqual(
            (imported.llamaindex_imported, by_hand.llamaindex_imported), (True, False)
        )
        orders = self.env["purchase.order"].search(
            [("id", "in", (imported | by_hand).ids)]
        )
        self.assertEqual(
            orders.filtered_domain([("llamaindex_imported", "=", True)]), imported
        )
        self.assertEqual(
            self.env["purchase.order"].search(
                [("id", "in", orders.ids), ("llamaindex_imported", "=", True)]
            ),
            imported,
        )
        self.assertEqual(
            self.env["purchase.order"].search(
                [("id", "in", orders.ids), ("llamaindex_imported", "!=", True)]
            ),
            by_hand,
        )

    # -- lines found by the vendor's product code ---------------------------

    def _vendor_product(self, name, code, vendor):
        product = self.env["product.product"].create({"name": name})
        self.env["product.supplierinfo"].create(
            {
                "partner_id": vendor.id,
                "product_tmpl_id": product.product_tmpl_id.id,
                "product_code": code,
            }
        )
        return product

    def test_a_line_is_found_by_the_vendors_product_code(self):
        other_vendor = self.env["res.partner"].create({"name": "Other Vendor"})
        pads = self._vendor_product("Brake pads", "VND-7", self.vendor)
        self._vendor_product("Wiper", "VND-7", other_vendor)
        find = self.env["product.product"]._llamaindex_find

        # the document's vendor narrows the codes to its own
        self.assertEqual(find("vnd-7", {"partner_id": VENDOR_NAME.lower()}), pads)
        # an unknown vendor does not: two products share the code
        self.assertEqual(len(find("VND-7", {"partner_id": "Somebody"})), 2)
        self.assertFalse(find("VND-8", {"partner_id": VENDOR_NAME}))

    def test_an_order_whose_lines_match_by_product_code_is_confirmed(self):
        pads = self._vendor_product("Brake pads", "VND-9", self.vendor)
        document = self._receive_email(
            22, lines=[{"product_id": "VND-9", "product_qty": 4}]
        )
        self.assertEqual(document.state, "completed", document.resolution_notes)
        order = document.res_reference
        self.assertEqual(order.state, "purchase")
        self.assertEqual(
            order.order_line.mapped(lambda line: (line.product_id, line.product_qty)),
            [(pads, 4)],
        )
        self.assertIn("product.product lookup", document.resolution_notes)
        # A product the shop had already is not one the import created.
        self.assertFalse(pads.llamaindex_document_id)

    def _product_match(self, auto_create):
        self.env["llamaindex.entity.match"].create(
            {
                "model_id": self.env["ir.model"]._get_id("product.product"),
                "identifier_fields": "default_code, barcode",
                "auto_create": auto_create,
            }
        )

    def test_unknown_parts_are_created_with_their_part_numbers(self):
        # A dealer's parts invoice: parts the shop never bought before, and a note
        # line that is not a part.
        self._product_match(auto_create=True)
        document = self._receive_email(
            41,
            lines=[
                {
                    "product_id": "KIT,OIL COOLER",
                    "default_code": "4955831CUM",
                    "product_qty": 1,
                    "price_unit": 540.19,
                },
                {
                    "product_id": "SEAL,O RING",
                    "default_code": "3678925CUM",
                    "product_qty": 2,
                    "price_unit": 5.83,
                },
                {"product_id": "York deliver"},
            ],
        )

        order = document.res_reference
        self.assertEqual(document.state, "needs_review")
        self.assertEqual(order.state, "draft")
        self.assertEqual(
            order.order_line.mapped(
                lambda line: (
                    line.product_id.name,
                    line.product_id.default_code,
                    line.product_qty,
                    line.price_unit,
                )
            ),
            [
                ("KIT,OIL COOLER", "4955831CUM", 1, 540.19),
                ("SEAL,O RING", "3678925CUM", 2, 5.83),
            ],
        )
        self.assertIn("Line 3 (York deliver) was dropped", document.resolution_notes)
        seal = order.order_line[1].product_id
        self.assertRecordValues(
            seal.seller_ids,
            [{"partner_id": self.vendor.id, "product_code": "3678925CUM"}],
        )
        self.assertEqual(
            order.order_line.product_id.product_tmpl_id.llamaindex_document_id,
            document,
        )
        # the next document from the vendor names the part by its number
        self.assertEqual(
            self.env["product.product"]._llamaindex_find(
                "3678925cum", {"partner_id": VENDOR_NAME}
            ),
            seal,
        )

    def test_a_part_named_on_two_lines_keeps_its_part_number(self):
        # The name is printed on two lines, and the new product gets an Internal
        # Reference of its own (as from a sequence): the vendor's number is kept as
        # the vendor's product code.
        self._product_match(auto_create=True)
        self.env["llamaindex.entity.match"].search(
            [("model", "=", "product.product")]
        ).default_values = '{"default_code": "SEQ-00000004"}'
        document = self._receive_email(
            43,
            lines=[
                {
                    "product_id": "MOTORS ()\n2019 Nissan Rogue",
                    "default_code": "6552854",
                    "product_qty": 1,
                    "price_unit": 180.56,
                }
            ],
        )

        product = document.res_reference.order_line.product_id
        self.assertEqual(product.default_code, "SEQ-00000004")
        self.assertRecordValues(
            product.seller_ids,
            [{"partner_id": self.vendor.id, "product_code": "6552854"}],
        )
        self.assertEqual(product.product_tmpl_id.llamaindex_document_id, document)

    def test_a_part_with_no_product_is_named_in_the_review_note(self):
        self._product_match(auto_create=False)
        document = self._receive_email(
            42,
            lines=[
                {
                    "product_id": "KIT,OIL COOLER",
                    "default_code": "4955831CUM",
                    "product_qty": 1,
                    "price_unit": 540.19,
                }
            ],
            expect_record=False,
        )

        self.assertEqual(document.state, "needs_review")
        self.assertFalse(document.res_reference)
        self.assertIn(
            "No product for Line 1 (KIT,OIL COOLER)",
            document.resolution_notes,
        )
        self.assertNotIn("No value for name", document.resolution_notes)

    # -- the settings of edi_purchase_order_import ------------------------------

    def test_install_keeps_the_settings_of_the_module_it_replaces(self):
        params = self.env["ir.config_parameter"].sudo()
        params.set_param("edi_purchase_order_import.notify_group_id", "42")
        params.set_param("edi_purchase_order_import.reply_allowed", "@old.example")
        post_init_hook(self.env)
        self.assertEqual(params.get_param(NOTIFY_GROUP_PARAM), "42")
        self.assertEqual(params.get_param(REPLY_ALLOWED_PARAM), "@old.example")
