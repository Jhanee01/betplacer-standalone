"""A futtató mag és a kézi Vegas-belépés (v5.4.0) — hamis motorral.

A motor a Cloudflare-pipa idejére szándékosan leválik a Chrome-ról. A mag eddig a
levált motort leállt böngészőnek nézte volna (újraindítás → új belépő-ablak, körbe), a
belépésre váró Vegast pedig induláskor kihagyta. Itt a valódi run_session fut; csak a
motor, a Telegram-figyelő és a fiók-lekérés hamis.
"""
import asyncio
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import account_info                                        # noqa: E402
import betplacer_core as core                              # noqa: E402
import dashboard_state as ds                               # noqa: E402
import vegas_engine                                        # noqa: E402
import test_core_flow as alap                              # noqa: E402
from test_core_flow import FakeEngine, fifa_tip            # noqa: E402


class VaroMotor(FakeEngine):
    """Vegas-motor, amely kézi belépésre tud várni. Osztályszinten vezérelhető, mert a
    mag hozza létre."""
    hivasok: list = []
    indulaskor_var = True
    belephet = False
    egy = None

    def __init__(self, *a):
        super().__init__(*a)
        VaroMotor.egy = self
        self.var = False

    @property
    def kezi_belepes_alatt(self):
        return self.var

    def start(self):
        VaroMotor.hivasok.append("start")
        if VaroMotor.indulaskor_var:
            self.var = True
            raise vegas_engine.VegasManualLoginNeeded(vegas_engine.SHOWN_MSG)

    def kezi_belepesre_var(self):
        if "kor" not in VaroMotor.hivasok:
            vegas_engine._UZENETEK.append(("Vegas: új ablakban megnyílt a belépő-oldal", "warn"))
        VaroMotor.hivasok.append("kor")
        if VaroMotor.belephet:
            self.var = False
            vegas_engine._UZENETEK.append(("Vegas: belépés kész a külön ablakban", "ok"))
        return self.var

    def belepo_ablak_elore(self):
        VaroMotor.hivasok.append("elore")

    def visszalep(self):
        VaroMotor.hivasok.append("visszalep")

    def place(self, tip, stake):
        if self.var:
            self.last_error = vegas_engine.KEZI_VAR_MSG
            FakeEngine.calls.append(("var", stake))
            return "fail"
        return super().place(tip, stake)


class KeziBelepesMagTest(unittest.TestCase):
    run_with = alap.CoreFlowTest.run_with

    def setUp(self):
        alap.CoreFlowTest.setUp(self)
        VaroMotor.hivasok, VaroMotor.indulaskor_var, VaroMotor.belephet = [], True, False
        self.olvasasok = []

        def read_info(eng, bm):
            self.olvasasok.append(eng.var)
            return {"account": "teszt", "balance": 1000.0}

        for p in (mock.patch.object(vegas_engine, "VegasEngine", VaroMotor),
                  mock.patch.object(account_info, "read_info", read_info),
                  mock.patch.object(core, "VEGAS_LOGIN_POLL_S", 0.05),
                  mock.patch.object(core.hibakoveto, "hiba", lambda *a, **k: None)):
            p.start()
            self.addCleanup(p.stop)
        vegas_engine.uzenetek_ki()
        vegas_engine.gomb_keres_volt()
        self.addCleanup(vegas_engine._MOTOR.__setitem__, 0, None)

    def test_vegas_waiting_for_the_user_is_kept_and_resumes_by_itself(self):
        async def script(on_tip):
            await asyncio.sleep(0.3)                  # a mag közben köröz
            self.korok_elotte = VaroMotor.hivasok.count("kor")
            on_tip(fifa_tip())                        # tipp várakozás közben
            await asyncio.sleep(0.3)
            VaroMotor.belephet = True                 # a felhasználó belépett
            await asyncio.sleep(0.3)
            t = fifa_tip()
            t.time = "23:58"
            on_tip(t)
            return 2

        self.run_with(script)
        # a Vegas nem maradt ki, a csatornáját figyeli, és nem indította újra a motort
        self.assertIn("vegas", self.watcher_args["channels"].values())
        self.assertEqual(VaroMotor.hivasok.count("start"), 1)
        self.assertTrue(any("emberi ellenőrzés" in m for m in self.log))
        self.assertFalse(any("ez az iroda most kimarad" in m for m in self.log))
        self.assertGreater(self.korok_elotte, 1)
        # várakozás közben a fiókot nem olvassa (a levált motornak nincs füle)
        self.assertEqual(self.olvasasok, [False])
        # a közben érkezett tipp érthető okkal bukik, az utána jövő megy
        self.assertEqual(FakeEngine.calls, [("var", 2000), ("fifa", 2000)])
        self.assertEqual(sorted(r["outcome"] for r in ds.of_kind(ds.load_bets(None), "vegas")),
                         ["failed", "placed"])
        self.assertTrue(any(vegas_engine.KEZI_VAR_MSG in m for m in self.log))
        # a motor üzenetei a főablak naplójába kerülnek, az iroda nevével
        self.assertIn("[Vegas] új ablakban megnyílt a belépő-oldal", self.log)
        self.assertIn("[Vegas] belépés kész a külön ablakban", self.log)
        self.assertTrue(any("Újra belépve" in m for m in self.log))

    def test_the_login_button_goes_to_the_running_engine(self):
        VaroMotor.indulaskor_var = False

        async def script(on_tip):
            eng = VaroMotor.egy
            self.assertFalse(vegas_engine.gomb_belepes())     # nem a valódi Chrome-ban fut
            vegas_engine._MOTOR[0] = eng                      # (élesben a motor állítja be)
            self.assertTrue(vegas_engine.gomb_belepes())      # belépve: a motor ellenőriz
            await asyncio.sleep(0.3)
            self.elso = list(VaroMotor.hivasok)
            eng.var = True                                    # közben kézi belépésre vár
            self.assertTrue(vegas_engine.gomb_belepes())      # a nyitott ablak jön előre
            await asyncio.sleep(0.3)
            VaroMotor.belephet = True
            await asyncio.sleep(0.2)
            return 0

        self.run_with(script)
        self.assertEqual(self.elso, ["start", "visszalep"])
        self.assertIn("[Vegas] Belépve.", self.log)
        self.assertEqual(VaroMotor.hivasok.count("visszalep"), 1)
        self.assertEqual(VaroMotor.hivasok.count("elore"), 1)

    def test_a_restart_that_needs_the_user_is_not_an_error(self):
        VaroMotor.indulaskor_var = False
        hibak = []

        async def script(on_tip):
            eng = VaroMotor.egy
            VaroMotor.indulaskor_var = True               # az újraindított böngészőben pipa kell
            eng._browser = None                           # a böngésző leállt
            on_tip(fifa_tip())
            return 1

        with mock.patch.object(core.hibakoveto, "hiba", lambda *a, **k: hibak.append(a)):
            self.run_with(script)
        self.assertEqual(VaroMotor.hivasok.count("start"), 2)
        self.assertTrue(any("Böngésző újraindítva" in m and "emberi ellenőrzés" in m
                            for m in self.log))
        self.assertFalse(any("újraindítása sikertelen" in m for m in self.log))
        self.assertEqual(FakeEngine.calls, [("var", 2000)])
        self.assertEqual([h[0] for h in hibak], ["Sikertelen fogadás"])


if __name__ == "__main__":
    unittest.main()
