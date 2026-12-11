/* Intern & NewGrad Radar 前端：原生 JS，零依赖，零 CDN。
   所有来自接口的文本都通过 textContent 写入 DOM，链接只允许 http/https，杜绝 XSS。 */

(function () {
  "use strict";

  var state = {
    meta: null,
    jobs: [],
    pipeline: [],
    pipelineUids: {},
    skills: null,
    mySkills: {},
    skillFilter: "",
    freshDays: "",
    hiddenMode: "exclude",
    hiddenCount: 0,
    loading: false,
    searchTimer: null,
    view: "radar",
    syncing: false,
    pollTimer: null,
    mode: "api",          // "api" = 本地 server.py；"snapshot" = 纯静态托管降级
    snapshot: null,
    snapshotGeneratedAt: "",
    jobByUid: {},
    localHidden: {},
    localPipeline: [],
  };

  var SVG_NS = "http://www.w3.org/2000/svg";
  var FUNNEL_STAGES = ["todo", "applied", "assessment", "interview", "offer"];
  var NEW_WINDOW_DAYS = 3;                 // 与 db.NEW_WINDOW_DAYS 保持一致
  var LS_HIDDEN = "radar-snapshot-hidden";
  var LS_PIPELINE = "radar-snapshot-pipeline";
  var LS_PRESETS = "radar-filter-presets";
  var SNAPSHOT_PATH = "./data/snapshot.json";
  var SNAPSHOT_READONLY = "静态快照模式不支持在线操作：数据由 GitHub Actions 每 12 小时自动更新";

  // 快捷视图：3 个内置高频组合 + 用户自存（localStorage），实时与快照模式共用
  var PRESET_KEYS = ["q", "direction", "job_type", "region", "company",
                     "since_days", "fresh_days", "hidden", "skill"];
  var MAX_CUSTOM_PRESETS = 8;
  var BUILTIN_PRESETS = [
    {
      id: "builtin:summer-ai-ml", builtin: true, view: "radar",
      label: "2027 暑期 AI/ML 实习",
      filters: { job_type: "intern_summer", direction: "ai_ml" },
    },
    {
      id: "builtin:fresh-swe-7d", builtin: true, view: "radar",
      label: "近 7 天新开 SWE 岗",
      filters: { direction: "backend", fresh_days: "7" },
    },
    {
      id: "builtin:cn-direct-wall", builtin: true, view: "wall",
      label: "国内大厂直达",
      filters: {},
    },
  ];

  // 与 db.py 的 CSV / 备份契约保持一致
  var CSV_FORMULA_PREFIXES = "=+-@\t\r";
  var BACKUP_VERSION = 1;
  var BACKUP_FIELD_LIMITS = {
    applied_date: 40, referral_code: 80, notes: 2000, next_interview: 40,
  };
  var MAX_BACKUP_ITEMS = 5000;
  var MAX_BACKUP_UID = 120;

  var $ = function (id) { return document.getElementById(id); };

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) { node.className = className; }
    if (text !== undefined && text !== null) { node.textContent = String(text); }
    return node;
  }

  function clear(node) {
    while (node.firstChild) { node.removeChild(node.firstChild); }
  }

  function safeUrl(value) {
    try {
      var parsed = new URL(String(value || ""), window.location.href);
      if (parsed.protocol === "http:" || parsed.protocol === "https:") { return parsed.href; }
    } catch (err) { /* 非法链接直接降级 */ }
    return "#";
  }

  function externalLink(label, url, className) {
    var link = el("a", className || "btn btn-small", label);
    link.href = safeUrl(url);
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    return link;
  }

  function toast(message, isError) {
    var node = $("toast");
    node.textContent = message;
    node.className = isError ? "toast is-error" : "toast";
    node.hidden = false;
    window.clearTimeout(node.dataset.timer);
    node.dataset.timer = String(window.setTimeout(function () { node.hidden = true; }, 4200));
  }

  function api(path, options) {
    if (state.mode === "snapshot") { return snapshotApi(path, options); }
    return fetch(path, options || {}).then(function (res) {
      return res.text().then(function (text) {
        var data = {};
        if (text) {
          try { data = JSON.parse(text); } catch (err) { data = { error: text }; }
        }
        if (!res.ok) { throw new Error(data.error || ("请求失败：" + res.status)); }
        return data;
      });
    });
  }

  function postJson(path, payload) {
    return api(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload || {}),
    });
  }

  /* ------------------------------------------------------------ 双模式探测 */

  function detectMode() {
    if (typeof window.fetch !== "function") { return Promise.resolve("snapshot"); }
    return fetch("/api/status", { headers: { Accept: "application/json" } })
      .then(function (res) {
        if (!res.ok) { return "snapshot"; }
        return res.json().then(function (data) {
          return data && data.ok && data.sync ? "api" : "snapshot";
        }, function () { return "snapshot"; });
      })
      .catch(function () { return "snapshot"; });
  }

  /* ------------------------------------------------------------ 静态快照模式 */

  function lsRead(key, fallback) {
    try {
      var raw = window.localStorage.getItem(key);
      if (!raw) { return fallback; }
      var parsed = JSON.parse(raw);
      return parsed === null || parsed === undefined ? fallback : parsed;
    } catch (err) { return fallback; }
  }

  function lsWrite(key, value) {
    try { window.localStorage.setItem(key, JSON.stringify(value)); }
    catch (err) { /* 隐私模式下写入失败时仅本次会话生效 */ }
  }

  function annotateFreshness(jobs) {
    var now = Date.now();
    jobs.forEach(function (job) {
      var stamp = job.posted_at;
      var basis = "posted";
      if (!stamp) { stamp = job.first_seen_at; basis = stamp ? "first_seen" : ""; }
      var days = null;
      if (stamp) {
        var parsed = Date.parse(stamp);
        if (isNaN(parsed)) { basis = ""; }
        else { days = Math.max(0, Math.floor((now - parsed) / 86400000)); }
      }
      job.fresh_days = days;
      job.fresh_basis = days === null ? "" : basis;
      job.is_new = days !== null && days <= NEW_WINDOW_DAYS;
    });
    return jobs;
  }

  function loadSnapshot() {
    return fetch(SNAPSHOT_PATH, { headers: { Accept: "application/json" } })
      .then(function (res) {
        if (!res.ok) { throw new Error("快照文件不存在（HTTP " + res.status + "）"); }
        return res.json();
      })
      .then(function (data) {
        if (!data || !Array.isArray(data.jobs)) { throw new Error("快照格式不正确"); }
        state.snapshot = data;
        state.snapshotGeneratedAt = data.generated_at || "";
        annotateFreshness(data.jobs);
        state.jobByUid = {};
        data.jobs.forEach(function (job) { state.jobByUid[job.uid] = job; });

        var stored = lsRead(LS_HIDDEN, []);
        state.localHidden = {};
        if (Array.isArray(stored)) {
          stored.forEach(function (uid) {
            if (state.jobByUid[String(uid)]) { state.localHidden[String(uid)] = true; }
          });
        }
        lsWrite(LS_HIDDEN, Object.keys(state.localHidden));

        var pipeline = lsRead(LS_PIPELINE, []);
        state.localPipeline = Array.isArray(pipeline) ? pipeline : [];
        return data;
      });
  }

  function snapshotStamp(iso) {
    var match = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})/.exec(String(iso || ""));
    return match ? (match[1] + " " + match[2] + " UTC") : "未知时间";
  }

  function renderSnapshotNote() {
    var note = $("snapshot-note");
    note.textContent = "静态快照模式 · 更新于 " + snapshotStamp(state.snapshotGeneratedAt);
    note.hidden = false;
  }

  function hiddenJobs() {
    return (state.snapshot.jobs || []).filter(function (job) { return state.localHidden[job.uid]; });
  }

  function snapshotMeta() {
    var base = state.snapshot.meta || {};
    return {
      total_jobs: base.total_jobs || state.snapshot.jobs.length,
      hidden_count: hiddenJobs().length,
      pipeline_count: state.localPipeline.length,
      facets: base.facets || {},
      labels: base.labels || {},
      sync: base.sync || { running: false },
    };
  }

  function snapshotJobs(params) {
    var hidden = params.get("hidden") || "exclude";
    var keyword = (params.get("q") || "").trim().toLowerCase();
    var direction = params.get("direction") || "";
    var jobType = params.get("job_type") || "";
    var region = params.get("region") || "";
    var company = params.get("company") || "";
    var skill = params.get("skill") || "";
    var sinceDays = parseInt(params.get("since_days") || "0", 10) || 0;
    var freshDays = parseInt(params.get("fresh_days") || "0", 10) || 0;
    var now = Date.now();
    var sinceCutoff = sinceDays ? now - sinceDays * 86400000 : 0;
    var freshCutoff = freshDays ? now - freshDays * 86400000 : 0;

    var jobs = state.snapshot.jobs.filter(function (job) {
      if (hidden === "only") { if (!state.localHidden[job.uid]) { return false; } }
      else if (hidden !== "all") { if (state.localHidden[job.uid]) { return false; } }
      if (keyword) {
        var haystack = [job.title, job.company, job.location, (job.tags || []).join(" ")]
          .join(" ").toLowerCase();
        if (haystack.indexOf(keyword) === -1) { return false; }
      }
      if (direction && job.direction !== direction) { return false; }
      if (jobType && job.job_type !== jobType) { return false; }
      if (region && job.region !== region) { return false; }
      if (company && job.company !== company) { return false; }
      if (sinceDays) {
        var posted = Date.parse(job.posted_at || "");
        if (!job.posted_at || isNaN(posted) || posted < sinceCutoff) { return false; }
      }
      if (freshDays) {
        var basis = job.posted_at || job.first_seen_at;
        var stamp = Date.parse(basis || "");
        if (!basis || isNaN(stamp) || stamp < freshCutoff) { return false; }
      }
      if (skill && (job.skills || []).indexOf(skill) === -1) { return false; }
      return true;
    });
    return { ok: true, count: jobs.length, jobs: jobs };
  }

  function pipelineTransitions(status) {
    var map = labels().transitions || {};
    return map[status] || [];
  }

  function canTransition(current, next) {
    if (!next) { return false; }
    if (current === null) {
      return (labels().initial_statuses || []).indexOf(next) !== -1;
    }
    if (current === next) { return true; }
    return pipelineTransitions(current).indexOf(next) !== -1;
  }

  function saveLocalPipeline(payload) {
    var uid = String(payload.job_uid || "");
    var job = state.jobByUid[uid];
    if (!job) { throw new Error("岗位不存在: " + uid); }
    var statuses = labels().pipeline_statuses || [];
    var status = String(payload.status || "");
    if (statuses.indexOf(status) === -1) { throw new Error("非法状态: " + status); }
    var existing = null;
    state.localPipeline.forEach(function (item) {
      if (item.job_uid === uid) { existing = item; }
    });
    var current = existing ? existing.status : null;
    if (!canTransition(current, status)) {
      throw new Error("非法状态迁移: " + (current || "(新建)") + " -> " + status);
    }
    var entry = {
      job_uid: uid,
      status: status,
      status_label: statusLabel(status),
      allowed_next: pipelineTransitions(status),
      applied_date: String(payload.applied_date || ""),
      referral_code: String(payload.referral_code || ""),
      notes: String(payload.notes || ""),
      next_interview: String(payload.next_interview || ""),
      updated_at: new Date().toISOString().replace(/\.\d{3}Z$/, "Z"),
      company: job.company, title: job.title, location: job.location, url: job.url,
      job_type: job.job_type, direction: job.direction, region: job.region,
      source_label: job.source_label, is_manual: !!job.is_manual,
    };
    state.localPipeline = state.localPipeline
      .filter(function (item) { return item.job_uid !== uid; })
      .concat([entry]);
    lsWrite(LS_PIPELINE, state.localPipeline);
    return entry;
  }

  function snapshotApi(path, options) {
    var method = String((options && options.method) || "GET").toUpperCase();
    var url = new URL(path, window.location.href);
    var route = url.pathname;
    var params = url.searchParams;
    var body = {};
    if (options && options.body) {
      try { body = JSON.parse(options.body); } catch (err) { body = {}; }
    }
    try {
      if (method === "GET") {
        if (route === "/api/meta") { return Promise.resolve(snapshotMeta()); }
        if (route === "/api/jobs") { return Promise.resolve(snapshotJobs(params)); }
        if (route === "/api/jobs/hidden") {
          var hidden = hiddenJobs();
          return Promise.resolve({ ok: true, count: hidden.length, jobs: hidden });
        }
        if (route === "/api/analytics/skills") {
          return Promise.resolve(state.snapshot.skills || { total_jobs: 0, skills: [], directions: [] });
        }
        if (route === "/api/sources") {
          return Promise.resolve({ ok: true, sources: state.snapshot.sources || [], defaults: {} });
        }
        if (route === "/api/sync/logs") { return Promise.resolve({ ok: true, logs: [] }); }
        if (route === "/api/sync/status") { return Promise.resolve({ ok: true, sync: { running: false } }); }
        if (route === "/api/wall") {
          return Promise.resolve({ ok: true, wall: state.snapshot.direct_wall || { groups: [] } });
        }
        if (route === "/api/pipeline") {
          return Promise.resolve({
            ok: true, count: state.localPipeline.length, items: state.localPipeline,
          });
        }
      } else if (method === "POST") {
        if (route === "/api/jobs/hide") {
          var hideUid = String(body.job_uid || "");
          if (!state.jobByUid[hideUid]) { throw new Error("岗位不存在: " + hideUid); }
          var changed = !state.localHidden[hideUid];
          state.localHidden[hideUid] = true;
          lsWrite(LS_HIDDEN, Object.keys(state.localHidden));
          return Promise.resolve({
            ok: true, hidden: hideUid, changed: changed, hidden_count: hiddenJobs().length,
          });
        }
        if (route === "/api/pipeline") {
          return Promise.resolve({ ok: true, item: saveLocalPipeline(body) });
        }
      } else if (method === "DELETE") {
        if (route.indexOf("/api/jobs/hide/") === 0) {
          var restoreUid = decodeURIComponent(route.slice("/api/jobs/hide/".length));
          if (!state.localHidden[restoreUid]) { throw new Error("该岗位未被屏蔽"); }
          delete state.localHidden[restoreUid];
          lsWrite(LS_HIDDEN, Object.keys(state.localHidden));
          return Promise.resolve({ ok: true, restored: restoreUid, hidden_count: hiddenJobs().length });
        }
        if (route.indexOf("/api/pipeline/") === 0) {
          var removeUid = decodeURIComponent(route.slice("/api/pipeline/".length));
          var before = state.localPipeline.length;
          state.localPipeline = state.localPipeline.filter(function (item) {
            return item.job_uid !== removeUid;
          });
          if (state.localPipeline.length === before) { throw new Error("看板中无此记录"); }
          lsWrite(LS_PIPELINE, state.localPipeline);
          return Promise.resolve({ ok: true, removed: removeUid });
        }
      }
      return Promise.reject(new Error(SNAPSHOT_READONLY));
    } catch (err) {
      return Promise.reject(err);
    }
  }

  function snapshotExportMarkdown() {
    var order = {};
    (labels().pipeline_statuses || []).forEach(function (status, index) { order[status] = index; });
    var items = state.localPipeline.slice().sort(function (left, right) {
      var byStatus = (order[left.status] === undefined ? 99 : order[left.status])
        - (order[right.status] === undefined ? 99 : order[right.status]);
      if (byStatus !== 0) { return byStatus; }
      return String(left.company || "").localeCompare(String(right.company || ""));
    });
    function cell(value) {
      return String(value === null || value === undefined ? "" : value)
        .replace(/\|/g, "\\|").replace(/\s*\n\s*/g, " ").trim();
    }
    var lines = [
      "# 投递追踪看板", "",
      "> 导出时间：" + new Date().toISOString().replace(/\.\d{3}Z$/, "Z")
        + " · 共 " + items.length + " 条记录", "",
      "| 公司 | 岗位 | 地点 | 状态 | 投递日期 | 内推码 | 下次面试 | 备注 | 申请链接 |",
      "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ];
    items.forEach(function (item) {
      lines.push("| " + [
        cell(item.company), cell(item.title), cell(item.location), cell(item.status_label),
        cell(item.applied_date), cell(item.referral_code), cell(item.next_interview),
        cell(item.notes), "[投递](" + (item.url || "") + ")",
      ].join(" | ") + " |");
    });
    if (!items.length) { lines.push("| - | - | - | - | - | - | - | - | - |"); }
    lines.push("");
    return lines.join("\n");
  }

  function downloadBlob(text, filename, mime) {
    var blob = new Blob([text], { type: mime });
    var href = URL.createObjectURL(blob);
    var link = document.createElement("a");
    link.href = href;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    window.setTimeout(function () { URL.revokeObjectURL(href); }, 1000);
  }

  function exportPipeline() {
    downloadBlob(
      snapshotExportMarkdown(), "intern-radar-pipeline.md", "text/markdown;charset=utf-8"
    );
  }

  /* ------------------------------------------------------------ CSV 导出 / JSON 备份恢复 */

  function sortedPipelineItems(items) {
    var order = {};
    (labels().pipeline_statuses || []).forEach(function (status, index) { order[status] = index; });
    return (items || []).slice().sort(function (left, right) {
      var byStatus = (order[left.status] === undefined ? 99 : order[left.status])
        - (order[right.status] === undefined ? 99 : order[right.status]);
      if (byStatus !== 0) { return byStatus; }
      return String(left.company || "").localeCompare(String(right.company || ""));
    });
  }

  function csvCell(value) {
    var text = value === null || value === undefined ? "" : String(value);
    text = text.replace(/\r\n?/g, "\n");
    var stripped = text.replace(/^\s+/, "");
    if (stripped && CSV_FORMULA_PREFIXES.indexOf(stripped.charAt(0)) !== -1) {
      text = "'" + text;  // Excel / Numbers 会把 = + - @ 开头当公式执行
    }
    if (/[",\n]/.test(text)) { text = '"' + text.replace(/"/g, '""') + '"'; }
    return text;
  }

  var CSV_COLUMNS = [
    ["company", "公司"], ["title", "岗位"], ["location", "地点"], ["status_label", "状态"],
    ["applied_date", "投递日期"], ["referral_code", "内推码"], ["next_interview", "下次面试"],
    ["notes", "备注"], ["url", "申请链接"], ["updated_at", "更新时间"],
  ];

  function pipelineCsv(items) {
    var rows = [CSV_COLUMNS.map(function (column) { return column[1]; }).join(",")];
    sortedPipelineItems(items).forEach(function (item) {
      rows.push(CSV_COLUMNS.map(function (column) {
        return csvCell(item[column[0]]);
      }).join(","));
    });
    return "\ufeff" + rows.join("\r\n") + "\r\n";  // BOM 防 Excel 中文乱码
  }

  function exportPipelineCsv() {
    downloadBlob(pipelineCsv(state.pipeline), "intern-radar-pipeline.csv", "text/csv;charset=utf-8");
  }

  function pipelineBackup(items) {
    return {
      version: BACKUP_VERSION,
      exported_at: new Date().toISOString().replace(/\.\d{3}Z$/, "Z"),
      items: (items || []).map(function (item) {
        return {
          job_uid: item.job_uid,
          status: item.status,
          applied_date: item.applied_date || "",
          referral_code: item.referral_code || "",
          notes: item.notes || "",
          next_interview: item.next_interview || "",
          updated_at: item.updated_at || "",
          job: {
            company: item.company || "", title: item.title || "", location: item.location || "",
            url: item.url || "", job_type: item.job_type || "", direction: item.direction || "",
            region: item.region || "", source_label: item.source_label || "",
            is_manual: !!item.is_manual,
          },
        };
      }),
    };
  }

  function exportBackup() {
    downloadBlob(
      JSON.stringify(pipelineBackup(state.pipeline), null, 2) + "\n",
      "intern-radar-pipeline-backup.json",
      "application/json;charset=utf-8"
    );
  }

  function validateBackup(payload) {
    if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
      throw new Error("备份内容必须是 JSON 对象");
    }
    if (payload.version !== BACKUP_VERSION) {
      throw new Error("不支持的备份版本：" + String(payload.version));
    }
    if (!Array.isArray(payload.items)) { throw new Error("备份内容缺少 items 数组"); }
    if (payload.items.length > MAX_BACKUP_ITEMS) {
      throw new Error("备份条目过多（上限 " + MAX_BACKUP_ITEMS + "）");
    }
    var statuses = labels().pipeline_statuses || [];
    var seen = {};
    return payload.items.map(function (item, index) {
      var where = "items[" + index + "]";
      if (!item || typeof item !== "object" || Array.isArray(item)) {
        throw new Error(where + " 必须是对象");
      }
      if (typeof item.job_uid !== "string" || !item.job_uid.trim()) {
        throw new Error(where + ".job_uid 缺失");
      }
      var uid = item.job_uid.trim();
      if (uid.length > MAX_BACKUP_UID) {
        throw new Error(where + ".job_uid 超过 " + MAX_BACKUP_UID + " 字符");
      }
      if (seen[uid]) { throw new Error(where + ".job_uid 重复：" + uid); }
      seen[uid] = true;
      if (typeof item.status !== "string" || statuses.indexOf(item.status) === -1) {
        throw new Error(where + ".status 非法：" + String(item.status));
      }
      var record = { job_uid: uid, status: item.status };
      Object.keys(BACKUP_FIELD_LIMITS).forEach(function (field) {
        var value = item[field] === undefined || item[field] === null ? "" : item[field];
        if (typeof value !== "string") { throw new Error(where + "." + field + " 必须是字符串"); }
        if (value.length > BACKUP_FIELD_LIMITS[field]) {
          throw new Error(where + "." + field + " 超过 " + BACKUP_FIELD_LIMITS[field] + " 字符");
        }
        record[field] = value;
      });
      if (item.job && typeof item.job === "object" && !Array.isArray(item.job)) {
        record.job = item.job;
      }
      return record;
    });
  }

  function restoreBackup(payload) {
    var records = validateBackup(payload);
    if (state.mode !== "snapshot") {
      return postJson("/api/pipeline/restore", {
        version: BACKUP_VERSION, items: records,
      });
    }
    var restored = 0;
    var skipped = [];
    var next = state.localPipeline.slice();
    records.forEach(function (record) {
      var job = state.jobByUid[record.job_uid] || record.job;
      if (!job || !job.title || !job.company) { skipped.push(record.job_uid); return; }
      var entry = {
        job_uid: record.job_uid,
        status: record.status,
        status_label: statusLabel(record.status),
        allowed_next: pipelineTransitions(record.status),
        applied_date: record.applied_date,
        referral_code: record.referral_code,
        notes: record.notes,
        next_interview: record.next_interview,
        updated_at: new Date().toISOString().replace(/\.\d{3}Z$/, "Z"),
        company: job.company, title: job.title, location: job.location || "", url: job.url || "",
        job_type: job.job_type || "", direction: job.direction || "", region: job.region || "",
        source_label: job.source_label || "", is_manual: !!job.is_manual,
      };
      next = next.filter(function (item) { return item.job_uid !== record.job_uid; });
      next.push(entry);
      restored += 1;
    });
    state.localPipeline = next;
    lsWrite(LS_PIPELINE, state.localPipeline);
    return Promise.resolve({ ok: true, restored: restored, skipped: skipped });
  }

  function readFileText(file) {
    return new Promise(function (resolve, reject) {
      var reader = new FileReader();
      reader.onload = function () { resolve(String(reader.result || "")); };
      reader.onerror = function () { reject(new Error("读取文件失败")); };
      reader.readAsText(file, "utf-8");
    });
  }

  function handleRestoreFile(file) {
    if (!file) { return; }
    readFileText(file).then(function (text) {
      var payload;
      try { payload = JSON.parse(text); }
      catch (err) { throw new Error("不是合法的 JSON 文件"); }
      return restoreBackup(payload);
    }).then(function (result) {
      var skipped = (result.skipped || []).length;
      toast("已恢复 " + result.restored + " 条投递记录"
        + (skipped ? "，跳过 " + skipped + " 条（本机库没有该岗位）" : ""));
      return refreshPipeline();
    }).catch(function (err) {
      toast("恢复失败：" + err.message, true);
    });
  }

  function initPipelineTransfer() {
    $("btn-export-csv").addEventListener("click", function (event) {
      if (state.mode !== "snapshot") { return; }  // API 模式直接下载服务端 CSV
      event.preventDefault();
      exportPipelineCsv();
    });
    $("btn-backup").addEventListener("click", function (event) {
      if (state.mode !== "snapshot") { return; }
      event.preventDefault();
      exportBackup();
    });
    $("btn-restore").addEventListener("click", function () { $("restore-input").click(); });
    $("restore-input").addEventListener("change", function () {
      var file = $("restore-input").files && $("restore-input").files[0];
      $("restore-input").value = "";
      handleRestoreFile(file);
    });
  }

  function labels() {
    return (state.meta && state.meta.labels) || {};
  }

  function jobTypeLabel(value) {
    var map = labels().job_types || {};
    return map[value] || value || "";
  }

  function directionLabel(value) {
    var map = labels().directions || {};
    return map[value] || value || "";
  }

  function statusLabel(value) {
    var map = labels().statuses || {};
    return map[value] || value || "";
  }

  function relativeTime(iso) {
    if (!iso) { return "发布时间未知"; }
    var then = Date.parse(iso);
    if (isNaN(then)) { return "发布时间未知"; }
    var diff = Math.max(0, Math.round((Date.now() - then) / 1000));
    if (diff < 3600) { return Math.max(1, Math.round(diff / 60)) + " 分钟前"; }
    if (diff < 86400) { return Math.round(diff / 3600) + " 小时前"; }
    return Math.round(diff / 86400) + " 天前";
  }

  /* ------------------------------------------------------------ 主题 */

  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    $("btn-theme").textContent = theme === "dark" ? "浅色" : "深色";
    try { window.localStorage.setItem("radar-theme", theme); } catch (err) { /* 忽略 */ }
  }

  function initTheme() {
    var stored = null;
    try { stored = window.localStorage.getItem("radar-theme"); } catch (err) { stored = null; }
    applyTheme(stored === "dark" ? "dark" : "light");
    $("btn-theme").addEventListener("click", function () {
      var current = document.documentElement.getAttribute("data-theme");
      applyTheme(current === "dark" ? "light" : "dark");
    });
  }

  /* ------------------------------------------------------------ 筛选器 */

  function fillSelect(select, options, placeholder) {
    var previous = select.value;
    clear(select);
    if (placeholder !== null && placeholder !== undefined) {
      var blank = el("option", "", placeholder);
      blank.value = "";
      select.appendChild(blank);
    }
    options.forEach(function (opt) {
      var node = el("option", "", opt.label);
      node.value = opt.value;
      select.appendChild(node);
    });
    if (previous) { select.value = previous; }
    if (!select.value && options.length && placeholder === null) { select.value = options[0].value; }
  }

  function buildFilterOptions() {
    var facets = (state.meta && state.meta.facets) || {};
    var labelMaps = labels();

    fillSelect($("f-direction"), (facets.directions || []).map(function (row) {
      return { value: row.value, label: directionLabel(row.value) + "（" + row.count + "）" };
    }), "全部方向");

    fillSelect($("f-job_type"), (facets.job_types || []).map(function (row) {
      return { value: row.value, label: jobTypeLabel(row.value) + "（" + row.count + "）" };
    }), "全部类型");

    fillSelect($("f-region"), (facets.regions || []).map(function (row) {
      return { value: row.value, label: row.value + "（" + row.count + "）" };
    }), "全部地区");

    fillSelect($("f-company"), (facets.companies || []).map(function (row) {
      return { value: row.value, label: row.value + "（" + row.count + "）" };
    }), "全部公司");

    var types = Object.keys(labelMaps.job_types || {}).map(function (key) {
      return { value: key, label: labelMaps.job_types[key] };
    });
    fillSelect($("m-job_type"), types, null);

    var directions = Object.keys(labelMaps.directions || {}).map(function (key) {
      return { value: key, label: labelMaps.directions[key] };
    });
    fillSelect($("m-direction"), directions, null);
  }

  function currentFilters() {
    return {
      q: $("f-q").value.trim(),
      direction: $("f-direction").value,
      job_type: $("f-job_type").value,
      region: $("f-region").value,
      company: $("f-company").value,
      since_days: $("f-since").value,
      fresh_days: state.freshDays,
      hidden: state.hiddenMode,
      skill: state.skillFilter,
      limit: "240",
    };
  }

  function buildQuery(filters) {
    var params = new URLSearchParams();
    Object.keys(filters).forEach(function (key) {
      if (filters[key]) { params.set(key, filters[key]); }
    });
    return params.toString();
  }

  /* ------------------------------------------------------------ 快捷视图（Saved Filter Presets） */

  function sanitizeFilters(filters) {
    var clean = {};
    PRESET_KEYS.forEach(function (key) {
      var value = filters ? filters[key] : "";
      if (typeof value !== "string" || !value) { return; }
      if (key === "hidden" && value === "exclude") { return; }  // 默认值不存
      clean[key] = value;
    });
    return clean;
  }

  function loadCustomPresets() {
    var stored = lsRead(LS_PRESETS, []);
    if (!Array.isArray(stored)) { return []; }
    return stored.filter(function (item) {
      return !!item && typeof item === "object" && typeof item.id === "string"
        && typeof item.label === "string" && !!item.filters
        && typeof item.filters === "object" && !Array.isArray(item.filters);
    }).slice(0, MAX_CUSTOM_PRESETS).map(function (item) {
      return {
        id: item.id, builtin: false, view: "radar",
        label: item.label, filters: sanitizeFilters(item.filters),
      };
    });
  }

  function presetSignature(filters) {
    return PRESET_KEYS.map(function (key) {
      return key + "=" + (filters[key] || "");
    }).join("&");
  }

  function describeFilters(filters) {
    var parts = [];
    if (filters.q) { parts.push("关键词 " + filters.q); }
    if (filters.direction) { parts.push(directionLabel(filters.direction)); }
    if (filters.job_type) { parts.push(jobTypeLabel(filters.job_type)); }
    if (filters.region) { parts.push(filters.region); }
    if (filters.company) { parts.push(filters.company); }
    if (filters.since_days) { parts.push(filters.since_days + " 天内发布"); }
    if (filters.fresh_days) { parts.push(filters.fresh_days + " 天内新岗"); }
    if (filters.skill) { parts.push("技能 " + skillLabel(filters.skill)); }
    if (filters.hidden === "only") { parts.push("已隐藏岗位"); }
    return parts.join(" · ") || "全部岗位";
  }

  function setSelectValue(select, value, labelFor) {
    if (!value) { select.value = ""; return; }
    var exists = Array.prototype.some.call(select.options, function (option) {
      return option.value === value;
    });
    if (!exists) {  // 空库 / 新快照里还没有该选项时补一个，保证预设始终能选中
      var option = el("option", "", labelFor(value));
      option.value = value;
      select.appendChild(option);
    }
    select.value = value;
  }

  function applyPreset(preset) {
    var filters = sanitizeFilters(preset.filters);
    $("f-q").value = filters.q || "";
    setSelectValue($("f-direction"), filters.direction || "", directionLabel);
    setSelectValue($("f-job_type"), filters.job_type || "", jobTypeLabel);
    setSelectValue($("f-region"), filters.region || "", function (value) { return value; });
    setSelectValue($("f-company"), filters.company || "", function (value) { return value; });
    setSelectValue($("f-since"), filters.since_days || "", function (value) { return value; });
    state.freshDays = filters.fresh_days || "";
    state.skillFilter = filters.skill || "";
    state.hiddenMode = filters.hidden === "only" ? "only" : "exclude";
    renderSkillChip();
    renderChips();
    if (preset.view && preset.view !== "radar") { switchView(preset.view); return; }
    switchView("radar");
    loadJobs();
  }

  function saveCurrentPreset() {
    var filters = sanitizeFilters(currentFilters());
    if (!Object.keys(filters).length) {
      toast("当前没有筛选条件可保存", true);
      return;
    }
    var presets = loadCustomPresets();
    var signature = presetSignature(filters);
    if (presets.some(function (item) { return presetSignature(item.filters) === signature; })) {
      toast("这个筛选组合已经保存过了");
      return;
    }
    if (presets.length >= MAX_CUSTOM_PRESETS) {
      toast("最多保存 " + MAX_CUSTOM_PRESETS + " 个自定义视图，请先删除一个", true);
      return;
    }
    var label = describeFilters(filters);
    presets.push({
      id: "custom:" + new Date().getTime(), builtin: false, view: "radar",
      label: label, filters: filters,
    });
    lsWrite(LS_PRESETS, presets);
    renderPresets();
    toast("已保存快捷视图：" + label);
  }

  function deletePreset(id) {
    lsWrite(LS_PRESETS, loadCustomPresets().filter(function (item) { return item.id !== id; }));
    renderPresets();
    toast("已删除自定义视图");
  }

  function renderPresets() {
    var box = $("presets");
    clear(box);
    BUILTIN_PRESETS.concat(loadCustomPresets()).forEach(function (preset) {
      var wrap = el("span", preset.builtin ? "preset" : "preset preset-custom");
      var button = el("button", "chip", preset.label);
      button.type = "button";
      button.title = preset.builtin
        ? "内置快捷视图：" + describeFilters(preset.filters)
        : describeFilters(preset.filters);
      button.addEventListener("click", function () { applyPreset(preset); });
      wrap.appendChild(button);
      if (!preset.builtin) {
        var remove = el("button", "preset-remove", "×");
        remove.type = "button";
        remove.title = "删除这个自定义视图";
        remove.setAttribute("aria-label", "删除快捷视图 " + preset.label);
        remove.addEventListener("click", function () { deletePreset(preset.id); });
        wrap.appendChild(remove);
      }
      box.appendChild(wrap);
    });
  }

  function initPresets() {
    renderPresets();
    $("btn-preset-save").addEventListener("click", saveCurrentPreset);
  }

  /* ------------------------------------------------------------ 岗位列表 */

  function freshnessBadge(job) {
    if (job.fresh_days === null || job.fresh_days === undefined) { return null; }
    var basis = job.fresh_basis === "first_seen" ? "首次入库时间" : "源站发布时间";
    var badge = el(
      "span",
      job.is_new ? "badge badge-new" : "badge badge-age",
      job.is_new ? "NEW" : (job.fresh_days === 0 ? "今天" : job.fresh_days + " 天前")
    );
    badge.title = basis + "：" + (job.posted_at || job.first_seen_at || "");
    return badge;
  }

  function jobCard(job) {
    var card = el("article", "card");
    var status = state.pipelineUids[job.uid];

    var head = el("div", "card-head");
    head.appendChild(el("span", "company", job.company));
    var badges = el("span", "card-badges");
    if (status) {
      card.className += " card-status-" + status;
      badges.appendChild(el("span", "badge badge-status", statusLabel(status)));
    }
    var fresh = freshnessBadge(job);
    if (fresh) { badges.appendChild(fresh); }
    badges.appendChild(el(
      "span",
      job.is_manual ? "badge badge-manual" : "badge badge-source",
      job.source_label
    ));
    head.appendChild(badges);
    card.appendChild(head);

    card.appendChild(el("h3", "title", job.title));

    var metaText = (job.location || "地点未知") + " · " + relativeTime(job.posted_at);
    if (job.deadline) { metaText += " · 截止 " + job.deadline.slice(0, 10); }
    card.appendChild(el("p", "meta", metaText));

    var tags = el("div", "tags");
    tags.appendChild(el("span", "tag tag-type", jobTypeLabel(job.job_type)));
    tags.appendChild(el("span", "tag tag-region", job.region));
    (job.tags || []).forEach(function (tag) {
      tags.appendChild(el("span", "tag", tag));
    });
    card.appendChild(tags);

    var actions = el("div", "card-actions");
    actions.appendChild(externalLink("去官网投递", job.url, "btn btn-small btn-blue"));
    if (state.hiddenMode === "only") {
      var restoreBtn = el("button", "btn btn-small btn-mint", "恢复显示");
      restoreBtn.type = "button";
      restoreBtn.addEventListener("click", function () { restoreJob(job); });
      actions.appendChild(restoreBtn);
    } else {
      var inPipeline = !!state.pipelineUids[job.uid];
      var addBtn = el("button", "btn btn-small btn-yellow", inPipeline ? "已在看板" : "加入投递看板");
      addBtn.type = "button";
      addBtn.disabled = inPipeline;
      addBtn.addEventListener("click", function () { addToPipeline(job.uid); });
      actions.appendChild(addBtn);

      var hideBtn = el("button", "btn btn-small btn-ghost", "屏蔽");
      hideBtn.type = "button";
      hideBtn.title = "不感兴趣：存入本地库，可在筛选条一键查看 / 恢复";
      hideBtn.addEventListener("click", function () { hideJob(job); });
      actions.appendChild(hideBtn);
    }
    card.appendChild(actions);

    return card;
  }

  function hideJob(job) {
    postJson("/api/jobs/hide", { job_uid: job.uid }).then(function (data) {
      state.hiddenCount = data.hidden_count;
      state.jobs = state.jobs.filter(function (item) { return item.uid !== job.uid; });
      renderJobs();
      renderChips();
      toast("已屏蔽「" + job.title + "」，可在筛选条「查看已隐藏岗位」恢复");
    }).catch(function (err) {
      toast("屏蔽失败：" + err.message, true);
    });
  }

  function restoreJob(job) {
    api("/api/jobs/hide/" + encodeURIComponent(job.uid), { method: "DELETE" }).then(function (data) {
      state.hiddenCount = data.hidden_count;
      state.jobs = state.jobs.filter(function (item) { return item.uid !== job.uid; });
      renderJobs();
      renderChips();
      toast("已恢复显示");
    }).catch(function (err) {
      toast("恢复失败：" + err.message, true);
    });
  }

  function renderJobs() {
    var list = $("jobs");
    clear(list);
    var jobs = state.jobs;
    if (state.hiddenMode === "only") {
      $("result-count").textContent = "已隐藏 " + jobs.length + " 个岗位";
    } else {
      $("result-count").textContent = "共 " + jobs.length + " 个岗位（库内总量 "
        + ((state.meta && state.meta.total_jobs) || 0) + "）";
    }
    if (!jobs.length) {
      $("jobs-empty").hidden = false;
      $("jobs-empty").textContent = state.hiddenMode === "only"
        ? "还没有屏蔽任何岗位。在岗位卡片上点「屏蔽」即可把不感兴趣的岗位收起来。"
        : "没有符合条件的岗位。可放宽筛选，或到「数据源与同步」页点「立即全源刷新」。";
      return;
    }
    $("jobs-empty").hidden = true;
    jobs.forEach(function (job) { list.appendChild(jobCard(job)); });
  }

  function setLoading(flag) {
    state.loading = flag;
    $("jobs").classList.toggle("is-loading", flag);
    if (flag) { $("result-count").textContent = "筛选中…"; }
  }

  function loadJobs() {
    var query = buildQuery(currentFilters());
    setLoading(true);
    return api("/api/jobs?" + query).then(function (data) {
      state.jobs = data.jobs || [];
      setLoading(false);
      renderJobs();
      renderActiveFilters();
    }).catch(function (err) {
      setLoading(false);
      renderJobs();
      toast("加载岗位失败：" + err.message, true);
    });
  }

  /* ------------------------------------------------------------ 筛选芯片与反馈 */

  function renderChips() {
    Array.prototype.forEach.call(document.querySelectorAll("[data-fresh]"), function (chip) {
      chip.classList.toggle("is-active", chip.dataset.fresh === state.freshDays);
      chip.setAttribute("aria-pressed", chip.dataset.fresh === state.freshDays ? "true" : "false");
    });
    var hiddenBtn = $("btn-hidden");
    var active = state.hiddenMode === "only";
    hiddenBtn.classList.toggle("is-active", active);
    hiddenBtn.setAttribute("aria-pressed", active ? "true" : "false");
    hiddenBtn.textContent = active
      ? "返回岗位列表"
      : ("查看已隐藏岗位（" + state.hiddenCount + "）");
  }

  function renderActiveFilters() {
    var box = $("active-filters");
    clear(box);
    var items = [];
    var keyword = $("f-q").value.trim();
    if (keyword) {
      items.push({ label: "关键词：" + keyword, clear: function () { $("f-q").value = ""; } });
    }
    [
      ["f-direction", "方向"], ["f-job_type", "类型"], ["f-region", "地区"],
      ["f-company", "公司"], ["f-since", "发布"],
    ].forEach(function (pair) {
      var select = $(pair[0]);
      if (select.value) {
        items.push({
          label: pair[1] + "：" + select.options[select.selectedIndex].text,
          clear: function () { select.value = ""; },
        });
      }
    });
    if (state.skillFilter) {
      items.push({ label: "技能：" + skillLabel(state.skillFilter), clear: clearSkillFilter });
    }
    if (state.freshDays) {
      items.push({
        label: "仅看 " + state.freshDays + " 天内新岗",
        clear: function () { state.freshDays = ""; renderChips(); },
      });
    }
    if (state.hiddenMode === "only") {
      items.push({
        label: "已隐藏岗位",
        clear: function () { state.hiddenMode = "exclude"; renderChips(); },
      });
    }
    if (!items.length) { box.hidden = true; return; }

    box.hidden = false;
    items.forEach(function (item) {
      var chip = el("button", "active-chip");
      chip.type = "button";
      chip.appendChild(el("span", "", item.label));
      chip.appendChild(el("span", "active-chip-x", "×"));
      chip.title = "点击移除该筛选条件";
      chip.addEventListener("click", function () {
        item.clear();
        loadJobs();
      });
      box.appendChild(chip);
    });
    var clearAll = el("button", "btn btn-small btn-ghost", "清空全部筛选");
    clearAll.type = "button";
    clearAll.addEventListener("click", resetFilters);
    box.appendChild(clearAll);
  }

  function resetFilters() {
    $("filters").reset();
    state.skillFilter = "";
    state.freshDays = "";
    state.hiddenMode = "exclude";
    renderSkillChip();
    renderChips();
    loadJobs();
  }

  function initShortcuts() {
    document.addEventListener("keydown", function (event) {
      var target = event.target;
      var tag = target && target.tagName ? target.tagName.toLowerCase() : "";
      var typing = tag === "input" || tag === "textarea" || tag === "select"
        || (target && target.isContentEditable);
      if (event.key === "/" && !typing && !event.ctrlKey && !event.metaKey && !event.altKey) {
        event.preventDefault();
        switchView("radar");
        $("f-q").focus();
        $("f-q").select();
        return;
      }
      if (event.key === "Escape") {
        var help = $("help-dialog");
        if (help.open) { help.close(); return; }
        var dialog = $("manual-dialog");
        if (dialog.open) { dialog.close(); return; }
        if ($("f-q").value) {
          $("f-q").value = "";
          loadJobs();
        }
      }
    });
  }

  function initChips() {
    Array.prototype.forEach.call(document.querySelectorAll("[data-fresh]"), function (chip) {
      chip.addEventListener("click", function () {
        state.freshDays = state.freshDays === chip.dataset.fresh ? "" : chip.dataset.fresh;
        renderChips();
        loadJobs();
      });
    });
    $("btn-hidden").addEventListener("click", function () {
      state.hiddenMode = state.hiddenMode === "only" ? "exclude" : "only";
      renderChips();
      loadJobs();
    });
    renderChips();
  }

  /* ------------------------------------------------------------ 投递看板 */

  function addToPipeline(uid) {
    postJson("/api/pipeline", { job_uid: uid, status: "todo" }).then(function () {
      toast("已加入投递看板");
      return refreshPipeline();
    }).catch(function (err) {
      toast("加入看板失败：" + err.message, true);
    });
  }

  function pipelineForm(item) {
    var form = el("form", "pipe-form");
    form.addEventListener("submit", function (event) { event.preventDefault(); });

    var statusLabelNode = el("label", "", "状态");
    var statusSelect = el("select");
    var options = [item.status].concat(item.allowed_next || []);
    options.forEach(function (value) {
      var option = el("option", "", statusLabel(value));
      option.value = value;
      statusSelect.appendChild(option);
    });
    statusSelect.value = item.status;
    statusLabelNode.appendChild(statusSelect);
    form.appendChild(statusLabelNode);

    function textField(labelText, value, type, maxLength) {
      var wrapper = el("label", "", labelText);
      var input = type === "textarea" ? el("textarea") : el("input");
      if (type !== "textarea") { input.type = type; }
      input.value = value || "";
      if (maxLength) { input.maxLength = maxLength; }
      wrapper.appendChild(input);
      form.appendChild(wrapper);
      return input;
    }

    var applied = textField("投递日期", item.applied_date, "date", 40);
    var referral = textField("内推码", item.referral_code, "text", 80);
    var interview = textField("下次面试时间", item.next_interview, "datetime-local", 40);
    var notes = textField("备注", item.notes, "textarea", 2000);

    var actions = el("div", "pipe-actions");
    var save = el("button", "btn btn-small btn-blue", "保存");
    save.type = "submit";
    actions.appendChild(save);

    var remove = el("button", "btn btn-small btn-ghost", "移出看板");
    remove.type = "button";
    remove.addEventListener("click", function () {
      api("/api/pipeline/" + encodeURIComponent(item.job_uid), { method: "DELETE" })
        .then(function () {
          toast("已移出看板");
          return refreshPipeline();
        })
        .catch(function (err) { toast("移除失败：" + err.message, true); });
    });
    actions.appendChild(remove);
    form.appendChild(actions);

    form.addEventListener("submit", function () {
      postJson("/api/pipeline", {
        job_uid: item.job_uid,
        status: statusSelect.value,
        applied_date: applied.value,
        referral_code: referral.value,
        notes: notes.value,
        next_interview: interview.value,
      }).then(function () {
        toast("已保存");
        return refreshPipeline();
      }).catch(function (err) { toast("保存失败：" + err.message, true); });
    });

    return form;
  }

  function pipelineCard(item) {
    var card = el("div", "pipe-card");
    card.appendChild(el("p", "pipe-title", item.title));
    card.appendChild(el("p", "pipe-meta", item.company + " · " + (item.location || "地点未知")));
    if (item.applied_date) { card.appendChild(el("p", "pipe-meta", "投递日期：" + item.applied_date)); }
    if (item.next_interview) { card.appendChild(el("p", "pipe-meta", "下次面试：" + item.next_interview)); }
    if (item.referral_code) { card.appendChild(el("p", "pipe-meta", "内推码：" + item.referral_code)); }
    if (item.notes) { card.appendChild(el("p", "pipe-meta", "备注：" + item.notes)); }

    var details = el("details", "pipe-edit");
    details.appendChild(el("summary", "", "编辑 / 流转状态"));
    details.appendChild(pipelineForm(item));
    card.appendChild(details);

    card.appendChild(externalLink("去官网投递", item.url, "btn btn-small btn-ghost"));
    return card;
  }

  function renderBoard() {
    var board = $("board");
    clear(board);
    var statuses = labels().pipeline_statuses || [];
    statuses.forEach(function (status) {
      var column = el("div", "column");
      var head = el("div", "column-head");
      head.appendChild(el("span", "", statusLabel(status)));
      var items = state.pipeline.filter(function (item) { return item.status === status; });
      head.appendChild(el("span", "column-count", items.length));
      column.appendChild(head);
      if (!items.length) {
        column.appendChild(el("p", "pipe-meta", "暂无记录"));
      }
      items.forEach(function (item) { column.appendChild(pipelineCard(item)); });
      board.appendChild(column);
    });
    renderFunnel();
  }

  function refreshPipeline() {
    return api("/api/pipeline").then(function (data) {
      state.pipeline = data.items || [];
      state.pipelineUids = {};
      state.pipeline.forEach(function (item) { state.pipelineUids[item.job_uid] = item.status; });
      renderBoard();
      renderJobs();
    }).catch(function (err) {
      toast("加载看板失败：" + err.message, true);
    });
  }

  /* ------------------------------------------------------------ 技能缺口雷达 */

  function loadMySkills() {
    state.mySkills = {};
    try {
      var parsed = JSON.parse(window.localStorage.getItem("radar-skills") || "[]");
      if (Array.isArray(parsed)) {
        parsed.forEach(function (key) { state.mySkills[String(key)] = true; });
      }
    } catch (err) { state.mySkills = {}; }
  }

  function saveMySkills() {
    try {
      window.localStorage.setItem("radar-skills", JSON.stringify(Object.keys(state.mySkills)));
    } catch (err) { /* 隐私模式下写入失败时仅本次会话生效 */ }
  }

  function skillLabel(key) {
    var skills = (state.skills && state.skills.skills) || [];
    var hit = skills.filter(function (skill) { return skill.key === key; })[0];
    return hit ? hit.label : key;
  }

  function progressBar(ratio, className) {
    var track = el("span", "bar");
    var fill = el("span", className || "bar-fill");
    fill.style.width = Math.max(2, Math.round(ratio * 100)) + "%";
    track.appendChild(fill);
    return track;
  }

  function applySkillFilter(key) {
    state.skillFilter = key;
    switchView("radar");
    renderSkillChip();
    loadJobs();
  }

  function clearSkillFilter() {
    state.skillFilter = "";
    renderSkillChip();
  }

  function renderSkillChip() {
    var chip = $("skill-chip");
    clear(chip);
    if (!state.skillFilter) { chip.hidden = true; return; }
    chip.hidden = false;
    chip.appendChild(el("span", "", "技能筛选：" + skillLabel(state.skillFilter)));
    var clearBtn = el("button", "btn btn-small btn-ghost", "清除");
    clearBtn.type = "button";
    clearBtn.addEventListener("click", function () {
      clearSkillFilter();
      loadJobs();
    });
    chip.appendChild(clearBtn);
  }

  function renderSkillRadar() {
    var summary = $("skills-summary");
    var gapsBox = $("skill-gaps");
    var list = $("skill-list");
    clear(summary); clear(gapsBox); clear(list);

    var data = state.skills;
    if (!data || !data.total_jobs) {
      summary.appendChild(el(
        "p", "empty",
        "本地岗位库为空。先到「数据源与同步」点「立即全源刷新」，缺口分析只基于真实抓到的岗位计算。"
      ));
      return;
    }

    var skills = (data.skills || []).filter(function (skill) { return skill.count > 0; });
    var top = skills.reduce(function (max, skill) { return Math.max(max, skill.count); }, 0) || 1;
    var demand = skills.reduce(function (sum, skill) { return sum + skill.count; }, 0) || 1;
    var owned = skills.filter(function (skill) { return state.mySkills[skill.key]; });
    var ownedDemand = owned.reduce(function (sum, skill) { return sum + skill.count; }, 0);

    summary.appendChild(el("p", "skills-match", "市场匹配度 " + Math.round(ownedDemand * 100 / demand) + "%"));
    summary.appendChild(el(
      "p", "section-sub",
      "基于库内 " + data.total_jobs + " 个真实岗位 · 已掌握 " + owned.length + " / " + skills.length + " 项在招需求技能"
    ));

    var gaps = skills.filter(function (skill) { return !state.mySkills[skill.key]; }).slice(0, 3);
    if (!gaps.length) {
      gapsBox.appendChild(el("p", "empty", "库内当前有需求的技能你都已掌握，可以去「岗位雷达」直接投递。"));
    }
    gaps.forEach(function (skill, index) {
      var card = el("button", "gap-card");
      card.type = "button";
      card.appendChild(el("span", "gap-rank", "TOP " + (index + 1)));
      card.appendChild(el("span", "gap-name", skill.label));
      card.appendChild(el(
        "span", "gap-meta",
        "在招 " + skill.count + " 个岗位 · 占库内 " + Math.round(skill.share * 100) + "%"
      ));
      card.appendChild(progressBar(skill.count / top, "bar-fill bar-fill-gap"));
      card.appendChild(el("span", "gap-cta", "点击筛出这 " + skill.count + " 个岗位 →"));
      card.addEventListener("click", function () { applySkillFilter(skill.key); });
      gapsBox.appendChild(card);
    });

    skills.forEach(function (skill) {
      var row = el("label", "skill-row");
      var box = el("input");
      box.type = "checkbox";
      box.checked = !!state.mySkills[skill.key];
      box.addEventListener("change", function () {
        if (box.checked) { state.mySkills[skill.key] = true; }
        else { delete state.mySkills[skill.key]; }
        saveMySkills();
        renderSkillRadar();
      });
      row.appendChild(box);
      row.appendChild(el("span", "skill-name", skill.label));
      row.appendChild(progressBar(skill.count / top));
      row.appendChild(el(
        "span", "skill-count",
        skill.count + " 个 · " + Math.round(skill.share * 100) + "%"
      ));
      list.appendChild(row);
    });
  }

  function loadSkills() {
    return api("/api/analytics/skills").then(function (data) {
      state.skills = data;
      renderSkillRadar();
      renderSkillChip();
    }).catch(function (err) {
      toast("加载技能统计失败：" + err.message, true);
    });
  }

  /* ------------------------------------------------------------ 投递漏斗（纯 SVG） */

  function svgNode(name, attrs, text) {
    var node = document.createElementNS(SVG_NS, name);
    Object.keys(attrs || {}).forEach(function (key) {
      node.setAttribute(key, String(attrs[key]));
    });
    if (text !== undefined && text !== null) { node.textContent = String(text); }
    return node;
  }

  function funnelStages() {
    var counts = {};
    FUNNEL_STAGES.forEach(function (status) { counts[status] = 0; });
    state.pipeline.forEach(function (item) {
      if (counts[item.status] !== undefined) { counts[item.status] += 1; }
    });
    var reach = [];
    var running = 0;
    for (var i = FUNNEL_STAGES.length - 1; i >= 0; i -= 1) {
      running += counts[FUNNEL_STAGES[i]];
      reach[i] = running;
    }
    return FUNNEL_STAGES.map(function (status, index) {
      return {
        status: status,
        label: statusLabel(status),
        count: counts[status],
        reach: reach[index],
        rate: index === 0 ? null : (reach[index - 1] ? Math.round(reach[index] * 100 / reach[index - 1]) : 0),
      };
    });
  }

  function renderFunnel() {
    var box = $("funnel");
    var note = $("funnel-note");
    clear(box);
    note.textContent = "";

    var stages = funnelStages();
    var tracked = stages.length ? stages[0].reach : 0;
    if (!tracked) {
      box.appendChild(el(
        "p", "empty",
        "看板还没有记录。在「岗位雷达」把岗位加入投递看板后，这里会画出真实投递漏斗。"
      ));
      return;
    }

    var width = 720;
    var bandH = 52;
    var gap = 8;
    var padY = 10;
    var center = width / 2;
    var maxW = 360;
    var height = padY * 2 + stages.length * bandH;

    function bandWidth(reach) {
      return Math.max(96, Math.round(maxW * reach / tracked));
    }

    var svg = svgNode("svg", {
      "class": "funnel-svg",
      viewBox: "0 0 " + width + " " + height,
      role: "img",
      "aria-label": "投递漏斗",
    });

    stages.forEach(function (stage, index) {
      var y = padY + index * bandH;
      var topW = bandWidth(stage.reach);
      var nextReach = index + 1 < stages.length ? stages[index + 1].reach : stage.reach;
      var bottomW = bandWidth(nextReach);
      var points = [
        (center - topW / 2) + "," + y,
        (center + topW / 2) + "," + y,
        (center + bottomW / 2) + "," + (y + bandH - gap),
        (center - bottomW / 2) + "," + (y + bandH - gap),
      ].join(" ");
      svg.appendChild(svgNode("polygon", {
        "class": "funnel-band funnel-band-" + index,
        points: points,
      }));

      var middle = y + (bandH - gap) / 2 + 5;
      svg.appendChild(svgNode("text", { "class": "funnel-text", x: 14, y: middle }, stage.label));
      svg.appendChild(svgNode("text", {
        "class": "funnel-text funnel-count funnel-count-" + index,
        x: center, y: middle, "text-anchor": "middle",
      }, stage.reach + " 个到达"));
      svg.appendChild(svgNode("text", {
        "class": "funnel-sub", x: width - 14, y: middle, "text-anchor": "end",
      }, stage.rate === null
        ? ("当前停留 " + stage.count)
        : ("转化率 " + stage.rate + "% · 当前停留 " + stage.count)));
    });

    box.appendChild(svg);
    note.textContent = "漏斗宽度 = 已到达该阶段（含更后阶段）的岗位数；转化率 = 相对上一阶段。共追踪 "
      + tracked + " 个岗位（不含已归档）。";
  }

  /* ------------------------------------------------------------ 直达墙 */

  function renderWall(wall) {
    var container = $("wall");
    clear(container);
    (wall.groups || []).forEach(function (group) {
      var section = el("div", "wall-group");
      section.appendChild(el("h3", "sub-title", group.title));
      if (group.desc) { section.appendChild(el("p", "section-sub", group.desc)); }
      var items = el("div", "wall-items");
      (group.items || []).forEach(function (item) {
        var card = el("div", "wall-card");
        card.appendChild(el("h4", "wall-name", item.name));
        var tags = el("div", "tags");
        (item.tags || []).forEach(function (tag) { tags.appendChild(el("span", "tag", tag)); });
        card.appendChild(tags);
        if (item.note) { card.appendChild(el("p", "wall-note", item.note)); }
        var links = el("div", "wall-links");
        (item.links || []).forEach(function (link) {
          links.appendChild(externalLink(link.label, link.url, "btn btn-small btn-blue"));
        });
        card.appendChild(links);
        items.appendChild(card);
      });
      section.appendChild(items);
      container.appendChild(section);
    });
  }

  function loadWall() {
    return api("/api/wall").then(function (data) {
      renderWall(data.wall || {});
    }).catch(function (err) {
      toast("加载直达墙失败：" + err.message, true);
    });
  }

  /* ------------------------------------------------------------ 数据源 */

  function syncButtonFor(source) {
    var button = el("button", "btn btn-small btn-mint", "单独重试该源");
    button.type = "button";
    button.disabled = state.syncing;
    button.addEventListener("click", function () { triggerSync(source.id); });
    return button;
  }

  function renderSources(sources) {
    var body = $("sources-body");
    clear(body);
    sources.forEach(function (source) {
      var row = el("tr");
      row.appendChild(el("td", "", source.name));
      row.appendChild(el("td", "", source.type));
      row.appendChild(el("td", "", source.slug || source.url || ""));

      var last = source.last;
      var lastCell = el("td");
      if (last) {
        lastCell.appendChild(el(
          "span",
          last.ok ? "status-ok" : "status-fail",
          last.ok
            ? ("成功 · 新增 " + last.inserted + " / 更新 " + last.updated + " / 保留 " + last.kept)
            : ("失败 · " + (last.error || "未知错误"))
        ));
      } else {
        lastCell.appendChild(el("span", "", "尚未同步"));
      }
      row.appendChild(lastCell);

      var actionCell = el("td");
      actionCell.appendChild(syncButtonFor(source));
      row.appendChild(actionCell);
      body.appendChild(row);
    });
  }

  function renderLogs(logs) {
    var container = $("logs");
    clear(container);
    if (!logs.length) {
      container.appendChild(el("p", "pipe-meta", "暂无同步记录"));
      return;
    }
    logs.slice(0, 40).forEach(function (log) {
      var node = el("div", log.ok ? "log" : "log is-fail");
      var text = log.finished_at + " · " + log.source_name + " · ";
      text += log.ok
        ? ("抓取 " + log.fetched + " / 保留 " + log.kept + " / 新增 " + log.inserted + " / 更新 " + log.updated)
        : ("失败：" + (log.error || "未知错误"));
      node.textContent = text;
      container.appendChild(node);
    });
  }

  function loadSources() {
    return Promise.all([api("/api/sources"), api("/api/sync/logs")]).then(function (results) {
      renderSources(results[0].sources || []);
      renderLogs(results[1].logs || []);
    }).catch(function (err) {
      toast("加载数据源失败：" + err.message, true);
    });
  }

  /* ------------------------------------------------------------ 同步 */

  function summaryText(summary, sync) {
    var when = sync.finished_at || "";
    if (summary.status === "all_ok") {
      return "上次同步（" + when + "）全部成功：" + summary.ok_sources + " 个源，新增 "
        + summary.inserted + " 个岗位，更新 " + summary.updated + " 条。";
    }
    if (summary.status === "partial") {
      return "上次同步（" + when + "）部分成功：成功 " + summary.ok_sources + "/"
        + summary.sources + " 个源，新增 " + summary.inserted + " 个岗位；失败 "
        + summary.failed_sources + " 个源，可单独重试。";
    }
    if (summary.status === "offline") {
      return "离线缓存：全部 " + summary.sources + " 个源暂不可达，当前展示本地缓存 "
        + summary.cached_jobs + " 个岗位（上次成功同步：" + (summary.last_success_at || "无") + "）。";
    }
    return "未配置任何数据源。";
  }

  function renderSyncBanner() {
    var banner = $("sync-banner");
    var sync = (state.meta && state.meta.sync) || {};
    clear(banner);
    if (sync.running) {
      banner.hidden = false;
      banner.className = "sync-banner";
      banner.appendChild(el("span", "", "正在并发同步全部数据源…（单源失败会自动隔离）"));
      return;
    }
    if (sync.error) {
      banner.hidden = false;
      banner.className = "sync-banner is-error";
      banner.appendChild(el("span", "", "同步失败：" + sync.error));
      return;
    }
    if (sync.summary) {
      var summary = sync.summary;
      banner.hidden = false;
      banner.className = "sync-banner"
        + (summary.status === "offline" ? " is-error"
          : (summary.status === "partial" ? " is-warn" : ""));
      banner.appendChild(el("span", "", summaryText(summary, sync)));
      (summary.details || []).filter(function (entry) { return !entry.ok; })
        .forEach(function (entry) {
          var retry = el("button", "btn btn-small btn-ghost", "重试 " + entry.source_name);
          retry.type = "button";
          retry.disabled = state.syncing;
          retry.addEventListener("click", function () { triggerSync(entry.source_id); });
          banner.appendChild(retry);
        });
      return;
    }
    banner.hidden = true;
  }

  function renderSyncMeta() {
    var node = $("sync-meta");
    var sync = (state.meta && state.meta.sync) || {};
    if (state.mode === "snapshot") { node.hidden = true; return; }
    var parts = [];
    if (sync.last_sync_at) { parts.push("上次同步 " + sync.last_sync_at); }
    if (sync.auto_refresh_enabled && sync.next_sync_at) {
      parts.push("下次自动同步 " + sync.next_sync_at);
      parts.push("自动刷新间隔 " + sync.auto_refresh_hours + " 小时");
    } else {
      parts.push("自动定时同步未开启");
    }
    var sources = sync.sources || [];
    if (sources.length) {
      var failed = sources.filter(function (item) { return item.status === "failed"; }).length;
      var never = sources.filter(function (item) { return item.status === "never"; }).length;
      parts.push("数据源健康：" + (sources.length - failed - never) + " 正常 / "
        + failed + " 失败 / " + never + " 未同步");
    }
    node.textContent = parts.join(" · ");
    node.hidden = !parts.length;
  }

  function setSyncing(flag) {
    state.syncing = flag;
    $("btn-refresh").disabled = flag;
    $("btn-refresh-2").disabled = flag;
    $("btn-refresh").textContent = flag ? "同步中…" : "立即全源刷新";
    $("btn-refresh-2").textContent = flag ? "同步中…" : "立即全源刷新";
  }

  function pollSync() {
    window.clearTimeout(state.pollTimer);
    state.pollTimer = window.setTimeout(function () {
      api("/api/sync/status").then(function (data) {
        var sync = data.sync || {};
        if (sync.running) { pollSync(); return; }
        setSyncing(false);
        return refreshAll().then(function () { renderSyncBanner(); });
      }).catch(function () { setSyncing(false); });
    }, 2500);
  }

  function syncToastText(summary) {
    if (summary.status === "all_ok") {
      return "全部成功：" + summary.ok_sources + " 个源，新增 " + summary.inserted + " 个岗位";
    }
    if (summary.status === "partial") {
      return "部分成功：成功 " + summary.ok_sources + "/" + summary.sources + " 个源，新增 "
        + summary.inserted + " 个岗位，失败 " + summary.failed_sources + " 个源可单独重试";
    }
    if (summary.status === "offline") {
      return "离线缓存：全部源暂不可达，展示本地缓存 " + summary.cached_jobs + " 个岗位";
    }
    return "未配置数据源";
  }

  function triggerSync(sourceId) {
    if (state.mode === "snapshot") { toast(SNAPSHOT_READONLY, true); return; }
    if (state.syncing) { toast("已有同步任务在运行"); return; }
    setSyncing(true);
    postJson("/api/sync", sourceId ? { source_id: sourceId } : {}).then(function (data) {
      var summary = data.summary || {};
      setSyncing(false);
      toast(syncToastText(summary), summary.status === "offline");
      return refreshAll();
    }).catch(function (err) {
      setSyncing(false);
      toast("同步失败：" + err.message, true);
    });
  }

  /* ------------------------------------------------------------ 手动添加 */

  function initManualDialog() {
    var dialog = $("manual-dialog");
    $("btn-manual").addEventListener("click", function () {
      if (state.mode === "snapshot") { toast(SNAPSHOT_READONLY, true); return; }
      $("manual-form").reset();
      if (typeof dialog.showModal === "function") { dialog.showModal(); }
      else { dialog.setAttribute("open", "open"); }
    });
    $("m-cancel").addEventListener("click", function () { dialog.close(); });
    $("manual-form").addEventListener("submit", function (event) {
      event.preventDefault();
      postJson("/api/jobs/manual", {
        company: $("m-company").value,
        title: $("m-title").value,
        location: $("m-location").value,
        url: $("m-url").value,
        job_type: $("m-job_type").value,
        direction: $("m-direction").value,
      }).then(function () {
        dialog.close();
        toast("已添加到本地岗位库");
        return refreshAll();
      }).catch(function (err) {
        toast("添加失败：" + err.message, true);
      });
    });
  }

  /* ------------------------------------------------------------ 使用说明 & 反馈 */

  var HELP_EMAIL = "2687386380@qq.com";

  function helpSection(title) {
    var section = el("section", "help-section");
    section.appendChild(el("h3", "help-title", title));
    return section;
  }

  function copyText(text) {
    var clipboard = window.navigator && window.navigator.clipboard;
    if (clipboard && typeof clipboard.writeText === "function") {
      return clipboard.writeText(text);
    }
    return new Promise(function (resolve, reject) {
      var buffer = el("textarea", "help-copy-buffer");
      buffer.value = text;
      buffer.setAttribute("readonly", "readonly");
      document.body.appendChild(buffer);
      buffer.select();
      var copied = false;
      try { copied = document.execCommand("copy"); } catch (err) { copied = false; }
      document.body.removeChild(buffer);
      if (copied) { resolve(); } else { reject(new Error("当前环境不支持自动复制")); }
    });
  }

  function renderHelpDialog() {
    var box = $("help-content");
    clear(box);

    var quick = helpSection("30 秒上手");
    var steps = el("ol", "help-steps");
    [
      "按地区 / 方向 / 新鲜度筛选，先锁定值得投的岗位；常用组合用「快捷视图」一键切换，还能把自己当前的筛选存成按钮",
      "看「技能缺口雷达」里的 JD 技能缺口分析，定位高频技能",
      "加入投递看板，用投递漏斗追踪进度；不相关的岗位一键屏蔽（本地持久化）",
      "投递后导出 CSV（Excel / Notion 直接复盘转化率）或备份 JSON，换设备时一键恢复进度",
      "最后到「国内校招直达」，直达国内大厂官方校招墙（公网版每 12 小时自动同步）",
    ].forEach(function (text) { steps.appendChild(el("li", "", text)); });
    quick.appendChild(steps);
    box.appendChild(quick);

    var about = helpSection("开源与定位");
    about.appendChild(el(
      "p", "help-text",
      "需求定义与验收由 Zhuoyi Xie 主导，多 Agent 协作构建；所有岗位均来自公开真实招聘源，零编造。"
    ));
    box.appendChild(about);

    var contact = helpSection("反馈与探讨");
    var links = el("ul", "help-links");

    var issueRow = el("li", "help-link-row");
    issueRow.appendChild(el("span", "help-link-label", "GitHub Issues"));
    issueRow.appendChild(externalLink(
      "提交 Issue",
      "https://github.com/2687386380-afk/intern-radar/issues",
      "btn btn-small btn-blue"
    ));
    links.appendChild(issueRow);

    var mailRow = el("li", "help-link-row");
    mailRow.appendChild(el("span", "help-link-label", "邮箱交流"));
    var mail = el("a", "btn btn-small btn-mint", HELP_EMAIL);
    mail.setAttribute("href", "mailto:2687386380@qq.com");
    mailRow.appendChild(mail);
    var copyBtn = el("button", "btn btn-small btn-ghost", "复制邮箱");
    copyBtn.type = "button";
    copyBtn.addEventListener("click", function () {
      copyText(HELP_EMAIL).then(function () {
        toast("已复制邮箱：" + HELP_EMAIL);
      }, function (err) {
        toast("复制失败：" + err.message, true);
      });
    });
    mailRow.appendChild(copyBtn);
    links.appendChild(mailRow);

    var homeRow = el("li", "help-link-row");
    homeRow.appendChild(el("span", "help-link-label", "作者主页"));
    homeRow.appendChild(externalLink("zhuoyixie.com", "https://zhuoyixie.com", "btn btn-small btn-blue"));
    links.appendChild(homeRow);

    contact.appendChild(links);
    box.appendChild(contact);
  }

  function initHelpDialog() {
    var dialog = $("help-dialog");
    renderHelpDialog();
    $("btn-help").addEventListener("click", function () {
      if (typeof dialog.showModal === "function") { dialog.showModal(); }
      else { dialog.setAttribute("open", "open"); }
    });
    $("help-close").addEventListener("click", function () { dialog.close(); });
    dialog.addEventListener("click", function (event) {
      if (event.target === dialog) { dialog.close(); }  // 点遮罩关闭
    });
  }

  /* ------------------------------------------------------------ 初始化 */

  function switchView(view) {
    state.view = view;
    ["radar", "skills", "pipeline", "wall", "sources"].forEach(function (name) {
      $("view-" + name).hidden = name !== view;
    });
    Array.prototype.forEach.call(document.querySelectorAll(".tab"), function (tab) {
      tab.classList.toggle("is-active", tab.dataset.view === view);
    });
    if (view === "sources") { loadSources(); }
    if (view === "wall") { loadWall(); }
    if (view === "skills" && !state.skills) { loadSkills(); }
  }

  function refreshAll() {
    return api("/api/meta").then(function (data) {
      state.meta = data;
      state.hiddenCount = data.hidden_count || 0;
      buildFilterOptions();
      renderSyncBanner();
      renderSyncMeta();
      renderChips();
      return Promise.all([loadJobs(), refreshPipeline(), loadSkills()]);
    });
  }

  function init() {
    initTheme();
    initManualDialog();
    initHelpDialog();
    initChips();
    initPresets();
    initPipelineTransfer();
    initShortcuts();
    loadMySkills();

    Array.prototype.forEach.call(document.querySelectorAll(".tab"), function (tab) {
      tab.addEventListener("click", function () { switchView(tab.dataset.view); });
    });

    $("filters").addEventListener("submit", function (event) {
      event.preventDefault();
      loadJobs();
    });
    ["f-direction", "f-job_type", "f-region", "f-company", "f-since"].forEach(function (id) {
      $(id).addEventListener("change", loadJobs);
    });
    $("f-q").addEventListener("input", function () {
      window.clearTimeout(state.searchTimer);
      state.searchTimer = window.setTimeout(loadJobs, 260);
    });
    $("btn-reset").addEventListener("click", resetFilters);

    $("btn-skills-clear").addEventListener("click", function () {
      state.mySkills = {};
      saveMySkills();
      renderSkillRadar();
      toast("已清空技能勾选");
    });

    $("btn-refresh").addEventListener("click", function () { triggerSync(null); });
    $("btn-refresh-2").addEventListener("click", function () { triggerSync(null); });

    $("btn-export").addEventListener("click", function (event) {
      if (state.mode !== "snapshot") { return; }  // API 模式走 /api/pipeline/export.md
      event.preventDefault();
      exportPipeline();
    });

    $("add-source-form").addEventListener("submit", function (event) {
      event.preventDefault();
      if (state.mode === "snapshot") { toast(SNAPSHOT_READONLY, true); return; }
      postJson("/api/sources", {
        type: $("s-type").value,
        slug: $("s-slug").value.trim(),
        name: $("s-name").value.trim(),
      }).then(function (data) {
        toast("已添加数据源：" + data.source.name + "，可点击「单独重试该源」抓取");
        $("add-source-form").reset();
        return loadSources();
      }).catch(function (err) {
        toast("添加数据源失败：" + err.message, true);
      });
    });
  }

  function bootstrap() {
    detectMode().then(function (mode) {
      state.mode = mode;
      if (mode !== "snapshot") { return null; }
      return loadSnapshot().then(function () { renderSnapshotNote(); });
    }).then(function () {
      return refreshAll();
    }).then(function () {
      var sync = (state.meta && state.meta.sync) || {};
      if (sync.running) {
        setSyncing(true);
        pollSync();
      }
    }).catch(function (err) {
      $("result-count").textContent = "加载失败";
      $("jobs-empty").hidden = false;
      $("jobs-empty").textContent = "无法加载数据：" + err.message;
      toast("加载失败：" + err.message, true);
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () { init(); bootstrap(); });
  } else {
    init();
    bootstrap();
  }
}());
