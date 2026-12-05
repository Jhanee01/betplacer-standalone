"""A „Vegas belépés” gomb belépő-ablaka (v5.1.1) — nem maradhat nyitva a motor füle mellett."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import vegas_login_manual as vlm                           # noqa: E402


class LoginWindowTest(unittest.TestCase):
    def test_login_window_is_closed_when_the_engine_has_its_own_tab(self):
        # M = a motor füle (már megvolt), N = a most nyitott belépő-ablak
        self.assertEqual(vlm.login_tabs_to_close(["M", "N"], {"M"}), ["N"])
        # a motor nem fut: a belépő-fül marad meg neki
        self.assertEqual(vlm.login_tabs_to_close(["N"], set()), [])
        # a motor füle közben megszűnt: semmit nem zárunk be
        self.assertEqual(vlm.login_tabs_to_close(["N"], {"M"}), [])
        self.assertEqual(vlm.login_tabs_to_close(["M"], {"M"}), [])

    def test_nothing_opens_when_already_logged_in(self):
        launched = []
        with mock.patch.object(vlm, "_vegas_tabs", return_value={"M": "https://vegas.hu/sports"}), \
             mock.patch.object(vlm, "already_logged_in", return_value=True), \
             mock.patch.object(vlm.subprocess, "Popen", side_effect=lambda *a, **k: launched.append(a)), \
             mock.patch.object(vlm.ve, "find_chrome", return_value=Path("chrome.exe")), \
             mock.patch.object(vlm, "DONE_FLAG", Path(tempfile.mkdtemp()) / "done.flag"), \
             mock.patch.object(vlm, "PROFILE_DIR", Path(tempfile.mkdtemp())), \
             mock.patch.object(vlm, "_say"):
            self.assertEqual(vlm.main(), 0)
        self.assertEqual(launched, [])

    def test_without_an_open_vegas_tab_the_check_does_not_connect(self):
        with mock.patch.object(vlm, "sync_playwright", side_effect=AssertionError("nem kell")):
            self.assertFalse(vlm.already_logged_in(set()))


if __name__ == "__main__":
    unittest.main()
