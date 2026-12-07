"""
Hibakövetés — a hibák a fejlesztő GlitchTip-szerverére mennek.

Mi kerül el:  a sikertelen bejelentkezés, a sikertelen fogadás, a „nem található
              az esemény”, a váratlan programhibák, és mindegyikhez a megelőző
              lépések a naplóból (melyik gomb, melyik képernyőkép).
Mi NEM:       fióknév, jelszó, telefonszám, Telegram-kulcs. Küldés előtt minden
              olyan érték, ami a .env-ben felhasználónév / jelszó / kulcs, „[rejtve]”
              lesz — akkor is, ha egy hibaüzenet vagy a napló szövegében szerepel.
              A program belső változóinak értékét sem küldjük (include_local_variables).

Kikapcsolás:  a .env-ben BETPLACER_HIBAKOVETES=0.

A gép azonosítása: a gép neve és a Windows-felhasználó neve, hogy a fejlesztő
lássa, kinél történt a hiba.

Csak a sentry-sdk 2.x változatával indul. A 3.x más adatvédelmi alapbeállításokkal
dolgozik (pl. a belső változókat alapból nem szűri), ezért azzal inkább nem küldünk
semmit, mint hogy ellenőrizetlenül küldjünk.
"""

import getpass
import os
import platform
import re

from paths import APP_DIR

ENV_PATH = APP_DIR / ".env"

# A GlitchTip „BetPlacer” projektjének címe. Ezzel csak hibát lehet beküldeni,
# olvasni nem — ezért lehet a nyilvános repóban.
DSN = "https://95ddddda736144c5938d08e27eac5b78@hibak.46-202-152-124.sslip.io/1"

REJTVE = "[rejtve]"

# A .env kulcsai, amelyek értéke titok vagy személyes adat.
_TITOK_KULCSRESZEK = ("USER", "PASS", "TOKEN", "HASH", "PHONE", "API_ID", "CHAT_ID", "SECRET")

# Telegram-bot kulcs (pl. egy URL-ben: api.telegram.org/bot123456:AAH.../sendMessage).
_BOT_TOKEN_MINTA = re.compile(r"\d{6,}:[A-Za-z0-9_-]{30,}")

# Ennél rövidebb értéket nem cserélünk: egy 1-3 betűs „titok” a szöveg fél részét
# kitakarná, és ilyen rövid jelszó/fióknév úgysem fordul elő.
_MIN_TITOK_HOSSZ = 4

_aktiv = False
_utolso_kep = ""
_env_cache = (None, {})


# ══════════════════════════════════════════════════════════════════════════════
# Titkok kiszűrése
# ══════════════════════════════════════════════════════════════════════════════

def _env_ertekek() -> dict:
    """A .env tartalma — csak ez a titkok forrása. A Windows saját változói
    (pl. USERNAME, USERPROFILE) nem, különben a gép azonosítója is eltűnne.
    A fájlt csak akkor olvassa újra, ha megváltozott (minden naplósor átmegy itt)."""
    global _env_cache
    try:
        mtime = ENV_PATH.stat().st_mtime
    except OSError:
        return {}
    if _env_cache[0] != mtime:
        try:
            from dotenv import dotenv_values
            _env_cache = (mtime, {k: v or "" for k, v in dotenv_values(ENV_PATH).items()})
        except Exception:
            return _env_cache[1]
    return _env_cache[1]


def titkok(env=None) -> list:
    """A .env titkos értékei, a leghosszabbal kezdve (így egy hosszabb titokban
    lévő rövidebb nem hagy félig kitakart maradékot)."""
    env = _env_ertekek() if env is None else env
    talalt = {
        v.strip() for k, v in env.items()
        if v and any(r in k.upper() for r in _TITOK_KULCSRESZEK)
        and len(v.strip()) >= _MIN_TITOK_HOSSZ
    }
    return sorted(talalt, key=len, reverse=True)


def rejt(adat, titok_lista=None):
    """Bármilyen (beágyazott) adatban kicseréli a titkokat „[rejtve]”-re."""
    titok_lista = titkok() if titok_lista is None else titok_lista
    if isinstance(adat, str):
        for t in titok_lista:
            adat = adat.replace(t, REJTVE)
        return _BOT_TOKEN_MINTA.sub(REJTVE, adat)
    if isinstance(adat, dict):
        return {rejt(k, titok_lista): rejt(v, titok_lista) for k, v in adat.items()}
    if isinstance(adat, list):
        return [rejt(v, titok_lista) for v in adat]
    if isinstance(adat, tuple):
        return tuple(rejt(v, titok_lista) for v in adat)
    return adat


def _before_send(event, hint):
    return rejt(event)


def _before_breadcrumb(crumb, hint):
    return rejt(crumb)


# ══════════════════════════════════════════════════════════════════════════════
# Indítás
# ══════════════════════════════════════════════════════════════════════════════

def indit(verzio: str) -> str:
    """A hibakövetés indítása. A program indulásakor, a .env betöltése után hívandó.

    Visszaadja, mi történt (a naplóba írható), és soha nem dob hibát: a
    hibakövetés ráadás, nem állíthatja meg a fogadást.
    """
    global _aktiv
    if os.getenv("BETPLACER_HIBAKOVETES", "1").strip() == "0":
        return "Hibakövetés kikapcsolva (BETPLACER_HIBAKOVETES=0)."
    try:
        import sentry_sdk
    except ImportError:
        return "Hibakövetés nem indult: hiányzik a sentry-sdk csomag."
    fo_verzio = str(getattr(sentry_sdk, "VERSION", "0")).split(".")[0]
    if fo_verzio != "2":
        return (f"Hibakövetés nem indult: a sentry-sdk {sentry_sdk.VERSION} "
                "nem támogatott (2.x kell).")
    try:
        sentry_sdk.init(
            dsn=DSN,
            release=f"betplacer@{verzio}",
            environment="dry-run" if os.getenv("BET_DRY_RUN", "0") == "1" else "eles",
            server_name=platform.node() or "ismeretlen-gep",
            send_default_pii=False,
            include_local_variables=False,
            traces_sample_rate=0.0,
            auto_session_tracking=False,   # a GlitchTip nem kezel munkameneteket
            max_breadcrumbs=60,
            before_send=_before_send,
            before_breadcrumb=_before_breadcrumb,
        )
        sentry_sdk.set_tag("gep", platform.node() or "ismeretlen-gep")
        sentry_sdk.set_tag("felhasznalo", _windows_felhasznalo())
        _aktiv = True
        return "Hibakövetés bekapcsolva."
    except Exception as e:
        return f"Hibakövetés nem indult: {e}"


def _windows_felhasznalo() -> str:
    try:
        return getpass.getuser() or "ismeretlen"
    except Exception:
        return "ismeretlen"


# ══════════════════════════════════════════════════════════════════════════════
# Események
# ══════════════════════════════════════════════════════════════════════════════

def nyom(uzenet: str, kategoria: str = "naplo") -> None:
    """Egy naplósor a következő hibajelentés előzményeihez (nem küld semmit)."""
    if not _aktiv:
        return
    try:
        import sentry_sdk
        sentry_sdk.add_breadcrumb(category=kategoria, message=str(uzenet)[:500], level="info")
    except Exception:
        pass


def kep(fajlnev: str) -> None:
    """A legutóbbi képernyőkép neve — a következő hibajelentés mellé kerül."""
    global _utolso_kep
    _utolso_kep = fajlnev
    nyom(f"kép: {fajlnev}", "kep")


def ok_csoport(ok: str) -> str:
    """Az ok számok nélkül: a „3x nem található” és az „5x nem található”
    ugyanaz a hiba legyen a GlitchTipben, ne két külön."""
    return re.sub(r"\d+([.,]\d+)?", "#", ok or "ismeretlen ok").strip()[:120]


def hiba(cim: str, *, iroda: str = "", ok: str = "", kivetel=None, **adatok) -> None:
    """Egy hibajelentés a GlitchTipnek. Ha a hibakövetés nem fut, nem csinál semmit.

    cim:     rövid, emberi leírás (pl. „Sikertelen fogadás”)
    iroda:   TippmixPro / Vegas — külön csoportba kerülnek
    ok:      a hiba oka a program szerint
    kivetel: ha programhiba okozta, maga a kivétel (a hívási lánc is elmegy)
    adatok:  egyéb részletek (pl. a tipp szövege)
    """
    if not _aktiv:
        return
    try:
        import sentry_sdk
        with sentry_sdk.new_scope() as scope:
            if iroda:
                scope.set_tag("iroda", iroda)
            if _utolso_kep:
                scope.set_tag("utolso_kep", _utolso_kep)
            for k, v in adatok.items():
                scope.set_extra(k, str(v)[:1000])
            if ok:
                scope.set_extra("ok", ok)
            if kivetel is not None:
                # programhibánál a hívási lánc dönti el, mi számít ugyanannak a hibának
                scope.fingerprint = [cim, iroda or "-", "{{ default }}"]
                sentry_sdk.capture_exception(kivetel)
            else:
                scope.fingerprint = [cim, iroda or "-", ok_csoport(ok)]
                uzenet = f"{cim} ({iroda}): {ok}" if iroda else f"{cim}: {ok}"
                sentry_sdk.capture_message(uzenet, level="error")
    except Exception:
        pass
