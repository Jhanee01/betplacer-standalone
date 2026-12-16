"""Vegas lezárt fogadásainak lekérése (v5.2.0) — hamis oldallal, hálózat nélkül.

2026-12-01 óta a saját fetch()-csel újraküldött kérés mindig üres listát kapott, ezért
a számla-szinkron minden Vegas-tippet „nincs a számlán” eltérésnek jelzett. Most az
oldal saját kérése megy ki, csak a törzse íródik át. A teszt azt nézi, hogy
- a kimenő kérés törzse a lezárt státuszokat, az időablakot és a lapszámot kéri,
- a lapozás a válasz `isLastPage` jelzéséig megy,
- ha az átírás nem történt meg, hiba lesz (az eredeti válasz a nyitott fogadásoké).

2026-12-11: az üres listát valójában a túl nagy lapméret (50) és a 17 elemű státuszlista
okozta — az API ilyenkor HTTP 200-at és üres listát ad. A hamis „szerver” itt ugyanígy
viselkedik, így a teszt elbukik, ha a kérés megint nagyobb lapot kér az oldal sajátjánál.
"""
import json
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import account_sync                                        # noqa: E402

EREDETI_TORZS = json.dumps({"culture": "hu-HU", "statuses": [0], "pageNumber": 1,
                            "pageSize": 10})
LEZART_FUL = {1, 8, 21, 2, 4, 18}                          # az oldal „Lezárt” füle
URL = "https://sb2betgateway-altenar2.biahosted.com/api/widget/widgetExpandedBetHistory"


class _Route:
    def __init__(self, page):
        self._page = page
        self.request = SimpleNamespace(method="POST", post_data=EREDETI_TORZS)

    def continue_(self, post_data=None):
        self._page.kuldott.append(json.loads(post_data or EREDETI_TORZS))


class _Page:
    """A goto() alatt az oldal elküldi a saját előzmény-kérését; a „szerver” a ténylegesen
    kiküldött törzs lapszáma szerint válaszol (lapszám → fogadások száma)."""

    def __init__(self, lapok, atiras=True):
        self.lapok, self.atiras = lapok, atiras
        self.kuldott, self._handler, self._valasz = [], None, None

    def route(self, match, handler):
        assert match(URL)
        self._handler = handler if self.atiras else None

    def unroute(self, match, handler):
        self._handler = None

    @contextmanager
    def expect_response(self, pred, timeout=None):
        holder = SimpleNamespace(value=None)
        yield holder
        holder.value = self._valasz

    def goto(self, url, **kw):
        assert url == account_sync._VEGAS_MYBETS_URL
        if self._handler:
            self._handler(_Route(self))
        else:
            self.kuldott.append(json.loads(EREDETI_TORZS))
        k = self.kuldott[-1]
        lap = k.get("pageNumber", 1)
        db = self.lapok.get(lap, 0)
        if self._handler and (k["pageSize"] > 10 or not set(k["statuses"]) <= LEZART_FUL):
            db = 0                                # a valódi API: 200 + üres lista
        bets = [{"id": f"{lap}-{i}"} for i in range(db)]
        szoveg = json.dumps({"bets": bets, "isLastPage": lap >= max(self.lapok)})
        self._valasz = SimpleNamespace(status=200, text=lambda: szoveg)


class VegasSzamlaTest(unittest.TestCase):

    def setUp(self):
        self._row = account_sync._vegas_row
        account_sync._vegas_row = lambda b: b["id"]

    def tearDown(self):
        account_sync._vegas_row = self._row

    def test_a_kimeno_keres_a_lezart_fogadasokat_keri_lapozva(self):
        page = _Page({1: 10, 2: 10, 3: 7})
        sorok = account_sync._fetch_vegas(None, page, "2026-12-05")
        self.assertEqual(len(sorok), 27)
        self.assertEqual([k["pageNumber"] for k in page.kuldott], [1, 2, 3])
        for k in page.kuldott:
            self.assertEqual(k["statuses"], account_sync._VEGAS_SETTLED)
            self.assertEqual(k["pageSize"], 10)              # az oldal saját lapmérete
            self.assertEqual(k["culture"], "hu-HU")          # az oldal saját mezői megmaradnak
            self.assertTrue(k["dateFrom"].startswith("2026-12-04T22:00:00"))

    def test_ha_az_atiras_nem_tortent_meg_hibat_ad(self):
        page = _Page({1: 3}, atiras=False)
        with self.assertRaises(RuntimeError):
            account_sync._fetch_vegas(None, page, "2026-12-05")

    def test_nem_200_valasz_hiba(self):
        page = _Page({1: 3})
        eredeti_goto = page.goto

        def goto(url, **kw):
            eredeti_goto(url, **kw)
            page._valasz = SimpleNamespace(status=403, text=lambda: "")
        page.goto = goto
        with self.assertRaises(RuntimeError):
            account_sync._fetch_vegas(None, page, "2026-12-05")


if __name__ == "__main__":
    unittest.main()
