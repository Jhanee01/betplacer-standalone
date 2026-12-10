"""TippmixPro: a sikertelen fogadás OKA eljut a hibajelentésig, és a popup nem nyeli el
a kattintást (v5.2.3) — hamis oldallal.

2026-12-09, Gabesz75: a meccslistán egy „BEZÁROM” popup állt, az odds-kattintás arra
ment, a szelvényen a délutáni fogadás nyugtája maradt, és a szelvény-őr este 9-ig
minden TippmixPro tippet eldobott. A GlitchTipbe ebből csak „ismeretlen ok” jutott,
mert a TippmixPro-ág nem adott okot.

Nincs böngésző, nincs hálózat: a Playwright-hívásokat hamis objektumok helyettesítik.
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import bet_engine                                          # noqa: E402
from tip_parser import parse_tip                           # noqa: E402

UZENET = """*League:* Esoccer Battle 8 min
*Strategy:* Team Running Latest
*Time:* 21:08
*Match:* Argentina (kanufriev) vs Colombia (Shinobu)
*Event ID:* 322237967106460416

*Pick:*
• OVER 5.5 @ 1.79"""

# a 12-09-i naplóból: a régi nyugta szövege a szelvényen
REGI_NYUGTA = ("Több, mint 5,5 1,87 Stuttgart (dor1an) - Borussia Dortmund (v1nn) "
               "Gólszám 5,5 - Rendes játékidő")


class _Gomb:
    def __init__(self, oldal, lathato):
        self.oldal, self.lathato = oldal, lathato

    @property
    def first(self):
        return self

    def count(self):
        return 1 if self.lathato() else 0

    def is_visible(self):
        return self.lathato()

    def click(self, timeout=None):
        self.oldal.popup = False


class _Oldal:
    """Lap, amin (kezdetben) egy „Bezárom” popup áll."""

    def __init__(self, popup=True):
        self.popup = popup

    def locator(self, sel):
        if "Bezárom" in sel:
            return _Gomb(self, lambda: self.popup)
        return _Gomb(self, lambda: False)

    def wait_for_timeout(self, ms):
        pass


def _hamis_lepesek(oldal, szelveny_fn):
    """A place_tip böngészős lépései hamisítva; a szelvény-őr a VALÓDI kódot futtatja.
    A hamis oldal a sport-iframe szerepét is játssza."""
    return [
        mock.patch.object(bet_engine, "navigate_to_sports", lambda *a: None),
        mock.patch.object(bet_engine, "find_sports_frame", lambda p: oldal),
        mock.patch.object(bet_engine, "load_all_events", lambda f: None),
        mock.patch.object(bet_engine, "clear_betslip", lambda p, f: True),
        mock.patch.object(bet_engine, "click_odds_by_teams", lambda p, f, t: True),
        mock.patch.object(bet_engine, "screenshot", lambda p, n: None),
        mock.patch.object(bet_engine, "wait_for_betslip", lambda p, frame, timeout_s: oldal),
        mock.patch.object(bet_engine, "_slip_item_count", lambda c: 1),
        mock.patch.object(bet_engine, "_slip_text", lambda c: szelveny_fn()),
        mock.patch.object(bet_engine.time, "sleep", lambda s: None),
        mock.patch.object(bet_engine, "log", lambda *a, **k: None),
    ]


class _Iframe(_Oldal):
    """A sport-iframe: a meccslista megvárása azonnal sikerül."""

    def wait_for_selector(self, sel, timeout=None):
        return None


class TmxHibaOkTest(unittest.TestCase):
    def setUp(self):
        self.tip = parse_tip(UZENET)
        self.oldal = _Iframe(popup=False)

    def _futtat(self, szelveny_fn, *extra):
        out: dict = {}
        patches = _hamis_lepesek(self.oldal, szelveny_fn) + list(extra)
        for p in patches:
            p.start()
        try:
            eredmeny = bet_engine.place_tip(self.oldal, self.tip, "u", "p",
                                            500, dry_run=True, out=out)
        finally:
            for p in patches:
                p.stop()
        return eredmeny, out

    def test_szelveny_or_oka_es_reszlete(self):
        # a szelvény-őr 8 mp-es türelmi ideje azonnal lejár
        ora = mock.patch.object(bet_engine.time, "time",
                                side_effect=iter(range(0, 10_000, 100)))
        eredmeny, out = self._futtat(lambda: REGI_NYUGTA, ora)
        self.assertEqual(eredmeny, "fail")
        # rövid, állandó ok: a GlitchTip ez szerint csoportosít (nincs benne meccsnév)
        self.assertEqual(out["error"],
                         "3 kísérlet után sem: szelvény-őr: más meccs a szelvényen")
        # a részletben ott a hiányzó meccs és a szelvény szövege
        self.assertIn("Argentina (kanufriev)", out["detail"])
        self.assertIn("stuttgart (dor1an)", out["detail"])

    def test_jo_szelveny_megy(self):
        eredmeny, out = self._futtat(
            lambda: "Több, mint 5,5 1,79 Argentina (kanufriev) - Colombia (Shinobu)",
            mock.patch.object(bet_engine, "ensure_real_tab", lambda c: None),
            mock.patch.object(bet_engine, "fill_stake", lambda p, c, s: None),
            mock.patch.object(bet_engine, "confirm_bet", lambda p, c, dry_run: True))
        self.assertEqual(eredmeny, "ok")
        self.assertNotIn("error", out)

    def test_ujratoltott_iframe_utan_uj_proba(self):
        # 2026-12-10 18:24, Gabesz75: a lista feldolgozása közben a sport-iframe
        # újratöltődött → „Locator.count: Frame was detached”. Ez eddig kiszaladt a
        # ciklusból (BET_FAIL az első próbánál); most új próba jön, és az megy.
        hivasok = []

        def kattintas(p, f, t):
            hivasok.append(1)
            if len(hivasok) == 1:
                raise Exception("Locator.count: Frame was detached")
            return True

        eredmeny, out = self._futtat(
            lambda: "Több, mint 5,5 1,79 Argentina (kanufriev) - Colombia (Shinobu)",
            mock.patch.object(bet_engine, "click_odds_by_teams", kattintas),
            mock.patch.object(bet_engine, "ensure_real_tab", lambda c: None),
            mock.patch.object(bet_engine, "fill_stake", lambda p, c, s: None),
            mock.patch.object(bet_engine, "confirm_bet", lambda p, c, dry_run: True))
        self.assertEqual(eredmeny, "ok")
        self.assertEqual(len(hivasok), 2)

    def test_tartosan_leszakadt_iframe_oka(self):
        def kattintas(p, f, t):
            raise Exception("Locator.count: Frame was detached")

        eredmeny, out = self._futtat(lambda: "", mock.patch.object(
            bet_engine, "click_odds_by_teams", kattintas))
        self.assertEqual(eredmeny, "fail")
        self.assertEqual(out["error"],
                         "3 kísérlet után sem: a sport-iframe menet közben újratöltődött")
        self.assertIn("Frame was detached", out["detail"])

    def test_mas_kivetel_tovabbra_is_kiszalad(self):
        def kattintas(p, f, t):
            raise ValueError("valami más")

        with self.assertRaises(ValueError):
            self._futtat(lambda: "", mock.patch.object(
                bet_engine, "click_odds_by_teams", kattintas))

    def test_popup_bezarasa_a_lapon(self):
        oldal = _Oldal(popup=True)
        self.assertTrue(bet_engine._dismiss_popup(oldal))
        self.assertFalse(oldal.popup)
        self.assertFalse(bet_engine._dismiss_popup(oldal))   # nincs mit bezárni

    def test_popup_a_sport_iframeben(self):
        lap, iframe = _Oldal(popup=False), _Oldal(popup=True)
        self.assertTrue(bet_engine._dismiss_popup(lap, iframe))
        self.assertFalse(iframe.popup)

    def test_motor_atadja_az_okot(self):
        motor = bet_engine.BetEngine("u", "p", 500, dry_run=True)
        motor._page = self.oldal

        def hamis_place_tip(page, tip, u, p, stake, dry, out):
            out["error"], out["detail"] = "szelvény-őr: más meccs a szelvényen", "részlet"
            return "fail"

        with mock.patch.object(bet_engine, "place_tip", hamis_place_tip), \
             mock.patch.object(bet_engine, "_park", lambda p: None):
            self.assertEqual(motor.place(self.tip), "fail")
        self.assertEqual(motor.last_error, "szelvény-őr: más meccs a szelvényen")
        self.assertEqual(motor.last_error_detail, "részlet")


if __name__ == "__main__":
    unittest.main()
