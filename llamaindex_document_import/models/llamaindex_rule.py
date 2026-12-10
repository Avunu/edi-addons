# Copyright 2026 Avunu LLC (avu.nu) License AGPL-3.0 or later
# (https://www.gnu.org/licenses/agpl.html). Ported from the Frappe app
# Avunu/llamaindex_document_import: llama_doctype_rule.py (the Llama DocType Rule child
# table).
import inspect
from types import SimpleNamespace

from llamaindex_edi.meta import TABLE_FIELDTYPES
from llamaindex_edi.values import (
    KEY_FIELDTYPES,
    RECONCILIATION_FIELDTYPES,
    parse_duplicate_key_fields,
)

from odoo import api, fields, models
from odoo.exceptions import ValidationError

from ..services import schema_builder
from ..services.document_creator import parse_default_values
from ..services.meta import get_meta

EXTRACT_TIERS = [
    ("cost_effective", "Cost effective"),
    ("agentic", "Agentic"),
    ("agentic_plus", "Agentic plus"),
]


class LlamaindexRule(models.Model):
    """One kind of document the import address takes, and the model it becomes.

    LlamaCloud classifies each document against every active rule's description, and the
    rule it picks names the target model and how the record is built. One model can have
    several rules, such as vendor bills and vendor credit notes on account.move, told
    apart by their default values.
    """

    _name = "llamaindex.rule"
    _description = "Document Import Rule"
    _order = "sequence, id"

    name = fields.Char(required=True, translate=True)
    code = fields.Char(
        required=True,
        help="The name LlamaCloud classifies documents into. Unique, and kept stable: "
        "a document stores the rule it was classified into by this code.",
    )
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    model_id = fields.Many2one(
        "ir.model",
        string="Target Model",
        required=True,
        ondelete="cascade",
        domain=[("transient", "=", False)],
    )
    model = fields.Char(related="model_id.model", store=True, string="Model Name")
    classification_description = fields.Text(
        required=True,
        help="What this kind of document looks like, in plain words. LlamaCloud "
        "compares each document with the descriptions of all rules.",
    )
    included_fields = fields.Text(
        help="Field names to extract, separated by commas or new lines. A one2many is "
        "extracted only when it is listed; list its line fields to restrict its "
        "columns. Empty: every required field without a default.",
    )
    duplicate_key_fields = fields.Char(
        help="Comma-separated header fields. A record with the same values already in "
        "this model makes the document a duplicate, which is left for review.",
    )
    reconciliation_field = fields.Char(
        help="A computed total of the target, such as amount_total. The total printed "
        "on the document is extracted and must match it, or the draft is left for "
        "review.",
    )
    default_values = fields.Text(
        help="A JSON object of values for fields the document leaves empty, such as "
        '{"move_type": "in_invoice"}. Use one2many.field for a line field.',
    )
    confirm_method = fields.Char(
        help="A method of the target model to run on a clean draft, such as "
        "button_confirm. A draft with anything to review stays a draft.",
    )
    extract_tier = fields.Selection(
        EXTRACT_TIERS,
        required=True,
        default="agentic",
        help="LlamaCloud's extraction tier. Higher tiers read harder documents and "
        "cost more credits per page.",
    )

    _code_unique = models.Constraint(
        "unique(code)",
        "Each document import rule needs its own code.",
    )

    @api.constrains(
        "model_id",
        "included_fields",
        "duplicate_key_fields",
        "reconciliation_field",
        "default_values",
        "confirm_method",
    )
    def _check_target_and_keys(self):
        for rule in self:
            rule._validate_target_and_keys()

    def _validate_target_and_keys(self):
        """Check the target, the keys, the reconciliation field, the default values and
        the confirm method.

        Records are created as the import user, so the target must be a model whose
        records start as a draft: one with a draft state. Masters such as res.partner,
        which have none, are refused.
        """
        # Parsed before the target is checked, so invalid default values are refused for
        # any target.
        default_values = parse_default_values(self.env, self.default_values)
        meta = get_meta(self.env, self.model)
        if meta.issingle or not meta.is_submittable:
            raise ValidationError(
                self.env._(
                    "%s has no draft state, so it cannot be the target of a document "
                    "import rule.",
                    self.model,
                )
            )
        self._validate_duplicate_key_fields(meta)
        self._validate_included_fields()
        self._validate_reconciliation_field(meta)
        self._validate_default_values(meta, default_values)
        self._validate_confirm_method()

    def _validate_duplicate_key_fields(self, meta):
        # Key fields are header fields only. get_field returns None for line fields and
        # unknown names.
        for fieldname in parse_duplicate_key_fields(self.duplicate_key_fields):
            docfield = meta.get_field(fieldname)
            if not docfield:
                raise ValidationError(
                    self.env._(
                        "Duplicate key field %(field)s does not exist on %(model)s.",
                        field=fieldname,
                        model=self.model,
                    )
                )
            if docfield.fieldtype not in KEY_FIELDTYPES:
                raise ValidationError(
                    self.env._(
                        "Duplicate key field %(field)s on %(model)s cannot be "
                        "compared. Choose a text, selection, number, date or many2one "
                        "field.",
                        field=fieldname,
                        model=self.model,
                    )
                )
            if docfield.read_only:
                # Read-only values are never copied from extracted data, so this key
                # would always be blank.
                raise ValidationError(
                    self.env._(
                        "Duplicate key field %(field)s on %(model)s is read-only, so "
                        "it is never filled from the document.",
                        field=fieldname,
                        model=self.model,
                    )
                )

    def _validate_included_fields(self):
        # The extraction schema raises SchemaError for a name that is not on the target.
        # Checking it here stops every job for this rule from failing later on the same
        # name.
        try:
            schema_builder.build_json_schema_for_doctype(
                self.env,
                self.model,
                schema_builder.parse_included_fields(self.included_fields),
            )
        except schema_builder.SchemaError as exc:
            raise ValidationError(str(exc)) from exc

    def _validate_reconciliation_field(self, meta):
        if not self.reconciliation_field:
            return
        docfield = meta.get_field(self.reconciliation_field)
        if not docfield:
            raise ValidationError(
                self.env._(
                    "Reconciliation field %(field)s does not exist on %(model)s.",
                    field=self.reconciliation_field,
                    model=self.model,
                )
            )
        if docfield.fieldtype not in RECONCILIATION_FIELDTYPES:
            raise ValidationError(
                self.env._(
                    "Reconciliation field %(field)s on %(model)s is not a number.",
                    field=self.reconciliation_field,
                    model=self.model,
                )
            )
        if not docfield.read_only:
            # A writable field is copied from the extraction, so the check would compare
            # the value with itself.
            raise ValidationError(
                self.env._(
                    "Reconciliation field %(field)s on %(model)s must be a computed "
                    "total such as amount_total: a field the document can fill would "
                    "be compared with itself.",
                    field=self.reconciliation_field,
                    model=self.model,
                )
            )

    def _validate_default_values(self, meta, default_values):
        for key in default_values:
            if not _is_default_key(self.env, meta, key):
                raise ValidationError(
                    self.env._(
                        "Default value key %(key)s is not a field of %(model)s. Use a "
                        "field name, or one2many.field for a line field.",
                        key=key,
                        model=self.model,
                    )
                )

    def _validate_confirm_method(self):
        method = (self.confirm_method or "").strip()
        if not method:
            return
        function = getattr(self.env[self.model], method, None)
        if (
            method.startswith("_")
            or not callable(function)
            or not _takes_no_arguments(function)
        ):
            raise ValidationError(
                self.env._(
                    "Confirm method %(method)s is not a public method of %(model)s "
                    "that runs without arguments, such as button_confirm.",
                    method=method,
                    model=self.model,
                )
            )

    def _pipeline_values(self):
        """This rule as the pipeline reads it, with the Frappe app's attribute names."""
        self.ensure_one()
        return SimpleNamespace(
            id=self.id,
            code=self.code,
            target_doctype=self.model,
            classification_description=self.classification_description,
            included_fields=self.included_fields or None,
            duplicate_key_fields=self.duplicate_key_fields or None,
            reconciliation_field=self.reconciliation_field or None,
            default_values=self.default_values or None,
            confirm_method=(self.confirm_method or "").strip() or None,
            extract_tier=self.extract_tier,
        )


def _is_default_key(env, meta, key):
    """Return True when key is a header fieldname, or one2many.field of a line, and is
    not a one2many.
    """
    table_fieldname, dot, child_fieldname = key.partition(".")
    if not dot:
        docfield = meta.get_field(key)
        return docfield is not None and docfield.fieldtype not in TABLE_FIELDTYPES
    table = meta.get_field(table_fieldname)
    if table is None or table.fieldtype not in TABLE_FIELDTYPES:
        return False
    child_docfield = get_meta(env, table.options).get_field(child_fieldname)
    return (
        child_docfield is not None and child_docfield.fieldtype not in TABLE_FIELDTYPES
    )


def _takes_no_arguments(function):
    try:
        signature = inspect.signature(function)
    except (TypeError, ValueError):
        return False
    return all(
        parameter.default is not inspect.Parameter.empty
        or parameter.kind
        in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)
        for parameter in signature.parameters.values()
    )
