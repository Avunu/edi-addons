# Copyright 2026 Avunu LLC (avu.nu)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""Build the JSON Schema that LlamaCloud extraction uses for a target model.

The rules are llamaindex_edi.schema's, shared with the Frappe app. That module reads a
model's fields through a backend, and OdooBackend is this addon's: meta.get_meta
describes Odoo fields with Frappe's fieldtypes, and the excluded fields are Odoo's. The
default selection is the required fields of the target that have no default. Read-only,
computed, attachment, many2many and reference fields are never part of it.
"""

from collections.abc import Mapping
from typing import Any

from llamaindex_edi import schema
from llamaindex_edi.schema import (
    RECONCILIATION_DESCRIPTION,
    SchemaError,
    parse_included_fields,
)

from .meta import Meta, get_meta

__all__ = [
    "RECONCILIATION_DESCRIPTION",
    "OdooBackend",
    "SchemaError",
    "build_json_schema_for_doctype",
    "parse_included_fields",
    "target_properties",
]


class OdooBackend:
    """The Odoo models of env, as llamaindex_edi.meta.Backend reads them."""

    # Never extracted, whatever the target. The company comes from the import user,
    # never from the document, whose letterhead names the sender's company.
    excluded_fieldnames = frozenset({"company_id"})
    # Owned by the workflow of a target with a draft state. A target without one keeps
    # it, so a required state is extracted.
    workflow_fieldnames = frozenset({"state"})

    def __init__(self, env: Any):
        self.env = env

    def get_meta(self, doctype: str) -> Meta:
        """The Meta of the model doctype. Raises KeyError for an unknown model."""
        return get_meta(self.env, doctype)


def build_json_schema_for_doctype(
    env: Any,
    target_doctype: str,
    included_fields: list[str] | None = None,
    *,
    reconciliation_field: str | None = None,
    match_keys: Mapping[str, Mapping[str, Mapping[str, Any]]] | None = None,
) -> dict[str, Any]:
    """llamaindex_edi.schema.build_json_schema_for_doctype for a model of env.

    Raises KeyError when the model is unknown, and SchemaError when a listed field is
    not on it or nothing is left to extract.
    """
    return schema.build_json_schema_for_doctype(
        OdooBackend(env),
        target_doctype,
        included_fields,
        reconciliation_field=reconciliation_field,
        match_keys=match_keys,
    )


def target_properties(
    env: Any,
    target_doctype: str,
    included_fields: list[str] | None = None,
    *,
    reconciliation_field: str | None = None,
) -> dict[str, Any]:
    """llamaindex_edi.schema.target_properties for a model of env."""
    return schema.target_properties(
        OdooBackend(env),
        target_doctype,
        included_fields,
        reconciliation_field=reconciliation_field,
    )
