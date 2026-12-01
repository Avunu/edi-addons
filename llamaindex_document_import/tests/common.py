# Copyright 2026 Avunu LLC (avu.nu)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
from types import SimpleNamespace

from odoo_test_helper import FakeModelLoader

from odoo.tests import TransactionCase

ORDER = "llamaindex.test.order"
LINE = "llamaindex.test.order.line"


class FakeOrderCase(TransactionCase):
    """Loads the test order models, and gives a settings object with the pipeline's
    attribute names.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        cls.loader = FakeModelLoader(cls.env, cls.__module__)
        cls.loader.backup_registry()
        from .fake_models import (
            LlamaindexTestOrder,
            LlamaindexTestOrderLine,
            ResPartnerCategory,
        )

        cls.loader.update_registry(
            (LlamaindexTestOrder, LlamaindexTestOrderLine, ResPartnerCategory)
        )

    @classmethod
    def tearDownClass(cls):
        cls.loader.restore_registry()
        super().tearDownClass()

    def settings(self, entity_matches=(), rule=None, fuzzy_match_threshold=85):
        return SimpleNamespace(
            entity_matches=[SimpleNamespace(**match) for match in entity_matches],
            fuzzy_match_threshold=fuzzy_match_threshold,
            rule=rule,
        )
