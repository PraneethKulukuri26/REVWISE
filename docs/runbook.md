# Running REVWISE

## Services

| Command | Address |
|---|---|
| `uv run uvicorn apps.api.main:app --port 8000` | <http://localhost:8000>, API description at `/docs` |
| `uv run python -m apps.worker.main` | none; several can run at once |
| `uv run python -m packages.mcp_server.main` | `http://127.0.0.1:8100/mcp` |

With Docker, `docker compose -f infra/docker-compose.yml --profile app up -d --build --wait` starts all of them.
All ports are bound to this machine only. For a public address, see [deployment.md](deployment.md).

## Settings

Set them in the environment or in `.env`. All are optional; `.env.example` lists them with their defaults.

## Common tasks

| Task | Command |
|---|---|
| Update the tables after pulling changes | `uv run python -m apps.setup` |
| Reset the demo tenant | `uv run python -m packages.domain.seed_demo`, then `uv run python -m packages.retrieval.index` |
| Create an access token | `uv run python -m packages.domain.create_token --tenant tn_hydraflow --role ADMIN` |
| See who has access, or take it away | `uv run python -m packages.domain.tokens list`, then `... revoke MEMBERSHIP_ID` |
| Rebuild search, for example after changing the model | `uv run python -m packages.retrieval.index` |
| Run the benchmark | `uv run python -m packages.evaluation.benchmark --provider rules` |
| Continue an interrupted benchmark | the same with `--resume RUN_ID` |
| Rebuild the sample documents | `uv run python -m fixtures.synthetic_oem.build_documents` |

Resetting the demo tenant deletes everything uploaded to it, its investigations and its reviews. Benchmark
results, users and tokens are kept.

## Logs

Every service writes one JSON object per line. `docker compose -f infra/docker-compose.yml logs api worker mcp` shows
them.

| `event` | Says |
|---|---|
| `request` | Method, route, status, error code, time and `request_id`, which is also sent back as `X-Request-ID` |
| `tool_call` | Tool, error code and time, for the agent and for other MCP hosts |
| `document_read` | Pages, scanned pages, claims, lowest confidence, findings, how often it was read before, time since the upload |
| `documents_checked` | New, settled and open disagreements after the daily check |
| `investigation_finished` | Model, instructions, number of calls, tokens, outcome, waiting and working time |

## Keeping and deleting data

Nothing is deleted automatically. That is fine for the fictional demo data. Before real data is used, someone must
decide how long documents, questions, logs and backups are kept, and who may delete them.

## When something goes wrong

| What you see | Cause | What to do |
|---|---|---|
| "The server cannot be reached" | The API is not running | Start it, or `docker compose ps` |
| A document stays on "Being read", or a question on "Waiting" | No worker is running | Start the worker |
| A document shows "Failed" | The file is damaged, protected or contains active content | The page says which. Fix the file and upload it again |
| "Compare every value read from the scan with its page first" | The document was scanned | Open each source and tick the value if it matches. If one is wrong, use "Correct the text" |
| "The correction ... no longer fits what is read there" | The page is recognised differently than when the correction was made, for example after an update | Make the correction again |
| "There is no room for a line below this one" | Two lines stand close together, so nothing can be missing between them | Correct one of the two lines instead |
| "The scan has only about ... dots per inch" | The copy is too coarse to be read reliably | Scan it again with at least 200, better 300 |
| "The page looks scanned, but no text was found on it" | The page is empty, handwritten or turned on its side | Turn or replace the page and upload the file again |
| "The published documents would not fit together" | A document names a part or revision that no published part master lists | Publish the part master first |
| "No Anthropic key was found" | `ANTHROPIC_API_KEY` is empty | Set it and restart the worker |
| "No Gemini key was found" | `GEMINI_API_KEY` is empty | Set it and restart the worker |
| "The Gemini key was not accepted" | It is mistyped, revoked, not allowed for the Gemini API, or less than a minute old | Check it in Google AI Studio. A new key can take a minute |
| "Google reports that ... is overloaded" | Too many people use this model at the moment; REVWISE has already tried up to three times | Ask again later, or set another model, such as `GEMINI_MODEL_ID=gemini-3.5-flash-lite` |
| "The limit of your Gemini key is reached" | Free keys allow only a few requests per minute and day, and one question needs several | Wait, or turn on billing for the key's project |
| "Ollama does not have ..." | The model was not downloaded | `ollama pull qwen3:4b-instruct` |
| "A chosen document is no longer published" | It was withdrawn after the question was asked | Click "Ask again" and choose the documents again |
| "The language model did not answer in time" | A local model is too slow, or memory is short | Set `OLLAMA_GPU_LAYERS=99` as described in `.env.example`, close other programs, or use a smaller model |
| "Ollama returned error 500" | Its model process crashed, usually because the graphics card is full. REVWISE has already tried twice | Close programs that use the graphics card, or set a smaller `OLLAMA_GPU_LAYERS` |
| "The model's own answer did not pass the checks" | The model contradicted the rules three times | The answer shown is the rules' own. Open the steps to see what happened |
| "Search by meaning was not available" | The search model could not be loaded | Check the connection once; it is downloaded on first use |
| A run "stopped unexpectedly several times" | The worker was killed while working on it | Look at the worker's log, then ask again |

## Backups

Everything is in the Postgres database and in the storage folder (`var/storage`, or the `revwise-data` volume).
Back up both together. Search passages, page images and engineering records can be rebuilt; uploaded files,
claims, reviews and the audit trail cannot.
