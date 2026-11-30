/* Copyright 2026 Avunu LLC (avu.nu)
 * License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html). */
import {FileUploader} from "@web/views/fields/file_handler";
import {ListController} from "@web/views/list/list_controller";
import {_t} from "@web/core/l10n/translation";
import {listView} from "@web/views/list/list_view";
import {registry} from "@web/core/registry";
import {useService} from "@web/core/utils/hooks";

/**
 * The document list, with an Upload button. Each file becomes an attachment linked to
 * no document (res_id 0), as the printer sends it, and the server turns each one into
 * a queued document.
 */
export class LlamaindexUploadListController extends ListController {
    static components = {...ListController.components, FileUploader};

    setup() {
        super.setup();
        this.orm = useService("orm");
        this.notification = useService("notification");
    }

    async onFileUploaded(file) {
        await this.orm.create("ir.attachment", [
            {
                name: file.name,
                mimetype: file.type,
                datas: file.data,
                res_model: "llamaindex.document",
                res_id: 0,
            },
        ]);
    }

    async onUploadComplete() {
        this.notification.add(_t("The files are queued for import."), {
            type: "success",
        });
        await this.model.load();
    }
}

export const llamaindexUploadListView = {
    ...listView,
    Controller: LlamaindexUploadListController,
    buttonTemplate: "llamaindex_document_import.UploadListView.Buttons",
};

registry
    .category("views")
    .add("llamaindex_document_upload_list", llamaindexUploadListView);
