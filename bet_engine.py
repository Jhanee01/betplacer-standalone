"""
Standalone BetPlacer — fogadási motor.

Az eredeti C:\\Fifa Tipster\\bet_placer\\bet_placer.py bevált kódjára épül.
Egyetlen különbség: eseménykeresés event_id helyett csapatnév alapján történik,
mert a Telegram üzenetből nincs event_id, csak csapatnevek.
"""

import math
import random
import re
import time
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

import hibakoveto
from tip_parser import ParsedTip
from paths import APP_DIR

TIPPMIXPRO_URL  = "https://www.tippmixpro.hu"
SPORTS_LIST_URL = ("https://www.tippmixpro.hu/hu/fogadas/i/"
                   "e-sport/esports/96/e-labdarugas/121/esport")
LOGS_DIR = APP_DIR / "logs"

# Oldalbetöltés időkorlátja (ms). 30 mp lassú mobilneten kevés volt a nehéz
# listaoldalhoz (sok kép/banner/élő widget) → Page.goto Timeout → BET_FAIL.
# 60 mp-re emelve, hogy gyenge kapcsolaton is beférjen.
PAGE_GOTO_TIMEOUT = 60000

# Tétlen ("parkoló") oldal. Két fogadás között a böngésző NEM maradhat a
# tippmixpro listaoldalon: az élő oldal websocketen folyamatosan tolja az
# oddsfrissítéseket, amiket a renderer órákon át a memóriában gyűjt (a több
# száz soros meccslista DOM-ja is bent marad). about:blank-re állva a teljes
# DOM és a JS heap felszabadul. A bejelentkezés NEM esik ki: a session a
# böngésző-kontextus cookie-jaiban él, nem az oldalban.
IDLE_URL = "about:blank"

# Ennyi fogadás után friss lapot nyitunk a régi helyett. A parkolás a heap
# nagy részét visszaadja, de a renderer hosszú (többnapos) futás alatt így is
# hízik — egy új lap teljesen tiszta lappal indul.
BETS_PER_PAGE_RECYCLE = 25

# A méret-beállítás layout-kritikus: a tippmixpro szűk ablaknál más (mobil)
# elrendezést ad, amitől az odds- és szelvény-szelektorok eltűnhetnek. Ezért
# marad a széles asztali nézet.
VIEWPORT = {"width": 1800, "height": 1000}

# Chromium indítási kapcsolók. A Playwright alapból már sokat átad
# (--disable-extensions, --disable-background-networking, --disable-dev-shm-usage,
# --disable-features=... stb.), ezért CSAK azt tesszük hozzá, ami nincs benne:
#   --disable-gpu / --disable-software-rasterizer: a headless shell úgyis
#       szoftveresen rajzol, a külön GPU-folyamat felesleges (~50-80 MB).
#   --js-flags=--max-old-space-size=512: kemény plafon a V8 heapre, hogy a
#       renderer ne tudjon korlátlanul nőni. 512 MB bőven elég a listaoldalnak
#       (ennél szűkebb korlát OOM-mal megölhetné a lapot fogadás közben).
_LAUNCH_ARGS = [
    "--disable-gpu",
    "--disable-software-rasterizer",
    "--js-flags=--max-old-space-size=512",
]


def _park(page):
    """Üres lapra állítja a böngészőt, hogy tétlenül ne egye a memóriát."""
    try:
        page.goto(IDLE_URL, wait_until="domcontentloaded", timeout=15000)
    except Exception as e:
        log(f"  parkolás nem sikerült (folytatjuk): {e}")


# ══════════════════════════════════════════════════════════════════════════════
# Erőforrásszűrő — kevesebb adat, gyorsabb betöltés
# ══════════════════════════════════════════════════════════════════════════════
# A Tippmixpro listaoldal nehéz: rengeteg kép, VB-bannerek, élő widgetek,
# reklám- és követő-scriptek. Ezek lassítják a betöltést (timeout-veszély) ÉS
# eszik a mobilnetet. A kép/média/font erőforrásokat és a reklám/követő
# kéréseket eldobjuk — a működéshez (DOM, oddsok, szelvény) nem kellenek.
# A stylesheet-eket SZÁNDÉKOSAN meghagyjuk: a Playwright láthatóság-ellenőrzései
# (is_visible / bounding_box) a CSS-elrendezésre támaszkodnak.
_BLOCK_RESOURCE_TYPES = {"image", "media", "font"}
_BLOCK_URL_KEYWORDS = (
    "googletagmanager", "google-analytics", "googlesyndication",
    "doubleclick", "facebook.net", "connect.facebook", "hotjar",
    "cdn.cookielaw", "onetrust", "criteo", "adservice", "adnxs",
    "scorecardresearch", "quantserve", "taboola", "outbrain",
)


def _install_resource_blocker(page):
    """Kép/média/font + reklám/követő kérések eldobása (route-szűrő)."""
    def _route(route):
        try:
            req = route.request
            if req.resource_type in _BLOCK_RESOURCE_TYPES:
                return route.abort()
            url = req.url.lower()
            if any(k in url for k in _BLOCK_URL_KEYWORDS):
                return route.abort()
            return route.continue_()
        except Exception:
            # Bármi gond esetén inkább engedjük át a kérést, mint hogy elakadjon.
            try:
                return route.continue_()
            except Exception:
                pass
    try:
        page.route("**/*", _route)
        log("Erőforrásszűrő bekapcsolva (kép/média/font + reklám eldobva).")
    except Exception as e:
        log(f"Erőforrásszűrő nem aktiválható (folytatjuk): {e}")


# ══════════════════════════════════════════════════════════════════════════════
# Logging + screenshot
# ══════════════════════════════════════════════════════════════════════════════

def log(msg: str):
    print(f"[bet] {datetime.now().strftime('%H:%M:%S')} {msg}", flush=True)
    hibakoveto.nyom(msg, "motor")   # a következő hibajelentés előzményei közé


SCREENSHOT_LIMIT = 500   # ennyi png felett a logs mappa ürül


def screenshot(page, label: str):
    LOGS_DIR.mkdir(exist_ok=True)
    # Rotáció: ha túl sok kép gyűlt össze, töröljük az egészet.
    try:
        existing = list(LOGS_DIR.glob("*.png"))
        if len(existing) >= SCREENSHOT_LIMIT:
            for f in existing:
                try:
                    f.unlink()
                except Exception:
                    pass
            log(f"  {SCREENSHOT_LIMIT}+ screenshot — logs mappa kiürítve")
    except Exception:
        pass
    path = LOGS_DIR / f"{datetime.now().strftime('%H%M%S')}_{label}.png"
    try:
        page.screenshot(path=str(path))
        log(f"  kép → {path.name}")
        hibakoveto.kep(path.name)
    except Exception:
        pass


# ══════════════════════════════════════════════════════════════════════════════
# STEP 2 — Emberi egérmozgás  (eredeti kód)
# ══════════════════════════════════════════════════════════════════════════════

def _rand_ms(lo: int, hi: int) -> float:
    return random.uniform(lo, hi) / 1000.0


def human_click(page, locator):
    try:
        locator.scroll_into_view_if_needed(timeout=3000)
    except Exception:
        pass
    box = None
    try:
        box = locator.bounding_box(timeout=3000)
    except Exception:
        pass
    if box:
        tx = box["x"] + box["width"]  * random.uniform(0.35, 0.65)
        ty = box["y"] + box["height"] * random.uniform(0.35, 0.65)
        try:
            sx = random.uniform(tx - 300, tx + 300)
            sy = random.uniform(ty - 200, ty + 200)
        except Exception:
            sx, sy = tx - 100, ty - 50
        steps = random.randint(5, 9)
        for i in range(1, steps + 1):
            t = i / steps
            cx = sx + (tx - sx) * t + math.sin(t * math.pi) * random.uniform(-20, 20)
            cy = sy + (ty - sy) * t + math.sin(t * math.pi) * random.uniform(-15, 15)
            page.mouse.move(cx, cy)
            time.sleep(_rand_ms(15, 40))
        page.mouse.move(tx, ty)
        time.sleep(_rand_ms(300, 700))
        # Az egérmozgás alatt a lista átrendeződhet (induló meccs kiesik) — ilyenkor a
        # régi koordinátán MÁS gomb van (2026-10-02: Boca–Racing O7.5 helyett a
        # Benfica–Sporting O4.5 került fel). Újramérés; ha elmozdult, elem-alapú kattintás.
        try:
            box2 = locator.bounding_box(timeout=1500)
        except Exception:
            box2 = None
        if box2 and (box2["x"] <= tx <= box2["x"] + box2["width"]
                     and box2["y"] <= ty <= box2["y"] + box2["height"]):
            page.mouse.click(tx, ty)
        else:
            log("  [human_click] az elem elmozdult kattintás előtt — elem-alapú kattintás")
            locator.click(timeout=5000)
    else:
        locator.click(timeout=5000)
    time.sleep(_rand_ms(200, 500))


# ══════════════════════════════════════════════════════════════════════════════
# STEP 3 — Session kezelés  (eredeti kód, username/password paraméterként)
# ══════════════════════════════════════════════════════════════════════════════

def is_logged_in(page) -> bool:
    try:
        btn = page.locator("button.ButtonLogin").first
        return not (btn.count() > 0 and btn.is_visible())
    except Exception:
        return False


def _dismiss_cookie(page):
    for sel in [
        "button:has-text('ÖSSZES ELUTASÍTÁSA')",
        "button:has-text('Elfogad')",
        "button:has-text('Rendben')",
    ]:
        try:
            b = page.locator(sel).first
            if b.count() > 0 and b.is_visible():
                b.click(timeout=2000)
                log("  cookie banner elvetve")
                return
        except Exception:
            pass


def _dismiss_popup(page, frame=None) -> bool:
    """VB 2026 (és hasonló) promóciós popup bezárása. True, ha bezárt egyet.

    Nem-blokkoló: ha nincs popup, azonnal visszatér és a folyamat megy tovább.
    Több bezáró-gombot is megpróbál (X gomb, 'Bezárom' gomb).

    Nem csak belépéskor ugorhat fel: 2026-12-09-én Gabesz75-nél a meccslistán állt
    egy „BEZÁROM” popup, a human_click (egér-koordináta) arra kattintott, az odds nem
    került a szelvényre, és a szelvényen a 12:21-es fogadás nyugtája maradt — a
    szelvény-őr ezt olvasta, így este 9-ig MINDEN TippmixPro tipp elbukott. Ezért a
    listaoldalon és az odds-kattintás előtt is hívjuk (a lapon és a sport-iframe-ben)."""
    for ctx in [c for c in (page, frame) if c is not None]:
        for sel in [
            "button.ModalCloseButton",
            "button.CloseFirstAccessButton",
            "button:has-text('Bezárom')",
            "div.CmsPopup button.ModalCloseButton",
        ]:
            try:
                b = ctx.locator(sel).first
                if b.count() > 0 and b.is_visible():
                    b.click(timeout=2000)
                    log(f"  promóciós popup bezárva ({sel})")
                    page.wait_for_timeout(500)
                    return True
            except Exception:
                pass
    return False


def do_login_once(page, username: str, password: str):
    log("Navigálás a főoldalra...")
    try:
        page.goto(TIPPMIXPRO_URL, wait_until="domcontentloaded", timeout=PAGE_GOTO_TIMEOUT)
    except Exception as e:
        if "ERR_ABORTED" in str(e) or "net::" in str(e):
            log("  navigáció redirect/abort — folytatjuk")
        else:
            raise
    page.wait_for_timeout(2000)
    _dismiss_popup(page)
    _dismiss_cookie(page)

    try:
        login_btn = page.locator("button.ButtonLogin").first
        page.wait_for_selector("button.ButtonLogin", timeout=10000)
        log("  login gomb megtalálva, kattintás...")
        human_click(page, login_btn)
    except PWTimeout:
        screenshot(page, "login_gomb_timeout")
        raise RuntimeError("Login gomb nem jelent meg 10 másodpercen belül.")

    try:
        page.wait_for_selector("form.LoginContentForm", timeout=8000)
    except PWTimeout:
        screenshot(page, "login_form_timeout")
        raise RuntimeError("Login form nem jelent meg.")

    page.wait_for_timeout(500)

    user_inp = page.locator("input[name='username']").first
    user_inp.click(timeout=3000)
    page.wait_for_timeout(300)
    page.keyboard.press("Control+A")
    page.keyboard.press("Delete")
    page.keyboard.type(username, delay=random.randint(60, 120))
    log("  username megadva")
    time.sleep(_rand_ms(400, 700))

    pass_inp = page.locator("input[name='password']").first
    pass_inp.click(timeout=3000)
    page.wait_for_timeout(300)
    page.keyboard.press("Control+A")
    page.keyboard.press("Delete")
    page.keyboard.type(password, delay=random.randint(70, 130))
    log("  jelszó megadva")
    time.sleep(_rand_ms(400, 800))

    submit = page.locator("button#LoginButton-Header").first
    human_click(page, submit)
    log("  login elküldve, várakozás...")
    page.wait_for_timeout(3000)
    screenshot(page, "login_utan")


def ensure_logged_in(page, username: str, password: str, max_retries: int = 3):
    for attempt in range(1, max_retries + 1):
        log(f"Bejelentkezési kísérlet {attempt}/{max_retries}...")
        try:
            do_login_once(page, username, password)
        except Exception as e:
            log(f"  login hiba: {e}")
        page.wait_for_timeout(2000)
        if is_logged_in(page):
            log("Bejelentkezés sikeres.")
            return
        log("  session nem jött létre, várakozás 2mp...")
        page.wait_for_timeout(2000)
    screenshot(page, "login_vegul_sikertelen")
    raise RuntimeError(f"Bejelentkezés {max_retries} kísérlet után is sikertelen.")


# ══════════════════════════════════════════════════════════════════════════════
# STEP 4 — Sports oldal navigáció  (eredeti kód)
# ══════════════════════════════════════════════════════════════════════════════

def find_sports_frame(page):
    for _ in range(80):
        for fr in page.frames:
            if fr.url and "sports2.tippmixpro.hu" in fr.url:
                return fr
        page.wait_for_timeout(250)
    return None


def load_all_events(frame):
    for _ in range(12):
        try:
            btn = frame.locator("button[class*='MatchList__MainButton']").first
            if btn.count() > 0 and btn.is_visible():
                btn.click(timeout=2000)
                frame.wait_for_timeout(900)
            else:
                break
        except Exception:
            break


def navigate_to_sports(page, username: str, password: str):
    log("  navigálás az esports listára...")
    page.goto(SPORTS_LIST_URL, wait_until="domcontentloaded", timeout=PAGE_GOTO_TIMEOUT)
    page.wait_for_timeout(2000)
    if not is_logged_in(page):
        log("  session kiesett navigáció közben, újra bejelentkezés...")
        ensure_logged_in(page, username, password)
        page.goto(SPORTS_LIST_URL, wait_until="domcontentloaded", timeout=PAGE_GOTO_TIMEOUT)
        page.wait_for_timeout(2000)
    _dismiss_popup(page)


# ══════════════════════════════════════════════════════════════════════════════
# STEP 5 — Esemény keresés csapatnév alapján  (ÚJ — nincs event_id)
# ══════════════════════════════════════════════════════════════════════════════

def _team_in_text(txt_lower: str, name: str) -> bool:
    """
    Szóhatár-alapú illesztés: a 'Morocco' ne illeszkedjen pl. a 'Moroccoland'-ra,
    csökkentve a részszó miatti téves esemény-egyezést.
    A txt_lower már kisbetűs; a nevet kisbetűsítjük és regex-escape-eljük.
    """
    pat = r'(?<![0-9a-z])' + re.escape(name.lower()) + r'(?![0-9a-z])'
    return re.search(pat, txt_lower) is not None


def find_event_by_teams(frame, tip: ParsedTip):
    """
    Csapatnév alapján keresi meg az esemény konténerét.
    Próbálja teljes névvel, majd csak az ország névvel (zárójel nélkül).
    """
    candidates = [
        (tip.home_team, tip.away_team),
        (tip.home_clean, tip.away_team),
        (tip.home_team, tip.away_clean),
        (tip.home_clean, tip.away_clean),
    ]

    for h, a in candidates:
        # 1. kísérlet: ismert EventItem osztály konténerek
        for cls in ("EventItem", "MatchItem", "EventRow", "EventBlock"):
            try:
                evs = frame.locator(f"[class*='{cls}']").all()
                for ev in evs:
                    try:
                        txt = ev.inner_text(timeout=400).lower()
                        if _team_in_text(txt, h) and _team_in_text(txt, a):
                            if ev.locator("button[class*='OddsButton']").count() > 0:
                                log(f"  esemény találva ({cls}): {h} vs {a}")
                                return ev
                    except Exception:
                        pass
            except Exception:
                pass

        # 2. kísérlet: hazai csapat szöveg csomópontja → DOM-ban felfelé
        try:
            nodes = frame.locator(f"text='{h}'").all()
            for node in nodes[:5]:
                for depth in range(1, 9):
                    try:
                        ev = node.locator(f"xpath=ancestor::div[{depth}]").first
                        if ev.count() == 0:
                            break
                        txt = ev.inner_text(timeout=400).lower()
                        if _team_in_text(txt, a):
                            if ev.locator("button[class*='OddsButton']").count() > 0:
                                log(f"  esemény találva (DOM walk, depth={depth}): {h} vs {a}")
                                return ev
                    except Exception:
                        break
        except Exception:
            pass

    log(f"  esemény nem található: {tip.home_clean} vs {tip.away_clean}")
    return None


def _inner(locator, timeout=1000):
    try:
        if locator.count() == 0:
            return None
        t = locator.first.inner_text(timeout=timeout).strip()
        return t if t else None
    except Exception:
        return None


def find_event_element(frame, event_id: str):
    """Eredeti bet_placer.py kód — event_id alapján keresi az eseményt."""
    node = frame.locator(f"[data-ubt-label='{event_id}']").first
    if node.count() == 0:
        node = frame.locator(f"a[href*='{event_id}']").first
    if node.count() == 0:
        return None
    for class_hint in ("EventItem", "MatchItem", "EventRow", "EventBlock"):
        ev = node.locator(f"xpath=ancestor-or-self::div[contains(@class,'{class_hint}')]").first
        try:
            if ev.count() > 0 and ev.locator("button[class*='OddsButton']").count() > 0:
                return ev
        except Exception:
            pass
    for depth in range(1, 9):
        try:
            ev = node.locator(f"xpath=ancestor::div[{depth}]").first
            if ev.count() > 0 and ev.locator("button[class*='OddsButton']").count() > 0:
                return ev
        except Exception:
            break
    return None


def click_odds_by_teams(page, frame, tip: ParsedTip):
    """
    Ha van event_id: az eredeti bet_placer.py módszerrel keres (biztonságos).
    Ha nincs event_id: csapatnév alapú fallback.

    Piac szerint kattint:
      OU   — OddsParameter (gólvonal) szerint, idx 0/1 = Over/Under; inner_text fallback
      1X2  — a gomb OddsButton__ShortText felirata szerint (hazai/döntetlen/vendég)

    Visszatérési értékek:
      True            — sikeres kattintás
      False           — esemény megvan, de gomb nem (nem retryolható)
      None            — esemény nincs az oldalon (retryolható)
      "line_changed"  — OU: az esemény megvan, de a tipp gólvonala már NEM
                        szerepel a kínálatban (pl. 8.5 → 5.5) → NEM fogadunk
    """
    # Elsődleges: event_id alapú keresés (eredeti, bevált kód)
    if tip.event_id:
        ev = find_event_element(frame, tip.event_id)
        if ev is None:
            log(f"  esemény nem található event_id alapján: {tip.event_id}")
            screenshot(page, "esemeny_nem_talalt")
            return None
    else:
        # Fallback: csapatnév alapú keresés (ha még nincs event_id az üzenetben)
        ev = find_event_by_teams(frame, tip)
        if ev is None:
            screenshot(page, "esemeny_nem_talalt")
            return None

    market = (tip.market or "OU").strip().upper()
    pick   = (tip.pick or "").strip().upper()

    try:
        btn_count = ev.locator("button[class*='OddsButton']").count()
        log(f"  [debug] OddsButton count={btn_count}")
    except Exception:
        pass

    if market == "OU":
        line = str(tip.line)
        # 1. kísérlet: OddsParameter span alapján
        params = ev.locator("span[class*='OddsParameter']")
        found_lines = []
        for i in range(params.count()):
            try:
                txt = params.nth(i).inner_text(timeout=800).strip().replace(",", ".")
                if txt:
                    found_lines.append(txt)
                if txt != line:
                    continue
                block = params.nth(i).locator("xpath=ancestor::div[1]").first
                btns  = block.locator("button[class*='OddsButton']")
                idx   = 0 if pick == "OVER" else 1
                btn   = btns.nth(idx)
                if btn.count() > 0:
                    log(f"  O/U {line} {pick} → kattintás")
                    human_click(page, btn)
                    return True
            except Exception:
                pass

        # VONAL-VÉDELEM: az eseményen VANNAK gólvonalak, de a tippé nincs
        # köztük → a vonal a tipp kiadása óta megváltozott (pl. 8.5 → 5.5).
        # Más vonalra rakni más fogadás lenne → NEM fogadunk.
        if found_lines:
            log(f"  gólvonal megváltozott: tipp {line}, kínálatban: "
                f"{', '.join(found_lines)} — NEM rakjuk meg")
            screenshot(page, f"vonal_valtozott_{line}_{pick}")
            return "line_changed"

        # 2. kísérlet: button inner_text alapján — CSAK ha a gomb szövegében a
        # tipp gólvonala is szerepel (vonal-egyezés nélkül rossz vonalra rakna).
        log("  OddsParameter fallback, inner_text keresés...")
        btns = ev.locator("button[class*='OddsButton']")
        pick_seen_other_line = False
        for i in range(btns.count()):
            try:
                raw  = btns.nth(i).inner_text(timeout=800)
                norm = raw.casefold().replace("ö","o").replace("á","a").replace("é","e").replace("í","i").replace("ő","o").replace("ú","u").replace("ü","u")
                hit = (
                    (pick == "OVER"  and ("tobb" in norm or "over" in norm or ("mint" in norm and "kevesebb" not in norm))) or
                    (pick == "UNDER" and ("kevesebb" in norm or "under" in norm or "kevés" in raw.casefold()))
                )
                if not hit:
                    continue
                if line not in raw.replace(",", "."):
                    pick_seen_other_line = True
                    continue
                log(f"  O/U {line} {pick} (inner_text) → kattintás")
                human_click(page, btns.nth(i))
                return True
            except Exception:
                pass

        if pick_seen_other_line:
            log(f"  {pick} gomb van, de nem a(z) {line} vonallal — "
                f"vonal megváltozott, NEM rakjuk meg")
            screenshot(page, f"vonal_valtozott_{line}_{pick}")
            return "line_changed"

    elif market == "1X2":
        # A kimenetel-gombok felirata (ShortText) alapján: Hazai/Döntetlen/Vendég.
        btns = ev.locator("button[class*='OddsButton']")
        for i in range(btns.count()):
            try:
                label = (_inner(btns.nth(i).locator("span[class*='OddsButton__ShortText']")) or "").casefold()
                hit = (
                    (pick == "HOME" and ("hazai"     in label or "home" in label)) or
                    (pick == "DRAW" and ("döntetlen" in label or "draw" in label)) or
                    (pick == "AWAY" and ("vendég"    in label or "away" in label))
                )
                if hit:
                    log(f"  1X2 {pick} → kattintás")
                    human_click(page, btns.nth(i))
                    return True
            except Exception:
                pass

    else:
        log(f"  ismeretlen piac: {market}")

    log(f"  odds gomb nem található: {market} {pick} {tip.line if tip.line is not None else ''}")
    screenshot(page, f"odds_nem_talalt_{market}_{pick}")
    return False


# ══════════════════════════════════════════════════════════════════════════════
# STEP 6-7 — Szelvény kitöltése és megerősítés  (eredeti kód)
# ══════════════════════════════════════════════════════════════════════════════

def wait_for_betslip(page, frame=None, timeout_s: int = 12):
    selectors = [
        "input.StakeInput__Input",
        "div.BetslipSelection--Single",
        "div[class*='BetslipSelection']",
        "button.BetslipFooter__PlaceBetButton",
    ]
    contexts = [c for c in [page, frame] if c is not None]
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        for ctx in contexts:
            for sel in selectors:
                try:
                    el = ctx.locator(sel).first
                    if el.count() > 0:
                        ctx_name = "frame" if ctx is not page else "page"
                        log(f"  szelveny megjelent ({ctx_name}: {sel})")
                        return ctx
                except Exception:
                    pass
        time.sleep(0.4)
    log("  szelveny nem jelent meg (session kiesett?)")
    return None


# A szelvény a FIÓKHOZ mentődik: egy félbemaradt próbálkozás tétele ott marad,
# a meccs kezdete után "Ez a kimenetel már nem fogadható" lesz, és minden
# következő tipp mellé kerül (Kötés fül + "Változások elfogadása" gomb) →
# a rakó beragad. Ezért kattintás előtt mindig ürítjük a szelvényt.
_SLIP_ITEM_SEL = "div[class*='BetslipSelection--']"
# A tételenkénti X súgószövege: "A kiválasztott esemény eltávolítása"
_SLIP_X_SEL = "[title*='esemény eltávolítása' i]"
_SLIP_DEAD_TEXT = "text=/nem fogadhat/i"
_SLIP_CLEAR_ALL_SELS = [
    "[class*='RemoveAll' i]", "[class*='DeleteAll' i]",
    "[class*='ClearAll' i]", "[class*='Trash' i]",
]
_SLIP_REMOVE_SELS = [
    "[class*='Remove' i]", "[class*='Delete' i]", "[class*='Close' i]",
]


def _slip_item_count(contexts) -> int:
    n = 0
    for ctx in contexts:
        try:
            n += max(ctx.locator(_SLIP_ITEM_SEL).count(),
                     ctx.locator(_SLIP_X_SEL).count(),
                     ctx.locator(_SLIP_DEAD_TEXT).count())
        except Exception:
            pass
    return n


def _click_first_visible(ctx, selectors, within=None) -> bool:
    root = within if within is not None else ctx
    for sel in selectors:
        try:
            loc = root.locator(sel)
            for i in range(min(loc.count(), 5)):
                el = loc.nth(i)
                if el.is_visible():
                    el.click(timeout=2000)
                    return True
        except Exception:
            pass
    return False


def _slip_text(contexts) -> str:
    for ctx in contexts:
        for sel in ("div[class*='BetslipSelection']", "div[class*='Betslip']"):
            try:
                txt = " ".join(ctx.locator(sel).all_inner_texts()).strip()
                if txt:
                    return txt
            except Exception:
                pass
    return ""


# A tippadó (Fifa Tipster tippszuro) PLAYER_ALIAS-ának másolata: nyers (TippmixPro)
# név -> a tippben szereplő kanonikus név. A tipp a kanonikus nevet viszi („Gaga”), a
# szelvényen a nyers név áll („Daca”) — 2026-11-02 17:32 emiatt dobta el a jó
# Germany–Netherlands szelvényt. Új alias a tippszűrőben -> ide is fel kell venni.
PLAYER_ALIAS = {
    "Daca": "Gaga",
    "Bombi1t0": "Bomb1to",
    "Bomb1t0": "Bomb1to",
    "Laikingdast": "LaikingDast",
    "nikitta": "nikkitta",
    "nikkilta": "nikkitta",
    "nikitita": "nikkitta",
    "dorian": "dor1an",
    "v1nniePuh": "v1nn",
    "Flewless_Phoenix": "Flewless_phoenix",
    "KRaftVK": "kraftvk",
    "Kallu": "KaLuBa",
    "Jkey": "JKey",
}
_ALIAS_REV: dict = {}
for _raw, _canon in PLAYER_ALIAS.items():
    _ALIAS_REV.setdefault(_canon.lower(), set()).add(_raw.lower())


def _nev_a_szelvenyen(low: str, full: str, clean: str) -> bool:
    """A tipp egyik oldala a szelvényen van-e. Ha a tippben van játékos („Man City
    (chevare)”), a JÁTÉKOST keressük zárójelben — a csapatnév a tippben rövidített
    lehet („Man City”), a szelvényen teljes („Manchester City”): 2026-10-03-án emiatt
    dobta el a jó szelvényt. Játékos nélkül a csapatnév dönt. A játékos ismert
    aliasai (PLAYER_ALIAS) is elfogadottak."""
    m = re.search(r"\(([^)]+)\)", full or "")
    if m:
        nev = " ".join(m.group(1).split()).lower()
        return any("(" + v + ")" in low for v in {nev} | _ALIAS_REV.get(nev, set()))
    return _team_in_text(low, full) or _team_in_text(low, clean)


_LEET = str.maketrans("013457", "oieast")
NEV_HASONLOSAG = 0.75   # mért: Bomb1to~Bombi1t0 0.93; két különböző játékos jellemzően <0.5


def _nev_kulcs(s: str) -> str:
    """Csak betű/szám, kisbetű, a számjegy-betű cserék kiegyenlítve (0->o, 1->i ...)."""
    return re.sub(r"[^0-9a-z]", "", str(s).lower()).translate(_LEET)


def _hasonlo_jatekos(low: str, full: str) -> bool:
    """A tipp játékosa (zárójelben) hasonlít-e a szelvény valamelyik zárójeles nevéhez."""
    from difflib import SequenceMatcher
    m = re.search(r"\(([^)]+)\)", full or "")
    if not m:
        return False
    k = _nev_kulcs(m.group(1))
    if len(k) < 4:
        return False
    return any(SequenceMatcher(None, k, _nev_kulcs(j)).ratio() >= NEV_HASONLOSAG
               for j in re.findall(r"\(([^)]+)\)", low))


def slip_mismatch(contexts, tip: ParsedTip):
    """A szelvényen a TIPP meccse (és O/U-nál a gólvonala) van-e.
    None, ha egyezik; különben az eltérés leírása (ilyenkor tilos megrakni).
    A szelvény a kattintás után még tölthet (szürke helykitöltő, csak a fejléc
    olvasható) — ezért legfeljebb 8 mp-ig újraolvassuk, amíg a csapatnevek
    megjelennek; különben a jó szelvényt is eldobná (2026-10-03, Atleti–Barcelona)."""
    deadline = time.time() + 8
    while True:
        txt = _slip_text(contexts)
        low = " ".join(txt.split()).lower()
        hiany = [full for full, clean in ((tip.home_team, tip.home_clean),
                                          (tip.away_team, tip.away_clean))
                 if full and not _nev_a_szelvenyen(low, full, clean)]
        # Elírás-tűrés: ha az egyik oldal pontosan megvan, a másik játékosa elég, ha
        # nagyon hasonlít (2026-10-06: tipp „Bomb1to”, TippmixPro „Bombi1t0” -> eldobta).
        if (txt and len(hiany) == 1 and tip.home_team and tip.away_team
                and _hasonlo_jatekos(low, hiany[0])):
            log(f"  szelvény-őr: '{hiany[0]}' elírással elfogadva")
            hiany = []
        if (txt and not hiany) or time.time() >= deadline:
            break
        time.sleep(0.5)
    if not txt:
        return "a szelvény szövege nem olvasható"
    if hiany:
        return f"más meccs a szelvényen (hiányzik: {', '.join(hiany)}) — szelvény: {low[:160]}"
    if (tip.market or "OU").upper() == "OU" and tip.line is not None:
        esc = re.escape(f"{float(tip.line):g}").replace(r"\.", "[.,]")
        if not re.search(rf"(?<![\d.,]){esc}(?![\d.,])", txt):
            return f"más gólvonal a szelvényen (tipp: {tip.line}) — szelvény: {low[:160]}"
    return None


def clear_betslip(page, frame) -> bool:
    """Kiüríti a szelvényt. True, ha üres (vagy nem látunk rajta semmit)."""
    contexts = [c for c in [frame, page] if c is not None]
    before = _slip_item_count(contexts)
    if before == 0:
        return True
    log(f"  szelvényen {before} régi tétel — ürítés")
    screenshot(page, "szelveny_urites_elott")
    for _ in range(12):
        count = _slip_item_count(contexts)
        if count == 0:
            log("  szelvény kiürítve")
            return True
        clicked = False
        for ctx in contexts:
            if _click_first_visible(ctx, [_SLIP_X_SEL]):
                clicked = True
                break
            if _click_first_visible(ctx, _SLIP_CLEAR_ALL_SELS):
                clicked = True
                break
            try:
                item = ctx.locator(_SLIP_ITEM_SEL).first
                if item.count() > 0 and _click_first_visible(ctx, _SLIP_REMOVE_SELS, within=item):
                    clicked = True
                    break
            except Exception:
                pass
        if not clicked:
            break
        page.wait_for_timeout(700)
    ok = _slip_item_count(contexts) == 0
    if not ok:
        log("  a szelvényt NEM sikerült kiüríteni")
        screenshot(page, "szelveny_nem_urult")
    return ok


def ensure_real_tab(ctx):
    try:
        real = ctx.locator("div.BetslipGroup--Real").first
        if real.count() > 0:
            return
        tab = ctx.locator("div.OM-BetslipRealSimulateTab").locator("text=Valodi").first
        if tab.count() == 0:
            tab = ctx.locator("div.OM-BetslipRealSimulateTab button").first
        if tab.count() > 0:
            tab.click(timeout=2000)
            ctx.wait_for_timeout(800)
            log("  Real tabra valtva")
    except Exception as e:
        log(f"  Real tab ellenorzes hiba (folytatjuk): {e}")


def fill_stake(page, ctx, stake: int):
    inp = ctx.locator("input.StakeInput__Input").first
    if inp.count() == 0:
        inp = ctx.locator("input[name^='stake.']").first
    if inp.count() == 0:
        raise RuntimeError("Tet input nem talalhato!")
    # Ellenőrzött beírás: a TMX időnként a teljes oldalt eltakaró töltőképernyőt
    # (logó) mutat — ilyenkor a gépelés a takaróra megy, a mező 0 marad és a Fogadok
    # gomb inaktív (2026-10-03). Ilyenkor várunk és újra beírjuk (max 5 próba).
    for probe in range(5):
        if probe:
            page.wait_for_timeout(3000)
        human_click(page, inp)
        page.wait_for_timeout(300)
        page.keyboard.press("Control+A")
        page.keyboard.press("Delete")
        page.wait_for_timeout(200)
        page.keyboard.type(str(stake), delay=random.randint(60, 100))
        page.wait_for_timeout(300)
        page.keyboard.press("Escape")
        page.wait_for_timeout(500)
        try:
            got = re.sub(r"\D", "", inp.input_value(timeout=2000))
        except Exception:
            got = ""
        if got and int(got) in (stake, stake * 100):   # „2000” vagy „2000,00”
            log(f"  tet beirva: {stake} Ft")
            return
        log(f"  a tét nem íródott be (mező: {got or 'üres'}) — töltőképernyő? várunk és újra")
    raise RuntimeError(f"a tét ({stake} Ft) nem íródott be a szelvénybe")


FOGAD_WAIT_MS = 10_000     # ennyit várunk a szelvény „Fogadok” gombjára


def _button_ready(btn) -> bool:
    try:
        return btn.count() > 0 and btn.is_enabled()
    except Exception:
        return False


def confirm_bet(page, ctx, dry_run: bool) -> bool:
    if dry_run:
        log("  [DRY RUN] fogadas kihagyva")
        screenshot(page, "dryrun_szelveny")
        return True
    ensure_real_tab(ctx)
    fogad = ctx.locator("button.BetslipFooter__PlaceBetButton").first
    # A tét beírása után a gomb néha még nincs kész (halvány, inaktív), az azonnali
    # keresés pedig „nem található”-val feladta — a dashboard BetPlacerben 2026-12-05-én
    # emiatt maradt ki egy tipp (v3.2.12). Várunk, amíg kattintható lesz.
    waited = 0
    while waited < FOGAD_WAIT_MS and not _button_ready(fogad):
        page.wait_for_timeout(400)
        waited += 400
    if waited:
        log(f"  Fogadok gomb megvárva ({waited / 1000:.1f} mp)")
    if fogad.count() == 0:
        screenshot(page, "fogad_gomb_nem_talalt")
        log("  Fogadok gomb nem talalhato!")
        return False
    try:
        btn_txt = fogad.inner_text(timeout=1000).strip()
    except Exception:
        btn_txt = ""
    if "elfogad" in btn_txt.casefold():
        # "Változások elfogadása" — ez NEM fogadás (odds-/kimenetel-változás).
        screenshot(page, "valtozasok_elfogadasa")
        log(f"  a gomb felirata '{btn_txt}' — nem fogadás, nem nyomjuk meg")
        return False
    screenshot(page, "fogadas_elott")
    log("  Fogadok gomb kattintas")
    human_click(page, fogad)
    page.wait_for_timeout(2500)
    screenshot(page, "fogadas_utan")
    return True


def detect_bet_result(page, ctx) -> bool:
    try:
        ctx.wait_for_selector("input.StakeInput__Input", state="hidden", timeout=4000)
        log("  fogadas sikeresen leadva (szelv kiurult)")
        return True
    except PWTimeout:
        pass
    fogad = ctx.locator("button.BetslipFooter__PlaceBetButton").first
    if fogad.count() > 0 and fogad.is_visible():
        log("  fogadas latszólag sikertelen (Fogadok gomb meg lathato)")
        screenshot(page, "fogadas_hiba")
        return False
    log("  fogadas leadva")
    return True


# ══════════════════════════════════════════════════════════════════════════════
# STEP 8 — Egy tipp teljes flow-ja  (eredeti logika, csapatnév alapú kereséssel)
# ══════════════════════════════════════════════════════════════════════════════

def _frame_gone(exc: Exception) -> bool:
    """A sport-iframe (vagy a tartalma) menet közben újratöltődött.

    2026-12-10 18:24, Gabesz75: a meccslista feldolgozása közben kiesett a belépés, a
    TippmixPro újratöltötte a sport-iframe-et, és a régi iframe-re mutató hivatkozás
    „Locator.count: Frame was detached” kivételt dobott. Ez kiszaladt a 3 próbás
    ciklusból, és a tipp az első próbánál elbukott, pedig a meccs csak 22 perc múlva
    kezdődött. Ilyenkor új próba kell: a listaoldal újratöltése új iframe-et ad, és ha
    a belépés is kiesett, azt a navigate_to_sports pótolja."""
    msg = str(exc)
    return "Frame was detached" in msg or "Execution context was destroyed" in msg


def place_tip(page, tip: ParsedTip, username: str, password: str,
              stake: int, dry_run: bool, out: dict | None = None) -> str:
    """
    Egy tipp megrakásának EGY teljes próbálkozása.

    Visszatérési érték (string):
      "ok"           — sikeres fogadás
      "fail"         — esemény megvan, de a fogadás nem ment (NE retry-old)
      "notfound"     — az esemény nincs (még) az oldalon → a hívó async réteg
                       dönt a várakozásról/újrapróbálásról, ez NEM blokkol más tippet.
      "line_changed" — a tipp gólvonala már nem elérhető (a vonal elmozdult) →
                       a tippet KIHAGYJUK, nem retry-oljuk.

    `out`: "fail"-nél ide kerül az ok — "error": rövid, állandó szöveg (az értesítés és
    a GlitchTip csoportosítása ebből megy), "detail": a részletek (pl. mi állt a
    szelvényen). 2026-12-09-ig a TippmixPro-ág nem adott okot, minden BET_FAIL
    „ismeretlen ok” lett, és a valódi ok csak a barát gépén lévő naplóban látszott.

    A session-kiesés / szelvény-hiba miatti gyors újrapróbálás itt belül marad
    (másodperces nagyságrend), de az 5 perces esemény-várakozás már a hívóé.
    """
    out = out if out is not None else {}
    log(f"Tipp: {tip}")

    def _ok(error: str, detail: str = "") -> None:
        out["error"], out["detail"] = error, detail

    MAX_ATTEMPTS = 3
    attempt      = 0

    while attempt < MAX_ATTEMPTS:
        attempt += 1
        if attempt > 1:
            log(f"  {attempt}. kísérlet...")

        # A listaoldal betöltése lassú neten időtúllépésbe futhat (Page.goto
        # Timeout). Ez ATMENETI hiba — a 3-próbás cikluson belül újrapróbáljuk,
        # nem adjuk fel azonnal (különben egyetlen lassú betöltés = BET_FAIL).
        try:
            navigate_to_sports(page, username, password)
        except Exception as e:
            log(f"  listaoldal betöltés sikertelen ({e}) — újrapróba")
            _ok("a listaoldal nem töltött be", str(e))
            page.wait_for_timeout(2000)
            continue

        # Lista → odds-kattintás → szelvény-ellenőrzés. Itt még nincs megrakott
        # fogadás, ezért egy újratöltődött iframe után nyugodtan jöhet új próba.
        try:
            fr = find_sports_frame(page)
            if fr is None:
                log("  sports iframe nem töltött be!")
                _ok("a sport-iframe nem töltött be")
                continue

            try:
                fr.wait_for_selector("span[class*='MatchListGroup__Tournament']", timeout=20000)
            except PWTimeout:
                log("  meccs lista timeout")
                _ok("a meccslista nem töltött be")
                continue

            load_all_events(fr)

            # A listán felugró popup elnyelné az odds-kattintást (2026-12-09, „BEZÁROM”).
            _dismiss_popup(page, fr)

            # Üres szelvényről indulunk (régi/halott tételek + újrapróbáláskor a
            # már kijelölt odds sem kapcsolódik ki a második kattintással).
            if not clear_betslip(page, fr):
                _ok("a szelvény nem üríthető ki", _slip_text([fr, page])[:500])
                continue

            clicked = click_odds_by_teams(page, fr, tip)
            if clicked is None:
                # Esemény nincs az oldalon — a hívó vár és újrapróbálja (csak ezt a tippet).
                log("  esemény nincs az oldalon (notfound)")
                return "notfound"

            if clicked == "line_changed":
                # A gólvonal elmozdult a tipp kiadása óta — SZÁNDÉKOSAN kihagyjuk.
                return "line_changed"

            if not clicked:
                _ok("az odds gomb nem található",
                    f"{tip.market} {tip.pick} {tip.line if tip.line is not None else ''}".strip())
                return "fail"

            screenshot(page, f"odds_utan_kiserlet{attempt}")
            ctx = wait_for_betslip(page, frame=fr, timeout_s=12)
            if ctx is None:
                log("  szelveny nem jelent meg — session kiesett, ujra bejelentkezes...")
                screenshot(page, f"session_kiesett_kiserlet{attempt}")
                _ok("a szelvény nem jelent meg (kiesett a belépés?)")
                ensure_logged_in(page, username, password)
                continue

            n_items = _slip_item_count([fr, page])
            if n_items > 1:
                log(f"  a szelvényen {n_items} tétel van (csak 1 lehet) — nem rakjuk, újrapróba")
                screenshot(page, f"tobb_tetel_kiserlet{attempt}")
                _ok("több tétel a szelvényen", f"{n_items} tétel")
                continue

            # Szelvény-őr: a tipp meccse került-e fel (rossz gombra kattintás ellen)
            elteres = slip_mismatch([fr, page], tip)
            if elteres:
                log(f"  SZELVÉNY-ŐR: {elteres} — kiürítés, nem rakjuk meg")
                screenshot(page, f"szelveny_eltero_kiserlet{attempt}")
                # rövid ok: „más meccs a szelvényen” / „más gólvonal a szelvényen” / ...
                _ok("szelvény-őr: " + elteres.split(" (")[0].split(" — ")[0], elteres)
                # Ha a kattintás után egy popup állt a lapon, az nyelte el (a szelvényen
                # a régi tartalom maradt) — bezárjuk, a következő kísérlet már átmegy.
                if _dismiss_popup(page, fr):
                    out["detail"] += " | a lapon popup volt (bezárva)"
                clear_betslip(page, fr)
                continue
        except Exception as e:
            if not _frame_gone(e):
                raise
            log(f"  a sport-iframe menet közben újratöltődött ({e}) — újrapróba")
            screenshot(page, f"iframe_ujratoltve_kiserlet{attempt}")
            _ok("a sport-iframe menet közben újratöltődött", str(e))
            page.wait_for_timeout(2000)
            continue

        try:
            ensure_real_tab(ctx)
            fill_stake(page, ctx, stake)
            if not confirm_bet(page, ctx, dry_run=dry_run):
                log("  megerosites sikertelen")
                _ok("a megerősítés nem sikerült")
                continue
            if dry_run:
                return "ok"
            if detect_bet_result(page, ctx):
                return "ok"
            log("  fogadas nem sikerult, ujraprobales...")
            _ok("a fogadás nem ment át (a Fogadok után)")
        except Exception as e:
            log(f"  szelveny hiba: {e}")
            screenshot(page, f"szelveny_hiba_kiserlet{attempt}")
            _ok(f"hiba a szelvényen ({type(e).__name__})", str(e))

    log(f"  3 kísérlet után sem sikerült: {tip}")
    out["error"] = f"3 kísérlet után sem: {out.get('error') or 'ismeretlen ok'}"
    return "fail"


# ══════════════════════════════════════════════════════════════════════════════
# Real Event — valódi foci / kézi / kosár meccsek (a dashboard BetPlacer mintájára)
# ══════════════════════════════════════════════════════════════════════════════
# A tipp a Tippmixpro meccs-ID-t és a bettingOfferId-t hordozza. A meccsoldal címe
# .../esemenyek/<sportId>/x/x/x/x/<meccs-ID>/<fül> (a cím többi része nem számít);
# a gomb data-ubt-label-je = bettingOfferId — fülenként keressük.

# Ennyivel eshet legfeljebb az odds a tippben közölthöz képest (lásd vegas_engine).
REAL_ODDS_TOLERANCE = 0.03

_TMX_ITEM_JS = """(b) => {
  const fk = Object.keys(b).find(k => k.startsWith('__reactFiber'));
  let f = fk && b[fk];
  for (let i = 0; i < 5 && f; i++, f = f.return) {
    const it = f.memoizedProps && f.memoizedProps.item;
    if (it) return {odds: it.odds, suspended: !!it.suspended, removed: !!it.removed};
  }
  return null;
}"""


def place_real_tip(page, tip, username: str, password: str,
                   stake: int, dry_run: bool, out: dict) -> str:
    """Real Event tipp a Tippmixprón. 'ok' | 'fail' | 'skipped' (odds esett / levették)."""
    mid, offer = str(tip.event_id), str(tip.odds_id)
    log(f"Real Event (TippmixPro) tipp: {tip}")
    sel = f"button.OddsButton[data-ubt-label='{offer}']"
    for attempt in range(1, 4):
        if attempt > 1:
            log(f"  {attempt}. kísérlet...")
        url = (f"{TIPPMIXPRO_URL}/hu/fogadas/i/esemenyek/{tip.sport_id}/x/x/x/x/"
               f"{mid}/nepszeru")
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=PAGE_GOTO_TIMEOUT)
        except Exception as e:
            log(f"  navigáció hiba: {e}")
            continue
        page.wait_for_timeout(2500)
        if not is_logged_in(page):
            log("  session kiesett — újra bejelentkezés...")
            ensure_logged_in(page, username, password)
            continue
        fr = find_sports_frame(page)
        if fr is None:
            log("  sports iframe nem töltött be!")
            continue
        try:
            fr.wait_for_selector("button.OddsButton", timeout=25000)
        except PWTimeout:
            out["error"] = "a meccs már nincs kiírva (levették / elkezdődött)"
            screenshot(page, "real_tmx_meccs_nincs")
            log(f"  {out['error']}")
            return "skipped"
        if not clear_betslip(page, fr):
            continue

        # A gomb a bettingOfferId alapján — ha a Népszerű fülön nincs, végig a füleken
        btn = fr.locator(sel).first
        if btn.count() == 0:
            fulek = fr.evaluate(
                "(mid) => [...new Set([...document.querySelectorAll('a[href]')]"
                ".map(a => a.getAttribute('href')).filter(h => h.includes('/' + mid + '/')))]", mid)
            for href in fulek:
                if href.rstrip("/").endswith("/nepszeru"):
                    continue
                try:
                    human_click(page, fr.locator(f"a[href='{href}']").first)
                    fr.wait_for_timeout(random.randint(1500, 2500))
                except Exception:
                    continue
                btn = fr.locator(sel).first
                if btn.count() > 0:
                    log(f"  a kimenetel a(z) '{href.rstrip('/').split('/')[-1]}' fülön")
                    break
        if btn.count() == 0:
            out["error"] = "a kimenetel nem található a meccsoldalon (levették?)"
            screenshot(page, "real_tmx_kimenetel_nincs")
            log(f"  {out['error']}")
            return "skipped"

        info = btn.evaluate(_TMX_ITEM_JS) or {}
        if info.get("removed"):
            out["error"] = "a kimenetel levéve"
            log(f"  {out['error']}")
            return "skipped"
        if info.get("suspended") or not info.get("odds"):
            log("  a kimenetel most felfüggesztve — újrapróbálás")
            page.wait_for_timeout(random.randint(8000, 15000))
            continue
        price = float(info["odds"])
        if price < float(tip.odds) * (1 - REAL_ODDS_TOLERANCE):
            out["error"] = f"ODDS ESETT: tipp {tip.odds} → most {price:.2f} — fogadás kihagyva"
            log(f"  {out['error']}")
            return "skipped"
        log(f"  {tip.piac} — {tip.pick} @ {price} → kattintás")
        human_click(page, btn)

        ctx = wait_for_betslip(page, frame=fr, timeout_s=12)
        if ctx is None:
            screenshot(page, f"real_tmx_szelveny_nincs_{attempt}")
            ensure_logged_in(page, username, password)
            continue
        if _slip_item_count([fr, page]) > 1:
            log("  a szelvényen több tétel van (csak 1 lehet) — újrapróba")
            continue
        try:
            ensure_real_tab(ctx)
            fill_stake(page, ctx, stake)
            if not confirm_bet(page, ctx, dry_run=dry_run):
                continue
            if dry_run:
                clear_betslip(page, fr)
                return "ok"
            if detect_bet_result(page, ctx):
                return "ok"
            log("  fogadás nem sikerült, újrapróbálás...")
        except Exception as e:
            log(f"  szelvény hiba: {e}")
            screenshot(page, f"real_tmx_szelveny_hiba_{attempt}")
    log(f"  3 kísérlet után sem sikerült: {tip}")
    return "fail"


# ══════════════════════════════════════════════════════════════════════════════
# BetEngine osztály (long-running, browser stays open between bets)
# ══════════════════════════════════════════════════════════════════════════════

class BetEngine:
    def __init__(self, username: str, password: str, stake: int, dry_run: bool = False):
        self._username = username
        self._password = password
        self._stake    = stake
        self._dry_run  = dry_run
        self._pw       = None
        self._browser  = None
        self._context  = None
        self._page     = None
        self._placed   = 0    # eddigi megrakás-kísérletek (lap-újrahasznosításhoz)
        self.last_error = self.last_error_detail = self.last_bet_ref = ""

    def start(self):
        self._pw      = sync_playwright().__enter__()
        self._browser = self._pw.chromium.launch(headless=True, args=_LAUNCH_ARGS)
        # Explicit kontextus (a new_page() magától is csinálna egyet): így a
        # lapot le tudjuk cserélni úgy, hogy a cookie-k — és velük a belépett
        # session — megmaradnak.
        self._context = self._browser.new_context(viewport=VIEWPORT)
        self._page    = self._context.new_page()
        _install_resource_blocker(self._page)
        ensure_logged_in(self._page, self._username, self._password)
        _park(self._page)   # az első tippig ne tartsunk nyitva élő oldalt
        log("BetEngine kész.")

    def stop(self):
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
        self._context = None
        self._browser = None

    def _recycle_page(self):
        """Friss lapot nyit a régi helyett (a régi már parkolva van).

        Előbb felépítjük és ellenőrizzük az újat, és CSAK sikeres belépés után
        zárjuk a régit — így egy hibás csere sem hagyhat minket lap nélkül."""
        log(f"Lap újrahasznosítása ({self._placed} fogadás után)...")
        old = self._page
        new = None
        try:
            new = self._context.new_page()
            _install_resource_blocker(new)
            new.goto(TIPPMIXPRO_URL, wait_until="domcontentloaded",
                     timeout=PAGE_GOTO_TIMEOUT)
            new.wait_for_timeout(1500)
            if not is_logged_in(new):
                # A cookie-k elvileg átjönnek; ha mégsem, itt lépünk be újra.
                ensure_logged_in(new, self._username, self._password)
            _park(new)
            self._page = new
            try:
                old.close()
            except Exception:
                pass
            log("  új lap kész.")
        except Exception as e:
            log(f"  lap-újrahasznosítás sikertelen ({e}) — maradunk a régi lapon")
            if new is not None:
                try:
                    new.close()
                except Exception:
                    pass

    def place(self, tip: ParsedTip, stake: int = None) -> str:
        """Visszatérés: 'ok' | 'fail' | 'notfound' | 'line_changed'.

        `stake`: ha meg van adva, ezzel a téttel rak (stratégiánkénti tét);
        egyébként az induláskori alap tét (self._stake)."""
        self.last_error = self.last_error_detail = self.last_bet_ref = ""
        if self._page is None:
            self.last_error = "a böngésző nem fut"
            return "fail"
        bet_stake = self._stake if stake is None else int(stake)
        out: dict = {}
        try:
            return place_tip(
                self._page, tip,
                self._username, self._password,
                bet_stake, self._dry_run, out,
            )
        except Exception as exc:
            log(f"  kivétel: {exc}")
            out["error"], out["detail"] = f"kivétel ({type(exc).__name__})", str(exc)
            try:
                ensure_logged_in(self._page, self._username, self._password)
            except Exception:
                pass
            return "fail"
        finally:
            self.last_error = out.get("error", "")
            self.last_error_detail = out.get("detail", "")
            # A következő tippig (ami órák múlva jöhet) ne maradjon nyitva az
            # élő listaoldal — parkolunk, néha pedig friss lapot nyitunk.
            self._placed += 1
            _park(self._page)
            if self._placed % BETS_PER_PAGE_RECYCLE == 0:
                self._recycle_page()

    def place_real(self, tip, stake: int = None) -> str:
        """Real Event tipp. Visszatérés: 'ok' | 'fail' | 'skipped'."""
        self.last_error = self.last_error_detail = self.last_bet_ref = ""
        if self._page is None:
            return "fail"
        out: dict = {}
        try:
            return place_real_tip(self._page, tip, self._username, self._password,
                                  self._stake if stake is None else int(stake),
                                  self._dry_run, out)
        except Exception as exc:
            log(f"  kivétel: {exc}")
            out.setdefault("error", f"kivétel: {exc}")
            try:
                ensure_logged_in(self._page, self._username, self._password)
            except Exception:
                pass
            return "fail"
        finally:
            self.last_error = out.get("error", "")
            self._placed += 1
            _park(self._page)
            if self._placed % BETS_PER_PAGE_RECYCLE == 0:
                self._recycle_page()
