"""Intern & NewGrad Radar —— 纯标准库 HTTP 服务（默认端口 8097）。

启动:  python server.py            然后访问 http://127.0.0.1:8097
仅依赖 http.server + sqlite3 + urllib.request，无第三方包、无 CDN。
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import sys
import threading
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import crawler
import db

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
SOURCES_FILE = BASE_DIR / "sources.json"
WALL_FILE = BASE_DIR / "direct_wall.json"
DEFAULT_DB = BASE_DIR / "data" / "radar.db"
DEFAULT_PORT = 8097
DEFAULT_HOST = "127.0.0.1"
DEFAULT_REFRESH_HOURS = 6.0

MAX_BODY_BYTES = 64 * 1024
MAX_RESTORE_BYTES = 2 * 1024 * 1024  # 备份恢复要能吃下整份看板 JSON
CSV_BOM = b"\xef\xbb\xbf"
SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
ALLOWED_GITHUB_HOSTS = ("raw.githubusercontent.com", "github.com")
STATIC_EXTENSIONS = {".html", ".css", ".js", ".json", ".svg", ".ico", ".txt"}
HIDDEN_MODES = ("exclude", "only", "all")

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


class App:
    """进程内共享状态：SQLite 连接（加锁）+ 数据源配置 + 同步状态。"""

    def __init__(self, db_path: Path, sources_file: Path = SOURCES_FILE,
                 wall_file: Path = WALL_FILE, auto_refresh_hours: float = 0.0):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.sources_file = Path(sources_file)
        self.wall_file = Path(wall_file)
        self.lock = threading.RLock()
        self.conn = db.connect(str(self.db_path))
        db.init_db(self.conn)
        self.sync_guard = threading.Lock()
        self.auto_refresh_hours = max(0.0, float(auto_refresh_hours or 0.0))
        self._auto_interval = 0.0
        self._auto_thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self.sync_state = {
            "running": False, "started_at": None, "finished_at": None,
            "summary": None, "error": "", "next_sync_at": None,
        }

    # ------------------------------------------------------------ 配置
    def load_sources(self) -> list[dict]:
        try:
            payload = json.loads(self.sources_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as exc:
            raise ApiError(HTTPStatus.INTERNAL_SERVER_ERROR, "sources.json 读取失败: %s" % exc)
        sources = payload.get("sources") or []
        return [s for s in sources if isinstance(s, dict) and s.get("id")]

    def load_defaults(self) -> dict:
        try:
            payload = json.loads(self.sources_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return payload.get("defaults") or {}

    def load_wall(self) -> dict:
        try:
            return json.loads(self.wall_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"groups": []}

    def add_source(self, payload: dict) -> dict:
        stype = (payload.get("type") or "").strip()
        name = (payload.get("name") or "").strip()
        if stype not in ("greenhouse", "lever"):
            raise ApiError(HTTPStatus.BAD_REQUEST, "type 只能是 greenhouse 或 lever")
        slug = (payload.get("slug") or "").strip()
        if not SLUG_RE.match(slug):
            raise ApiError(HTTPStatus.BAD_REQUEST, "slug 只允许字母、数字、点、下划线、连字符（≤64）")
        if not name or len(name) > 80:
            raise ApiError(HTTPStatus.BAD_REQUEST, "name 必填且不超过 80 字符")
        source_id = "%s:%s" % ("gh" if stype == "greenhouse" else "lv", slug)

        with self.lock:
            raw = json.loads(self.sources_file.read_text(encoding="utf-8"))
            sources = raw.setdefault("sources", [])
            if any(s.get("id") == source_id for s in sources):
                raise ApiError(HTTPStatus.CONFLICT, "数据源已存在: %s" % source_id)
            entry = {"id": source_id, "type": stype, "slug": slug, "name": name}
            sources.append(entry)
            tmp = self.sources_file.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, self.sources_file)
        return entry

    # ------------------------------------------------------------ 同步
    def run_sync(self, source_id: str | None = None) -> dict:
        if not self.sync_guard.acquire(blocking=False):
            raise ApiError(HTTPStatus.CONFLICT, "已有同步任务在运行")
        try:
            sources = self.load_sources()
            if source_id:
                sources = [s for s in sources if s.get("id") == source_id]
                if not sources:
                    raise ApiError(HTTPStatus.NOT_FOUND, "未找到数据源: %s" % source_id)
            defaults = self.load_defaults()
            timeout = float(defaults.get("timeout_seconds") or crawler.DEFAULT_TIMEOUT)
            workers = int(defaults.get("max_workers") or crawler.DEFAULT_WORKERS)

            self.sync_state.update(
                running=True, started_at=db.utcnow_iso(), finished_at=None,
                summary=None, error="",
                progress={"done": 0, "total": len(sources), "last": ""},
            )
            entries: list[dict] = []
            totals = {"fetched": 0, "kept": 0, "inserted": 0, "updated": 0, "failed": 0}

            def on_result(result: dict) -> None:
                """每个源抓完立刻入库并写日志，慢源不会拖住已完成的源。"""
                inserted = updated = 0
                ok = result["ok"]
                error = result["error"]
                if ok:
                    try:
                        with self.lock:
                            inserted, updated = db.upsert_jobs(self.conn, result["jobs"])
                    except Exception as exc:
                        ok = False
                        error = "入库失败: %s" % crawler.describe_error(exc)
                if not ok:
                    totals["failed"] += 1
                totals["fetched"] += result["fetched"]
                totals["kept"] += result["kept"]
                totals["inserted"] += inserted
                totals["updated"] += updated
                entry = {
                    "source_id": result["source_id"],
                    "source_name": result["source_name"],
                    "ok": ok,
                    "fetched": result["fetched"],
                    "kept": result["kept"],
                    "inserted": inserted,
                    "updated": updated,
                    "error": error,
                    "duration_ms": result["duration_ms"],
                }
                entries.append(entry)
                with self.lock:
                    db.log_sync(self.conn, [entry])
                self.sync_state["progress"] = {
                    "done": len(entries), "total": len(sources),
                    "last": result["source_id"],
                }

            crawler.crawl_all(sources, workers=workers, timeout=timeout, on_result=on_result)

            with self.lock:
                cached_jobs = db.count_jobs(self.conn)
                last_success = db.last_success_at(self.conn)
            ok_sources = len(sources) - totals["failed"]
            if not sources:
                status = "empty"
            elif not totals["failed"]:
                status = "all_ok"
            elif ok_sources == 0:
                status = "offline"
            else:
                status = "partial"
            summary = {
                "status": status,
                "sources": len(sources),
                "ok_sources": ok_sources,
                "failed_sources": totals["failed"],
                "failed_source_ids": sorted(
                    entry["source_id"] for entry in entries if not entry["ok"]
                ),
                "fetched": totals["fetched"],
                "kept": totals["kept"],
                "inserted": totals["inserted"],
                "updated": totals["updated"],
                "cached_jobs": cached_jobs,
                "last_success_at": last_success,
                "details": sorted(entries, key=lambda e: e["source_id"]),
            }
            self.sync_state.update(running=False, finished_at=db.utcnow_iso(), summary=summary)
            return summary
        except ApiError as exc:
            self.sync_state.update(running=False, error=exc.message)
            raise
        except Exception as exc:  # 兜底：同步整体失败也要明确告知前端
            self.sync_state.update(
                running=False, finished_at=db.utcnow_iso(),
                error="%s: %s" % (type(exc).__name__, exc),
            )
            raise ApiError(HTTPStatus.BAD_GATEWAY, "同步失败: %s" % exc)
        finally:
            self.sync_guard.release()

    def start_background_sync(self) -> None:
        def worker():
            try:
                self.run_sync()
            except ApiError:
                pass
            except Exception as exc:
                self.sync_state.update(running=False, error=str(exc))
        threading.Thread(target=worker, name="initial-sync", daemon=True).start()

    # ------------------------------------------------------------ 自动定时同步
    def start_auto_refresh(self, interval_seconds: float | None = None) -> bool:
        """启动轻量定时同步线程；间隔 <= 0（测试默认）时不启动。"""
        if self._auto_thread is not None and self._auto_thread.is_alive():
            return False
        interval = (
            self.auto_refresh_hours * 3600.0
            if interval_seconds is None else float(interval_seconds)
        )
        if interval <= 0:
            return False
        self._auto_interval = interval
        self._stop_event.clear()
        self.sync_state["next_sync_at"] = self._next_sync_iso()
        self._auto_thread = threading.Thread(
            target=self._auto_loop, name="auto-refresh", daemon=True
        )
        self._auto_thread.start()
        return True

    def stop_auto_refresh(self) -> None:
        self._stop_event.set()
        thread, self._auto_thread = self._auto_thread, None
        if thread is not None and thread.is_alive():
            thread.join(timeout=5)
        self.sync_state["next_sync_at"] = None

    def _next_sync_iso(self) -> str:
        moment = datetime.now(timezone.utc) + timedelta(seconds=self._auto_interval)
        return moment.strftime("%Y-%m-%dT%H:%M:%SZ")

    def _auto_loop(self) -> None:
        while not self._stop_event.wait(self._auto_interval):
            try:
                self.run_sync()
            except ApiError:
                pass  # 已有同步在跑或参数错误：跳过本轮，等下一次
            except Exception as exc:
                self.sync_state["error"] = "%s: %s" % (type(exc).__name__, exc)
            self.sync_state["next_sync_at"] = self._next_sync_iso()

    def sync_info(self) -> dict:
        try:
            sources = self.load_sources()
        except ApiError:
            sources = []
        with self.lock:
            health = db.source_health(self.conn)
            last_success = db.last_success_at(self.conn)
            cached_jobs = db.count_jobs(self.conn)
        state = dict(self.sync_state)
        state.update(
            last_sync_at=state.get("finished_at") or last_success,
            last_success_at=last_success,
            cached_jobs=cached_jobs,
            auto_refresh_hours=self.auto_refresh_hours,
            auto_refresh_enabled=bool(self._auto_thread and self._auto_thread.is_alive()),
            sources=[
                {
                    "source_id": source["id"],
                    "source_name": source.get("name", ""),
                    "source_type": source.get("type", ""),
                    "status": (
                        "never" if source["id"] not in health
                        else ("ok" if health[source["id"]]["ok"] else "failed")
                    ),
                    "last": health.get(source["id"]),
                }
                for source in sources
            ],
        )
        return state

    # ------------------------------------------------------------ 查询
    def meta(self) -> dict:
        with self.lock:
            facets = db.facets(self.conn)
            total = db.count_jobs(self.conn)
            hidden = db.count_hidden(self.conn)
            pipeline_count = len(db.list_pipeline(self.conn))
        return {
            "total_jobs": total,
            "hidden_count": hidden,
            "pipeline_count": pipeline_count,
            "facets": facets,
            "labels": {
                "job_types": crawler.JOB_TYPE_LABELS,
                "directions": crawler.DIRECTION_LABELS,
                "statuses": db.STATUS_LABELS,
                "regions": list(crawler.REGIONS),
                "pipeline_statuses": list(db.PIPELINE_STATUSES),
                "initial_statuses": list(db.INITIAL_STATUSES),
                "transitions": {k: list(v) for k, v in db.ALLOWED_TRANSITIONS.items()},
            },
            "sync": self.sync_info(),
        }


# ---------------------------------------------------------------- 请求处理

def _first(params: dict, key: str, default: str = "") -> str:
    values = params.get(key)
    return values[0] if values else default


def _clean_field(value, limit: int = 200) -> str:
    text = "" if value is None else str(value)
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text).strip()
    return text[:limit]


class Handler(BaseHTTPRequestHandler):
    server_version = "InternRadar/1.0"
    protocol_version = "HTTP/1.1"
    app: App = None  # 由 main() 注入

    def log_message(self, fmt, *args):  # 精简访问日志
        sys.stderr.write("[radar] %s - %s\n" % (self.address_string(), fmt % args))

    # ------------------------------------------------------------ 响应
    def _send(self, status, body: bytes, content_type: str, extra_headers: dict | None = None):
        self.send_response(int(status))
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in SECURITY_HEADERS.items():
            self.send_header(key, value)
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _error(self, status, message):
        self._json(status, {"ok": False, "error": message})

    def _read_json(self, max_bytes: int = MAX_BODY_BYTES) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ApiError(HTTPStatus.BAD_REQUEST, "Content-Length 非法")
        if length <= 0:
            return {}
        if length > max_bytes:
            raise ApiError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "请求体过大")
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ApiError(HTTPStatus.BAD_REQUEST, "请求体不是合法 JSON")
        if not isinstance(payload, dict):
            raise ApiError(HTTPStatus.BAD_REQUEST, "请求体必须是 JSON 对象")
        return payload

    # ------------------------------------------------------------ 路由
    def do_GET(self):
        self._dispatch("GET")

    def do_HEAD(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def _dispatch(self, method: str):
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        params = parse_qs(parsed.query)
        try:
            if path.startswith("/api/"):
                self._handle_api(method, path, params)
            elif method == "GET":
                self._serve_static(path)
            else:
                self._error(HTTPStatus.METHOD_NOT_ALLOWED, "仅支持 GET/POST/DELETE")
        except ApiError as exc:
            self._error(exc.status, exc.message)
        except BrokenPipeError:
            pass
        except Exception as exc:  # 兜底，避免泄露堆栈
            self._error(HTTPStatus.INTERNAL_SERVER_ERROR, "%s: %s" % (type(exc).__name__, exc))

    def _handle_api(self, method: str, path: str, params: dict):
        app = self.app
        if method == "GET":
            if path == "/api/health":
                return self._json(HTTPStatus.OK, {"ok": True, "service": "intern-radar"})
            if path == "/api/meta":
                return self._json(HTTPStatus.OK, app.meta())
            if path == "/api/status":
                return self._json(HTTPStatus.OK, {"ok": True, "sync": app.sync_info()})
            if path == "/api/jobs":
                skill = _first(params, "skill").strip()
                if skill and skill not in db.SKILL_PATTERNS:
                    raise ApiError(HTTPStatus.BAD_REQUEST, "未知技能: %s" % skill)
                hidden = _first(params, "hidden", "exclude").strip() or "exclude"
                if hidden not in HIDDEN_MODES:
                    raise ApiError(HTTPStatus.BAD_REQUEST, "hidden 只能是 exclude / only / all")
                filters = {
                    "q": _first(params, "q"), "direction": _first(params, "direction"),
                    "job_type": _first(params, "job_type"), "region": _first(params, "region"),
                    "company": _first(params, "company"), "source_type": _first(params, "source_type"),
                    "source_id": _first(params, "source_id"), "since_days": _first(params, "since_days"),
                    "fresh_days": _first(params, "fresh_days"), "hidden": hidden,
                    "skill": skill,
                    "limit": _first(params, "limit", "200"), "offset": _first(params, "offset", "0"),
                }
                with app.lock:
                    jobs = db.query_jobs(app.conn, filters)
                return self._json(HTTPStatus.OK, {"ok": True, "count": len(jobs), "jobs": jobs})
            if path == "/api/jobs/hidden":
                with app.lock:
                    jobs = db.list_hidden(app.conn)
                return self._json(HTTPStatus.OK, {"ok": True, "count": len(jobs), "jobs": jobs})
            if path == "/api/analytics/skills":
                with app.lock:
                    payload = db.skill_demand(app.conn)
                for row in payload["directions"]:
                    row["label"] = crawler.DIRECTION_LABELS.get(row["value"], row["value"])
                payload.update(ok=True, generated_at=db.utcnow_iso())
                return self._json(HTTPStatus.OK, payload)
            if path == "/api/sources":
                sources = app.load_sources()
                with app.lock:
                    logs = db.recent_sync_logs(app.conn, limit=200)
                latest = {}
                for entry in logs:
                    latest.setdefault(entry["source_id"], entry)
                return self._json(HTTPStatus.OK, {
                    "ok": True,
                    "sources": [dict(s, last=latest.get(s["id"])) for s in sources],
                    "defaults": app.load_defaults(),
                })
            if path == "/api/sync/status":
                return self._json(HTTPStatus.OK, {"ok": True, "sync": app.sync_state})
            if path == "/api/sync/logs":
                with app.lock:
                    logs = db.recent_sync_logs(app.conn, limit=60)
                return self._json(HTTPStatus.OK, {"ok": True, "logs": logs})
            if path == "/api/wall":
                return self._json(HTTPStatus.OK, {"ok": True, "wall": app.load_wall()})
            if path == "/api/pipeline":
                with app.lock:
                    items = db.list_pipeline(app.conn)
                return self._json(HTTPStatus.OK, {"ok": True, "count": len(items), "items": items})
            if path == "/api/pipeline/export.md":
                with app.lock:
                    text = db.export_markdown(app.conn)
                return self._send(
                    HTTPStatus.OK, text.encode("utf-8"), "text/markdown; charset=utf-8",
                    {"Content-Disposition": 'attachment; filename="intern-radar-pipeline.md"'},
                )
            if path == "/api/pipeline/export.csv":
                with app.lock:
                    text = db.export_csv(app.conn)
                return self._send(
                    HTTPStatus.OK, CSV_BOM + text.encode("utf-8"), "text/csv; charset=utf-8",
                    {"Content-Disposition": 'attachment; filename="intern-radar-pipeline.csv"'},
                )
            if path == "/api/pipeline/backup.json":
                with app.lock:
                    payload = db.export_backup(app.conn)
                body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
                return self._send(
                    HTTPStatus.OK, body, "application/json; charset=utf-8",
                    {
                        "Content-Disposition":
                            'attachment; filename="intern-radar-pipeline-backup.json"',
                    },
                )
            raise ApiError(HTTPStatus.NOT_FOUND, "未知接口: %s" % path)

        if method == "POST":
            payload = self._read_json(
                MAX_RESTORE_BYTES if path == "/api/pipeline/restore" else MAX_BODY_BYTES
            )
            if path == "/api/sync":
                source_id = _clean_field(payload.get("source_id") or "", 80) or None
                return self._json(HTTPStatus.OK, {"ok": True, "summary": app.run_sync(source_id)})
            if path == "/api/sources":
                return self._json(HTTPStatus.CREATED, {"ok": True, "source": app.add_source(payload)})
            if path == "/api/pipeline":
                return self._json(HTTPStatus.OK, {"ok": True, "item": self._save_pipeline(payload)})
            if path == "/api/pipeline/restore":
                try:
                    with app.lock:
                        result = db.import_backup(app.conn, payload)
                except ValueError as exc:
                    raise ApiError(HTTPStatus.BAD_REQUEST, str(exc))
                return self._json(HTTPStatus.OK, dict(ok=True, **result))
            if path == "/api/jobs/manual":
                return self._json(HTTPStatus.CREATED, {"ok": True, "job": self._manual_job(payload)})
            if path == "/api/jobs/hide":
                uid = _clean_field(payload.get("job_uid"), 120)
                if not uid:
                    raise ApiError(HTTPStatus.BAD_REQUEST, "job_uid 必填")
                try:
                    with app.lock:
                        changed = db.hide_job(app.conn, uid)
                        hidden_count = db.count_hidden(app.conn)
                except ValueError as exc:
                    raise ApiError(HTTPStatus.NOT_FOUND, str(exc))
                return self._json(
                    HTTPStatus.OK,
                    {"ok": True, "hidden": uid, "changed": changed, "hidden_count": hidden_count},
                )
            raise ApiError(HTTPStatus.NOT_FOUND, "未知接口: %s" % path)

        if method == "DELETE":
            if path.startswith("/api/jobs/hide/"):
                uid = path[len("/api/jobs/hide/"):]
                if not uid:
                    raise ApiError(HTTPStatus.BAD_REQUEST, "缺少 job_uid")
                with app.lock:
                    changed = db.unhide_job(app.conn, uid)
                    hidden_count = db.count_hidden(app.conn)
                if not changed:
                    raise ApiError(HTTPStatus.NOT_FOUND, "该岗位未被屏蔽")
                return self._json(
                    HTTPStatus.OK,
                    {"ok": True, "restored": uid, "hidden_count": hidden_count},
                )
            if path.startswith("/api/pipeline/"):
                uid = path[len("/api/pipeline/"):]
                if not uid:
                    raise ApiError(HTTPStatus.BAD_REQUEST, "缺少 job_uid")
                with app.lock:
                    removed = db.delete_pipeline(app.conn, uid)
                if not removed:
                    raise ApiError(HTTPStatus.NOT_FOUND, "看板中无此记录")
                return self._json(HTTPStatus.OK, {"ok": True, "removed": uid})
            raise ApiError(HTTPStatus.NOT_FOUND, "未知接口: %s" % path)

        raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "不支持的方法")

    # ------------------------------------------------------------ 业务
    def _save_pipeline(self, payload: dict) -> dict:
        app = self.app
        uid = _clean_field(payload.get("job_uid"), 120)
        if not uid:
            raise ApiError(HTTPStatus.BAD_REQUEST, "job_uid 必填")
        status = _clean_field(payload.get("status"), 20)
        if status not in db.PIPELINE_STATUSES:
            raise ApiError(HTTPStatus.BAD_REQUEST, "非法状态: %s" % status)
        try:
            with app.lock:
                return db.save_pipeline(
                    app.conn, uid, status,
                    applied_date=_clean_field(payload.get("applied_date"), 40),
                    referral_code=_clean_field(payload.get("referral_code"), 80),
                    notes=_clean_field(payload.get("notes"), 2000),
                    next_interview=_clean_field(payload.get("next_interview"), 40),
                )
        except ValueError as exc:
            raise ApiError(HTTPStatus.BAD_REQUEST, str(exc))

    def _manual_job(self, payload: dict) -> dict:
        app = self.app
        company = _clean_field(payload.get("company"), 120)
        title = _clean_field(payload.get("title"), 200)
        url = _clean_field(payload.get("url"), 500)
        location = _clean_field(payload.get("location"), 200)
        job_type = _clean_field(payload.get("job_type"), 30)
        direction = _clean_field(payload.get("direction"), 30)
        if not company or not title:
            raise ApiError(HTTPStatus.BAD_REQUEST, "公司与岗位名称必填")
        if not url.lower().startswith(("http://", "https://")):
            raise ApiError(HTTPStatus.BAD_REQUEST, "申请链接必须以 http:// 或 https:// 开头")
        if job_type not in crawler.JOB_TYPES:
            raise ApiError(HTTPStatus.BAD_REQUEST, "job_type 非法")
        if direction not in crawler.DIRECTIONS:
            raise ApiError(HTTPStatus.BAD_REQUEST, "direction 非法")
        record = {
            "company": company, "title": title, "url": url, "location": location,
            "job_type": job_type, "direction": direction,
            "region": crawler.detect_region(location),
            "tags": [crawler.DIRECTION_LABELS[direction], "手动录入"],
        }
        with app.lock:
            return db.add_manual_job(app.conn, record)

    # ------------------------------------------------------------ 静态资源
    def _serve_static(self, path: str):
        relative = "index.html" if path in ("/", "/index.html") else path.lstrip("/")
        if relative.startswith("static/"):
            relative = relative[len("static/"):]
        target = (STATIC_DIR / relative).resolve()
        if target.suffix.lower() not in STATIC_EXTENSIONS:
            raise ApiError(HTTPStatus.NOT_FOUND, "不支持的静态资源类型")
        if not str(target).startswith(str(STATIC_DIR.resolve())) or not target.is_file():
            raise ApiError(HTTPStatus.NOT_FOUND, "资源不存在: %s" % path)
        content_type = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in ("application/javascript", "application/json"):
            content_type += "; charset=utf-8"
        self._send(HTTPStatus.OK, target.read_bytes(), content_type)


def build_server(host: str, port: int, app: App) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"app": app})
    return ThreadingHTTPServer((host, port), handler)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Intern & NewGrad Radar 服务")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--db", default=str(DEFAULT_DB))
    parser.add_argument("--no-initial-sync", action="store_true", help="启动时不自动抓取")
    parser.add_argument(
        "--refresh-hours", type=float, default=DEFAULT_REFRESH_HOURS,
        help="自动定时同步间隔（小时），0 表示关闭；默认 6",
    )
    args = parser.parse_args(argv)

    app = App(Path(args.db), auto_refresh_hours=args.refresh_hours)
    server = build_server(args.host, args.port, app)
    print("Intern & NewGrad Radar 已启动: http://%s:%d" % (args.host, args.port))
    print("数据库: %s" % app.db_path)
    if not args.no_initial_sync:
        print("后台同步全部数据源中…（可在页面查看进度）")
        app.start_background_sync()
    if app.start_auto_refresh():
        print("自动定时同步已开启：每 %.2f 小时刷新一次公开源" % args.refresh_hours)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n收到中断，正在退出…")
    finally:
        app.stop_auto_refresh()
        server.server_close()
        with app.lock:
            app.conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
