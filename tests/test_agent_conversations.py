import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from yhshell.agent import AgentService


class ConversationIsolationTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.session = SimpleNamespace(id="ssh", profile={})
        self.store = SimpleNamespace(settings={"maxAgentSteps": 2}, get_model=lambda: {"model": "test"})
        self.agent = AgentService(self.store, self.events.append, lambda sid: self.session if sid == "ssh" else None)
        self.a = self.agent.create("ssh")["chatId"]
        self.b = self.agent.create("ssh")["chatId"]

    def test_independent_state_and_events(self):
        a = self.agent.conversation(self.a)
        b = self.agent.conversation(self.b)
        a.messages.append({"role": "user", "content": "A"})
        self.agent._emit_state(a, True)
        self.assertEqual(self.agent.history(self.b), [])
        self.assertFalse(b.busy)
        self.assertEqual(self.events[-1]["session"], self.a)
        self.assertEqual(self.events[-1]["sshSession"], "ssh")
        self.agent.cancel(self.b)
        self.assertFalse(a.cancel.is_set())
        self.assertTrue(b.cancel.is_set())

    def test_parallel_tasks_and_cancel(self):
        entered = {self.a: threading.Event(), self.b: threading.Event()}
        release = threading.Event()
        threads = []

        def run(conv):
            threads.append(threading.current_thread())
            with conv.loop_lock:
                entered[conv.session_id].set()
                release.wait(3)
                self.agent._emit_state(conv, False)

        with patch.object(self.agent, "_run_loop", side_effect=run):
            try:
                self.assertTrue(self.agent.send(self.a, "A")["ok"])
                self.assertTrue(self.agent.send(self.b, "B")["ok"])
                self.assertTrue(entered[self.a].wait(2))
                self.assertTrue(entered[self.b].wait(2))
                self.agent.cancel(self.a)
                self.assertFalse(self.agent.send(self.a, "again")["ok"])
                self.assertFalse(self.agent.conversation(self.b).cancel.is_set())
                self.assertTrue(self.agent.conversation(self.b).busy)
                self.store.settings["maxAgentSteps"] = 99
                self.assertEqual(self.agent.conversation(self.b).settings["maxAgentSteps"], 2)
            finally:
                release.set()
                for thread in threads:
                    thread.join(3)

    def test_forget_all_bound_chats(self):
        a = self.agent.conversation(self.a)
        b = self.agent.conversation(self.b)
        self.agent.forget("ssh")
        self.assertTrue(a.cancel.is_set())
        self.assertTrue(b.cancel.is_set())
        self.assertNotIn(self.a, self.agent._conversations)
        self.assertNotIn(self.b, self.agent._chat_sessions)

    def test_invalid_connection(self):
        self.assertFalse(self.agent.create("missing")["ok"])


if __name__ == "__main__":
    unittest.main()
