# Through a gateway

A gateway that serves GPT through the Responses API and Claude through the Messages API with one key (for example
[LiteLLM](https://docs.litellm.ai/)) is set once in `~/.freehand/config.json`:

```json
{"gateway": {"api_base": "http://127.0.0.1:4000/v1", "api_key_env": "GATEWAY_API_KEY"},
 "model": "gw-gpt-6-astra", "reasoning_effort": "high"}
```

`/model` then lists every model the gateway serves, and the model's name picks the API: a name containing `claude-`
goes to the Messages API at the base without `/v1` (or `gateway.anthropic_api_base`), a name containing `gemini-` to
Chat Completions at the base (some gateways serve Gemini only there), anything else to Responses.

Switching between the two in a running session converts `transcript.json` to the other format and tells the model.
Earlier reasoning is left out, because it only verifies for the model that wrote it.

A gateway prefix such as `gw-` is ignored when looking up built-in prices and context windows.

## Extra request headers

A Chat Completions service that wants a header of its own beside the key (an API version, a workspace) takes it in
`request_headers`, an `openai-chat` setting sent with every request:

```json
{"provider": "openai-chat", "api_base": "https://example.com/v1", "api_key_env": "EXAMPLE_API_KEY",
 "request_headers": {"api-version": "2026-01-01"}}
```

It is an object of at most 50 headers. Each name is an RFC 9110 token of at most 100 characters, and each value is a
string of at most 2000 characters without control characters. `Content-Type` and `Authorization` are refused: Freehand
sets those itself.

## Checking an address before it is set up

```bash
freehand models --api-base https://example.com/v1 --api-key-env EXAMPLE_API_KEY
```

lists the models of an address that is not configured yet, with `--provider` for another provider's. It leaves
`config.json` alone and adds no key to `auth.json`. A Claude address (`--provider anthropic`) caches its model list
in `~/.freehand/models.json`. The ChatGPT sign-in is used only at OpenAI's own address.

## Pinning an account

`"accounts": {"gw-": "team-a"}` in `gateway` sends every `gw-` model to that one account behind the gateway, using
LiteLLM's deployment names: `gw-gpt-6-astra` goes out as `gw/gpt-6-astra@team-a`. This keeps the prompt cache on one
account instead of a random one per request. The session still shows and prices the model under its own name; other
models are not affected.
