# Model choices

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

## Local (Ollama)
`llama3.2:3b` is the default: 1.5 s for a warm short reply, 5.8 s from cold. `phi4-mini` and `qwen3:4b-instruct` work
but are slower. Avoid the plain `qwen3:4b` tag: it is a thinking model that ignores `think: false`, takes about 20 s
and answers with its reasoning. Numbers are in [benchmarks.md](benchmarks.md). Tool-call reliability gets tested when
a phase first gives the local model tools.
