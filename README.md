<!-- odoo-nix:begin header -->

<div align="center">

<img src="base_import_pdf_by_template_engine/static/description/icon.svg" width="80" alt="">

# Avunu EDI addons

Turn PDFs, emails and printed documents into Odoo records

[![CI](https://github.com/Avunu/edi-addons/actions/workflows/ci.yml/badge.svg?branch=18.0)](https://github.com/Avunu/edi-addons/actions/workflows/ci.yml)
[![License: AGPL-3](https://img.shields.io/badge/license-AGPL--3-blue)](LICENSE)
[![Odoo 18.0](https://img.shields.io/badge/Odoo-18.0-blue)](https://github.com/odoo/odoo/tree/18.0)
[![Documentation](https://img.shields.io/badge/docs-docs.avunu.net-blue)](https://docs.avunu.net/edi-addons/)

</div>

<!-- odoo-nix:end header -->

## Overview

There are two ways to import a document here:

- **By template.** These addons extend OCA's `base_import_pdf_by_template`: a template of patterns reads the document, with a live preview while you write it. Every one of them builds on `base_import_pdf_by_template_engine`.
- **With LlamaCloud.** `llamaindex_document_import` classifies and extracts each document, so there is no template to write per vendor.

<!-- odoo-nix:begin addons -->

## Addons

### [Base Import Pdf by Template - Engine](base_import_pdf_by_template_engine/README.md)

`base_import_pdf_by_template_engine`

Two small extension points on `base_import_pdf_by_template`'s models, factored out so a
third-party module can plug in a different pattern language (JSONPath, ...) or build
tooling around pattern matching (a live preview, ...) without overriding - and
duplicating - whole methods from the base module.

### [EDI Import Router](edi_import_router/README.md)

`edi_import_router`

One inbox for documents that reach Odoo by email or by printer. TypeSafe decides which
`edi.exchange.type` each one is, and the document is filed under it like any other EDI
input. Users never see TypeSafe named: the chatter notes, review reasons and labels say
what Odoo decided ("Odoo is not confident enough (62%)").

### [EDI Purchase Order Import](edi_purchase_order_import/README.md)

`edi_purchase_order_import`

Confirms a purchase order as soon as an inbound EDI or email document of
`import_from_email` creates it, and tells a chosen group that it arrived.

### [Import Create Missing](import_create_missing/README.md)

`import_create_missing`

Adds a **Create New Document if Not Found** checkbox to a
`base.import.pdf.template.line`, and a **New Document Values** table that appears once
it's checked. When this line's search (Search field / Search subfield) misses, instead
of leaving the line unresolved (the base module's own behaviour: fall back to
`Fixed value`/`default_value`, or the raw extracted text), the missing document is
created and linked - filled in from the New Document Values table.

### [Import Create Missing - Xberg Bridge](import_create_missing_xberg/README.md)

`import_create_missing_xberg`

Adds a **JSONPath** field to `import_create_missing`'s New Document Values rows (and,
recursively, to a nested one2many field's own Row Values rows), on a line whose template
uses the `xberg` extraction mode - the same idea as `import_via_xberg`'s own
`xberg_jsonpath` on the line itself, applied to each row instead.

### [Import From Email](import_from_email/README.md)

`import_from_email`

Lets an inbound email drive `base_import_pdf_by_template` through the EDI framework's
exchange records, instead of only a manually uploaded PDF, for as many senders and
target document types as you configure.

### [Import Preview](import_preview/README.md)

`import_preview`

A persistent reference sample per `base_import_pdf_by_template` template, and a live
preview of what each line's pattern actually matches while you edit it - directly in the
line dialog, without uploading a file or leaving the form.

### [Import via Xberg](import_via_xberg/README.md)

`import_via_xberg`

Adds an `xberg` extraction mode to `base_import_pdf_by_template`, backed by the `xberg`
Python library (the `xberg` PyPI package - prebuilt wheels, no Rust toolchain or Nix
build required), and an optional JSONPath pre-filter on template lines for templates
using that mode.

### [LlamaIndex Document Import](llamaindex_document_import/README.md)

`llamaindex_document_import`

Turns each document sent to one email address into a draft Odoo record. LlamaCloud
classifies the document against a list of rules, extracts the fields of the model the
matching rule names, and the module matches what was extracted to existing records
before it creates the draft. A clean draft can be confirmed straight away.

### [Purchase LlamaIndex Import](purchase_llamaindex_import/README.md)

`purchase_llamaindex_import`

Tells people about a purchase order that `llamaindex_document_import` created from a
vendor's order confirmation, and answers the shop mailbox that forwarded the vendor's
email. Also provides the one shared way to post notices about such an order
(`purchase.order._edi_post_notice()`), reused by other modules such as
`repair_purchase_order_match`.

<!-- odoo-nix:end addons -->

<!-- odoo-nix:begin installation -->

## Installation

In a project built with [odoo-nix](https://github.com/Avunu/odoo-nix):

```sh
odoo module add Avunu/edi-addons 18.0-release
```

Anywhere else, clone the repository and add it to your `addons_path`:

```sh
git clone --branch 18.0-release https://github.com/Avunu/edi-addons.git
```

Each addon is also a zip and a wheel on the [releases page](https://github.com/Avunu/edi-addons/releases).

The addons build on others from [OCA/edi](https://github.com/OCA/edi), [OCA/edi-framework](https://github.com/OCA/edi-framework) and [OCA/queue](https://github.com/OCA/queue). Each addon's `__manifest__.py` lists what it needs.

<!-- odoo-nix:end installation -->

<!-- odoo-nix:begin support -->

## Support

- Documentation: [docs.avunu.net/edi-addons/](https://docs.avunu.net/edi-addons/)
- Bug reports and questions: [GitHub issues](https://github.com/Avunu/edi-addons/issues)
- E-mail: <mail@avu.nu>

<!-- odoo-nix:end support -->

<!-- odoo-nix:begin development -->

## Development

```sh
direnv allow         # or: nix develop --no-pure-eval
devenv up            # PostgreSQL, Odoo and Mailpit
odoo db provision    # a database with every addon here installed
odoo test base_import_pdf_by_template_engine
```

Pull requests go to `18.0`. The managed files, checks and release flow are described in the [standards documentation](https://docs.avunu.net/odoo-nix/docs/standards/).

<!-- odoo-nix:end development -->

## Third-party material

`import_preview` includes `microlighter` 2.1.0 (MIT) in `static/lib/microlighter/`, with its license beside it.

<!-- odoo-nix:begin license -->

## License

AGPL-3, Copyright (c) Avunu LLC → [LICENSE](LICENSE)

<!-- odoo-nix:end license -->
