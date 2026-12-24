# AI Documentation

Modelryx's AI subsystem is a set of bounded consumers of authoritative engineering data. Structured search, comparisons, validation, and BOM analysis work without a model provider. Optional OpenAI, Anthropic Claude, Gemini, or compatible chat providers add interpretation, read-only tool calling and generated answers; an independently configured embedding provider (an OpenAI-compatible gateway, Voyage AI, Gemini or a local Ollama model, at any vector size) enables vector retrieval.

## Core Documentation

- **[user-guide.md](./user-guide.md)** — Ask Modelryx user guide: where to ask, example questions, reading answers (also in the panel's **Guide** view)

- **[viewer-control.md](./viewer-control.md)** — How Ask Modelryx finds and shows parts in the 3D preview, with undo, and what comes next
- **[tools.md](./tools.md)** — Read-only tool catalog, provider execution loop, limits, and enablement
- **[controlled-actions.md](./controlled-actions.md)** — Typed action proposals (fix item properties, open a draft change, run validation) that change nothing until the user confirms, and the zero-unconfirmed-writes audit check
- **[mcp-server.md](./mcp-server.md)** — Modelryx MCP server: the read-only tools for Claude Desktop, Claude Code, IDEs and other agents, with personal tokens
- **[providers.md](./providers.md)** — Configure OpenAI, Claude, Gemini, or a compatible chat gateway
- **[on-prem-models.md](./on-prem-models.md)** — Run Ask Modelryx on local models (Ollama, vLLM, llama.cpp, LM Studio): settings, compatibility probe and the on-prem scorecard
- **[capacity.md](./capacity.md)** — Shared provider concurrency, admission quotas, cancellation, and usage records
- **[feedback.md](./feedback.md)** — Private search/assistant/global-query corrections, independently reviewed evaluation candidates, and the organization glossary learned from them
- **[knowledge-refresh.md](./knowledge-refresh.md)** — Durable refresh jobs, recovery, retries, and freshness
- **[index-generations.md](./index-generations.md)** — Retained revision-index builds, activation, and rollback
- **[design-spec.md](./design-spec.md)** — AI design specification (target architecture, contracts, release gates) with its December 2026 implementation status
- **[overview.md](./overview.md)** — Architecture, capability map, trust boundaries, and configuration
- **[assistant.md](./assistant.md)** — Context-aware assistant implementation, intents, and tool lifecycle
- **[engineering-search.md](./engineering-search.md)** — Deterministic search behavior, validation gates, and evaluation framework
- **[model-evaluation.md](./model-evaluation.md)** — Provider-mode search evaluation and the assistant evaluation set (accuracy, latency, cost per model)
- **[Pilot qualification](../development/testing.md#ask-modelryx-pilot)** — Repeatable checks and timed review tasks
- **[pilot-release.md](./pilot-release.md)** — Pilot release gates, evidence commands, the gate check and the Preview label

## Quick Reference

### Key Capabilities

| Capability | Deterministic Foundation | Optional Model Assistance |
| --- | --- | --- |
| Engineering search | Validated structured request, SQLAlchemy query construction, stable ranking | Natural-language interpretation and embeddings |
| Assistant | Allowlisted intents and tools, authorized server context, suggested questions, follow-ups | Read-only tool calling with cited, claim-checked answers |
| Revision comparison | Versioned deterministic diff engine | Evidence-cited explanation |

On a saved revision comparison, choose **Category** under **Ask Modelryx** to
focus on a saved category such as BOM structure or drawings. The answer uses
that comparison's recorded differences and reports when its evidence is unavailable.

### Configuration

For a compatible chat and embedding gateway, set the following server environment values. See [provider configuration](providers.md) for native chat adapters and separate chat credentials:

```dotenv
MODELRYX_AI_GATEWAY_BASE_URL=https://your-gateway.example/v1
MODELRYX_AI_GATEWAY_API_KEY=replace-me
MODELRYX_AI_CHAT_MODEL=your-chat-model
MODELRYX_AI_EMBEDDING_MODEL=your-embedding-model
MODELRYX_AI_EMBEDDING_DIMENSIONS=1536
```

### API Endpoints

- `POST /api/v1/ai/assistant/messages` — Assistant message handler
- `GET /api/v1/ai/assistant/conversations` — The caller's conversations, newest first
- `GET /api/v1/ai/assistant/conversations/{conversation_id}` — Conversation history
- `DELETE /api/v1/ai/assistant/conversations/{conversation_id}` — Delete an owned conversation
- `POST /api/v1/ai/search` — Natural-language engineering search
- `POST /api/v1/ai/query` — Legacy indexed-text and assembly-impact query (API clients and the pilot benchmark)
- `GET /api/v1/ai/status` — Gateway and indexing status
- `POST /api/v1/ai/items/{item_id}/revisions/{revision_id}/index` — Refresh revision indexing

## Design Principles

- **Deterministic first**: Structured search and engineering analysis work without a provider; generated answers and vector retrieval require their corresponding configuration.
- **Authorization enforced**: Access control is applied before retrieval and at response time.
- **Never mutative**: AI explanations cannot change engineering findings, lifecycle, or approval state.
- **Audited and bounded**: Tool calling uses an allowlisted read-only catalog, validated arguments, execution limits, and audit records. It is on by default once a chat provider is configured and can be turned off with `MODELRYX_AI_TOOL_CALLING_ENABLED=false`; see [tool configuration](tools.md).

## See Also

- [Platform Architecture](../architecture/platform-architecture.md) — System overview
- [PartMetadata v1](../architecture/partmetadata-v1.md) — Metadata schema
