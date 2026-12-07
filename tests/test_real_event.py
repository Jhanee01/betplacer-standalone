"""Real Event a standalone BetPlacerben (v5.1.0) — fejlesztői tesztek.

Futtatás a program mappájából:  python -m unittest discover tests
A tesztek ideiglenes mappába írnak: az éles tét-, kapcsoló- és naplófájlokhoz nem nyúlnak.
A `tests/` mappa nem kerül a kiadott csomagba (a make_release csak a gyökér fájljait viszi).
"""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import betplacer_core as core                              # noqa: E402
import dashboard_state as ds                               # noqa: E402
import vegas_engine                                        # noqa: E402
from account_sync import _vegas_row                        # noqa: E402
from real_tip import parse_real_tip                        # noqa: E402

# A FIFA Tipster Real Event (Vegas) csatornájának valódi üzenete (2026-12-05), sima szövegként
MESSAGE = """League: Basketball - NCAA
Strategy: Real Event Radar
Time: 12-05 19:00
Match: Ball State Cardinals vs Eastern Michigan Eagles
Event ID: 18541946
Odds ID: 4927951488

Market data:
• TT2 +63.5 | Vegas @ 2.05

Pick:
• Eastern Michigan Eagles UNDER 63.5 @ 2.05
----------------------------------------"""


class TempState(unittest.TestCase):
    """A dashboard_state fájljai ideiglenes mappában."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        patches = [mock.patch.object(ds, name, self.tmp / getattr(ds, name).name)
                   for name in ("STAKES_PATH", "MODE_PATH", "BETS_PATH", "SETTLED_PATH", "STATUS_PATH")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def tip(self):
        t = parse_real_tip(MESSAGE)
        t.source = "real_vegas"
        return t


class ParserTest(unittest.TestCase):
    def test_the_channel_message_becomes_a_real_tip(self):
        t = parse_real_tip(MESSAGE)
        self.assertIsNotNone(t)
        self.assertEqual((t.kind, t.bookmaker, t.sport), ("real", "vegas", "kosar"))
        self.assertEqual((t.event_id, t.odds_id), ("18541946", "4927951488"))
        self.assertEqual((t.piac, t.odds), ("TT2 +63.5", 2.05))
        self.assertEqual(t.home_team, "Ball State Cardinals")

    def test_a_fifa_message_is_not_a_real_tip(self):
        self.assertIsNone(parse_real_tip(MESSAGE.replace("Real Event Radar", "Team Running 8min")))


class MatchPageTest(unittest.TestCase):
    def test_match_page_is_opened_by_ids(self):
        # 2026-12-05: a név-alapú cím igazoló végpontja megszűnt → azonosítóból nyitunk
        raw = {"id": 18541946, "sport": {"id": 67, "name": "Kosárlabda"}}
        self.assertEqual(vegas_engine._real_event_url(raw, "18541946"),
                         "https://vegas.hu/sports?page=event&sportId=67&eventId=18541946")
        self.assertIsNone(vegas_engine._real_event_url(raw, 111))             # más meccs válasza
        self.assertIsNone(vegas_engine._real_event_url({"id": 18541946}, 18541946))

    def test_no_reference_to_the_removed_endpoint(self):
        src = (ROOT / "vegas_engine.py").read_text(encoding="utf-8")
        self.assertNotIn("resolve?path=", src)          # a megszűnt végpontot már nem hívjuk
        self.assertNotIn("_event_path(", src)


class CertificateTest(unittest.TestCase):
    """2026-12-01 óta a Windows tanúsítványtárával az Altenar-kérés elbukik."""

    def setUp(self):
        self.addCleanup(vegas_engine._SSL_CONTEXTS.clear)

    def _run(self, failing: set):
        import ssl
        import urllib.error
        calls = []

        class Resp:
            headers = {}
            def read(self): return b'{"ok": 1}'
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def fake_urlopen(req, timeout=None, context=None):
            calls.append(context)
            if context in failing:
                raise urllib.error.URLError(ssl.SSLCertVerificationError("certificate has expired"))
            return Resp()

        with mock.patch.object(vegas_engine.urllib.request, "urlopen", fake_urlopen):
            return vegas_engine._api_get("https://example.invalid/x"), calls

    def test_falls_back_to_the_other_store_and_remembers_it(self):
        a, b = object(), object()
        vegas_engine._SSL_CONTEXTS[:] = [a, b]
        data, calls = self._run({a})
        self.assertEqual((data, calls), ({"ok": 1}, [a, b]))
        self.assertIs(vegas_engine._SSL_CONTEXTS[0], b)          # legközelebb ezzel kezd
        self.assertEqual(self._run({a})[1], [b])

    def test_other_network_errors_are_not_retried(self):
        import urllib.error
        vegas_engine._SSL_CONTEXTS[:] = [object(), object()]
        with mock.patch.object(vegas_engine.urllib.request, "urlopen",
                               side_effect=urllib.error.URLError("timed out")) as m:
            with self.assertRaises(urllib.error.URLError):
                vegas_engine._api_get("https://example.invalid/x")
        self.assertEqual(m.call_count, 1)

    def test_fails_when_both_stores_reject(self):
        import urllib.error
        a, b = object(), object()
        vegas_engine._SSL_CONTEXTS[:] = [a, b]
        with self.assertRaises(urllib.error.URLError):
            self._run({a, b})


class StakeTest(TempState):
    def test_fifa_and_real_event_stakes_are_separate(self):
        ds.save_stake("vegas", 2000)
        ds.save_real_stake(1500)
        self.assertEqual((ds.load_stakes()["vegas"], ds.load_real_stake()), (2000, 1500))
        ds.save_stake("vegas", 2500)            # a FIFA tét átírása nem viszi el a Real Eventet
        ds.save_stake("tippmixpro", 800)
        self.assertEqual(ds.load_real_stake(), 1500)
        ds.save_real_stake(3000)                # és fordítva
        self.assertEqual(ds.load_stakes(), {"tippmixpro": 800, "vegas": 2500})
        self.assertEqual(json.loads(ds.STAKES_PATH.read_text(encoding="utf-8")),
                         {"tippmixpro": 800, "vegas": 2500, "real_vegas": 3000})

    def test_real_stake_default_without_a_saved_value(self):
        with mock.patch.dict(os.environ, {"BET_STAKE": "700"}, clear=False):
            os.environ.pop("REAL_STAKE_VEGAS", None)
            self.assertEqual(ds.load_real_stake(), 700)
        with mock.patch.dict(os.environ, {"REAL_STAKE_VEGAS": "1200"}, clear=False):
            self.assertEqual(ds.load_real_stake(), 1200)


class SwitchTest(TempState):
    def test_default_is_fifa_only(self):
        self.assertEqual((ds.kind_enabled(False), ds.kind_enabled(True)), (True, False))
        ds.MODE_PATH.write_text("nem json", encoding="utf-8")
        self.assertEqual((ds.kind_enabled(False), ds.kind_enabled(True)), (True, False))

    def test_mode_decides_what_goes_on_vegas(self):
        allowed = {mode: (ds.mode_allows(False, "vegas", mode), ds.mode_allows(True, "vegas", mode))
                   for mode, _ in ds.VEGAS_MODES}
        self.assertEqual(allowed, {"fifa": (True, False), "real": (False, True),
                                   "both": (True, True), "none": (False, False)})
        for mode, _ in ds.VEGAS_MODES:          # a TippmixPro-t a kapcsoló nem érinti
            self.assertTrue(ds.mode_allows(False, "tippmixpro", mode))

    def test_each_kind_is_switched_on_its_own(self):
        ds.set_kind_enabled(True, True)                     # Real Event BE, a FIFA marad
        self.assertEqual((ds.kind_enabled(False), ds.kind_enabled(True)), (True, True))
        ds.set_kind_enabled(False, False)                   # FIFA KI, a Real Event marad
        self.assertEqual((ds.kind_enabled(False), ds.kind_enabled(True)), (False, True))
        ds.set_kind_enabled(True, False)                    # mindkettő KI
        self.assertEqual((ds.kind_enabled(False), ds.kind_enabled(True)), (False, False))
        ds.set_kind_enabled(False, True)
        self.assertEqual(ds.load_vegas_mode(), "fifa")

    def test_a_file_saved_by_5_1_0_is_still_valid(self):
        ds.MODE_PATH.write_text('{"mode": "both"}', encoding="utf-8")
        self.assertEqual((ds.kind_enabled(False), ds.kind_enabled(True)), (True, True))
        ds.save_vegas_mode("ervenytelen")
        self.assertEqual(ds.load_vegas_mode(), "both")


class BetLogTest(TempState):
    def fifa_tip(self):
        from tip_parser import parse_tip
        return mock.Mock(kind="", bookmaker="vegas", odds=1.9, strategy_key="Team Running 8min",
                         time="19:10", home_team="Germany (Manuel)", away_team="Scotland (John)",
                         pick_str="OU OVER 4.5", pick="OVER", line=4.5, minutes="8min")

    def test_real_and_fifa_bets_are_listed_separately(self):
        ds.log_bet(self.tip(), "placed", 1000, bet_ref="5740829371")
        ds.log_bet(self.fifa_tip(), "placed", 2000)
        bets = ds.load_bets(None)
        real, fifa = ds.of_kind(bets, "vegas", real=True), ds.of_kind(bets, "vegas", real=False)
        self.assertEqual(([r["stake"] for r in real], [r["stake"] for r in fifa]), ([1000], [2000]))
        self.assertEqual((real[0]["odds_id"], real[0]["bet_ref"]), ("4927951488", "5740829371"))
        self.assertEqual(ds.summary(bets, "vegas", real=True)["staked_all"], 1000)
        self.assertEqual(ds.summary(bets, "vegas")["staked_all"], 2000)

    def test_real_bet_is_settled_by_the_odds_id(self):
        ds.log_bet(self.tip(), "placed", 1000, bet_ref="5740829371")
        now = datetime.now()
        account = [  # egy másik kimenetel ugyanakkor, és a miénk
            {"odd": "111", "placed": now, "status": "loss", "stake": 500.0, "ret": 0.0, "odds": 1.8,
             "players": frozenset()},
            {"odd": "4927951488", "placed": now + timedelta(seconds=20), "status": "win",
             "stake": 1000.0, "ret": 2050.0, "odds": 2.05, "players": frozenset()},
        ]
        ds.save_settled("vegas", account)
        r = ds.of_kind(ds.load_bets(None), "vegas", real=True)[0]
        self.assertEqual((r["result"], r["account_profit"]), ("win", 1050.0))
        s = ds.summary(ds.load_bets(None), "vegas", real=True)
        self.assertEqual((s["won"], s["lost"], s["profit"]), (1, 0, 1050.0))

    def test_account_row_carries_the_odds_and_event_id(self):
        row = _vegas_row({"id": 9, "type": 0, "status": 1, "totalStake": 1000, "totalWin": 2050,
                          "createdDate": "2026-12-05T15:33:53Z",
                          "selections": [{"id": 4927951488, "eventId": 18541946, "price": 2.05,
                                          "name": "63,5 alatt", "eventName": "Ball State vs. Eastern Michigan",
                                          "eventDate": "2026-12-05T18:00:00Z"}]})
        self.assertEqual((row["odd"], row["event"], row["status"]), ("4927951488", "18541946", "win"))


class ConfigTest(unittest.TestCase):
    ENV = {"TELEGRAM_API_ID": "1", "TELEGRAM_API_HASH": "h", "TELEGRAM_PHONE": "+36",
           "TIPPMIXPRO_ENABLED": "0", "VEGAS_USER": "u", "VEGAS_PASS": "p"}

    def test_real_event_rides_on_the_vegas_office(self):
        with mock.patch.dict(os.environ, dict(self.ENV, VEGAS_ENABLED="1"), clear=False):
            cfg = core._read_config()
        self.assertEqual(sorted(cfg.sources), ["real_vegas", "vegas"])
        self.assertEqual(cfg.sources["real_vegas"].bookmaker, "vegas")
        self.assertEqual(sorted(cfg.creds), ["vegas"])          # egy belépés, egy böngésző
        self.assertFalse(cfg.missing)

    def test_without_vegas_there_is_no_real_event(self):
        with mock.patch.dict(os.environ, dict(self.ENV, VEGAS_ENABLED="0", TIPPMIXPRO_ENABLED="1",
                                              TIPPMIXPRO_USER="u", TIPPMIXPRO_PASS="p"), clear=False):
            cfg = core._read_config()
        self.assertEqual(sorted(cfg.sources), ["tippmixpro"])


class MainViewTest(TempState):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_each_tab_has_its_own_switch_and_stake(self):
        from main_view import MainView
        ds.save_stake("vegas", 2000)
        ds.save_real_stake(1000)
        v = MainView("5.1.2")
        self.assertTrue(v._mode_row.isHidden())                       # TippmixPro fül: nincs kapcsoló
        self.assertEqual(v._stake_title.text(), "Jelenlegi tét")
        self.assertFalse(hasattr(v, "_other_spin"))                   # nincs második tét-mező
        v._select("vegas")
        self.assertFalse(v._mode_row.isHidden())
        self.assertEqual(v._mode_label.text(), "FIFA TIPPEK MEGRAKÁSA:")
        self.assertEqual((v._stake_title.text(), v._stake_spin.value()), ("FIFA tét", 2000))
        v._office_btns["real"].click()
        self.assertEqual((v._office, v._real), ("vegas", True))
        self.assertEqual(v._mode_label.text(), "REAL EVENT MEGRAKÁSA:")
        self.assertEqual((v._stake_title.text(), v._stake_spin.value()), ("Real Event tét", 1000))
        self.assertIn("REAL EVENT", v._eyebrow.text())
        self.assertIn("ki van kapcsolva", v._meta.text())             # alapból a Real Event KI
        v._save_stake(1800)
        self.assertEqual((ds.load_real_stake(), ds.load_stakes()["vegas"]), (1800, 2000))
        v._mode_btns[True].click()                                    # Real Event BE
        self.assertEqual((ds.kind_enabled(False), ds.kind_enabled(True)), (True, True))
        self.assertNotIn("ki van kapcsolva", v._meta.text())
        v._select("vegas")
        v._mode_btns[False].click()                                   # FIFA KI a Vegas fülön
        self.assertEqual((ds.kind_enabled(False), ds.kind_enabled(True)), (False, True))
        self.assertIn("FIFA megrakás ki van kapcsolva", v._meta.text())

    def test_real_event_tab_warns_when_not_a_channel_member(self):
        from main_view import MainView
        ds.begin_run(False, ["vegas"])
        ds.set_telegram("watcher", "ok", channels={"Vegas": True}, unreachable=["Real Vegas"])
        v = MainView("5.1.2")
        v.set_running(True)
        v._select("real")
        self.assertIn("NEM tagja a Real Event csatornának", v._meta.text())
        v._select("vegas")
        self.assertNotIn("csatornának", v._meta.text())
        ds.set_telegram("watcher", "ok", channels={"Vegas": True, "Real Vegas": True}, unreachable=[])
        v._select("real")
        self.assertNotIn("csatornának", v._meta.text())

    def test_each_tab_lists_its_own_bets(self):
        from main_view import MainView
        ds.session_start()
        ds.begin_run(False, ["vegas"])
        ds.log_bet(self.tip(), "placed", 1000, bet_ref="1")
        v = MainView("5.1.0")
        v._select("vegas")
        self.assertEqual(v._kpi["bets"][0].text(), "0")
        v._select("real")
        self.assertEqual(v._kpi["bets"][0].text(), "1")
        self.assertEqual(v._kpi["staked"][0].text().replace("\xa0", " "), "1 000 Ft")


class VegasMarketTabsTest(unittest.TestCase):
    """A Népszerű fülön nem szereplő piac (2026-12-07: Venezia–Sassuolo „Büntetőlapok
    száma”, Gabesz75 gépén is elbukott) gombját a saját fülén kell keresni."""

    RAW = {"marketGroups": [
        {"id": 1, "type": 0, "sortOrder": 0, "name": "Népszerű", "marketIds": [10]},
        {"id": 23, "type": 3, "sortOrder": 3, "name": "Fogadáskészítő", "marketIds": [10, 77]},
        {"id": 6, "type": 0, "sortOrder": 9, "name": "Büntető lapok", "marketIds": [77]},
        {"id": 5, "type": 0, "sortOrder": 8, "name": "Szögletrúgások", "marketIds": [55]},
    ]}

    def test_card_market_tab_then_all(self):
        self.assertEqual(vegas_engine._market_tabs(self.RAW, 77), ["Büntető lapok", "Összes"])

    def test_bet_builder_and_popular_skipped(self):
        self.assertEqual(vegas_engine._market_tabs(self.RAW, 10), ["Összes"])

    def test_unknown_market_falls_back_to_all(self):
        self.assertEqual(vegas_engine._market_tabs(self.RAW, None), ["Összes"])
        self.assertEqual(vegas_engine._market_tabs({}, 77), ["Összes"])


if __name__ == "__main__":
    unittest.main()
