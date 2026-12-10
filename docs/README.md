---
title: "Avunu EDI addons"
description:
  "These modules turn a document sent to one email address, uploaded or printed into a
  draft Odoo record: LlamaCloud classifies each document against plain-language rules
  and extracts the fields of the model its rule names."
---

These modules turn a document sent to one email address, uploaded or printed into a
draft Odoo record: LlamaCloud classifies each document against plain-language rules and
extracts the fields of the model its rule names, so no template is written per vendor.
This branch holds the Odoo 19.0 modules, built and maintained by
[Avunu LLC](https://avunu.net) for our own client work, published for anyone to use.

## Modules

| Module                                                        | What it does                                                                                                                                                                                                                                           | Licence           |
| ------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ----------------- |
| [`llamaindex_document_import`](llamaindex_document_import.md) | One import address for every document: LlamaCloud classifies each one against plain-language rules and extracts the fields of the model its rule names, and the module matches linked records and creates a draft, confirmed when nothing needs review | AGPL-3.0-or-later |
| [`purchase_llamaindex_import`](purchase_llamaindex_import.md) | Tells a group chosen in the Purchase settings about each purchase order `llamaindex_document_import` creates from a vendor's order confirmation, and answers the shop mailbox that forwarded it                                                        | AGPL-3.0-or-later |

Each module's README explains why it exists and how it works. The pattern-template
modules of the `18.0` branch (`base_import_pdf_by_template_engine`, `import_from_email`
and the modules built on them) are not ported to 19.0.

## Branches

Each Odoo series has its own branch, and pull requests go to the series they are for:
`19.0` for these modules, `18.0` for the Odoo 18.0 ones. A release is a tag,
`<module>-19.0.x.y.z`, with the module's zip and wheel attached to its GitHub release.

## Install

Requires Odoo 19.0 and a PostgreSQL database. Pick the module or modules you want; each
pulls in the modules it depends on (see below), and those must be on your `addons_path`
first.

With a plain Odoo checkout, clone this repository on its `19.0` branch and add it to the
addons path:

```sh
git clone --branch 19.0 https://github.com/Avunu/edi-addons.git
odoo-bin --addons-path=odoo/addons,/path/to/edi-addons,<your other addons paths> \
  -d <database> -i <module> --stop-after-init
```

With [odoo-nix](https://github.com/Avunu/odoo-nix), add the repository from the dev
shell. `odoo module add` accepts an `owner/repo` and a branch, adds it as a submodule,
and the addons path is regenerated from the folders present (run `direnv reload`
afterwards):

```sh
odoo module add Avunu/edi-addons 19.0
```

## Dependencies

Each module's `__manifest__.py` is the source of truth. Besides Odoo core modules
(`mail`, and `purchase` for `purchase_llamaindex_import`), the modules depend on the
following.

| Module                       | Needs from OCA or others                                      | Python packages                                                                    |
| ---------------------------- | ------------------------------------------------------------- | ---------------------------------------------------------------------------------- |
| `llamaindex_document_import` | `queue_job` ([OCA/queue](https://github.com/OCA/queue), 19.0) | `llamaindex-edi` ([Avunu/llamaindex-edi](https://github.com/Avunu/llamaindex-edi)) |
| `purchase_llamaindex_import` | `llamaindex_document_import` (this repository)                | none                                                                               |

`llamaindex-edi` is not on PyPI yet: install it from its release tag, as
`nix/pyproject.toml` does
(`llamaindex-edi @ git+https://github.com/Avunu/llamaindex-edi@v0.4.0`). The import
needs a LlamaCloud API key, entered in Settings, and outbound HTTPS to
`api.cloud.llamaindex.ai`.

## Development

The repository carries its own development environment, built by
[odoo-nix](https://github.com/Avunu/odoo-nix) in addons mode. OCB and the repositories
these modules depend on are flake inputs pinned in `flake.lock`, and the Python
environment is locked in `nix/`. You need Nix with flakes, and optionally direnv.

```sh
git clone --branch 19.0 https://github.com/Avunu/edi-addons.git && cd edi-addons
direnv allow                  # or: nix develop --no-pure-eval
devenv up                     # PostgreSQL, Odoo and Mailpit
odoo db provision             # a database with every module here installed
odoo test llamaindex_document_import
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

LlamaCloud is mocked in every test, so none needs an API key or network access.
`odoo-nix gate test` runs them all, as CI does.

## Licence

Every module is licensed under the
[GNU Affero General Public License v3.0 or later](https://github.com/Avunu/edi-addons/blob/19.0/LICENSE),
as its `__manifest__.py` also states (`AGPL-3`, Odoo's identifier for version 3).

## Provenance

`llamaindex_document_import` and `purchase_llamaindex_import` were written for 18.0 in
this repository and ported to 19.0. `llamaindex_document_import` is the Odoo port of the
Frappe app
[`Avunu/llamaindex_document_import`](https://github.com/Avunu/llamaindex_document_import).
