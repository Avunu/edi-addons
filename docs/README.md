---
title: "Avunu EDI addons"
description:
  "These modules form a document import pipeline: they extend the OCA
  base_import_pdf_by_template module from OCA/edi so that a PDF, an email body or a
  printed document can be turned into an Odoo record by a template of patterns, with a
  live preview while you write them."
---

These modules form a document import pipeline: they extend the OCA
`base_import_pdf_by_template` module from [OCA/edi](https://github.com/OCA/edi) so that
a PDF, an email body or a printed document can be turned into an Odoo record by a
template of patterns, with a live preview while you write them. Emailed and printed
documents come in through the EDI framework of
[OCA/edi-framework](https://github.com/OCA/edi-framework). They are Odoo 18.0 modules
built and maintained by [Avunu LLC](https://avunu.net) for our own client work,
published for anyone to use.

There are two ways to import a document.

In the template pipeline, every addon depends on `base_import_pdf_by_template_engine`,
directly or through another one. `import_from_email` files each email under the EDI
exchange type its alias names; `edi_import_router` takes emailed and printed documents
into one inbox and lets TypeSafe pick the type.

`llamaindex_document_import` replaces that pipeline: LlamaCloud classifies and extracts
each document, so no template is written per vendor.

<!-- odoo-nix:begin addons -->

<!-- prettier-ignore-start -->

## Addons

### [Base Import Pdf by Template - Engine](base_import_pdf_by_template_engine.md)

`base_import_pdf_by_template_engine`

Two small extension points on `base_import_pdf_by_template`'s models, factored out so a
third-party module can plug in a different pattern language (JSONPath, ...) or build
tooling around pattern matching (a live preview, ...) without overriding - and
duplicating - whole methods from the base module.

### [EDI Import Router](edi_import_router.md)

`edi_import_router`

One inbox for documents that reach Odoo by email or by printer. TypeSafe decides which
`edi.exchange.type` each one is, and the document is filed under it like any other EDI
input. Users never see TypeSafe named: the chatter notes, review reasons and labels say
what Odoo decided ("Odoo is not confident enough (62%)").

### [EDI Purchase Order Import](edi_purchase_order_import.md)

`edi_purchase_order_import`

Confirms a purchase order as soon as an inbound EDI or email document of
`import_from_email` creates it, and tells a chosen group that it arrived.

### [Import Create Missing](import_create_missing.md)

`import_create_missing`

Adds a **Create New Document if Not Found** checkbox to a
`base.import.pdf.template.line`, and a **New Document Values** table that appears once
it's checked. When this line's search (Search field / Search subfield) misses, instead
of leaving the line unresolved (the base module's own behaviour: fall back to
`Fixed value`/`default_value`, or the raw extracted text), the missing document is
created and linked - filled in from the New Document Values table.

### [Import Create Missing - Xberg Bridge](import_create_missing_xberg.md)

`import_create_missing_xberg`

Adds a **JSONPath** field to `import_create_missing`'s New Document Values rows (and,
recursively, to a nested one2many field's own Row Values rows), on a line whose template
uses the `xberg` extraction mode - the same idea as `import_via_xberg`'s own
`xberg_jsonpath` on the line itself, applied to each row instead.

### [Import From Email](import_from_email.md)

`import_from_email`

Lets an inbound email drive `base_import_pdf_by_template` through the EDI framework's
exchange records, instead of only a manually uploaded PDF, for as many senders and
target document types as you configure.

### [Import Preview](import_preview.md)

`import_preview`

A persistent reference sample per `base_import_pdf_by_template` template, and a live
preview of what each line's pattern actually matches while you edit it - directly in the
line dialog, without uploading a file or leaving the form.

### [Import via Xberg](import_via_xberg.md)

`import_via_xberg`

Adds an `xberg` extraction mode to `base_import_pdf_by_template`, backed by the `xberg`
Python library (the `xberg` PyPI package - prebuilt wheels, no Rust toolchain or Nix
build required), and an optional JSONPath pre-filter on template lines for templates
using that mode.

### [LlamaIndex Document Import](llamaindex_document_import.md)

`llamaindex_document_import`

Turns each document sent to one email address into a draft Odoo record. LlamaCloud
classifies the document against a list of rules, extracts the fields of the model the
matching rule names, and the module matches what was extracted to existing records
before it creates the draft. A clean draft can be confirmed straight away.

### [Purchase LlamaIndex Import](purchase_llamaindex_import.md)

`purchase_llamaindex_import`

Tells people about a purchase order that `llamaindex_document_import` created from a
vendor's order confirmation, and answers the shop mailbox that forwarded the vendor's
email. Also provides the one shared way to post notices about such an order
(`purchase.order._edi_post_notice()`), reused by other modules such as
`repair_purchase_order_match`.

<!-- prettier-ignore-end -->

<!-- odoo-nix:end addons -->

## Branches

Each maintained Odoo series has its own branch (`18.0`, `19.0`), and pull requests go to
the series they are for. This branch targets Odoo 18.0, the series named in
`.odoo-series`. `18.0-release` moves only when a release is made, and is the branch to
install or pin. A release is a tag, `<module>-18.0.x.y.z`, with the module's zip and
wheel attached to its GitHub release.

Work starts on `18.0`. Once a feature or fix is merged there, CI carries it to `19.0` as
a pull request of its own, which merges by itself when it applies cleanly and the
series' own gates pass; one with a conflict or a failing check is labelled
`port-needs-work`. The label `port <branch>` carries a pull request to another series,
such as a fix made on `19.0` that `18.0` needs, and `no-port` carries it nowhere. Each
series makes its own releases.

## Install

Requires Odoo 18.0 and a PostgreSQL database. Pick the module or modules you want; each
pulls in the modules it depends on (see below), and those must be on your `addons_path`
first.

With a plain Odoo checkout, clone this repository on its `18.0-release` branch and add
it to the addons path:

```sh
git clone --branch 18.0-release https://github.com/Avunu/edi-addons.git
odoo-bin --addons-path=odoo/addons,/path/to/edi-addons,<your other addons paths> \
  -d <database> -i <module> --stop-after-init
```

With [odoo-nix](https://github.com/Avunu/odoo-nix), add the repository from the dev
shell. `odoo module add` accepts an `owner/repo` and a branch, adds it as a submodule,
and the addons path is regenerated from the folders present (run `direnv reload`
afterwards):

```sh
odoo module add Avunu/edi-addons 18.0-release
```

## Dependencies

Each module's `__manifest__.py` is the source of truth. Besides Odoo core modules
(`mail`, and `purchase` for `purchase_llamaindex_import` and
`edi_purchase_order_import`), the modules depend on the following. The OCA repositories
listed are the 18.0 branches; clone the ones your chosen modules need, along with
whatever those modules need in turn (their own manifests list it).

| Module                               | Needs from OCA or others                                                                                                                                                                                  | Python packages                                                                    |
| ------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------- |
| `base_import_pdf_by_template_engine` | `base_import_pdf_by_template` ([OCA/edi](https://github.com/OCA/edi))                                                                                                                                     | none                                                                               |
| `import_preview`                     | `base_import_pdf_by_template_engine` (this repository)                                                                                                                                                    | none                                                                               |
| `import_via_xberg`                   | `base_import_pdf_by_template_engine` (this repository)                                                                                                                                                    | `jsonpath_ng`, `xberg`                                                             |
| `import_create_missing`              | `base_import_pdf_by_template_engine` (this repository)                                                                                                                                                    | none                                                                               |
| `import_create_missing_xberg`        | `import_create_missing` and `import_via_xberg` (this repository)                                                                                                                                          | none                                                                               |
| `import_from_email`                  | `base_import_pdf_by_template` ([OCA/edi](https://github.com/OCA/edi)), `edi_core_oca` ([OCA/edi-framework](https://github.com/OCA/edi-framework)), `base_import_pdf_by_template_engine` (this repository) | none                                                                               |
| `edi_import_router`                  | `queue_job` ([OCA/queue](https://github.com/OCA/queue)), `import_from_email` (this repository)                                                                                                            | `typesafe_sdk`, `pypdf`                                                            |
| `llamaindex_document_import`         | `queue_job` ([OCA/queue](https://github.com/OCA/queue))                                                                                                                                                   | `llamaindex-edi` ([Avunu/llamaindex-edi](https://github.com/Avunu/llamaindex-edi)) |
| `purchase_llamaindex_import`         | `llamaindex_document_import` (this repository)                                                                                                                                                            | none                                                                               |
| `edi_purchase_order_import`          | `import_from_email` and `purchase_llamaindex_import` (this repository)                                                                                                                                    | none                                                                               |

`xberg` ships prebuilt wheels for Linux and macOS (x86_64 and arm64), so installing it
needs no Rust toolchain. `edi_import_router` also needs a TypeSafe API key, entered in
Settings or set as `TYPESAFE_API_KEY`; see its README.

## Development

The repository carries its own development environment, built by
[odoo-nix](https://github.com/Avunu/odoo-nix) in addons mode. OCB and the repositories
these modules depend on are flake inputs pinned in `flake.lock`, and the Python
environment is locked in `nix/`. You need Nix with flakes, and optionally direnv.

```sh
git clone https://github.com/Avunu/edi-addons.git && cd edi-addons
direnv allow                  # or: nix develop --no-pure-eval
devenv up                     # PostgreSQL, Odoo and Mailpit
odoo db provision             # a database with every module here installed
odoo test base_import_pdf_by_template_engine
```

After `nix flake update`, or when a module gains a `depends` or a Python requirement,
run `odoo project relock` and commit `flake.lock` and `nix/`. A new dependency on
another repository also needs its input and an `externalSources` entry in `flake.nix`.
See odoo-nix's
[A repository of addons](https://github.com/Avunu/odoo-nix/blob/main/docs/scaffolding/addons-repository.md).

## Tests

Odoo runs a module's tests when you install or update it with `--test-enable`. Select a
module's tests with a `--test-tags` filter and use a throwaway database:

```sh
odoo-bin -c odoo.conf -d <testdb> -i <module> \
  --test-enable --test-tags /<module> --stop-after-init
```

Notes from the module READMEs:

- `import_preview`'s load-bearing test is
  `test_preview_updates_from_unsaved_parent_sample_data`: it drives the line dialog
  through `odoo.tests.Form` with an unsaved parent template and checks that the preview
  follows the template's in-memory sample data.
- `import_via_xberg` runs a real extraction against a committed PDF fixture,
  `tests/data/sample_parts_invoice.pdf`, through the `xberg` library; there is no CLI or
  `PATH` dependency.

Some tests are skipped unless an optional module is installed in the test database: one
`base_import_pdf_by_template_engine` test class needs `purchase`, and a few
`import_create_missing` tests need `product`. `edi_purchase_order_import` has no
automated tests.

## Licence

Every module is licensed under the
[GNU Affero General Public License v3.0 or later](https://github.com/Avunu/edi-addons/blob/18.0/LICENSE),
as its `__manifest__.py` also states (`AGPL-3`, Odoo's identifier for version 3).

`import_preview` vendors `microlighter` 2.1.0 (MIT) under `static/lib/microlighter/`. It
keeps its own licence, whose text sits next to the vendored files.

## Provenance

`base_import_pdf_by_template_engine`, `import_preview`, `import_via_xberg`,
`import_create_missing`, `import_create_missing_xberg`, `import_from_email` and
`edi_import_router` moved here, with their history, from
[Avunu/avunu-odoo-addons](https://github.com/Avunu/avunu-odoo-addons) in November 2026,
when Avunu split that repository into one repository per OCA area.
`edi_purchase_order_import` was first developed in a private Avunu project and imported
here.
