"""Vegas: kézi belépés leválással (v5.4.0) — a Cloudflare-pipa idejére a motor leválik.

2026-12-21 (dashboard): a rácsatlakozott program mellett a pipa „Ellenőrzés sikertelen”
lett, akárhányszor kattintott rá a felhasználó; leállított programmal elsőre átment. A
„Vegas belépés” gomb eddig a futó motor Chrome-jában nyitott ablakot, vagyis ugyanebbe
futott. Itt a valódi VegasEngine megy végig egy rejtett (headless) Chrome-on és egy kamu
vegas-oldalon (helyi HTTP-szerver): nincs hálózat, nincs fiók, a vágólaphoz nem nyúl.

Amit ellenőriz: várakozás alatt SEMMI nincs a Chrome-ra csatlakozva (a Cloudflare kerete
sem); a belépő-oldal külön ablakban nyílik; belépés után az ablak bezárul, a motor a saját
fülét veszi át; bezárt ablaknál nem nyitogat újat; leállításkor feltakarít.
"""
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import vegas_engine as ve                                  # noqa: E402


def szabad_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# A kamu Vegas: fejléc (belépve / Bejelentkezés gomb), belépő-űrlap a Cloudflare-kerettel
# (más origin, ezért a Chrome-ban külön célpont, mint élesben), a belépés a localStorage
# „authentication” elemét írja, ahogy a valódi oldal.
OLDAL = """<!doctype html><html><body><header id=h></header><div id=modal></div><script>
window.Cookiebot = {hasResponse: true};
const exp = () => { try { return (JSON.parse(localStorage.getItem('authentication') || 'null') || {}).expirationDate } catch (e) { return null } };
const inn = () => (exp() || 0) > Date.now();
function render() {
  document.getElementById('h').innerHTML = inn()
    ? "<div data-qid='navigation-user'>Felhasznalo</div>"
    : "<button data-qid='nav-login-btn' onclick='openLogin()'>Bejelentkezes</button>";
}
function openLogin() {
  document.getElementById('modal').innerHTML = "<input name='username'><input name='password' type='password'>"
    + "<iframe src='http://localhost:PORT/challenges.cloudflare.com/turnstile'></iframe>"
    + "<input type=hidden name='cf-turnstile-response' value=''>"
    + "<button class='btn-action'>Bejelentkezes</button>";
}
function doLogin() {
  localStorage.setItem('authentication', JSON.stringify({expirationDate: Date.now() + 3600000}));
  document.getElementById('modal').innerHTML = ''; render();
}
if (new URLSearchParams(location.search).get('modal') === 'login' && !inn()) openLogin();
render();
</script></body></html>"""


class _Kezelo(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.endswith("robots.txt"):
            torzs, tipus = b"User-agent: *\n", "text/plain"
        elif "challenges.cloudflare.com" in self.path:
            torzs, tipus = b"<html><body>Igazolja, hogy On ember.</body></html>", "text/html"
        else:
            torzs, tipus = OLDAL.replace("PORT", str(self.server.server_port)).encode(), "text/html"
        self.send_response(200)
        self.send_header("Content-Type", tipus + "; charset=utf-8")
        self.end_headers()
        self.wfile.write(torzs)

    def log_message(self, *a):
        pass


@unittest.skipUnless(ve.find_chrome(), "nincs telepített Google Chrome")
class KeziBelepesTest(unittest.TestCase):
    def setUp(self):
        self.szerver = ThreadingHTTPServer(("127.0.0.1", 0), _Kezelo)
        threading.Thread(target=self.szerver.serve_forever, daemon=True).start()
        self.addCleanup(self.szerver.shutdown)
        alap = f"http://127.0.0.1:{self.szerver.server_port}/vegas.hu"
        tmp = Path(tempfile.mkdtemp(prefix="bp_kezi_"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)   # a teszt-profil ne maradjon ott
        self.naplo, self.ertesites, self.vagolap = [], [], []
        zaszlok = ve.chrome_flags
        foltok = [
            mock.patch.object(ve, "CDP_PORT", szabad_port()),
            mock.patch.object(ve, "PROFILE_DIR", tmp / "profil"),
            mock.patch.object(ve, "VEGAS_URL", f"{alap}/sports"),
            mock.patch.object(ve, "VEGAS_LOGIN_URL", f"{alap}/sports?modal=login"),
            mock.patch.object(ve, "PROBE_URL", f"{alap}/robots.txt"),
            mock.patch.object(ve, "VEGAS_SESSION_JSON", tmp / "vegas_session.json"),
            mock.patch.object(ve, "VEGAS_SS_JSON", tmp / "vegas_ss.json"),
            mock.patch.object(ve, "_PROBE_EVERY_S", 0.2),
            mock.patch.object(ve, "chrome_flags", lambda: [*zaszlok(), "--headless=new"]),
            mock.patch.object(ve, "log", self.naplo.append),
            mock.patch.object(ve, "_notify", self.ertesites.append),
            mock.patch.object(ve, "screenshot", lambda page, label: None),
            # a valódi vágólaphoz a teszt nem nyúl
            mock.patch.object(ve.titoktar, "jelszo_vagolapra",
                              lambda j: self.vagolap.append(("ra", j)) or True),
            mock.patch.object(ve.titoktar, "jelszo_vagolaprol",
                              lambda j: self.vagolap.append(("le", j))),
        ]
        for f in foltok:
            f.start()
            self.addCleanup(f.stop)
        ve._MANUAL_NOTIFIED[0] = 0.0
        ve.uzenetek_ki()
        self.motor = ve.VegasEngine("teszt@example.com", "teszt-jelszo", 500)
        self.addCleanup(self._leall)

    def _leall(self):
        try:
            self.motor.stop()
        finally:
            try:
                with ve._CdpRaw() as c:                    # a teszt-Chrome leállítása
                    c.send("Browser.close")
            except Exception:
                pass
            for _ in range(25):                            # amíg elengedi a profilt
                if not ve.cdp_alive():
                    break
                time.sleep(0.2)
            time.sleep(0.5)

    # ── segédek: nyers CDP, ahogy a motor is néz ─────────────────────────────────────

    @staticmethod
    def celpontok():
        with ve._CdpRaw() as c:
            return c.send("Target.getTargets")["targetInfos"]

    @staticmethod
    def a_fulon(tid, kifejezes):
        with ve._CdpRaw() as c:
            sid = c.send("Target.attachToTarget", {"targetId": tid, "flatten": True})["sessionId"]
            try:
                return c.send("Runtime.evaluate", {"expression": kifejezes, "returnByValue": True},
                              session=sid)["result"].get("value")
            finally:
                c.send("Target.detachFromTarget", {"sessionId": sid})

    def kor(self):
        """A futtató mag egy köre (élesben 2 mp-enként)."""
        time.sleep(0.3)
        return self.motor.kezi_belepesre_var()

    def varakozas_indul(self, hivas):
        with self.assertRaises(ve.VegasManualLoginNeeded):
            hivas()
        self.assertTrue(self.motor.kezi_belepes_alatt)
        w = ve._AWAIT_HUMAN[0]
        self.assertTrue(w["probe"])
        self.assertIsNone(w["login"])
        return w

    # ── a teljes út ──────────────────────────────────────────────────────────────────

    def test_the_engine_detaches_until_the_user_has_signed_in(self):
        motor = self.motor
        w = self.varakozas_indul(motor.start)
        sajat = w["probe"]
        self.assertTrue(next(t for t in self.celpontok() if t["targetId"] == sajat)
                        ["url"].endswith("robots.txt"))
        self.assertEqual(len(self.ertesites), 1)           # Telegram: mit kell tenni
        self.assertIn("új ablakban megnyílt", self.ertesites[0])

        # 1. kör: leválás + belépő-ablak + jelszó a vágólapra
        self.assertTrue(self.kor())
        self.assertIsNone(motor._browser)
        self.assertIsNone(ve._REAL_CTX[0])
        belepo = w["login"]
        self.assertTrue(belepo and belepo != sajat)
        self.assertEqual(self.vagolap, [("ra", "teszt-jelszo")])
        uzenet = ve.uzenetek_ki()
        self.assertEqual(len(uzenet), 1)
        self.assertIn("új ablakban megnyílt a belépő-oldal", uzenet[0][0])
        time.sleep(1.5)                                    # a belépő-oldal betölt
        cel = self.celpontok()
        self.assertIn("modal=login", next(t for t in cel if t["targetId"] == belepo)["url"])
        self.assertEqual(len([t for t in cel if t["type"] == "iframe"]), 1,
                         "a kamu Cloudflare-keret külön célpont (mint élesben)")
        self.assertFalse([t["url"] for t in cel if t["attached"]],
                         "várakozás alatt semmi nincs a Chrome-ra csatlakozva")

        # további körök belépés előtt: vár, és a figyelés után sem marad csatlakozva
        self.assertTrue(self.kor())
        self.assertTrue(self.kor())
        self.assertFalse([t["url"] for t in self.celpontok() if t["attached"]])

        # tipp és visszalépés közben: nem nyúl a Chrome-hoz, gyorsan elbukik
        tipp = mock.Mock(market="OU", pick="OVER", line=4.5, event_id="1")
        self.assertEqual(motor.place(tipp, 500), "fail")
        self.assertEqual(motor.last_error, ve.KEZI_VAR_MSG)
        self.assertEqual(motor.place_real(tipp, 500), "fail")
        with self.assertRaises(ve.VegasManualLoginNeeded):
            motor.visszalep()
        self.assertIsNone(motor._browser)

        # a „Vegas belépés” gomb várakozás közben: az ablak előre, a jelszó újra a vágólapra
        self.assertTrue(ve.gomb_belepes())
        self.assertTrue(ve.gomb_keres_volt())
        self.assertFalse(ve.gomb_keres_volt())
        motor.belepo_ablak_elore()
        self.assertEqual(self.vagolap, [("ra", "teszt-jelszo")] * 2)
        self.assertIn("már nyitva van", ve.uzenetek_ki()[0][0])

        # a jelszó nem marad a vágólapon a végtelenségig
        w["vagolap"] = time.monotonic() - 1
        self.assertTrue(self.kor())
        self.assertEqual(self.vagolap[-1], ("le", "teszt-jelszo"))
        self.assertIn("lekerült a vágólapról", ve.uzenetek_ki()[0][0])
        self.assertTrue(self.kor())
        self.assertEqual(len(self.vagolap), 3)             # egyszer vette le

        # a „felhasználó” belép a külön ablakban
        self.a_fulon(belepo, "doLogin()")
        self.assertFalse(self.kor())
        self.assertFalse(motor.kezi_belepes_alatt)
        self.assertNotIn(belepo, ve.tab_ids())             # a belépő-ablak bezárult
        self.assertIsNotNone(motor._browser)               # visszacsatlakozott
        self.assertEqual(ve._tid(motor._page), sajat)      # a saját fülére
        self.assertTrue(ve.is_logged_in(motor._page))
        self.assertTrue(motor.chrome_ugyanaz())
        self.assertTrue(ve.VEGAS_SESSION_JSON.exists())
        self.assertIn("belépés kész a külön ablakban", ve.uzenetek_ki()[0][0])
        self.assertEqual(len(self.vagolap), 3)             # a vágólapon már nem volt jelszó

        # ── a Vegas kiléptet; a felhasználó belépés nélkül bezárja az ablakot ────────
        motor._page.evaluate("localStorage.removeItem('authentication')")
        ve._MANUAL_NOTIFIED[0] = 0.0
        self.vagolap.clear()
        w = self.varakozas_indul(motor.visszalep)
        self.assertTrue(self.kor())
        belepo2 = w["login"]
        with ve._CdpRaw() as c:
            c.send("Target.closeTarget", {"targetId": belepo2})
        time.sleep(0.5)
        self.assertFalse(self.kor())
        self.assertFalse(motor.kezi_belepes_alatt)         # nem nyit rögtön újat
        self.assertEqual(self.vagolap, [("ra", "teszt-jelszo"), ("le", "teszt-jelszo")])
        self.assertIsNotNone(motor._browser)               # él, csak nincs belépve
        self.assertEqual(ve._tid(motor._page), sajat)
        self.assertFalse(ve.is_logged_in(motor._page))
        self.assertFalse([t["url"] for t in self.celpontok() if "modal=login" in t["url"]])
        self.assertIn("bezárták belépés nélkül", ve.uzenetek_ki()[-1][0])

        # ── a felhasználó belép, és maga zárja be az ablakot, mielőtt a motor ránézne ─
        w = self.varakozas_indul(motor.visszalep)
        self.assertTrue(self.kor())
        self.a_fulon(w["login"], "doLogin()")
        with ve._CdpRaw() as c:
            c.send("Target.closeTarget", {"targetId": w["login"]})
        time.sleep(0.5)
        self.assertFalse(self.kor())
        self.assertTrue(ve.is_logged_in(motor._page))      # a belépés nem veszett el

        # ── leállítás várakozás közben: az ablak bezárul, a jelszó lekerül ───────────
        motor._page.evaluate("localStorage.removeItem('authentication')")
        self.vagolap.clear()
        w = self.varakozas_indul(motor.visszalep)
        self.assertTrue(self.kor())
        belepo3 = w["login"]
        motor.stop()
        self.assertIsNone(ve._AWAIT_HUMAN[0])
        self.assertIsNone(ve._MOTOR[0])
        self.assertFalse(ve.gomb_belepes())                # motor nélkül a külön script megy
        self.assertEqual(self.vagolap, [("ra", "teszt-jelszo"), ("le", "teszt-jelszo")])
        time.sleep(0.5)
        self.assertNotIn(belepo3, ve.tab_ids())
        self.assertFalse([m for m in self.naplo if "teszt-jelszo" in m])   # jelszó nincs a naplóban

    def test_a_restarted_chrome_is_noticed(self):
        motor = self.motor
        self.varakozas_indul(motor.start)
        self.assertTrue(self.kor())                        # levált, az ablak nyitva
        with ve._CdpRaw() as c:
            c.send("Browser.close")
        for _ in range(50):
            if not ve.cdp_alive():
                break
            time.sleep(0.2)
        self.assertFalse(self.kor())                       # nincs mire várni
        self.assertFalse(motor.kezi_belepes_alatt)
        self.assertIsNone(motor._browser)                  # a futtató mag újraindítja
        self.assertFalse(motor.chrome_ugyanaz())
        self.assertIn("leállt", ve.uzenetek_ki()[-1][0])


if __name__ == "__main__":
    unittest.main()
