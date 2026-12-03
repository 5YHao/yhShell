from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from yhshell.api import Api


class HostsApiTests(unittest.TestCase):
    def setUp(self):
        self.api = Api.__new__(Api)

    def test_opens_system_hosts_with_notepad(self):
        root = r"C:\Windows"
        path = os.path.join(root, "System32", "drivers", "etc", "hosts")
        with patch("yhshell.api.sys.platform", "win32"), \
                patch.dict(os.environ, {"SystemRoot": root}), \
                patch("yhshell.api.os.path.isfile", return_value=True) as isfile, \
                patch("subprocess.Popen") as popen:
            result = self.api.open_hosts_file()
        self.assertEqual(result, {"ok": True, "path": path})
        isfile.assert_called_once_with(path)
        popen.assert_called_once_with([os.path.join(root, "System32", "notepad.exe"), path])

    def test_missing_hosts_does_not_start_editor(self):
        with patch("yhshell.api.sys.platform", "win32"), \
                patch("yhshell.api.os.path.isfile", return_value=False), \
                patch("subprocess.Popen") as popen:
            result = self.api.open_hosts_file()
        self.assertFalse(result["ok"])
        self.assertIn("hosts 文件不存在", result["error"])
        popen.assert_not_called()

    def test_editor_failure_is_reported(self):
        with patch("yhshell.api.sys.platform", "win32"), \
                patch("yhshell.api.os.path.isfile", return_value=True), \
                patch("subprocess.Popen", side_effect=OSError("editor unavailable")):
            result = self.api.open_hosts_file()
        self.assertFalse(result["ok"])
        self.assertIn("editor unavailable", result["error"])

    def test_unsupported_platform_does_not_start_editor(self):
        with patch("yhshell.api.sys.platform", "linux"), \
                patch("subprocess.Popen") as popen:
            result = self.api.open_hosts_file()
        self.assertFalse(result["ok"])
        popen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
