"""
Titoktár — a jelszavak, kulcsok és munkamenetek titkosítása a lemezen.

Mit véd:   a .env titkos értékei (fióknév, jelszó, telefonszám, bot- és remote-token),
           a Telegram-munkamenet (telegram_session.dat) és a Vegas-munkamenet fájljai.
Hogyan:    Windows DPAPI — a kulcsot a Windows tartja, a bejelentkezett felhasználóhoz
           kötve. Nincs mesterjelszó, és nincs kulcsfájl, amit el lehetne lopni.
Mitől véd: ha a mappát, egy mentést vagy a .env-et lemásolják, más gépen vagy más
           Windows-felhasználóval olvashatatlan.
Mitől NEM: ha valaki a TE bejelentkezett Windows-fiókodban futtat programot (vírus, vagy
           nyitva hagyott gép), az ugyanazt el tudja olvasni, amit a BetPlacer.

Következmény: másik gépre másolva (vagy Windows-újratelepítés után) az adatokat újra meg
kell adni — ilyenkor a beállítási varázsló magától elindul.

A fájlok titkosítatlan elődeit az első indítás alakítja át (vedelem_inditaskor).
"""

import base64
import ctypes
import os
import re
import sqlite3
import subprocess
from pathlib import Path

from paths import APP_DIR

ENV_PATH = APP_DIR / ".env"
ELOTAG = "dpapi:"                                   # így kezdődik minden titkosított érték

TG_NYILT = APP_DIR / "telegram_session.session"     # régi, titkosítatlan (Telethon)
TG_TITKOS = APP_DIR / "telegram_session.dat"
_VEGAS_FAJLOK = ("vegas_session.json", "vegas_session_storage.json")

# Saját almappák, amelyek tartalma nem titkosítható, de személyes: képernyőképek
# (név, egyenleg), konzolnapló, a belépett Vegas-Chrome profilja.
_SAJAT_MAPPAK = ("logs", "naplo", "vegas_chrome_profile")

# A .env kulcsai, amelyek értéke titok vagy személyes adat (a hibajelentésből kitakarva).
TITOK_KULCSRESZEK = ("USER", "PASS", "TOKEN", "HASH", "PHONE", "API_ID", "CHAT_ID", "SECRET")
# Ezeket nem titkosítjuk: minden példányban azonosak, a setup_wizard.py-ban is ott vannak.
_KOZOS_KULCSOK = ("TELEGRAM_API_ID", "TELEGRAM_API_HASH")

# Az indításkori védelem üzenetei: [(szöveg, típus)] — a főablak írja ki a Naplóba.
uzenetek: list = []


class TitokHiba(ValueError):
    """A titkosítás / visszafejtés nem sikerült (pl. más gép vagy Windows-felhasználó)."""


# ══════════════════════════════════════════════════════════════════════════════
# Windows DPAPI
# ══════════════════════════════════════════════════════════════════════════════

class _Blob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.c_void_p)]


_CEL = b"BetPlacer"                # más program DPAPI-adatával ne legyen felcserélhető
_UI_TILTVA = 0x1                   # CRYPTPROTECT_UI_FORBIDDEN


def _dpapi(adat: bytes, titkosit: bool) -> bytes:
    if os.name != "nt":
        raise TitokHiba("a titkosítás csak Windowson érhető el")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    fv = crypt32.CryptProtectData if titkosit else crypt32.CryptUnprotectData
    fv.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.POINTER(_Blob),
                   ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(_Blob)]
    fv.restype = ctypes.c_int

    be_puffer = ctypes.create_string_buffer(adat, len(adat) or 1)
    cel_puffer = ctypes.create_string_buffer(_CEL, len(_CEL))
    be = _Blob(len(adat), ctypes.addressof(be_puffer))
    cel = _Blob(len(_CEL), ctypes.addressof(cel_puffer))
    ki = _Blob()
    if not fv(ctypes.byref(be), None, ctypes.byref(cel), None, None, _UI_TILTVA,
              ctypes.byref(ki)):
        raise TitokHiba(f"Windows DPAPI-hiba ({ctypes.get_last_error()})")
    try:
        return ctypes.string_at(ki.pbData, ki.cbData)
    finally:
        kernel32.LocalFree(ki.pbData)


def titkosit(adat: bytes) -> str:
    return ELOTAG + base64.b64encode(_dpapi(adat, True)).decode("ascii")


def visszafejt(szoveg: str) -> bytes:
    try:
        nyers = base64.b64decode(szoveg.strip()[len(ELOTAG):], validate=True)
    except ValueError as e:
        raise TitokHiba("sérült titkosított adat") from e
    return _dpapi(nyers, False)


# ══════════════════════════════════════════════════════════════════════════════
# Fájlok
# ══════════════════════════════════════════════════════════════════════════════

def csere(ut: Path, tartalom: str) -> None:
    """Atomi írás: áramszünet vagy leállás közben se maradhasson fél fájl."""
    tmp = ut.with_name(ut.name + ".tmp")
    tmp.write_text(tartalom, encoding="utf-8")
    os.replace(tmp, ut)


def fajl_ir(ut: Path, adat: bytes) -> None:
    csere(ut, titkosit(adat))


def fajl_olvas(ut: Path) -> bytes:
    """A fájl tartalma visszafejtve. A régi, titkosítatlan fájlt is elfogadja."""
    nyers = ut.read_bytes()
    if nyers.startswith(ELOTAG.encode()):
        return visszafejt(nyers.decode("ascii", errors="replace"))
    return nyers


# ══════════════════════════════════════════════════════════════════════════════
# .env
# ══════════════════════════════════════════════════════════════════════════════

def titkos_kulcs(kulcs: str) -> bool:
    """Titkosítva tároljuk-e ezt a .env-kulcsot?"""
    k = kulcs.upper()
    return k not in _KOZOS_KULCSOK and any(r in k for r in TITOK_KULCSRESZEK)


def env_idez(ertek: str) -> str:
    """.env-biztos idézés (single-quote = teljesen literális a python-dotenv-ben)."""
    if "'" not in ertek:
        return f"'{ertek}'"
    return '"' + ertek.replace("\\", "\\\\").replace('"', '\\"') + '"'


def env_sor(kulcs: str, ertek: str) -> str:
    """Egy kész .env-sor; a titkos kulcs értéke titkosítva. Ha a titkosítás nem megy,
    inkább titkosítatlanul mentünk, mint hogy a beállítás elvesszen."""
    if not titkos_kulcs(kulcs) or not ertek:
        return f"{kulcs}={ertek}"
    try:
        return f"{kulcs}={titkosit(ertek.encode('utf-8'))}"
    except TitokHiba:
        return f"{kulcs}={env_idez(ertek)}"


def env_olvas(ut: Path | None = None) -> tuple[dict, list]:
    """(értékek visszafejtve, az ezen a gépen nem olvasható kulcsok)."""
    from dotenv import dotenv_values
    ertekek, olvashatatlan = {}, []
    nyers = dotenv_values(ut or ENV_PATH, interpolate=False, encoding="utf-8-sig")
    for k, v in nyers.items():
        v = v or ""
        if v.startswith(ELOTAG):
            try:
                v = visszafejt(v).decode("utf-8")
            except ValueError:
                olvashatatlan.append(k)
                continue
        ertekek[k] = v
    return ertekek, olvashatatlan


def env_betolt() -> list:
    """A .env a környezeti változókba (a már beállítottat nem írja felül, mint a
    load_dotenv). Visszaadja az ezen a gépen nem olvasható kulcsokat."""
    if not ENV_PATH.exists():
        return []
    ertekek, olvashatatlan = env_olvas()
    for k, v in ertekek.items():
        os.environ.setdefault(k, v)
    return olvashatatlan


def _kulcs(sor: str) -> str:
    return "" if sor.lstrip().startswith("#") else sor.split("=", 1)[0].strip()


def env_ment(kulcs: str, ertek: str) -> None:
    """Egy kulcs mentése a .env-be; a többi sor érintetlen marad. Ha a kulcs korábban
    többször szerepelt, egy marad belőle."""
    sorok = (ENV_PATH.read_text(encoding="utf-8-sig").splitlines()
             if ENV_PATH.exists() else [])
    uj, kesz = [], False
    for sor in sorok:
        if _kulcs(sor) != kulcs:
            uj.append(sor)
        elif not kesz:
            uj.append(env_sor(kulcs, ertek))
            kesz = True
    if not kesz:
        uj.append(env_sor(kulcs, ertek))
    csere(ENV_PATH, "\n".join(uj) + "\n")


def _env_titkositasa() -> bool:
    """A .env-ben titkosítatlanul álló titkok titkosítása. True, ha volt ilyen."""
    if not ENV_PATH.exists():
        return False
    from dotenv import dotenv_values
    nyers = dotenv_values(ENV_PATH, interpolate=False, encoding="utf-8-sig")
    nyiltak = [k for k, v in nyers.items()
               if v and titkos_kulcs(k) and not v.startswith(ELOTAG)]
    for k in nyiltak:
        titkosit(b"proba")                # ha a DPAPI nem megy, hozzá se nyúljunk
        env_ment(k, nyers[k])
    return bool(nyiltak)


# ══════════════════════════════════════════════════════════════════════════════
# Telegram-munkamenet
# ══════════════════════════════════════════════════════════════════════════════

# A titkosított munkamenet memóriában él, ehhez az sqlite3 serialize() kell (Python 3.11+).
TG_TITKOSITHATO = hasattr(sqlite3.Connection, "serialize")


def _telegram_titkositasa() -> bool:
    """A régi telegram_session.session → titkosított .dat, majd a régi törlése. Csak
    akkor töröl, ha a titkosított példányt sikerült visszaolvasni."""
    if not TG_TITKOSITHATO or not TG_NYILT.exists():
        return False
    if not TG_TITKOS.exists() or TG_NYILT.stat().st_mtime > TG_TITKOS.stat().st_mtime:
        # sqlite-on át (nem nyers másolással): egy félbemaradt írást is helyreállít
        kapcs = sqlite3.connect(str(TG_NYILT))
        try:
            kapcs.execute("select count(*) from sessions").fetchone()
            adat = kapcs.serialize()
        finally:
            kapcs.close()
        fajl_ir(TG_TITKOS, adat)
        if fajl_olvas(TG_TITKOS) != adat:
            TG_TITKOS.unlink(missing_ok=True)
            raise TitokHiba("a titkosított Telegram-munkamenet ellenőrzése nem sikerült")
    TG_NYILT.unlink()
    Path(str(TG_NYILT) + "-journal").unlink(missing_ok=True)
    return True


def _vegas_titkositasa() -> bool:
    volt = False
    for nev in _VEGAS_FAJLOK:
        ut = APP_DIR / nev
        if ut.exists() and not ut.read_bytes().startswith(ELOTAG.encode()):
            mtime = ut.stat().st_mtime
            fajl_ir(ut, ut.read_bytes())
            os.utime(ut, (mtime, mtime))     # a motor az időbélyegből látja, melyik friss
            volt = True
        ut.with_suffix(".tmp").unlink(missing_ok=True)   # félbemaradt régi mentés
    return volt


# ══════════════════════════════════════════════════════════════════════════════
# Mappák és régi naplók
# ══════════════════════════════════════════════════════════════════════════════

def _futtat(*parancs) -> str:
    r = subprocess.run(parancs, capture_output=True, timeout=120,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if r.returncode != 0:
        raise OSError(f"{parancs[0]}: {r.returncode}")
    return r.stdout.decode("ascii", errors="replace")


def mappa_vedelem(mappa: Path) -> bool:
    """A mappát csak a mostani Windows-felhasználó, a rendszer és a rendszergazda érje
    el. True, ha most állította át (a már védett mappához nem nyúl)."""
    mappa.mkdir(exist_ok=True)
    if "(I)" not in _futtat("icacls", str(mappa)):      # nincs örökölt jog → már védett
        return False
    sid = re.search(r"S-1-[\d-]+", _futtat("whoami", "/user", "/fo", "csv", "/nh"))
    if sid is None:
        raise OSError("a Windows-felhasználó nem azonosítható")
    jogok = [f"*{s}:(OI)(CI)F" for s in (sid.group(), "S-1-5-18", "S-1-5-32-544")]
    _futtat("icacls", str(mappa), "/inheritance:r", "/grant:r", *jogok)
    return True


def _naplok_tisztitasa() -> None:
    """A korábbi konzolnaplókból a titkok (pl. a remote token) kitakarása."""
    from hibakoveto import rejt
    for f in (APP_DIR / "naplo").glob("*.txt"):
        szoveg = f.read_text(encoding="utf-8", errors="replace")
        tiszta = rejt(szoveg)
        if tiszta != szoveg:
            csere(f, tiszta)


# ══════════════════════════════════════════════════════════════════════════════
# Indítás
# ══════════════════════════════════════════════════════════════════════════════

def vedelem_inditaskor() -> None:
    """Minden indításkor: ami még titkosítatlan, azt titkosítja. Egyik lépés hibája sem
    állíthatja meg a programot — a hiba az `uzenetek`-be kerül."""
    kesz = []
    for nev, lepes in (("belépési adatok", _env_titkositasa),
                       ("Telegram-munkamenet", _telegram_titkositasa),
                       ("Vegas-munkamenet", _vegas_titkositasa)):
        try:
            if lepes():
                kesz.append(nev)
        except Exception as e:
            uzenetek.append((f"Titkosítás sikertelen — {nev}: {e}", "warn"))
    if kesz:
        uzenetek.append(("Titkosítva tárolva mostantól: " + ", ".join(kesz) + ".", "ok"))
    for nev in _SAJAT_MAPPAK:
        try:
            mappa_vedelem(APP_DIR / nev)
        except Exception as e:
            uzenetek.append((f"A(z) {nev} mappa jogosultsága nem állítható: {e}", "muted"))
    if kesz:
        try:
            _naplok_tisztitasa()
        except Exception as e:
            uzenetek.append((f"A régi naplók tisztítása nem sikerült: {e}", "muted"))


# ══════════════════════════════════════════════════════════════════════════════
# Vágólap
# ══════════════════════════════════════════════════════════════════════════════

def _vagolap(muvelet):
    """`muvelet(user32, kernel32)` nyitott vágólappal, saját (láthatatlan) ablakkal."""
    u, k = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    p = ctypes.c_void_p
    u.CreateWindowExW.argtypes = [ctypes.c_uint32, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32,
                                  ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, p, p, p, p]
    u.CreateWindowExW.restype = p
    u.DestroyWindow.argtypes = [p]
    u.OpenClipboard.argtypes = [p]
    u.SetClipboardData.argtypes, u.SetClipboardData.restype = [ctypes.c_uint32, p], p
    u.GetClipboardData.argtypes, u.GetClipboardData.restype = [ctypes.c_uint32], p
    u.RegisterClipboardFormatW.argtypes = [ctypes.c_wchar_p]
    k.GlobalAlloc.argtypes, k.GlobalAlloc.restype = [ctypes.c_uint32, ctypes.c_size_t], p
    k.GlobalLock.argtypes, k.GlobalLock.restype = [p], p
    k.GlobalUnlock.argtypes = [p]
    ablak = u.CreateWindowExW(0, "STATIC", None, 0, 0, 0, 0, 0, None, None, None, None)
    try:
        for _ in range(20):                       # más program épp foghatja a vágólapot
            if u.OpenClipboard(ablak):
                break
            ctypes.windll.kernel32.Sleep(50)
        else:
            raise OSError("a vágólap foglalt")
        try:
            return muvelet(u, k)
        finally:
            u.CloseClipboard()
    finally:
        u.DestroyWindow(ablak)


_CF_UNICODETEXT = 13


def jelszo_vagolapra(jelszo: str) -> bool:
    """A jelszó a vágólapra úgy, hogy se a vágólap-előzményekbe (Win+V), se a felhőbe
    ne kerüljön. False, ha nem sikerült."""
    def ir(u, k):
        def tesz(formatum, adat):
            h = k.GlobalAlloc(0x0002, len(adat))          # GMEM_MOVEABLE
            cim = k.GlobalLock(h) if h else None
            if not cim:
                raise OSError("nincs memória a vágólaphoz")
            ctypes.memmove(cim, adat, len(adat))
            k.GlobalUnlock(h)
            if not u.SetClipboardData(formatum, h):
                raise OSError("a vágólap nem írható")
        u.EmptyClipboard()
        # előbb a tiltó jelzések, hogy a jelszó sose legyen nélkülük a vágólapon
        for nev in ("ExcludeClipboardContentFromMonitorProcessing",
                    "CanIncludeInClipboardHistory", "CanUploadToCloudClipboard"):
            tesz(u.RegisterClipboardFormatW(nev), (0).to_bytes(4, "little"))
        tesz(_CF_UNICODETEXT, (jelszo + "\0").encode("utf-16-le"))
        return True
    try:
        return _vagolap(ir)
    except OSError:
        return False


def jelszo_vagolaprol(jelszo: str) -> None:
    """A jelszó levétele a vágólapról — csak ha még az van rajta."""
    def torol(u, k):
        h = u.GetClipboardData(_CF_UNICODETEXT)
        cim = k.GlobalLock(h) if h else None
        if cim:
            most = ctypes.wstring_at(cim)
            k.GlobalUnlock(h)
            if most == jelszo:
                u.EmptyClipboard()
    try:
        _vagolap(torol)
    except OSError:
        pass
