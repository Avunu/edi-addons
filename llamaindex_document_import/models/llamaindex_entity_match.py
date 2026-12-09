# Copyright 2026 Avunu LLC (avu.nu) License AGPL-3.0 or later
# (https://www.gnu.org/licenses/agpl.html). Ported from the Frappe app
# Avunu/llamaindex_document_import: llama_entity_match.py (the Llama Entity Match child
# table).
import json
from types import SimpleNamespace

from llamaindex_edi.matching import TEXT_TITLE_FIELDTYPES
from llamaindex_edi.meta import TABLE_FIELDTYPES
from llamaindex_edi.values import ConfigError, parse_fieldnames

from odoo import api, fields, models
from odoo.exceptions import ValidationError

from ..services.entity_resolver import parse_domain
from ..services.meta import ID_FIELD, get_meta


class LlamaindexEntityMatch(models.Model):
    """How the entity resolver matches records of one model, for every many2one that
    points to it.
    """

    _name = "llamaindex.entity.match"
    _description = "Document Import Entity Match"
    _order = "model"
    _rec_name = "model_id"

    model_id = fields.Many2one(
        "ir.model",
        required=True,
        ondelete="cascade",
        domain=[("transient", "=", False)],
    )
    model = fields.Char(related="model_id.model", store=True, string="Model Name")
    domain = fields.Char(
        default="[]",
        help="The records this model's matches may pick, as a domain. On res.partner, "
        "[('parent_id', '=', False)] keeps contacts out: Odoo copies a company's "
        "Tax ID onto its contacts.",
    )
    identifier_fields = fields.Char(
        help="Comma-separated fields compared exactly with the extracted value of the "
        "same name (or the key the field map names), such as vat or default_code. "
        "Each must be indexed.",
    )
    fuzzy = fields.Boolean(
        string="Fuzzy Match",
        help="Match the record whose name is closest to the extracted value. Numbers "
        "and single letters must agree exactly, so 'Widget 10mm' never matches "
        "'Widget 100mm'.",
    )
    match_sender_partner = fields.Boolean(
        help="Match the record of the company whose contact sent the email. For a "
        "model other than res.partner, its partner_id is compared.",
    )
    auto_create = fields.Boolean(
        help="Create a record when nothing matches, from the default values and the "
        "extracted values of its required fields.",
    )
    field_map = fields.Text(
        help="A JSON object from extracted key to field of this model, such as "
        '{"vendor_tax_id": "vat"}, for an identifier or a required field whose '
        "extracted key has another name.",
    )
    default_values = fields.Text(
        help="A JSON object of values for a record created by auto-create.",
    )

    _model_unique = models.Constraint(
        "unique(model_id)",
        "Keep one entity match for each model.",
    )

    @api.constrains(
        "model_id",
        "domain",
        "identifier_fields",
        "fuzzy",
        "field_map",
        "default_values",
    )
    def _check_entity_match(self):
        for match in self:
            match._validate_entity_match()

    def _validate_entity_match(self):
        """Check the identifier fields, the fuzzy title and the JSON maps against the
        model.
        """
        meta = get_meta(self.env, self.model)
        if meta.issingle:
            raise ValidationError(
                self.env._(
                    "%s keeps no records, so nothing can be matched against it.",
                    self.model,
                )
            )
        self._validate_domain()
        self._validate_identifier_fields(meta)
        if self.fuzzy:
            self._validate_fuzzy_title(meta)
        self._validate_field_map(meta)
        self._validate_default_values(meta)

    def _validate_domain(self):
        try:
            domain = parse_domain(self.domain)
            self.env[self.model].search_count(domain, limit=1)
        except (ConfigError, ValueError, KeyError) as exc:
            raise ValidationError(
                self.env._(
                    "The domain of %(model)s is not valid: %(error)s",
                    model=self.model,
                    error=exc,
                )
            ) from exc

    def _validate_identifier_fields(self, meta):
        # Identifiers are compared exactly. Without an index, each lookup would scan the
        # whole table.
        for fieldname in parse_fieldnames(self.identifier_fields):
            docfield = meta.get_field(fieldname)
            if not docfield:
                raise ValidationError(
                    self.env._(
                        "Identifier field %(field)s does not exist on %(model)s.",
                        field=fieldname,
                        model=self.model,
                    )
                )
            if not (docfield.search_index or docfield.unique):
                raise ValidationError(
                    self.env._(
                        "Identifier field %(field)s on %(model)s is not indexed, so "
                        "each match would scan the whole table.",
                        field=fieldname,
                        model=self.model,
                    )
                )

    def _validate_fuzzy_title(self, meta):
        title_field = meta.get_title_field()
        if title_field == ID_FIELD:
            raise ValidationError(
                self.env._(
                    "Fuzzy matching needs a stored name field on %s. Turn Fuzzy Match "
                    "off.",
                    self.model,
                )
            )
        title = meta.get_field(title_field)
        if title.fieldtype in TEXT_TITLE_FIELDTYPES:
            raise ValidationError(
                self.env._(
                    "Fuzzy matching is not allowed on %(model)s, because its name "
                    "field %(field)s holds long text.",
                    model=self.model,
                    field=title.fieldname,
                )
            )

    def _validate_field_map(self, meta):
        # field_map maps each extracted key (the object key) to the field it fills (the
        # value). Extracted keys come from LlamaCloud, so only the field names can be
        # checked against the model.
        filled = set()
        for extracted_key, fieldname in _parse_json_object(
            self.env, self.field_map, "Field Map"
        ).items():
            if not extracted_key.strip():
                raise ValidationError(
                    self.env._(
                        "Field Map has a blank key. Each key must be the name of an "
                        "extracted field."
                    )
                )
            # The extracted key is matched exactly, so a key with spaces around it would
            # never match anything.
            if extracted_key != extracted_key.strip():
                raise ValidationError(
                    self.env._(
                        "Field Map key %r has spaces around it. Remove them.",
                        extracted_key,
                    )
                )
            if not isinstance(fieldname, str) or not meta.get_field(fieldname):
                raise ValidationError(
                    self.env._(
                        "Field Map value %(field)s is not a field of %(model)s.",
                        field=fieldname,
                        model=self.model,
                    )
                )
            # Two extracted keys that fill one field would make the later one silently
            # win.
            if fieldname in filled:
                raise ValidationError(
                    self.env._(
                        "Field Map fills %s from more than one key. Keep one key for "
                        "each field.",
                        fieldname,
                    )
                )
            filled.add(fieldname)

    def _validate_default_values(self, meta):
        for fieldname in _parse_json_object(
            self.env, self.default_values, "Default Values"
        ):
            docfield = meta.get_field(fieldname)
            if not docfield or docfield.fieldtype in TABLE_FIELDTYPES:
                raise ValidationError(
                    self.env._(
                        "Default Values key %(field)s is not a field of %(model)s.",
                        field=fieldname,
                        model=self.model,
                    )
                )

    def _pipeline_values(self):
        """This match as the resolver reads it, with the Frappe attribute names."""
        self.ensure_one()
        return SimpleNamespace(
            link_doctype=self.model,
            domain=self.domain or None,
            identifier_fields=self.identifier_fields or None,
            fuzzy=self.fuzzy,
            auto_create=self.auto_create,
            match_sender_contact=self.match_sender_partner,
            field_map=self.field_map or None,
            default_values=self.default_values or None,
        )


def _parse_json_object(env, raw, label):
    """Return raw as a JSON object. A blank value is an empty object. Anything else that
    is not an object is refused.
    """
    if not (raw or "").strip():
        return {}
    try:
        value = json.loads(raw)
    except ValueError:
        value = None
    if not isinstance(value, dict):
        raise ValidationError(env._("%s must be a JSON object, for example {}.", label))
    return value
