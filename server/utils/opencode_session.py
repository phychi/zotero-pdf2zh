"""OpenCode Go session-header support for the OpenAI-compatible translator.

OpenCode Go (https://opencode.ai/docs/console/go) rejects chat requests that do
not carry a stable ``x-opencode-session`` header and asks clients to identify
themselves with their own User-Agent. pdf2zh_next builds its OpenAI client
without custom headers and exposes no configuration field for them, so the two
headers are injected here at runtime:

* no installed package file is modified;
* the patch only runs inside the translation child process (and its workers),
  installed through the existing ``table_runner`` bootstrap;
* unknown pdf2zh-next versions fail closed before any API request is sent;
* only clients pointed at opencode.ai get the header, so the session id is
  never sent to a third-party endpoint and a term-extraction translator that
  uses another provider keeps working.
"""

from __future__ import annotations

import logging
import uuid
from importlib.metadata import PackageNotFoundError, version
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

# Private flag consumed by utils/table_runtime.py + utils/table_runner.py.
FLAG = "--zotero-opencode-session"
SESSION_HEADER = "x-opencode-session"
SERVICE_NAME = "opencode"
# Go 要求客户端使用自己的 User-Agent, 而不是通用 SDK / HTTP 库名。
USER_AGENT = "zotero-pdf2zh/1.0 (opencode-go-session)"
# 已逐版本验证 OpenAITranslator 构造方式与 with_options(default_headers=...) 行为。
SUPPORTED_PDF2ZH_NEXT = {"2.10.2"}
_OPENCODE_HOST = "opencode.ai"


def is_opencode_service(service) -> bool:
    return str(service or "").strip().casefold() == SERVICE_NAME


def is_opencode_url(url) -> bool:
    try:
        host = (urlsplit(str(url or "").strip()).hostname or "").casefold()
    except ValueError:
        return False
    return host == _OPENCODE_HOST or host.endswith("." + _OPENCODE_HOST)


def resolve_reason(service, api_url) -> str | None:
    """Return why the session header must be sent ("service"/"url"), or None.

    The explicit ``opencode`` service is the supported entry point. The URL
    fallback keeps older plugins working: a custom service pointed at
    opencode.ai needs the same header, and sending it to Console's
    pay-as-you-go endpoint is accepted as well.
    """
    if is_opencode_service(service):
        return "service"
    if is_opencode_url(api_url):
        return "url"
    return None


def new_session_id() -> str:
    """One stable id per translation job, shared by the parent and its workers."""
    return "ses_" + uuid.uuid4().hex


def _headers(session_id: str) -> dict[str, str]:
    return {SESSION_HEADER: session_id, "User-Agent": USER_AGENT}


def _is_opencode_client(client) -> bool:
    return is_opencode_url(str(getattr(client, "base_url", "") or ""))


def _verify(client, session_id: str) -> None:
    headers = {
        str(name).casefold(): value
        for name, value in dict(client.default_headers).items()
    }
    if headers.get(SESSION_HEADER) != session_id:
        raise RuntimeError(
            "OpenCode 会话头注入自检失败（x-opencode-session 未生效）；"
            "翻译已在 API 调用前停止。"
        )
    if headers.get("user-agent") != USER_AGENT:
        raise RuntimeError(
            "OpenCode 会话头注入自检失败（User-Agent 未生效）；"
            "翻译已在 API 调用前停止。"
        )


def _apply(client, session_id: str):
    with_options = getattr(client, "with_options", None)
    if not callable(with_options):
        raise RuntimeError(
            "当前 openai SDK 不支持 with_options(default_headers=...)，"
            "无法注入 OpenCode 会话头；翻译已在 API 调用前停止。"
        )
    patched = with_options(default_headers=_headers(session_id))
    _verify(patched, session_id)
    return patched


def _self_check(session_id: str) -> None:
    """Verify the injection mechanics locally, without any API request."""
    import openai

    probe = openai.OpenAI(
        api_key="no-network-test-key",
        base_url="https://opencode.ai/inference/go/openai/v1",
    )
    if not _is_opencode_client(probe):  # pragma: no cover - defensive
        raise RuntimeError("OpenCode 会话头自检失败：探测客户端未指向 opencode.ai。")
    _apply(probe, session_id)


def install_opencode_session_patch(session_id):
    """Wrap OpenAITranslator so every request carries the Go session header.

    Returns a restore callable. Fails closed: any unexpected structure raises
    before a request can be sent without the header.
    """
    session_id = str(session_id or "").strip()
    if not session_id:
        raise RuntimeError("OpenCode 会话 ID 为空，翻译已在 API 调用前停止。")

    try:
        installed = version("pdf2zh-next")
    except PackageNotFoundError as exc:
        raise RuntimeError(
            "找不到 pdf2zh-next Python 环境，无法为 OpenCode Go 注入会话头；"
            "翻译已在 API 调用前停止。"
        ) from exc
    if installed not in SUPPORTED_PDF2ZH_NEXT:
        raise RuntimeError(
            f"OpenCode 会话头补丁尚未验证 pdf2zh-next {installed}，"
            f"目前仅验证 {'、'.join(sorted(SUPPORTED_PDF2ZH_NEXT))}；"
            "翻译已在 API 调用前停止。"
        )

    from pdf2zh_next.translator.translator_impl.openai import OpenAITranslator

    original = OpenAITranslator.__init__
    if getattr(original, "_zotero_opencode_patch", False):
        raise RuntimeError("OpenCode 会话头补丁重复安装，已停止以避免重复注入。")

    def patched_init(self, *args, **kwargs):
        original(self, *args, **kwargs)
        client = getattr(self, "client", None)
        if client is None:
            raise RuntimeError(
                "pdf2zh_next 的 OpenAI 翻译器没有创建客户端，"
                "无法注入 OpenCode 会话头；翻译已在 API 调用前停止。"
            )
        if not _is_opencode_client(client):
            # 术语提取等翻译器可以指向其他服务商; 不注入, 也不要把会话 ID 发给第三方。
            logger.warning(
                "OpenCode 会话头未注入：客户端指向 %s（非 opencode.ai）。"
                "若这是主翻译引擎，请检查 API URL。",
                getattr(client, "base_url", ""),
            )
            return
        self.client = _apply(client, session_id)

    patched_init._zotero_opencode_patch = True
    OpenAITranslator.__init__ = patched_init

    def restore():
        OpenAITranslator.__init__ = original

    try:
        _self_check(session_id)
    except Exception:
        restore()
        raise

    logger.info(
        "OpenCode Go session header enabled (pdf2zh-next %s, session %s)",
        installed,
        session_id,
    )
    return restore
