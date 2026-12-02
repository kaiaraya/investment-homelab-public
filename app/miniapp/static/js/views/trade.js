import { getLatestPortfolioAccounts, getLatestPortfolioEquity, markPortfolioStale, setLatestPortfolioData } from "./portfolio.js";
import { miniappApi } from "../api.js";
import { getLang, isEn, pickLang, t } from "../i18n.js";
import { svgIcon } from "../icons.js";
import { getQuoteDisplay, pickRandomQuote } from "../quotes.js";
import {
  calcBoardLotsFromBudget,
  esc,
  fmtInt,
  fmtMoney,
  formatBkkDateTime,
  formatRunbookMarketPhase,
  getShortUptickTicks,
  newIdempotencyKey,
  nextSetTick,
  quoteRefPrice,
  renderQuickQuoteBox,
  renderRunbookReadinessBar,
  roundToSetTick,
  runLockedButton,
  setTickSize,
} from "../utils.js";

const BUDGET_MULTIPLIERS = [
  { mult: 1, label: "1x" },
  { mult: 1.5, label: "1.5x" },
  { mult: 2, label: "2x" },
];

function getSavedBaseBudget(state = _state) {
  const hubVal = Number(state?.hubData?.suggest_entry?.budget_per_slot_thb || 0);
  if (Number.isFinite(hubVal) && hubVal >= 1000) return Math.round(hubVal);
  const inputVal = Number(state?.seBudgetInput || 0);
  if (Number.isFinite(inputVal) && inputVal >= 1000) return Math.round(inputVal);
  return 50000;
}

function getMultiplierPresets(base) {
  const cleanBase = Math.max(1000, Math.round(Number(base || 50000)));
  return BUDGET_MULTIPLIERS.map((m) => ({
    mult: m.mult,
    label: m.label,
    value: Math.round(cleanBase * m.mult),
  }));
}

function getRecommendedSlotInfo(state = _state) {
  const se = state?.hubData?.suggest_entry;
  const ref = se?.sizing_reference || {};
  const slots = Math.max(1, Number(ref.recommended_slots || se?.quota?.cap_unique_tickers || 7));
  const cachedEq = getLatestPortfolioEquity();
  const netEqRaw = ref.net_equity_thb !== null && ref.net_equity_thb !== undefined
    ? Number(ref.net_equity_thb)
    : cachedEq
      ? Number(cachedEq.net_equity_thb)
      : null;
  if (netEqRaw === null || !Number.isFinite(netEqRaw) || netEqRaw <= 0) return null;
  const backendRec =
    ref.net_equity_thb !== null && ref.net_equity_thb !== undefined && Number(ref.recommended_budget_thb) >= 1000
      ? Math.round(Number(ref.recommended_budget_thb))
      : Math.max(1000, Math.round(netEqRaw / slots / 1000) * 1000);
  const partial =
    ref.net_equity_thb !== null && ref.net_equity_thb !== undefined
      ? Boolean(ref.net_equity_partial)
      : Boolean(cachedEq?.partial);
  return {
    netEquity: netEqRaw,
    recommendedBudget: backendRec,
    slots,
    partial,
  };
}

let _state = {
  subtab: "order", // "order" | "quick" | "sbl" | "funds"
  side: "buy",
  broker: "lib",
  account: "cash",
  symbol: "",
  amountMode: "volume", // "volume" | "value" | "all"
  volume: "100",
  targetValue: "50000",
  targetValueDirty: false,
  price: "",
  quote: null,
  preview: null,
  idemKey: newIdempotencyKey(),
  orderAdvOpen: false,
  // Quick mode
  quickBudget: 50000,
  quickBudgetDirty: false,
  quickAutoShort: false,
  quickBundleSym: "",
  quickPool: null,
  quickKssQuote: null,
  quickLibQuote: null,
  // SBL mode
  sblAction: "return",
  sblVolume: "",
  sblVolumeFromPrefill: false,
  sblPool: null,
  sblLots: [],
  sblReturnableBySym: {},
  sblLotsLoading: false,
  sblLotsLoaded: false,
  sblLotsAttempted: false,
  sblLotsError: "",
  sblSelectedLotId: "",
  sblRemark: "",
  sblAdvOpen: false,
  // Runbook Auto-Exit preview
  runbookOpen: false,
  runbookLoading: false,
  runbookError: "",
  runbookData: null,
  runbookAllowStale: false,
  runbookSelected: {},
  // Priority Hub & Suggest Entry
  manualAdvOpen: false,
  closedRefOpen: false,
  activeQuote: null,
  hubLoading: false,
  hubError: "",
  hubData: null,
  powerRefreshing: false,
  seBudgetInput: "50000",
  seBudgetDirty: false,
  seModalOpen: false,
  sePolling: false,
  sePollError: "",
  sePollData: null,
  seAllowStale: false,
  seOverrideQuota: false,
  seSelected: {},
  seFilter: "all", // "all" | "eligible" | "short" | "long"
  seLiveEnabled: true,
  seStreamAbort: null,
  sePollFallbackTimer: null,
  seLastTickAt: "",
  seSubmitting: false,
  seSubmitResult: null,
  statusData: null,
  routingKey: "",
  // Funds (Deposit QR & Withdraw ATS)
  fundsBroker: "lib", // "lib" | "kss"
  fundsOp: "deposit", // "deposit" | "withdraw"
  fundsLoading: false,
  fundsLoaded: false,
  fundsAttempted: false,
  fundsError: "",
  fundsData: null,
  fundsLibAmount: "50000",
  fundsLibQrLoading: false,
  fundsLibQr: null,
  fundsKssQrLoading: false,
  fundsKssQrAttempted: false,
  fundsKssQr: null,
  fundsLibBankId: "",
  fundsLibWdAmount: "",
  fundsLibWdAll: false,
  fundsKssDate: "",
  fundsKssAmtMode: "AMT", // "AMT" | "ALL" | "EE"
  fundsKssWdAmount: "",
  fundsWdError: "",
  fundsIdemKey: newIdempotencyKey(),
};

function _toFiniteOrNull(v) {
  if (v === null || v === undefined || v === "") return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

function _computeMaxLots(buyingPower, budget) {
  const bp = _toFiniteOrNull(buyingPower);
  const b = Number(budget || 0);
  if (bp === null || !Number.isFinite(b) || b <= 0) return null;
  return Math.max(0, Math.floor(bp / b));
}

function _computeShortLotsFromEe(ee, buyingPower, budget) {
  const eeNum = _toFiniteOrNull(ee);
  if (eeNum !== null) {
    if (eeNum <= 0) return { max_lots: 0, safe_max_lots: 0 };
    const power50 = eeNum / 0.5;
    return {
      max_lots: _computeMaxLots(power50, budget),
      safe_max_lots: _computeMaxLots(eeNum, budget),
    };
  }
  return {
    max_lots: _computeMaxLots(buyingPower, budget),
    safe_max_lots: null,
  };
}

function _formatShortSblImMeta(c) {
  if (!c || c.side !== "SHORT") return "";
  const parts = [];
  if (c.sbl_available_vol != null) parts.push(`· SBL ${fmtInt(c.sbl_available_vol)}`);
  if (c.sbl_im_pct != null) {
    const eeReq = Number(c.ee_required_thb || 0);
    parts.push(`· IM ${fmtInt(c.sbl_im_pct)}%${eeReq > 0 ? ` (ใช้ EE ~฿${fmtInt(eeReq)})` : ""}`);
  }
  return parts.join(" ");
}

function _calcSelectedEeThb(selectedEntries, candByKey) {
  return selectedEntries.reduce((sum, [k]) => {
    const c = candByKey.get(k);
    if (!c || c.side !== "SHORT") return sum;
    const eeReq = Number(c.ee_required_thb || 0);
    if (eeReq > 0) return sum + eeReq;
    const pv = Number(c.planned_value || 0);
    const imPct = Number(c.sbl_im_pct || 50);
    return pv > 0 ? sum + (pv * imPct) / 100 : sum;
  }, 0);
}

const _TH_DAYS_LOC = ["อา.", "จ.", "อ.", "พ.", "พฤ.", "ศ.", "ส."];
const _EN_DAYS_LOC = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const _TH_MONTHS_LOC = ["ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.", "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."];
const _EN_MONTHS_LOC = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

function _formatPowerAsOf(asOf) {
  if (!asOf) return "";
  const s = String(asOf).trim();
  if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(s)) {
    return formatBkkDateTime(s);
  }
  if (/^\d{2}:\d{2}/.test(s)) return s.slice(0, 5);
  // Re-localize cached Bangkok date strings (e.g. from portfolio.js) on TH <-> EN switch
  const bkkRe = /^([^\s]+)\s+(\d{1,2})\s+([^\s]+)\s+(\d{4})(?:\s*·\s*(.+))?$/;
  const m = s.match(bkkRe);
  if (m) {
    const [, rawDow, dayNum, rawMon, yearNum, timePart] = m;
    const dowIdx = _TH_DAYS_LOC.indexOf(rawDow) !== -1 ? _TH_DAYS_LOC.indexOf(rawDow) : _EN_DAYS_LOC.indexOf(rawDow);
    const monIdx = _TH_MONTHS_LOC.indexOf(rawMon) !== -1 ? _TH_MONTHS_LOC.indexOf(rawMon) : _EN_MONTHS_LOC.indexOf(rawMon);
    if (dowIdx !== -1 && monIdx !== -1) {
      const dow = isEn() ? _EN_DAYS_LOC[dowIdx] : _TH_DAYS_LOC[dowIdx];
      const mon = isEn() ? _EN_MONTHS_LOC[monIdx] : _TH_MONTHS_LOC[monIdx];
      return `${dow} ${dayNum} ${mon} ${yearNum}${timePart ? ` · ${timePart}` : ""}`;
    }
  }
  return s;
}

function _powerFromPortfolioCache(portCache, shortR, longR, effBudget) {
  if (!portCache) return null;
  const accts = Array.isArray(portCache.accounts) ? portCache.accounts : [];
  const brokers = portCache.brokers || {};
  const byKey = new Map();
  for (const a of accts) {
    if (!a || typeof a !== "object") continue;
    const b = String(a.broker || "").toLowerCase();
    const k = String(a.key || "").toLowerCase() || (b === "lib" ? "lib_cash" : "");
    if (k) byKey.set(k, a);
  }
  if (byKey.size === 0) {
    for (const r of [shortR, longR]) {
      const bk = brokers[r.broker];
      const k = `${r.broker}_${r.account}`;
      if (bk && typeof bk === "object" && !byKey.has(k)) {
        byKey.set(k, {
          key: k,
          broker: r.broker,
          label: routeLabel(r.broker, r.account),
          account_no: bk.account_no || null,
          available: Boolean(bk.available),
          error: bk.error || null,
          excess_equity: bk.excess_equity,
          line_available: bk.line_available,
          cash_balance: bk.cash_balance,
        });
      }
    }
  }
  const buildEntry = (broker, account) => {
    const k = `${broker}_${account}`;
    const a = byKey.get(k);
    if (!a) return null;
    const avail = Boolean(a.available);
    const ee = avail ? _toFiniteOrNull(a.excess_equity) : null;
    const line = avail ? _toFiniteOrNull(a.line_available) : null;
    const cash = avail ? _toFiniteOrNull(a.cash_balance) : null;
    const isMargin = account === "margin" || ee !== null;
    const bp = line !== null ? line : (isMargin && ee !== null ? Math.max(0, ee / 0.5) : cash);
    const lotsInfo = avail
      ? (isMargin ? _computeShortLotsFromEe(ee, bp, effBudget) : { max_lots: _computeMaxLots(bp, effBudget), safe_max_lots: null })
      : { max_lots: null, safe_max_lots: null };
    return {
      broker,
      account,
      route: `${broker}:${account}`,
      key: k,
      label: a.label || routeLabel(broker, account),
      account_no: a.account_no || null,
      available: avail,
      error: a.error || null,
      excess_equity: ee,
      line_available: line,
      cash_balance: cash,
      buying_power: bp,
      buying_power_source: line !== null ? "line_available" : (isMargin && ee !== null ? "excess_equity_50pct" : cash !== null ? "cash_balance" : null),
      max_lots: lotsInfo.max_lots,
      safe_max_lots: lotsInfo.safe_max_lots,
    };
  };
  const byRoute = {};
  for (const [b, a] of [["kss", "margin"], ["lib", "cash"]]) {
    const ent = buildEntry(b, a);
    if (ent) byRoute[`${b}:${a}`] = ent;
  }
  const shortEntry = buildEntry(shortR.broker, shortR.account);
  const longEntry = buildEntry(longR.broker, longR.account);
  if (!shortEntry && !longEntry && Object.keys(byRoute).length === 0) return null;
  return {
    as_of: portCache.as_of || null,
    short: shortEntry,
    long: longEntry,
    by_route: byRoute,
  };
}

function resolveTradeAccountPower(state = _state, budgetOverride = null, { preferLivePoll = false } = {}) {
  const shortR = defaultRouteForSide("short", state.statusData);
  const longR = defaultRouteForSide("buy", state.statusData);
  const inputNum = Number(state.seBudgetInput || 0);
  const effBudget =
    budgetOverride !== null && Number.isFinite(Number(budgetOverride)) && Number(budgetOverride) >= 1000
      ? Number(budgetOverride)
      : Number.isFinite(inputNum) && inputNum >= 1000
        ? inputNum
        : getSavedBaseBudget(state);

  const pollPower = state.sePollData?.account_power || null;
  const hubPower = state.hubData?.suggest_entry?.account_power || null;
  const portPower = _powerFromPortfolioCache(getLatestPortfolioAccounts(), shortR, longR, effBudget);

  const pickSrc = preferLivePoll && pollPower ? pollPower : portPower || hubPower || pollPower;
  const fallbackEntry = (broker, account) => ({
    broker,
    account,
    route: `${broker}:${account}`,
    key: `${broker}_${account}`,
    label: routeLabel(broker, account),
    available: false,
    error: null,
    excess_equity: null,
    line_available: null,
    cash_balance: null,
    buying_power: null,
    buying_power_source: null,
    max_lots: null,
  });

  const normalizeEntry = (entry, fallbackBroker, fallbackAccount) => {
    const base = entry ? { ...entry } : fallbackEntry(fallbackBroker, fallbackAccount);
    const avail = Boolean(base.available);
    const ee = avail ? _toFiniteOrNull(base.excess_equity) : null;
    const line = avail ? _toFiniteOrNull(base.line_available) : null;
    const cash = avail ? _toFiniteOrNull(base.cash_balance) : null;
    const isMargin = fallbackAccount === "margin" || base.account === "margin" || ee !== null;
    const bp = avail ? (line !== null ? line : (isMargin && ee !== null ? Math.max(0, ee / 0.5) : cash)) : null;
    const lotsInfo = avail
      ? (isMargin ? _computeShortLotsFromEe(ee, bp, effBudget) : { max_lots: _computeMaxLots(bp, effBudget), safe_max_lots: null })
      : { max_lots: null, safe_max_lots: null };
    const hubRouteEntry = hubPower?.by_route?.[`${fallbackBroker}:${fallbackAccount}`] || null;
    const pollRouteEntry = pollPower?.by_route?.[`${fallbackBroker}:${fallbackAccount}`] || null;
    const pendingIn = _toFiniteOrNull(base.pending_inbound_thb)
      ?? _toFiniteOrNull(pollRouteEntry?.pending_inbound_thb)
      ?? _toFiniteOrNull(hubRouteEntry?.pending_inbound_thb)
      ?? 0;
    return {
      ...base,
      available: avail,
      excess_equity: ee,
      line_available: line,
      cash_balance: cash,
      pending_inbound_thb: pendingIn,
      buying_power: bp,
      max_lots: lotsInfo.max_lots,
      safe_max_lots: lotsInfo.safe_max_lots,
    };
  };

  const shortEntry = normalizeEntry(pickSrc?.short || pickSrc?.by_route?.[`${shortR.broker}:${shortR.account}`], shortR.broker, shortR.account);
  const longEntry = normalizeEntry(pickSrc?.long || pickSrc?.by_route?.[`${longR.broker}:${longR.account}`], longR.broker, longR.account);

  const byRoute = {};
  const allRoutes = new Set([
    "kss:margin",
    "lib:cash",
    `${shortR.broker}:${shortR.account}`,
    `${longR.broker}:${longR.account}`,
    ...Object.keys(hubPower?.by_route || {}).filter((rk) => rk !== "kss:cash"),
    ...Object.keys(portPower?.by_route || {}).filter((rk) => rk !== "kss:cash"),
    ...Object.keys(pollPower?.by_route || {}).filter((rk) => rk !== "kss:cash"),
  ]);
  for (const rk of allRoutes) {
    const [b, a] = rk.split(":");
    const raw = (preferLivePoll ? pollPower?.by_route?.[rk] : null) || portPower?.by_route?.[rk] || hubPower?.by_route?.[rk] || pollPower?.by_route?.[rk];
    byRoute[rk] = normalizeEntry(raw, b, a);
  }

  return {
    asOf: pickSrc?.as_of || hubPower?.as_of || null,
    budgetPerSlot: effBudget,
    short: shortEntry,
    long: longEntry,
    byRoute,
    hasData: Boolean(shortEntry.available || longEntry.available),
  };
}

function fmtMaxLots(n) {
  const count = Number(n || 0);
  const k = fmtInt(n);
  return pickLang(`สูงสุด ${k} เทรด`, `Max ${k} ${count === 1 ? "slot" : "slots"}`);
}

function fmtSafeLots(n, { withIm = true } = {}) {
  const k = fmtInt(n);
  if (withIm) {
    return pickLang(` (Safe ${k} เทรด · IM 50%)`, ` (Safe ${k} · IM 50%)`);
  }
  return pickLang(` (Safe ${k} เทรด)`, ` (Safe ${k})`);
}

function renderTradePowerStrip(state, { context = "hub", budgetOverride = null, routeKey = null, side = null } = {}) {
  const power = resolveTradeAccountPower(state, budgetOverride, { preferLivePoll: context === "modal" });
  const shortP = power.short;
  const longP = power.long;
  const asOfTxt = _formatPowerAsOf(power.asOf);

  if (context === "hub") {
    const shortLow = shortP.available && shortP.excess_equity !== null && shortP.excess_equity <= 0;
    const shortMain = shortP.available && shortP.excess_equity !== null
      ? `EE <strong class="nowrap">฿${fmtInt(shortP.excess_equity)}</strong>`
      : "EE —";
    const shortSafeNote = shortP.safe_max_lots !== null ? fmtSafeLots(shortP.safe_max_lots, { withIm: true }) : "";
    const shortLineHtml = shortP.line_available !== null
      ? ` · <span class="nowrap">${esc(pickLang("วงเงิน", "Line"))} ฿${fmtInt(shortP.line_available)}</span>`
      : "";
    const shortWarnNote = shortLow ? pickLang(" · EE ≤ 0 (เปิด Short เพิ่มไม่ได้)", " · EE ≤ 0 (Short paused)") : "";
    const shortSubHtml = shortP.available
      ? (shortP.max_lots !== null
        ? `<strong id="tr-short-max-lots" class="${shortP.max_lots === 0 || shortLow ? "txt-amber" : "txt-sky"}">${esc(fmtMaxLots(shortP.max_lots))}</strong><span id="tr-short-safe-note">${esc(shortSafeNote)}</span>${shortLineHtml}${esc(shortWarnNote)}`
        : `<span id="tr-short-max-lots">${shortP.line_available !== null ? `<span class="nowrap">${esc(pickLang("วงเงิน", "Line"))} ฿${fmtInt(shortP.line_available)}</span>` : esc(pickLang("รอข้อมูลกำลังซื้อ", "Awaiting EE"))}</span>${esc(shortWarnNote)}`)
      : `<span id="tr-short-max-lots">${esc(shortP.error || pickLang("กดรีเฟรชเพื่ออัปเดต", "Tap refresh to sync"))}</span>`;

    const longMain = longP.available && longP.buying_power !== null
      ? `${pickLang("คงเหลือ", "Available")} <strong class="nowrap">฿${fmtInt(longP.buying_power)}</strong>`
      : `${pickLang("คงเหลือ", "Available")} —`;
    const cashNoteHtml =
      longP.available && longP.cash_balance !== null && longP.line_available !== null && Math.round(longP.cash_balance) !== Math.round(longP.line_available)
        ? ` · <span class="nowrap">${esc(pickLang("เงินสด", "Cash"))} ฿${fmtInt(longP.cash_balance)}</span>`
        : "";
    const longLotsTxt = longP.available && longP.max_lots !== null
      ? `<strong id="tr-long-max-lots" class="${longP.max_lots === 0 ? "txt-amber" : "txt-sky"}">${esc(fmtMaxLots(longP.max_lots))}</strong>${cashNoteHtml}`
      : `<span id="tr-long-max-lots">${esc(longP.available ? "—" : (longP.error || pickLang("กดรีเฟรชเพื่ออัปเดต", "Tap refresh to sync")))}</span>`;

    const sharedLineBanner =
      shortP.route && longP.route && shortP.route === longP.route
        ? `<div class="muted" id="tr-shared-line-note" style="font-size:11px;margin-top:6px">${svgIcon("alert", 12)} ${esc(pickLang("Long และ Short ใช้วงเงินร่วมกันในบัญชี Margin", "Long & Short share the same Margin buying power"))}</div>`
        : "";
    const sizingRef = state?.hubData?.suggest_entry?.sizing_reference || {};
    const transitTotal = Number(sizingRef.in_transit_broker_thb || 0);
    const transitParts = [];
    if (Number(shortP.pending_inbound_thb || 0) > 0) {
      transitParts.push(`${shortP.label} +฿${fmtInt(shortP.pending_inbound_thb)}`);
    }
    if (Number(longP.pending_inbound_thb || 0) > 0 && longP.key !== shortP.key) {
      transitParts.push(`${longP.label} +฿${fmtInt(longP.pending_inbound_thb)}`);
    }
    const transitBanner = transitTotal > 0
      ? `<div id="tr-transit-note" style="margin-top:6px;padding:6px 9px;border-radius:8px;background:#FFFBEB;border:1px solid #FDE68A;color:#92400E;font-size:11px;line-height:1.4">
           ⏳ ${esc(pickLang(
             `มีเงินระหว่างโอนข้ามโบรกผ่าน BBL +฿${fmtInt(transitTotal)}${transitParts.length ? ` (${transitParts.join(" · ")})` : ""} — บวกคืนในงบต่อ 1 ไม้แล้ว แต่ยังไม่รวมในกำลังซื้อจริงจนกว่าเงินจะเข้าปลายทาง`,
             `In-transit broker transfer via BBL +฿${fmtInt(transitTotal)}${transitParts.length ? ` (${transitParts.join(" · ")})` : ""} — included in slot sizing, excluded from live buying power until settled`
           ))}
         </div>`
      : "";

    return `
      <div class="trade-power-strip" id="trade-power-strip">
        <div class="trade-power-head">
          <span>${svgIcon("portfolio", 14)} ${esc(pickLang("กำลังซื้อพอร์ต", "Buying Power"))}${asOfTxt ? ` · ${esc(asOfTxt)}` : ""}</span>
          <button id="tr-power-refresh-btn" class="pill-btn pill-sky" type="button" aria-label="${esc(t("common.refresh"))}" title="${esc(t("common.refresh"))}" ${state.powerRefreshing ? "disabled" : ""}>${state.powerRefreshing ? "..." : svgIcon("refresh", 13)}</button>
        </div>
        <div class="trade-power-grid">
          <div id="tr-power-short" class="trade-power-cell ${shortLow ? "trade-power-warn" : ""}">
            <span class="trade-power-label">Short (${esc(shortP.label)})</span>
            <span class="trade-power-val">${shortMain}</span>
            <span class="trade-power-sub">${shortSubHtml}</span>
            <div class="trade-power-actions">
              <button type="button" class="power-funds-btn power-funds-dep" data-funds-jump="kss:deposit">${esc(t("funds.quickDeposit"))}</button>
              <button type="button" class="power-funds-btn power-funds-wd" data-funds-jump="kss:withdraw">${esc(t("funds.quickWithdraw"))}</button>
            </div>
          </div>
          <div id="tr-power-long" class="trade-power-cell">
            <span class="trade-power-label">Long (${esc(longP.label)})</span>
            <span class="trade-power-val">${longMain}</span>
            <span class="trade-power-sub">${longLotsTxt}</span>
            <div class="trade-power-actions">
              <button type="button" class="power-funds-btn power-funds-dep" data-funds-jump="lib:deposit">${esc(t("funds.quickDeposit"))}</button>
              <button type="button" class="power-funds-btn power-funds-wd" data-funds-jump="lib:withdraw">${esc(t("funds.quickWithdraw"))}</button>
            </div>
          </div>
        </div>
        ${sharedLineBanner}
        ${transitBanner}
      </div>
    `;
  }

  if (context === "modal") {
    const shortLotsTag = shortP.available && shortP.max_lots !== null
      ? ` (<strong id="se-short-max-lots" class="${shortP.max_lots === 0 ? "txt-amber" : "txt-sky"}">${esc(fmtMaxLots(shortP.max_lots))}</strong>${shortP.safe_max_lots !== null ? esc(pickLang(` · Safe ${fmtInt(shortP.safe_max_lots)} เทรด`, ` · Safe ${fmtInt(shortP.safe_max_lots)}`)) : ""})`
      : "";
    const shortTxt = shortP.available && shortP.excess_equity !== null
      ? `Short EE <strong>฿${fmtInt(shortP.excess_equity)}</strong>${shortLotsTag}`
      : shortP.available && shortP.line_available !== null
        ? `Short Line <strong>฿${fmtInt(shortP.line_available)}</strong>${shortLotsTag}`
        : "Short EE —";
    const longTxt = longP.available && longP.buying_power !== null
      ? `${pickLang("Long เหลือ", "Long Avail.")} <strong>฿${fmtInt(longP.buying_power)}</strong>${longP.max_lots !== null ? ` (<strong class="txt-sky">${esc(fmtMaxLots(longP.max_lots))}</strong>)` : ""}`
      : pickLang("Long เหลือ —", "Long Avail. —");
    return `<div id="se-modal-power-bar" class="trade-power-inline">${shortTxt} · ${longTxt}</div>`;
  }

  if (context === "order") {
    const rk = routeKey || `${state.broker}:${state.account}`;
    const isShortSide = side === "short" || side === "cover" || state.account === "margin";
    const rawEntry = power.byRoute[rk] || (isShortSide ? shortP : longP);
    const orderBudget = state.amountMode === "value" && Number(state.targetValue) >= 1000
      ? Number(state.targetValue)
      : getSavedBaseBudget(state);
    if (isShortSide) {
      const low = rawEntry.available && rawEntry.excess_equity !== null && rawEntry.excess_equity <= 0;
      const shortLots = rawEntry.available
        ? _computeShortLotsFromEe(rawEntry.excess_equity, rawEntry.buying_power, orderBudget)
        : { max_lots: null, safe_max_lots: null };
      const shortLotsHtml = shortLots.max_lots !== null
        ? ` · <strong id="tr-order-short-max-lots" class="${shortLots.max_lots === 0 || low ? "txt-amber" : "txt-sky"}">${esc(fmtMaxLots(shortLots.max_lots))}</strong><span id="tr-order-short-safe-note">${shortLots.safe_max_lots !== null ? esc(fmtSafeLots(shortLots.safe_max_lots, { withIm: false })) : ""}</span>`
        : `<span id="tr-order-short-max-lots"></span>`;
      const valTxt = rawEntry.available && rawEntry.excess_equity !== null
        ? `EE <strong>฿${fmtInt(rawEntry.excess_equity)}</strong>${shortLotsHtml}${rawEntry.line_available !== null ? ` · Line ฿${fmtInt(rawEntry.line_available)}` : ""}${low ? " ⚠️" : ""}`
        : `EE — <span id="tr-order-short-max-lots"></span>${esc(pickLang("(กดรีเฟรชด้านบนเพื่อดึงข้อมูล)", "(Tap refresh above to sync)"))}`;
      return `
        <div id="tr-order-power-strip" class="trade-power-inline ${low ? "trade-power-warn" : ""}">
          <span class="muted">${esc(rawEntry.label)}</span>
          <span>${valTxt}</span>
        </div>
      `;
    }
    const maxLots = rawEntry.available && rawEntry.buying_power !== null
      ? _computeMaxLots(rawEntry.buying_power, orderBudget)
      : null;
    const cashDiff = rawEntry.available && rawEntry.cash_balance !== null && rawEntry.line_available !== null && Math.round(rawEntry.cash_balance) !== Math.round(rawEntry.line_available)
      ? ` (Cash ฿${fmtInt(rawEntry.cash_balance)})`
      : "";
    const valTxt = rawEntry.available && rawEntry.buying_power !== null
      ? `${pickLang("เหลือ", "Avail.")} <strong>฿${fmtInt(rawEntry.buying_power)}</strong>${cashDiff} · <strong id="tr-order-max-lots" class="txt-sky">${esc(fmtMaxLots(maxLots))}</strong>`
      : `${pickLang("เหลือ —", "Avail. —")} <span id="tr-order-max-lots"></span>`;
    return `
      <div id="tr-order-power-strip" class="trade-power-inline">
        <span class="muted">${esc(rawEntry.label)}</span>
        <span>${valTxt}</span>
      </div>
    `;
  }

  // context === "quick"
  const qBudget = Math.max(100, Number(_state.quickBudget || getSavedBaseBudget(state)));
  const qLots = longP.available && longP.buying_power !== null ? _computeMaxLots(longP.buying_power, qBudget) : null;
  const qShortLots = shortP.available
    ? _computeShortLotsFromEe(shortP.excess_equity, shortP.buying_power, qBudget)
    : { max_lots: null, safe_max_lots: null };
  const qShortTxt = shortP.available && shortP.excess_equity !== null
    ? `Short EE <strong>฿${fmtInt(shortP.excess_equity)}</strong>${qShortLots.max_lots !== null ? ` (<strong id="tr-quick-short-max-lots" class="${qShortLots.max_lots === 0 ? "txt-amber" : "txt-sky"}">${esc(fmtMaxLots(qShortLots.max_lots))}</strong><span id="tr-quick-short-safe-note">${qShortLots.safe_max_lots !== null ? ` · Safe ${fmtInt(qShortLots.safe_max_lots)}` : ""}</span>)` : ` <span id="tr-quick-short-max-lots"></span>`}`
    : `Short EE — <span id="tr-quick-short-max-lots"></span>`;
  const qLongTxt = longP.available && longP.buying_power !== null
    ? `${pickLang("Long เหลือ", "Long Avail.")} <strong>฿${fmtInt(longP.buying_power)}</strong> (<strong id="tr-quick-max-lots" class="txt-sky">${esc(fmtMaxLots(qLots))}</strong>)`
    : `${pickLang("Long เหลือ —", "Long Avail. —")} <span id="tr-quick-max-lots"></span>`;
  return `<div id="tr-quick-power-strip" class="trade-power-inline">${qShortTxt} · ${qLongTxt}</div>`;
}

function getQuotaUiState(d, state) {
  const q = (d && d.quota) || {};
  const overrideQuota = Boolean(state.seOverrideQuota || d?.override_quota);
  const remTotal = Number(q.remaining_total || 0);
  const remLong = Number(q.remaining_long || 0);
  const remShort = Number(q.remaining_short || 0);
  const freeSlots = Number(q.free_slots || 0);
  const capSlots = Number(q.cap_unique_tickers || 7);
  const buf = Number(q.overselect_buffer ?? 2);

  const hasMaxTotal = q.max_selectable_total !== undefined;
  const maxSelTotal = overrideQuota
    ? null
    : hasMaxTotal
      ? (q.max_selectable_total === null ? null : Number(q.max_selectable_total))
      : (d?.is_hold_cash ? 0 : (remTotal > 0 ? remTotal + buf : 0));

  const hasMaxLong = q.max_selectable_long !== undefined;
  const maxSelLong = overrideQuota
    ? null
    : hasMaxLong
      ? (q.max_selectable_long === null ? null : Number(q.max_selectable_long))
      : (d?.is_hold_cash ? 0 : (remLong > 0 ? Math.min(maxSelTotal ?? (remLong + buf), remLong + buf) : 0));

  const hasMaxShort = q.max_selectable_short !== undefined;
  const maxSelShort = overrideQuota
    ? null
    : hasMaxShort
      ? (q.max_selectable_short === null ? null : Number(q.max_selectable_short))
      : (d?.is_hold_cash ? 0 : (remShort > 0 ? Math.min(maxSelTotal ?? (remShort + buf), remShort + buf) : 0));

  return {
    overrideQuota,
    remTotal,
    remLong,
    remShort,
    freeSlots,
    capSlots,
    buf,
    maxSelTotal,
    maxSelLong,
    maxSelShort,
  };
}

function buildQuotaWarningBanner(qs, selectedCount) {
  if (qs.overrideQuota) {
    return `<div id="se-quota-warning" class="se-quota-warn" role="status" aria-live="polite">⚠️ <strong>ปลดล็อกโควต้า (Override)</strong> · เลือกอยู่ <strong>${selectedCount}</strong> เทรด · โควต้าแนะนำวันนี้ ${qs.remTotal} เทรด (${qs.remLong}L/${qs.remShort}S) · ว่างในพอร์ต ${qs.freeSlots}/${qs.capSlots} — ตัดสินใจส่งด้วยตัวเอง</div>`;
  }
  if (selectedCount > qs.remTotal) {
    return `<div id="se-quota-warning" class="se-quota-warn is-info" role="status" aria-live="polite">ℹ️ เลือกเกินโควต้าหลัก <strong>+${selectedCount - qs.remTotal}</strong> เทรด (โควต้าสำรองเผื่อบางตัวไม่ match · โควต้าหลัก ${qs.remTotal} / สูงสุด ${qs.maxSelTotal})</div>`;
  }
  return `<div id="se-quota-warning" class="se-quota-warn" style="display:none" role="status" aria-live="polite"></div>`;
}

const RB_GUARD_META = {
  READY: { text: "พร้อมส่ง", cls: "pill-green" },
  ADJUSTED_VOL: { text: "ปรับตามพอร์ต", cls: "pill-amber" },
  SKIPPED_ALREADY_ORDERED: { text: "มีออเดอร์แล้ว", cls: "pill-muted" },
  SKIPPED_NOT_HELD: { text: "ไม่มีหุ้นในพอร์ต", cls: "pill-muted" },
  SKIPPED_ODD_LOT: { text: "เศษหุ้น < 100", cls: "pill-muted" },
  BROKER_UNAVAILABLE: { text: "Session ไม่พร้อม", cls: "pill-red" },
};

function routingSignature() {
  return "kss:margin|lib:cash";
}

function defaultRouteForSide(side) {
  if (side === "short" || side === "cover") {
    return { broker: "kss", account: "margin" };
  }
  return { broker: "lib", account: "cash" };
}

function lockedRouteDisplay(side) {
  if (side === "short" || side === "cover") {
    return "Krungsri · Credit Balance";
  }
  return "Liberator · Cash";
}

function routeLabel(broker, account) {
  const b = broker === "kss" ? "KSS" : "LIB";
  const a = account === "margin" ? "Margin" : "Cash";
  return `${b} ${a}`;
}

function renderRunbookPanel(state) {
  if (!state.runbookOpen) return "";
  const d = state.runbookData;
  const items = d && Array.isArray(d.items) ? d.items : [];
  const qObj = d && d.schedule && d.schedule.queue;
  const pendingQ = qObj && (qObj.status === "PENDING" || qObj.status === "AUTO_PENDING") ? qObj : null;
  const ksActive = Boolean(d && d.kill_switch && d.kill_switch.is_active);
  const selectable = items.filter((it) => it.guard_status === "READY" || it.guard_status === "ADJUSTED_VOL");
  const selectedSyms = selectable.filter((it) => state.runbookSelected[it.symbol] !== false).map((it) => it.symbol);
  const staleBlocked = Boolean(d && !d.is_today && !state.runbookAllowStale);
  const holidayBlocked = Boolean(d && (d.is_holiday || d.market_phase === "HOLIDAY" || d.market_phase === "WEEKEND"));
  const canSubmit = Boolean(d && d.ledger_available && !ksActive && !holidayBlocked && selectedSyms.length > 0 && !staleBlocked);

  return `
    <section class="card" id="runbook-exit-card" style="display:flex;flex-direction:column;gap:8px">
      <div class="card-head" style="margin:0">
        <div>
          <div class="card-title" style="font-size:13.5px">${svgIcon("orders", 15)} ${esc(t("trade.runbookTitle"))}</div>
          <div class="muted" style="font-size:11.5px">KSS Margin / LIB Cash</div>
        </div>
        <div class="field-row">
          <button id="tr-runbook-refresh-btn" class="pill-btn pill-sky" type="button" ${state.runbookLoading ? "disabled" : ""} aria-label="${esc(t("common.refresh"))}">${svgIcon("refresh", 13)}</button>
          <button id="tr-runbook-close-btn" class="pill-btn pill-muted" type="button">${esc(t("common.hide"))}</button>
        </div>
      </div>

      ${state.runbookLoading && !d
      ? `<div class="muted" style="font-size:12px">${esc(pickLang("กำลังตรวจแผนขายและเทียบพอร์ตจริง...", "Checking exit plan against live portfolio..."))}</div>`
      : state.runbookError
        ? `<div class="txt-red" style="font-size:12px">${svgIcon("alert", 13)} ${esc(state.runbookError)}</div>`
        : !d
          ? ""
          : `
                ${renderRunbookReadinessBar(d)}
                ${ksActive
            ? `<div class="txt-red" style="font-size:12px">${svgIcon("shieldAlert", 13)} ${esc(t("ks.activeBanner"))}</div>`
            : ""
          }
                ${pendingQ
            ? `<div class="field-row" style="justify-content:space-between;background:var(--brand-soft);padding:6px 10px;border-radius:10px">
                         <span style="font-size:12px">${svgIcon("schedule", 13)} ${esc(pickLang(`รอส่งอัตโนมัติเวลา ${pendingQ.scheduled_time || "—"}`, `Scheduled auto-exit at ${pendingQ.scheduled_time || "—"}`))}</span>
                         <button id="tr-runbook-goto-nego" class="btn btn-ghost btn-xs" type="button">${esc(t("orders.goSchedule"))}</button>
                       </div>`
            : ""
          }
                ${!d.ledger_available
            ? `<div class="txt-red" style="font-size:12px">${svgIcon("alert", 13)} ${esc(d.ledger_error || pickLang("ไม่พบไฟล์แผนเช้า", "positions_ledger.json not found"))}</div>`
            : items.length === 0
              ? `<div class="muted" style="font-size:12px">${esc(pickLang("วันนี้ไม่มีรายการขายตามแผน", "No Runbook exits today"))}</div>`
              : `
                        ${!d.is_today
                ? `<label class="toggle-row" for="tr-runbook-allow-stale">
                                 <input id="tr-runbook-allow-stale" type="checkbox" ${state.runbookAllowStale ? "checked" : ""}>
                                 <span>⚠️ ข้อมูล as_of (${esc(d.as_of || "—")}) ไม่ใช่วันนี้ — ยืนยันใช้ข้อมูลย้อนหลัง</span>
                               </label>`
                : ""
              }
                        <div style="display:flex;flex-direction:column;gap:6px">
                          ${items
                .map((it) => {
                  const gm = RB_GUARD_META[it.guard_status] || { text: it.guard_status, cls: "pill-muted" };
                  const canCheck = it.guard_status === "READY" || it.guard_status === "ADJUSTED_VOL";
                  const checked = canCheck && state.runbookSelected[it.symbol] !== false;
                  const sideCls = it.action === "SELL" ? "pill-red" : "pill-amber";
                  return `
                                <div style="border:1px solid var(--border);border-radius:10px;padding:8px">
                                  <div class="field-row" style="justify-content:space-between;margin-bottom:4px">
                                    <label class="field-row" style="gap:6px;cursor:${canCheck ? "pointer" : "default"}">
                                      <input type="checkbox" data-rb-sym="${esc(it.symbol)}" ${checked ? "checked" : ""} ${!canCheck ? "disabled" : ""}>
                                      <strong>${esc(it.symbol)}</strong>
                                      <span class="pill ${sideCls}">${esc(it.action)}</span>
                                    </label>
                                    <span class="pill ${gm.cls}">${esc(gm.text)}</span>
                                  </div>
                                  <div class="muted" style="font-size:11.5px;display:flex;flex-wrap:wrap;gap:8px">
                                    <span>ส่ง: <strong class="${it.net_send_vol > 0 ? "txt-sky" : ""}">${fmtInt(it.net_send_vol)} หุ้น</strong></span>
                                    ${it.lure_price != null ? `<span>Lure: <strong>฿${fmtMoney(it.lure_price)}</strong></span>` : it.quote_ok === false ? `<span class="txt-red">Quote ❌</span>` : ""}
                                    <span>${esc(it.exit_reason || "")}</span>
                                  </div>
                                </div>
                              `;
                })
                .join("")}
                        </div>
                        <button id="tr-runbook-submit-btn" class="btn btn-amber" style="width:100%" type="button" ${canSubmit ? "" : "disabled"}>
                          ⚡ ส่งออเดอร์ Exit (${selectedSyms.length} เทรด)
                        </button>
                      `
          }
              `
    }
    </section>
  `;
}

const QUICK_BUDGET_PRESETS = [
  { value: 50000, label: "50k" },
  { value: 100000, label: "100k" },
  { value: 150000, label: "150k" },
];

function fmtCompactK(val) {
  const n = Number(val || 0);
  if (!Number.isFinite(n) || n <= 0) return "—";
  if (n >= 1000) {
    const k = n / 1000;
    return Number.isInteger(k) ? `${k}k` : `${k.toFixed(1)}k`;
  }
  return fmtInt(n);
}

function formatHubSchedulePill(exData) {
  const rbSched = exData && exData.schedule;
  const label = exData && exData.schedule_status_label;
  const tone = exData && exData.schedule_status_tone;
  if (label) {
    const cls =
      tone === "green"
        ? "pill-green"
        : tone === "sky"
          ? "pill-sky"
          : tone === "amber"
            ? "pill-amber"
            : tone === "red"
              ? "pill-red"
              : "pill-muted";
    return `<span class="pill ${cls}">${esc(label)}</span>`;
  }
  if (!rbSched) return `<span class="pill pill-muted">อัตโนมัติ</span>`;
  const q = rbSched.queue;
  const st = String(q?.status || (rbSched.auto_enabled === false ? "DISABLED" : "PENDING")).toUpperCase();
  if (st === "DONE") return `<span class="pill pill-green">✅ ส่ง Exit แล้ว</span>`;
  if (st === "AUTO_PENDING" || st === "PENDING") {
    return `<span class="pill pill-sky">${svgIcon("schedule", 12)} ${esc(pickLang(`นัด ${q?.scheduled_time || "10:00–10:30"}`, `At ${q?.scheduled_time || "10:00–10:30"}`))}</span>`;
  }
  if (st === "MISSED_WINDOW") return `<span class="pill pill-muted">เลยช่วง Auto</span>`;
  if (st === "DISABLED") return `<span class="pill pill-muted">ปิด Auto</span>`;
  if (st === "NO_EXITS") return `<span class="pill pill-green">ไม่มี Exit</span>`;
  return `<span class="pill pill-muted">${esc(st)}</span>`;
}

function renderMindsetQuoteCard(state) {
  const qRaw = state.activeQuote || pickRandomQuote();
  if (!state.activeQuote) state.activeQuote = qRaw;
  const q = getQuoteDisplay(qRaw, getLang());
  return `
    <section id="trade-mindset-quote-card" class="trade-quote-card" data-quote-id="${esc(q.id)}">
      <div class="trade-quote-head">
        <span class="trade-quote-tag">${svgIcon("quote", 12)} ${esc(t("trade.quoteTitle"))} · ${esc(q.categoryLabel)}</span>
        <button id="tr-quote-shuffle-btn" class="trade-quote-shuffle" type="button" aria-label="${esc(t("trade.quoteShuffle"))}" title="${esc(t("trade.quoteShuffle"))}">${svgIcon("shuffle", 14)}</button>
      </div>
      <blockquote class="trade-quote-text" id="tr-quote-text">“${esc(q.text)}”</blockquote>
      <div class="trade-quote-attr" id="tr-quote-attr">— ${esc(q.attribution)}</div>
    </section>
  `;
}

function renderPreSubmitQuoteStrip(state) {
  const qRaw = state.activeQuote || pickRandomQuote();
  if (!state.activeQuote) state.activeQuote = qRaw;
  const q = getQuoteDisplay(qRaw, getLang());
  return `
    <div class="pre-submit-quote-strip" data-pre-submit-quote="${esc(q.id)}">
      ${svgIcon("quote", 13)}
      <span>“${esc(q.text)}” <span class="muted">— ${esc(q.author)}</span></span>
    </div>
  `;
}

function renderTradeHubGrid(state) {
  const h = state.hubData;
  const ex = h && h.auto_exit;
  const se = h && h.suggest_entry;
  const currentBudgetNum = Number(state.seBudgetInput || 0);
  const isClosedDay = Boolean(
    h && (h.is_trading_day === false || h.market_phase === "WEEKEND" || h.market_phase === "HOLIDAY")
  );

  let stripExitTxt = pickLang("แผนขาย: กำลังโหลด...", "Exits: Loading...");
  let exitDetailHtml = `<div class="muted" style="font-size:12px">${esc(pickLang("กำลังตรวจรายการขายตามแผน...", "Checking exit plan..."))}</div>`;
  if (state.hubError && !h) {
    const rawErr = String(state.hubError || "");
    const friendlyErr = /not found|404/i.test(rawErr)
      ? pickLang("ยังไม่มีข้อมูลแผนขายวันนี้", "No exit plan available yet")
      : pickLang("เชื่อมต่อข้อมูลแผนขายชั่วคราวไม่ได้", "Unable to reach trade plan right now");
    stripExitTxt = pickLang("แผนขาย: ยังไม่พร้อม", "Exits: Unavailable");
    exitDetailHtml = `<div class="txt-amber" style="font-size:12px">${svgIcon("alert", 13)} ${esc(friendlyErr)}</div>`;
  } else if (ex) {
    if (!ex.ledger_available) {
      stripExitTxt = pickLang("แผนขาย: ไม่พบข้อมูล", "Exits: No ledger");
      exitDetailHtml = `<div class="txt-red" style="font-size:12px">${svgIcon("alert", 13)} ${esc(ex.error || pickLang("ไม่พบไฟล์แผนขาย", "Ledger unavailable"))}</div>`;
    } else if (!ex.items || ex.items.length === 0) {
      stripExitTxt = pickLang("แผนขายวันนี้: ไม่มี", "Exits today: None");
      exitDetailHtml = `<div class="muted" style="font-size:12px">${svgIcon("check", 13)} ${esc(pickLang(`ไม่มีหุ้นต้องขาย (${ex.as_of || "—"})`, `No exits (${ex.as_of || "—"})`))}</div>`;
    } else {
      const symsShort = ex.items.map((it) => it.symbol).join(", ");
      const symsDetail = ex.items
        .map((it) => `${it.symbol} (${it.action} ${fmtInt(it.shares)})`)
        .join(" · ");
      stripExitTxt = pickLang(`แผนขาย: ${ex.count} ตัว (${symsShort})`, `Exits: ${ex.count} (${symsShort})`);
      const staleExitPill = isClosedDay
        ? ` <span class="pill pill-muted">${esc(ex.as_of || "—")}</span>`
        : !ex.is_today
          ? ` <span class="pill pill-amber">${esc(t("trade.waitingMorningPlan", { date: ex.as_of || "—" }))}</span>`
          : "";
      exitDetailHtml = `
        <div style="font-size:12.5px">
          <span class="pill pill-amber">${ex.count} ${esc(pickLang("รายการ", Number(ex.count) === 1 ? "item" : "items"))}</span>
          <strong style="margin-left:6px">${esc(symsDetail)}</strong>
          ${staleExitPill}
        </div>
      `;
    }
  }

  let stripEntryTxt = state.hubError && !h
    ? pickLang("แผนซื้อ: ยังไม่พร้อม", "Entries: Unavailable")
    : pickLang("แผนซื้อ: กำลังโหลด...", "Entries: Loading...");
  let entryHeaderPills = `<span class="pill pill-muted">Top 8</span>`;
  let entryMetaLine = state.hubError && !h
    ? esc(pickLang("กดปุ่มด้านล่างเพื่อลองเชื่อมต่ออีกครั้ง", "Tap below to retry loading candidates"))
    : esc(pickLang("กำลังตรวจโควตาพอร์ต...", "Checking portfolio slots..."));
  if (se) {
    if (!se.ledger_available) {
      stripEntryTxt = pickLang("แผนซื้อ: ไม่พบข้อมูล", "Entries: Unavailable");
      entryHeaderPills = `<span class="pill pill-red">${esc(pickLang("ไม่พบไฟล์", "Missing"))}</span>`;
      entryMetaLine = esc(se.error || pickLang("ไม่พบข้อมูลหุ้นแนะนำวันนี้", "Candidates file unavailable"));
    } else {
      const q = se.quota || {};
      const reg = se.regime || {};
      const ref = se.sizing_reference || {};
      const mL = Number(q.model_long || 0);
      const mS = Number(q.model_short || 0);
      const remTot = Number(se.remaining_total || 0);
      const free = Number(q.free_slots || 0);
      const remHeld = Number(q.remaining_unique_tickers || 0);
      const cap = Number(q.cap_unique_tickers || 7);

      stripEntryTxt = se.is_hold_cash
        ? pickLang(`แผนซื้อ: พักเงินสด (ว่าง ${free}/${cap})`, `Entries: Hold Cash (${free}/${cap} free)`)
        : pickLang(`แผนซื้อ: ${mL}L:${mS}S · ใช้ได้ ${remTot} (ว่าง ${free}/${cap})`, `Entries: ${mL}L:${mS}S · ${remTot} open (${free}/${cap} free)`);

      const qBadge = se.is_hold_cash
        ? `<span class="pill pill-muted">0L:0S Hold Cash</span>`
        : `<span class="pill ${mS > 0 ? "pill-red" : "pill-green"}">${mL}L:${mS}S · ${esc(pickLang(`ใช้ได้ ${remTot}`, `${remTot} left`))}</span>`;
      const closedRefPill = isClosedDay
        ? `<span class="pill pill-muted">${esc(t("trade.closedRefBadge"))}</span>`
        : "";
      entryHeaderPills = `
        ${closedRefPill}
        ${qBadge}
        <span class="pill pill-sky">${remHeld}/${cap} ${esc(pickLang(`ว่าง ${free}`, `${free} free`))}</span>
      `;
      const staleEntrySuffix = isClosedDay
        ? ` · ${esc(pickLang("อ้างอิง", "Ref"))} ${esc(se.as_of || "—")}`
        : !se.is_today
          ? ` · ${esc(t("trade.waitingMorningPlan", { date: se.as_of || "—" }))}`
          : "";
      entryMetaLine = `${esc(reg.regime_10 || reg.mode || "—")} · Margin ${esc(ref.margin_multiplier ?? 1)}x · HM ${Number(ref.house_money_multiplier ?? 1).toFixed(2)}x${staleEntrySuffix}`;
    }
  }

  const cardsHtml = `
    <section class="card trade-main-card" id="hub-suggest-entry-card">
      <div class="trade-main-head">
        <span class="trade-main-title">${svgIcon("sparkles", 15)} ${esc(t("trade.suggestTitle"))}</span>
        <div class="trade-hub-pills">${entryHeaderPills}</div>
      </div>
      <div class="muted" style="font-size:11.5px">${entryMetaLine}</div>
      ${renderTradePowerStrip(state, { context: "hub" })}

      <div style="display:flex;flex-direction:column;gap:6px">
        <div class="field-label" style="margin:0">${esc(pickLang("งบต่อเทรด (บาท)", "Budget per Position (THB)"))}</div>
        ${(() => {
          const rec = getRecommendedSlotInfo(state);
          const isRecMode = !se || se.budget_mode !== "manual";
          const recActive = Boolean(rec && isRecMode && currentBudgetNum === rec.recommendedBudget);
          const recBtnHtml = rec
            ? `<div class="se-budget-chips has-rec"><button id="se-apply-recommend-btn" type="button" class="se-budget-chip se-budget-chip-rec ${recActive ? "active" : ""}" data-apply-rec="${rec.recommendedBudget}" title="${esc(pickLang(`คำนวณจากพอร์ตสุทธิ (${fmtInt(rec.netEquity)} ÷ ${rec.slots})`, `Calculated from Net Equity (${fmtInt(rec.netEquity)} ÷ ${rec.slots})`))}">${svgIcon("sparkles", 12)} ${esc(pickLang(`ใช้งบแนะนำ (${fmtCompactK(rec.recommendedBudget)})`, `Use Recommended (${fmtCompactK(rec.recommendedBudget)})`))}</button></div>`
            : "";
          const subHtml = rec
            ? `<div class="muted" id="se-recommend-row" style="font-size:11.5px">${esc(pickLang(`แนะนำ ฿${fmtInt(rec.recommendedBudget)}/เทรด (พอร์ตสุทธิ ฿${fmtInt(rec.netEquity)} ÷ ${rec.slots}${rec.partial ? " · บางบัญชีออฟไลน์" : ""})`, `Suggested ฿${fmtInt(rec.recommendedBudget)}/slot (Net Eq ฿${fmtInt(rec.netEquity)} ÷ ${rec.slots}${rec.partial ? " · Partial" : ""})`))}</div>`
            : se && se.ledger_available
              ? `<div class="muted" id="se-recommend-row" style="font-size:11.5px">${esc(pickLang("ซิงก์หน้าพอร์ตเพื่อคำนวณงบแนะนำอัตโนมัติ", "Sync Portfolio tab to compute suggested slot budget"))}</div>`
              : "";
          return `
            ${recBtnHtml}
            ${subHtml}
          `;
        })()}
        <div class="se-budget-row">
          <input id="se-budget-input" class="se-budget-input" type="number" step="5000" min="1000" inputmode="numeric" value="${esc(state.seBudgetInput)}" title="${esc(pickLang("งบต่อเทรด (บาท)", "Budget per slot (THB)"))}">
          <button id="se-budget-save-btn" class="btn btn-ghost btn-sm" type="button">${esc(t("common.save"))}</button>
        </div>
      </div>

      <button id="tr-suggest-poll-btn" class="btn btn-primary" style="width:100%" type="button" ${state.sePolling || isClosedDay ? "disabled" : ""}>
        ${esc(
          isClosedDay
            ? t("trade.closedSubmitDisabled")
            : state.sePolling
              ? pickLang("กำลังโหลดกระดาน...", "Loading board...")
              : pickLang("เปิดกระดานคัดหุ้น & ส่งหลายออเดอร์", "Open Entry Scanner & Multi-Order")
        )}
      </button>
    </section>

    <section class="card trade-main-card" id="hub-auto-exit-card">
      <div class="trade-main-head">
        <span class="trade-main-title">${svgIcon("orders", 15)} ${esc(isClosedDay ? t("trade.runbookRefTitle") : t("trade.runbookTitle"))}</span>
        ${isClosedDay ? `<span class="pill pill-muted">${esc(t("trade.closedRefBadge"))}</span>` : formatHubSchedulePill(ex)}
      </div>
      ${exitDetailHtml}
      <button id="tr-runbook-fetch-btn" class="btn btn-tonal btn-sm" style="width:100%" type="button" ${isClosedDay ? "disabled" : ""}>
        ${esc(isClosedDay ? t("trade.closedSubmitDisabled") : pickLang("ดูรายการและส่งคำสั่งขาย", "Review & Submit Exits"))}
      </button>
    </section>
  `;

  if (isClosedDay) {
    const dayLabel = isEn()
      ? (h && (h.day_label_en || h.closed_reason_en)) || "Market Closed"
      : (h && (h.day_label_th || h.closed_reason)) || "ตลาดปิดทำการ";
    const dayShort =
      h.day_type === "SUNDAY"
        ? pickLang("วันอาทิตย์", "Sunday")
        : h.day_type === "SATURDAY"
          ? pickLang("วันเสาร์", "Saturday")
          : h.holiday_name || pickLang("วันหยุดตลาด SET", "SET Holiday");
    const todayDateLbl = isEn()
      ? (h && (h.today_label_en || h.daily_date)) || "—"
      : (h && (h.today_label_th || h.daily_date)) || "—";
    const nextOpenLbl = isEn()
      ? (h && (h.next_trading_day_label_en || h.next_trading_day_label || h.next_trading_day)) || "—"
      : (h && (h.next_trading_day_label || h.next_trading_day)) || "—";
    const refDate = (se && se.as_of) || (ex && ex.as_of) || "—";
    const isHol = Boolean(h && (h.is_holiday || h.day_type === "MARKET_HOLIDAY" || h.market_phase === "HOLIDAY"));
    const heroHeadline = isHol
      ? `${todayDateLbl} · ${dayShort}`
      : `${todayDateLbl} · ${pickLang("ตลาดหลักทรัพย์ปิดทำการ", "SET Market Closed")}`;

    return `
      <div class="trade-status-strip" id="trade-status-strip" data-closed-day="1">
        <span><strong>${esc(t("trade.closedStrip", { day: dayShort }))}</strong></span>
        <span><strong>${esc(t("trade.closedNextOpen", { date: nextOpenLbl }))}</strong></span>
      </div>

      <section id="trade-closed-hero" class="trade-closed-hero ${isHol ? "is-holiday" : ""}" data-day-type="${esc(h.day_type || h.market_phase || "CLOSED")}">
        <div class="trade-closed-hero-head">
          <div class="trade-closed-hero-title">
            ${svgIcon("moon", 18)}
            <span>${esc(heroHeadline)}</span>
          </div>
          <span class="pill pill-sky">${svgIcon("calendar", 11)} ${esc(t("trade.closedNextOpen", { date: nextOpenLbl }))}</span>
        </div>
        <div class="muted" style="font-size:12.5px;line-height:1.45">${esc(t("trade.closedHeroSub"))}</div>
        <div class="trade-closed-actions">
          <button id="tr-closed-goto-sched" class="btn btn-tonal btn-sm" type="button">${svgIcon("schedule", 13)} ${esc(t("trade.goSchedule"))}</button>
          <button id="tr-closed-goto-port" class="btn btn-ghost btn-sm" type="button">${svgIcon("portfolio", 13)} ${esc(t("trade.goPortfolio"))}</button>
        </div>
      </section>

      <button id="tr-closed-ref-toggle" class="adv-toggle" type="button" aria-expanded="${state.closedRefOpen ? "true" : "false"}">
        <span>${svgIcon("orders", 13)} ${esc(t("trade.closedRefToggle", { date: refDate }))} ${state.closedRefOpen ? svgIcon("chevronDown", 13) : svgIcon("chevronRight", 13)}</span>
        <span class="muted" style="font-weight:500">${esc(state.closedRefOpen ? t("common.hide") : pickLang("เปิดดู", "Preview"))}</span>
      </button>

      ${state.closedRefOpen ? `<div id="tr-closed-ref-panel" class="trade-ref-panel">${cardsHtml}</div>` : ""}
    `;
  }

  return `
    <div class="trade-status-strip" id="trade-status-strip">
      <span><strong>${esc(stripExitTxt)}</strong></span>
      <span><strong>${esc(stripEntryTxt)}</strong></span>
    </div>
    ${cardsHtml}
  `;
}

function renderSuggestModalRow(c, state, selCounts) {
  const key = `${c.side}:${c.ticker}`;
  const selObj = state.seSelected[key] || { checked: false, price_mode: "lure" };
  const checked = Boolean(selObj.checked) && Boolean(c.selectable);
  const pmode = c.match_allowed && selObj.price_mode === "match" ? "match" : "lure";
  const sideCapHit = selCounts.overrideQuota
    ? false
    : c.side === "LONG"
      ? (selCounts.maxLong !== null && selCounts.long >= selCounts.maxLong)
      : (selCounts.maxShort !== null && selCounts.short >= selCounts.maxShort);
  const totalCapHit = selCounts.overrideQuota
    ? false
    : (selCounts.maxTotal !== null && selCounts.total >= selCounts.maxTotal);
  const capReached = !checked && (totalCapHit || sideCapHit);
  const cbDisabled = !c.selectable || capReached || state.seSubmitting;
  const pct = c.live_pct_change;
  const pctStr = pct == null ? "—" : `${pct > 0 ? "+" : ""}${Number(pct).toFixed(2)}%`;
  const pctCls = pct == null ? "pill-muted" : pct >= 0 ? "pill-green" : "pill-red";
  const showPx = pmode === "match" && c.match_price ? c.match_price : c.lure_price;
  const rowCls = checked ? "is-checked" : c.selectable ? "is-eligible" : "is-disabled";
  const multVal = Number(c.effective_multiplier || 1);
  const hmMultVal = Number(c.house_money_multiplier || 1);
  const multTag = `${multVal.toFixed(2)}x${hmMultVal > 1 ? " HM" : ""}`;
  const multCls = multVal > 1 ? "pill-green" : multVal < 1 ? "pill-amber" : "pill-muted";

  return `
    <div class="se-row-compact ${rowCls}" data-se-row="${esc(key)}">
      <div class="field-row" style="justify-content:space-between;gap:6px">
        <label class="field-row" style="gap:7px;cursor:${cbDisabled ? "default" : "pointer"};min-width:0">
          <input class="se-chk" type="checkbox" data-se-chk="${esc(key)}" ${checked ? "checked" : ""} ${cbDisabled ? "disabled" : ""}>
          <span class="muted" style="font-size:11px">#${esc(c.rank)}</span>
          <strong style="font-size:13px">${esc(c.ticker)}</strong>
          <span class="pill ${c.side === "SHORT" ? "pill-red" : "pill-green"}">${esc(c.side)}</span>
          <span class="pill ${multCls}" data-se-mult title="${esc(c.edge_tier_label || "")} · งบเทรด ฿${fmtInt(c.effective_budget_thb || 0)}">${esc(multTag)}</span>
        </label>
        <div class="field-row" style="gap:5px;flex-shrink:0">
          <span style="font-size:12.5px;font-weight:700" data-se-last>${c.last != null ? `฿${fmtMoney(c.last)}` : "—"}</span>
          <span class="pill ${pctCls}" data-se-pct>${esc(pctStr)}</span>
        </div>
      </div>
      <div class="muted" style="font-size:11px;display:flex;flex-wrap:wrap;gap:6px;align-items:center;padding-left:24px">
        <span>Prior ${c.prior_close != null ? `฿${fmtMoney(c.prior_close)}` : "—"}</span>
        <span data-se-target>${showPx != null ? `→ เป้า <strong class="txt-sky">฿${fmtMoney(showPx)}</strong>` : ""}</span>
        <span data-se-shares>${c.planned_shares >= 100 ? `· ${fmtInt(c.planned_shares)} หุ้น (฿${fmtInt(c.planned_value)})` : ""}</span>
        <span data-se-sbl>${esc(_formatShortSblImMeta(c))}</span>
        ${c.high_atr_warning ? `<span class="pill pill-amber">ATR ${Number(c.atr20_pct || 0).toFixed(1)}%</span>` : ""}
        <span data-se-reason>${!c.selectable && c.disabled_reason ? `<span class="pill pill-muted">${esc(c.disabled_reason)}</span>` : ""}</span>
      </div>
      ${checked && c.match_allowed
      ? `<div class="field-row" style="gap:6px;padding-left:24px;margin-top:2px">
               <span class="muted" style="font-size:10.5px">ราคาสั่งซื้อ:</span>
               <button type="button" class="se-mode-btn ${pmode === "lure" ? "active" : ""}" data-se-pmode="${esc(key)}" data-val="lure">${c.side === "SHORT" ? "Lure (Offer1)" : "Lure (Bid1)"}</button>
               <button type="button" class="se-mode-btn ${pmode === "match" ? "active" : ""}" data-se-pmode="${esc(key)}" data-val="match">${c.side === "SHORT" ? "Match (Bid1)" : "Match (Offer1)"}</button>
             </div>`
      : ""
    }
    </div>
  `;
}

function renderSuggestModal(state) {
  if (!state.seModalOpen) return "";
  const d = state.sePollData;
  const subRes = state.seSubmitResult;
  const qs = getQuotaUiState(d, state);
  const { overrideQuota, remTotal, remLong, remShort, buf, maxSelTotal, maxSelLong, maxSelShort } = qs;

  const selectedEntries = Object.entries(state.seSelected).filter(([, v]) => v && v.checked);
  const selectedCount = selectedEntries.length;
  const selCounts = {
    total: selectedCount,
    long: selectedEntries.filter(([k]) => k.startsWith("LONG:")).length,
    short: selectedEntries.filter(([k]) => k.startsWith("SHORT:")).length,
    remTotal,
    remLong,
    remShort,
    maxTotal: maxSelTotal,
    maxLong: maxSelLong,
    maxShort: maxSelShort,
    overrideQuota,
  };

  const candsAll = (d && Array.isArray(d.candidates) ? d.candidates : []);
  const candByKey = new Map(candsAll.map((c) => [`${c.side}:${c.ticker}`, c]));
  const totalSelectedThb = selectedEntries.reduce((sum, [k]) => {
    const c = candByKey.get(k);
    return sum + Number((c && c.planned_value) || 0);
  }, 0);
  const totalSelectedEeThb = _calcSelectedEeThb(selectedEntries, candByKey);

  const eligibleCount = candsAll.filter((c) => c.selectable).length;
  const shortCount = candsAll.filter((c) => c.side === "SHORT").length;
  const longCount = candsAll.filter((c) => c.side === "LONG").length;
  const activeFilter = state.seFilter || "all";
  const filteredCands = candsAll.filter((c) => {
    if (activeFilter === "eligible") return Boolean(c.selectable);
    if (activeFilter === "short") return c.side === "SHORT";
    if (activeFilter === "long") return c.side === "LONG";
    return true;
  });

  const brokersTxt = d && d.brokers
    ? Object.entries(d.brokers)
      .map(([b, info]) => {
        const lineTxt = info && info.line_available != null ? `฿${fmtInt(info.line_available)}` : (info?.error || "N/A");
        return `${b.toUpperCase()} ${lineTxt}`;
      })
      .join(" · ")
    : "—";

  let bodyHtml = "";
  let footHtml = `<button id="se-modal-close-foot" class="btn btn-ghost" style="width:100%" type="button">ปิดหน้าต่าง</button>`;

  if (state.sePolling && !d) {
    bodyHtml = `<div class="sheet-busy-box"><span class="spinner"></span><span>กำลังดึงข้อมูล Top 8 และเชื่อมต่อกระดานสด...</span></div>`;
  } else if (state.sePollError && !d) {
    bodyHtml = `<div class="sheet-status-box sheet-status-err"><strong>❌ Poll ไม่สำเร็จ</strong><div class="muted">${esc(state.sePollError)}</div></div>`;
  } else if (subRes) {
    const rows = Array.isArray(subRes.results) ? subRes.results : [];
    bodyHtml = `
      <div class="sheet-status-box ${subRes.ok ? (subRes.dry_run ? "sheet-status-dry" : "sheet-status-ok") : "sheet-status-err"}">
        <strong>${subRes.dry_run ? "🧪 [DRY-RUN] " : ""}${subRes.ok ? "✅ ดำเนินการ Multitrade สำเร็จ" : "⚠️ มีรายการส่งไม่สำเร็จ"} (${subRes.submitted_count}/${rows.length} เทรด)</strong>
        <div class="muted" style="font-size:11.5px">${esc(subRes.line_status || "")}</div>
      </div>
      ${rows
        .map((r) => {
          const stCls = r.ok ? (r.dry_run ? "pill-amber" : "pill-green") : "pill-red";
          return `
            <div class="se-row-compact">
              <div class="field-row" style="justify-content:space-between">
                <span><strong>${esc(r.symbol)}</strong> <span class="pill ${r.side === "SHORT" ? "pill-red" : "pill-green"}">${esc(r.side)}</span></span>
                <span class="pill ${stCls}">${esc(r.status)}</span>
              </div>
              <div class="muted" style="font-size:11.5px">
                ${fmtInt(r.shares)} หุ้น @ ฿${fmtMoney(r.price)} (${esc(r.price_mode || "lure")})
                ${r.order_no ? ` · #${esc(r.order_no)}` : ""}
                ${r.retried_uptick ? ` · <span class="txt-sky">Auto-retry Uptick</span>` : ""}
              </div>
              ${r.error ? `<div class="txt-red" style="font-size:11.5px">${esc(r.error)}</div>` : ""}
            </div>
          `;
        })
        .join("")}
    `;
    footHtml = `
      <div style="display:flex;gap:8px">
        <button id="se-goto-orders" class="btn btn-primary" style="flex:1" type="button">📋 ไปดู Orders</button>
        <button id="se-res-close" class="btn btn-ghost" type="button">ปิด</button>
      </div>
    `;
  } else if (d) {
    bodyHtml = `
      ${d.is_hold_cash && !overrideQuota
        ? `<div class="sheet-status-box sheet-status-warn" style="padding:7px 10px">
               <div class="field-row" style="justify-content:space-between;gap:6px">
                 <span style="font-size:11.5px"><strong>⚪ Hold Cash (0L:0S)</strong> · ดูราคาสดได้ (ติ๊ก Override ด้านบนหากต้องการส่ง)</span>
               </div>
             </div>`
        : ""
      }
      ${!d.is_today
        ? `<label class="toggle-row" for="se-allow-stale">
               <input id="se-allow-stale" type="checkbox" ${state.seAllowStale ? "checked" : ""}>
               <span style="font-size:11.5px">⚠️ ข้อมูล Report วันที่ ${esc(d.as_of || "—")} ไม่ใช่วันนี้ — ยืนยันใช้ข้อมูลย้อนหลัง</span>
             </label>`
        : ""
      }
      ${filteredCands.length === 0
        ? `<div class="muted" style="font-size:12px;padding:16px 0;text-align:center">ไม่มีหุ้นในหมวดที่กรอง</div>`
        : filteredCands.map((c) => renderSuggestModalRow(c, state, selCounts)).join("")
      }
    `;

    const selSummaryTxt = overrideQuota
      ? `เลือก <strong>${selectedCount}</strong> เทรด (Override)`
      : `เลือก <strong>${selectedCount}/${maxSelTotal}</strong> เทรด${selectedCount > remTotal ? ` (+${selectedCount - remTotal} สำรอง)` : ""}`;
    const eeNoteHtml = totalSelectedEeThb > 0 ? ` · ใช้ EE ~<strong>฿${fmtInt(totalSelectedEeThb)}</strong>` : "";
    footHtml = `
      <div class="field-row" style="justify-content:space-between;font-size:11.5px" id="se-selected-summary">
        <span>${selSummaryTxt}</span>
        <span class="muted">รวมประมาณ <strong>฿${fmtInt(totalSelectedThb)}</strong>${eeNoteHtml}</span>
      </div>
      ${renderPreSubmitQuoteStrip(state)}
      <div style="display:flex;gap:8px">
        <button id="se-modal-submit-btn" class="btn ${d.dry_run ? "btn-amber" : "btn-primary"}" style="flex:1" type="button" ${selectedCount === 0 || state.sePolling || state.seSubmitting ? "disabled" : ""}>
          ${state.seSubmitting
        ? "⏳ กำลังส่ง Batch..."
        : `${d.dry_run ? "🧪 " : "🚀 "}ยืนยันส่งคำสั่ง (${selectedCount} เทรด)`
      }
        </button>
        <button id="se-modal-close-foot" class="btn btn-ghost" type="button">ยกเลิก</button>
      </div>
    `;
  }

  const quotaHeadline = overrideQuota
    ? `โควตาแนะนำ: <strong>${remTotal} เทรด</strong> (${remLong}L/${remShort}S · ปลดล็อก Override)`
    : `โควตาหลัก: <strong>${remTotal} เทรด</strong> (${remLong}L/${remShort}S)${maxSelTotal > 0 ? ` · เลือกได้ <strong>${maxSelTotal}</strong> (+${buf} สำรอง)` : ""}`;

  return `
    <div id="se-poll-backdrop" class="sheet-backdrop" role="dialog" aria-modal="true" aria-label="Suggest Entry Multitrade">
      <div class="suggest-modal-panel">
        <div class="suggest-modal-head">
          <div style="min-width:0">
            <strong style="font-size:14px">🎯 Multitrade Poll (Top 8)</strong>
            <div class="muted" style="font-size:10.5px" id="se-live-clock">${d && d.dry_run ? "DRY-RUN" : "LIVE"} · อัปเดต ${esc(state.seLastTickAt || (d && d.now_bkk) || "—")}</div>
          </div>
          <div class="field-row" style="gap:6px;flex-shrink:0">
            <button id="se-live-toggle" class="se-live-pill ${state.seLiveEnabled ? "" : "is-paused"}" type="button" ${state.seSubmitting ? "disabled" : ""}>
              ${state.seLiveEnabled ? "🟢 Live 2s" : "⏸️ หยุด"}
            </button>
            <button id="se-modal-repoll" class="pill-btn pill-sky" type="button" ${state.sePolling || state.seSubmitting ? "disabled" : ""} aria-label="รีเฟรชพอร์ตและราคาทั้งหมด" title="รีเฟรชพอร์ต+ราคาทั้งหมด">🔄</button>
            <button id="se-modal-close" class="pill-btn pill-muted" type="button" aria-label="ปิด">✕</button>
          </div>
        </div>
        ${d
      ? `<div class="suggest-modal-sub">
                 <div class="field-row" style="justify-content:space-between;gap:6px;flex-wrap:wrap" id="se-quota-summary">
                   <span>${quotaHeadline}</span>
                   <span class="muted" id="se-brokers-line">งบฐาน ฿${fmtInt(d.budget_per_slot_thb)}${Number(d.sizing_reference?.house_money_multiplier || 1) > 1 ? ` · HM ${Number(d.sizing_reference.house_money_multiplier).toFixed(2)}x` : ""} · ${esc(brokersTxt)}</span>
                 </div>
                 ${renderTradePowerStrip(state, { context: "modal", budgetOverride: d.budget_per_slot_thb })}
                 <div class="se-override-bar">
                   <label class="se-override-label" for="se-override-quota">
                     <input class="se-chk" id="se-override-quota" type="checkbox" ${overrideQuota ? "checked" : ""} ${state.seSubmitting ? "disabled" : ""}>
                     <span>🔓 ปลดล็อกโควต้า (Override — แสดงคำเตือนแทนการล็อก)</span>
                   </label>
                 </div>
                 ${buildQuotaWarningBanner(qs, selectedCount)}
                 <div class="se-filter-bar">
                   <button type="button" class="se-filter-btn ${activeFilter === "all" ? "active" : ""}" data-se-filter="all">ทั้งหมด (${candsAll.length})</button>
                   <button type="button" class="se-filter-btn ${activeFilter === "eligible" ? "active" : ""}" data-se-filter="eligible">✅ เข้าเกณฑ์ (${eligibleCount})</button>
                   <button type="button" class="se-filter-btn ${activeFilter === "short" ? "active" : ""}" data-se-filter="short">SHORT (${shortCount})</button>
                   <button type="button" class="se-filter-btn ${activeFilter === "long" ? "active" : ""}" data-se-filter="long">LONG (${longCount})</button>
                 </div>
               </div>`
      : ""
    }
        <div class="suggest-modal-body" id="se-modal-body">${bodyHtml}</div>
        <div class="suggest-modal-foot">${footHtml}</div>
      </div>
    </div>
  `;
}

function renderOrderSubtab(state) {
  const q = state.quote;
  const prev = state.preview;
  const locked = defaultRouteForSide(state.side);
  const routeVal = `${locked.broker}:${locked.account}`;
  const lockedText = lockedRouteDisplay(state.side);
  const sideLabel = state.side.toUpperCase();
  const symClean = String(state.symbol || "").trim().toUpperCase();
  const advSummary = `${routeLabel(locked.broker, locked.account)} · ${state.price ? `฿${esc(state.price)}` : pickLang("ราคาตลาด", "Market")
    }`;

  return `
    <section class="card">
      ${state.hubData && state.hubData.is_trading_day === false ? `<div class="sheet-status-box sheet-status-warn" style="padding:7px 10px;font-size:11.5px">${svgIcon("alert", 13)} <span>${esc(t("trade.closedManualWarn"))}</span></div>` : ""}
      <div class="seg-bar">
        ${["buy", "sell", "short", "cover"]
      .map(
        (s) =>
          `<button class="seg-btn side-${s} ${state.side === s ? "active" : ""}" data-side="${s}" type="button">${s.toUpperCase()}</button>`
      )
      .join("")}
      </div>
      ${renderTradePowerStrip(state, { context: "order", routeKey: routeVal, side: state.side })}

      <div class="field-col">
        <label class="field-label" for="tr-symbol">${esc(t("trade.symbol"))}</label>
        <div class="field-row">
          <input id="tr-symbol" class="text-input" value="${esc(state.symbol)}" placeholder="PTT, AOT" autocapitalize="characters">
          <button id="tr-quote-btn" class="btn btn-ghost" type="button">${esc(pickLang("เช็กราคา", "Quote"))}</button>
        </div>
      </div>

      ${q
      ? `<div class="quote-strip">
               <div class="quote-box" data-tap-px="${q.bid_1 ?? ""}"><small>Bid1</small><strong>${q.bid_1 ? `฿${fmtMoney(q.bid_1)}` : "—"}</strong></div>
               <div class="quote-box" data-tap-px="${q.last ?? ""}"><small>Last</small><strong>${q.last ? `฿${fmtMoney(q.last)}` : "—"}</strong></div>
               <div class="quote-box" data-tap-px="${q.offer_1 ?? ""}"><small>Offer1</small><strong>${q.offer_1 ? `฿${fmtMoney(q.offer_1)}` : "—"}</strong></div>
             </div>`
      : ""
    }

      ${state.amountMode === "volume"
      ? `<div class="field-col">
               <label class="field-label" for="tr-vol">จำนวน</label>
               <div class="field-row">
                 <input id="tr-vol" class="text-input" type="number" step="100" value="${esc(state.volume)}" placeholder="100" inputmode="numeric">
                 <span class="muted" style="white-space:nowrap">หุ้น</span>
               </div>
               <div class="chip-row">
                 ${[100, 500, 1000]
        .map((n) => `<button class="chip-btn" data-add-vol="${n}" type="button">+${fmtInt(n)}</button>`)
        .join("")}
                 <button class="chip-btn" data-amode="all" type="button">ทั้งหมด</button>
               </div>
             </div>`
      : state.amountMode === "value"
        ? (() => {
            const baseBudget = getSavedBaseBudget(state);
            const multPresets = getMultiplierPresets(baseBudget);
            return `<div class="field-col">
                 <div class="field-row" style="justify-content:space-between">
                   <label class="field-label" for="tr-budget" style="margin:0">จำนวนเงิน</label>
                   <span class="muted" style="font-size:11px">Base ฿${fmtInt(baseBudget)}</span>
                 </div>
                 <div class="field-row">
                   <input id="tr-budget" class="text-input" type="number" step="1000" value="${esc(state.targetValue)}" placeholder="${esc(String(baseBudget))}" inputmode="numeric">
                   <span class="muted" style="white-space:nowrap">บาท</span>
                 </div>
                 <div class="chip-row">
                   ${multPresets
                     .map((p) => `<button class="chip-btn ${Number(state.targetValue) === p.value ? "active" : ""}" data-set-budget="${p.value}" type="button">${esc(p.label)} (${fmtInt(p.value)} ฿)</button>`)
                     .join("")}
                 </div>
               </div>`;
          })()
        : `<div class="field-row" style="justify-content:space-between;padding:8px 10px;border-radius:10px;border:1px solid var(--border);background:var(--bg-canvas)">
                 <span style="font-size:12.5px">${esc(pickLang("ใช้จำนวนทั้งหมดในพอร์ต / SBL", "Use full held / SBL quantity"))}</span>
                 <button class="btn btn-ghost btn-xs" data-amode="volume" type="button">${esc(pickLang("ระบุจำนวน", "Set Shares"))}</button>
               </div>`
    }

      <button id="tr-preview-btn" class="btn btn-primary" type="button">
        ${esc(t("trade.submit"))} ${esc(sideLabel)}${symClean ? ` ${esc(symClean)}` : ""}
      </button>

      <button id="tr-advance-toggle" class="adv-toggle" type="button" aria-expanded="${state.orderAdvOpen ? "true" : "false"}">
        <span>${svgIcon("sliders", 13)} ${esc(pickLang("ตัวเลือกเพิ่มเติม", "Options"))} ${state.orderAdvOpen ? svgIcon("chevronDown", 13) : svgIcon("chevronRight", 13)}</span>
        <span class="muted" style="font-weight:500">${esc(advSummary)}</span>
      </button>

      ${state.orderAdvOpen
      ? `<div id="tr-advance-panel" class="adv-panel">
               <div class="field-col">
                 <span class="field-label">${esc(t("trade.lockedRouteLabel"))}</span>
                 <div id="tr-route-locked" class="route-locked-field" data-route="${esc(routeVal)}">
                   <span class="route-locked-name">${svgIcon("shield", 14)} ${esc(lockedText)}</span>
                   <span class="pill pill-sky">${esc(t("brokers.routingLockedPill"))}</span>
                 </div>
               </div>

               <div class="field-col">
                 <span class="field-label">รูปแบบจำนวน</span>
                 <div class="seg-bar">
                   <button class="seg-btn ${state.amountMode === "volume" ? "active" : ""}" data-amode="volume" type="button">หุ้น</button>
                   <button class="seg-btn ${state.amountMode === "value" ? "active" : ""}" data-amode="value" type="button">บาท</button>
                   <button class="seg-btn ${state.amountMode === "all" ? "active" : ""}" data-amode="all" type="button">ทั้งหมด</button>
                 </div>
               </div>

               <div class="field-col">
                 <label class="field-label" for="tr-price">ราคา (บาท · เว้นว่าง = ราคาตลาด)</label>
                 <div class="field-row">
                   <button id="tr-px-down" class="btn btn-ghost" type="button">- Tick</button>
                   <input id="tr-price" class="text-input" type="number" step="0.01" value="${esc(state.price)}" placeholder="Auto">
                   <button id="tr-px-up" class="btn btn-ghost" type="button">+ Tick</button>
                 </div>
               </div>
             </div>`
      : ""
    }
    </section>

    ${prev && !prev.ok
      ? `<section class="card card-danger">
             <div class="card-head">
               <div class="card-title">❌ ไม่ผ่านเกณฑ์ (${esc(prev.code || "REJECTED")})</div>
             </div>
             <div class="muted">${esc(prev.message)}</div>
             ${String(prev.code || "").includes("SBL")
        ? `<button id="tr-jump-sbl" class="btn btn-amber" type="button">🔄 ไปหน้ายืมหุ้น SBL</button>`
        : ""
      }
           </section>`
      : ""
    }
  `;
}

function renderQuickSubtab() {
  const shortR = defaultRouteForSide("short");
  const longR = defaultRouteForSide("buy");
  const baseBudget = getSavedBaseBudget(_state);
  const multPresets = getMultiplierPresets(baseBudget);
  const cleanSym = String(_state.symbol || "").trim().toUpperCase();
  const candSides = (_state.hubData && _state.hubData.suggest_entry && _state.hubData.suggest_entry.candidate_sides) || {};
  const candSide = cleanSym ? candSides[cleanSym] || null : null;
  const kssBtnCls = _state.quickAutoShort ? "btn-purple" : "btn-amber";
  const kssBtnLabel = _state.quickAutoShort
    ? `⚡ ยืม SBL + Short ทันที (${esc(shortR.broker.toUpperCase())})`
    : `📥 ยืม SBL เข้า (B) (${esc(shortR.broker.toUpperCase())})`;

  return `
    <section class="card">
      ${_state.hubData && _state.hubData.is_trading_day === false ? `<div class="sheet-status-box sheet-status-warn" style="padding:7px 10px;font-size:11.5px">${svgIcon("alert", 13)} <span>${esc(t("trade.closedManualWarn"))}</span></div>` : ""}
      <div class="card-head" style="margin-bottom:2px">
        <div class="card-title">⚡ Quick Order</div>
        <span class="muted" style="font-size:11.5px">Base ฿${fmtInt(baseBudget)} · ${esc(routeLabel(shortR.broker, shortR.account))} · ${esc(routeLabel(longR.broker, longR.account))}</span>
      </div>
      ${renderTradePowerStrip(_state, { context: "quick" })}
      <div class="field-row">
        <input id="quick-sym-input" class="text-input" value="${esc(_state.symbol)}" placeholder="PTT, ADVANC" autocapitalize="characters">
        <button id="quick-check-btn" class="btn btn-primary" type="button">เช็คคลัง &amp; ราคา</button>
      </div>
      <div id="quick-suggest-hint" class="muted" style="font-size:11.5px;${candSide ? "" : "display:none"}">
        ${candSide === "SHORT" ? `🎯 Suggest Entry วันนี้: <strong class="txt-amber">SHORT (${esc(cleanSym)} · KSS SBL)</strong>` : candSide === "LONG" ? `🎯 Suggest Entry วันนี้: <strong class="txt-green">LONG (${esc(cleanSym)} · LIB Cash)</strong>` : ""}
      </div>
      <div class="budget-pills">
        ${QUICK_BUDGET_PRESETS.map(
    (p) =>
      `<button class="chip-btn budget-pill ${Number(_state.quickBudget) === p.value ? "active" : ""}" data-qbudget="${p.value}" type="button">${esc(p.label)} (${fmtInt(p.value)} ฿)</button>`
  ).join("")}
      </div>
      <div class="field-row">
        <input id="quick-budget-input" class="text-input" type="number" min="100" step="1000" value="${esc(_state.quickBudget)}" placeholder="${esc(String(baseBudget))}" inputmode="numeric">
        <span class="muted" style="white-space:nowrap">บาท</span>
      </div>
      <label class="toggle-row" for="quick-auto-short">
        <input id="quick-auto-short" type="checkbox" ${_state.quickAutoShort ? "checked" : ""}>
        <span>⚡ ยืม SBL สำเร็จแล้ว Short ทันที (KSS)</span>
      </label>
      ${renderQuickQuoteBox(_state.quickPool, _state.quickKssQuote, _state.quickLibQuote, _state.quickBudget, _state.quickAutoShort)}
      <div class="btn-row">
        <button id="quick-borrow-btn" class="btn ${kssBtnCls}" type="button">${kssBtnLabel}${candSide === "SHORT" ? " ★" : ""}</button>
        <button id="quick-buy-lib-btn" class="btn btn-success" type="button">🟢 ซื้อ (${esc(routeLabel(longR.broker, longR.account))})${candSide === "LONG" ? " ★" : ""}</button>
      </div>
    </section>
  `;
}

function renderSblSubtab(state) {
  const isReturn = state.sblAction === "return";
  const cleanSym = String(state.symbol || "").trim().toUpperCase();
  const bySymbol = new Map();
  for (const lot of state.sblLots || []) {
    const sym = String(lot.symbol || "").trim().toUpperCase();
    const rem = Number(lot.remaining_qty ?? lot.borrow_qty ?? 0);
    if (!sym || rem <= 0) continue;
    if (!bySymbol.has(sym)) bySymbol.set(sym, { symbol: sym, totalQty: 0, lots: [] });
    const entry = bySymbol.get(sym);
    entry.totalQty += rem;
    entry.lots.push(lot);
  }
  const symEntries = Array.from(bySymbol.values()).sort((a, b) => a.symbol.localeCompare(b.symbol));
  const selectedEntry = cleanSym ? bySymbol.get(cleanSym) : null;
  const matchingLots = selectedEntry ? selectedEntry.lots : [];
  const totalMatchQty = selectedEntry ? selectedEntry.totalQty : 0;

  return `
    <section class="card">
      ${state.hubData && state.hubData.is_trading_day === false ? `<div class="sheet-status-box sheet-status-warn" style="padding:7px 10px;font-size:11.5px">${svgIcon("alert", 13)} <span>${esc(t("trade.closedManualWarn"))}</span></div>` : ""}
      <div class="seg-bar">
        <button class="seg-btn ${!isReturn ? "active" : ""}" data-sblact="borrow" type="button">📥 ยืมหุ้น</button>
        <button class="seg-btn ${isReturn ? "active" : ""}" data-sblact="return" type="button">📤 คืนหุ้น</button>
      </div>
      ${isReturn
      ? `
        <div class="field-col" style="margin-bottom:4px">
          <div class="card-head" style="margin-bottom:4px">
            <span class="field-label" style="margin:0">หุ้นที่ยืมอยู่ (แตะเพื่อคืน)</span>
            <button id="sbl-refresh-lots-btn" class="pill-btn pill-sky" type="button" ${state.sblLotsLoading ? "disabled" : ""}>${state.sblLotsLoading ? "⏳..." : "🔄 โหลด"}</button>
          </div>
          ${state.sblLotsError
        ? `<div class="muted txt-amber" style="font-size:11.5px">⚠️ ${esc(state.sblLotsError)}</div>`
        : symEntries.length
          ? `<div class="chip-row">${symEntries
            .map((e) => {
              const activeCls = cleanSym === e.symbol ? "active" : "";
              const cntNote = e.lots.length > 1 ? ` · ${e.lots.length} ใบ` : "";
              return `<button class="chip-btn ${activeCls}" data-sbl-symchip="${esc(e.symbol)}" data-sbl-qty="${e.totalQty}" type="button">${esc(e.symbol)} (${fmtInt(e.totalQty)}${cntNote})</button>`;
            })
            .join("")}</div>`
          : `<div class="muted" style="font-size:11.5px">${state.sblLotsLoading ? "กำลังดึงรายการ SBL..." : state.sblLotsLoaded ? "ไม่พบรายการที่เปิดอยู่" : "แตะ 🔄 โหลด เพื่อดึงรายการ"}</div>`
      }
        </div>
      `
      : ""
    }
      <div class="field-col">
        <label class="field-label" for="sbl-sym">ชื่อหุ้น · KSS Margin</label>
        <div class="field-row">
          <input id="sbl-sym" class="text-input" value="${esc(state.symbol)}" placeholder="AAV, PTT" autocapitalize="characters">
          <button id="sbl-check-btn" class="btn btn-ghost" type="button">${isReturn ? "เช็ค" : "เช็ค Pool/XD"}</button>
        </div>
      </div>
      ${state.sblPool
      ? `<div class="code-block ${state.sblPool.xd_risk?.xd_risk ? "txt-red" : ""}">คลัง SBL ${esc(state.sblPool.symbol)}: ${fmtInt(state.sblPool.available_qty)} หุ้น · 3.50%/ปี
XD Risk: ${state.sblPool.xd_risk?.xd_risk ? esc(state.sblPool.xd_risk.reason) : "🟢 ปลอดภัย"}</div>`
      : ""
    }
      <div class="field-col">
        <label class="field-label" for="sbl-vol">จำนวน</label>
        <div class="field-row">
          <input id="sbl-vol" class="text-input" type="number" step="100" value="${esc(state.sblVolume)}" placeholder="${isReturn ? "เลือกหุ้นด้านบน หรือระบุจำนวน" : "1000"}" inputmode="numeric">
          <span class="muted" style="white-space:nowrap">หุ้น</span>
        </div>
      </div>

      <div class="btn-row">
        <button id="sbl-exec-btn" class="btn btn-amber" type="button">${!isReturn ? "📥 ยืนยันขอยืมหุ้น" : "📤 ยืนยันคืนหุ้น"}</button>
        ${isReturn ? `<button id="sbl-ret-all-btn" class="btn btn-success" type="button">คืนทั้งหมด</button>` : ""}
      </div>

      ${isReturn
      ? `
        <button id="sbl-advance-toggle" class="adv-toggle" type="button" aria-expanded="${state.sblAdvOpen ? "true" : "false"}">
          <span>⚙️ Advance ${state.sblAdvOpen ? "▾" : "▸"}</span>
          <span class="muted" style="font-weight:500">${state.sblSelectedLotId ? `Ref: ${esc(state.sblSelectedLotId)}` : "FIFO อัตโนมัติ"}</span>
        </button>
        ${state.sblAdvOpen
        ? `<div id="sbl-advance-panel" class="adv-panel">
                 ${matchingLots.length > 0
          ? `<div class="field-col">
                          <label class="field-label" for="sbl-lot-id">สัญญาที่คืน (Ref.no)</label>
                          <select id="sbl-lot-id" class="select-input">
                            <option value="" ${!state.sblSelectedLotId ? "selected" : ""}>🔄 FIFO อัตโนมัติ (${matchingLots.length} สัญญา · ${fmtInt(totalMatchQty)} หุ้น)</option>
                            ${matchingLots
            .map((lot) => {
              const refNo = String(lot.broker_tx_id || lot.lot_id || "").trim();
              const rem = Number(lot.remaining_qty ?? lot.borrow_qty ?? 0);
              const sel = state.sblSelectedLotId === refNo ? "selected" : "";
              const dt = [lot.borrow_date, lot.time].filter(Boolean).join(" ");
              return `<option value="${esc(refNo)}" ${sel}>${esc(refNo)}${dt ? ` · ${esc(dt)}` : ""} · ${fmtInt(rem)} หุ้น</option>`;
            })
            .join("")}
                          </select>
                        </div>`
          : `<div class="muted" style="font-size:11.5px">ระบบเลือกสัญญาแบบ FIFO ให้อัตโนมัติ (หรือกดเช็คเพื่อโหลด Ref.no)</div>`
        }
                 <div class="field-col">
                   <label class="field-label" for="sbl-remark">หมายเหตุ</label>
                   <input id="sbl-remark" class="text-input" value="${esc(state.sblRemark)}" placeholder="เว้นว่างได้">
                 </div>
               </div>`
        : ""
      }
      `
      : ""
    }
    </section>
  `;
}

function _stripAccountSuffix(raw) {
  const txt = String(raw || "").trim();
  if (!txt || txt === "—" || txt === "-") return "";
  return txt.replace(/\s*\((?:margin|cash|credit[^)]*)\)\s*$/i, "").trim();
}

function _parseFundsAmount(raw) {
  const cleaned = String(raw ?? "").replace(/,/g, "").trim();
  if (!cleaned) return NaN;
  const n = Number(cleaned);
  return Number.isFinite(n) ? n : NaN;
}

function _normalizeFundsBanks(raw) {
  if (!Array.isArray(raw)) return [];
  return raw
    .map((item, idx) => {
      if (typeof item === "string") {
        const s = item.trim();
        return s ? { id: s, label: s } : null;
      }
      if (!item || typeof item !== "object") return null;
      const id = String(item.id ?? item.value ?? item.bank_account_id ?? item.account_no ?? idx).trim();
      const label = String(
        item.label ||
          item.display ||
          [item.bank_name, item.account_no_masked || item.account_no].filter(Boolean).join(" · ") ||
          id
      ).trim();
      return id && label ? { id, label } : null;
    })
    .filter(Boolean);
}

function _normalizeFundsDates(raw) {
  if (!Array.isArray(raw)) return [];
  return raw
    .map((item) => {
      if (typeof item === "string") {
        const s = item.trim();
        return s ? { value: s, label: s } : null;
      }
      if (!item || typeof item !== "object") return null;
      const value = String(item.value ?? item.date ?? item.id ?? "").trim();
      const label = String(item.label ?? item.text ?? value).trim();
      return value ? { value, label } : null;
    })
    .filter(Boolean);
}

function _saveQrDataUri(dataUri, filename, toast) {
  if (!dataUri || !String(dataUri).startsWith("data:image/")) {
    toast(t("funds.qrSaveFail"), "err");
    return;
  }
  try {
    const parts = String(dataUri).split(",");
    const mimeMatch = parts[0].match(/data:([^;]+);base64/i);
    const mime = mimeMatch ? mimeMatch[1] : "image/png";
    const binStr = atob(parts[1] || "");
    const bytes = new Uint8Array(binStr.length);
    for (let i = 0; i < binStr.length; i += 1) {
      bytes[i] = binStr.charCodeAt(i);
    }
    const blob = new Blob([bytes], { type: mime });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename || "deposit-qr.png";
    a.rel = "noopener";
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(() => URL.revokeObjectURL(url), 4000);
    toast(t("funds.qrSavedToast"), "ok");
  } catch (_err) {
    try {
      const a = document.createElement("a");
      a.href = dataUri;
      a.download = filename || "deposit-qr.png";
      a.target = "_blank";
      a.rel = "noopener";
      a.click();
      toast(t("funds.qrSaveLongPressHint"), "ok");
    } catch (_err2) {
      toast(t("funds.qrSaveLongPressHint"), "ok");
    }
  }
}

async function _copyTextWithFallback(text, label, toast) {
  const val = String(text || "").trim();
  if (!val) return;
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(val);
    } else {
      const ta = document.createElement("textarea");
      ta.value = val;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      document.body.removeChild(ta);
    }
    toast(t("funds.copiedToast", { label }), "ok");
  } catch (_err) {
    toast(t("funds.copyFailToast"), "err");
  }
}

function _localizedNote(serverText, fallbackKey) {
  const txt = String(serverText || "").trim();
  if (!txt) return t(fallbackKey);
  if (isEn() && /[\u0E00-\u0E7F]/.test(txt)) return t(fallbackKey);
  return txt;
}

function renderFundsStatusBanner(acct) {
  if (!acct) return "";
  const st = String(acct.session_status || "").toUpperCase();
  if (st === "OUT_OF_HOURS") {
    const hoursTxt = _localizedNote(acct.business_hours_note, "funds.outOfHoursDesc");
    return `
      <div class="funds-banner funds-banner-warn" role="status">
        <div class="funds-banner-head">${svgIcon("schedule", 15)} <span>${esc(t("funds.outOfHoursTitle"))}</span></div>
        <div class="funds-banner-body">${esc(hoursTxt)}</div>
      </div>
    `;
  }
  if (st === "SESSION_EXPIRED" || st === "CDP_OFFLINE") {
    const isOffline = st === "CDP_OFFLINE";
    const title = isOffline ? t("funds.cdpOfflineTitle") : t("funds.sessionExpiredTitle");
    const desc = acct.error || (isOffline ? t("funds.cdpOfflineDesc") : t("funds.sessionExpiredDesc"));
    return `
      <div class="funds-banner funds-banner-danger" role="alert">
        <div class="funds-banner-head">${svgIcon("alert", 15)} <span>${esc(title)}</span></div>
        <div class="funds-banner-body">${esc(desc)}</div>
        <button type="button" class="btn btn-ghost funds-jump-brokers-btn" data-jump-tab="brokers">
          ${svgIcon("brokers", 14)} ${esc(t("funds.goBrokers"))}
        </button>
      </div>
    `;
  }
  return "";
}

function renderFundsSubtab(state, { dryRun = true } = {}) {
  const fd = state.fundsData || null;
  const accounts = (fd && fd.accounts) || {};
  const libAcct = accounts.lib || {};
  const kssAcct = accounts.kss || {};
  const isLib = state.fundsBroker !== "kss";
  const isDep = state.fundsOp !== "withdraw";
  const selectedAcct = isLib ? libAcct : kssAcct;
  const dryRunMode = fd && fd.dry_run_mode !== undefined ? Boolean(fd.dry_run_mode) : Boolean(dryRun);

  const libMask =
    libAcct.account_no_masked ||
    _stripAccountSuffix(state.statusData?.brokers?.lib?.account) ||
    "";
  const kssMask =
    kssAcct.account_no_masked ||
    _stripAccountSuffix(state.statusData?.brokers?.kss?.account) ||
    "";

  const statusBannerHtml = renderFundsStatusBanner(selectedAcct);
  const topErrHtml = state.fundsError
    ? `<div class="funds-banner funds-banner-danger" role="alert">
         <div class="funds-banner-head">${svgIcon("alert", 15)} <span>${esc(t("common.errorTitle"))}</span></div>
         <div class="funds-banner-body">${esc(state.fundsError)}</div>
       </div>`
    : "";
  const loadingHintHtml =
    state.fundsLoading && !fd
      ? `<div class="funds-loading-box"><span class="spinner-inline" aria-hidden="true"></span><span>${esc(t("funds.loadingStatus"))}</span></div>`
      : "";

  let bodyHtml = "";

  if (isLib && isDep) {
    const qr = state.fundsLibQr;
    const hasQr = Boolean(qr && qr.ok !== false && qr.qr_image_data_uri);
    const hasQrErr = Boolean(qr && qr.ok === false);
    const qrAmt = _toFiniteOrNull(qr?.amount_thb ?? qr?.amount ?? _parseFundsAmount(state.fundsLibAmount));
    const enteredAmt = _parseFundsAmount(state.fundsLibAmount);
    const isQrForCurrentAmt = Boolean(
      hasQr &&
      qrAmt !== null &&
      Number.isFinite(enteredAmt) &&
      Math.abs(qrAmt - enteredAmt) < 0.01
    );
    const cutoffTxt = _localizedNote(libAcct.deposit?.cutoff_note, "funds.libDepositCutoff");

    bodyHtml = `
      <div class="funds-body">
        <div class="field-col">
          <label class="field-label" for="funds-lib-amount">${esc(t("funds.libAmountLabel"))}</label>
          <input id="funds-lib-amount" class="text-input tabular-nums" type="text" inputmode="decimal" value="${esc(state.fundsLibAmount)}" placeholder="${esc(t("funds.libAmountPlaceholder"))}">
          <div class="chip-row funds-preset-row">
            ${[10000, 50000, 100000]
              .map(
                (v) =>
                  `<button type="button" class="chip-btn tabular-nums" data-funds-preset="${v}">+${fmtInt(v)}</button>`
              )
              .join("")}
          </div>
        </div>

        <button id="funds-lib-qr-btn" class="btn ${isQrForCurrentAmt ? "btn-ghost funds-secondary-cta" : "btn-primary"}" type="button" ${state.fundsLibQrLoading ? "disabled" : ""}>
          ${esc(state.fundsLibQrLoading ? t("funds.libGeneratingQr") : t("funds.libGenerateQr"))}
        </button>

        ${
          hasQr
            ? `<div class="funds-qr-box">
                 <div class="funds-qr-meta">
                   <span class="pill pill-green tabular-nums">${esc(t("funds.libQrBadge", { amount: qrAmt !== null ? fmtMoney(qrAmt) : "—" }))}</span>
                   ${libMask ? `<span class="muted tabular-nums" style="font-size:11.5px">${esc(libMask)}</span>` : ""}
                 </div>
                 <div class="funds-qr-frame">
                   <img id="funds-lib-qr-img" class="funds-qr-img" src="${esc(qr.qr_image_data_uri)}" alt="${esc(t("funds.libQrAlt"))}">
                 </div>
                 <div class="funds-qr-hint">${esc(t("funds.libQrScanHint"))}</div>
                 <div class="funds-qr-actions">
                   <button id="funds-save-qr-btn" class="btn btn-primary" type="button">${esc(t("funds.saveQr"))}</button>
                   <button id="funds-lib-qr-regen-btn" class="btn btn-ghost" type="button">${svgIcon("refresh", 14)} ${esc(t("funds.regenerateQr"))}</button>
                 </div>
               </div>`
            : hasQrErr
              ? `<div class="funds-status-card" role="status">
                   <div class="funds-status-card-head">
                     <span class="pill pill-amber">${esc(qr.code || qr.error_code || "UNAVAILABLE")}</span>
                   </div>
                   <div class="funds-status-card-msg">${esc(qr.message || qr.error || t("common.actionFailed"))}</div>
                 </div>`
              : ""
        }

        <div class="funds-note funds-note-warn">${esc(cutoffTxt)}</div>
      </div>
    `;
  } else if (isLib && !isDep) {
    const wd = libAcct.withdraw || {};
    const wdVal = _toFiniteOrNull(wd.withdrawable_thb);
    const banks = _normalizeFundsBanks(wd.bank_accounts);
    const activeBankId = state.fundsLibBankId || (banks[0] ? banks[0].id : "");
    const effDate = wd.effective_date || "";
    const effectiveNote = effDate
      ? t("funds.libWdNote", { date: effDate })
      : t("funds.libWdNoteNoDate");
    const displayAmt = state.fundsLibWdAll && wdVal !== null ? String(wdVal) : state.fundsLibWdAmount;

    bodyHtml = `
      <div class="funds-body">
        <div class="funds-kpi-single">
          <span class="funds-kpi-label">${esc(t("funds.withdrawable"))}</span>
          <strong class="funds-kpi-value tabular-nums">${wdVal !== null ? `฿${fmtMoney(wdVal)}` : "—"}</strong>
        </div>

        <div class="field-col">
          <label class="field-label" for="funds-lib-bank">${esc(t("funds.libBankLabel"))}</label>
          <select id="funds-lib-bank" class="select-input">
            ${
              banks.length
                ? banks
                    .map(
                      (bk) =>
                        `<option value="${esc(bk.id)}" ${bk.id === activeBankId ? "selected" : ""}>${esc(bk.label)}</option>`
                    )
                    .join("")
                : `<option value="">${esc(t("funds.noBankLoaded"))}</option>`
            }
          </select>
        </div>

        <div class="field-col">
          <div class="funds-field-head">
            <label class="field-label" for="funds-lib-wd-amount" style="margin:0">${esc(t("funds.libWdAmountLabel"))}</label>
            <label class="funds-check-label" for="funds-lib-wd-all">
              <input id="funds-lib-wd-all" type="checkbox" ${state.fundsLibWdAll ? "checked" : ""}>
              <span>${esc(t("funds.withdrawAll"))}</span>
            </label>
          </div>
          <input id="funds-lib-wd-amount" class="text-input tabular-nums" type="text" inputmode="decimal" value="${esc(displayAmt)}" placeholder="3000" ${state.fundsLibWdAll ? "disabled" : ""}>
        </div>

        <div class="funds-note funds-note-muted">${esc(effectiveNote)}</div>

        ${
          state.fundsWdError
            ? `<div class="funds-banner funds-banner-danger" role="alert"><div class="funds-banner-body">${esc(state.fundsWdError)}</div></div>`
            : ""
        }

        <button id="funds-wd-preview-btn" class="btn btn-primary" type="button">
          ${esc(t("funds.reviewWithdraw"))}
        </button>
      </div>
    `;
  } else if (!isLib && isDep) {
    const qr = state.fundsKssQr;
    const hasQr = Boolean(qr && qr.ok !== false && qr.qr_image_data_uri);
    const hasQrErr = Boolean(qr && qr.ok === false);
    const acctBadgeMask = qr?.account_no_masked || kssMask;
    const ref1 = String(qr?.ref1 || "").trim();
    const ref2 = String(qr?.ref2 || "").trim();
    const cutoffTxt = _localizedNote(kssAcct.deposit?.cutoff_note || qr?.cutoff_note, "funds.kssDepositCutoff");

    bodyHtml = `
      <div class="funds-body">
        ${
          state.fundsKssQrLoading
            ? `<div class="funds-loading-box"><span class="spinner-inline" aria-hidden="true"></span><span>${esc(t("funds.kssQrLoading"))}</span></div>`
            : hasQr
              ? `<div class="funds-qr-box">
                   <div class="funds-qr-meta">
                     <span class="pill pill-amber">${esc(t("funds.kssQrBadge"))}</span>
                     ${acctBadgeMask ? `<span class="funds-qr-acct tabular-nums">${esc(acctBadgeMask)}</span>` : ""}
                   </div>
                   <div class="funds-qr-frame">
                     <img id="funds-kss-qr-img" class="funds-qr-img" src="${esc(qr.qr_image_data_uri)}" alt="${esc(t("funds.kssQrAlt"))}">
                   </div>
                   <div class="funds-qr-instruction">${esc(t("funds.kssQrInstruction"))}</div>
                   ${
                     ref1 || ref2
                       ? `<div class="funds-ref-list">
                            ${
                              ref1
                                ? `<div class="funds-ref-row">
                                     <span class="funds-ref-label">REF 1</span>
                                     <span class="funds-ref-val tabular-nums">${esc(ref1)}</span>
                                     <button type="button" class="funds-copy-btn" data-copy-ref="ref1">${esc(t("funds.copy"))}</button>
                                   </div>`
                                : ""
                            }
                            ${
                              ref2
                                ? `<div class="funds-ref-row">
                                     <span class="funds-ref-label">REF 2</span>
                                     <span class="funds-ref-val tabular-nums">${esc(ref2)}</span>
                                     <button type="button" class="funds-copy-btn" data-copy-ref="ref2">${esc(t("funds.copy"))}</button>
                                   </div>`
                                : ""
                            }
                          </div>`
                       : ""
                   }
                   <div class="funds-qr-actions">
                     <button id="funds-save-qr-btn" class="btn btn-primary" type="button">${esc(t("funds.saveQr"))}</button>
                     <button id="funds-kss-qr-refresh-btn" class="btn btn-ghost" type="button">${svgIcon("refresh", 14)} ${esc(t("funds.reloadQr"))}</button>
                   </div>
                 </div>`
              : hasQrErr
                ? `<div class="funds-status-card" role="status">
                     <div class="funds-status-card-head">
                       <span class="pill pill-amber">${esc(qr.code || qr.error_code || "UNAVAILABLE")}</span>
                     </div>
                     <div class="funds-status-card-msg">${esc(qr.message || qr.error || t("common.actionFailed"))}</div>
                     <button id="funds-kss-qr-refresh-btn" class="btn btn-ghost" type="button">${svgIcon("refresh", 14)} ${esc(t("funds.retry"))}</button>
                   </div>`
                : `<button id="funds-kss-qr-refresh-btn" class="btn btn-primary" type="button">
                     ${esc(t("funds.kssQrLoadBtn"))}
                   </button>`
        }
        <div class="funds-note funds-note-warn">${esc(cutoffTxt)}</div>
      </div>
    `;
  } else {
    // KSS Credit Balance — Withdraw ATS
    const wd = kssAcct.withdraw || {};
    const eeVal = _toFiniteOrNull(wd.withdrawable_ee_thb);
    const cashVal = _toFiniteOrNull(wd.cash_balance_thb);
    const dates = _normalizeFundsDates(wd.tran_dates);
    const activeDate = state.fundsKssDate || (dates[0] ? dates[0].value : "");
    const amtMode = state.fundsKssAmtMode || "AMT";
    const parsedAmt = _parseFundsAmount(state.fundsKssWdAmount);
    const aboveCash =
      (amtMode === "EE" && (eeVal === null || cashVal === null || eeVal > cashVal)) ||
      (amtMode === "AMT" && Number.isFinite(parsedAmt) && cashVal !== null && parsedAmt > cashVal);

    bodyHtml = `
      <div class="funds-body">
        <div class="funds-locked-acct">
          <div>
            <div class="funds-locked-acct-sub">${esc(t("funds.sourceAccountLocked"))}</div>
            <div class="funds-locked-acct-name">
              ${svgIcon("shield", 14)}
              <span>Krungsri · Credit Balance${kssMask ? ` · <span class="tabular-nums">${esc(kssMask)}</span>` : ""}</span>
            </div>
          </div>
          <span class="pill pill-amber">SHORT</span>
        </div>

        <div class="funds-kpi-grid">
          <div class="funds-kpi-card">
            <span class="funds-kpi-label">${esc(t("funds.eeWithdrawable"))}</span>
            <strong class="funds-kpi-value tabular-nums">${eeVal !== null ? `฿${fmtMoney(eeVal)}` : "—"}</strong>
          </div>
          <div class="funds-kpi-card">
            <span class="funds-kpi-label">${esc(t("funds.cashBalance"))}</span>
            <strong class="funds-kpi-value tabular-nums">${cashVal !== null ? `฿${fmtMoney(cashVal)}` : "—"}</strong>
          </div>
        </div>

        <div class="funds-bank-box">
          <span class="funds-kpi-label">${esc(t("funds.atsBankLabel"))}</span>
          <div class="funds-bank-val tabular-nums">${esc(wd.bank_display || "—")}</div>
        </div>

        <div class="field-col">
          <label class="field-label" for="funds-kss-date">${esc(t("funds.kssDateLabel"))}</label>
          <select id="funds-kss-date" class="select-input tabular-nums">
            ${
              dates.length
                ? dates
                    .map(
                      (dt) =>
                        `<option value="${esc(dt.value)}" ${dt.value === activeDate ? "selected" : ""}>${esc(dt.label)}</option>`
                    )
                    .join("")
                : `<option value="">${esc(t("funds.noDateLoaded"))}</option>`
            }
          </select>
        </div>

        <div class="field-col">
          <span class="field-label">${esc(t("funds.kssModeLabel"))}</span>
          <div class="seg-bar seg-bar-3" style="margin:0">
            <button type="button" class="seg-btn ${amtMode === "AMT" ? "active" : ""}" data-kss-amt-mode="AMT">${esc(t("funds.modeAmt"))}</button>
            <button type="button" class="seg-btn ${amtMode === "ALL" ? "active" : ""}" data-kss-amt-mode="ALL">${esc(t("funds.modeAll"))}</button>
            <button type="button" class="seg-btn ${amtMode === "EE" ? "active" : ""}" data-kss-amt-mode="EE">${esc(t("funds.modeEe"))}</button>
          </div>
        </div>

        ${
          amtMode === "AMT"
            ? `<div class="field-col">
                 <label class="field-label" for="funds-kss-wd-amount">${esc(t("funds.kssWdAmountLabel"))}</label>
                 <input id="funds-kss-wd-amount" class="text-input tabular-nums" type="text" inputmode="decimal" value="${esc(state.fundsKssWdAmount)}" placeholder="${esc(t("funds.kssWdPlaceholder"))}">
               </div>`
            : ""
        }

        <div class="funds-banner funds-banner-warn" role="status">
          <div class="funds-banner-head">${svgIcon("alert", 15)} <span>${esc(aboveCash ? t("funds.marginInterestWarn") : t("funds.marginInterestHint"))}</span></div>
        </div>

        ${
          state.fundsWdError
            ? `<div class="funds-banner funds-banner-danger" role="alert"><div class="funds-banner-body">${esc(state.fundsWdError)}</div></div>`
            : ""
        }

        <button id="funds-wd-preview-btn" class="btn btn-primary" type="button">
          ${esc(t("funds.reviewWithdraw"))}
        </button>
      </div>
    `;
  }

  return `
    <section class="card funds-panel" id="tr-funds-panel">
      <div class="card-head" style="margin-bottom:0">
        <div class="card-title" style="font-size:14px">${svgIcon("brokers", 15)} ${esc(t("funds.title"))}</div>
        <div class="funds-head-actions">
          <span class="pill ${dryRunMode ? "pill-amber" : "pill-green"}">${esc(dryRunMode ? t("funds.modeDry") : t("funds.modeLive"))}</span>
          <button id="funds-refresh-btn" class="pill-btn pill-sky funds-refresh-btn" type="button" aria-label="${esc(t("common.refresh"))}" title="${esc(t("common.refresh"))}" ${state.fundsLoading ? "disabled" : ""}>
            ${state.fundsLoading ? "..." : `${svgIcon("refresh", 13)} ${esc(t("common.refresh"))}`}
          </button>
        </div>
      </div>

      <div class="funds-acct-grid">
        <button type="button" class="funds-acct-card funds-acct-kss ${!isLib ? "active" : ""}" data-funds-broker="kss">
          <span class="funds-acct-role funds-role-short">${esc(t("funds.acctShortRole"))}</span>
          <span class="funds-acct-name">${esc(t("funds.acctShortSub"))}</span>
          ${kssMask ? `<span class="funds-acct-mask tabular-nums">${esc(kssMask)}</span>` : ""}
        </button>
        <button type="button" class="funds-acct-card funds-acct-lib ${isLib ? "active" : ""}" data-funds-broker="lib">
          <span class="funds-acct-role funds-role-long">${esc(t("funds.acctLongRole"))}</span>
          <span class="funds-acct-name">${esc(t("funds.acctLongSub"))}</span>
          ${libMask ? `<span class="funds-acct-mask tabular-nums">${esc(libMask)}</span>` : ""}
        </button>
      </div>

      <div class="seg-bar funds-op-bar" style="margin:0">
        <button type="button" class="seg-btn ${isDep ? "active" : ""}" data-funds-op="deposit">${esc(t("funds.opDeposit"))}</button>
        <button type="button" class="seg-btn ${!isDep ? "active" : ""}" data-funds-op="withdraw">${esc(t("funds.opWithdraw"))}</button>
      </div>

      ${loadingHintHtml}
      ${topErrHtml}
      ${statusBannerHtml}
      ${bodyHtml}
    </section>
  `;
}

export async function renderTradeView(container, ctx) {
  const { params = {}, dryRun = true, toast, confirmSheet, navigate, statusData = null, isCurrent = () => true, syncNav = null, initialFetch = true } = ctx;
  if (initialFetch !== false || !_state.activeQuote) {
    _state.activeQuote = pickRandomQuote(_state.activeQuote ? _state.activeQuote.id : null);
  }
  if (statusData) {
    _state.statusData = statusData;
  }
  const nextSig = routingSignature();
  const routingChanged = nextSig !== _state.routingKey;
  if (routingChanged) {
    _state.routingKey = nextSig;
    if (!params._consumePrefill) {
      const def = defaultRouteForSide(_state.side);
      _state.broker = def.broker;
      _state.account = def.account;
      _state.preview = null;
    }
  }

  if (params._consumePrefill) {
    delete params._consumePrefill;
    if (params.subtab === "sbl" || params.subtab === "quick" || params.subtab === "order" || params.subtab === "funds") {
      _state.subtab = params.subtab;
      _state.manualAdvOpen = true;
    } else if (params.side) {
      _state.subtab = "order";
      _state.manualAdvOpen = true;
    }
    if (params.funds_broker === "lib" || params.funds_broker === "kss") {
      _state.fundsBroker = params.funds_broker;
    }
    if (params.funds_op === "deposit" || params.funds_op === "withdraw") {
      _state.fundsOp = params.funds_op;
    }

    if (params.side && ["buy", "sell", "short", "cover"].includes(String(params.side).toLowerCase())) {
      _state.side = String(params.side).toLowerCase();
    }
    const lockedDef = defaultRouteForSide(_state.side);
    _state.broker = lockedDef.broker;
    _state.account = lockedDef.account;
    if (params.symbol) _state.symbol = String(params.symbol).toUpperCase();
    if (params.volume) {
      _state.volume = String(params.volume);
      _state.sblVolume = String(params.volume);
      _state.sblVolumeFromPrefill = true;
      _state.amountMode = "volume";
    } else {
      _state.sblVolumeFromPrefill = false;
    }
    if (params.sbl_action) _state.sblAction = params.sbl_action;
    _state.preview = null;
    _state.idemKey = newIdempotencyKey();
  } else {
    const lockedDef = defaultRouteForSide(_state.side);
    _state.broker = lockedDef.broker;
    _state.account = lockedDef.account;
  }

  const syncBudgetFromBase = (baseVal, { syncQuick = false } = {}) => {
    const cleanBase = Math.round(Number(baseVal || 0));
    if (!Number.isFinite(cleanBase) || cleanBase < 1000) return;
    if (!_state.seBudgetDirty) {
      _state.seBudgetInput = String(cleanBase);
    }
    if (syncQuick && !_state.quickBudgetDirty) {
      _state.quickBudget = cleanBase;
    }
    if (!_state.targetValueDirty) {
      _state.targetValue = String(cleanBase);
    }
  };

  const resetPreview = () => {
    _state.preview = null;
    _state.idemKey = newIdempotencyKey();
  };

  const loadHubSummary = async () => {
    _state.hubLoading = true;
    _state.hubError = "";
    try {
      const res = await miniappApi.getTradeHubSummary();
      _state.hubData = res;
      const se = res && res.suggest_entry;
      const rec = getRecommendedSlotInfo(_state);
      const effectiveBase =
        se && se.budget_mode !== "manual" && rec
          ? rec.recommendedBudget
          : se && se.budget_per_slot_thb != null
            ? se.budget_per_slot_thb
            : null;
      if (effectiveBase != null) {
        syncBudgetFromBase(effectiveBase);
      }
    } catch (err) {
      _state.hubError = (err && err.message) || "โหลดสรุป Trade ไม่สำเร็จ";
    } finally {
      _state.hubLoading = false;
      paint();
    }
  };

  const stopSuggestStream = () => {
    if (_state.seStreamAbort) {
      try {
        _state.seStreamAbort.abort();
      } catch { }
      _state.seStreamAbort = null;
    }
    if (_state.sePollFallbackTimer) {
      clearTimeout(_state.sePollFallbackTimer);
      _state.sePollFallbackTimer = null;
    }
  };

  const applyLiveQuotesSnapshot = (d) => {
    if (!d || !_state.seModalOpen || _state.seSubmitResult || !container.isConnected) {
      stopSuggestStream();
      return;
    }
    _state.sePollData = d;
    _state.seLastTickAt = d.now_bkk || _state.seLastTickAt;

    const clockEl = container.querySelector("#se-live-clock");
    if (clockEl) {
      clockEl.textContent = `${d.dry_run ? "DRY-RUN" : "LIVE"} · อัปเดต ${_state.seLastTickAt || "—"}`;
    }

    const qs = getQuotaUiState(d, _state);
    const { overrideQuota, remTotal, remLong, remShort, buf, maxSelTotal, maxSelLong, maxSelShort } = qs;

    const quotaWrap = container.querySelector("#se-quota-summary");
    if (quotaWrap && quotaWrap.firstElementChild) {
      quotaWrap.firstElementChild.innerHTML = overrideQuota
        ? `โควตาแนะนำ: <strong>${remTotal} เทรด</strong> (${remLong}L/${remShort}S · ปลดล็อก Override)`
        : `โควตาหลัก: <strong>${remTotal} เทรด</strong> (${remLong}L/${remShort}S)${maxSelTotal > 0 ? ` · เลือกได้ <strong>${maxSelTotal}</strong> (+${buf} สำรอง)` : ""}`;
    }
    const powerBarEl = container.querySelector("#se-modal-power-bar");
    if (powerBarEl) {
      powerBarEl.outerHTML = renderTradePowerStrip(_state, {
        context: "modal",
        budgetOverride: d.budget_per_slot_thb,
      });
    }
    const brokersEl = container.querySelector("#se-brokers-line");
    if (brokersEl) {
      const brokersTxt = d.brokers
        ? Object.entries(d.brokers)
          .map(([b, info]) => {
            const lineTxt = info && info.line_available != null ? `฿${fmtInt(info.line_available)}` : (info?.error || "N/A");
            return `${b.toUpperCase()} ${lineTxt}`;
          })
          .join(" · ")
        : "—";
      const hmTxt = Number(d.sizing_reference?.house_money_multiplier || 1) > 1
        ? ` · HM ${Number(d.sizing_reference.house_money_multiplier).toFixed(2)}x`
        : "";
      brokersEl.textContent = `งบฐาน ฿${fmtInt(d.budget_per_slot_thb)}${hmTxt} · ${brokersTxt}`;
    }

    const candsAll = Array.isArray(d.candidates) ? d.candidates : [];
    const candByKey = new Map(candsAll.map((c) => [`${c.side}:${c.ticker}`, c]));

    const eligibleCount = candsAll.filter((c) => c.selectable).length;
    const shortCount = candsAll.filter((c) => c.side === "SHORT").length;
    const longCount = candsAll.filter((c) => c.side === "LONG").length;
    const fLabels = {
      all: `ทั้งหมด (${candsAll.length})`,
      eligible: `✅ เข้าเกณฑ์ (${eligibleCount})`,
      short: `SHORT (${shortCount})`,
      long: `LONG (${longCount})`,
    };
    container.querySelectorAll("[data-se-filter]").forEach((btn) => {
      const fk = btn.dataset.seFilter;
      if (fLabels[fk]) btn.textContent = fLabels[fk];
    });

    const selectedEntries = Object.entries(_state.seSelected).filter(([, v]) => v && v.checked);
    const selCounts = {
      total: selectedEntries.length,
      long: selectedEntries.filter(([k]) => k.startsWith("LONG:")).length,
      short: selectedEntries.filter(([k]) => k.startsWith("SHORT:")).length,
      remTotal,
      remLong,
      remShort,
      maxTotal: maxSelTotal,
      maxLong: maxSelLong,
      maxShort: maxSelShort,
      overrideQuota,
    };
    const warnEl = container.querySelector("#se-quota-warning");
    if (warnEl) {
      warnEl.outerHTML = buildQuotaWarningBanner(qs, selectedEntries.length);
    }
    const totalSelectedThb = selectedEntries.reduce((sum, [k]) => {
      const c = candByKey.get(k);
      return sum + Number((c && c.planned_value) || 0);
    }, 0);
    const totalSelectedEeThb = _calcSelectedEeThb(selectedEntries, candByKey);
    const selSummaryEl = container.querySelector("#se-selected-summary");
    if (selSummaryEl) {
      const selSummaryTxt = overrideQuota
        ? `เลือก <strong>${selectedEntries.length}</strong> เทรด (Override)`
        : `เลือก <strong>${selectedEntries.length}/${maxSelTotal}</strong> เทรด${selectedEntries.length > remTotal ? ` (+${selectedEntries.length - remTotal} สำรอง)` : ""}`;
      const eeNoteHtml = totalSelectedEeThb > 0 ? ` · ใช้ EE ~<strong>฿${fmtInt(totalSelectedEeThb)}</strong>` : "";
      selSummaryEl.innerHTML = `
        <span>${selSummaryTxt}</span>
        <span class="muted">รวมประมาณ <strong>฿${fmtInt(totalSelectedThb)}</strong>${eeNoteHtml}</span>
      `;
    }

    container.querySelectorAll("[data-se-row]").forEach((rowEl) => {
      const key = rowEl.dataset.seRow;
      const c = candByKey.get(key);
      if (!c) return;
      const selObj = _state.seSelected[key] || { checked: false, price_mode: "lure" };
      const isChecked = Boolean(selObj.checked);
      const pmode = c.match_allowed && selObj.price_mode === "match" ? "match" : "lure";
      const showPx = pmode === "match" && c.match_price ? c.match_price : c.lure_price;
      const pct = c.live_pct_change;
      const pctStr = pct == null ? "—" : `${pct > 0 ? "+" : ""}${Number(pct).toFixed(2)}%`;
      const pctCls = pct == null ? "pill-muted" : pct >= 0 ? "pill-green" : "pill-red";

      const lastEl = rowEl.querySelector("[data-se-last]");
      if (lastEl) lastEl.textContent = c.last != null ? `฿${fmtMoney(c.last)}` : "—";
      const pctEl = rowEl.querySelector("[data-se-pct]");
      if (pctEl) {
        pctEl.textContent = pctStr;
        pctEl.className = `pill ${pctCls}`;
      }
      const targetEl = rowEl.querySelector("[data-se-target]");
      if (targetEl) {
        targetEl.innerHTML = showPx != null ? `→ เป้า <strong class="txt-sky">฿${fmtMoney(showPx)}</strong>` : "";
      }
      const sharesEl = rowEl.querySelector("[data-se-shares]");
      if (sharesEl) {
        sharesEl.textContent = c.planned_shares >= 100 ? `· ${fmtInt(c.planned_shares)} หุ้น (฿${fmtInt(c.planned_value)})` : "";
      }
      const multEl = rowEl.querySelector("[data-se-mult]");
      if (multEl) {
        const mv = Number(c.effective_multiplier || 1);
        const hmv = Number(c.house_money_multiplier || 1);
        multEl.textContent = `${mv.toFixed(2)}x${hmv > 1 ? " HM" : ""}`;
        multEl.className = `pill ${mv > 1 ? "pill-green" : mv < 1 ? "pill-amber" : "pill-muted"}`;
        multEl.title = `${c.edge_tier_label || ""} · งบเทรด ฿${fmtInt(c.effective_budget_thb || 0)}`;
      }
      const sblEl = rowEl.querySelector("[data-se-sbl]");
      if (sblEl) {
        sblEl.textContent = _formatShortSblImMeta(c);
      }
      const reasonEl = rowEl.querySelector("[data-se-reason]");
      if (reasonEl) {
        reasonEl.innerHTML = !c.selectable && c.disabled_reason ? `<span class="pill pill-muted">${esc(c.disabled_reason)}</span>` : "";
      }

      if (!isChecked) {
        const sideCapHit = selCounts.overrideQuota
          ? false
          : c.side === "LONG"
            ? (selCounts.maxLong !== null && selCounts.long >= selCounts.maxLong)
            : (selCounts.maxShort !== null && selCounts.short >= selCounts.maxShort);
        const totalCapHit = selCounts.overrideQuota
          ? false
          : (selCounts.maxTotal !== null && selCounts.total >= selCounts.maxTotal);
        const capReached = totalCapHit || sideCapHit;
        const cb = rowEl.querySelector("[data-se-chk]");
        if (cb) cb.disabled = !c.selectable || capReached || _state.seSubmitting;
        rowEl.className = `se-row-compact ${c.selectable ? "is-eligible" : "is-disabled"}`;
      }
    });
  };

  const scheduleFallbackPoll = () => {
    if (!container.isConnected || !_state.seModalOpen || !_state.seLiveEnabled || _state.seSubmitResult) return;
    _state.sePollFallbackTimer = setTimeout(async () => {
      _state.sePollFallbackTimer = null;
      if (!container.isConnected || !_state.seModalOpen || !_state.seLiveEnabled || _state.seSubmitResult) return;
      try {
        const res = await miniappApi.pollSuggestQuotes(
          Boolean(_state.seAllowStale),
          Boolean(_state.seOverrideQuota)
        );
        applyLiveQuotesSnapshot(res);
      } catch {
        // Silent retry on next 2s interval while live streaming is active
      }
      if (container.isConnected && _state.seModalOpen && _state.seLiveEnabled && !_state.seSubmitResult) {
        scheduleFallbackPoll();
      }
    }, 2000);
  };

  const startSuggestStream = () => {
    stopSuggestStream();
    if (!container.isConnected || !_state.seModalOpen || !_state.seLiveEnabled || _state.seSubmitResult || !_state.sePollData) {
      return;
    }
    const ctrl = new AbortController();
    _state.seStreamAbort = ctrl;
    miniappApi
      .streamSuggestQuotes({
        allowStale: Boolean(_state.seAllowStale),
        overrideHoldCash: Boolean(_state.seOverrideQuota),
        overrideQuota: Boolean(_state.seOverrideQuota),
        intervalS: 2.0,
        signal: ctrl.signal,
        onQuotes: (payload) => {
          if (ctrl.signal.aborted) return;
          applyLiveQuotesSnapshot(payload);
        },
        onError: () => { },
      })
      .then(() => {
        if (!ctrl.signal.aborted && _state.seStreamAbort === ctrl) {
          _state.seStreamAbort = null;
          scheduleFallbackPoll();
        }
      })
      .catch(() => {
        if (!ctrl.signal.aborted && _state.seStreamAbort === ctrl) {
          _state.seStreamAbort = null;
          scheduleFallbackPoll();
        }
      });
  };

  const runSuggestPoll = async ({ openModal = true } = {}) => {
    stopSuggestStream();
    if (openModal) _state.seModalOpen = true;
    _state.sePolling = true;
    _state.sePollError = "";
    _state.seSubmitResult = null;
    paint();
    try {
      if (_state.seBudgetDirty) {
        const bVal = Number(_state.seBudgetInput);
        if (Number.isFinite(bVal) && bVal >= 1000) {
          await miniappApi.saveSuggestEntryConfig(bVal);
          _state.seBudgetDirty = false;
        }
      }
      const res = await miniappApi.pollSuggestEntry(
        Boolean(_state.seAllowStale),
        Boolean(_state.seOverrideQuota)
      );
      _state.sePollData = res;
      _state.seLastTickAt = res.now_bkk || "";
      _state.seSelected = {}; // Start unchecked (user chooses Multiple Choices explicitly)
      if (res && res.account_power && _state.hubData && _state.hubData.suggest_entry) {
        _state.hubData.suggest_entry.account_power = res.account_power;
      }
    } catch (err) {
      _state.sePollError = (err && err.message) || "Poll ไม่สำเร็จ";
      toast(`❌ ${_state.sePollError}`, "err");
    } finally {
      _state.sePolling = false;
      paint();
      if (_state.seModalOpen && !_state.seSubmitResult && _state.sePollData && _state.seLiveEnabled) {
        startSuggestStream();
      }
    }
  };

  const syncSblVolumeForSymbol = (sym) => {
    const clean = String(sym || "").trim().toUpperCase();
    if (!clean || _state.sblAction !== "return") return false;
    const matched = (_state.sblLots || []).filter(
      (l) => String(l.symbol || "").trim().toUpperCase() === clean
    );
    const totalLotQty = matched.reduce(
      (acc, l) => acc + Number(l.remaining_qty ?? l.borrow_qty ?? 0),
      0
    );
    const retQty = Number((_state.sblReturnableBySym || {})[clean] || 0);
    const fillQty = retQty > 0 ? retQty : totalLotQty;
    if (fillQty > 0) {
      _state.sblVolume = String(fillQty);
      return true;
    }
    return false;
  };

  const fetchSblLots = async (force = false) => {
    _state.sblLotsLoading = true;
    _state.sblLotsAttempted = true;
    _state.sblLotsError = "";
    paint();
    try {
      const portData = await miniappApi.getPortfolio("kss", null, force);
      const rawLots = portData && portData.sbl && Array.isArray(portData.sbl.lots) ? portData.sbl.lots : [];
      _state.sblLots = rawLots.filter((l) => Number(l.remaining_qty ?? l.borrow_qty ?? 0) > 0);
      const retMap = {};
      for (const br of (portData?.brokers?.kss?.borrowed || [])) {
        const s = String(br.symbol || "").trim().toUpperCase();
        if (s) retMap[s] = Number(br.returnable_qty ?? br.borrow_qty ?? 0);
      }
      _state.sblReturnableBySym = retMap;
      _state.sblLotsLoaded = true;
      if (_state.sblAction === "return" && !_state.sblVolumeFromPrefill) {
        syncSblVolumeForSymbol(_state.symbol);
      }
    } catch (err) {
      _state.sblLotsError = (err && err.message) || "โหลดรายการหุ้นยืม SBL ไม่สำเร็จ";
    } finally {
      _state.sblLotsLoading = false;
      paint();
    }
  };

  const fetchQuickBundle = async (sym) => {
    const cleanSym = String(sym || "").trim().toUpperCase();
    if (!cleanSym) return false;
    _state.symbol = cleanSym;
    _state.quickBundleSym = cleanSym;
    const shortRoute = defaultRouteForSide("short");
    const longRoute = defaultRouteForSide("buy");
    const [poolRes, kssRes, libRes] = await Promise.allSettled([
      miniappApi.getSblPool(cleanSym),
      miniappApi.getQuote(cleanSym, shortRoute.broker, "short"),
      miniappApi.getQuote(cleanSym, longRoute.broker, "buy"),
    ]);
    _state.quickPool = poolRes.status === "fulfilled" ? poolRes.value : null;
    _state.quickKssQuote = kssRes.status === "fulfilled" ? kssRes.value : { available: false, error: kssRes.reason?.message };
    _state.quickLibQuote = libRes.status === "fulfilled" ? libRes.value : { available: false, error: libRes.reason?.message };
    if (poolRes.status === "rejected" && kssRes.status === "rejected" && libRes.status === "rejected") {
      throw poolRes.reason || new Error("อ่านข้อมูลคลัง/ราคาไม่สำเร็จ");
    }
    return true;
  };

  const loadRunbookPreview = async () => {
    _state.runbookOpen = true;
    _state.runbookLoading = true;
    _state.runbookError = "";
    paint();
    try {
      const res = await miniappApi.getRunbookExits();
      _state.runbookData = res;
      const sel = {};
      for (const it of res.items || []) {
        if (it.guard_status === "READY" || it.guard_status === "ADJUSTED_VOL") {
          sel[it.symbol] = true;
        }
      }
      _state.runbookSelected = sel;
    } catch (err) {
      _state.runbookError = (err && err.message) || "โหลดข้อมูล Runbook ไม่สำเร็จ";
      toast(`❌ ${_state.runbookError}`, "err");
    } finally {
      _state.runbookLoading = false;
      paint();
    }
  };

  const loadFundsStatus = async (refresh = false, { silent = false } = {}) => {
    if (_state.fundsLoading) return;
    _state.fundsLoading = true;
    _state.fundsAttempted = true;
    _state.fundsError = "";
    paint();
    try {
      const res = await miniappApi.fundsStatus({ refresh });
      _state.fundsData = res;
      _state.fundsLoaded = true;
      const libBanks = _normalizeFundsBanks(res?.accounts?.lib?.withdraw?.bank_accounts);
      if (libBanks.length && !libBanks.some((b) => b.id === _state.fundsLibBankId)) {
        _state.fundsLibBankId = libBanks[0].id;
      }
      const kssDates = _normalizeFundsDates(res?.accounts?.kss?.withdraw?.tran_dates);
      if (kssDates.length && !kssDates.some((d) => d.value === _state.fundsKssDate)) {
        _state.fundsKssDate = kssDates[0].value;
      }
      if (refresh && !silent) {
        toast(t("funds.refreshOkToast"), "ok");
      }
    } catch (err) {
      _state.fundsError = (err && err.message) || t("funds.refreshFailToast");
      if (refresh && !silent) {
        toast(_state.fundsError, "err");
      }
    } finally {
      _state.fundsLoading = false;
      paint();
    }
  };

  const loadKssStaticQr = async (forceRefresh = false) => {
    if (_state.fundsKssQrLoading) return;
    _state.fundsKssQrLoading = true;
    _state.fundsKssQrAttempted = true;
    paint();
    try {
      const res = await miniappApi.fundsDepositQr({ broker: "kss", force_refresh: Boolean(forceRefresh) });
      _state.fundsKssQr = res;
    } catch (err) {
      _state.fundsKssQr = {
        ok: false,
        code: (err && err.code) || "ERROR",
        message: (err && err.message) || t("common.actionFailed"),
      };
    } finally {
      _state.fundsKssQrLoading = false;
      paint();
    }
  };

  const ensureFundsLoaded = () => {
    if (!_state.fundsLoaded && !_state.fundsLoading && !_state.fundsAttempted) {
      loadFundsStatus(false, { silent: true });
    }
    if (
      _state.fundsBroker === "kss" &&
      _state.fundsOp === "deposit" &&
      !_state.fundsKssQr &&
      !_state.fundsKssQrLoading &&
      !_state.fundsKssQrAttempted
    ) {
      loadKssStaticQr(false);
    }
  };

  const paint = () => {
    if (!isCurrent() || !container.isConnected) return;
    if (syncNav) syncNav();
    const prevModalBody = container.querySelector("#se-modal-body");
    const prevModalScroll = prevModalBody ? prevModalBody.scrollTop : 0;
    container.innerHTML = `
      ${renderMindsetQuoteCard(_state)}
      ${renderTradeHubGrid(_state)}
      ${renderRunbookPanel(_state)}

      <button id="tr-manual-advance-toggle" class="adv-toggle" type="button" aria-expanded="${_state.manualAdvOpen ? "true" : "false"}">
        <span>${svgIcon("sliders", 13)} ${esc(t("trade.manualPanelToggle"))} ${_state.manualAdvOpen ? svgIcon("chevronDown", 13) : svgIcon("chevronRight", 13)}</span>
        <span class="muted" style="font-weight:500">${esc(_state.manualAdvOpen ? t("common.hide") : t("common.open"))}</span>
      </button>

      ${_state.manualAdvOpen
        ? `<div id="tr-manual-advance-panel" style="display:flex;flex-direction:column;gap:10px">
               <section class="card" style="padding:8px">
                 <div class="seg-bar seg-bar-4" style="margin:0">
                   <button class="seg-btn ${_state.subtab === "order" ? "active" : ""}" data-subtab="order" type="button">${esc(t("trade.subtabOrder"))}</button>
                   <button class="seg-btn ${_state.subtab === "quick" ? "active" : ""}" data-subtab="quick" type="button">${esc(t("trade.subtabQuick"))}</button>
                   <button class="seg-btn ${_state.subtab === "sbl" ? "active" : ""}" data-subtab="sbl" type="button">${esc(t("trade.subtabSbl"))}</button>
                   <button class="seg-btn ${_state.subtab === "funds" ? "active" : ""}" data-subtab="funds" type="button">${esc(t("trade.subtabFunds"))}</button>
                 </div>
               </section>

               ${_state.subtab === "order"
          ? renderOrderSubtab(_state)
          : _state.subtab === "quick"
            ? renderQuickSubtab()
            : _state.subtab === "sbl"
              ? renderSblSubtab(_state)
              : renderFundsSubtab(_state, { dryRun })
        }
             </div>`
        : ""
      }

      ${renderSuggestModal(_state)}
    `;
    const nextModalBody = container.querySelector("#se-modal-body");
    if (nextModalBody && prevModalScroll > 0) {
      nextModalBody.scrollTop = prevModalScroll;
    }

    const quoteShuffleBtn = container.querySelector("#tr-quote-shuffle-btn");
    if (quoteShuffleBtn) {
      quoteShuffleBtn.onclick = () => {
        _state.activeQuote = pickRandomQuote(_state.activeQuote ? _state.activeQuote.id : null);
        paint();
      };
    }

    const closedRefToggleBtn = container.querySelector("#tr-closed-ref-toggle");
    if (closedRefToggleBtn) {
      closedRefToggleBtn.onclick = () => {
        _state.closedRefOpen = !_state.closedRefOpen;
        paint();
      };
    }

    const closedGotoSchedBtn = container.querySelector("#tr-closed-goto-sched");
    if (closedGotoSchedBtn) closedGotoSchedBtn.onclick = () => navigate("nego");

    const closedGotoPortBtn = container.querySelector("#tr-closed-goto-port");
    if (closedGotoPortBtn) closedGotoPortBtn.onclick = () => navigate("portfolio");

    container.querySelectorAll("[data-funds-jump]").forEach((btn) => {
      btn.onclick = () => {
        const [brk, op] = String(btn.dataset.fundsJump || "").split(":");
        if (brk === "lib" || brk === "kss") _state.fundsBroker = brk;
        if (op === "deposit" || op === "withdraw") _state.fundsOp = op;
        _state.manualAdvOpen = true;
        _state.subtab = "funds";
        _state.fundsWdError = "";
        paint();
        ensureFundsLoaded();
        const panelEl =
          container.querySelector("#tr-funds-panel") ||
          container.querySelector("#tr-manual-advance-panel");
        if (panelEl && typeof panelEl.scrollIntoView === "function") {
          panelEl.scrollIntoView({ behavior: "smooth", block: "start" });
        }
      };
    });

    const manualAdvBtn = container.querySelector("#tr-manual-advance-toggle");
    if (manualAdvBtn) {
      manualAdvBtn.onclick = () => {
        _state.manualAdvOpen = !_state.manualAdvOpen;
        paint();
        if (
          _state.manualAdvOpen &&
          _state.subtab === "sbl" &&
          _state.sblAction === "return" &&
          !_state.sblLotsLoaded &&
          !_state.sblLotsLoading &&
          !_state.sblLotsAttempted
        ) {
          fetchSblLots(false);
        } else if (_state.manualAdvOpen && _state.subtab === "funds") {
          ensureFundsLoaded();
        }
      };
    }

    container.querySelectorAll("[data-subtab]").forEach((b) => {
      b.onclick = () => {
        _state.subtab = b.dataset.subtab;
        paint();
        if (
          _state.manualAdvOpen &&
          _state.subtab === "sbl" &&
          _state.sblAction === "return" &&
          !_state.sblLotsLoaded &&
          !_state.sblLotsLoading &&
          !_state.sblLotsAttempted
        ) {
          fetchSblLots(false);
        } else if (_state.manualAdvOpen && _state.subtab === "funds") {
          ensureFundsLoaded();
        }
      };
    });

    if (_state.manualAdvOpen && _state.subtab === "order") {
      container.querySelectorAll("[data-side]").forEach((b) => {
        b.onclick = () => {
          _state.side = b.dataset.side;
          const def = defaultRouteForSide(_state.side);
          _state.broker = def.broker;
          _state.account = def.account;
          resetPreview();
          paint();
        };
      });

      const advBtn = container.querySelector("#tr-advance-toggle");
      if (advBtn) {
        advBtn.onclick = () => {
          _state.orderAdvOpen = !_state.orderAdvOpen;
          paint();
        };
      }

      const symEl = container.querySelector("#tr-symbol");
      if (symEl) {
        symEl.oninput = () => {
          _state.symbol = symEl.value.toUpperCase();
          resetPreview();
        };
      }

      const quoteBtn = container.querySelector("#tr-quote-btn");
      if (quoteBtn) {
        quoteBtn.onclick = () =>
          runLockedButton(
            quoteBtn,
            "⏳...",
            async () => {
              const sym = (_state.symbol || symEl?.value || "").trim().toUpperCase();
              if (!sym) return toast("กรุณาใส่ชื่อหุ้น", "err");
              _state.symbol = sym;
              _state.quote = await miniappApi.getQuote(sym, _state.broker, _state.side);
              if (!_state.quote.available) {
                toast(`⚠️ ${_state.quote.error || "ดึงราคาไม่ได้"}`, "err");
              }
              paint();
            },
            { toast }
          );
      }

      container.querySelectorAll("[data-tap-px]").forEach((el) => {
        el.onclick = () => {
          if (!el.dataset.tapPx) return;
          _state.price = el.dataset.tapPx;
          _state.orderAdvOpen = true;
          resetPreview();
          paint();
        };
      });

      container.querySelectorAll("[data-amode]").forEach((b) => {
        b.onclick = () => {
          _state.amountMode = b.dataset.amode;
          if (_state.amountMode === "value" && !_state.targetValueDirty) {
            _state.targetValue = String(getSavedBaseBudget(_state));
          }
          resetPreview();
          paint();
        };
      });

      const volEl = container.querySelector("#tr-vol");
      if (volEl) {
        volEl.oninput = () => {
          _state.volume = volEl.value;
          resetPreview();
        };
      }
      container.querySelectorAll("[data-add-vol]").forEach((b) => {
        b.onclick = () => {
          const cur = Number(_state.volume || 0);
          _state.volume = String(cur + Number(b.dataset.addVol));
          _state.amountMode = "volume";
          resetPreview();
          paint();
        };
      });

      const budgetEl = container.querySelector("#tr-budget");
      if (budgetEl) {
        budgetEl.oninput = () => {
          _state.targetValue = budgetEl.value;
          _state.targetValueDirty = true;
          resetPreview();
          const bVal = Number(budgetEl.value);
          if (!Number.isFinite(bVal) || bVal <= 0) return;
          const p = resolveTradeAccountPower(_state, bVal);
          const rk = `${_state.broker}:${_state.account}`;
          const isShortSide = _state.side === "short" || _state.side === "cover" || _state.account === "margin";
          const r = p.byRoute[rk] || (isShortSide ? p.short : p.long);
          const lotsEl = container.querySelector("#tr-order-max-lots");
          if (lotsEl && r.available && r.buying_power !== null) {
            const nLots = _computeMaxLots(r.buying_power, bVal);
            if (nLots !== null) lotsEl.textContent = fmtMaxLots(nLots);
          }
          const shortLotsEl = container.querySelector("#tr-order-short-max-lots");
          if (shortLotsEl && r.available) {
            const sl = _computeShortLotsFromEe(r.excess_equity, r.buying_power, bVal);
            if (sl.max_lots !== null) {
              shortLotsEl.textContent = fmtMaxLots(sl.max_lots);
              shortLotsEl.className = sl.max_lots === 0 || (r.excess_equity !== null && r.excess_equity <= 0) ? "txt-amber" : "txt-sky";
              const safeNoteEl = container.querySelector("#tr-order-short-safe-note");
              if (safeNoteEl) safeNoteEl.textContent = sl.safe_max_lots !== null ? fmtSafeLots(sl.safe_max_lots, { withIm: false }) : "";
            }
          }
        };
      }
      container.querySelectorAll("[data-set-budget]").forEach((b) => {
        b.onclick = () => {
          _state.targetValue = String(b.dataset.setBudget);
          _state.targetValueDirty = true;
          resetPreview();
          paint();
        };
      });

      const pxEl = container.querySelector("#tr-price");
      if (pxEl) {
        pxEl.oninput = () => {
          _state.price = pxEl.value;
          resetPreview();
        };
      }

      const downBtn = container.querySelector("#tr-px-down");
      const upBtn = container.querySelector("#tr-px-up");
      const stepPrice = async (dir) => {
        const sym = (_state.symbol || symEl?.value || "").trim().toUpperCase();
        const cur = Number(_state.price || _state.quote?.last || 0);
        if (!sym || !Number.isFinite(cur) || cur <= 0) {
          toast("กรุณาใส่ชื่อหุ้นและราคาอ้างอิงก่อนปรับ Tick", "err");
          return;
        }
        if (downBtn) downBtn.disabled = true;
        if (upBtn) upBtn.disabled = true;
        try {
          const q2 = await miniappApi.getNegoQuote(_state.broker, sym, _state.side, cur);
          const nxt = dir > 0 ? q2.tick_up : q2.tick_down;
          if (nxt) {
            _state.price = String(nxt);
            resetPreview();
            paint();
          }
        } catch (err) {
          toast(`❌ ปรับ Tick ไม่สำเร็จ: ${err.message}`, "err");
        } finally {
          if (downBtn) downBtn.disabled = false;
          if (upBtn) upBtn.disabled = false;
        }
      };
      if (downBtn) downBtn.onclick = () => stepPrice(-1);
      if (upBtn) upBtn.onclick = () => stepPrice(1);

      const buildPayload = () => ({
        side: _state.side,
        symbol: (_state.symbol || symEl?.value || "").trim().toUpperCase(),
        broker: _state.broker,
        account: _state.account,
        amount_mode: _state.amountMode,
        volume: _state.amountMode === "volume" ? Number(_state.volume || 0) : 0,
        target_value: _state.amountMode === "value" ? Number(_state.targetValue || 0) : null,
        price: _state.price ? Number(_state.price) : null,
      });

      const openOrderConfirm = (prev, payload) => {
        const orderSummary = `${prev.cmd.toUpperCase()} ${prev.symbol} · ${fmtInt(prev.resolved_volume)} หุ้น @ ฿${fmtMoney(prev.resolved_price)} (รวม ฿${fmtMoney(prev.total_thb)} · ${String(prev.broker).toUpperCase()} ${prev.account.toUpperCase()})`;
        confirmSheet({
          title: `ยืนยันส่งคำสั่ง [${prev.mode_label}]`,
          renderBody: (bodyEl) => {
            bodyEl.innerHTML = `<div style="display:flex;flex-direction:column;gap:8px"><div>${esc(orderSummary)}</div>${renderPreSubmitQuoteStrip(_state)}</div>`;
          },
          confirmLabel: prev.dry_run ? "ส่ง DRY-RUN" : "ส่งคำสั่ง LIVE",
          danger: !prev.dry_run,
          busyTitle: `⏳ กำลังส่งคำสั่ง ${prev.cmd.toUpperCase()} ${prev.symbol}...`,
          onConfirm: async () => {
            const res = await miniappApi.executeTrade({
              ...payload,
              idempotency_key: _state.idemKey,
            });
            const ordNo = res.execution?.broker_order_no || res.draft_id || "—";
            const totalVal = Number(res.order.volume || 0) * Number(res.order.price || 0);
            markPortfolioStale();
            resetPreview();
            paint();
            return {
              ok: true,
              dryRun: Boolean(res.dry_run),
              title: res.dry_run ? "🧪 [DRY-RUN] ส่งคำสั่งสำเร็จ" : "✅ ส่งคำสั่งสำเร็จ",
              detail: `${res.order.cmd.toUpperCase()} ${res.order.symbol} ${fmtInt(res.order.volume)} หุ้น @ ฿${fmtMoney(res.order.price)} (#${ordNo})`,
              details: [
                { label: "Order #", value: `#${ordNo}` },
                { label: "คำสั่ง / หุ้น", value: `${res.order.cmd.toUpperCase()} ${res.order.symbol}` },
                { label: "จำนวน @ ราคา", value: `${fmtInt(res.order.volume)} หุ้น @ ฿${fmtMoney(res.order.price)}` },
                { label: "มูลค่ารวม", value: `฿${fmtMoney(totalVal)}` },
                { label: "โบรกเกอร์ / บัญชี", value: `${String(res.order.broker || "").toUpperCase()} · ${res.order.account}` },
              ],
              ctas: [{ label: "📋 ไปดู Orders", primary: true, onClick: () => navigate("orders") }],
              closeLabel: "📝 ทำรายการต่อ",
            };
          },
        });
      };

      const previewBtn = container.querySelector("#tr-preview-btn");
      if (previewBtn) {
        previewBtn.onclick = () =>
          runLockedButton(
            previewBtn,
            "⏳ กำลังตรวจ...",
            async () => {
              const payload = buildPayload();
              if (!payload.symbol) return toast("กรุณาระบุชื่อหุ้น", "err");
              const prev = await miniappApi.previewTrade(payload);
              _state.preview = prev;
              _state.idemKey = newIdempotencyKey();
              paint();
              if (prev && prev.ok) {
                openOrderConfirm(prev, payload);
              }
            },
            { toast }
          );
      }

      const jumpSbl = container.querySelector("#tr-jump-sbl");
      if (jumpSbl) {
        jumpSbl.onclick = () => {
          _state.subtab = "quick";
          paint();
        };
      }
    } else if (_state.manualAdvOpen && _state.subtab === "quick") {
      const symInput = container.querySelector("#quick-sym-input");
      if (symInput) {
        symInput.oninput = () => {
          const val = symInput.value.trim().toUpperCase();
          _state.symbol = val;
          const hintEl = container.querySelector("#quick-suggest-hint");
          const candSides = (_state.hubData && _state.hubData.suggest_entry && _state.hubData.suggest_entry.candidate_sides) || {};
          const candSide = val ? candSides[val] || null : null;
          if (hintEl) {
            if (candSide === "SHORT") {
              hintEl.style.display = "";
              hintEl.innerHTML = `🎯 Suggest Entry วันนี้: <strong class="txt-amber">SHORT (${esc(val)} · KSS SBL)</strong>`;
            } else if (candSide === "LONG") {
              hintEl.style.display = "";
              hintEl.innerHTML = `🎯 Suggest Entry วันนี้: <strong class="txt-green">LONG (${esc(val)} · LIB Cash)</strong>`;
            } else {
              hintEl.style.display = "none";
              hintEl.innerHTML = "";
            }
          }
        };
      }

      const checkBtn = container.querySelector("#quick-check-btn");
      if (checkBtn) {
        checkBtn.onclick = () =>
          runLockedButton(
            checkBtn,
            "⏳ กำลังเช็ค...",
            async () => {
              const sym = (container.querySelector("#quick-sym-input")?.value || _state.symbol || "").trim().toUpperCase();
              if (!sym) return toast("กรุณาใส่ชื่อหุ้น", "err");
              await fetchQuickBundle(sym);
              paint();
            },
            { toast }
          );
      }

      container.querySelectorAll("[data-qbudget]").forEach((btn) => {
        btn.onclick = () => {
          _state.quickBudget = Number(btn.dataset.qbudget);
          _state.quickBudgetDirty = true;
          paint();
        };
      });

      const budgetInput = container.querySelector("#quick-budget-input");
      if (budgetInput) {
        budgetInput.oninput = () => {
          const val = Number(budgetInput.value);
          if (Number.isFinite(val) && val > 0) {
            _state.quickBudget = val;
            _state.quickBudgetDirty = true;
            const p = resolveTradeAccountPower(_state, val);
            const lotsEl = container.querySelector("#tr-quick-max-lots");
            if (lotsEl && p.long.available && p.long.buying_power !== null) {
              const nLots = _computeMaxLots(p.long.buying_power, val);
              if (nLots !== null) lotsEl.textContent = fmtMaxLots(nLots);
            }
            const shortLotsEl = container.querySelector("#tr-quick-short-max-lots");
            if (shortLotsEl && p.short.available) {
              const sl = _computeShortLotsFromEe(p.short.excess_equity, p.short.buying_power, val);
              if (sl.max_lots !== null) {
                shortLotsEl.textContent = fmtMaxLots(sl.max_lots);
                shortLotsEl.className = sl.max_lots === 0 ? "txt-amber" : "txt-sky";
                const safeNoteEl = container.querySelector("#tr-quick-short-safe-note");
                if (safeNoteEl) safeNoteEl.textContent = sl.safe_max_lots !== null ? ` · Safe ${fmtInt(sl.safe_max_lots)}` : "";
              }
            }
          }
        };
      }

      const autoShortChk = container.querySelector("#quick-auto-short");
      if (autoShortChk) {
        autoShortChk.onchange = () => {
          _state.quickAutoShort = Boolean(autoShortChk.checked);
          paint();
        };
      }

      const openBudgetNegotiationSheet = async (mode) => {
        const inputSym = (container.querySelector("#quick-sym-input")?.value || _state.symbol || "").trim().toUpperCase();
        if (!inputSym) return toast("กรุณาระบุชื่อหุ้นก่อนทำรายการ", "err");
        const budget = Number(_state.quickBudget || 0);
        if (!Number.isFinite(budget) || budget <= 0) return toast("กรุณาระบุจำนวนเงิน (บาท) ที่มากกว่า 0", "err");

        if (_state.quickBundleSym !== inputSym || (!_state.quickKssQuote && !_state.quickLibQuote)) {
          try {
            await fetchQuickBundle(inputSym);
            paint();
          } catch (err) {
            return toast(`❌ ${err.message}`, "err");
          }
        }

        const isBuyLib = mode === "lib_buy";
        const longRoute = defaultRouteForSide("buy");
        const shortRoute = defaultRouteForSide("short");
        const activeRoute = isBuyLib ? longRoute : shortRoute;
        const activeRouteTxt = routeLabel(activeRoute.broker, activeRoute.account);
        const autoShort = !isBuyLib && Boolean(_state.quickAutoShort);
        const quote = isBuyLib ? _state.quickLibQuote : _state.quickKssQuote;
        const pool = _state.quickPool;

        if (!isBuyLib && pool && pool.xd_risk && pool.xd_risk.xd_risk) {
          return toast(`⛔ ห้ามยืม ${inputSym}: ${pool.xd_risk.reason || "ติด XD/XR"}`, "err");
        }

        const bid = Number(quote && quote.bid_1) || null;
        const offer = Number(quote && quote.offer_1) || null;
        const last = Number(quote && quote.last) || null;
        const activeRules = (ctx.statusData && ctx.statusData.trading_rules) || (_state.hubData && _state.hubData.trading_rules) || {};
        const quickTicks = getShortUptickTicks(activeRules, inputSym, "open");
        const strictUptickMin = autoShort && last ? (quickTicks === 0 ? last : nextSetTick(last, quickTicks)) : null;

        let selectedPx =
          quoteRefPrice(quote, isBuyLib ? "offer" : autoShort ? "short_open" : "last") || 10.0;
        const idemKey = newIdempotencyKey();
        const isDry = Boolean(dryRun);

        const sheetTitle = isBuyLib
          ? `ยืนยันซื้อ ${inputSym} (${activeRouteTxt})`
          : autoShort
            ? `ยืนยันยืม SBL + Short ทันที ${inputSym} (${activeRouteTxt})`
            : `ยืนยันยืม SBL ${inputSym} (KSS → เข้า (B))`;

        confirmSheet({
          title: sheetTitle,
          confirmLabel: isBuyLib
            ? isDry ? `ซื้อ ${activeRouteTxt} (DRY-RUN)` : `ส่งคำสั่งซื้อ ${activeRouteTxt}`
            : autoShort
              ? isDry ? "ยืม + Short (DRY-RUN)" : "ยืนยันยืม + Short LIVE"
              : isDry ? "ยืม SBL (DRY-RUN)" : "ยืนยันยืม SBL LIVE",
          danger: !isDry,
          renderBody: (bodyEl, controls) => {
            const renderSheetState = () => {
              const vol = calcBoardLotsFromBudget(budget, selectedPx);
              const totalThb = vol * selectedPx;
              const tick = setTickSize(selectedPx);
              const uptickWarn = Boolean(autoShort && strictUptickMin && selectedPx < strictUptickMin);
              const valid = vol >= 100 && selectedPx > 0 && !uptickWarn;
              controls.setConfirmEnabled(valid);

              bodyEl.innerHTML = `
                <div style="display:flex;flex-direction:column;gap:10px">
                  <div class="meta-row">
                    <span class="pill ${isDry ? "pill-amber" : "pill-red"}">${isDry ? "🧪 DRY-RUN" : "🔴 LIVE"}</span>
                    <span>โบรค: <strong>${esc(activeRouteTxt)}</strong></span>
                    <span>จำนวนเงิน: <strong>฿${fmtMoney(budget)}</strong></span>
                  </div>
                  <div class="quote-strip">
                    <button class="quote-box" data-qpick="${bid || ""}" ${!bid ? "disabled" : ""} type="button">
                      <small>Bid</small><strong>${bid ? `฿${fmtMoney(bid)}` : "—"}</strong>
                    </button>
                    <button class="quote-box" data-qpick="${last || ""}" ${!last ? "disabled" : ""} type="button">
                      <small>Last</small><strong>${last ? `฿${fmtMoney(last)}` : "—"}</strong>
                    </button>
                    <button class="quote-box" data-qpick="${offer || ""}" ${!offer ? "disabled" : ""} type="button">
                      <small>Offer</small><strong>${offer ? `฿${fmtMoney(offer)}` : "—"}</strong>
                    </button>
                  </div>
                  <label class="muted" style="margin-bottom:-4px">${autoShort ? (quickTicks === 0 ? "ราคา Short (Zero-Plus +0):" : "ราคา Short (Strict Uptick +1):") : isBuyLib ? "ราคาซื้อ Limit:" : "ราคาอ้างอิงคำนวณหุ้นยืม:"}</label>
                  <div class="price-stepper">
                    <button class="btn btn-ghost" data-tickstep="-1" type="button">-${tick.toFixed(2)}</button>
                    <input id="sheet-nego-price" class="text-input" type="number" step="${tick}" min="0.01" value="${selectedPx.toFixed(2)}" inputmode="decimal">
                    <button class="btn btn-ghost" data-tickstep="1" type="button">+${tick.toFixed(2)}</button>
                  </div>
                  <div class="code-block ${uptickWarn || vol < 100 ? "txt-red" : ""}">จำนวนคำนวณ: ${fmtInt(vol)} หุ้น (${vol / 100} lots) @ ฿${fmtMoney(selectedPx)}
มูลค่าจริง: ฿${fmtMoney(totalThb)}
${uptickWarn ? `⛔ SHORT ต้อง ≥ ฿${fmtMoney(strictUptickMin)} (${quickTicks === 0 ? "Zero-Plus ≥ Last" : "Last + 1 Tick"})` : ""}${vol < 100 ? "⛔ วงเงินไม่พอ 100 หุ้น" : ""}</div>
                  ${renderPreSubmitQuoteStrip(_state)}
                </div>
              `;

              bodyEl.querySelectorAll("[data-qpick]").forEach((btn) => {
                btn.onclick = () => {
                  const p = Number(btn.dataset.qpick);
                  if (Number.isFinite(p) && p > 0) {
                    selectedPx = roundToSetTick(p) || p;
                    renderSheetState();
                  }
                };
              });
              bodyEl.querySelectorAll("[data-tickstep]").forEach((btn) => {
                btn.onclick = () => {
                  const next = nextSetTick(selectedPx, Number(btn.dataset.tickstep));
                  if (next) {
                    selectedPx = next;
                    renderSheetState();
                  }
                };
              });
              const pxInput = bodyEl.querySelector("#sheet-nego-price");
              if (pxInput) {
                pxInput.onchange = () => {
                  const v = roundToSetTick(Number(pxInput.value));
                  if (v) selectedPx = v;
                  renderSheetState();
                };
              }
            };
            renderSheetState();
          },
          onConfirm: async () => {
            const vol = calcBoardLotsFromBudget(budget, selectedPx);
            if (isBuyLib) {
              const res = await miniappApi.executeTrade({
                side: "buy",
                symbol: inputSym,
                broker: longRoute.broker,
                account: longRoute.account,
                amount_mode: "volume",
                volume: vol,
                price: selectedPx,
                idempotency_key: idemKey,
              });
              markPortfolioStale();
              const ordNo = res.execution?.broker_order_no || res.draft_id || "—";
              return {
                ok: true,
                dryRun: Boolean(res.dry_run),
                title: res.dry_run ? `🧪 [DRY-RUN] ซื้อ ${activeRouteTxt} สำเร็จ` : `✅ ซื้อหุ้น ${activeRouteTxt} สำเร็จ`,
                detail: `BUY ${inputSym} ${fmtInt(vol)} หุ้น @ ฿${fmtMoney(selectedPx)} (#${ordNo})`,
                details: [
                  { label: "Order #", value: `#${ordNo}` },
                  { label: "หุ้น", value: `${inputSym} (${activeRouteTxt})` },
                  { label: "จำนวน @ ราคา", value: `${fmtInt(vol)} หุ้น @ ฿${fmtMoney(selectedPx)}` },
                ],
                ctas: [{ label: "📋 ไปดู Orders", primary: true, onClick: () => navigate("orders") }],
                closeLabel: "📝 ทำรายการต่อ",
              };
            }

            const res = await miniappApi.sblAction({
              action: "borrow",
              symbol: inputSym,
              amount_mode: "value",
              target_value: budget,
              ref_price: selectedPx,
              auto_short: autoShort,
              short_price: autoShort ? selectedPx : null,
              idempotency_key: idemKey,
            });
            markPortfolioStale();
            if (autoShort && res.partial_short_failed) {
              const shortErr = (res.auto_short && res.auto_short.error) || "ส่งคำสั่ง Short ไม่สำเร็จ";
              return {
                ok: false,
                kind: "warn",
                title: "⚠️ ยืม SBL แล้ว แต่ Short ไม่สำเร็จ",
                detail: shortErr,
                details: [
                  { label: "ยืม SBL", value: `${inputSym} ${fmtInt(res.volume)} หุ้น (เข้าพอร์ต (B) แล้ว)` },
                  { label: "ราคา Short ที่ส่ง", value: `฿${fmtMoney(selectedPx)}` },
                  { label: "สถานะ Short", value: shortErr },
                ],
                ctas: [{ label: "📊 ดูพอร์ต", primary: true, onClick: () => navigate("portfolio") }],
                closeLabel: "ปิด",
              };
            }
            const shortOrdNo = res.auto_short?.execution?.broker_order_no || res.auto_short?.draft_id || "";
            return {
              ok: true,
              dryRun: Boolean(res.dry_run),
              title: res.dry_run
                ? `🧪 [DRY-RUN] ${autoShort ? "ยืม + Short สำเร็จ" : "ยืม SBL สำเร็จ"}`
                : `✅ ${autoShort ? "ยืม SBL + Short สำเร็จ" : "ยืม SBL สำเร็จ"}`,
              detail: `${inputSym} ${fmtInt(res.volume)} หุ้น${autoShort ? ` @ ฿${fmtMoney(selectedPx)}` : " (เข้า (B))"}`,
              details: [
                { label: "หุ้น", value: `${inputSym} (KSS Margin)` },
                { label: "จำนวนที่ยืม", value: `${fmtInt(res.volume)} หุ้น` },
                ...(autoShort ? [{ label: "Order Short #", value: shortOrdNo ? `#${shortOrdNo}` : "ส่งแล้ว" }] : []),
              ],
              ctas: [
                {
                  label: autoShort ? "📋 ไปดู Orders" : "📊 ดูพอร์ต",
                  primary: true,
                  onClick: () => navigate(autoShort ? "orders" : "portfolio"),
                },
              ],
              closeLabel: "📝 ทำรายการต่อ",
            };
          },
        });
      };

      const borrowBtn = container.querySelector("#quick-borrow-btn");
      if (borrowBtn) {
        borrowBtn.onclick = () =>
          runLockedButton(borrowBtn, "⏳...", () => openBudgetNegotiationSheet("kss_borrow"), { toast });
      }

      const buyLibBtn = container.querySelector("#quick-buy-lib-btn");
      if (buyLibBtn) {
        buyLibBtn.onclick = () =>
          runLockedButton(buyLibBtn, "⏳...", () => openBudgetNegotiationSheet("lib_buy"), { toast });
      }
    } else if (_state.manualAdvOpen && _state.subtab === "sbl") {
      container.querySelectorAll("[data-sblact]").forEach((b) => {
        b.onclick = () => {
          _state.sblAction = b.dataset.sblact;
          _state.sblVolumeFromPrefill = false;
          if (_state.sblAction === "return") {
            if (!_state.sblLotsLoaded && !_state.sblLotsLoading) {
              _state.sblVolume = "";
              fetchSblLots(false);
            } else {
              if (!syncSblVolumeForSymbol(_state.symbol)) {
                _state.sblVolume = "";
              }
              paint();
            }
          } else {
            if (!_state.sblVolume) _state.sblVolume = "1000";
            paint();
          }
        };
      });

      const sblAdvBtn = container.querySelector("#sbl-advance-toggle");
      if (sblAdvBtn) {
        sblAdvBtn.onclick = () => {
          _state.sblAdvOpen = !_state.sblAdvOpen;
          paint();
        };
      }

      const refreshLotsBtn = container.querySelector("#sbl-refresh-lots-btn");
      if (refreshLotsBtn) refreshLotsBtn.onclick = () => fetchSblLots(true);

      container.querySelectorAll("[data-sbl-symchip]").forEach((chip) => {
        chip.onclick = () => {
          const sym = String(chip.dataset.sblSymchip || "").trim().toUpperCase();
          const qty = String(chip.dataset.sblQty || "").trim();
          _state.symbol = sym;
          _state.sblSelectedLotId = "";
          _state.sblVolumeFromPrefill = false;
          if (!syncSblVolumeForSymbol(sym) && qty && Number(qty) > 0) {
            _state.sblVolume = qty;
          }
          _state.sblPool = null;
          paint();
        };
      });

      const symEl = container.querySelector("#sbl-sym");
      if (symEl) {
        symEl.oninput = () => {
          _state.symbol = symEl.value.toUpperCase();
          _state.sblSelectedLotId = "";
        };
        symEl.onchange = () => {
          if (_state.sblAction === "return") {
            syncSblVolumeForSymbol(_state.symbol);
            paint();
          }
        };
      }
      const lotSel = container.querySelector("#sbl-lot-id");
      if (lotSel) {
        lotSel.onchange = () => {
          const chosen = String(lotSel.value || "").trim();
          _state.sblSelectedLotId = chosen;
          const cleanSym = (_state.symbol || "").trim().toUpperCase();
          const matching = (_state.sblLots || []).filter(
            (l) => String(l.symbol || "").trim().toUpperCase() === cleanSym
          );
          if (chosen) {
            const found = matching.find((l) => String(l.broker_tx_id || l.lot_id || "").trim() === chosen);
            const rem = Number(found?.remaining_qty ?? found?.borrow_qty ?? 0);
            if (rem > 0) _state.sblVolume = String(rem);
          } else {
            const totalRem = matching.reduce((acc, l) => acc + Number(l.remaining_qty ?? l.borrow_qty ?? 0), 0);
            if (totalRem > 0) _state.sblVolume = String(totalRem);
          }
          paint();
        };
      }
      const volEl = container.querySelector("#sbl-vol");
      if (volEl) volEl.oninput = () => (_state.sblVolume = volEl.value);
      const remarkEl = container.querySelector("#sbl-remark");
      if (remarkEl) remarkEl.oninput = () => (_state.sblRemark = remarkEl.value);

      const checkBtn = container.querySelector("#sbl-check-btn");
      if (checkBtn) {
        checkBtn.onclick = () =>
          runLockedButton(
            checkBtn,
            "⏳...",
            async () => {
              const sym = (_state.symbol || "").trim().toUpperCase();
              if (!sym) return toast("กรุณาระบุชื่อหุ้น", "err");
              if (_state.sblAction === "return") {
                await fetchSblLots(true);
                const matched = (_state.sblLots || []).filter(
                  (l) => String(l.symbol || "").trim().toUpperCase() === sym
                );
                const totalRem = matched.reduce((acc, l) => acc + Number(l.remaining_qty ?? l.borrow_qty ?? 0), 0);
                if (totalRem > 0) {
                  _state.sblVolume = String(totalRem);
                  _state.sblSelectedLotId = "";
                  toast(`พบ ${sym} เปิดยืม ${matched.length} สัญญา · รวม ${fmtInt(totalRem)} หุ้น`, "ok");
                } else {
                  toast(`ไม่พบสัญญา SBL ${sym} ที่เปิดอยู่บน MainSBL`, "err");
                }
              }
              _state.sblPool = await miniappApi.getSblPool(sym);
              paint();
            },
            { toast }
          );
      }

      const fireSbl = (modeAll = false) => {
        const sym = (_state.symbol || "").trim().toUpperCase();
        if (!sym) return toast("กรุณาระบุชื่อหุ้น", "err");
        const act = _state.sblAction;
        const vol = modeAll ? null : Number(_state.sblVolume || 0);
        if (!modeAll && (!Number.isFinite(vol) || vol < 100)) {
          return toast("กรุณาเลือกหุ้นหรือระบุจำนวน (≥ 100 หุ้น)", "err");
        }
        const lotId = act === "return" ? String(_state.sblSelectedLotId || "").trim() : "";
        const remark = act === "return" ? String(_state.sblRemark || "").trim() : "";
        const lotDesc = lotId ? `สัญญา ${lotId}` : "FIFO อัตโนมัติ";
        const sblSummary = modeAll
          ? `คืนหุ้นยืม ${sym} ทั้งหมด (${lotDesc})`
          : `${act === "borrow" ? "ขอยืม" : "ขอคืน"} ${sym} จำนวน ${fmtInt(vol)} หุ้น (${act === "return" ? `${lotDesc} · ` : ""}KSS Margin)`;
        confirmSheet({
          title: `ยืนยัน SBL ${act.toUpperCase()} ${sym}`,
          renderBody: (bodyEl) => {
            bodyEl.innerHTML = `<div style="display:flex;flex-direction:column;gap:8px"><div>${esc(sblSummary)}</div>${renderPreSubmitQuoteStrip(_state)}</div>`;
          },
          confirmLabel: "ยืนยัน",
          danger: false,
          busyTitle: `⏳ กำลังส่งคำสั่ง SBL ${act.toUpperCase()} ${sym}...`,
          onConfirm: async () => {
            const payload = {
              action: act,
              symbol: sym,
              volume: vol,
              amount_mode: modeAll ? "all" : "volume",
            };
            if (lotId) payload.lot_id = lotId;
            if (remark) payload.remark = remark;
            const res = await miniappApi.sblAction(payload);
            const retRefs = Array.isArray(res.lots_returned)
              ? res.lots_returned.map((l) => l.ref_no).filter((r) => r && r !== sym)
              : [];
            const refNote = retRefs.length ? retRefs.join(", ") : lotId || "ค้นหาจากชื่อหุ้น";
            markPortfolioStale();
            if (act === "return") {
              _state.sblSelectedLotId = "";
              try {
                await fetchSblLots(true);
              } catch (_ignored) { }
            }
            const actTh = act === "borrow" ? "ขอยืม SBL" : "คืนหุ้น SBL";
            return {
              ok: true,
              dryRun: Boolean(res.dry_run),
              title: res.dry_run ? `🧪 [DRY-RUN] ${actTh} สำเร็จ` : `✅ ${actTh} สำเร็จ`,
              detail: `${sym} จำนวน ${fmtInt(res.volume)} หุ้น`,
              details: [
                { label: "หุ้น", value: sym },
                { label: "รายการ", value: actTh },
                { label: "จำนวน", value: `${fmtInt(res.volume)} หุ้น` },
                ...(act === "return" ? [{ label: "Ref.no", value: refNote }] : []),
                { label: "โหมด", value: res.dry_run ? "DRY-RUN" : "LIVE (Krungsri SBL)" },
              ],
              ctas: [{ label: "📊 ดูพอร์ต", primary: true, onClick: () => navigate("portfolio") }],
              closeLabel: "ปิด",
            };
          },
        });
      };

      const execSblBtn = container.querySelector("#sbl-exec-btn");
      if (execSblBtn) execSblBtn.onclick = () => fireSbl(false);
      const retAllBtn = container.querySelector("#sbl-ret-all-btn");
      if (retAllBtn) retAllBtn.onclick = () => fireSbl(true);
    } else if (_state.manualAdvOpen && _state.subtab === "funds") {
      const fundsRefreshBtn = container.querySelector("#funds-refresh-btn");
      if (fundsRefreshBtn) {
        fundsRefreshBtn.onclick = () => loadFundsStatus(true, { silent: false });
      }

      container.querySelectorAll("[data-jump-tab]").forEach((btn) => {
        btn.onclick = () => {
          const targetTab = btn.dataset.jumpTab;
          if (targetTab) navigate(targetTab, {});
        };
      });

      container.querySelectorAll("[data-funds-broker]").forEach((btn) => {
        btn.onclick = () => {
          const nextBroker = btn.dataset.fundsBroker;
          if (nextBroker === "lib" || nextBroker === "kss") {
            _state.fundsBroker = nextBroker;
            _state.fundsWdError = "";
            paint();
            ensureFundsLoaded();
          }
        };
      });

      container.querySelectorAll("[data-funds-op]").forEach((btn) => {
        btn.onclick = () => {
          const nextOp = btn.dataset.fundsOp;
          if (nextOp === "deposit" || nextOp === "withdraw") {
            _state.fundsOp = nextOp;
            _state.fundsWdError = "";
            paint();
            ensureFundsLoaded();
          }
        };
      });

      // Liberator Deposit QR controls
      const libAmtEl = container.querySelector("#funds-lib-amount");
      if (libAmtEl) {
        libAmtEl.oninput = () => {
          _state.fundsLibAmount = libAmtEl.value;
          const qrBtnEl = container.querySelector("#funds-lib-qr-btn");
          if (qrBtnEl && _state.fundsLibQr && _state.fundsLibQr.ok !== false && _state.fundsLibQr.qr_image_data_uri) {
            const qrAmtVal = _toFiniteOrNull(_state.fundsLibQr.amount_thb ?? _state.fundsLibQr.amount);
            const curVal = _parseFundsAmount(libAmtEl.value);
            const sameAmt = qrAmtVal !== null && Number.isFinite(curVal) && Math.abs(qrAmtVal - curVal) < 0.01;
            qrBtnEl.className = `btn ${sameAmt ? "btn-ghost funds-secondary-cta" : "btn-primary"}`;
          }
        };
      }
      container.querySelectorAll("[data-funds-preset]").forEach((chip) => {
        chip.onclick = () => {
          const add = Number(chip.dataset.fundsPreset || 0);
          const cur = _parseFundsAmount(_state.fundsLibAmount);
          const next = Math.min(2000000, (Number.isFinite(cur) && cur > 0 ? cur : 0) + add);
          _state.fundsLibAmount = String(next);
          paint();
        };
      });

      const generateLibQr = async (forceRefresh = false) => {
        const amt = _parseFundsAmount(_state.fundsLibAmount);
        if (!Number.isFinite(amt) || amt <= 0 || amt > 2000000) {
          toast(t("funds.libAmountInvalid"), "err");
          return;
        }
        _state.fundsLibQrLoading = true;
        paint();
        try {
          const res = await miniappApi.fundsDepositQr({
            broker: "lib",
            amount: amt,
            force_refresh: Boolean(forceRefresh),
          });
          _state.fundsLibQr = res;
        } catch (err) {
          _state.fundsLibQr = {
            ok: false,
            code: (err && err.code) || "ERROR",
            message: (err && err.message) || t("common.actionFailed"),
          };
        } finally {
          _state.fundsLibQrLoading = false;
          paint();
        }
      };

      const libQrBtn = container.querySelector("#funds-lib-qr-btn");
      if (libQrBtn) {
        libQrBtn.onclick = () =>
          runLockedButton(libQrBtn, t("funds.libGeneratingQr"), () => generateLibQr(false), { toast });
      }
      const libQrRegenBtn = container.querySelector("#funds-lib-qr-regen-btn");
      if (libQrRegenBtn) {
        libQrRegenBtn.onclick = () =>
          runLockedButton(libQrRegenBtn, t("funds.libGeneratingQr"), () => generateLibQr(true), { toast });
      }

      // KSS Static QR controls
      const kssQrRefreshBtn = container.querySelector("#funds-kss-qr-refresh-btn");
      if (kssQrRefreshBtn) {
        kssQrRefreshBtn.onclick = () => loadKssStaticQr(true);
      }

      container.querySelectorAll("[data-copy-ref]").forEach((btn) => {
        btn.onclick = () => {
          const which = btn.dataset.copyRef;
          const val = which === "ref1" ? _state.fundsKssQr?.ref1 : _state.fundsKssQr?.ref2;
          const lbl = which === "ref1" ? "REF 1" : "REF 2";
          _copyTextWithFallback(val, lbl, toast);
        };
      });

      const saveQrBtn = container.querySelector("#funds-save-qr-btn");
      if (saveQrBtn) {
        saveQrBtn.onclick = () => {
          const isLib = _state.fundsBroker !== "kss";
          const uri = isLib
            ? _state.fundsLibQr?.qr_image_data_uri
            : _state.fundsKssQr?.qr_image_data_uri;
          const fname = isLib
            ? `liberator-deposit-qr-${Math.round(_parseFundsAmount(_state.fundsLibAmount) || 0)}.png`
            : "kss-credit-balance-deposit-qr.png";
          _saveQrDataUri(uri, fname, toast);
        };
      }

      // Liberator Withdraw controls
      const libBankEl = container.querySelector("#funds-lib-bank");
      if (libBankEl) {
        libBankEl.onchange = () => {
          _state.fundsLibBankId = libBankEl.value;
          _state.fundsWdError = "";
        };
      }
      const libWdAmtEl = container.querySelector("#funds-lib-wd-amount");
      if (libWdAmtEl) {
        libWdAmtEl.oninput = () => {
          _state.fundsLibWdAmount = libWdAmtEl.value;
          _state.fundsWdError = "";
        };
      }
      const libWdAllEl = container.querySelector("#funds-lib-wd-all");
      if (libWdAllEl) {
        libWdAllEl.onchange = () => {
          _state.fundsLibWdAll = Boolean(libWdAllEl.checked);
          _state.fundsWdError = "";
          paint();
        };
      }

      // KSS Withdraw ATS controls
      const kssDateEl = container.querySelector("#funds-kss-date");
      if (kssDateEl) {
        kssDateEl.onchange = () => {
          _state.fundsKssDate = kssDateEl.value;
          _state.fundsWdError = "";
        };
      }
      container.querySelectorAll("[data-kss-amt-mode]").forEach((btn) => {
        btn.onclick = () => {
          const m = btn.dataset.kssAmtMode;
          if (m === "AMT" || m === "ALL" || m === "EE") {
            _state.fundsKssAmtMode = m;
            _state.fundsWdError = "";
            paint();
          }
        };
      });
      const kssWdAmtEl = container.querySelector("#funds-kss-wd-amount");
      if (kssWdAmtEl) {
        kssWdAmtEl.oninput = () => {
          _state.fundsKssWdAmount = kssWdAmtEl.value;
          _state.fundsWdError = "";
        };
      }

      // Shared 2-Step Withdraw Preview + Confirm Sheet
      const wdPreviewBtn = container.querySelector("#funds-wd-preview-btn");
      if (wdPreviewBtn) {
        wdPreviewBtn.onclick = () =>
          runLockedButton(
            wdPreviewBtn,
            t("funds.reviewingWithdraw"),
            async () => {
              const isLib = _state.fundsBroker !== "kss";
              const acctObj = isLib ? _state.fundsData?.accounts?.lib : _state.fundsData?.accounts?.kss;
              const wdMeta = acctObj?.withdraw || {};
              let payload;
              if (isLib) {
                const banks = _normalizeFundsBanks(wdMeta.bank_accounts);
                const bankId = _state.fundsLibBankId || (banks[0] ? banks[0].id : null);
                const wdAll = Boolean(_state.fundsLibWdAll);
                const amt = wdAll ? null : _parseFundsAmount(_state.fundsLibWdAmount);
                if (!wdAll && (!Number.isFinite(amt) || amt <= 0)) {
                  toast(t("funds.wdAmountInvalid"), "err");
                  return;
                }
                payload = {
                  broker: "lib",
                  amount: wdAll ? null : amt,
                  bank_account_id: bankId || null,
                  withdraw_all: wdAll,
                  amt_mode: wdAll ? "ALL" : "AMT",
                };
              } else {
                const dates = _normalizeFundsDates(wdMeta.tran_dates);
                const tranDate = _state.fundsKssDate || (dates[0] ? dates[0].value : null);
                const mode = _state.fundsKssAmtMode || "AMT";
                const amt = mode === "AMT" ? _parseFundsAmount(_state.fundsKssWdAmount) : null;
                if (mode === "AMT" && (!Number.isFinite(amt) || amt <= 0)) {
                  toast(t("funds.wdAmountInvalid"), "err");
                  return;
                }
                payload = {
                  broker: "kss",
                  amount: amt,
                  amt_mode: mode,
                  tran_date: tranDate || null,
                };
              }

              _state.fundsWdError = "";
              const prev = await miniappApi.fundsWithdrawPreview(payload);
              if (!prev || prev.ok === false) {
                const codePart = prev?.code || prev?.error_code ? `[${prev.code || prev.error_code}] ` : "";
                _state.fundsWdError = `${codePart}${prev?.message || prev?.error || t("common.actionFailed")}`;
                paint();
                toast(_state.fundsWdError, "err");
                return;
              }

              _state.fundsIdemKey = newIdempotencyKey();
              const isDry = Boolean(
                prev.dry_run !== undefined
                  ? prev.dry_run
                  : prev.dry_run_mode !== undefined
                    ? prev.dry_run_mode
                    : _state.fundsData?.dry_run_mode !== undefined
                      ? _state.fundsData.dry_run_mode
                      : dryRun
              );
              const acctMask = prev.account_no_masked || acctObj?.account_no_masked || "";
              const baseAcctLabel =
                prev.account_label ||
                (isLib ? "Liberator · Cash Balance" : "Krungsri · Credit Balance");
              const acctText =
                acctMask && !baseAcctLabel.includes(acctMask)
                  ? `${baseAcctLabel} (${acctMask})`
                  : baseAcctLabel;
              const resolvedAmt = _toFiniteOrNull(prev.amount_thb ?? prev.resolved_amount_thb ?? prev.amount ?? payload.amount);
              const modeLabel =
                payload.broker === "kss"
                  ? payload.amt_mode === "ALL"
                    ? t("funds.modeAll")
                    : payload.amt_mode === "EE"
                      ? t("funds.modeEe")
                      : t("funds.modeAmt")
                  : payload.withdraw_all
                    ? t("funds.withdrawAll")
                    : t("funds.modeAmt");
              const amountDisplay =
                resolvedAmt !== null ? `฿${fmtMoney(resolvedAmt)}` : modeLabel;
              const libBanks = _normalizeFundsBanks(wdMeta.bank_accounts);
              const selBank = libBanks.find((b) => b.id === payload.bank_account_id);
              const bankDisplay =
                prev.bank_display ||
                prev.bank_label ||
                (isLib ? selBank?.label : wdMeta.bank_display) ||
                "—";
              const effDateDisplay =
                prev.effective_date ||
                prev.tran_date ||
                payload.tran_date ||
                wdMeta.effective_date ||
                "—";
              const cashBal = _toFiniteOrNull(wdMeta.cash_balance_thb);
              const marginWarnStr =
                typeof prev.margin_interest_warning === "string" ? prev.margin_interest_warning.trim() : "";
              const marginWarn = Boolean(
                prev.margin_interest_warning ||
                  prev.above_cash_balance ||
                  (!isLib &&
                    ((payload.amt_mode === "EE" && (cashBal === null || _toFiniteOrNull(wdMeta.withdrawable_ee_thb) > cashBal)) ||
                      (resolvedAmt !== null && cashBal !== null && resolvedAmt > cashBal)))
              );
              const pinRequired = Boolean(prev.pin_required ?? wdMeta.pin_required);
              const warningsList = Array.isArray(prev.warnings)
                ? prev.warnings
                    .map((w) => String(w || "").trim())
                    .filter((w) => w && w !== marginWarnStr)
                : [];

              confirmSheet({
                title: t("funds.confirmTitle"),
                renderBody: (bodyEl) => {
                  bodyEl.innerHTML = `
                    <div class="funds-confirm-body">
                      ${isDry ? `<div class="funds-banner funds-banner-warn" style="padding:7px 10px"><div class="funds-banner-head"><span class="pill pill-amber">${esc(t("funds.modeDry"))}</span> <span>${esc(t("funds.confirmDryBadge"))}</span></div></div>` : ""}
                      <div class="funds-confirm-kv">
                        <div class="funds-confirm-row"><span>${esc(t("funds.confirmAccount"))}</span><strong>${esc(acctText)}</strong></div>
                        <div class="funds-confirm-row"><span>${esc(t("funds.confirmMode"))}</span><strong>${esc(modeLabel)}</strong></div>
                        <div class="funds-confirm-row"><span>${esc(t("funds.confirmAmount"))}</span><strong class="tabular-nums">${esc(amountDisplay)}</strong></div>
                        <div class="funds-confirm-row"><span>${esc(t("funds.confirmBank"))}</span><strong class="tabular-nums">${esc(bankDisplay)}</strong></div>
                        <div class="funds-confirm-row"><span>${esc(t("funds.confirmDate"))}</span><strong class="tabular-nums">${esc(effDateDisplay)}</strong></div>
                      </div>
                      ${marginWarn ? `<div class="funds-banner funds-banner-warn"><div class="funds-banner-head">${svgIcon("alert", 14)} <span>${esc(t("funds.marginInterestWarn"))}</span></div></div>` : ""}
                      ${warningsList.map((w) => `<div class="funds-banner funds-banner-warn"><div class="funds-banner-body">${esc(String(w))}</div></div>`).join("")}
                      ${pinRequired ? `<div class="muted" style="font-size:11.5px">${svgIcon("shield", 13)} ${esc(t("funds.confirmPinNote"))}</div>` : ""}
                    </div>
                  `;
                },
                confirmLabel: isDry ? t("funds.confirmBtnDry") : t("funds.confirmBtnLive"),
                danger: !isDry,
                busyTitle: t("funds.confirmBusyTitle"),
                busyNote: t("funds.confirmBusyNote"),
                onConfirm: async () => {
                  const res = await miniappApi.fundsWithdrawExecute({
                    ...payload,
                    confirm: true,
                    idempotency_key: _state.fundsIdemKey,
                  });
                  const resDry = Boolean(res?.dry_run ?? res?.dry_run_mode ?? isDry);
                  if (!res || res.ok === false) {
                    return {
                      ok: false,
                      kind: "err",
                      title: t("funds.execFailTitle"),
                      detail: res?.message || res?.error || res?.code || t("common.actionFailed"),
                      closeLabel: pickLang("ปิด", "Close"),
                    };
                  }
                  _state.fundsIdemKey = newIdempotencyKey();
                  markPortfolioStale();
                  loadFundsStatus(true, { silent: true }).catch(() => {});
                  const refId = res.reference_no || res.reference_id || res.ref_no || res.confirmation_id || "—";
                  const resStatus = res.status || (resDry ? "DRY_RUN" : "SUBMITTED");
                  return {
                    ok: true,
                    dryRun: resDry,
                    title: resDry ? t("funds.execDryTitle") : t("funds.execOkTitle"),
                    detail: res.idempotent_replay
                      ? t("funds.execReplayNote")
                      : (res.message || res.detail || `${acctText} · ${amountDisplay}`),
                    details: [
                      { label: t("funds.confirmAccount"), value: acctText },
                      { label: t("funds.confirmAmount"), value: `${amountDisplay} (${modeLabel})` },
                      { label: t("funds.confirmBank"), value: bankDisplay },
                      { label: t("funds.confirmDate"), value: effDateDisplay },
                      { label: t("funds.execRef"), value: String(refId) },
                      { label: t("funds.execStatus"), value: String(resStatus) },
                    ],
                    closeLabel: pickLang("ปิด", "Close"),
                  };
                },
              });
            },
            { toast }
          );
      }
    }

    const rbFetchBtn = container.querySelector("#tr-runbook-fetch-btn");
    if (rbFetchBtn) {
      rbFetchBtn.onclick = () =>
        runLockedButton(rbFetchBtn, "⏳ กำลังโหลด...", loadRunbookPreview, { toast });
    }
    const rbRefreshBtn = container.querySelector("#tr-runbook-refresh-btn");
    if (rbRefreshBtn) {
      rbRefreshBtn.onclick = () =>
        runLockedButton(rbRefreshBtn, "⏳...", loadRunbookPreview, { toast });
    }
    const rbCloseBtn = container.querySelector("#tr-runbook-close-btn");
    if (rbCloseBtn) {
      rbCloseBtn.onclick = () => {
        _state.runbookOpen = false;
        paint();
      };
    }
    const rbAllowStaleEl = container.querySelector("#tr-runbook-allow-stale");
    if (rbAllowStaleEl) {
      rbAllowStaleEl.onchange = () => {
        _state.runbookAllowStale = Boolean(rbAllowStaleEl.checked);
        paint();
      };
    }
    container.querySelectorAll("[data-rb-sym]").forEach((cb) => {
      cb.onchange = () => {
        const sym = cb.dataset.rbSym;
        _state.runbookSelected[sym] = Boolean(cb.checked);
        paint();
      };
    });
    const rbGotoNego = container.querySelector("#tr-runbook-goto-nego");
    if (rbGotoNego) rbGotoNego.onclick = () => navigate("nego");

    const rbSubmitBtn = container.querySelector("#tr-runbook-submit-btn");
    if (rbSubmitBtn) {
      rbSubmitBtn.onclick = () => {
        const d = _state.runbookData;
        if (!d) return;
        const chosen = (d.items || []).filter(
          (it) =>
            (it.guard_status === "READY" || it.guard_status === "ADJUSTED_VOL") &&
            _state.runbookSelected[it.symbol] !== false
        );
        if (chosen.length === 0) return toast("กรุณาเลือกอย่างน้อย 1 รายการ", "err");
        const isDry = Boolean(d.dry_run);
        const syms = chosen.map((it) => it.symbol);
        const summary = chosen
          .map((it) => `${it.symbol} ${it.action} ${fmtInt(it.net_send_vol)} (${String(it.broker || "").toUpperCase()})`)
          .join(", ");
        const rbSummary = `${summary} · ${formatRunbookMarketPhase(d.market_phase, d.holiday_name)} · ${isDry ? "🧪 โหมด DRY-RUN" : "🔴 โหมด LIVE AUTOTRADE"}`;
        confirmSheet({
          title: `ยืนยัน Runbook Exit (${chosen.length} เทรด)?`,
          renderBody: (bodyEl) => {
            bodyEl.innerHTML = `<div style="display:flex;flex-direction:column;gap:8px"><div>${esc(rbSummary)}</div>${renderPreSubmitQuoteStrip(_state)}</div>`;
          },
          confirmLabel: isDry ? "ยืนยัน (DRY-RUN)" : "ยืนยันส่ง Exit",
          danger: !isDry,
          busyTitle: "⏳ กำลังส่งข้อมูลเข้าคิว Runbook Exit...",
          onConfirm: async () => {
            const res = await miniappApi.submitRunbookExits({
              allow_stale: Boolean(_state.runbookAllowStale),
              symbols: syms,
            });
            markPortfolioStale();
            if (_state.runbookData && res.schedule) {
              _state.runbookData = { ..._state.runbookData, schedule: res.schedule };
            }
            paint();
            return {
              ok: true,
              dryRun: isDry,
              title:
                res.mode === "SCHEDULED"
                  ? "🗓️ ตั้งคิว Runbook Auto-Exit แล้ว"
                  : "✅ ดำเนินการ Runbook Exit แล้ว",
              detail: res.message || `โหมด ${res.mode}`,
              details: [
                { label: "โหมด", value: res.mode || "—" },
                { label: "เวลาสุ่มยิง", value: res.scheduled_time || "ทันที" },
                { label: "รายการ", value: summary },
              ],
              ctas: [
                { label: "📅 ไปดู Schedule", primary: true, onClick: () => navigate("nego") },
                { label: "📋 ไปดู Orders", onClick: () => navigate("orders") },
              ],
              closeLabel: "ปิด",
            };
          },
        });
      };
    }
    // Suggest Entry Primary Card & Modal Handlers
    const powerRefreshBtn = container.querySelector("#tr-power-refresh-btn");
    if (powerRefreshBtn) {
      powerRefreshBtn.onclick = () =>
        runLockedButton(
          powerRefreshBtn,
          "⏳",
          async () => {
            _state.powerRefreshing = true;
            paint();
            try {
              const res = await miniappApi.getPortfolio("all");
              setLatestPortfolioData(res);
              await loadHubSummary();
              toast("🔄 อัปเดตค่า EE และ Cash Balance แล้ว", "ok");
            } catch (err) {
              toast(`❌ ${(err && err.message) || "ดึงข้อมูลพอร์ตไม่สำเร็จ"}`, "err");
            } finally {
              _state.powerRefreshing = false;
              paint();
            }
          },
          { toast }
        );
    }
    const seBudgetEl = container.querySelector("#se-budget-input");
    if (seBudgetEl) {
      seBudgetEl.oninput = () => {
        _state.seBudgetInput = seBudgetEl.value;
        _state.seBudgetDirty = true;
        const val = Number(seBudgetEl.value);
        if (Number.isFinite(val) && val >= 1000) {
          const p = resolveTradeAccountPower(_state, val);
          const lotsEl = container.querySelector("#tr-long-max-lots");
          if (lotsEl && p.long.available && p.long.max_lots !== null) {
            lotsEl.textContent = fmtMaxLots(p.long.max_lots);
            lotsEl.className = p.long.max_lots === 0 ? "txt-amber" : "txt-sky";
          }
          const shortLotsEl = container.querySelector("#tr-short-max-lots");
          if (shortLotsEl && p.short.available && p.short.max_lots !== null) {
            shortLotsEl.textContent = fmtMaxLots(p.short.max_lots);
            shortLotsEl.className = p.short.max_lots === 0 || (p.short.excess_equity !== null && p.short.excess_equity <= 0) ? "txt-amber" : "txt-sky";
            const safeNoteEl = container.querySelector("#tr-short-safe-note");
            if (safeNoteEl) safeNoteEl.textContent = p.short.safe_max_lots !== null ? fmtSafeLots(p.short.safe_max_lots, { withIm: true }) : "";
          }
        }
      };
    }
    const applyAndSaveSlotBudget = async (rawVal, { useRecommended = false } = {}) => {
      const val = Number(rawVal);
      if (!useRecommended && (!Number.isFinite(val) || val < 1000)) return;
      if (Number.isFinite(val) && val >= 1000) {
        _state.seBudgetInput = String(val);
      }
      _state.seBudgetDirty = false;
      _state.targetValueDirty = false;
      if (Number.isFinite(val) && val >= 1000) syncBudgetFromBase(val);
      paint();
      try {
        const res = await miniappApi.saveSuggestEntryConfig(
          Number.isFinite(val) && val >= 1000 ? val : null,
          useRecommended
        );
        const savedVal = Math.round(Number(res.budget_per_slot_thb || val));
        _state.seBudgetInput = String(savedVal);
        syncBudgetFromBase(savedVal);
        toast(
          useRecommended
            ? `✨ ตั้งงบแนะนำ ฿${fmtInt(_state.seBudgetInput)}/เทรด แล้ว`
            : `💾 ตั้งงบต่อเทรด ฿${fmtInt(_state.seBudgetInput)} แล้ว`,
          "ok"
        );
        await loadHubSummary();
      } catch (err) {
        toast(`❌ ${(err && err.message) || "บันทึกงบไม่สำเร็จ"}`, "err");
      }
    };
    const seApplyRecBtn = container.querySelector("#se-apply-recommend-btn");
    if (seApplyRecBtn) {
      seApplyRecBtn.onclick = () => applyAndSaveSlotBudget(seApplyRecBtn.dataset.applyRec, { useRecommended: true });
    }
    const seBudgetSaveBtn = container.querySelector("#se-budget-save-btn");
    if (seBudgetSaveBtn) {
      seBudgetSaveBtn.onclick = () =>
        runLockedButton(
          seBudgetSaveBtn,
          "⏳",
          async () => {
            const val = Number(container.querySelector("#se-budget-input")?.value || _state.seBudgetInput);
            if (!Number.isFinite(val) || val < 1000) {
              return toast("งบต่อ 1 เทรดต้อง ≥ 1,000 บาท", "err");
            }
            const res = await miniappApi.saveSuggestEntryConfig(val);
            const savedVal = Math.round(Number(res.budget_per_slot_thb || val));
            _state.seBudgetInput = String(savedVal);
            _state.seBudgetDirty = false;
            _state.quickBudgetDirty = false;
            _state.targetValueDirty = false;
            syncBudgetFromBase(savedVal);
            toast(`💾 บันทึกงบต่อเทรด ฿${fmtInt(_state.seBudgetInput)} แล้ว`, "ok");
            await loadHubSummary();
          },
          { toast }
        );
    }
    const sePollBtn = container.querySelector("#tr-suggest-poll-btn");
    if (sePollBtn) {
      sePollBtn.onclick = () => runSuggestPoll({ openModal: true });
    }
    const closeSuggestModal = () => {
      stopSuggestStream();
      _state.seModalOpen = false;
      _state.seSubmitResult = null;
      paint();
    };
    const seCloseBtn = container.querySelector("#se-modal-close");
    if (seCloseBtn) seCloseBtn.onclick = closeSuggestModal;
    const seCloseFootBtn = container.querySelector("#se-modal-close-foot");
    if (seCloseFootBtn) seCloseFootBtn.onclick = closeSuggestModal;
    const seResCloseBtn = container.querySelector("#se-res-close");
    if (seResCloseBtn) seResCloseBtn.onclick = closeSuggestModal;
    const seBackdrop = container.querySelector("#se-poll-backdrop");
    if (seBackdrop) {
      seBackdrop.onclick = (e) => {
        if (e.target === seBackdrop && !_state.seSubmitting) closeSuggestModal();
      };
    }
    const seLiveToggle = container.querySelector("#se-live-toggle");
    if (seLiveToggle) {
      seLiveToggle.onclick = () => {
        _state.seLiveEnabled = !_state.seLiveEnabled;
        if (_state.seLiveEnabled) {
          paint();
          startSuggestStream();
        } else {
          stopSuggestStream();
          paint();
        }
      };
    }
    const seRepollBtn = container.querySelector("#se-modal-repoll");
    if (seRepollBtn) {
      seRepollBtn.onclick = () => runSuggestPoll({ openModal: true });
    }
    container.querySelectorAll("[data-se-filter]").forEach((btn) => {
      btn.onclick = () => {
        _state.seFilter = btn.dataset.seFilter || "all";
        paint();
      };
    });
    const seOverrideEl = container.querySelector("#se-override-quota");
    if (seOverrideEl) {
      seOverrideEl.onchange = () => {
        _state.seOverrideQuota = Boolean(seOverrideEl.checked);
        runSuggestPoll({ openModal: true });
      };
    }
    const seAllowStaleEl = container.querySelector("#se-allow-stale");
    if (seAllowStaleEl) {
      seAllowStaleEl.onchange = () => {
        _state.seAllowStale = Boolean(seAllowStaleEl.checked);
        runSuggestPoll({ openModal: true });
      };
    }
    container.querySelectorAll("[data-se-chk]").forEach((cb) => {
      cb.onchange = () => {
        const key = cb.dataset.seChk;
        const prev = _state.seSelected[key] || { checked: false, price_mode: "lure" };
        _state.seSelected[key] = { ...prev, checked: Boolean(cb.checked) };
        paint();
      };
    });
    container.querySelectorAll("[data-se-pmode]").forEach((btn) => {
      btn.onclick = () => {
        const key = btn.dataset.sePmode;
        const val = btn.dataset.val === "match" ? "match" : "lure";
        const prev = _state.seSelected[key] || { checked: false, price_mode: "lure" };
        _state.seSelected[key] = { ...prev, price_mode: val };
        paint();
      };
    });
    const seGotoOrdersBtn = container.querySelector("#se-goto-orders");
    if (seGotoOrdersBtn) {
      seGotoOrdersBtn.onclick = () => {
        closeSuggestModal();
        navigate("orders");
      };
    }
    const seSubmitBtn = container.querySelector("#se-modal-submit-btn");
    if (seSubmitBtn) {
      seSubmitBtn.onclick = () =>
        runLockedButton(
          seSubmitBtn,
          "⏳ กำลังส่ง...",
          async () => {
            const items = Object.entries(_state.seSelected)
              .filter(([, v]) => v && v.checked)
              .map(([key, v]) => {
                const idx = key.indexOf(":");
                return {
                  side: key.slice(0, idx),
                  symbol: key.slice(idx + 1),
                  price_mode: v.price_mode || "lure",
                };
              });
            if (items.length === 0) return toast("กรุณาเลือกหุ้นอย่างน้อย 1 ตัว", "err");
            stopSuggestStream();
            _state.seSubmitting = true;
            paint();
            try {
              const res = await miniappApi.submitSuggestEntry({
                items,
                allow_stale: Boolean(_state.seAllowStale),
                override_hold_cash: Boolean(_state.seOverrideQuota),
                override_quota: Boolean(_state.seOverrideQuota),
              });
              _state.seSubmitResult = res;
              _state.seSelected = {};
              markPortfolioStale();
              await loadHubSummary();
            } finally {
              _state.seSubmitting = false;
              paint();
            }
          },
          { toast }
        );
    }
  };

  const shouldAutoOpenSuggest = Boolean(params && params.open === "suggest_entry");
  if (shouldAutoOpenSuggest && params) {
    params.open = "";
    params._consumePrefill = false;
  }

  paint();
  loadHubSummary().then(() => {
    if (shouldAutoOpenSuggest && isCurrent() && container.isConnected) {
      runSuggestPoll({ openModal: true });
    }
  });
  if (_state.manualAdvOpen && _state.subtab === "sbl" && _state.sblAction === "return" && !_state.sblLotsLoaded && !_state.sblLotsLoading && !_state.sblLotsAttempted) {
    fetchSblLots(false);
  } else if (_state.manualAdvOpen && _state.subtab === "funds") {
    ensureFundsLoaded();
  }
}
