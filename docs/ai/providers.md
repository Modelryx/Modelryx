# AI provider adapters

Modelryx supports OpenAI models (the provider behind ChatGPT), Anthropic Claude,
Google Gemini, and an existing OpenAI-compatible gateway. Configure one chat
provider per server deployment. Existing callers keep using `AiGateway.answer()`
and `AiGateway.structured_chat()`; no frontend API change is required.

## Configuration

Set these values in the server environment or the deployment `.env`, then restart
the API and any backend workers that use AI:

```dotenv
MODELRYX_AI_CHAT_PROVIDER=openai
MODELRYX_AI_CHAT_API_KEY=replace-with-your-provider-api-key
MODELRYX_AI_CHAT_MODEL=replace-with-an-enabled-model-id
MODELRYX_AI_CHAT_MAX_OUTPUT_TOKENS=4096
MODELRYX_AI_REQUEST_TIMEOUT_SECONDS=60
```

| Provider setting | Service | Default base URL | Required model capability |
| --- | --- | --- | --- |
| `openai` | OpenAI | `https://api.openai.com/v1` | Chat Completions with JSON-schema output |
| `anthropic` | Claude | `https://api.anthropic.com/v1` | Messages with tool use (forced where the model allows it) |
| `gemini` | Gemini Developer API | `https://generativelanguage.googleapis.com/v1beta` | generateContent with JSON-schema output |
| `openai_compatible` | Existing/local gateway | No default; configure explicitly | Compatible chat/completions and structured output |

Use the model identifier enabled for your provider account. Switching providers
also requires changing the model and API key; a model name from another provider
is not portable. Keys are server-side API credentials. This integration does not
log in to the ChatGPT, Claude, or Gemini consumer applications.

For Claude, change `MODELRYX_AI_CHAT_PROVIDER` to `anthropic` and supply its model
and key. For Gemini, use `gemini` with its model and key. Native providers require
an explicit `MODELRYX_AI_CHAT_API_KEY` and model before chat is enabled.

`MODELRYX_AI_CHAT_BASE_URL` optionally overrides the selected provider's base URL,
including the API version prefix shown above. It must speak that provider's
protocol; this setting is for trusted deployment configuration. Native adapters
never inherit the legacy gateway URL or key.

## Existing gateway and embeddings

The default provider remains `openai_compatible`. Existing settings continue to work:

```dotenv
MODELRYX_AI_GATEWAY_BASE_URL=https://your-gateway.example/v1
MODELRYX_AI_GATEWAY_API_KEY=replace-me
MODELRYX_AI_CHAT_MODEL=your-chat-model
MODELRYX_AI_EMBEDDING_MODEL=your-embedding-model
MODELRYX_AI_EMBEDDING_DIMENSIONS=1536
```

In compatible mode, chat-specific URL/key settings override their legacy gateway
equivalents. A custom compatible endpoint can omit a key for a local deployment.
Without an explicit compatible URL, no chat request is sent.

Embeddings are configured independently of chat through `MODELRYX_AI_EMBEDDING_*`
(see [embedding providers](#embedding-providers-ai-09)). By default they use the
OpenAI-compatible gateway (`MODELRYX_AI_GATEWAY_*`). For example, Claude chat can
coexist with Voyage, Gemini or a local Ollama embedding model.
Leave the embedding model empty for structured/lexical operation without vectors.
Vector compatibility is bound to the gateway endpoint, model, dimensions,
preprocessing/chunking versions and `MODELRYX_AI_EMBEDDING_SPACE_VERSION` (default
`1`). Increase the explicit version when a provider replaces model weights under
the same name. API keys are not part of the fingerprint, so key rotation alone
does not require reindexing.

Existing vectors without this fingerprint are used only as lexical documents.
`GET /api/v1/ai/status` reports the configured space and compatible chunk count.
Administrators can use
`POST /api/v1/ai/index-missing?rebuild_embeddings=true&limit=100` repeatedly to
rebuild revisions lacking compatible vectors. Normal indexing and knowledge
indexing also stamp the fingerprint. Invalid response cardinality, duplicate or
missing indices, dimensions, booleans and non-finite values are rejected with a
normalized provider error. Query failures retain lexical results and surface a
warning in AI answers. [Retained revision-index generations](index-generations.md)
support staged builds, explicit atomic activation and validated rollback for a
bounded ready-revision corpus. Once a generation is active, use its management API
to switch models/space versions. Ordinary backfill updates the live projections
under that active configuration; it is not a replacement for a retained generation.
Changing chat providers does not require reindexing or changing embedding configuration.

## Embedding providers (AI-09)

`MODELRYX_AI_EMBEDDING_PROVIDER` selects where embeddings come from:

| Provider | Endpoint (default) | Key | Notes |
| --- | --- | --- | --- |
| `openai_compatible` (default) | `MODELRYX_AI_GATEWAY_BASE_URL`, `POST /embeddings` | gateway key | OpenAI, Azure-style gateways, vLLM, LM Studio, llama.cpp and other `/embeddings` servers |
| `voyage` | `https://api.voyageai.com/v1`, `POST /embeddings` | required | Sends `input_type` `document` or `query` and `output_dimension` (voyage-4/3.5 models offer 256, 512, 1024, 2048) |
| `gemini` | `https://generativelanguage.googleapis.com/v1beta`, `:batchEmbedContents` | required (`x-goog-api-key`) | Sends `taskType` `RETRIEVAL_DOCUMENT` or `RETRIEVAL_QUERY` and `outputDimensionality` (for example `gemini-embedding-001` at 768, 1536 or 3072) |
| `ollama` | `http://localhost:11434`, `POST /api/embed` | none | Local, on-premises models such as `embeddinggemma` or `nomic-embed-text`; nothing leaves the network |

```dotenv
MODELRYX_AI_EMBEDDING_PROVIDER=ollama
MODELRYX_AI_EMBEDDING_BASE_URL=http://embeddings-host:11434
MODELRYX_AI_EMBEDDING_MODEL=embeddinggemma
MODELRYX_AI_EMBEDDING_DIMENSIONS=768
MODELRYX_AI_EMBEDDING_ALLOWED_ORIGINS=["http://embeddings-host:11434"]
```

`MODELRYX_AI_EMBEDDING_BASE_URL` and `MODELRYX_AI_EMBEDDING_API_KEY` override the
defaults. The gateway key is only ever sent to the gateway URL; any other provider or
URL needs its own key. Set `MODELRYX_AI_EMBEDDING_SEND_DIMENSIONS=false` for an
OpenAI-compatible or Ollama server that rejects the `dimensions` field; its vectors
must still have the configured size or they are rejected.

**Any dimension.** `MODELRYX_AI_EMBEDDING_DIMENSIONS` accepts 16 to 4,000. The vector
columns have no fixed size (migration 0008), and every search compares only vectors of
the active embedding space and its size. Migrations create the HNSW index for 1,536;
for another size run, once:

```bash
python -m modelryx.vector_indexes ensure --dimensions 768
python -m modelryx.vector_indexes list
```

Search works without that index too (it scans the rows of that size), so the index
can be built before or after the vectors. Sizes above 2,000 are indexed as `halfvec`.

**Switching providers or sizes.** Provider, endpoint, model, dimensions and space
version together identify the embedding space; vectors from another space are never
compared. To switch without downtime, build a new [index generation](index-generations.md)
with the new settings (`POST /api/v1/ai/index-generations` accepts `model`,
`space_version` and `dimensions`), check it, then activate it; rollback reactivates the
previous one. Without generations, change the settings and run
`POST /api/v1/ai/index-missing?rebuild_embeddings=true` until every revision has a
vector in the new space; until then those revisions are found by text search only.

For a fully local setup (a local chat server and local embeddings, nothing leaving the
network), see [on-prem models](on-prem-models.md): supported servers, a compatibility
probe and the on-prem scorecard.

## Allowed provider destinations

Set `MODELRYX_AI_CHAT_ALLOWED_ORIGINS` and `MODELRYX_AI_EMBEDDING_ALLOWED_ORIGINS`
independently in the deployment environment. Use a JSON list of exact HTTP(S)
origins, for example `["https://api.openai.com"]` or `["http://model-gateway:8080"]`.
Each entry contains the scheme, host, and optional port. Keep API version paths
in the base URL settings. Use `[]` to disable a workload while keeping its
configuration, or `null` to permit its configured destination for compatibility.

Compose forwards these settings to the API and general worker. Apply the same
policy to every replica and recreate configured services after changing it.
Chat includes structured interpretation, generated explanations, and tool turns.
Embedding policy applies to both index builds and search queries. Modelryx checks
the destination before sending data and declines provider redirects. Configure
the final endpoint URL directly.

`/api/v1/ai/status` distinguishes available, unconfigured, and policy-blocked
workloads. A blocked provider leaves deterministic and lexical workflows available.
Staged vector builds require a permitted embedding provider, while lexical builds
can proceed with the embedding model left empty.

## Behavior and limits

All provider HTTP calls pass through [shared AI capacity admission](capacity.md),
including embeddings and each tool turn. Quotas, body limits and cooperative
request cancellation apply before dispatch; deterministic/lexical fallbacks remain
available where the domain caller supports them. Reserved quota and provider-reported
usage are recorded separately. Monetary spend enforcement is not implemented.

- OpenAI uses Chat Completions. Native requests use `max_completion_tokens` and
  omit temperature for reasoning-model compatibility. Compatible requests retain
  temperature zero and use `max_tokens`.
- Native OpenAI requests use non-strict JSON-schema guidance because domain
  schemas include optional fields and open metadata objects. Legacy compatible
  requests retain their strict-schema setting. Both are validated locally.
- Claude structured requests use one synthetic result tool. Models that accept forced
  tool choice are forced to call it; Claude Opus 5.5, Sonnet 5.5, Fable 5.1+ and Mythos
  5.1+ reject forced tool choice, so the adapter sends `auto` and an instruction to call
  the tool (`MODELRYX_AI_CHAT_FORCED_TOOL_CHOICE=auto|always|never`). Its returned input
  is data only; the adapter never executes model-selected operations.
- Gemini uses system instructions and `responseJsonSchema`, authenticates with
  the API-key header, and excludes thought parts from returned answers.
- Every structured result must be an object matching the supplied JSON Schema.
  Domain callers retain their additional Pydantic and engineering validation.
- Empty, malformed, refused, safety-blocked, or truncated native responses raise
  normalized errors. Existing feature callers can use their deterministic fallbacks.
  Gateway HTTP/network errors omit raw provider bodies and credentials.
- The timeout applies to each HTTP request. No adapter automatically retries or
  sends data to another provider. Optional bounded tool orchestration is described
  in [tool support](tools.md).
- Streaming (S8): when Ask Modelryx is followed through its streaming endpoint, tool
  turns made after tool evidence exists are requested as streams (OpenAI and compatible
  `"stream": true`, with `stream_options.include_usage` for native OpenAI only; Claude
  `"stream": true`; Gemini `:streamGenerateContent?alt=sse`). The adapter rebuilds the
  provider's ordinary response from the events (text, tool calls, Claude thinking blocks and
  signatures, Gemini thought signatures) and validates it exactly like a non-streamed one.
  The same admission, byte limit (counted on the raw stream) and usage accounting apply,
  and the request's cancel flag and deadline are checked between events. Set
  `MODELRYX_AI_CHAT_STREAMING_ENABLED=false` for a gateway that cannot stream; progress
  events and the final answer still stream to the browser.

Run `GET /api/v1/ai/status` to inspect chat and embedding availability. Availability
indicates configuration, not a successful provider connectivity check. Validate
your selected model with synthetic data before enabling confidential workloads.
Existing authorization boundaries still apply; source text and questions sent to
the configured provider are engineering-data disclosures.

## Protocol references

- [OpenAI Chat Completions](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create)
- [Anthropic tool use](https://platform.claude.com/docs/en/agents-and-tools/tool-use/overview)
- [Gemini generateContent](https://ai.google.dev/api/generate-content)
- [Gemini structured output](https://ai.google.dev/gemini-api/docs/structured-output)
