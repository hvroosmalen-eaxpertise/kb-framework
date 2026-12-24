# Design: "Ask the KB" chatbot shared by all KBs

- **Status:** implemented (PRs #17, #18, #19)
- **Date:** 2026-12-21
- **Scope:** `pipeline/chat.py`, `pipeline/chat_autostart.py`, `assets/javascripts/kb-chat.js`
- **Driver:** AI-kb, which wanted the chat that Claude-kb has

## Problem

Claude-kb has an "Ask the KB" chat: `api/main.py` (FastAPI, port 8001
at the time, 8007 since 2026-12-24),
`pipeline/index_wiki.py` (Chroma index of `wiki/`) and a widget in
`overrides/main.html`. All of it lives in Claude-kb, with names, paths, port and
models hardcoded, so no other KB could use it. It also only adds new chunks to
its index and never updates pages that changed.

## Requirements (from the owner)

1. AI-kb (and other KBs) get a chatbot like Claude-kb's, as part of kb-framework.
2. Answers come from a local model: `qwen3.5:4b` on Ollama, which fits the 6 GB
   GTX 1660 Ti (`qwen3:8b` does not). No API cost, nothing leaves the machine.
3. Dutch questions must work on mostly English content.
4. Starting the site with `mkdocs serve` starts the chat server too.

## Design

| Concern | Mechanism | Config (`kb.yaml` `chat:`) |
|---|---|---|
| Chunking | pages under `docs/` split per heading, paragraphs packed to about 1,500 chars; images, HTML, comment markers and wikilink syntax stripped; the frontmatter `summary` is its own chunk | `chunk_chars`, `exclude` |
| Embeddings | Ollama `/api/embed` in batches, L2-normalised; nomic task prefixes (`search_document:` / `search_query:`) only for `nomic-embed-*` models | `embed_model` (AI-kb and EurSuRA-kb: `bge-m3`) |
| Index | `<kb>/.chat-index/meta.json` + `vectors.npy` (numpy cosine search); per-page sha256, so only changed pages are re-embedded and removed pages dropped; a different embed model forces a full rebuild | — |
| Freshness | before each question the server compares page mtimes and paths with the index and refreshes it, so a new ingest needs no restart | — |
| Answer | top-k chunks numbered `[1]..[k]` in the prompt; `/api/chat` with `think: false`; answer in the question's language, citing sources | `model`, `top_k`, `num_ctx`, `temperature`, `max_tokens`, `timeout` |
| API | stdlib `ThreadingHTTPServer` on 127.0.0.1: `GET /health`, `POST /query {q, top_k?}`, `POST /reindex {full?}`, CORS `*` | `port` |
| Widget | `kb-chat.js` (from Claude-kb's widget): API address from `window.KB_CHAT` in the KB's `kb-chat-config.js`; shown only on localhost; links resolved against the site root from Material's `#__config`; only cited sources listed; Markdown in answers rendered after HTML-escaping; last 50 messages kept per KB | — |
| Autostart | the KB's `hooks.py` calls `chat_autostart.start()` from `on_startup` and `stop()` from `on_shutdown`: only for `serve`, only with a `chat:` block, not when `autostart: false`, not when the port is taken; own process group; log in `logs/chat-server.log` | `autostart` |

## Approaches considered

- **Copy Claude-kb's FastAPI + Chroma server.** Rejected: three extra packages
  (chromadb is heavy on Windows), and it would still need the index fix. The
  stdlib server and numpy (already installed through docling) need nothing new.
- **Claude API for answers.** Better quality and faster, but costs money per
  question and sends text out. The owner chose local `qwen3.5:4b`.
- **`nomic-embed-text` for embeddings.** Kept as the default, but it is
  English-centric: in AI-kb a Dutch question about human-AI collaboration found
  nothing. `bge-m3` (multilingual, about 1.2 GB) found the right pages; both
  models fit on the GPU together (4.6 of 6 GB).
- **A separate start script.** Rejected in favour of the mkdocs hook, so the
  command the owner already uses starts everything.
- **Moving Claude-kb to `chat.py`.** Not done: Claude-kb uses `wiki/` instead of
  `docs/` and has about 36,000 chunks in Chroma. It got its own start/stop hook in
  its `status_page` plugin instead.

## Measured (AI-kb, GTX 1660 Ti)

- Index: 17 pages, 1,415 chunks, 3 min 41 s with nomic and 6 min 22 s with bge-m3.
- Answers: 8 to 17 s. The first question after a start takes 20 to 35 s while the model loads.

## Known limits

- Only `top_k` chunks reach the model, so a fact that ranks low is missed. In AI-kb,
  the KPMG finding that stronger governance gives clear improvement 3 to 6 times as
  often ranked about 49th.
- The Dutch of `qwen3.5:4b` is sometimes clumsy, and nuance can shift; check
  important claims through the source links.
- Single-turn: follow-up questions do not see the earlier conversation.
- Works only where Ollama runs; the published GitHub Pages site shows no chat.
- If mkdocs is killed hard instead of stopped, the chat server keeps running; the
  next `mkdocs serve` reuses it.
