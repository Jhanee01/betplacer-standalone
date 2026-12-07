"""Hibakövetés (v5.2.0) — a titkok kiszűrése és a kikapcsolt állapot.

Nincs hálózat: a tesztek a GlitchTipet nem érik el, a sentry-sdk-t nem indítják.
A fő kérdés: a barátok fiókadatai (felhasználónév, jelszó, telefonszám, kulcsok)
semmilyen formában ne kerülhessenek a hibajelentésbe.
"""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import hibakoveto as hk                                    # noqa: E402

ENV = {
    "TIPPMIXPRO_USER": "kovacs.peti",
    "TIPPMIXPRO_PASS": "Titok-Jelszo-123",
    "VEGAS_USER": "peti@example.hu",
    "VEGAS_PASS": "MasikTitok99",
    "TELEGRAM_API_ID": "1234567",
    "TELEGRAM_API_HASH": "0123456789abcdef0123456789abcdef",
    "TELEGRAM_PHONE": "+36301234567",
    "NOTIFY_BOT_TOKEN": "123456789:AAH4dxYzAAH4dxYzAAH4dxYzAAH4dxYzAAH",
    "NOTIFY_CHAT_ID": "987654321",
    "RIM_REMOTE_TOKEN": "irQaOqFNvXuEMEden5LV1G-q",
    "BET_STAKE": "500",          # nem titok — maradjon
    "TELEGRAM_STRATEGY_FILTER": "Team Running",   # nem titok — maradjon
}


class TitokSzuresTest(unittest.TestCase):

    def test_minden_titok_kimarad_beagyazott_adatbol_is(self):
        esemeny = {
            "message": "Bejelentkezés sikertelen: kovacs.peti / Titok-Jelszo-123",
            "breadcrumbs": {"values": [
                {"message": "Remote: http://127.0.0.1:8766/?token=irQaOqFNvXuEMEden5LV1G-q"},
                {"message": "fill peti@example.hu MasikTitok99"},
                {"message": "telefon +36301234567, api 1234567, hash "
                            "0123456789abcdef0123456789abcdef, chat 987654321"},
            ]},
            "exception": {"values": [{"value": (
                "POST https://api.telegram.org/bot123456789:AAH4dxYzAAH4dxYzAAH4dxYz"
                "AAH4dxYzAAH/sendMessage")}]},
            "tags": ("kovacs.peti",),
        }
        szoveg = repr(hk.rejt(esemeny, hk.titkok(ENV)))
        for kulcs in ("TIPPMIXPRO_USER", "TIPPMIXPRO_PASS", "VEGAS_USER", "VEGAS_PASS",
                      "TELEGRAM_API_ID", "TELEGRAM_API_HASH", "TELEGRAM_PHONE",
                      "NOTIFY_BOT_TOKEN", "NOTIFY_CHAT_ID", "RIM_REMOTE_TOKEN"):
            self.assertNotIn(ENV[kulcs], szoveg, kulcs)
        self.assertIn(hk.REJTVE, szoveg)

    def test_mas_env_kulcsbol_szarmazo_bot_token_is_kimarad(self):
        # pl. egy másik bot kulcsa, ami nincs a .env-ben, de egy URL-ben megjelenik
        szoveg = hk.rejt("bot555555:ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789/getMe", [])
        self.assertNotIn("ABCDEFGHIJKLMNOPQRSTUVWXYZ", szoveg)

    def test_nem_titkos_ertek_megmarad(self):
        szoveg = hk.rejt("Tét 500 Ft, stratégia: Team Running", hk.titkok(ENV))
        self.assertEqual(szoveg, "Tét 500 Ft, stratégia: Team Running")

    def test_rovid_ertek_nem_takarja_ki_a_szoveget(self):
        titok = hk.titkok({"VEGAS_USER": "a"})
        self.assertEqual(hk.rejt("a szelvény megjelent", titok), "a szelvény megjelent")

    def test_hosszabb_titok_elobb_cserelodik(self):
        # ha a felhasználónév a jelszó része, a jelszó ne maradjon félig olvasható
        titok = hk.titkok({"VEGAS_USER": "peti", "VEGAS_PASS": "peti2024titok"})
        self.assertEqual(hk.rejt("jelszó: peti2024titok", titok), f"jelszó: {hk.REJTVE}")

    def test_alapbol_a_env_fajlbol_olvas_a_windows_valtozoibol_nem(self):
        # A Windows USERNAME / USERPROFILE változója nem titok: ebből azonosítjuk a gépet.
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            env_fajl = Path(d) / ".env"
            env_fajl.write_text("TIPPMIXPRO_PASS=Titok-Jelszo-123\nBET_STAKE=500\n",
                                encoding="utf-8")
            with mock.patch.object(hk, "ENV_PATH", env_fajl), \
                    mock.patch.object(hk, "_env_cache", (None, {})), \
                    mock.patch.dict(os.environ, {"USERNAME": "Peti",
                                                 "USERPROFILE": r"C:\Users\Peti"}):
                szoveg = hk.rejt(r"Titok-Jelszo-123 — C:\Users\Peti\BetPlacer, Peti")
        self.assertEqual(szoveg, rf"{hk.REJTVE} — C:\Users\Peti\BetPlacer, Peti")

    def test_hianyzo_env_fajl_nem_hiba(self):
        with mock.patch.object(hk, "ENV_PATH", Path("Z:/nincs/ilyen/.env")), \
                mock.patch.object(hk, "_env_cache", (None, {})):
            self.assertEqual(hk.rejt("szöveg"), "szöveg")


class IditasTest(unittest.TestCase):

    def setUp(self):
        hk._aktiv = False

    def test_kikapcsolva_nem_indul_es_nem_kuld(self):
        with mock.patch.dict(os.environ, {"BETPLACER_HIBAKOVETES": "0"}), \
                mock.patch.dict(sys.modules, {"sentry_sdk": mock.MagicMock()}) as mods:
            uzenet = hk.indit("5.2.0")
            hk.hiba("Sikertelen fogadás", iroda="Vegas", ok="teszt")
            mods["sentry_sdk"].init.assert_not_called()
            mods["sentry_sdk"].capture_message.assert_not_called()
        self.assertIn("kikapcsolva", uzenet)
        self.assertFalse(hk._aktiv)

    def test_3x_sentry_sdk_nem_indul(self):
        hamis = mock.MagicMock(VERSION="3.0.2")
        with mock.patch.dict(os.environ, {"BETPLACER_HIBAKOVETES": "1"}), \
                mock.patch.dict(sys.modules, {"sentry_sdk": hamis}):
            uzenet = hk.indit("5.2.0")
        hamis.init.assert_not_called()
        self.assertIn("nem támogatott", uzenet)
        self.assertFalse(hk._aktiv)

    def test_2x_indul_belso_valtozok_es_szemelyes_adat_nelkul(self):
        hamis = mock.MagicMock(VERSION="2.40.0")
        with mock.patch.dict(os.environ, {"BETPLACER_HIBAKOVETES": "1", "BET_DRY_RUN": "1"}), \
                mock.patch.dict(sys.modules, {"sentry_sdk": hamis}):
            hk.indit("5.2.0")
        beall = hamis.init.call_args.kwargs
        self.assertIs(beall["include_local_variables"], False)
        self.assertIs(beall["send_default_pii"], False)
        self.assertIs(beall["before_send"], hk._before_send)
        self.assertIs(beall["before_breadcrumb"], hk._before_breadcrumb)
        self.assertEqual(beall["release"], "betplacer@5.2.0")
        self.assertEqual(beall["environment"], "dry-run")
        self.assertTrue(hk._aktiv)
        hk._aktiv = False

    def test_hianyzo_csomag_nem_allitja_meg_a_programot(self):
        with mock.patch.dict(os.environ, {"BETPLACER_HIBAKOVETES": "1"}), \
                mock.patch.dict(sys.modules, {"sentry_sdk": None}):
            uzenet = hk.indit("5.2.0")
        self.assertIn("hiányzik", uzenet)

    def test_inaktivan_a_hivasok_csendben_nem_csinalnak_semmit(self):
        hk.nyom("valami")
        hk.kep("123456_login_utan.png")
        hk.hiba("Sikertelen fogadás", iroda="Vegas", ok="teszt")


class CsoportositasTest(unittest.TestCase):

    def test_szamok_nem_bontjak_kulon_a_hibat(self):
        self.assertEqual(hk.ok_csoport("esemény 3x nem található, odds 1.85"),
                         hk.ok_csoport("esemény 5x nem található, odds 2,10"))


if __name__ == "__main__":
    unittest.main()
