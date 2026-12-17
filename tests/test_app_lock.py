"""Startup password lock: first-run setup, hashed storage and unlock gating."""

from __future__ import annotations

import json
import os
import tempfile
import unittest

from yhshell.api import Api
from yhshell.store import CONFIG_FILENAME, Store


class AppLockTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory(prefix="yhshell-lock-")
        self.addCleanup(directory.cleanup)
        self.directory = directory.name

    def make_api(self) -> Api:
        return Api(Store(self.directory), auto_sync=False, auto_update=False)

    def test_first_run_requires_password_setup(self) -> None:
        api = self.make_api()
        state = api.auth_state()
        self.assertTrue(state["ok"])
        self.assertFalse(state["configured"])
        self.assertTrue(state["locked"])
        boot = api.bootstrap()
        self.assertTrue(boot["ok"])
        self.assertTrue(boot["locked"])
        self.assertFalse(boot["configured"])
        self.assertNotIn("hosts", boot)
        self.assertTrue(api.setup_password("secret123", "secret123")["ok"])
        self.assertFalse(api.auth_state()["locked"])
        full = api.bootstrap()
        self.assertNotIn("locked", full)
        self.assertIn("hosts", full)

    def test_setup_validates_and_stores_only_hash(self) -> None:
        api = self.make_api()
        self.assertFalse(api.setup_password("", "")["ok"])
        self.assertFalse(api.setup_password("secret123", "secret124")["ok"])
        self.assertFalse(api.auth_state()["configured"])
        self.assertTrue(api.setup_password("secret123", "secret123")["ok"])
        self.assertTrue(api.auth_state()["configured"])
        self.assertFalse(api.auth_state()["locked"])
        # A second setup attempt must not overwrite the password.
        self.assertFalse(api.setup_password("other", "other")["ok"])

        with open(os.path.join(self.directory, CONFIG_FILENAME), "r", encoding="utf-8") as handle:
            raw = handle.read()
        self.assertNotIn("secret123", raw)
        lock = json.loads(raw)["lock"]
        self.assertTrue(lock["salt"])
        self.assertTrue(lock["hash"])
        self.assertNotIn("secret123", str(lock))

    def test_reopen_requires_password_before_any_api(self) -> None:
        api = self.make_api()
        self.assertTrue(api.setup_password("secret123", "secret123")["ok"])

        reopened = self.make_api()
        state = reopened.auth_state()
        self.assertTrue(state["configured"])
        self.assertTrue(state["locked"])
        boot = reopened.bootstrap()
        self.assertTrue(boot["ok"])
        self.assertTrue(boot["locked"])
        self.assertTrue(boot["configured"])
        self.assertNotIn("hosts", boot)
        self.assertNotIn("settings", boot)
        blocked = reopened.save_settings({"theme": "dark"})
        self.assertFalse(blocked["ok"])
        self.assertTrue(blocked.get("locked"))

        self.assertFalse(reopened.unlock("wrong")["ok"])
        self.assertTrue(reopened.auth_state()["locked"])
        self.assertTrue(reopened.unlock("secret123")["ok"])
        self.assertFalse(reopened.auth_state()["locked"])
        full = reopened.bootstrap()
        self.assertTrue(full["ok"])
        self.assertNotIn("locked", full)
        self.assertIn("settings", full)

    def test_corrupt_lock_block_is_ignored(self) -> None:
        with open(os.path.join(self.directory, CONFIG_FILENAME), "w", encoding="utf-8") as handle:
            json.dump({"lock": {"salt": "zz", "hash": "not-hex"}}, handle)
        store = Store(self.directory)
        self.assertFalse(store.has_password())


if __name__ == "__main__":
    unittest.main()
