"""Vegas: a program oldal-scriptjei (v5.4.0) — munkamenet-nyugtázó, hangnémító, kampányrejtő.

A Vegas hozzáférési tokenje 60 percig él; a lejárat előtt 30 mp-cel visszaszámláló ablak
jön („Erősítse meg a munkamenetet.”). A képernyőn kívüli ablakban senki nem nyomta meg, így
a Vegas óránként kiléptetett, és minden visszalépéshez Cloudflare-pipa kellett. Az ablak
szerkezete a 2026-12-21-i élő oldalról van: a gomb <div role="button">, nem <button>.

Valódi (headless) Chromium, a https://vegas.hu/ oldalakat a teszt adja: nincs hálózat.
"""
import io
import struct
import sys
import unittest
import wave
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import vegas_engine as ve                                  # noqa: E402

NYUGTAZANDO = """<div class="modal fade show d-block modal-overlay" role="dialog"><div class="modal-backdrop">
  <div class="modal-dialog" role="document"><div class="modal-content landscape modal-terms">
  <div class="modal-body modal-body--lg d-flex-col-ac text-center">
    <p class="modal-body__title accent">Erősítse meg a munkamenetet.<br>
      <span class="modal-terms__title-accent">{n}</span></p>
    <div class="egtd-p-btn egtd-p-btn--lg egtd-p-btn--primary mt-3" role="button"
      onclick="window.kattintas=(window.kattintas||0)+1;
      this.closest('.modal-overlay').remove()">Folytatás</div>
  </div></div></div></div></div>"""
# ezekhez nem szabad nyúlni
LEJART = """<div class="modal-terms" role="dialog"><div class="modal-body">
    <p class="modal-body__title accent">A munkamenet lejárt<br></p>
    <button onclick="window.kattintas=(window.kattintas||0)+1">OK</button></div></div>"""
INAKTIV = """<div class="modal-terms" role="dialog"><div class="modal-body text-center">
    <h3>Maximális inaktivitás</h3>
    <p class="mb-3 modal-terms__title accent">Ki leszel léptetve<br>
      <span class="modal-terms__title-accent">15:30:00 óra</span> inaktivitás miatt</p>
    <div><button onclick="window.kattintas=(window.kattintas||0)+1">Bejelentkezve maradok</button>
    <button onclick="window.kattintas=(window.kattintas||0)+1">Kilépés</button></div></div></div>"""
FELTETEL = """<div class="modal-terms" role="dialog"><div class="modal-body">
    <p class="modal-body__title accent">Új általános szerződési feltételek<br>
      <span class="modal-terms__title-accent">2026</span></p>
    <button onclick="window.kattintas=(window.kattintas||0)+1">Elfogadom</button></div></div>"""
KET_GOMB = """<div class="modal-terms" role="dialog"><div class="modal-body">
    <p class="modal-body__title accent">Biztosan folytatja?<br>
      <span class="modal-terms__title-accent">30</span></p>
    <div role="button" onclick="window.kattintas=(window.kattintas||0)+1">Igen</div>
    <div role="button" onclick="window.kattintas=(window.kattintas||0)+1">Nem</div></div></div>"""
# a karácsonyi szerencsekerék ablaka (kampánymodul) zenével
KEREK = """<dialog open style="display:block"><div role="dialog" id="kerek"
 style="position:fixed;inset:0;z-index:901"><div class="gmf-modal__wrapper">PÖRGETÉS</div></div></dialog>"""


def oldal(torzs=""):
    return ("<html><body><div data-qid='navigation-user'>fiók</div>" + torzs +
            "<iframe id='cf' src='https://challenges.cloudflare.com/turnstile'></iframe>"
            "<script>localStorage.setItem('authentication', JSON.stringify("
            "{expirationDate: Date.now() + 3600000}));"
            " window.kesobb = () => { const a = document.createElement('audio'); a.id = 'a2';"
            "   a.src = '/zene.wav'; a.loop = true; document.body.appendChild(a); return a.play(); };"
            " window.domonkivul = () => { window.a3 = new Audio('/zene.wav'); a3.loop = true;"
            "   return a3.play(); };</script></body></html>")


def _wav() -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"".join(struct.pack("<h", 3000 if i % 40 < 20 else -3000)
                               for i in range(16000)))
    return buf.getvalue()


WAV = _wav()
ZENE = "<audio id='a1' src='/zene.wav' autoplay loop></audio>"
OLDALAK = {"/ures": oldal(), "/azonnal": oldal(NYUGTAZANDO.format(n="30")),
           "/lejart": oldal(LEJART), "/inaktiv": oldal(INAKTIV), "/feltetel": oldal(FELTETEL),
           "/ketgomb": oldal(KET_GOMB), "/zene": oldal(ZENE), "/kerek": oldal(KEREK + ZENE)}
HANG = ("() => ({a1: [a1.muted, a1.paused], a2: window.a2 ? [a2.muted, a2.paused] : null,"
        " a3: window.a3 ? [a3.muted, a3.paused] : null})")


def kiszolgal(route, req):
    if req.url.endswith(".wav"):
        return route.fulfill(status=200, content_type="audio/wav", body=WAV)
    if "cloudflare" in req.url:
        return route.fulfill(status=200, content_type="text/html",
                             body="<html><body>Igazolja, hogy Ön ember.</body></html>")
    ut = req.url.replace("https://vegas.hu", "")
    route.fulfill(status=200, content_type="text/html; charset=utf-8",
                  body=OLDALAK.get(ut, oldal()))


class OldalScriptTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls.pw = sync_playwright().start()
        cls.bongeszo = cls.pw.chromium.launch(
            headless=True, args=["--autoplay-policy=no-user-gesture-required"])

    @classmethod
    def tearDownClass(cls):
        cls.bongeszo.close()
        cls.pw.stop()

    def uj(self, scriptekkel=True):
        ctx = self.bongeszo.new_context()
        self.addCleanup(ctx.close)
        ctx.route("**/*", kiszolgal)
        if scriptekkel:
            ve.oldal_scriptek(ctx)
        return ctx, ctx.new_page()

    @staticmethod
    def kattintasok(page):
        return page.evaluate("window.kattintas || 0")

    # ── munkamenet-nyugtázó ──────────────────────────────────────────────────────────

    def test_the_session_check_is_acknowledged_once(self):
        _, page = self.uj()
        page.goto("https://vegas.hu/ures")
        # az ablak később ugrik fel, a számláló közben ketyeg (minden tick DOM-változás)
        page.evaluate("""(h) => setTimeout(() => {
            document.body.insertAdjacentHTML('beforeend', h);
            let n = 30; const t = document.querySelector('.modal-terms__title-accent');
            const iv = setInterval(() => { if (!t.isConnected) return clearInterval(iv);
                                           t.textContent = String(--n).padStart(2, '0'); }, 100);
          }, 400)""", NYUGTAZANDO.format(n="30"))
        page.wait_for_timeout(1500)
        self.assertEqual(self.kattintasok(page), 1)
        self.assertEqual(page.locator(".modal-terms").count(), 0)

        sorok = []
        with mock.patch.object(ve, "log", sorok.append):
            ve.munkamenet_nyugtak(page)
            ve.munkamenet_nyugtak(page)                    # másodszorra nincs ismétlés
        self.assertEqual(len(sorok), 1)
        self.assertIn("munkamenet-ellenőrzés nyugtázva", sorok[0])
        self.assertIn("Folytatás", sorok[0])

    def test_a_check_already_open_at_page_load_is_acknowledged(self):
        _, page = self.uj()
        page.goto("https://vegas.hu/azonnal")
        page.wait_for_timeout(500)
        self.assertEqual(self.kattintasok(page), 1)
        page.goto("https://vegas.hu/ures")                 # a nyugta túléli a navigációt
        sorok = []
        with mock.patch.object(ve, "log", sorok.append):
            ve.munkamenet_nyugtak(page)
        self.assertEqual(len(sorok), 1)

    def test_other_dialogs_are_left_alone(self):
        _, page = self.uj()
        for ut in ("/lejart", "/inaktiv", "/feltetel", "/ketgomb"):
            with self.subTest(ut):
                page.goto("https://vegas.hu" + ut)
                page.wait_for_timeout(600)
                self.assertEqual(self.kattintasok(page), 0)

    def test_an_already_loaded_page_gets_the_scripts_too(self):
        ctx, page = self.uj(scriptekkel=False)
        page.goto("https://vegas.hu/zene")
        page.wait_for_timeout(1200)
        self.assertEqual(page.evaluate(HANG)["a1"], [False, False])   # ellenpróba: szól
        ve.oldal_scriptek(ctx, page)
        ve.oldal_scriptek(ctx, page)                       # kétszer sem duplázódik
        self.assertTrue(page.evaluate(HANG)["a1"][0])
        page.evaluate("(h) => document.body.insertAdjacentHTML('beforeend', h)",
                      NYUGTAZANDO.format(n="12"))
        page.wait_for_timeout(300)
        self.assertEqual(self.kattintasok(page), 1)

    # ── hangnémító ────────────────────────────────────────────────────────────────────

    def test_every_sound_is_muted(self):
        _, page = self.uj()
        page.goto("https://vegas.hu/zene")
        page.wait_for_timeout(1200)
        self.assertTrue(page.evaluate(HANG)["a1"][0], "a magától induló hang")
        page.evaluate("() => Promise.all([kesobb(), domonkivul()]).then(() => 1)")
        page.wait_for_timeout(300)
        hang = page.evaluate(HANG)
        self.assertTrue(hang["a2"][0], "a később hozzáadott hang")
        self.assertTrue(hang["a3"][0], "a DOM-on kívüli (new Audio) hang")
        page.reload()
        page.wait_for_timeout(1200)
        self.assertTrue(page.evaluate(HANG)["a1"][0], "újratöltés után")

    def test_without_the_script_the_sound_really_plays(self):
        _, page = self.uj(scriptekkel=False)               # különben a fenti semmit nem bizonyít
        page.goto("https://vegas.hu/zene")
        page.wait_for_timeout(1200)
        page.evaluate("() => Promise.all([kesobb(), domonkivul()]).then(() => 1)")
        self.assertTrue(all(v == [False, False] for v in page.evaluate(HANG).values()))

    # ── kampányrejtő betöltéskor + a Cloudflare kerete ───────────────────────────────

    def test_the_campaign_window_is_hidden_at_every_page_load(self):
        _, page = self.uj()
        for _ in range(2):                                 # újratöltés után is
            page.goto("https://vegas.hu/kerek")
            page.wait_for_timeout(600)
            self.assertFalse(page.locator("#kerek").is_visible())
            self.assertTrue(page.evaluate(HANG)["a1"][0], "az elrejtett kerék zenéje néma")

    def test_nothing_runs_inside_the_cloudflare_frame(self):
        _, page = self.uj()
        page.goto("https://vegas.hu/azonnal")
        page.wait_for_timeout(600)
        jelek = "() => [window.__bpSessionCheckOn, window.__bpNemitva, window.__bpElrejtve]"
        fo = page.evaluate(jelek)
        self.assertTrue(fo[0] and fo[1] and fo[2] is not None, fo)   # a főoldalon futnak
        cf = next(f for f in page.frames if "cloudflare" in f.url)
        self.assertEqual(cf.evaluate(jelek), [None, None, None])

    def test_nothing_runs_on_other_sites(self):
        _, page = self.uj()
        page.goto("https://pelda.hu/azonnal")
        page.wait_for_timeout(500)
        self.assertEqual(self.kattintasok(page), 0)
        self.assertIsNone(page.evaluate("window.__bpSessionCheckOn || null"))


if __name__ == "__main__":
    unittest.main()
