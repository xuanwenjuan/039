const nodemailer = require("nodemailer");

class Mailer {
  constructor(config) {
    this.config = config || {};
    this.enabled = !!this.config.enabled;
    this.transporter = null;
    this._lastSentAt = 0;
    this._sentIds = new Set();
    this._init();
  }

  _init() {
    if (!this.enabled) {
      console.log("[Mailer] 邮件告警未启用（配置 enabled=false）");
      return;
    }
    const smtp = this.config.smtp || {};
    const required = ["host", "port", "user", "pass"];
    const missing = required.filter((k) => !smtp[k]);
    if (missing.length > 0) {
      console.warn(`[Mailer] SMTP配置不完整，缺少: ${missing.join(", ")}，邮件告警已禁用`);
      this.enabled = false;
      return;
    }
    try {
      const connectionTimeoutMs = Number(smtp.connectionTimeoutMs) || 10000;
      const greetingTimeoutMs = Number(smtp.greetingTimeoutMs) || 10000;
      const socketTimeoutMs = Number(smtp.socketTimeoutMs) || 15000;
      this.transporter = nodemailer.createTransport({
        host: smtp.host,
        port: Number(smtp.port),
        secure: Number(smtp.port) === 465,
        connectionTimeout: connectionTimeoutMs,
        greetingTimeout: greetingTimeoutMs,
        socketTimeout: socketTimeoutMs,
        auth: {
          user: smtp.user,
          pass: smtp.pass,
        },
        tls: {
          rejectUnauthorized: smtp.rejectUnauthorized !== false,
        },
      });
      console.log("[Mailer] SMTP连接初始化完成");
    } catch (e) {
      console.error(`[Mailer] 创建 SMTP transporter 失败: ${e.message}`);
      this.enabled = false;
    }
  }

  _cooldownMs() {
    const min = Number(this.config.cooldownMinutes) || 1;
    return min * 60 * 1000;
  }

  async sendAlert(alert) {
    if (!this.enabled || !this.transporter) return false;

    if (this._sentIds.has(alert.id)) {
      return false;
    }

    const now = Date.now();
    if (now - this._lastSentAt < this._cooldownMs()) {
      return false;
    }

    const to = this.config.recipients || [];
    if (!Array.isArray(to) || to.length === 0) {
      console.warn("[Mailer] 未配置收件人，跳过邮件发送");
      return false;
    }

    const categoryLabel = alert.category_label || alert.category_key || "未知异常";
    const categoryKey = alert.category_key || "unknown";
    const severityLabel = alert.severity || "warning";
    const severityBadge = severityLabel === "critical" ? "🔴 严重" : severityLabel === "info" ? "🔵 信息" : "🟡 警告";
    const collabDecision = alert.collab_decision || "";
    const collabNote = alert.collab_note || "";
    const subject = `[${severityLabel.toUpperCase()}][${categoryKey}] 音频侧信道检测异常 - ID:${alert.id} ${alert.timestamp}`;

    let processList = "（空）";
    try {
      if (alert.process_tree_json) {
        const tree = JSON.parse(alert.process_tree_json);
        processList = this._formatProcessTree(tree);
      }
    } catch (_) {
      processList = alert.process_tree_json || "（解析失败）";
    }

    const recent = alert.recent_similarities || "[]";

    let fingerprint = null;
    try {
      if (alert.fingerprint_json) {
        fingerprint =
          typeof alert.fingerprint_json === "string"
            ? JSON.parse(alert.fingerprint_json)
            : alert.fingerprint_json;
      }
    } catch (_) {}

    let fingerprintHtml = "";
    let fingerprintText = "";
    if (fingerprint && fingerprint.bands) {
      fingerprintHtml = `<h3 style="margin-top:16px;">频带指纹分析:</h3><table border="1" cellpadding="8" cellspacing="0" style="border-collapse: collapse;">
        <tr><th>频带</th><th>范围</th><th>SNR (dB)</th><th>触发</th></tr>`;
      fingerprintText = "频带指纹:\n";
      for (const [name, info] of Object.entries(fingerprint.bands)) {
        const hit = info.triggered ? "✓ 是" : "否";
        fingerprintHtml += `<tr><td>${name}</td><td>${info.low_hz}-${info.high_hz} Hz</td><td>${info.snr_db.toFixed(2)}</td><td>${hit}</td></tr>`;
        fingerprintText += `  ${name}  ${info.low_hz}-${info.high_hz}Hz  SNR=${info.snr_db.toFixed(2)}dB  ${info.triggered ? "✓" : "-"}\n`;
      }
      fingerprintHtml += `</table>`;
    }

    const html = `
      <div style="font-family: Arial, sans-serif; max-width: 900px;">
        <h2 style="color:#c0392b;">⚠ 音频侧信道异常检测告警 ${severityBadge}</h2>
        <table border="1" cellpadding="8" cellspacing="0" style="border-collapse: collapse;">
          <tr><td><b>告警ID</b></td><td>${alert.id}</td></tr>
          <tr><td><b>时间</b></td><td>${alert.timestamp}</td></tr>
          <tr><td><b>相似度</b></td><td><b style="color:#c0392b;">${Number(alert.similarity).toFixed(4)}</b></td></tr>
          <tr><td><b>阈值</b></td><td>${Number(alert.threshold).toFixed(4)}</td></tr>
          <tr><td><b>严重度</b></td><td><b style="color:#c0392b;">${severityBadge} (${severityLabel})</b></td></tr>
          <tr><td><b>分类</b></td><td><b style="color:#c0392b;">${categoryLabel} (${categoryKey})</b></td></tr>
          ${collabDecision ? `<tr><td><b>协同判决</b></td><td>${collabDecision}${collabNote ? " (" + collabNote + ")" : ""}</td></tr>` : ""}
          ${alert.collab_peer_agreement !== undefined && alert.collab_peer_agreement !== null ? `<tr><td><b>对端匹配度</b></td><td>${Number(alert.collab_peer_agreement).toFixed(4)}</td></tr>` : ""}
          <tr><td><b>最近窗口</b></td><td><code>${recent}</code></td></tr>
          <tr><td><b>进程数量</b></td><td>${alert.process_count || 0}</td></tr>
          <tr><td><b>可疑网络连接</b></td><td>${alert.network_count || 0}</td></tr>
          ${alert.spectrogram_path ? `<tr><td><b>频谱图</b></td><td>${alert.spectrogram_path}</td></tr>` : ""}
        </table>
        ${fingerprintHtml}

        <h3 style="margin-top:24px;">进程树 Top 30:</h3>
        <pre style="background:#f5f5f5; padding:12px; border:1px solid #ddd; overflow-x:auto; max-height:500px;">${processList}</pre>

        <p style="color:#888; margin-top:32px; font-size:12px;">
          此邮件由 Acoustic Detector Server 自动发送。
        </p>
      </div>
    `;

    const text = `
【音频侧信道异常告警】
告警ID: ${alert.id}
时间: ${alert.timestamp}
相似度: ${Number(alert.similarity).toFixed(4)} / 阈值: ${Number(alert.threshold).toFixed(4)}
严重度: ${severityLabel}
分类: ${categoryLabel} (${categoryKey})
${collabDecision ? `协同判决: ${collabDecision}${collabNote ? " (" + collabNote + ")" : ""}\n` : ""}${alert.collab_peer_agreement !== undefined && alert.collab_peer_agreement !== null ? `对端匹配度: ${Number(alert.collab_peer_agreement).toFixed(4)}\n` : ""}进程数: ${alert.process_count || 0}
可疑网络连接: ${alert.network_count || 0}
${alert.spectrogram_path ? `频谱图: ${alert.spectrogram_path}\n` : ""}${fingerprintText}
Top 进程:
${processList}
`.trim();

    try {
      const info = await this.transporter.sendMail({
        from: this.config.smtp.from || `"Acoustic Detector" <${this.config.smtp.user}>`,
        to: to.join(", "),
        subject,
        html,
        text,
      });
      this._lastSentAt = Date.now();
      this._sentIds.add(alert.id);
      console.log(`[Mailer] 告警邮件已发送 ID=${alert.id} 消息ID=${info.messageId}`);
      return true;
    } catch (e) {
      console.error(`[Mailer] 发送告警邮件失败 ID=${alert.id}: ${e.message}`);
      return false;
    }
  }

  _formatProcessTree(nodes, depth = 0, limit = 30) {
    const lines = [];
    const indent = "  ".repeat(depth);

    const flat = [];
    const traverse = (arr, d) => {
      for (const n of arr || []) {
        flat.push({ node: n, d });
        if (n.children && n.children.length) traverse(n.children, d + 1);
        if (flat.length >= limit) return;
      }
    };
    traverse(nodes, 0);

    for (const { node, d } of flat.slice(0, limit)) {
      const ind = "  ".repeat(d);
      const mem = node.memory_rss_bytes
        ? ` [${(node.memory_rss_bytes / 1024 / 1024).toFixed(1)}MB]`
        : "";
      const cmd = node.cmdline ? ` :: ${String(node.cmdline).slice(0, 100)}` : "";
      lines.push(`${ind}PID=${node.pid} ${node.name || "(未知)"}${mem}${cmd}`);
    }
    return lines.join("\n");
  }
}

module.exports = Mailer;
