<!-- odoo-nix:begin header -->

<div align="center">

<img src="llamaindex_document_import/static/description/icon.svg" width="80" alt="">

# Avunu EDI addons

Turn PDFs, emails and printed documents into Odoo records

[![CI](https://github.com/Avunu/edi-addons/actions/workflows/ci.yml/badge.svg?branch=19.0)](https://github.com/Avunu/edi-addons/actions/workflows/ci.yml)
[![License: AGPL-3](https://img.shields.io/badge/license-AGPL--3-blue)](LICENSE)
[![Odoo 19.0](https://img.shields.io/badge/Odoo-19.0-blue)](https://github.com/odoo/odoo/tree/19.0)
[![Documentation](https://img.shields.io/badge/docs-docs.avunu.net-blue)](https://docs.avunu.net/edi-addons/)

</div>

<!-- odoo-nix:end header -->

## Overview

`llamaindex_document_import` uses LlamaCloud to classify and extract each document, so there is no template to write per vendor.

<!-- odoo-nix:begin addons -->

## Addons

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
odoo module add Avunu/edi-addons 19.0-release
```

Anywhere else, clone the repository and add it to your `addons_path`:

```sh
git clone --branch 19.0-release https://github.com/Avunu/edi-addons.git
```

Each addon is also a zip and a wheel on the [releases page](https://github.com/Avunu/edi-addons/releases).

The addons build on others from [OCA/queue](https://github.com/OCA/queue). Each addon's `__manifest__.py` lists what it needs.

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
odoo test llamaindex_document_import
```

Pull requests go to `19.0`. The managed files, checks and release flow are described in the [standards documentation](https://docs.avunu.net/odoo-nix/docs/standards/).

<!-- odoo-nix:end development -->

<!-- odoo-nix:begin license -->

## License

AGPL-3, Copyright (c) Avunu LLC → [LICENSE](LICENSE)

<!-- odoo-nix:end license -->
