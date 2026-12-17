"""Unit tests for the blacklist + AI review behind the "safe" policy."""

from __future__ import annotations

import json
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from yhshell.agent import (
    AgentService,
    _parse_safety_verdict,
    is_dangerous_command,
    judge_command_safety,
)


class ParseSafetyVerdictTests(unittest.TestCase):
    def test_json_verdicts(self) -> None:
        self.assertEqual(_parse_safety_verdict('{"safe": true, "reason": "只读"}'), (True, "只读"))
        self.assertEqual(_parse_safety_verdict('{"safe": false, "reason": "会删除文件"}'), (False, "会删除文件"))
        self.assertEqual(
            _parse_safety_verdict('```json\n{"safe": "unsafe", "reason": "危险"}\n```'),
            (False, "危险"),
        )

    def test_plain_text_verdicts(self) -> None:
        self.assertEqual(_parse_safety_verdict("SAFE"), (True, ""))
        self.assertEqual(_parse_safety_verdict("unsafe: 删除文件"), (False, "AI 判定该命令不安全"))
        self.assertEqual(_parse_safety_verdict(""), (False, "AI 未返回复核结果"))
        self.assertEqual(_parse_safety_verdict("我不确定"), (False, "AI 未给出明确的安全结论"))


class JudgeCommandSafetyTests(unittest.TestCase):
    def test_uses_a_blank_conversation_without_tools(self) -> None:
        model = {"model": "judge", "baseUrl": "http://x/v1", "apiKey": "", "temperature": 0.9}
        seen: dict = {}

        def fake_stream(chat_model, messages, on_delta, tools=None, timeout=None, cancel=None):
            seen["model"] = chat_model
            seen["messages"] = messages
            seen["tools"] = tools
            on_delta("partial")
            return {"content": '{"safe": true, "reason": "只读"}', "tool_calls": []}

        with patch("yhshell.agent.stream_chat", side_effect=fake_stream):
            safe, reason = judge_command_safety(model, "df -h", "看磁盘")

        self.assertTrue(safe)
        self.assertEqual(reason, "只读")
        self.assertEqual(seen["tools"], None)
        self.assertEqual(seen["model"]["temperature"], 0)
        self.assertEqual(len(seen["messages"]), 2)
        self.assertIn("df -h", seen["messages"][1]["content"])
        self.assertNotIn("tool_calls", seen["messages"][0])

    def test_fail_closed_on_error_and_cancel(self) -> None:
        model = {"model": "judge", "baseUrl": "http://x/v1", "apiKey": ""}
        with patch("yhshell.agent.stream_chat", side_effect=RuntimeError("boom")):
            self.assertFalse(judge_command_safety(model, "git status")[0])
        cancelled = threading.Event()
        cancelled.set()
        with patch("yhshell.agent.stream_chat") as stream:
            self.assertFalse(judge_command_safety(model, "git status", cancel=cancelled)[0])
        stream.assert_not_called()


class SafePolicyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.events: list[dict] = []
        self.store = SimpleNamespace(settings={"agentApproval": "safe"}, get_model=lambda: {"model": "judge"})
        self.agent = AgentService(self.store, self.events.append, lambda sid: None)

    def _tool_calls(self, command: str) -> list[dict]:
        return [
            {
                "id": "c1",
                "function": {
                    "name": "run_command",
                    "arguments": json.dumps({"command": command, "explanation": "说明"}),
                },
            }
        ]

    def _plan(self, command: str):
        conv = self.agent.conversation("ssh")
        conv.model = {"model": "judge", "baseUrl": "http://x/v1", "apiKey": ""}
        return conv, self.agent._plan_calls(conv, self._tool_calls(command))

    def test_blacklist_blocks_without_ai_review(self) -> None:
        with patch("yhshell.agent.judge_command_safety") as judge:
            conv, (auto, pending) = self._plan("rm -rf /")
        self.assertEqual(auto, [])
        self.assertEqual(len(pending), 1)
        self.assertTrue(conv.tool_meta["c1"]["dangerous"])
        judge.assert_not_called()

    def test_ai_confirmation_lets_a_non_whitelisted_command_run(self) -> None:
        with patch("yhshell.agent.judge_command_safety", return_value=(True, "")) as judge:
            _, (auto, pending) = self._plan("git push origin main")
        self.assertEqual(len(auto), 1)
        self.assertEqual(pending, [])
        judge.assert_called_once()

    def test_ai_rejection_requires_manual_confirmation(self) -> None:
        with patch("yhshell.agent.judge_command_safety", return_value=(False, "会修改远端仓库")):
            conv, (auto, pending) = self._plan("git push origin main")
        self.assertEqual(auto, [])
        self.assertEqual(len(pending), 1)
        self.assertFalse(conv.tool_meta["c1"]["safe"])
        self.assertEqual(conv.tool_meta["c1"]["safeReason"], "会修改远端仓库")

    def test_confirm_mode_never_reviews_or_auto_runs(self) -> None:
        self.store.settings["agentApproval"] = "confirm"
        with patch("yhshell.agent.judge_command_safety") as judge:
            _, (auto, pending) = self._plan("ls -l")
        self.assertEqual(auto, [])
        self.assertEqual(len(pending), 1)
        judge.assert_not_called()

    def test_auto_mode_still_skips_blacklist_without_review(self) -> None:
        self.store.settings["agentApproval"] = "auto"
        with patch("yhshell.agent.judge_command_safety") as judge:
            _, (auto, pending) = self._plan("systemctl restart nginx")
        self.assertEqual(len(auto), 1)
        self.assertEqual(pending, [])
        judge.assert_not_called()


class DangerousCommandTests(unittest.TestCase):
    def test_blacklist_detection(self) -> None:
        for command in ("rm -rf /", "mkfs.ext4 /dev/sda1", "shutdown -h now", "dd if=/dev/zero of=/dev/sda"):
            with self.subTest(command=command):
                self.assertTrue(is_dangerous_command(command))
        for command in ("ps aux | grep rm", "df -h", "git push origin main"):
            with self.subTest(command=command):
                self.assertFalse(is_dangerous_command(command))


if __name__ == "__main__":
    unittest.main()
