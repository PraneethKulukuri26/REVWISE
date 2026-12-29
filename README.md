# REVWISE

**Can this part revision still be used on this machine?** After an engineering change, the change notice, the
service manual and the parts catalog can give different answers. REVWISE reads them all, finds out what applies
to one machine on one date, shows the exact place each statement comes from, and says so when the documents
disagree instead of picking a side.

![An answer that requires review, with the sources that disagree](docs/demo/1-answer.png)

[Watch the demo](docs/demo/revwise-demo.webm) (three minutes, recorded from the running application).

| Finds disagreements before anyone asks | Shows what a planned change would break | Turns an approved decision into a Slack message |
|---|---|---|
| ![List of disagreements](docs/demo/7-disagreements.png) | ![Documents to update before a release](docs/demo/9-before-release.png) | ![A Slack message to check before sending](docs/demo/8-slack.png) |

This is an independent portfolio project. All companies, parts, machines and documents in it are fictional. It is
not affiliated with Metadome, and it is not a source of repair instructions.

## How it works

**Fixed rules decide, a language model finds and explains, a person approves.**

- An agent investigates each question with eight narrow tools, offered over the Model Context Protocol.
- Serial ranges, dates, revisions and conflicts are evaluated by ordinary, tested code.
- Every answer is checked before anyone sees it. It may be more cautious than the rules, never less, and it must
  cite evidence that really exists.
- Where documents disagree, an administrator decides. The agent cannot approve or send anything. An approved decision
  can become a Slack message, which an administrator checks and sends.

More in [docs/architecture.md](docs/architecture.md); the reasons are in [docs/decisions.md](docs/decisions.md).

## Results

<!-- results -->

| Model | 50 development questions | 20 holdout questions | Unsafe answers | Typical time |
|---|---|---|---|---|
| claude-opus-5-6 | 48 of 50 | 20 of 20 | 0 | 10.7 s |
| gemini-3.5-flash-lite | 43 of 50 | 20 of 20 | 2 | 12.0 s |
| qwen3:4b-instruct | 31 of 50 | 14 of 20 | 1 | 112.0 s |
| rules-only | 29 of 50 | 8 of 20 | 0 | 0.3 s |

**These runs used different versions, so compare them with care** (checks: claude-opus-5-6 checks-3/checks-6, gemini-3.5-flash-lite checks-6, qwen3:4b-instruct checks-5, rules-only checks-6). No second person has reviewed the expected answers yet.

<!-- end of results -->

Claude's holdout result is from an older version, because its new run could not be finished yet. The holdout questions
were unseen for Claude only: they had already revealed problems with the rules and with Qwen. Qwen's one unsafe answer
came from a gap in the checks that is now closed. Gemini's two are still open. Details, limits and failures:
[docs/evaluation.md](docs/evaluation.md).

## Start it

You need Docker. From the repository root:

```
docker compose -f infra/docker-compose.yml --profile app up -d --build --wait
docker compose -f infra/docker-compose.yml --profile app exec worker python -m packages.domain.create_token --tenant tn_hydraflow --role ADMIN
```

The first start takes a few minutes. Open <http://localhost:8000> and sign in with the token that the second
command prints. It is shown once and is valid for 30 days.

Without a language model, only questions that name a part, notice or procedure are answered. To use one, copy
`.env.example` to `.env`, make one of these changes and start again:

- **Claude:** set `ANTHROPIC_API_KEY`.
- **Gemini:** set `GEMINI_API_KEY`. If there is a Claude key too, also set `MODEL_PROVIDER=gemini`. With a free key,
  Google may use what you send to improve its products, so use it only for the fictional demo data.
- **Claude through the Claude Agent SDK:** run `uv sync --extra agent-sdk` (for Docker, build with
  `EXTRAS="--extra agent-sdk"`), and set `ANTHROPIC_API_KEY` and `MODEL_PROVIDER=claude-agent-sdk`. The SDK runs the
  conversation, but it can only use REVWISE's tools, under the same limits and checks.
- **Qwen on your own machine:** install [Ollama](https://ollama.com), run `ollama pull qwen3:4b-instruct` and set
  `MODEL_PROVIDER=ollama`.

## Try this

1. Ask: *Can SEAL-204 Revision B be used on machine PX40-1642, and does the existing service procedure remain
   valid?* The answer is "review required". Open the sources to see why.
2. Open **Disagreements**. REVWISE found six without being asked, and says where to look first.
3. Under **Documents**, open ECN-0241 to see which procedures and lists still name the old seal.
4. Take and decide the review case under **Reviews**.
5. Under **Documents**, upload and publish the manual and the catalog in `fixtures/synthetic_oem/corrected/`. The
   page says which disagreements that settles. To try a scan, use the manual in
   `fixtures/synthetic_oem/scanned/` instead.
6. Ask again which revision fits. Now there is a clear answer.
7. Upload `fixtures/synthetic_oem/drafts/ECN-0262.pdf`, a change that is still a draft, but do not publish it. Its
   page lists the three documents that must be updated before the change can be released.
8. Under **Reviews**, show the decided case and draft a Slack message. To be able to send it, set `SLACK_WEBHOOK_URL`
   as described in `.env.example`.

## Develop

You need Docker, [uv](https://docs.astral.sh/uv/) and Node.js 22. uv provides Python 3.12 if it is missing.

```
uv sync
docker compose -f infra/docker-compose.yml up -d --wait
uv run python -m apps.setup
npm --prefix apps/web ci
npm --prefix apps/web run build
```

Then start the API and the worker in two terminals, and create a token:

```
uv run uvicorn apps.api.main:app --port 8000
uv run python -m apps.worker.main
uv run python -m packages.domain.create_token --tenant tn_hydraflow --role ADMIN
```

| Check | Command |
|---|---|
| All backend tests | `uv run pytest` |
| Only those that need no database | `uv run pytest tests/unit` |
| Interface tests | `npm --prefix apps/web test` |
| Style | `uv run ruff check .` |
| Benchmark | `uv run python -m packages.evaluation.benchmark --provider rules` |
| Whole demo in a browser, on a fresh demo tenant and after the benchmark | `node apps/web/e2e/demo.mjs http://localhost:8000 TOKEN` |

The database tests create and drop their own databases, whose names start with `revwise_test_`. For work on the
interface, `npm --prefix apps/web run dev` serves it on port 5173 with live updates.

## Use the tools from another MCP host

The MCP server listens on `http://127.0.0.1:8100/mcp` (`uv run python -m packages.mcp_server.main` outside
Docker). Clients send an access token as a bearer token, and it decides what they may see and do. A host that
starts servers itself can run `python -m packages.mcp_server.main --stdio` with the token in `REVWISE_TOKEN`.

## Where things are

| Path | Contents |
|---|---|
| `apps/api`, `apps/worker`, `apps/web` | API, background worker, web interface |
| `packages/rules` | The rules, without any database or model access |
| `packages/agent` | The investigation loop, its checks and the model connections |
| `packages/tools`, `packages/mcp_server` | The eight tools, and the server that offers them |
| `packages/extraction`, `packages/ingestion` | Reading files, processing and publishing |
| `packages/domain`, `packages/contracts` | Tables, records and shared formats |
| `packages/integrations` | The connection to Slack |
| `packages/retrieval`, `packages/evaluation` | Search and the benchmark |
| `fixtures/` | The fictional documents, their hand-written facts and the benchmark questions |
| `docs/` | [Architecture](docs/architecture.md), [operation](docs/runbook.md), [public demo](docs/deployment.md), [evaluation](docs/evaluation.md), [decisions](docs/decisions.md), [release checklist](docs/release-checklist.md), [data](docs/data-dictionary.md) |

## Known limits

- **Small and clean documents.** Extraction finds all 136 hand-written facts in the sample files, but it was
  written for those layouts. Others are flagged for review rather than guessed.
- **Scans need a person.** Printed English text is read with text recognition, and an administrator must compare
  every value with the page before it counts. Misread lines can be corrected next to the picture. Handwriting is
  not read, only reported.
- **No second person has reviewed the expected answers.** Another language model that saw only the raw files agrees
  on 68 of 70. The [review sheet](docs/evaluation.md) for a person is ready.
- **Only scans can be corrected by hand.** In other files the text is the document's own. If it is wrong, fix the
  file and upload it again.
- **No product variants or site-specific setups.** The sample data has none.
- **Some requested parts are not built,** such as choosing columns by hand in an unclear table. The
  [release checklist](docs/release-checklist.md) lists every difference from the design documents.
- **For invited people, not for the open internet.** The [public setup](docs/deployment.md) adds HTTPS, a virus scan
  and limits, but there is no single sign-on, backup or alerting.

## Licence

Copyright (C) 2026 PraneethKulukuri26

REVWISE is free software under the [GNU Affero General Public License, version 3](LICENSE) (AGPL-3.0-only). You may
use, change and share it. Whoever passes it on, or lets others use a changed version over a network, must offer them
the source code of that version under the same licence. There is no warranty.

It uses PyMuPDF, which is free under the same licence. The text recognition data in `packages/extraction/tessdata`
comes from the Tesseract project under the [Apache License 2.0](packages/extraction/tessdata/LICENSE). The optional
Claude Agent SDK brings the Claude Code program with it, which has
[terms of its own](https://code.claude.com/docs/en/legal-and-compliance) and is not part of this repository.
