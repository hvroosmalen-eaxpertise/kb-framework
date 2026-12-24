# Design: "Add a source" page

- **Status:** proposed (issue #23)
- **Scope:** `pipeline/upload.py`, `pipeline/webpage.py`, `pipeline/server_autostart.py`,
  `assets/javascripts/kb-upload.js`, `.html` sources in `pipeline/ingest.py`
- **First user:** AI-kb

## Request

"In the wiki a special page must be created to upload a document or point to a URL
that provides information to be ingested."

## Approaches considered

- **Own local server, same pattern as the chat (chosen).** `mkdocs serve` starts it.
  It runs the existing `ingest.py`, so an upload gives the same result as the inbox.
- **Extra endpoints on the chat server.** Rejected: the chat server first builds its
  index, needs Ollama and numpy, and accepts requests from any site (CORS `*`), which
  is not acceptable for something that changes the KB.
- **Upload through GitHub (commit, then an Action ingests).** Would work from the
  published site, but the models run on the owner's machine and sources are not in git.

## Decisions

- **One job at a time.** Ingest edits `mkdocs.yml`, the glossary and git, so two runs
  would conflict. The job outcome comes from where `ingest.py` leaves the file, because
  its exit code is 0 even when a source failed.
- **Stopping mkdocs.** A running ingest writes to a log file, so it can finish without
  the server. Unfinished jobs show as "Interrupted" with a "Try again" button; they do
  not restart by themselves, because the old run may still be busy.
- **Web pages are a source type** (`.html`), extracted with trafilatura. HTML and
  `[[wikilinks]]` in the article text are escaped, so a page cannot run scripts in the wiki.
- **Same name is refused** (compared by page name) unless the user chooses to replace,
  because ingest would overwrite the existing page silently.
- **Port.** Each KB sets its own `upload.port`: 8005 for AI-kb, 8006 for EurSuRA-kb.
  A page that points to another KB's port would add its sources there.
- **Access.** Listens on 127.0.0.1; requests with a non-local `Origin` or `Host` get 403.

## Known limits

- Pages that need a login or JavaScript cannot be fetched; save them as PDF.
- SVG images stay on the web.
- An ingest started by hand at the same time is not detected.
