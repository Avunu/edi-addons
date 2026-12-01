# EDI Purchase Order Import

Confirms a purchase order as soon as an inbound EDI or email document of
`import_from_email` creates it, and tells a chosen group that it arrived.

The notices are `purchase_llamaindex_import`'s (`purchase.order._edi_post_notice()`, the
notify group, the allowed reply addresses, outstanding notices): see its README. This
module only adds what is specific to an `edi.exchange.record`, and goes away with
`import_from_email` once `llamaindex_document_import` takes the vendor mail.

## What it adds

- **`edi.input.process.template.process()`** is extended: when the record an exchange
  creates is a `purchase.order`, it calls `_edi_confirm_and_notify()` on it. Any other
  kind of record is left as the generic processor made it.
- **Where the inbound email is.** For an order an exchange record created,
  `_edi_originating_email()` and `_edi_inbound_reply_to()` read the exchange record
  (`inbound_message_id`, `inbound_subject` and `inbound_reply_to`, stored by
  `import_from_email`). Any other order is left to `purchase_llamaindex_import`.
- **Notices held back.** With `quick_exec` the order is processed inside
  `message_new()`, before the gateway has posted the inbound email on the exchange
  record, so a notice posted right away would have the lower message id and the shop's
  reply would be routed to the exchange record, which rejects it. When an email must go
  out, reply addresses are known and the inbound email is not posted yet, the whole
  notice is held back (`edi.exchange.record.edi_pending_notices`, a JSON queue) and
  posted by `_message_post_after_hook` as soon as the inbound email is there, wherever
  the gateway files it. `_edi_post_notice()` then returns an empty recordset. A notice
  whose arguments cannot be stored as JSON is posted at once.
- **`mail.message.subtype` `edi_purchase_order_import.mt_edi_notice`**, the subtype of
  the notices posted before `purchase_llamaindex_import` took them over. The shop's
  answer to one of them is still turned into an internal note.

The settings moved to `purchase_llamaindex_import`, which copies the values of
`edi_purchase_order_import.notify_group_id` and
`edi_purchase_order_import.reply_allowed` when it is installed.

## Tests

`tests/test_reply_to_inbound_email.py` feeds raw emails (Gmail forwarding rule headers
included) through the mail gateway and a real `mail.alias` onto an `edi.exchange.record`
(with `quick_exec`), so the notices of an order an exchange created are checked end to
end: the single email to the shop mailbox, its threading, the deferral until the inbound
email is posted, an email colliding with an earlier exchange, and the answer to a notice
of the older subtype. Tagged `post_install`; run with
`--test-tags /edi_purchase_order_import`.
