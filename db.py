"""SQLite 持久化层：岗位去重入库、检索、投递看板状态机与 Markdown 导出。"""

from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
import uuid
from datetime import datetime, timezone

SCHEMA_TABLES = """
CREATE TABLE IF NOT EXISTS jobs (
    uid          TEXT PRIMARY KEY,
    source_id    TEXT NOT NULL,
    source_type  TEXT NOT NULL,
    source_label TEXT NOT NULL,
    company      TEXT NOT NULL,
    title        TEXT NOT NULL,
    location     TEXT NOT NULL DEFAULT '',
    url          TEXT NOT NULL,
    job_type     TEXT NOT NULL,
    direction    TEXT NOT NULL,
    region       TEXT NOT NULL,
    tags         TEXT NOT NULL DEFAULT '[]',
    posted_at    TEXT,
    deadline     TEXT,
    age_raw      TEXT NOT NULL DEFAULT '',
    synced_at    TEXT NOT NULL,
    first_seen_at TEXT,
    is_manual    INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS hidden_jobs (
    job_uid   TEXT PRIMARY KEY REFERENCES jobs(uid) ON DELETE CASCADE,
    hidden_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pipeline (
    job_uid        TEXT PRIMARY KEY REFERENCES jobs(uid) ON DELETE CASCADE,
    status         TEXT NOT NULL,
    applied_date   TEXT NOT NULL DEFAULT '',
    referral_code  TEXT NOT NULL DEFAULT '',
    notes          TEXT NOT NULL DEFAULT '',
    next_interview TEXT NOT NULL DEFAULT '',
    updated_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sync_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id   TEXT NOT NULL,
    source_name TEXT NOT NULL DEFAULT '',
    ok          INTEGER NOT NULL,
    fetched     INTEGER NOT NULL DEFAULT 0,
    kept        INTEGER NOT NULL DEFAULT 0,
    inserted    INTEGER NOT NULL DEFAULT 0,
    updated     INTEGER NOT NULL DEFAULT 0,
    error       TEXT NOT NULL DEFAULT '',
    duration_ms INTEGER NOT NULL DEFAULT 0,
    finished_at TEXT NOT NULL
);
"""

SCHEMA_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_jobs_type     ON jobs(job_type);
CREATE INDEX IF NOT EXISTS idx_jobs_dir      ON jobs(direction);
CREATE INDEX IF NOT EXISTS idx_jobs_region   ON jobs(region);
CREATE INDEX IF NOT EXISTS idx_jobs_company  ON jobs(company);
CREATE INDEX IF NOT EXISTS idx_jobs_posted   ON jobs(posted_at);
CREATE INDEX IF NOT EXISTS idx_jobs_source   ON jobs(source_id);
CREATE INDEX IF NOT EXISTS idx_jobs_seen     ON jobs(first_seen_at);
"""

PIPELINE_STATUSES = ("todo", "applied", "assessment", "interview", "offer", "archived")
STATUS_LABELS = {
    "todo": "待投递",
    "applied": "已投递",
    "assessment": "笔试中",
    "interview": "面试中",
    "offer": "Offer",
    "archived": "已归档",
}
INITIAL_STATUSES = ("todo", "applied")
ALLOWED_TRANSITIONS = {
    "todo": ("applied", "archived"),
    "applied": ("todo", "assessment", "interview", "offer", "archived"),
    "assessment": ("applied", "interview", "offer", "archived"),
    "interview": ("applied", "offer", "archived"),
    "offer": ("interview", "archived"),
    "archived": ("todo", "applied"),
}

JOB_COLUMNS = (
    "uid", "source_id", "source_type", "source_label", "company", "title", "location",
    "url", "job_type", "direction", "region", "tags", "posted_at", "deadline",
    "age_raw", "synced_at", "first_seen_at", "is_manual",
)

NEW_WINDOW_DAYS = 3


# ---------------------------------------------------------------- 技能需求

def _word(keyword: str) -> str:
    """中英混排友好的词边界：只把 ASCII 字母数字当词字符，"Python开发" 也能命中。"""
    return r"(?<![A-Za-z0-9])%s(?![A-Za-z0-9])" % re.escape(keyword)


SKILL_RULES = (
    ("python", "Python", "语言", ("python",)),
    ("cpp", "C++", "语言", ("c++", "cpp")),
    ("java", "Java", "语言", ("java",)),
    ("rust_go", "Rust / Go", "语言", ("rust", "golang", "go语言")),
    ("ts_js", "TypeScript / JS", "语言", ("typescript", "javascript", "node.js", "nodejs")),
    ("ml_llm", "ML / LLM", "AI", (
        "machine learning", "deep learning", "ml", "llm", "llms", "genai",
        "generative ai", "nlp", "natural language", "computer vision",
        "reinforcement learning", "transformer", "diffusion", "neural", "ai/ml",
        "ai_ml", "model training", "inference", "mlops",
        "人工智能", "机器学习", "深度学习", "大模型", "算法",
    )),
    ("pytorch", "PyTorch", "AI", ("pytorch", "torch")),
    ("cuda_gpu", "CUDA / GPU", "AI", ("cuda", "gpu", "triton", "tensorrt")),
    ("research", "Research / PhD", "AI", (
        "research", "researcher", "phd", "postdoc", "post-doctoral", "publication",
        "科研", "研究院",
    )),
    ("systems_infra", "Systems / Infra", "系统", (
        "systems", "system", "infrastructure", "infra", "kernel", "platform", "sre",
        "site reliability", "devops", "cloud", "storage", "compiler", "database",
        "network", "networking", "embedded", "firmware", "driver", "hardware",
        "asic", "fpga", "chip", "silicon", "系统", "基础架构", "架构",
    )),
    ("distributed", "Distributed", "系统", (
        "distributed", "microservice", "microservices", "kafka", "raft", "consensus",
        "parallel computing", "分布式",
    )),
    ("backend", "Backend", "方向", (
        "backend", "back-end", "back end", "server", "api", "software engineer",
        "software engineering", "software development", "swe", "sde", "developer",
        "full stack", "fullstack", "full-stack", "后端", "研发", "开发",
    )),
    ("frontend", "Frontend", "方向", (
        "frontend", "front-end", "front end", "ui engineer", "web engineer", "react",
        "typescript", "design engineer", "ux engineer", "ios", "android", "mobile",
        "full stack", "fullstack", "full-stack", "前端",
    )),
    ("data_sql", "Data / SQL", "数据", (
        "sql", "spark", "hadoop", "data science", "data scientist", "data engineer",
        "data engineering", "data analyst", "data platform", "data warehouse",
        "data pipeline", "data / quant", "data_quant", "analytics", "etl",
        "bi engineer", "business intelligence", "quant", "trading",
        "数据", "量化",
    )),
)

SKILL_PATTERNS = {
    key: re.compile("|".join(_word(keyword) for keyword in keywords), re.I)
    for key, _label, _category, keywords in SKILL_RULES
}
SKILL_LABELS = {key: (label, category) for key, label, category, _keywords in SKILL_RULES}


def _regexp(pattern, value) -> int:
    if not pattern or value is None:
        return 0
    return 1 if re.search(pattern, value, re.I) else 0


def _skill_text(row) -> str:
    return " ".join([row["title"] or "", row["tags"] or "", row["direction"] or ""])


def match_skill_keys(text: str) -> list[str]:
    """一条岗位文本命中的全部技能 key（同一技能命中多次只算一次）。"""
    return [key for key, pattern in SKILL_PATTERNS.items() if pattern.search(text)]


def skill_keys_for_row(row) -> list[str]:
    return match_skill_keys(_skill_text(row))


def skill_demand(conn: sqlite3.Connection) -> dict:
    """统计真实入库岗位中各技能关键词的出现频次；同一岗位命中多次只计一次。"""
    rows = conn.execute("SELECT title, tags, direction FROM jobs").fetchall()
    counts = {key: 0 for key in SKILL_PATTERNS}
    for row in rows:
        for key in skill_keys_for_row(row):
            counts[key] += 1
    total = len(rows)
    skills = [
        {
            "key": key,
            "label": SKILL_LABELS[key][0],
            "category": SKILL_LABELS[key][1],
            "count": counts[key],
            "share": round(counts[key] / total, 4) if total else 0.0,
        }
        for key in SKILL_PATTERNS
    ]
    skills.sort(key=lambda item: (-item["count"], item["key"]))
    directions = [
        dict(row) for row in conn.execute(
            "SELECT direction AS value, COUNT(*) AS count FROM jobs "
            "GROUP BY direction ORDER BY count DESC, value ASC"
        )
    ]
    return {"total_jobs": total, "skills": skills, "directions": directions}


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.create_function("regexp", 2, _regexp, deterministic=True)
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_TABLES)
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(jobs)")}
    if "first_seen_at" not in columns:  # 旧库平滑升级；历史行保持 NULL，不伪造首次入库时间
        conn.execute("ALTER TABLE jobs ADD COLUMN first_seen_at TEXT")
    conn.executescript(SCHEMA_INDEXES)
    conn.commit()


def row_to_job(row: sqlite3.Row) -> dict:
    job = dict(row)
    try:
        job["tags"] = json.loads(job.get("tags") or "[]")
    except (TypeError, ValueError):
        job["tags"] = []
    job["is_manual"] = bool(job.get("is_manual"))
    return job


# ---------------------------------------------------------------- 新鲜度

def annotate_freshness(jobs: list[dict], now: datetime | None = None) -> list[dict]:
    """只依据真实时间戳标注新鲜度：优先源站发布时间，其次本库首次入库时间。"""
    now = now or datetime.now(timezone.utc)
    for job in jobs:
        stamp = job.get("posted_at")
        basis = "posted"
        if not stamp:
            stamp = job.get("first_seen_at")
            basis = "first_seen" if stamp else ""
        days = None
        if stamp:
            try:
                seen = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            except (TypeError, ValueError):
                basis = ""
            else:
                days = max(0, (now - seen).days)
        job["fresh_days"] = days
        job["fresh_basis"] = basis if days is not None else ""
        job["is_new"] = days is not None and days <= NEW_WINDOW_DAYS
    return jobs


# ---------------------------------------------------------------- 岗位

def upsert_jobs(conn: sqlite3.Connection, jobs: list[dict]) -> tuple[int, int]:
    """按 uid 去重写入；已存在则更新（保留 is_manual 与 first_seen_at）。返回 (新增数, 更新数)。"""
    if not jobs:
        return 0, 0
    uids = [job["uid"] for job in jobs]
    existing: set[str] = set()
    for start in range(0, len(uids), 400):
        chunk = uids[start:start + 400]
        marks = ",".join("?" * len(chunk))
        existing.update(
            row[0] for row in conn.execute(
                "SELECT uid FROM jobs WHERE uid IN (%s)" % marks, chunk
            )
        )
    sql = (
        "INSERT INTO jobs (%s) VALUES (%s) "
        "ON CONFLICT(uid) DO UPDATE SET source_label=excluded.source_label, "
        "company=excluded.company, title=excluded.title, location=excluded.location, "
        "url=excluded.url, job_type=excluded.job_type, direction=excluded.direction, "
        "region=excluded.region, tags=excluded.tags, posted_at=excluded.posted_at, "
        "deadline=excluded.deadline, age_raw=excluded.age_raw, synced_at=excluded.synced_at"
    ) % (",".join(JOB_COLUMNS), ",".join("?" * len(JOB_COLUMNS)))
    now = utcnow_iso()
    inserted = updated = 0
    for job in jobs:
        values = [job.get(col) for col in JOB_COLUMNS]
        values[JOB_COLUMNS.index("first_seen_at")] = job.get("first_seen_at") or now
        conn.execute(sql, values)
        if job["uid"] in existing:
            updated += 1
        else:
            inserted += 1
    conn.commit()
    return inserted, updated


def _like(value: str) -> str:
    return "%" + value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _cutoff_iso(days: int) -> str:
    cutoff = datetime.now(timezone.utc).timestamp() - days * 86400
    return datetime.fromtimestamp(cutoff, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _positive_int(value) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _bounded_int(value, default: int) -> int:
    """分页参数可能被前端传成 "abc" / "1.5"：非法值退回默认值，不能让查询整体 500。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def query_jobs(conn: sqlite3.Connection, filters: dict) -> list[dict]:
    where = ["1=1"]
    params: list = []
    keyword = (filters.get("q") or "").strip()
    if keyword:
        where.append(
            "(title LIKE ? ESCAPE '\\' OR company LIKE ? ESCAPE '\\' "
            "OR location LIKE ? ESCAPE '\\' OR tags LIKE ? ESCAPE '\\')"
        )
        params.extend([_like(keyword)] * 4)
    for column, key in (
        ("direction", "direction"), ("job_type", "job_type"),
        ("region", "region"), ("company", "company"),
        ("source_type", "source_type"), ("source_id", "source_id"),
    ):
        value = (filters.get(key) or "").strip()
        if value:
            where.append("%s = ?" % column)
            params.append(value)
    skill = (filters.get("skill") or "").strip()
    if skill:
        pattern = SKILL_PATTERNS.get(skill)
        if pattern is None:
            raise ValueError("未知技能: %s" % skill)
        where.append("(title || ' ' || tags || ' ' || direction) REGEXP ?")
        params.append(pattern.pattern)
    days = _positive_int(filters.get("since_days"))
    if days:
        where.append("posted_at IS NOT NULL AND posted_at >= ?")
        params.append(_cutoff_iso(days))
    fresh_days = _positive_int(filters.get("fresh_days"))
    if fresh_days:
        where.append(
            "COALESCE(posted_at, first_seen_at) IS NOT NULL "
            "AND COALESCE(posted_at, first_seen_at) >= ?"
        )
        params.append(_cutoff_iso(fresh_days))
    hidden = (filters.get("hidden") or "exclude").strip()
    if hidden == "only":
        where.append("uid IN (SELECT job_uid FROM hidden_jobs)")
    elif hidden != "all":
        where.append("uid NOT IN (SELECT job_uid FROM hidden_jobs)")
    limit = min(max(_bounded_int(filters.get("limit"), 200), 1), 1000)
    offset = max(_bounded_int(filters.get("offset"), 0), 0)
    sql = (
        "SELECT %s FROM jobs WHERE %s "
        "ORDER BY (posted_at IS NULL) ASC, posted_at DESC, synced_at DESC, uid ASC "
        "LIMIT ? OFFSET ?" % (",".join(JOB_COLUMNS), " AND ".join(where))
    )
    params.extend([limit, offset])
    return annotate_freshness([row_to_job(row) for row in conn.execute(sql, params)])


def count_jobs(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]


def facets(conn: sqlite3.Connection) -> dict:
    def column_counts(column: str) -> list[dict]:
        rows = conn.execute(
            "SELECT %s AS value, COUNT(*) AS count FROM jobs "
            "GROUP BY %s ORDER BY count DESC, value ASC" % (column, column)
        )
        return [dict(row) for row in rows]

    companies = conn.execute(
        "SELECT company AS value, COUNT(*) AS count FROM jobs "
        "GROUP BY company ORDER BY company COLLATE NOCASE ASC"
    )
    return {
        "directions": column_counts("direction"),
        "job_types": column_counts("job_type"),
        "regions": column_counts("region"),
        "companies": [dict(row) for row in companies],
        "source_types": column_counts("source_type"),
    }


def add_manual_job(conn: sqlite3.Connection, job: dict) -> dict:
    uid = "manual:%s" % uuid.uuid4().hex
    now = utcnow_iso()
    record = {
        "uid": uid,
        "source_id": "manual",
        "source_type": "manual",
        "source_label": "手动录入",
        "company": job["company"],
        "title": job["title"],
        "location": job.get("location", ""),
        "url": job["url"],
        "job_type": job["job_type"],
        "direction": job["direction"],
        "region": job["region"],
        "tags": json.dumps(job.get("tags") or [], ensure_ascii=False),
        "posted_at": now,
        "deadline": None,
        "age_raw": "",
        "synced_at": now,
        "first_seen_at": now,
        "is_manual": 1,
    }
    upsert_jobs(conn, [record])
    row = conn.execute("SELECT %s FROM jobs WHERE uid = ?" % ",".join(JOB_COLUMNS), (uid,)).fetchone()
    return row_to_job(row)


def get_job(conn: sqlite3.Connection, uid: str) -> dict | None:
    row = conn.execute(
        "SELECT %s FROM jobs WHERE uid = ?" % ",".join(JOB_COLUMNS), (uid,)
    ).fetchone()
    return row_to_job(row) if row else None


# ---------------------------------------------------------------- 屏蔽岗位

def hide_job(conn: sqlite3.Connection, uid: str) -> bool:
    """屏蔽一个岗位；重复屏蔽返回 False。岗位不存在时抛 ValueError。"""
    if get_job(conn, uid) is None:
        raise ValueError("岗位不存在: %s" % uid)
    cursor = conn.execute(
        "INSERT OR IGNORE INTO hidden_jobs (job_uid, hidden_at) VALUES (?, ?)",
        (uid, utcnow_iso()),
    )
    conn.commit()
    return cursor.rowcount > 0


def unhide_job(conn: sqlite3.Connection, uid: str) -> bool:
    cursor = conn.execute("DELETE FROM hidden_jobs WHERE job_uid = ?", (uid,))
    conn.commit()
    return cursor.rowcount > 0


def list_hidden(conn: sqlite3.Connection) -> list[dict]:
    columns = ",".join("j." + column for column in JOB_COLUMNS)
    rows = conn.execute(
        "SELECT %s, h.hidden_at AS hidden_at FROM hidden_jobs h "
        "JOIN jobs j ON j.uid = h.job_uid ORDER BY h.hidden_at DESC" % columns
    )
    return annotate_freshness([row_to_job(row) for row in rows])


def count_hidden(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM hidden_jobs").fetchone()[0]


# ---------------------------------------------------------------- 投递看板

def validate_status(status: str) -> str:
    if status not in PIPELINE_STATUSES:
        raise ValueError("非法状态: %s（可选: %s）" % (status, ", ".join(PIPELINE_STATUSES)))
    return status


def can_transition(current: str | None, new: str) -> bool:
    validate_status(new)
    if current is None:
        return new in INITIAL_STATUSES
    if current == new:
        return True
    return new in ALLOWED_TRANSITIONS.get(current, ())


def get_pipeline_entry(conn: sqlite3.Connection, uid: str) -> dict | None:
    row = conn.execute(
        "SELECT job_uid, status, applied_date, referral_code, notes, next_interview, updated_at "
        "FROM pipeline WHERE job_uid = ?", (uid,)
    ).fetchone()
    return dict(row) if row else None


def save_pipeline(
    conn: sqlite3.Connection,
    uid: str,
    status: str,
    applied_date: str = "",
    referral_code: str = "",
    notes: str = "",
    next_interview: str = "",
) -> dict:
    """创建或更新投递记录，状态迁移非法时抛 ValueError。"""
    if get_job(conn, uid) is None:
        raise ValueError("岗位不存在: %s" % uid)
    current = get_pipeline_entry(conn, uid)
    current_status = current["status"] if current else None
    if not can_transition(current_status, status):
        raise ValueError(
            "非法状态迁移: %s -> %s" % (current_status or "(新建)", status)
        )
    now = utcnow_iso()
    conn.execute(
        "INSERT INTO pipeline (job_uid, status, applied_date, referral_code, notes, "
        "next_interview, updated_at) VALUES (?,?,?,?,?,?,?) "
        "ON CONFLICT(job_uid) DO UPDATE SET status=excluded.status, "
        "applied_date=excluded.applied_date, referral_code=excluded.referral_code, "
        "notes=excluded.notes, next_interview=excluded.next_interview, "
        "updated_at=excluded.updated_at",
        (uid, status, applied_date, referral_code, notes, next_interview, now),
    )
    conn.commit()
    entry = get_pipeline_entry(conn, uid)
    entry.update(
        job_uid=uid,
        status=status,
        status_label=STATUS_LABELS[status],
        allowed_next=list(ALLOWED_TRANSITIONS.get(status, ())),
    )
    return entry


def delete_pipeline(conn: sqlite3.Connection, uid: str) -> bool:
    cursor = conn.execute("DELETE FROM pipeline WHERE job_uid = ?", (uid,))
    conn.commit()
    return cursor.rowcount > 0


def list_pipeline(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT p.job_uid, p.status, p.applied_date, p.referral_code, p.notes, "
        "p.next_interview, p.updated_at, "
        "j.company, j.title, j.location, j.url, j.job_type, j.direction, j.region, "
        "j.source_label, j.is_manual "
        "FROM pipeline p JOIN jobs j ON j.uid = p.job_uid "
        "ORDER BY p.updated_at DESC"
    )
    items = []
    for row in rows:
        item = dict(row)
        item["status_label"] = STATUS_LABELS.get(item["status"], item["status"])
        item["allowed_next"] = list(ALLOWED_TRANSITIONS.get(item["status"], ()))
        item["is_manual"] = bool(item["is_manual"])
        items.append(item)
    return items


def _md_cell(value) -> str:
    text = str(value if value is not None else "").replace("|", "\\|")
    return re.sub(r"\s*\n\s*", " ", text).strip()


def export_markdown(conn: sqlite3.Connection) -> str:
    items = list_pipeline(conn)
    order = {status: index for index, status in enumerate(PIPELINE_STATUSES)}
    items.sort(key=lambda item: (order.get(item["status"], 99), item.get("company", "")))
    header = "| 公司 | 岗位 | 地点 | 状态 | 投递日期 | 内推码 | 下次面试 | 备注 | 申请链接 |"
    divider = "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"
    lines = [
        "# 投递追踪看板",
        "",
        "> 导出时间：%s · 共 %d 条记录" % (utcnow_iso(), len(items)),
        "",
        header,
        divider,
    ]
    for item in items:
        lines.append("| " + " | ".join([
            _md_cell(item.get("company")),
            _md_cell(item.get("title")),
            _md_cell(item.get("location")),
            _md_cell(item.get("status_label")),
            _md_cell(item.get("applied_date")),
            _md_cell(item.get("referral_code")),
            _md_cell(item.get("next_interview")),
            _md_cell(item.get("notes")),
            "[投递](%s)" % item.get("url", ""),
        ]) + " |")
    if not items:
        lines.append("| - | - | - | - | - | - | - | - | - |")
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------- CSV 导出

# Excel / Numbers / Notion 会把下面这些开头字符当公式执行，导出前必须中和
CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
CSV_COLUMNS = (
    ("company", "公司"),
    ("title", "岗位"),
    ("location", "地点"),
    ("status_label", "状态"),
    ("applied_date", "投递日期"),
    ("referral_code", "内推码"),
    ("next_interview", "下次面试"),
    ("notes", "备注"),
    ("url", "申请链接"),
    ("updated_at", "更新时间"),
)


def csv_cell(value) -> str:
    """CSV 单元格安全化：换行归一，公式触发符前置单引号（Excel 会当作纯文本）。"""
    text = "" if value is None else str(value)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    stripped = text.lstrip()
    if stripped and stripped[0] in CSV_FORMULA_PREFIXES:
        text = "'" + text
    return text


def export_csv(conn: sqlite3.Connection) -> str:
    """投递看板 CSV（不含 BOM，BOM 由 HTTP 层加，避免 Excel 中文乱码）。"""
    items = list_pipeline(conn)
    order = {status: index for index, status in enumerate(PIPELINE_STATUSES)}
    items.sort(key=lambda item: (order.get(item["status"], 99), item.get("company", "")))
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow([label for _key, label in CSV_COLUMNS])
    for item in items:
        writer.writerow([csv_cell(item.get(key)) for key, _label in CSV_COLUMNS])
    return buffer.getvalue()


# ---------------------------------------------------------------- 备份 / 恢复

BACKUP_VERSION = 1
BACKUP_FIELD_LIMITS = {
    "applied_date": 40,
    "referral_code": 80,
    "notes": 2000,
    "next_interview": 40,
}
MAX_BACKUP_ITEMS = 5000
MAX_BACKUP_UID = 120
BACKUP_JOB_FIELDS = (
    "company", "title", "location", "url", "job_type", "direction", "region",
    "source_label", "is_manual",
)
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def export_backup(conn: sqlite3.Connection) -> dict:
    """投递看板 JSON 备份：带岗位展示字段，静态快照模式没有该岗位时也能还原卡片。"""
    items = []
    for item in list_pipeline(conn):
        record = {
            key: item.get(key, "")
            for key in (
                "job_uid", "status", "applied_date", "referral_code", "notes",
                "next_interview", "updated_at",
            )
        }
        record["job"] = {field: item.get(field) for field in BACKUP_JOB_FIELDS}
        items.append(record)
    return {"version": BACKUP_VERSION, "exported_at": utcnow_iso(), "items": items}


def _clean_backup_text(value, limit: int, where: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("%s 必须是字符串" % where)
    if len(value) > limit:
        raise ValueError("%s 超过 %d 字符" % (where, limit))
    return _CONTROL_CHARS.sub("", value).strip()


def validate_backup(payload) -> list[dict]:
    """严格校验备份文件结构；任何一处不合规都整体拒绝，绝不半途写库。"""
    if not isinstance(payload, dict):
        raise ValueError("备份内容必须是 JSON 对象")
    if payload.get("version") != BACKUP_VERSION:
        raise ValueError(
            "不支持的备份版本: %r（仅支持 %d）" % (payload.get("version"), BACKUP_VERSION)
        )
    items = payload.get("items")
    if not isinstance(items, list):
        raise ValueError("备份内容缺少 items 数组")
    if len(items) > MAX_BACKUP_ITEMS:
        raise ValueError("备份条目过多（上限 %d）" % MAX_BACKUP_ITEMS)

    records: list[dict] = []
    seen: set[str] = set()
    for index, item in enumerate(items):
        where = "items[%d]" % index
        if not isinstance(item, dict):
            raise ValueError("%s 必须是对象" % where)
        uid = item.get("job_uid")
        if not isinstance(uid, str) or not uid.strip():
            raise ValueError("%s.job_uid 缺失" % where)
        uid = uid.strip()
        if len(uid) > MAX_BACKUP_UID:
            raise ValueError("%s.job_uid 超过 %d 字符" % (where, MAX_BACKUP_UID))
        if uid in seen:
            raise ValueError("%s.job_uid 重复: %s" % (where, uid))
        seen.add(uid)

        status = item.get("status")
        if not isinstance(status, str) or status not in PIPELINE_STATUSES:
            raise ValueError("%s.status 非法: %r" % (where, status))

        record = {"job_uid": uid, "status": status}
        for field, limit in BACKUP_FIELD_LIMITS.items():
            record[field] = _clean_backup_text(
                item.get(field), limit, "%s.%s" % (where, field)
            )
        records.append(record)
    return records


def import_backup(conn: sqlite3.Connection, payload) -> dict:
    """把备份写回看板（同 job_uid 覆盖）。本机库没有的岗位会跳过并在结果里列出。"""
    records = validate_backup(payload)
    now = utcnow_iso()
    skipped: list[str] = []
    for record in records:
        if get_job(conn, record["job_uid"]) is None:
            skipped.append(record["job_uid"])
            continue
        conn.execute(
            "INSERT INTO pipeline (job_uid, status, applied_date, referral_code, notes, "
            "next_interview, updated_at) VALUES (?,?,?,?,?,?,?) "
            "ON CONFLICT(job_uid) DO UPDATE SET status=excluded.status, "
            "applied_date=excluded.applied_date, referral_code=excluded.referral_code, "
            "notes=excluded.notes, next_interview=excluded.next_interview, "
            "updated_at=excluded.updated_at",
            (
                record["job_uid"], record["status"], record["applied_date"],
                record["referral_code"], record["notes"], record["next_interview"], now,
            ),
        )
    conn.commit()
    return {"restored": len(records) - len(skipped), "skipped": skipped}


# ---------------------------------------------------------------- 同步日志

def log_sync(conn: sqlite3.Connection, entries: list[dict]) -> None:
    now = utcnow_iso()
    conn.executemany(
        "INSERT INTO sync_log (source_id, source_name, ok, fetched, kept, inserted, "
        "updated, error, duration_ms, finished_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        [
            (
                entry.get("source_id", ""), entry.get("source_name", ""),
                1 if entry.get("ok") else 0, entry.get("fetched", 0), entry.get("kept", 0),
                entry.get("inserted", 0), entry.get("updated", 0), entry.get("error", ""),
                entry.get("duration_ms", 0), now,
            )
            for entry in entries
        ],
    )
    conn.commit()


def recent_sync_logs(conn: sqlite3.Connection, limit: int = 60) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM sync_log ORDER BY id DESC LIMIT ?", (limit,)
    )
    return [dict(row) for row in rows]


def source_health(conn: sqlite3.Connection) -> dict[str, dict]:
    """每个数据源最近一次同步结果（source_id -> 日志行）。"""
    rows = conn.execute(
        "SELECT s.* FROM sync_log s JOIN ("
        "SELECT source_id, MAX(id) AS id FROM sync_log GROUP BY source_id"
        ") latest ON latest.id = s.id"
    )
    return {row["source_id"]: dict(row) for row in rows}


def last_success_at(conn: sqlite3.Connection) -> str | None:
    row = conn.execute(
        "SELECT finished_at FROM sync_log WHERE ok = 1 ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return row[0] if row else None
