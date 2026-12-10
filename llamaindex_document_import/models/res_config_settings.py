# Copyright 2026 Avunu LLC (avu.nu) License AGPL-3.0 or later
# (https://www.gnu.org/licenses/agpl.html). Ported from the Frappe app
# Avunu/llamaindex_document_import: llamaindex_settings.py (the LlamaIndex Settings
# single).
import re

from odoo import api, fields, models
from odoo.exceptions import ValidationError

PARAM = "llamaindex_document_import."
ALIAS_XMLID = "llamaindex_document_import.mail_alias_document_import"


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    llamaindex_enabled = fields.Boolean(
        string="Import Documents", config_parameter=PARAM + "enabled"
    )
    llamaindex_api_key = fields.Char(
        string="LlamaCloud API Key",
        config_parameter=PARAM + "api_key",
        groups="base.group_system",
    )
    llamaindex_import_user_id = fields.Many2one(
        "res.users",
        string="Import User",
        config_parameter=PARAM + "import_user_id",
        domain=[("share", "=", False)],
        help="Records are matched and created as this user, so its access rights and "
        "companies apply.",
    )
    llamaindex_allowed_extensions = fields.Char(
        string="Allowed Extensions", config_parameter=PARAM + "allowed_extensions"
    )
    llamaindex_min_classification_confidence = fields.Float(
        string="Minimum Classification Confidence",
        config_parameter=PARAM + "min_classification_confidence",
    )
    llamaindex_fuzzy_match_threshold = fields.Integer(
        string="Fuzzy Match Threshold", config_parameter=PARAM + "fuzzy_match_threshold"
    )
    llamaindex_alias_prefix = fields.Char(string="Import Address")
    llamaindex_alias_domain_id = fields.Many2one(
        "mail.alias.domain", string="Import Address Domain", readonly=True
    )

    @api.model
    def get_values(self):
        res = super().get_values()
        alias = self.env.ref(ALIAS_XMLID, raise_if_not_found=False)
        res.update(
            llamaindex_alias_prefix=alias.alias_name if alias else False,
            llamaindex_alias_domain_id=alias.alias_domain_id.id if alias else False,
        )
        return res

    def set_values(self):
        self._validate_llamaindex()
        res = super().set_values()
        alias = self.env.ref(ALIAS_XMLID, raise_if_not_found=False)
        if alias and alias.alias_name != self.llamaindex_alias_prefix:
            alias.sudo().alias_name = self.llamaindex_alias_prefix
        return res

    def _validate_llamaindex(self):
        if not 0 <= self.llamaindex_fuzzy_match_threshold <= 100:
            raise ValidationError(
                self.env._("Fuzzy Match Threshold must be between 0 and 100.")
            )
        if not 0 <= self.llamaindex_min_classification_confidence <= 1:
            raise ValidationError(
                self.env._("Minimum Classification Confidence must be between 0 and 1.")
            )
        self.llamaindex_allowed_extensions = _normalize_extensions(
            self.env, self.llamaindex_allowed_extensions
        )
        if not self.llamaindex_enabled:
            return
        # The key is read only to test that it is present. Its value never goes into a
        # message or a log.
        if not self.llamaindex_api_key:
            raise ValidationError(
                self.env._(
                    "Enter the LlamaCloud API Key before turning on document import."
                )
            )
        if not self.llamaindex_import_user_id:
            raise ValidationError(
                self.env._("Choose the Import User before turning on document import.")
            )
        if not self.env["llamaindex.rule"].search_count([], limit=1):
            raise ValidationError(
                self.env._("Add at least one rule before turning on document import.")
            )


def _normalize_extensions(env, raw):
    """Return the allowed extensions as lowercase, comma-separated values with no dots
    or spaces.

    A leading dot is removed, so ".PDF" becomes "pdf". Any other dot or space inside an
    extension is refused, and so is a list with no extensions.
    """
    extensions = []
    for part in (raw or "").split(","):
        extension = part.strip().lstrip(".").strip().lower()
        if not extension:
            continue
        if re.search(r"[.\s]", extension):
            raise ValidationError(
                env._(
                    "Allowed Extensions must be file extensions separated by commas, "
                    "for example pdf,png."
                )
            )
        if extension not in extensions:
            extensions.append(extension)
    if not extensions:
        raise ValidationError(
            env._("Allowed Extensions must list at least one file extension.")
        )
    return ",".join(extensions)
