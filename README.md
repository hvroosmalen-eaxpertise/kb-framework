# kb-framework

Shared framework for EAXpertise knowledge bases. Contains the rules, schemas, agent prompts, and pipeline scripts that drive content ingestion and quality for any knowledge base built on this framework — currently used by [EurSuRA-kb](../EurSuRA-kb), digital-sustainability-kb, Claude-kb and AI-kb.

## Structure

```
kb-framework/
├── agents/       Claude agent prompts for each enrichment step
├── rules/        Editorial rules for human and agent authors
├── schemas/      YAML frontmatter schemas for each content type
├── assets/       Shared static assets (JavaScript, CSS) served at build time
└── pipeline/     Python scripts for ingestion, querying and rebuilding
```

## Agents

Each agent is a markdown file containing a system prompt used by `pipeline/ingest.py` during ingestion.

| Agent | Purpose |
|---|---|
| [`wikipedia-style.md`](agents/wikipedia-style.md) | Rewrites raw extracted text into a neutral encyclopaedic article |
| [`wikipedia-section.md`](agents/wikipedia-section.md) | Rewrites later chunks of a long source as further sections of that article |
| [`domain-merge.md`](agents/domain-merge.md) | Merges new source material into a domain's canonical page (merge, not overwrite) |
| [`synthesizer.md`](agents/synthesizer.md) | Composes cross-domain synthesis (insight) pages (`query.py --synthesis`) |
| [`tagger.md`](agents/tagger.md) | Generates YAML frontmatter (title, domain, content_type, status) |
| [`summarizer.md`](agents/summarizer.md) | Produces a one-paragraph summary for the frontmatter `summary` field |
| [`term-enricher.md`](agents/term-enricher.md) | Extracts domain terms and proposes glossary entries |
| [`cross-ref-finder.md`](agents/cross-ref-finder.md) | Identifies cross-references to other articles in the knowledge base |
| [`model-builder.md`](agents/model-builder.md) | Derives semantic model fragments from article content |
| [`linter.md`](agents/linter.md) | Flags factual contradictions between canonical pages (`lint.py --deep`) |
| [`splitter.md`](agents/splitter.md) | Fans one source across the domains it substantively covers (`bootstrap.py`) |

## Rules

Editorial rules enforced by agents and human authors alike.

| Rule file | Covers |
|---|---|
| [`writing-style.md`](rules/writing-style.md) | Wikipedia NPOV style, article structure, language rules |
| [`tagging.md`](rules/tagging.md) | How to assign `domain`, `content_type`, and `status` tags |
| [`term-definition.md`](rules/term-definition.md) | How to write glossary entries (definition, synonyms, related terms) |
| [`cross-referencing.md`](rules/cross-referencing.md) | When and how to add `[[wikilinks]]` to other articles |
| [`quality-checklist.md`](rules/quality-checklist.md) | Pre-publish checklist — completeness, citations, links |

## Schemas

YAML frontmatter schemas defining required and optional fields per content type.

See [`schemas/README.md`](schemas/README.md) for the schema overview (the three layers, frontmatter, operations).

| Schema | Content type |
|---|---|
| [`standard.yaml`](schemas/standard.yaml) | Mandatory standards and directives (ESRS, CSRD, EU Taxonomy) |
| [`report.yaml`](schemas/report.yaml) | Ingested source documents and sustainability reports |
| [`term.yaml`](schemas/term.yaml) | Glossary entries |

## Shared Assets

Static files under `assets/` are consumed by consumer KBs at build time — typically
copied into `docs/` by a MkDocs `on_config` hook so they're served alongside site
content.

| Asset | Purpose |
|---|---|
| [`assets/javascripts/mermaid-toolbar.js`](assets/javascripts/mermaid-toolbar.js) | Client-side Mermaid diagram rendering with a toolbar (Copy source, Download SVG, Open SVG). Used by KBs that render ` ```mermaid ` blocks without relying on the MkDocs Material theme built-in loader. |
| [`assets/javascripts/kb-chat.js`](assets/javascripts/kb-chat.js) | "Ask the KB" chat widget that talks to the local chat API of [`chat.py`](pipeline/chat.py). See [Ask the KB chatbot](#ask-the-kb-chatbot). |
| [`assets/javascripts/kb-upload.js`](assets/javascripts/kb-upload.js) | "Add a source" page: upload documents or enter a web address, served by [`upload.py`](pipeline/upload.py). See [Add a source page](#add-a-source-page). |

## Pipeline Scripts

| Script | Usage |
|---|---|
| [`ingest.py`](pipeline/ingest.py) | Process sources (`.pdf`, `.docx`, `.md` or `.html`) from `pipeline/inbox/` → enriched Markdown in `docs/` |
| [`orchestrate.py`](pipeline/orchestrate.py) | Everyday loop: ingest the inbox, then finalise (regenerate → scaffold → reconcile links → lint → strict build → commit → push) |
| [`finalize.py`](pipeline/finalize.py) | The finalise sequence on its own (no ingest); shared by `orchestrate.py` and `bootstrap.py`. Use `--no-push` to commit for review. Note: regenerate still makes paid Claude calls (`--model`/`--synthesis`), so this is *not* free even without ingest |
| [`rebuild.py`](pipeline/rebuild.py) | Run `mkdocs build` and optionally commit + push the result |
| [`query.py`](pipeline/query.py) | Regenerate derived artefacts: `--synthesis`, `--cross-ref`, `--model`, `--catalog`, `--sdg-summary` (SDG KBs only) |
| [`backfill_figures.py`](pipeline/backfill_figures.py) | Add the Figures section to pages ingested before figures existed (`--dry-run`, `--only <name>`) |
| [`lint.py`](pipeline/lint.py) | Health-check the KB: orphans, stale/dangling sources, missing cross-refs (only in hand-written text: generated pages, verbatim report copies, code-owned blocks, headings and link text are skipped); `--deep` adds contradiction detection |
| [`bootstrap.py`](pipeline/bootstrap.py) | Build a structured wiki from scratch toward the `mkdocs.yml` nav blueprint (`--clean` for a true reset) |
| [`usage.py`](pipeline/usage.py) | Token-usage accounting for every Claude call; tally a run with `--kb <path>` |
| [`chat.py`](pipeline/chat.py) | Local "Ask the KB" chatbot: `serve` (index + API), `index [--full]`, `ask "question"`. See [Ask the KB chatbot](#ask-the-kb-chatbot) |
| [`chat_autostart.py`](pipeline/chat_autostart.py) | Lets a KB's `hooks.py` start and stop the chat server together with `mkdocs serve` |
| [`upload.py`](pipeline/upload.py) | Local server behind the wiki's "Add a source" page. See [Add a source page](#add-a-source-page) |
| [`upload_autostart.py`](pipeline/upload_autostart.py) | Starts and stops the upload server together with `mkdocs serve` |
| [`sln_sync.py`](pipeline/sln_sync.py) | Mirror `docs/` into a Visual Studio solution's folders; idempotent, opt-in (no-op without a `.sln`). Runs at the end of `ingest.py` and standalone via `--kb <path>` |

### Ingesting a document

```bash
python pipeline/ingest.py --kb <path-to-kb>             # all .pdf/.docx/.md/.html in inbox/
python pipeline/ingest.py --kb <path-to-kb> --file <source>  # one source
python pipeline/ingest.py --kb <path-to-kb> --file <source> --source-url <url>  # and keep its address
```

Requires `ANTHROPIC_API_KEY` in the KB root `.env` file **only if** any `enrich:`
task is routed to the `claude` backend — an all-Ollama KB needs no key.

Sources can be PDFs, Word documents (`.docx`, converted with docling; Word lock
files `~$*.docx` are skipped) or Markdown. **Markdown with its own leading frontmatter is
treated as authored content**: the body is preserved verbatim (no Wikipedia-style
rewrite) and the tagger only fills missing required fields (`content_type`,
`domain`, `status`) — the author wins on every conflict. PDFs, Word documents, and Markdown
*without* frontmatter, are treated as raw and go through the full rewrite + tag path.

Web pages (`.html`) need `pip install trafilatura`, which takes the article out of the
page (no menus or footers). Its title, publication year and address go into the
frontmatter (`source_url`). With `html` in `ingest.verbatim` the article is copied 1:1
and its PNG, JPEG, GIF and WebP images are saved under `docs/assets/figures/<source>/`;
other images keep their web address. When the text is rewritten instead, the same
images go in the **Figures** section described below, with their alt text as caption;
PNG, JPEG, GIF and WebP files are saved, others (SVG) are shown from their web address.

On success the pipeline:
1. Extracts content (PDF → `docling`, with `pypdf` as last-resort fallback; MD → read verbatim), then guards
   readability — a PDF that extracts to near-empty text or high-volume mojibake
   (broken font map) fails loud to `pipeline/needs-ocr/` rather than being hallucinated over
2. For raw sources, rewrites the content in Wikipedia style
3. Generates YAML frontmatter (raw), or fills gaps in authored frontmatter. The
   tagger only offers the `domain` tags of the KB being ingested (its
   `config/kb.yaml` `domains:` keys); with `domains: {}` it leaves `domain: []`,
   so every source becomes a report. A KB without a `domains` key gets the
   legacy prompt from `agents/tagger.md` unchanged. An optional `report_types:`
   list in `kb.yaml` adds a `report_type` field with those values, so new report
   pages arrive typed (the lint flags reports without one)
4. Writes the enriched Markdown to `docs/` in the knowledge base. For PDFs, every
   meaningful picture/diagram is saved to `docs/assets/figures/<source>/fig-NN.png`
   and listed, with caption and page number, in a code-owned **Figures** section at
   the end of the page (EurSuRA-kb #36). Pictures with no caption are treated as
   decoration and skipped when they cover most of their page (`full_page`, default
   0.8) or sit on the first or last page (cover and back-cover art); captioned
   pictures are always kept. Tune or disable with the `figures:` block in
   `config/kb.yaml` (`enabled`, `scale`, `min_px`, `max_per_source`, `full_page`, and an optional
   `describe: {model: qwen2.5vl:7b}` that has a local Ollama vision model describe
   each figure). Pages ingested earlier get figures with
   `python pipeline/backfill_figures.py --kb <kb> [--dry-run] [--only <name>]`,
   which adds only the Figures section and never rewrites page text (web pages
   included; their images are downloaded again from the site).
5. Merges new facts into the canonical domain `index.md` (not a parallel page);
   figures sections are lifted out before the LLM merge and restored after it
6. Upserts extracted terms into `glossary.md`, kept in alphabetical order (case-insensitive)
7. Regenerates synthesis pages, the cross-reference matrix, and the catalog
8. Runs a warn-only deterministic lint, then commits locally (no push)
9. Moves the source to `pipeline/processed/`

A new report is added to the `Reports` nav under its year; when that year's
`reports/<year>/index.md` overview page is missing, ingest creates a short
draft one (an existing page is never touched). When the KB has a
`docs/reports/index.md`, ingest also keeps a code-owned list of links to every
year overview on it (between `<!-- years:begin -->` and `<!-- years:end -->`,
newest first).

The tagger's YAML is parsed leniently: scalar values with an unquoted `: `
(a title such as `AI in Finance: The Decision Advantage`) are quoted first, and
a `source_year` outside 1900–next year (the template's `0`) is dropped, so the
page falls back to the ingest year.

Failed sources move to `pipeline/failed/` (unreadable PDFs to `pipeline/needs-ocr/`) with a log entry in `logs/ingestion.log`.

#### Verbatim report pages (opt-in per KB)

A KB can keep its sources as they are instead of having them rewritten:

```yaml
ingest:
  verbatim: [docx, pdf]   # these source types are copied 1:1, only tagged
  year_summaries: true    # reports/<year>/index.md lists each report with its summary
```

A verbatim source always becomes its own report page. Its text is the docling
extraction, unchanged; pictures and diagrams are saved under
`docs/assets/figures/<source>/` and put back where they stood in the document
(only icon-sized pictures below `figures.min_px` are dropped), instead of a
separate Figures section. The tagger still writes the frontmatter (title,
summary, topics) and the glossary is still updated. With `year_summaries`, the
year's overview page gets a code-owned list (between `<!-- reports:begin -->`
and `<!-- reports:end -->`) of every report with a link and its summary; text
outside the markers stays as written. KBs without these settings behave as before.

Word charts and SmartArt are rendered by docling through LibreOffice. The
pipeline finds `soffice` via `DOCLING_LIBREOFFICE_CMD`, the PATH, or the default
install folder (`C:\Program Files\LibreOffice\program` on Windows, the app
bundle on macOS). Without it, embedded pictures still come through but charts
may be missing, and ingest logs an `IMAGES_PARTIAL` warning. Design notes:
[`docs/specs/2026-12-17-verbatim-reports-design.md`](docs/specs/2026-12-17-verbatim-reports-design.md).

#### Domain synthesis (verbatim KBs)

Verbatim reports are never merged into domain pages. Instead, with

```yaml
ingest:
  domain_synthesis: true
domain_descriptions:            # also shown to the tagger, so it picks tags well
  ADOPTION: {title: AI adoption in organisations, description: adoption, ROI and practice}
```

every ingest regenerates a code-owned block (between `<!-- domain:begin -->` and
`<!-- domain:end -->`) on each domain page the report is tagged with: a
**Synthesis** written by the `synthesis` backend from the domain's reports
(title, year, summary and the sections of each report that best match the
domain's title, description and optional `keywords:`, about 24,000 characters in
total, tables of contents skipped; agent `agents/domain-synthesis.md`),
followed by a **Reports** list with link and summary. The hand-written intro above
the block stays. A missing domain page is created with `content_type: topic`.
Regenerate all domains at any time with
`python pipeline/domain_synthesis.py --kb <path> [--domain TAG]`.

#### SDGs (only for KBs that track them)

The `sdg` frontmatter field, the SDG column of the cross-reference matrix and
`docs/sdg-summary.md` exist only when a KB uses SDGs: `sdg: true` in
`config/kb.yaml`, or an `SDG` domain. A KB without a `domains` key keeps the
legacy behaviour (SDGs on). A KB that lists domains without SDG (AI-kb,
digital-sustainability-kb, Claude-kb) gets no SDG output and the tagger is not
asked for SDGs.

#### Enrichment backends

Each enrichment step is routed to a backend by the KB's `config/kb.yaml`
`enrich:` block — either the Claude API or a local [Ollama](https://ollama.com)
model (free). Routed tasks: the four ingest steps (tagger, rewrite, merge,
glossary) **plus** the whole-corpus generators (`model` — semantic-model /
concept-map / ontology in `query.py`; `synthesis` — cross-domain insight pages;
`lint` — the `--deep` contradiction check). With no block, all tasks default to
Claude, so behaviour is unchanged unless a KB opts in. A task routed to Ollama
fails loud if the daemon is unreachable or the model is missing (no silent
fallback to paid Claude calls). If `host` is this machine and Ollama is not running,
the ingest (also from the Add a source page) and the generators start it first
(`pipeline/ollama_start.py`). It keeps running afterwards.

**Backend dispatch is by *type*, not exact name** — `type` is taken from an
explicit `type:` key, else the backend name prefix (`claude*` / `ollama*`).
A KB can therefore define several backends of the same kind, e.g. `ollama` for
per-source ingest (small context) and `ollama-xl` for whole-corpus generators
(larger `num_ctx`):

```yaml
enrich:
  backends:
    claude:    { model: claude-sonnet-4-6 }
    ollama:    { model: qwen3:8b, host: http://localhost:11434, num_ctx: 8192,  timeout: 1200 }
    ollama-xl: { model: qwen3:8b, host: http://localhost:11434, num_ctx: 32768, timeout: 1800 }
  tasks:
    tagger:    ollama
    rewrite:   ollama
    merge:     ollama-xl   # merge-not-overwrite; needs the larger context
    glossary:  ollama
    model:     ollama-xl   # query.py generators
    synthesis: ollama-xl
    lint:      ollama-xl   # lint.py --deep
```

**Wikilink sanitization**: generated pages (models, synthesis) pass through a
sanitizer that demotes any `[[wikilink]]` the model invented that would not
resolve at build time (using the KB's own `hooks.py` index: titles, glossary
terms, slugs, aliases, known-external) — essential now that local models, which
invent links more freely than Claude, can drive generation. A `--strict` build
still passes.

The Ollama backend supports an optional `timeout` key (seconds, default 1200)
for slow hardware or large sources. PDFs exceeding 500K extracted characters
trigger a `LARGE_SOURCE` warning at ingestion time.

### Local ports

Each KB has its own ports, so the wikis can run next to each other on one
machine. By default all of them listen on 127.0.0.1 only. Add a new KB to this table.

| KB | Wiki | Ask the KB chat | Add a source helper |
|---|---|---|---|
| EurSuRA-kb | 8000 (MkDocs default) | 8004 | 8006 |
| Claude-kb | 8001 | 8007 (own chat server) | none |
| AI-kb | 8002 | 8003 | 8005 |
| digital-sustainability-kb | 8008 | none | none |

The next free port is 8009. A KB sets its wiki port with `dev_addr` in
`mkdocs.yml`; without it, `mkdocs serve` starts on 8000, the port of EurSuRA-kb.

Always set `chat.port` and `upload.port` in a KB that uses these servers. The
defaults in the code are 8001 for the chat and 8005 for the upload helper, and
those ports belong to Claude-kb's wiki and AI-kb's upload helper.

### Ask the KB chatbot

A KB can get a chat widget that answers questions from its own pages, with
links to the pages it used. Everything runs locally on Ollama; nothing leaves
the machine and there is no API cost.

How it works: `chat.py` cuts every page under `docs/` into chunks (per heading,
about 1,500 characters, images and HTML stripped), embeds them with
`nomic-embed-text` and stores them in `<kb>/.chat-index/` (add it to the KB's
`.gitignore`). A question is embedded the same way, the closest chunks go to
the chat model, and the answer cites them as `[1]`, `[2]`. Before each question
the server checks whether pages changed and re-embeds only those, so a fresh
ingest is picked up without a restart. It needs only the standard library and
numpy.

Start it from the KB root, next to `mkdocs serve`:

```bash
ollama pull nomic-embed-text            # once
ollama pull qwen3.5:4b                  # once
python ../kb-framework/pipeline/chat.py --kb . serve
python ../kb-framework/pipeline/chat.py --kb . ask "What drives AI ROI?"   # without a browser
```

Settings, all optional, in `config/kb.yaml` (defaults shown):

```yaml
chat:
  port: 8001                  # always set your own: 8001 is Claude-kb's wiki, see Local ports
  model: qwen3.5:4b           # writes the answers (fits a 6 GB GPU)
  embed_model: nomic-embed-text # English-centric; bge-m3 is multilingual (Dutch questions)
  host: http://localhost:11434
  top_k: 6                    # chunks per question
  num_ctx: 8192
  temperature: 0.2
  max_tokens: 1024
  timeout: 300
  autostart: true            # start with `mkdocs serve` (needs the hooks.py lines below)
  chunk_chars: 1500
  exclude: [catalog.md, cross-reference-matrix.md, tags.md]
```

**Start it with `mkdocs serve`.** A KB can let `mkdocs serve` start the chat
server too, so one command gives the site and a working chat button. Add to
the KB's `hooks.py` (it already finds kb-framework for `mermaid-toolbar.js`):

```python
sys.path.insert(0, str(FRAMEWORK / "pipeline"))
import chat_autostart

def on_startup(command, dirty):
    chat_autostart.start(Path(__file__).parent, command)

def on_shutdown():
    chat_autostart.stop()
```

[`chat_autostart.py`](pipeline/chat_autostart.py) starts the server only for
`mkdocs serve` (never for `build` or `gh-deploy`), only when `kb.yaml` has a
`chat:` block without `autostart: false`, and not when something already
listens on `chat.port`. Its output goes to `logs/chat-server.log`; stopping
mkdocs stops it.

To show the widget, the KB adds two scripts to `mkdocs.yml`:

```yaml
extra_javascript:
- assets/javascripts/kb-chat-config.js   # window.KB_CHAT = { api: "http://localhost:8003" };
- assets/javascripts/kb-chat.js          # copied from kb-framework by hooks.py on_config
```

`kb-chat-config.js` is a one-line file the KB commits, with the same port as
`chat.port`. The widget only appears when the site is served from localhost,
so the published GitHub Pages site shows no broken chat button. It keeps the
last 50 messages per KB in the browser, has a Clear button, and recalls earlier
questions with the up and down arrow keys. The API has `GET /health`,
`POST /query {q, top_k?}` and `POST /reindex {full?}`.
Design notes:
[`docs/specs/2026-12-21-chat-design.md`](docs/specs/2026-12-21-chat-design.md).

### Add a source page

A KB can get a wiki page where you upload documents or enter a web address, and
follow the ingest. `upload.py` puts the source in `pipeline/inbox/` and runs
`ingest.py` on it, one source at a time. Nothing is pushed.

1. In `config/kb.yaml` (all keys optional, defaults shown):
   ```yaml
   upload:
     port: 8005              # always set your own: 8005 is AI-kb's, see Local ports
     max_mb: 100
     download_timeout: 60
     autostart: true
   ```
2. In `hooks.py`, call `upload_autostart.start(...)` and `.stop()` next to the
   `chat_autostart` calls, and copy `kb-upload.js` like `kb-chat.js`.
3. A page in the nav with `<div id="kb-upload"></div>`, and in `mkdocs.yml`:
   ```yaml
   extra_javascript:
   - assets/javascripts/kb-upload-config.js   # window.KB_UPLOAD = { api: "http://localhost:8005" };
   - assets/javascripts/kb-upload.js          # copied from kb-framework by hooks.py
   ```

Without autostart: `python ../kb-framework/pipeline/upload.py --kb . serve`.
The server listens on 127.0.0.1 and refuses requests from other web sites; on a
published site the page only says that adding sources works locally. A source whose
page name already exists is refused unless you choose to replace it. Job output is in
`logs/uploads/`. Design notes:
[`docs/specs/2026-12-22-upload-design.md`](docs/specs/2026-12-22-upload-design.md).

### Rebuilding the site

```bash
python pipeline/rebuild.py --kb <path-to-kb>          # build + git commit + push
python pipeline/rebuild.py --kb <path-to-kb> --no-git  # build only
```

### Token-usage accounting

Every Claude call (`ingest.py`, `query.py`, `bootstrap.py`) records its token usage to
`<kb>/logs/token_usage.jsonl` — one JSON line per call, labelled by stage
(`wikipedia-style`, `splitter`, `domain-merge`, `tagger`, `glossary`, `model:*`,
`synthesis`). Accounting spans subprocesses (`bootstrap.py` spawns `query.py`), so a full
`--clean` run yields one exact, per-stage tally. `bootstrap.py` prints it on completion;
read any log on demand with:

```bash
python pipeline/usage.py --kb <path-to-kb>
```

## Requirements

```bash
pip install anthropic pypdf pyyaml python-dotenv mkdocs mkdocs-material
```

## Using This Framework for a New Knowledge Base

1. Create a new KB directory with the structure expected by `ingest.py`:
   ```
   my-kb/
   ├── config/kb.yaml        # name, framework_path, default_source_body, domains
   ├── docs/                 # MkDocs content root
   ├── pipeline/inbox/       # drop .pdf, .docx or .md sources here
   ├── pipeline/processed/
   ├── pipeline/failed/
   ├── pipeline/needs-ocr/
   ├── logs/
   ├── mkdocs.yml
   └── .env                  # ANTHROPIC_API_KEY=...
   ```
2. Set `framework_path: ../kb-framework` in `config/kb.yaml`.
3. Declare a `domains:` map in `config/kb.yaml` (domain tag → canonical page path), e.g.
   `ESRS: standards/esrs/index.md`. Both `ingest.py` (Layer-1 merge) and `bootstrap.py`
   read it; without it, sources are filed only as standalone reports. The keys are also
   the only `domain` tags the tagger may use; `domains: {}` means every source is a report.
   Optionally add an `ingest:` block (`verbatim`, `year_summaries`) to keep sources 1:1
   instead of rewriting them (see *Verbatim report pages*).
4. Run `python ../kb-framework/pipeline/ingest.py --kb .` to grow the KB one source at a time,
   or `python ../kb-framework/pipeline/bootstrap.py --kb . --clean` to build it from scratch
   toward the `mkdocs.yml` nav blueprint.

## Related

- [EurSuRA-kb](https://github.com/hvroosmalen-eaxpertise/EurSuRA-kb) — the EurSuRA knowledge base built on this framework
- digital-sustainability-kb, Claude-kb and AI-kb — sibling KBs on the same framework (AI-kb uses verbatim report pages)
