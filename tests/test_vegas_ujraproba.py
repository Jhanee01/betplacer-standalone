"""Vegas: hiányzó szelvény, menet közbeni visszalépés, kiléptetés észlelése (v5.3.1).

2026-12-13 és 12-16 között a barátok gépén 25 Vegas-tipp bukott el:
- 17 azért, mert a Vegas kiléptetett, és ez csak a következő tippnél derült ki,
- 8 „ismeretlen ok” miatt; ebből 7-nél nem jött szelvény az odds-gombra.

Az első rész hamis oldallal fut. A második valódi (headless) Chromiummal, de a vegas.hu-t
egy helyi HTML helyettesíti: nincs hálózat, nincs fiók, nincs fogadás.
"""
import asyncio
import os
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import account_info                                        # noqa: E402
import betplacer_core as core                              # noqa: E402
import notifier                                            # noqa: E402
import vegas_engine as ve                                  # noqa: E402
from test_core_flow import CoreFlowTest as _CoreFlow, FakeEngine  # noqa: E402

TIPP = SimpleNamespace(market="OU", pick="OVER", line=4.5, event_id="111", odds=1.9, time="23:59",
                       home_team="Roma (R0ge)", away_team="Bologna (Kray)")
VALOS = SimpleNamespace(event_id="111", odds_id="777", odds=2.0, piac="OU +157", time="22:00")
PIAC = {"line": 4.5, "OVER": {"id": 777, "oddStatus": 0}}
RESZLETEK = {"id": 111, "sport": {"id": 67}, "markets": [{"id": 1, "name": "Pontok", "oddIds": [777]}],
             "odds": [{"id": 777, "oddStatus": ve._AKTIV, "price": 2.0}]}


class _Lap:
    """Hamis fül: csak a nevét tudja, minden más hívás ártalmatlan."""
    def __init__(self, nev):
        self.nev = nev
        self.mouse = self.keyboard = mock.MagicMock()

    def locator(self, sel):
        return mock.MagicMock(count=lambda: 1)

    def __getattr__(self, nev):
        return lambda *a, **k: None


class MegrakasTest(unittest.TestCase):
    """A place_tip / place_real_tip ciklusa; a lépéseit (szelvény, belépés) a teszt adja."""

    def setUp(self):
        self.kattintas = []
        for nev, ertek in {
            "lookup": lambda eid: dict(PIAC), "_event_details": lambda eid: RESZLETEK,
            "screenshot": lambda *a: None, "_dismiss_cookie": lambda p: None,
            "_clear_slip": lambda p: None, "_close_popups": lambda p: None,
            "_kampanyablak_elrejt": lambda p: False,
            "_find_odd": lambda p, oid: {"name": "4,5 felett", "price": 1.9},
            "_find_on_tabs": lambda p, oid, n, f: {"name": "157 felett", "price": 2.0},
            "_szelveny_diagnozis": lambda p, oid: f"diagnózis: {p.nev}",
            "human_click": lambda p, loc: self.kattintas.append(p.nev),
            "_detect_result": lambda p, e: (True, "ID 5740829371"),
            "_slip_text": lambda p: "", "is_logged_in": lambda p: True,
            "_rand_ms": lambda a, b: 0,
        }.items():
            p = mock.patch.object(ve, nev, ertek)
            p.start()
            self.addCleanup(p.stop)

    def rak(self, valos=False, uj_ful=None):
        self.out = {}
        fn, tipp = (ve.place_real_tip, VALOS) if valos else (ve.place_tip, TIPP)
        return fn(_Lap("régi"), tipp, "u", "p", 500, False, self.out, uj_ful)

    def test_hianyzo_szelveny_utan_uj_fulon_probal_es_sikerul(self):
        for valos in (False, True):
            with self.subTest(valos=valos), \
                    mock.patch.object(ve, "_wait_stake", lambda p, *a: p.nev == "új"):
                self.kattintas.clear()
                nyitott = []
                self.assertEqual(self.rak(valos, lambda: nyitott.append(1) or _Lap("új")), "ok")
                self.assertEqual(len(nyitott), 1)
                # a régi fülön egyetlen kattintás volt (odds), a tét és a Fogadok már az újon
                self.assertEqual(self.kattintas, ["régi", "új", "új", "új"])
                self.assertEqual(self.out["bet_ref"], "5740829371")

    def test_ha_sosem_jon_szelveny_az_ok_bekerul_a_jelentesbe(self):
        for valos in (False, True):
            with self.subTest(valos=valos), mock.patch.object(ve, "_wait_stake", lambda p, *a: False):
                nyitott = []
                self.assertEqual(self.rak(valos, lambda: nyitott.append(1) or _Lap("új")), "fail")
                self.assertEqual(self.out["error"], "3 kísérlet után sem: a szelvény nem jelent "
                                                    "meg az odds-gomb megnyomása után")
                self.assertEqual(self.out["detail"], "diagnózis: új")
                self.assertEqual(len(nyitott), 2)       # az utolsó próba után már nem kell új fül

    def test_a_visszalepes_nem_vesz_el_egyet_a_harom_probabol(self):
        # 2026-12-15 05:03: az utolsó próba visszalépésre ment el, a tipp belépve bukott el
        for valos in (False, True):
            with self.subTest(valos=valos):
                belepve = {"be": False}
                szelveny = iter([False, False, True])
                with mock.patch.object(ve, "is_logged_in", lambda p: belepve["be"]), \
                        mock.patch.object(ve, "ensure_logged_in",
                                          lambda *a: belepve.update(be=True)) , \
                        mock.patch.object(ve, "_odds_kattintas", lambda p, oid: next(szelveny)):
                    self.assertEqual(self.rak(valos), "ok")

    def test_folyton_kilepteto_vegas_mellett_is_veget_er(self):
        for valos in (False, True):
            with self.subTest(valos=valos), \
                    mock.patch.object(ve, "is_logged_in", lambda p: False), \
                    mock.patch.object(ve, "ensure_logged_in") as belep:
                self.assertEqual(self.rak(valos), "fail")
                self.assertEqual(belep.call_count, 4)     # 1 ingyen + a 3 próba
                self.assertIn("megrakás közben kiléptetett", self.out["error"])

    def test_minden_kudarcnak_van_oka(self):
        esetek = {
            "a piac fel van függesztve":
                {"lookup": lambda e: dict(PIAC, OVER={"id": 777, "oddStatus": 1})},
            "a Vegas kínálata nem kérdezhető le": {"lookup": mock.Mock(side_effect=OSError("x"))},
        }
        for ok, cserek in esetek.items():
            with self.subTest(ok=ok), mock.patch.multiple(ve, **cserek), \
                    mock.patch.object(ve.time, "sleep"):
                self.assertEqual(self.rak(), "fail")
                self.assertEqual(self.out["error"], f"3 kísérlet után sem: {ok}")

    def test_a_motor_a_valodi_hibat_adja_nem_a_korabbi_probaet(self):
        motor = ve.VegasEngine("u", "p", 500)
        motor._page = _Lap("régi")
        with mock.patch.object(ve, "_park"), \
                mock.patch.object(ve.VegasEngine, "_uj_ful", lambda s: _Lap("új")), \
                mock.patch.object(ve, "_wait_stake", lambda p, *a: False), \
                mock.patch.object(ve, "is_logged_in", lambda p: p.nev == "régi"), \
                mock.patch.object(ve, "ensure_logged_in",
                                  side_effect=ve.VegasManualLoginNeeded(ve.MANUAL_LOGIN_MSG)):
            self.assertEqual(motor.place(TIPP), "fail")
        self.assertEqual(motor.last_error, f"kivétel: {ve.MANUAL_LOGIN_MSG}")   # a 6-os jegy szövege
        self.assertEqual(motor.last_error_detail, "")


class KileptetesTest(unittest.TestCase):
    """A valódi run_session: a fiókolvasás kiléptetést jelez, a többi hamis."""

    def futtat(self, infok, visszalep):
        """`infok`: a fiókolvasások eredményei sorban (az utolsó ismétlődik)."""
        eset = _CoreFlow("test_default_switch_places_fifa_only")
        eset.setUp()
        self.addCleanup(eset.doCleanups)
        infok, uzenetek, hivasok, ora = list(infok), [], [], {"t": 1_800_000_000.0}

        class Motor(FakeEngine):
            def visszalep(self):
                hivasok.append(1)
                visszalep()

        class Ido(core.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls.fromtimestamp(ora["t"], tz)

        eredeti = asyncio.sleep

        async def gyors(mp):                    # a fiókkör 30 mp-e azonnal letelik, az óra lép
            ora["t"] += 30 if mp == 30 else 0
            await eredeti(0.001)

        async def figyelo(**kw):
            hatar = time.monotonic() + 60
            while time.monotonic() < hatar:
                await eredeti(0.002)
                if len(infok) == 1 and hivasok_kesz():
                    return
            raise AssertionError("a fiókkör nem ért végig")

        vege = {"t": None}

        def hivasok_kesz():
            vege["t"] = vege["t"] or ora["t"]
            return ora["t"] - vege["t"] > 3600          # még egy „óra” a végállapotban

        def olvas(eng, bm):
            return dict(infok.pop(0) if len(infok) > 1 else infok[0])

        with mock.patch.object(ve, "VegasEngine", Motor), \
                mock.patch.object(account_info, "read_info", olvas), \
                mock.patch.object(core, "datetime", Ido), \
                mock.patch.object(core.asyncio, "sleep", gyors), \
                mock.patch.dict(os.environ, {"NOTIFY_BOT_TOKEN": "kitalalt", "NOTIFY_CHAT_ID": "1"}), \
                mock.patch.object(notifier, "get_me", lambda t: {"ok": True}), \
                mock.patch.object(notifier, "send_message",
                                  lambda t, c, m: uzenetek.append(m) or True), \
                mock.patch.object(core_watcher(), "start_watcher", figyelo):
            asyncio.run(core.run_session(lambda m, kind="info": eset.log.append(m)))
        return hivasok, uzenetek, eset.log

    BENT, KINT = {"account": "x", "balance": 1.0}, {"logged_out": True}

    def test_sikeres_visszalepesrol_nem_megy_uzenet(self):
        hivasok, uzenetek, naplo = self.futtat([self.BENT, self.KINT, self.BENT], lambda: None)
        self.assertEqual((len(hivasok), uzenetek), (1, []))
        self.assertIn("[Vegas] Belépve.", naplo)

    def test_egy_kileptetesre_egy_proba_es_egy_uzenet(self):
        def bukik():
            raise RuntimeError("Vegas bejelentkezés 3 kísérlet után is sikertelen.")
        hivasok, uzenetek, _ = self.futtat([self.BENT, self.KINT], bukik)
        self.assertEqual(len(hivasok), 1)               # órákon át kint: nem próbálkozik újra
        self.assertEqual(len(uzenetek), 1)
        self.assertIn("Addig a Vegas-tippek kimaradnak", uzenetek[0])

    def test_kezi_belepesnel_a_motor_ertesit_es_belepes_utan_ujra_szol(self):
        ve._MANUAL_NOTIFIED[0] = 0.0
        self.addCleanup(lambda: ve._MANUAL_NOTIFIED.__setitem__(0, 0.0))
        jelzett = []

        def kezi():                                     # mint az ensure_logged_in
            if ve.time.time() - ve._MANUAL_NOTIFIED[0] > 3600:
                ve._MANUAL_NOTIFIED[0] = ve.time.time()
                jelzett.append(1)
            raise ve.VegasManualLoginNeeded(ve.MANUAL_LOGIN_MSG)

        K, B = self.KINT, self.BENT
        hivasok, uzenetek, naplo = self.futtat([B, K, K, K, B, B, K], kezi)
        self.assertEqual((len(hivasok), len(jelzett)), (2, 2))   # a második kiléptetésről is
        self.assertEqual(uzenetek, [])                  # a magból nem megy dupla üzenet
        self.assertIn("[Vegas] Újra belépve — a Vegas-tippek megrakása folytatódik.", naplo)


    def test_tipp_kozben_kert_kezi_belepes_utan_is_szol_a_kovetkezo_kileptetesrol(self):
        # a korábbi (egy órán belüli) értesítést egy tipp küldte; azóta belépve láttuk
        ve._MANUAL_NOTIFIED[0] = ve.time.time()
        self.addCleanup(lambda: ve._MANUAL_NOTIFIED.__setitem__(0, 0.0))
        korlat = []

        def kezi():
            korlat.append(ve._MANUAL_NOTIFIED[0])
            raise ve.VegasManualLoginNeeded(ve.MANUAL_LOGIN_MSG)

        self.futtat([self.BENT, self.KINT], kezi)
        self.assertEqual(korlat, [0.0])


def core_watcher():
    import telegram_watcher
    return telegram_watcher


FEJLEC_BE = "<div data-qid='navigation-user'>fiók</div>"
FEJLEC_KI = "<button data-qid='nav-login-btn'>Bejelentkezés</button>"
OLDAL = """<html><body>%s<div role='dialog'>Reklám ablak</div>
<button class='OddBoxButton x' data-fbp-odd='777'>1.9</button>
<div class='BetSlipContainer'>A szelvény üres</div></body></html>"""


class ValodiBongeszoTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls.pw = sync_playwright().start()
        cls.bongeszo = cls.pw.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.bongeszo.close()
        cls.pw.stop()

    def setUp(self):
        self.ctx = self.bongeszo.new_context()
        self.addCleanup(self.ctx.close)
        self.fejlec = FEJLEC_BE
        self.ctx.route("**/*", lambda r: r.fulfill(content_type="text/html; charset=utf-8",
                                                   body=OLDAL % self.fejlec))
        self.lap = self.ctx.new_page()
        self.lap.goto("https://vegas.hu/sports")

    def motor(self):
        m = ve.VegasEngine("u", "p", 500)
        m._page, m._browser = self.lap, self.bongeszo
        return m

    def test_fulcsere_a_regi_bezarul_a_belepes_es_a_tarolo_megmarad(self):
        self.ctx.add_cookies([{"name": "s", "value": "1", "url": "https://vegas.hu"}])
        self.lap.evaluate("() => sessionStorage.setItem('token', 'abc')")
        m = self.motor()
        tarolo = {}
        with mock.patch.object(ve.titoktar, "fajl_ir", lambda p, b: tarolo.update(b=b)), \
                mock.patch.object(ve.titoktar, "fajl_olvas", lambda p: tarolo["b"]):
            uj = m._uj_ful()
        uj.goto("https://vegas.hu/sports")
        self.assertTrue(self.lap.is_closed())
        self.assertIs(m._page, uj)
        self.assertEqual(len(self.ctx.pages), 1)
        self.assertEqual(uj.evaluate("() => [document.cookie, sessionStorage.getItem('token')]"),
                         ["s=1", "abc"])

    def test_ha_nem_nyilik_uj_ful_a_regi_marad(self):
        m = self.motor()
        with mock.patch.object(type(self.ctx), "new_page", side_effect=RuntimeError("x")), \
                mock.patch.object(ve, "save_session_storage"):
            self.assertIs(m._uj_ful(), self.lap)
        self.assertFalse(self.lap.is_closed())

    def test_diagnozis_megmutatja_mi_van_az_oldalon(self):
        d = ve._szelveny_diagnozis(self.lap, 777)
        for resz in ("ablak: ", "jelvény: 0", "belépve: True", "OddBoxButton",
                     "Reklám ablak", "A szelvény üres"):
            self.assertIn(resz, d)
        self.assertNotIn("?", d)

    def test_a_fiokolvasas_jelzi_a_kileptetest(self):
        for fejlec, vart in ((FEJLEC_KI, {"logged_out": True}), (FEJLEC_BE, {}), ("", {})):
            with self.subTest(fejlec=fejlec):
                self.fejlec = fejlec            # félig betöltött oldal ("") nem kiléptetés
                self.assertEqual(account_info.read_info(self.motor(), "vegas", timeout_s=1), vart)


if __name__ == "__main__":
    unittest.main()
