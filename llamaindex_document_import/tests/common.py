# Copyright 2026 Avunu LLC (avu.nu)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
from types import SimpleNamespace

from odoo.orm.model_classes import add_to_registry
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
        from . import fake_models

        registry = cls.registry
        category = registry["res.partner.category"]
        cls.addClassCleanup(cls._restore_category, category._base_classes__)
        for model_def in (
            fake_models.LlamaindexTestOrder,
            fake_models.LlamaindexTestOrderLine,
            fake_models.ResPartnerCategory,
        ):
            add_to_registry(registry, model_def)
        names = [ORDER, LINE, "res.partner.category"]
        registry._setup_models__(cls.env.cr, names)
        registry.init_models(cls.env.cr, names, {"models_to_check": True})
        for name in (ORDER, LINE):
            cls.addClassCleanup(registry.__delitem__, name)

    @classmethod
    def _restore_category(cls, base_classes):
        cls.registry["res.partner.category"]._base_classes__ = base_classes
        cls.registry._setup_models__(cls.env.cr, ["res.partner.category"])

    def settings(self, entity_matches=(), rule=None, fuzzy_match_threshold=85):
        return SimpleNamespace(
            entity_matches=[SimpleNamespace(**match) for match in entity_matches],
            fuzzy_match_threshold=fuzzy_match_threshold,
            rule=rule,
        )
