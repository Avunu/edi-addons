# Copyright 2026 Avunu LLC (avu.nu)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""Resolve the many2one fields of the target model and of its one2many lines.

The matching order, the notes and auto-create are llamaindex_edi.resolver's, shared
with the Frappe app: exact title (case-insensitive), identifier fields, the comodel's
own _llamaindex_find lookup, the sender's partner, fuzzy match on the title, then
auto-create. The rule for each comodel is its llamaindex.entity.match record.
OdooResolverBackend is how it reads and writes Odoo records: archived records are never
matched, a rule's domain narrows every lookup, and every auto-create runs in a savepoint
of its own, so a failed create leaves nothing behind. resolve_entities runs inside the
savepoint that the pipeline opens.
"""

import ast
from collections.abc import Mapping
from typing import Any

from llamaindex_edi import resolver
from llamaindex_edi.resolver import Resolution
from llamaindex_edi.values import ConfigError

from .meta import ID_FIELD, Meta, model_exists, to_domain
from .schema_builder import OdooBackend

__all__ = [
    "FIND_HOOK",
    "OdooResolverBackend",
    "Resolution",
    "match_keys",
    "parse_domain",
    "resolve_entities",
]

# The method a comodel may define to find a record from an extracted value (see
# models/base.py).
FIND_HOOK = "_llamaindex_find"


class OdooResolverBackend(OdooBackend):
    """The Odoo records of env, as llamaindex_edi.resolver.ResolverBackend reads and
    writes them.
    """

    sender_match = "the sender's email"
    doctype_noun = "model"
    # Odoo does not always mark the title required (res.partner's name), and a record
    # would be created without it.
    create_fills_title = True

    def doctype_exists(self, doctype: str) -> bool:
        return model_exists(self.env, doctype)

    def rule_filter(self, row: Any) -> tuple[Any, ...]:
        """The rule's domain. Raises ConfigError when it is not a list."""
        return tuple(parse_domain(getattr(row, "domain", None)))

    def active_filter(self, meta: Meta, rule_filter: Any) -> list[Any]:
        """The records a rule may match. Archived records are left out by the ORM, so
        only the rule's domain is added.
        """
        return list(rule_filter or ())

    def name_ids(self, doctype: str, value: str, active: list[Any]) -> list[int]:
        """An Odoo id is not text, so no value is a name."""
        return []

    def title_ids(self, meta: Meta, value: str, active: list[Any]) -> list[int]:
        """Ids whose title equals value, ignoring case. Empty when the model has no
        title field.
        """
        title_field = meta.get_title_field()
        if title_field == ID_FIELD:
            return []
        escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        return self._ids(meta.name, {title_field: ["=ilike", escaped]}, active)

    def field_ids(
        self, doctype: str, fieldname: str, value: str, active: list[Any]
    ) -> list[int]:
        return self._ids(doctype, {fieldname: value}, active)

    def lookup_ids(
        self, doctype: str, value: str, source: Mapping[str, Any], active: list[Any]
    ) -> list[int]:
        """Ids that the comodel's own _llamaindex_find returns for value, within active.
        At most two.
        """
        found = getattr(self.env[doctype], FIND_HOOK)(value, dict(source))
        if active and found:
            found = found.filtered_domain(active)
        return found[:2].ids

    def sender_ids(self, doctype: str, sender: str, active: list[Any]) -> list[int]:
        """Active records of doctype that belong to the company whose contact has the
        sender's email.

        For res.partner that is the commercial partner of each contact with that email.
        For any other model it is the records whose partner_id is that partner or one of
        its contacts. A model without partner_id gets nothing.
        """
        contacts = self.env["res.partner"].search([("email_normalized", "=", sender)])
        if not contacts:
            return []
        companies = contacts.commercial_partner_id
        if doctype == "res.partner":
            return self._ids(doctype, {"id": ["in", companies.ids]}, active)
        partner_field = self.env[doctype]._fields.get("partner_id")
        if partner_field is None or partner_field.comodel_name != "res.partner":
            return []
        domain = active + [("partner_id", "child_of", companies.ids)]
        return self.env[doctype].search(domain, limit=2).ids

    def count(self, doctype: str, active: list[Any]) -> int:
        return self.env[doctype].search_count(active)

    def title_choices(self, meta: Meta, active: list[Any]) -> dict[int, str]:
        title_field = meta.get_title_field()
        if title_field == ID_FIELD:
            return {}
        rows = self.env[meta.name].search_read(active, [title_field])
        return {row["id"]: row.get(title_field) or "" for row in rows}

    # Not an ORM model: create is ResolverBackend.create, which has no super to call.
    def create(self, doctype: str, values: dict[str, Any]) -> int:  # pylint: disable=method-required-super
        """Create the record in a savepoint of its own, so a failed create leaves
        nothing behind.
        """
        with self.env.cr.savepoint():
            return self.env[doctype].create(values).id

    def label(self, doctype: str, record_id: Any) -> str:
        """How a note names a record: its display name and id, so a reviewer can find
        it.
        """
        record = self.env[doctype].browse(record_id)
        return f"{doctype} {record.display_name} (#{record_id})"

    def _ids(
        self, doctype: str, filters: dict[str, Any], active: list[Any], limit: int = 2
    ) -> list[int]:
        """Ids matching filters within active. At most limit ids, which is enough to
        detect ambiguity.
        """
        return self.env[doctype].search(active + to_domain(filters), limit=limit).ids


def parse_domain(raw: Any) -> list[Any]:
    """Read an entity match's domain, written as a Python list literal. Blank reads as
    no restriction. Raises ConfigError when it is not a list.
    """
    if not raw:
        return []
    if isinstance(raw, list | tuple):
        return list(raw)
    try:
        value = ast.literal_eval(raw)
    except (SyntaxError, ValueError) as exc:
        raise ConfigError("domain_not_list", "domain is not a list") from exc
    if not isinstance(value, list):
        raise ConfigError("domain_not_list", "domain must be a list")
    return value


def resolve_entities(
    env: Any,
    target_doctype: str,
    extracted: dict[str, Any],
    settings: Any,
    *,
    sender_email: str | None = None,
) -> Resolution:
    """llamaindex_edi.resolver.resolve_entities on the models of env. Never raises.

    May auto-create linked records when their entity match rule allows it. sender_email
    is the sender's address, with or without a display name. It is used for the partner
    lookup. Called by the pipeline inside its savepoint.
    """
    return resolver.resolve_entities(
        OdooResolverBackend(env),
        target_doctype,
        extracted,
        settings,
        sender_email=sender_email,
    )


def match_keys(
    env: Any, target_doctype: str, settings: Any
) -> dict[str, dict[str, dict[str, Any]]]:
    """llamaindex_edi.resolver.match_keys for target_doctype and the settings' rule."""
    return resolver.match_keys(
        OdooResolverBackend(env),
        target_doctype,
        settings,
        getattr(settings, "rule", None),
    )
