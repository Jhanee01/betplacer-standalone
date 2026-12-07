"""A dashboard BetPlacer két megrakási javítása a standalone-ban (v5.2.0) — hamis oldallal.

- TippmixPro (dashboard v3.2.12): a „Fogadok” gomb a tét beírása után néha még inaktív;
  a bot legfeljebb 10 mp-et vár rá, nem adja fel azonnal.
- Vegas (dashboard v3.2.14): keskeny ablakban a szelvény jelvénnyé csukódik, tét-mező
  nélkül; a bot kinyitja, a tét beírása és a szelvény ürítése előtt is.

Nincs böngésző, nincs hálózat: a Playwright-oldalt egy kis hamis objektum helyettesíti.
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import bet_engine                                          # noqa: E402
import vegas_engine as ve                                  # noqa: E402


class _Loc:
    """Hamis Playwright-lokátor: a darabszámot és az állapotot egy függvény adja."""

    def __init__(self, count_fn, enabled_fn=lambda: True):
        self._count, self._enabled = count_fn, enabled_fn

    @property
    def first(self):
        return self

    def count(self):
        return self._count()

    def is_enabled(self):
        return self._enabled()

    def inner_text(self, timeout=None):
        return "Fogadok 500 Ft"


class _VegasPage:
    """Vegas-oldal, ahol a szelvény összecsukva jelenik meg: a tét-mező és a törlés
    gombja csak a jelvényre kattintás után látszik."""

    def __init__(self, osszecsukva=True):
        self.nyitva = not osszecsukva
        self.varakozas_ms = 0

    def locator(self, sel):
        if sel.startswith(ve._STAKE_SEL) or sel.startswith(ve._CLEAR_SEL):
            return _Loc(lambda: 1 if self.nyitva else 0)
        if sel.startswith(ve._SLIP_BADGE_SEL):
            return _Loc(lambda: 0 if self.nyitva else 1)
        return _Loc(lambda: 0)

    def wait_for_timeout(self, ms):
        self.varakozas_ms += ms


def _kattint_vegas(page, loc):
    page.nyitva = True        # a jelvényre kattintás kinyitja a szelvényt


class VegasOsszecsukottSzelvenyTest(unittest.TestCase):

    def test_osszecsukott_szelvenyt_kinyitja_es_megtalalja_a_tet_mezot(self):
        page = _VegasPage(osszecsukva=True)
        with mock.patch.object(ve, "human_click", side_effect=_kattint_vegas) as katt:
            self.assertTrue(ve._wait_stake(page, timeout_ms=3000))
        katt.assert_called_once()

    def test_nyitott_szelvenynel_nem_kattint_semmire(self):
        page = _VegasPage(osszecsukva=False)
        with mock.patch.object(ve, "human_click") as katt:
            self.assertTrue(ve._wait_stake(page, timeout_ms=3000))
        katt.assert_not_called()

    def test_ha_nincs_szelveny_es_jelveny_sem_hamisat_ad(self):
        page = _VegasPage(osszecsukva=True)
        page.locator = lambda sel: _Loc(lambda: 0)
        with mock.patch.object(ve, "human_click") as katt, \
                mock.patch.object(ve.time, "monotonic", side_effect=[0, 0, 1, 99, 99]):
            self.assertFalse(ve._wait_stake(page, timeout_ms=2000))
        katt.assert_not_called()

    def test_urites_elott_kinyitja_az_osszecsukott_szelvenyt(self):
        page = _VegasPage(osszecsukva=True)
        kattintasok = []

        def katt(p, loc):
            kattintasok.append("jelveny" if not p.nyitva else "torles")
            p.nyitva = True

        with mock.patch.object(ve, "human_click", side_effect=katt):
            ve._clear_slip(page)
        self.assertEqual(kattintasok, ["jelveny", "torles"])


class _TmxPage:
    def __init__(self):
        self.varakozas_ms = 0

    def wait_for_timeout(self, ms):
        self.varakozas_ms += ms


class _TmxCtx:
    def __init__(self, gomb):
        self._gomb = gomb

    def locator(self, sel):
        return self._gomb if "PlaceBetButton" in sel else _Loc(lambda: 0)


class TippmixFogadokGombTest(unittest.TestCase):

    def _futtat(self, gomb):
        page = _TmxPage()
        with mock.patch.object(bet_engine, "ensure_real_tab"), \
                mock.patch.object(bet_engine, "screenshot"), \
                mock.patch.object(bet_engine, "human_click") as katt:
            eredmeny = bet_engine.confirm_bet(page, _TmxCtx(gomb), dry_run=False)
        return eredmeny, katt, page

    def test_megvarja_amig_a_gomb_kattinthato_lesz(self):
        allapot = iter([False, False, False] + [True] * 10)
        gomb = _Loc(lambda: 1, enabled_fn=lambda: next(allapot))
        eredmeny, katt, page = self._futtat(gomb)
        self.assertTrue(eredmeny)
        katt.assert_called_once()
        self.assertEqual(page.varakozas_ms - 2500, 3 * 400)   # 3 várakozás, utána kattintás

    def test_ha_a_gomb_azonnal_kesz_nem_var(self):
        eredmeny, katt, page = self._futtat(_Loc(lambda: 1))
        self.assertTrue(eredmeny)
        self.assertEqual(page.varakozas_ms, 2500)              # csak a kattintás utáni várakozás

    def test_ha_a_gomb_nem_jelenik_meg_legfeljebb_10_mp_utan_felad(self):
        eredmeny, katt, page = self._futtat(_Loc(lambda: 0))
        self.assertFalse(eredmeny)
        katt.assert_not_called()
        self.assertEqual(page.varakozas_ms, bet_engine.FOGAD_WAIT_MS)


if __name__ == "__main__":
    unittest.main()
