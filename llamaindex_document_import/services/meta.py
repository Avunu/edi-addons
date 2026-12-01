# Copyright 2026 Avunu LLC (avu.nu)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""Odoo fields described the way the Frappe services read a DocType's fields.

get_meta(env, model) returns a Meta whose fields carry Frappe's attribute names
(fieldname, fieldtype, label, options, reqd, read_only) and Frappe's fieldtype names.
The schema builder, the resolver and the creator can then keep the Frappe app's rules,
and the parity check can compare their code with the Frappe code.
"""

from dataclasses import dataclass
from typing import Any

# Odoo field type to the Frappe fieldtype with the same meaning. A type not listed here
# keeps its Odoo name, so no Frappe rule selects it: many2many, properties and json are
# never extracted or written.
FIELDTYPES = {
    "char": "Data",
    "text": "Small Text",
    "html": "Text Editor",
    "integer": "Int",
    "float": "Float",
    "monetary": "Currency",
    "date": "Date",
    "datetime": "Datetime",
    "boolean": "Check",
    "selection": "Select",
    "many2one": "Link",
    "one2many": "Table",
    "binary": "Attach",
    "reference": "Dynamic Link",
    "many2one_reference": "Dynamic Link",
}

# The record's id. Frappe's primary key is "name", and it is the title when a DocType
# has no title field. In Odoo "name" is an ordinary field, often the title, so the id
# stands for "no title" here.
ID_FIELD = "id"

# Fields Odoo writes itself. They are read-only anyway, and are left out so they never
# show in a message.
_LOG_FIELDS = frozenset(
    {"id", "display_name", "create_uid", "create_date", "write_uid", "write_date"}
)

_FILTER_OPERATORS = frozenset(
    {"=", "!=", "<", "<=", ">", ">=", "in", "not in", "=ilike"}
)


@dataclass(frozen=True)
class DocField:
    fieldname: str
    fieldtype: str
    label: str
    options: str | None
    reqd: bool
    read_only: bool
    search_index: bool
    unique: bool = False


class Meta:
    """The fields of one Odoo model, in Frappe's shape."""

    def __init__(self, env: Any, model_name: str):
        model = env[model_name]
        self.name = model_name
        self.fields = [
            _docfield(env, field, parent_link=_is_parent_link(env, field))
            for name, field in model._fields.items()
            if name not in _LOG_FIELDS
        ]
        self._by_name = {df.fieldname: df for df in self.fields}
        self._rec_name = model._rec_name
        state = model._fields.get("state")
        states = (
            _selection_values(env, state)
            if state is not None and state.type == "selection"
            else []
        )
        # Odoo has no docstatus. A model with a draft state is the closest thing to a
        # submittable DocType: what is created there is a draft that a person confirms.
        self.is_submittable = "draft" in states
        self.has_cancel_state = "cancel" in states
        self.istable = False
        self.issingle = bool(model._transient or model._abstract)

    def get_field(self, fieldname: str | None) -> DocField | None:
        return self._by_name.get(fieldname or "")

    def has_field(self, fieldname: str) -> bool:
        return fieldname in self._by_name

    def get_title_field(self) -> str:
        """The field that holds the record's title, or ID_FIELD when the model has no
        stored one.
        """
        title = self._by_name.get(self._rec_name or "")
        if title is None or title.read_only:
            return ID_FIELD
        return title.fieldname

    def get_table_fields(self) -> list[DocField]:
        return [df for df in self.fields if df.fieldtype == "Table"]


def get_meta(env: Any, model_name: str) -> Meta:
    """The Meta of model_name. Raises KeyError when the model is not in the registry."""
    if model_name not in env:
        raise KeyError(model_name)
    return Meta(env, model_name)


def model_exists(env: Any, model_name: str | None) -> bool:
    return bool(model_name) and model_name in env


def to_domain(filters: dict[str, Any] | None) -> list[tuple[str, str, Any]]:
    """Turn a Frappe filter dict into an Odoo domain.

    A value is compared with =. A list [operator, value] uses that operator, and ["is",
    "set"] means not empty.
    """
    domain = []
    for fieldname, value in (filters or {}).items():
        if (
            isinstance(value, list | tuple)
            and len(value) == 2
            and value[0] in (*_FILTER_OPERATORS, "is")
        ):
            operator, operand = value
            if operator == "is":
                domain.append((fieldname, "!=" if operand == "set" else "=", False))
            else:
                domain.append((fieldname, operator, operand))
        else:
            domain.append((fieldname, "=", value))
    return domain


def _is_parent_link(env: Any, field: Any) -> bool:
    """True for the many2one that a one2many of its comodel writes, such as
    purchase.order.line.order_id.

    Frappe's child rows have no such field: the parent sets it when the line is created
    through the one2many.
    """
    if field.type != "many2one" or field.comodel_name not in env:
        return False
    return any(
        other.type == "one2many"
        and other.comodel_name == field.model_name
        and other.inverse_name == field.name
        for other in env[field.comodel_name]._fields.values()
    )


def _docfield(env: Any, field: Any, *, parent_link: bool = False) -> DocField:
    fieldtype = FIELDTYPES.get(field.type, field.type)
    options = None
    if fieldtype in ("Link", "Table"):
        options = field.comodel_name
    elif fieldtype == "Select":
        options = "; ".join(
            f"{value} = {label}"
            for value, label in field._description_selection(env)
            if value
        )
    # A field computed without being stored, or a related field, is read from elsewhere.
    # A one2many is never stored, and it is written through its lines, so it counts as
    # writable unless it is read-only itself.
    derived = not field.store and field.type != "one2many"
    return DocField(
        fieldname=field.name,
        fieldtype=fieldtype,
        label=field.string or field.name,
        options=options or None,
        # A required field with a default does not need a value from the document, as
        # Frappe's reqd does not when a default fills it. Purchase order name ("New"),
        # currency and date are such fields.
        reqd=bool(field.required) and field.default is None,
        read_only=bool(field.readonly) or derived or parent_link,
        search_index=bool(field.index),
    )


def _selection_values(env: Any, field: Any) -> list[str]:
    return [value for value, _label in field._description_selection(env)]
