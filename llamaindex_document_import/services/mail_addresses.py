# Copyright 2026 Avunu LLC (avu.nu)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""Who a forwarded email came from, and who a reply to it should go to.

The shop's mailbox forwards vendor mail to the import address. A forwarding rule (such
as Gmail's) keeps the vendor in From and names the shop's mailbox in X-Forwarded-For. A
person who forwards by hand becomes the From, and the vendor appears only in the quoted
header block of the body.

Ported from import_from_email (edi.exchange.record._inbound_reply_addresses) and
edi_import_router (_router_original_sender), which this module replaces.
"""

import re

from odoo.tools import email_normalize, email_split

# The headers message_parse() drops (it merges From, To, Cc and Delivered-To into
# msg_dict's "to" and "recipients") but which tell who an email was really addressed to
# when a mailbox forwarded it.
ROUTING_HEADERS = ("To", "Delivered-To", "X-Forwarded-For", "X-Forwarded-To")

# Whoever can write to the import address controls the headers the reply addresses are
# read from, so never answer more than a handful of them.
MAX_REPLY_ADDRESSES = 5

# Mailbox providers anybody has an address at: a recipient on the sender's domain is a
# colleague of the sender only when the domain is not one of these.
_PUBLIC_MAIL_DOMAINS = frozenset(
    {
        "gmail.com",
        "googlemail.com",
        "outlook.com",
        "hotmail.com",
        "live.com",
        "msn.com",
        "yahoo.com",
        "ymail.com",
        "aol.com",
        "icloud.com",
        "me.com",
        "proton.me",
        "protonmail.com",
        "gmx.com",
        "mail.com",
        "zoho.com",
    }
)

# Senders nobody reads: never worth replying to.
_NO_REPLY = re.compile(
    r"^(?:no[-_.]*reply|do[-_.]*not[-_.]*reply|mailer[-_.]daemon|postmaster|bounces?)"
    r"(?:[-_.+=].*)?$",
    re.IGNORECASE,
)

# The From line of the header block a mail client quotes when forwarding by hand.
_FORWARDED_FROM_RE = re.compile(
    r"(?:forwarded message|original message)\W*?\n(?:.*\n){0,3}?\s*from:\s*(.+)",
    re.IGNORECASE,
)
_FROM_LINE_RE = re.compile(r"^\s*from:\s*(.*@.*)$", re.IGNORECASE | re.MULTILINE)
# A subject a mail client gives a forward. A bare From line in the body is read as the
# forwarded sender only then: in a reply, it names whoever wrote the quoted email.
_FORWARD_SUBJECT_RE = re.compile(r"^\s*fwd?\s*:", re.IGNORECASE)
# Only the top of the body is read: the quoted header block comes first.
_TEXT_LIMIT = 4000


def routing_headers(message):
    """The addresses of each routing header of a parsed email.message, keyed by the
    header's lower-cased name with "_" for "-" (to, delivered_to, x_forwarded_for,
    x_forwarded_to).
    """
    return {
        header.lower().replace("-", "_"): [
            address
            for value in message.get_all(header, [])
            for address in email_split(str(value))
        ]
        for header in ROUTING_HEADERS
    }


def original_sender(text, subject=None):
    """The normalized address of the sender a forwarded email quotes, or None.

    text is the email body as plain text. The From line of a "Forwarded message" or
    "Original message" block is read; a bare From line only when the subject is a
    forward's. None when nothing names an address, as when the mail client dropped it.
    """
    head = (text or "")[:_TEXT_LIMIT]
    match = _FORWARDED_FROM_RE.search(head)
    if not match and _FORWARD_SUBJECT_RE.match(subject or ""):
        match = _FROM_LINE_RE.search(head)
    if not match:
        return None
    return next(
        (
            address
            for address in map(email_normalize, email_split(match.group(1)))
            if address
        ),
        None,
    )


def instance_addresses(env):
    """Normalized addresses that belong to this Odoo instance.

    These are the bounce, catchall and default-from addresses of every alias domain,
    every mail alias, and the legacy mail.* system parameters. An alias with local-part
    detection matches that local part on any domain, so it is kept as a bare
    "localpart@". Read as sudo: the gateway's user may not read aliases, and only
    addresses are returned.
    """
    addresses = set()
    for domain in env["mail.alias.domain"].sudo().search([]):
        addresses.update(
            email_normalize(address)
            for address in (
                domain.bounce_email,
                domain.catchall_email,
                domain.default_from_email,
            )
            if address
        )
    for alias in env["mail.alias"].sudo().search([]):
        if alias.alias_full_name:
            addresses.add(email_normalize(alias.alias_full_name))
        if alias.alias_incoming_local and alias.alias_name:
            addresses.add(f"{alias.alias_name.lower()}@")
    params = env["ir.config_parameter"].sudo()
    catchall_domain = params.get_param("mail.catchall.domain")
    if catchall_domain:
        for key in ("mail.catchall.alias", "mail.bounce.alias", "mail.default.from"):
            alias_name = params.get_param(key)
            if alias_name:
                addresses.add(f"{alias_name}@{catchall_domain}".lower())
    addresses.discard(False)
    return addresses


def reply_addresses(env, email_from, headers):
    """The addresses a reply to the inbound email should go to: the shop's mailbox that
    received it, never the vendor.

    - X-Forwarded-For (added by Gmail's forwarding rules) names the mailbox that
      forwarded the email: when it names someone, that is the answer. Otherwise the
      addresses the email was addressed to (To) are used, leaving out colleagues of the
      sender (same domain, unless it is a public mailbox provider). Cc is ignored.
    - Addresses of this instance, the sender, no-reply addresses and the Odoo side's
      delivery targets are left out. Only the top-most Delivered-To is a delivery target
      (the last hop, added by the Odoo side's mail server), as is X-Forwarded-To. The
      Delivered-To headers below it were added by the shop's mail server and name the
      shop's mailbox. X-Original-To is not trusted either way.
    - When nothing is left, the email was forwarded by hand to the import address: the
      forwarder (From) is the answer, unless it is an instance or no-reply address.
    - At most MAX_REPLY_ADDRESSES are kept.

    headers is routing_headers() of the email. A list of normalized addresses is
    returned, possibly empty.
    """

    def normalized(*names):
        found = (email_normalize(a) for n in names for a in headers.get(n, ()))
        return [a for a in dict.fromkeys(found) if a]

    sender = email_normalize(email_from or "")
    sender_domain = sender.partition("@")[2] if sender else ""
    instance = instance_addresses(env)
    delivery_targets = set(
        normalized("delivered_to")[:1] + normalized("x_forwarded_to")
    )

    def usable(address):
        if address in instance or address in delivery_targets:
            return False
        if f"{address.partition('@')[0]}@" in instance:
            return False
        return not _NO_REPLY.match(address.partition("@")[0])

    def colleague_of_sender(address):
        domain = address.partition("@")[2]
        return domain == sender_domain and domain not in _PUBLIC_MAIL_DOMAINS

    addresses = [a for a in normalized("x_forwarded_for") if a != sender and usable(a)]
    if not addresses:
        addresses = [
            a
            for a in normalized("to")
            if a != sender and usable(a) and not colleague_of_sender(a)
        ]
    if not addresses and sender and usable(sender):
        addresses = [sender]
    return addresses[:MAX_REPLY_ADDRESSES]
