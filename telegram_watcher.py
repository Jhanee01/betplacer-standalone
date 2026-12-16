"""
Telethon-based Telegram channel watcher.
Listens for new tip messages and triggers bet placement.
"""

import asyncio
import os
import sqlite3
import time
from datetime import datetime
from pathlib import Path

from telethon import TelegramClient, events
from telethon.sessions import SQLiteSession
from telethon.tl.types import PeerChannel
from telethon.utils import get_peer_id

from tip_parser import parse_tip, ParsedTip, BOOKMAKER_LABEL, SOURCE_LABEL
from real_tip import parse_real_tip
import titoktar
from titoktar import TitokHiba

# Milyen gyakran írjon „életjelet" (még figyelek…), ha közben nincs esemény.
# Sűrű (1 perc), hogy — a FIFA Tipster beépített betplacerhez hasonlóan —
# folyamatosan látszódjon, hogy él és figyel, nem csak tippkor.
HEARTBEAT_SEC = 60


def _log(msg: str):
    print(f"[tg]  {datetime.now().strftime('%H:%M:%S')} {msg}", flush=True)


class TitkositottSession(SQLiteSession):
    """A Telethon saját munkamenete, de a memóriában él, és a lemezre csak titkosítva
    kerül. Aki ezt a munkamenetet megszerzi, az a teljes Telegram-fiókhoz hozzáfér."""

    def __init__(self, fajl: Path | None = None, uj: bool = False):
        """`uj`: a nem olvasható (más gépről másolt) fájl helyett üres munkamenet —
        csak a varázsló kéri, ahol úgyis új belépés jön."""
        self._fajl = fajl
        self._mentett = b""
        if fajl is not None and fajl.exists():
            try:
                self._mentett = titoktar.fajl_olvas(fajl)
            except TitokHiba:
                if not uj:
                    raise
        super().__init__(None)

    def _cursor(self):
        if self._conn is None:
            self._conn = sqlite3.connect(":memory:", check_same_thread=False)
            if self._mentett:
                self._conn.deserialize(self._mentett)
        return self._conn.cursor()

    def save(self):
        super().save()
        if self._fajl is None:              # a Telethon belső másolata (clone)
            return
        adat = self._conn.serialize()
        if adat == self._mentett:
            return
        try:
            titoktar.fajl_ir(self._fajl, adat)
            self._mentett = adat
        except (OSError, TitokHiba) as e:
            _log(f"A Telegram-munkamenet mentése nem sikerült: {e}")

    def close(self):
        self.save()


def _session(uj: bool = False):
    """A kliens munkamenete: titkosított, vagy — ha a gépen ez nem megy (régi Python,
    sikertelen átalakítás) — a régi, titkosítatlan fájl."""
    if not titoktar.TG_TITKOSITHATO or (titoktar.TG_NYILT.exists()
                                        and not titoktar.TG_TITKOS.exists()):
        return str(titoktar.TG_NYILT)
    return TitkositottSession(titoktar.TG_TITKOS, uj=uj)


async def start_watcher(
    api_id:   int,
    api_hash: str,
    phone:    str,
    channels: dict,   # {csatorna (int ID vagy @név): forrás ("tippmixpro" | "vegas" |
                      #   "real_tippmixpro" | "real_vegas")}
    on_tip,           # callable(tip: ParsedTip) — szinkron, gyorsan visszatér
    strategy_filter: str = "",
    stop_event=None,  # threading.Event — ha beállítják, gracefully lekapcsol
    log=None,         # callable(msg, kind) — színes Napló (opcionális)
    optional=(),      # források, amelyek csatornája nem kötelező (hiánya nem hiba)
):
    """Connect to Telegram and listen for tips in the given channels.

    Minden csatornához egy iroda tartozik. A tipp akkor megy tovább, ha a saját
    `Bookmaker:` sora (hiányában tippmixpro) EGYEZIK a csatorna irodájával — így
    pl. egy Vegas-szorzóra szóló tipp sosem kerül a TippmixPro-ra (és fordítva),
    akkor sem, ha rossz csatornába érkezik.

    A handler szinkron `on_tip(tip)`-et hív, ami gyorsan visszatér (taskot indít),
    így egy tipp feldolgozása nem blokkolja a következő üzenetek fogadását.

    Ha `stop_event` meg van adva, a figyelő figyeli azt, és beállításakor
    gracefully lekapcsolódik (a hívó finally ága így le tudja zárni a böngészőt).

    `log(msg, kind)` ha meg van adva, minden fontos eseményt a fő (színes)
    Naplóra is kiír — nem csak a részletes konzolra. Így a felhasználó mindenről
    visszajelzést kap (csatlakozás, beérkező üzenet, tipp, kapcsolat, életjel).
    """
    def emit(msg: str, kind: str = "info"):
        """Részletes konzol ÉS (ha van) a színes Napló — egyszerre."""
        _log(msg)
        if log:
            try:
                log(msg, kind)
            except Exception:
                pass

    try:
        session = _session()
    except TitokHiba:
        emit("A Telegram munkamenet ezen a gépen / Windows-fiókkal nem olvasható.", "error")
        emit("Futtasd újra a beállítási varázslót: python main.py --setup", "muted")
        return
    client = TelegramClient(session, api_id, api_hash)
    # FONTOS: connect() + ellenőrzés a client.start(phone=...) HELYETT.
    # A start() lejárt session esetén interaktív input()-ra várna a konzolon,
    # ami GUI módban (konzol nélkül) csendes lefagyást okoz.
    emit("Csatlakozás a Telegramhoz...", "muted")
    await client.connect()
    if not await client.is_user_authorized():
        emit("A Telegram munkamenet lejárt vagy hiányzik.", "error")
        emit("Futtasd újra a beállítási varázslót: python main.py --setup", "muted")
        await client.disconnect()
        return
    emit("Csatlakozva. Figyelt csatorna: " + ", ".join(
        f"{ch} ({SOURCE_LABEL.get(bm, bm)})" for ch, bm in channels.items()), "ok")

    # KRITIKUS: get_dialogs() MINDIG, csatlakozás után.
    # Két dolgot old meg egyszerre:
    #   1) Felébreszti az update-stream-et. Egy csupasz connect() után a szerver
    #      gyakran NEM küld új-üzenet eseményeket, amíg nincs egy magas szintű
    #      hívás (get_dialogs / catch_up) — enélkül a handler SOHA nem sül el,
    #      hiába tag a fiók és érkezik tipp (örök „Figyelés aktív", nulla reakció).
    #   2) Feltölti az entitás-cache-t → a nyers számszerű csatorna-ID feloldható.
    emit("Csatornalista betöltése (event-stream ébresztés)...", "muted")
    try:
        await client.get_dialogs()
    except Exception as e:
        emit(f"Dialógusok betöltése sikertelen: {e}", "warn")
    try:
        await client.catch_up()
    except Exception:
        pass

    # Resolve the channel entities (most már a cache-ből biztosan megvan).
    # Egy hibás csatorna nem állítja le a többit.
    by_chat: dict = {}     # peer chat_id → iroda
    entities = []
    for channel, bookmaker in channels.items():
        label = SOURCE_LABEL.get(bookmaker, bookmaker)
        try:
            entity = await client.get_entity(channel)
        except Exception as e:
            if bookmaker in optional:
                # pl. a Real Event csatorna, amíg a kapcsoló csak FIFA-n áll: aki nem
                # tagja, annak ez nem hiba (a főablak sem jelez „nem tag”-ot)
                emit(f"[{label}] A csatorna ezzel a Telegram-fiókkal nem érhető el — "
                     f"innen nem jön tipp.", "muted")
                continue
            emit(f"[{label}] Csatorna nem található: {channel} — {e}", "error")
            emit("Ellenőrizd, hogy a bejelentkezett Telegram-fiók TAGJA-e a csatornának.",
                 "muted")
            continue
        title = getattr(entity, "title", None) or str(channel)
        emit(f"[{label}] Csatorna rendben: „{title}\"", "ok")
        by_chat[get_peer_id(entity)] = bookmaker
        entities.append(entity)
    if not entities:
        emit("Egyik csatorna sem érhető el — a figyelés nem indul.", "error")
        await client.disconnect()
        return

    # Élő statisztika a heartbeathez.
    stats = {"msgs": 0, "tips": 0, "skipped": 0, "last_msg": "—"}

    @client.on(events.NewMessage(chats=entities))
    async def handler(event):
        # raw_text: a sima szöveg markdown jelek NÉLKÜL. A .text visszarakná a
        # formázást (pl. **Pick:**), ami elrontja a parser pick-regexét → a tipp
        # tévesen „nem tipp-formátum"-ként kihullana. Fallback a .text-re.
        text = event.message.raw_text or event.message.text or ""
        source = by_chat.get(event.chat_id, "tippmixpro")
        real = source.startswith("real_")
        bookmaker = source[len("real_"):] if real else source
        label = SOURCE_LABEL.get(source, source)
        stats["msgs"]    += 1
        stats["last_msg"] = datetime.now().strftime("%H:%M:%S")
        preview = " ".join(text.split())[:80] or "(nincs szöveg)"
        emit(f"[{label}] Üzenet érkezett: {preview}", "info")

        # Real Event csatornán a Real Event formátum (esemény- és odds-ID), máshol a FIFA
        tip = parse_real_tip(text) if real else parse_tip(text)
        if tip is not None:
            tip.source = source
        if tip is None:
            stats["skipped"] += 1
            emit("  → nem tipp-formátum, kihagyva.", "muted")
            return

        if tip.bookmaker != bookmaker:
            stats["skipped"] += 1
            emit(f"  → {tip.bookmaker_label}-tipp a(z) {label}-csatornában — "
                 f"kihagyva (más iroda szorzójára szól).", "warn")
            return

        if not real and strategy_filter and strategy_filter.lower() not in tip.strategy.lower():
            stats["skipped"] += 1
            emit(f"  → stratégia-szűrő kizárta: {tip.strategy}", "muted")
            return

        stats["tips"] += 1
        emit(f"[{label}] Tipp felismerve: {tip}", "tip")
        on_tip(tip)   # szinkron, gyorsan visszatér (a munkát külön task végzi)

    emit("Figyelés aktív. Várom a tippeket…", "ok")

    # ── Egységes figyelő-ciklus: életjel + kapcsolatfigyelés + leállítás ────────
    # (A korábbi run_until_disconnected helyett — így CLI módban is van heartbeat,
    #  és látszik, ha a kapcsolat megszakad vagy visszajön.)
    last_beat     = time.monotonic()
    was_connected = True
    try:
        while True:
            if stop_event is not None and stop_event.is_set():
                emit("Leállítási jelzés — lekapcsolódás...", "muted")
                break

            connected = client.is_connected()
            if connected and not was_connected:
                emit("Telegram kapcsolat helyreállt — figyelés folytatódik.", "ok")
            elif not connected and was_connected:
                emit("Telegram kapcsolat megszakadt — automatikus újracsatlakozás...", "warn")
            was_connected = connected

            now = time.monotonic()
            if now - last_beat >= HEARTBEAT_SEC:
                last_beat = now
                allapot = "kapcsolódva" if connected else "újracsatlakozás folyamatban"
                emit(f"⏳ Figyelek ({allapot}) — eddig {stats['msgs']} üzenet, "
                     f"{stats['tips']} tipp, {stats['skipped']} kihagyva. "
                     f"Utolsó üzenet: {stats['last_msg']}", "muted")

            await asyncio.sleep(1.0)
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


async def send_code_request(api_id: int, api_hash: str, phone: str) -> TelegramClient:
    """First step of auth: send verification code. Returns the client."""
    client = TelegramClient(_session(uj=True), api_id, api_hash)
    await client.connect()
    if not await client.is_user_authorized():
        await client.send_code_request(phone)
    return client


async def sign_in(client: TelegramClient, phone: str, code: str, password: str = ""):
    """
    Bejelentkezés a kapott kóddal (és ha meg van adva, 2FA jelszóval).

    Visszatérés: (status, message)
      status: "ok"        — sikeres
              "need_2fa"   — a kód jó, de 2FA jelszó kell (a hívó kérje be)
              "bad_code"   — hibás kód
              "expired"    — lejárt kód
              "error"      — egyéb hiba (a message tartalmazza)
    """
    from telethon.errors import (
        SessionPasswordNeededError, PhoneCodeInvalidError,
        PhoneCodeExpiredError, PhoneCodeEmptyError,
    )
    code = (code or "").replace(" ", "").strip()
    try:
        await client.sign_in(phone=phone, code=code)
        return "ok", ""
    except PhoneCodeInvalidError:
        return "bad_code", "Hibás kód — ellenőrizd a számjegyeket (csak az 5 szám)."
    except PhoneCodeEmptyError:
        return "bad_code", "Nem adtál meg kódot."
    except PhoneCodeExpiredError:
        return "expired", "A kód lejárt — kérj újat (Vissza → Kód kérése) és írd be gyorsan."
    except SessionPasswordNeededError:
        if not password:
            hint = await _get_2fa_hint(client)
            msg = "Kétlépcsős azonosítás (2FA) — add meg a Telegram-jelszavadat."
            if hint:
                msg += f"  Emlékeztető: „{hint}\""
            return "need_2fa", msg
        try:
            await client.sign_in(password=password)
            return "ok", ""
        except Exception as e:
            return "error", f"Hibás 2FA jelszó: {e}"
    except Exception as e:
        return "error", f"Bejelentkezési hiba: {e}"


async def sign_in_2fa(client: TelegramClient, password: str):
    """Csak a 2FA jelszó beküldése (a kód már elfogadva). Visszatérés: (status, message)."""
    try:
        await client.sign_in(password=password)
        return "ok", ""
    except Exception as e:
        return "error", f"Hibás 2FA jelszó: {e}"


async def _get_2fa_hint(client: TelegramClient) -> str:
    """A Telegramban tárolt 2FA jelszó-emlékeztető (hint) lekérése, ha van."""
    try:
        from telethon.tl.functions.account import GetPasswordRequest
        info = await client(GetPasswordRequest())
        return getattr(info, "hint", "") or ""
    except Exception:
        return ""
