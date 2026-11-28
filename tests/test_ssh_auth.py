"""Authentication modes, local SSH handshakes and transient MFA responses."""

import json
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

import paramiko

from yhshell.api import Api
from yhshell.ssh import Session, _SessionAuth
from yhshell.store import Store

MODES = ("none", "password", "password_mfa", "key", "key_mfa")


class AuthServer(paramiko.ServerInterface):
    def __init__(self, mode, interactive_only=False, otp_prompt="Verification code:"):
        self.mode = mode
        self.interactive_only = interactive_only
        self.otp_prompt = otp_prompt
        self.first_factor = False

    def get_allowed_auths(self, username):
        if self.interactive_only == "fallback" and not self.first_factor:
            return "password,keyboard-interactive"
        if self.first_factor or self.interactive_only:
            return "keyboard-interactive"
        return "none,password,publickey"

    def check_auth_none(self, username):
        return paramiko.AUTH_SUCCESSFUL if self.mode == "none" else paramiko.AUTH_FAILED

    def check_auth_password(self, username, password):
        if self.interactive_only or password != "secret":
            return paramiko.AUTH_FAILED
        self.first_factor = True
        return paramiko.AUTH_PARTIALLY_SUCCESSFUL if self.mode.endswith("_mfa") else paramiko.AUTH_SUCCESSFUL

    def check_auth_publickey(self, username, key):
        self.first_factor = True
        return paramiko.AUTH_PARTIALLY_SUCCESSFUL if self.mode.endswith("_mfa") else paramiko.AUTH_SUCCESSFUL

    def check_auth_interactive(self, username, submethods):
        if not self.first_factor and not self.interactive_only:
            return paramiko.AUTH_FAILED
        prompt = "Password:" if not self.first_factor else "Verification code:"
        return paramiko.InteractiveQuery("MFA", "Complete verification", (prompt, False))

    def check_auth_interactive_response(self, responses):
        if not self.first_factor:
            if responses != ["secret"]:
                return paramiko.AUTH_FAILED
            self.first_factor = True
            return paramiko.InteractiveQuery("MFA", "Enter OTP", (self.otp_prompt, False))
        return paramiko.AUTH_SUCCESSFUL if responses == ["123456"] else paramiko.AUTH_FAILED

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED

    def check_channel_pty_request(self, *args):
        return True

    def check_channel_shell_request(self, channel):
        return True


class AuthenticationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = paramiko.RSAKey.generate(2048)

    def test_store_and_api_preserve_all_modes(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(directory)
            api = Api(store, auto_sync=False)
            self.addCleanup(api.shutdown_sessions)
            with patch.object(Session, "start"), patch.object(Session, "reuse_connection"):
                for mode in MODES:
                    result = api.connect({"profile": {
                        "host": "localhost", "username": "tester", "auth": mode,
                        "password": "secret", "keyPath": "test-key",
                    }, "save": True})
                    self.assertTrue(result["ok"], result)
                    session_id = result["session"]["id"]
                    self.assertEqual(api._sessions[session_id].profile["auth"], mode)
                    duplicate = api.duplicate_session(session_id)
                    self.assertEqual(api._sessions[duplicate["session"]["id"]].profile["auth"], mode)
            reloaded = Store(directory)
            self.assertEqual([host["auth"] for host in reloaded.public_state()["hosts"]], list(MODES))

    def test_saved_credentials_reach_session_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(directory)
            profile = {"host": "localhost", "username": "tester", "auth": "password_mfa",
                       "password": " \t密码 p@ss \t", "passphrase": " key phrase "}
            host_id = store.upsert_host(profile)
            for password, passphrase in [
                (profile["password"], profile["passphrase"]),
                (" updated password ", " updated passphrase "),
                ("   ", "\t "),
            ]:
                store.upsert_host({**profile, "id": host_id, "password": password, "passphrase": passphrase})
                store = Store(directory)
                self.assertEqual(store.host_secret(host_id), (password, passphrase))
                api = Api(store, auto_sync=False)
                try:
                    with patch.object(Session, "start"):
                        result = api.connect({"hostId": host_id})
                    self.assertTrue(result["ok"], result)
                    session = api._sessions[result["session"]["id"]]
                    self.assertEqual(session.profile["password"], password)
                    transport = Mock()
                    transport.auth_interactive.side_effect = paramiko.BadAuthenticationType("Unsupported", ["password"])
                    transport.is_authenticated.return_value = True
                    _SessionAuth(session, None).authenticate(transport)
                    transport.auth_password.assert_called_once_with("tester", password, fallback=False)
                finally:
                    api.shutdown_sessions()
            store.upsert_host({**profile, "id": host_id, "password": "", "passphrase": ""})
            self.assertEqual(store.host_secret(host_id), ("   ", "\t "))

    def test_real_local_handshakes(self):
        for mode, interactive_only in [(mode, False) for mode in MODES] + [("password_mfa", True)]:
            with self.subTest(mode=mode, interactive_only=interactive_only):
                self._handshake(mode, interactive_only)

    def test_password_failure_falls_back_to_interactive_mfa(self):
        self._handshake("password_mfa", "fallback")

    def test_password_failure_retries_interactive_once(self):
        for active in (True, False):
            with self.subTest(active=active):
                session = Session({"auth": "password_mfa", "username": "tester", "password": "secret"})
                transport = Mock()
                transport.is_active.return_value = active
                transport.auth_password.side_effect = paramiko.AuthenticationException("Authentication failed")
                transport.is_authenticated.return_value = True
                attempts = []

                def interactive(username, handler):
                    attempts.append(username)
                    transport.auth_password.assert_called_once_with("tester", "secret", fallback=False)
                    self.assertEqual(handler("MFA", "", [("Please Enter MFA Code.", False)]), ["123456"])
                    return []

                transport.auth_interactive.side_effect = interactive
                with patch.object(session, "_request_auth", return_value=["123456"]) as challenge:
                    if active:
                        _SessionAuth(session, None).authenticate(transport)
                        self.assertEqual(len(attempts), 1)
                        challenge.assert_called_once()
                    else:
                        with self.assertRaises(ValueError):
                            _SessionAuth(session, None).authenticate(transport)
                        self.assertEqual(len(attempts), 0)
                        challenge.assert_not_called()
                transport.auth_password.assert_called_once_with("tester", "secret", fallback=False)

    def test_auth_failure_reports_stage_without_secrets(self):
        session = Session({"auth": "password_mfa", "username": "tester", "password": "private-secret"})
        transport = Mock()
        transport.auth_password.side_effect = paramiko.AuthenticationException("private-secret")
        transport.auth_interactive.side_effect = paramiko.AuthenticationException("private-secret")
        with self.assertRaises(ValueError) as caught:
            _SessionAuth(session, None).authenticate(transport)
        message = str(caught.exception)
        self.assertIn("password 请求失败后尝试键盘交互兼容认证", message)
        self.assertIn("交互挑战轮数=0", message)
        self.assertIn("AuthenticationException", message)
        self.assertNotIn("private-secret", message)
        transport.auth_password.assert_called_once_with("tester", "private-secret", fallback=False)

    def test_one_time_password_is_not_filled_with_login_password(self):
        for prompts, expected in [
            ([("One-time password:", False)], ["123456"]),
            ([("动态口令：", False)], ["123456"]),
            ([("One-time password:", False), ("Password:", False)], ["123456", "secret"]),
            ([("Password:", False), ("Verification code:", False)], ["secret", "123456"]),
        ]:
            with self.subTest(prompts=prompts):
                session = Session({"auth": "password_mfa", "username": "tester", "password": "secret"})
                transport = Mock()
                transport.auth_password.side_effect = paramiko.AuthenticationException("Authentication failed")
                transport.is_authenticated.return_value = True
                transport.auth_interactive.side_effect = lambda username, handler: self.assertEqual(
                    handler("MFA", "", prompts), expected,
                )
                with patch.object(session, "_request_auth", return_value=["123456"]) as challenge:
                    _SessionAuth(session, None).authenticate(transport)
                challenge.assert_called_once()
                self.assertEqual(challenge.call_args.args[2], [prompt for prompt in prompts if prompt[0] != "Password:"])

    def test_mfa_does_not_repeat_userauth_service_request(self):
        original = paramiko.auth_handler.AuthHandler._parse_service_request
        for mode in ("password_mfa", "key_mfa"):
            with self.subTest(mode=mode):
                requests = []

                def accept_service_once(handler, message):
                    requests.append(True)
                    if len(requests) > 1:
                        handler.transport.close()
                        return
                    return original(handler, message)

                with patch.object(paramiko.auth_handler.AuthHandler, "_parse_service_request", accept_service_once):
                    self._handshake(mode, False)
                self.assertEqual(len(requests), 1)

    def _handshake(self, mode, interactive_only, otp_prompt="Verification code:"):
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(5)
        port = listener.getsockname()[1]
        stop = threading.Event()
        errors = []

        def serve():
            transport = None
            try:
                connection, _ = listener.accept()
                transport = paramiko.Transport(connection)
                transport.add_server_key(self.key)
                transport.start_server(server=AuthServer(mode, interactive_only, otp_prompt))
                channel = transport.accept(5)
                stop.wait(5)
                if channel:
                    channel.close()
            except Exception as exc:
                errors.append(exc)
            finally:
                if transport:
                    transport.close()

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        session = Session({"host": "127.0.0.1", "port": port, "username": "tester",
                           "auth": mode, "password": "secret", "keyPath": "mock-key"})
        try:
            with patch("paramiko.PKey.from_path", return_value=self.key), patch.object(
                session, "_request_auth", return_value=["123456"],
            ) as challenge:
                session._connect()
                self.assertEqual(session.status, "connected")
                self.assertTrue(session._transport.is_authenticated())
                self.assertEqual(challenge.call_count, int(mode.endswith("_mfa")))
                if mode.endswith("_mfa"):
                    duplicate = Session(dict(session.profile))
                    try:
                        duplicate.reuse_connection(session)
                        with patch.object(duplicate, "_request_auth", side_effect=AssertionError("repeated MFA")):
                            duplicate._connect()
                        self.assertIs(duplicate._transport, session._transport)
                        self.assertNotEqual(duplicate._channel.get_id(), session._channel.get_id())
                        session.close()
                        self.assertTrue(duplicate._transport.is_authenticated())
                        duplicate._channel.sendall(b"test")
                        self.assertEqual(challenge.call_count, 1)
                    finally:
                        duplicate.close()
        finally:
            stop.set()
            thread.join(6)
            session.close()
            listener.close()
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])

    def test_challenge_response_is_transient_and_validated(self):
        session = Session({"auth": "password_mfa"})
        answers = []
        thread = threading.Thread(target=lambda: answers.extend(session._request_auth(
            "MFA", "Enter codes", [("OTP", False), ("Account", True)],
        )))
        thread.start()
        try:
            deadline = time.monotonic() + 2
            while not session.info()["authChallenge"] and time.monotonic() < deadline:
                time.sleep(0.01)
            challenge = session.info()["authChallenge"]
            self.assertIsNotNone(challenge)
            self.assertFalse(session.answer_auth("stale", ["123456", "tester"]))
            self.assertFalse(session.answer_auth(challenge["id"], ["123456"]))
            self.assertTrue(session.answer_auth(challenge["id"], ["123456", "tester"]))
            thread.join(2)
            self.assertEqual(answers, ["123456", "tester"])
            self.assertIsNone(session.info()["authChallenge"])
            self.assertNotIn("123456", json.dumps(session.info()))
            self.assertNotIn("123456", json.dumps(session.profile))
        finally:
            session.close()
            thread.join(2)

    def test_cancel_and_timeout_clear_challenge(self):
        for cancel in (False, True):
            with self.subTest(cancel=cancel):
                session = Session({})
                if cancel:
                    def wait(timeout):
                        pending = session.info()["authChallenge"]
                        session.answer_auth(pending["id"], None)
                        return True
                    session._auth_event.wait = Mock(side_effect=wait)
                else:
                    session._auth_event.wait = Mock(return_value=False)
                with self.assertRaises(ValueError):
                    session._request_auth("MFA", "", [("OTP", False)])
                self.assertIsNone(session.info()["authChallenge"])
                self.assertIsNone(session._auth_answers)


if __name__ == "__main__":
    unittest.main()
