"""No-API tests for the OpenCode Go session header."""

import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from utils import opencode_session, table_runner
from utils.config import Config
from utils.table_runtime import prepare_table_runtime_command


class OpenCodeDetectionTests(unittest.TestCase):
    def test_explicit_service_and_url_fallback(self):
        self.assertTrue(opencode_session.is_opencode_service("opencode"))
        self.assertTrue(opencode_session.is_opencode_service(" OpenCode "))
        self.assertFalse(opencode_session.is_opencode_service("openailiked"))

        self.assertEqual(
            opencode_session.resolve_reason("opencode", "https://api.deepseek.com/v1"),
            "service",
        )
        self.assertEqual(
            opencode_session.resolve_reason("openailiked", "https://opencode.ai/zen/go/v1"),
            "url",
        )
        self.assertIsNone(
            opencode_session.resolve_reason("openailiked", "https://api.deepseek.com/v1")
        )

    def test_url_matching_is_host_only(self):
        self.assertTrue(opencode_session.is_opencode_url("https://opencode.ai/zen/go/v1"))
        self.assertTrue(opencode_session.is_opencode_url("https://api.opencode.ai/v1"))
        self.assertFalse(opencode_session.is_opencode_url("https://opencode.ai.evil.com/v1"))
        self.assertFalse(opencode_session.is_opencode_url("https://notopencode.ai/v1"))
        self.assertFalse(opencode_session.is_opencode_url(""))

    def test_session_ids_are_stable_format_and_unique(self):
        first = opencode_session.new_session_id()
        self.assertTrue(first.startswith("ses_"))
        self.assertNotEqual(first, opencode_session.new_session_id())

    def test_config_enables_header_for_service_and_url(self):
        base = {
            "engine": "pdf2zh_next",
            "next_service": "opencode",
            "llm_api": {
                "apiKey": "k",
                "apiUrl": "https://opencode.ai/zen/go/v1",
                "model": "deepseek-v4.1-flash",
            },
        }
        config = Config(base)
        self.assertEqual(config.engine_service, "openaicompatible")
        self.assertEqual(config.opencode_reason, "service")

        legacy_preset = Config({**base, "next_service": "openailiked"})
        self.assertEqual(legacy_preset.opencode_reason, "url")

        other = Config({
            **base,
            "next_service": "openailiked",
            "llm_api": {**base["llm_api"], "apiUrl": "https://api.deepseek.com/v1"},
        })
        self.assertIsNone(other.opencode_reason)

    def test_config_refuses_mismatched_and_legacy_engine(self):
        with self.assertRaisesRegex(ValueError, "opencode.ai"):
            Config({
                "engine": "pdf2zh_next",
                "next_service": "opencode",
                "llm_api": {
                    "apiKey": "k",
                    "apiUrl": "https://api.deepseek.com/v1",
                    "model": "m",
                },
            })
        with self.assertRaisesRegex(ValueError, "pdf2zh_next"):
            Config({
                "engine": "pdf2zh",
                "service": "opencode",
                "llm_api": {
                    "apiKey": "k",
                    "apiUrl": "https://opencode.ai/zen/go/v1",
                    "model": "m",
                },
            })


class OpenCodeCommandTests(unittest.TestCase):
    def test_flag_wraps_command_and_keeps_flag_order(self):
        legacy = [sys.executable, "-m", "pdf2zh_next"]
        self.assertIs(prepare_table_runtime_command(legacy), legacy)

        wrapped = prepare_table_runtime_command(
            legacy + ["paper.pdf", "--openaicompatible",
                      opencode_session.FLAG, "ses_abc"]
        )
        self.assertEqual(wrapped[:2], [sys.executable, "-u"])
        self.assertEqual(wrapped[3:6], ["none", opencode_session.FLAG, "ses_abc"])
        self.assertEqual(wrapped[6:], ["paper.pdf", "--openaicompatible"])

    def test_flag_combines_with_table_policies(self):
        wrapped = prepare_table_runtime_command(
            [sys.executable, "-m", "pdf2zh_next", "paper.pdf",
             "--zotero-table-mode", "fixed",
             opencode_session.FLAG, "ses_abc"]
        )
        self.assertEqual(
            wrapped[3:6], ["fixed", opencode_session.FLAG, "ses_abc"]
        )

    def test_missing_session_id_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "session id"):
            prepare_table_runtime_command(
                [sys.executable, "-m", "pdf2zh_next", "paper.pdf",
                 opencode_session.FLAG]
            )

    def test_runner_passes_session_to_installer(self):
        calls = []

        def install(mode, reference_skip=False, flash_patch=False, **kwargs):
            self.assertIsNone(mode)
            self.assertEqual(kwargs.get("opencode_session"), "ses_abc")
            calls.append("install")
            return lambda: calls.append("restore")

        def run_entry():
            self.assertNotIn(opencode_session.FLAG, sys.argv)
            self.assertNotIn("ses_abc", sys.argv)
            calls.append("entry")
            return 0

        entry = SimpleNamespace(
            group="console_scripts", name="pdf2zh_next", load=lambda: run_entry
        )
        with (
            patch.object(sys, "argv", [
                "table_runner.py", "none", opencode_session.FLAG, "ses_abc",
                "paper.pdf", "--openaicompatible",
            ]),
            patch(
                "utils.table_process.install_table_process_policy",
                side_effect=install,
            ),
            patch(
                "importlib.metadata.distribution",
                return_value=SimpleNamespace(entry_points=[entry]),
            ),
        ):
            self.assertEqual(table_runner.main(), 0)
        self.assertEqual(calls, ["install", "entry", "restore"])


class OpenCodePatchTests(unittest.TestCase):
    def test_unknown_version_fails_closed(self):
        with patch.object(opencode_session, "version", return_value="2.9.1"):
            with self.assertRaisesRegex(RuntimeError, "尚未验证"):
                opencode_session.install_opencode_session_patch("ses_abc")

    def test_empty_session_id_fails_closed(self):
        with self.assertRaisesRegex(RuntimeError, "会话 ID 为空"):
            opencode_session.install_opencode_session_patch("  ")

    def test_header_injection_on_real_sdk_client(self):
        try:
            import openai
        except ImportError as exc:  # pragma: no cover - SDK absent in this env
            self.skipTest(f"openai SDK not installed: {exc}")

        client = openai.OpenAI(
            api_key="no-network-test-key",
            base_url="https://opencode.ai/inference/go/openai/v1",
        )
        patched = opencode_session._apply(client, "ses_abc")
        headers = {k.casefold(): v for k, v in patched.default_headers.items()}
        self.assertEqual(headers["x-opencode-session"], "ses_abc")
        self.assertEqual(headers["user-agent"], opencode_session.USER_AGENT)
        # 原客户端不受影响, 且 base_url / 连接池保持不变。
        self.assertNotIn(
            "x-opencode-session",
            {k.casefold() for k in client.default_headers},
        )
        self.assertTrue(
            opencode_session.is_opencode_url(str(patched.base_url))
        )

    def test_non_opencode_client_is_left_untouched(self):
        """术语提取等翻译器可以指向其他服务商, 绝不能把会话 ID 发给第三方。"""
        try:
            from pdf2zh_next.translator.base_translator import BaseTranslator
            from pdf2zh_next.translator.translator_impl.openai import OpenAITranslator
        except ImportError as exc:  # pragma: no cover - engine absent in this env
            self.skipTest(f"pdf2zh_next not installed: {exc}")

        engine_settings = SimpleNamespace(
            openai_timeout=None,
            openai_base_url="https://api.deepseek.com/v1",
            openai_api_key="no-network-test-key",
            openai_temperature=None,
            openai_reasoning_effort=None,
            openai_send_temprature=False,
            openai_send_reasoning_effort=False,
            _openai_extra_body=None,
            openai_model="deepseek-chat",
            openai_enable_json_mode=False,
        )
        settings = SimpleNamespace(translate_engine_settings=engine_settings)
        stubs = {
            "__init__": lambda self, s, r: None,
            "add_cache_impact_parameters": lambda self, k, v: None,
            "prompt": lambda self, text: [{"role": "user", "content": text}],
        }
        originals = {name: getattr(BaseTranslator, name) for name in stubs}
        for name, stub in stubs.items():
            setattr(BaseTranslator, name, stub)
        try:
            with patch.object(opencode_session, "version", return_value="2.10.2"):
                restore = opencode_session.install_opencode_session_patch("ses_abc")
            try:
                translator = OpenAITranslator.__new__(OpenAITranslator)
                OpenAITranslator.__init__(translator, settings, None)
                headers = {
                    k.casefold(): v for k, v in translator.client.default_headers.items()
                }
                self.assertNotIn("x-opencode-session", headers)
            finally:
                restore()
        finally:
            for name, original in originals.items():
                setattr(BaseTranslator, name, original)

    def test_header_reaches_the_wire(self):
        try:
            import httpx2
            import openai
        except ImportError as exc:  # pragma: no cover - SDK absent in this env
            self.skipTest(f"openai SDK not installed: {exc}")

        captured = {}

        def handler(request):
            captured.update({k.casefold(): v for k, v in request.headers.items()})
            return httpx2.Response(
                200,
                json={
                    "id": "1",
                    "object": "chat.completion",
                    "created": 0,
                    "model": "deepseek-v4.1-flash",
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": "你好"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 1,
                        "completion_tokens": 1,
                        "total_tokens": 2,
                    },
                },
            )

        client = openai.OpenAI(
            api_key="no-network-test-key",
            base_url="https://opencode.ai/inference/go/openai/v1",
            http_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
        )
        patched = opencode_session._apply(client, "ses_abc")
        patched.chat.completions.create(
            model="deepseek-v4.1-flash",
            messages=[{"role": "user", "content": "Hello"}],
        )
        self.assertEqual(captured["x-opencode-session"], "ses_abc")
        self.assertEqual(captured["user-agent"], opencode_session.USER_AGENT)
        self.assertEqual(captured["authorization"], "Bearer no-network-test-key")

    def test_real_translator_client_is_patched(self):
        """Upstream 升级后, 若 OpenAITranslator 结构变化, 这里会失败而不是静默漏发头。"""
        try:
            from pdf2zh_next.translator.base_translator import BaseTranslator
            from pdf2zh_next.translator.translator_impl.openai import OpenAITranslator
        except ImportError as exc:  # pragma: no cover - engine absent in this env
            self.skipTest(f"pdf2zh_next not installed: {exc}")

        engine_settings = SimpleNamespace(
            openai_timeout=None,
            openai_base_url="https://opencode.ai/inference/go/openai/v1",
            openai_api_key="no-network-test-key",
            openai_temperature=None,
            openai_reasoning_effort=None,
            openai_send_temprature=False,
            openai_send_reasoning_effort=False,
            _openai_extra_body=None,
            openai_model="deepseek-v4.1-flash",
            openai_enable_json_mode=False,
        )
        settings = SimpleNamespace(translate_engine_settings=engine_settings)

        # 只验证客户端构造与请求头注入; 缓存 / 提示词等与本次改动无关的部分打桩。
        stubs = {
            "__init__": lambda self, s, r: None,
            "add_cache_impact_parameters": lambda self, k, v: None,
            "prompt": lambda self, text: [{"role": "user", "content": text}],
        }
        originals = {name: getattr(BaseTranslator, name) for name in stubs}
        for name, stub in stubs.items():
            setattr(BaseTranslator, name, stub)
        try:
            with patch.object(opencode_session, "version", return_value="2.10.2"):
                restore = opencode_session.install_opencode_session_patch("ses_abc")
            try:
                translator = OpenAITranslator.__new__(OpenAITranslator)
                OpenAITranslator.__init__(translator, settings, None)
                headers = {
                    k.casefold(): v for k, v in translator.client.default_headers.items()
                }
                self.assertEqual(headers["x-opencode-session"], "ses_abc")
                self.assertEqual(headers["user-agent"], opencode_session.USER_AGENT)
            finally:
                restore()
        finally:
            for name, original in originals.items():
                setattr(BaseTranslator, name, original)


if __name__ == "__main__":
    unittest.main()
