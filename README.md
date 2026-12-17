# OpenHands Documentation

This repository provides a unified documentation site powered by Mintlify.

## Structure

- `docs.json` - Mintlify configuration file that references docs in these repos.
- `openhands/` - Main OpenHands docs.
- `openapi/` - API References.
- `sdk/` - Agent SDK docs.
- `success-stories/` - Success stories docs.

## Local Development

To run the documentation site locally:

```bash
npm install -g mint
# or
yarn global add mint

# Preview local changes
mint dev
```

## PDF Books

`scripts/build-pdf.py` turns the pages listed in `docs.json` into PDF books with
pandoc and Tectonic. The `Makefile` wraps the common builds:

```bash
make pdf            # one PDF per tab, then the combined book
make pdf-separate   # one PDF per tab: home, sdk, cloud, ...
make pdf-combined   # openhands-documentation.pdf
make check          # validate navigation only, no PDF engine needed
make bundle         # pack every book into openhands-docs-pdfs.zip
make serve          # serve build/pdf over HTTP for download
```

Books land in `build/pdf/`. The script is also usable directly:

```bash
python scripts/build-pdf.py --combined
```

See [PDF Export](overview/pdf-export.mdx) for options.

## Deployment

The documentation site is automatically deployed via Mintlify when changes are pushed to the main branch.

## LLM Context Files

Mintlify generates [`llms.txt`](https://docs.openhands.dev/llms.txt) and
[`llms-full.txt`](https://docs.openhands.dev/llms-full.txt) when the site deploys.
There are no checked-in overrides or regeneration jobs.

`docs.json` sets `seo.indexing` to `"navigable"`. Legacy V0 and former monorepo
architecture pages have `noindex: true` in their MDX frontmatter, so they stay
accessible to readers but are excluded from the generated LLM files, search,
sitemaps, and AI assistant context. Pages outside navigation are also omitted.
When adding legacy documentation, include `noindex: true`; when adding current
documentation, include it in the navigation. See `AGENTS.md` for the full policy
and [Mintlify's documentation](https://www.mintlify.com/docs/ai/llmstxt).

## Repository boundaries

This site documents a multi-repository OpenHands system. [`OpenHands/OpenHands`](https://github.com/OpenHands/OpenHands) owns Agent Canvas, [`OpenHands/software-agent-sdk`](https://github.com/OpenHands/software-agent-sdk) owns the Python SDK and Agent Server, [`OpenHands/typescript-client`](https://github.com/OpenHands/typescript-client) owns the browser client for the Agent Server API, [`OpenHands/automation`](https://github.com/OpenHands/automation) owns scheduling and dispatch, and [`OpenHands/extensions`](https://github.com/OpenHands/extensions) owns reusable skills, plugins, automations, and integrations.

The usual API flow is SDK/Agent Server → OpenAPI contract → TypeScript client → Agent Canvas. Documentation should preserve these ownership boundaries; a PR opened in the wrong repository should be closed and moved to the repository that owns the change.
