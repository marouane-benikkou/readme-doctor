# readme-doctor

An agent that audits a repository README: every command it documents, every path
it points at, every link it offers. It reports what would fail if a new
contributor followed the README today.

Built for the [Sentry Agent Tracing Challenge](https://dev.to/challenges/sentry-2026-12-02):
the agent is small on purpose, because the point is what its traces show.

## What it does

1. Reads `README.md`.
2. Pulls out the commands in fenced code blocks and the links.
3. Checks each one: `npm run <name>` against `package.json`, file paths against
   the repository, URLs with an HTTP request.
4. Calls `finish` with one finding per item: `ok`, `broken` or `unknown`.

## Two versions

| | v1 | v2 |
| --- | --- | --- |
| README | full text, re-sent every turn | one outline call |
| checks | one item per call | batched, links in parallel |
| failed request | reported as `ok` | reported as `unknown` with the error |

`v1` is the first attempt and it is kept in the repository on purpose. Its URL
checker catches every exception - DNS, timeout, 404, 500 - and returns
`{"ok": true, "status": "unknown"}`. The audit therefore ends with "no broken
links" while four links are dead.

## Run it

```bash
pip install -r requirements.txt
export GEMINI_API_KEY=...      # Google AI Studio key
export SENTRY_DSN=...          # optional: without it the run is not traced
python agent.py --version v1 --repo fixtures/sample-repo
python agent.py --version v2 --repo fixtures/sample-repo
```

Each run prints a line and writes `runs/<version>-<timestamp>.json` with the
per-call token counts, latency and tool calls, so every number in the write-up
can be checked against a file.

## Tracing

`agent.py` initialises `sentry-sdk` 3.x with the Google Gen AI integration, so
each `generate_content` call becomes a span with its token usage. On top of that
it opens:

- `invoke_agent readme-doctor <version>` for the whole run, with a
  `gen_ai.conversation.id` so runs group in Conversations;
- `execute_tool <name>` for every tool call, carrying the arguments, the result
  and, when the check itself failed, an error status.

## Tests

```bash
python -m unittest discover -s tests -v
```

No model and no API key: the tool layer is tested against the fixture and a
local HTTP server.

## The fixture

`fixtures/sample-repo` is a README with the drift a real project collects: two
npm scripts that no longer exist, a seeding script that was deleted, and four
links that answer 404, 404, 503 or nothing at all.
