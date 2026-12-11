"""导出纯静态托管用的公开快照 static/data/snapshot.json。

流程：并发抓取全部公开数据源 → 写入一次性临时 SQLite（不碰本地私人库）
→ 复用 db / server 的检索与技能统计逻辑 → 输出不含任何私人投递记录的干净快照。

只依赖 Python 标准库；GitHub Actions 里由 .github/workflows/update-intern-radar.yml 定时调用。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import crawler  # noqa: E402
import db  # noqa: E402
import server  # noqa: E402

DEFAULT_OUT = BASE_DIR / "static" / "data" / "snapshot.json"
PAGE_SIZE = 1000  # db.query_jobs 单页上限


def previous_first_seen(out_path: Path) -> dict[str, str]:
    """上一版快照里的首次入库时间：临时库每次重建，不继承就会让无发布时间的岗位永远显示成 NEW。"""
    try:
        payload = json.loads(Path(out_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {
        job["uid"]: job["first_seen_at"]
        for job in payload.get("jobs") or []
        if isinstance(job, dict) and job.get("uid") and job.get("first_seen_at")
    }


def fetch_all_jobs(conn) -> list[dict]:
    jobs: list[dict] = []
    offset = 0
    while True:
        page = db.query_jobs(conn, {"hidden": "all", "limit": PAGE_SIZE, "offset": offset})
        jobs.extend(page)
        if len(page) < PAGE_SIZE:
            return jobs
        offset += PAGE_SIZE


def collect_jobs(conn, first_seen: dict[str, str]) -> list[dict]:
    skills_by_uid = {
        row["uid"]: db.skill_keys_for_row(row)
        for row in conn.execute("SELECT uid, title, tags, direction FROM jobs")
    }
    jobs = fetch_all_jobs(conn)
    for job in jobs:
        job["skills"] = skills_by_uid.get(job["uid"], [])
        if job["uid"] in first_seen:
            job["first_seen_at"] = first_seen[job["uid"]]
    return db.annotate_freshness(jobs)


def build_snapshot(app, first_seen: dict[str, str] | None = None) -> dict:
    """把一次完整同步的结果整理成前端可直接消费的快照（不含投递看板与屏蔽记录）。"""
    first_seen = first_seen or {}
    with app.lock:
        jobs = collect_jobs(app.conn, first_seen)
        skills = db.skill_demand(app.conn)
        logs = db.recent_sync_logs(app.conn, limit=200)
        meta = app.meta()
    latest: dict[str, dict] = {}
    for entry in logs:
        latest.setdefault(entry["source_id"], entry)
    for row in skills["directions"]:
        row["label"] = crawler.DIRECTION_LABELS.get(row["value"], row["value"])
    skills.update(ok=True, generated_at=db.utcnow_iso())
    return {
        "generated_at": db.utcnow_iso(),
        "mode": "static-snapshot",
        "total_jobs": len(jobs),
        "meta": {
            "total_jobs": meta["total_jobs"],
            "facets": meta["facets"],
            "labels": meta["labels"],
            "sync": meta["sync"],
        },
        "jobs": jobs,
        "direct_wall": app.load_wall(),
        "sources": [dict(source, last=latest.get(source["id"])) for source in app.load_sources()],
        "skills": skills,
    }


def write_snapshot(snapshot: dict, out_path: Path) -> None:
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, out)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="导出 Intern Radar 静态快照")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="快照输出路径")
    parser.add_argument("--sources", default=str(server.SOURCES_FILE))
    parser.add_argument("--wall", default=str(server.WALL_FILE))
    args = parser.parse_args(argv)

    out_path = Path(args.out)
    with tempfile.TemporaryDirectory(prefix="intern-radar-snapshot-") as tmpdir:
        app = server.App(Path(tmpdir) / "snapshot.db", Path(args.sources), Path(args.wall))
        try:
            summary = app.run_sync()
            snapshot = build_snapshot(app, previous_first_seen(out_path))
        finally:
            app.conn.close()

    if not snapshot["jobs"]:
        print("本次抓取没有拿到任何岗位，已跳过写入以保留现有快照", file=sys.stderr)
        return 1

    write_snapshot(snapshot, out_path)
    print(
        "快照已导出：%s（%d 个岗位 · 数据源 %d/%d 成功）"
        % (out_path, snapshot["total_jobs"], summary["ok_sources"], summary["sources"])
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
