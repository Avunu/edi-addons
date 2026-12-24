# Copyright 2026 Avunu LLC (avu.nu)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""Background pipeline for one llamaindex.document.

The stages, the checkpoints, the locks and the failure and retry rules are
llamaindex_edi.pipeline's, shared with the Frappe app. OdooPipelineBackend is how they
reach this database.

One queue job per attempt runs the stages. Its job function allows commits
(data/queue_job_data.xml), so the job has a cursor of its own and commits a checkpoint
after each paid step. While a LlamaCloud job is still running, the queue job is
postponed with RetryableJobError(ignore_retry=True) and runs again a few seconds later.
Nothing is held while it waits: the remote job id is committed, and the next run reads
the same job.

Only this module opens and releases the savepoint the create stage runs in. Stage 5
takes two advisory locks as the first statements of a new transaction and holds them
until the final commit: one per source file checksum, then one per target model.
"""

import logging
import os
import tempfile
import traceback
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

from llamaindex_edi import client as llama_client
from llamaindex_edi import pipeline
from llamaindex_edi.files import is_small_image
from llamaindex_edi.pipeline import CLASSIFY_TIMEOUT_S, EXTRACT_TIMEOUT_S
from llamaindex_edi.values import parse_duplicate_key_fields
from psycopg2 import errors as pg_errors

from odoo import fields
from odoo.exceptions import ValidationError

from odoo.addons.queue_job.exception import RetryableJobError

from . import document_creator, locks
from .entity_resolver import OdooResolverBackend, Resolution

_logger = logging.getLogger(__name__)

DOCUMENT_MODEL = "llamaindex.document"
CHANNEL = "root.llamaindex"
# How soon a postponed job reads a running LlamaCloud job again.
POLL_INTERVAL_S = 5
# How soon the automatic retry of a transient failure runs.
RETRY_DELAY_S = 60
# A document whose job is gone and that has not changed for this long is not being
# worked on.
STALE_AFTER_S = 2 * (CLASSIFY_TIMEOUT_S + EXTRACT_TIMEOUT_S)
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
    document_creator.DraftReviewError,
    document_creator.TotalsMismatchError,
    pg_errors.NotNullViolation,
)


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
    """llamaindex_edi.pipeline.process for one document.

    Never raises, except the postponement while LlamaCloud works, so queue_job does not
    run the job again.
    """
    pipeline.process(OdooPipelineBackend(doc.env), doc, attempt)


def fail_stale_logs(env: Any) -> int:
    """Scheduled sweep (ir_cron_data.xml): llamaindex_edi.pipeline.fail_stale_documents.

    A document in progress that has not changed for STALE_AFTER_S, and whose queue job
    is no longer waiting or running, is set to Failed.
    """
    return pipeline.fail_stale_documents(OdooPipelineBackend(env))


class OdooPipelineBackend:
    """The llamaindex.document records of env, as
    llamaindex_edi.pipeline.PipelineBackend reads and writes them.
    """

    # Classified by rule code, not by model: one model can take more than one kind of
    # document.
    rule_key: str = "code"
    review_errors: tuple[type[BaseException], ...] = REVIEW_ERRORS
    retry_errors: tuple[type[BaseException], ...] = (locks.LockTimeoutError,)
    postpone_errors: tuple[type[BaseException], ...] = (RetryableJobError,)

    def __init__(self, env: Any) -> None:
        self.env = env

    def settings(self) -> Any:
        return get_settings(self.env)

    def api_key(self, settings: Any) -> str:
        return settings.api_key

    def message(self, code: str, doc: Any, **params: Any) -> str:
        if code == "rule_missing":
            return f"The rule {doc.rule_id.display_name} is archived or deleted."
        return {
            "disabled": DISABLED_MESSAGE,
            "no_api_key": NO_API_KEY_MESSAGE,
            "no_rules": NO_RULES_MESSAGE,
            "stale": STALE_MESSAGE,
        }[code]

    def secrets(self) -> tuple[str, ...]:
        return _configured_secrets(self.env)

    def log(self, doc: Any, stage: str, **fields_: object) -> None:
        _log(doc, stage, **fields_)

    def check(self, doc: Any, settings: Any) -> str | None:
        if not doc.attachment_id:
            return NO_SOURCE_MESSAGE
        if not settings.import_user:
            return NO_IMPORT_USER_MESSAGE
        return None

    def created(self, doc: Any) -> bool:
        return bool(doc.res_reference)

    def detected_key(self, doc: Any) -> str | None:
        return doc.rule_id.code or None

    def set_detected(self, doc: Any, key: str | None, rule: Any) -> None:
        doc.rule_id = rule.id if rule else False

    def set_status(self, doc: Any, status: str, *, error: str | None = None) -> None:
        """Store the state and, when given, the error text. A failed document has no
        LlamaCloud job clock running: the retry waits for a kept job from the start of
        its clock.

        The import's last state, Completed or Needs Review with a record created, calls
        the record's _llamaindex_imported().
        """
        values: dict[str, Any] = {"state": status}
        if error is not None:
            values["error_traceback"] = error
        if status == pipeline.FAILED:
            values["remote_job_started_at"] = False
        doc.write(values)
        if status in (pipeline.COMPLETED, pipeline.NEEDS_REVIEW) and doc.res_reference:
            _after_import(doc)

    def set_created(self, doc: Any, target_doctype: str, record: Any) -> None:
        doc.res_reference = f"{record._name},{record.id}"

    def commit(self, doc: Any) -> None:
        _commit(doc.env)

    def rollback(self, doc: Any) -> Any:
        _rollback(doc.env)
        return doc

    def enqueue_retry(self, doc: Any, attempt: int) -> None:
        enqueue_processing(doc, attempt=attempt, eta=RETRY_DELAY_S)

    def is_inline_image(self, doc: Any) -> bool:
        """True for a small image, or when the email body shows the attachment.

        An image the email body shows inline (a logo, a signature) is part of the email,
        not a document sent with it. The mail gateway rewrites such an image's
        Content-Id into a /web/image/<id> link in the posted message.
        """
        attachment = doc.attachment_id
        if is_small_image(attachment.name, attachment.file_size):
            return True
        message = doc.source_message_id
        return bool(
            message
            and message.body
            and f"/web/image/{attachment.id}" in str(message.body)
        )

    def scope(self, doc: Any) -> str:
        return f"{_database_uuid(doc.env)}:{doc.id}"

    def upload(self, doc: Any, api_key: str) -> str:
        """Upload a copy of the attachment that carries its name.

        The filestore names files by checksum, without an extension, and LlamaCloud
        reads the type from the file name.

        LlamaCloud refuses (HTTP 400) an external id that a file it still holds has, and
        it holds a file for days, so each upload gets an id of its own: a retry uploads
        the attachment again.
        """
        attachment = doc.attachment_id.sudo()
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, _safe_file_name(attachment.name))
            with open(path, "wb") as handle:
                handle.write(attachment.raw or b"")
            return llama_client.upload(
                api_key,
                path,
                external_file_id=(
                    f"{_database_uuid(doc.env)}:ir.attachment:{attachment.id}"
                    f":{uuid.uuid4().hex}"
                ),
            )

    def source_hash(self, doc: Any) -> str | None:
        return doc.attachment_id.checksum or None

    def wait(
        self, doc: Any, kind: str, api_key: str, job_id: str, timeout_s: int
    ) -> Any:
        """Read the remote job once. Postpone the queue job while it runs, and give up
        after timeout_s, counted from the first read.
        """
        poll = (
            llama_client.poll_classify
            if kind == "classify"
            else llama_client.poll_extract
        )
        result = poll(api_key, job_id)
        if result is not None:
            doc.remote_job_started_at = False
            return result
        if not doc.remote_job_started_at:
            doc.remote_job_started_at = fields.Datetime.now()
            _commit(doc.env)
        elapsed = (fields.Datetime.now() - doc.remote_job_started_at).total_seconds()
        if elapsed >= timeout_s:
            raise llama_client.LlamaTransientError(
                f"{kind} job still running after {timeout_s} s"
            )
        raise RetryableJobError(
            "LlamaCloud job still running", seconds=POLL_INTERVAL_S, ignore_retry=True
        )

    def forget_job(self, doc: Any, fieldname: str) -> None:
        doc.write({fieldname: False, "remote_job_started_at": False})
        _commit(doc.env)

    def target_backend(self, doc: Any, settings: Any) -> OdooResolverBackend:
        """The import user, in the document's company."""
        user = settings.import_user
        company = doc.company_id or user.company_id
        return OdooResolverBackend(
            doc.env(
                user=user.id,
                context={**doc.env.context, "allowed_company_ids": company.ids},
            )
        )

    @contextmanager
    def lock(self, key: str) -> Generator[None]:
        with locks.create_lock(self.env.cr, key):
            yield

    @contextmanager
    def savepoint(self, doc: Any) -> Generator[None]:
        try:
            with doc.env.cr.savepoint():
                yield
        except Exception:
            doc.invalidate_recordset()
            raise

    def check_file_duplicate(self, doc: Any) -> None:
        """Raise DuplicateDocumentError when another document already created a live
        record from this file.
        """
        if not doc.content_hash:
            return
        earlier = doc.search(
            [
                ("content_hash", "=", doc.content_hash),
                ("id", "!=", doc.id),
                ("state", "in", pipeline.FILE_DUPLICATE_STATUSES),
                ("res_reference", "!=", False),
            ],
            order="create_date asc, id asc",
        )
        for row in earlier:
            if _is_live_document(row.res_reference):
                raise document_creator.DuplicateDocumentError(
                    f"This file was already processed by {row.display_name}, which "
                    f"created {row.res_reference._name} "
                    f"{row.res_reference.display_name}."
                )

    def sender_email(self, doc: Any) -> str | None:
        return doc._llamaindex_sender()

    def draft_settings(self, rule: Any) -> dict[str, Any]:
        """The create_draft_document keywords from the rule. Raises ValidationError for
        unreadable default values.
        """
        return {
            "duplicate_key_fields": parse_duplicate_key_fields(
                rule.duplicate_key_fields
            ),
            "default_values": document_creator.parse_default_values(
                self.env, rule.default_values
            ),
            "reconciliation_field": rule.reconciliation_field or None,
        }

    def insert_draft(
        self,
        doc: Any,
        target: Any,
        rule: Any,
        draft_settings: dict[str, Any],
        data: dict[str, Any],
        resolution: Resolution,
    ) -> Any:
        record = document_creator.create_draft_document(
            target.env, rule.target_doctype, data, resolution, **draft_settings
        )
        document_creator.attach_source_file(doc.attachment_id, record)
        return record

    def confirm(self, record: Any, method: str) -> list[str]:
        try:
            with record.env.cr.savepoint():
                getattr(record, method)()
        except Exception as exc:
            return [
                f"{method} failed ({type(exc).__name__}: {exc}). The record was left "
                f"as a draft."
            ]
        return []

    def rolled_back_label(self, doctype: str, record_id: Any) -> str:
        return f"{doctype} #{record_id}"

    def error_text(self, exc: BaseException) -> str:
        if isinstance(exc, pg_errors.NotNullViolation):
            column = getattr(exc.diag, "column_name", None) or "a required field"
            return f"No value for {column}, which the record requires."
        if isinstance(exc, ValidationError):
            return exc.args[0] if exc.args else str(exc)
        return str(exc)

    def stale_documents(self) -> Any:
        cutoff = fields.Datetime.now() - timedelta(seconds=STALE_AFTER_S)
        return self.env[DOCUMENT_MODEL].search(
            [
                ("state", "in", pipeline.IN_PROGRESS_STATUSES),
                ("write_date", "<", cutoff),
            ]
        )

    def job_is_live(self, doc: Any) -> bool:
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

    def fail_if_stale(self, doc: Any, message: str) -> bool:
        """The cron commits."""
        self.set_status(doc, pipeline.FAILED, error=message)
        return True


def _after_import(doc: Any) -> None:
    """The created record's _llamaindex_imported(), in a savepoint. A failure is
    logged and rolled back: the import keeps its record and state.
    """
    record = doc.res_reference
    try:
        with doc.env.cr.savepoint():
            record._llamaindex_imported(doc)
    except Exception:
        _logger.warning(
            "llamaindex: after-import step of %s failed on %s,%s\n%s",
            doc.display_name,
            record._name,
            record.id,
            pipeline.sanitize_traceback(
                traceback.format_exc(), _configured_secrets(doc.env)
            ),
        )


def _is_live_document(record: Any) -> bool:
    """True when the record exists and is not cancelled. Only a model with a cancel
    state can be cancelled.
    """
    record = record.sudo().exists()
    if not record:
        return False
    return not ("state" in record._fields and record.state == "cancel")


def _safe_file_name(name: str | None) -> str:
    """The attachment name without any folder part, or a placeholder when nothing is
    left.
    """
    return os.path.basename((name or "").replace("\\", "/")).strip() or "document"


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
