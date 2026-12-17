import argparse
import html
import json
import math
import re
import sys
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse


FEEDS = (
    "https://news.un.org/feed/subscribe/ru/news/topic/climate-and-environment/feed/rss.xml",
    "https://news.un.org/feed/subscribe/ru/news/all/rss.xml",
    "https://feeds.bbci.co.uk/russian/rss.xml",
)

CLIMATE_STEMS = (
    "климат", "потеплен", "выброс", "парников", "углерод", "эколог", "засух", "наводн",
    "пожар", "ледник", "жара", "жару", "жары", "энергетик", "возобновляем", "окружающ",
    "экосистем", "озонов", "стихийн", "урожа", "океан", "эль-ниньо", "метан",
)

STOP = frozenset(
    "и в во не что он на я с со как а то все она так его но да ты к у же вы за бы по "
    "только ее мне было вот от меня еще нет о из ему теперь когда даже ну вдруг ли "
    "если уже или ни быть был него до вас опять уж вам ведь там потом себя ничего "
    "ей может они тут где есть надо ней для мы тебя их чем была сам чтоб без будто "
    "чего раз тоже себе под будет тогда кто этот того потому этого какой совсем ним "
    "здесь этом один почти мой тем чтобы нее сейчас были куда зачем всех the and for "
    "with are was were been its this that these those has have had not but they their "
    "she you will would can could may might also than then there which who what when "
    "where from into over about".split()
)

TOPICS = {
    "Энергетика": ("энерг", "солнечн", "ветр", "угол", "нефт", "газ", "атомн", "energy",
                   "solar", "wind", "coal", "oil", "renewable", "nuclear", "fuel", "power"),
    "Выбросы и политика": ("выброс", "углерод", "парижск", "соглаш", "саммит", "налог",
                           "emission", "carbon", "paris", "treaty", "policy", "government",
                           "tax", "pledge", "summit"),
    "Погода и катастрофы": ("наводн", "засух", "пожар", "жара", "ураган", "шторм", "аномал",
                            "flood", "drought", "wildfire", "heat", "hurricane", "storm",
                            "cyclone"),
    "Наука и данные": ("учён", "учен", "исслед", "температур", "ледник", "океан", "лёд",
                       "study", "research", "scientist", "temperature", "glacier", "ocean",
                       "ice", "data", "satellite"),
    "Экономика": ("инвест", "рынок", "цен", "бизнес", "эконом", "банк", "econom", "market",
                  "invest", "cost", "business", "bank", "finance"),
    "Природа": ("лес", "животн", "коралл", "биоразнообраз", "forest", "species", "wildlife",
                "coral", "biodiversity", "nature"),
}

RULES = (
    (r"\d+(?:[.,]\d+)?\s?(?:%|процент|percent|per cent)",
     "Статистика: проверьте источник и год данных", 2),
    (r"\d[\d.,]*\s?(?:млрд|млн|тыс|миллиард\w*|миллион\w*|billion|million|thousand|гигатонн|gigatonne)",
     "Крупные числа: сверьте с первоисточником", 1),
    (r"\b(?:всегда|никогда|все учёные|все ученые|100\s?%|полностью|абсолютно|always|never|"
     r"all scientists|everyone knows|completely|absolutely)\b",
     "Абсолютная формулировка", 2),
    (r"\b(?:доказано|доказали|доказывает|неопровержим\w*|proves?|proven|undeniable|irrefutable)\b",
     "Категоричное «доказано»", 2),
    (r"\b(?:по слухам|источники сообщают|как сообщили чиновники|по сообщениям неназванных|говорят, что|эксперты считают|по мнению экспертов|"
     r"sources say|some say|experts say|it is said|reportedly|critics claim)\b",
     "Неназванный источник", 2),
    (r"\b(?:шок\w*|сенсаци\w*|скрывают|заговор\w*|обман\w*|афер\w*|миф\w*|shocking|bombshell|"
     r"cover-?up|hoax|conspiracy|scam|myth)\b",
     "Сенсационная лексика", 3),
    (r"\b(?:приведёт к|приведет к|вызовет|станет причиной|will cause|will lead to|"
     r"will destroy|will end)\b",
     "Прогноз или причинно-следственная связь", 1),
)
COMPILED = tuple((re.compile(p, re.IGNORECASE), r, w) for p, r, w in RULES)


@dataclass
class Flag:
    sentence: str
    reasons: list
    score: int


@dataclass
class Article:
    title: str
    text: str
    link: str = ""
    keywords: list = field(default_factory=list)
    summary: str = ""
    topics: list = field(default_factory=list)
    flags: list = field(default_factory=list)
    risk: str = ""


DEMO = (
    Article("Учёные: ледники Альп потеряли 10% объёма за два года",
            "Новое исследование показало, что ледники Альп потеряли около 10% объёма за последние "
            "два года. Учёные связывают это с рекордной жарой летом. Авторы отмечают, что данные "
            "спутников требуют дополнительной калибровки. Ледники являются важным источником "
            "пресной воды для Европы."),
    Article("ШОК: климатический заговор раскрыт! Всё это обман",
            "Источники сообщают, что все учёные скрывают правду о температурах. Доказано, что "
            "климат никогда не менялся без участия человека на 100%. Эта сенсация приведёт к "
            "краху целых отраслей."),
    Article("Солнечная энергетика впервые обогнала угольную в Евросоюзе",
            "Солнечные и ветровые электростанции выработали больше электроэнергии, чем угольные, "
            "говорится в новом отчёте об энергетике. Выработка солнечной энергии выросла на 25% "
            "по сравнению с прошлым годом. Аналитики считают, что этот переход приведёт к "
            "снижению выбросов и более дешёвой энергии. Инвестиции в возобновляемую энергетику "
            "достигли рекордного уровня."),
    Article("Сезон лесных пожаров в Канаде побил рекорды",
            "В этом году пожары охватили более 15 миллионов гектаров, как сообщили чиновники. "
            "Дым от пожаров ухудшил качество воздуха в нескольких городах. По мнению экспертов, "
            "более жаркая и сухая погода делает экстремальные пожары вероятнее. Засуха усилилась "
            "в западных провинциях."),
    Article("Саммит по климату: страны обсудили новые обязательства по выбросам",
            "На саммите правительства обсудили сокращение выбросов углерода и налог на выбросы. "
            "Представители бизнеса заявили о готовности увеличить инвестиции в зелёную "
            "энергетику. Итоговое соглашение пока не подписано."),
    Article("Коралловые рифы страдают от повышения температуры океана",
            "Исследователи сообщили о массовом обесцвечивании кораллов в нескольких регионах. "
            "Температура воды в океане в этом сезоне оказалась выше средней. Биологи подчёркивают, "
            "что часть рифов способна восстановиться при снижении нагрузки на экосистему."),
    Article("Ветроэнергетика: мощности морских ветропарков в Северном море выросли на 18%",
            "Операторы морских ветропарков сообщили о вводе новых мощностей в Северном море. "
            "Установленная мощность выросла на 18% за год. Аналитики считают, что дальнейший рост "
            "зависит от скорости выдачи разрешений и развития электрических сетей. Ветровая энергия "
            "остаётся одним из самых быстрорастущих источников электроэнергии."),
    Article("Площадь арктических льдов осталась ниже среднего многолетнего уровня",
            "Спутниковые наблюдения показали, что площадь морского льда в Арктике в конце лета "
            "осталась ниже среднего многолетнего уровня. Учёные отмечают, что толщина льда "
            "уменьшается быстрее, чем его площадь. Для точных выводов необходимы данные за "
            "несколько лет. Таяние льда влияет на уровень океана и на погоду в средних широтах."),
    Article("ВСЕГДА ТАК БЫЛО: блогер «доказал», что потепление — миф",
            "В популярном видео автор утверждает, что потепление всегда было естественным и никогда "
            "не зависело от человека. Он говорит, что учёные скрывают данные ради грантов. По мнению "
            "экспертов, которых автор не называет, всё это афера. Доказано, что холодная зима "
            "опровергает потепление на 100%."),
    Article("Города Европы вводят зоны с низким уровнем выбросов",
            "Несколько городов ввели ограничения для старых автомобилей в центральных районах. "
            "Мэрии заявили, что цель — улучшить качество воздуха и сократить выбросы углерода. "
            "Местные предприниматели обеспокоены ростом издержек. Результаты программы оценят "
            "через два года."),
    Article("Засуха в Средиземноморье снижает урожаи пшеницы",
            "Аграрии сообщают о падении урожая пшеницы на 12% в ряде регионов из-за затяжной засухи. "
            "По данным метеорологов, за зиму выпало меньше осадков, чем обычно. Правительства "
            "обсуждают поддержку фермеров и расширение систем орошения. Эксперты считают, что "
            "подобные сезоны будут повторяться чаще."),
    Article("Ураган вызвал наводнения и отключения электричества на побережье",
            "Ураган обрушился на побережье, вызвав наводнения и отключения электроэнергии в "
            "нескольких районах. Спасатели эвакуировали более 40 тыс. жителей. Власти предупредили, "
            "что уровень воды может оставаться высоким несколько дней. Учёные напоминают, что "
            "тёплая вода океана усиливает шторма."),
    Article("Электромобили: продажи растут, но электросети перегружены",
            "Продажи электромобилей выросли на 30% по сравнению с прошлым годом. Рынок зарядной "
            "инфраструктуры расширяется, однако в ряде стран сети остаются перегруженными. Банки и "
            "инвесторы увеличивают финансирование таких проектов. Аналитики отмечают, что цены на "
            "аккумуляторы продолжают снижаться."),
    Article("ШОК: климатический налог разорит всех, а чиновники скрывают правду",
            "Источники сообщают, что новый налог на выбросы полностью уничтожит малый бизнес. Это "
            "обман, о котором молчат в правительстве. Налог приведёт к росту цен на всё без "
            "исключения. Все учёные согласны, что это сенсационная афера."),
    Article("Темпы вырубки лесов в Амазонии замедлились",
            "Спутниковые данные показали замедление вырубки лесов в Амазонии по сравнению с прошлым "
            "годом. Экологи подчёркивают, что снижение нестабильно и зависит от политики властей. "
            "Леса поглощают углерод и сохраняют биоразнообразие. Исследователи предупреждают, что "
            "деградация лесов из-за пожаров остаётся проблемой."),
    Article("Метан из вечной мерзлоты: учёные уточнили оценки выбросов",
            "Исследователи уточнили оценки выбросов метана при таянии вечной мерзлоты. Новая модель "
            "показывает, что эти выбросы могут быть меньше предполагавшихся ранее, но "
            "неопределённость остаётся высокой. Авторы отмечают, что необходимы долгосрочные "
            "измерения на местах. Вечная мерзлота занимает значительную часть территории России."),
    Article("Атомная энергетика возвращается в повестку: новые реакторы и споры о цене",
            "Ряд стран объявили о планах строительства новых атомных реакторов. Сторонники отмечают, "
            "что атомная энергия не создаёт прямых выбросов углерода. Критики указывают на высокие "
            "затраты и долгие сроки строительства. Инвестиции в малые модульные реакторы выросли "
            "на 20%."),
    Article("Рекордная жара в городах: как защитить жителей",
            "Летом в нескольких городах температура превысила 40 градусов, как сообщили "
            "метеорологи. Врачи зафиксировали рост обращений из-за перегрева. Власти открыли пункты "
            "охлаждения и продлили работу фонтанов. Специалисты рекомендуют больше зелёных зон и "
            "светлых крыш для снижения жары."),
    Article("Климатические переговоры: развивающиеся страны просят больше денег на адаптацию",
            "На международной встрече представители развивающихся стран заявили о нехватке "
            "финансирования для адаптации к изменению климата. Развитые страны обещали увеличить "
            "помощь, но сроки не названы. По слухам, итоговое заявление может содержать новые "
            "обязательства по выбросам. Переговоры продолжатся на следующей неделе."),
    Article("Фермеры переходят на засухоустойчивые культуры",
            "Фермеры переходят на засухоустойчивые сорта, чтобы сохранить доходы при нерегулярных "
            "дождях. Местные кооперативы получили льготные кредиты в банках. Агрономы подчёркивают, "
            "что успех зависит от доступа к семенам и обучения."),
    Article("Сдвиг сезонов влияет на перелётных птиц и насекомых",
            "Биологи фиксируют, что весна в средних широтах наступает раньше, и перелётные птицы "
            "меняют сроки прилёта. Часть видов не успевает подстроиться под сезонное появление "
            "насекомых. Исследование охватило данные за несколько десятилетий. Авторы подчёркивают, "
            "что выводы относятся к конкретным регионам."),
    Article("Новый рекорд эффективности солнечных элементов: 33% в лаборатории",
            "Лаборатория сообщила о новом рекорде эффективности тандемных солнечных элементов — "
            "33%. Результат получен в лабораторных условиях и пока не подтверждён независимыми "
            "измерениями. До массового производства таких элементов может пройти несколько лет."),
    Article("Углеродный рынок: цены на квоты выросли на 15% за квартал",
            "Цены на квоты на выбросы углерода выросли на 15% за квартал. Трейдеры объясняют рост "
            "ожиданиями ужесточения правил. Промышленные компании заявляют о росте издержек. "
            "Некоторые аналитики считают, что рост будет временным."),
    Article("Проверка: правда ли, что «уровень океана не растёт»",
            "В соцсетях распространяют пост о том, что уровень океана никогда не растёт. Учёные "
            "отвечают, что измерения спутников и приливных станций показывают устойчивый рост "
            "уровня. Неопровержимых доказательств обратного автор поста не привёл. Эксперты по "
            "климату советуют сверять такие заявления с данными научных организаций."),
)


def strip_html(raw):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", raw or ""))).strip()


def load_feed(url, limit=10):
    request = urllib.request.Request(url, headers={"User-Agent": "climate-misinfo-ai/3.0"})
    with urllib.request.urlopen(request, timeout=15) as response:
        root = ET.fromstring(response.read())
    items = []
    for node in root.iter("item"):
        title = strip_html(node.findtext("title", ""))
        body = strip_html(node.findtext("description", ""))
        if title and body:
            items.append(Article(title, body, node.findtext("link", "")))
        if len(items) >= limit:
            break
    return items


def is_climate(article):
    text = (article.title + " " + article.text).lower()
    return any(stem in text for stem in CLIMATE_STEMS)


def load_all(feeds):
    articles = []
    seen = set()
    for url in feeds:
        try:
            for article in load_feed(url):
                if article.title not in seen and is_climate(article):
                    seen.add(article.title)
                    articles.append(article)
        except Exception as exc:
            print(f"[!] {url}: {exc}", file=sys.stderr)
    return articles


def tokens(text):
    return [w for w in re.findall(r"[a-zа-яё]{3,}", text.lower()) if w not in STOP]


def root_of(word):
    return word[:6]


def sentences(text):
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", text.strip()) if len(s.strip()) > 15]


class Pipeline:
    def __init__(self, articles):
        self.articles = articles
        self.docs = [tokens(a.title + " " + a.text) for a in articles]
        self.forms = defaultdict(Counter)
        for doc in self.docs:
            for word in doc:
                self.forms[root_of(word)][word] += 1
        self.df = Counter(root_of(w) for doc in self.docs for w in set(doc))

    def keywords(self, article, doc, top=6):
        roots = [root_of(w) for w in doc]
        counts = Counter(roots)
        n = len(self.docs)
        scores = {
            r: (c / len(roots)) * (math.log((1 + n) / (1 + self.df[r])) + 1)
            for r, c in counts.items()
        }
        best = sorted(scores, key=scores.get, reverse=True)[:top]
        article.keywords = [self.forms[r].most_common(1)[0][0] for r in best]

    def summary(self, article, count=2):
        parts = sentences(article.text)
        if len(parts) <= count:
            article.summary = " ".join(parts)
            return
        freq = Counter(root_of(w) for w in tokens(article.title + " " + article.text))

        def weight(sentence):
            ws = [root_of(w) for w in tokens(sentence)]
            return sum(freq[w] for w in ws) / (len(ws) or 1)

        chosen = sorted(sorted(range(len(parts)), key=lambda i: weight(parts[i]), reverse=True)[:count])
        article.summary = " ".join(parts[i] for i in chosen)

    def topics(self, article, doc):
        scores = {
            name: sum(1 for w in doc if w.startswith(stems))
            for name, stems in TOPICS.items()
        }
        ranked = [n for n, s in sorted(scores.items(), key=lambda kv: kv[1], reverse=True) if s]
        article.topics = ranked[:2] or ["Прочее"]

    def flags(self, article):
        found = []
        for sentence in sentences(article.title + ". " + article.text):
            hits = [(reason, w) for rx, reason, w in COMPILED if rx.search(sentence)]
            if hits:
                found.append(Flag(sentence, [r for r, _ in hits], sum(w for _, w in hits)))
        found.sort(key=lambda f: f.score, reverse=True)
        article.flags = found
        total = sum(f.score for f in found)
        article.risk = "высокий" if total >= 8 else "средний" if total >= 3 else "низкий"

    def run(self):
        for index, article in enumerate(self.articles):
            doc = self.docs[index]
            self.keywords(article, doc)
            self.summary(article)
            self.topics(article, doc)
            self.flags(article)
        return self.articles


MARK = {"высокий": "[!!!]", "средний": "[!!]", "низкий": "[ok]"}


def render(articles):
    groups = defaultdict(list)
    for a in articles:
        groups[a.topics[0]].append(a)
    lines = []
    for topic in sorted(groups):
        lines.append(f"\n=== {topic} ({len(groups[topic])}) ===")
        for a in groups[topic]:
            lines.append(f"\n{MARK[a.risk]} {a.title}")
            if a.link:
                lines.append(f"    {a.link}")
            lines.append(f"    Ключевые слова: {', '.join(a.keywords)}")
            lines.append(f"    Пересказ: {a.summary}")
            lines.append(f"    Риск: {a.risk}")
            for f in a.flags[:3]:
                lines.append(f"      > {f.sentence}")
                lines.extend(f"          - {r}" for r in f.reasons)
    return "\n".join(lines)


CACHE_TTL = 600
MAX_TEXT = 20000

state = {"articles": [], "loaded": 0.0, "demo": False, "source": "rss"}
lock = threading.Lock()


def build_news(force=False, demo=False):
    with lock:
        fresh = time.time() - state["loaded"] < CACHE_TTL
        if state["articles"] and fresh and not force:
            return state
        raw = [] if demo else load_all(FEEDS)
        source = "rss"
        if not raw:
            raw = [Article(a.title, a.text, a.link) for a in DEMO]
            source = "demo"
        state["articles"] = [asdict(a) for a in Pipeline(raw).run()]
        state["loaded"] = time.time()
        state["source"] = source
        return state


def check_text(text):
    article = Article("", text.strip()[:MAX_TEXT])
    return asdict(Pipeline([article]).run()[0])


PAGE = """<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Климат без фейков</title>
<style>
:root{--bg:#f6f7f4;--card:#fff;--text:#1d2420;--muted:#65706a;--line:#e1e5df;--accent:#1f7a5c;
--hi:#c0392b;--mid:#c98a07;--lo:#2e8b57;--mark:#fff1b8}
@media (prefers-color-scheme:dark){:root{--bg:#121714;--card:#1a211d;--text:#e6ece8;--muted:#9aa7a0;
--line:#2a342e;--accent:#4fc3a1;--hi:#ff7b6b;--mid:#f0b429;--lo:#5fd08f;--mark:#4a3f10}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:16px/1.55 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
header{padding:32px 20px 12px;max-width:980px;margin:0 auto}
h1{margin:0 0 4px;font-size:28px}
header p{margin:0;color:var(--muted)}
main{max-width:980px;margin:0 auto;padding:12px 20px 60px}
nav{display:flex;gap:8px;flex-wrap:wrap;margin:16px 0}
button{font:inherit;cursor:pointer;border:1px solid var(--line);background:var(--card);color:var(--text);
padding:8px 14px;border-radius:999px}
button.on,button.primary{background:var(--accent);border-color:var(--accent);color:#fff}
.tabs button{border-radius:8px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:18px;margin:14px 0}
.card h3{margin:0 0 6px;font-size:18px}
.meta{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:6px 0}
.tag{font-size:13px;padding:2px 10px;border-radius:999px;border:1px solid var(--line);color:var(--muted)}
.kw{background:rgba(31,122,92,.12);color:var(--accent);border-color:transparent}
.risk{font-weight:600;font-size:13px;padding:2px 10px;border-radius:999px;color:#fff}
.risk.высокий{background:var(--hi)}.risk.средний{background:var(--mid)}.risk.низкий{background:var(--lo)}
.flag{border-left:3px solid var(--mid);padding:6px 12px;margin:8px 0;background:rgba(201,138,7,.07);border-radius:0 8px 8px 0}
.flag ul{margin:4px 0 0;padding-left:18px;color:var(--muted);font-size:14px}
mark{background:var(--mark);color:inherit;padding:0 2px;border-radius:3px}
textarea{width:100%;min-height:160px;padding:12px;font:inherit;color:var(--text);background:var(--card);
border:1px solid var(--line);border-radius:12px;resize:vertical}
.status{color:var(--muted);font-size:14px;margin:6px 0}
a{color:var(--accent)}
.hidden{display:none}
footer{color:var(--muted);font-size:13px;margin-top:30px}
</style>
</head>
<body>
<header>
<h1>🌍 Климат без фейков</h1>
<p>Новости о климате: темы, ключевые слова, пересказ и утверждения, которые стоит проверить.</p>
</header>
<main>
<div class="tabs" style="display:flex;gap:8px">
<button id="tabNews" class="on">Новости</button>
<button id="tabCheck">Проверить текст</button>
</div>

<section id="news">
<nav id="topics"></nav>
<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
<button id="refresh" class="primary">Обновить</button>
<label><input type="checkbox" id="onlyRisk"> только с пометками</label>
<span class="status" id="status"></span>
</div>
<div id="list"></div>
</section>

<section id="check" class="hidden">
<p class="status">Вставьте текст новости или поста: программа выделит утверждения, требующие проверки.</p>
<textarea id="input" placeholder="Вставьте текст сюда..."></textarea>
<div style="margin-top:10px"><button id="go" class="primary">Проверить</button></div>
<div id="result"></div>
</section>

<footer>Пометки основаны на эвристиках и не являются вердиктом. Сверяйтесь с первоисточниками: МГЭИК, ВМО, ЮНЕП, Росгидромет.</footer>
</main>
<script>
const $ = id => document.getElementById(id);
const esc = s => String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let data = [], topic = 'Все';

function flagsHtml(flags, limit) {
  return flags.slice(0, limit).map(f =>
    '<div class="flag">' + esc(f.sentence) + '<ul>' + f.reasons.map(r => '<li>' + esc(r) + '</li>').join('') + '</ul></div>'
  ).join('');
}

function cardHtml(a) {
  const title = a.link ? '<a href="' + esc(a.link) + '" target="_blank" rel="noopener noreferrer">' + esc(a.title) + '</a>' : esc(a.title);
  return '<article class="card"><h3>' + title + '</h3>' +
    '<div class="meta"><span class="risk ' + esc(a.risk) + '">риск: ' + esc(a.risk) + '</span>' +
    a.topics.map(t => '<span class="tag">' + esc(t) + '</span>').join('') + '</div>' +
    '<div class="meta">' + a.keywords.map(k => '<span class="tag kw">#' + esc(k) + '</span>').join('') + '</div>' +
    '<p>' + esc(a.summary) + '</p>' + flagsHtml(a.flags, 3) + '</article>';
}

function renderTopics() {
  const names = ['Все', ...new Set(data.flatMap(a => a.topics.slice(0, 1)))].sort((a, b) => a === 'Все' ? -1 : b === 'Все' ? 1 : a.localeCompare(b));
  $('topics').innerHTML = names.map(n => '<button class="' + (n === topic ? 'on' : '') + '" data-t="' + esc(n) + '">' + esc(n) + '</button>').join('');
  $('topics').querySelectorAll('button').forEach(b => b.onclick = () => { topic = b.dataset.t; renderTopics(); renderList(); });
}

function renderList() {
  const only = $('onlyRisk').checked;
  const items = data.filter(a => (topic === 'Все' || a.topics[0] === topic) && (!only || a.flags.length));
  $('list').innerHTML = items.length ? items.map(cardHtml).join('') : '<p class="status">Ничего не найдено.</p>';
}

async function load(force) {
  $('status').textContent = 'Загрузка...';
  try {
    const r = await fetch('/api/news' + (force ? '?refresh=1' : ''));
    const j = await r.json();
    data = j.articles;
    $('status').textContent = (j.source === 'demo' ? 'Показаны примеры: ленты новостей недоступны. ' : '') + 'Статей: ' + data.length;
    renderTopics(); renderList();
  } catch (e) {
    $('status').textContent = 'Ошибка загрузки';
  }
}

function markText(text, flags) {
  let out = esc(text);
  flags.forEach(f => {
    const s = esc(f.sentence.replace(/^\\.\\s*/, ''));
    out = out.split(s).join('<mark>' + s + '</mark>');
  });
  return out;
}

async function check() {
  const text = $('input').value.trim();
  if (!text) return;
  $('result').innerHTML = '<p class="status">Анализ...</p>';
  const r = await fetch('/api/check', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({text})});
  const a = await r.json();
  if (a.error) { $('result').innerHTML = '<p class="status">' + esc(a.error) + '</p>'; return; }
  $('result').innerHTML = '<div class="card"><div class="meta"><span class="risk ' + esc(a.risk) + '">риск: ' + esc(a.risk) + '</span>' +
    a.topics.map(t => '<span class="tag">' + esc(t) + '</span>').join('') + '</div>' +
    '<div class="meta">' + a.keywords.map(k => '<span class="tag kw">#' + esc(k) + '</span>').join('') + '</div>' +
    '<p><b>Пересказ:</b> ' + esc(a.summary) + '</p>' +
    '<p>' + markText(text, a.flags) + '</p>' +
    (a.flags.length ? '<h3>Что проверить</h3>' + flagsHtml(a.flags, 20) : '<p class="status">Явных признаков не найдено.</p>') + '</div>';
}

function tab(name) {
  $('news').classList.toggle('hidden', name !== 'news');
  $('check').classList.toggle('hidden', name !== 'check');
  $('tabNews').classList.toggle('on', name === 'news');
  $('tabCheck').classList.toggle('on', name === 'check');
}

$('tabNews').onclick = () => tab('news');
$('tabCheck').onclick = () => tab('check');
$('refresh').onclick = () => load(true);
$('onlyRisk').onchange = renderList;
$('go').onclick = check;
load(false);
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    demo = False

    def send(self, code, body, ctype):
        payload = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def send_json(self, code, obj):
        self.send(code, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/":
            self.send(200, PAGE, "text/html; charset=utf-8")
        elif url.path == "/api/news":
            force = parse_qs(url.query).get("refresh") == ["1"]
            s = build_news(force=force, demo=self.demo)
            self.send_json(200, {"articles": s["articles"], "source": s["source"], "loaded": s["loaded"]})
        else:
            self.send_json(404, {"error": "not found"})

    def do_POST(self):
        if urlparse(self.path).path != "/api/check":
            return self.send_json(404, {"error": "not found"})
        try:
            length = int(self.headers.get("Content-Length", 0))
            if length > MAX_TEXT * 4:
                return self.send_json(413, {"error": "Текст слишком длинный"})
            text = json.loads(self.rfile.read(length) or b"{}").get("text", "")
        except (ValueError, AttributeError):
            return self.send_json(400, {"error": "Некорректный запрос"})
        if not isinstance(text, str) or len(text.strip()) < 20:
            return self.send_json(400, {"error": "Введите текст не короче 20 символов"})
        self.send_json(200, check_text(text))

    def log_message(self, fmt, *args):
        pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cli", action="store_true")
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--json", metavar="FILE")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    if args.cli:
        articles = list(DEMO) if args.demo else load_all(FEEDS)
        if not articles:
            articles = list(DEMO)
        result = Pipeline(articles).run()
        print(render(result))
        if args.json:
            with open(args.json, "w", encoding="utf-8") as fh:
                json.dump([asdict(a) for a in result], fh, ensure_ascii=False, indent=2)
        return

    Handler.demo = args.demo
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"Сайт: http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.server_close()


if __name__ == "__main__":
    main()
