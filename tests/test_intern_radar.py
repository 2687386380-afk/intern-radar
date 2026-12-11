"""Intern & NewGrad Radar 自动化测试（全部离线，不依赖外网）。

运行:  python -m unittest discover -s tests -v
"""

from __future__ import annotations

import contextlib
import csv
import http.client
import io
import json
import os
import re
import socket
import ssl
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import crawler  # noqa: E402
import db  # noqa: E402
import export_snapshot  # noqa: E402
import server  # noqa: E402

NOW = datetime(2026, 12, 11, 12, 0, 0, tzinfo=timezone.utc)

GREENHOUSE_PAYLOAD = {
    "jobs": [
        {
            "id": 101,
            "title": "Software Engineer Intern, Summer 2027",
            "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/101",
            "company_name": "Acme AI",
            "location": {"name": "San Francisco, CA"},
            "first_published": "2026-12-05T10:00:00-05:00",
            "updated_at": "2026-12-09T10:00:00-05:00",
            "application_deadline": "2027-01-31T23:59:59-05:00",
            "metadata": [
                {"name": "Career Page Posting Category", "value": ["Engineering", "University Recruiting"]}
            ],
        },
        {
            "id": 102,
            "title": "International Policy Lead",  # 不应被当成实习
            "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/102",
            "company_name": "Acme AI",
            "location": {"name": "Dublin, IE"},
            "first_published": "2026-12-01T10:00:00Z",
        },
        {
            "id": 103,
            "title": "Machine Learning Engineer, New Grad",
            "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/103",
            "company_name": "Acme AI",
            "location": {"name": "Beijing, China"},
            "first_published": "2026-12-10T10:00:00Z",
        },
        {
            "id": 104,
            "title": "Product Manager Intern",
            "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/104",
            "company_name": "Acme AI",
            "location": {"name": "New York, NY"},
        },
        {"id": None, "title": "Broken", "absolute_url": ""},
    ]
}

LEVER_PAYLOAD = [
    {
        "id": "lv-1",
        "text": "AI Engineering Intern, Operational Safety [Summer 2027]",
        "hostedUrl": "https://jobs.lever.co/zoox/lv-1",
        "createdAt": 1794011275431,
        "categories": {"location": "Foster City, CA", "team": "Safety", "department": "Engineering"},
        "workplaceType": "onsite",
    },
    {
        "id": "lv-2",
        "text": "Senior Backend Engineer",
        "hostedUrl": "https://jobs.lever.co/zoox/lv-2",
        "createdAt": 1794011275431,
        "categories": {"location": "Remote"},
    },
]

GITHUB_README = """
## Software Engineering Internship Roles
<table>
<thead><tr><th>Company</th><th>Role</th><th>Location</th><th>Application</th><th>Age</th></tr></thead>
<tbody>
<tr>
<td><strong><a href="https://simplify.jobs/c/Planet-Labs">Planet Labs</a></strong></td>
<td>Software Engineer Intern - Enterprise AI</td>
<td>SF</td>
<td><div align="center"><a href="https://job-boards.greenhouse.io/planetlabs/jobs/8448489?utm_source=Simplify"><img src="https://i.imgur.com/fbjwDvo.png" width="50" alt="Apply"></a> <a href="https://simplify.jobs/p/abc"><img src="https://i.imgur.com/aVnQdox.png" width="26" alt="Simplify"></a></div></td>
<td>0d</td>
</tr>
<tr>
<td>&#128293; <strong><a href="https://simplify.jobs/c/Google">Google</a></strong></td>
<td>Software Engineering Internship &#127891;</td>
<td>Seattle, WA</td>
<td><div align="center"><a href="https://www.google.com/careers/jobs/1"><img src="https://i.imgur.com/fbjwDvo.png" width="50" alt="Apply"></a></div></td>
<td>3d</td>
</tr>
<tr>
<td>NoLink Co</td>
<td>Backend Intern</td>
<td>Remote</td>
<td>no link here</td>
<td>1mo</td>
</tr>
</tbody>
</table>
"""

PIPE_TABLE = """
| Company | Role | Location | Application | Age |
| --- | --- | --- | :---: | :---: |
| Hooli | Data Science Intern | Boston, MA | [Apply](https://hooli.example/jobs/1) | 2d |
"""

SOURCES = [
    {"id": "gh:acme", "type": "greenhouse", "slug": "acme", "name": "Acme AI"},
    {"id": "lv:zoox", "type": "lever", "slug": "zoox", "name": "Zoox"},
    {
        "id": "ghub:list",
        "type": "github_table",
        "name": "Community List",
        "url": "https://raw.githubusercontent.com/demo/list/main/README.md",
        "default_job_type": "intern_summer",
    },
]


def fake_json(url, timeout=None, retries=1):
    if "/boards/acme/" in url:
        return GREENHOUSE_PAYLOAD
    if "/postings/zoox" in url:
        return LEVER_PAYLOAD
    if "greenhouse" in url:
        return {"jobs": []}
    if "lever" in url:
        return []
    raise AssertionError("unexpected url: %s" % url)


def fake_text(url, timeout=None, retries=1):
    if "README" in url:
        return GITHUB_README
    raise AssertionError("unexpected url: %s" % url)


# ---------------------------------------------------------------- 分类引擎

class ClassificationTests(unittest.TestCase):
    def test_intern_word_boundary(self):
        self.assertEqual(
            crawler.detect_job_type("Software Engineer Intern"), "intern_summer"
        )
        self.assertIsNone(crawler.detect_job_type("International Policy Lead"))
        self.assertIsNone(crawler.detect_job_type("Internal Communications Manager"))

    def test_season_and_coop(self):
        self.assertEqual(crawler.detect_job_type("SWE Intern, Summer 2027"), "intern_summer")
        self.assertEqual(crawler.detect_job_type("暑期实习 - 算法"), "intern_summer")
        self.assertEqual(crawler.detect_job_type("Software Engineer Co-op"), "intern_daily")
        self.assertEqual(crawler.detect_job_type("Fall 2027 Intern"), "intern_daily")
        self.assertEqual(
            crawler.detect_job_type("Backend Intern", default="intern_daily"), "intern_daily"
        )

    def test_new_grad(self):
        self.assertEqual(crawler.detect_job_type("Machine Learning Engineer, New Grad"), "newgrad")
        self.assertEqual(crawler.detect_job_type("Software Engineer, University Graduate"), "newgrad")
        self.assertEqual(crawler.detect_job_type("2027 届校招研发工程师"), "newgrad")
        self.assertIsNone(crawler.detect_job_type("Senior Backend Engineer"))

    def test_intern_wins_over_graduate(self):
        self.assertEqual(
            crawler.detect_job_type("Technology Operations Graduate Associate Intern"),
            "intern_summer",
        )

    def test_metadata_fallback(self):
        self.assertEqual(
            crawler.detect_job_type("Software Engineer", "Emerging Talent Recruiting - Interns"),
            "intern_summer",
        )
        self.assertEqual(
            crawler.detect_job_type("Software Engineer", "University Recruiting"), "newgrad"
        )

    def test_directions_multi_label(self):
        self.assertEqual(crawler.detect_directions("PhD GenAI Research Scientist Intern"), ["research", "ai_ml"])
        self.assertEqual(crawler.detect_directions("Data Scientist"), ["data_quant"])
        self.assertEqual(crawler.detect_directions("Frontend Engineer"), ["frontend"])
        self.assertEqual(crawler.detect_directions("Backend Engineer"), ["backend"])
        self.assertEqual(crawler.detect_directions("Kernel Engineer, Infrastructure"), ["systems"])
        self.assertEqual(crawler.detect_directions("Product Manager Intern"), [])
        self.assertEqual(crawler.detect_directions("Full Stack Engineer"), ["backend", "frontend"])

    def test_region_detection(self):
        self.assertEqual(crawler.detect_region("San Francisco, CA"), "US")
        self.assertEqual(crawler.detect_region("Remote - US: Select locations"), "US")
        self.assertEqual(crawler.detect_region("Beijing, China"), "China")
        self.assertEqual(crawler.detect_region("上海"), "China")
        self.assertEqual(crawler.detect_region("Toronto, Canada"), "Global/Remote")
        self.assertEqual(crawler.detect_region("Dublin, IE"), "Global/Remote")
        self.assertEqual(crawler.detect_region(""), "Global/Remote")

    def test_classify_rejects_off_topic(self):
        raw = {"title": "Product Manager Intern", "url": "https://example.com/1",
               "company": "Acme", "location": "New York, NY"}
        self.assertIsNone(crawler.classify(raw, SOURCES[0], NOW))

    def test_classify_rejects_bad_url(self):
        raw = {"title": "Software Engineer Intern", "url": "javascript:alert(1)",
               "company": "Acme", "location": "Remote"}
        self.assertIsNone(crawler.classify(raw, SOURCES[0], NOW))

    def test_classify_builds_full_record(self):
        raw = {
            "external_id": "1", "company": "Acme AI", "title": "ML Engineer Intern",
            "location": "Beijing, China", "url": "https://example.com/apply",
            "posted_at": "2026-12-01T00:00:00Z", "flags": ["faang"], "age_raw": "2d",
        }
        job = crawler.classify(raw, SOURCES[0], NOW)
        self.assertEqual(job["uid"], "greenhouse:acme:1")
        self.assertEqual(job["job_type"], "intern_summer")
        self.assertEqual(job["direction"], "ai_ml")
        self.assertEqual(job["region"], "China")
        self.assertEqual(job["company"], "Acme AI")
        self.assertIn("FAANG+", json.loads(job["tags"]))
        self.assertEqual(job["synced_at"], "2026-12-11T12:00:00Z")


# ---------------------------------------------------------------- 解析器

class ParserTests(unittest.TestCase):
    def test_greenhouse_parse(self):
        raws = crawler.parse_greenhouse(GREENHOUSE_PAYLOAD, SOURCES[0])
        self.assertEqual(len(raws), 4)  # id=None 的脏数据被丢弃
        first = raws[0]
        self.assertEqual(first["external_id"], "101")
        self.assertEqual(first["company"], "Acme AI")
        self.assertEqual(first["location"], "San Francisco, CA")
        self.assertEqual(first["posted_at"], "2026-12-05T15:00:00Z")
        self.assertEqual(first["deadline"], "2027-02-01T04:59:59Z")
        self.assertIn("University Recruiting", first["extra_text"])

    def test_lever_parse(self):
        raws = crawler.parse_lever(LEVER_PAYLOAD, SOURCES[1])
        self.assertEqual(len(raws), 2)
        self.assertEqual(raws[0]["url"], "https://jobs.lever.co/zoox/lv-1")
        self.assertEqual(raws[0]["location"], "Foster City, CA")
        self.assertTrue(raws[0]["posted_at"].startswith("2026-"))
        self.assertIn("Safety", raws[0]["extra_text"])

    def test_github_html_table(self):
        raws = crawler.parse_github_table(GITHUB_README, SOURCES[2], NOW)
        self.assertEqual(len(raws), 2)  # 无申请链接的行被丢弃
        self.assertEqual(raws[0]["company"], "Planet Labs")
        self.assertEqual(raws[0]["url"], "https://job-boards.greenhouse.io/planetlabs/jobs/8448489?utm_source=Simplify")
        self.assertEqual(raws[0]["posted_at"], "2026-12-11T12:00:00Z")
        self.assertEqual(raws[1]["company"], "Google")
        self.assertEqual(raws[1]["title"], "Software Engineering Internship")
        self.assertEqual(sorted(raws[1]["flags"]), ["advanced_degree", "faang"])
        self.assertEqual(raws[1]["posted_at"], "2026-12-08T12:00:00Z")
        self.assertEqual(raws[1]["age_raw"], "3d")

    def test_github_pipe_table_fallback(self):
        raws = crawler.parse_github_table(PIPE_TABLE, SOURCES[2], NOW)
        self.assertEqual(len(raws), 1)
        self.assertEqual(raws[0]["company"], "Hooli")
        self.assertEqual(raws[0]["url"], "https://hooli.example/jobs/1")

    def test_github_empty_input(self):
        self.assertEqual(crawler.parse_github_table("", SOURCES[2], NOW), [])


# ---------------------------------------------------------------- 抓取编排

class CrawlTests(unittest.TestCase):
    def test_crawl_source_greenhouse(self):
        result = crawler.crawl_source(
            SOURCES[0], fetch_json_fn=fake_json, fetch_text_fn=fake_text, now=NOW
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["fetched"], 4)
        self.assertEqual(result["kept"], 2)  # PM 实习 + International 被过滤
        titles = {job["title"] for job in result["jobs"]}
        self.assertIn("Software Engineer Intern, Summer 2027", titles)
        self.assertIn("Machine Learning Engineer, New Grad", titles)

    def test_crawl_source_lever_and_github(self):
        lever = crawler.crawl_source(
            SOURCES[1], fetch_json_fn=fake_json, fetch_text_fn=fake_text, now=NOW
        )
        self.assertTrue(lever["ok"])
        self.assertEqual(lever["kept"], 1)
        github = crawler.crawl_source(
            SOURCES[2], fetch_json_fn=fake_json, fetch_text_fn=fake_text, now=NOW
        )
        self.assertTrue(github["ok"])
        self.assertEqual(github["kept"], 2)

    def test_failure_isolation(self):
        def flaky_json(url, timeout=None, retries=1):
            if "acme" in url:
                raise crawler.SourceError("HTTP 404 Not Found")
            return LEVER_PAYLOAD

        results = crawler.crawl_all(
            SOURCES[:2], fetch_json_fn=flaky_json, fetch_text_fn=fake_text, now=NOW
        )
        by_id = {r["source_id"]: r for r in results}
        self.assertFalse(by_id["gh:acme"]["ok"])
        self.assertIn("404", by_id["gh:acme"]["error"])
        self.assertEqual(by_id["gh:acme"]["jobs"], [])
        self.assertTrue(by_id["lv:zoox"]["ok"])

    def test_unknown_source_type_isolated(self):
        result = crawler.crawl_source({"id": "x", "type": "weird", "name": "x"}, now=NOW)
        self.assertFalse(result["ok"])
        self.assertIn("未知数据源类型", result["error"])

    def test_crawl_all_runs_every_source(self):
        results = crawler.crawl_all(
            SOURCES, workers=4, fetch_json_fn=fake_json, fetch_text_fn=fake_text, now=NOW
        )
        self.assertEqual(len(results), 3)
        self.assertTrue(all(r["ok"] for r in results))

    def test_crawl_all_honours_per_source_timeout(self):
        seen = {}

        def recording_text(url, timeout=None, retries=1):
            seen[url] = timeout
            return GITHUB_README

        slow_source = dict(SOURCES[2], timeout_seconds=90)
        crawler.crawl_all(
            [slow_source], timeout=5, now=NOW,
            fetch_json_fn=fake_json, fetch_text_fn=recording_text,
        )
        self.assertEqual(list(seen.values()), [90.0])

        seen.clear()
        crawler.crawl_all(
            [SOURCES[2]], timeout=5, now=NOW,
            fetch_json_fn=fake_json, fetch_text_fn=recording_text,
        )
        self.assertEqual(list(seen.values()), [5])


# ---------------------------------------------------------------- 存储

class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.init_db(self.conn)
        self.jobs = []
        for source in SOURCES[:2]:
            result = crawler.crawl_source(
                source, fetch_json_fn=fake_json, fetch_text_fn=fake_text, now=NOW
            )
            self.jobs.extend(result["jobs"])

    def tearDown(self):
        self.conn.close()

    def test_upsert_dedupes(self):
        inserted, updated = db.upsert_jobs(self.conn, self.jobs)
        self.assertEqual((inserted, updated), (len(self.jobs), 0))
        inserted, updated = db.upsert_jobs(self.conn, self.jobs)
        self.assertEqual((inserted, updated), (0, len(self.jobs)))
        self.assertEqual(db.count_jobs(self.conn), len(self.jobs))

    def test_query_filters(self):
        db.upsert_jobs(self.conn, self.jobs)
        self.assertEqual(len(db.query_jobs(self.conn, {})), len(self.jobs))
        self.assertEqual(len(db.query_jobs(self.conn, {"job_type": "newgrad"})), 1)
        self.assertEqual(len(db.query_jobs(self.conn, {"region": "China"})), 1)
        self.assertEqual(len(db.query_jobs(self.conn, {"direction": "ai_ml"})), 2)
        self.assertEqual(len(db.query_jobs(self.conn, {"q": "Zoox"})), 1)
        self.assertEqual(len(db.query_jobs(self.conn, {"q": "%"})), 0)  # LIKE 通配符被转义
        cutoff = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        expected = [j for j in self.jobs if j["posted_at"] and j["posted_at"] >= cutoff]
        self.assertEqual(len(db.query_jobs(self.conn, {"since_days": 1})), len(expected))
        self.assertEqual(len(db.query_jobs(self.conn, {"limit": 1})), 1)

    def test_facets(self):
        db.upsert_jobs(self.conn, self.jobs)
        facets = db.facets(self.conn)
        self.assertTrue(facets["companies"])
        self.assertEqual(
            sum(row["count"] for row in facets["directions"]), len(self.jobs)
        )

    def test_pipeline_state_machine(self):
        db.upsert_jobs(self.conn, self.jobs)
        uid = self.jobs[0]["uid"]
        with self.assertRaises(ValueError):
            db.save_pipeline(self.conn, uid, "offer")  # 新建只能 todo / applied
        entry = db.save_pipeline(self.conn, uid, "todo", notes="先改简历")
        self.assertEqual(entry["status"], "todo")
        self.assertIn("applied", entry["allowed_next"])

        with self.assertRaises(ValueError):
            db.save_pipeline(self.conn, uid, "offer")  # todo -> offer 非法
        db.save_pipeline(self.conn, uid, "applied", applied_date="2026-12-11")
        db.save_pipeline(self.conn, uid, "assessment")
        db.save_pipeline(self.conn, uid, "interview", next_interview="2026-12-20T15:00")
        final = db.save_pipeline(
            self.conn, uid, "offer", referral_code="ABC123",
            next_interview="2026-12-20T15:00",
        )
        self.assertEqual(final["status"], "offer")
        self.assertEqual(final["referral_code"], "ABC123")
        self.assertEqual(final["next_interview"], "2026-12-20T15:00")

        items = db.list_pipeline(self.conn)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["status_label"], "Offer")
        self.assertTrue(db.delete_pipeline(self.conn, uid))
        self.assertFalse(db.delete_pipeline(self.conn, uid))

    def test_pipeline_requires_existing_job(self):
        with self.assertRaises(ValueError):
            db.save_pipeline(self.conn, "greenhouse:acme:999", "todo")

    def test_query_jobs_rejects_unknown_skill(self):
        with self.assertRaises(ValueError):
            db.query_jobs(self.conn, {"skill": "not_a_skill"})

    def test_manual_job_roundtrip(self):
        job = db.add_manual_job(self.conn, {
            "company": "内推公司", "title": "算法实习生", "url": "https://example.com/job",
            "location": "北京", "job_type": "intern_daily", "direction": "ai_ml",
            "region": "China", "tags": ["AI / ML"],
        })
        self.assertTrue(job["uid"].startswith("manual:"))
        self.assertTrue(job["is_manual"])
        self.assertEqual(job["region"], "China")
        self.assertEqual(len(db.query_jobs(self.conn, {"source_type": "manual"})), 1)

    def test_markdown_export(self):
        db.upsert_jobs(self.conn, self.jobs)
        uid = self.jobs[0]["uid"]
        db.save_pipeline(
            self.conn, uid, "applied", applied_date="2026-12-11",
            notes="多轮面试 | 注意准备", referral_code="REF-1",
        )
        markdown = db.export_markdown(self.conn)
        self.assertIn("| 公司 | 岗位 | 地点 | 状态 |", markdown)
        self.assertIn("已投递", markdown)
        self.assertIn("多轮面试 \\| 注意准备", markdown)
        self.assertIn("[投递](https://", markdown)


# ---------------------------------------------------------------- HTTP API

class HttpApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        tmpdir = Path(cls.tmp.name)
        cls.sources_file = tmpdir / "sources.json"
        cls.sources_file.write_text(
            json.dumps({"defaults": {"timeout_seconds": 5, "max_workers": 4}, "sources": SOURCES}),
            encoding="utf-8",
        )
        cls.wall_file = tmpdir / "direct_wall.json"
        cls.wall_file.write_text(json.dumps({"groups": []}), encoding="utf-8")
        cls.app = server.App(tmpdir / "radar.db", cls.sources_file, cls.wall_file)
        cls.server = server.build_server("127.0.0.1", 0, cls.app)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = "http://127.0.0.1:%d" % cls.port
        cls._log_patch = mock.patch.object(server.Handler, "log_message", lambda *a, **k: None)
        cls._log_patch.start()

    @classmethod
    def tearDownClass(cls):
        cls._log_patch.stop()
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)
        with cls.app.lock:
            cls.app.conn.close()
        cls.tmp.cleanup()

    def request(self, path, method="GET", payload=None):
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self.base + path, data=data, method=method,
            headers={"Content-Type": "application/json"} if data else {},
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, resp.read().decode("utf-8"), dict(resp.headers)
        except urllib.error.HTTPError as exc:
            with exc:
                body = exc.read().decode("utf-8")
            return exc.code, body, dict(exc.headers)

    def get_json(self, path):
        status, body, _ = self.request(path)
        self.assertEqual(status, 200, body)
        return json.loads(body)

    def test_health_and_meta(self):
        self.assertTrue(self.get_json("/api/health")["ok"])
        meta = self.get_json("/api/meta")
        self.assertIn("labels", meta)
        self.assertIn("transitions", meta["labels"])
        self.assertEqual(meta["total_jobs"], 0)

    def test_static_contract(self):
        for path, needle in (
            ("/", "Intern &amp; NewGrad Radar"),
            ("/static/app.js", "safeUrl"),
            ("/static/styles.css", "--teal"),
        ):
            status, body, headers = self.request(path)
            self.assertEqual(status, 200, path)
            self.assertIn(needle, body)
            self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")

    def test_path_traversal_blocked(self):
        for path in ("/static/../server.py", "/static/%2e%2e/server.py", "/static/nope.js"):
            status, _body, _headers = self.request(path)
            self.assertEqual(status, 404, path)

    def test_unknown_api_route(self):
        status, body, _ = self.request("/api/nope")
        self.assertEqual(status, 404)
        self.assertFalse(json.loads(body)["ok"])

    def test_sync_with_mocked_crawler(self):
        def fake_crawl_all(sources, **kwargs):
            results = [
                crawler.crawl_source(
                    source, fetch_json_fn=fake_json, fetch_text_fn=fake_text, now=NOW
                )
                for source in sources
            ]
            on_result = kwargs.get("on_result")
            if on_result is not None:  # 与真实 crawl_all 契约一致：逐源回调
                for result in results:
                    on_result(result)
            results.sort(key=lambda r: r["source_id"])
            return results

        configured = self.app.load_sources()
        before = self.get_json("/api/jobs")["count"]
        with mock.patch.object(server.crawler, "crawl_all", fake_crawl_all):
            status, body, _ = self.request("/api/sync", method="POST", payload={})
        self.assertEqual(status, 200, body)
        summary = json.loads(body)["summary"]
        self.assertEqual(summary["sources"], len(configured))
        self.assertEqual(summary["ok_sources"], len(configured))
        self.assertEqual(summary["fetched"], 8)   # greenhouse 4 + lever 2 + github 2
        self.assertEqual(summary["kept"], 5)      # 过滤掉 PM 实习 / International / 资深岗
        self.assertEqual(summary["inserted"], 5)

        jobs = self.get_json("/api/jobs")
        self.assertEqual(jobs["count"], before + 5)
        logs = self.get_json("/api/sync/logs")["logs"]
        self.assertEqual(len(logs), len(configured))
        self.assertTrue(all(log["ok"] for log in logs))

    def test_manual_job_validation(self):
        status, body, _ = self.request("/api/jobs/manual", method="POST", payload={
            "company": "内推公司", "title": "算法实习生", "url": "https://example.com/x",
            "location": "北京", "job_type": "intern_daily", "direction": "ai_ml",
        })
        self.assertEqual(status, 201, body)
        job = json.loads(body)["job"]
        self.assertTrue(job["is_manual"])

        status, body, _ = self.request("/api/jobs/manual", method="POST", payload={
            "company": "X", "title": "Y", "url": "javascript:alert(1)",
            "job_type": "newgrad", "direction": "ai_ml",
        })
        self.assertEqual(status, 400)
        self.assertIn("http", json.loads(body)["error"])

        status, _body, _ = self.request("/api/jobs/manual", method="POST", payload={
            "company": "X", "title": "Y", "url": "https://example.com",
            "job_type": "not_a_type", "direction": "ai_ml",
        })
        self.assertEqual(status, 400)

    def test_pipeline_api_flow_and_export(self):
        status, body, _ = self.request("/api/jobs/manual", method="POST", payload={
            "company": "Pipeline Co", "title": "SWE Intern", "url": "https://example.com/p",
            "location": "Remote", "job_type": "intern_summer", "direction": "backend",
        })
        self.assertEqual(status, 201, body)
        uid = json.loads(body)["job"]["uid"]
        status, body, _ = self.request("/api/pipeline", method="POST",
                                        payload={"job_uid": uid, "status": "todo"})
        self.assertEqual(status, 200, body)

        status, body, _ = self.request("/api/pipeline", method="POST",
                                        payload={"job_uid": uid, "status": "offer"})
        self.assertEqual(status, 400)
        self.assertIn("非法状态迁移", json.loads(body)["error"])

        status, body, _ = self.request("/api/pipeline", method="POST", payload={
            "job_uid": uid, "status": "applied", "applied_date": "2026-12-11",
            "referral_code": "R-1", "notes": "已内推",
        })
        self.assertEqual(status, 200, body)

        items = self.get_json("/api/pipeline")["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["referral_code"], "R-1")

        status, markdown, headers = self.request("/api/pipeline/export.md")
        self.assertEqual(status, 200)
        self.assertIn("text/markdown", headers["Content-Type"])
        self.assertIn("已内推", markdown)

        status, _body, _ = self.request("/api/pipeline/" + urllib.parse.quote(uid),
                                        method="DELETE")
        self.assertEqual(status, 200)
        self.assertEqual(self.get_json("/api/pipeline")["count"], 0)

    def test_add_source_validation(self):
        status, body, _ = self.request("/api/sources", method="POST",
                                        payload={"type": "greenhouse", "slug": "acme", "name": "Dup"})
        self.assertEqual(status, 409)

        status, _body, _ = self.request("/api/sources", method="POST",
                                        payload={"type": "greenhouse", "slug": "bad slug!", "name": "X"})
        self.assertEqual(status, 400)

        status, body, _ = self.request("/api/sources", method="POST",
                                        payload={"type": "lever", "slug": "newco", "name": "NewCo"})
        self.assertEqual(status, 201, body)
        saved = json.loads(self.sources_file.read_text(encoding="utf-8"))["sources"]
        self.assertTrue(any(s["id"] == "lv:newco" for s in saved))

    def test_bad_json_body(self):
        req = urllib.request.Request(
            self.base + "/api/pipeline", data=b"{not json",
            method="POST", headers={"Content-Type": "application/json"},
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(ctx.exception.code, 400)
        ctx.exception.close()


# ---------------------------------------------------------------- 技能缺口分析

def _skill_job(uid, title, direction, tags):
    return {
        "uid": uid, "source_id": "test", "source_type": "greenhouse", "source_label": "Test",
        "company": "Acme", "title": title, "location": "Remote",
        "url": "https://example.com/" + uid, "job_type": "intern_summer",
        "direction": direction, "region": "US",
        "tags": json.dumps(tags, ensure_ascii=False),
        "posted_at": "2026-12-01T00:00:00Z", "deadline": None, "age_raw": "",
        "synced_at": "2026-12-11T12:00:00Z", "is_manual": 0,
    }


SKILL_JOBS = [
    _skill_job("t:1", "Python Backend Engineer Intern", "backend", ["Backend"]),
    _skill_job("t:2", "C++ Systems Engineer Intern (CUDA)", "systems", ["Systems / Infra"]),
    _skill_job("t:3", "PyTorch Machine Learning Intern", "ai_ml", ["AI / ML"]),
    _skill_job("t:4", "Frontend Engineer Intern", "frontend", ["Frontend"]),
    _skill_job("t:5", "Data Analyst Intern (SQL)", "data_quant", ["Data / Quant"]),
]


class SkillAnalyticsApiTests(unittest.TestCase):
    """每个用例一套独立临时库，覆盖空库边界与真实命中统计。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tmpdir = Path(self.tmp.name)
        self.sources_file = tmpdir / "sources.json"
        self.sources_file.write_text(json.dumps({"sources": []}), encoding="utf-8")
        self.wall_file = tmpdir / "direct_wall.json"
        self.wall_file.write_text(json.dumps({"groups": []}), encoding="utf-8")
        self.app = server.App(tmpdir / "radar.db", self.sources_file, self.wall_file)
        self.server = server.build_server("127.0.0.1", 0, self.app)
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self._log_patch = mock.patch.object(server.Handler, "log_message", lambda *a, **k: None)
        self._log_patch.start()

    def tearDown(self):
        self._log_patch.stop()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        with self.app.lock:
            self.app.conn.close()
        self.tmp.cleanup()

    def request(self, path):
        try:
            with urllib.request.urlopen(self.base + path, timeout=10) as resp:
                return resp.status, resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, exc.read().decode("utf-8")

    def get_json(self, path):
        status, body = self.request(path)
        self.assertEqual(status, 200, body)
        return json.loads(body)

    def seed(self):
        with self.app.lock:
            db.upsert_jobs(self.app.conn, SKILL_JOBS)

    def test_empty_db_returns_zero_counts(self):
        data = self.get_json("/api/analytics/skills")
        self.assertTrue(data["ok"])
        self.assertEqual(data["total_jobs"], 0)
        self.assertEqual(data["directions"], [])
        self.assertTrue(data["skills"])
        for skill in data["skills"]:
            self.assertEqual(skill["count"], 0)
            self.assertEqual(skill["share"], 0.0)
        self.assertTrue(data["generated_at"].endswith("Z"))

    def test_counts_match_seeded_jobs(self):
        self.seed()
        data = self.get_json("/api/analytics/skills")
        self.assertEqual(data["total_jobs"], len(SKILL_JOBS))
        by_key = {skill["key"]: skill for skill in data["skills"]}
        expected = {
            "python": 1, "cpp": 1, "cuda_gpu": 1, "pytorch": 1, "ml_llm": 1,
            "systems_infra": 1, "backend": 1, "frontend": 1, "data_sql": 1,
            "java": 0, "rust_go": 0, "ts_js": 0, "distributed": 0, "research": 0,
        }
        self.assertEqual({key: by_key[key]["count"] for key in expected}, expected)
        counts = [skill["count"] for skill in data["skills"]]
        self.assertEqual(counts, sorted(counts, reverse=True))
        self.assertAlmostEqual(by_key["python"]["share"], round(1 / len(SKILL_JOBS), 4))
        self.assertEqual(by_key["java"]["share"], 0.0)
        labels = {row["value"]: row["label"] for row in data["directions"]}
        self.assertEqual(labels["ai_ml"], "AI / ML")

    def test_skill_filter_returns_counted_jobs(self):
        self.seed()
        by_key = {
            skill["key"]: skill
            for skill in self.get_json("/api/analytics/skills")["skills"]
        }
        for key in ("python", "cuda_gpu", "ml_llm", "data_sql"):
            jobs = self.get_json("/api/jobs?skill=" + key)
            self.assertEqual(jobs["count"], by_key[key]["count"], key)
        titles = [job["title"] for job in self.get_json("/api/jobs?skill=cuda_gpu")["jobs"]]
        self.assertEqual(titles, ["C++ Systems Engineer Intern (CUDA)"])

    def test_unknown_skill_rejected(self):
        status, body = self.request("/api/jobs?skill=not_a_skill")
        self.assertEqual(status, 400)
        self.assertIn("未知技能", json.loads(body)["error"])


# ---------------------------------------------------------------- 静态与配置契约

class StaticContractTests(unittest.TestCase):
    def read(self, relative: str) -> str:
        return (ROOT / relative).read_text(encoding="utf-8")

    def test_static_files_exist(self):
        for name in ("index.html", "styles.css", "app.js"):
            self.assertTrue((ROOT / "static" / name).is_file(), name)

    def test_no_cdn_or_external_assets(self):
        patterns = [
            re.compile(r"""(?:src|href)\s*=\s*["']\s*(?:https?:)?//""", re.I),
            re.compile(r"url\(\s*['\"]?\s*(?:https?:)?//", re.I),
            re.compile(r"@import", re.I),
            re.compile(r"\b(?:unpkg|jsdelivr|cdnjs|googleapis|bootcdn|staticfile)\b", re.I),
        ]
        for name in ("index.html", "styles.css", "app.js"):
            text = self.read("static/" + name)
            for pattern in patterns:
                self.assertIsNone(pattern.search(text), "%s 命中 %s" % (name, pattern.pattern))

    def test_no_inline_script_or_style(self):
        html = self.read("static/index.html")
        for match in re.finditer(r"<script\b([^>]*)>(.*?)</script>", html, re.S | re.I):
            self.assertIn("src=", match.group(1))
            self.assertEqual(match.group(2).strip(), "")
        self.assertIsNone(re.search(r"<style\b", html, re.I))
        self.assertIsNone(re.search(r"\sstyle\s*=\s*[\"']", html, re.I))

    def test_no_unsafe_dom_sinks(self):
        script = self.read("static/app.js")
        for forbidden in ("innerHTML", "outerHTML", "document.write", "eval(", "new Function"):
            self.assertNotIn(forbidden, script)
        self.assertIn("textContent", script)
        self.assertIn("noopener", script)

    def test_skill_radar_panel_contract(self):
        html = self.read("static/index.html")
        for needle in ('data-view="skills"', 'id="view-skills"', 'id="skills-summary"',
                       'id="skill-gaps"', 'id="skill-list"', 'id="skill-chip"'):
            self.assertIn(needle, html)
        script = self.read("static/app.js")
        self.assertIn("/api/analytics/skills", script)
        self.assertIn("radar-skills", script)
        self.assertIn("applySkillFilter", script)
        css = self.read("static/styles.css")
        self.assertIn(".gap-card", css)
        self.assertIn(".bar-fill", css)

    def test_funnel_svg_contract(self):
        html = self.read("static/index.html")
        self.assertIn('id="funnel"', html)
        script = self.read("static/app.js")
        self.assertIn("createElementNS", script)
        self.assertIn("renderFunnel", script)
        self.assertIn("转化率", script)
        css = self.read("static/styles.css")
        self.assertIn(".funnel-band", css)

    def test_freshness_and_hidden_ui_contract(self):
        html = self.read("static/index.html")
        for needle in ('data-fresh="7"', 'data-fresh="30"', 'id="btn-hidden"',
                       'id="active-filters"', 'id="sync-meta"', 'class="kbd"'):
            self.assertIn(needle, html)
        script = self.read("static/app.js")
        for needle in ("fresh_days", "fresh_basis", "is_new", "/api/jobs/hide",
                       "hiddenMode", "keydown", "Escape", "单独重试该源",
                       "全部成功", "部分成功", "离线缓存", "查看已隐藏岗位"):
            self.assertIn(needle, script)
        css = self.read("static/styles.css")
        for needle in (".badge-new", ".badge-age", ".chip", ".active-chip", ".sync-meta"):
            self.assertIn(needle, css)

    def test_keyboard_shortcuts_contract(self):
        script = self.read("static/app.js")
        self.assertIn('event.key === "/"', script)
        self.assertIn('event.key === "Escape"', script)
        self.assertIn('$("f-q").focus()', script)
        self.assertIn("dialog.close()", script)

    def test_mobile_breakpoints_cover_375px(self):
        css = self.read("static/styles.css")
        self.assertIn("@media (max-width: 720px)", css)
        self.assertIn("@media (max-width: 420px)", css)

    def test_no_hardcoded_user_paths(self):
        tokens = [str(Path.home()), "C:" + os.sep + "Users", "C:/" + "Users"]
        skip_dirs = {".git", "__pycache__", "data", ".venv"}
        for path in ROOT.rglob("*"):
            if not path.is_file() or path.suffix.lower() not in {
                ".py", ".js", ".css", ".html", ".json", ".md", ".txt"
            }:
                continue
            if any(part in skip_dirs for part in path.parts):
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            for token in tokens:
                self.assertNotIn(token, text, "%s 含硬编码路径" % path.name)

    def test_sources_config_is_valid(self):
        payload = json.loads(self.read("sources.json"))
        sources = payload["sources"]
        self.assertGreaterEqual(len(sources), 10)
        ids = [s["id"] for s in sources]
        self.assertEqual(len(ids), len(set(ids)), "数据源 id 重复")
        types = {s["type"] for s in sources}
        self.assertEqual(types, {"greenhouse", "lever", "github_table"})
        for source in sources:
            if source["type"] in ("greenhouse", "lever"):
                self.assertRegex(source["slug"], r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
                self.assertTrue(source["name"])
            else:
                self.assertIn(source["url"].split("/")[2], server.ALLOWED_GITHUB_HOSTS)
                self.assertIn(source["default_job_type"], crawler.JOB_TYPES)

    def test_direct_wall_links_are_official_https(self):
        wall = json.loads(self.read("direct_wall.json"))
        groups = wall["groups"]
        self.assertGreaterEqual(len(groups), 3)
        for group in groups:
            self.assertTrue(group["items"])
            for item in group["items"]:
                self.assertTrue(item["name"])
                self.assertTrue(item["links"])
                for link in item["links"]:
                    self.assertTrue(link["url"].startswith("https://"), link["url"])
                    self.assertTrue(link["label"])


# ---------------------------------------------------------------- 网络加固

class _FakeResponse:
    def __init__(self, payload: bytes = b"{}"):
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def read(self):
        return self._payload


def _http_error(url: str, code: int, reason: str) -> urllib.error.HTTPError:
    error = urllib.error.HTTPError(url, code, reason, {}, None)
    error.close()  # 测试里不持有响应体，避免 ResourceWarning
    return error


class NetworkHardeningTests(unittest.TestCase):
    """SSL 选项、严格证书校验与瞬时错误短退避重试（全部离线 mock）。"""

    def test_ssl_context_enables_ignore_unexpected_eof(self):
        context = crawler.ssl_context()
        flag = getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)
        if flag:
            self.assertTrue(context.options & flag, "未启用 OP_IGNORE_UNEXPECTED_EOF")

    def test_ssl_context_keeps_strict_verification(self):
        context = crawler.ssl_context()
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)

    def test_ssl_context_is_reused(self):
        self.assertIs(crawler.ssl_context(), crawler.ssl_context())

    def test_https_request_passes_ssl_context(self):
        captured = {}

        def fake_urlopen(request, timeout=None, context=None):
            captured["url"] = request.full_url
            captured["context"] = context
            captured["ua"] = request.get_header("User-agent")
            return _FakeResponse(b'{"jobs": []}')

        with mock.patch.object(crawler.urllib.request, "urlopen", fake_urlopen):
            payload = crawler.fetch_json("https://example.com/jobs", timeout=1, retries=0)
        self.assertEqual(payload, {"jobs": []})
        self.assertIs(captured["context"], crawler.ssl_context())
        self.assertEqual(captured["ua"], crawler.USER_AGENT)

    def test_http_request_has_no_ssl_context(self):
        captured = {}

        def fake_urlopen(request, timeout=None, context=None):
            captured["context"] = context
            return _FakeResponse(b"plain")

        with mock.patch.object(crawler.urllib.request, "urlopen", fake_urlopen):
            text = crawler.fetch_text("http://example.com/readme", timeout=1, retries=0)
        self.assertEqual(text, "plain")
        self.assertIsNone(captured["context"])

    def test_transient_network_error_is_retried(self):
        attempts = {"count": 0}

        def flaky(request, timeout=None, context=None):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise urllib.error.URLError("连接被重置")
            return _FakeResponse(b"ok")

        with mock.patch.object(crawler.urllib.request, "urlopen", flaky), \
                mock.patch.object(crawler.time, "sleep", lambda _seconds: None):
            self.assertEqual(crawler.fetch_text("https://example.com", timeout=1), "ok")
        self.assertEqual(attempts["count"], 2)

    def test_transient_http_status_is_retried_twice(self):
        attempts = {"count": 0}

        def flaky(request, timeout=None, context=None):
            attempts["count"] += 1
            if attempts["count"] <= 2:
                raise _http_error(request.full_url, 503, "Service Unavailable")
            return _FakeResponse(b"recovered")

        with mock.patch.object(crawler.urllib.request, "urlopen", flaky), \
                mock.patch.object(crawler.time, "sleep", lambda _seconds: None):
            self.assertEqual(crawler.fetch_text("https://example.com", timeout=1), "recovered")
        self.assertEqual(attempts["count"], 3)

    def test_permanent_http_error_is_not_retried(self):
        attempts = {"count": 0}

        def failing(request, timeout=None, context=None):
            attempts["count"] += 1
            raise _http_error(request.full_url, 404, "Not Found")

        with mock.patch.object(crawler.urllib.request, "urlopen", failing), \
                mock.patch.object(crawler.time, "sleep", lambda _seconds: None):
            with self.assertRaises(crawler.SourceError) as ctx:
                crawler.fetch_json("https://example.com", timeout=1)
        self.assertIn("404", str(ctx.exception))
        self.assertEqual(attempts["count"], 1)

    def test_retries_exhausted_raises_source_error(self):
        attempts = {"count": 0}

        def failing(request, timeout=None, context=None):
            attempts["count"] += 1
            raise TimeoutError("timed out")

        with mock.patch.object(crawler.urllib.request, "urlopen", failing), \
                mock.patch.object(crawler.time, "sleep", lambda _seconds: None):
            with self.assertRaises(crawler.SourceError):
                crawler.fetch_text("https://example.com", timeout=1)
        self.assertEqual(attempts["count"], crawler.DEFAULT_RETRIES + 1)

    def test_truncated_response_is_retried(self):
        attempts = {"count": 0}

        def flaky(request, timeout=None, context=None):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise http.client.IncompleteRead(b"partial", 100)
            return _FakeResponse(b"complete")

        with mock.patch.object(crawler.urllib.request, "urlopen", flaky), \
                mock.patch.object(crawler.time, "sleep", lambda _seconds: None):
            self.assertEqual(crawler.fetch_text("https://example.com", timeout=1), "complete")
        self.assertEqual(attempts["count"], 2)


# ---------------------------------------------------------------- 屏蔽与新鲜度

def _iso_days_ago(days: float, now: datetime | None = None) -> str:
    moment = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


class HiddenAndFreshnessTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.init_db(self.conn)
        self.jobs = []
        for source in SOURCES[:2]:
            result = crawler.crawl_source(
                source, fetch_json_fn=fake_json, fetch_text_fn=fake_text, now=NOW
            )
            self.jobs.extend(result["jobs"])

    def tearDown(self):
        self.conn.close()

    def test_hide_excludes_from_default_query(self):
        db.upsert_jobs(self.conn, self.jobs)
        uid = self.jobs[0]["uid"]
        self.assertTrue(db.hide_job(self.conn, uid))
        self.assertFalse(db.hide_job(self.conn, uid))  # 重复屏蔽不报错
        self.assertEqual(db.count_hidden(self.conn), 1)

        visible = {job["uid"] for job in db.query_jobs(self.conn, {})}
        self.assertNotIn(uid, visible)
        self.assertIn(uid, {job["uid"] for job in db.query_jobs(self.conn, {"hidden": "all"})})
        only = db.query_jobs(self.conn, {"hidden": "only"})
        self.assertEqual([job["uid"] for job in only], [uid])

        hidden = db.list_hidden(self.conn)
        self.assertEqual([job["uid"] for job in hidden], [uid])
        self.assertTrue(hidden[0]["hidden_at"].endswith("Z"))

        self.assertTrue(db.unhide_job(self.conn, uid))
        self.assertFalse(db.unhide_job(self.conn, uid))
        self.assertIn(uid, {job["uid"] for job in db.query_jobs(self.conn, {})})
        self.assertEqual(db.count_hidden(self.conn), 0)

    def test_hide_unknown_job_raises(self):
        with self.assertRaises(ValueError):
            db.hide_job(self.conn, "greenhouse:acme:999")

    def test_first_seen_is_preserved_across_resync(self):
        db.upsert_jobs(self.conn, self.jobs)
        before = {job["uid"]: job["first_seen_at"] for job in db.query_jobs(self.conn, {"hidden": "all"})}
        self.assertTrue(all(before.values()))

        refreshed = [dict(job, synced_at="2030-01-01T00:00:00Z") for job in self.jobs]
        db.upsert_jobs(self.conn, refreshed)
        after = db.query_jobs(self.conn, {"hidden": "all"})
        self.assertEqual({job["uid"]: job["first_seen_at"] for job in after}, before)
        self.assertTrue(all(job["synced_at"] == "2030-01-01T00:00:00Z" for job in after))

    def test_annotate_freshness_uses_real_timestamps(self):
        jobs = [
            {"posted_at": _iso_days_ago(1, NOW), "first_seen_at": _iso_days_ago(30, NOW)},
            {"posted_at": _iso_days_ago(20, NOW), "first_seen_at": None},
            {"posted_at": None, "first_seen_at": _iso_days_ago(10, NOW)},
            {"posted_at": None, "first_seen_at": None},
        ]
        db.annotate_freshness(jobs, now=NOW)
        self.assertEqual(
            [(job["fresh_days"], job["fresh_basis"], job["is_new"]) for job in jobs],
            [(1, "posted", True), (20, "posted", False), (10, "first_seen", False), (None, "", False)],
        )

    def test_fresh_days_filter_covers_posted_and_first_seen(self):
        now = datetime.now(timezone.utc)
        records = []
        for index, (posted, seen) in enumerate([
            (_iso_days_ago(1, now), None),
            (_iso_days_ago(20, now), None),
            (None, _iso_days_ago(2, now)),
            (None, None),
        ]):
            record = dict(self.jobs[0])
            record.update(
                uid="fresh:%d" % index, posted_at=posted, first_seen_at=seen,
                synced_at=_iso_days_ago(0, now),
            )
            records.append(record)
        db.upsert_jobs(self.conn, records)
        # 旧库迁移来的历史行没有首次入库时间，保持 NULL，不补造时间戳
        self.conn.execute("UPDATE jobs SET first_seen_at = NULL WHERE uid = 'fresh:3'")
        self.conn.commit()

        week = {job["uid"] for job in db.query_jobs(self.conn, {"fresh_days": 7})}
        self.assertEqual(week, {"fresh:0", "fresh:2"})
        month = {job["uid"] for job in db.query_jobs(self.conn, {"fresh_days": 30})}
        self.assertEqual(month, {"fresh:0", "fresh:1", "fresh:2"})
        everything = db.query_jobs(self.conn, {"hidden": "all"})
        self.assertEqual(len(everything), 4)
        unknown = [job for job in everything if job["uid"] == "fresh:3"][0]
        self.assertIsNone(unknown["fresh_days"])
        self.assertFalse(unknown["is_new"])


# ---------------------------------------------------------------- 打磨后的 API

class RadarPolishApiTests(unittest.TestCase):
    """独立临时服务：单源刷新、隐藏/恢复、新鲜度筛选、同步状态与自动定时同步。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tmpdir = Path(self.tmp.name)
        self.sources_file = tmpdir / "sources.json"
        self.sources_file.write_text(
            json.dumps({"defaults": {"timeout_seconds": 5, "max_workers": 4}, "sources": SOURCES}),
            encoding="utf-8",
        )
        self.wall_file = tmpdir / "direct_wall.json"
        self.wall_file.write_text(json.dumps({"groups": []}), encoding="utf-8")
        self.app = server.App(tmpdir / "radar.db", self.sources_file, self.wall_file)
        self.server = server.build_server("127.0.0.1", 0, self.app)
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self._log_patch = mock.patch.object(server.Handler, "log_message", lambda *a, **k: None)
        self._log_patch.start()

    def tearDown(self):
        self.app.stop_auto_refresh()
        self._log_patch.stop()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        with self.app.lock:
            self.app.conn.close()
        self.tmp.cleanup()

    # ---------------------------------------------------------- 请求辅助
    def request(self, path, method="GET", payload=None):
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self.base + path, data=data, method=method,
            headers={"Content-Type": "application/json"} if data else {},
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, resp.read().decode("utf-8"), dict(resp.headers)
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, exc.read().decode("utf-8"), dict(exc.headers)

    def get_json(self, path):
        status, body, _ = self.request(path)
        self.assertEqual(status, 200, body)
        return json.loads(body)

    def sync(self, payload=None, crawl_all=None):
        with mock.patch.object(server.crawler, "crawl_all", crawl_all or _ok_crawl_all):
            status, body, _ = self.request("/api/sync", method="POST", payload=payload or {})
        self.assertEqual(status, 200, body)
        return json.loads(body)["summary"]

    def seed(self, jobs):
        with self.app.lock:
            db.upsert_jobs(self.app.conn, jobs)

    # ---------------------------------------------------------- 单源刷新
    def test_single_source_refresh_only_touches_that_source(self):
        summary = self.sync({"source_id": "gh:acme"})
        self.assertEqual(summary["sources"], 1)
        self.assertEqual(summary["ok_sources"], 1)
        self.assertEqual(summary["status"], "all_ok")
        self.assertEqual([entry["source_id"] for entry in summary["details"]], ["gh:acme"])

        jobs = self.get_json("/api/jobs")
        self.assertEqual(jobs["count"], 2)
        self.assertTrue(all(job["source_id"] == "gh:acme" for job in jobs["jobs"]))

    def test_unknown_source_refresh_returns_404(self):
        status, body, _ = self.request("/api/sync", method="POST", payload={"source_id": "gh:nope"})
        self.assertEqual(status, 404)
        self.assertIn("未找到数据源", json.loads(body)["error"])

    def test_partial_sync_reports_ok_sources_and_inserted(self):
        summary = self.sync(crawl_all=_partial_crawl_all)
        self.assertEqual(summary["status"], "partial")
        self.assertEqual(summary["ok_sources"], 2)
        self.assertEqual(summary["failed_sources"], 1)
        self.assertEqual(summary["failed_source_ids"], ["gh:acme"])
        self.assertEqual(summary["inserted"], 3)  # lever 1 + github 2

    def test_offline_sync_reports_cached_jobs(self):
        self.sync()  # 先成功抓一次，建立本地缓存
        summary = self.sync(crawl_all=_offline_crawl_all)
        self.assertEqual(summary["status"], "offline")
        self.assertEqual(summary["ok_sources"], 0)
        self.assertEqual(summary["inserted"], 0)
        self.assertEqual(summary["cached_jobs"], 5)
        self.assertTrue(summary["last_success_at"])

    # ---------------------------------------------------------- 同步状态
    def test_status_reports_sync_times_and_source_health(self):
        self.sync()
        sync = self.get_json("/api/status")["sync"]
        self.assertTrue(sync["last_sync_at"].endswith("Z"))
        self.assertTrue(sync["last_success_at"].endswith("Z"))
        self.assertIsNone(sync["next_sync_at"])
        self.assertFalse(sync["auto_refresh_enabled"])
        self.assertEqual(sync["auto_refresh_hours"], 0.0)
        self.assertEqual(sync["cached_jobs"], 5)
        health = {item["source_id"]: item["status"] for item in sync["sources"]}
        self.assertEqual(health, {"gh:acme": "ok", "lv:zoox": "ok", "ghub:list": "ok"})

        meta_sync = self.get_json("/api/meta")["sync"]
        self.assertEqual(meta_sync["sources"], sync["sources"])

    def test_failed_source_health_after_partial_sync(self):
        self.sync(crawl_all=_partial_crawl_all)
        sync = self.get_json("/api/status")["sync"]
        by_id = {item["source_id"]: item for item in sync["sources"]}
        self.assertEqual(by_id["gh:acme"]["status"], "failed")
        self.assertIn("503", by_id["gh:acme"]["last"]["error"])
        self.assertEqual(by_id["lv:zoox"]["status"], "ok")

    # ---------------------------------------------------------- 隐藏 / 恢复
    def test_hide_and_restore_via_api(self):
        self.sync()
        uid = self.get_json("/api/jobs")["jobs"][0]["uid"]

        status, body, _ = self.request("/api/jobs/hide", method="POST", payload={"job_uid": uid})
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["hidden_count"], 1)

        self.assertNotIn(uid, {job["uid"] for job in self.get_json("/api/jobs")["jobs"]})
        hidden = self.get_json("/api/jobs/hidden")
        self.assertEqual([job["uid"] for job in hidden["jobs"]], [uid])
        self.assertEqual(self.get_json("/api/meta")["hidden_count"], 1)
        self.assertIn(uid, {job["uid"] for job in self.get_json("/api/jobs?hidden=all")["jobs"]})
        self.assertEqual(self.get_json("/api/jobs?hidden=only")["count"], 1)

        status, body, _ = self.request(
            "/api/jobs/hide/" + urllib.parse.quote(uid), method="DELETE"
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["hidden_count"], 0)
        self.assertIn(uid, {job["uid"] for job in self.get_json("/api/jobs")["jobs"]})
        self.assertEqual(self.get_json("/api/jobs/hidden")["count"], 0)

        status, _body, _ = self.request(
            "/api/jobs/hide/" + urllib.parse.quote(uid), method="DELETE"
        )
        self.assertEqual(status, 404)

    def test_hide_validation(self):
        status, body, _ = self.request("/api/jobs/hide", method="POST", payload={"job_uid": "nope"})
        self.assertEqual(status, 404)
        self.assertIn("岗位不存在", json.loads(body)["error"])

        status, _body, _ = self.request("/api/jobs/hide", method="POST", payload={})
        self.assertEqual(status, 400)

        status, body, _ = self.request("/api/jobs?hidden=weird")
        self.assertEqual(status, 400)
        self.assertIn("hidden", json.loads(body)["error"])

    # ---------------------------------------------------------- 新鲜度
    def test_fresh_days_filter_and_badge_fields(self):
        now = datetime.now(timezone.utc)
        template = {
            "source_id": "gh:acme", "source_type": "greenhouse", "source_label": "Acme AI",
            "company": "Acme AI", "location": "Remote", "url": "https://example.com/apply",
            "job_type": "intern_summer", "direction": "ai_ml", "region": "US",
            "tags": "[]", "deadline": None, "age_raw": "", "is_manual": 0,
        }
        records = []
        for uid, posted, seen in (
            ("fresh:new", _iso_days_ago(1, now), None),
            ("fresh:old", _iso_days_ago(20, now), None),
            ("fresh:seen", None, _iso_days_ago(2, now)),
            ("fresh:unknown", None, None),
        ):
            record = dict(template, uid=uid, title="ML Intern " + uid, posted_at=posted,
                          first_seen_at=seen, synced_at=_iso_days_ago(0, now))
            records.append(record)
        self.seed(records)
        with self.app.lock:  # 旧库迁移来的历史行没有首次入库时间，保持 NULL
            self.app.conn.execute("UPDATE jobs SET first_seen_at = NULL WHERE uid = 'fresh:unknown'")
            self.app.conn.commit()

        week = self.get_json("/api/jobs?fresh_days=7")
        self.assertEqual({job["uid"] for job in week["jobs"]}, {"fresh:new", "fresh:seen"})
        by_uid = {job["uid"]: job for job in week["jobs"]}
        self.assertEqual(by_uid["fresh:new"]["fresh_basis"], "posted")
        self.assertTrue(by_uid["fresh:new"]["is_new"])
        self.assertEqual(by_uid["fresh:seen"]["fresh_basis"], "first_seen")
        self.assertTrue(by_uid["fresh:seen"]["is_new"])

        month = self.get_json("/api/jobs?fresh_days=30")
        self.assertEqual({job["uid"] for job in month["jobs"]}, {"fresh:new", "fresh:old", "fresh:seen"})

        everything = self.get_json("/api/jobs")["jobs"]
        unknown = [job for job in everything if job["uid"] == "fresh:unknown"][0]
        self.assertIsNone(unknown["fresh_days"])
        self.assertEqual(unknown["fresh_basis"], "")
        self.assertFalse(unknown["is_new"])

    # ---------------------------------------------------------- 自动定时同步
    def test_auto_refresh_is_off_by_default_and_stops_cleanly(self):
        self.assertEqual(self.app.auto_refresh_hours, 0.0)
        self.assertFalse(self.app.start_auto_refresh())
        self.assertIsNone(self.app._auto_thread)

        calls = []

        def fake_run_sync(source_id=None):
            calls.append(source_id)
            return {}

        with mock.patch.object(self.app, "run_sync", fake_run_sync):
            self.assertTrue(self.app.start_auto_refresh(interval_seconds=0.05))
            self.assertTrue(self.app.sync_info()["auto_refresh_enabled"])
            self.assertTrue(self.app.sync_info()["next_sync_at"].endswith("Z"))
            deadline = time.time() + 5
            while not calls and time.time() < deadline:
                time.sleep(0.02)
            self.assertTrue(calls, "自动定时同步线程未触发")
            self.app.stop_auto_refresh()

        self.assertIsNone(self.app._auto_thread)
        self.assertFalse(self.app.sync_info()["auto_refresh_enabled"])
        self.assertIsNone(self.app.sync_info()["next_sync_at"])
        self.assertFalse(
            any(thread.name == "auto-refresh" for thread in threading.enumerate()),
            "自动同步线程未退出",
        )


def _ok_crawl_all(sources, **kwargs):
    results = []
    for source in sources:
        result = crawler.crawl_source(
            source, fetch_json_fn=fake_json, fetch_text_fn=fake_text, now=NOW
        )
        on_result = kwargs.get("on_result")
        if on_result is not None:
            on_result(result)
        results.append(result)
    return results


def _failing_result(source):
    return {
        "source_id": source["id"], "source_name": source.get("name", ""),
        "source_type": source.get("type", ""), "ok": False, "fetched": 0, "kept": 0,
        "skipped": 0, "jobs": [], "error": "HTTP 503 Service Unavailable", "duration_ms": 1,
    }


def _partial_crawl_all(sources, **kwargs):
    results = []
    for source in sources:
        result = (
            _failing_result(source) if source["id"] == "gh:acme"
            else crawler.crawl_source(
                source, fetch_json_fn=fake_json, fetch_text_fn=fake_text, now=NOW
            )
        )
        on_result = kwargs.get("on_result")
        if on_result is not None:
            on_result(result)
        results.append(result)
    return results


def _offline_crawl_all(sources, **kwargs):
    results = []
    for source in sources:
        result = _failing_result(source)
        on_result = kwargs.get("on_result")
        if on_result is not None:
            on_result(result)
        results.append(result)
    return results


# ---------------------------------------------------------------- 静态快照导出

class SnapshotExportTests(unittest.TestCase):
    """scripts/export_snapshot.py：mock 数据源，校验导出内容与隐私边界。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.sources_file = self.dir / "sources.json"
        self.sources_file.write_text(
            json.dumps({"defaults": {"timeout_seconds": 5, "max_workers": 4}, "sources": SOURCES}),
            encoding="utf-8",
        )
        self.wall_file = self.dir / "direct_wall.json"
        self.wall_file.write_text(json.dumps({
            "groups": [{
                "title": "大厂",
                "items": [{"name": "字节跳动", "tags": ["互联网"],
                           "links": [{"label": "校招官网", "url": "https://jobs.bytedance.com/"}]}],
            }],
        }, ensure_ascii=False), encoding="utf-8")
        self.out = self.dir / "static" / "data" / "snapshot.json"

    def tearDown(self):
        self.tmp.cleanup()

    def run_export(self, crawl_all=None):
        with mock.patch.object(server.crawler, "crawl_all", crawl_all or _ok_crawl_all), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            return export_snapshot.main([
                "--out", str(self.out),
                "--sources", str(self.sources_file),
                "--wall", str(self.wall_file),
            ])

    def load(self) -> dict:
        return json.loads(self.out.read_text(encoding="utf-8"))

    def test_snapshot_has_required_sections(self):
        self.assertEqual(self.run_export(), 0)
        snapshot = self.load()
        for key in ("jobs", "direct_wall", "sources", "skills", "generated_at"):
            self.assertIn(key, snapshot)
        self.assertTrue(snapshot["generated_at"].endswith("Z"))
        self.assertEqual(snapshot["total_jobs"], len(snapshot["jobs"]))
        self.assertEqual(snapshot["total_jobs"], 5)  # 与 mock 源一致，不多不少

        titles = {job["title"] for job in snapshot["jobs"]}
        self.assertIn("Software Engineer Intern, Summer 2027", titles)
        self.assertIn("Machine Learning Engineer, New Grad", titles)
        for job in snapshot["jobs"]:
            self.assertTrue(job["url"].startswith("https://"))
            self.assertIn("fresh_days", job)
            self.assertIn("fresh_basis", job)

    def test_snapshot_wall_sources_and_skills_are_real(self):
        self.assertEqual(self.run_export(), 0)
        snapshot = self.load()
        self.assertEqual(snapshot["direct_wall"]["groups"][0]["items"][0]["name"], "字节跳动")
        self.assertEqual(
            [source["id"] for source in snapshot["sources"]],
            [source["id"] for source in SOURCES],
        )
        self.assertTrue(all(source["last"]["ok"] for source in snapshot["sources"]))
        self.assertEqual(snapshot["skills"]["total_jobs"], snapshot["total_jobs"])
        # 客户端按 job.skills 过滤，计数必须与雷达一致，否则点击技能会筛出对不上的数量
        for skill in snapshot["skills"]["skills"]:
            hits = [job for job in snapshot["jobs"] if skill["key"] in job["skills"]]
            self.assertEqual(len(hits), skill["count"], skill["key"])

    def test_snapshot_carries_over_first_seen(self):
        self.assertEqual(self.run_export(), 0)
        first = {job["uid"]: job["first_seen_at"] for job in self.load()["jobs"]}
        self.assertTrue(all(first.values()))
        self.assertEqual(self.run_export(), 0)
        second = {job["uid"]: job["first_seen_at"] for job in self.load()["jobs"]}
        self.assertEqual(second, first)

    def test_snapshot_excludes_private_records(self):
        self.assertEqual(self.run_export(), 0)
        snapshot = self.load()
        self.assertNotIn("pipeline", snapshot)
        self.assertNotIn("hidden_jobs", snapshot)
        self.assertEqual(snapshot["meta"].get("hidden_count", 0), 0)
        self.assertEqual(snapshot["meta"].get("pipeline_count", 0), 0)
        for job in snapshot["jobs"]:
            for field in ("notes", "referral_code", "applied_date", "next_interview", "status"):
                self.assertNotIn(field, job)

    def test_empty_crawl_keeps_existing_snapshot(self):
        self.assertEqual(self.run_export(), 0)
        before = self.out.read_text(encoding="utf-8")
        self.assertEqual(self.run_export(crawl_all=_offline_crawl_all), 1)
        self.assertEqual(self.out.read_text(encoding="utf-8"), before)

    def test_default_output_matches_workflow_path(self):
        self.assertEqual(export_snapshot.DEFAULT_OUT, ROOT / "static" / "data" / "snapshot.json")


# ---------------------------------------------------------------- 图标 / 深色模式 / 工作流 / 降级

class FaviconTests(unittest.TestCase):
    def setUp(self):
        self.html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")

    def favicon_svg(self) -> str:
        match = re.search(r'<link\b[^>]*rel="icon"[^>]*>', self.html)
        self.assertIsNotNone(match, "index.html 缺少内联 favicon")
        tag = match.group(0)
        self.assertIn('type="image/svg+xml"', tag)
        href = re.search(r'href="([^"]+)"', tag).group(1)
        self.assertTrue(href.startswith("data:image/svg+xml,"), "favicon 必须是内联 data URI")
        return urllib.parse.unquote(href.split(",", 1)[1])

    def test_favicon_is_inline_svg(self):
        svg = self.favicon_svg()
        self.assertIn("<svg", svg)
        self.assertIn("xmlns='http://www.w3.org/2000/svg'", svg)
        self.assertIn("viewBox=", svg)

    def test_favicon_is_deep_teal_rounded_base(self):
        svg = self.favicon_svg()
        rect = re.search(r"<rect\b[^>]*>", svg)
        self.assertIsNotNone(rect, "缺少圆角底")
        self.assertIn("#0F6E56", rect.group(0))
        self.assertIn("rx=", rect.group(0))
        self.assertNotIn("#000000", rect.group(0), "底板不再描黑边")

    def test_favicon_has_polyline_arrow_and_single_emerald_dot(self):
        svg = self.favicon_svg()
        paths = re.findall(r"<path\b[^>]*>", svg)
        arrow = [p for p in paths if "#FFFFFF" in p]
        self.assertEqual(len(arrow), 1, "一支纯白折线上升箭头")
        self.assertIn("fill='none'", arrow[0])
        self.assertIn("stroke-width=", arrow[0])
        self.assertEqual(svg.count("#34D399"), 1, "仅 1 枚浅翠点缀")
        self.assertNotIn("#FFE600", svg, "旧波普柠檬黄已移除")


class DarkModeContractTests(unittest.TestCase):
    def setUp(self):
        self.css = (ROOT / "static" / "styles.css").read_text(encoding="utf-8")
        self.script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")

    def dark_block(self) -> str:
        match = re.search(r'html\[data-theme="dark"\]\s*\{(.*?)\}', self.css, re.S)
        self.assertIsNotNone(match, "缺少深色主题变量块")
        return match.group(1)

    def test_color_scheme_is_declared_for_both_themes(self):
        self.assertIn("color-scheme: light", self.css)
        self.assertIn("color-scheme: dark", self.dark_block())

    def test_dark_theme_overrides_control_and_chrome_colors(self):
        block = self.dark_block()
        for token in (
            "--control-bg", "--control-ink", "--control-placeholder",
            "--disabled-bg", "--disabled-ink", "--disabled-line",
            "--scrollbar-track", "--scrollbar-thumb", "--backdrop",
        ):
            self.assertIn(token, block, token)

    def test_controls_declare_explicit_dark_colors(self):
        self.assertRegex(self.css, r"select option[^{]*\{[^}]*background-color")
        self.assertRegex(self.css, r"select option[^{]*\{[^}]*color")
        self.assertRegex(self.css, r"::placeholder[^{]*\{[^}]*color")
        self.assertRegex(self.css, r"input:disabled[^{]*\{[^}]*background-color")
        self.assertIn("scrollbar-color", self.css)

    def test_disabled_buttons_do_not_rely_on_opacity(self):
        match = re.search(r"\.btn:disabled[^{]*\{([^}]*)\}", self.css)
        self.assertIsNotNone(match)
        body = match.group(1)
        self.assertIn("background-color", body)
        self.assertIn("color", body)
        self.assertIn("opacity: 1", body)

    def test_funnel_band_text_keeps_contrast_in_dark_mode(self):
        for index in range(5):
            self.assertIn(".funnel-count-%d" % index, self.css)
        self.assertIn("funnel-count-", self.script)


class WorkflowContractTests(unittest.TestCase):
    """无第三方 YAML 依赖：按文本结构校验 GitHub Actions 工作流。"""

    def setUp(self):
        self.path = ROOT / ".github" / "workflows" / "update-intern-radar.yml"
        self.text = self.path.read_text(encoding="utf-8")

    def test_workflow_file_exists_and_is_indented_yaml(self):
        self.assertTrue(self.path.is_file())
        self.assertNotIn("\t", self.text, "YAML 缩进不能用 Tab")
        meaningful = [
            line for line in self.text.splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        self.assertTrue(meaningful[0].startswith("name:"))

    def test_workflow_runs_every_12_hours(self):
        self.assertIn("schedule:", self.text)
        self.assertIn('cron: "0 */12 * * *"', self.text)
        self.assertIn("workflow_dispatch:", self.text)

    def test_workflow_exports_and_commits_snapshot(self):
        self.assertIn("actions/checkout@v4", self.text)
        self.assertIn("actions/setup-python@v5", self.text)
        self.assertIn("python scripts/export_snapshot.py", self.text)
        self.assertIn("static/data/snapshot.json", self.text)
        self.assertIn("git add static/data/snapshot.json", self.text)
        self.assertIn("git commit", self.text)
        self.assertIn("git push", self.text)

    def test_workflow_can_write_back_to_repository(self):
        self.assertIn("permissions:", self.text)
        self.assertIn("contents: write", self.text)


class SnapshotFrontendTests(unittest.TestCase):
    def setUp(self):
        self.script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
        self.html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")

    def test_api_is_tried_before_snapshot(self):
        for needle in ('fetch("/api/status"', "detectMode", "loadSnapshot",
                       'SNAPSHOT_PATH = "./data/snapshot.json"', 'state.mode === "snapshot"'):
            self.assertIn(needle, self.script)

    def test_snapshot_mode_covers_every_endpoint_used_by_ui(self):
        for route in ("/api/meta", "/api/jobs", "/api/jobs/hidden", "/api/analytics/skills",
                      "/api/sources", "/api/sync/logs", "/api/wall", "/api/pipeline",
                      "/api/jobs/hide"):
            self.assertIn('"%s"' % route, self.script)

    def test_pipeline_and_hidden_degrade_to_localstorage(self):
        for needle in ("radar-snapshot-hidden", "radar-snapshot-pipeline",
                       "window.localStorage", "saveLocalPipeline"):
            self.assertIn(needle, self.script)

    def test_snapshot_mode_announces_itself_in_topbar(self):
        self.assertIn('id="snapshot-note"', self.html)
        self.assertIn("静态快照模式 · 更新于 ", self.script)
        self.assertIn(" UTC", self.script)

    def test_snapshot_freshness_is_recomputed_client_side(self):
        self.assertIn("annotateFreshness", self.script)
        self.assertIn("NEW_WINDOW_DAYS", self.script)

    def test_assets_are_relative_for_subpath_hosting(self):
        self.assertIn('href="styles.css"', self.html)
        self.assertIn('src="app.js"', self.html)
        self.assertNotIn('"/static/', self.html)


class HelpFeedbackContractTests(unittest.TestCase):
    """顶栏「? 说明 & 反馈」弹窗与反馈入口（实时模式与静态快照模式共用同一份静态 DOM）。"""

    def setUp(self):
        self.html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
        self.script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
        self.css = (ROOT / "static" / "styles.css").read_text(encoding="utf-8")

    def render_body(self) -> str:
        start = self.script.index("function renderHelpDialog")
        end = self.script.index("function initHelpDialog")
        return self.script[start:end]

    def test_topbar_button_exists(self):
        self.assertIn('id="btn-help"', self.html)
        self.assertIn("? 说明 &amp; 反馈", self.html)

    def test_dialog_skeleton_is_static_markup(self):
        for needle in ('id="help-dialog"', 'id="help-content"', 'id="help-close"',
                       'id="help-title"', 'aria-labelledby="help-title"'):
            self.assertIn(needle, self.html)

    def test_content_is_rendered_by_dom_without_api_dependency(self):
        body = self.render_body()
        self.assertIn('$("help-content")', body)
        self.assertIn("clear(box)", body)
        self.assertIn("el(", body)
        self.assertNotIn("/api/", body)
        self.assertNotIn("state.mode", body)  # 快照模式同样可用

    def test_onboarding_covers_the_full_flow(self):
        body = self.render_body()
        for needle in ("30 秒上手", "新鲜度", "技能缺口", "投递漏斗", "屏蔽",
                       "本地持久化", "每 12 小时"):
            self.assertIn(needle, body)

    def test_open_source_positioning(self):
        body = self.render_body()
        for needle in ("开源与定位", "Zhuoyi Xie", "多 Agent 协作", "零编造"):
            self.assertIn(needle, body)

    def test_feedback_channels(self):
        body = self.render_body()
        self.assertIn("反馈与探讨", body)
        self.assertIn("https://github.com/2687386380-afk/intern-radar/issues", body)
        self.assertIn('"mailto:2687386380@qq.com"', body)
        self.assertIn("2687386380@qq.com", body)
        self.assertIn("https://zhuoyixie.com", body)

    def test_email_copy_button(self):
        self.assertIn("复制邮箱", self.script)
        self.assertIn("writeText", self.script)
        self.assertIn("help-copy-buffer", self.css)

    def test_open_close_and_backdrop_wiring(self):
        self.assertIn('$("btn-help")', self.script)
        self.assertIn("showModal", self.script)
        self.assertIn('$("help-close")', self.script)
        self.assertIn("event.target === dialog", self.script)

    def test_escape_closes_help_dialog_before_clearing_search(self):
        start = self.script.index("function initShortcuts")
        end = self.script.index("function initChips")
        body = self.script[start:end]
        self.assertIn('$("help-dialog")', body)
        self.assertLess(
            body.index('$("help-dialog")'), body.index('$("f-q").value = ""'),
            "Esc 必须先关说明弹窗，不能顺带清空搜索框",
        )

    def test_help_dialog_styles_keep_theme_tokens(self):
        for needle in (".dialog-help", ".help-body", ".help-steps", ".help-links",
                       ".help-link-row", ".help-link-label"):
            self.assertIn(needle, self.css)


class ReadmeFeedbackTests(unittest.TestCase):
    def setUp(self):
        self.readme = (ROOT / "README.md").read_text(encoding="utf-8")

    def test_access_and_feedback_section_is_at_the_top(self):
        self.assertIn("在线访问", self.readme)
        self.assertIn("本地运行", self.readme)
        self.assertLess(self.readme.index("在线访问"), self.readme.index("## 启动"))

    def test_feedback_channels_are_listed(self):
        self.assertIn("https://github.com/2687386380-afk/intern-radar/issues", self.readme)
        self.assertIn("2687386380@qq.com", self.readme)


# ---------------------------------------------------------------- CSV 导出（防公式注入）

def _fixture_jobs() -> list[dict]:
    jobs: list[dict] = []
    for source in SOURCES[:2]:
        result = crawler.crawl_source(
            source, fetch_json_fn=fake_json, fetch_text_fn=fake_text, now=NOW
        )
        jobs.extend(result["jobs"])
    return jobs


class PipelineCsvExportTests(unittest.TestCase):
    """CSV 契约：表头、CRLF、RFC 4180 转义与防公式注入（= + - @ Tab CR）。"""

    def setUp(self):
        self.conn = db.connect(":memory:")
        db.init_db(self.conn)
        self.jobs = _fixture_jobs()
        db.upsert_jobs(self.conn, self.jobs)
        self.uid = self.jobs[0]["uid"]

    def tearDown(self):
        self.conn.close()

    def rows(self) -> list[list[str]]:
        return list(csv.reader(io.StringIO(db.export_csv(self.conn), newline="")))

    def test_csv_header_and_line_endings(self):
        text = db.export_csv(self.conn)
        self.assertTrue(text.endswith("\r\n"))
        self.assertIn("\r\n", text)
        self.assertNotIn("\n\n", text)
        self.assertEqual(
            self.rows()[0],
            ["公司", "岗位", "地点", "状态", "投递日期", "内推码", "下次面试",
             "备注", "申请链接", "更新时间"],
        )

    def test_csv_cell_neutralises_every_formula_trigger(self):
        for raw in ("=SUM(A1:A2)", "+1+1", "-2+3", "@SUM(1)", "\t=1", " =1", "\r=1"):
            cell = db.csv_cell(raw)
            self.assertTrue(cell.startswith("'"), raw)
            self.assertIn(raw.replace("\r", "\n"), cell)

    def test_csv_cell_keeps_ordinary_text_untouched(self):
        for raw in ("已内推 REF-1", "2026-12-11", "Beijing, China", "", None, 0):
            self.assertEqual(db.csv_cell(raw), "" if raw is None else str(raw))

    def test_formula_injection_is_neutralised_end_to_end(self):
        db.save_pipeline(
            self.conn, self.uid, "todo",
            notes="=HYPERLINK(\"http://evil\",\"点我\")",
            referral_code="@SUM(1+1)",
            applied_date="+1",
            next_interview="-2",
        )
        row = self.rows()[1]
        self.assertEqual(row[4], "'+1")
        self.assertEqual(row[5], "'@SUM(1+1)")
        self.assertEqual(row[6], "'-2")
        self.assertTrue(row[7].startswith("'=HYPERLINK("))
        # 整个文件里不应再出现裸露的公式触发单元格
        for parsed in self.rows()[1:]:
            for cell in parsed:
                if cell:
                    self.assertNotIn(cell[0], "=+-@")

    def test_csv_roundtrips_commas_quotes_and_newlines(self):
        notes = '多轮面试, "注意准备"\n第二轮\n第三轮'
        db.save_pipeline(self.conn, self.uid, "applied", notes=notes, applied_date="2026-12-11")
        row = self.rows()[1]
        self.assertEqual(row[7], notes)
        self.assertEqual(row[4], "2026-12-11")

    def test_csv_empty_pipeline_is_header_only(self):
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "公司")

    def test_csv_sorted_by_status_then_company(self):
        by_company = {job["company"]: job for job in self.jobs}
        zoox = by_company["Zoox"]
        db.save_pipeline(self.conn, self.uid, "applied", applied_date="2026-12-11")
        db.save_pipeline(self.conn, zoox["uid"], "todo")
        rows = self.rows()[1:]
        self.assertEqual([row[3] for row in rows], ["待投递", "已投递"])
        self.assertEqual([row[0] for row in rows], ["Zoox", "Acme AI"])

    def test_csv_handles_unicode_and_missing_location(self):
        by_company = {job["company"]: job for job in self.jobs}
        db.save_pipeline(self.conn, by_company["Zoox"]["uid"], "todo", notes="🔥 面试加油 · 日本語")
        row = self.rows()[1]
        self.assertEqual(row[7], "🔥 面试加油 · 日本語")


# ---------------------------------------------------------------- JSON 备份 / 恢复

class PipelineBackupTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.init_db(self.conn)
        self.jobs = _fixture_jobs()
        db.upsert_jobs(self.conn, self.jobs)
        self.uid = self.jobs[0]["uid"]

    def tearDown(self):
        self.conn.close()

    def test_backup_roundtrip_restores_every_field(self):
        db.save_pipeline(
            self.conn, self.uid, "applied", applied_date="2026-12-11",
            referral_code="REF-1", notes="已内推", next_interview="2026-12-20T15:00",
        )
        backup = db.export_backup(self.conn)
        self.assertEqual(backup["version"], db.BACKUP_VERSION)
        self.assertTrue(backup["exported_at"].endswith("Z"))
        self.assertEqual(len(backup["items"]), 1)
        self.assertEqual(backup["items"][0]["job"]["company"], "Acme AI")

        db.delete_pipeline(self.conn, self.uid)
        self.assertEqual(db.list_pipeline(self.conn), [])

        result = db.import_backup(self.conn, backup)
        self.assertEqual(result, {"restored": 1, "skipped": []})
        entry = db.list_pipeline(self.conn)[0]
        self.assertEqual(entry["status"], "applied")
        self.assertEqual(entry["applied_date"], "2026-12-11")
        self.assertEqual(entry["referral_code"], "REF-1")
        self.assertEqual(entry["notes"], "已内推")
        self.assertEqual(entry["next_interview"], "2026-12-20T15:00")

    def test_backup_restore_overwrites_existing_entry(self):
        db.save_pipeline(self.conn, self.uid, "todo", notes="旧备注")
        backup = {"version": 1, "items": [{
            "job_uid": self.uid, "status": "offer", "notes": "新备注",
        }]}
        self.assertEqual(db.import_backup(self.conn, backup)["restored"], 1)
        entry = db.list_pipeline(self.conn)[0]
        self.assertEqual((entry["status"], entry["notes"]), ("offer", "新备注"))

    def test_restore_skips_unknown_jobs_and_reports_them(self):
        backup = {"version": 1, "items": [
            {"job_uid": self.uid, "status": "todo"},
            {"job_uid": "greenhouse:acme:999", "status": "todo"},
        ]}
        result = db.import_backup(self.conn, backup)
        self.assertEqual(result["restored"], 1)
        self.assertEqual(result["skipped"], ["greenhouse:acme:999"])
        self.assertEqual(len(db.list_pipeline(self.conn)), 1)

    def test_restore_rejects_every_malformed_payload(self):
        cases = {
            "非对象": [],
            "版本缺失": {"items": []},
            "版本不符": {"version": 99, "items": []},
            "items 非数组": {"version": 1, "items": {}},
            "条目非对象": {"version": 1, "items": ["x"]},
            "job_uid 缺失": {"version": 1, "items": [{"status": "todo"}]},
            "job_uid 过长": {"version": 1, "items": [
                {"job_uid": "u" * (db.MAX_BACKUP_UID + 1), "status": "todo"}]},
            "状态非法": {"version": 1, "items": [{"job_uid": self.uid, "status": "offered"}]},
            "状态非字符串": {"version": 1, "items": [{"job_uid": self.uid, "status": 1}]},
            "字段非字符串": {"version": 1, "items": [
                {"job_uid": self.uid, "status": "todo", "notes": 123}]},
            "字段超长": {"version": 1, "items": [
                {"job_uid": self.uid, "status": "todo", "notes": "n" * 2001}]},
            "job_uid 重复": {"version": 1, "items": [
                {"job_uid": self.uid, "status": "todo"},
                {"job_uid": self.uid, "status": "applied"}]},
        }
        for name, payload in cases.items():
            with self.assertRaises(ValueError, msg=name):
                db.import_backup(self.conn, payload)
        self.assertEqual(db.list_pipeline(self.conn), [], name)

    def test_restore_strips_control_characters(self):
        backup = {"version": 1, "items": [
            {"job_uid": self.uid, "status": "todo", "notes": "干净\x00\x07备注"},
        ]}
        db.import_backup(self.conn, backup)
        self.assertEqual(db.list_pipeline(self.conn)[0]["notes"], "干净备注")

    def test_restore_accepts_empty_items(self):
        self.assertEqual(
            db.import_backup(self.conn, {"version": 1, "items": []}),
            {"restored": 0, "skipped": []},
        )


# ---------------------------------------------------------------- 导出 / 恢复 HTTP 接口

class PipelineTransferApiTests(unittest.TestCase):
    """CSV 下载、JSON 备份下载与恢复接口（含大请求体上限）。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tmpdir = Path(self.tmp.name)
        self.sources_file = tmpdir / "sources.json"
        self.sources_file.write_text(json.dumps({"sources": []}), encoding="utf-8")
        self.wall_file = tmpdir / "direct_wall.json"
        self.wall_file.write_text(json.dumps({"groups": []}), encoding="utf-8")
        self.app = server.App(tmpdir / "radar.db", self.sources_file, self.wall_file)
        self.server = server.build_server("127.0.0.1", 0, self.app)
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self._log_patch = mock.patch.object(server.Handler, "log_message", lambda *a, **k: None)
        self._log_patch.start()

    def tearDown(self):
        self._log_patch.stop()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        with self.app.lock:
            self.app.conn.close()
        self.tmp.cleanup()

    def request(self, path, method="GET", payload=None):
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self.base + path, data=data, method=method,
            headers={"Content-Type": "application/json"} if data else {},
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.status, resp.read(), dict(resp.headers)
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, exc.read(), dict(exc.headers)

    def add_job(self, index: int) -> str:
        status, body, _ = self.request("/api/jobs/manual", method="POST", payload={
            "company": "Co %d" % index, "title": "SWE Intern %d" % index,
            "url": "https://example.com/%d" % index, "location": "Remote",
            "job_type": "intern_summer", "direction": "backend",
        })
        self.assertEqual(status, 201, body)
        return json.loads(body)["job"]["uid"]

    def test_csv_endpoint_returns_bom_and_attachment_headers(self):
        uid = self.add_job(1)
        status, body, headers = self.request(
            "/api/pipeline", method="POST",
            payload={"job_uid": uid, "status": "todo", "notes": "=1+1"},
        )
        self.assertEqual(status, 200, body)

        status, raw, headers = self.request("/api/pipeline/export.csv")
        self.assertEqual(status, 200)
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), "CSV 必须带 UTF-8 BOM")
        self.assertIn("text/csv", headers["Content-Type"])
        self.assertIn('filename="intern-radar-pipeline.csv"', headers["Content-Disposition"])
        rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline="")))
        self.assertEqual(rows[0][0], "公司")
        self.assertEqual(rows[1][7], "'=1+1")

    def test_backup_endpoint_and_restore_roundtrip(self):
        uid = self.add_job(2)
        self.request("/api/pipeline", method="POST", payload={
            "job_uid": uid, "status": "applied", "applied_date": "2026-12-11",
            "referral_code": "R-1", "notes": "已内推",
        })
        status, raw, headers = self.request("/api/pipeline/backup.json")
        self.assertEqual(status, 200)
        self.assertIn("attachment", headers["Content-Disposition"])
        backup = json.loads(raw.decode("utf-8"))
        self.assertEqual(backup["version"], 1)
        self.assertEqual(backup["items"][0]["job_uid"], uid)
        self.assertEqual(backup["items"][0]["job"]["company"], "Co 2")

        self.request("/api/pipeline/" + urllib.parse.quote(uid), method="DELETE")
        self.assertEqual(self.request("/api/pipeline")[1].count(b"job_uid"), 0)

        status, raw, _ = self.request("/api/pipeline/restore", method="POST", payload=backup)
        self.assertEqual(status, 200, raw)
        result = json.loads(raw)
        self.assertEqual(result["restored"], 1)
        self.assertEqual(result["skipped"], [])
        items = json.loads(self.request("/api/pipeline")[1])["items"]
        self.assertEqual(items[0]["notes"], "已内推")
        self.assertEqual(items[0]["status"], "applied")

    def test_restore_rejects_dirty_payload_with_400(self):
        for payload in (
            {"version": 2, "items": []},
            {"version": 1, "items": "nope"},
            {"version": 1, "items": [{"job_uid": "", "status": "todo"}]},
            {"version": 1, "items": [{"job_uid": "x", "status": "hacked"}]},
        ):
            status, body, _ = self.request("/api/pipeline/restore", method="POST", payload=payload)
            self.assertEqual(status, 400, body)
            self.assertFalse(json.loads(body)["ok"])
        self.assertEqual(json.loads(self.request("/api/pipeline")[1])["count"], 0)

    def test_restore_accepts_large_body_but_other_routes_do_not(self):
        uids = [self.add_job(index) for index in range(60)]
        payload = {"version": 1, "items": [
            {"job_uid": uid, "status": "todo", "notes": "n" * 2000} for uid in uids
        ]}
        encoded = json.dumps(payload).encode("utf-8")
        self.assertGreater(len(encoded), server.MAX_BODY_BYTES)

        status, body, _ = self.request("/api/pipeline/restore", method="POST", payload=payload)
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["restored"], len(uids))

        status, body, _ = self.request(
            "/api/pipeline", method="POST", payload={"job_uid": uids[0], "notes": "x" * 90000}
        )
        self.assertEqual(status, 413, body)


# ---------------------------------------------------------------- 快捷视图（Saved Filter Presets）

class FilterPresetContractTests(unittest.TestCase):
    def setUp(self):
        self.script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
        self.html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
        self.css = (ROOT / "static" / "styles.css").read_text(encoding="utf-8")

    def builtin_block(self) -> str:
        start = self.script.index("var BUILTIN_PRESETS = [")
        end = self.script.index("];", start)
        return self.script[start:end]

    def function_body(self, name: str) -> str:
        start = self.script.index("function %s(" % name)
        end = self.script.index("\n  function ", start + 1)
        return self.script[start:end]

    def test_preset_bar_markup_exists(self):
        for needle in ('id="presets"', 'id="btn-preset-save"', "快捷视图", "保存当前筛选"):
            self.assertIn(needle, self.html)

    def test_three_builtin_presets_are_shipped(self):
        block = self.builtin_block()
        for label in ("2027 暑期 AI/ML 实习", "近 7 天新开 SWE 岗", "国内大厂直达"):
            self.assertIn(label, block)
        self.assertEqual(block.count("builtin: true"), 3)

    def test_builtin_preset_filters_use_valid_enum_values(self):
        block = self.builtin_block()
        for value in re.findall(r'job_type: "([^"]+)"', block):
            self.assertIn(value, crawler.JOB_TYPES)
        for value in re.findall(r'direction: "([^"]+)"', block):
            self.assertIn(value, crawler.DIRECTIONS)
        for value in re.findall(r'fresh_days: "([^"]+)"', block):
            self.assertTrue(value.isdigit() and int(value) > 0)

    def test_presets_are_stored_in_localstorage_with_cap(self):
        for needle in ('LS_PRESETS = "radar-filter-presets"', "MAX_CUSTOM_PRESETS",
                       "lsWrite(LS_PRESETS", "saveCurrentPreset", "deletePreset",
                       "renderPresets", "applyPreset", "describeFilters"):
            self.assertIn(needle, self.script)

    def test_presets_work_in_both_modes_without_api_calls(self):
        for name in ("applyPreset", "saveCurrentPreset", "deletePreset", "renderPresets"):
            body = self.function_body(name)
            self.assertNotIn("/api/", body, name)
            self.assertNotIn('state.mode === "snapshot"', body, name)

    def test_preset_buttons_never_use_unsafe_dom_sinks(self):
        body = self.function_body("renderPresets")
        for forbidden in ("innerHTML", "outerHTML", "document.write"):
            self.assertNotIn(forbidden, body)
        self.assertIn("textContent", self.script)

    def test_preset_styles_exist(self):
        for needle in (".presets-bar", ".preset", ".preset-remove", ".head-actions"):
            self.assertIn(needle, self.css)


class FilterPresetApiTests(unittest.TestCase):
    """内置预设的筛选组合在服务端真实可用（实时模式）。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tmpdir = Path(self.tmp.name)
        self.sources_file = tmpdir / "sources.json"
        self.sources_file.write_text(
            json.dumps({"defaults": {"timeout_seconds": 5, "max_workers": 4},
                        "sources": SOURCES}),
            encoding="utf-8",
        )
        self.wall_file = tmpdir / "direct_wall.json"
        self.wall_file.write_text(json.dumps({"groups": []}), encoding="utf-8")
        self.app = server.App(tmpdir / "radar.db", self.sources_file, self.wall_file)
        self.server = server.build_server("127.0.0.1", 0, self.app)
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self._log_patch = mock.patch.object(server.Handler, "log_message", lambda *a, **k: None)
        self._log_patch.start()
        with mock.patch.object(server.crawler, "crawl_all", _ok_crawl_all):
            status, _body, _headers = self._raw("/api/sync", method="POST", payload={})
        self.assertEqual(status, 200)

    def tearDown(self):
        self._log_patch.stop()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        with self.app.lock:
            self.app.conn.close()
        self.tmp.cleanup()

    def _raw(self, path, method="GET", payload=None):
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self.base + path, data=data, method=method,
            headers={"Content-Type": "application/json"} if data else {},
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, resp.read(), dict(resp.headers)

    def get_json(self, path):
        status, body, _ = self._raw(path)
        self.assertEqual(status, 200, body)
        return json.loads(body)

    def test_summer_ai_ml_preset_returns_matching_jobs(self):
        data = self.get_json("/api/jobs?job_type=intern_summer&direction=ai_ml")
        self.assertGreater(data["count"], 0)
        for job in data["jobs"]:
            self.assertEqual(job["job_type"], "intern_summer")
            self.assertEqual(job["direction"], "ai_ml")

    def test_fresh_swe_preset_returns_only_recent_backend_jobs(self):
        data = self.get_json("/api/jobs?direction=backend&fresh_days=7")
        self.assertGreater(data["count"], 0)
        for job in data["jobs"]:
            self.assertEqual(job["direction"], "backend")
            self.assertIsNotNone(job["fresh_days"])
            self.assertLessEqual(job["fresh_days"], 7)

    def test_preset_combination_with_no_match_returns_empty_ok(self):
        data = self.get_json("/api/jobs?job_type=newgrad&direction=frontend&region=China")
        self.assertTrue(data["ok"])
        self.assertEqual(data["count"], 0)
        self.assertEqual(data["jobs"], [])


# ---------------------------------------------------------------- 极端筛选边界

class ExtremeFilterEdgeTests(unittest.TestCase):
    """空结果 / 特殊字符 / 空库：接口必须稳定返回 ok，绝不 500，也绝不破坏库。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tmpdir = Path(self.tmp.name)
        self.sources_file = tmpdir / "sources.json"
        self.sources_file.write_text(json.dumps({"sources": []}), encoding="utf-8")
        self.wall_file = tmpdir / "direct_wall.json"
        self.wall_file.write_text(json.dumps({"groups": []}), encoding="utf-8")
        self.app = server.App(tmpdir / "radar.db", self.sources_file, self.wall_file)
        self.server = server.build_server("127.0.0.1", 0, self.app)
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self._log_patch = mock.patch.object(server.Handler, "log_message", lambda *a, **k: None)
        self._log_patch.start()

    def tearDown(self):
        self._log_patch.stop()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        with self.app.lock:
            self.app.conn.close()
        self.tmp.cleanup()

    def request(self, path, method="GET", payload=None):
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self.base + path, data=data, method=method,
            headers={"Content-Type": "application/json"} if data else {},
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.status, resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, exc.read().decode("utf-8")

    def get_json(self, path):
        status, body = self.request(path)
        self.assertEqual(status, 200, body)
        return json.loads(body)

    def seed(self):
        with self.app.lock:
            db.upsert_jobs(self.app.conn, _fixture_jobs())

    def test_empty_database_answers_every_read_endpoint(self):
        self.assertEqual(self.get_json("/api/jobs")["count"], 0)
        self.assertEqual(self.get_json("/api/jobs/hidden")["count"], 0)
        self.assertEqual(self.get_json("/api/pipeline")["count"], 0)
        self.assertEqual(self.get_json("/api/analytics/skills")["total_jobs"], 0)

        status, body = self.request("/api/pipeline/export.csv")
        self.assertEqual(status, 200)
        self.assertTrue(body.startswith("\ufeff"))

        backup = json.loads(self.request("/api/pipeline/backup.json")[1])
        self.assertEqual(backup["items"], [])
        status, body = self.request("/api/pipeline/restore", method="POST", payload=backup)
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["restored"], 0)

    def test_special_character_keywords_never_break_querying(self):
        self.seed()
        total = self.get_json("/api/jobs")["count"]
        self.assertGreater(total, 0)
        for keyword in ("%", "_", "\\", "'", "\"", "%' OR '1'='1", "'; DROP TABLE jobs;--",
                        "🔥", "实习", "　", "x" * 300, "a\nb"):
            data = self.get_json("/api/jobs?q=" + urllib.parse.quote(keyword))
            self.assertTrue(data["ok"], keyword)
            self.assertLessEqual(data["count"], total, keyword)
        self.assertEqual(self.get_json("/api/jobs")["count"], total, "库内容不应被污染")

    def test_wildcards_are_escaped_not_expanded(self):
        self.seed()
        self.assertEqual(self.get_json("/api/jobs?q=%25")["count"], 0)
        self.assertEqual(self.get_json("/api/jobs?q=_")["count"], 0)

    def test_whitespace_only_keyword_is_ignored(self):
        self.seed()
        total = self.get_json("/api/jobs")["count"]
        self.assertEqual(self.get_json("/api/jobs?q=%20%20%20")["count"], total)

    def test_impossible_filter_combination_returns_empty_ok(self):
        self.seed()
        data = self.get_json(
            "/api/jobs?job_type=newgrad&direction=research&region=China&since_days=1"
            "&fresh_days=1&hidden=only"
        )
        self.assertTrue(data["ok"])
        self.assertEqual(data["count"], 0)
        self.assertEqual(data["jobs"], [])

    def test_out_of_range_pagination_is_clamped(self):
        self.seed()
        total = self.get_json("/api/jobs")["count"]
        self.assertEqual(self.get_json("/api/jobs?limit=0")["count"], 1)
        self.assertEqual(self.get_json("/api/jobs?limit=99999&offset=0")["count"], total)
        self.assertEqual(self.get_json("/api/jobs?offset=99999")["count"], 0)
        status, body = self.request("/api/jobs?limit=abc&offset=xyz")
        self.assertEqual(status, 200, body)


# ---------------------------------------------------------------- 文档与 README 封面

class DocsAndReadmeContractTests(unittest.TestCase):
    def setUp(self):
        self.readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.audit_path = ROOT / "docs" / "COMPETITIVE_AUDIT.md"
        self.audit = self.audit_path.read_text(encoding="utf-8")

    def test_competitive_audit_exists_and_covers_competitors(self):
        self.assertTrue(self.audit_path.is_file())
        for needle in ("SimplifyJobs", "Levels.fyi", "Notion"):
            self.assertIn(needle, self.audit)

    def test_audit_documents_real_pain_points(self):
        for needle in ("筛选条件", "复盘", "换设备", "痛点"):
            self.assertIn(needle, self.audit)

    def test_audit_documents_both_landed_fixes_and_boundaries(self):
        for needle in ("快捷视图", "CSV", "JSON", "localStorage", "刻意不做"):
            self.assertIn(needle, self.audit)

    def test_readme_shows_public_url_at_the_top(self):
        url = "https://2687386380-afk.github.io/intern-radar/"
        self.assertIn(url, self.readme)
        self.assertLess(self.readme.index(url), self.readme.index("## 竞品差异对比"))

    def test_readme_has_competitor_comparison_table(self):
        start = self.readme.index("## 竞品差异对比")
        section = self.readme[start:start + 4000]
        for needle in ("SimplifyJobs", "Levels.fyi", "Notion", "| 维度 |"):
            self.assertIn(needle, section)

    def test_readme_two_step_local_run_and_feedback(self):
        self.assertIn("2 步本地运行", self.readme)
        self.assertIn("python.exe server.py", self.readme)
        self.assertIn("http://127.0.0.1:8097", self.readme)
        self.assertIn("https://github.com/2687386380-afk/intern-radar/issues", self.readme)
        self.assertIn("2687386380@qq.com", self.readme)

    def test_readme_documents_new_endpoints(self):
        for needle in ("/api/pipeline/export.csv", "/api/pipeline/backup.json",
                       "/api/pipeline/restore"):
            self.assertIn(needle, self.readme)


# ---------------------------------------------------------------- Agent-Native 双栖入口

SKILL_PATH = ROOT / "skills" / "intern-radar" / "SKILL.md"
LLMS_PATH = ROOT / "static" / "llms.txt"
SNAPSHOT_PATH = ROOT / "static" / "data" / "snapshot.json"
SNAPSHOT_URL = "https://2687386380-afk.github.io/intern-radar/data/snapshot.json"
SKILL_RAW_URL = (
    "https://raw.githubusercontent.com/2687386380-afk/intern-radar/main/"
    "skills/intern-radar/SKILL.md"
)
PRIVATE_TOKENS = ("referral_code", "applied_date", "next_interview", "notes",
                  "status", "pipeline", "hidden_jobs")


def parse_frontmatter(text: str) -> tuple[dict, str]:
    """无 PyYAML：只解析扁平 `key: value` 的 frontmatter，返回 (字段字典, 正文)。"""
    match = re.match(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*\r?\n(.*)\Z", text, re.S)
    if not match:
        raise AssertionError("SKILL.md 必须以 YAML frontmatter 开头")
    fields = {}
    for line in match.group(1).splitlines():
        if not line.strip():
            continue
        key, sep, value = line.partition(":")
        if not sep:
            raise AssertionError("frontmatter 只允许扁平 key: value，实际为 %r" % line)
        fields[key.strip()] = value.strip()
    return fields, match.group(2)


class AgentSkillContractTests(unittest.TestCase):
    """skills/intern-radar/SKILL.md：Agent Skills 开放标准 frontmatter + 零配置调用契约。"""

    @classmethod
    def setUpClass(cls):
        cls.text = SKILL_PATH.read_text(encoding="utf-8")
        cls.fields, cls.body = parse_frontmatter(cls.text)

    def test_skill_lives_in_a_directory_named_after_it(self):
        self.assertTrue(SKILL_PATH.is_file())
        self.assertEqual(SKILL_PATH.name, "SKILL.md")
        self.assertEqual(SKILL_PATH.parent.name, "intern-radar")

    def test_name_field_follows_the_spec(self):
        name = self.fields["name"]
        self.assertEqual(name, "intern-radar")
        self.assertEqual(name, SKILL_PATH.parent.name)  # name 必须与目录同名
        self.assertRegex(name, r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
        self.assertLessEqual(len(name), 64)
        self.assertNotIn("--", name)

    def test_description_is_present_and_within_limit(self):
        description = self.fields["description"]
        self.assertTrue(description)
        self.assertLessEqual(len(description), 1024)
        lowered = description.lower()
        self.assertIn("intern", lowered)
        self.assertIn("use when", lowered)  # 必须写明何时启用

    def test_frontmatter_only_uses_spec_fields(self):
        allowed = {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}
        self.assertLessEqual(set(self.fields), allowed)
        self.assertIn("name", self.fields)
        self.assertIn("description", self.fields)

    def test_body_points_at_the_zero_config_snapshot(self):
        self.assertIn(SNAPSHOT_URL, self.body)
        self.assertIn("API Key", self.body)  # 明确声明零 API Key
        self.assertIn("urllib.request", self.body)  # 只用标准库即可拉取

    def test_body_covers_region_direction_skill_and_freshness(self):
        for needle in ("region", "direction", "job_type", "skills", "fresh_days", "7 天"):
            self.assertIn(needle, self.body)

    def test_body_keeps_honesty_and_privacy_boundaries(self):
        self.assertIn("绝不编造", self.body)
        self.assertIn("私人", self.body)
        self.assertIn('job["url"]', self.body)

    def test_body_stays_small_and_free_of_unsafe_dom_sinks(self):
        self.assertLess(len(self.text.splitlines()), 500)
        for forbidden in ("innerHTML", "outerHTML", "document.write", "<script"):
            self.assertNotIn(forbidden, self.text)


class LlmsTxtContractTests(unittest.TestCase):
    """static/llms.txt：llmstxt.org 格式契约 + 与已发布快照一致 + 零私人数据。"""

    @classmethod
    def setUpClass(cls):
        cls.text = LLMS_PATH.read_text(encoding="utf-8")
        cls.snapshot = json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))

    def test_document_follows_the_llmstxt_shape(self):
        lines = [line for line in self.text.splitlines() if line.strip()]
        self.assertTrue(lines[0].startswith("# "), "首行必须是 H1 站点名")
        self.assertEqual(len(re.findall(r"(?m)^# ", self.text)), 1, "H1 只能有一个")
        self.assertTrue(lines[1].startswith("> "), "H1 之后必须是 blockquote 摘要")
        self.assertIn("Base URL: https://", self.text)
        self.assertIn("## 机器可读入口", self.text)

    def test_file_list_entries_are_absolute_markdown_links(self):
        section = self.text.split("## 机器可读入口", 1)[1]
        entries = [line for line in section.splitlines() if line.startswith("- ")]
        self.assertGreaterEqual(len(entries), 2)
        for entry in entries:
            self.assertRegex(entry, r"^- \[[^\]]+\]\(https://[^)]+\)(: .+)?$")

    def test_points_at_snapshot_and_skill(self):
        self.assertIn(SNAPSHOT_URL, self.text)
        self.assertIn(SKILL_RAW_URL, self.text)

    def test_schema_documents_the_snapshot_fields(self):
        for field in ("generated_at", "total_jobs", "jobs", "uid", "url", "job_type",
                      "direction", "region", "fresh_days", "fresh_basis", "first_seen_at",
                      "skills"):
            self.assertIn("`%s`" % field, self.text)

    def test_stats_match_the_published_snapshot(self):
        self.assertIn(self.snapshot["generated_at"], self.text)
        self.assertIn("真实岗位总数：%d" % self.snapshot["total_jobs"], self.text)
        ranked = self.snapshot["skills"]["skills"][:export_snapshot.TOP_SKILLS]
        positions = []
        for skill in ranked:
            line = "%s（`%s`）：%d 个岗位" % (skill["label"], skill["key"], skill["count"])
            self.assertIn(line, self.text)
            positions.append(self.text.index(line))
        self.assertEqual(positions, sorted(positions), "Top 技能顺序必须与快照一致")

    def test_contains_no_private_or_per_job_data(self):
        lowered = self.text.lower()
        for forbidden in PRIVATE_TOKENS:
            self.assertNotIn(forbidden, lowered)
        for job in self.snapshot["jobs"]:
            self.assertNotIn(job["uid"], self.text)
            self.assertNotIn(job["url"], self.text)

    def test_stays_small_enough_to_drop_into_agent_context(self):
        self.assertLess(len(self.text), 8192)


class LlmsTxtExportTests(unittest.TestCase):
    """scripts/export_snapshot.py：导出快照时同步原子生成 llms.txt（mock 数据源，全离线）。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.sources_file = self.dir / "sources.json"
        self.sources_file.write_text(
            json.dumps({"defaults": {"timeout_seconds": 5, "max_workers": 4}, "sources": SOURCES}),
            encoding="utf-8",
        )
        self.wall_file = self.dir / "direct_wall.json"
        self.wall_file.write_text(json.dumps({"groups": []}), encoding="utf-8")
        self.out = self.dir / "static" / "data" / "snapshot.json"
        self.llms = self.dir / "static" / "llms.txt"

    def tearDown(self):
        self.tmp.cleanup()

    def run_export(self, crawl_all=None, extra=()):
        with mock.patch.object(server.crawler, "crawl_all", crawl_all or _ok_crawl_all), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            return export_snapshot.main([
                "--out", str(self.out),
                "--sources", str(self.sources_file),
                "--wall", str(self.wall_file),
                *extra,
            ])

    def test_llms_txt_is_written_beside_the_snapshot(self):
        self.assertEqual(self.run_export(), 0)
        self.assertEqual(export_snapshot.llms_path_for(self.out), self.llms)
        self.assertTrue(self.llms.is_file())
        self.assertFalse(self.llms.with_name("llms.txt.tmp").exists(), "必须原子替换，不留临时文件")

        snapshot = json.loads(self.out.read_text(encoding="utf-8"))
        text = self.llms.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# "))
        self.assertIn("> ", text)
        self.assertIn(export_snapshot.SNAPSHOT_URL, text)
        self.assertIn(export_snapshot.SKILL_URL, text)
        self.assertIn("真实岗位总数：%d" % snapshot["total_jobs"], text)
        self.assertIn(snapshot["generated_at"], text)

    def test_llms_txt_lists_the_real_top_skills(self):
        self.assertEqual(self.run_export(), 0)
        snapshot = json.loads(self.out.read_text(encoding="utf-8"))
        text = self.llms.read_text(encoding="utf-8")
        ranked = snapshot["skills"]["skills"][:export_snapshot.TOP_SKILLS]
        self.assertTrue(ranked)
        for skill in ranked:
            self.assertIn("`%s`）：%d 个岗位" % (skill["key"], skill["count"]), text)

    def test_llms_txt_never_leaks_jobs_or_private_fields(self):
        self.assertEqual(self.run_export(), 0)
        snapshot = json.loads(self.out.read_text(encoding="utf-8"))
        text = self.llms.read_text(encoding="utf-8")
        lowered = text.lower()
        for forbidden in PRIVATE_TOKENS:
            self.assertNotIn(forbidden, lowered)
        for job in snapshot["jobs"]:
            self.assertNotIn(job["uid"], text)
            self.assertNotIn(job["url"], text)
            self.assertNotIn(job["company"], text)

    def test_empty_crawl_keeps_existing_llms_txt(self):
        self.assertEqual(self.run_export(), 0)
        before = self.llms.read_text(encoding="utf-8")
        self.assertEqual(self.run_export(crawl_all=_offline_crawl_all), 1)
        self.assertEqual(self.llms.read_text(encoding="utf-8"), before)

    def test_llms_out_override_is_respected(self):
        target = self.dir / "elsewhere" / "llms.txt"
        self.assertEqual(self.run_export(extra=("--llms-out", str(target))), 0)
        self.assertTrue(target.is_file())
        self.assertFalse(self.llms.exists())

    def test_default_llms_path_matches_the_workflow_layout(self):
        self.assertEqual(
            export_snapshot.llms_path_for(export_snapshot.DEFAULT_OUT),
            ROOT / "static" / "llms.txt",
        )
        self.assertEqual(
            export_snapshot.llms_path_for(Path("tmp") / "snap.json"),
            Path("tmp") / "llms.txt",
        )


class AgentDiscoveryContractTests(unittest.TestCase):
    """index.html <head> 的 rel=alternate 契约 + 本地服务与工作流都会带上 llms.txt。"""

    def setUp(self):
        self.html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")

    def test_head_declares_relative_markdown_alternate(self):
        head = re.search(r"<head>(.*?)</head>", self.html, re.S).group(1)
        self.assertIn(
            '<link rel="alternate" type="text/markdown" href="./llms.txt">', head
        )
        self.assertIsNone(
            re.search(r'rel="alternate"[^>]*href="(?:https?:)?//', head),
            "alternate 链接必须保持相对路径，不引入外链",
        )

    def test_alternate_target_exists_and_is_servable(self):
        self.assertTrue(LLMS_PATH.is_file())
        self.assertIn(".txt", server.STATIC_EXTENSIONS)

    def test_workflow_commits_llms_txt_with_the_snapshot(self):
        workflow = (ROOT / ".github" / "workflows" / "update-intern-radar.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn("git add static/data/snapshot.json static/llms.txt", workflow)

    def test_readme_documents_the_agent_native_entry_points(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("AI Agent 直接调用", readme)
        self.assertIn(SNAPSHOT_URL, readme)
        self.assertIn("skills/intern-radar/SKILL.md", readme)
        self.assertIn("llms.txt", readme)


if __name__ == "__main__":
    unittest.main(verbosity=2)
