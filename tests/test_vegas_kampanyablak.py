"""Vegas: a kampányablak (karácsonyi szerencsekerék) letakarja az odds-gombot (v5.3.2).

2026-12-16/17: két barát gépén mind a 23 Vegas-tipp elbukott („a szelvény nem jelent meg”).
Mindegyiknél egy bónuszokat felsoroló ablak állt a lapon: az odds-gombra szánt kattintás az
ablak hátterére ment. Az oldal szerkezete a vegas.hu kampánymoduljából van (okt/LSt, 2026-12-11).

Valódi (headless) Chromium, helyi HTML-lel: nincs hálózat, nincs fiók, nincs fogadás.
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import vegas_engine as ve                                  # noqa: E402
from test_vegas_ujraproba import PIAC, RESZLETEK, TIPP, VALOS  # noqa: E402

# a kampánymodul ablaka: <dialog> > háttér + [role=dialog] > gmf-modal__wrapper; az X egy
# névtelen svg, a pörgetés egy div
KEREK = """<dialog style="display:block;border:0;padding:0;margin:0">
 <div style="opacity:1">
  <div class="_0ATl1" style="position:fixed;inset:0;background:rgba(0,0,0,.7);z-index:900"></div>
  <div class="h32rslS" style="position:fixed;inset:0;z-index:901">
   <div class="_2TFns" role="dialog"><div class="gmf-modal__wrapper egtd-g-scrollbars">
     <svg class="icon" width="40" height="40" onclick="console.log('NYOM:X')"></svg>
     <div>25% befizetési kaszinóbónusz</div><div>100% befizetési sportbónusz</div>
     <div>BOLDOG KARÁCSONYT!</div><div>25 Free Spin</div>
     <div style="position:fixed;inset:200px 300px;background:red" onclick="console.log('NYOM:PORGETES')">PÖRGETÉS</div>
   </div></div></div></div></dialog>"""
# ugyanilyen ablak a kampánymodul osztályai nélkül, külön háttérrel
MASIK = """<div id="hatter" style="position:fixed;inset:0;background:#0008;z-index:900"></div>
 <div role="dialog" style="position:fixed;inset:100px;background:#333;z-index:901">
 1 500 Ft ingyenes fogadás<br>50% befizetési sportbónusz</div>"""
# a régi típusú reklámablak, felismerhető bezáró gombbal
KOZPONT = """<div data-popup-center-dialog aria-label="Reklám" role="dialog"
 style="position:fixed;inset:0;background:#333;z-index:901">LEGYEN TIÉD A BÓNUSZ!
 <button data-popup-center-close-button onclick="console.log('NYOM:X');%s">X</button></div>"""
# ezekhez nem szabad nyúlni
FELELOS = """<div role="dialog" class="reality" style="position:fixed;inset:100px;background:#333;z-index:901">
 Emlékeztető: felelős játék. Bónuszod feltételei: lásd a szabályzatot.</div>"""

OLDAL = """<html><head><style>.no-scroll{overflow-y:hidden}</style></head><body class="no-scroll modal-open">
<div data-qid='navigation-user'>fiók</div>
<button class='OddBoxButton' data-fbp-odd='777'
 style='position:absolute;left:600px;top:330px;width:120px;height:50px'>1.9</button>
<div id='szelveny' class='BetSlipContainer' style='position:absolute;right:0;top:100px;width:250px'></div>
<script>
 const nyom = x => console.log('NYOM:' + x);
 const sz = document.getElementById('szelveny');
 let rajta = false;
 const rajzol = () => { sz.innerHTML = rajta
   ? "<input class='StakeInput'><button class='PlaceBetButton'>Fogadok</button>" : 'Válassz egy kimenetelt!'; };
 document.querySelector('.OddBoxButton').onclick = () => { nyom('odds'); rajta = !rajta; rajzol(); };
 sz.onclick = e => { if (e.target.className === 'PlaceBetButton') {
   nyom('FOGADAS ' + sz.querySelector('input').value); sz.innerHTML = 'ID 5740829371 NYITOTT'; } };
 rajzol();
</script>ABLAK</body></html>"""


class KampanyablakTest(unittest.TestCase):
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
        self.ablak, self.nyomok = "", []
        self.ctx = self.bongeszo.new_context(viewport={"width": 1298, "height": 651})
        self.addCleanup(self.ctx.close)
        self.ctx.route("**/*", lambda r: r.fulfill(
            content_type="text/html; charset=utf-8", body=OLDAL.replace("ABLAK", self.ablak)))
        self.ctx.on("console", lambda m: self.nyomok.append(m.text[5:])
                    if m.text.startswith("NYOM:") else None)
        for nev, ertek in {
            "lookup": lambda eid: dict(PIAC), "_event_details": lambda eid: RESZLETEK,
            "screenshot": lambda *a: None, "_cookie_consent": lambda *a, **k: None,
            "_MARK_ODD_JS": "id => document.querySelector(`[data-fbp-odd='${id}']`) "
                            "? {name: '4,5 felett', price: 1.9} : null",
        }.items():
            p = mock.patch.object(ve, nev, ertek)
            p.start()
            self.addCleanup(p.stop)

    def rak(self, ablak, valos=False):
        self.ablak, self.out = ablak, {}
        self.nyomok.clear()
        fn, tipp = (ve.place_real_tip, VALOS) if valos else (ve.place_tip, TIPP)
        self.lap = self.ctx.new_page()
        return fn(self.lap, tipp, "u", "p", 500, False, self.out, None)

    def test_a_kerek_nem_nyeli_el_a_kattintast_es_hozza_sem_nyulunk(self):
        for valos in (False, True):
            with self.subTest(valos=valos):
                self.assertEqual(self.rak(KEREK, valos), "ok", self.out)
                self.assertEqual(self.nyomok, ["odds", "FOGADAS 500"])   # se X, se pörgetés
                self.assertEqual(self.out["bet_ref"], "5740829371")

    def test_mas_szerkezetu_ablak_es_a_kulon_hatter_is_eltunik(self):
        self.assertEqual(self.rak(MASIK), "ok", self.out)
        self.assertEqual(self.nyomok, ["odds", "FOGADAS 500"])

    def test_a_kattintas_kozben_felugro_kerekre_nem_kattint_ra(self):
        # a _close_popups és a kattintás közt (egérmozgás) jelenik meg
        eredeti, elso = ve.human_click, [True]

        def lassu(page, loc):
            if elso:
                elso.clear()
                page.evaluate("h => document.body.insertAdjacentHTML('beforeend', h)", KEREK)
            eredeti(page, loc)

        with mock.patch.object(ve, "human_click", lassu):
            self.assertEqual(self.rak(""), "ok", self.out)
        self.assertEqual(self.nyomok, ["odds", "FOGADAS 500"])

    def test_ha_az_ablak_megis_elnyelte_a_kattintast_ujra_megnyomja(self):
        eredeti, elso = ve.human_click, [True]

        def elnyelt(page, loc):
            if elso:                       # a kattintás az ablakba ment, a figyelő csak utána rejt
                elso.clear()
                page.evaluate("h => document.body.insertAdjacentHTML('beforeend', h)", KEREK)
                return
            eredeti(page, loc)

        with mock.patch.object(ve, "human_click", elnyelt):
            self.assertEqual(self.rak(""), "ok", self.out)
        self.assertEqual(self.nyomok, ["odds", "FOGADAS 500"])

    def test_a_szelveny_utan_felugro_ablak_sem_akasztja_meg_a_tetet(self):
        eredeti = ve._odds_kattintas

        def utana(page, oid):
            ok = eredeti(page, oid)
            page.evaluate("h => document.body.insertAdjacentHTML('beforeend', h)", KEREK)
            return ok

        with mock.patch.object(ve, "_odds_kattintas", utana):
            self.assertEqual(self.rak(""), "ok", self.out)
        self.assertEqual(self.nyomok, ["odds", "FOGADAS 500"])

    def test_popup_center_ablakot_a_sajat_gombjaval_zarja(self):
        self.assertEqual(self.rak(KOZPONT % "this.closest('[data-popup-center-dialog]').remove()"),
                         "ok", self.out)
        self.assertEqual(self.nyomok, ["X", "odds", "FOGADAS 500"])

    def test_popup_center_ablakot_elrejti_ha_a_gombja_nem_mukodik(self):
        self.assertEqual(self.rak(KOZPONT % ""), "ok", self.out)
        self.assertEqual(self.nyomok[-2:], ["odds", "FOGADAS 500"])

    def test_ablak_nelkul_minden_a_regi(self):
        self.assertEqual(self.rak(""), "ok", self.out)
        self.assertEqual(self.nyomok, ["odds", "FOGADAS 500"])

    def test_a_felelosjatek_ablakot_nem_rejti_el_es_a_jelentes_megmondja_mi_takar(self):
        self.ablak = FELELOS
        lap = self.ctx.new_page()
        lap.goto("https://vegas.hu/sports")
        self.assertFalse(ve._kampanyablak_elrejt(lap))
        self.assertTrue(lap.locator(".reality").is_visible())
        self.assertIn("takarja: div[dialog].reality |", ve._szelveny_diagnozis(lap, 777))

    def test_a_jelentes_szabad_gombnal_semmit_mond(self):
        lap = self.ctx.new_page()
        lap.goto("https://vegas.hu/sports")
        self.assertIn("takarja: semmi |", ve._szelveny_diagnozis(lap, 777))

    def test_az_oldalt_magat_sosem_rejti_el(self):
        # ha egyszer az egész sportoldal egy „dialog” lenne, bónusz szóval a szövegében
        lap = self.ctx.new_page()
        lap.goto("https://vegas.hu/sports")
        lap.evaluate("() => { const d = document.createElement('div'); d.setAttribute('role', 'dialog');"
                     " d.append('Bónusz', ...document.body.childNodes); document.body.append(d); }")
        self.assertFalse(ve._kampanyablak_elrejt(lap))
        self.assertTrue(lap.locator(".OddBoxButton").is_visible())


if __name__ == "__main__":
    unittest.main()
