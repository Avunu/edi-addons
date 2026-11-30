# Copyright 2026 Avunu LLC (avu.nu)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
from odoo import api, models

from ..services.mail_addresses import routing_headers

# The context key the routing headers of an inbound email travel under, from the mail
# gateway to llamaindex.document.message_new().
HEADERS_KEY = "llamaindex_inbound_headers"


class MailThread(models.AbstractModel):
    """Hand the routing headers of an inbound email to the imported document.

    message_parse() keeps only what it merges into msg_dict's "to", and msg_dict cannot
    carry other keys: the gateway passes it on to message_post(), which rejects them.
    The parsed email.message is still at hand here, where the gateway creates the
    document, so the headers travel in the context, and only for an email routed to
    llamaindex.document.
    """

    _inherit = "mail.thread"

    @api.model
    def _message_route_process(self, message, message_dict, routes):
        if any(route[0] == "llamaindex.document" for route in routes or ()):
            headers = routing_headers(message)
            return super(
                MailThread, self.with_context(**{HEADERS_KEY: headers})
            )._message_route_process(message, message_dict, routes)
        return super()._message_route_process(message, message_dict, routes)
