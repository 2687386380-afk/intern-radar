"""多源抓取 + 智能分类引擎（仅依赖 Python 标准库）。

数据来源全部为公开、免登录接口：
  * Greenhouse 公开 Board API : https://boards-api.greenhouse.io/v1/boards/<slug>/jobs
  * Lever 公开 Postings API   : https://api.lever.co/v0/postings/<slug>?mode=json
  * GitHub 社区实时维护的岗位榜 : raw README 表格（SimplifyJobs / Pitt CSC）

真实性红线：只保留源站返回的真实公司名、岗位标题、地点、发布时间与官方申请链接；
解析失败或网络不可达时返回错误原因，绝不填充占位数据。
"""

from __future__ import annotations

import hashlib
import html as html_lib
import http.client
import json
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

USER_AGENT = "intern-radar/1.0 (local personal internship aggregator)"
DEFAULT_TIMEOUT = 20.0
DEFAULT_WORKERS = 10
DEFAULT_RETRIES = 2
RETRY_BACKOFF_SECONDS = 0.4
# 瞬时错误才重试：限流、网关抖动、服务端 5xx。4xx 属于源站明确拒绝，立即失败。
TRANSIENT_HTTP_CODES = frozenset({408, 425, 429, 500, 502, 503, 504})

JOB_TYPES = ("intern_summer", "intern_daily", "newgrad")
JOB_TYPE_LABELS = {
    "intern_summer": "寒暑假实习",
    "intern_daily": "日常实习 / Co-op",
    "newgrad": "校招 / New Grad",
}

DIRECTIONS = ("research", "ai_ml", "data_quant", "systems", "backend", "frontend")
DIRECTION_LABELS = {
    "research": "Research",
    "ai_ml": "AI / ML",
    "data_quant": "Data / Quant",
    "systems": "Systems / Infra",
    "backend": "Backend",
    "frontend": "Frontend",
}

REGIONS = ("US", "China", "Global/Remote")

# ---------------------------------------------------------------- 分类规则

# \b 保证 "International" / "Internal" 不会被误判成实习
INTERN_RE = re.compile(
    r"\b(intern|interns|internship|internships|co-?op|coop)\b|实习", re.I
)
COOP_RE = re.compile(r"\b(co-?op|coop)\b", re.I)
SEASON_RE = re.compile(r"\b(summer|winter|holiday|seasonal)\b|暑期|暑假|寒假|寒暑假|夏季|冬季", re.I)
SEMESTER_RE = re.compile(
    r"\b(fall|autumn|spring|semester|part[- ]time|off[- ]cycle|off[- ]season)\b|日常实习|学期",
    re.I,
)
NEWGRAD_RE = re.compile(
    r"\b(new\s?grad(?:uate)?s?|university graduate|college graduate|recent graduate"
    r"|early career|early talent|emerging talent|entry[- ]level|campus|grad(?:uate)? program"
    r"|associate (?:software|engineer)|engineer i)\b|校招|应届|秋招|春招|毕业生",
    re.I,
)
EXTRA_INTERN_RE = re.compile(r"\b(intern|interns|internship|internships|co-?op)\b", re.I)
EXTRA_NEWGRAD_RE = re.compile(
    r"\b(new\s?grad\w*|university recruiting|university graduate|early career"
    r"|early talent|emerging talent|campus)\b",
    re.I,
)

# 方向规则：按顺序匹配，第一条命中即主方向，全部命中进入 tags
DIRECTION_RULES = (
    ("research", re.compile(
        r"\b(research|phd|postdoc|post-doctoral|publication|researcher)\b|科研|研究院", re.I)),
    ("ai_ml", re.compile(
        r"\b(ai|ml|machine learning|deep learning|llm|llms|genai|generative ai|nlp"
        r"|natural language|computer vision|reinforcement learning|model training"
        r"|inference|mlops|transformer|diffusion|neural|agentic|ai/ml|ml engineer"
        r"|ai engineer)\b|人工智能|机器学习|深度学习|大模型|算法", re.I)),
    ("data_quant", re.compile(
        r"\b(data scien\w*|data engineer\w*|data analyst\w*|data platform|data warehouse"
        r"|analytics|analyst|quant\w*|trading|trader|statistic\w*|business intelligence"
        r"|bi engineer|etl)\b|数据|量化", re.I)),
    ("systems", re.compile(
        r"\b(systems?|infrastructure|infra|kernel|distributed|storage|compiler|database"
        r"|sre|site reliability|platform|cloud|network\w*|security|cyber\w*|embedded"
        r"|firmware|driver|low[- ]level|devops|reliability|robotics|hardware|asic|fpga"
        r"|silicon|chip)\b|系统|基础架构|架构", re.I)),
    ("backend", re.compile(
        r"\b(back[- ]?end|server|api|golang|java|python|software engineer\w*|swe|sde"
        r"|software development|developer|full[- ]?stack|fullstack)\b|后端|研发|开发", re.I)),
    ("frontend", re.compile(
        r"\b(front[- ]?end|ui engineer|web engineer|react|typescript|design engineer"
        r"|ux engineer|ios|android|mobile|full[- ]?stack|fullstack)\b|前端", re.I)),
)

CN_TOKENS = (
    "china", "beijing", "shanghai", "shenzhen", "hangzhou", "guangzhou", "chengdu",
    "nanjing", "wuhan", "xi'an", "xian", "suzhou", "tianjin", "chongqing", "hong kong",
    "taipei", "taiwan", "macau", "prc", "中国", "北京", "上海", "深圳", "杭州", "广州",
    "成都", "南京", "武汉", "西安", "苏州", "天津", "重庆", "香港", "台北", "台湾",
)
CA_TOKENS = (
    "canada", "toronto", "vancouver", "montreal", "ontario", "british columbia",
    "waterloo", "ottawa", "calgary", "alberta", "halifax", "quebec",
)
US_TOKENS = (
    "united states", "u.s.", "usa", "san francisco", "new york", "seattle", "austin",
    "boston", "chicago", "los angeles", "mountain view", "sunnyvale", "palo alto",
    "menlo park", "bellevue", "redmond", "denver", "atlanta", "miami", "dallas",
    "houston", "phoenix", "san diego", "san jose", "washington dc", "washington, d.c",
    "arlington", "pittsburgh", "philadelphia", "detroit", "minneapolis", "portland",
    "salt lake", "remote - us", "us remote", "us-remote", "california", "texas",
    "florida", "illinois", "massachusetts", "washington", "colorado", "georgia",
    "north carolina", "virginia", "oregon", "utah", "pennsylvania", "ohio", "michigan",
    "arizona", "nevada", "indiana", "missouri", "maryland", "wisconsin", "minnesota",
    "tennessee", "alabama", "kentucky", "iowa", "kansas", "nebraska", "oklahoma",
    "arkansas", "louisiana", "mississippi", "idaho", "montana", "wyoming", "alaska",
    "hawaii", "maine", "vermont", "new hampshire", "rhode island", "delaware",
    "west virginia", "south carolina", "south dakota", "north dakota", "connecticut",
    "new jersey", "new mexico",
)
US_ABBR_RE = re.compile(
    r",\s*(AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO"
    r"|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC)\b"
)

FLAG_EMOJIS = {
    "\U0001F525": "faang",          # 🔥 FAANG+
    "\U0001F393": "advanced_degree",  # 🎓 需硕博学历
    "\U0001F6C2": "no_sponsorship",   # 🛂 不提供签证赞助
    "\U0001F1FA\U0001F1F8": "us_citizenship",  # 🇺🇸 需美国籍
}
TAG_LABELS = {
    "faang": "FAANG+",
    "advanced_degree": "硕博优先",
    "no_sponsorship": "不赞助签证",
    "us_citizenship": "需美国籍",
}

# GitHub 榜单里的岗位都带 "0d / 12d / 1mo" 形式的相对年龄
AGE_RE = re.compile(r"(\d+)\s*(h|d|w|mo|m)", re.I)


class SourceError(Exception):
    """单个数据源不可用（网络、HTTP、解析）。"""


# ---------------------------------------------------------------- 工具函数

def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def clean(text) -> str:
    """去标签、解 HTML 实体、压缩空白。"""
    if text is None:
        return ""
    text = html_lib.unescape(str(text))
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def strip_flags(text: str) -> tuple[str, list[str]]:
    flags = []
    for emoji, name in FLAG_EMOJIS.items():
        if emoji in text:
            flags.append(name)
            text = text.replace(emoji, " ")
    return re.sub(r"\s+", " ", text).strip(), flags


def parse_iso(value) -> str | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return iso(dt)


def parse_age(age_raw: str, now: datetime) -> str | None:
    match = AGE_RE.search(age_raw or "")
    if not match:
        return None
    amount = int(match.group(1))
    unit = match.group(2).lower()
    delta = {
        "h": timedelta(hours=amount),
        "d": timedelta(days=amount),
        "w": timedelta(weeks=amount),
        "mo": timedelta(days=30 * amount),
        "m": timedelta(days=30 * amount),
    }[unit]
    return iso(now - delta)


# ---------------------------------------------------------------- 分类引擎

def detect_job_type(title: str, extra_text: str = "", default: str | None = None) -> str | None:
    """返回 intern_summer / intern_daily / newgrad / None（非目标岗位）。"""
    if INTERN_RE.search(title):
        if SEASON_RE.search(title):
            return "intern_summer"
        if SEMESTER_RE.search(title) or COOP_RE.search(title):
            return "intern_daily"
        return default if default in JOB_TYPES else "intern_summer"
    if NEWGRAD_RE.search(title):
        return "newgrad"
    if extra_text:
        if EXTRA_INTERN_RE.search(extra_text):
            return default if default in JOB_TYPES else "intern_summer"
        if EXTRA_NEWGRAD_RE.search(extra_text):
            return "newgrad"
    return None


def detect_directions(title: str) -> list[str]:
    return [name for name, rx in DIRECTION_RULES if rx.search(title)]


def detect_region(location: str) -> str:
    loc = (location or "").lower()
    if not loc:
        return "Global/Remote"
    if any(token in loc for token in CN_TOKENS):
        return "China"
    if any(token in loc for token in CA_TOKENS):
        return "Global/Remote"
    if any(token in loc for token in US_TOKENS) or US_ABBR_RE.search(location or ""):
        return "US"
    return "Global/Remote"


def build_uid(source: dict, raw: dict) -> str:
    stype = source.get("type")
    if stype in ("greenhouse", "lever"):
        return f"{stype}:{source['slug']}:{raw['external_id']}"
    digest = hashlib.sha1(
        "|".join(
            [raw.get("company", ""), raw.get("title", ""), raw.get("location", ""), raw.get("url", "")]
        ).encode("utf-8")
    ).hexdigest()[:16]
    return f"github:{source['id']}:{digest}"


def classify(raw: dict, source: dict, now: datetime) -> dict | None:
    """把源站原始记录变成入库记录；非目标岗位返回 None。"""
    title = clean(raw.get("title"))
    url = (raw.get("url") or "").strip()
    company = clean(raw.get("company")) or source.get("name", "")
    if not title or not url.lower().startswith(("http://", "https://")):
        return None

    job_type = detect_job_type(
        title, raw.get("extra_text", ""), source.get("default_job_type")
    )
    directions = detect_directions(title)
    if job_type is None or not directions:
        return None

    location = clean(raw.get("location"))
    flags = list(raw.get("flags") or [])
    tags = [DIRECTION_LABELS[d] for d in directions] + [TAG_LABELS[f] for f in flags if f in TAG_LABELS]

    return {
        "uid": build_uid(source, raw),
        "source_id": source.get("id", ""),
        "source_type": source.get("type", ""),
        "source_label": source.get("name", source.get("slug", "")),
        "company": company,
        "title": title,
        "location": location,
        "url": url,
        "job_type": job_type,
        "direction": directions[0],
        "region": detect_region(location),
        "tags": json.dumps(tags, ensure_ascii=False),
        "posted_at": raw.get("posted_at"),
        "deadline": raw.get("deadline"),
        "age_raw": raw.get("age_raw") or "",
        "synced_at": iso(now),
        "is_manual": 0,
    }


# ---------------------------------------------------------------- 解析器

def parse_greenhouse(payload: dict, source: dict) -> list[dict]:
    raws = []
    for item in (payload or {}).get("jobs") or []:
        title = clean(item.get("title"))
        url = item.get("absolute_url")
        jid = item.get("id")
        if not title or not url or jid is None:
            continue
        meta_values = []
        for meta in item.get("metadata") or []:
            value = meta.get("value")
            if isinstance(value, list):
                meta_values.extend(str(v) for v in value)
            elif value:
                meta_values.append(str(value))
        raws.append({
            "external_id": str(jid),
            "company": clean(item.get("company_name")) or source.get("name", ""),
            "title": title,
            "location": clean((item.get("location") or {}).get("name")),
            "url": url,
            "posted_at": parse_iso(item.get("first_published") or item.get("updated_at")),
            "deadline": parse_iso(item.get("application_deadline")),
            "extra_text": " ".join(meta_values),
            "flags": [],
            "age_raw": "",
        })
    return raws


def parse_lever(payload, source: dict) -> list[dict]:
    raws = []
    for item in payload or []:
        if not isinstance(item, dict):
            continue
        title = clean(item.get("text"))
        url = item.get("hostedUrl")
        jid = item.get("id")
        if not title or not url or not jid:
            continue
        categories = item.get("categories") or {}
        created = item.get("createdAt")
        posted_at = None
        if isinstance(created, (int, float)):
            posted_at = iso(datetime.fromtimestamp(created / 1000.0, tz=timezone.utc))
        raws.append({
            "external_id": str(jid),
            "company": source.get("name", ""),
            "title": title,
            "location": clean(categories.get("location")),
            "url": url,
            "posted_at": posted_at,
            "deadline": None,
            "extra_text": " ".join(
                str(v) for v in (
                    categories.get("team"), categories.get("department"),
                    item.get("workplaceType"),
                ) if v
            ),
            "flags": [],
            "age_raw": "",
        })
    return raws


def _extract_apply_url(cell_html: str) -> str:
    candidates = [
        (html_lib.unescape(href), inner)
        for href, inner in re.findall(r'<a\b[^>]*href="([^"]+)"[^>]*>(.*?)</a>', cell_html, re.S | re.I)
    ]
    candidates.extend(
        (url, label) for label, url in re.findall(r"\[([^\]]*)\]\(([^)\s]+)\)", cell_html)
    )
    if not candidates:
        return ""
    for href, inner in candidates:
        if re.search(r"apply", inner, re.I):
            return href
    for href, _inner in candidates:
        if "simplify.jobs" not in href:
            return href
    return candidates[0][0]


def _parse_html_rows(markdown: str) -> list[list[str]]:
    rows = []
    for row_html in re.findall(r"<tr>(.*?)</tr>", markdown, re.S | re.I):
        cells = re.findall(r"<td>(.*?)</td>", row_html, re.S | re.I)
        if len(cells) >= 5:
            rows.append(cells[:5])
    return rows


def _parse_pipe_rows(markdown: str) -> list[list[str]]:
    rows = []
    for line in markdown.splitlines():
        line = line.strip()
        if not line.startswith("|") or set(line) <= set("|-: "):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) < 5 or re.fullmatch(r"[-: ]+", cells[0]):
            continue
        if cells[0].lower() in ("company", "公司"):
            continue  # 表头
        rows.append(cells[:5])
    return rows


def parse_github_table(markdown: str, source: dict, now: datetime | None = None) -> list[dict]:
    """解析 SimplifyJobs / Pitt CSC 榜单的 README 表格（HTML 表格优先，兼容 Markdown 管道表）。"""
    now = now or utcnow()
    rows = _parse_html_rows(markdown or "")
    if not rows:
        rows = _parse_pipe_rows(markdown or "")

    raws = []
    for company_cell, role_cell, loc_cell, apply_cell, age_cell in rows:
        company_raw = clean(company_cell)
        role_raw = clean(role_cell)
        url = _extract_apply_url(apply_cell)
        if not company_raw or not role_raw or not url:
            continue
        company, company_flags = strip_flags(company_raw)
        role, role_flags = strip_flags(role_raw)
        age_raw = clean(age_cell)
        raws.append({
            "external_id": "",
            "company": company,
            "title": role,
            "location": clean(loc_cell),
            "url": url,
            "posted_at": parse_age(age_raw, now),
            "deadline": None,
            "extra_text": "",
            "flags": company_flags + role_flags,
            "age_raw": age_raw,
        })
    return raws


# ---------------------------------------------------------------- 网络抓取

def greenhouse_url(slug: str) -> str:
    return "https://boards-api.greenhouse.io/v1/boards/%s/jobs" % urllib.parse.quote(slug, safe="")


def lever_url(slug: str) -> str:
    return "https://api.lever.co/v0/postings/%s?mode=json" % urllib.parse.quote(slug, safe="")


_ssl_context: ssl.SSLContext | None = None
_ssl_context_lock = threading.Lock()


def ssl_context() -> ssl.SSLContext:
    """严格校验证书的默认上下文，额外容忍对端未发 close_notify 就断开（OpenSSL 3 视为错误）。"""
    global _ssl_context
    if _ssl_context is None:
        with _ssl_context_lock:
            if _ssl_context is None:
                context = ssl.create_default_context()
                context.options |= getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)
                _ssl_context = context
    return _ssl_context


def _open(url: str, timeout: float):
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"}
    )
    if url.lower().startswith("https://"):
        return urllib.request.urlopen(request, timeout=timeout, context=ssl_context())
    return urllib.request.urlopen(request, timeout=timeout)


def _fetch(url: str, timeout: float, retries: int, decode):
    last: Exception | None = None
    for attempt in range(retries + 1):
        try:
            with _open(url, timeout) as response:
                return decode(response.read())
        except urllib.error.HTTPError as exc:
            if exc.code not in TRANSIENT_HTTP_CODES:
                raise SourceError("HTTP %s %s" % (exc.code, exc.reason)) from exc
            last = exc
        except (
            urllib.error.URLError, http.client.HTTPException,  # 含 IncompleteRead / 截断响应
            TimeoutError, OSError, ValueError,
        ) as exc:
            last = exc
        if attempt < retries:
            time.sleep(RETRY_BACKOFF_SECONDS * (attempt + 1))
    raise SourceError("%s: %s" % (type(last).__name__, last))


def fetch_json(url: str, timeout: float = DEFAULT_TIMEOUT, retries: int = DEFAULT_RETRIES):
    return _fetch(url, timeout, retries, lambda raw: json.loads(raw.decode("utf-8", "replace")))


def fetch_text(url: str, timeout: float = DEFAULT_TIMEOUT, retries: int = DEFAULT_RETRIES) -> str:
    return _fetch(url, timeout, retries, lambda raw: raw.decode("utf-8", "replace"))


def describe_error(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        return "HTTP %s %s" % (exc.code, exc.reason)
    return "%s: %s" % (type(exc).__name__, exc)


# ---------------------------------------------------------------- 编排

def crawl_source(
    source: dict,
    fetch_json_fn=fetch_json,
    fetch_text_fn=fetch_text,
    timeout: float = DEFAULT_TIMEOUT,
    now: datetime | None = None,
) -> dict:
    """抓取单个数据源。任何异常都被隔离成 ok=False 的结果，不影响其他源。"""
    started = time.monotonic()
    now = now or utcnow()
    result = {
        "source_id": source.get("id", ""),
        "source_name": source.get("name", ""),
        "source_type": source.get("type", ""),
        "ok": False,
        "fetched": 0,
        "kept": 0,
        "skipped": 0,
        "jobs": [],
        "error": "",
        "duration_ms": 0,
    }
    try:
        stype = source.get("type")
        if stype == "greenhouse":
            raws = parse_greenhouse(fetch_json_fn(greenhouse_url(source["slug"]), timeout), source)
        elif stype == "lever":
            raws = parse_lever(fetch_json_fn(lever_url(source["slug"]), timeout), source)
        elif stype == "github_table":
            raws = parse_github_table(fetch_text_fn(source["url"], timeout), source, now)
        else:
            raise SourceError("未知数据源类型: %s" % stype)
    except Exception as exc:  # 单源失败隔离
        result["error"] = describe_error(exc)
        result["duration_ms"] = int((time.monotonic() - started) * 1000)
        return result

    jobs = []
    for raw in raws:
        job = classify(raw, source, now)
        if job is None:
            result["skipped"] += 1
        else:
            jobs.append(job)
    result.update(
        ok=True,
        fetched=len(raws),
        kept=len(jobs),
        jobs=jobs,
        duration_ms=int((time.monotonic() - started) * 1000),
    )
    return result


def _source_timeout(source: dict, default: float) -> float:
    """大文件源（GitHub 榜单）可在 sources.json 里单独放宽超时。"""
    try:
        value = float(source.get("timeout_seconds"))
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def crawl_all(
    sources,
    workers: int = DEFAULT_WORKERS,
    timeout: float = DEFAULT_TIMEOUT,
    now: datetime | None = None,
    fetch_json_fn=fetch_json,
    fetch_text_fn=fetch_text,
    on_result=None,
) -> list[dict]:
    """并发抓取全部数据源（线程池 + 超时 + 失败隔离）。

    on_result: 每个源完成时立即回调，便于边抓边入库（大文件源较慢时不阻塞整体进度）。
    """
    sources = list(sources)
    if not sources:
        return []
    results = []
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(sources)))) as pool:
        futures = [
            pool.submit(
                crawl_source, s, fetch_json_fn, fetch_text_fn,
                _source_timeout(s, timeout), now,
            )
            for s in sources
        ]
        for future in as_completed(futures):
            try:
                result = future.result()
            except Exception as exc:  # 理论上不会发生，兜底保证不中断
                result = {
                    "source_id": "", "source_name": "", "source_type": "",
                    "ok": False, "fetched": 0, "kept": 0, "skipped": 0, "jobs": [],
                    "error": describe_error(exc), "duration_ms": 0,
                }
            if on_result is not None:
                try:
                    on_result(result)
                except Exception as exc:  # 入库失败只影响该源，不中断其他源
                    result["ok"] = False
                    result["error"] = "入库失败: %s" % describe_error(exc)
            results.append(result)
    results.sort(key=lambda r: r.get("source_id", ""))
    return results
