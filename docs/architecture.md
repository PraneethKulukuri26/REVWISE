# Architecture

REVWISE answers questions such as "can this part revision be used on this machine?" from uploaded documents.
The central idea is a split of duties: **fixed rules decide, a language model finds and explains, a person
approves.**

```mermaid
flowchart LR
  browser[Web interface] --> api[API]
  host[Other MCP hosts] --> mcp[MCP server]
  api --> db[(Postgres)]
  api --> files[(File storage)]
  worker[Worker] --> db
  worker --> files
  worker --> agent[Agent loop]
  agent <--> model[Claude, Gemini, Qwen or no model]
  agent -- MCP --> tools[Eight tools]
  mcp --> tools
  tools --> rules[Rules]
  tools --> search[Search]
  tools --> db
  search --> db
```

## Parts

| Part | Does | Must not |
|---|---|---|
| `apps/api` | Signs people in, checks permissions, accepts files and questions, serves the web interface | Read uploaded files or call a model |
| `apps/worker` | Reads files, runs investigations and benchmarks | |
| `packages/extraction` | Turns a file into pages and claims, each with its exact place | Touch the database or network |
| `packages/domain` | Tables, and the engineering records built from published claims | |
| `packages/rules` | Decides applicability, revision history and conflicts | Know about databases, models or MCP |
| `packages/retrieval` | Finds passages by name, words and meaning | Decide anything |
| `packages/tools` | The eight tools, with permission checks | Offer SQL, files, a shell or web access |
| `packages/mcp_server` | Offers the tools over the Model Context Protocol | Contain logic of its own |
| `packages/observability.py` | One log format for all services | Log questions, answers or keys |
| `packages/agent` | The investigation loop, the model connections and the checks on every answer | Trust a model's answer |

## From a file to an answer

1. **Upload.** The API checks type and size, stores the file under its checksum and queues it.
2. **Read.** The worker refuses scripts, macros and damaged files, recognises the text of scanned pages, then
   extracts claims. Each keeps its quote and page or row. Whatever is not understood becomes a finding.
3. **Publish.** An administrator decides that a document counts, and confirms every value that came from a
   scan. Misread lines can be corrected first; the file is then read again with them. The engineering records are
   rebuilt from all published claims, or nothing changes if they would contradict each other in structure.
   Publishing also compares all documents with each other, and so does a daily check. The **Disagreements** page
   lists what does not match, with an owner and a due date, without anyone having to ask.
   A change notice that is not in force yet can be tried first: its page shows what would have to be updated.
4. **Ask.** The worker starts an investigation. The model chooses tools; each call is checked, limited and stored.
5. **Check.** Code compares the model's answer with what the tools returned: the status may not be less cautious
   than the rules, every finding needs real evidence, and no part or serial may be invented.
6. **Review.** Where documents disagree, a person decides. The decision is recorded and changes no document.

## Trust boundaries

- **Between tenants.** The API, tools and worker use a database role that Postgres restricts to one tenant's
  rows. A query that forgets to filter returns nothing extra. Another tenant's ids look like ids that do not
  exist.
- **Around documents.** Text from uploads is data. It reaches a model only inside tool results, and it cannot
  change permissions, tools or rules. Files are parsed in the worker, not in the API.
- **Around the model.** The model has no credentials and no access except the tools. It cannot approve, publish or
  send anything. Only an administrator can, for an approved decision and to one Slack channel (D58).
- **Around keys.** Only the worker uses the Anthropic and Gemini keys. It never reaches the browser, the logs or the
  database. Access tokens are stored as hashes.

Why things are the way they are: [decisions.md](decisions.md).
