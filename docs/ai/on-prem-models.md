# On-prem models (L3)

Ask Modelryx can run entirely on your own hardware: a local chat model behind an
OpenAI-compatible server, and a local embedding model. Questions, tool results and
engineering text then never leave your network. This page covers the supported servers,
the settings, a compatibility probe, and the on-prem scorecard that tells you whether a
local model is good enough to use.

Nothing about the assistant changes on-prem: the same read-only tools, permissions,
citations, claim checks and deterministic fallbacks apply. Only the model is different,
so its quality has to be measured, not assumed.

## What you need from the server

A local server must offer `POST /v1/chat/completions` with:

| Capability | Used for | If missing |
| --- | --- | --- |
| `response_format` with `json_schema` | Search interpretation, claim verifier, explanations | Model search falls back to the deterministic parser |
| `tools` and tool calls in the reply | Ask Modelryx tool loop | Answers show verified results only |
| Following `tool_choice: "required"` | First turn must read data through a tool | The model may answer without evidence; Ask Modelryx then drops the answer and shows verified results |
| `stream: true` (server-sent events) | Answer text appears while it is written | Set `MODELRYX_AI_CHAT_STREAMING_ENABLED=false` |

Modelryx sends `temperature: 0`, `max_tokens`, `parallel_tool_calls: false` and, for
structured output, `"strict": true` to compatible servers. A tool-call reply may end with
`finish_reason` `tool_calls` or `stop` (several local servers send `stop`); the calls are
validated either way. No API key is needed for a local server.

Choose a model that is trained for tool calling and follows instructions well, for
example a recent Qwen, Llama, Mistral or Gemma instruct model. Small models (under about
14B parameters) usually miss the citation rules; measure before deciding.

## Servers

| Server | Chat base URL | Notes |
| --- | --- | --- |
| [Ollama](https://docs.ollama.com/api/openai-compatibility) | `http://<host>:11434/v1` | Easiest. Ignores `tool_choice`, so "required" is only a request in the prompt; check `tool_call` in the probe. Also serves embeddings at `/api/embed` |
| [vLLM](https://docs.vllm.ai/en/latest/features/tool_calling/) | `http://<host>:8000/v1` | Best throughput on a GPU server. Start with `--enable-auto-tool-choice --tool-call-parser <parser for the model>`; `required` uses structured outputs. Some parsers reject `parallel_tool_calls: false`: the probe shows an HTTP 400 |
| [llama.cpp `llama-server`](https://github.com/ggml-org/llama.cpp/blob/master/docs/function-calling.md) | `http://<host>:8080/v1` | Start with `--jinja` so tool calls are parsed from the model's chat template |
| [LM Studio](https://lmstudio.ai/docs/developer/openai-compat/tools) | `http://<host>:1234/v1` | Desktop app; good for trying models on a workstation, not for a shared server |

Examples (adjust the model):

```bash
ollama pull qwen3:32b && ollama pull embeddinggemma
vllm serve Qwen/Qwen3-32B --enable-auto-tool-choice --tool-call-parser hermes
llama-server -m qwen3-32b-q4_k_m.gguf --jinja --port 8080
```

## Settings

```dotenv
MODELRYX_AI_CHAT_PROVIDER=openai_compatible
MODELRYX_AI_CHAT_BASE_URL=http://model-host:11434/v1
MODELRYX_AI_CHAT_MODEL=qwen3:32b
MODELRYX_AI_CHAT_ALLOWED_ORIGINS=["http://model-host:11434"]

MODELRYX_AI_EMBEDDING_PROVIDER=ollama
MODELRYX_AI_EMBEDDING_BASE_URL=http://model-host:11434
MODELRYX_AI_EMBEDDING_MODEL=embeddinggemma
MODELRYX_AI_EMBEDDING_DIMENSIONS=768
MODELRYX_AI_EMBEDDING_ALLOWED_ORIGINS=["http://model-host:11434"]

# Local models are slower than hosted ones; give each request more time.
MODELRYX_AI_REQUEST_TIMEOUT_SECONDS=120
MODELRYX_AI_TOOL_TIMEOUT_SECONDS=60
```

- Always pin both `*_ALLOWED_ORIGINS` to the local origin. A mistyped or changed base URL
  is then blocked instead of sending engineering data elsewhere. Leave
  `MODELRYX_AI_GATEWAY_BASE_URL` and every hosted API key unset.
- Inside Docker Compose, `localhost` is the container itself. Use the model host's name
  or `host.docker.internal`.
- A new embedding model is a new embedding space: build and activate a new
  [index generation](index-generations.md), and for a size other than 1,536 run
  `python -m modelryx.vector_indexes ensure --dimensions 768` once (see
  [providers](providers.md#embedding-providers-ai-09)).
- Size the server for your users. Each Ask Modelryx question makes up to
  `MODELRYX_AI_PROVIDER_MAX_CALLS_PER_REQUEST` model calls; the shared
  [capacity limits](capacity.md) keep Modelryx from sending more at once than you allow.

## Compatibility probe

Run this on the Modelryx server after changing the settings. It sends a few small
synthetic requests (no engineering data) through the same code Ask Modelryx uses:

```bash
python -m modelryx.ai_probe --markdown
python -m modelryx.ai_probe --output probe.json          # JSON for the scorecard
python -m modelryx.ai_probe --provider openai_compatible:llama3.3:70b \
    --base-url http://model-host:11434/v1                # try another model first
```

| Check | Passes when |
| --- | --- |
| `structured_output` | A JSON-schema answer with the right values |
| `tool_call` | The model calls the read-only tool when it must |
| `tool_answer` | After the tool result, the model answers in text and cites it as `[T1]` |
| `streaming` | The same answer arrives as a stream; reports time to first text |
| `embeddings` | Document and query vectors of the configured size |

The report also lists each destination as `loopback`, `private` or `public`, and whether
it is pinned. `local_only` is true only when every destination is loopback or a private
network. The command exits 1 when a required check fails.

## On-prem scorecard

A local model is "on-prem ready" when it meets the **same quality and latency bars as the
pilot release gates** ([pilot-release.md](pilot-release.md)), plus compatibility and
privacy. `scripts/check_ai_onprem_scorecard.py` checks it from dated evidence files:

| Row | Evidence | Passes when |
| --- | --- | --- |
| Compatibility | probe report | Every required probe check passes for the release model and commit |
| Privacy | probe report | Every destination is loopback or private, and pinned by allowed origins |
| Search interpretation | provider search evaluation | Critical filters at least 98%, model answers at least 95% |
| Assistant quality | assistant evaluation | Pass rate 85%, supported claims 98%, zero forbidden facts, and the other assistant bars |
| Search latency | provider benchmark | Assisted search p95 under 5 s, structured search p95 under 500 ms |
| First text | provider benchmark | First streamed text p95 under 2 s |

Steps:

```bash
python scripts/check_ai_onprem_scorecard.py --template > onprem/scorecard.json
python -m modelryx.ai_probe --output onprem/probe.json
cd server
python -m modelryx.engineering_search.evaluation \
    --corpus tests/search/search_reliability_v1.json \
    --schema tests/search/search_reliability.schema.json --partition locked \
    --provider openai_compatible:qwen3:32b --base-url http://model-host:11434/v1 \
    --output ../onprem/search.json
python -m modelryx.assistant.evaluation --eval-set tests/ai_eval/assistant_eval_v1.json \
    --provider openai_compatible:qwen3:32b --base-url http://model-host:11434/v1 \
    --output ../onprem/assistant.json
cd ..
python scripts/benchmark_ai_pilot.py onprem/benchmark-provider-profile.json \
    --url http://localhost:8000 --iterations 200 --warmups 1 > onprem/benchmark.json
python scripts/check_ai_onprem_scorecard.py onprem/scorecard.json --markdown
```

Fill in the manifest's `release`: `commit`, `chat_model` (`openai_compatible:<model>`),
the search corpus and assistant question set versions, `dataset`, `hardware` and
`server` (for example "Ollama 0.13, 2x L40S"). The benchmark profile is the pilot's
provider profile (`python scripts/benchmark_ai_pilot.py --template`), run against a
Modelryx server configured with the local model; see [pilot-release.md](pilot-release.md).

**Side by side with a hosted model (optional).** Set `release.baseline_model` (for
example `anthropic:claude-sonnet-5-5`) and add the same two evaluations run for that
model as `baseline_search_provider` and `baseline_assistant_eval`. The scorecard then
shows each quality metric for both models and the difference. The comparison is
information only; the rows above decide readiness.

`--require-all` exits 1 until every row passes. Keep the evidence files with the release.

## What stays local

With both providers local and pinned, these never leave your network: questions,
conversation turns, tool results (part data, BOMs, drawing values, knowledge text),
search interpretations, embeddings of revision documents and queries, and evaluation
traffic. Modelryx itself makes no other outbound AI calls. The usual
[authorization boundaries](overview.md) still apply to what each user can see.
