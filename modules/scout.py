# Разведка рынка Kleinanzeigen: скрапинг страниц поиска (httpx, fallback — Playwright).
#
# Ищет машины платформы Peugeot Traveller (EMP2/PSA: Traveller/Expert,
# Citroën SpaceTourer/Jumpy, Opel Zafira Life/Vivaro, Toyota ProAce(Verso),
# Fiat Scudo/Ulysse, вкл. электрички) и запчасти (сиденья, скамейки, рельсы).
#
# Поисковые запросы (scout_queries) генерит LLM (modules/claude.generate_scout_queries),
# редактирует оператор в /scout. Результаты пишутся в scout_listings (дедуп по ad_id).
#
# Загрузка: обычный HTTP (httpx) с заголовками браузера — быстро и без headless-
# Chromium. Если ответ подозрительный (не 200 / нет ни карточек, ни маркера «ничего
# не найдено» — похоже на анти-бот стену), страница перезапрашивается через Playwright
# и разбирается ТЕМ ЖЕ парсером.
#
# Парсинг НЕ завязан на CSS-классы (в ~сентябре 2026 Kleinanzeigen перевёл выдачу на
# Tailwind — `article.aditem` и `.aditem-main--*` исчезли, scout месяц молча находил 0).
# Опора только на стабильное:
#   article[data-adid][data-href]                  → id + ссылка
#   script[application/ld+json] внутри карточки    → {title, description}
#   h2/h3                                          → заголовок (fallback)
#   текстовые узлы по шаблону: '10.900 € VB' (цена), '90449 Город' (PLZ),
#   '158.439 km' / 'EZ 08/2021' / 'Versand möglich' (теги),
#   'Heute, 15:07' / '14.06.2026' (дата)

import json
import logging
import re
import time
import unicodedata
from datetime import datetime, timedelta
from modules.clock import utcnow
from html.parser import HTMLParser
from typing import Any, Optional

import httpx

import config
import database as db
from modules import claude_scout
from modules.plz import plz_to_bundesland

logger = logging.getLogger(__name__)

BASE = "https://www.kleinanzeigen.de"
CARS_CATEGORY = "c216"      # Autos
PARTS_CATEGORY = "c223"     # Autoteile & Reifen

# category → секция в URL
_SECTION: dict[str, str] = {
    CARS_CATEGORY: "s-autos",
    PARTS_CATEGORY: "s-autoteile",
}

_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

_UMLAUT = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss",
                         "Ä": "ae", "Ö": "oe", "Ü": "ue"})


# --- URL ---

def slugify(text: str) -> str:
    """Превратить поисковую фразу в slug Kleinanzeigen ('peugeot traveller' → 'peugeot-traveller')."""
    s = (text or "").strip().lower().translate(_UMLAUT)
    # снять оставшуюся диакритику (ë→e, é→e, ç→c, …) — умляуты уже стали ae/oe/ue
    s = "".join(c for c in unicodedata.normalize("NFKD", s)
                if not unicodedata.combining(c))
    s = re.sub(r"[^a-z0-9]+", "-", s)
    return s.strip("-")


def build_search_url(keywords: str, category: str, page: int = 1) -> str:
    """URL страницы поиска. k0 = радиус по всей Германии."""
    section = _SECTION.get(category, "s")
    slug = slugify(keywords)
    if page > 1:
        return f"{BASE}/{section}/seite:{page}/{slug}/k0{category}"
    return f"{BASE}/{section}/{slug}/k0{category}"


# --- ПАРСЕРЫ ПОЛЕЙ ---

def parse_price(raw: Optional[str]) -> tuple[Optional[float], bool]:
    """'10.900 € VB' → (10900.0, True). Возвращает (цена_eur|None, торг_возможен)."""
    if not raw:
        return None, False
    negotiable = bool(re.search(r"\bV(?:B|HB)\b", raw, re.IGNORECASE))
    # убрать разделители тысяч (точка), взять число перед €
    m = re.search(r"(\d[\d.]*)\s*€", raw)
    if not m:
        return None, negotiable
    num = m.group(1).replace(".", "")
    try:
        return float(num), negotiable
    except ValueError:
        return None, negotiable


def parse_location(raw: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """'90449 Gebersdorf' → ('90449', 'Gebersdorf'). Без PLZ → (None, city|None)."""
    if not raw:
        return None, None
    # убрать невидимые символы (soft hyphen ­, zero-width ​)
    txt = raw.replace("­", "").replace("​", "").strip()
    m = re.match(r"^(\d{5})\s+(.*)$", txt)
    if m:
        return m.group(1), m.group(2).strip() or None
    return None, (txt or None)


def parse_car_tags(tags: list[str]) -> tuple[Optional[int], Optional[str], Optional[int]]:
    """Теги машины → (пробег_км, ez_raw 'MM/YYYY', год). '158.439 km', 'EZ 08/2021'."""
    mileage: Optional[int] = None
    ez_raw: Optional[str] = None
    year: Optional[int] = None
    for t in tags:
        t = (t or "").strip()
        m_km = re.search(r"([\d.]+)\s*km", t, re.IGNORECASE)
        if m_km:
            try:
                mileage = int(m_km.group(1).replace(".", ""))
            except ValueError:
                pass
        m_ez = re.search(r"EZ\s*(\d{1,2}/(\d{4}))", t, re.IGNORECASE)
        if m_ez:
            ez_raw = m_ez.group(1)
            year = int(m_ez.group(2))
    return mileage, ez_raw, year


# --- ЭВРИСТИКИ АТРИБУТОВ (по title + description) ---

def extract_fuel(text: str) -> Optional[str]:
    t = (text or "").lower()
    # 1) Определяющие коды двигателя в тексте — самый надёжный сигнал. Проверяем
    #    ПЕРВЫМИ: HDi-вэн с 'elektrische Schiebetür' в описании — это дизель.
    if re.search(r"\b(bluehdi|blue hdi|hdi|tdi|cdi|dci)\d*", t) or re.search(r"\bdiesel\b", t):
        return "diesel"
    if re.search(r"\b(puretech|tsi|tfsi)\d*", t) or re.search(r"\bbenzin\b", t):
        return "petrol"
    # 2) Электро — только сильные сигналы (без широкого 'elektro'/'elektrisch',
    #    которые часто относятся к опциям: 'elektrische Fensterheber/Schiebetür').
    if re.search(
        r"(e-traveller|e-expert|e-ulysse|e-spacetourer|ë-|zafira-e|vivaro-e|"
        r"proace electric|elektroauto|elektrofahrz|elektromotor|elektroantrieb|"
        r"vollelektr|batterieelektr|\bbev\b|\d{2,3}\s*kwh)", t):
        return "electric"
    if re.search(r"\b(phev|plug-in|plugin|hybrid)\b", t):
        return "hybrid"
    return None


def extract_gearbox(text: str) -> Optional[str]:
    t = (text or "").lower()
    # Сильные сигналы АКПП. 'automatik' голым НЕ берём (часто 'Klimaautomatik').
    if re.search(r"\b(eat\s?8|eat\s?6|dsg|automatikgetriebe|wandlerautomat|vollautomatik)\b", t):
        return "automatik"
    if re.search(r"(?<!klima)(?<!klima-)\bautomatik\b", t):
        return "automatik"
    # МКПП — по 'schaltgetriebe'/'handschalt'/'…-gang schaltgetriebe'.
    if re.search(r"\b(schaltgetriebe|handschalt|handschaltung|manuelle\s+schaltung)\b", t):
        return "manuell"
    return None


# модель-семейство: порядок важен (специфичное раньше общего)
_MODEL_PATTERNS: list[tuple[str, str]] = [
    (r"proace\s*verso", "proace_verso"),
    (r"proace", "proace"),
    (r"spacetourer|space tourer", "spacetourer"),
    (r"zafira[\s-]*life", "zafira_life"),
    (r"zafira[\s-]*tourer", "zafira_tourer"),
    (r"vivaro", "vivaro"),
    (r"traveller", "traveller"),
    (r"\bexpert\b", "expert"),
    (r"jumpy", "jumpy"),
    (r"\bscudo\b", "scudo"),
    (r"ulysse", "ulysse"),
    (r"\bdispatch\b", "expert"),
]


def extract_model_family(text: str) -> Optional[str]:
    t = (text or "").lower()
    for pat, name in _MODEL_PATTERNS:
        if re.search(pat, t):
            return name
    return None


# тип запчасти: rail/bench проверяем раньше seat (содержат 'sitz')
def extract_part_type(text: str) -> str:
    t = (text or "").lower()
    if re.search(r"sitzschien|schiene|laufschien|gleitschien|\brail", t):
        return "rail"
    if re.search(r"sitzbank|doppelbank|dreierbank|\bbank\b|sitzreihe|3er[\s-]*sitz|2er[\s-]*sitz", t):
        return "bench"
    if re.search(r"sitz|sessel", t):
        return "seat"
    return "other"


def extract_condition(text: str) -> Optional[str]:
    t = (text or "").lower()
    if re.search(r"neuwertig|fabrikneu|nagelneu|originalverpackt|\bovp\b", t):
        return "neu"
    # 'neu' но НЕ 'wie neu' (последнее = б/у в отличном состоянии)
    if re.search(r"(?<!wie )\bneu\b", t):
        return "neu"
    if re.search(r"gebraucht|gebrauchsspuren|benutzt|defekt|bastler|wie neu", t):
        return "gebraucht"
    return None


def extract_year_generic(text: str) -> Optional[int]:
    """Год для запчасти: 'MJ 2026', 'Modelljahr 2019', 'Baujahr 2018', 'BJ 2017', либо 19xx/20xx."""
    t = text or ""
    m = re.search(r"(?:mj|modelljahr|baujahr|bj|ez)\.?\s*(\d{2}/)?(\d{4})", t, re.IGNORECASE)
    if m:
        y = int(m.group(2))
        if 1990 <= y <= 2035:
            return y
    m2 = re.search(r"\b(19[9]\d|20[0-3]\d)\b", t)
    if m2:
        return int(m2.group(1))
    return None


# --- ЗАГРУЗКА И РАЗБОР HTML ВЫДАЧИ ---

# «По запросу ничего не найдено» — легитимные 0 результатов (не блокировка).
_EMPTY_RE = re.compile(r"Es wurden keine .{0,200}? gefunden|keine Ergebnisse", re.IGNORECASE)

_PRICE_RE = re.compile(r"(?:\d[\d.]*\s*€(?:\s*VB)?|VB|Zu verschenken)", re.IGNORECASE)
_PLZ_RE = re.compile(r"\d{5}\s+\S.{0,60}")
_POSTED_RE = re.compile(r"(?:Heute|Gestern),?\s*\d{1,2}:\d{2}|\d{2}\.\d{2}\.\d{4}")
_TAG_RE = re.compile(r"[\d.]+\s*km|EZ\s*\d{1,2}/\d{4}|.{0,25}Versand.{0,25}|Nur Abholung",
                     re.IGNORECASE)

_HEADERS = {
    "User-Agent": _UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "de-DE,de;q=0.9,en;q=0.5",
}


class ScoutFetchError(RuntimeError):
    """Страница не похожа на выдачу (блокировка / новая вёрстка) даже после fallback."""


class _CardParser(HTMLParser):
    """Собирает карточки `article[data-adid]`: id, ссылку, JSON-LD и текстовые узлы."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.cards: list[dict[str, Any]] = []
        self._cur: Optional[dict[str, Any]] = None
        self._article_depth = 0
        self._skip_depth = 0       # svg/style внутри карточки
        self._heading_depth = 0
        self._in_ld = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        a = dict(attrs)
        if tag == "article":
            if self._cur is None and a.get("data-adid"):
                self._cur = {"ad_id": (a.get("data-adid") or "").strip(),
                             "href": (a.get("data-href") or "").strip(),
                             "ld": [], "texts": []}
                self._article_depth = 1
            elif self._cur is not None:
                self._article_depth += 1
            return
        if self._cur is None:
            return
        if tag in ("svg", "style"):
            self._skip_depth += 1
        elif tag in ("h2", "h3"):
            self._heading_depth += 1
        elif tag == "script" and (a.get("type") or "") == "application/ld+json":
            self._in_ld = True

    def handle_endtag(self, tag: str) -> None:
        if self._cur is None:
            return
        if tag == "article":
            self._article_depth -= 1
            if self._article_depth <= 0:
                self.cards.append(self._cur)
                self._cur = None
                self._skip_depth = self._heading_depth = 0
                self._in_ld = False
        elif tag in ("svg", "style") and self._skip_depth:
            self._skip_depth -= 1
        elif tag in ("h2", "h3") and self._heading_depth:
            self._heading_depth -= 1
        elif tag == "script":
            self._in_ld = False

    def handle_data(self, data: str) -> None:
        if self._cur is None or self._skip_depth:
            return
        if self._in_ld:
            self._cur["ld"].append(data)
            return
        txt = data.replace("­", "").replace("​", "").strip()
        if txt:
            self._cur["texts"].append((self._heading_depth > 0, txt))


def _card_to_row(card: dict[str, Any], kind: str, query_id: int) -> Optional[dict[str, Any]]:
    """Карточка из _CardParser → dict-строка scout_listings."""
    ad_id = card.get("ad_id") or ""
    if not ad_id:
        return None
    href = card.get("href") or ""
    url = (BASE + href) if href.startswith("/") else (href or None)

    # title + description из JSON-LD (надёжнее DOM)
    title = ""
    description = ""
    ld_raw = "".join(card.get("ld") or []).strip()
    if ld_raw:
        try:
            data = json.loads(ld_raw)
            title = (data.get("title") or data.get("name") or "").strip()
            description = (data.get("description") or "").strip()
        except Exception:
            pass

    texts: list[tuple[bool, str]] = card.get("texts") or []
    if not title:
        title = next((t for h, t in texts if h), "")

    price_raw = ""
    plz_raw = ""
    posted_raw = ""
    tags: list[str] = []
    for is_heading, t in texts:
        if is_heading:
            continue
        if not price_raw and _PRICE_RE.fullmatch(t):
            price_raw = t  # первая цена — актуальная (вторая — зачёркнутая старая)
        elif not plz_raw and _PLZ_RE.fullmatch(t):
            plz_raw = t
        elif not posted_raw and _POSTED_RE.fullmatch(t):
            posted_raw = t
        elif len(t) <= 50 and _TAG_RE.fullmatch(t):
            tags.append(t)
    if not description:
        description = next((t for h, t in texts if not h and len(t) > 40 and t != title), "")

    price_eur, negotiable = parse_price(price_raw)
    plz, city = parse_location(plz_raw)
    shipping = 1 if any("versand" in t.lower() and "kein" not in t.lower() for t in tags) else 0

    blob = f"{title}\n{description}"
    row: dict[str, Any] = {
        "ad_id": ad_id,
        "kind": kind,
        "title": title or None,
        "url": url,
        "price_eur": price_eur,
        "price_raw": price_raw or None,
        "negotiable": 1 if negotiable else 0,
        "plz": plz,
        "city": city,
        "bundesland": plz_to_bundesland(plz),
        "description": (description[:600] or None),
        "posted_raw": posted_raw or None,
        "shipping": shipping,
        "query_id": query_id,
        "model_family": extract_model_family(blob),
        "fuel": None, "gearbox": None, "year": None, "ez_raw": None,
        "mileage_km": None, "part_type": None, "condition": None,
    }

    if kind == "car":
        mileage, ez_raw, year = parse_car_tags(tags)
        row["mileage_km"] = mileage
        row["ez_raw"] = ez_raw
        row["year"] = year or extract_year_generic(blob)
        row["fuel"] = extract_fuel(blob)
        row["gearbox"] = extract_gearbox(blob)
    else:  # part
        row["part_type"] = extract_part_type(blob)
        row["condition"] = extract_condition(blob)
        row["year"] = extract_year_generic(blob)
        row["fuel"] = extract_fuel(blob)  # электро-запчасти бывают релевантны

    return row


def parse_search_html(html: str, kind: str, query_id: int) -> list[dict[str, Any]]:
    """HTML страницы поиска → список dict-строк (порядок выдачи, без дедупа)."""
    parser = _CardParser()
    try:
        parser.feed(html or "")
        parser.close()
    except Exception as e:  # битый HTML не должен ронять весь прогон
        logger.warning("scout: html parse error: %s", e)
    out: list[dict[str, Any]] = []
    for card in parser.cards:
        try:
            row = _card_to_row(card, kind, query_id)
        except Exception as e:
            logger.debug("scout: card parse fail: %s", e)
            continue
        if row:
            out.append(row)
    return out


# Платные TOP-объявления: флаг лежит не в <article>, а в JSON-пропсах острова
# выдачи ("topAd":[0,true]), рядом с id объявления. Берём ближайший id перед флагом.
_TOP_FLAG_RE = re.compile(r'"topAd":\[0,(true|false)\]')
_PROPS_ID_RE = re.compile(r'"(?:id|adId)":\[0,"?(\d{8,12})')


def parse_top_flags(html: str, ad_ids: Optional[set[str]] = None) -> dict[str, bool]:
    """ad_id → является ли платным TOP-объявлением. Пусто, если вёрстка изменилась.

    ad_ids — id карточек страницы: флаг приписывается только ближайшему ПРЕДШЕСТВУЮЩЕМУ id
    из этого набора (не id картинки/пользователя). Покрытие проверяет вызывающий.
    """
    import html as _html
    txt = _html.unescape(html or "")
    out: dict[str, bool] = {}
    for m in _TOP_FLAG_RE.finditer(txt):
        ids = _PROPS_ID_RE.findall(txt, max(0, m.start() - 4000), m.start())
        if ad_ids is not None:
            ids = [i for i in ids if i in ad_ids]
        if ids:
            out.setdefault(ids[-1], m.group(1) == "true")
    return out


def looks_like_results_page(html: str) -> bool:
    """Это нормальная выдача (есть карточки или явное «ничего не найдено»)?"""
    return bool(html) and ("data-adid=" in html or bool(_EMPTY_RE.search(html)))


def _accept_cookies(page: Any) -> None:
    for sel in ("#gdpr-banner-accept", "button:has-text('Alle akzeptieren')",
                "button:has-text('Akzeptieren')"):
        try:
            b = page.query_selector(sel)
            if b:
                b.click(timeout=2000)
                page.wait_for_timeout(400)
                return
        except Exception:
            continue


class _BrowserFallback:
    """Ленивый Playwright: поднимается только если HTTP-ответ подозрительный."""

    def __init__(self) -> None:
        self._pw: Any = None
        self._browser: Any = None

    def get(self, url: str) -> str:
        if self._browser is None:
            from playwright.sync_api import sync_playwright
            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.launch(headless=True)
        # Свежий context на каждую навигацию: Kleinanzeigen отдаёт cookie-wall без
        # карточек со 2-й навигации в той же browser-сессии (анти-бот эвристика).
        ctx = self._browser.new_context(user_agent=_UA, locale="de-DE",
                                        viewport={"width": 1366, "height": 1000})
        try:
            page = ctx.new_page()
            page.goto(url, timeout=40000, wait_until="domcontentloaded")
            _accept_cookies(page)
            try:
                page.wait_for_selector("article[data-adid]", timeout=12000)
            except Exception:
                pass
            return page.content()
        finally:
            ctx.close()

    def close(self) -> None:
        try:
            if self._browser is not None:
                self._browser.close()
            if self._pw is not None:
                self._pw.stop()
        except Exception:
            logger.debug("scout: browser close fail", exc_info=True)


def fetch_search_page(client: httpx.Client, url: str,
                      browser: Optional[_BrowserFallback] = None) -> str:
    """HTML страницы поиска: httpx → (если подозрительно) Playwright.

    404 на seite:N — штатный конец пагинации → ''.
    ScoutFetchError — ни один способ не дал похожую на выдачу страницу.
    """
    try:
        r = client.get(url)
        if r.status_code == 404:
            return ""
        if r.status_code == 200 and looks_like_results_page(r.text):
            return r.text
        reason = f"http {r.status_code}, {len(r.text)} байт, карточек нет"
    except httpx.HTTPError as e:
        reason = f"http error: {e}"

    if browser is None:
        raise ScoutFetchError(reason)
    logger.warning("scout: %s → %s; пробую Playwright", url, reason)
    try:
        html = browser.get(url)
    except Exception as e:
        raise ScoutFetchError(f"{reason}; playwright: {e}") from e
    if looks_like_results_page(html):
        return html
    raise ScoutFetchError(f"{reason}; playwright: тоже без карточек")


def scrape_query(
    client: httpx.Client,
    query: Any,
    page_delay_sec: float = 1.5,
    browser: Optional[_BrowserFallback] = None,
    stats: Optional[dict[str, Any]] = None,
) -> list[dict[str, Any]]:
    """Проскрапить один запрос постранично. Возвращает список dict-строк (с дедупом по ad_id).

    Каждая строка дополнительно несёт место в выдаче: page (страница), pos (сквозное
    место с 1), is_top (1 — платное TOP, 0 — нет, None — не удалось понять). Колонок
    scout_listings это не меняет. stats (если передан) получает {'pages': N}.
    """
    kind = query["kind"]
    category = query["category"]
    keywords = query["keywords"]
    qid = query["id"]
    max_pages = max(1, int(query["max_pages"] or 1))

    seen_ids: set[str] = set()
    out: list[dict[str, Any]] = []

    for pnum in range(1, max_pages + 1):
        url = build_search_url(keywords, category, pnum)
        try:
            html = fetch_search_page(client, url, browser)
        except ScoutFetchError:
            if pnum == 1:
                raise  # первая страница не загрузилась — это ошибка запроса
            logger.warning("scout: q=%s стр.%s не загрузилась — стоп пагинации", qid, pnum)
            if stats is not None:
                stats["partial_error"] = f"стр. {pnum} не загрузилась"
            break
        rows = parse_search_html(html, kind, qid)
        if not rows:
            break
        if stats is not None:
            stats["pages"] = pnum
        top = parse_top_flags(html, {r["ad_id"] for r in rows})
        new_on_page = 0
        for row in rows:
            aid = row["ad_id"]
            if aid in seen_ids:
                continue
            seen_ids.add(aid)
            row["page"] = pnum
            row["pos"] = len(out) + 1
            row["is_top"] = (1 if top[aid] else 0) if aid in top else None
            out.append(row)
            new_on_page += 1
        # если страница вернула < 20 карточек — последняя страница
        if len(rows) < 20 or new_on_page == 0:
            break
        if pnum < max_pages:
            time.sleep(page_delay_sec)

    return out


def run_scout(
    query_ids: Optional[list[int]] = None,
    full_run: bool = False,
    page_delay_sec: float = 1.5,
    verify: bool = True,
) -> dict[str, Any]:
    """Прогнать разведку.

    query_ids=None → все enabled запросы (это «полный прогон»).
    full_run=True (или query_ids=None) → после прогона объявления, которых НЕ
      видели дольше scout_stale_days дней, помечаются active=0 (сняты/проданы).
      Деактивация по ВОЗРАСТУ (не «не виден в этом прогоне») + пропуск kind с 0
      результатов — чтобы упавший/заблокированный прогон не обнулял базу.
    verify=True → после скрапинга прогнать Haiku-проверку типа новых объявлений.

    Возвращает сводку: {ran, cars_new, parts_new, total_seen, errors, by_query, ...}.
    """
    if query_ids is None:
        queries = db.list_scout_queries(only_enabled=True)
        full_run = True
    else:
        queries = [q for q in (db.get_scout_query(i) for i in query_ids) if q]

    summary: dict[str, Any] = {
        "ran": 0, "cars_new": 0, "parts_new": 0, "total_seen": 0,
        "errors": [], "by_query": [], "kinds": set(), "seen_by_kind": {},
        "deactivated": 0, "verify": None, "new_listings": [],
    }
    if not queries:
        return summary

    browser = _BrowserFallback()
    try:
        with httpx.Client(headers=_HEADERS, timeout=30.0, follow_redirects=True) as client:
            for q in queries:
                q_started = utcnow().isoformat()
                q_stats: dict[str, Any] = {"pages": 0}
                try:
                    rows = scrape_query(client, q, page_delay_sec=page_delay_sec,
                                        browser=browser, stats=q_stats)
                except Exception as e:
                    logger.exception("scout: query %s failed", q["id"])
                    summary["errors"].append(f"q{q['id']} ({q['keywords']}): {e}")
                    _record_market(q, [], 0, str(e), q_started)
                    continue
                _record_market(q, rows, q_stats["pages"], None, q_started)
                new_count = 0
                for row in rows:
                    is_new = db.upsert_scout_listing(row)
                    if is_new:
                        new_count += 1
                        if row["kind"] == "car":
                            summary["cars_new"] += 1
                        else:
                            summary["parts_new"] += 1
                        summary["new_listings"].append({
                            "ad_id": row["ad_id"], "kind": row["kind"], "title": row["title"],
                            "price_raw": row["price_raw"], "price_eur": row["price_eur"],
                            "url": row["url"],
                        })
                summary["total_seen"] += len(rows)
                summary["ran"] += 1
                summary["kinds"].add(q["kind"])
                summary["seen_by_kind"][q["kind"]] = (
                    summary["seen_by_kind"].get(q["kind"], 0) + len(rows))
                db.update_scout_query(
                    q["id"],
                    last_run_at=utcnow().isoformat(),
                    last_count=len(rows),
                )
                summary["by_query"].append({
                    "id": q["id"], "keywords": q["keywords"],
                    "kind": q["kind"], "found": len(rows), "new": new_count,
                })
                time.sleep(page_delay_sec)
    finally:
        browser.close()

    # Деактивировать устаревшие — ПО ВОЗРАСТУ (last_seen старше scout_stale_days),
    # и только для kind, по которому реально что-то нашли в этот раз (иначе блокировка
    # сайта → 0 результатов → не трогаем базу).
    if full_run:
        cutoff = (utcnow() - timedelta(days=config.scout_stale_days())).isoformat()
        for kind in summary["kinds"]:
            if summary["seen_by_kind"].get(kind, 0) <= 0:
                logger.warning("scout: kind=%s дал 0 результатов — деактивацию пропускаем", kind)
                continue
            try:
                n = db.deactivate_stale_scout_listings(kind, cutoff)
                summary["deactivated"] += n
                if n:
                    logger.info("scout: deactivated %d stale %s listings (>%dd)",
                                n, kind, config.scout_stale_days())
            except Exception:
                logger.exception("scout: deactivate stale fail")

    # Haiku-проверка типа новых/непроверенных объявлений
    if verify:
        try:
            summary["verify"] = verify_listings()
        except Exception as e:  # noqa: BLE001
            logger.exception("scout: verify_listings fail")
            summary["errors"].append(f"verify: {e}")

        # Пересчитать cars_new/parts_new/new_listings по РЕЗУЛЬТАТУ проверки, а не
        # по сырому kind поискового запроса — иначе ложные совпадения (напр. Citroën
        # C4 Picasso/Spacetourer под запрос 'citroen spacetourer', которые Haiku
        # верно отбраковывает в 'other') всё равно лезут в дайджест как «новая машина».
        try:
            eff = db.get_scout_effective_kinds(
                [it["ad_id"] for it in summary["new_listings"]]
            )
            filtered = []
            cars_new = parts_new = 0
            for it in summary["new_listings"]:
                k = eff.get(it["ad_id"], it["kind"])
                if k not in ("car", "part"):
                    continue
                it["kind"] = k
                filtered.append(it)
                if k == "car":
                    cars_new += 1
                else:
                    parts_new += 1
            summary["new_listings"] = filtered
            summary["cars_new"] = cars_new
            summary["parts_new"] = parts_new
        except Exception:
            logger.exception("scout: post-verify digest filter fail")

    summary["kinds"] = sorted(summary["kinds"])
    return summary


def _record_market(query: Any, rows: list[dict[str, Any]], pages: int,
                   error: Optional[str], started_at: str) -> None:
    """Записать места в выдаче и изменения цен (модуль market) — только для запчастей.

    Ошибка записи не должна ронять прогон scout: данные scout уже сохранены.
    """
    if query["kind"] != "part":
        return
    known = sum(1 for r in rows if r.get("is_top") is not None)
    if rows and known / len(rows) < 0.9:
        # Вёрстка изменилась: без флага TOP платные объявления считаются органикой и
        # позиции завышаются. ERROR — чтобы hourly-монитор логов это показал.
        logger.error("scout: флаг TOP распознан у %d из %d карточек (q=%s) — проверить parse_top_flags",
                     known, len(rows), query["id"])
    try:
        from modules import db_market
        db_market.record_scrape(source="scout", keywords=query["keywords"],
                                category=query["category"], query_ref=query["id"],
                                rows=rows, pages=pages, error=error, started_at=started_at)
    except Exception:  # noqa: BLE001
        logger.exception("scout: запись истории выдачи (market) не удалась, q=%s", query["id"])


def verify_listings(batch_size: int = 25, max_items: int = 1000) -> dict[str, Any]:
    """Haiku-проверка типа (car/part/other) для непроверенных активных объявлений.

    Батчами по batch_size. Возвращает {checked, changed, by_type, cost_usd}.
    changed — сколько объявлений Haiku переклассифицировала относительно kind-источника.
    """
    rows = db.list_unverified_scout_listings(limit=max_items)
    result = {"checked": 0, "changed": 0, "by_type": {"car": 0, "part": 0, "other": 0},
              "cost_usd": 0.0}
    if not rows:
        return result
    # few-shot: учим Haiku на операторских правках
    examples = [dict(c) for c in db.recent_scout_corrections(limit=30)]
    for i in range(0, len(rows), batch_size):
        batch = rows[i:i + batch_size]
        items = [{"ad_id": r["ad_id"], "title": r["title"], "description": r["description"]}
                 for r in batch]
        try:
            res = claude_scout.classify_scout_listings(items, examples=examples)
        except Exception:
            logger.exception("scout: classify batch fail")
            continue
        result["cost_usd"] += res.get("cost_usd", 0.0)
        vmap = res["map"]
        for r in batch:
            v = vmap.get(str(r["ad_id"]))
            if not v:
                continue
            db.set_scout_verified_kind(r["ad_id"], v)
            result["checked"] += 1
            result["by_type"][v] = result["by_type"].get(v, 0) + 1
            if v != r["kind"]:
                result["changed"] += 1
        time.sleep(0.2)
    logger.info("scout: verify checked=%d changed=%d by=%s cost=$%.4f",
                result["checked"], result["changed"], result["by_type"], result["cost_usd"])
    return result


if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.INFO)
    db.init_db()
    ids = [int(x) for x in sys.argv[1:]] or None
    print(json.dumps(run_scout(ids), ensure_ascii=False, indent=2))
