"""
Standalone BetPlacer — entry point.

Indítás:
  BetPlacer.exe / run.bat      (ajánlott — konzolablak nélkül)
  run_debug.bat                hibakereséshez (nyitva tartja a konzolt)
  python main.py               tét: .env-ből
  python main.py --stake 1000  tét felülírva
  python main.py --dry-run     teszt mód
  python main.py --setup       wizard újra
"""

import argparse
import asyncio
import os
import sys
import traceback
from pathlib import Path

from paths import APP_DIR

ENV_PATH = APP_DIR / ".env"

# A BetPlacer.exe (PyInstaller-indító) a saját belső változóit örökíti ránk. Ha ezekkel
# indul újra az exe (frissítés végén), a már törölt ideiglenes mappájából töltené a
# Pythont: „Failed to load Python DLL” (2026-12-05). A program nem fagyasztott, ezekre
# nincs szüksége — töröljük, hogy egyetlen gyerekfolyamat se vigye tovább.
for _k in [k for k in os.environ if k.startswith("_PYI_") or k == "_MEIPASS2"]:
    os.environ.pop(_k, None)


def _load_env():
    import titoktar
    titoktar.env_betolt()          # a titkos értékek visszafejtve


def _parse_args():
    parser = argparse.ArgumentParser(description="Standalone BetPlacer")
    parser.add_argument("--stake",   type=int, default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--setup",  action="store_true")
    parser.add_argument("--no-gui", action="store_true",
                        help="Csak parancssor, GUI ablak nélkül")
    return parser.parse_args()


def _log(msg: str):
    from datetime import datetime
    print(f"[main] {datetime.now().strftime('%H:%M:%S')} {msg}", flush=True)


def _ensure_supported_python():
    """A .venv-ből (támogatott Python) fusson — régi indítóból is.

    Túl új Python (pl. 3.15) alatt a Playwright nem indul
    („'lazy_import' object is not callable”); az install.bat ilyenkor
    feltelepíti a 3.13-at a .venv-be.
    """
    if sys.prefix != sys.base_prefix:  # már venv-ben fut
        return
    scripts = APP_DIR / ".venv" / "Scripts"
    exe = "pythonw.exe" if Path(sys.executable).name.lower() == "pythonw.exe" else "python.exe"
    if (scripts / exe).exists():
        import subprocess
        sys.exit(subprocess.call([str(scripts / exe), str(APP_DIR / "main.py"), *sys.argv[1:]], cwd=str(APP_DIR)))
    if sys.version_info[:2] > (3, 13):
        msg = (f"A gépen lévő Python ({sys.version.split()[0]}) túl új a BetPlacerhez.\n\n"
               "Futtasd az install.bat-ot — feltelepíti a megfelelő Python 3.13-at "
               "(a meglévő Pythonodat nem bántja).")
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, msg, "BetPlacer", 0x10)
        except Exception:
            print(msg)
        sys.exit(1)


def main():
    _ensure_supported_python()
    args = _parse_args()

    # Ami a lemezen még titkosítatlan (régi verzióból vagy kézzel beírva), azt titkosítjuk.
    import titoktar
    titoktar.vedelem_inditaskor()
    for uzenet, _ in titoktar.uzenetek:
        _log(uzenet)

    # pl. másik gépre másolt mappa: a varázsló újra bekéri az adatokat
    olvashatatlan = titoktar.env_olvas()[1] if ENV_PATH.exists() else []
    if not ENV_PATH.exists() or args.setup or olvashatatlan:
        reason = ("Nincs .env konfiguráció" if not ENV_PATH.exists() else
                  "--setup flag" if args.setup else
                  "A mentett belépési adatok ezen a gépen / Windows-fiókkal nem olvashatók")
        _log(f"{reason} — setup wizard indul...")
        try:
            from setup_wizard import run_wizard
            run_wizard()
        except Exception as e:
            print(f"HIBA a wizardban: {e}")
            traceback.print_exc()
            input("\nNyomj Entert a kilépéshez...")
            sys.exit(1)

        if not ENV_PATH.exists():
            _log("Beállítás megszakítva (ablak bezárva).")
            input("\nNyomj Entert a kilépéshez...")
            sys.exit(0)

    _load_env()

    if args.stake is not None:
        os.environ["BET_STAKE"] = str(args.stake)
    if args.dry_run:
        os.environ["BET_DRY_RUN"] = "1"

    # Hibakövetés (GlitchTip) — a .env és a dry-run beállítás után, hogy a titkok
    # kiszűréséhez és a környezet (éles / dry-run) megjelöléséhez már minden meglegyen.
    import config
    import hibakoveto
    _log(hibakoveto.indit(config.APP_VERSION))

    # ── GUI mód (alapértelmezett) ────────────────────────────────────────────
    if not args.no_gui:
        try:
            from gui import BetPlacerGUI
            app = BetPlacerGUI()
            app.run()
        except Exception as e:
            print(f"GUI hiba: {e}")
            traceback.print_exc()
            input("\nNyomj Entert a kilépéshez...")
        return

    # ── Parancssori mód (--no-gui) ───────────────────────────────────────────
    from betplacer_core import run_session

    stake   = os.getenv("BET_STAKE", "500")
    dry_run = os.getenv("BET_DRY_RUN", "0") == "1"
    mode    = "[DRY RUN] " if dry_run else ""
    _log(f"{mode}Indul — tét: {stake} Ft")

    def _cli_log(msg: str, kind: str = "info"):
        _log(msg)

    try:
        asyncio.run(run_session(log=_cli_log))
    except KeyboardInterrupt:
        _log("Leállítva (Ctrl+C).")
    except Exception as e:
        print(f"\nKRITIKUS HIBA: {e}")
        traceback.print_exc()
        input("\nNyomj Entert a kilépéshez...")
        sys.exit(1)


if __name__ == "__main__":
    main()
