/** Shared safe escaping and bilingual trading formatting helpers. */
import { isEn, pickLang, t } from "./i18n.js";
import { svgIcon } from "./icons.js";

export function esc(val) {
  return String(val ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function fmtMoney(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
  return Number(val).toLocaleString("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

export function fmtInt(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
  return Math.trunc(Number(val)).toLocaleString("en-US");
}

export function fmtSignedPct(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
  const n = Number(val);
  return `${n >= 0 ? "+" : ""}${n.toFixed(2)}%`;
}

/** Format signed THB currency text with green/red utility class. */
export function renderSignedMoney(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) {
    return { cls: "muted", text: "—" };
  }
  const n = Number(val);
  return {
    cls: n >= 0 ? "txt-green" : "txt-red",
    text: `${n >= 0 ? "+" : "-"}฿${fmtMoney(Math.abs(n))}`,
  };
}

/** Pick reference quote price for budget lot sizing based on preferred side/strategy. */
export function quoteRefPrice(quote, prefer = "offer") {
  if (!quote || !quote.available) return null;
  if (prefer === "short_open") {
    const openPx = quote.open_plan && Number(quote.open_plan.price || quote.open_plan.recommended_price);
    if (Number.isFinite(openPx) && openPx > 0) return openPx;
  }
  if (prefer === "short_open" || prefer === "short_lure") {
    const lurePx = quote.lure_plan && Number(quote.lure_plan.price || quote.lure_plan.recommended_price);
    if (Number.isFinite(lurePx) && lurePx > 0) return lurePx;
  }
  if (prefer === "offer") return Number(quote.offer_1 || quote.last || quote.bid_1 || 0) || null;
  return Number(quote.last || quote.offer_1 || quote.bid_1 || 0) || null;
}

/** Render combined KSS SBL pool/XD risk & dual-broker live quote preview block. */
export function renderQuickQuoteBox(pool, kssQ, libQ, budget, autoShort = false) {
  if (!pool && !kssQ && !libQ) return "";
  const xdWarn = pool && pool.xd_risk && pool.xd_risk.xd_risk;
  const kssRef = quoteRefPrice(kssQ, autoShort ? "short_open" : "last");
  const libRef = quoteRefPrice(libQ, "offer");
  const kssEst = kssRef ? calcBoardLotsFromBudget(budget, kssRef) : 0;
  const libEst = libRef ? calcBoardLotsFromBudget(budget, libRef) : 0;

  return `
    <div class="code-block ${xdWarn ? "txt-red" : ""}">
      ${
        pool
          ? pickLang(
              `KSS SBL (${esc(pool.symbol)}): คลัง ${fmtInt(pool.available_qty)} หุ้น · ค่าธรรมเนียม ${pool.fee_rate}%/ปี\nXD Risk: ${xdWarn ? esc(pool.xd_risk.reason || "ติดเครื่องหมาย XD/XR ห้ามยืม") : "ปกติ ไม่พบ XD/XR"}`,
              `KSS SBL (${esc(pool.symbol)}): Pool ${fmtInt(pool.available_qty)} sh · Fee ${pool.fee_rate}%/yr\nXD Risk: ${xdWarn ? esc(pool.xd_risk.reason || "XD/XR restricted") : "Clear (no XD/XR)"}`
            )
          : pickLang("KSS SBL: ไม่พบข้อมูลคลัง", "KSS SBL: No pool data")
      }
      ${kssQ && kssQ.available ? `\nKSS Bid ฿${fmtMoney(kssQ.bid_1)} · Last ฿${fmtMoney(kssQ.last)} · Offer ฿${fmtMoney(kssQ.offer_1)}${kssEst ? ` (~${fmtInt(kssEst)} ${t("common.shares")})` : ""}` : `\nKSS Quote: ${pickLang("ไม่พร้อม", "Unavailable")} (${esc((kssQ && kssQ.error) || "-")})`}
      ${libQ && libQ.available ? `\nLIB Bid ฿${fmtMoney(libQ.bid_1)} · Last ฿${fmtMoney(libQ.last)} · Offer ฿${fmtMoney(libQ.offer_1)}${libEst ? ` (~${fmtInt(libEst)} ${t("common.shares")})` : ""}` : `\nLIB Quote: ${pickLang("ไม่พร้อม", "Unavailable")} (${esc((libQ && libQ.error) || "-")})`}
    </div>
  `;
}

export function newIdempotencyKey() {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `mini-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`;
}

export function setTickSize(price) {
  const p = Number(price);
  if (!Number.isFinite(p) || p <= 0) return 0.01;
  if (p < 2) return 0.01;
  if (p < 5) return 0.02;
  if (p < 10) return 0.02;
  if (p < 25) return 0.05;
  if (p < 50) return 0.10;
  if (p < 100) return 0.25;
  if (p < 200) return 0.50;
  if (p < 400) return 1.00;
  return 2.00;
}

export function getShortUptickTicks(tradingRules, symbol = "", context = "nego") {
  const rules = tradingRules && typeof tradingRules === "object" ? tradingRules : {};
  const negoGlobal = Number(rules.short_uptick_ticks) === 1 ? 1 : 0;
  const openGlobal = rules.short_open_uptick_ticks !== undefined ? (Number(rules.short_open_uptick_ticks) === 1 ? 1 : 0) : 1;
  const cleanSym = String(symbol || "").trim().toUpperCase();
  let negoTicks = negoGlobal;
  if (cleanSym && negoTicks === 0) {
    const autoList = Array.isArray(rules.auto_strict_symbols) ? rules.auto_strict_symbols : [];
    const manualList = Array.isArray(rules.strict_uptick_symbols) ? rules.strict_uptick_symbols : [];
    const hit = (arr) => arr.some((s) => String(s || "").trim().toUpperCase() === cleanSym);
    if (hit(autoList) || hit(manualList)) negoTicks = 1;
  }
  if (String(context || "nego").toLowerCase() === "open") {
    return Math.max(openGlobal, negoTicks);
  }
  return negoTicks;
}

export function nextSetTick(price, steps = 1) {
  let cur = Number(price);
  if (!Number.isFinite(cur) || cur <= 0) return null;
  const dir = steps >= 0 ? 1 : -1;
  for (let i = 0; i < Math.abs(steps); i += 1) {
    if (dir > 0) {
      cur = Math.round((cur + setTickSize(cur)) * 100) / 100;
    } else {
      const tick = setTickSize(Math.max(0.01, cur - 0.0001));
      const next = Math.round((cur - tick) * 100) / 100;
      if (next > 0) cur = next;
      else break;
    }
  }
  return Math.round(cur * 100) / 100;
}

export function roundToSetTick(price) {
  const p = Number(price);
  if (!Number.isFinite(p) || p <= 0) return null;
  const tick = setTickSize(p);
  const rounded = Math.round(Math.round(p / tick) * tick * 100) / 100;
  return rounded > 0 ? rounded : tick;
}

export function calcBoardLotsFromBudget(budgetThb, price) {
  const budget = Number(budgetThb);
  const pxCents = Math.round(Number(price) * 100);
  if (!Number.isFinite(budget) || budget <= 0 || !Number.isFinite(pxCents) || pxCents <= 0) {
    return 0;
  }
  const shares = (budget * 100) / pxCents;
  return Math.max(0, Math.floor((shares + 1e-9) / 100) * 100);
}

export function renderErrorRetryCard({
  title = "",
  message = "",
  retryId = "view-retry-btn",
  jumpBrokers = true,
} = {}) {
  const safeTitle = title || t("common.errorTitle");
  return `
    <section class="card card-danger" data-error-retry-card="1">
      <div class="card-head">
        <div class="card-title">${svgIcon("alert", 16)} ${esc(safeTitle)}</div>
        <span class="pill pill-red">RETRY</span>
      </div>
      <div class="muted">${esc(message || t("common.errorFallback"))}</div>
      <div class="btn-row">
        <button id="${esc(retryId)}" class="btn btn-primary" type="button">${svgIcon("refresh", 15)} ${esc(t("common.retry"))}</button>
        ${jumpBrokers ? `<button class="btn btn-ghost" data-jump-brokers="1" type="button">${svgIcon("brokers", 15)} ${esc(t("common.checkBrokers"))}</button>` : ""}
      </div>
    </section>
  `;
}

export async function runLockedButton(btn, busyLabel, fn, { toast = null, fallbackErr = "" } = {}) {
  if (!btn || btn.disabled) return undefined;
  const origHtml = btn.innerHTML;
  btn.disabled = true;
  if (busyLabel) btn.innerHTML = esc(busyLabel);
  try {
    return await fn();
  } catch (err) {
    if (toast) toast(`${(err && err.message) || fallbackErr || t("common.actionFailed")}`, "err");
    return undefined;
  } finally {
    btn.disabled = false;
    btn.innerHTML = origHtml;
  }
}

export function formatRunbookMarketPhase(phase, holidayName = "") {
  switch (phase) {
    case "HOLIDAY":
      return pickLang(
        `วันหยุดตลาด SET (${holidayName || "หยุดทำการ"})`,
        `SET Holiday (${holidayName || "Closed"})`
      );
    case "WEEKEND":
      return pickLang("วันหยุดเสาร์–อาทิตย์", "Weekend · Closed");
    case "MARKET_OPEN_AM":
    case "MARKET_OPEN_PM":
      return pickLang("ตลาดเปิด · พร้อมส่งคำสั่ง", "Market Open · Ready");
    case "LUNCH_BREAK":
      return pickLang("พักเที่ยง (เปิดบ่าย 14:00)", "Lunch Break (Opens 14:00)");
    case "PRE_MARKET":
      return pickLang("ก่อนเปิดตลาด · รอรอบ 10:00", "Pre-Market · Scheduled 10:00");
    case "AFTER_CLOSE":
    default:
      return pickLang("ตลาดปิดทำการ", "Market Closed");
  }
}

export function renderRunbookReadinessBar(data) {
  if (!data) return "";
  const r = data.readiness || {};
  const mktOpen = Boolean(r.is_market_open_now);
  const tradingDay = r.is_trading_day !== undefined ? Boolean(r.is_trading_day) : (data.market_phase !== "WEEKEND" && data.market_phase !== "HOLIDAY");
  const kss = (r.brokers && r.brokers.kss) || {};
  const lib = (r.brokers && r.brokers.lib) || {};
  const otp = r.otp_relay || {};
  const ksActive = Boolean(
    r.kill_switch !== undefined ? r.kill_switch : (data.kill_switch && data.kill_switch.is_active)
  );
  const reasons = Array.isArray(r.blocking_reasons) ? r.blocking_reasons : [];

  const brokerPill = (label, info) => {
    if (!info || info.ready === undefined) return "";
    const cls = info.ready ? "pill-green" : info.needed ? "pill-red" : "pill-muted";
    const icon = info.ready ? svgIcon("check", 12) : info.needed ? svgIcon("x", 12) : "";
    const note = info.pin_locked ? pickLang(" (PIN ล็อก)", " (PIN Locked)") : "";
    return `<span class="pill ${cls}">${icon} ${esc(label)}${esc(note)}</span>`;
  };

  return `
    <div class="meta-row" style="margin-bottom:6px;flex-wrap:wrap;gap:6px">
      <span class="pill ${mktOpen ? "pill-green" : tradingDay ? "pill-sky" : "pill-muted"}">${esc(formatRunbookMarketPhase(data.market_phase, data.holiday_name || r.holiday_name))}</span>
      <span class="pill ${data.is_today ? "pill-green" : "pill-amber"}">${data.is_today ? svgIcon("check", 12) : svgIcon("alert", 12)} ${pickLang("ข้อมูลวันที่", "As of")} ${esc(data.as_of || "—")}</span>
      <span class="pill ${ksActive ? "pill-red" : "pill-green"}">${ksActive ? svgIcon("shieldAlert", 12) : svgIcon("shield", 12)} ${ksActive ? "Kill-Switch ON" : "Kill-Switch OFF"}</span>
      ${brokerPill("KSS", kss)}
      ${brokerPill("LIB", lib)}
      ${otp.ready !== undefined ? `<span class="pill ${otp.ready ? "pill-green" : "pill-amber"}">OTP Relay</span>` : ""}
      <span class="pill ${data.dry_run ? "pill-amber" : "pill-red"}">${data.dry_run ? t("mode.dry") : t("mode.live")}</span>
    </div>
    ${
      reasons.length > 0
        ? `<div class="txt-amber" style="font-size:11.5px;margin-bottom:6px">${svgIcon("alert", 13)} ${pickLang("ติดเงื่อนไข:", "Blocked:")} ${esc(reasons.slice(0, 3).join(" · "))}</div>`
        : ""
    }
  `;
}

const _TH_MONTHS = ["", "ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.", "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."];
const _EN_MONTHS = ["", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const _TH_DAYS = ["อา.", "จ.", "อ.", "พ.", "พฤ.", "ศ.", "ส."];
const _EN_DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

/** Format a Bangkok date+time label (e.g. "อา. 22 พ.ย. 2026 · 12:42:02" / "Sun 22 Nov 2026 · 12:42:02"). */
export function formatBkkDateTime(dateInput = new Date()) {
  const dt = dateInput instanceof Date ? dateInput : new Date(dateInput);
  const ms = Number.isFinite(dt.getTime()) ? dt.getTime() : Date.now();
  const bkk = new Date(ms + 7 * 3600 * 1000);
  const dow = bkk.getUTCDay();
  const dd = bkk.getUTCDate();
  const mm = bkk.getUTCMonth() + 1;
  const yyyy = bkk.getUTCFullYear();
  const hh = String(bkk.getUTCHours()).padStart(2, "0");
  const mi = String(bkk.getUTCMinutes()).padStart(2, "0");
  const ss = String(bkk.getUTCSeconds()).padStart(2, "0");
  if (isEn()) {
    return `${_EN_DAYS[dow]} ${dd} ${_EN_MONTHS[mm]} ${yyyy} · ${hh}:${mi}:${ss}`;
  }
  return `${_TH_DAYS[dow]} ${dd} ${_TH_MONTHS[mm]} ${yyyy} · ${hh}:${mi}:${ss}`;
}

/** Format LINE OA monthly quota reset date (1st 00:00 JST = 22:00 ICT prev day). */
export function formatQuotaResetLabel(quota) {
  if (quota && quota.reset_label && !isEn()) return String(quota.reset_label);
  const jstMs = Date.now() + 9 * 3600 * 1000;
  const jstNow = new Date(jstMs);
  const nextMonthJstUtcMs = Date.UTC(jstNow.getUTCFullYear(), jstNow.getUTCMonth() + 1, 1, 0, 0, 0) - 9 * 3600 * 1000;
  const rJst = new Date(nextMonthJstUtcMs + 9 * 3600 * 1000);
  const rBkk = new Date(nextMonthJstUtcMs + 7 * 3600 * 1000);
  const hh = String(rBkk.getUTCHours()).padStart(2, "0");
  const mm = String(rBkk.getUTCMinutes()).padStart(2, "0");
  if (isEn()) {
    const jstStr = `${rJst.getUTCDate()} ${_EN_MONTHS[rJst.getUTCMonth() + 1]} 00:00 JST`;
    const bkkStr = `${rBkk.getUTCDate()} ${_EN_MONTHS[rBkk.getUTCMonth() + 1]} ${hh}:${mm} ICT`;
    return `Resets ${bkkStr} (${jstStr})`;
  }
  const jstStr = `${rJst.getUTCDate()} ${_TH_MONTHS[rJst.getUTCMonth() + 1]} 00:00 JST`;
  const bkkStr = `${rBkk.getUTCDate()} ${_TH_MONTHS[rBkk.getUTCMonth() + 1]} ${hh}:${mm} น.`;
  return `รีเซ็ต ${bkkStr} (${jstStr})`;
}
