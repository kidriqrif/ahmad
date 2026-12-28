# Model choices

> **2026-12-14, owner decision:** the local (Ollama) models are removed and every brain is online. What this
> file says about a local model or the on-laptop privacy check is history. See `README.md`.

## NVIDIA NIM (checked 2026-11-29 against `GET /v1/models` with the free key)

| Role  | Model                                    | Notes |
|-------|------------------------------------------|-------|
| heavy | `nvidia/nemotron-3.5-super-vl-120b-a12b` | Newer than the brief's `nemotron-3-super-120b-a12b`, which this key no longer lists. Also accepts images, so it is the free vision path for photos you send. |
| fast  | `nvidia/nemotron-3.5-lightning-30b-a3b`  | Same as the brief. |
| tiny  | `nvidia/nemotron-3.5-bolt-e4b`           | Same as the brief. Not used to label requests: that would send each request, private ones included, to NIM before the router could keep them home. The local model does the labelling. |
| alt heavy | `nvidia/nemotron-3-ultra-550b-a55b`  | Answered in 1.6 s on a trivial prompt. Kept as a fallback for hard tasks. |

**Reasoning must be switched off per request.** The 3.5 super and lightning models think by default. With a small
`max_tokens` they return `content: null` and `finish_reason: length`. Sending
`"chat_template_kwargs": {"enable_thinking": false}` fixes it:

- **super-vl:** 0.56 s.
- **lightning:** 3.3 s.

A `/no_think` prompt prefix does not work reliably. The NIM client sends the flag on every request unless a task needs reasoning.

Latency varies a lot run to run on the free tier. The router treats NIM as "fast but not guaranteed": it uses a 6 s timeout, then falls back to local.

**Free-tier limit (checked 2026-12-07).** About 40 requests a minute per model. This figure comes from forum
posts, not from NVIDIA: no official table was found, so treat it as an estimate. `TokenBucket(40)` in `brains.py`
uses it, and a 429 reply gets one retry after 0.5 s, then falls back to the local model. The limit is per key, and
the same key now also feeds claude-mem's note-taking (provider `openai-compatible`, preset `nvidia-nim`). Its
busiest minute so far was 11 requests (log of 2026-12-07, no 429 seen), so both fit, but Ahmad's bucket assumes
it has the whole budget. A chat answer starts while the judge decides whether the request is laptop work, and is
dropped if it is, so such a request uses one more. A 429 that survives the retry is audited as `brain.answer` `failed` with the error
`HTTPStatusError 429`, so it can be told from other HTTP failures. If those show up, lower the bucket or give
claude-mem its own key.

## Local (Ollama)
`llama3.2:3b` is the default chat model: 1.5 s for a warm short reply, 5.8 s from cold. `phi4-mini` and
`qwen3:4b-instruct` work but are slower.

**Privacy label model: `llama3.1:8b`** (`ahmad_label_model`, 4.9 GB download, about 5.6 GB in RAM). It was the only one
of five that passed the bar on 40 fresh requests: 18 of 20 private requests caught, 0 of 20 harmless ones flagged,
about 1.8 s per answer. The 3B chat model caught 5 of 20. It is not used for chat: its replies are about 2.3 times
slower (median 8.2 s against 3.5 s). Both models stay loaded, 8.2 GB of this laptop's 15.6 GB, which left only
0.7 GB free in the test, before speech to text and Kokoro are added. The `doctor` step now checks that the label
model is pulled, because a missing one fails open on every turn. `gemma3:4b`, `qwen2.5:7b-instruct` and
`qwen3:8b` failed and were removed. Avoid the plain `qwen3:4b` tag: it is a thinking model that ignores
`think: false`, takes about 20 s and answers with its reasoning. Numbers are in [benchmarks.md](benchmarks.md).
Tool-call reliability gets tested when
a phase first gives the local model tools.
