/* Copyright 2026 Avunu LLC (avu.nu)
 * License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html). */
import {registry} from "@web/core/registry";

registry.category("web_tour.tours").add("llamaindex_document_upload", {
    url: "/odoo/action-llamaindex_document_import.llamaindex_document_action",
    steps: () => [
        {
            content: "The document list has an Upload button.",
            trigger: ".o_list_view .o_llamaindex_upload",
        },
        {
            content: "Choose a file.",
            trigger: ".o_list_buttons .o_input_file:not(:visible)",
            run() {
                const transfer = new DataTransfer();
                transfer.items.add(
                    new File(["%PDF-1.4 tour"], "tour-upload.pdf", {
                        type: "application/pdf",
                    })
                );
                this.anchor.files = transfer.files;
                this.anchor.dispatchEvent(new Event("change", {bubbles: true}));
            },
        },
        {
            // The list opens on To Review, so the queued document is not listed.
            content: "The upload is confirmed.",
            trigger: ".o_notification:contains(queued for import)",
        },
    ],
});
