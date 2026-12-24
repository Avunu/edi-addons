# Copyright 2026 Avunu LLC (avu.nu)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""The pipeline, end to end, with LlamaCloud replaced by mocks. Commits are replaced
too: a test is one transaction.
"""

import json
from datetime import timedelta
from unittest import mock

from llamaindex_edi import client as llama_client
from llamaindex_edi.client import Classification, ExtractionResult

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tools import mute_logger

from odoo.addons.llamaindex_document_import.services import tasks
from odoo.addons.queue_job.exception import RetryableJobError
from odoo.addons.queue_job.tests.common import trap_jobs

from .common import ORDER, FakeOrderCase

PARAM = "llamaindex_document_import."
EXTRACTED = {
    "partner_id": "Acme",
    "reference": "SO-77",
    "amount_total": 10,
    "line_ids": [{"description": "Pads", "quantity": 2, "price": 5}],
}


@tagged("post_install", "-at_install")
class TestPipeline(FakeOrderCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        params = cls.env["ir.config_parameter"].sudo()
        params.set_param(PARAM + "enabled", "True")
        params.set_param(PARAM + "api_key", "test-key")
        # The superuser: the test models have no access rules for anyone else.
        params.set_param(
            PARAM + "import_user_id", str(cls.env.ref("base.user_root").id)
        )
        cls.partner = cls.env["res.partner"].create({"name": "Acme"})
        cls.rule = cls.env["llamaindex.rule"].create(
            {
                "name": "Order confirmation",
                "code": "order",
                "model_id": cls.env["ir.model"]._get_id(ORDER),
                "classification_description": "A vendor's order confirmation",
                "included_fields": "partner_id, reference, line_ids, description, "
                "quantity, price",
                "duplicate_key_fields": "partner_id, reference",
                "reconciliation_field": "amount_total",
                "confirm_method": "action_done",
            }
        )

    def setUp(self):
        super().setUp()
        self.doc = self._document()
        self.llama = {}
        for name, value in (
            ("upload", "dfl-1"),
            ("start_classify", "cls-1"),
            (
                "poll_classify",
                Classification(
                    doctype="order", confidence=0.95, reasoning="looks like one"
                ),
            ),
            ("start_extract", "ext-1"),
            (
                "poll_extract",
                ExtractionResult(data=EXTRACTED, raw_json=json.dumps(EXTRACTED)),
            ),
        ):
            patcher = mock.patch.object(tasks.llama_client, name, return_value=value)
            self.llama[name] = patcher.start()
            self.addCleanup(patcher.stop)
        for name in ("_commit", "_rollback"):
            patcher = mock.patch.object(
                tasks, name, side_effect=lambda env: env.flush_all()
            )
            patcher.start()
            self.addCleanup(patcher.stop)

    def _document(self, name="order.pdf", raw=b"%PDF-1.4 " + b"x" * 20000):
        doc = self.env["llamaindex.document"].create(
            {"email_from": "Acme <sales@acme.example>"}
        )
        attachment = self.env["ir.attachment"].create(
            {"name": name, "raw": raw, "res_model": doc._name, "res_id": doc.id}
        )
        doc.attachment_id = attachment
        return doc

    def _run(self, doc=None, attempt=0):
        doc = doc or self.doc
        with trap_jobs() as trap:
            doc._llamaindex_process(attempt)
        doc.invalidate_recordset()
        return trap

    def test_a_clean_document_becomes_a_confirmed_record(self):
        self._run()

        order = self.doc.res_reference
        self.assertEqual(self.doc.state, "completed")
        self.assertEqual(order._name, ORDER)
        self.assertEqual(
            (order.partner_id, order.reference, order.state),
            (self.partner, "SO-77", "done"),
        )
        self.assertEqual(order.amount_total, 10)
        self.assertEqual(self.doc.rule_id, self.rule)
        self.assertFalse(self.doc.classify_job_id or self.doc.extract_job_id)
        self.assertEqual(json.loads(self.doc.raw_extracted_json), EXTRACTED)
        copy = self.env["ir.attachment"].search(
            [("res_model", "=", ORDER), ("res_id", "=", order.id)]
        )
        self.assertEqual(copy.checksum, self.doc.attachment_id.checksum)
        self.llama["start_classify"].assert_called_once()
        self.assertEqual(
            self.llama["start_classify"].call_args.args[1],
            [llama_client.Rule("order", mock.ANY)],
        )
        self.assertEqual(
            self.llama["start_extract"].call_args.kwargs, {"tier": "agentic"}
        )

    def test_a_running_remote_job_postpones_the_queue_job_and_is_read_again(self):
        self.llama["poll_classify"].return_value = None

        # Not assertRaises: it rolls back a savepoint, and the committed job id is what
        # is checked.
        try:
            self.doc._llamaindex_process(0)
        except RetryableJobError as exc:
            self.assertTrue(exc.ignore_retry)
        else:
            self.fail("the queue job was not postponed")
        self.assertEqual(
            (self.doc.state, self.doc.classify_job_id), ("classifying", "cls-1")
        )
        self.llama["poll_classify"].return_value = Classification("order", 0.95, "")
        self._run()
        self.llama["start_classify"].assert_called_once()
        self.llama["upload"].assert_called_once()
        self.assertEqual(self.doc.state, "completed")

    def test_a_remote_job_running_past_its_limit_fails_and_retries_the_same_job(self):
        self.llama["poll_classify"].return_value = None
        self.doc.write(
            {
                "classify_job_id": "cls-old",
                "remote_job_started_at": fields.Datetime.now() - timedelta(hours=1),
            }
        )

        trap = self._run()

        self.assertEqual((self.doc.state, self.doc.retry_count), ("failed", 1))
        self.assertEqual(self.doc.classify_job_id, "cls-old")
        self.assertIn("still running", self.doc.error_traceback)
        trap.assert_jobs_count(1)
        self.assertEqual(
            trap.enqueued_jobs[0].identity_key, tasks._job_id(self.doc.id, 1)
        )

    def test_low_confidence_needs_review_and_extracts_nothing(self):
        self.llama["poll_classify"].return_value = Classification(
            "order", 0.4, "unsure"
        )

        self._run()

        self.assertEqual(self.doc.state, "needs_review")
        self.llama["start_extract"].assert_not_called()

    def test_a_failed_remote_job_is_forgotten(self):
        self.llama["poll_extract"].side_effect = llama_client.LlamaPermanentError(
            "extract job ended FAILED"
        )

        trap = self._run()

        self.assertEqual(self.doc.state, "failed")
        self.assertFalse(self.doc.extract_job_id)
        trap.assert_jobs_count(0)

    def test_a_transient_error_is_retried_once(self):
        self.llama["start_extract"].side_effect = llama_client.LlamaTransientError(
            "extract failed with HTTP 503"
        )

        trap = self._run()
        self.assertEqual((self.doc.state, self.doc.retry_count), ("failed", 1))
        trap.assert_jobs_count(1)

        trap = self._run(attempt=1)
        self.assertEqual((self.doc.state, self.doc.retry_count), ("failed", 1))
        trap.assert_jobs_count(0)
        # The paid classification was kept, so the retry did not classify again.
        self.llama["start_classify"].assert_called_once()

    def test_a_duplicate_needs_review_and_creates_nothing(self):
        self.env[ORDER].create({"partner_id": self.partner.id, "reference": "SO-77"})

        self._run()

        self.assertEqual(self.doc.state, "needs_review")
        self.assertFalse(self.doc.res_reference)
        self.assertIn("already exists", self.doc.resolution_notes)
        self.assertEqual(self.env[ORDER].search_count([("reference", "=", "SO-77")]), 1)

    def test_the_same_file_twice_is_a_duplicate(self):
        self._run()
        second = self._document(raw=self.doc.attachment_id.raw)
        self.env[ORDER].search([]).write({"reference": "changed"})

        self._run(second)

        self.assertEqual(second.state, "needs_review")
        self.assertIn(
            f"already processed by {self.doc.display_name}", second.resolution_notes
        )

    def test_an_unmatched_required_link_needs_review(self):
        data = dict(EXTRACTED, partner_id="Nobody")
        self.llama["poll_extract"].return_value = ExtractionResult(
            data, json.dumps(data)
        )

        # The empty partner reaches PostgreSQL as a NOT NULL violation, which Odoo logs
        # as an error before the pipeline turns it into a review.
        with mute_logger("odoo.sql_db"):
            self._run()

        self.assertEqual(self.doc.state, "needs_review")
        self.assertIn("no res.partner matches 'Nobody'", self.doc.resolution_notes)
        self.assertIn("partner_id", self.doc.resolution_notes)
        self.assertFalse(self.env[ORDER].search([("reference", "=", "SO-77")]))

    def test_a_flagged_draft_is_not_confirmed(self):
        data = dict(EXTRACTED, partner_id="ACME")
        self.env["llamaindex.entity.match"].create(
            {"model_id": self.env["ir.model"]._get_id("res.partner"), "fuzzy": True}
        )
        self.env["ir.config_parameter"].sudo().set_param(
            PARAM + "fuzzy_match_threshold", "60"
        )
        self.partner.name = "Acme Inc"
        self.llama["poll_extract"].return_value = ExtractionResult(
            data, json.dumps(data)
        )

        self._run()

        self.assertEqual(self.doc.state, "needs_review")
        self.assertEqual(self.doc.res_reference.state, "draft")

    def test_a_confirm_that_fails_leaves_the_draft_for_review(self):
        self.rule.confirm_method = "action_explode"

        self._run()

        self.assertEqual(self.doc.state, "needs_review")
        self.assertEqual(self.doc.res_reference.state, "draft")
        self.assertIn("action_explode failed", self.doc.resolution_notes)

    def test_the_created_record_hears_about_its_import(self):
        seen = []

        def imported(record, document):
            seen.append((record, document, document.state, record.state))

        with mock.patch.object(
            self.env.registry[ORDER], "_llamaindex_imported", imported, create=True
        ):
            self._run()
            review = self._document(raw=b"%PDF-1.4 " + b"y" * 20000)
            self.rule.confirm_method = "action_explode"
            self.env[ORDER].search([]).write({"reference": "changed"})
            self._run(review)

        order, reviewed = self.doc.res_reference, review.res_reference
        self.assertEqual(
            seen,
            [
                (order, self.doc, "completed", "done"),
                (reviewed, review, "needs_review", "draft"),
            ],
        )

    def test_a_document_without_a_record_calls_no_hook(self):
        self.env[ORDER].create({"partner_id": self.partner.id, "reference": "SO-77"})
        hook = mock.Mock()

        with mock.patch.object(
            self.env.registry[ORDER], "_llamaindex_imported", hook, create=True
        ):
            self._run()

        self.assertEqual(self.doc.state, "needs_review")
        hook.assert_not_called()

    def test_a_failing_hook_keeps_the_import(self):
        def explode(record, document):
            record.write({"reference": "overwritten"})
            raise ValueError("boom")

        with (
            mock.patch.object(
                self.env.registry[ORDER], "_llamaindex_imported", explode, create=True
            ),
            mute_logger(tasks.__name__),
        ):
            self._run()

        self.assertEqual(self.doc.state, "completed")
        # The hook's own writes were rolled back with its savepoint.
        self.assertEqual(self.doc.res_reference.reference, "SO-77")

    def test_a_superseded_attempt_does_nothing(self):
        self.doc.retry_count = 2

        self._run(attempt=1)

        self.assertEqual(self.doc.state, "queued")
        self.llama["upload"].assert_not_called()

    def test_a_small_image_is_ignored(self):
        doc = self._document(name="logo.png", raw=b"\x89PNG small")

        self._run(doc)

        self.assertEqual(doc.state, "ignored")

    def test_disabled_import_fails_the_document(self):
        self.env["ir.config_parameter"].sudo().set_param(PARAM + "enabled", False)

        self._run()

        self.assertEqual(self.doc.state, "failed")
        self.assertEqual(self.doc.error_traceback, tasks.DISABLED_MESSAGE)

    def test_retry_queues_a_new_attempt(self):
        self.doc.write(
            {
                "state": "failed",
                "llama_file_id": "dfl-old",
                "extract_job_id": "ext-running",
            }
        )

        with trap_jobs() as trap:
            self.doc.action_retry()

        self.assertEqual((self.doc.state, self.doc.retry_count), ("queued", 1))
        self.assertFalse(self.doc.llama_file_id)
        self.assertEqual(self.doc.extract_job_id, "ext-running")
        trap.assert_enqueued_job(
            self.doc._llamaindex_process,
            args=(1,),
            properties={"identity_key": tasks._job_id(self.doc.id, 1)},
        )

    def test_each_upload_has_an_external_id_of_its_own(self):
        # LlamaCloud refuses the external id of a file it still holds.
        backend = tasks.OdooPipelineBackend(self.env)
        with mock.patch.object(
            tasks.llama_client, "upload", return_value="dfl-1"
        ) as upload:
            backend.upload(self.doc, "test-key")
            backend.upload(self.doc, "test-key")

        first, second = (
            call.kwargs["external_file_id"] for call in upload.call_args_list
        )
        self.assertNotEqual(first, second)
        self.assertIn(f":ir.attachment:{self.doc.attachment_id.id}:", first)

    def test_retry_is_refused_once_a_record_exists(self):
        self._run()
        self.doc.state = "needs_review"

        with self.assertRaises(UserError):
            self.doc.action_retry()

    def test_stale_documents_without_a_job_are_failed(self):
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE llamaindex_document SET write_date = now() - interval '3 hours' "
            "WHERE id = %s",
            [self.doc.id],
        )
        self.doc.invalidate_recordset()

        self.assertEqual(tasks.fail_stale_logs(self.env), 1)
        self.assertEqual(self.doc.state, "failed")
