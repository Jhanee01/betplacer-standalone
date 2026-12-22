"""
Standalone BetPlacer — verzió és frissítési beállítások.

Itt él az alkalmazás verziószáma (semver) és a GitHub repó, ahonnan a
beépített Frissítés gomb az új kiadásokat keresi. A repó PUBLIKUS, ezért a
frissítés NEM igényel tokent — a felhasználó gépén semmit nem kell beállítani.
"""

import os
import secrets

import titoktar

# Klasszikus semver. Minden kiadás előtt EZT kell emelni (lásd make_release.bat).
APP_VERSION = "5.4.0"

# Real Event (valódi foci/kézi/kosár tippek) — v5.1.0 óta ÉL, a Vegason: a Real Event
# csatorna tippjeit a Vegas-motor rakja, saját téttel. A FIFA megrakását a Vegas fül,
# a Real Eventét a Real Event fül BE/KI kapcsolója állítja (alapból csak a FIFA megy).
# False: a Real Event csatornát a program nem figyeli, a lapja szürke.
REAL_EVENT_ENABLED = True

# GitHub repó, ahonnan a frissítés jön (owner/repo). Publikus → token nem kell.
GITHUB_UPDATE_OWNER = "Jhanee01"
GITHUB_UPDATE_REPO  = "betplacer-standalone"

# A kiadásokhoz csatolt frissítő-csomag fájlneve (make_release.bat ezt tölti fel).
UPDATE_ASSET_NAME = "update.zip"


# === Remote (mobil web-vezérlő) ===
# Mobilbarát web-felület a futó BetPlacerhez: élő napló + státusz + Indítás /
# Leállítás / Újraindítás telefonról, privát Tailscale-alagúton át. A futó
# program egy háttérszálán indul (lásd remote/server.py) — nincs külön folyamat.
# Token a biztonsági kapu: a telefonról csak helyes ?token=... mellett lehet
# csatlakozni, és csak erről a gépről vagy a Tailscale-hálózatból (a helyi Wi-Fi-ről
# nem). A .env-ben felülbírálható: RIM_REMOTE_HOST / RIM_REMOTE_PORT /
# RIM_REMOTE_ENABLED / RIM_REMOTE_LAN (=1: a helyi hálózatról is). Token nélkül (és
# ha nincs kikapcsolva) a program egyszer generál egyet, és a .env-be írja.
RIM_REMOTE_HOST = os.getenv("RIM_REMOTE_HOST", "0.0.0.0").strip() or "0.0.0.0"
try:
    RIM_REMOTE_PORT = int(os.getenv("RIM_REMOTE_PORT", "8765"))
except ValueError:
    RIM_REMOTE_PORT = 8765


def remote_off() -> bool:
    """A felhasználó kézzel kikapcsolta a remote-ot? (RIM_REMOTE_ENABLED=false)"""
    return os.getenv("RIM_REMOTE_ENABLED", "").strip().lower() in ("0", "false", "no", "off")


def remote_lan() -> bool:
    """A helyi hálózatról is elérhető legyen-e a remote (alapból nem)."""
    return os.getenv("RIM_REMOTE_LAN", "").strip().lower() in ("1", "true", "yes", "on")


def remote_enabled() -> bool:
    """Engedélyezett-e a remote: explicit be/ki kapcsolás, különben token-függő."""
    env = os.getenv("RIM_REMOTE_ENABLED", "").strip().lower()
    if env in ("1", "true", "yes", "on"):
        return True
    if env in ("0", "false", "no", "off"):
        return False
    return bool(os.getenv("RIM_REMOTE_TOKEN", "").strip())


def ensure_remote_token() -> str:
    """A remote token; ha nincs és nincs kikapcsolva, generál egyet és a .env-be írja.

    Futásidőben hívandó (a .env betöltése UTÁN) — nincs import-időpontú mellékhatás,
    így a setup-varázsló friss .env-írásával nem ütközik.
    """
    token = os.getenv("RIM_REMOTE_TOKEN", "").strip()
    if token or remote_off():
        return token
    token = secrets.token_urlsafe(18)
    os.environ["RIM_REMOTE_TOKEN"] = token
    try:
        titoktar.env_ment("RIM_REMOTE_TOKEN", token)
    except OSError:
        pass  # nem írható .env — a token erre a futásra él, a remote akkor is elindul
    return token
