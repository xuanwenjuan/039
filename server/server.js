const path = require("path");
const fs = require("fs");
const express = require("express");
const cors = require("cors");
const readline = require("readline");
const Database = require("better-sqlite3");
const chokidar = require("chokidar");
const Mailer = require("./mailer");

const BASE_DIR = path.resolve(__dirname, "..");
const DEFAULT_DB_PATH = path.join(BASE_DIR, "data", "alerts.db");
const DEFAULT_LOG_PATH = path.join(BASE_DIR, "data", "detector.log.jsonl");
const CONFIG_PATH = path.join(__dirname, "config.json");

function loadConfig() {
  if (!fs.existsSync(CONFIG_PATH)) {
    console.warn(`[Server] 未找到配置文件 ${CONFIG_PATH}，使用默认配置`);
    return {
      http: { port: 8080, host: "127.0.0.1" },
      database: { path: DEFAULT_DB_PATH, pollIntervalMs: 1000 },
      logs: { path: DEFAULT_LOG_PATH },
      mail: {
        enabled: false,
        cooldownMinutes: 1,
        recipients: [],
        smtp: { host: "", port: 587, user: "", pass: "", rejectUnauthorized: true },
      },
    };
  }
  try {
    return JSON.parse(fs.readFileSync(CONFIG_PATH, "utf-8"));
  } catch (e) {
    console.error(`[Server] 解析 config.json 失败: ${e.message}，使用默认配置`);
    return null;
  }
}

const config = loadConfig();
const DB_PATH = (config.database && config.database.path) || DEFAULT_DB_PATH;
const POLL_MS = (config.database && config.database.pollIntervalMs) || 1000;
const LOG_PATH = (config.logs && config.logs.path) || DEFAULT_LOG_PATH;

function openDatabase() {
  if (!fs.existsSync(DB_PATH)) {
    console.warn(`[Server] 数据库文件不存在: ${DB_PATH}，等待检测器创建...`);
    return null;
  }
  try {
    const db = new Database(DB_PATH, { readonly: true, fileMustExist: true });
    db.pragma("journal_mode = WAL");
    console.log(`[Server] 已打开数据库: ${DB_PATH}`);
    return db;
  } catch (e) {
    console.error(`[Server] 打开数据库失败: ${e.message}`);
    return null;
  }
}

function safeJsonParse(str, fallback = null) {
  try {
    return str ? JSON.parse(str) : fallback;
  } catch (_) {
    return fallback;
  }
}

let db = openDatabase();
const mailer = new Mailer(config.mail || {});
let lastMaxAlertId = 0;

function getLastAlertId() {
  if (!db) return 0;
  try {
    const row = db.prepare("SELECT COALESCE(MAX(id), 0) AS mid FROM alerts").get();
    return row ? row.mid : 0;
  } catch (_) {
    return 0;
  }
}

function fetchNewAlerts(sinceId) {
  if (!db) return [];
  try {
    return db.prepare("SELECT * FROM alerts WHERE id > ? ORDER BY id ASC").all(sinceId);
  } catch (e) {
    console.error(`[Server] 查询新告警失败: ${e.message}`);
    return [];
  }
}

async function processNewAlerts() {
  const newOnes = fetchNewAlerts(lastMaxAlertId);
  for (const alert of newOnes) {
    lastMaxAlertId = Math.max(lastMaxAlertId, alert.id);
    const cat = alert.category_label || alert.category_key || "未分类";
    console.log(
      `[Server] 检测到新告警 ID=${alert.id} 时间=${alert.timestamp} ` +
        `sim=${Number(alert.similarity).toFixed(4)} 分类=${cat}`
    );
    if (mailer.enabled) {
      await mailer.sendAlert(alert);
    }
  }
  return newOnes.length;
}

function tryReopenDb() {
  if (!db && fs.existsSync(DB_PATH)) {
    db = openDatabase();
    if (db) lastMaxAlertId = getLastAlertId();
  }
}

lastMaxAlertId = getLastAlertId();
console.log(`[Server] 初始最大告警 ID = ${lastMaxAlertId}`);

const watcher = chokidar.watch(path.dirname(DB_PATH), {
  persistent: true,
  ignoreInitial: true,
  depth: 0,
});

watcher.on("all", async (event, filePath) => {
  if (!filePath || path.basename(filePath) !== path.basename(DB_PATH)) return;
  tryReopenDb();
  await processNewAlerts();
});

setInterval(async () => {
  tryReopenDb();
  const count = await processNewAlerts();
  if (count > 0) console.log(`[Server] (轮询) 处理了 ${count} 条新告警`);
}, POLL_MS);

const app = express();
app.use(cors());
app.use(express.json());

app.get("/api/health", (req, res) => {
  res.json({
    ok: true,
    dbPath: DB_PATH,
    logPath: LOG_PATH,
    dbOpened: !!db,
    mailEnabled: mailer.enabled,
    lastMaxAlertId,
  });
});

app.get("/api/alerts", (req, res) => {
  const limit = Math.min(Number(req.query.limit) || 100, 500);
  const offset = Number(req.query.offset) || 0;
  const category = req.query.category || null;
  const severity = req.query.severity || null;
  if (!db) return res.json([]);
  try {
    let sql = `SELECT id, timestamp, similarity, threshold, recent_similarities,
                      category_key, category_label, severity,
                      collab_decision, collab_peer_agreement, collab_peer_count,
                      process_count, network_count, spectrogram_path,
                      acknowledged, acknowledged_at, created_at
               FROM alerts`;
    const params = [];
    const conds = [];
    if (category) {
      conds.push("category_key = ?");
      params.push(category);
    }
    if (severity) {
      conds.push("severity = ?");
      params.push(severity);
    }
    if (conds.length) sql += " WHERE " + conds.join(" AND ");
    sql += " ORDER BY id DESC LIMIT ? OFFSET ?";
    params.push(limit, offset);
    const rows = db.prepare(sql).all(...params);
    res.json(
      rows.map((r) => ({
        ...r,
        recent_similarities_parsed: safeJsonParse(r.recent_similarities, []),
      }))
    );
  } catch (e) {
    res.status(500).json({ error: e.message });
  }
});

app.get("/api/alerts/:id", (req, res) => {
  if (!db) return res.status(404).json({ error: "数据库不可用" });
  try {
    const row = db.prepare("SELECT * FROM alerts WHERE id = ?").get(Number(req.params.id));
    if (!row) return res.status(404).json({ error: "未找到" });
    res.json({
      ...row,
      process_tree: safeJsonParse(row.process_tree_json),
      recent_similarities_parsed: safeJsonParse(row.recent_similarities, []),
      fingerprint: safeJsonParse(row.fingerprint_json),
      network_connections: safeJsonParse(row.network_json),
    });
  } catch (e) {
    res.status(500).json({ error: e.message });
  }
});

app.get("/api/stats", (req, res) => {
  if (!db) return res.json({ total: 0, unacknowledged: 0 });
  try {
    const total = db.prepare("SELECT COUNT(*) c FROM alerts").get().c;
    const unack = db.prepare("SELECT COUNT(*) c FROM alerts WHERE acknowledged = 0").get().c;
    const last = db.prepare("SELECT * FROM alerts ORDER BY id DESC LIMIT 1").get();

    const catRows = db
      .prepare(
        "SELECT COALESCE(category_key, 'unknown') AS key, COUNT(*) AS c FROM alerts GROUP BY category_key"
      )
      .all();
    const categories = {};
    for (const r of catRows) categories[r.key] = r.c;

    const sevRows = db
      .prepare(
        "SELECT COALESCE(severity, 'warning') AS key, COUNT(*) AS c FROM alerts GROUP BY severity"
      )
      .all();
    const severities = {};
    for (const r of sevRows) severities[r.key] = r.c;

    const decRows = db
      .prepare(
        "SELECT COALESCE(collab_decision, 'unknown') AS key, COUNT(*) AS c FROM alerts GROUP BY collab_decision"
      )
      .all();
    const decisions = {};
    for (const r of decRows) decisions[r.key] = r.c;

    const simRows = db
      .prepare(
        `SELECT similarity FROM metrics
         WHERE is_baseline_period = 0 AND COALESCE(is_idle, 0) = 0
         ORDER BY id DESC LIMIT 500`
      )
      .all();
    const sims = simRows.map((r) => r.similarity);
    const avg = sims.length ? sims.reduce((a, b) => a + b, 0) / sims.length : null;

    const idleCount = db
      .prepare("SELECT COUNT(*) c FROM metrics WHERE COALESCE(is_idle, 0) = 1")
      .get().c;

    res.json({
      total,
      unacknowledged: unack,
      lastAlert: last || null,
      categories,
      severities,
      decisions,
      idle_samples: idleCount,
      similarity: {
        count: sims.length,
        avg: avg !== null ? Number(avg.toFixed(4)) : null,
        min: sims.length ? Number(Math.min(...sims).toFixed(4)) : null,
      },
    });
  } catch (e) {
    res.status(500).json({ error: e.message });
  }
});

app.get("/api/logs", (req, res) => {
  const limit = Math.min(Number(req.query.limit) || 200, 2000);
  const event = req.query.event || null;
  if (!fs.existsSync(LOG_PATH)) return res.json([]);
  try {
    const lines = [];
    const stream = fs.createReadStream(LOG_PATH, { encoding: "utf-8" });
    const rl = readline.createInterface({ input: stream });
    const buf = [];
    rl.on("line", (line) => {
      if (!line.trim()) return;
      let rec;
      try {
        rec = JSON.parse(line);
      } catch (_) {
        rec = { raw: line };
      }
      if (event && rec.event !== event) return;
      buf.push(rec);
      if (buf.length > limit) buf.shift();
    });
    rl.on("close", () => res.json(buf));
    rl.on("error", () => res.status(500).json({ error: "日志读取失败" }));
  } catch (e) {
    res.status(500).json({ error: e.message });
  }
});

app.post("/api/alerts/:id/ack", (req, res) => {
  if (!db) return res.status(503).json({ error: "数据库为只读连接，无法修改。请使用 Python CLI 'ack' 命令。" });
  res.status(501).json({ error: "只读模式：请使用 Python CLI 确认告警。" });
});

app.post("/api/alerts/test-email", async (req, res) => {
  if (!mailer.enabled) return res.json({ ok: false, error: "邮件服务未启用或配置不完整" });
  const fake = req.body || {
    id: 99999,
    timestamp: new Date().toISOString().replace("T", " ").slice(0, 19),
    similarity: 0.1234,
    threshold: 0.7,
    category_key: "ransomware",
    category_label: "加密勒索特征",
    recent_similarities: "[0.85,0.62,0.41]",
    process_count: 1,
    process_tree_json: JSON.stringify([
      {
        pid: 1234,
        ppid: 1,
        name: "test-process.exe",
        username: "testuser",
        memory_rss_bytes: 12345678,
        cmdline: "C:\\test\\test-process.exe --demo",
        children: [],
      },
    ]),
  };
  const ok = await mailer.sendAlert(fake);
  res.json({ ok, mailEnabled: mailer.enabled });
});

const PORT = (config.http && config.http.port) || 8080;
const HOST = (config.http && config.http.host) || "127.0.0.1";

app.listen(PORT, HOST, () => {
  console.log(`\n========== Acoustic Detector Server ==========`);
  console.log(`  HTTP 监听:      http://${HOST}:${PORT}`);
  console.log(`  健康检查:       GET  http://${HOST}:${PORT}/api/health`);
  console.log(`  告警列表:       GET  http://${HOST}:${PORT}/api/alerts?limit=50`);
  console.log(`  按分类过滤:     GET  http://${HOST}:${PORT}/api/alerts?category=ransomware`);
  console.log(`  按严重度过滤:   GET  http://${HOST}:${PORT}/api/alerts?severity=critical`);
  console.log(`  告警详情:       GET  http://${HOST}:${PORT}/api/alerts/<id>`);
  console.log(`  统计信息:       GET  http://${HOST}:${PORT}/api/stats`);
  console.log(`  JSONL 日志:     GET  http://${HOST}:${PORT}/api/logs?limit=200&event=alert`);
  console.log(`  发送测试邮件:   POST http://${HOST}:${PORT}/api/alerts/test-email`);
  console.log(`  数据库:         ${DB_PATH}`);
  console.log(`  JSONL 日志:     ${LOG_PATH}`);
  console.log(`  邮件告警:       ${mailer.enabled ? "启用 ✓" : "禁用 ✗"}`);
  console.log(`==============================================\n`);
});

process.on("SIGINT", () => {
  console.log("\n[Server] 收到 SIGINT，正在退出...");
  try {
    if (db) db.close();
  } catch (_) {}
  watcher.close();
  process.exit(0);
});
