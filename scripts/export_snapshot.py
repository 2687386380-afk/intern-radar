"""导出纯静态托管用的公开快照 static/data/snapshot.json 与 static/llms.txt。

流程：并发抓取全部公开数据源 → 写入一次性临时 SQLite（不碰本地私人库）
→ 复用 db / server 的检索与技能统计逻辑 → 输出不含任何私人投递记录的干净快照，
并同步原子生成符合 llmstxt.org 的 static/llms.txt（机器可读索引，同样零私人数据）。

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
TOP_SKILLS = 10

SITE_URL = "https://2687386380-afk.github.io/intern-radar/"
SNAPSHOT_URL = SITE_URL + "data/snapshot.json"
SKILL_URL = (
    "https://raw.githubusercontent.com/2687386380-afk/intern-radar/main/"
    "skills/intern-radar/SKILL.md"
)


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


def llms_path_for(out_path: Path) -> Path:
    """快照落在 <站点根>/data/snapshot.json 时，llms.txt 落在 <站点根>/llms.txt。"""
    out = Path(out_path)
    parent = out.parent
    if parent.name == "data":
        parent = parent.parent
    return parent / "llms.txt"


def top_skills(snapshot: dict, limit: int = TOP_SKILLS) -> list[dict]:
    """技能需求已按命中岗位数降序排好，直接取前 N 作为高频技能。"""
    skills = (snapshot.get("skills") or {}).get("skills") or []
    return [skill for skill in skills if isinstance(skill, dict)][:limit]


def build_llms_txt(snapshot: dict) -> str:
    """按 llmstxt.org 规范生成机器可读索引：只含公开聚合统计，零私人数据。"""
    total_jobs = int(snapshot.get("total_jobs") or 0)
    job_types = "；".join(
        "`%s` %s" % (key, crawler.JOB_TYPE_LABELS.get(key, key)) for key in crawler.JOB_TYPES
    )
    directions = "；".join(
        "`%s` %s" % (key, crawler.DIRECTION_LABELS.get(key, key)) for key in crawler.DIRECTIONS
    )
    regions = " / ".join(crawler.REGIONS)

    lines = [
        "# Intern & NewGrad Radar",
        "",
        "> CS / AI 实习与校招岗位聚合雷达的机器可读入口：真实公开岗位快照 JSON + 技能需求统计。"
        "零 API Key、零登录、零私人数据。",
        "",
        "Base URL: %s" % SITE_URL,
        "",
        "本文件由 `scripts/export_snapshot.py` 在每次导出快照时自动生成，"
        "内容全部来自公开数据源（Greenhouse / Lever 公开 API 与 GitHub 开源社区榜单），"
        "不含任何私人投递记录、屏蔽记录或内推码；快照每 12 小时由 GitHub Actions 重新抓取。",
        "",
        "### 快照字段 Schema（`data/snapshot.json`）",
        "",
        "- `generated_at`（string）：快照生成时间，UTC ISO8601",
        "- `mode`（string）：固定为 `static-snapshot`",
        "- `total_jobs`（integer）：真实岗位总数，等于 `jobs` 数组长度",
        "- `jobs`（array）：岗位数组，单条字段见下",
        "- `skills`（object）：技能需求统计，含 `total_jobs` / `skills` / `directions`",
        "- `sources`（array）：每个公开数据源配置与本次同步结果",
        "- `direct_wall`（object）：国内官方校招直达入口，仅官方站点链接",
        "- `meta`（object）：筛选项 facets、标签字典与同步状态",
        "",
        "单条岗位（`jobs[]`）字段：",
        "",
        "- `uid`（string）：稳定去重主键",
        "- `company` / `title` / `location`（string）：源站返回的真实公司 / 岗位 / 地点",
        "- `url`（string）：官方申请链接，恒为 https",
        "- `job_type`（string）：%s" % job_types,
        "- `direction`（string，主方向）：%s" % directions,
        "- `region`（string）：%s" % regions,
        "- `tags`（array of string）：标签，如 `FAANG+`、`AI / ML`",
        "- `posted_at` / `deadline`（string 或 null）：源站发布时间 / 申请截止时间，UTC",
        "- `first_seen_at`（string 或 null）：本库首次入库时间，重复同步不覆盖",
        "- `fresh_days`（integer 或 null）/ `fresh_basis`（`posted` / `first_seen` / 空）/ "
        "`is_new`（boolean）：新鲜度，只依据真实时间戳",
        "- `skills`（array of string）：该岗位命中的技能 key，与 `skills.skills[].key` 对应",
        "- `source_id` / `source_type` / `source_label` / `synced_at` / `age_raw` / "
        "`is_manual`：数据来源与同步元信息",
        "",
        "### 当前快照统计",
        "",
        "- 生成时间：%s（UTC）" % (snapshot.get("generated_at") or "未知"),
        "- 真实岗位总数：%d" % total_jobs,
        "",
        "#### Top %d 高频技能（按命中岗位数降序）" % TOP_SKILLS,
        "",
    ]

    skills = top_skills(snapshot)
    if skills:
        for rank, skill in enumerate(skills, start=1):
            share = float(skill.get("share") or 0.0) * 100
            lines.append(
                "%d. %s（`%s`）：%d 个岗位 · 占比 %.2f%%"
                % (rank, skill.get("label", ""), skill.get("key", ""),
                   int(skill.get("count") or 0), share)
            )
    else:
        lines.append("- 本次快照没有技能统计")

    lines += [
        "",
        "## 机器可读入口",
        "",
        "- [岗位快照 JSON](%s): 全部真实岗位 + 筛选项字典 + 技能需求统计（只读）" % SNAPSHOT_URL,
        "- [Agent Skill 说明书 SKILL.md](%s): 任何 Coding Agent 零配置调用本数据的完整步骤与边界"
        % SKILL_URL,
        "",
    ]
    return "\n".join(lines)


def write_llms_txt(snapshot: dict, out_path: Path) -> None:
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as handle:  # 固定 LF，避免跨平台 diff 抖动
        handle.write(build_llms_txt(snapshot))
    os.replace(tmp, out)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="导出 Intern Radar 静态快照")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="快照输出路径")
    parser.add_argument("--llms-out", default=None, help="llms.txt 输出路径（默认由快照路径推导）")
    parser.add_argument("--sources", default=str(server.SOURCES_FILE))
    parser.add_argument("--wall", default=str(server.WALL_FILE))
    args = parser.parse_args(argv)

    out_path = Path(args.out)
    llms_path = Path(args.llms_out) if args.llms_out else llms_path_for(out_path)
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
    write_llms_txt(snapshot, llms_path)
    print(
        "快照已导出：%s（%d 个岗位 · 数据源 %d/%d 成功）"
        % (out_path, snapshot["total_jobs"], summary["ok_sources"], summary["sources"])
    )
    print("llms.txt 已生成：%s" % llms_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
