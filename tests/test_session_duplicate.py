"""Session duplication keeps live credentials private and creates a fresh shell."""

from __future__ import annotations

import json
import tempfile
import unittest
from unittest.mock import Mock, patch

from yhshell.api import Api
from yhshell.ssh import Session, _SharedConnection
from yhshell.store import Store


class SessionDuplicateTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory(prefix="yhshell-duplicate-")
        self.addCleanup(directory.cleanup)
        self.store = Store(directory.name)
        self.api = Api(self.store, auto_sync=False)
        self.addCleanup(self.api.shutdown_sessions)
        # Keep real profile ownership, public info and buffers, but never open SSH.
        self.session_class = self.enterContext(
            patch("yhshell.api.Session", side_effect=self._new_session)
        )

    @staticmethod
    def _new_session(*args, **kwargs) -> Session:
        session = Session(*args, **kwargs)
        session.start = Mock()
        return session

    def _connect(self, auth: str = "password") -> Session:
        result = self.api.connect({"profile": {
            "name": "Unsaved shell",
            "host": "example.test",
            "port": 2222,
            "username": "tester",
            "auth": auth,
            "keyPath": "/private/test-key",
            "password": "unsaved-password-secret",
            "passphrase": "unsaved-passphrase-secret",
        }})
        self.assertTrue(result["ok"], result)
        session = self.api._sessions[result["session"]["id"]]
        session.status = "connected"
        session._client = Mock()
        session._transport = session._client.get_transport.return_value
        session._connection = _SharedConnection(session._client)
        return session

    def test_unsaved_credentials_retained_without_host_store_lookup(self) -> None:
        for auth in ("password", "key", "agent"):
            with self.subTest(auth=auth):
                source = self._connect(auth)
                expected_hosts = self.store.public_state()["hosts"]
                self.assertEqual(expected_hosts, [])
                # Duplication must not rebuild credentials from any saved host.
                with (
                    patch.object(self.store, "get_host", side_effect=AssertionError("host lookup")) as lookup,
                    patch.object(self.store, "host_secret", side_effect=AssertionError("secret lookup")) as secret,
                    patch.object(self.store, "touch_host", side_effect=AssertionError("host touch")) as touch,
                    patch.object(self.store, "upsert_host", side_effect=AssertionError("host save")) as save,
                ):
                    result = self.api.duplicate_session(source.id)
                self.assertTrue(result["ok"], result)
                duplicate = self.api._sessions[result["session"]["id"]]
                self.assertEqual(duplicate.profile, source.profile)
                self.assertIsNot(duplicate.profile, source.profile)
                self.assertEqual((duplicate.cols, duplicate.rows), (120, 32))
                self.assertEqual(result, {
                    "ok": True, "session": duplicate.info(), "hosts": expected_hosts,
                })
                for method in (lookup, secret, touch, save):
                    method.assert_not_called()
                serialized = json.dumps(result)
                for private in ("password", "passphrase", "keyPath",
                                source.profile["password"], source.profile["passphrase"]):
                    self.assertNotIn(private, serialized)
                duplicate.start.assert_called_once_with()
                self.assertEqual(duplicate._settings_provider, self.api._transfer_settings)

    def test_deleted_saved_host_does_not_prevent_duplication(self) -> None:
        source = self._connect()
        host_id = self.store.upsert_host({
            "name": "Unsaved shell", "host": "example.test", "port": 2222,
            "username": "tester", "auth": "password",
        })
        source.profile["id"] = host_id
        self.store.delete_host(host_id)
        self.assertIsNone(self.store.get_host(host_id))

        result = self.api.duplicate_session(source.id)

        self.assertTrue(result["ok"], result)
        duplicate = self.api._sessions[result["session"]["id"]]
        self.assertEqual(duplicate.profile, source.profile)
        self.assertEqual(result["hosts"], [])

    def test_duplicate_is_independent_and_accepts_terminal_dimensions(self) -> None:
        source = self._connect()
        source.profile["extra"] = {"options": ["original"]}
        source._out = "source output"
        source._agent_buf = "source agent history"

        result = self.api.duplicate_session(source.id, cols=160, rows=48)

        self.assertTrue(result["ok"], result)
        duplicate = self.api._sessions[result["session"]["id"]]
        self.assertIsNot(duplicate, source)
        self.assertNotEqual(duplicate.id, source.id)
        self.assertEqual((duplicate.cols, duplicate.rows), (160, 48))
        self.assertEqual((source.cols, source.rows), (120, 32))
        self.assertEqual(duplicate.drain(), "")
        self.assertEqual(duplicate._agent_buf, "")
        self.assertIsNot(duplicate._agent, source._agent)
        duplicate.profile["password"] = "changed"
        duplicate.profile["extra"]["options"].append("duplicate")
        self.assertEqual(source.profile["password"], "unsaved-password-secret")
        self.assertEqual(source.profile["extra"]["options"], ["original"])
        self.assertEqual(self.api.close_session(duplicate.id), {"ok": True})
        self.assertFalse(source._closed.is_set())
        self.assertIs(self.api._sessions[source.id], source)
        self.assertEqual(source.drain(), "source output")
        source.start.assert_called_once_with()
        duplicate.start.assert_called_once_with()

    def test_duplicate_opens_channel_without_authentication_and_survives_source_close(self):
        source = self._connect("password_mfa")
        client = source._client
        transport = source._transport
        result = self.api.duplicate_session(source.id)
        self.assertTrue(result["ok"], result)
        duplicate = self.api._sessions[result["session"]["id"]]
        source.close()
        source._teardown()
        client.close.assert_not_called()
        with patch("paramiko.SSHClient", side_effect=AssertionError("must not reconnect")), patch.object(
            duplicate, "_request_auth", side_effect=AssertionError("must not request MFA"),
        ):
            duplicate._connect()
        self.assertEqual(duplicate.status, "connected")
        transport.open_session.assert_called_once_with(timeout=25)
        channel = transport.open_session.return_value
        channel.get_pty.assert_called_once_with(term="xterm-256color", width=120, height=32)
        channel.invoke_shell.assert_called_once_with()
        duplicate.close()
        duplicate._teardown()
        client.close.assert_called_once_with()

    def test_failed_duplicate_channel_does_not_close_source_connection(self):
        source = self._connect("key_mfa")
        client = source._client
        source._transport.open_session.side_effect = RuntimeError("server session limit")
        result = self.api.duplicate_session(source.id)
        duplicate = self.api._sessions[result["session"]["id"]]
        duplicate._run()
        self.assertEqual(duplicate.status, "error")
        client.close.assert_not_called()
        self.assertFalse(source._closed.is_set())
        source.close()
        client.close.assert_called_once_with()

    def test_disconnected_source_cannot_be_duplicated(self):
        source = self._connect()
        source.close()
        result = self.api.duplicate_session(source.id)
        self.assertFalse(result["ok"])
        self.assertIn("已连接", result["error"])

    def test_reconnect_retains_id_and_private_profile_with_fresh_connection(self) -> None:
        for status in ("closed", "error"):
            with self.subTest(status=status):
                source = self._connect("password_mfa")
                source.close()
                source.status = status
                result = self.api.reconnect_session(source.id, 160, 48)
                self.assertTrue(result["ok"], result)
                session = self.api._sessions[source.id]
                self.assertIsNot(session, source)
                self.assertEqual(session.id, source.id)
                self.assertEqual(session.profile, source.profile)
                self.assertIsNot(session.profile, source.profile)
                self.assertIsNone(session._connection)
                self.assertEqual((session.cols, session.rows), (160, 48))
                self.assertEqual(session.status, "connecting")
                session.start.assert_called_once_with()
                self.assertNotIn(source.profile["password"], json.dumps(result))
                self.assertNotIn(source.profile["passphrase"], json.dumps(result))
                self.assertFalse(self.api.reconnect_session(source.id)["ok"])

    def test_reconnect_connected_session_opens_fresh_connection(self) -> None:
        source = self._connect()
        result = self.api.reconnect_session(source.id)
        self.assertTrue(result["ok"], result)
        session = self.api._sessions[source.id]
        self.assertIsNot(session, source)
        self.assertTrue(source._closed.is_set())
        self.assertIsNone(session._connection)
        self.assertEqual(session.profile, source.profile)
        session.start.assert_called_once_with()

    def test_reconnect_missing_or_connecting_session_is_rejected(self) -> None:
        self.assertEqual(self.api.reconnect_session("missing"),
                         {"ok": False, "error": "会话不存在"})
        source = self._connect()
        source.status = "connecting"
        self.assertFalse(self.api.reconnect_session(source.id)["ok"])
        self.assertIs(self.api._sessions[source.id], source)
        self.assertFalse(source._closed.is_set())

    def test_reconnect_start_failure_restores_source_for_retry(self) -> None:
        source = self._connect()
        source.close()
        create = self._new_session

        def fail_start(*args, **kwargs):
            session = create(*args, **kwargs)
            session.start.side_effect = RuntimeError("start failed")
            return session

        self.session_class.side_effect = fail_start
        result = self.api.reconnect_session(source.id)
        self.assertFalse(result["ok"])
        self.assertIs(self.api._sessions[source.id], source)
        self.session_class.side_effect = create
        self.assertTrue(self.api.reconnect_session(source.id)["ok"])

    def test_missing_source_returns_clean_error_without_creating_session(self) -> None:
        result = self.api.duplicate_session("missing-session")

        self.assertEqual(result, {"ok": False, "error": "会话不存在"})
        self.assertEqual(self.api._sessions, {})
        self.session_class.assert_not_called()


if __name__ == "__main__":
    unittest.main()
