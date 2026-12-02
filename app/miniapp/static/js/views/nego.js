import { miniappApi } from "../api.js";
import { isEn, pickLang, t } from "../i18n.js";
import { svgIcon } from "../icons.js";
import {
  esc,
  fmtInt,
  fmtMoney,
  renderErrorRetryCard,
  renderRunbookReadinessBar,
  runLockedButton,
} from "../utils.js";

let _state = {
  schedule: null,
  loading: false,
  error: "",
  viewMode: "today", // "today" | "trading_day" | "weekly"
  expanded: {},
  rbPreviewOpen: false,
  rbPreviewLoading: false,
  rbPreviewError: "",
  rbPreviewData: null,
  calOffset: 0,
  calCache: {},
  calLoading: false,
  selectedCalDate: null,
  weeklyHistory: null,
  weeklyHistoryLoading: false,
  selectedWeekDir: null,
  appliedDeepLinkKey: "",
};

const NEGO_DONE_STATES = new Set([
  "AMENDED",
  "DONE",
  "NO_CHANGE",
  "NO_ORDERS",
  "RUNNING",
  "MISSED_WINDOW",
  "MARKET_CLOSED",
]);
const RB_DONE_STATES = new Set(["DONE", "NO_EXITS", "RUNNING", "MISSED_WINDOW", "CANCELLED"]);

const STATUS_STYLE = {
  PENDING: { ico: "schedule", cls: "pill-sky" },
  AUTO_PENDING: { ico: "schedule", cls: "pill-sky" },
  RUNNING: { ico: "refresh", cls: "pill-amber" },
  AMENDED: { ico: "check", cls: "pill-green" },
  NO_CHANGE: { ico: "check", cls: "pill-green" },
  NO_ORDERS: { ico: "check", cls: "pill-green" },
  DONE: { ico: "check", cls: "pill-green" },
  NO_EXITS: { ico: "check", cls: "pill-green" },
  ALL_READY: { ico: "check", cls: "pill-green" },
  REMINDED: { ico: "bell", cls: "pill-amber" },
  REMINDER_SKIPPED: { ico: "check", cls: "pill-muted" },
  DISABLED: { ico: "x", cls: "pill-muted" },
  SKIPPED: { ico: "x", cls: "pill-muted" },
  SKIPPED_STALE_RUNBOOK: { ico: "alert", cls: "pill-amber" },
  BLOCKED_NOT_READY: { ico: "alert", cls: "pill-red" },
  BLOCKED_KILL_SWITCH: { ico: "shieldAlert", cls: "pill-red" },
  MISSED_WINDOW: { ico: "schedule", cls: "pill-muted" },
  MARKET_CLOSED: { ico: "moon", cls: "pill-muted" },
  CANCELLED: { ico: "x", cls: "pill-muted" },
  PARTIAL_ERROR: { ico: "alert", cls: "pill-red" },
  ERROR: { ico: "alert", cls: "pill-red" },
  RECORDED: { ico: "check", cls: "pill-green" },
  OK: { ico: "check", cls: "pill-green" },
  UPDATED: { ico: "sparkles", cls: "pill-green" },
  FAILED: { ico: "alert", cls: "pill-red" },
};

function statusBadge(status, counts = {}, isRunbook = false, postCloseSummary = null, row = null) {
  const st = String(status || "PENDING").toUpperCase();
  const meta = STATUS_STYLE[st] || { ico: "schedule", cls: "pill-muted" };
  let detail = t(`sched.status.${st}`);
  if (detail === `sched.status.${st}`) detail = st;

  if (row && row.kind === "eod" && st === "RECORDED") {
    detail =
      row.netEquity != null
        ? `Net Eq ฿${fmtInt(row.netEquity)}`
        : t("sched.status.RECORDED");
  } else if (st === "AMENDED") {
    detail = pickLang(
      `แก้ ${counts.amended || 0}${(counts.no_change || 0) > 0 ? ` · ตรง ${counts.no_change}` : ""}`,
      `Amended ${counts.amended || 0}${(counts.no_change || 0) > 0 ? ` · OK ${counts.no_change}` : ""}`
    );
  } else if (postCloseSummary && st === "DONE") {
    detail = pickLang(
      `ยกเลิก ${postCloseSummary.cancelled || 0} · คืน SBL ${postCloseSummary.returned || 0}`,
      `Cancel ${postCloseSummary.cancelled || 0} · SBL ${postCloseSummary.returned || 0}`
    );
  } else if (isRunbook && st === "DONE") {
    const sent = Number(counts.executed || 0) + Number(counts.adjusted || 0);
    detail = pickLang(`ส่ง ${sent} รายการ`, `Sent ${sent}`);
  }
  return `<span class="pill ${meta.cls}">${svgIcon(meta.ico, 12)} ${esc(detail)}</span>`;
}

function rbGuardMeta(status) {
  const map = {
    READY: { th: "พร้อมส่ง", en: "Ready", cls: "pill-green" },
    ADJUSTED_VOL: { th: "ปรับตามพอร์ต", en: "Vol Adjusted", cls: "pill-amber" },
    SKIPPED_ALREADY_ORDERED: { th: "มีคำสั่งแล้ว", en: "Already Ordered", cls: "pill-muted" },
    SKIPPED_NOT_HELD: { th: "ไม่มีหุ้นในพอร์ต", en: "Not Held", cls: "pill-muted" },
    SKIPPED_ODD_LOT: { th: "เศษหุ้น <100", en: "Odd Lot <100", cls: "pill-muted" },
    BROKER_UNAVAILABLE: { th: "ยังไม่เชื่อมต่อ", en: "Disconnected", cls: "pill-red" },
  };
  const m = map[status];
  if (!m) return { text: status, cls: "pill-muted" };
  return { text: isEn() ? m.en : m.th, cls: m.cls };
}

function renderRunbookPreviewSection() {
  if (!_state.rbPreviewOpen) return "";
  const p = _state.rbPreviewData;
  if (_state.rbPreviewLoading && !p) {
    return `<div class="muted" style="font-size:12px;margin-top:8px">${esc(pickLang("กำลังตรวจแผนเช้าและเทียบกับพอร์ตจริง...", "Checking morning plan against live holdings..."))}</div>`;
  }
  if (_state.rbPreviewError) {
    return `<div class="txt-red" style="font-size:12px;margin-top:8px">${svgIcon("alert", 13)} ${esc(_state.rbPreviewError)}</div>`;
  }
  if (!p) return "";

  const items = Array.isArray(p.items) ? p.items : [];
  return `
    <div style="border-top:1px solid var(--border);margin-top:8px;padding-top:8px">
      <div class="field-row" style="justify-content:space-between;margin-bottom:6px">
        <strong style="font-size:12px">${esc(pickLang("พรีวิวแผนขายวันนี้", "Runbook Exit Preview"))} (${esc(p.as_of || "—")})</strong>
        <button id="rb-preview-close-btn" class="btn btn-ghost btn-xs" type="button">${esc(t("common.hide"))}</button>
      </div>
      ${renderRunbookReadinessBar(p)}
      ${
        !p.ledger_available
          ? `<div class="txt-red" style="font-size:12px">${svgIcon("alert", 13)} ${esc(p.ledger_error || pickLang("ไม่พบไฟล์ positions_ledger.json", "positions_ledger.json not found"))}</div>`
          : items.length === 0
            ? `<div class="muted" style="font-size:12px">${esc(pickLang("วันนี้ไม่มีรายการขายหรือปิดสถานะในแผน", "No Sell/Cover exits scheduled today"))}</div>`
            : `<div class="checklist-items" style="margin-top:4px">
                 ${items
                   .map((it) => {
                     const gm = rbGuardMeta(it.guard_status);
                     const lureStr = it.lure_price != null ? ` @ ฿${fmtMoney(it.lure_price)}` : "";
                     return `
                       <div class="checklist-item-line">
                         <span><strong>${esc(it.symbol)}</strong> ${esc(it.action)} (${esc(String(it.broker || "").toUpperCase())}) · ${esc(pickLang("ส่ง", "Send"))} <strong>${fmtInt(it.net_send_vol)}</strong>${lureStr}</span>
                         <span class="pill ${gm.cls}">${esc(gm.text)}${it.quote_ok === false ? " (No Quote)" : ""}</span>
                       </div>
                     `;
                   })
                   .join("")}
               </div>`
      }
    </div>
  `;
}

function hhmmToMinutes(hhmm) {
  const m = String(hhmm || "").trim().match(/^(\d{1,2}):(\d{2})$/);
  if (!m) return null;
  const h = Number(m[1]);
  const mins = Number(m[2]);
  if (!Number.isFinite(h) || !Number.isFinite(mins)) return null;
  return h * 60 + mins;
}

function fmtMinutes(totalMins) {
  const h = Math.floor(totalMins / 60);
  const m = totalMins % 60;
  return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}`;
}

function normalizePeriodRange(raw, fallback = "") {
  const s = String(raw || fallback || "").trim();
  if (!s) return "";
  return s.replace(/\s*[–—-]\s*/g, "–");
}

function formatHalfHourSlot(hhmm) {
  const mins = hhmmToMinutes(hhmm);
  if (mins === null) return String(hhmm || "");
  const slotStart = Math.floor(mins / 30) * 30;
  return `${fmtMinutes(slotStart)}–${fmtMinutes(slotStart + 30)}`;
}

function formatSec(ms) {
  if (ms == null || !Number.isFinite(Number(ms))) return "—";
  return `${(Number(ms) / 1000).toFixed(1)}s`;
}

function resolveDayType(d) {
  if (!d) return "TRADING_DAY";
  const explicit = String(d.day_type || "").toUpperCase();
  if (["TRADING_DAY", "SATURDAY", "SUNDAY", "MARKET_HOLIDAY"].includes(explicit)) {
    return explicit;
  }
  const rb = d.runbook_exit;
  if (d.is_holiday === true || (rb && (rb.is_holiday || rb.market_phase === "HOLIDAY"))) {
    return "MARKET_HOLIDAY";
  }
  if (typeof d.weekday === "number") {
    if (d.weekday === 5) return "SATURDAY";
    if (d.weekday === 6) return "SUNDAY";
  }
  if (d.daily_date && /^\d{4}-\d{2}-\d{2}/.test(String(d.daily_date))) {
    const dt = new Date(`${String(d.daily_date).slice(0, 10)}T12:00:00+07:00`);
    const jsDay = dt.getDay(); // 0=Sun, 6=Sat
    if (jsDay === 6) return "SATURDAY";
    if (jsDay === 0) return "SUNDAY";
  }
  if (d.is_weekday === false || (rb && rb.market_phase === "WEEKEND")) {
    return "SATURDAY";
  }
  if (d.is_trading_day === false) {
    return "MARKET_HOLIDAY";
  }
  return "TRADING_DAY";
}

function isScheduleMarketClosed(d) {
  return resolveDayType(d) !== "TRADING_DAY";
}

function buildSuggestEntryCompactText(row) {
  const se = row && row.suggestEntry;
  if (!se) return "";
  const parts = [];
  if (row.baseElapsedMs != null && se.elapsed_ms != null) {
    parts.push(
      pickLang(
        `งานหลัก ${formatSec(row.baseElapsedMs)} + สแกนเข้า ${formatSec(se.elapsed_ms)}`,
        `Core ${formatSec(row.baseElapsedMs)} + Entry ${formatSec(se.elapsed_ms)}`
      )
    );
  } else if (se.elapsed_ms != null) {
    parts.push(`Entry ${formatSec(se.elapsed_ms)}`);
  }
  if (Number(se.selectable_count || 0) > 0) {
    const tks =
      Array.isArray(se.selectable_tickers) && se.selectable_tickers.length > 0
        ? ` (${se.selectable_tickers.slice(0, 3).join(", ")})`
        : "";
    parts.push(
      pickLang(
        `พบ ${se.selectable_count} หุ้นเข้าเกณฑ์${tks}`,
        `${se.selectable_count} candidates ready${tks}`
      )
    );
  } else if (se.status === "DISABLED") {
    parts.push(pickLang("ปิดสแกนเข้า", "Entry scan off"));
  }
  return parts.join(" · ");
}

function renderSuggestEntryDetails(row) {
  const se = row && row.suggestEntry;
  if (!se) return "";
  const st = String(se.status || "—").toUpperCase();
  const stCls =
    st === "ALERT_READY"
      ? "pill-green"
      : st === "ERROR" || st === "TIMEOUT"
        ? "pill-red"
        : "pill-muted";
  const stText =
    st === "ALERT_READY"
      ? pickLang(`พบ ${se.selectable_count || 0} หุ้น`, `${se.selectable_count || 0} ready`)
      : st === "NO_CANDIDATES"
        ? pickLang("ยังไม่เข้าเกณฑ์", "No matches")
        : st === "SKIPPED_HOLD_CASH"
          ? "Hold Cash"
          : st === "SKIPPED_QUOTA_FULL"
            ? pickLang("เต็มโควตาพอร์ต", "Slots full")
            : st === "DISABLED"
              ? pickLang("ปิดแจ้งเตือน", "Disabled")
              : st === "TIMEOUT"
                ? "Timeout"
                : st;
  const tickers = Array.isArray(se.selectable_tickers) ? se.selectable_tickers : [];
  const timingStr =
    row.baseElapsedMs != null && se.elapsed_ms != null
      ? `${formatSec(row.baseElapsedMs)} + ${formatSec(se.elapsed_ms)} = ${formatSec(row.totalElapsedMs ?? Number(row.baseElapsedMs) + Number(se.elapsed_ms))}`
      : se.elapsed_ms != null
        ? formatSec(se.elapsed_ms)
        : "—";

  return `
    <div style="border-top:1px dashed var(--border);margin-top:6px;padding-top:6px">
      <div class="checklist-item-line">
        <span><strong>${esc(pickLang("สแกนหุ้นเข้าเกณฑ์", "Suggest Entry"))} (S${esc(String(se.stage_reached ?? 0))})</strong></span>
        <span class="pill ${stCls}">${esc(stText)}</span>
      </div>
      <div class="checklist-item-line">
        <span>${esc(pickLang("เวลาประมวลผล", "Elapsed"))}</span>
        <span class="muted">${esc(timingStr)}</span>
      </div>
      ${
        tickers.length > 0
          ? `<div class="field-row" style="gap:5px;flex-wrap:wrap;margin:4px 0">${tickers
              .map((tk) => `<span class="pill pill-green">${esc(tk)}</span>`)
              .join("")}</div>`
          : ""
      }
      ${se.reason ? `<div class="muted" style="font-size:11.5px">${esc(se.reason)}</div>` : ""}
      <div class="field-row" style="gap:6px;flex-wrap:wrap;margin-top:6px">
        <button class="pill-btn pill-sky" data-open-suggest-entry="1" type="button">${svgIcon("sparkles", 13)} ${esc(t("sched.openSuggest"))}</button>
      </div>
    </div>
  `;
}

/** Build ONLY trading-day jobs (Mon-Fri open SET market, 07:00 - 17:30). Never includes Weekly. */
function buildDailyTradingRows(d, { allowClosedPreconfig = false } = {}) {
  if (!d) return [];
  const rows = [];
  const isMarketClosed = isScheduleMarketClosed(d);

  const morningPipe = d.daily_morning;
  if (morningPipe) {
    const mTime = morningPipe.scheduled_time || "07:00";
    const mPeriod = formatHalfHourSlot(mTime);
    const mStartM = hhmmToMinutes(mPeriod.slice(0, 5)) ?? 420;
    const mRawSt = String(morningPipe.status || "PENDING").toUpperCase();
    const mSt = isMarketClosed && mRawSt === "PENDING" ? "MARKET_CLOSED" : mRawSt;
    const mDone = mRawSt === "OK" || mRawSt === "FAILED" || (isMarketClosed && mRawSt === "PENDING");
    const mStarted = morningPipe.started ? String(morningPipe.started).replace("T", " ").slice(0, 16) : "";
    rows.push({
      id: "daily_morning",
      kind: "daily_morning",
      phaseGroup: "pre_market",
      sortKeyNum: mStartM * 10,
      period: mPeriod,
      title: t("sched.morningTitle"),
      subtitle: t("sched.morningSub"),
      tag: { text: "MORNING", cls: "pill-sky" },
      timeText:
        morningPipe.ran_today && mStarted
          ? pickLang(`เสร็จ ${mStarted.slice(11, 16)}`, `Done ${mStarted.slice(11, 16)}`)
          : pickLang(`เริ่ม ${mTime}`, `Starts ${mTime}`),
      status: mSt,
      counts: {},
      pipelineData: morningPipe,
      enabled: true,
      canToggle: false,
      isDone: mDone,
      isActiveNow: false,
      canRunNow: false,
      items: [],
      error: morningPipe.failed ? `Stage ${morningPipe.failed_stage || "?"} failed` : "",
      brokerErrors: {},
      lineStatus: "",
    });
  }

  const pm = d.premarket_reminder;
  if (pm) {
    const pmStart = pm.reminder_time || "09:30";
    const pmEnd = pm.window_end || "09:55";
    const pmStartM = hhmmToMinutes(pmStart) ?? 570;
    const rawPmSt = String(pm.today_status || "PENDING").toUpperCase();
    const pmSt =
      isMarketClosed || rawPmSt === "MARKET_CLOSED"
        ? "MARKET_CLOSED"
        : rawPmSt === "KILL_SWITCH_ACTIVE"
          ? "BLOCKED_KILL_SWITCH"
          : rawPmSt;
    const pmDone = new Set([
      "ALL_READY",
      "REMINDED",
      "REMINDER_SKIPPED",
      "MISSED_WINDOW",
      "MARKET_CLOSED",
      "DISABLED",
      "BLOCKED_KILL_SWITCH",
    ]).has(pmSt);
    const pmRes = pm.last_result && pm.last_result.date === d.daily_date ? pm.last_result : null;
    const pmCheckedAt = pmRes?.checked_at ? String(pmRes.checked_at).slice(11, 16) : "";
    rows.push({
      id: "premarket_reminder",
      kind: "premarket_reminder",
      phaseGroup: "pre_market",
      sortKeyNum: pmStartM * 10,
      period: `${pmStart}–${pmEnd}`,
      title: t("sched.premarketTitle"),
      subtitle: t("sched.premarketSub"),
      tag: { text: "LOGIN", cls: "pill-sky" },
      timeText: pmCheckedAt
        ? pickLang(`ตรวจ ${pmCheckedAt}`, `Checked ${pmCheckedAt}`)
        : pickLang(`เช็ก ${pmStart}`, `Check ${pmStart}`),
      status: pmSt,
      counts: {},
      premarketData: pm,
      enabled: Boolean(pm.enabled && pm.event_enabled !== false),
      canToggle: false,
      isDone: pmDone,
      isActiveNow: false,
      canRunNow: false,
      items: [],
      error: "",
      brokerErrors: {},
      lineStatus: "",
    });
  }

  const sentCheck = d.daily_sentiment_check;
  if (sentCheck) {
    const runs = Array.isArray(sentCheck.runs_today) ? sentCheck.runs_today : [];
    const amRuns = runs.filter((r) => String(r.slot || "") < "11:00");
    const pmRuns = runs.filter((r) => String(r.slot || "") >= "11:00");
    const scLabel =
      sentCheck.latest_score != null
        ? pickLang(
            `F&G ล่าสุด ${sentCheck.latest_score}${sentCheck.latest_report_date ? ` (${sentCheck.latest_report_date})` : ""}`,
            `Latest F&G ${sentCheck.latest_score}${sentCheck.latest_report_date ? ` (${sentCheck.latest_report_date})` : ""}`
          )
        : t("sched.blsSub");

    const buildSentRow = (rowId, periodLbl, titleLbl, sortKey, phaseGrp, slotRuns, defaultTimeLbl) => {
      const lastSlotRun = slotRuns.length ? slotRuns[slotRuns.length - 1] : null;
      const changed = slotRuns.some((r) => Boolean(r.changed));
      const failed = slotRuns.some((r) => Boolean(r.failed));
      const rawSt = failed ? "FAILED" : changed ? "UPDATED" : lastSlotRun ? "OK" : "PENDING";
      const st = isMarketClosed && rawSt === "PENDING" ? "MARKET_CLOSED" : rawSt;
      const done = st !== "PENDING";
      rows.push({
        id: rowId,
        kind: "sentiment_check",
        phaseGroup: phaseGrp,
        sortKeyNum: sortKey,
        period: periodLbl,
        title: titleLbl,
        subtitle: scLabel,
        tag: { text: changed ? "F&G NEW" : "BLS F&G", cls: changed ? "pill-green" : "pill-sky" },
        timeText: lastSlotRun
          ? pickLang(
              `${changed ? "อัปเดต" : "ตรวจ"} ${lastSlotRun.slot || ""}`,
              `${changed ? "Updated" : "Checked"} ${lastSlotRun.slot || ""}`
            )
          : defaultTimeLbl,
        status: st,
        counts: {},
        sentimentData: { ...sentCheck, slotRuns },
        enabled: true,
        canToggle: false,
        isDone: done,
        isActiveNow: false,
        canRunNow: false,
        items: [],
        error: failed ? pickLang("ตรวจบทวิเคราะห์ BLS ไม่สำเร็จ", "BLS sentiment check failed") : "",
        brokerErrors: {},
        lineStatus: "",
      });
    };

    buildSentRow(
      "bls_sentiment_preopen",
      "09:40",
      t("sched.blsPreTitle"),
      580 * 10 + 1,
      "pre_market",
      amRuns,
      pickLang("เช็ก 09:40", "Check 09:40")
    );
    buildSentRow(
      "bls_sentiment_midday",
      "12:45–13:30",
      t("sched.blsMidTitle"),
      765 * 10 + 1,
      "market",
      pmRuns,
      pickLang("เช็ก 12:45 & 13:30", "Check 12:45 & 13:30")
    );
  }

  const rb = d.runbook_exit;
  if (rb) {
    const q = rb.queue;
    const autoEnabled = rb.auto_enabled !== false;
    const isHoliday = Boolean(rb.is_holiday || rb.market_phase === "HOLIDAY" || rb.market_phase === "WEEKEND");
    const st =
      isHoliday && !q
        ? "MARKET_CLOSED"
        : q
          ? String(q.status || "PENDING").toUpperCase()
          : autoEnabled
            ? "PENDING"
            : "DISABLED";
    const isDone = RB_DONE_STATES.has(st) || isHoliday;
    const canRunNow = Boolean(
      !isHoliday &&
        (!q ||
          [
            "PENDING",
            "AUTO_PENDING",
            "BLOCKED_NOT_READY",
            "BLOCKED_KILL_SWITCH",
            "SKIPPED_STALE_RUNBOOK",
            "MISSED_WINDOW",
          ].includes(st))
    );
    const period = q ? `${q.window_start || "10:00"}–${q.window_end || "10:30"}` : "10:00–10:30";
    const startM = hhmmToMinutes(period.slice(0, 5)) ?? 600;
    rows.push({
      id: "runbook_exit",
      kind: "runbook",
      phaseGroup: "market",
      sortKeyNum: startM * 10,
      period,
      title: t("sched.runbookExitTitle"),
      subtitle: "",
      tag: { text: "EXIT", cls: "pill-sky" },
      timeText: q?.finished_at
        ? pickLang(`เสร็จ ${q.finished_at.slice(0, 5)}`, `Done ${q.finished_at.slice(0, 5)}`)
        : q?.scheduled_time
          ? pickLang(`นัด ${q.scheduled_time}`, `At ${q.scheduled_time}`)
          : pickLang("อัตโนมัติ", "Auto"),
      status: st,
      counts: (q && q.counts) || {},
      enabled: autoEnabled,
      canToggle: !isDone || (allowClosedPreconfig && isMarketClosed),
      isDone,
      isActiveNow: false,
      canRunNow,
      items: (q && Array.isArray(q.items) && q.items) || [],
      error: q?.error || "",
      brokerErrors: (q && q.broker_errors) || {},
      lineStatus: q?.line_status || "",
      baseElapsedMs: q?.base_elapsed_ms ?? null,
      totalElapsedMs: q?.total_elapsed_ms ?? null,
      suggestEntry: q?.suggest_entry || null,
    });
  }

  const windows = (d.windows || []).filter((w) => w.tradable !== false && w.id !== "w3_lunch");
  windows.forEach((w, idx) => {
    const run = w.run || {};
    const rawWinSt = String(run.status || (w.enabled ? "PENDING" : "DISABLED")).toUpperCase();
    const st = isMarketClosed && rawWinSt === "PENDING" ? "MARKET_CLOSED" : rawWinSt;
    const isDone = NEGO_DONE_STATES.has(st);
    const period =
      w.id === "w6_post_close" || w.mode === "post_close"
        ? "16:30–17:00"
        : normalizePeriodRange(w.period, w.start && w.end ? `${w.start}–${w.end}` : "");
    const startPart = period.slice(0, 5);
    const startM = hhmmToMinutes(startPart) ?? 1400 + idx;
    const isPostClose = w.mode === "post_close" || w.id === "w6_post_close";
    const subtitle =
      w.id === "w5_close" || w.mode === "match"
        ? t("sched.matchCloseSub")
        : isPostClose
          ? t("sched.postCloseSub")
          : "";
    const winTitle = isPostClose
      ? pickLang("เคลียร์คำสั่งค้าง & คืนหุ้น SBL", "Post-Close Cancel & SBL Return")
      : pickLang(`ปรับราคาอัตโนมัติ · ${w.label}`, `Auto-Nego · ${w.label}`);

    rows.push({
      id: w.id,
      kind: "nego",
      winMode: w.mode,
      phaseGroup: isPostClose ? "post_close" : "market",
      sortKeyNum: startM * 10 + 1 + idx * 0.01,
      period,
      title: winTitle,
      subtitle,
      tag: isPostClose
        ? { text: pickLang("หลังปิด", "POST-CLOSE"), cls: "pill-green" }
        : w.mode === "match"
          ? { text: "MATCH", cls: "pill-sky" }
          : { text: pickLang("ปรับราคา", "LURE"), cls: "pill-amber" },
      timeText: run.finished_at
        ? pickLang(`เสร็จ ${run.finished_at.slice(0, 5)}`, `Done ${run.finished_at.slice(0, 5)}`)
        : run.scheduled_time
          ? pickLang(`นัด ${run.scheduled_time}`, `At ${run.scheduled_time}`)
          : "—",
      status: st,
      counts: run.counts || {},
      postCloseSummary: run.post_close_summary || null,
      enabled: Boolean(w.enabled),
      canToggle: !isDone || (allowClosedPreconfig && isMarketClosed),
      isDone,
      isActiveNow: Boolean(w.in_window_now),
      canRunNow: !isDone,
      items: Array.isArray(run.items) ? run.items : [],
      error: run.error || "",
      brokerErrors: run.broker_errors || {},
      lineStatus: run.line_status || "",
      baseElapsedMs: run.base_elapsed_ms ?? null,
      totalElapsedMs: run.total_elapsed_ms ?? null,
      suggestEntry: isPostClose ? null : run.suggest_entry || null,
    });
  });

  const eod = d.eod;
  if (eod) {
    const eodTime = eod.push_time || "17:05";
    const eodPeriod = formatHalfHourSlot(eodTime);
    const eodStartM = hhmmToMinutes(eodPeriod.slice(0, 5)) ?? 1020;
    const lastRes = eod.last_result && eod.last_result.date === d.daily_date ? eod.last_result : null;
    const todayEq = eod.today_net_equity || null;
    const isDoneToday = Boolean(lastRes || todayEq || eod.last_sent_date === d.daily_date);
    const eodAutoEnabled = eod.enabled !== false;
    const netEq = todayEq?.total_net_equity ?? lastRes?.net_equity ?? null;
    const eodSt =
      isMarketClosed && !isDoneToday
        ? "MARKET_CLOSED"
        : isDoneToday
          ? "RECORDED"
          : eodAutoEnabled
            ? "PENDING"
            : "DISABLED";
    const execAt = todayEq?.recorded_at || lastRes?.executed_at || "";
    rows.push({
      id: "eod_summary",
      kind: "eod",
      phaseGroup: "post_close",
      sortKeyNum: eodStartM * 10 + 2,
      period: eodPeriod,
      title: t("sched.eodTitle"),
      subtitle: "",
      tag: { text: "EOD", cls: "pill-sky" },
      timeText: execAt
        ? pickLang(
            `บันทึก ${String(execAt).slice(11, 16) || execAt.slice(0, 5)}`,
            `Logged ${String(execAt).slice(11, 16) || execAt.slice(0, 5)}`
          )
        : pickLang(`เริ่ม ${eodTime}`, `At ${eodTime}`),
      status: eodSt,
      counts: lastRes?.counts || {},
      netEquity: netEq,
      eodData: {
        lastResult: lastRes,
        todayNetEquity: todayEq,
        csvPath: eod.csv_path || "data/net_equity_history.csv",
        linePushEnabled: Boolean(eod.line_push_enabled),
      },
      enabled: eodAutoEnabled,
      canToggle: (!isDoneToday && !isMarketClosed) || (allowClosedPreconfig && isMarketClosed),
      isDone: isDoneToday || isMarketClosed,
      isActiveNow: false,
      canRunNow: !isMarketClosed,
      items: [],
      error: "",
      brokerErrors: {},
      lineStatus: "",
    });
  }

  const pipe = d.daily_eod_sync || d.daily_pipeline;
  if (pipe) {
    const pTime = pipe.scheduled_time || "17:30";
    const pipePeriod = formatHalfHourSlot(pTime);
    const pipeStartM = hhmmToMinutes(pipePeriod.slice(0, 5)) ?? 1050;
    const rawSt = String(pipe.status || "PENDING").toUpperCase();
    const pSt = isMarketClosed && rawSt === "PENDING" ? "MARKET_CLOSED" : rawSt;
    const pDone = rawSt === "OK" || rawSt === "FAILED" || (isMarketClosed && rawSt === "PENDING");
    const startedStr = pipe.started ? String(pipe.started).replace("T", " ").slice(0, 16) : "";
    rows.push({
      id: "daily_pipeline",
      kind: "pipeline",
      phaseGroup: "post_close",
      sortKeyNum: pipeStartM * 10 + 3,
      period: pipePeriod,
      title: t("sched.dataSyncTitle"),
      subtitle: t("sched.dataSyncSub"),
      tag: { text: "DATA SYNC", cls: "pill-muted" },
      timeText:
        pipe.ran_post_close_today && startedStr
          ? pickLang(`เสร็จ ${startedStr.slice(11, 16)}`, `Done ${startedStr.slice(11, 16)}`)
          : pickLang(`เริ่ม ${pTime}`, `At ${pTime}`),
      status: pSt,
      counts: {},
      pipelineData: pipe,
      enabled: true,
      canToggle: false,
      isDone: pDone,
      isActiveNow: false,
      canRunNow: false,
      items: [],
      error: pipe.failed ? `Stage ${pipe.failed_stage || "?"} failed` : "",
      brokerErrors: {},
      lineStatus: "",
    });
  }

  rows.sort((a, b) => a.sortKeyNum - b.sortKeyNum);
  return rows;
}

/** Build ONLY Saturday Weekly Pipeline row. */
function buildWeeklyRows(d, { isSaturdayToday = false } = {}) {
  if (!d) return [];
  const weeklyPipe = d.weekly_pipeline;
  if (!weeklyPipe && !d.next_week_market) return [];
  const wp = weeklyPipe || {};
  const enr = wp.enrichment || {};
  const nw = wp.next_week_market || d.next_week_market || {};
  const cb = enr.closed_breakouts || {};
  const uni = enr.universe || {};
  const wSt = isSaturdayToday
    ? String(wp.today_status || (wp.ran_today ? wp.status : "PENDING") || "PENDING").toUpperCase()
    : String(wp.status || "PENDING").toUpperCase();
  const wStarted = wp.started ? String(wp.started).replace("T", " ").slice(0, 16) : "";
  const subParts = [];
  if (uni.label_th) {
    const uniLbl = isEn() ? String(uni.label_th).replace(/หุ้น/g, "stocks") : uni.label_th;
    subParts.push(`Universe ${uniLbl}`);
  }
  if (cb.total != null) {
    subParts.push(
      pickLang(
        `ปิด Breakout ${cb.total} ตัว (L${cb.long || 0}/S${cb.short || 0})`,
        `Closed Breakouts ${cb.total} (L${cb.long || 0}/S${cb.short || 0})`
      )
    );
  }
  return [
    {
      id: "weekly_pipeline",
      kind: "weekly_pipeline",
      phaseGroup: "weekly",
      sortKeyNum: 540,
      period: pickLang("เสาร์ 09:00", "Sat 09:00"),
      title: t("sched.weeklyTitle"),
      subtitle: subParts.join(" · ") || t("sched.weeklySub"),
      tag: { text: "WEEKLY", cls: "pill-sky" },
      timeText: wStarted
        ? pickLang(`รอบล่าสุด ${wStarted}`, `Last ${wStarted}`)
        : pickLang("เสาร์ 09:00", "Sat 09:00"),
      status: wSt,
      counts: {},
      weeklyData: { ...wp, next_week_market: nw },
      enabled: true,
      canToggle: false,
      isDone: wSt === "OK" || wSt === "FAILED",
      isActiveNow: false,
      canRunNow: false,
      items: [],
      error: wp.failed ? pickLang("รอบรายสัปดาห์ขัดข้อง", "Weekly pipeline failed") : "",
      brokerErrors: {},
      lineStatus: "",
    },
  ];
}

function renderWeeklyCalendarCard(cal, state) {
  if (!cal || !Array.isArray(cal.days) || !cal.days.length) return "";
  const rangeLbl = isEn() ? cal.range_label_en || cal.range_label_th : cal.range_label_th;
  const days = cal.days;
  const selectedDay =
    days.find((dy) => dy.date === state.selectedCalDate) ||
    days.find((dy) => dy.is_today) ||
    days.find((dy) => dy.is_holiday) ||
    days[0];

  const describeDay = (dy) => {
    if (!dy) return "";
    const dateShort = isEn() ? dy.short_en || dy.date : dy.short_th || dy.date;
    const todayPrefix = dy.is_today ? `${t("sched.todayBadge")} · ` : "";
    if (dy.day_type === "MARKET_HOLIDAY") {
      const hName = dy.holiday_name ? `: ${dy.holiday_name}` : "";
      return `${todayPrefix}${dateShort} — ${t("sched.dayHolidayDesc")}${hName}`;
    }
    if (dy.day_type === "WEEKEND") {
      return `${todayPrefix}${dateShort} — ${
        dy.has_weekly_job ? t("sched.daySatWeeklyDesc") : t("sched.dayWeekendDesc")
      }`;
    }
    return `${todayPrefix}${dateShort} — ${t("sched.dayTradingDesc")}`;
  };

  const holList = Array.isArray(cal.holidays) ? cal.holidays : [];
  const holSummaryHtml =
    holList.length && !(selectedDay && selectedDay.is_holiday)
      ? `<div class="muted" style="font-size:11px;margin-top:4px">${esc(
          t("sched.holidaysNote", {
            list: holList
              .map(
                (h) =>
                  `${isEn() ? h.short_en || h.short_th : h.short_th} (${
                    h.holiday_name || pickLang("วันหยุดตลาด", "Holiday")
                  })`
              )
              .join(", "),
          })
        )}</div>`
      : "";

  return `
    <section id="sched-week-calendar-card" class="card week-cal-card" data-week-offset="${esc(cal.week_offset ?? state.calOffset)}">
      <div class="week-cal-head">
        <div class="week-cal-title-wrap">
          <div class="card-title" style="font-size:14px">${svgIcon("calendar", 15)} <span>${esc(t("sched.weekCalTitle"))}</span></div>
          <span class="week-cal-range">${esc(rangeLbl || "")}${cal.is_current_week ? ` · ${esc(t("sched.thisWeek"))}` : ""}</span>
        </div>
        <div class="week-cal-nav">
          <button id="sched-cal-prev" class="week-cal-nav-btn" type="button" ${state.calLoading || state.calOffset <= -12 ? "disabled" : ""} aria-label="${esc(t("sched.prevWeek"))}" title="${esc(t("sched.prevWeek"))}">${svgIcon("chevronLeft", 15)}</button>
          ${
            state.calOffset !== 0
              ? `<button id="sched-cal-today" class="week-cal-reset-btn" type="button" ${state.calLoading ? "disabled" : ""}>${esc(t("sched.thisWeek"))}</button>`
              : ""
          }
          <button id="sched-cal-next" class="week-cal-nav-btn" type="button" ${state.calLoading || state.calOffset >= 26 ? "disabled" : ""} aria-label="${esc(t("sched.nextWeek"))}" title="${esc(t("sched.nextWeek"))}">${svgIcon("chevronRight", 15)}</button>
        </div>
      </div>

      <div class="week-cal-grid" role="grid" aria-label="${esc(t("sched.weekCalTitle"))}">
        ${days
          .map((dy) => {
            const cls =
              dy.day_type === "MARKET_HOLIDAY"
                ? "is-holiday"
                : dy.day_type === "WEEKEND"
                  ? "is-weekend"
                  : "is-trading";
            const todayCls = dy.is_today ? "is-today" : "";
            const selCls = selectedDay && selectedDay.date === dy.date ? "is-selected" : "";
            const wdTxt = isEn() ? dy.weekday_en || "" : dy.weekday_th || "";
            const dotCls = dy.has_weekly_job ? "is-weekly-dot" : "";
            const ariaDesc = describeDay(dy);
            return `
              <button
                type="button"
                class="week-cal-cell ${cls} ${todayCls} ${selCls}"
                data-cal-date="${esc(dy.date)}"
                data-day-type="${esc(dy.day_type)}"
                aria-pressed="${selectedDay && selectedDay.date === dy.date ? "true" : "false"}"
                aria-label="${esc(ariaDesc)}"
                title="${esc(ariaDesc)}"
              >
                <span class="week-cal-wd">${esc(wdTxt)}</span>
                <span class="week-cal-day">${esc(dy.day_num ?? String(dy.date || "").slice(8, 10))}</span>
                <span class="week-cal-dot ${dotCls}" aria-hidden="true"></span>
              </button>
            `;
          })
          .join("")}
      </div>

      <div class="week-cal-legend">
        <span class="week-cal-legend-item"><span class="week-cal-swatch swatch-trading" aria-hidden="true"></span>${esc(t("sched.legendTrading"))}</span>
        <span class="week-cal-legend-item"><span class="week-cal-swatch swatch-weekend" aria-hidden="true"></span>${esc(t("sched.legendWeekend"))}</span>
        <span class="week-cal-legend-item"><span class="week-cal-swatch swatch-holiday" aria-hidden="true"></span>${esc(t("sched.legendHoliday"))}</span>
      </div>

      <div id="sched-cal-detail" class="week-cal-detail" aria-live="polite">
        ${esc(describeDay(selectedDay))}
        ${holSummaryHtml}
      </div>
    </section>
  `;
}

function renderNextWeekCalendarCard(nw, activeDate = "") {
  if (!nw || !nw.range_label_th) return "";
  const rangeLbl = isEn() ? nw.range_label_en || nw.range_label_th : nw.range_label_th;
  const holidays = Array.isArray(nw.holidays) ? nw.holidays : [];
  const openCount = Number(nw.open_count ?? 0);
  const totalWk = Number(nw.total_weekdays ?? 5);
  const isCurrentWeek = Boolean(
    activeDate && nw.week_start && nw.week_end && activeDate >= nw.week_start && activeDate <= nw.week_end
  );
  const calHeading = isCurrentWeek
    ? pickLang("ปฏิทินตลาด SET สัปดาห์นี้", "This Week SET Market Calendar")
    : t("sched.nextWeekCard");
  const subNote = holidays.length
    ? t("sched.holidaysNote", {
        list: holidays
          .map(
            (h) =>
              `${isEn() ? h.short_en || h.short_th : h.short_th} (${
                h.holiday_name || pickLang("วันหยุดตลาด", "Holiday")
              })`
          )
          .join(", "),
      })
    : t("sched.allOpenNote");

  return `
    <div class="next-week-card" data-next-week-calendar="1">
      <div class="field-row" style="justify-content:space-between;gap:8px;flex-wrap:wrap">
        <strong style="font-size:12.5px">${svgIcon("calendar", 14)} ${esc(calHeading)} (${esc(rangeLbl)})</strong>
        <div class="field-row" style="gap:6px">
          <span class="pill ${openCount === totalWk ? "pill-green" : "pill-amber"}">${esc(t("sched.openRatio", { open: openCount, total: totalWk }))}</span>
          ${!isCurrentWeek ? `<button id="sched-jump-next-week-btn" class="btn btn-ghost btn-xs" type="button">${esc(t("sched.jumpNextWeek"))}</button>` : ""}
        </div>
      </div>
      <div class="muted" style="font-size:11.5px;margin-top:4px">${esc(subNote)}</div>
    </div>
  `;
}

function renderClosedMarketHero(d, dayType) {
  const isHol = dayType === "MARKET_HOLIDAY";
  const holName = (d && d.holiday_name) || (d && d.runbook_exit && d.runbook_exit.holiday_name) || "";
  const nextLabel = isEn()
    ? (d && (d.next_trading_day_label_en || d.next_trading_day_label)) || ""
    : (d && d.next_trading_day_label) || "";
  const title = isHol
    ? holName
      ? `${t("sched.closedHolidayTitle")} — ${holName}`
      : t("sched.closedHolidayTitle")
    : dayType === "SUNDAY"
      ? t("sched.closedSundayTitle")
      : t("sched.closedHeroTitle");
  const nw = (d && (d.next_week_market || (d.weekly_pipeline && d.weekly_pipeline.next_week_market))) || null;

  return `
    <div class="sched-day-hero ${isHol ? "is-holiday" : ""}" data-sched-closed-hero="${esc(dayType)}">
      <div class="sched-day-hero-title">
        ${svgIcon("moon", 18)}
        <span>${esc(title)}</span>
      </div>
      <div class="muted" style="font-size:13px">${esc(t("sched.closedNoJobs"))}</div>
      ${
        nextLabel
          ? `<div class="field-row" style="gap:8px;flex-wrap:wrap;margin-top:2px">
               <span class="pill pill-sky">${svgIcon("calendar", 12)} ${esc(t("sched.nextOpen", { date: nextLabel }))}</span>
             </div>`
          : ""
      }
      ${renderNextWeekCalendarCard(nw, d && d.daily_date)}
    </div>
  `;
}

function renderRowDetails(row) {
  if (!_state.expanded[row.id]) return "";
  if (row.kind === "eod") {
    const info = row.eodData || {};
    const eq = info.todayNetEquity || {};
    const lr = info.lastResult || {};
    const cnt = lr.counts || {};
    const netEq = eq.total_net_equity ?? lr.net_equity ?? null;
    const kssM = eq.kss_margin_net_equity;
    const libC = eq.lib_cash_net_equity;
    const matched = eq.matched_orders ?? cnt.matched ?? 0;
    const open = eq.open_orders ?? cnt.open ?? 0;
    return `
      <div class="checklist-items" style="margin-top:8px">
        <div class="checklist-item-line">
          <span><strong>${esc(t("port.netEquity"))}</strong></span>
          <span><strong>${netEq != null ? `฿${fmtMoney(netEq)}` : esc(pickLang("ยังไม่มีข้อมูลวันนี้", "No snapshot yet"))}</strong></span>
        </div>
        ${
          kssM != null || libC != null
            ? `<div class="checklist-item-line">
                 <span>${esc(pickLang("แยกตามบัญชี", "By Account"))}</span>
                 <span class="muted">${kssM != null ? `KSS ฿${fmtInt(kssM)}` : ""}${kssM != null && libC != null ? " · " : ""}${libC != null ? `LIB ฿${fmtInt(libC)}` : ""}</span>
               </div>`
            : ""
        }
        <div class="checklist-item-line">
          <span>${esc(pickLang("คำสั่งซื้อขาย", "Orders"))}</span>
          <span class="muted">${esc(pickLang(`จับคู่ ${fmtInt(matched)} · ค้าง ${fmtInt(open)}`, `Matched ${fmtInt(matched)} · Open ${fmtInt(open)}`))}</span>
        </div>
        <div class="checklist-item-line">
          <span>${esc(pickLang("แจ้งเตือน LINE", "LINE Push"))}</span>
          <span class="muted">${esc(info.linePushEnabled ? pickLang("เปิดส่ง LINE OA", "Enabled") : t("inbox.inboxOnly"))}</span>
        </div>
        ${
          row.canRunNow
            ? `<div class="field-row" style="gap:6px;flex-wrap:wrap;margin-top:6px"><button id="eod-sched-run-btn" class="pill-btn pill-amber" type="button">${svgIcon("play", 12)} ${esc(t("common.runNow"))}</button></div>`
            : ""
        }
      </div>
    `;
  }
  if (row.kind === "weekly_pipeline") {
    const wp = row.weeklyData || {};
    const enr = wp.enrichment || {};
    const uni = enr.universe || {};
    const sig = enr.signals || {};
    const cb = enr.closed_breakouts || {};
    const byDay = Array.isArray(cb.by_day) ? cb.by_day : [];
    const lastStart = wp.started ? String(wp.started).replace("T", " ").slice(0, 19) : "—";
    const wkRange = wp.week_start && wp.week_end ? `${wp.week_start}..${wp.week_end}` : "—";
    return `
      <div class="checklist-items" style="margin-top:8px">
        ${row.error ? `<div class="txt-red">${svgIcon("alert", 13)} ${esc(row.error)}</div>` : ""}
        <div class="checklist-item-line">
          <span>${esc(pickLang("รอบสัปดาห์", "Week Range"))}</span>
          <span class="muted">${esc(wkRange)}</span>
        </div>
        <div class="checklist-item-line">
          <span>${esc(pickLang("รันล่าสุด", "Last Run"))}</span>
          <span class="muted">${esc(lastStart)}${wp.seconds != null ? ` (${Number(wp.seconds).toFixed(1)}s)` : ""}</span>
        </div>
        <div class="checklist-item-line">
          <span>Active Universe</span>
          <span class="muted">${esc(uni.label_th || "—")}</span>
        </div>
        <div class="checklist-item-line">
          <span>${esc(pickLang("สัญญาณใหม่", "New Signals"))}</span>
          <span class="muted">${sig.total != null ? `${sig.total} (L ${sig.long ?? "?"} / S ${sig.short ?? "?"})` : "—"}${sig.master_ratio ? ` · L:S ${esc(sig.master_ratio)}` : ""}</span>
        </div>
        <div class="checklist-item-line">
          <span>${esc(pickLang("ปิด Breakout สัปดาห์นี้", "Closed Breakouts"))}</span>
          <span class="muted">${cb.total != null ? `${cb.total} (L ${cb.long || 0} / S ${cb.short || 0})` : "—"}</span>
        </div>
        ${
          byDay.length
            ? `<div style="margin-top:2px">${byDay
                .map(
                  (it) =>
                    `<div class="checklist-item-line"><span class="muted">• ${esc(it.short_th)}</span><span class="muted">L ${fmtInt(it.long)} / S ${fmtInt(it.short)}</span></div>`
                )
                .join("")}</div>`
            : ""
        }
      </div>
    `;
  }
  if (row.kind === "daily_morning" || row.kind === "pipeline") {
    const p = row.pipelineData || {};
    const stages = Array.isArray(p.stages) ? p.stages : [];
    const lastStart = p.started ? String(p.started).replace("T", " ").slice(0, 19) : "—";
    const isMorning = row.kind === "daily_morning";
    const actionLinks = isMorning
      ? `<div class="field-row" style="gap:6px;flex-wrap:wrap;margin-top:6px">
           ${p.dashboard_url ? `<a class="pill-btn pill-sky" href="${esc(p.dashboard_url)}" target="_blank" rel="noopener">${svgIcon("external", 12)} ${esc(t("sched.openDashboard"))}</a>` : ""}
           ${p.daily_url ? `<a class="pill-btn pill-muted" href="${esc(p.daily_url)}" target="_blank" rel="noopener">${svgIcon("sliders", 12)} ${esc(t("sched.openDailyUi"))}</a>` : ""}
         </div>`
      : "";
    return `
      <div class="checklist-items" style="margin-top:8px">
        ${row.error ? `<div class="txt-red">${svgIcon("alert", 13)} ${esc(row.error)}</div>` : ""}
        <div class="checklist-item-line">
          <span>${esc(pickLang("รันล่าสุด", "Last Run"))}</span>
          <span class="muted">${esc(lastStart)}${p.seconds != null ? ` (${Number(p.seconds).toFixed(1)}s)` : ""}</span>
        </div>
        ${
          stages.length
            ? `<div class="field-row" style="gap:6px;flex-wrap:wrap;margin-top:4px">${stages
                .map(
                  (s) =>
                    `<span class="pill ${s.status === "ok" ? "pill-green" : s.status === "skipped" ? "pill-muted" : "pill-red"}">${esc(s.id)}: ${esc(s.status)}</span>`
                )
                .join("")}</div>`
            : `<div class="muted" style="font-size:11.5px">${esc(pickLang("ยังไม่มีประวัติการทำงานวันนี้", "No stage runs recorded today"))}</div>`
        }
        ${actionLinks}
      </div>
    `;
  }
  if (row.kind === "premarket_reminder") {
    const pm = row.premarketData || {};
    const lr = pm.last_result || null;
    const bs = (lr && lr.broker_states) || {};
    const kssInfo = bs.kss || null;
    const libInfo = bs.lib || null;
    return `
      <div class="checklist-items" style="margin-top:8px">
        <div class="checklist-item-line">
          <span>${esc(pickLang("ช่วงเวลาตรวจ", "Check Window"))}</span>
          <span class="muted">${esc(pm.reminder_time || "09:30")}–${esc(pm.window_end || "09:55")}</span>
        </div>
        ${
          kssInfo || libInfo
            ? `<div class="checklist-item-line">
                 <span>${esc(pickLang("สถานะล่าสุด", "Latest Status"))}</span>
                 <span class="muted">KSS: ${esc(kssInfo?.state || "—")} · LIB: ${esc(libInfo?.state || "—")}</span>
               </div>`
            : `<div class="checklist-item-line">
                 <span>${esc(pickLang("สถานะ", "Status"))}</span>
                 <span class="muted">${esc(row.status === "MARKET_CLOSED" ? t("sched.status.MARKET_CLOSED") : pickLang("รอถึงเวลาตรวจ", "Waiting for check window"))}</span>
               </div>`
        }
      </div>
    `;
  }

  const isRunbook = row.kind === "runbook";
  const brokerErrEntries = Object.entries(row.brokerErrors || {});
  const itemLines = row.items.map((it) => {
    if (isRunbook) {
      const vol = it.executed_volume || it.net_send_vol || it.runbook_volume || 0;
      const px = it.resolved_price != null ? ` @ ฿${fmtMoney(it.resolved_price)}` : "";
      const ord = it.broker_order_no ? ` #${esc(it.broker_order_no)}` : "";
      return `
        <div class="checklist-item-line">
          <span><strong>${esc(it.symbol)}</strong> ${esc(it.action || it.side)} (${esc(String(it.broker || "").toUpperCase())}) · ${fmtInt(vol)}${px}${ord}</span>
          <span class="muted">${esc(it.outcome || "PENDING")}${it.reason ? ` — ${esc(it.reason)}` : ""}</span>
        </div>
      `;
    }
    if (it.mode === "post_close" || row.winMode === "post_close") {
      const volStr = it.volume ? ` ${fmtInt(it.volume)} ${t("common.shares")}` : "";
      const refStr = it.order_no ? ` #${esc(it.order_no)}` : "";
      return `
        <div class="checklist-item-line">
          <span><strong>${esc(it.symbol)}</strong> ${esc(it.side)}${volStr}${refStr} (${esc(String(it.broker || "").toUpperCase())})</span>
          <span class="muted">${esc(it.outcome)}${it.reason ? ` — ${esc(it.reason)}` : ""}</span>
        </div>
      `;
    }
    const px =
      it.outcome === "AMENDED" || it.outcome === "DRY_RUN"
        ? `฿${fmtMoney(it.old_price)} → ฿${fmtMoney(it.new_price)}`
        : `฿${fmtMoney(it.old_price)}`;
    return `
      <div class="checklist-item-line">
        <span><strong>${esc(it.symbol)}</strong> ${esc(it.side)} #${esc(it.order_no)} (${esc(String(it.broker || "").toUpperCase())})</span>
        <span>${px} · <span class="muted">${esc(it.outcome)}${it.reason ? ` — ${esc(it.reason)}` : ""}</span></span>
      </div>
    `;
  });

  const actionBtns = [];
  if (isRunbook) {
    actionBtns.push(
      `<button id="rb-preview-btn" class="pill-btn pill-sky" type="button">${svgIcon("orders", 12)} ${esc(t("sched.previewRunbook"))}</button>`
    );
    if (row.canRunNow) {
      actionBtns.push(
        `<button id="rb-run-now-btn" class="pill-btn pill-amber" type="button">${svgIcon("play", 12)} ${esc(t("common.runNow"))}</button>`
      );
    }
  } else if (row.canRunNow) {
    actionBtns.push(
      `<button class="pill-btn pill-amber" data-win-run="${esc(row.id)}" type="button">${svgIcon("play", 12)} ${esc(t("common.runNow"))}</button>`
    );
  }

  return `
    <div class="checklist-items" style="margin-top:8px">
      ${row.error ? `<div class="txt-red">${svgIcon("alert", 13)} ${esc(row.error)}</div>` : ""}
      ${brokerErrEntries.map(([b, m]) => `<div class="txt-amber">${svgIcon("alert", 13)} ${esc(String(b).toUpperCase())}: ${esc(m)}</div>`).join("")}
      ${itemLines.join("")}
      ${renderSuggestEntryDetails(row)}
      ${actionBtns.length > 0 ? `<div class="field-row" style="gap:6px;flex-wrap:wrap;margin-top:6px">${actionBtns.join("")}</div>` : ""}
      ${isRunbook ? renderRunbookPreviewSection() : ""}
    </div>
  `;
}

function renderScheduleRowsHtml(rows) {
  let lastPhase = null;
  return rows
    .map((r) => {
      let dividerHtml = "";
      if (r.phaseGroup && r.phaseGroup !== lastPhase) {
        lastPhase = r.phaseGroup;
        const phaseLabel =
          r.phaseGroup === "pre_market"
            ? `${svgIcon("sun", 13)} ${esc(t("sched.phasePre"))}`
            : r.phaseGroup === "market"
              ? `${svgIcon("portfolio", 13)} ${esc(t("sched.phaseMarket"))}`
              : r.phaseGroup === "weekly"
                ? `${svgIcon("calendar", 13)} ${esc(t("sched.phaseWeekly"))}`
                : `${svgIcon("moon", 13)} ${esc(t("sched.phasePost"))}`;
        dividerHtml = `<div class="sched-phase-divider" data-sched-phase="${esc(r.phaseGroup)}"><span>${phaseLabel}</span></div>`;
      }
      const rowCls = r.isActiveNow ? "sched-active" : r.isDone ? "sched-closed" : "";
      const toggleAttr =
        r.kind === "runbook"
          ? `id="rb-auto-toggle"`
          : r.kind === "eod"
            ? `id="eod-auto-toggle"`
            : `data-win-toggle="${esc(r.id)}"`;
      const isReadOnlyKind =
        r.kind === "pipeline" ||
        r.kind === "daily_morning" ||
        r.kind === "premarket_reminder" ||
        r.kind === "weekly_pipeline" ||
        r.kind === "sentiment_check";
      const switchHtml = isReadOnlyKind
        ? `<span class="pill pill-muted" style="font-size:10.5px">${esc(t("common.readOnly"))}</span>`
        : `<label class="switch-label" title="${esc(r.canToggle ? pickLang("เปิด/ปิดรายการนี้", "Toggle job") : pickLang("ทำงานไปแล้ว", "Completed"))}">
             <input
               class="switch-input"
               type="checkbox"
               ${toggleAttr}
               ${r.enabled ? "checked" : ""}
               ${!r.canToggle ? "disabled" : ""}
               aria-label="${esc(r.title)}"
             >
           </label>`;
      return `
        ${dividerHtml}
        <div class="sched-row ${rowCls}" data-timeline-row="${esc(r.id)}" ${r.kind === "nego" ? `data-window-row="${esc(r.id)}"` : ""}>
          <div class="sched-row-top" data-toggle-items="${esc(r.id)}" style="cursor:pointer">
            <div style="min-width:0;flex:1">
              <div class="field-row" style="gap:6px;flex-wrap:wrap">
                <strong>${esc(r.period)}</strong>
                <span class="pill ${r.tag.cls}">${esc(r.tag.text)}</span>
                <span class="muted" style="font-size:11.5px">${esc(r.timeText)}</span>
              </div>
              <div class="sched-row-title">
                <span>${esc(r.title)}</span>
                <span class="sched-row-chevron muted">${_state.expanded[r.id] ? svgIcon("chevronDown", 13) : svgIcon("chevronRight", 13)}</span>
              </div>
              ${r.subtitle ? `<div class="sched-row-sub muted">${esc(r.subtitle)}</div>` : ""}
              ${(() => {
                const seLine = buildSuggestEntryCompactText(r);
                return seLine
                  ? `<div class="sched-row-sub ${r.suggestEntry && Number(r.suggestEntry.selectable_count || 0) > 0 ? "txt-green" : "muted"}" data-se-summary="${esc(r.id)}">${esc(seLine)}</div>`
                  : "";
              })()}
            </div>
            <div class="field-row" style="gap:8px;flex-shrink:0" onclick="event.stopPropagation()">
              ${statusBadge(r.status, r.counts, r.kind === "runbook", r.postCloseSummary, r)}
              ${switchHtml}
            </div>
          </div>
          ${renderRowDetails(r)}
        </div>
      `;
    })
    .join("");
}

function renderWeeklyHistoryCard() {
  const hist = _state.weeklyHistory;
  const weeks = hist && Array.isArray(hist.weeks) ? hist.weeks : [];
  const runLogs = hist && Array.isArray(hist.run_log_history) ? hist.run_log_history : [];
  const archiveUrl = (hist && hist.archive_url) || "https://home-lab.tail56b273.ts.net/weekly/";

  if (_state.weeklyHistoryLoading && !hist) {
    return `
      <section id="weekly-history-card" class="card" style="margin-top:10px">
        <div class="card-title">${svgIcon("calendar", 16)} <span>${esc(t("sched.weeklyHistoryTitle"))}</span></div>
        <div class="muted" style="font-size:12px;margin-top:6px">${esc(t("common.loading"))}</div>
      </section>
    `;
  }

  if (!weeks.length) {
    return `
      <section id="weekly-history-card" class="card" style="margin-top:10px">
        <div class="card-head">
          <div class="card-title">${svgIcon("calendar", 16)} <span>${esc(t("sched.weeklyHistoryTitle"))}</span></div>
          <a class="pill-btn pill-sky" href="${esc(archiveUrl)}" target="_blank" rel="noopener">${svgIcon("external", 12)} ${esc(t("sched.weeklyArchiveBtn"))}</a>
        </div>
        <div class="muted" style="font-size:12px;margin-top:6px">${esc(t("sched.weeklyNoArchive"))}</div>
      </section>
    `;
  }

  let curIdx = weeks.findIndex((w) => w.week_dir === _state.selectedWeekDir);
  if (curIdx < 0) curIdx = 0;
  const wk = weeks[curIdx];
  const hasOlder = curIdx < weeks.length - 1;
  const hasNewer = curIdx > 0;
  const fs = wk.files_status || {};
  const filesComplete = Boolean(fs.complete);
  const filesBadgeTxt = filesComplete
    ? t("sched.weeklyFilesOk", { present: fs.present ?? 0, expected: fs.expected ?? 5 })
    : t("sched.weeklyFilesMissing", { present: fs.present ?? 0, expected: fs.expected ?? 5 });

  const uni = wk.universe || {};
  const sig = wk.signals || {};
  const cb = wk.closed_breakouts || {};
  const byDay = Array.isArray(cb.by_day) ? cb.by_day : [];
  const stmt = wk.statement_coverage || {};
  const stmtStr = Object.entries(stmt)
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([k, v]) => `${k} ${v}`)
    .join(" · ");
  const q = wk.quant_last30 || {};
  const ot = wk.overtrading || {};
  const charts = Array.isArray(wk.charts) ? wk.charts : [];
  const fileList = Array.isArray(fs.files) ? fs.files : [];

  const pnlVal = q.net_pnl != null ? Number(q.net_pnl) : null;
  const pnlTxt =
    pnlVal == null
      ? "—"
      : pnlVal >= 0
        ? `+฿${fmtMoney(pnlVal)}`
        : `-฿${fmtMoney(Math.abs(pnlVal))}`;
  const pnlCls = pnlVal == null ? "" : pnlVal >= 0 ? "txt-green" : "txt-red";
  const wrVal = q.win_rate != null ? Number(q.win_rate) : null;
  const beVal = q.be_win_rate != null ? Number(q.be_win_rate) : null;
  const otEnt = ot.entries || {};
  const otExt = ot.exits || {};

  const optionsHtml = weeks
    .map((item, idx) => {
      const label = `${item.week_end || item.week_dir} (${item.week_range_th || item.week_start || ""})${
        idx === 0 ? pickLang(" · ล่าสุด", " · Latest") : ""
      }`;
      return `<option value="${esc(item.week_dir)}" ${idx === curIdx ? "selected" : ""}>${esc(label)}</option>`;
    })
    .join("");

  return `
    <section id="weekly-history-card" class="card" style="margin-top:10px" data-selected-week="${esc(wk.week_dir)}">
      <div class="card-head" style="gap:6px;flex-wrap:wrap">
        <div class="card-title">${svgIcon("calendar", 16)} <span>${esc(t("sched.weeklyHistoryTitle"))}</span></div>
        <span class="pill ${filesComplete ? "pill-green" : "pill-amber"}" data-weekly-files-badge="1">${esc(filesBadgeTxt)}</span>
      </div>

      <div class="wk-hist-nav">
        <button id="weekly-hist-prev" class="wk-hist-btn" type="button" ${hasOlder ? "" : "disabled"}>${esc(t("sched.weeklyPrev"))}</button>
        <select id="weekly-hist-select" class="wk-hist-select" aria-label="${esc(t("sched.weeklyHistoryTitle"))}">
          ${optionsHtml}
        </select>
        <button id="weekly-hist-next" class="wk-hist-btn" type="button" ${hasNewer ? "" : "disabled"}>${esc(t("sched.weeklyNext"))}</button>
      </div>

      <div class="wk-hist-kpis">
        <div class="wk-hist-kpi">
          <div class="wk-hist-kpi-lbl">${esc(pickLang("Win Rate (30 เทรด)", "Win Rate (Last 30)"))}</div>
          <div class="wk-hist-kpi-val">${wrVal != null ? `${wrVal.toFixed(1)}%` : "—"}${beVal != null ? ` <span class="muted" style="font-size:11px">/ BE ${beVal.toFixed(1)}%</span>` : ""}</div>
          <div class="wk-hist-kpi-sub">${q.payoff_r != null ? `Payoff ${Number(q.payoff_r).toFixed(2)}R` : "—"} · ${esc(q.holding_status || "—")}</div>
        </div>
        <div class="wk-hist-kpi">
          <div class="wk-hist-kpi-lbl">${esc(pickLang("Net Realized P&L", "Net Realized P&L"))}</div>
          <div class="wk-hist-kpi-val ${pnlCls}">${esc(pnlTxt)}</div>
          <div class="wk-hist-kpi-sub">${
            q.mean_win_days != null && q.mean_loss_days != null
              ? `Win ${Number(q.mean_win_days).toFixed(1)}d vs Loss ${Number(q.mean_loss_days).toFixed(1)}d`
              : "—"
          }</div>
        </div>
        <div class="wk-hist-kpi">
          <div class="wk-hist-kpi-lbl">${esc(pickLang("สัญญาณ & Breakout", "Signals & Breakouts"))}</div>
          <div class="wk-hist-kpi-val">${sig.total != null ? `${fmtInt(sig.total)} (L${fmtInt(sig.long)}/S${fmtInt(sig.short)})` : "—"}</div>
          <div class="wk-hist-kpi-sub">${cb.total != null ? pickLang(`ปิด BO ${fmtInt(cb.total)} (L${fmtInt(cb.long)}/S${fmtInt(cb.short)})`, `Closed BO ${fmtInt(cb.total)} (L${fmtInt(cb.long)}/S${fmtInt(cb.short)})`) : "—"}</div>
        </div>
        <div class="wk-hist-kpi">
          <div class="wk-hist-kpi-lbl">${esc(pickLang("Overtrading Guard", "Overtrading Guard"))}</div>
          <div class="wk-hist-kpi-val">${esc(ot.verdict || "—")}</div>
          <div class="wk-hist-kpi-sub">${
            otEnt.mtd != null || otExt.mtd != null
              ? `In ${fmtInt(otEnt.mtd)} / Out ${fmtInt(otExt.mtd)} · ${esc(ot.regime || "—")}`
              : esc(ot.regime || "—")
          }</div>
        </div>
      </div>

      <div class="checklist-items" style="margin-top:8px">
        <div class="checklist-item-line">
          <span>${esc(pickLang("ช่วงสัปดาห์", "Week Range"))}</span>
          <span class="muted">${esc(wk.week_start || "—")} → ${esc(wk.week_end || "—")}</span>
        </div>
        <div class="checklist-item-line">
          <span>Active Universe</span>
          <span class="muted">${esc(uni.label_th || "—")}</span>
        </div>
        ${
          sig.master_ratio || sig.core_regime
            ? `<div class="checklist-item-line">
                 <span>${esc(pickLang("ภาวะตลาด / Master L:S", "Regime / Master L:S"))}</span>
                 <span class="muted">${esc(sig.core_regime || "—")}${sig.master_ratio ? ` · ${esc(sig.master_ratio)}` : ""}</span>
               </div>`
            : ""
        }
        ${
          stmtStr
            ? `<div class="checklist-item-line">
                 <span>${esc(pickLang("Statement ล่าสุด", "Statement Coverage"))}</span>
                 <span class="muted">${esc(stmtStr)}</span>
               </div>`
            : ""
        }
        ${
          byDay.length
            ? `<div style="margin-top:2px">${byDay
                .map(
                  (it) =>
                    `<div class="checklist-item-line"><span class="muted">• ${esc(it.short_th || it.date)}</span><span class="muted">L ${fmtInt(it.long)} / S ${fmtInt(it.short)}</span></div>`
                )
                .join("")}</div>`
            : ""
        }
      </div>

      ${
        charts.length
          ? `<div style="margin-top:10px">
               <div class="muted" style="font-size:11.5px;font-weight:600">${esc(t("sched.weeklyChartsTitle"))}</div>
               <div class="wk-hist-charts">
                 ${charts
                   .map(
                     (ch) => `
                       <a class="wk-hist-chart-tile" href="${esc(ch.url)}" target="_blank" rel="noopener">
                         <div class="wk-hist-chart-cap">${esc(isEn() ? ch.title_en : ch.title_th)}</div>
                         <img src="${esc(ch.url)}" alt="${esc(isEn() ? ch.title_en : ch.title_th)}" loading="lazy" decoding="async" width="640" height="400">
                       </a>
                     `
                   )
                   .join("")}
               </div>
             </div>`
          : ""
      }

      <details class="wk-hist-details">
        <summary>${esc(pickLang(`ตรวจสอบไฟล์ที่สร้างในสัปดาห์นี้ (${fs.present ?? 0}/${fs.expected ?? 5})`, `Verify generated files (${fs.present ?? 0}/${fs.expected ?? 5})`))}</summary>
        <div class="wk-hist-details-body">
          ${fileList
            .map(
              (f) =>
                `<div class="checklist-item-line"><span>${f.exists ? "✅" : "❌"} <code>${esc(f.name)}</code></span><span class="muted">${f.exists ? `${(Number(f.size_bytes || 0) / 1024).toFixed(1)} KB` : pickLang("ไม่พบไฟล์", "Missing")}</span></div>`
            )
            .join("")}
        </div>
      </details>

      ${
        runLogs.length
          ? `<details class="wk-hist-details">
               <summary>${esc(t("sched.weeklyLogsTitle", { count: runLogs.length }))}</summary>
               <div class="wk-hist-details-body">
                 ${runLogs
                   .map(
                     (lg) =>
                       `<div class="checklist-item-line"><span><strong>${esc(lg.week_range || lg.ran_at)}</strong> <span class="muted">(${esc(lg.ran_at)})</span></span><span class="pill ${lg.status === "OK" ? "pill-green" : "pill-amber"}" style="font-size:10.5px">${esc(lg.status || "—")}</span></div>`
                   )
                   .join("")}
               </div>
             </details>`
          : ""
      }

      <div class="field-row" style="gap:8px;flex-wrap:wrap;margin-top:10px">
        <a class="pill-btn pill-sky" href="${esc(archiveUrl)}" target="_blank" rel="noopener">${svgIcon("external", 12)} ${esc(t("sched.weeklyArchiveBtn"))}</a>
      </div>
    </section>
  `;
}

export async function renderNegoView(container, ctx) {
  const { toast, navigate, initialFetch = true, isCurrent = () => true, syncNav = null, params = {} } = ctx;
  if (params && (params.view === "weekly" || params.week)) {
    const dlKey = `${params.view || ""}:${params.week || ""}`;
    if (_state.appliedDeepLinkKey !== dlKey) {
      _state.appliedDeepLinkKey = dlKey;
      _state.viewMode = "weekly";
      _state.expanded["weekly_pipeline"] = true;
      if (params.week) _state.selectedWeekDir = String(params.week).trim();
    }
  }

  const paint = () => {
    if (!isCurrent() || !container.isConnected) return;
    if (syncNav) syncNav();
    const d = _state.schedule;
    const ksActive = Boolean(d && d.kill_switch && d.kill_switch.is_active);
    const nextRun = d && d.next_run;
    const dayType = resolveDayType(d);
    const headerClosed = dayType !== "TRADING_DAY";
    const dailyRows = buildDailyTradingRows(d, { allowClosedPreconfig: _state.viewMode === "trading_day" });
    const weeklyRows = buildWeeklyRows(d, { isSaturdayToday: dayType === "SATURDAY" });
    const nw = (d && (d.next_week_market || (d.weekly_pipeline && d.weekly_pipeline.next_week_market))) || null;

    const activeRows =
      _state.viewMode === "trading_day"
        ? dailyRows
        : _state.viewMode === "weekly"
          ? weeklyRows
          : dayType === "TRADING_DAY"
            ? dailyRows
            : dayType === "SATURDAY"
              ? weeklyRows
              : [];

    const doneCount = activeRows.filter((r) => r.isDone).length;
    const pendingCount = activeRows.filter((r) => !r.isDone && r.enabled).length;

    const dayBadgeText =
      isEn()
        ? (d && d.day_label_en) ||
          (dayType === "SATURDAY"
            ? "Saturday (Weekly)"
            : dayType === "SUNDAY"
              ? "Sunday (Closed)"
              : dayType === "MARKET_HOLIDAY"
                ? "SET Holiday"
                : "SET Trading Day")
        : (d && d.day_label_th) ||
          (dayType === "SATURDAY"
            ? "วันเสาร์ (รอบรายสัปดาห์)"
            : dayType === "SUNDAY"
              ? "วันอาทิตย์ (ตลาดปิด)"
              : dayType === "MARKET_HOLIDAY"
                ? "วันหยุดตลาด SET"
                : "วันทำการตลาด SET");

    const dayBadgeCls =
      dayType === "TRADING_DAY"
        ? "pill-green"
        : dayType === "SATURDAY"
          ? "pill-sky"
          : "pill-amber";

    const nextOpenLabel = isEn()
      ? (d && (d.next_trading_day_label_en || d.next_trading_day_label)) || ""
      : (d && d.next_trading_day_label) || "";

    const sectionTitle =
      _state.viewMode === "trading_day"
        ? t("sched.tradingListTitle")
        : _state.viewMode === "weekly"
          ? t("sched.weeklyListTitle")
          : dayType === "SATURDAY"
            ? t("sched.weeklyListTitle")
            : dayType === "TRADING_DAY"
              ? t("sched.tradingListTitle")
              : t("sched.todayListTitle");

    let timelineBodyHtml = "";
    if (_state.loading && !d) {
      timelineBodyHtml = `<div class="muted">${esc(t("common.loading"))}</div>`;
    } else if (_state.viewMode === "today" && (dayType === "SUNDAY" || dayType === "MARKET_HOLIDAY")) {
      timelineBodyHtml = renderClosedMarketHero(d, dayType);
    } else if (_state.viewMode === "today" && dayType === "SATURDAY") {
      timelineBodyHtml = `
        <div class="muted" style="font-size:12.5px;margin-bottom:8px" data-sched-saturday-hero="1">${esc(t("sched.saturdayHeroSub"))}</div>
        <div class="sched-list">${renderScheduleRowsHtml(weeklyRows)}</div>
        ${renderWeeklyHistoryCard()}
        ${renderNextWeekCalendarCard(nw, d && d.daily_date)}
      `;
    } else if (_state.viewMode === "weekly") {
      timelineBodyHtml = `
        <div class="sched-list">${weeklyRows.length ? renderScheduleRowsHtml(weeklyRows) : `<div class="muted">${esc(t("sched.noRows"))}</div>`}</div>
        ${renderWeeklyHistoryCard()}
        ${renderNextWeekCalendarCard(nw, d && d.daily_date)}
      `;
    } else {
      const previewBanner =
        _state.viewMode === "trading_day" && headerClosed
          ? `<div class="sched-preview-banner">${esc(t("sched.tradingPreviewNote"))}</div>`
          : "";
      timelineBodyHtml = `
        ${previewBanner}
        ${
          activeRows.length === 0
            ? `<div class="muted">${esc(t("sched.noRows"))}</div>`
            : `<div class="sched-list">${renderScheduleRowsHtml(activeRows)}</div>`
        }
      `;
    }

    const activeCal =
      _state.calCache[_state.calOffset] ||
      (_state.calOffset === 0 ? d && d.week_calendar : _state.calOffset === 1 ? d && d.next_week_calendar : null) ||
      (d && d.week_calendar) ||
      null;

    container.innerHTML = `
      <section class="card card-summary" data-day-type="${esc(dayType)}">
        <div class="card-head">
          <div>
            <div class="card-title">${svgIcon("schedule", 17)} <span>${esc(t("sched.title"))} <span style="white-space:nowrap">(${esc((d && d.daily_date) || "—")})</span></span></div>
            <div class="muted" style="font-size:12px;margin-top:2px">${esc(t("sched.subtitle"))}</div>
          </div>
          <div class="field-row" style="gap:8px">
            <button id="nego-reload-btn" class="pill-btn pill-sky" type="button" title="${esc(t("common.refresh"))}" aria-label="${esc(t("common.refresh"))}">${svgIcon("refresh", 14)}</button>
            <label class="master-switch-wrap" title="${esc(pickLang("เปิด/ปิดระบบอัตโนมัติ", "Master automation switch"))}">
              <span>${esc(pickLang("อัตโนมัติ", "Auto"))}</span>
              <input id="nego-master-toggle" class="switch-input" type="checkbox" ${d && d.master_enabled ? "checked" : ""} ${!d ? "disabled" : ""}>
            </label>
          </div>
        </div>
        <div class="meta-row" style="flex-wrap:wrap;gap:6px;margin-top:6px">
          <span class="pill ${d && d.dry_run ? "pill-amber" : "pill-red"}">${esc(d && d.dry_run ? t("mode.dry") : t("mode.live"))}</span>
          ${d ? `<span class="pill ${dayBadgeCls}">${esc(dayBadgeText)}</span>` : ""}
          ${
            !d
              ? `<span class="muted">${esc(t("common.loading"))}</span>`
              : !d.master_enabled
                ? `<span class="muted">${esc(t("sched.masterOff"))}</span>`
                : headerClosed
                  ? `<span class="muted sched-meta-next">${nextOpenLabel ? esc(t("sched.nextOpen", { date: nextOpenLabel })) : ""}</span>`
                  : `<span class="muted sched-meta-next">${esc(t("sched.doneCount", { done: doneCount, total: activeRows.length, pending: pendingCount }))}${
                      nextRun
                        ? ` · ${esc(t("sched.nextRun", { time: nextRun.scheduled_time, eta: nextRun.eta_minutes }))}`
                        : ` · ${esc(t("sched.allDone"))}`
                    }</span>`
          }
        </div>
        <div class="sched-scope-bar" role="tablist" aria-label="${esc(pickLang("เลือกมุมมองตารางงาน", "Schedule view scope"))}">
          <button class="sched-scope-btn ${_state.viewMode === "today" ? "active" : ""}" data-sched-scope="today" role="tab" aria-selected="${_state.viewMode === "today"}" type="button">${esc(t("sched.viewToday"))}</button>
          <button class="sched-scope-btn ${_state.viewMode === "trading_day" ? "active" : ""}" data-sched-scope="trading_day" role="tab" aria-selected="${_state.viewMode === "trading_day"}" type="button">${esc(t("sched.viewTrading"))}</button>
          <button class="sched-scope-btn ${_state.viewMode === "weekly" ? "active" : ""}" data-sched-scope="weekly" role="tab" aria-selected="${_state.viewMode === "weekly"}" type="button">${esc(t("sched.viewWeekly"))}</button>
        </div>
      </section>

      ${renderWeeklyCalendarCard(activeCal, _state)}

      ${
        ksActive
          ? `<section class="card card-danger">
               <div class="card-title">${svgIcon("shieldAlert", 16)} ${esc(t("ks.activeBanner"))}</div>
               <div class="muted">${esc(t("ks.activeDesc"))}</div>
             </section>`
          : ""
      }

      ${
        _state.error
          ? renderErrorRetryCard({
              title: t("sched.loadErr"),
              message: _state.error,
              retryId: "nego-retry-btn",
            })
          : ""
      }

      <section id="schedule-timeline-card" class="card">
        <div class="card-head" style="margin-bottom:8px">
          <div class="card-title">${esc(sectionTitle)}</div>
          ${activeRows.length > 0 ? `<span class="muted" style="font-size:11.5px">${esc(t("sched.tapDetail"))}</span>` : ""}
        </div>
        ${timelineBodyHtml}
      </section>
    `;

    container.querySelectorAll("[data-cal-date]").forEach((btn) => {
      btn.onclick = () => {
        const dt = btn.dataset.calDate;
        if (dt && dt !== _state.selectedCalDate) {
          _state.selectedCalDate = dt;
          paint();
        }
      };
    });

    const calPrevBtn = container.querySelector("#sched-cal-prev");
    if (calPrevBtn) calPrevBtn.onclick = () => loadWeekCalendar(_state.calOffset - 1);

    const calNextBtn = container.querySelector("#sched-cal-next");
    if (calNextBtn) calNextBtn.onclick = () => loadWeekCalendar(_state.calOffset + 1);

    const calTodayBtn = container.querySelector("#sched-cal-today");
    if (calTodayBtn) calTodayBtn.onclick = () => loadWeekCalendar(0);

    const jumpNextBtn = container.querySelector("#sched-jump-next-week-btn");
    if (jumpNextBtn) jumpNextBtn.onclick = () => loadWeekCalendar(1);

    const wkHistWeeks = (_state.weeklyHistory && Array.isArray(_state.weeklyHistory.weeks)) ? _state.weeklyHistory.weeks : [];
    const wkHistPrev = container.querySelector("#weekly-hist-prev");
    if (wkHistPrev) {
      wkHistPrev.onclick = () => {
        let idx = wkHistWeeks.findIndex((w) => w.week_dir === _state.selectedWeekDir);
        if (idx < 0) idx = 0;
        if (idx < wkHistWeeks.length - 1) {
          _state.selectedWeekDir = wkHistWeeks[idx + 1].week_dir;
          paint();
        }
      };
    }
    const wkHistNext = container.querySelector("#weekly-hist-next");
    if (wkHistNext) {
      wkHistNext.onclick = () => {
        let idx = wkHistWeeks.findIndex((w) => w.week_dir === _state.selectedWeekDir);
        if (idx < 0) idx = 0;
        if (idx > 0) {
          _state.selectedWeekDir = wkHistWeeks[idx - 1].week_dir;
          paint();
        }
      };
    }
    const wkHistSel = container.querySelector("#weekly-hist-select");
    if (wkHistSel) {
      wkHistSel.onchange = () => {
        if (wkHistSel.value && wkHistSel.value !== _state.selectedWeekDir) {
          _state.selectedWeekDir = wkHistSel.value;
          paint();
        }
      };
    }

    container.querySelectorAll("[data-sched-scope]").forEach((btn) => {
      btn.onclick = () => {
        const nextMode = btn.dataset.schedScope;
        if (nextMode && nextMode !== _state.viewMode) {
          _state.viewMode = nextMode;
          paint();
        }
      };
    });

    const reloadBtn = container.querySelector("#nego-reload-btn");
    if (reloadBtn) reloadBtn.onclick = () => runLockedButton(reloadBtn, "...", loadSchedule, { toast });

    const retryBtn = container.querySelector("#nego-retry-btn");
    if (retryBtn) retryBtn.onclick = () => runLockedButton(retryBtn, t("common.loading"), loadSchedule, { toast });

    const masterToggle = container.querySelector("#nego-master-toggle");
    if (masterToggle) {
      masterToggle.onchange = async () => {
        const nextVal = Boolean(masterToggle.checked);
        masterToggle.disabled = true;
        try {
          _state.schedule = await miniappApi.toggleNegoSchedule({ window_id: null, enabled: nextVal });
          toast(
            nextVal
              ? pickLang("เปิดระบบปรับราคาอัตโนมัติแล้ว", "Auto-Nego Scheduler enabled")
              : pickLang("พักระบบปรับราคาอัตโนมัติชั่วคราวแล้ว", "Auto-Nego Scheduler paused"),
            "ok"
          );
          paint();
        } catch (err) {
          toast(`${pickLang("ตั้งค่าไม่สำเร็จ", "Update failed")}: ${err.message}`, "err");
          masterToggle.checked = !nextVal;
          masterToggle.disabled = false;
        }
      };
    }

    container.querySelectorAll("[data-win-toggle]").forEach((el) => {
      el.onchange = async () => {
        const wid = el.dataset.winToggle;
        const nextVal = Boolean(el.checked);
        el.disabled = true;
        try {
          _state.schedule = await miniappApi.toggleNegoSchedule({ window_id: wid, enabled: nextVal });
          toast(
            nextVal
              ? pickLang(`เปิดช่วงเวลา ${wid} แล้ว`, `Enabled ${wid}`)
              : pickLang(`ปิดช่วงเวลา ${wid} แล้ว`, `Disabled ${wid}`),
            "ok"
          );
          paint();
        } catch (err) {
          toast(`${pickLang("ตั้งค่าไม่สำเร็จ", "Toggle failed")}: ${err.message}`, "err");
          el.checked = !nextVal;
          el.disabled = false;
        }
      };
    });

    container.querySelectorAll("[data-win-run]").forEach((btn) => {
      btn.onclick = () => {
        const wid = btn.dataset.winRun;
        runLockedButton(
          btn,
          t("common.running"),
          async () => {
            const updated = await miniappApi.runNegoScheduleNow(wid);
            _state.schedule = updated;
            _state.expanded[wid] = true;
            const updatedWin = (updated.windows || []).find((x) => x.id === wid);
            const run = (updatedWin && updatedWin.run) || {};
            const cnt = run.counts || {};
            if (run.status === "ERROR" || run.status === "BLOCKED_KILL_SWITCH") {
              toast(run.error || pickLang("รันไม่สำเร็จ", "Execution failed"), "err");
            } else if (run.post_close_summary) {
              const pc = run.post_close_summary;
              toast(
                pickLang(
                  `เคลียร์หลังปิดตลาด: ยกเลิก ${pc.cancelled || 0} · คืน SBL ${pc.returned || 0}`,
                  `Post-Close: Cancelled ${pc.cancelled || 0} · Returned SBL ${pc.returned || 0}`
                ),
                "ok"
              );
            } else {
              toast(
                pickLang(
                  `ปรับราคาแล้ว · ตรวจ ${cnt.checked || 0} · แก้ ${cnt.amended || 0}`,
                  `Checked ${cnt.checked || 0} · Amended ${cnt.amended || 0}`
                ),
                "ok"
              );
            }
            paint();
          },
          { toast }
        );
      };
    });

    container.querySelectorAll("[data-toggle-items]").forEach((rowEl) => {
      rowEl.onclick = () => {
        const rid = rowEl.dataset.toggleItems;
        _state.expanded[rid] = !_state.expanded[rid];
        paint();
      };
    });

    container.querySelectorAll("[data-open-suggest-entry]").forEach((btn) => {
      btn.onclick = (ev) => {
        ev.stopPropagation();
        if (navigate) navigate("trade", { open: "suggest_entry" });
      };
    });

    const rbAutoToggle = container.querySelector("#rb-auto-toggle");
    if (rbAutoToggle) {
      rbAutoToggle.onchange = async () => {
        const nextVal = Boolean(rbAutoToggle.checked);
        rbAutoToggle.disabled = true;
        try {
          _state.schedule = await miniappApi.toggleRunbookExitAuto(nextVal);
          toast(
            nextVal
              ? pickLang("เปิดส่งคำสั่งขายตามแผนเช้าแล้ว", "Runbook Auto-Exit enabled")
              : pickLang("ปิดส่งคำสั่งขายตามแผนเช้าแล้ว", "Runbook Auto-Exit disabled"),
            "ok"
          );
          paint();
        } catch (err) {
          toast(`${pickLang("ตั้งค่าไม่สำเร็จ", "Update failed")}: ${err.message}`, "err");
          rbAutoToggle.checked = !nextVal;
          rbAutoToggle.disabled = false;
        }
      };
    }

    const rbPreviewBtn = container.querySelector("#rb-preview-btn");
    if (rbPreviewBtn) {
      rbPreviewBtn.onclick = () =>
        runLockedButton(
          rbPreviewBtn,
          t("common.loading"),
          async () => {
            _state.rbPreviewOpen = true;
            _state.rbPreviewLoading = true;
            _state.rbPreviewError = "";
            paint();
            try {
              const res = await miniappApi.getRunbookExits();
              _state.rbPreviewData = res;
              if (_state.schedule && res.schedule) {
                _state.schedule = { ..._state.schedule, runbook_exit: res.schedule };
              }
            } catch (err) {
              _state.rbPreviewError = (err && err.message) || pickLang("ดึงแผนเช้าไม่สำเร็จ", "Failed to load runbook");
              toast(_state.rbPreviewError, "err");
            } finally {
              _state.rbPreviewLoading = false;
              paint();
            }
          },
          { toast }
        );
    }

    const rbPreviewCloseBtn = container.querySelector("#rb-preview-close-btn");
    if (rbPreviewCloseBtn) {
      rbPreviewCloseBtn.onclick = () => {
        _state.rbPreviewOpen = false;
        paint();
      };
    }

    const rbRunNowBtn = container.querySelector("#rb-run-now-btn");
    if (rbRunNowBtn) {
      rbRunNowBtn.onclick = () =>
        runLockedButton(
          rbRunNowBtn,
          t("common.running"),
          async () => {
            const updated = await miniappApi.runRunbookExitNow();
            _state.schedule = updated;
            _state.expanded["runbook_exit"] = true;
            const qAfter = (updated.runbook_exit && updated.runbook_exit.queue) || {};
            const cnt = qAfter.counts || {};
            if (
              qAfter.status === "BLOCKED_NOT_READY" ||
              qAfter.status === "BLOCKED_KILL_SWITCH" ||
              qAfter.status === "ERROR"
            ) {
              toast(qAfter.error || pickLang("ระบบยังไม่พร้อม ไม่ได้ส่งคำสั่ง", "System not ready — no order sent"), "err");
            } else if (qAfter.status === "NO_EXITS") {
              toast(pickLang("วันนี้ไม่มีรายการขายตามแผน", "No Runbook exits today"), "ok");
            } else {
              toast(
                pickLang(
                  `ส่งคำสั่งขายตามแผนแล้ว ${Number(cnt.executed || 0) + Number(cnt.adjusted || 0)} รายการ (ข้าม ${cnt.skipped || 0})`,
                  `Runbook Exit sent ${Number(cnt.executed || 0) + Number(cnt.adjusted || 0)} (skipped ${cnt.skipped || 0})`
                ),
                "ok"
              );
            }
            paint();
          },
          { toast }
        );
    }

    const eodAutoToggle = container.querySelector("#eod-auto-toggle");
    if (eodAutoToggle) {
      eodAutoToggle.onchange = async () => {
        const nextVal = Boolean(eodAutoToggle.checked);
        eodAutoToggle.disabled = true;
        try {
          _state.schedule = await miniappApi.toggleEodAuto(nextVal);
          toast(
            nextVal
              ? pickLang("เปิดบันทึกปิดตลาด 17:05 แล้ว", "EOD 17:05 auto-log enabled")
              : pickLang("ปิดบันทึกปิดตลาด 17:05 แล้ว", "EOD 17:05 auto-log disabled"),
            "ok"
          );
          paint();
        } catch (err) {
          toast(`${pickLang("ตั้งค่า EOD ไม่สำเร็จ", "EOD toggle failed")}: ${err.message}`, "err");
          eodAutoToggle.checked = !nextVal;
          eodAutoToggle.disabled = false;
        }
      };
    }

    const eodSchedRunBtn = container.querySelector("#eod-sched-run-btn");
    if (eodSchedRunBtn) {
      eodSchedRunBtn.onclick = () =>
        runLockedButton(
          eodSchedRunBtn,
          t("common.running"),
          async () => {
            const res = await miniappApi.sendEodNow(true);
            _state.expanded["eod_summary"] = true;
            _state.schedule = await miniappApi.getNegoSchedule();
            const netEq = res?.net_equity;
            const c = res?.counts || {};
            toast(
              netEq != null
                ? pickLang(
                    `บันทึก EOD แล้ว · มูลค่าสุทธิ ฿${fmtInt(netEq)} (จับคู่ ${c.matched || 0})`,
                    `EOD recorded · Net Eq ฿${fmtInt(netEq)} (Matched ${c.matched || 0})`
                  )
                : pickLang(
                    `บันทึก EOD แล้ว (จับคู่ ${c.matched || 0})`,
                    `EOD recorded (Matched ${c.matched || 0})`
                  ),
              "ok"
            );
            paint();
          },
          { toast }
        );
    }
  };

  const loadWeekCalendar = async (offset) => {
    const cleanOff = Math.max(-12, Math.min(26, Number(offset) || 0));
    const pickDefaultDate = (cal) => {
      if (!cal || !Array.isArray(cal.days) || !cal.days.length) return null;
      const td = cal.days.find((x) => x.is_today);
      if (td) return td.date;
      const hol = cal.days.find((x) => x.is_holiday);
      return (hol && hol.date) || cal.days[0].date;
    };
    if (_state.calCache[cleanOff]) {
      _state.calOffset = cleanOff;
      _state.selectedCalDate = pickDefaultDate(_state.calCache[cleanOff]);
      paint();
      return;
    }
    _state.calLoading = true;
    paint();
    try {
      const cal = await miniappApi.getWeekCalendar(cleanOff);
      _state.calCache[cleanOff] = cal;
      _state.calOffset = cleanOff;
      _state.selectedCalDate = pickDefaultDate(cal);
    } catch (err) {
      toast(`${t("sched.loadErr")}: ${(err && err.message) || ""}`, "err");
    } finally {
      _state.calLoading = false;
      paint();
    }
  };

  const loadSchedule = async () => {
    _state.loading = true;
    _state.weeklyHistoryLoading = true;
    _state.error = "";
    paint();
    try {
      const [sched, wkHist] = await Promise.all([
        miniappApi.getNegoSchedule(),
        miniappApi.getWeeklyHistory().catch(() => null),
      ]);
      _state.schedule = sched;
      if (wkHist && Array.isArray(wkHist.weeks)) {
        _state.weeklyHistory = wkHist;
        if (
          wkHist.weeks.length > 0 &&
          (!_state.selectedWeekDir || !wkHist.weeks.some((w) => w.week_dir === _state.selectedWeekDir))
        ) {
          _state.selectedWeekDir = wkHist.weeks[0].week_dir;
        }
      }
      if (sched && sched.week_calendar) {
        _state.calCache[0] = sched.week_calendar;
        if (!_state.selectedCalDate) {
          const td = (sched.week_calendar.days || []).find((x) => x.is_today);
          _state.selectedCalDate = (td && td.date) || (sched.week_calendar.days?.[0]?.date || null);
        }
      }
      if (sched && sched.next_week_calendar) {
        _state.calCache[1] = sched.next_week_calendar;
      }
      _state.error = "";
    } catch (err) {
      _state.error = err?.message || t("common.errorTitle");
      toast(`${t("sched.loadErr")}: ${_state.error}`, "err");
    } finally {
      _state.loading = false;
      _state.weeklyHistoryLoading = false;
    }
    paint();
  };

  if (initialFetch) {
    await loadSchedule();
  } else {
    paint();
  }
}
