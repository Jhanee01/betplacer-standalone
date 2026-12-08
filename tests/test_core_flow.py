"""A futtató mag teljes útja Real Event és FIFA tippel (v5.1.0) — hamis motorral.

A valódi run_session fut: csak a böngésző-motor, a Telegram-figyelő és a fiók-lekérés
hamis. Nincs hálózat, nincs fogadás, nincs Telegram-üzenet; minden fájl ideiglenes
mappába megy. Azt ellenőrzi, amit élesben senki nem tud kockázat nélkül kipróbálni:
a kapcsoló szerint melyik tipp megy a motorhoz, és mekkora téttel.
"""
import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import account_info                                        # noqa: E402
import account_sync                                        # noqa: E402
import betplacer_core as core                              # noqa: E402
import dashboard_state as ds                               # noqa: E402
import telegram_watcher                                    # noqa: E402
import vegas_engine                                        # noqa: E402
from real_tip import parse_real_tip                        # noqa: E402
from test_real_event import MESSAGE                        # noqa: E402

ENV = {"TELEGRAM_API_ID": "1", "TELEGRAM_API_HASH": "h", "TELEGRAM_PHONE": "+36",
       "TIPPMIXPRO_ENABLED": "0", "VEGAS_ENABLED": "1", "VEGAS_USER": "u", "VEGAS_PASS": "p",
       "BET_DRY_RUN": "0", "NOTIFY_BOT_TOKEN": "", "NOTIFY_CHAT_ID": ""}   # értesítő bot KI


class _Alive:
    def is_connected(self): return True
    def is_closed(self): return False


class FakeEngine:
    """A Vegas-motor helyett: feljegyzi, mit kapott megrakásra."""
    calls: list = []

    def __init__(self, username, password, stake, dry_run):
        self._browser = self._page = _Alive()
        self.last_error, self.last_bet_ref = "", "5740829371"

    def start(self): pass
    def stop(self): pass
    def save_session(self): pass

    def place(self, tip, stake):
        FakeEngine.calls.append(("fifa", stake))
        return "ok"

    def place_real(self, tip, stake):
        FakeEngine.calls.append(("real", stake, tip.odds_id))
        return "ok"


def real_tip():
    t = parse_real_tip(MESSAGE)
    t.source = "real_vegas"
    return t


def fifa_tip():
    return mock.Mock(kind="", bookmaker="vegas", source="vegas", bookmaker_label="Vegas",
                     odds=1.9, strategy_key="Team Running 8min", strategy="Team Running 8min",
                     time="23:59", home_team="Germany (Manuel)", away_team="Scotland (John)",
                     market="OU", pick_str="OU OVER 4.5", pick="OVER", line=4.5, minutes="8min")


class CoreFlowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        FakeEngine.calls = []
        self.log = []
        self.watcher_args = {}
        patches = [mock.patch.object(ds, n, self.tmp / getattr(ds, n).name)
                   for n in ("STAKES_PATH", "MODE_PATH", "BETS_PATH", "SETTLED_PATH", "STATUS_PATH")]
        patches += [
            mock.patch.dict(os.environ, ENV, clear=False),
            mock.patch.object(vegas_engine, "VegasEngine", FakeEngine),
            mock.patch.object(core.random, "uniform", lambda a, b: 0.0),     # nincs 30–120 mp várakozás
            mock.patch.object(core, "_prevent_sleep", lambda: False),
            mock.patch.object(core, "_allow_sleep", lambda: None),
            mock.patch.object(account_info, "read_info", lambda eng, bm: {}),
            mock.patch.object(account_sync, "fetch_account", lambda eng, bm, since: []),
            mock.patch.object(account_sync, "tracking_since", lambda: None),
            mock.patch.object(account_sync, "due_report_day", lambda: None),
            mock.patch.object(account_sync, "record_placed", lambda *a, **k: None),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        ds.save_stake("vegas", 2000)
        ds.save_real_stake(1500)

    def run_with(self, script):
        """A valódi run_session; a hamis figyelő a `script` szerint adja a tippeket."""
        async def fake_watcher(**kw):
            self.watcher_args = kw
            expected = await script(kw["on_tip"])
            for _ in range(100):                      # megvárjuk, míg a tippek végigérnek
                if len(FakeEngine.calls) >= expected:
                    break
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.2)

        with mock.patch.object(telegram_watcher, "start_watcher", fake_watcher):
            asyncio.run(core.run_session(lambda msg, kind="info": self.log.append(msg)))

    def test_both_kinds_are_placed_with_their_own_stake(self):
        ds.save_vegas_mode("both")

        async def script(on_tip):
            on_tip(real_tip())
            on_tip(fifa_tip())
            on_tip(real_tip())                        # ugyanaz a tipp még egyszer: nem megy kétszer
            return 2

        self.run_with(script)
        self.assertEqual(sorted(FakeEngine.calls), [("fifa", 2000), ("real", 1500, "4927951488")])
        bets = ds.load_bets(None)
        real, fifa = ds.of_kind(bets, "vegas", real=True), ds.of_kind(bets, "vegas")
        self.assertEqual([(r["outcome"], r["stake"], r["bet_ref"]) for r in real],
                         [("placed", 1500, "5740829371")])
        self.assertEqual([(r["outcome"], r["stake"]) for r in fifa], [("placed", 2000)])
        # a Real Event csatornát is figyeli, és ilyenkor a hiánya hibának számít
        self.assertEqual(sorted(self.watcher_args["channels"].values()), ["real_vegas", "vegas"])
        self.assertFalse(self.watcher_args["optional"])

    def test_default_switch_places_fifa_only(self):
        async def script(on_tip):                     # nincs mentett kapcsoló → FIFA
            on_tip(real_tip())
            on_tip(fifa_tip())
            return 1

        self.run_with(script)
        self.assertEqual(FakeEngine.calls, [("fifa", 2000)])
        self.assertEqual(ds.of_kind(ds.load_bets(None), "vegas", real=True), [])
        self.assertTrue(any("Real Event megrakás ki van kapcsolva" in m for m in self.log))
        self.assertEqual(set(self.watcher_args["optional"]), {"real_vegas"})

    def test_missing_real_event_channel_is_reported_to_the_main_window(self):
        async def script(on_tip):
            say = self.watcher_args["log"]
            say("Csatlakozás a Telegramhoz...", "muted")
            say("[Vegas] Csatorna rendben: „FIFA”", "ok")
            say("[Real Vegas] A csatorna ezzel a Telegram-fiókkal nem érhető el — innen nem jön tipp.", "muted")
            say("Figyelés aktív. Várom a tippeket…", "ok")
            self.watching = dict(ds.load_status()["telegram"]["watcher"])
            return 0

        self.run_with(script)
        # nem hiba (a Real Event ki van kapcsolva), de a főablak tud róla
        self.assertEqual((self.watching["state"], self.watching["unreachable"]), ("ok", ["Real Vegas"]))

    def test_switch_and_stake_changed_while_running(self):
        async def script(on_tip):
            on_tip(real_tip())                        # FIFA-n áll → kimarad
            await asyncio.sleep(0.1)
            ds.set_kind_enabled(True, True)           # Real Event BE, FIFA KI, új tét — futás közben
            ds.set_kind_enabled(False, False)
            ds.save_real_stake(3000)
            t = real_tip()
            t.odds_id = "4927951999"                  # egy következő Real Event tipp
            on_tip(t)
            on_tip(fifa_tip())                        # most a FIFA marad ki
            return 1

        self.run_with(script)
        self.assertEqual(FakeEngine.calls, [("real", 3000, "4927951999")])

    def test_late_tip_is_not_moved_to_the_next_day(self):
        """2026-12-07: a kezdés percében érkezett tipp eseménye már nem volt kint; a gép a
        "HH:MM"-et később másnapra tolta, és 24 órán át (141×) próbálkozott. Most a
        kezdést az érkezéskor rögzíti: a 3 gyors próba után feladja."""
        from datetime import datetime as real_dt, timedelta

        class Clock(real_dt):
            offset = timedelta(0)

            @classmethod
            def now(cls, tz=None):
                return real_dt.now(tz) + cls.offset

        def place_notfound(eng, tip, stake):          # minden próba 6 percet "eltelt"
            FakeEngine.calls.append(("fifa", stake))
            Clock.offset += timedelta(minutes=6)
            return "notfound"

        tip = fifa_tip()
        tip.time = (real_dt.now() - timedelta(minutes=1)).strftime("%H:%M")
        for p in (mock.patch.object(core, "datetime", Clock),
                  mock.patch.object(core, "EVENT_RETRY_WAIT", 0.01),
                  mock.patch.object(core, "LATE_RETRY_WAIT", 0.01),
                  mock.patch.object(core.hibakoveto, "hiba", lambda *a, **k: None),
                  mock.patch.object(FakeEngine, "place", place_notfound)):
            p.start()
            self.addCleanup(p.stop)

        async def script(on_tip):
            on_tip(tip)
            return core.MAX_EVENT_RETRIES + 1

        self.run_with(script)
        self.assertEqual(len(FakeEngine.calls), core.MAX_EVENT_RETRIES + 1)
        self.assertFalse(any("perc múlva kezdődik" in m for m in self.log))
        self.assertTrue(any("[BET_FAIL]" in m for m in self.log))
        self.assertEqual([r["outcome"] for r in ds.of_kind(ds.load_bets(None), "vegas")], ["failed"])


if __name__ == "__main__":
    unittest.main()
