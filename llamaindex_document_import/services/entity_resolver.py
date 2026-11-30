# Copyright 2026 Avunu LLC (avu.nu) License AGPL-3.0 or later
# (https://www.gnu.org/licenses/agpl.html). Ported from Avunu/llamaindex_integration:
# llamaindex_integration/services/entity_resolver.py. tools/check_frappe_parity.py
# reports which functions are still identical.

"""Resolve the many2one fields of the target model and of its one2many lines.

Each many2one value is matched against its comodel in this order: exact title
(case-insensitive), identifier fields, the comodel's own _llamaindex_find lookup, the
sender's partner, fuzzy match on the title, then auto-create. The rule for each comodel
is its llamaindex.entity.match record. A comodel with no rule gets the exact title and
its own lookup only. Nothing here names a particular model.

A value accepted by anything other than an exact title match gets a note and sets
needs_review, so a person confirms it before the draft is used. A value that matches
nothing is left blank and flagged. Archived records are never matched: the ORM leaves
them out. resolve_entities runs inside the savepoint that the pipeline opens, and every
auto-create runs in a savepoint of its own, so a failed create leaves nothing behind.
"""

import ast
from collections import ChainMap
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from llamaindex_edi.matching import (
    DEFAULT_FUZZY_THRESHOLD,
    FUZZY_ROW_CAP,
    best_fuzzy_match,
    fuzzy_title_allowed,
    key_spec,
    sender_address,
)
from llamaindex_edi.values import (
    VALUE_FIELDTYPES,
    ConfigError,
    is_blank,
    json_object,
    parse_fieldnames,
)
from llamaindex_edi.values import text as _text

from . import schema_builder
from .meta import ID_FIELD, Meta, get_meta, model_exists, to_domain
from .utils import cint

# The method a comodel may define to find a record from an extracted value (see
# models/base.py).
FIND_HOOK = "_llamaindex_find"


@dataclass
class Resolution:
    values: dict[str, Any] = field(default_factory=dict)
    child_rows: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    needs_review: bool = False
    created: list[tuple[str, int]] = field(default_factory=list)


class _RuleError(ValueError):
    """An entity match rule holds JSON that is not a usable object. Its message is safe
    to show.
    """


@dataclass(frozen=True)
class _LinkRule:
    """The entity match rule for one comodel. The default rule has no record and allows
    exact matches only.
    """

    identifier_fields: tuple[str, ...] = ()
    fuzzy: bool = False
    auto_create: bool = False
    match_sender_contact: bool = False
    # Linked fieldname to the extracted key that fills it. field_map is stored the other
    # way round: extracted key to linked fieldname.
    extracted_keys: Mapping[str, str] = field(default_factory=dict)
    default_values: Mapping[str, Any] = field(default_factory=dict)
    # The records this rule may match, as an Odoo domain, such as companies only.
    domain: tuple[Any, ...] = ()


def resolve_entities(
    env: Any,
    target_doctype: str,
    extracted: dict[str, Any],
    settings: Any,
    *,
    sender_email: str | None = None,
) -> Resolution:
    """Resolve every many2one field of the target model and of its one2many lines.

    May auto-create linked records when their entity match rule allows it. sender_email
    is the sender's address, with or without a display name. It is used for the partner
    lookup. Called by the pipeline inside its savepoint. Never raises.
    """
    res = Resolution()
    try:
        _resolve_into(
            env,
            target_doctype,
            extracted or {},
            settings,
            res,
            sender_email=sender_email,
        )
    except Exception as exc:
        _flag(
            res,
            f"Entity resolution for {target_doctype} failed ({type(exc).__name__}). "
            f"Review needed.",
        )
    return res


def _flag(res: Resolution, note: str) -> None:
    res.notes.append(note)
    res.needs_review = True


def _ambiguous(res: Resolution, where: str, doctype: str, what: str) -> None:
    _flag(res, f"{where}: several {doctype} records match {what}. Pick one by hand.")


def _json_object(raw: Any, label: str) -> dict[str, Any]:
    try:
        return json_object(raw, label)
    except ConfigError as exc:
        raise _RuleError(str(exc)) from exc


def _link_rule(settings: Any, linked: str) -> _LinkRule:
    row = next(
        (
            row
            for row in (getattr(settings, "entity_matches", None) or [])
            if getattr(row, "link_doctype", None) == linked
        ),
        None,
    )
    if row is None:
        return _LinkRule()
    field_map = _json_object(getattr(row, "field_map", None), "field_map")
    return _LinkRule(
        identifier_fields=parse_fieldnames(getattr(row, "identifier_fields", None)),
        fuzzy=bool(cint(getattr(row, "fuzzy", 0))),
        auto_create=bool(cint(getattr(row, "auto_create", 0))),
        match_sender_contact=bool(cint(getattr(row, "match_sender_contact", 0))),
        extracted_keys={
            linked_field: extracted for extracted, linked_field in field_map.items()
        },
        default_values=_json_object(
            getattr(row, "default_values", None), "default_values"
        ),
        domain=tuple(parse_domain(getattr(row, "domain", None))),
    )


def parse_domain(raw: Any) -> list[Any]:
    """Read an entity match's domain, written as a Python list literal. Blank reads as
    no restriction.
    """
    if not raw:
        return []
    if isinstance(raw, list | tuple):
        return list(raw)
    try:
        value = ast.literal_eval(raw)
    except (SyntaxError, ValueError) as exc:
        raise _RuleError("domain is not a list") from exc
    if not isinstance(value, list):
        raise _RuleError("domain must be a list")
    return value


def _fuzzy_threshold(settings: Any) -> int:
    return (
        cint(getattr(settings, "fuzzy_match_threshold", None))
        or DEFAULT_FUZZY_THRESHOLD
    )


def _label(env: Any, doctype: str, record_id: int) -> str:
    """How a note names a record: its display name and id, so a reviewer can find it."""
    record = env[doctype].browse(record_id)
    return f"{doctype} {record.display_name} (#{record_id})"


def _active_filters(rule: _LinkRule) -> list[Any]:
    """The records a rule may match. Archived records are left out by the ORM, so only
    the rule's domain is added.
    """
    return list(rule.domain)


def _active_count(env: Any, doctype: str, active: list[Any]) -> int:
    return env[doctype].search_count(active)


def _names(
    env: Any, doctype: str, filters: dict[str, Any], active: list[Any], limit: int = 2
) -> list[int]:
    """Ids matching filters within active. At most limit ids, which is enough to detect
    ambiguity.
    """
    return env[doctype].search(active + to_domain(filters), limit=limit).ids


def _title_names(env: Any, meta: Meta, value: str, active: list[Any]) -> list[int]:
    """Ids whose title equals value, ignoring case. Empty when the model has no title
    field.
    """
    title_field = meta.get_title_field()
    if title_field == ID_FIELD:
        return []
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return _names(env, meta.name, {title_field: ["=ilike", escaped]}, active)


def _identifier_hits(
    env: Any,
    doctype: str,
    rule: _LinkRule,
    source: Mapping[str, Any],
    active: list[Any],
) -> list[tuple[str, str, list[int]]]:
    """For each identifier field with a value in source: (fieldname, value, ids that
    match it exactly).
    """
    hits = []
    for fieldname in rule.identifier_fields:
        value = _text(source.get(rule.extracted_keys.get(fieldname, fieldname)))
        if value:
            hits.append(
                (fieldname, value, _names(env, doctype, {fieldname: value}, active))
            )
    return hits


def _hook_names(
    env: Any, doctype: str, value: str, source: Mapping[str, Any], active: list[Any]
) -> list[int]:
    """Ids that the comodel's own _llamaindex_find returns for value, within active. At
    most two.
    """
    found = getattr(env[doctype], FIND_HOOK)(value, dict(source))
    if active and found:
        found = found.filtered_domain(active)
    return found[:2].ids


def _contact_names(env: Any, doctype: str, sender: str, active: list[Any]) -> list[int]:
    """Active records of doctype that belong to the company whose contact has the
    sender's email.

    For res.partner that is the commercial partner of each contact with that email. For
    any other model it is the records whose partner_id is that partner or one of its
    contacts. A model without partner_id gets nothing.
    """
    contacts = env["res.partner"].search([("email_normalized", "=", sender)])
    if not contacts:
        return []
    companies = contacts.commercial_partner_id
    if doctype == "res.partner":
        return _names(env, doctype, {"id": ["in", companies.ids]}, active)
    partner_field = env[doctype]._fields.get("partner_id")
    if partner_field is None or partner_field.comodel_name != "res.partner":
        return []
    return (
        env[doctype]
        .search(active + [("partner_id", "child_of", companies.ids)], limit=2)
        .ids
    )


def _fuzzy_match(
    env: Any, meta: Meta, value: str, active: list[Any], settings: Any
) -> int | None:
    title_field = meta.get_title_field()
    if title_field == ID_FIELD or not fuzzy_title_allowed(meta):
        return None
    if _active_count(env, meta.name, active) > FUZZY_ROW_CAP:
        return None
    rows = env[meta.name].search_read(active, [title_field])
    choices = {row["id"]: row.get(title_field) or "" for row in rows}
    return best_fuzzy_match(value, choices, _fuzzy_threshold(settings))


def _is_missing(docfield: Any, value: Any) -> bool:
    """A value is missing when is_blank says so. Check fields are never missing."""
    if docfield.fieldtype == "Check":
        return False
    return is_blank(docfield.fieldtype, value)


def _auto_create(
    env: Any,
    meta: Meta,
    rule: _LinkRule,
    source: Mapping[str, Any],
    res: Resolution,
    *,
    where: str,
    value: str,
) -> int | None:
    """Create a record from default_values and the extracted values of the required
    fields, if all are present.

    The create runs in its own savepoint. A create that fails leaves nothing behind, so
    the draft can still be kept with the field left blank.
    """
    doctype = meta.name
    values = dict(rule.default_values)
    # The value names the record, so it is the new record's title unless the rule says
    # otherwise. Odoo does not always mark the title required (res.partner's name), and
    # the record would be created without it.
    title_field = meta.get_title_field()
    if title_field != ID_FIELD and is_blank(None, values.get(title_field)):
        values[title_field] = (
            source.get(rule.extracted_keys.get(title_field, title_field)) or value
        )
    missing: list[str] = []
    for docfield in meta.fields:
        if not docfield.reqd or docfield.fieldtype not in VALUE_FIELDTYPES:
            continue
        fieldname = docfield.fieldname
        if _is_missing(docfield, values.get(fieldname)):
            values[fieldname] = source.get(
                rule.extracted_keys.get(fieldname, fieldname)
            )
        if _is_missing(docfield, values.get(fieldname)):
            missing.append(docfield.label or fieldname)
    if missing:
        _flag(res, f"Cannot create {doctype}: no value for {', '.join(missing)}")
        return None
    try:
        with env.cr.savepoint():
            record = env[doctype].create(values)
    except Exception as exc:
        _flag(
            res,
            f"{where}: could not create {doctype} from '{value}' "
            f"({type(exc).__name__}). Left blank.",
        )
        return None
    res.created.append((doctype, record.id))
    _flag(
        res,
        f"{where}: created {_label(env, doctype, record.id)} from '{value}'. Check it.",
    )
    return record.id


def _check_identifiers_agree(
    env: Any,
    doctype: str,
    match: int,
    rule: _LinkRule,
    source: Mapping[str, Any],
    active: list[Any],
    res: Resolution,
    where: str,
) -> None:
    """Flag review when an identifier points to another record than the title match."""
    for fieldname, value, names in _identifier_hits(env, doctype, rule, source, active):
        others = [name for name in names if name != match]
        if others:
            _flag(
                res,
                f"{where}: {_label(env, doctype, match)} matched by title, but "
                f"{fieldname} '{value}' points to {_label(env, doctype, others[0])}. "
                f"Check it.",
            )


def _match_link(
    env: Any,
    doctype: str,
    value: str,
    settings: Any,
    res: Resolution,
    *,
    source: Mapping[str, Any],
    sender: str,
    where: str,
) -> int | None:
    """Return the id of the record that value resolves to, or None. Appends notes and
    flags to res.
    """
    if not model_exists(env, doctype):
        _flag(res, f"{where}: {doctype} is not a model. Left blank.")
        return None

    meta = get_meta(env, doctype)
    rule = _link_rule(settings, doctype)
    active = _active_filters(rule)

    # Step 1: exact title, ignoring case. Several matches are ambiguous. An identifier
    # that points elsewhere is flagged, and the title match is kept.
    titled = _title_names(env, meta, value, active)
    if len(titled) > 1:
        _ambiguous(res, where, doctype, f"'{value}'")
        return None
    if titled:
        _check_identifiers_agree(
            env, doctype, titled[0], rule, source, active, res, where
        )
        return titled[0]

    # Step 2: identifier fields, each compared exactly. Records that differ across
    # identifiers are ambiguous.
    hits = _identifier_hits(env, doctype, rule, source, active)
    for fieldname, ident_value, names in hits:
        if len(names) > 1:
            _ambiguous(res, where, doctype, f"{fieldname} '{ident_value}'")
            return None
    matched = [(fieldname, names[0]) for fieldname, _value, names in hits if names]
    if len({name for _fieldname, name in matched}) > 1:
        _flag(
            res,
            f"{where}: identifiers point to different {doctype} records. Pick one by "
            f"hand.",
        )
        return None
    if matched:
        fieldname, name = matched[0]
        _flag(
            res,
            f"{where}: {_label(env, doctype, name)} matched by {fieldname}. Check it.",
        )
        return name

    # Step 3: the comodel's own lookup, such as a vendor's product code.
    found = _hook_names(env, doctype, value, source, active)
    if len(found) > 1:
        _ambiguous(res, where, doctype, f"'{value}' in the {doctype} lookup")
        return None
    if found:
        _flag(
            res,
            f"{where}: {_label(env, doctype, found[0])} found by the {doctype} lookup. "
            f"Check it.",
        )
        return found[0]

    # Step 4: the partner whose email is the sender, when the rule allows it.
    if rule.match_sender_contact and sender:
        parties = _contact_names(env, doctype, sender, active)
        if len(parties) > 1:
            _ambiguous(res, where, doctype, "the sender's email")
            return None
        if parties:
            _flag(
                res,
                f"{where}: {_label(env, doctype, parties[0])} matched by the sender's "
                f"email. Check it.",
            )
            return parties[0]

    # Step 5: fuzzy match on the title, when the rule allows it.
    if rule.fuzzy:
        match = _fuzzy_match(env, meta, value, active, settings)
        if match:
            _flag(
                res,
                f"{where}: {_label(env, doctype, match)} fuzzy-matched from '{value}'. "
                f"Check it.",
            )
            return match

    # Step 6: auto-create, when the rule allows it. Step 7: otherwise the value is
    # dropped.
    if rule.auto_create:
        return _auto_create(env, meta, rule, source, res, where=where, value=value)
    _flag(res, f"{where}: no {doctype} matches '{value}'. Left blank.")
    return None


def _resolve_link(
    env: Any,
    docfield: Any,
    source: Mapping[str, Any],
    settings: Any,
    res: Resolution,
    *,
    sender: str,
    prefix: str,
) -> int | None:
    linked = docfield.options
    value = _text(source.get(docfield.fieldname))
    if not linked or not value:
        return None
    where = f"{prefix}{docfield.label or docfield.fieldname}"
    try:
        return _match_link(
            env, linked, value, settings, res, source=source, sender=sender, where=where
        )
    except _RuleError as exc:
        _flag(
            res,
            f"{where}: the entity match rule for {linked} is invalid ({exc}). Left "
            f"blank.",
        )
    except Exception as exc:
        _flag(res, f"{where} could not be resolved ({type(exc).__name__}). Left blank.")
    return None


def _resolve_fields(
    env: Any,
    meta: Meta,
    values_source: Mapping[str, Any],
    link_source: Mapping[str, Any],
    settings: Any,
    res: Resolution,
    *,
    sender: str,
    prefix: str,
) -> dict[str, Any]:
    """Copy the extracted values of the value fields, and resolve the Link fields from
    link_source.
    """
    values: dict[str, Any] = {}
    for docfield in meta.fields:
        if docfield.read_only:
            continue
        if docfield.fieldtype == "Link":
            linked_name = _resolve_link(
                env, docfield, link_source, settings, res, sender=sender, prefix=prefix
            )
            if linked_name:
                values[docfield.fieldname] = linked_name
        elif docfield.fieldtype in VALUE_FIELDTYPES:
            value = values_source.get(docfield.fieldname)
            if value is not None and value != "":
                values[docfield.fieldname] = value
    return values


def _resolve_rows(
    env: Any,
    child_meta: Meta,
    rows: list[Any],
    parent: Mapping[str, Any],
    settings: Any,
    res: Resolution,
    *,
    sender: str,
) -> list[dict[str, Any]]:
    resolved: list[dict[str, Any]] = []
    for index, row in enumerate(rows, start=1):
        if not isinstance(row, Mapping):
            _flag(res, f"Line {index} was dropped: it is not an object.")
            continue
        try:
            # A Link value in a line comes from the line. The parent fills in only what
            # the line leaves out.
            resolved.append(
                _resolve_fields(
                    env,
                    child_meta,
                    row,
                    ChainMap(row, parent),
                    settings,
                    res,
                    sender=sender,
                    prefix=f"Line {index}: ",
                )
            )
        except Exception as exc:
            _flag(
                res, f"Line {index} was dropped ({type(exc).__name__}). Review needed."
            )
    return resolved


def _resolve_into(
    env: Any,
    target_doctype: str,
    extracted: Mapping[str, Any],
    settings: Any,
    res: Resolution,
    *,
    sender_email: str | None,
) -> None:
    if not model_exists(env, target_doctype):
        _flag(res, f"{target_doctype} is not a model. Nothing was resolved.")
        return

    meta = get_meta(env, target_doctype)
    sender = sender_address(sender_email)
    res.values.update(
        _resolve_fields(
            env, meta, extracted, extracted, settings, res, sender=sender, prefix=""
        )
    )

    for table in meta.get_table_fields():
        rows = extracted.get(table.fieldname) or []
        if not isinstance(rows, list):
            _flag(
                res,
                f"{table.label or table.fieldname} was dropped: expected a list of "
                f"lines.",
            )
            continue
        child_meta = get_meta(env, table.options)
        res.child_rows[table.fieldname] = _resolve_rows(
            env, child_meta, rows, extracted, settings, res, sender=sender
        )


def match_keys(
    env: Any, target_doctype: str, settings: Any
) -> dict[str, dict[str, dict]]:
    """Return the extracted keys that the resolver reads to match linked records, by
    level.

    The key "" is the header level. Any other key is a one2many fieldname of the target,
    and its inner dict holds the keys for that one2many's lines. Each inner dict maps an
    extracted key to {"fieldtype", "label", "options"}, taken from the comodel field
    that the key fills. A header many2one is read from the header. A line many2one is
    read from its line first, and then from the header when the header holds the same
    key. Its key is requested at the line level only.

    Only a many2one that is in the target schema at its level contributes keys, because
    the resolver matches a many2one only when its own value was extracted. For each such
    many2one, the keys are the identifier fields of the comodel's rule. When the rule
    allows auto-create, they also include the required value fields that its
    default_values do not supply. A key already in the target schema at its level is
    left out. So is a key named like a writable field of that level, because the
    resolver would write the key's value into that field. A comodel whose rule JSON is
    invalid contributes no keys, and the resolver flags that rule when it reads the
    link. This reads metadata only and never writes.
    """
    meta = get_meta(env, target_doctype)
    rule = getattr(settings, "rule", None)
    existing = schema_builder.target_properties(
        env,
        target_doctype,
        schema_builder.parse_included_fields(getattr(rule, "included_fields", None)),
        reconciliation_field=getattr(rule, "reconciliation_field", None) or None,
    )

    levels: dict[str, dict[str, dict]] = {"": {}}
    header_exclude = set(existing) | _writable_fieldnames(meta)
    for docfield in meta.fields:
        if (
            docfield.fieldtype == "Link"
            and not docfield.read_only
            and docfield.fieldname in existing
        ):
            _collect_link_keys(
                env, levels[""], docfield.options, settings, exclude=header_exclude
            )
        elif (
            docfield.fieldtype == "Table"
            and docfield.fieldname in existing
            and docfield.options
        ):
            row_properties = existing[docfield.fieldname]["items"]["properties"]
            child_meta = get_meta(env, docfield.options)
            row_exclude = set(row_properties) | _writable_fieldnames(child_meta)
            bucket = levels.setdefault(docfield.fieldname, {})
            for child_docfield in child_meta.fields:
                if (
                    child_docfield.fieldtype == "Link"
                    and not child_docfield.read_only
                    and child_docfield.fieldname in row_properties
                ):
                    _collect_link_keys(
                        env,
                        bucket,
                        child_docfield.options,
                        settings,
                        exclude=row_exclude,
                    )
    return {level: keys for level, keys in levels.items() if keys}


def _writable_fieldnames(meta: Meta) -> set[str]:
    """The fieldnames of meta that are not read-only. The resolver can write a value
    into each of them.
    """
    return {docfield.fieldname for docfield in meta.fields if not docfield.read_only}


def _collect_link_keys(
    env: Any,
    bucket: dict[str, dict],
    linked: str | None,
    settings: Any,
    *,
    exclude: set[str],
) -> None:
    """Add to bucket the keys that resolving one Link to linked reads, except those in
    exclude or already in bucket.
    """
    if not linked:
        return
    try:
        rule = _link_rule(settings, linked)
    except _RuleError:
        return
    if not rule.identifier_fields and not rule.auto_create:
        return
    if not model_exists(env, linked):
        return

    linked_meta = get_meta(env, linked)
    fieldnames = list(rule.identifier_fields)
    if rule.auto_create:
        fieldnames += [
            docfield.fieldname
            for docfield in linked_meta.fields
            if docfield.reqd
            and docfield.fieldtype in VALUE_FIELDTYPES
            and _is_missing(docfield, rule.default_values.get(docfield.fieldname))
        ]
    for fieldname in fieldnames:
        key = rule.extracted_keys.get(fieldname, fieldname)
        if key in exclude:
            continue
        spec = key_spec(linked_meta, fieldname)
        if key not in bucket:
            bucket[key] = spec
        elif bucket[key]["fieldtype"] != spec["fieldtype"]:
            # Two linked fields read this key with different types, and one schema type
            # cannot serve both. Text is used, and each link compares the text with its
            # own field.
            bucket[key] = {
                "fieldtype": "Data",
                "label": bucket[key]["label"],
                "options": None,
            }
