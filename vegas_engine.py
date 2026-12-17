"""
Standalone BetPlacer — Vegas.hu fogadási motor.

A FIFA Tipster dashboard BetPlacerének élesben tesztelt Vegas-kódjára épül
(bet_placer.py, STEP 8b). A Vegas sportfogadása az Altenar widgetje (nyitott
shadow DOM — a Playwright CSS-lokátorai átlátnak rajta). Az odds-gombok React-
propjaiban ott az Altenar odd-ID, ugyanaz, amit a nyilvános API is ad → a gombot
ID alapján találjuk meg, nem csapatnév szerint. A Vegas-tipp üzenetében az
`Event ID:` a Vegas saját meccs-azonosítója.

Kattintás, gépelés: ugyanaz az emberi egérmozgás / karakteres gépelés, mint a
Tippmixpro-motorban (bet_engine.human_click).
"""

import gzip
import json
import os
import random
import re
import ssl
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

from bet_engine import (
    log, screenshot, human_click, _rand_ms, _park, _install_resource_blocker,
    _LAUNCH_ARGS, VIEWPORT, PAGE_GOTO_TIMEOUT,
)
from tip_parser import ParsedTip
from paths import APP_DIR
import titoktar

# A Vegas bejelentkezett sessionje (sütik + localStorage), titkosítva — gépenként, a frissítés
# nem írja felül, nem kerül a repóba (.gitignore, make_release kizárja).
VEGAS_SESSION_JSON = APP_DIR / "vegas_session.json"

VEGAS_LOGIN_URL  = "https://vegas.hu/sports?modal=login"
# 2026-11-05: az új oldalon a régi /sports/elabdarugas/e-battles/<liga> cím a sport-
# főoldalra visz (ott nincs rajta a meccs) — a meccs saját oldalát nyitjuk meg.
VEGAS_EVENT_URL  = "https://vegas.hu/sports?page=event&sportId=146&eventId={event_id}"

# Az Altenar nyilvános API-ja (böngésző és bejelentkezés nélkül is válaszol).
_API_URL = "https://hu-sb2frontend-altenar2.biahosted.com/api/widget/GetEvents"
# 2026-11-03 este a Vegas új oldalra váltott: az Altenar „integration” neve
# "vegas.hu" → "vegashu2" (a régivel az API ÜRES listát ad), a timezoneOffset pedig
# a helyi időszámítást követi (téli idő: -60, nyári: -120).
VEGAS_INTEGRATION = "vegashu2"


def _tz_offset() -> int:
    from datetime import datetime as _dt
    off = _dt.now().astimezone().utcoffset()
    return -int(off.total_seconds() // 60) if off is not None else -60


_API_PARAMS = {
    "culture": "hu-HU", "timezoneOffset": _tz_offset(), "integration": VEGAS_INTEGRATION,
    "deviceType": 1, "numFormat": "hu-HU", "countryCode": "HU",
    "eventType": 0,          # 0 = kezdés előtti meccsek
    "sportId": 146,          # e-Labdarúgás
}
_API_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"),
    "Origin": "https://vegas.hu",
    "Referer": "https://vegas.hu/",
    "Accept": "*/*",
    # Tömörítést kérő fejléc nélkül az API 400-at ad (a böngésző/requests mindig küldi).
    "Accept-Encoding": "gzip",
}
_TOTAL_GOALS_MARKET = 18      # "Gólok száma összesen"
_ODD_TYPE = {"OVER": 12, "UNDER": 13}

# Az odds-gombot az odd-ID alapján egy data-attribútummal jelöljük meg, hogy utána
# rendes Playwright-lokátorral (és human_click-kel) kattinthassuk.
_MARK_ODD_JS = """(oddId) => {
  function* walk(r){ for (const e of r.querySelectorAll('*')) { yield e; if (e.shadowRoot) yield* walk(e.shadowRoot); } }
  for (const b of walk(document)) {
    if (b.tagName !== 'BUTTON' || !/OddBoxButton/.test(b.className)) continue;
    const fk = Object.keys(b).find(k => k.startsWith('__reactFiber'));
    let f = fk && b[fk];
    for (let i = 0; i < 4 && f; i++, f = f.return) {
      const odd = f.memoizedProps && f.memoizedProps.odd;
      if (odd) {
        if (odd.id === oddId) {
          b.setAttribute('data-fbp-odd', String(oddId));
          return {name: odd.name, price: odd.price, status: odd.oddStatus};
        }
        break;
      }
    }
  }
  return null;
}"""

_STAKE_SEL = "input[class*='StakeInput']"
_PLACE_SEL = "button[class*='PlaceBetButton']"
_CLEAR_SEL = "button[class*='ClearAllButton']"

# Élesben (2026-09-25) a sikeres fogadás nyugtája: "ID 5460176227 / NYITOTT / Megtartom".
_OK_RE  = re.compile(r"\bID\s*\d{6,}|NYITOTT|sikeres|elfogad|leadva|megtörtént", re.I)
_BAD_RE = re.compile(r"hiba|nem sikerült|elutasít|nincs elegendő|elégtelen|túllép|"
                     r"megváltoz|felfüggeszt|nem elérhető", re.I)


def _slug(champ: str) -> str:
    """'Serie A (2x4 mins)' → 'serie-a-2x4-mins' (a Vegas liga-URL-je)."""
    return re.sub(r"[^a-z0-9]+", "-", champ.lower()).strip("-")


# ── Tanúsítvány-ellenőrzés az Altenar API-hoz ────────────────────────────────
# 2026-12-01 óta a Windows tanúsítványtárával az Altenar-kérés „certificate has
# expired” hibával bukik (a szerver tanúsítványa érvényes; a tárban lévő lejárt köztes
# tanúsítvány felé épül a lánc) — a Vegas-megrakás ezért napokig állt. A certifi
# csomag saját gyökereivel a kérés megy. Fordítva: ahol vírusirtó / céges proxy szkenneli
# a HTTPS-t, ott csak a Windows tára ismeri a gyökeret. Ezért mindkettőt megpróbáljuk,
# és amelyik működött, azzal kezdünk legközelebb.
def _ssl_contexts() -> list:
    out = []
    try:
        import certifi
        out.append(ssl.create_default_context(cafile=certifi.where()))
    except Exception:
        pass
    out.append(ssl.create_default_context())
    return out


_SSL_CONTEXTS: list = []


def _api_get(url: str) -> dict:
    """GET az Altenar API-ra, JSON-válasszal (gzip is). Tanúsítványhibánál a másik
    tanúsítványtárral újrapróbál; más hiba azonnal továbbmegy."""
    if not _SSL_CONTEXTS:
        _SSL_CONTEXTS.extend(_ssl_contexts())
    last = None
    for ctx in list(_SSL_CONTEXTS):
        req = urllib.request.Request(url, headers=_API_HEADERS)
        try:
            with urllib.request.urlopen(req, timeout=30, context=ctx) as resp:
                body = resp.read()
                if resp.headers.get("Content-Encoding", "").lower() == "gzip":
                    body = gzip.decompress(body)
        except urllib.error.URLError as e:
            if not isinstance(getattr(e, "reason", None), ssl.SSLError):
                raise
            last = e
            continue
        if ctx is not _SSL_CONTEXTS[0]:          # a bevált tár kerül előre
            _SSL_CONTEXTS.remove(ctx)
            _SSL_CONTEXTS.insert(0, ctx)
        return json.loads(body.decode("utf-8"))
    raise last


def _fetch_events() -> dict:
    _API_PARAMS["timezoneOffset"] = _tz_offset()   # időszámítás-váltáskor is
    return _api_get(f"{_API_URL}?{urllib.parse.urlencode(_API_PARAMS)}")


def lookup(event_id: str) -> dict | None:
    """A meccs aktuális O/U piaca az API-ból. None, ha a meccs már nincs a kezdés
    előtti kínálatban (elkezdődött / levették)."""
    data = _fetch_events()
    ev = next((e for e in data.get("events", []) if str(e.get("id")) == str(event_id)), None)
    if ev is None:
        return None
    champs  = {c["id"]: c["name"] for c in data.get("champs", [])}
    markets = {m["id"]: m for m in data.get("markets", [])}
    odds    = {o["id"]: o for o in data.get("odds", [])}
    ou = next((markets[m] for m in ev.get("marketIds", [])
               if m in markets and markets[m].get("typeId") == _TOTAL_GOALS_MARKET), None)
    info = {"champ": champs.get(ev.get("champId"), ""), "line": None}
    if ou is not None:
        prices = {odds[o]["typeId"]: odds[o] for o in ou.get("oddIds", []) if o in odds}
        info["line"] = str(ou.get("sv"))
        for pick, type_id in _ODD_TYPE.items():
            info[pick] = prices.get(type_id)
    return info


# ══════════════════════════════════════════════════════════════════════════════
# Session
# ══════════════════════════════════════════════════════════════════════════════

def kileptetve(page) -> bool:
    """Biztos jel, hogy a Vegas kiléptetett: látszik a fejléc „Bejelentkezés” gombja.
    Nem az is_logged_in ellentéte: egy félig betöltött oldalon mindkettő hamis."""
    try:
        return page.locator("[data-qid='nav-login-btn'] >> visible=true").count() > 0
    except Exception:
        return False


def is_logged_in(page) -> bool:
    """Belépve a fejlécben a felhasználó-menü ([data-qid=navigation-user]) látszik.

    2026-11-05: a Vegas új fejlécet kapott — a régi „button.header__login” megszűnt,
    ezért a régi (tagadó) ellenőrzés MINDIG belépettnek látta az oldalt, és a bot be
    sem jelentkezett. Most pozitív jelre nézünk."""
    try:
        if page.locator("[data-qid='nav-login-btn'] >> visible=true").count() > 0:
            return False
        return page.locator("[data-qid='navigation-user'] >> visible=true").count() > 0
    except Exception:
        return False


def _notify(text: str) -> None:
    try:
        import os
        import notifier
        tok, chat = os.getenv("NOTIFY_BOT_TOKEN", ""), os.getenv("NOTIFY_CHAT_ID", "")
        if tok and chat:
            notifier.send_message(tok, chat, text)
    except Exception:
        pass


_TERMS_FAIL_NOTIFIED = [0.0]


def _accept_terms_updated(page) -> bool:
    """Az új oldal óta (2026-11-05) a módosult szabályzat a „Megváltozott a
    szabályzatunk” ablakban jön (.terms-updated…), és letakarja az oldalt. Bezáró
    gombja nincs, csak „Elfogadás”, ami a görgethető szöveg végéig görgetés után
    aktív, és egy ablakban több dokumentum jöhet egymás után. A felhasználó kérésére
    (kb. hetente változik) automatikusan elfogadjuk: kép, napló, Telegram."""
    box = page.locator("[class*='terms-updated__terms-box'] >> visible=true")
    try:
        if box.count() == 0:
            return False
        screenshot(page, "vegas_szabalyzat_ablak")
        accepted = 0
        for _ in range(6):
            if box.count() == 0:
                break
            terms = page.locator("[class*='terms-updated__terms-box--terms']").first
            terms.hover()
            for _ in range(30):
                page.mouse.wheel(0, 400)
                page.wait_for_timeout(250)
                if terms.evaluate("e => e.scrollTop + e.clientHeight >= e.scrollHeight - 2"):
                    break
            btn = page.locator("[class*='terms-updated'] [role='button']:has-text('Elfogadás')"
                               " >> visible=true")
            if btn.count() == 0:
                raise RuntimeError("az Elfogadás gomb nem található")
            for _ in range(10):
                if "disabled" not in (btn.first.get_attribute("class") or ""):
                    break
                page.wait_for_timeout(500)
            human_click(page, btn.first)
            page.wait_for_timeout(2000)
            accepted += 1
        if box.count() > 0:
            raise RuntimeError(f"az ablak {accepted} elfogadás után is kint maradt")
    except Exception as e:
        log(f"  Vegas: „Megváltozott a szabályzatunk” elfogadása sikertelen: {e}")
        if time.time() - _TERMS_FAIL_NOTIFIED[0] > 3600:
            _TERMS_FAIL_NOTIFIED[0] = time.time()
            screenshot(page, "vegas_szabalyzat_sikertelen")
            _notify("⚠️ Vegas: a „Megváltozott a szabályzatunk” ablakot a BetPlacer nem tudta "
                    "elfogadni. Amíg kint van, nem tud a Vegason fogadni — fogadd el kézzel a vegas.hu-n.")
        return False
    log("  Vegas: a megváltozott szabályzat automatikusan ELFOGADVA")
    screenshot(page, "vegas_szabalyzat_elfogadva")
    _notify("ℹ️ Vegas: a BetPlacer elfogadta a megváltozott szabályzatot "
            "(„Megváltozott a szabályzatunk”). Érdemes elolvasni: vegas.hu")
    return True


def _cookie_consent(page, wait_ms: int = 0) -> None:
    """A Cookiebot döntés leadása (csak nélkülözhetetlen sütik) — akkor is, ha az
    ablak MÉG nem jelent meg. 2026-11-05: friss böngészőben a süti-ablak a belépő-
    űrlap megnyitása UTÁN ugrott fel, letakarta az űrlapot, és a belépés elbukott."""
    try:
        if wait_ms:
            try:
                page.wait_for_function("() => !!window.Cookiebot", timeout=wait_ms)
            except Exception:
                pass
        done = page.evaluate("""() => {
            const cb = window.Cookiebot;
            if (!cb) return 'none';
            const d = document.querySelector('#CybotCookiebotDialog');
            const shown = !!d && getComputedStyle(d).display !== 'none';
            if (cb.hasResponse && !shown) return 'had';
            cb.submitCustomConsent(false, false, false);
            cb.hide();
            return 'set';
        }""")
        if done == "set":
            page.wait_for_timeout(800)
            log("  cookie banner elvetve (csak nélkülözhetetlen sütik)")
    except Exception as e:
        log(f"  cookie banner elvetése sikertelen: {e}")


def _accept_terms(page) -> bool:
    if _accept_terms_updated(page):
        return True
    """A frissített „Részvételi Szabályzat" elfogadása (a felhasználó kérésére
    automatikusan, 2026-09-30). Belépéskor felugró ablak; amíg nincs elfogadva, a
    belépés nem fejeződik be. CSAK akkor kattint, ha ugyanabban az ablakban van a
    „Frissült a Részvételi Szabályzat" szöveg ÉS az „Elfogadás" gomb (más ablak —
    pl. süti — gombját így sosem nyomja meg). Naplóz + Telegram-értesítést küld."""
    try:
        # A gombot IS tartalmazó div kell: a .last enélkül a legbelső, csak szöveget
        # tartalmazó bekezdés lett, amiben nincs gomb (2026-10-24: ezért nem fogadott).
        doboz = page.locator("div:has-text('Frissült a Részvételi Szabályzat'):has(button)"
                             " >> visible=true")
        if doboz.count() == 0:
            return False
        btn = doboz.last.get_by_role("button", name=re.compile(r"^\s*Elfogadás\s*$", re.I))
        if btn.count() == 0 or not btn.first.is_visible():
            return False
        human_click(page, btn.first)
        page.wait_for_timeout(1500)
        log("  Vegas: a frissített Részvételi Szabályzat automatikusan ELFOGADVA")
        screenshot(page, "vegas_szabalyzat_elfogadva")
        try:
            import os
            import notifier
            tok, chat = os.getenv("NOTIFY_BOT_TOKEN", ""), os.getenv("NOTIFY_CHAT_ID", "")
            if tok and chat:
                notifier.send_message(tok, chat, "ℹ️ Vegas: a BetPlacer elfogadta a frissített "
                                      "Részvételi Szabályzatot. Érdemes elolvasni: vegas.hu")
        except Exception:
            pass
        return True
    except Exception as e:
        log(f"  Vegas szabályzat-ablak kezelése sikertelen: {e}")
        return False


# A Vegas „popup-center” reklámablakai (pl. 2026-10-14: „LEGYEN TIÉD AZ iPHONE 17e!”)
# oldalmegnyitáskor ugranak fel és eltakarják az odds-gombot. CSAK a bezáró gombra
# kattintunk (X vagy alsó „Bezárás”), a „RÉSZLETEK” gombra soha.
_POPUP_CLOSE_SEL = ("[data-popup-center-dialog] [data-popup-center-close-button], "
                    "[data-popup-center-dialog] .popup-center__metaDismiss")


# Kampányablakok (2026 decembere: karácsonyi szerencsekerék és hasonlók). Az egész lapot
# letakarják, és minden oldalbetöltéskor újra feljönnek: 2026-12-16/17-én emiatt bukott el
# a barátok minden Vegas-tippje. A bezáró gombjuknak nincs felismerhető neve, a közepükön
# viszont pörgető / bónuszt elfogadó gomb van → NEM kattintunk bele, csak elrejtjük a saját
# böngészőnkben. A bónusz így megmarad, a felhasználó kézzel felhasználhatja.
# A figyelő a később felugró ablakot is azonnal elrejti: ha épp kattintás közben jönne, a
# kattintás a pörgető gombra eshetne. A hívás az előző óta elrejtett ablakokat adja vissza.
# A szabályzat-, felelősjáték- és azonosító-ablakokat nem rejtjük el.
# Ha egy „popup-center” ablaknak van bezáró gombja, azt a _close_popups nyomja meg; csak
# akkor rejtjük el, ha attól sem tűnt el (`mind`).
_KAMPANY_REJT_JS = r"""([bezaro, mind]) => {
  const BONUSZ = /bónusz|free ?spin|ingyenes fogadás/i;
  const NEM_REJTHETO = /szabályzat|felelős|limit|önkizár|igazol|azonosít|jelszó/i;
  const OLDAL = "[data-fbp-odd], [data-qid='navigation-user'], [data-qid='nav-login-btn']";
  const fix = e => getComputedStyle(e).position === 'fixed';
  const rejt = e => e.style.setProperty('display', 'none', 'important');
  const atnez = mind => {
    const nevek = window.__bpElrejtve, eddig = nevek.length;
    for (const d of document.querySelectorAll("[role='dialog'], dialog, [data-popup-center-dialog]")) {
      if (!d.getClientRects().length) continue;
      const kozpont = d.closest('[data-popup-center-dialog]');
      if (kozpont && !mind && kozpont.querySelector(bezaro)) continue;
      const szoveg = d.innerText.trim().replace(/\s+/g, ' ');
      if (!(kozpont && mind) && !d.querySelector("[class*='gmf-modal']")
          && !(BONUSZ.test(szoveg) && !NEM_REJTHETO.test(szoveg))) continue;
      let gyoker = d.closest('dialog') || d;           // a háttér is ezen belül van
      for (let s = gyoker.parentElement; s && s !== document.body; s = s.parentElement)
        if (fix(s)) gyoker = s;
      if (gyoker.querySelector(OLDAL)) continue;       // ez maga az oldal, nem ablak
      rejt(gyoker);
      nevek.push(szoveg.slice(0, 80) || 'szöveg nélkül');
    }
    if (nevek.length > eddig) {
      document.body.classList.remove('no-scroll', 'modal-open');
      // külön elemként ottmaradt üres, teljes képernyős háttér
      const h = document.elementFromPoint(innerWidth / 2, innerHeight / 2);
      if (h && h !== document.body && fix(h) && !h.innerText?.trim() && h.tagName !== 'IFRAME'
          && h.offsetWidth >= innerWidth * 0.95 && h.offsetHeight >= innerHeight * 0.95
          && !h.querySelector(OLDAL)) rejt(h);
    }
  };
  if (!window.__bpElrejtve) {
    window.__bpElrejtve = [];
    new MutationObserver(() => atnez(false)).observe(document.documentElement, {childList: true, subtree: true});
  }
  atnez(mind);
  return window.__bpElrejtve.splice(0);
}"""


def _kampanyablak_elrejt(page, mind: bool = False) -> bool:
    """A lapot letakaró kampányablak elrejtése, innentől a később felugróké is (az oldal
    újratöltéséig). True, ha az előző hívás óta volt mit elrejteni."""
    try:
        nevek = page.evaluate(_KAMPANY_REJT_JS, [_POPUP_CLOSE_SEL, mind])
    except Exception as e:
        log(f"  Vegas kampányablak elrejtése sikertelen: {e}")
        return False
    for nev in nevek:
        log(f"  Vegas kampányablak elrejtve: {nev}")
    return bool(nevek)


def _close_popups(page):
    """A felugró reklámablakok (egymás után több is jöhet): a kampányablakot elrejti, a
    „popup-center” ablakot a saját bezáró gombjával bezárja."""
    _kampanyablak_elrejt(page)
    for _ in range(3):
        try:
            btn = page.locator(f"{_POPUP_CLOSE_SEL} >> visible=true")
            if btn.count() == 0:
                return
            title = page.locator("[data-popup-center-dialog]").first.get_attribute("aria-label") or ""
            human_click(page, btn.first)
            page.wait_for_timeout(1000)
            log(f"  Vegas reklámablak bezárva: {title[:60]}")
        except Exception as e:
            log(f"  Vegas reklámablak bezárása sikertelen: {e}")
            try:
                page.keyboard.press("Escape")
                page.wait_for_timeout(500)
            except Exception:
                pass
            break
    if page.locator(f"{_POPUP_CLOSE_SEL} >> visible=true").count() > 0:
        _kampanyablak_elrejt(page, mind=True)       # a bezáró gombja nem működött


def _dismiss_cookie(page):
    """Cookie-ablak elvetése a legszűkebb opcióval (csak a nélkülözhetetlen sütik).
    Az ablak eltakarja a gombokat; az 'elutasítás' gombja a nyitó nézetben rejtett,
    ezért a Cookiebot saját API-ján adjuk meg ugyanezt. A döntés a contextben megmarad.
    Emellett a 60 percenként felugró „Emlékeztető” (felelős játék) ablakot is bezárja a
    „Tovább játszom” gombbal — különben az ablak eltakarja az odds-gombot és a szelvény
    nem nyílik meg. A frissített Részvételi Szabályzat ablakát elfogadja (_accept_terms),
    a reklámablakokat bezárja (_close_popups)."""
    _kampanyablak_elrejt(page)       # elsőként: a lenti kattintások ne ebbe menjenek
    _accept_terms(page)
    _close_popups(page)
    try:
        cont = page.get_by_role("button", name=re.compile(r"Tovább játszom", re.I))
        if cont.count() > 0 and cont.first.is_visible():
            human_click(page, cont.first)
            page.wait_for_timeout(1000)
            log("  Vegas emlékeztető ablak bezárva (Tovább játszom)")
    except Exception as e:
        log(f"  Vegas emlékeztető bezárása sikertelen: {e}")
    _cookie_consent(page)


# ── Session megtartása + kézi belépés (2026-11-11) ────────────────────────────
# A belépő-űrlapon Cloudflare „Igazolja, hogy Ön ember” ellenőrzés van; a program
# ehhez NEM nyúl. A belépést a felhasználó végzi el kézzel (Vegas belépés gomb →
# vegas_login_manual.py, sima Chrome-ban), a motor a mentett sessiont használja,
# és belépve rendszeresen frissíti.

class VegasManualLoginNeeded(RuntimeError):
    """A Vegas belépéshez emberi ellenőrzés kell — újrapróbálkozásnak nincs értelme."""


MANUAL_LOGIN_MSG = ("Vegas: kézi belépés kell (Cloudflare-ellenőrzés) — "
                    "kattints a „Vegas belépés” gombra")
_MANUAL_NOTIFIED = [0.0]
_SESSION_APPLIED = [0.0]   # a contextbe utoljára betöltött sessionfájl mtime-ja


def belepve_lattuk() -> None:
    """A fiók belépve látszott: a következő kiléptetésről megint azonnal szóljunk (ne
    várja ki az óránkénti korlátot)."""
    _MANUAL_NOTIFIED[0] = 0.0


def session_mtime() -> float:
    try:
        return VEGAS_SESSION_JSON.stat().st_mtime
    except OSError:
        return 0.0


# ── Vegas a VALÓDI Chrome-ban (a dashboard v3.1.5 mintájára, 2026-11-14) ──────────
# Eddig a kézi belépés a sima Chrome-ban történt, a motor viszont a saját headless
# Chromiumjába másolta át a sütiket. A Cloudflare engedélye a valódi Chrome-hoz
# kötődik, így a headless fülön a session rendre elveszett (néhány perc – ~1 óra).
# Most a motor a Vegas-fület abban a Chrome-ban (saját profil, CDP) vezérli,
# amelyikben a felhasználó belépett: nincs session-másolás. Ha a Chrome nem
# indítható, a régi headless út a tartalék.
REAL_CHROME = True
CDP_PORT = 9335                      # a dashboardé 9334 — a kettő egy gépen is megfér
PROFILE_DIR = APP_DIR / "vegas_chrome_profile"
VEGAS_URL = "https://vegas.hu/sports"
CHROME_CANDIDATES = [
    Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Google/Chrome/Application/chrome.exe",
    Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Google/Chrome/Application/chrome.exe",
    Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
]


def find_chrome() -> Path | None:
    return next((p for p in CHROME_CANDIDATES if p.is_file()), None)


def chrome_flags() -> list[str]:
    # A takart ablak se lassuljon le: a Vegas-oldal időzítői (token-frissítés) és a
    # motor olvasásai így akkor is mennek, ha más ablak van elöl.
    return [f"--user-data-dir={PROFILE_DIR}",
            f"--remote-debugging-port={CDP_PORT}",
            "--no-first-run", "--no-default-browser-check",
            "--disable-background-timer-throttling",
            "--disable-renderer-backgrounding",
            "--disable-backgrounding-occluded-windows"]


def set_window(page, visible: bool) -> None:
    """A Vegas-Chrome ablaka a képernyőre (kézi belépéshez) vagy a képernyőn kívülre
    (a motor munkája alatt ne legyen útban). NEM kicsinyítjük le: a lekicsinyített
    ablakban a képernyőkép/kattintás elakadhat, a képernyőn kívüliben nem."""
    try:
        cs = page.context.new_cdp_session(page)
        win = cs.send("Browser.getWindowForTarget")["windowId"]
        cs.send("Browser.setWindowBounds", {"windowId": win, "bounds": {"windowState": "normal"}})
        bounds = ({"left": 80, "top": 40, "width": 1400, "height": 950} if visible else
                  {"left": -32000, "top": -32000, "width": 1800, "height": 1000})
        cs.send("Browser.setWindowBounds", {"windowId": win, "bounds": bounds})
        if visible:
            page.bring_to_front()
        cs.detach()
    except Exception as e:
        log(f"  Vegas-ablak {'előhozása' if visible else 'elrejtése'} sikertelen: {e}")


def cdp_alive() -> bool:
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{CDP_PORT}/json/version", timeout=3).read()
        return True
    except Exception:
        return False


def chrome_start(wait_s: int = 25) -> bool:
    """A Vegas-Chrome elindítása (ha még nem fut). True, ha a CDP elérhető.

    A `cmd /c start` miatt a Chrome NEM a BetPlacer gyereke: a BetPlacer leállítása
    nem zárja be, így a belépett session megmarad."""
    if cdp_alive():
        return True
    chrome = find_chrome()
    if chrome is None:
        log("  Vegas: nincs telepített Google Chrome — headless tartalék")
        return False
    PROFILE_DIR.mkdir(exist_ok=True)
    log("Vegas: a Vegas-Chrome indítása...")
    subprocess.Popen(["cmd", "/c", "start", "", str(chrome), *chrome_flags(), VEGAS_URL],
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    deadline = time.time() + wait_s
    while time.time() < deadline:
        if cdp_alive():
            return True
        time.sleep(1)
    log("  Vegas-Chrome nem indult el időben — headless tartalék")
    return False


def keepalive(page) -> None:
    """Felhasználói aktivitás (egérmozgás + kis görgetés) a Vegas-oldalon.

    2026-11-11: a Vegas ~30 perc inaktivitás után kiléptet — a szerverkérések nem
    számítanak aktivitásnak, az oldal a böngészős bevitelt figyeli."""
    try:
        for _ in range(3):
            page.mouse.move(random.randint(400, 1400), random.randint(250, 800),
                            steps=random.randint(8, 20))
            page.wait_for_timeout(random.randint(150, 400))
        dy = random.randint(120, 300)
        page.mouse.wheel(0, dy)
        page.wait_for_timeout(random.randint(300, 700))
        page.mouse.wheel(0, -dy)
        page.wait_for_timeout(500)
    except Exception:
        pass


# A sessionStorage-ot a Playwright storage_state NEM menti. E nélkül a headless
# motor a Vegas-tokent nem tudta megújítani, és ~60 perccel a kézi belépés után
# kiléptette a Vegas. Ezért külön fájlba mentjük, és a headless fülre visszatöltjük
# (a valódi Chrome-ban a Vegas maga kezeli).
VEGAS_SS_JSON = APP_DIR / "vegas_session_storage.json"
_VEGAS_ORIGIN = "https://vegas.hu"


def save_session_storage(page) -> int:
    """A fül sessionStorage-a a VEGAS_SS_JSON-ba. Az elemszám, vagy -1 hibánál."""
    try:
        if page.evaluate("() => location.origin") != _VEGAS_ORIGIN:
            return -1
        items = page.evaluate("() => Object.entries(sessionStorage)")
        if not items:
            return 0                  # üres fülről ne írjuk felül a jót
        titoktar.fajl_ir(VEGAS_SS_JSON, json.dumps(items).encode("utf-8"))
        return len(items)
    except Exception as e:
        log(f"  Vegas sessionStorage mentése sikertelen: {e}")
        return -1


def _load_ss() -> list:
    try:
        items = json.loads(titoktar.fajl_olvas(VEGAS_SS_JSON))
        return items if isinstance(items, list) else []
    except (OSError, ValueError):
        return []


def install_session_storage(page) -> None:
    """Headless fülre: minden betöltéskor, az oldal saját scriptjei ELŐTT pótolja a
    mentett sessionStorage-elemeket (csak a hiányzókat)."""
    items = _load_ss()
    if not items:
        return
    page.add_init_script(script="""(([origin, items]) => {
        if (location.origin !== origin) return;
        try { for (const [k, v] of items)
                  if (sessionStorage.getItem(k) === null) sessionStorage.setItem(k, v);
        } catch (e) {}
    })(%s)""" % json.dumps([_VEGAS_ORIGIN, items]))


def save_session(page) -> None:
    """A context sütijei + localStorage-a a sessionfájlba (atomi csere)."""
    try:
        save_session_storage(page)       # előbb: a session-fájl mtime-ja a jel
        state = page.context.storage_state()
        titoktar.fajl_ir(VEGAS_SESSION_JSON, json.dumps(state).encode("utf-8"))
        _SESSION_APPLIED[0] = session_mtime()
    except Exception as e:
        log(f"  Vegas session mentése sikertelen: {e}")


def _apply_session_file(page) -> bool:
    """Frissebb (pl. kézi belépésből származó) sessionfájl betöltése a meglévő
    contextbe. True, ha betöltött valamit — utána újra kell tölteni az oldalt."""
    mtime = session_mtime()
    if not mtime or mtime <= _SESSION_APPLIED[0]:
        return False
    try:
        state = json.loads(titoktar.fajl_olvas(VEGAS_SESSION_JSON))
        page.context.add_cookies(state.get("cookies", []))
        origin = page.evaluate("() => location.origin")
        for o in state.get("origins", []):
            if o.get("origin") == origin:
                page.evaluate("""(items) => { for (const it of items)
                                     localStorage.setItem(it.name, it.value); }""",
                              o.get("localStorage", []))
        if origin == _VEGAS_ORIGIN:
            # a kézi belépés friss sessionStorage-a
            page.evaluate("""(items) => { for (const [k, v] of items)
                                 sessionStorage.setItem(k, v); }""", _load_ss())
        _SESSION_APPLIED[0] = mtime
        log("  Vegas: frissebb mentett session betöltve (kézi belépésből)")
        return True
    except Exception as e:
        log(f"  Vegas sessionfájl betöltése sikertelen: {e}")
        return False


def _human_check_pending(page, wait_ms: int = 4000) -> bool:
    """True, ha az űrlapon Cloudflare emberi ellenőrzés van, és magától (a program
    beavatkozása nélkül) nem engedett át. A widgethez a program nem nyúl."""
    def present():
        try:
            if any("challenges.cloudflare.com" in (f.url or "") for f in page.frames):
                return True
            return page.locator("input[name='cf-turnstile-response']").count() > 0
        except Exception:
            return False

    def passed():
        try:
            return page.evaluate("""() => [...document.querySelectorAll(
                    'input[name="cf-turnstile-response"]')].some(i => i.value)""")
        except Exception:
            return False

    page.wait_for_timeout(wait_ms)
    if not present():
        return False
    for _ in range(10):
        if passed():
            return False
        page.wait_for_timeout(1000)
    return True


def _login_once(page, username: str, password: str):
    log("Vegas: navigálás a belépéshez...")
    page.goto(VEGAS_LOGIN_URL, wait_until="domcontentloaded", timeout=PAGE_GOTO_TIMEOUT)
    page.wait_for_timeout(3000)
    if _apply_session_file(page):
        page.reload(wait_until="domcontentloaded", timeout=PAGE_GOTO_TIMEOUT)
        page.wait_for_timeout(3000)
    _cookie_consent(page, wait_ms=10000)   # a süti-döntés MÉG az űrlap előtt
    _dismiss_cookie(page)
    if is_logged_in(page):
        return
    # Új fejléc (2026-11-05): a ?modal=login már nem nyitja meg az űrlapot, a
    # fejléc „Bejelentkezés” gombjára kell kattintani; a mező neve username lett.
    user_sel = "input[name='username'], input[name='email']"
    try:
        if page.locator(f"{user_sel} >> visible=true").count() == 0:
            login_btn = page.locator("[data-qid='nav-login-btn'] >> visible=true")
            if login_btn.count() > 0:
                human_click(page, login_btn.first)
        page.wait_for_selector(f"{user_sel} >> visible=true", timeout=15000)
    except PWTimeout:
        screenshot(page, "vegas_login_form_timeout")
        raise RuntimeError("Vegas: a belépő-űrlap nem jelent meg.")
    _cookie_consent(page)                  # ha közben mégis felugrott
    if page.locator(f"{user_sel} >> visible=true").count() == 0:
        screenshot(page, "vegas_login_form_eltunt")
        raise RuntimeError("Vegas: a belépő-űrlapot egy felugró ablak bezárta.")
    if _human_check_pending(page):
        screenshot(page, "vegas_emberi_ellenorzes")
        raise VegasManualLoginNeeded(MANUAL_LOGIN_MSG)

    for sel, value in ((f"{user_sel} >> visible=true", username),
                       ("input[name='password'] >> visible=true", password)):
        human_click(page, page.locator(sel).first)
        page.keyboard.press("Control+A")
        page.keyboard.press("Delete")
        page.keyboard.type(value, delay=random.randint(60, 130))
        time.sleep(_rand_ms(400, 800))
    log("  e-mail és jelszó megadva")

    submit = page.locator("button.btn-action:has-text('Bejelentkezés') >> visible=true")
    if submit.count() == 0:
        submit = page.locator("button[class*='login__button'] >> visible=true")
    if submit.count() == 0:
        screenshot(page, "vegas_login_gomb_nincs")
        raise RuntimeError("Vegas: a belépés gomb nem látszik (eltakarja egy ablak?)")
    human_click(page, submit.first)
    log("  login elküldve, várakozás...")
    page.wait_for_timeout(5000)
    _kampanyablak_elrejt(page)
    if _accept_terms(page):          # a szabályzat-ablak a belépés után ugrik fel
        page.wait_for_timeout(2000)
    _close_popups(page)              # a reklámablak is
    screenshot(page, "vegas_login_utan")


def ensure_logged_in(page, username: str, password: str, max_retries: int = 3):
    for attempt in range(1, max_retries + 1):
        log(f"Vegas bejelentkezési kísérlet {attempt}/{max_retries}...")
        try:
            _login_once(page, username, password)
        except VegasManualLoginNeeded as e:
            log(f"  {e}")
            if time.time() - _MANUAL_NOTIFIED[0] > 3600:
                _MANUAL_NOTIFIED[0] = time.time()
                _notify("⚠️ Vegas: a belépéshez emberi ellenőrzés (Cloudflare) kell, a "
                        "BetPlacer nem tud belépni. Addig a Vegas-tippek kimaradnak. "
                        "Lépj be kézzel: BetPlacer → Vegas belépés. "
                        "Utána a program magától folytatja.")
            raise
        except Exception as e:
            log(f"  login hiba: {e}")
        page.wait_for_timeout(2000)
        if is_logged_in(page):
            log("Vegas: bejelentkezés sikeres.")
            _accept_terms_updated(page)
            screenshot(page, "vegas_bejelentkezve")
            save_session(page)
            _MANUAL_NOTIFIED[0] = 0.0
            return
    screenshot(page, "vegas_login_vegul_sikertelen")
    raise RuntimeError(f"Vegas bejelentkezés {max_retries} kísérlet után is sikertelen.")


# ══════════════════════════════════════════════════════════════════════════════
# Szelvény
# ══════════════════════════════════════════════════════════════════════════════

def _slip_text(page) -> str:
    try:
        return page.locator("div[class*='BetSlipContainer']").first.inner_text(timeout=1500)
    except Exception:
        return ""


# Keskeny ablakban (kb. 1300 képpont alatt) a Vegas a szelvényt nem oldalt nyitja ki,
# hanem a jobb alsó sarokba csukja: „1 FOGADÓSZELVÉNY” jelvény, tét-mező nélkül.
# A dashboard BetPlacerben 2026-12-05-én emiatt jött minden tippre „szelvény nem
# jelent meg” (v3.2.14) — kisebb laptop-képernyőn ugyanez történne.
_SLIP_BADGE_SEL = "[class*='OverlayWidgetContainer'] [class*='BetSlipHeaderContainer']"


def _expand_slip(page) -> bool:
    """Az összecsukott (jelvénnyé zsugorodott) szelvény kinyitása. True, ha kattintott."""
    try:
        if page.locator(f"{_STAKE_SEL} >> visible=true").count() > 0:
            return False                                  # már nyitva van
        badge = page.locator(f"{_SLIP_BADGE_SEL} >> visible=true").first
        if badge.count() == 0:
            return False
        human_click(page, badge)
        page.wait_for_timeout(1500)
        log("  összecsukott szelvény kinyitva (keskeny ablak)")
        return True
    except Exception as e:
        log(f"  szelvény kinyitása nem sikerült: {e}")
        return False


def _wait_stake(page, timeout_ms: int = 12000) -> bool:
    """Megvárja a szelvény tét-mezőjét; ha a szelvény összecsukva jelent meg, kinyitja."""
    deadline = time.monotonic() + timeout_ms / 1000
    opened = 0
    while time.monotonic() < deadline:
        if page.locator(f"{_STAKE_SEL} >> visible=true").count() > 0:
            return True
        if opened < 2 and _expand_slip(page):
            opened += 1
            continue
        page.wait_for_timeout(400)
    return page.locator(f"{_STAKE_SEL} >> visible=true").count() > 0


def _odds_kattintas(page, odd_id) -> bool:
    """Megnyomja az odds-gombot. True, ha megjelent a szelvény.

    Ha közben ugrott fel kampányablak, az elnyelte a kattintást → elrejtés után még egy.
    (Ha mégis célba ért volna az első, a második csak leveszi a kijelölést: dupla fogadás
    nem lehet belőle, a Fogadok gombot itt még nem nyomtuk meg.)"""
    gomb = page.locator(f"[data-fbp-odd='{odd_id}']").first
    _close_popups(page)
    human_click(page, gomb)
    if _wait_stake(page, 5000):
        return True
    if _kampanyablak_elrejt(page):
        human_click(page, gomb)
    return _wait_stake(page)


# Mi van a gomb közepén: „semmi”, vagy az azt takaró elem és a szülei (címke, azonosító, osztály)
_TAKARO_JS = """g => {
  const r = g.getBoundingClientRect();
  const e = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
  if (!e) return 'a gomb a képen kívül van';
  if (g.contains(e) || e.shadowRoot?.contains(g)) return 'semmi';
  const lanc = [];
  for (let x = e; x && x !== document.body && lanc.length < 6; x = x.parentElement)
    lanc.push(x.tagName.toLowerCase() + (x.id ? '#' + x.id : '')
              + (x.getAttribute('role') ? '[' + x.getAttribute('role') + ']' : '')
              + [...x.classList].slice(0, 2).map(c => '.' + c).join(''));
  return lanc.join(' < ');
}"""


def _szelveny_diagnozis(page, odd_id) -> str:
    """Mi látszik az oldalon, ha az odds-gomb megnyomása után nincs szelvény. A
    hibajelentésbe kerül: 2026-12-15-én 7 tipp bukott el így a barátok gépén, és a
    jelentésből nem derült ki, miért."""
    def probal(fn):
        try:
            return fn()
        except Exception as e:
            return f"? ({type(e).__name__})"

    ablakok = "[role='dialog'] >> visible=true"
    return " | ".join(f"{nev}: {probal(fn)}" for nev, fn in (
        ("ablak", lambda: page.evaluate("() => innerWidth + 'x' + innerHeight")),
        ("jelvény", lambda: page.locator(f"{_SLIP_BADGE_SEL} >> visible=true").count()),
        ("rejtett tét-mező", lambda: page.locator(_STAKE_SEL).count()),
        ("belépve", lambda: is_logged_in(page)),
        ("odds-gomb", lambda: page.locator(f"[data-fbp-odd='{odd_id}']").first
            .get_attribute("class", timeout=1000)),
        ("takarja", lambda: page.locator(f"[data-fbp-odd='{odd_id}']").first
            .evaluate(_TAKARO_JS, timeout=1000)),
        ("felugró ablak", lambda: " / ".join(
            " ".join(t.split())[:100] for t in page.locator(ablakok).all_inner_texts()[:3]) or "nincs"),
        ("szelvény", lambda: " ".join(_slip_text(page).split())[:200] or "üres"),
    ))


def _clear_slip(page):
    """Üres szelvénnyel indulunk — egy korábbi (pl. félbemaradt) kiválasztás ne
    kerüljön kötésbe az új tippel."""
    btn = page.locator(f"{_CLEAR_SEL} >> visible=true").first
    if btn.count() == 0 and _expand_slip(page):
        # összecsukott szelvényen maradt kiválasztás: a törlés gombja csak nyitva látszik
        btn = page.locator(f"{_CLEAR_SEL} >> visible=true").first
    if btn.count() > 0:
        human_click(page, btn)
        page.wait_for_timeout(1000)
        log("  szelvény kiürítve")


def _find_odd(page, odd_id: int) -> dict | None:
    """Megjelöli az odd-ID-hez tartozó gombot; ha a lista még nem rajzolta ki,
    lejjebb görget és újranéz."""
    for _ in range(6):
        info = page.evaluate(_MARK_ODD_JS, odd_id)
        if info:
            return info
        page.mouse.wheel(0, random.randint(500, 800))
        page.wait_for_timeout(random.randint(700, 1200))
    return None


def _detect_result(page, before: str) -> tuple[bool | None, str]:
    """A 'Fogadok' utáni állapot: (True, szöveg) siker, (False, szöveg) elutasítás,
    (None, szöveg) ha nem egyértelmű. Csak a kattintás UTÁN megjelent szövegsorokat
    nézzük — a szelvény állandó feliratai ne tűnjenek hibának (egy tévesen hibásnak
    hitt fogadás újrapróbálása dupla fogadás lenne)."""
    old_lines = set(before.splitlines())
    deadline = time.time() + 20
    text = ""
    while time.time() < deadline:
        page.wait_for_timeout(1000)
        text = _slip_text(page)
        new = "\n".join(l for l in text.splitlines() if l not in old_lines)
        if _OK_RE.search(new):
            return True, new
        if page.locator(f"{_STAKE_SEL} >> visible=true").count() == 0:
            return True, new   # a kiválasztás lekerült a szelvényről
        if _BAD_RE.search(new):
            return False, new
    return None, text


def place_tip(page, tip: ParsedTip, username: str, password: str,
              stake: int, dry_run: bool, out: dict, uj_ful=None) -> str:
    """Egy Vegas-tipp megrakása. Visszatérés: 'ok' | 'fail' | 'notfound' |
    'line_changed' (mint a Tippmixpro-motornál). `out`-ba: 'error' (rövid, állandó
    szöveg: az értesítés és a GlitchTip csoportosítása ebből megy), 'detail'
    (részletek), 'bet_ref' (szelvény ID).

    `uj_ful`: friss fület ad a régi helyett; a hiányzó szelvény utáni próba ezen megy."""
    log(f"Vegas tipp: {tip}")

    def _ok(error: str, detail: str = "") -> None:
        out["error"], out["detail"] = error, detail

    pick = tip.pick.upper()
    if tip.market != "OU" or pick not in _ODD_TYPE or tip.line is None:
        out["error"] = f"Vegas: csak gól alatt/felett támogatott ({tip.market} {tip.pick})"
        return "fail"
    if not tip.event_id:
        out["error"] = "Vegas: a tippben nincs Event ID"
        return "fail"

    # Az utolsó kísérlet kudarcának fajtája: ha a meccs / odds-gomb nem volt az oldalon,
    # "notfound" — a hívó később újrapróbálja (2026-10-10: a 6 órával előre kiadott
    # 22:58-as tipp gombja még nem volt a liga-oldalon, később elsőre ment).
    last = "fail"
    attempt, visszalepett = 0, False
    while attempt < 3:
        attempt += 1
        if attempt > 1:
            log(f"  {attempt}. kísérlet...")

        # 1. Friss piac az API-ból: létezik-e még, és a tipp vonalán áll-e.
        try:
            info = lookup(tip.event_id)
        except Exception as e:
            log(f"  Vegas API hiba: {e}")
            _ok("a Vegas kínálata nem kérdezhető le", str(e))
            time.sleep(_rand_ms(2000, 4000))
            continue
        if info is None:
            out["error"] = "a meccs nincs kiírva a Vegason (még nem / már nem)"
            log(f"  {out['error']}")
            return "notfound"
        if info["line"] is None:
            out["error"] = "nincs gól alatt/felett piac a meccsen"
            log(f"  {out['error']}")
            return "fail"
        if float(info["line"]) != float(tip.line):
            log(f"  LINE ELMOZDULT: tipp {tip.line} -> piacon {info['line']} — kihagyva")
            return "line_changed"
        odd = info.get(pick)
        if not odd or odd.get("oddStatus"):
            log("  a piac most felfüggesztve — újrapróbálás")
            _ok("a piac fel van függesztve")
            page.wait_for_timeout(random.randint(8000, 15000))
            continue

        # 2. A meccs oldala, bejelentkezés-ellenőrzéssel.
        url = VEGAS_EVENT_URL.format(event_id=tip.event_id)
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=PAGE_GOTO_TIMEOUT)
            try:
                page.wait_for_selector("button[class*='OddBoxButton']", timeout=12000)
            except Exception:
                # 2026-10-21: az „Emlékeztető” ablak blokkolta az oldal betöltését —
                # előbb bezárjuk, és csak utána várunk újra.
                _dismiss_cookie(page)
                page.wait_for_selector("button[class*='OddBoxButton']", timeout=30000)
        except Exception as e:
            log(f"  navigáció hiba: {e}")
            screenshot(page, f"vegas_nav_hiba_{attempt}")
            _ok("a meccs oldala nem töltött be", str(e))
            last = "fail"
            continue
        page.wait_for_timeout(random.randint(1500, 3000))
        _dismiss_cookie(page)
        if not is_logged_in(page):
            log("  Vegas session kiesett — újra bejelentkezés...")
            _ok("a Vegas megrakás közben kiléptetett")
            ensure_logged_in(page, username, password)
            last = "fail"
            if not visszalepett:         # a visszalépés ne vegyen el egyet a három próbából
                visszalepett = True
                attempt -= 1
            continue

        # 3. Tiszta szelvény, majd az odds-gomb (odd-ID alapján).
        _dismiss_cookie(page)
        _clear_slip(page)
        found = _find_odd(page, odd["id"])
        if not found:
            log(f"  odds-gomb nem található az oldalon (odd {odd['id']})")
            screenshot(page, f"vegas_odds_nem_talalt_{attempt}")
            _ok("az odds-gomb nem található a Vegas liga-oldalán")
            last = "notfound"
            continue
        last = "fail"
        log(f"  O/U {tip.line} {pick} ({found['name']} @ {found['price']}) → kattintás")

        # 4. Szelvény: pontosan egy kiválasztás, tét beírása.
        if not _odds_kattintas(page, odd["id"]):
            log("  szelvény nem jelent meg")
            screenshot(page, f"vegas_szelveny_nincs_{attempt}")
            _ok("a szelvény nem jelent meg az odds-gomb megnyomása után",
                _szelveny_diagnozis(page, odd["id"]))
            log(f"  {out['detail']}")
            if uj_ful and attempt < 3:
                page = uj_ful()
            continue
        n_sel = page.locator(f"{_STAKE_SEL} >> visible=true").count()
        if n_sel != 1:
            log(f"  a szelvényen {n_sel} kiválasztás van — kiürítés és újra")
            _ok("több kiválasztás a szelvényen", f"{n_sel} kiválasztás")
            _clear_slip(page)
            continue

        inp = page.locator(f"{_STAKE_SEL} >> visible=true").first
        _kampanyablak_elrejt(page)       # a tét ne egy közben felugró ablakba menjen
        human_click(page, inp)
        page.keyboard.press("Control+A")
        page.keyboard.press("Delete")
        page.wait_for_timeout(200)
        page.keyboard.type(str(stake), delay=random.randint(60, 100))
        page.wait_for_timeout(random.randint(600, 1200))
        log(f"  tét beírva: {stake} Ft")
        screenshot(page, "vegas_fogadas_elott")

        if dry_run:
            log("  [DRY RUN] fogadás kihagyva")
            _clear_slip(page)
            return "ok"

        # 5. Fogadok + eredmény.
        fogad = page.locator(f"{_PLACE_SEL} >> visible=true").first
        if fogad.count() == 0:
            log("  Fogadok gomb nem található!")
            screenshot(page, "vegas_fogad_gomb_nincs")
            _ok("a Fogadok gomb nem található")
            continue
        _dismiss_cookie(page)
        before = _slip_text(page)
        log("  Fogadok gomb kattintás")
        human_click(page, fogad)
        ok, text = _detect_result(page, before)
        screenshot(page, "vegas_fogadas_utan")
        short = " ".join(text.split())[:200]
        if ok is False:
            log(f"  Vegas elutasította: {short}")
            _ok(f"a Vegas elutasította: {short}")
            _clear_slip(page)
            return "fail"
        if ok is None:
            # Nem egyértelmű — újrapróbálni nem szabad (dupla fogadás veszélye).
            log(f"  eredmény nem egyértelmű, megrakottnak vesszük: {short}")
            out["bet_ref"] = "nem egyértelmű — ellenőrizd a Vegason!"
        else:
            m = re.search(r"\bID\s*(\d{6,})", text)
            if m:
                out["bet_ref"] = m.group(1)
            log(f"  fogadás sikeresen leadva (szelvény ID: {out.get('bet_ref', '?')})")
        return "ok"

    log(f"  3 kísérlet után sem sikerült: {tip}")
    if last == "fail":
        out["error"] = f"3 kísérlet után sem: {out.get('error') or 'ismeretlen ok'}"
    return last


# ══════════════════════════════════════════════════════════════════════════════
# Real Event — valódi foci / kézi / kosár meccsek (a dashboard BetPlacer mintájára)
# ══════════════════════════════════════════════════════════════════════════════
# A tipp az Altenar event-ID-t és odd-ID-t hordozza. A meccsoldal az azonosítókból
# nyílik (sport-ID + event-ID), a gombot az odd-ID alapján keressük. A csukott piacot
# a fejlécére kattintva nyitjuk ki (emberi egérmozgással).

_DETAILS_URL = "https://hu-sb2frontend-altenar2.biahosted.com/api/widget/GetEventDetails"
_REAL_EVENT_URL = "https://vegas.hu/sports?page=event&sportId={sport_id}&eventId={event_id}"
_AKTIV = 0                 # oddStatus: 0 = fogadható
# Ennyivel eshet legfeljebb az odds a tippben közölthöz képest (a fair ár nincs az
# üzenetben; az edge-küszöb 5% EV, így kis esés még value marad).
REAL_ODDS_TOLERANCE = 0.03

_EXPAND_MARKET_JS = """(nev) => {
  function* walk(r){ for (const e of r.querySelectorAll('*')) { yield e; if (e.shadowRoot) yield* walk(e.shadowRoot); } }
  for (const h of walk(document)) {
    const c = (h.className || '').toString();
    if (/EventDetailsMarketHeader-/.test(c) && (h.innerText || '').split('\\n')[0].trim() === nev) {
      h.scrollIntoView({block: 'center'}); h.setAttribute('data-fbp-market', '1'); return true;
    }
  }
  return false;
}"""


# A meccsoldal fülei (Népszerű, Büntető lapok, Szögletrúgások…) — a nevük az API
# marketGroups[].name-je. Megjelöljük, a kattintás human_click-kel megy.
_MARK_TAB_JS = """(nev) => {
  function* walk(r){ for (const e of r.querySelectorAll('*')) { yield e; if (e.shadowRoot) yield* walk(e.shadowRoot); } }
  for (const b of walk(document)) {
    if (b.tagName === 'BUTTON' && /EventDetailsTabContainer/.test(b.className)
        && (b.innerText || '').trim() === nev) {
      b.scrollIntoView({block: 'center', inline: 'center'}); b.setAttribute('data-fbp-tab', nev); return true;
    }
  }
  return false;
}"""


def _market_tabs(raw: dict, market_id) -> list[str]:
    """A piacot tartalmazó fülek nevei, ahol a gombot keresni lehet (a Népszerű
    kivételével, ott már kerestük), végül az „Összes”. Csak a sima (type 0) fülek:
    a Fogadáskészítő (type 3) kattintása kötésbe tenné a kimenetelt.
    2026-12-07: a lapos piacok (Büntetőlapok száma) nem a Népszerű fülön vannak,
    így a tipp „odds-gomb nem található”-val rendre elbukott."""
    nevek = []
    for g in sorted(raw.get("marketGroups") or [], key=lambda g: g.get("sortOrder") or 0):
        nev = (g.get("name") or "").strip()
        if (g.get("type") == 0 and nev and nev != "Népszerű" and market_id is not None
                and market_id in (g.get("marketIds") or [])):
            nevek.append(nev)
    return nevek + ["Összes"]


def _find_on_tabs(page, oid: int, piacnev: str | None, fulek: list[str]) -> dict | None:
    """A gomb keresése a piac füleit sorra véve (csukott piacot kinyitva)."""
    for nev in fulek:
        try:
            if not page.evaluate(_MARK_TAB_JS, nev):
                continue
            page.wait_for_timeout(random.randint(300, 700))
            human_click(page, page.locator(f"[data-fbp-tab='{nev}']").first)
            page.wait_for_timeout(random.randint(1500, 2500))
        except Exception as e:
            log(f"  fül-váltás hiba ({nev}): {e}")
            continue
        found = page.evaluate(_MARK_ODD_JS, oid)
        if not found and piacnev and page.evaluate(_EXPAND_MARKET_JS, piacnev):
            page.wait_for_timeout(random.randint(400, 900))
            human_click(page, page.locator("[data-fbp-market='1']").first)
            page.wait_for_timeout(random.randint(1000, 1800))
        found = found or _find_odd(page, oid)
        if found:
            log(f"  a kimenetel a(z) '{nev}' fülön")
            return found
    return None


def _event_details(event_id: str) -> dict:
    _API_PARAMS["timezoneOffset"] = _tz_offset()
    p = {k: v for k, v in _API_PARAMS.items() if k not in ("eventType", "sportId")}
    p["eventId"] = event_id
    return _api_get(f"{_DETAILS_URL}?{urllib.parse.urlencode(p)}")


def _real_event_url(raw: dict, event_id) -> str | None:
    """A Real Event meccs oldala az API-válasz azonosítóiból (sport-ID + event-ID).
    None, ha a válasz nem erre az event-ID-re szól, vagy nincs benne a sport azonosítója.

    2026-12-05: a korábbi út a csapatnevekből képzett címet a vegas.hu
    /altenarSEO/resolve végpontjával igazolta — a végpont megszűnt (HTML-t ad JSON
    helyett), így minden Real Event tipp „a meccsoldal címe nem azonosítható” hibával
    elbukott. A jó meccset az azonosítók biztosítják: az oldal az event-ID-re nyílik,
    a gombot az odd-ID alapján keressük (más meccs oldalán nincs meg)."""
    try:
        if int(raw["id"]) != int(event_id):
            return None
        return _REAL_EVENT_URL.format(sport_id=int(raw["sport"]["id"]), event_id=int(event_id))
    except (KeyError, TypeError, ValueError):
        return None


def place_real_tip(page, tip, username: str, password: str,
                   stake: int, dry_run: bool, out: dict, uj_ful=None) -> str:
    """Real Event tipp a Vegason. 'ok' | 'fail' | 'skipped' (odds esett / levették).
    `out` és `uj_ful`: mint a place_tip-nél."""
    eid, oid = int(tip.event_id), int(tip.odds_id)
    log(f"Real Event (Vegas) tipp: {tip}")

    def _ok(error: str, detail: str = "") -> None:
        out["error"], out["detail"] = error, detail

    attempt, visszalepett = 0, False
    while attempt < 3:
        attempt += 1
        if attempt > 1:
            log(f"  {attempt}. kísérlet...")
        try:
            raw = _event_details(eid)
        except Exception as e:
            log(f"  Vegas API hiba: {e}")
            _ok("a Vegas kínálata nem kérdezhető le", str(e))
            time.sleep(_rand_ms(2000, 4000))
            continue
        odd = next((o for o in raw.get("odds", []) if o.get("id") == oid), None)
        if odd is None:
            out["error"] = "a kimenetel már nincs kiírva (levették / elkezdődött)"
            log(f"  {out['error']}")
            return "skipped"
        if odd.get("oddStatus") != _AKTIV or not odd.get("price"):
            log("  a kimenetel most felfüggesztve — újrapróbálás")
            _ok("a kimenetel fel van függesztve")
            page.wait_for_timeout(random.randint(8000, 15000))
            continue
        price = float(odd["price"])
        if price < float(tip.odds) * (1 - REAL_ODDS_TOLERANCE):
            out["error"] = (f"ODDS ESETT: tipp {tip.odds} → most {price:.2f} — "
                            f"fogadás kihagyva")
            log(f"  {out['error']}")
            return "skipped"
        piac = next((m for m in raw.get("markets", [])
                     if oid in [i for sor in (m.get("desktopOddIds") or []) for i in sor]
                     or oid in (m.get("oddIds") or [])), None) or {}
        piacnev = piac.get("name")

        url = _real_event_url(raw, eid)
        if not url:
            out["error"] = "a meccs azonosítója hiányzik az API-válaszból"
            log(f"  {out['error']}")
            return "fail"
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=PAGE_GOTO_TIMEOUT)
            try:
                page.wait_for_selector("button[class*='OddBoxButton']", timeout=12000)
            except Exception:
                _dismiss_cookie(page)   # „Emlékeztető” ablak blokkolhatja a betöltést
                page.wait_for_selector("button[class*='OddBoxButton']", timeout=30000)
        except Exception as e:
            log(f"  navigáció hiba: {e}")
            screenshot(page, f"real_vegas_nav_hiba_{attempt}")
            _ok("a meccs oldala nem töltött be", str(e))
            continue
        page.wait_for_timeout(random.randint(1500, 3000))
        _dismiss_cookie(page)
        if not is_logged_in(page):
            log("  Vegas session kiesett — újra bejelentkezés...")
            _ok("a Vegas megrakás közben kiléptetett")
            ensure_logged_in(page, username, password)
            if not visszalepett:         # a visszalépés ne vegyen el egyet a három próbából
                visszalepett = True
                attempt -= 1
            continue

        _clear_slip(page)
        found = page.evaluate(_MARK_ODD_JS, oid)
        if not found and piacnev and page.evaluate(_EXPAND_MARKET_JS, piacnev):
            page.wait_for_timeout(random.randint(400, 900))
            human_click(page, page.locator("[data-fbp-market='1']").first)
            log(f"  piac kinyitva: {piacnev}")
            page.wait_for_timeout(random.randint(1000, 1800))
            found = _find_odd(page, oid)
        if not found:
            # a piac nem a Népszerű fülön van (pl. lapok, szögletek) → a saját fülén
            found = _find_on_tabs(page, oid, piacnev, _market_tabs(raw, piac.get("id")))
        if not found:
            _ok("a kimenetel gombja nem található a meccsoldalon", f"piac: {piacnev}")
            log(f"  odds-gomb nem található az oldalon (odd {oid}, piac {piacnev})")
            screenshot(page, f"real_vegas_odds_nem_talalt_{attempt}")
            continue
        log(f"  {tip.piac} — {found['name']} @ {found['price']} → kattintás")

        if not _odds_kattintas(page, oid):
            log("  szelvény nem jelent meg")
            screenshot(page, f"real_vegas_szelveny_nincs_{attempt}")
            _ok("a szelvény nem jelent meg az odds-gomb megnyomása után",
                _szelveny_diagnozis(page, oid))
            log(f"  {out['detail']}")
            if uj_ful and attempt < 3:
                page = uj_ful()
            continue
        if page.locator(f"{_STAKE_SEL} >> visible=true").count() != 1:
            log("  a szelvényen nem pontosan egy kiválasztás van — kiürítés és újra")
            _ok("több kiválasztás a szelvényen")
            _clear_slip(page)
            continue
        inp = page.locator(f"{_STAKE_SEL} >> visible=true").first
        _kampanyablak_elrejt(page)       # a tét ne egy közben felugró ablakba menjen
        human_click(page, inp)
        page.keyboard.press("Control+A")
        page.keyboard.press("Delete")
        page.wait_for_timeout(200)
        page.keyboard.type(str(stake), delay=random.randint(60, 100))
        page.wait_for_timeout(random.randint(600, 1200))
        log(f"  tét beírva: {stake} Ft")
        screenshot(page, "real_vegas_fogadas_elott")
        if dry_run:
            log("  [DRY RUN] fogadás kihagyva")
            _clear_slip(page)
            return "ok"
        fogad = page.locator(f"{_PLACE_SEL} >> visible=true").first
        if fogad.count() == 0:
            log("  Fogadok gomb nem található!")
            screenshot(page, "real_vegas_fogad_gomb_nincs")
            _ok("a Fogadok gomb nem található")
            continue
        _dismiss_cookie(page)
        before = _slip_text(page)
        log("  Fogadok gomb kattintás")
        human_click(page, fogad)
        ok, text = _detect_result(page, before)
        screenshot(page, "real_vegas_fogadas_utan")
        short = " ".join(text.split())[:200]
        if ok is False:
            _ok(f"a Vegas elutasította: {short}")
            log(f"  {out['error']}")
            _clear_slip(page)
            return "fail"
        if ok is None:
            log(f"  eredmény nem egyértelmű, megrakottnak vesszük: {short}")
            out["bet_ref"] = "nem egyértelmű — ellenőrizd a Vegason!"
        else:
            m = re.search(r"\bID\s*(\d{6,})", text)
            if m:
                out["bet_ref"] = m.group(1)
            log(f"  fogadás sikeresen leadva (szelvény ID: {out.get('bet_ref', '?')})")
        return "ok"
    log(f"  3 kísérlet után sem sikerült: {tip}")
    out["error"] = f"3 kísérlet után sem: {out.get('error') or 'ismeretlen ok'}"
    return "fail"


# ══════════════════════════════════════════════════════════════════════════════
# VegasEngine — ugyanaz a felület, mint a BetEngine (start / stop / place)
# ══════════════════════════════════════════════════════════════════════════════

class VegasEngine:
    def __init__(self, username: str, password: str, stake: int, dry_run: bool = False):
        self._username = username
        self._password = password
        self._stake    = stake
        self._dry_run  = dry_run
        self._pw       = None
        self._browser  = None
        self._page     = None
        self._real     = False
        self.last_error   = ""   # az utolsó sikertelen fogadás oka (értesítéshez)
        self.last_error_detail = ""   # a részletek (a hibajelentéshez)
        self.last_bet_ref = ""   # az utolsó sikeres fogadás szelvény-ID-je

    def _real_page(self):
        """Fül a valódi Vegas-Chrome-ban (meglévő vegas.hu fül, vagy új). None, ha a
        Chrome nem indítható / nem csatlakoztatható — akkor a headless út marad."""
        if not REAL_CHROME or not chrome_start():
            return None
        try:
            self._browser = self._pw.chromium.connect_over_cdp(f"http://127.0.0.1:{CDP_PORT}")
            ctx = self._browser.contexts[0]
            page = next((pg for pg in ctx.pages if "vegas.hu" in (pg.url or "")), None)
            return page or ctx.new_page()
        except Exception as e:
            log(f"  Vegas-Chrome csatlakozás sikertelen ({e}) — headless tartalék")
            self._browser = None
            return None

    def start(self):
        self._pw   = sync_playwright().__enter__()
        self._real = False
        page = self._real_page()
        if page is not None:
            log("Vegas: a fül a valódi Chrome-ban fut (CDP, képernyőn kívüli ablak)")
            set_window(page, visible=False)
            # a profil saját (friss) belépését ne írja felül egy régebbi sessionfájl
            _SESSION_APPLIED[0] = session_mtime()
            self._real = True
            self._page = page
            ensure_logged_in(self._page, self._username, self._password)
            log("VegasEngine kész (valódi Chrome).")
            return
        self._browser = self._pw.chromium.launch(headless=True, args=_LAUNCH_ARGS)
        # 2026-10-21: az Altenar Cloudflare-je 403-mal tiltja a „HeadlessChrome” UA-t
        # (a sportfogadás-modul be sem töltődik) → normál Chrome UA.
        ua = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              f"(KHTML, like Gecko) Chrome/{self._browser.version} Safari/537.36")
        extra = {}
        if session_mtime():
            # a mentett (akár kézi belépésből származó) session → nem kell belépni
            try:
                extra["storage_state"] = json.loads(titoktar.fajl_olvas(VEGAS_SESSION_JSON))
            except (OSError, ValueError) as e:
                log(f"  Vegas sessionfájl nem olvasható ({e}) — session nélkül indul")
            _SESSION_APPLIED[0] = session_mtime()
        try:
            context = self._browser.new_context(viewport=VIEWPORT, locale="hu-HU",
                                                user_agent=ua, **extra)
        except Exception as e:
            if not extra:
                raise
            log(f"  Vegas sessionfájl nem tölthető be ({e}) — session nélkül indul")
            context = self._browser.new_context(viewport=VIEWPORT, locale="hu-HU",
                                                user_agent=ua)
        self._page    = context.new_page()
        install_session_storage(self._page)
        _install_resource_blocker(self._page)
        ensure_logged_in(self._page, self._username, self._password)
        self._idle()   # az első tippig ne tartsunk nyitva élő oldalt
        log("VegasEngine kész.")

    @property
    def real(self) -> bool:
        return getattr(self, "_real", False)

    def _idle(self):
        """Tippek között: headlessben üres lapra parkol; a valódi Chrome-ban a Vegas-
        oldalon marad (az időzítői frissítik a tokent, az életjel ott mozog)."""
        if not self.real:
            _park(self._page)

    def stop(self):
        # A valódi Chrome-nál a close() csak a CDP-kapcsolatot bontja: a Chrome és
        # benne a belépés megmarad.
        try:
            if self._browser:
                self._browser.close()
        except Exception:
            pass
        try:
            if self._pw:
                self._pw.stop()
        except Exception:
            pass
        self._pw      = None
        self._page    = None
        self._browser = None

    def _uj_ful(self):
        """Friss fül a régi helyett, ugyanabban a böngészőben (a belépés megmarad).

        2026-11-24-én a dashboard egyik fülén fél órán át egyetlen odds-kattintásra sem
        jött szelvény, a fülcsere utáni első tipp viszont rögtön felment."""
        regi = self._page
        try:
            if not self.real:
                save_session_storage(regi)
            uj = regi.context.new_page()
        except Exception as e:
            log(f"  új fül nem nyitható ({e}) — marad a régi")
            return regi
        if self.real:
            set_window(uj, visible=False)
        else:
            install_session_storage(uj)
            _install_resource_blocker(uj)
        self._page = uj
        try:
            regi.close()             # két nyitott Vegas-oldal mellett a Vegas kiléptet
        except Exception as e:
            log(f"  a régi fül nem zárható be: {e}")
        log("  új fül a következő próbához")
        return uj

    def visszalep(self) -> None:
        """Visszalépés, ha a Vegas két tipp között kiléptetett. Hibát dob, ha nem
        sikerül (kézi belépésnél az ensure_logged_in már értesített)."""
        try:
            ensure_logged_in(self._page, self._username, self._password)
        finally:
            self._idle()

    def save_session(self) -> None:
        """Belépve a frissülő sütik mentése (a fiókadat-frissítés hívja)."""
        if self._page is not None and is_logged_in(self._page):
            save_session(self._page)

    def place(self, tip: ParsedTip, stake: int = None) -> str:
        """Visszatérés: 'ok' | 'fail' | 'notfound' | 'line_changed'."""
        self.last_error = self.last_error_detail = self.last_bet_ref = ""
        if self._page is None:
            self.last_error = "a böngésző nem fut"
            return "fail"
        out: dict = {}
        try:
            return place_tip(self._page, tip, self._username, self._password,
                             self._stake if stake is None else int(stake),
                             self._dry_run, out, self._uj_ful)
        except Exception as exc:
            log(f"  kivétel: {exc}")
            out["error"], out["detail"] = f"kivétel: {exc}", ""
            return "fail"
        finally:
            self.last_error   = out.get("error", "")
            self.last_error_detail = out.get("detail", "")
            self.last_bet_ref = out.get("bet_ref", "")
            self._idle()

    def place_real(self, tip, stake: int = None) -> str:
        """Real Event tipp. Visszatérés: 'ok' | 'fail' | 'skipped'."""
        self.last_error = self.last_error_detail = self.last_bet_ref = ""
        if self._page is None:
            self.last_error = "a böngésző nem fut"
            return "fail"
        out: dict = {}
        try:
            return place_real_tip(self._page, tip, self._username, self._password,
                                  self._stake if stake is None else int(stake),
                                  self._dry_run, out, self._uj_ful)
        except Exception as exc:
            log(f"  kivétel: {exc}")
            out["error"], out["detail"] = f"kivétel: {exc}", ""
            return "fail"
        finally:
            self.last_error   = out.get("error", "")
            self.last_error_detail = out.get("detail", "")
            self.last_bet_ref = out.get("bet_ref", "")
            self._idle()
