<div align="center">

# Intern & NewGrad Radar

**CS / AI 实习与校招一站式聚合雷达 —— 岗位发现 + 投递看板 + 技能缺口分析**

`纯 Python 标准库` · `纯静态零 CDN` · `零账号` · `投递数据只在本机`

[![tests](https://img.shields.io/badge/tests-181%20passing-brightgreen)](https://github.com/2687386380-afk/intern-radar)
[![stdlib](https://img.shields.io/badge/python-stdlib%20only-2d5bff)](https://github.com/2687386380-afk/intern-radar)
[![no CDN](https://img.shields.io/badge/CDN-none-ff4d5e)](https://github.com/2687386380-afk/intern-radar)
[![theme](https://img.shields.io/badge/theme-light%20%2F%20dark-ffe600)](https://github.com/2687386380-afk/intern-radar)

### 🌐 在线访问（公网版）

# <https://2687386380-afk.github.io/intern-radar/>

纯静态快照模式 · GitHub Actions 每 12 小时自动更新 · 无需登录、无需安装

[2 步本地运行](#2-步本地运行) · [竞品差异对比](#竞品差异对比) · [反馈渠道](#反馈渠道) · [完整审计](docs/COMPETITIVE_AUDIT.md)

</div>

---

## 在线访问 / 2 步本地运行与反馈渠道

**在线访问（公网版）**：<https://2687386380-afk.github.io/intern-radar/>（静态快照模式，数据由 GitHub Actions 每 12 小时自动重抓并提交；
若你的 Pages 是按仓库根目录部署，页面入口为 `/static/`）。

**2 步本地运行**：

```bash
# 1. 启动本地服务（端口 8097）
C:\msys64\ucrt64\bin\python.exe server.py

# 2. 浏览器打开 http://127.0.0.1:8097
```

**反馈渠道**：页面顶栏「? 说明 & 反馈」按钮（30 秒上手 + 联系方式） ·
[GitHub Issues](https://github.com/2687386380-afk/intern-radar/issues) ·
邮箱 `2687386380@qq.com` · 作者主页 [zhuoyixie.com](https://zhuoyixie.com)

---

## 竞品差异对比

| 维度 | SimplifyJobs / PittCSC 榜单 | Levels.fyi | Notion 投递追踪表 | **Intern & NewGrad Radar** |
| --- | --- | --- | --- | --- |
| 岗位发现 | ✅ 1500+ 岗位，机器人日更 | ✅ 岗位搜索 | ❌ 需自己去别处找 | ✅ Greenhouse / Lever / 社区榜单多源聚合 + 自动分类 |
| 筛选效率 | ❌ 只有表格，不能组合筛选 | ✅ 强筛选但**不保存视图** | — | ✅ 多维筛选 + **一键快捷视图（可自存常用组合）** |
| 新鲜度 | ⚠️ 只有 `Age` 列，过期岗位仍占行 | ⚠️ 有发布时间 | ❌ 靠人肉 | ✅ `NEW` / `X 天前` 徽章，只用真实时间戳，绝不补造 |
| 投递状态追踪 | ❌ 只读清单 | ❌ 无 | ✅ 手工录入 | ✅ 6 态状态机看板 + 投递漏斗 |
| 复盘导出 | ❌ | ❌ | ⚠️ 手动导 CSV | ✅ **CSV（BOM + 防公式注入）/ Markdown / JSON 备份恢复** |
| 跨设备 | ❌ | ❌ | ✅ 云端 | ⚠️ 不做云端（隐私），用 **JSON 一键备份 / 恢复** 搬运 |
| 国内校招 | ❌ | ❌ | ⚠️ 自己贴链接 | ✅ 官方校招直达墙（不绕过登录墙） |
| 隐私 / 成本 | 公开仓库 | 需账号 | 需账号 + 云存储 | ✅ 零账号、零第三方、投递数据只在本机 |

> 完整拆解与「刻意不做什么」的边界见 [docs/COMPETITIVE_AUDIT.md](docs/COMPETITIVE_AUDIT.md)。

---

## 功能一览

| 页面 | 能力 |
| --- | --- |
| 岗位雷达 | 关键词 / 方向 / 岗位类型 / 地区 / 公司 / 发布时间 秒级筛选；「仅看 7 天内 / 30 天内新岗」芯片；卡片带 `NEW` / `X 天前` 新鲜度徽章（只依据源站发布时间或本库首次入库时间）；每条岗位可「去官网投递」「加入投递看板」或「屏蔽」 |
| **快捷视图** | **3 个内置高频视图（2027 暑期 AI/ML 实习 · 近 7 天新开 SWE 岗 · 国内大厂直达）+ 把当前筛选组合一键存成常用按钮（`localStorage`，最多 8 个，可单条删除）；实时模式与静态快照模式通用** |
| 屏蔽与恢复 | 屏蔽的岗位存入本地 SQLite，默认不再刷屏；筛选条一键「查看已隐藏岗位」并逐条恢复 |
| 快捷键 | `/` 聚焦搜索框、`Esc` 关闭弹窗或清空搜索；搜索框输入即防抖检索，筛选条件以可点击的胶囊展示 |
| 投递看板 | 本地持久化的 6 态状态机：待投递 → 已投递 → 笔试中 → 面试中 → Offer / 已归档；记录投递日期、内推码、备注、下次面试时间 |
| **导出与备份** | **导出 CSV（UTF-8 BOM 防 Excel 中文乱码 + 防公式注入）/ 导出 Markdown；JSON 一键备份与严格校验恢复，换设备直接搬运进度** |
| 技能缺口雷达 | 基于真实入库岗位统计技能需求，勾选已掌握技能后给出 Top 3 高回报缺口，点击直接筛出对应岗位 |
| 国内校招直达 | 大厂 / AI 独角兽 / 量化 三组官方校招入口卡片，全部为官方站点直达 |
| 数据源与同步 | 查看每个源的上次同步结果与健康状态、单源「单独重试该源」、在线添加新的 Board slug、查看同步日志 |
| 手动添加 | 「+ 手动添加岗位」录入内推 / 群消息 / 无公开 API 的岗位，统一进本地库追踪 |

刷新反馈会明确区分三种状态：**全部成功**（成功源数 + 新增岗位数）、**部分成功**（成功源数 / 总源数 + 新增岗位数，失败源可直接在横幅里单独重试）、**离线缓存**（全部源不可达时提示当前展示的是本地缓存及上次成功同步时间）。

分类引擎（`crawler.py`）基于关键词规则自动打标：

- **岗位类型**：`intern_summer`（寒暑假实习）/ `intern_daily`（日常实习、Co-op、学期内实习）/ `newgrad`（校招、New Grad、应届）
- **方向**：`research` / `ai_ml` / `data_quant` / `systems` / `backend` / `frontend`（一条岗位可命中多个方向标签，第一个命中项为主方向）
- **地区**：`US` / `China` / `Global/Remote`

---

## 启动（详细参数）

```bash
C:\msys64\ucrt64\bin\python.exe server.py
# 然后浏览器访问 http://127.0.0.1:8097
```

常用参数：

```bash
python server.py --port 8097 --host 127.0.0.1     # 改端口 / 监听地址
python server.py --db ./data/radar.db             # 改数据库位置
python server.py --no-initial-sync                # 启动时不自动抓取（离线环境用）
python server.py --refresh-hours 6                # 自动定时同步间隔（小时），0 = 关闭
```

启动后服务会**后台并发同步**全部数据源，页面顶部会显示同步进度；也可以随时点击「立即全源刷新」，或在「数据源与同步」页对单个公司点「单独重试该源」。
默认还会启动一个轻量定时同步线程，**每 6 小时**自动刷新一次公开源（`--refresh-hours` 可调，设为 0 关闭；测试模式下默认关闭）。
`/api/meta` 与 `/api/status` 会返回上次同步时间、下次自动同步时间与各数据源健康状态。

运行测试：

```bash
C:\msys64\ucrt64\bin\python.exe -m unittest discover -s tests -v
```

---

## 零成本公网部署（GitHub Pages + GitHub Actions）

整套流程**不花一分钱、不需要任何服务器**：GitHub Actions 用免费额度定时抓取公开源并把快照提交回仓库，
GitHub Pages 直接托管静态文件，前端检测到没有 `/api/...` 时自动切到快照模式。

### 1. 导出快照（本地可先试跑）

```bash
python scripts/export_snapshot.py                       # 默认写 static/data/snapshot.json
python scripts/export_snapshot.py --out /tmp/snap.json  # 自定义输出
```

脚本会并发抓取 `sources.json` 里的全部公开源，写进一个**一次性临时 SQLite**（绝不读取本地 `data/radar.db`，
因此不会带出任何私人投递记录 / 屏蔽记录），再复用 `db.py` 的检索与技能统计逻辑导出：

| 字段 | 内容 |
| --- | --- |
| `jobs` | 全部岗位（含 `fresh_days` / `fresh_basis` / `is_new` 与前端筛选用到的 `skills` 命中列表） |
| `direct_wall` | 国内官方校招直达墙（`direct_wall.json` 原样） |
| `sources` | 每个数据源配置 + 本次同步结果（成功 / 失败原因 / 抓取数） |
| `skills` | 技能缺口雷达统计（与 `/api/analytics/skills` 同构） |
| `generated_at` | 快照生成时间（UTC） |
| `meta` | 筛选项 facets、标签字典与同步状态，供前端重建筛选器 |

> 抓取结果为空时脚本会**拒绝覆盖**已有快照并以非零码退出，避免一次网络抖动把站点清空。

### 2. 打开 GitHub Pages

仓库 → **Settings → Pages** → **Build and deployment → Deploy from a branch** → 分支选 `main`、目录选 `/ (root)` → 保存。

约一分钟后站点生效，访问：

```
https://<你的用户名>.github.io/<仓库名>/
```

前端会自动探测：先请求 `/api/status`，返回 404 / 不可用时无缝加载 `./data/snapshot.json`，
顶栏显示「静态快照模式 · 更新于 YYYY-MM-DD HH:MM UTC」。
投递看板与已隐藏岗位**降级存储在浏览器 `localStorage`**（`radar-snapshot-pipeline` / `radar-snapshot-hidden`），
其余只读能力（岗位筛选、快捷视图、技能缺口雷达、国内直达墙、数据源健康）全部照常。

> 想要更干净的根路径，可把 Pages 源改成 **GitHub Actions** 并发布 `static/` 目录作为站点根；
> 因为页面资源全部使用相对路径（`styles.css` / `app.js` / `./data/snapshot.json`），两种发布方式都能直接工作。

### 3. 打开自动更新

`.github/workflows/update-intern-radar.yml` 已经就绪（`schedule: cron "0 */12 * * *"` + 手动 `workflow_dispatch`）：

1. 检出仓库 → `python scripts/export_snapshot.py`
2. `static/data/snapshot.json` 有变化才 `git commit` + `git push`
3. 推送后 GitHub Pages 自动重新发布，访客下次打开就是最新快照

默认分支若不是 `main`，把工作流里 `push.branches` 改成你的分支名即可。首次运行可在 Actions 页面点 **Run workflow**。

### 快照模式下不可用的能力

| 能力 | 快照模式表现 |
| --- | --- |
| 立即全源刷新 / 单源重试 | 提示只读（数据由 Actions 定时更新） |
| 手动添加岗位 / 新增数据源 | 同上，不会写入任何远端 |
| 投递看板、已隐藏岗位 | 完整可用，数据存在浏览器 `localStorage`（换浏览器 / 清缓存即清空，**请用「备份 JSON」导出后在新设备恢复**） |
| 快捷视图 / 导出 Markdown / 导出 CSV / 备份 JSON / 恢复备份 | 完整可用，全部在浏览器本地完成 |

---

## AI Agent 直接调用（`SKILL.md` & `llms.txt`）

除了给人看的网页，整站同时是**机器可读**的：任何 Coding Agent 都能零配置直接调用公开岗位数据，
不需要 API Key、不需要账号、不需要克隆仓库。

| 入口 | 地址 | 用途 |
| --- | --- | --- |
| 岗位快照 JSON | `https://2687386380-afk.github.io/intern-radar/data/snapshot.json` | 全部真实岗位 + 筛选项字典 + 技能需求统计（只读） |
| `llms.txt` | `https://2687386380-afk.github.io/intern-radar/llms.txt` | 按 [llmstxt.org](https://llmstxt.org/) 规范生成的机器可读索引：站点简介、快照字段 Schema、当前真实岗位总数与 Top 10 高频技能 |
| `SKILL.md` | [`skills/intern-radar/SKILL.md`](skills/intern-radar/SKILL.md)（[raw](https://raw.githubusercontent.com/2687386380-afk/intern-radar/main/skills/intern-radar/SKILL.md)） | 遵循 [Agent Skills 开放标准](https://github.com/agentskills/agentskills) 的技能说明书：任何 Agent 照着做就能按地区 / 方向 / 岗位类型 / 技能 / 7 天新鲜度筛岗位，并对比 JD 高频技能缺口 |

一条命令即可拿到全量真实岗位：

```bash
curl -sL "https://2687386380-afk.github.io/intern-radar/data/snapshot.json" -o snapshot.json
```

约定：

- `static/llms.txt` **不是手写的**：每次 `python scripts/export_snapshot.py` 导出快照时都会**原子同步生成**，
  其中的岗位总数与 Top 10 技能统计永远和同目录的 `data/snapshot.json` 保持一致。
- `static/index.html` 的 `<head>` 内声明了 `<link rel="alternate" type="text/markdown" href="./llms.txt">`，
  Agent 与浏览器插件可据此自动发现机器可读版本（相对路径，不破坏「零外链」约束）。
- `skills/intern-radar/SKILL.md` 可以整目录拷进任何支持 Agent Skills 的客户端（目录名必须保持 `intern-radar`），
  也可以只把里面的拉取 / 筛选片段贴给 Agent；`llms.txt` 里同时给出了它的 raw 地址。
- **隐私边界不变**：快照与 `llms.txt` 只来自公开数据源，不含任何投递记录、屏蔽记录、内推码或备注。

---

## 数据源清单

### 1. Greenhouse 公开 Board API（实时）

`https://boards-api.greenhouse.io/v1/boards/<slug>/jobs`

默认配置（`sources.json`，slug 均于 2026-12-11 实测可用）：

Anthropic、Scale AI、Together AI、Databricks、MongoDB、Elastic、Grafana Labs、Mixpanel、Datadog、
Jane Street、Virtu Financial、Akuna Capital、Stripe、Figma、Airbnb、Cloudflare、Discord、Duolingo、
Reddit、Pinterest、Dropbox、Samsara、Robinhood、Instacart、GitLab、Vercel、Roblox、Epic Games、
Twilio、Affirm、Coinbase、Gusto、Okta、Waymo、Nuro、Baidu USA、DiDi Labs

### 2. Lever 公开 Postings API（实时）

`https://api.lever.co/v0/postings/<slug>?mode=json`

Zoox、Palantir、Match Group

### 3. GitHub 开源社区实时榜单

由 Pitt CSC 与 Simplify 维护、每日更新的岗位榜（解析 README 表格，取真实公司 / 岗位 / 地点 / 申请链接 / 发布天数）：

- 暑期实习榜：`SimplifyJobs/Summer2027-Internships` → `README.md`
- 校招 New Grad 榜：`SimplifyJobs/New-Grad-Positions` → `README.md`
- 日常 / 非暑期实习榜：`SimplifyJobs/Summer2027-Internships` → `README-Off-Season.md`

> 该仓库每年随届别改名（如 `Summer2026-Internships` 会 301 到新仓库名）。如果同步报 404，请把 `sources.json` 里的 URL 换成仓库当前的 raw 地址。

### 4. 国内公司官方校招直达（`direct_wall.json`）

字节跳动、腾讯、阿里巴巴 / 通义、华为、美团、拼多多、米哈游、快手、百度、京东、网易、小红书、滴滴、蚂蚁集团、大疆、哔哩哔哩、携程；DeepSeek、月之暗面、智谱 AI、MiniMax、阶跃星辰、百川智能、零一万物、商汤、旷视、第四范式、宇树；幻方、九坤、灵均、天演。

**本项目不抓取国内招聘系统**（多数需要登录或走 Moka / 飞书等招聘 SaaS），只提供官方站点直达入口，避免任何绕过登录墙的行为。

---

## 如何添加自定义公司 Board slug

方式一（推荐）：在页面「数据源与同步」→ 填写类型（Greenhouse / Lever）+ slug + 显示名称 → 「添加数据源」。
写入 `sources.json` 后即可单源同步。

方式二：直接编辑 `sources.json`：

```json
{ "id": "gh:yourco", "type": "greenhouse", "slug": "yourco", "name": "YourCo" }
```

slug 就是公司招聘页域名里的那一段，例如 `https://job-boards.greenhouse.io/anthropic` → `anthropic`，
`https://jobs.lever.co/zoox` → `zoox`。校验方式：

```bash
curl -s "https://boards-api.greenhouse.io/v1/boards/<slug>/jobs" | head -c 200
curl -s "https://api.lever.co/v0/postings/<slug>?mode=json" | head -c 200
```

返回 JSON 即为有效 slug（注意核对返回里的 `company_name` 是否是你要的公司，避免同名误配）。
GitHub 榜单源需使用 `raw.githubusercontent.com` / `github.com` 域名，服务器会拒绝其他主机。

---

## 数据真实性边界

- **不编造任何岗位、薪资或截止日期。** 每条自动抓取的记录都保留源站返回的真实公司名、岗位标题、地点、发布时间与官方申请链接，并标注数据来源。
- 抓取失败（网络不可达、超时、HTTP 错误、解析失败）会在同步结果与同步日志中**明确显示失败原因**，不会静默填入假数据；单源失败不影响其他源。
- 岗位是否属于「实习 / 校招」以及方向标签，来自**关键词规则**，可能存在漏判或误判；投递前请以官网 JD 为准。
- 只保留命中 CS / AI / 数据 / 量化方向的岗位，产品、设计、财务、销售等岗位会被过滤掉（同步结果里的 `fetched` 与 `kept` 差值即被过滤数量）。
- GitHub 榜单的发布时间是「N 天前」粒度，入库时按同步时刻换算成 UTC 时间（原始 `age_raw` 一并保留）。
- 卡片上的 `NEW` / `X 天前` 徽章只依据**源站发布时间**，缺失时退回**本库首次入库时间**（`first_seen_at`，重复同步不会覆盖）；
  两者都没有（例如旧库迁移来的历史行）就不显示徽章，绝不补造时间戳。
- 「屏蔽」只写入本地 SQLite，不影响任何公开源，也不删除岗位，可随时恢复。
- 国内公司岗位不在本库内，只提供官方入口卡片。

---

## 目录结构

```
intern-radar/
├── server.py          # HTTP 服务 + JSON API + 静态资源（端口 8097）
├── crawler.py         # 多源并发抓取 + 解析 + 分类引擎 + 失败隔离
├── db.py              # SQLite 存储、去重检索、投递状态机、Markdown / CSV 导出、JSON 备份恢复
├── sources.json       # 数据源配置（Greenhouse / Lever / GitHub 榜单）
├── direct_wall.json   # 国内官方校招直达入口
├── docs/
│   └── COMPETITIVE_AUDIT.md   # 竞品对标 + 痛点审计 + 落地修复边界
├── scripts/
│   └── export_snapshot.py   # 导出静态托管用的公开快照 + llms.txt（GitHub Actions 调用）
├── skills/
│   └── intern-radar/SKILL.md   # Agent Skills 标准技能说明书（零配置调用公开快照）
├── .github/workflows/
│   └── update-intern-radar.yml   # 每 12 小时自动重抓并提交快照
├── static/            # 纯静态前端（index.html / styles.css / app.js / llms.txt / data/snapshot.json）
├── tests/             # 离线自动化测试
└── data/radar.db      # 运行后自动生成的本地数据库
```

抓取稳定性：HTTPS 请求使用严格证书校验的默认上下文，并额外启用 `ssl.OP_IGNORE_UNEXPECTED_EOF`（兼容旧版本用 `getattr` 兜底）；
网络抖动、连接中断、响应截断（`IncompleteRead`）、限流与 5xx 都会做 2 次短退避重试，4xx 等源站明确拒绝的错误立即失败不重试。
GitHub 榜单体积大、跨境链路慢，可在 `sources.json` 里用 `timeout_seconds` 单独放宽超时。

### HTTP 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/meta` | 总量、已隐藏数、筛选项、标签字典、同步状态（含上次 / 下次自动同步与各源健康） |
| GET | `/api/status` | 轻量同步状态：上次同步时间、下次自动同步时间、各源健康状态 |
| GET | `/api/jobs?q=&direction=&job_type=&region=&company=&since_days=&fresh_days=&hidden=&limit=&offset=` | 岗位检索（`fresh_days` 按发布时间或首次入库时间过滤；`hidden` = `exclude` / `only` / `all`） |
| GET | `/api/jobs/hidden` | 已屏蔽岗位列表 |
| POST | `/api/jobs/hide` | 屏蔽岗位（`{"job_uid": "..."}`） |
| DELETE | `/api/jobs/hide/<job_uid>` | 恢复已屏蔽岗位 |
| POST | `/api/jobs/manual` | 手动新增岗位 |
| GET | `/api/sources` | 数据源列表 + 上次同步结果 |
| POST | `/api/sources` | 新增 Greenhouse / Lever 数据源 |
| POST | `/api/sync` | 全源或单源同步（`{"source_id": "gh:anthropic"}`） |
| GET | `/api/sync/status` / `/api/sync/logs` | 同步状态与日志 |
| GET | `/api/pipeline` | 投递看板 |
| POST | `/api/pipeline` | 创建 / 流转投递记录（非法状态迁移返回 400） |
| DELETE | `/api/pipeline/<job_uid>` | 移出看板 |
| GET | `/api/pipeline/export.md` | 导出 Markdown 表格 |
| GET | `/api/pipeline/export.csv` | 导出 CSV（UTF-8 BOM + 防公式注入） |
| GET | `/api/pipeline/backup.json` | 导出看板 JSON 备份 |
| POST | `/api/pipeline/restore` | 恢复备份（严格校验，任何一处不合规整体拒绝） |
| GET | `/api/wall` | 国内官方校招直达墙 |

安全约定：响应头带 `Content-Security-Policy: default-src 'self'`（无内联脚本 / 样式）、`X-Content-Type-Options: nosniff`；
前端所有接口数据都通过 `textContent` 写入 DOM，链接只接受 `http/https`；静态资源做了目录逃逸防护；
CSV 导出会中和 `=` `+` `-` `@` 开头的单元格，防止 Excel / Numbers 把备注当公式执行。
