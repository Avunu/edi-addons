# Copyright 2026 Avunu LLC (avu.nu)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
from odoo.tests import HttpCase, tagged

from odoo.addons.queue_job.tests.common import trap_jobs


@tagged("post_install", "-at_install")
class TestUploadTour(HttpCase):
    def test_the_upload_button_queues_a_document(self):
        with trap_jobs() as trap:
            self.start_tour("/odoo", "llamaindex_document_upload", login="admin")

        document = self.env["llamaindex.document"].search(
            [("attachment_id.name", "=", "tour-upload.pdf")]
        )
        self.assertRecordValues(
            document,
            [
                {
                    "source": "upload",
                    "state": "queued",
                    "uploaded_by_id": self.env.ref("base.user_admin").id,
                }
            ],
        )
        trap.assert_jobs_count(1)
