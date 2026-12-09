# Copyright 2026 Avunu LLC (avu.nu)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
{
    "name": "LlamaIndex Document Import",
    "summary": "Turn each document sent to one email address into a draft record: "
    "LlamaCloud classifies it, extracts its fields, and the matching rule "
    "names the model it becomes.",
    "version": "19.0.1.0.0",
    "category": "Productivity/Documents",
    "author": "Avunu LLC",
    "website": "https://github.com/Avunu/edi-addons",
    "license": "AGPL-3",
    "installable": True,
    "depends": [
        # mail.thread, mail.alias: the import address and the document's chatter
        "mail",
        # one background job per pipeline step
        "queue_job",
    ],
    "external_dependencies": {
        # Avunu/llamaindex-edi: the LlamaCloud client and the import's rules shared
        # with the Frappe app. It brings llama-cloud and rapidfuzz.
        "python": ["llamaindex-edi"],
    },
    "data": [
        "security/llamaindex_security.xml",
        "security/ir.model.access.csv",
        "data/ir_sequence_data.xml",
        "data/ir_config_parameter_data.xml",
        "data/mail_alias_data.xml",
        "data/queue_job_data.xml",
        "data/ir_cron_data.xml",
        "views/llamaindex_document_views.xml",
        "views/llamaindex_rule_views.xml",
        "views/llamaindex_entity_match_views.xml",
        "views/res_config_settings_views.xml",
        "views/llamaindex_menus.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "llamaindex_document_import/static/src/views/upload_list.js",
            "llamaindex_document_import/static/src/views/upload_list.xml",
        ],
        "web.assets_tests": [
            "llamaindex_document_import/static/tests/tours/*",
        ],
    },
}
