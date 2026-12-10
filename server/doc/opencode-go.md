# OpenCode Go session header (experimental)

## Why

OpenCode Go (`https://opencode.ai/docs/console/go`) rejects chat requests that
do not carry a stable `x-opencode-session` header and asks clients to identify
themselves with their own User-Agent:

```
Error code: 400 - Request is missing x-opencode-session and cannot be routed
efficiently.
```

pdf2zh-next builds its OpenAI client in
`translator/translator_impl/openai.py` without `default_headers`, and
`OpenAICompatibleSettings` has no field for custom headers, so no
`config.toml` or plugin setting can satisfy the gateway.

## Supported behavior

- The server appends the private flag `--zotero-opencode-session <id>` to the
  pdf2zh_next command; `utils/table_runtime.py` rewrites the command to run
  `utils/table_runner.py`, which installs `utils/opencode_session.py` before
  the real pdf2zh_next entry point runs.
- The patch wraps `OpenAITranslator.__init__` and rebuilds the client with
  `client.with_options(default_headers={...})`, so every request carries
  `x-opencode-session` plus `User-Agent: zotero-pdf2zh/1.0 (opencode-go-session)`.
  No installed package file is modified.
- Parent and fork/spawn translation workers both install the patch, because the
  translator is constructed inside pdf2zh_next's translation child.
- One session id per translation job, shared by the parent and its workers.
- The header is injected only for clients whose base URL is `opencode.ai`.
  A term-extraction translator pointing at another provider is left untouched,
  so the session id is never sent to a third party.
- Triggers when the plugin service is `opencode`, or when the API URL points at
  `opencode.ai` (fallback that keeps older plugins working).
- Refuses to run on the legacy pdf2zh engine, on the Windows standalone EXE
  (`--enable_winexe`), and in delegated mode
  (`ZOTERO_PDF2ZH_DELEGATED_NEXT=1`) instead of sending a headerless request.
- Unknown pdf2zh-next versions fail closed before any API call.

## Updating

Nothing lives inside the venv, so `update_packages.py` / uv reinstalls do not
remove the patch. What can break it:

1. **pdf2zh-next upgrade.** `SUPPORTED_PDF2ZH_NEXT` in
   `utils/opencode_session.py` is a whitelist; a new version is refused until
   it is verified. To verify:
   `PYTHONPATH=server python -m unittest discover -s server/tests -p 'test_opencode_session.py'`
   — `test_real_translator_client_is_patched` exercises the real
   `OpenAITranslator`, and `test_header_reaches_the_wire` asserts the header on
   an actual outgoing request. If both pass on the new version, add it to the
   whitelist.
2. **openai SDK upgrade.** The injection uses the public
   `with_options(default_headers=...)`; the install-time self-check verifies the
   headers really appear in `client.default_headers` and fails closed otherwise.
3. **Plugin upgrade.** The `opencode` preset in `llmApiEditor.xhtml` and the
   `next_service` menu entry are overwritten by a newer plugin. The URL
   fallback keeps working: a custom service pointed at `opencode.ai` still gets
   the header.
4. **Gateway policy change.** If Go changes the header name or requirements,
   pdf2zh_next's warmup request fails immediately and the gateway message shows
   up in the server log.

## Verification

Tests never call the API: they assert the header on a mock transport and on a
real `OpenAITranslator` client. End-to-end confirmation with a small PDF is
still required before relying on it.

## Risks

- Go is designed for OpenCode and similar coding agents and states that traffic
  is monitored for abuse. Using it as a PDF-translation backend is outside the
  intended use and may lead to rate limits or loss of the subscription.
- Restricted models (for example DeepSeek V4.1 Flash) additionally require
  **Settings › Privacy › Regions: Global** in the OpenCode Console.
- Go shares one allowance across models (5-hour, weekly and monthly limits).
