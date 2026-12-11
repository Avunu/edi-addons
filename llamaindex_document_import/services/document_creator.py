# Copyright 2026 Avunu LLC (avu.nu) License AGPL-3.0 or later
# (https://www.gnu.org/licenses/agpl.html). Ported from the Frappe app
# Avunu/llamaindex_document_import:
# llamaindex_document_import/services/document_creator.py. tools/check_frappe_parity.py
# reports which functions are still identical.

"""Create the draft target record and attach the source file.

Records are always created as drafts. The rule's confirm method, when it has one, runs
in the pipeline and only for a clean result. The target model, its duplicate key, its
default values and its reconciliation field all come from the rule, so nothing here
names a specific model. These functions do not open or release the pipeline's savepoint,
and they do not commit.
"""

from collections.abc import Mapping, Sequence
from typing import Any

from llamaindex_edi import values as shared_values
from llamaindex_edi.meta import TABLE_FIELDTYPES
from llamaindex_edi.values import (
    KEY_FIELDTYPES,
    RECONCILIATION_FIELDTYPES,
    VALUE_FIELDTYPES,
    ConfigError,
    is_blank,
    parse_total,
)

from odoo.exceptions import ValidationError

from .entity_resolver import Resolution
from .meta import get_meta
from .utils import cint, flt, getdate

TOTALS_TOLERANCE = 0.01
MISSING_TOTAL_NOTE = (
    "No reconciliation total was extracted, so the totals were not reconciled."
)
MISSING_COMPUTED_TOTAL_NOTE = (
    "The computed total was not set on the draft, so the totals were not reconciled."
)
KEY_SKIPPED_NOTE = (
    "The duplicate check was skipped because these key fields are empty: {0}."
)
INT_FIELDTYPES = frozenset({"Int"})
NUMERIC_FIELDTYPES = frozenset({"Float", "Currency", "Percent"})


class DuplicateDocumentError(ValidationError):
    """An existing record has the same values for the rule's duplicate key fields."""


class DraftReviewError(ValidationError):
    """The target model's _llamaindex_prepare_draft() found that the draft cannot be
    created as extracted. Its message is the review note.
    """


class TotalsMismatchError(ValidationError):
    """The extracted reconciliation total differs from the computed total beyond
    tolerance.
    """


# The message shown for each problem the shared parser reports with Default Values.
def parse_default_values(env: Any, raw: str | None) -> dict[str, Any]:
    """Parse the rule's default_values JSON object. None and blank input give {}.

    Raises ValidationError, with a translated message, when the text is not valid JSON
    or the JSON is not an object.
    """
    try:
        return shared_values.parse_default_values(raw)
    except ConfigError as exc:
        messages = {
            "default_values_not_json": env._("Default Values is not valid JSON."),
            "default_values_not_object": env._("Default Values must be a JSON object."),
        }
        raise ValidationError(messages[exc.code]) from exc


def create_draft_document(
    env: Any,
    target_doctype: str,
    extracted: dict[str, Any],
    resolution: Resolution,
    *,
    duplicate_key_fields: Sequence[str] = (),
    default_values: Mapping[str, Any] | None = None,
    reconciliation_field: str | None = None,
) -> Any:
    """Create the draft record and return it.

    The draft is built first, in memory. The values from extraction and resolution go
    onto a new record, the rule's default values fill the empty ones, and the model's
    defaults and onchange-style computes fill the rest. A key is a header fieldname, or
    table.fieldname for a column of a one2many, and a line that lacks the value gets the
    default. The key fields and the default keys are checked against the target before
    anything is built.

    When duplicate_key_fields is given, the key values of the built draft are compared
    with existing records of the target, so a value that a default or a compute fills
    counts. A blank key value skips the check, adds a note and flags the draft for
    review. A match raises DuplicateDocumentError before anything is created. Cancelled
    records are ignored when the target has a cancel state.

    When reconciliation_field is set, the record is created and then the value the
    target computed for that field is compared with the extracted value. A mismatch, or
    a computed value that is not set, raises TotalsMismatchError, and the caller rolls
    the create back. A missing extracted value is flagged for review. Raises
    ValidationError from create. Does not confirm and does not commit. A reconciliation
    field that is not a read-only numeric field of the target raises before anything is
    built.
    """
    if reconciliation_field:
        _require_computed_reconciliation_field(
            env, target_doctype, reconciliation_field
        )
    _check_duplicate_key_fields(env, target_doctype, duplicate_key_fields)
    values = _parent_values(env, target_doctype, extracted, resolution)
    child_rows = {
        fieldname: [dict(row) for row in rows]
        for fieldname, rows in resolution.child_rows.items()
    }
    if default_values:
        _apply_default_values(env, target_doctype, values, child_rows, default_values)

    vals = _create_values(env, target_doctype, values, child_rows)
    notes = env[target_doctype]._llamaindex_prepare_draft(vals, extracted)
    if notes:
        resolution.notes.extend(notes)
        resolution.needs_review = True
    if duplicate_key_fields:
        _check_duplicate(
            env, env[target_doctype].new(vals), resolution, duplicate_key_fields
        )

    return _insert_draft(
        env, target_doctype, vals, extracted, resolution, reconciliation_field
    )


def attach_source_file(attachment: Any, target: Any) -> Any:
    """Attach a copy of the source attachment to target, and return the copy.

    The filestore keeps files by checksum, so the copy adds a row and no second file. It
    runs as superuser, so it works when the import user cannot read the document's
    attachment. When target has a main attachment (mail.thread.main.attachment, such as
    a vendor bill), the copy becomes it, so a form that previews it shows the source.
    """
    copy = attachment.sudo().copy({"res_model": target._name, "res_id": target.id})
    if "message_main_attachment_id" in target._fields:
        target.sudo()._message_set_main_attachment_id(
            copy, force=True, filter_xml=False
        )
    return copy


def _parent_values(
    env: Any, target_doctype: str, extracted: dict[str, Any], resolution: Resolution
) -> dict[str, Any]:
    """Return the header field values to set on the new record.

    many2one values come only from the resolver, so a raw extracted name never reaches a
    many2one field. Only value fieldtypes are copied (the same set the resolver uses),
    so binary, many2many and reference fields are never written from extracted data.
    Read-only extracted values only feed the totals check. one2many fields and unknown
    fields are dropped.
    """
    meta = get_meta(env, target_doctype)
    values: dict[str, Any] = {}
    for fieldname, value in extracted.items():
        df = meta.get_field(fieldname)
        if (
            df is None
            or df.fieldtype not in VALUE_FIELDTYPES
            or df.fieldtype == "Link"
            or df.read_only
        ):
            continue
        values[fieldname] = value

    for fieldname, value in resolution.values.items():
        df = meta.get_field(fieldname)
        if df is not None and df.fieldtype not in TABLE_FIELDTYPES:
            values[fieldname] = value
    return values


def _apply_default_values(
    env: Any,
    target_doctype: str,
    values: dict[str, Any],
    child_rows: dict[str, list[dict[str, Any]]],
    default_values: Mapping[str, Any],
) -> None:
    """Fill the empty header fields and the lines that lack a value, from the rule's
    default values.

    A value that the extraction or the resolver set is kept. A key that does not name a
    value field of the target, or a column of a one2many on the target, raises
    ValidationError before anything is created, because a silent skip would hide a
    misconfigured rule.
    """
    meta = get_meta(env, target_doctype)
    for key, default in default_values.items():
        table_name, dot, column = key.partition(".")
        if not dot:
            df = meta.get_field(key)
            if df is None or df.fieldtype in TABLE_FIELDTYPES:
                raise ValidationError(
                    env._(
                        "%(key)s is not a value field of %(model)s",
                        key=key,
                        model=target_doctype,
                    )
                )
            if is_blank(df.fieldtype, values.get(key)):
                values[key] = default
            continue

        df = meta.get_field(table_name)
        if df is None or df.fieldtype not in TABLE_FIELDTYPES:
            raise ValidationError(
                env._(
                    "%(field)s is not a table field of %(model)s",
                    field=table_name,
                    model=target_doctype,
                )
            )
        child_df = get_meta(env, df.options).get_field(column)
        if child_df is None:
            raise ValidationError(
                env._(
                    "%(field)s is not a field of %(model)s",
                    field=column,
                    model=df.options,
                )
            )
        for row in child_rows.get(table_name, []):
            if is_blank(child_df.fieldtype, row.get(column)):
                row[column] = default


def _check_duplicate_key_fields(
    env: Any, target_doctype: str, duplicate_key_fields: Sequence[str]
) -> None:
    """Raise ValidationError unless each key is a field of the target with a fieldtype a
    duplicate key can use.

    A key field that is not on the target, or whose fieldtype cannot be a key, is a
    configuration error. A silent skip would switch the guard off. This runs before any
    record is built.
    """
    meta = get_meta(env, target_doctype)
    for fieldname in duplicate_key_fields:
        df = meta.get_field(fieldname)
        if df is None:
            raise ValidationError(
                env._(
                    "%(field)s is not a field of %(model)s",
                    field=fieldname,
                    model=target_doctype,
                )
            )
        if df.fieldtype not in KEY_FIELDTYPES:
            raise ValidationError(
                env._(
                    "%(field)s on %(model)s has fieldtype %(fieldtype)s, which a "
                    "duplicate key cannot use.",
                    field=fieldname,
                    model=target_doctype,
                    fieldtype=df.fieldtype,
                )
            )


def _create_values(
    env: Any,
    target_doctype: str,
    values: dict[str, Any],
    child_rows: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    """Return the values to create the record from: the header values and the lines as
    one2many create commands.

    The model's defaults and computes fill the rest when the record is created, such as
    a purchase line's description, unit of measure, taxes and price from its product. A
    value the document gave wins over both. The duplicate check reads the same values
    from an in-memory record (Model.new), so it sees what the defaults fill before
    anything is written.
    """
    vals = dict(values)
    _append_child_rows(env, target_doctype, vals, child_rows)
    return vals


def _check_duplicate(
    env: Any, draft: Any, resolution: Resolution, duplicate_key_fields: Sequence[str]
) -> None:
    """Compare the key values of the built draft with existing records, or flag the
    draft when a key value is blank.

    The key values are read from the draft, so a value that a default filled is compared
    too. A blank key skips the check. The key fields must already be checked by
    _check_duplicate_key_fields.
    """
    meta = get_meta(env, draft._name)
    key_values: dict[str, Any] = {}
    empty: list[str] = []
    for fieldname in duplicate_key_fields:
        df = meta.get_field(fieldname)
        value = _normalize_key_value(env, df.fieldtype, _draft_value(draft, fieldname))
        if value is None:
            empty.append(fieldname)
        else:
            key_values[fieldname] = value

    if empty:
        resolution.notes.append(KEY_SKIPPED_NOTE.format(", ".join(empty)))
        resolution.needs_review = True
        return

    existing = _find_existing(
        env, draft._name, key_values, cancellable=meta.has_cancel_state
    )
    if existing:
        raise DuplicateDocumentError(
            f"{draft._name} {existing.display_name} (#{existing.id}) already exists "
            f"with the same {', '.join(duplicate_key_fields)}."
        )


def _draft_value(draft: Any, fieldname: str) -> Any:
    """The draft's value as it is searched: the id of a many2one, False read as None."""
    value = draft[fieldname]
    if draft._fields[fieldname].type == "many2one":
        return value.id or None
    return None if value is False else value


def _normalize_key_value(env: Any, fieldtype: str, value: Any) -> Any:
    """Return the key value as it is stored, or None when it is blank.

    Strings are stripped. Numeric fields are converted, so "1,234.50" compares with the
    stored number. Date values are parsed, so "2026-1-5" compares with the stored
    2026-01-05. An unreadable date raises ValidationError, and a date that reads as
    empty counts as blank.
    """
    if isinstance(value, str):
        value = value.strip()
    if value is None or value == "":
        return None
    if fieldtype in INT_FIELDTYPES:
        return cint(value)
    if fieldtype in NUMERIC_FIELDTYPES:
        return flt(value)
    if fieldtype == "Date":
        try:
            return getdate(value)
        except ValueError as exc:
            raise ValidationError(
                env._("%(value)r is not a date.", value=value)
            ) from exc
    return value


def _find_existing(
    env: Any, target_doctype: str, key_values: dict[str, Any], *, cancellable: bool
) -> Any:
    """The first live record with these key values, or an empty recordset.

    The pipeline holds the lock for the target model and starts a new transaction before
    it takes it, so a record that another job created is visible here. Archived records
    count: an archived duplicate is still a duplicate.
    """
    domain = [(fieldname, "=", value) for fieldname, value in key_values.items()]
    if cancellable:
        domain.append(("state", "!=", "cancel"))
    return env[target_doctype].with_context(active_test=False).search(domain, limit=1)


def _insert_draft(
    env: Any,
    target_doctype: str,
    vals: dict[str, Any],
    extracted: Mapping[str, Any],
    resolution: Resolution,
    reconciliation_field: str | None,
) -> Any:
    record = env[target_doctype].create(vals)
    record.flush_recordset()
    _check_totals(reconciliation_field, extracted, record, resolution)
    return record


def _append_child_rows(
    env: Any,
    target_doctype: str,
    vals: dict[str, Any],
    child_rows: dict[str, list[dict[str, Any]]],
) -> None:
    """Add the lines to vals as one2many create commands. Keys that are not fields of
    the line model are dropped.
    """
    meta = get_meta(env, target_doctype)
    for fieldname, rows in child_rows.items():
        df = meta.get_field(fieldname)
        if df is None or df.fieldtype not in TABLE_FIELDTYPES:
            raise ValidationError(
                env._(
                    "%(field)s is not a table field of %(model)s",
                    field=fieldname,
                    model=target_doctype,
                )
            )
        child_meta = get_meta(env, df.options)
        vals[fieldname] = [
            (
                0,
                0,
                {key: value for key, value in row.items() if child_meta.has_field(key)},
            )
            for row in rows
        ]


def _require_computed_reconciliation_field(
    env: Any, target_doctype: str, fieldname: str
) -> None:
    """Raise ValidationError unless fieldname is a read-only numeric field of the
    target.

    The rule checks this when it is saved. This check runs for every draft too, because
    a module update can make the field writable later. A writable field is copied from
    the extraction, and the totals check would then compare the value with itself.
    """
    docfield = get_meta(env, target_doctype).get_field(fieldname)
    if (
        docfield is None
        or not docfield.read_only
        or docfield.fieldtype not in RECONCILIATION_FIELDTYPES
    ):
        raise ValidationError(
            env._(
                "%(field)s on %(model)s must be a read-only numeric field to be "
                "reconciled.",
                field=fieldname,
                model=target_doctype,
            )
        )


def _check_totals(
    reconciliation_field: str | None,
    extracted: Mapping[str, Any],
    doc: Any,
    resolution: Resolution,
) -> None:
    """Reconcile the extracted value of reconciliation_field with the value the target
    computed for it after create.

    Nothing is checked when no reconciliation field is set. The computed value is read
    first. When it is None the total was not computed, so nothing can be reconciled. A
    zero must not pass for it, so the note is added and TotalsMismatchError rolls the
    draft back to Needs Review. Otherwise, when the extraction has no readable total,
    the draft is flagged for review, because nothing was reconciled. When both values
    exist, they must agree within the tolerance. The extracted total is parsed strictly,
    because flt returns zero for text it cannot read. Raises TotalsMismatchError on a
    mismatch. The messages do not include the amounts, because the error text is stored
    on the document.
    """
    if not reconciliation_field:
        return
    computed = getattr(doc, reconciliation_field, None)
    if computed is None:
        resolution.notes.append(MISSING_COMPUTED_TOTAL_NOTE)
        raise TotalsMismatchError(
            "The computed total was not set, so the totals could not be reconciled."
        )
    extracted_total = parse_total(extracted.get(reconciliation_field))
    if extracted_total is None:
        resolution.notes.append(MISSING_TOTAL_NOTE)
        resolution.needs_review = True
        return
    if abs(extracted_total - flt(computed)) > TOTALS_TOLERANCE:
        raise TotalsMismatchError(
            "The extracted total does not match the computed total."
        )
