# Copyright 2026 Avunu LLC (avu.nu)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
from odoo import api, models


class Base(models.AbstractModel):
    _inherit = "base"

    @api.model
    def _llamaindex_find(self, value, source):
        """Find the records an extracted value names, for a many2one of a document
        import.

        The entity resolver calls this on the comodel after the exact title and the
        identifier fields found nothing, and before the sender's partner, the fuzzy
        match and auto-create. Override it where a model has its own way to find a
        record, such as a vendor's product code. Return the matches; more than one is
        ambiguous and is left for review. Every match found here is flagged for review
        too.

        :param str value: the extracted value of the many2one
        :param dict source: every value extracted at the same level (the header, or the
        line), match keys included
        :return: a recordset of this model, empty when nothing matches
        """
        return self.browse()

    @api.model
    def _llamaindex_prepare_draft(self, vals, extracted):
        """Check or adjust the values a document import is about to create a record of
        this model with, and return notes for review.

        Called on the target model before the draft is created. Override it to drop
        lines that cannot be created, or to raise
        ``services.document_creator.DraftReviewError`` naming what is wrong: the import
        keeps its message as a note and leaves the document for review.
        Returned notes are added to the document's and flag it for review.

        :param dict vals: the values for create(); lines are one2many create commands
        :param dict extracted: the values LlamaCloud extracted
        :return: a list of notes, empty when there is nothing to review
        """
        return []

    def _llamaindex_imported(self, document):
        """Called on the record a document import created, once the document is
        Completed or Needs Review.

        The record is a draft, or confirmed when the rule's confirm method ran. Override
        it to follow up on an import, such as telling someone about it. It runs in a
        savepoint of the import's transaction, as the user that runs the import: an
        error is logged and rolled back, and the import keeps its record and state.

        :param document: the llamaindex.document that created this record
        """
        self.ensure_one()
