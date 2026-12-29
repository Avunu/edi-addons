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

The repository's other addons are on the `18.0` branch only.

<!-- odoo-nix:begin addons -->

<!-- prettier-ignore-start -->

## Addons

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
the series they are for. This branch targets Odoo 19.0, the series named in
`.odoo-series`. `19.0-release` moves only when a release is made, and is the branch to
install or pin. A release is a tag, `<module>-19.0.x.y.z`, with the module's zip and
wheel attached to its GitHub release.

Work starts on `18.0`. Once a feature or fix is merged there, CI carries it to `19.0` as
a pull request of its own, which merges by itself when it applies cleanly and the
series' own gates pass; one with a conflict or a failing check is labelled
`port-needs-work`. The label `port <branch>` carries a pull request to another series,
such as a fix made on `19.0` that `18.0` needs, and `no-port` carries it nowhere. Each
series makes its own releases.

## Install

Requires Odoo 19.0 and a PostgreSQL database. Pick the module or modules you want; each
pulls in the modules it depends on (see below), and those must be on your `addons_path`
first.

With a plain Odoo checkout, clone this repository on its `19.0-release` branch and add
it to the addons path:

```sh
git clone --branch 19.0-release https://github.com/Avunu/edi-addons.git
odoo-bin --addons-path=odoo/addons,/path/to/edi-addons,<your other addons paths> \
  -d <database> -i <module> --stop-after-init
```

With [odoo-nix](https://github.com/Avunu/odoo-nix), add the repository from the dev
shell. `odoo module add` accepts an `owner/repo` and a branch, adds it as a submodule,
and the addons path is regenerated from the folders present (run `direnv reload`
afterwards):

```sh
odoo module add Avunu/edi-addons 19.0-release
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
