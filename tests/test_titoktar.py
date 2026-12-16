"""Titoktár — a belépési adatok és munkamenetek titkosítása a lemezen.

Valódi Windows DPAPI-val fut, de csak ideiglenes mappában, kitalált adatokkal.
A fő kérdés: a titkok a mappa EGYETLEN fájljában se maradjanak olvashatóan, és a
program (Telegram, hibajelentés-szűrő) a titkosítás után is ugyanazt lássa.
"""
import asyncio
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import hibakoveto as hk                                    # noqa: E402
import titoktar as tt                                      # noqa: E402
from remote import server as rs                            # noqa: E402

TITKOK = {
    "TIPPMIXPRO_USER": "kovacs.peti",
    "TIPPMIXPRO_PASS": "Arvizturo-'\"#$ {x} tukor ő",
    "TELEGRAM_PHONE": "+36301234567",
    "NOTIFY_BOT_TOKEN": "teszt-bot-token-nem-valodi",
    "RIM_REMOTE_TOKEN": "teszt-remote-token-nem-valodi",
}


@unittest.skipUnless(os.name == "nt", "DPAPI csak Windowson")
class Alap(unittest.TestCase):

    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.addCleanup(self._d.cleanup)
        self.d = Path(self._d.name)
        for cel, nev, ertek in (
                (tt, "APP_DIR", self.d), (tt, "ENV_PATH", self.d / ".env"),
                (tt, "TG_NYILT", self.d / "telegram_session.session"),
                (tt, "TG_TITKOS", self.d / "telegram_session.dat"), (tt, "uzenetek", []),
                (hk, "ENV_PATH", self.d / ".env"), (hk, "_env_cache", (None, {}))):
            p = mock.patch.object(cel, nev, ertek)
            p.start()
            self.addCleanup(p.stop)

    def env_ir(self, extra=""):
        (self.d / ".env").write_text(
            "".join(f"{k}={tt.env_idez(v)}\n" for k, v in TITKOK.items())
            + "BET_STAKE=500\nTELEGRAM_API_ID=1234567\n" + extra, encoding="utf-8")

    def minden_bajt(self) -> bytes:
        return b"".join(f.read_bytes() for f in self.d.rglob("*") if f.is_file())


class EnvTest(Alap):

    def test_titkok_titkositva_a_tobbi_ertek_valtozatlan(self):
        self.env_ir()
        eredeti = tt.env_olvas()[0]
        tt.vedelem_inditaskor()
        szoveg = (self.d / ".env").read_text(encoding="utf-8")
        for k, v in TITKOK.items():
            self.assertNotIn(v, szoveg, k)
        self.assertIn("BET_STAKE=500", szoveg)
        self.assertIn("TELEGRAM_API_ID=1234567", szoveg)
        self.assertEqual(tt.env_olvas(), (eredeti, []))
        self.assertEqual(eredeti["TIPPMIXPRO_PASS"], TITKOK["TIPPMIXPRO_PASS"])

    def test_masodik_inditas_mar_nem_nyul_hozza(self):
        self.env_ir()
        tt.vedelem_inditaskor()
        elso = (self.d / ".env").read_bytes()
        tt.uzenetek.clear()
        tt.vedelem_inditaskor()
        self.assertEqual((self.d / ".env").read_bytes(), elso)
        self.assertEqual(tt.uzenetek, [])

    def test_tobbszor_szereplo_kulcsbol_egy_marad_az_ervenyes(self):
        self.env_ir("RIM_REMOTE_TOKEN=regebbi-token\nRIM_REMOTE_TOKEN=ervenyes-token\n")
        tt.vedelem_inditaskor()
        self.assertEqual((self.d / ".env").read_text(encoding="utf-8").count("RIM_REMOTE_TOKEN="), 1)
        self.assertEqual(tt.env_olvas()[0]["RIM_REMOTE_TOKEN"], "ervenyes-token")

    def test_mas_gepen_nem_olvashato_de_nem_omlik_ossze(self):
        self.env_ir()
        tt.vedelem_inditaskor()
        with mock.patch.object(tt, "_CEL", b"masik-gep"):      # a DPAPI így elutasítja
            ertekek, olvashatatlan = tt.env_olvas()
        self.assertEqual(set(olvashatatlan), set(TITKOK))
        self.assertEqual(ertekek["BET_STAKE"], "500")

    def test_ha_a_titkositas_nem_megy_a_beallitas_megmarad(self):
        self.env_ir()
        elotte = (self.d / ".env").read_bytes()
        with mock.patch.object(tt, "_dpapi", side_effect=tt.TitokHiba("nincs")):
            tt.vedelem_inditaskor()
        self.assertEqual((self.d / ".env").read_bytes(), elotte)
        self.assertTrue(any("sikertelen" in u for u, _ in tt.uzenetek))

    def test_hibajelentes_titkositott_env_mellett_is_kitakar(self):
        self.env_ir()
        tt.vedelem_inditaskor()
        for k, v in TITKOK.items():
            self.assertNotIn(v, hk.rejt(f"hiba: {v} !"), k)

    def test_regi_naplobol_kikerul_a_token(self):
        self.env_ir()
        (self.d / "naplo").mkdir()
        f = self.d / "naplo" / "konzol_2026-12-07.txt"
        f.write_text(f"http://127.0.0.1:8765/?token={TITKOK['RIM_REMOTE_TOKEN']}\n", encoding="utf-8")
        tt.vedelem_inditaskor()
        self.assertEqual(f.read_text(encoding="utf-8"), f"http://127.0.0.1:8765/?token={hk.REJTVE}\n")


class TelegramTest(Alap):

    KULCS = bytes(range(256))

    def _regi(self):
        from telethon.crypto import AuthKey
        from telethon.sessions import SQLiteSession
        s = SQLiteSession(str(self.d / "telegram_session"))
        s.set_dc(2, "149.154.167.51", 443)
        s.auth_key = AuthKey(self.KULCS)
        s._execute("insert into entities values (?,?,?,?,?,?)", -1003, 77, "csat", None, "Tippek", 1)
        s._execute("insert into update_state values (?,?,?,?,?)", 0, 11, 22, 1700000000, 3)
        s.save()
        s.close()

    def test_regi_munkamenet_atkerul_es_a_nyilt_fajl_eltunik(self):
        import telegram_watcher as tw
        self._regi()
        self.assertIn(self.KULCS, self.minden_bajt())
        tt.vedelem_inditaskor()
        self.assertFalse(tt.TG_NYILT.exists())
        self.assertNotIn(self.KULCS, self.minden_bajt())
        s = tw._session()
        self.assertEqual((s.auth_key.key, s.dc_id, s.port), (self.KULCS, 2, 443))
        self.assertEqual(s.get_entity_rows_by_id(-1003), (-1003, 77))
        self.assertEqual([(i, st.pts) for i, st in s.get_update_states()], [(0, 11)])

    def test_valtozas_mentodik_es_ujranyitaskor_megvan(self):
        import telegram_watcher as tw
        self._regi()
        tt.vedelem_inditaskor()
        s = tw._session()
        s._execute("update update_state set pts = 99")
        s.close()
        self.assertEqual([st.pts for _, st in tw._session().get_update_states()], [99])
        self.assertNotIn(b"SQLite format", self.minden_bajt())

    def test_mas_gepen_hiba_es_a_fajl_sertetlen_a_varazslo_ujat_kezd(self):
        import telegram_watcher as tw
        self._regi()
        tt.vedelem_inditaskor()
        elotte = tt.TG_TITKOS.read_bytes()
        with mock.patch.object(tt, "_CEL", b"masik-gep"):
            with self.assertRaises(tt.TitokHiba):
                tw._session()
            self.assertEqual(tt.TG_TITKOS.read_bytes(), elotte)
            self.assertIsNone(tw._session(uj=True).auth_key)

    def test_a_figyelo_olvashatatlan_munkamenetnel_szol_es_kilep(self):
        import telegram_watcher as tw
        self._regi()
        tt.vedelem_inditaskor()
        sorok = []
        with mock.patch.object(tt, "_CEL", b"masik-gep"):
            asyncio.run(tw.start_watcher(1, "x", "+36", {}, None, log=lambda m, k: sorok.append(m)))
        self.assertTrue(any("nem olvasható" in s for s in sorok))

    def test_hibas_regi_fajlt_nem_torol(self):
        tt.TG_NYILT.write_bytes(b"ez nem adatbazis" * 100)
        tt.vedelem_inditaskor()
        self.assertTrue(tt.TG_NYILT.exists())
        self.assertFalse(tt.TG_TITKOS.exists())

    def test_telethon_belso_masolat_nem_ir_fajlt(self):
        import telegram_watcher as tw
        self._regi()
        tt.vedelem_inditaskor()
        elotte = tt.TG_TITKOS.read_bytes()
        masolat = tw._session().clone()
        masolat.set_dc(4, "1.2.3.4", 443)
        masolat.save()
        self.assertEqual(tt.TG_TITKOS.read_bytes(), elotte)


class VegasEsMappaTest(Alap):

    def test_vegas_munkamenet_titkositva_az_idobelyege_marad(self):
        f = self.d / "vegas_session.json"
        f.write_text('{"cookies": [{"value": "titkos-suti"}]}', encoding="utf-8")
        os.utime(f, (1700000000, 1700000000))
        tt.vedelem_inditaskor()
        self.assertNotIn(b"titkos-suti", self.minden_bajt())
        self.assertIn(b"titkos-suti", tt.fajl_olvas(f))
        self.assertEqual(f.stat().st_mtime, 1700000000)

    def test_sajat_mappak_csak_a_felhasznaloe(self):
        tt.vedelem_inditaskor()
        for nev in ("logs", "naplo", "vegas_chrome_profile"):
            jogok = tt._futtat("icacls", str(self.d / nev))
            self.assertNotIn("(I)", jogok)
            self.assertEqual(jogok.count("(F)"), 3, jogok)
            (self.d / nev / "proba.txt").write_text("ok", encoding="utf-8")
        self.assertFalse(tt.mappa_vedelem(self.d / "logs"))      # másodszor nincs dolga


class RemoteTest(unittest.TestCase):

    def test_csak_a_gep_es_a_tailscale(self):
        for cim in ("127.0.0.1", "::1", "100.64.0.1", "100.127.255.254",
                    "::ffff:100.101.102.103", "fd7a:115c:a1e0::1"):
            self.assertTrue(rs.engedett_cim(cim), cim)
        for cim in ("192.168.1.20", "10.0.0.5", "172.16.0.1", "100.63.255.255", "100.128.0.1",
                    "8.8.8.8", "::ffff:192.168.1.20", "fe80::1%12", "", "ismeretlen"):
            self.assertFalse(rs.engedett_cim(cim), cim)

    def _keres(self, app, cim, tipus="http", ut="/api/status", token="jo-token"):
        uzenetek = []
        scope = {"type": tipus, "method": "GET", "path": ut, "raw_path": ut.encode(),
                 "query_string": f"token={token}".encode(), "headers": [], "client": (cim, 5000),
                 "server": ("x", 8765), "scheme": "http" if tipus == "http" else "ws",
                 "http_version": "1.1", "root_path": "", "subprotocols": []}

        async def receive():
            return {"type": "http.request" if tipus == "http" else "websocket.connect", "body": b""}

        async def send(m):
            uzenetek.append(m)
        asyncio.run(app(scope, receive, send))
        return uzenetek[0]

    def test_http_es_websocket_elutasitva_a_helyi_halozatrol_jo_tokennel_is(self):
        app = rs.create_app(None, "jo-token")
        self.assertEqual(self._keres(app, "192.168.1.20")["status"], 403)
        self.assertEqual(self._keres(app, "192.168.1.20", "websocket", "/ws/logs")["type"],
                         "websocket.close")
        self.assertEqual(self._keres(app, "100.101.102.103")["status"], 200)
        self.assertEqual(self._keres(app, "127.0.0.1", token="rossz")["status"], 401)
        self.assertEqual(self._keres(app, "127.0.0.1", token="")["status"], 401)

    def test_lan_kapcsoloval_a_helyi_halozat_is_mehet_de_token_kell(self):
        app = rs.create_app(None, "jo-token", lan=True)
        self.assertEqual(self._keres(app, "192.168.1.20")["status"], 200)
        self.assertEqual(self._keres(app, "192.168.1.20", token="rossz")["status"], 401)


if __name__ == "__main__":
    unittest.main()
