---
name: intern-radar
description: 检索真实的 CS / AI 实习与校招（New Grad）岗位，并做 JD 高频技能缺口分析。零 API Key、零登录、零安装，直接拉取 Intern & NewGrad Radar 的公开 JSON 快照，按地区 / 方向 / 岗位类型 / 技能 / 7 天新鲜度筛选岗位。Use when the user asks about internships, new grad or campus recruiting jobs, filtering jobs by region, direction or skill, or which skills are worth learning next.
---

# Intern Radar

Intern & NewGrad Radar 把 Greenhouse / Lever 公开招聘 API 与 GitHub 开源社区榜单聚合成一份**只读 JSON 快照**，
覆盖 CS / AI / 数据 / 量化方向的寒暑假实习、日常实习 / Co-op 与校招 New Grad 岗位，并附带真实入库岗位的技能需求统计。

本 Skill 教你（任何 Coding Agent）**零配置**直接调用这份公开数据：不需要 API Key、不需要账号、不需要克隆仓库。

## 1. 拉取数据（唯一入口）

```bash
curl -sL "https://2687386380-afk.github.io/intern-radar/data/snapshot.json" -o snapshot.json
```

或只用 Python 标准库（无第三方依赖）：

```python
import json
import urllib.request

SNAPSHOT_URL = "https://2687386380-afk.github.io/intern-radar/data/snapshot.json"

with urllib.request.urlopen(SNAPSHOT_URL, timeout=60) as response:
    snapshot = json.load(response)

print(snapshot["generated_at"], snapshot["total_jobs"])
```

- 快照由 GitHub Actions 每 12 小时重新抓取并发布，**只读**，不要尝试 POST / 写入。
- 体积约 1.6 MB：**先下载到本地缓存，再做多次筛选**，不要为每个查询重复下载。
- 入口页（给人看的界面）：<https://2687386380-afk.github.io/intern-radar/>
- 机器可读索引（llms.txt）：<https://2687386380-afk.github.io/intern-radar/llms.txt>

## 2. 快照结构（Schema）

顶层字段：

- `generated_at`：快照生成时间（UTC，`YYYY-MM-DDTHH:MM:SSZ`）
- `mode`：固定为 `static-snapshot`
- `total_jobs`：岗位总数（等于 `len(jobs)`）
- `jobs`：岗位数组，字段见下
- `skills`：技能需求统计，与 `/api/analytics/skills` 同构（`total_jobs` / `skills` / `directions`）
- `sources`：每个公开数据源配置 + 本次同步结果（`ok` / `error` / `fetched` / `kept`）
- `direct_wall`：国内大厂 / AI / 量化官方校招直达入口（只含官方站点链接）
- `meta`：筛选项 facets（方向 / 岗位类型 / 地区 / 公司 / 数据源类型）、标签字典、同步状态

`jobs[]` 单条岗位字段：

| 字段 | 说明 |
| --- | --- |
| `uid` | 稳定去重主键（如 `greenhouse:anthropic:12345`） |
| `company` / `title` / `location` | 源站返回的真实公司名 / 岗位标题 / 地点 |
| `url` | **官方申请链接**（一律 https），投递只能走这个链接 |
| `job_type` | `intern_summer` 寒暑假实习 / `intern_daily` 日常实习与 Co-op / `newgrad` 校招 New Grad |
| `direction` | 主方向：`research` / `ai_ml` / `data_quant` / `systems` / `backend` / `frontend` |
| `region` | `US` / `China` / `Global/Remote` |
| `tags` | 标签数组（如 `FAANG+`、`AI / ML`） |
| `posted_at` / `deadline` | 源站发布时间 / 申请截止时间（UTC，缺失为 `null`） |
| `first_seen_at` | 本库首次入库时间（重复同步不会覆盖） |
| `fresh_days` / `fresh_basis` / `is_new` | 新鲜度：距离今天的天数 / 依据（`posted` 或 `first_seen`）/ 是否 3 天内新岗 |
| `skills` | 该岗位命中的技能 key 数组（与 `skills.skills[].key` 对应） |
| `source_id` / `source_type` / `source_label` / `is_manual` / `age_raw` / `synced_at` | 数据来源与同步元信息 |

## 3. 常用任务

### 3.1 按地区 / 方向 / 岗位类型筛选

```python
def pick(jobs, *, region=None, direction=None, job_type=None, keyword=None):
    def hit(job):
        if region and job["region"] != region:
            return False
        if direction and job["direction"] != direction:
            return False
        if job_type and job["job_type"] != job_type:
            return False
        if keyword:
            haystack = " ".join(
                [job["company"], job["title"], job["location"], " ".join(job["tags"])]
            ).lower()
            return keyword.lower() in haystack
        return True

    return [job for job in jobs if hit(job)]
```

例：美国 AI/ML 暑期实习 → `pick(jobs, region="US", direction="ai_ml", job_type="intern_summer")`。

### 3.2 只看 7 天内新岗（新鲜度）

`fresh_days` 只依据真实时间戳：优先源站 `posted_at`，缺失时退回 `first_seen_at`，两者都没有时为 `null`。
**不要自己用 `synced_at` 冒充发布时间。**

```python
fresh_week = [
    job for job in jobs
    if job["fresh_days"] is not None and job["fresh_days"] <= 7
]
fresh_week.sort(key=lambda job: (job["fresh_days"], job["company"]))
```

### 3.3 按技能筛选岗位

`job["skills"]` 里的 key 与 `snapshot["skills"]["skills"][].key` 一一对应：

```python
pytorch_jobs = [job for job in jobs if "pytorch" in job["skills"]]
```

### 3.4 对比 JD 高频技能缺口

`snapshot["skills"]["skills"]` 已按命中岗位数降序排好，`count` = 命中该技能的岗位数，`share` = 占全部岗位比例。
用它回答「我该补哪块技能」：把用户已掌握的技能 key 排除，剩下的按 `count` 降序取 Top N。

```python
def skill_gaps(snapshot, mastered=(), top=3):
    ranked = [
        skill for skill in snapshot["skills"]["skills"]
        if skill["key"] not in set(mastered)
    ]
    return ranked[:top]
```

输出缺口时**同时给出 `count` 与 `share`**，让结论可被验证；需要证据时再按 3.3 列出对应岗位。

### 3.5 汇总统计

```python
from collections import Counter

by_region = Counter(job["region"] for job in jobs)
by_type = Counter(job["job_type"] for job in jobs)
top_companies = Counter(job["company"] for job in jobs).most_common(10)
```

## 4. 硬性边界（必须遵守）

- **绝不编造岗位、薪资、截止日期或公司名。** 只能输出快照里真实存在的字段；缺字段就明说缺失。
- **投递一律给出 `job["url"]`**，不要构造、猜测或改写申请链接；国内公司只有 `direct_wall` 里的官方入口。
- 方向 / 岗位类型 / 技能来自关键词规则自动分类，可能漏判或误判；**投递前以官网 JD 为准**。
- 快照每 12 小时更新，岗位可能已关闭；提示用户以官网状态为准。
- 快照**不含任何私人数据**（没有投递记录、屏蔽记录、内推码、备注）；不要声称能从这里读到用户的投递进度。
- 需要更细的实时检索或私人投递看板时，让用户本地运行仓库（`server.py`），不要试图调用不存在的在线写接口。
