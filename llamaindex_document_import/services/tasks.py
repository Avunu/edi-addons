# Copyright 2026 Avunu LLC (avu.nu)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
# Ported from Avunu/llamaindex_integration: llamaindex_integration/tasks.py.
# tools/check_frappe_parity.py reports which functions are still identical.

"""Background pipeline for one llamaindex.document.

One queue job per attempt runs the stages. Its job function allows commits
(data/queue_job_data.xml), so the job has a cursor of its own and commits a checkpoint
after each paid step, as the Frappe job does. While a LlamaCloud job is still running,
the queue job is postponed with RetryableJobError(ignore_retry=True) and runs again a
few seconds later. Nothing is held while it waits: the remote job id is committed, and
the next run reads the same job.

Only this module opens and releases the savepoint the create stage runs in. It wraps
resolve_entities, create_draft_document and attach_source_file. Stage 5 takes two
advisory locks as the first statements of a new transaction and holds them until the
final commit: one per source file checksum, then one per target model. Every job takes
them in that order. The locks are what make the duplicate checks hold across jobs.
"""

import json
import logging
import os
import tempfile
import traceback
from collections.abc import Callable
from contextlib import ExitStack
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, TypeVar

from llamaindex_edi import client as llama_client
from llamaindex_edi.files import is_small_image
from llamaindex_edi.pipeline import classify_transaction_id, sanitize_traceback
from llamaindex_edi.values import (
    parse_duplicate_key_fields,
    requested_only,
    schema_values,
)
from psycopg2 import errors as pg_errors

from odoo import fields
from odoo.exceptions import ValidationError

from odoo.addons.queue_job.exception import RetryableJobError

from . import document_creator, entity_resolver, locks, schema_builder
from .entity_resolver import Resolution

_logger = logging.getLogger(__name__)

T = TypeVar("T")

DOCUMENT_MODEL = "llamaindex.document"
CHANNEL = "root.llamaindex"
# How long one attempt waits for each LlamaCloud job. A remote job still running at its
# limit is a transient failure, and the retry waits for the same job again.
CLASSIFY_TIMEOUT_S = 300
EXTRACT_TIMEOUT_S = 900
# How soon a postponed job reads a running LlamaCloud job again.
POLL_INTERVAL_S = 5
# How soon the automatic retry of a transient failure runs.
RETRY_DELAY_S = 60
CREATE_LOCK_PREFIX = "llama-create:"
FILE_LOCK_PREFIX = "llama-file:"
# Documents in these states can hold the record that a new document for the same file
# must not duplicate.
FILE_DUPLICATE_STATUSES = ("completed", "needs_review")
MAX_AUTO_RETRIES = 1
# A document whose job is gone and that has not changed for this long is not being
# worked on.
STALE_AFTER_S = 2 * (CLASSIFY_TIMEOUT_S + EXTRACT_TIMEOUT_S)
IN_PROGRESS_STATUSES = ("queued", "classifying", "extracting", "resolving")
LIVE_JOB_STATES = ("wait_dependencies", "pending", "enqueued", "started")
STALE_MESSAGE = "Processing stopped before it finished. Retry to run it again."

DISABLED_MESSAGE = "Document import is disabled in Settings. Enable it, then retry."
NO_API_KEY_MESSAGE = "The LlamaCloud API key is not set in Settings."
NO_RULES_MESSAGE = "No document import rule is configured."
NO_IMPORT_USER_MESSAGE = "The import user is not set in Settings."
NO_SOURCE_MESSAGE = "The document has no file to read."

# A required value left empty reaches PostgreSQL as NOT NULL: the closest thing to
# Frappe's MandatoryError.
REVIEW_ERRORS = (
    document_creator.DuplicateDocumentError,
    document_creator.TotalsMismatchError,
    pg_errors.NotNullViolation,
)


class _FailureRecorded(Exception):
    """Raised after a stage-5 failure was recorded and committed under the locks.

    process_document_log treats it as handled. The failure is not recorded again, and
    nothing is re-raised.
    """


def _commit(env: Any) -> None:
    """Commit the job's cursor. Patched by tests, which run inside one transaction."""
    env.cr.commit()


def _rollback(env: Any) -> None:
    """Discard the job's uncommitted work. Patched by tests, which run inside one
    transaction.
    """
    env.cr.rollback()
    env.invalidate_all()


def enqueue_processing(
    document: Any, attempt: int = 0, *, eta: int | None = None
) -> Any:
    """Queue process_document_log for one document and attempt, and return the queue
    job.

    The identity key carries the attempt, so a retry is never mistaken for the job
    before it, and a second enqueue of the same attempt is dropped. The job exists only
    once the current transaction commits.
    """
    return document.with_delay(
        channel=CHANNEL,
        identity_key=_job_id(document.id, attempt),
        eta=eta,
        description=f"Import {document.display_name}",
    )._llamaindex_process(attempt)


def _job_id(document_id: int, attempt: int) -> str:
    return f"llamaindex-{document_id}-a{attempt}"


def process_document_log(doc: Any, attempt: int | None = None) -> None:
    """Run the pipeline for one document and write a terminal status, or postpone while
    LlamaCloud works.

    attempt is the retry_count the job was queued for. A job whose attempt is no longer
    the document's retry_count returns without doing anything. Catches everything except
    the postponement, logs the exception class and the document id only, and never
    re-raises, so queue_job does not run the job again. Stages that already have output
    are skipped, and a LlamaCloud job whose id is stored is read rather than started
    again, so a retry does not bill LlamaCloud twice.
    """
    try:
        _run(doc, attempt)
    except RetryableJobError:
        raise
    except (llama_client.LlamaTransientError, locks.LockTimeoutError) as exc:
        _record_failure(doc, exc, retry=True, attempt=attempt)
    except _FailureRecorded:
        # Stage 5 already recorded and committed the failure.
        _log(doc, "failed", outcome="recorded in stage 5")
    except Exception as exc:
        _record_failure(doc, exc, retry=False, attempt=attempt)


def _run(doc: Any, attempt: int | None) -> None:
    """Stages 1 to 5. Each checkpoint is committed before the next stage starts."""
    env = doc.env
    settings = get_settings(env)
    if attempt is not None and (doc.retry_count or 0) != attempt:
        _log(doc, "guard", outcome="skipped", reason="superseded by a newer attempt")
        return
    if doc.res_reference:
        _log(doc, "guard", outcome="skipped", reason="record already created")
        return
    if not settings.enabled:
        _checkpoint(doc, "failed", error=DISABLED_MESSAGE)
        return
    if not doc.attachment_id:
        _checkpoint(doc, "failed", error=NO_SOURCE_MESSAGE)
        return
    if _is_inline_image(doc):
        _checkpoint(doc, "ignored")
        return
    api_key = settings.api_key
    if not api_key:
        _checkpoint(doc, "failed", error=NO_API_KEY_MESSAGE)
        return
    if not settings.import_user:
        _checkpoint(doc, "failed", error=NO_IMPORT_USER_MESSAGE)
        return

    if not _classification_is_reusable(doc, settings):
        rules = _classification_rules(settings)
        if not rules:
            _checkpoint(doc, "failed", error=NO_RULES_MESSAGE)
            return
        if not doc.classify_job_id:
            _set_status(doc, "classifying")
            file_id = _uploaded_file_id(doc, api_key)
            doc.write(
                {
                    "classify_job_id": llama_client.start_classify(
                        api_key,
                        rules,
                        file_id,
                        transaction_id=classify_transaction_id(
                            f"{_database_uuid(doc.env)}:{doc.id}", rules
                        ),
                    ),
                    "remote_job_started_at": fields.Datetime.now(),
                }
            )
            # Commit the job id before waiting, so a retry reads this job instead of
            # starting another.
            _checkpoint(doc, "classifying")
        result = _poll_job(
            doc,
            "classify_job_id",
            CLASSIFY_TIMEOUT_S,
            lambda: llama_client.poll_classify(api_key, doc.classify_job_id),
        )
        rule = _rule_for(settings, result.doctype)
        values = {
            "classify_job_id": False,
            "remote_job_started_at": False,
            "classification_confidence": result.confidence,
            "classification_reasoning": result.reasoning,
            "rule_id": rule.id if rule else False,
        }
        if (rule.id if rule else False) != doc.rule_id.id:
            # Extraction was made for the previous rule's schema, so it cannot be
            # reused.
            values.update(raw_extracted_json=False, extract_job_id=False)
        doc.write(values)
        if rule is None or result.confidence < settings.min_classification_confidence:
            _checkpoint(doc, "needs_review")
            return
        # Commit the paid classification now, so a failure later in this run does not
        # bill it again on retry.
        _checkpoint(doc, "classifying")

    rule = _rule_for(settings, doc.rule_id.code)
    if rule is None:
        _checkpoint(
            doc,
            "failed",
            error=f"The rule {doc.rule_id.display_name} is archived or deleted.",
        )
        return
    settings.rule = rule
    target_env = _import_env(doc, settings)
    model = rule.target_doctype
    included_fields = schema_builder.parse_included_fields(rule.included_fields)
    reconciliation_field = rule.reconciliation_field or None
    # The properties the target requested. The match keys are added to the schema after
    # this, so they are not in it.
    requested = schema_builder.target_properties(
        target_env, model, included_fields, reconciliation_field=reconciliation_field
    )
    schema = schema_builder.build_json_schema_for_doctype(
        target_env,
        model,
        included_fields,
        reconciliation_field=reconciliation_field,
        match_keys=entity_resolver.match_keys(target_env, model, settings),
    )
    if doc.raw_extracted_json:
        data = json.loads(doc.raw_extracted_json)
    else:
        if not doc.extract_job_id:
            _set_status(doc, "extracting")
            file_id = _uploaded_file_id(doc, api_key)
            doc.write(
                {
                    "extract_job_id": llama_client.start_extract(
                        api_key, schema, file_id, tier=rule.extract_tier
                    ),
                    "remote_job_started_at": fields.Datetime.now(),
                }
            )
            # Commit the job id before waiting. Extract has no idempotency key, so this
            # id is the only guard against paying for a second extraction on retry.
            _checkpoint(doc, "extracting")
        result = _poll_job(
            doc,
            "extract_job_id",
            EXTRACT_TIMEOUT_S,
            lambda: llama_client.poll_extract(api_key, doc.extract_job_id),
        )
        doc.write(
            {
                "raw_extracted_json": result.raw_json,
                "extract_job_id": False,
                "remote_job_started_at": False,
            }
        )
        # Commit the paid extraction before any later step can fail, so a retry does not
        # bill it again.
        _checkpoint(doc, "extracting")
        data = result.data
    data = schema_values(data, schema)
    _fill_content_hash(doc)
    # The commit ends the transaction, so the locks below are the first statements of
    # the next one, and the duplicate checks under them see every record committed
    # before the locks were granted.
    _checkpoint(doc, "resolving")
    _create_document(doc, target_env, rule, data, settings, attempt, requested)


def _create_document(
    doc: Any,
    target_env: Any,
    rule: Any,
    data: dict[str, Any],
    settings: Any,
    attempt: int | None,
    requested: dict[str, Any],
) -> None:
    """Stage 5 under the file lock and the lock for the target model.

    The locks are taken first in the transaction and released by the final commit, on
    every path. A job that times out waiting for them raises LockTimeoutError, which
    process_document_log retries. Two jobs for one file, or two jobs for one model,
    therefore run one after the other, and the second one's duplicate checks see the
    first one's committed record.

    Any other failure is recorded as Failed here. Recording it rolls the transaction
    back first, which also releases the locks: nothing from the failed attempt is kept,
    so the next job has nothing to see. Then _FailureRecorded tells process_document_log
    that the failure is handled. The locks are not in the try, so a LockTimeoutError
    still propagates and is retried.
    """
    duplicate_key_fields = parse_duplicate_key_fields(rule.duplicate_key_fields)
    default_values = document_creator.parse_default_values(rule.default_values)
    reconciliation_field = rule.reconciliation_field or None
    with ExitStack() as held:
        # The file lock comes first, so jobs for one file run one at a time whatever
        # their model. Every job takes the file lock before any model lock, so no job
        # waits for a file lock while holding a model lock.
        if doc.content_hash:
            held.enter_context(
                locks.create_lock(doc.env.cr, FILE_LOCK_PREFIX + doc.content_hash)
            )
        held.enter_context(
            locks.create_lock(doc.env.cr, CREATE_LOCK_PREFIX + rule.target_doctype)
        )
        try:
            _create_in_savepoint(
                doc,
                target_env,
                rule,
                data,
                settings,
                requested=requested,
                duplicate_key_fields=duplicate_key_fields,
                default_values=default_values,
                reconciliation_field=reconciliation_field,
            )
        except Exception as exc:
            _record_failure(doc, exc, retry=False, attempt=attempt)
            raise _FailureRecorded() from exc


def _create_in_savepoint(
    doc: Any,
    target_env: Any,
    rule: Any,
    data: dict[str, Any],
    settings: Any,
    *,
    requested: dict[str, Any],
    duplicate_key_fields: tuple[str, ...],
    default_values: dict[str, Any],
    reconciliation_field: str | None,
) -> None:
    """Check the file, resolve, create the draft and attach the source file inside one
    savepoint, then confirm.

    The file-level duplicate check is the first step inside the savepoint. The resolver
    reads the full extracted data, match keys included. Only the values the target
    requested reach the draft, so a match key is read and never written.

    A duplicate, a totals mismatch or a required value left empty (for example a
    many2one that could not be matched) rolls the savepoint back and goes to Needs
    Review, so a person can fix the data and retry. Any other error rolls back and
    re-raises. _create_document then records it as Failed, under the locks.

    A clean draft, one the resolver did not flag, is then confirmed when the rule names
    a confirm method. A confirm that fails rolls back on its own and leaves the draft
    for review.
    """
    resolution: Resolution | None = None
    try:
        with doc.env.cr.savepoint():
            _raise_if_file_duplicate(doc)
            resolution = entity_resolver.resolve_entities(
                target_env,
                rule.target_doctype,
                data,
                settings,
                sender_email=doc._llamaindex_sender(),
            )
            resolution.values = requested_only(resolution.values, requested)
            resolution.child_rows = requested_only(resolution.child_rows, requested)
            record = document_creator.create_draft_document(
                target_env,
                rule.target_doctype,
                requested_only(data, requested),
                resolution,
                duplicate_key_fields=duplicate_key_fields,
                default_values=default_values,
                reconciliation_field=reconciliation_field,
            )
            document_creator.attach_source_file(doc.attachment_id, record)
    except REVIEW_ERRORS as exc:
        doc.invalidate_recordset()
        doc.resolution_notes = _review_notes(resolution, exc)
        _checkpoint(doc, "needs_review")
        return
    confirm_notes = []
    if rule.confirm_method and not resolution.needs_review:
        confirm_notes = _confirm(record, rule.confirm_method)
    doc.write(
        {
            "res_reference": f"{record._name},{record.id}",
            "resolution_notes": "\n".join(resolution.notes + confirm_notes),
        }
    )
    _checkpoint(
        doc, "needs_review" if resolution.needs_review or confirm_notes else "completed"
    )


def _confirm(record: Any, method: str) -> list[str]:
    """Run the rule's confirm method on the draft. Returns a note when it failed, and
    nothing when it worked.
    """
    try:
        with record.env.cr.savepoint():
            getattr(record, method)()
    except Exception as exc:
        return [
            f"{method} failed ({type(exc).__name__}: {exc}). The record was left as a "
            f"draft."
        ]
    return []


def _import_env(doc: Any, settings: Any) -> Any:
    """The environment the target records are created in: the import user, in the
    document's company.
    """
    user = settings.import_user
    company = doc.company_id or user.company_id
    return doc.env(
        user=user.id, context={**doc.env.context, "allowed_company_ids": company.ids}
    )


def _fill_content_hash(doc: Any) -> None:
    """Copy the source attachment's checksum onto the document when the document has
    none.
    """
    if not doc.content_hash:
        doc.content_hash = doc.attachment_id.checksum or False


def _raise_if_file_duplicate(doc: Any) -> None:
    """Raise DuplicateDocumentError when another document already created a live record
    from this file.

    The other document must share the checksum, be Completed or Needs Review, and name a
    created record that still exists and is not cancelled. It runs under the file lock,
    so a job that finished first is visible.
    """
    if not doc.content_hash:
        return
    earlier = doc.search(
        [
            ("content_hash", "=", doc.content_hash),
            ("id", "!=", doc.id),
            ("state", "in", FILE_DUPLICATE_STATUSES),
            ("res_reference", "!=", False),
        ],
        order="create_date asc, id asc",
    )
    for row in earlier:
        if _is_live_document(row.res_reference):
            raise document_creator.DuplicateDocumentError(
                f"This file was already processed by {row.display_name}, which created "
                f"{row.res_reference._name} {row.res_reference.display_name}."
            )


def _is_live_document(record: Any) -> bool:
    """True when the record exists and is not cancelled. Only a model with a cancel
    state can be cancelled.
    """
    record = record.sudo().exists()
    if not record:
        return False
    return not ("state" in record._fields and record.state == "cancel")


def _review_notes(resolution: Resolution | None, exc: Exception) -> str:
    """Notes for an attempt that was rolled back.

    Records created inside the savepoint no longer exist after the rollback, so the note
    names them as rolled back. The resolver's own notes are kept, because they explain
    the review.
    """
    notes = list(resolution.notes) if resolution else []
    if resolution and resolution.created:
        created = ", ".join(
            f"{doctype} #{name}" for doctype, name in resolution.created
        )
        notes.append(f"Rolled back, so these records were not kept: {created}.")
    notes.append(_exception_text(exc))
    return "\n".join(notes)


def _exception_text(exc: Exception) -> str:
    if isinstance(exc, pg_errors.NotNullViolation):
        column = getattr(exc.diag, "column_name", None) or "a required field"
        return f"No value for {column}, which the record requires."
    if isinstance(exc, ValidationError):
        return exc.args[0] if exc.args else str(exc)
    return str(exc)


def _record_failure(
    doc: Any, exc: Exception, *, retry: bool, attempt: int | None = None
) -> None:
    """Roll back uncommitted work and record Failed with a sanitized traceback.

    A LlamaTransientError or LockTimeoutError gets one automatic retry while retry_count
    is 0. The new job is queued in the same transaction, so it exists only once the
    Failed state and the new retry_count are stored. A job whose attempt is no longer
    current, and a document whose record already exists, keep the state they have. Never
    raises.
    """
    error_text = sanitize_traceback(
        "".join(traceback.format_exception(exc)), _configured_secrets(doc.env)
    )
    try:
        _rollback(doc.env)
        if (
            attempt is not None and (doc.retry_count or 0) != attempt
        ) or doc.res_reference:
            _log(doc, "failed", error=type(exc).__name__, outcome="stored state kept")
            return
        can_retry = retry and (doc.retry_count or 0) < MAX_AUTO_RETRIES
        # A remote job that is still running is kept, and the retry waits for it from
        # the start of its clock.
        values = {"remote_job_started_at": False}
        if can_retry:
            values["retry_count"] = (doc.retry_count or 0) + 1
        doc.write(values)
        _set_status(doc, "failed", error=error_text)
        if can_retry:
            enqueue_processing(doc, attempt=doc.retry_count, eta=RETRY_DELAY_S)
        _commit(doc.env)
        _log(doc, "failed", error=type(exc).__name__, retried=can_retry)
    except Exception as save_exc:
        # The save failed, so nothing from it may stay open when the caller's locks are
        # released.
        try:
            _rollback(doc.env)
        except Exception:
            # A dead connection has no open transaction left to discard.
            _logger.debug("rollback after a failed failure record", exc_info=True)
        _log(
            doc,
            "failed",
            error=type(exc).__name__,
            record_error=type(save_exc).__name__,
        )


def fail_stale_logs(env: Any) -> int:
    """Scheduled sweep (ir_cron_data.xml). Return the number of documents it failed.

    A document in progress that has not changed for STALE_AFTER_S, and whose queue job
    is no longer waiting or running, is set to Failed. That makes it retryable, and it
    no longer blocks a new document for its file. This covers a job that failed outside
    the pipeline's own handling, and a Queued document whose job was never created. A
    document whose job is still queued or running is left alone, because a long queue is
    not a failure.
    """
    cutoff = fields.Datetime.now() - timedelta(seconds=STALE_AFTER_S)
    candidates = env[DOCUMENT_MODEL].search(
        [("state", "in", IN_PROGRESS_STATUSES), ("write_date", "<", cutoff)]
    )
    failed = 0
    for doc in candidates:
        if _has_live_job(doc):
            continue
        doc.write({"state": "failed", "error_traceback": STALE_MESSAGE})
        _log(doc, "failed", error="StaleLog")
        failed += 1
    return failed


def _has_live_job(doc: Any) -> bool:
    return bool(
        doc.env["queue.job"]
        .sudo()
        .search_count(
            [
                ("identity_key", "=", _job_id(doc.id, doc.retry_count or 0)),
                ("state", "in", LIVE_JOB_STATES),
            ],
            limit=1,
        )
    )


def _set_status(doc: Any, status: str, *, error: str | None = None) -> None:
    """Store the state and, when given, the error text. The caller commits."""
    values: dict[str, Any] = {"state": status}
    if error is not None:
        values["error_traceback"] = error
    doc.write(values)


def _checkpoint(doc: Any, status: str, *, error: str | None = None) -> None:
    """Store the status (and error text, when given), then commit."""
    _set_status(doc, status, error=error)
    _commit(doc.env)
    _log(doc, "checkpoint", status=status)


def _is_inline_image(doc: Any) -> bool:
    """True for a small image (png, jpg, jpeg or gif under 15 KB), or when the email
    body shows the attachment.

    An image the email body shows inline (a logo, a signature) is part of the email, not
    a document sent with it. The mail gateway rewrites such an image's Content-Id into a
    /web/image/<id> link in the posted message.
    """
    attachment = doc.attachment_id
    if is_small_image(attachment.name, attachment.file_size):
        return True
    message = doc.source_message_id
    return bool(
        message and message.body and f"/web/image/{attachment.id}" in str(message.body)
    )


def _classification_is_reusable(doc: Any, settings: Any) -> bool:
    """A stored classification is reused only when it names a rule and meets the minimum
    confidence.

    A low-confidence result stays stored for audit, but the next run classifies again.
    """
    if not doc.rule_id or not doc.classification_confidence:
        return False
    return doc.classification_confidence >= settings.min_classification_confidence


def _classification_rules(settings: Any) -> list[llama_client.Rule]:
    # Classified by rule code, not by model: one model can take more than one kind of
    # document.
    return [
        llama_client.Rule(doctype=row.code, description=row.classification_description)
        for row in settings.doctype_rules
    ]


def _rule_for(settings: Any, code: str | None) -> Any | None:
    return next((row for row in settings.doctype_rules if row.code == code), None)


def _uploaded_file_id(doc: Any, api_key: str) -> str:
    """The LlamaCloud file id of the document's attachment. Uploads it, and commits the
    id, the first time.
    """
    if not doc.llama_file_id:
        attachment = doc.attachment_id.sudo()
        # The filestore names files by checksum, without an extension. LlamaCloud reads
        # the type from the file name, so the content is uploaded from a copy that
        # carries the attachment's name.
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, _safe_file_name(attachment.name))
            with open(path, "wb") as handle:
                handle.write(attachment.raw or b"")
            doc.llama_file_id = llama_client.upload(
                api_key,
                path,
                external_file_id=f"{_database_uuid(doc.env)}:ir.attachment:{attachment.id}",
            )
        _checkpoint(doc, doc.state)
    return doc.llama_file_id


def _safe_file_name(name: str | None) -> str:
    """The attachment name without any folder part, or a placeholder when nothing is
    left.
    """
    return os.path.basename((name or "").replace("\\", "/")).strip() or "document"


# TypeVar, not PEP 695 type parameters: Odoo 18 runs on Python 3.10 and later.
def _poll_job(
    doc: Any, fieldname: str, timeout_s: int, poll: Callable[[], T | None]
) -> T:
    """Read the remote job once. Postpone the queue job while it runs, and give up after
    timeout_s.

    When the remote job failed, was cancelled or is gone, its id is forgotten and the
    error re-raised, so Retry starts a new job instead of waiting on a dead one. A
    timeout keeps the id, so the retry waits for the same job.
    """
    try:
        result = poll()
    except llama_client.LlamaPermanentError:
        doc.write({fieldname: False, "remote_job_started_at": False})
        _commit(doc.env)
        raise
    if result is not None:
        return result
    if not doc.remote_job_started_at:
        # A retry that waits for a job started by an earlier attempt starts the clock
        # again.
        doc.remote_job_started_at = fields.Datetime.now()
        _commit(doc.env)
    elapsed = (fields.Datetime.now() - doc.remote_job_started_at).total_seconds()
    if elapsed >= timeout_s:
        raise llama_client.LlamaTransientError(
            f"{fieldname[:-7]} job still running after {timeout_s} s"
        )
    raise RetryableJobError(
        "LlamaCloud job still running", seconds=POLL_INTERVAL_S, ignore_retry=True
    )


def _database_uuid(env: Any) -> str:
    return env["ir.config_parameter"].sudo().get_param("database.uuid") or env.cr.dbname


def get_settings(env: Any) -> Any:
    """The settings and rules the pipeline reads, with the Frappe attribute names."""
    params = env["ir.config_parameter"].sudo()
    prefix = "llamaindex_document_import."
    user_id = int(params.get_param(prefix + "import_user_id") or 0)
    rules = env["llamaindex.rule"].sudo().search([])
    matches = env["llamaindex.entity.match"].sudo().search([])
    return SimpleNamespace(
        enabled=params.get_param(prefix + "enabled") == "True",
        api_key=params.get_param(prefix + "api_key") or "",
        allowed_extensions=params.get_param(prefix + "allowed_extensions") or "",
        min_classification_confidence=float(
            params.get_param(prefix + "min_classification_confidence") or 0.8
        ),
        fuzzy_match_threshold=int(
            params.get_param(prefix + "fuzzy_match_threshold") or 85
        ),
        import_user=env["res.users"].sudo().browse(user_id).exists()
        if user_id
        else None,
        doctype_rules=[rule._pipeline_values() for rule in rules],
        entity_matches=[match._pipeline_values() for match in matches],
        rule=None,
    )


def _configured_secrets(env: Any) -> tuple[str, ...]:
    """The configured LlamaCloud key, so that it can be removed from stored text. Empty
    if unavailable.
    """
    try:
        key = (
            env["ir.config_parameter"]
            .sudo()
            .get_param("llamaindex_document_import.api_key")
        )
    except Exception:
        return ()
    return (key,) if key else ()


def _log(doc: Any, stage: str, **fields_: object) -> None:
    """Write one structured line. It carries the document id and metadata only, never
    payloads.
    """
    details = "".join(f" {key}={value}" for key, value in fields_.items())
    _logger.info("document=%s stage=%s%s", doc.id, stage, details)
