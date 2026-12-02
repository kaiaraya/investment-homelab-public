import { miniappApi } from "../api.js";
import { pickLang, t } from "../i18n.js";
import { svgIcon } from "../icons.js";
import {
  esc,
  fmtInt,
  fmtMoney,
  fmtSignedPct,
  formatBkkDateTime,
  renderErrorRetryCard,
  renderSignedMoney,
  runLockedButton,
} from "../utils.js";

let _state = {
  brokerFilter: "all",
  typeFilter: "all",
  summaryExpanded: false,
  expandedRowKey: null,
  data: null,
  eodHistory: null,
  chartMode: "nav",
  chartRange: "1M",
  chartSelectedIdx: null,
  loading: false,
  error: "",
  stale: false,
  lastUpdatedAt: "",
  lastUpdatedMs: 0,
};

function _nowTimeBkk() {
  return formatBkkDateTime(new Date());
}

export function markPortfolioStale() {
  _state.stale = true;
}

export function getLatestPortfolioEquity() {
  const sum = _state.data && _state.data.summary;
  if (!sum || sum.total_net_equity === null || sum.total_net_equity === undefined) return null;
  const val = Number(sum.total_net_equity);
  if (!Number.isFinite(val)) return null;
  return {
    net_equity_thb: val,
    partial: Boolean(sum.partial),
    as_of: _state.lastUpdatedAt || null,
  };
}

export function getLatestPortfolioAccounts() {
  if (!_state.data) return null;
  return {
    accounts: Array.isArray(_state.data.accounts) ? _state.data.accounts : [],
    brokers: _state.data.brokers || {},
    as_of: _state.lastUpdatedAt || null,
  };
}

export function setLatestPortfolioData(data) {
  if (!data || typeof data !== "object") return;
  _state.data = data;
  _state.stale = false;
  _state.lastUpdatedMs = Date.now();
  _state.lastUpdatedAt = formatBkkDateTime(_state.lastUpdatedMs);
}

function resolvePortAccount(broker, ptype, activeKssAcct, rowAccountNo = null, rowAccountType = null, kssAccounts = []) {
  const b = String(broker || "kss").toLowerCase();
  if (b === "lib") return "cash";
  if (ptype === "SHORT" || ptype === "BORROWED") return "margin";
  const rType = String(rowAccountType || "").toUpperCase();
  if (rType.includes("CASH")) return "cash";
  if (rType.includes("CREDIT") || rType.includes("MARGIN")) return "margin";
  const acctNo = String(rowAccountNo || activeKssAcct || "").trim();
  const matched = (Array.isArray(kssAccounts) ? kssAccounts : []).find((a) => String(a.account_no || "").trim() === acctNo);
  if (matched) {
    const lbl = String(matched.label || matched.account_type || "").toLowerCase();
    if (lbl.includes("cash")) return "cash";
    if (lbl.includes("margin") || lbl.includes("credit")) return "margin";
  }
  return "margin";
}

function collectAllRows(d) {
  const brokers = (d && d.brokers) || {};
  const accounts = Array.isArray(d && d.accounts) ? d.accounts : [];
  const rows = [];
  if (accounts.length > 0) {
    const seen = new Set();
    for (const acc of accounts) {
      if (!acc || !acc.available) continue;
      for (const r of acc.rows || []) {
        const key = `${r.broker || acc.broker}:${acc.account_no || r.account_no || ""}:${r.position_type || "LONG"}:${r.symbol || ""}`;
        if (seen.has(key)) continue;
        seen.add(key);
        rows.push({
          ...r,
          broker: r.broker || acc.broker,
          account_no: r.account_no || acc.account_no || null,
          account_type: r.account_type || acc.account_type || null,
        });
      }
    }
    const kssBook = brokers.kss;
    if (kssBook && kssBook.available) {
      for (const r of kssBook.borrowed || []) {
        rows.push({ ...r, broker: r.broker || "kss", position_type: "BORROWED" });
      }
    }
    return rows;
  }
  for (const key of ["kss", "lib"]) {
    const b = brokers[key];
    if (!b || !b.available) continue;
    for (const r of b.rows || []) {
      rows.push({ ...r, broker: r.broker || key, account_no: b.account_no || null });
    }
    for (const r of b.borrowed || []) {
      rows.push({ ...r, broker: r.broker || key, position_type: "BORROWED" });
    }
  }
  return rows;
}

function computeBookNetEquity(book) {
  if (!book || !book.available) return null;
  if (book.net_equity !== null && book.net_equity !== undefined && !Number.isNaN(Number(book.net_equity))) {
    return Number(book.net_equity);
  }
  if (book.cash_balance === null || book.cash_balance === undefined || Number.isNaN(Number(book.cash_balance))) {
    return null;
  }
  let longMv = 0;
  let shortLiab = 0;
  for (const r of book.rows || []) {
    const pt = String(r.position_type || "LONG").toUpperCase();
    if (pt === "BORROWED") continue;
    let mv = r.market_value !== null && r.market_value !== undefined ? Number(r.market_value) : null;
    if (mv === null || Number.isNaN(mv)) {
      const vol = Number(r.volume || 0);
      const last = Number(r.last || 0);
      if (vol > 0 && last > 0) mv = vol * last;
      else mv = null;
    }
    if (mv === null || Number.isNaN(mv)) continue;
    if (pt === "SHORT") shortLiab += Math.abs(mv);
    else longMv += mv;
  }
  return Number(book.cash_balance) + longMv - shortLiab;
}

function resolveTotalNetEquity(d) {
  const sum = (d && d.summary) || {};
  if (sum.partial || sum.aggregate_available === false) {
    return null;
  }
  if (sum.total_net_equity !== null && sum.total_net_equity !== undefined && !Number.isNaN(Number(sum.total_net_equity))) {
    return Number(sum.total_net_equity);
  }
  const accounts = Array.isArray(d && d.accounts) && d.accounts.length ? d.accounts : null;
  const source = accounts
    ? accounts.filter((a) => a && a.selected_in_routing !== false && a.key !== "bbl_cash" && a.broker !== "bbl")
    : Object.values((d && d.brokers) || {});
  let total = 0;
  let hasAny = false;
  for (const b of source) {
    const eq = computeBookNetEquity(b);
    if (eq !== null) {
      total += eq;
      hasAny = true;
    }
  }
  return hasAny ? total : null;
}

function resolveOfflineBrokers(d) {
  const sum = (d && d.summary) || {};
  if (Array.isArray(sum.offline_brokers) && sum.offline_brokers.length) {
    return sum.offline_brokers;
  }
  const out = [];
  const seen = new Set();
  const accounts = Array.isArray(d && d.accounts) ? d.accounts : [];
  for (const a of accounts) {
    if (!a || a.selected_in_routing === false || a.key === "bbl_cash" || a.broker === "bbl") continue;
    if (a.available) continue;
    const key = String(a.key || a.broker || "");
    if (seen.has(key)) continue;
    seen.add(key);
    out.push({
      key,
      broker: String(a.broker || "").toLowerCase(),
      label: a.label || (a.broker === "kss" ? "Krungsri (KSS)" : "Liberator"),
      state: a.state || "DAEMON_DOWN",
    });
  }
  if (!out.length) {
    const brokers = (d && d.brokers) || {};
    for (const slug of ["kss", "lib"]) {
      const bk = brokers[slug];
      if (bk && !bk.available) {
        out.push({
          key: slug,
          broker: slug,
          label: slug === "kss" ? "Krungsri (KSS)" : "Liberator",
          state: bk.state || "DAEMON_DOWN",
        });
      }
    }
  }
  return out;
}

function calcRowPnlThb(row, ptype) {
  if (row.unrealized_pnl !== null && row.unrealized_pnl !== undefined && !Number.isNaN(Number(row.unrealized_pnl))) {
    return Number(row.unrealized_pnl);
  }
  const vol = Number(row.volume || 0);
  const cost = Number(row.cost || 0);
  const last = Number(row.last || 0);
  if (ptype === "BORROWED" || vol <= 0 || cost <= 0 || last <= 0) return null;
  return (ptype === "SHORT" ? cost - last : last - cost) * vol;
}

function calcAggregatePnlPct(allRows, totalPnl) {
  if (totalPnl === null || totalPnl === undefined || Number.isNaN(Number(totalPnl))) return null;
  let totalCost = 0;
  for (const r of allRows) {
    const ptype = String(r.position_type || "LONG").toUpperCase();
    const vol = Number(r.volume || 0);
    const cost = Number(r.cost || 0);
    if (ptype !== "BORROWED" && vol > 0 && cost > 0) {
      totalCost += Math.abs(vol * cost);
    }
  }
  return totalCost > 0 ? (Number(totalPnl) / totalCost) * 100 : null;
}

function formatAccountTypeLabel(accountType) {
  const raw = String(accountType || "").trim().toUpperCase();
  if (raw === "CREDIT_BALANCE" || raw === "MARGIN") return "MARGIN";
  if (raw === "CASH_BALANCE" || raw === "CASH") return "CASH";
  if (raw === "BANK_SAVINGS" || raw === "BANK") return "RESERVE";
  return raw || "OK";
}

function _formatBrokerTileHeading(key, book) {
  const isReserveKey = key === "bbl" || key === "bbl_cash";
  const reserveName = pickLang("เงินสำรองสภาพคล่อง", "Cash Reserve");
  const shortName =
    key === "lib" || key === "lib_cash"
      ? "LIB"
      : isReserveKey
        ? reserveName
        : "KSS";
  const rawLabel = (book && book.label) || shortName;
  const cleanedLabel = isReserveKey && /bangkok\s*bank|\bbbl\b/i.test(rawLabel) ? reserveName : rawLabel;
  const acctType = formatAccountTypeLabel(book && book.account_type);
  const acctTitle = acctType === "MARGIN" ? "Margin" : acctType === "CASH" ? "Cash" : acctType;
  const hasTypeInLabel = /cash|margin|reserve|สภาพคล่อง/i.test(cleanedLabel);
  const base = isReserveKey || hasTypeInLabel || !book?.account_type ? cleanedLabel : `${cleanedLabel} · ${acctTitle}`;
  return book && book.account_no ? `${base} (${book.account_no})` : base;
}

function renderBrokerBreakdownTile(key, book) {
  const heading = _formatBrokerTileHeading(key, book);
  const roles = Array.isArray(book && book.routing_roles) ? book.routing_roles : [];
  const isReserve = roles.includes("LIQUIDITY_RESERVE") || book?.account_type === "BANK_SAVINGS";
  const roleBadge = isReserve
    ? `<span class="pill pill-sky">${esc(pickLang("สำรอง 10%", "10% Reserve"))}</span>`
    : book && book.selected_in_routing === false
      ? `<span class="pill pill-muted">${esc(t("port.notSelected"))}</span>`
      : roles.length
        ? `<span class="pill pill-sky">${esc(roles.join("/"))}</span>`
        : "";
  if (!book || !book.available) {
    return `
      <div class="port-brk-box">
        <div class="card-head">
          <strong>${esc(heading)}</strong>
          <span class="pill pill-red">${esc(t("brokers.offline"))}</span>
        </div>
        <div class="muted" style="font-size:11.5px">${esc((book && book.error) || t("port.sessionDown"))}</div>
        <button class="chip-btn" data-jump-brokers="1" type="button" style="min-height:36px;margin-top:4px">${svgIcon("key", 13)} ${esc(t("brokers.login"))}</button>
      </div>
    `;
  }
  const acctLabel = formatAccountTypeLabel(book.account_type);
  const netEq = computeBookNetEquity(book);
  const isCachedBook = Boolean(book.stale_cached);
  const isSessionDropBook = Boolean(book.session_expired);
  const cachedPillTxt = isSessionDropBook
    ? "CACHED"
    : pickLang("ปิดตลาดล่าสุด", "Cached EOD");
  return `
    <div class="port-brk-box">
      <div class="card-head">
        <strong>${esc(heading)}</strong>
        <div class="field-row" style="gap:4px">
          ${roleBadge}
          ${isCachedBook ? `<span class="pill pill-amber">${esc(cachedPillTxt)}</span>` : ""}
          <span class="pill pill-green">${esc(acctLabel)}</span>
        </div>
      </div>
      <div class="field-row" style="justify-content:space-between;gap:8px;font-size:11.5px">
        <span>${esc(t("port.netEquity"))}: <strong style="color:var(--text)">฿${fmtMoney(netEq)}</strong></span>
        <span class="muted">${esc(t("port.cash"))}: ฿${fmtMoney(book.cash_balance)}</span>
      </div>
      ${isReserve ? "" : `<div class="muted" style="font-size:11px">${esc(t("port.line"))}: ฿${fmtMoney(book.line_available)}</div>`}
    </div>
  `;
}

function renderIntegratedSummary(d, allRows) {
  const sum = d.summary || {};
  const sbl = d.sbl || {};
  const brokers = d.brokers || {};
  const offlineList = resolveOfflineBrokers(d);
  const availableCount = Number(sum.available_count ?? Object.values(brokers).filter((b) => b && b.available).length);
  const isUnavailable = Boolean(sum.partial) || sum.aggregate_available === false || offlineList.length > 0 || availableCount === 0;
  const netEquityVal = isUnavailable ? null : resolveTotalNetEquity(d);
  const selectedLabels = Array.isArray(sum.selected_account_labels) ? sum.selected_account_labels : [];
  const pnl = renderSignedMoney(sum.total_unrealized_pnl);
  const aggPct = calcAggregatePnlPct(allRows, sum.total_unrealized_pnl);
  const sblRawSource = String(sbl.source || "unavailable").toUpperCase();
  const sblSource = sblRawSource === "CACHE" ? "CACHED" : sblRawSource;
  const sblCount = Array.isArray(sbl.lots) ? sbl.lots.length : Number(sbl.lots || 0);
  const sblLotsTag = Number.isFinite(sblCount) && sblCount > 0 ? ` · ${fmtInt(sblCount)} lot` : "";
  const sblPillCls =
    sblRawSource === "LIVE" ? "pill-green" : sblRawSource === "CACHE" || sblRawSource === "CACHED" ? "pill-amber" : "pill-muted";

  const activeKss = (brokers.kss && brokers.kss.account_no) || d.kss_active_account || "";
  const kssAccts = Array.isArray(d.kss_accounts) ? d.kss_accounts : [];
  const sblActiveCount = allRows.filter((r) => {
    const t = String(r.position_type || "").toUpperCase();
    return Number(r.borrow_qty || 0) > 0 || t === "SHORT" || t === "BORROWED";
  }).length;
  const breakdownBooks =
    Array.isArray(d.accounts) && d.accounts.length
      ? d.accounts.map((a) => [a.key || a.broker, a])
      : [
          ["kss", brokers.kss],
          ["lib", brokers.lib],
        ];

  const headerDateTime = formatBkkDateTime(_state.lastUpdatedMs || Date.now());
  const sessionExpList = Array.isArray(sum.session_expired_brokers) ? sum.session_expired_brokers : [];
  const isSessionExpiredCached = Boolean(sum.session_expired && sessionExpList.length > 0);
  const isOffHoursCached = Boolean(sum.off_hours_cached || (sum.stale_cached && !isSessionExpiredCached));
  const cachedShortTs = sum.cached_as_of ? String(sum.cached_as_of).replace("T", " ").slice(0, 16) : "";
  const expSlugs = Array.from(new Set(sessionExpList.map((x) => String(x.broker || "").toLowerCase()).filter(Boolean)));
  const expNames = expSlugs.map((s) => s.toUpperCase()).join(" + ");
  const tsSuffix = cachedShortTs ? ` · ${pickLang(`ข้อมูล ณ ${cachedShortTs}`, `As of ${cachedShortTs}`)}` : "";

  const sessionDropBannerHtml = isSessionExpiredCached
    ? `<div class="session-drop-banner" id="port-session-drop-banner" role="alert">
         <div class="session-drop-banner-main">
           ${svgIcon("alert", 16)}
           <div class="session-drop-banner-copy">
             <div class="session-drop-banner-title">${esc(t("port.sessionDropBannerTitle", { brokers: expNames }))}</div>
             <div class="session-drop-banner-desc">${esc(t("port.sessionDropBannerDesc", { ts: tsSuffix }))}</div>
           </div>
         </div>
         <div class="session-drop-banner-actions">
           ${expSlugs
             .map(
               (slug) =>
                 `<button class="btn btn-amber session-drop-reconnect-btn" data-smart-reconnect="${esc(slug)}" type="button">${svgIcon("refresh", 14)} ${esc(t("brokers.reconnectBroker", { broker: slug.toUpperCase() }))}</button>`
             )
             .join("")}
         </div>
       </div>`
    : "";

  const offHoursCacheBannerHtml = isOffHoursCached
    ? `<div class="port-in-transit-row" id="port-offhours-cache-banner" style="margin-top:6px">${svgIcon("schedule", 13)} <span>${esc(
        pickLang(
          `ข้อมูลปิดตลาดล่าสุด${cachedShortTs ? ` (${cachedShortTs})` : ""} · โบรกเกอร์ปิดปรับปรุงนอกเวลาตลาด`,
          `Cached EOD Snapshot${cachedShortTs ? ` (${cachedShortTs})` : ""} · Broker off-hours maintenance`
        )
      )}</span></div>`
    : "";

  const offlinePillsHtml = offlineList
    .map((item) => {
      const st = String(item.state || "").toUpperCase();
      const isExp = st === "SESSION_EXPIRED";
      const cls = isExp ? "pill-amber" : "pill-red";
      const stLbl = isExp ? t("brokers.expired") : t("brokers.offline");
      return `<span class="pill ${cls}">${esc(item.label)} · ${esc(stLbl)}</span>`;
    })
    .join("");

  const kpiOrUnavailableHtml = isUnavailable
    ? `
      <div class="port-unavailable-box" id="port-unavailable-box" role="status">
        <div class="port-unavailable-head">
          <span class="port-unavailable-icon" aria-hidden="true">${svgIcon("alert", 18)}</span>
          <div>
            <div class="port-unavailable-title">${esc(t("port.unavailableTitle"))}</div>
            <div class="port-unavailable-desc">${esc(t("port.unavailableDesc"))}</div>
          </div>
        </div>
        ${offlinePillsHtml ? `<div class="port-unavailable-pills">${offlinePillsHtml}</div>` : ""}
        <div class="port-unavailable-actions">
          <button class="btn btn-primary" data-jump-brokers type="button">${svgIcon("brokers", 15)} ${esc(t("port.unavailableCta"))}</button>
        </div>
      </div>
    `
    : `
      <div class="port-kpi-3">
        <div class="port-kpi-cell">
          <span class="port-kpi-label">${esc(t("port.netEquity"))}</span>
          <strong class="port-kpi-val" id="port-net-equity-val">฿${fmtMoney(netEquityVal)}</strong>
          <span class="port-kpi-sub muted">${esc(t("port.cash"))} ฿${fmtMoney(sum.total_cash_balance)} · ${esc(t("port.line"))} ฿${fmtMoney(sum.total_line_available)}</span>
        </div>
        <div class="port-kpi-cell">
          <span class="port-kpi-label">${esc(t("port.unrealizedPnl"))}</span>
          <strong class="port-kpi-val ${pnl.cls}">${pnl.text}</strong>
          ${aggPct !== null ? `<span class="port-kpi-sub ${pnl.cls}">${fmtSignedPct(aggPct)}</span>` : ""}
        </div>
        <div class="port-kpi-cell">
          <span class="port-kpi-label">${esc(pickLang("ถือครอง", "Holdings"))}</span>
          <strong class="port-kpi-val">${fmtInt(allRows.length)}</strong>
          <span class="port-kpi-sub muted">${sblActiveCount > 0 ? esc(t("port.sblActive", { count: fmtInt(sblActiveCount) })) : esc(t("port.positionsCount", { count: fmtInt(allRows.length) }))}</span>
        </div>
      </div>
      ${
        selectedLabels.length
          ? `<div class="muted" id="port-selected-scope" style="font-size:11.5px;margin-top:6px">${esc(t("port.selectedScope", { labels: selectedLabels.join(" + ") }))}</div>`
          : ""
      }
      ${sessionDropBannerHtml}
      ${offHoursCacheBannerHtml}
      ${
        Number(sum.in_transit_broker_thb || 0) > 0
          ? `<div class="port-in-transit-row" id="port-in-transit-row">${svgIcon("schedule", 13)} <span>${esc(
              t("port.inTransitSummary", { amount: fmtMoney(sum.in_transit_broker_thb) })
            )}</span></div>`
          : ""
      }
      ${
        sum.bbl_cash_reserve !== null && sum.bbl_cash_reserve !== undefined
          ? `<div class="muted" id="port-fund-total-row" style="font-size:11.5px;margin-top:4px;font-variant-numeric:tabular-nums">${esc(
              pickLang(
                `เงินสำรองสภาพคล่อง (10%): ฿${fmtMoney(sum.bbl_cash_reserve)} · มูลค่ารวมทั้งกอง (100%): ฿${fmtMoney(sum.total_fund_value)}`,
                `Cash Reserve (10%): ฿${fmtMoney(sum.bbl_cash_reserve)} · Total Fund (100%): ฿${fmtMoney(sum.total_fund_value)}`
              )
            )}</div>`
          : ""
      }
    `;

  return `
    <section class="card card-summary port-summary-card">
      <div class="card-head">
        <div class="field-row" style="gap:6px;min-width:0;flex-wrap:wrap">
          <div class="card-title">${svgIcon("portfolio", 17)} ${esc(t("port.title"))}</div>
          ${isUnavailable ? `<span class="pill pill-amber">${svgIcon("alert", 11)} ${esc(t("port.unavailableBadge"))}</span>` : isSessionExpiredCached ? `<span class="pill pill-amber">${esc(t("port.cachedLiveDropBadge"))}</span>` : isOffHoursCached ? `<span class="pill pill-amber">${esc(pickLang("ข้อมูลปิดตลาด", "Cached EOD"))}</span>` : ""}
          <span id="port-header-datetime" class="muted" style="font-size:11px;flex-basis:100%">${esc(headerDateTime)}</span>
        </div>
        <div class="field-row" style="gap:6px;flex-shrink:0">
          <button
            id="port-toggle-details-btn"
            class="port-adv-toggle-btn ${_state.summaryExpanded ? "active" : ""}"
            type="button"
            aria-expanded="${_state.summaryExpanded ? "true" : "false"}"
            aria-label="${esc(pickLang("รายละเอียดบัญชี", "Account details"))}"
          >${_state.summaryExpanded ? esc(t("common.hide")) : `${svgIcon("sliders", 13)} ${esc(pickLang("บัญชี", "Accounts"))}`}</button>
          <button
            id="port-sync-btn"
            class="port-icon-btn ${_state.loading ? "is-spinning" : ""}"
            type="button"
            aria-label="${esc(t("common.refresh"))}"
            title="${esc(t("common.refresh"))}"
            ${_state.loading ? 'disabled aria-busy="true"' : ""}
          ><span class="port-sync-glyph">${svgIcon("refresh", 15)}</span></button>
        </div>
      </div>

      ${kpiOrUnavailableHtml}

      ${
        _state.summaryExpanded
          ? `
        <div class="port-summary-drawer">
          <div class="muted" style="font-size:11.5px">${esc(t("port.netEqFormula"))}</div>
          <div class="port-brk-strip">
            ${breakdownBooks.map(([k, bk]) => renderBrokerBreakdownTile(k, bk)).join("")}
            ${
              Number(sum.in_transit_broker_thb || 0) > 0
                ? `
              <div class="port-brk-tile" data-port-tile="in_transit">
                <div class="port-brk-head">
                  <strong>${esc(t("port.inTransitTileTitle"))}</strong>
                  <span class="pill pill-amber">${esc(t("port.inTransitBadge"))}</span>
                </div>
                <div class="port-brk-eq">฿${fmtMoney(sum.in_transit_broker_thb)}</div>
                <div class="port-brk-sub muted">${esc(
                  t("port.inTransitTileSub", {
                    count: fmtInt((Array.isArray(sum.in_transit_broker_items) ? sum.in_transit_broker_items.length : 1) || 1),
                  })
                )}</div>
              </div>
            `
                : ""
            }
          </div>
          <div class="card-head">
            <span class="pill ${sblPillCls}">SBL: ${esc(sblSource)}${sblLotsTag}</span>
            <span class="pill ${d.dry_run ? "pill-amber" : "pill-red"}">${esc(d.dry_run ? t("mode.dry") : t("mode.live"))}</span>
          </div>
          <div class="field-row">
            <button class="btn btn-ghost btn-sm" data-jump-brokers type="button">${svgIcon("sliders", 14)} ${esc(pickLang("จัดการบัญชีที่หน้าโบรกเกอร์", "Manage accounts in Brokers"))}</button>
          </div>
        </div>
      `
          : ""
      }
    </section>
  `;
}

function renderPositionRow(row, idx, activeKssAcct, symLots = [], kssAccounts = [], sessionExpiredBrokers = null) {
  const sym = esc(row.symbol);
  const rawSym = String(row.symbol || "").toUpperCase();
  const ptype = String(row.position_type || "LONG").toUpperCase();
  const broker = String(row.broker || "kss").toLowerCase();
  const isRowSessionExpired = Boolean(
    row.session_expired || (sessionExpiredBrokers && sessionExpiredBrokers.has(broker))
  );
  const acct = resolvePortAccount(broker, ptype, activeKssAcct, row.account_no, row.account_type, kssAccounts);
  const vol = Number(row.volume || 0);
  const bQty = Number(row.borrow_qty || 0);
  const rQty = Number(row.returnable_qty || 0);
  const refs = symLots.map((l) => l.ref_no || l.lot_id).filter(Boolean);
  const sblPayload = { symbol: rawSym, volume: ptype === "BORROWED" ? Math.max(0, rQty) : rQty, refs };
  const rowKey = `${broker}:${ptype}:${rawSym}:${idx}`;
  const isExpanded = _state.expandedRowKey === rowKey;

  const pnlPct = Number(row.pnl_pct);
  const hasPct = row.pnl_pct !== null && row.pnl_pct !== undefined && !Number.isNaN(pnlPct);
  const pnlPctCls = hasPct ? (pnlPct >= 0 ? "txt-green" : "txt-red") : "muted";
  const pnlThb = calcRowPnlThb(row, ptype);
  const pnlThbObj = renderSignedMoney(pnlThb);

  const rowTheme =
    ptype === "BORROWED"
      ? { rowCls: "row-borrowed", tagCls: "tag-b", tagText: "B" }
      : ptype === "SHORT"
        ? { rowCls: "row-short", tagCls: "tag-s", tagText: "S" }
        : { rowCls: "row-long", tagCls: "tag-l", tagText: "L" };

  const isCoveredSbl = ptype === "BORROWED" && Boolean(row.covered_from_short);
  let quickIconHtml = "";
  let drawerActionsHtml = "";
  if (isRowSessionExpired) {
    quickIconHtml = "";
    drawerActionsHtml = `
      <div class="order-cached-hint" style="margin-top:0">${esc(t("port.reconnectToTrade", { broker: broker.toUpperCase() }))}</div>
      <button class="btn btn-amber session-drop-reconnect-btn" data-smart-reconnect="${esc(broker)}" type="button">${svgIcon("refresh", 14)} ${esc(t("brokers.reconnectBroker", { broker: broker.toUpperCase() }))}</button>
    `;
  } else if (ptype === "SHORT") {
    const tradeGo = esc(JSON.stringify({ side: "cover", symbol: rawSym, broker: "kss", account: "margin", volume: Math.max(100, vol) }));
    quickIconHtml = `<button class="port-icon-btn act-cover" data-trade-go='${tradeGo}' type="button" title="Cover ${sym}" aria-label="Cover ${sym}">🛡</button>`;
    drawerActionsHtml = `
      <button class="btn btn-success" data-trade-go='${tradeGo}' type="button">🛡 Cover ${fmtInt(vol)}</button>
      ${
        rQty > 0
          ? `<button class="btn btn-amber" data-sbl-return='${esc(JSON.stringify(sblPayload))}' type="button">🔄 คืน ${fmtInt(rQty)}</button>`
          : ""
      }
    `;
  } else if (ptype === "BORROWED") {
    const tradeGo = esc(JSON.stringify({ side: "short", symbol: rawSym, broker: "kss", account: "margin", volume: Math.max(100, bQty) }));
    if (isCoveredSbl) {
      quickIconHtml = `<button class="port-icon-btn act-cover" data-sbl-return='${esc(JSON.stringify(sblPayload))}' ${rQty < 100 ? "disabled" : ""} type="button" title="คืนหุ้น SBL ${sym}" aria-label="คืนหุ้น SBL ${sym}">🔄</button>`;
      drawerActionsHtml = `
        <button class="btn btn-amber" data-sbl-return='${esc(JSON.stringify(sblPayload))}' ${rQty < 100 ? "disabled" : ""} type="button">🔄 คืน ${fmtInt(rQty)}</button>
        <button class="btn btn-ghost" data-trade-go='${tradeGo}' type="button">⚡ Short เพิ่ม ${fmtInt(bQty)}</button>
      `;
    } else {
      quickIconHtml = `<button class="port-icon-btn act-short" data-trade-go='${tradeGo}' type="button" title="Short ${sym}" aria-label="Short ${sym}">⚡</button>`;
      drawerActionsHtml = `
        <button class="btn btn-purple" data-trade-go='${tradeGo}' type="button">⚡ Short ${fmtInt(bQty)}</button>
        <button class="btn btn-amber" data-sbl-return='${esc(JSON.stringify(sblPayload))}' ${rQty < 100 ? "disabled" : ""} type="button">🔄 คืน ${fmtInt(rQty)}</button>
      `;
    }
  } else {
    const tradeGo = esc(JSON.stringify({ side: "sell", symbol: rawSym, broker, account: acct, volume: Math.max(100, vol) }));
    quickIconHtml = `<button class="port-icon-btn act-sell" data-trade-go='${tradeGo}' type="button" title="Sell ${sym}" aria-label="Sell ${sym}">${svgIcon("sellOut", 15)}</button>`;
    drawerActionsHtml = `<button class="btn btn-danger" data-trade-go='${tradeGo}' type="button">${svgIcon("sellOut", 14)} Sell ${fmtInt(vol)}</button>`;
  }

  const pnlColHtml =
    ptype === "BORROWED"
      ? isCoveredSbl
        ? `
          <span class="port-pnl-pct txt-green">✅ Covered</span>
          <span class="port-pnl-thb txt-amber">รอคืน ${fmtInt(rQty)}</span>
        `
        : `
          <span class="port-pnl-pct txt-amber">SBL (B)</span>
          <span class="port-pnl-thb">คืนได้ ${fmtInt(rQty)}</span>
        `
      : `
        <span class="port-pnl-pct ${pnlPctCls}">${hasPct ? fmtSignedPct(pnlPct) : "—"}</span>
        <span class="port-pnl-thb ${pnlThb !== null ? pnlThbObj.cls : "muted"}">${pnlThb !== null ? pnlThbObj.text : "—"}</span>
      `;

  return `
    <div class="port-row-wrap ${rowTheme.rowCls}" data-ptype="${esc(ptype)}" data-broker="${esc(broker)}" data-sym="${sym}">
      <div class="port-row" data-row-toggle="${esc(rowKey)}">
        <div class="port-ticker-col">
          <div class="port-ticker-main">
            <strong class="port-sym">${sym}</strong>
            <span class="tag-mini ${rowTheme.tagCls}">${rowTheme.tagText}</span>
            <span class="tag-mini tag-brk">${esc(broker.toUpperCase())}</span>
            ${isRowSessionExpired ? `<span class="pill pill-cached-tag">CACHED</span>` : ""}
            ${isCoveredSbl ? `<span class="pill pill-green" style="font-size:10px;padding:1px 6px">รอคืน SBL</span>` : ""}
          </div>
          <div class="port-sub">
            ${fmtInt(ptype === "BORROWED" ? bQty || vol : vol)} ${esc(t("port.sharesUnit"))}${row.cost ? ` · @${fmtMoney(row.cost)}` : row.last ? ` · @${fmtMoney(row.last)}` : ""}
          </div>
        </div>
        <div class="port-pnl-col">
          ${pnlColHtml}
        </div>
        <div class="port-action-col" data-sym-actions="${sym}">
          ${quickIconHtml}
          <button
            class="port-icon-btn ${isExpanded ? "active" : ""}"
            data-expand-row="${esc(rowKey)}"
            type="button"
            aria-expanded="${isExpanded ? "true" : "false"}"
            aria-label="รายละเอียดและคำสั่งเพิ่มเติม ${sym}"
            title="เพิ่มเติม"
          >⋯</button>
        </div>
      </div>
      ${
        isExpanded
          ? `
        <div class="port-row-drawer">
          <div class="port-drawer-stats">
            <div class="port-drawer-stat"><small>จำนวน</small><strong>${fmtInt(ptype === "BORROWED" ? bQty || vol : vol)}</strong></div>
            <div class="port-drawer-stat"><small>ทุน (Avg)</small><strong>${row.cost ? `฿${fmtMoney(row.cost)}` : "—"}</strong></div>
            <div class="port-drawer-stat"><small>ล่าสุด</small><strong>${row.last ? `฿${fmtMoney(row.last)}` : "—"}</strong></div>
          </div>
          ${
            bQty > 0
              ? `<div class="muted" style="font-size:11px">${isCoveredSbl ? "✅ Cover ครบแล้ว — รอคืนหุ้น SBL · " : ""}บัญชี ${esc(broker.toUpperCase())}·${esc(acct.toUpperCase())} · ยืม SBL ${fmtInt(bQty)} / คืนได้ ${fmtInt(rQty)}${row.borrow_fee_rate ? ` · ค่าธรรมเนียม ${row.borrow_fee_rate}%/ปี` : ""}${refs.length ? ` · สัญญา ${esc(refs.slice(0, 3).join(", "))}${refs.length > 3 ? ` (+${refs.length - 3})` : ""}` : ""}</div>`
              : `<div class="muted" style="font-size:11px">บัญชี ${esc(broker.toUpperCase())} · ${esc(acct.toUpperCase())}</div>`
          }
          <div class="port-drawer-actions">${drawerActionsHtml}</div>
        </div>
      `
          : ""
      }
    </div>
  `;
}

function filterEodChartEntries(entries, rangeKey) {
  const valid = (Array.isArray(entries) ? entries : []).filter(
    (e) => e && e.date && e.total_net_equity !== null && e.total_net_equity !== undefined && Number.isFinite(Number(e.total_net_equity))
  );
  if (!valid.length) return [];
  if (rangeKey === "ALL") return valid;
  const daysBack = rangeKey === "7D" ? 7 : rangeKey === "3M" ? 90 : 30;
  const latestMs = Date.parse(`${valid[valid.length - 1].date}T00:00:00Z`);
  if (!Number.isFinite(latestMs)) return valid;
  const cutoffMs = latestMs - daysBack * 86400000;
  return valid.filter((e) => {
    const ms = Date.parse(`${e.date}T00:00:00Z`);
    return Number.isFinite(ms) ? ms >= cutoffMs : true;
  });
}

function _calendarDaysBetween(startIso, endIso) {
  const startMs = Date.parse(`${String(startIso || "").slice(0, 10)}T00:00:00Z`);
  const endMs = Date.parse(`${String(endIso || "").slice(0, 10)}T00:00:00Z`);
  if (!Number.isFinite(startMs) || !Number.isFinite(endMs)) return 0;
  return Math.max(0, Math.round((endMs - startMs) / 86400000));
}

export function computeEodMetrics(rangePts, allPts, minCagrDays = 30) {
  const cleanRange = (Array.isArray(rangePts) ? rangePts : []).filter(
    (e) => e && e.date && Number.isFinite(Number(e.total_net_equity)) && Number(e.total_net_equity) > 0
  );
  const cleanAll = (Array.isArray(allPts) && allPts.length ? allPts : cleanRange).filter(
    (e) => e && e.date && Number.isFinite(Number(e.total_net_equity)) && Number(e.total_net_equity) > 0
  );

  if (cleanRange.length < 2) {
    const allDays = cleanAll.length >= 2 ? _calendarDaysBetween(cleanAll[0].date, cleanAll[cleanAll.length - 1].date) : 0;
    return {
      hasPair: false,
      returnThb: null,
      returnPct: null,
      maxDdPct: null,
      peakDate: null,
      troughDate: null,
      cagrPct: null,
      cagrReady: false,
      cagrScope: "none",
      cagrDaysElapsed: allDays,
      cagrUsedDays: 0,
    };
  }

  const firstVal = Number(cleanRange[0].total_net_equity);
  const lastVal = Number(cleanRange[cleanRange.length - 1].total_net_equity);
  const returnThb = lastVal - firstVal;
  const returnPct = firstVal > 0 ? ((lastVal / firstVal) - 1) * 100 : null;

  let peakVal = firstVal;
  let peakDate = String(cleanRange[0].date || "").slice(0, 10);
  let maxDdPct = 0;
  let ddPeakDate = null;
  let ddTroughDate = null;

  for (const pt of cleanRange) {
    const eq = Number(pt.total_net_equity);
    const dStr = String(pt.date || "").slice(0, 10);
    if (eq >= peakVal) {
      peakVal = eq;
      peakDate = dStr;
    } else if (peakVal > 0) {
      const dd = ((eq - peakVal) / peakVal) * 100;
      if (dd < maxDdPct) {
        maxDdPct = dd;
        ddPeakDate = peakDate;
        ddTroughDate = dStr;
      }
    }
  }
  const roundedDd = Math.abs(maxDdPct) < 0.005 ? 0 : Number(maxDdPct.toFixed(2));

  const rangeCalDays = _calendarDaysBetween(cleanRange[0].date, cleanRange[cleanRange.length - 1].date);
  const allCalDays = cleanAll.length >= 2 ? _calendarDaysBetween(cleanAll[0].date, cleanAll[cleanAll.length - 1].date) : rangeCalDays;

  let cagrPct = null;
  let cagrReady = false;
  let cagrScope = "none";
  let cagrUsedDays = rangeCalDays;

  if (rangeCalDays >= minCagrDays && firstVal > 0 && lastVal > 0) {
    cagrPct = (Math.pow(lastVal / firstVal, 365.25 / rangeCalDays) - 1) * 100;
    cagrReady = Number.isFinite(cagrPct);
    cagrScope = "range";
    cagrUsedDays = rangeCalDays;
  } else if (allCalDays >= minCagrDays && cleanAll.length >= 2) {
    const allFirst = Number(cleanAll[0].total_net_equity);
    const allLast = Number(cleanAll[cleanAll.length - 1].total_net_equity);
    if (allFirst > 0 && allLast > 0) {
      cagrPct = (Math.pow(allLast / allFirst, 365.25 / allCalDays) - 1) * 100;
      cagrReady = Number.isFinite(cagrPct);
      cagrScope = "all";
      cagrUsedDays = allCalDays;
    }
  }

  return {
    hasPair: true,
    returnThb,
    returnPct,
    maxDdPct: roundedDd,
    peakDate: roundedDd === 0 ? null : ddPeakDate,
    troughDate: roundedDd === 0 ? null : ddTroughDate,
    cagrPct,
    cagrReady,
    cagrScope,
    cagrDaysElapsed: allCalDays,
    cagrUsedDays,
  };
}

function fmtShortThb(val) {
  const n = Number(val);
  if (!Number.isFinite(n)) return "—";
  if (Math.abs(n) >= 1000000) return `฿${(n / 1000000).toFixed(2)}M`;
  if (Math.abs(n) >= 1000) return `฿${Math.round(n / 1000)}k`;
  return `฿${fmtInt(n)}`;
}

function filterFundNavEntries(entries, rangeKey) {
  const valid = (Array.isArray(entries) ? entries : []).filter(
    (e) =>
      e &&
      e.date &&
      e.fund_nav !== null &&
      e.fund_nav !== undefined &&
      Number.isFinite(Number(e.fund_nav)) &&
      Number(e.fund_nav) > 0 &&
      Number.isFinite(Number(e.total_fund_thb)) &&
      Number(e.total_fund_thb) > 0
  );
  if (!valid.length) return [];
  if (rangeKey === "ALL") return valid;
  const daysBack = rangeKey === "7D" ? 7 : rangeKey === "3M" ? 90 : 30;
  const latestMs = Date.parse(`${valid[valid.length - 1].date}T00:00:00Z`);
  if (!Number.isFinite(latestMs)) return valid;
  const cutoffMs = latestMs - daysBack * 86400000;
  return valid.filter((e) => {
    const ms = Date.parse(`${e.date}T00:00:00Z`);
    return Number.isFinite(ms) ? ms >= cutoffMs : true;
  });
}

export function computeFundNavMetrics(rangePts, allPts, minCagrDays = 30, baseNav = 10.0) {
  const cleanRange = (Array.isArray(rangePts) ? rangePts : []).filter(
    (e) =>
      e &&
      e.date &&
      Number.isFinite(Number(e.fund_nav)) &&
      Number(e.fund_nav) > 0 &&
      Number.isFinite(Number(e.total_fund_thb)) &&
      Number(e.total_fund_thb) > 0
  );
  const cleanAll = (Array.isArray(allPts) && allPts.length ? allPts : cleanRange).filter(
    (e) =>
      e &&
      e.date &&
      Number.isFinite(Number(e.fund_nav)) &&
      Number(e.fund_nav) > 0 &&
      Number.isFinite(Number(e.total_fund_thb)) &&
      Number(e.total_fund_thb) > 0
  );

  const refBaseNav = Number.isFinite(Number(baseNav)) && Number(baseNav) > 0 ? Number(baseNav) : 10.0;
  const isFromInception =
    cleanRange.length > 0 &&
    cleanAll.length > 0 &&
    String(cleanRange[0].date).slice(0, 10) === String(cleanAll[0].date).slice(0, 10);

  if (!cleanRange.length || (cleanRange.length < 2 && !isFromInception)) {
    const allDays =
      cleanAll.length >= 2 ? _calendarDaysBetween(cleanAll[0].date, cleanAll[cleanAll.length - 1].date) : 0;
    return {
      hasPair: false,
      isFromInception,
      returnThb: null,
      returnPct: null,
      totalNetCashflowThb: 0,
      maxDdPct: null,
      peakDate: null,
      troughDate: null,
      cagrPct: null,
      cagrReady: false,
      cagrScope: "none",
      cagrDaysElapsed: allDays,
      cagrUsedDays: 0,
    };
  }

  const firstPt = cleanRange[0];
  const lastPt = cleanRange[cleanRange.length - 1];
  const firstNav = Number(firstPt.fund_nav);
  const lastNav = Number(lastPt.fund_nav);
  const firstVal = Number(firstPt.total_fund_thb);
  const lastVal = Number(lastPt.total_fund_thb);

  let totalNetCf = 0;
  for (let i = 1; i < cleanRange.length; i += 1) {
    const cf = Number(cleanRange[i].net_cashflow_thb || 0);
    if (Number.isFinite(cf)) totalNetCf += cf;
  }

  const refNav = isFromInception ? refBaseNav : firstNav;
  const returnPct = refNav > 0 ? ((lastNav / refNav) - 1) * 100 : null;
  let returnThb;
  if (isFromInception && lastPt.cumulative_net_gain_thb !== null && lastPt.cumulative_net_gain_thb !== undefined && Number.isFinite(Number(lastPt.cumulative_net_gain_thb))) {
    returnThb = Number(lastPt.cumulative_net_gain_thb);
  } else {
    returnThb = lastVal - firstVal - totalNetCf;
  }

  let peakNav = isFromInception ? Math.max(refBaseNav, firstNav) : firstNav;
  let peakDate = String(firstPt.date || "").slice(0, 10);
  let maxDdPct = 0;
  let ddPeakDate = null;
  let ddTroughDate = null;

  for (const pt of cleanRange) {
    const nav = Number(pt.fund_nav);
    const dStr = String(pt.date || "").slice(0, 10);
    if (nav >= peakNav) {
      peakNav = nav;
      peakDate = dStr;
    } else if (peakNav > 0) {
      const dd = ((nav - peakNav) / peakNav) * 100;
      if (dd < maxDdPct) {
        maxDdPct = dd;
        ddPeakDate = peakDate;
        ddTroughDate = dStr;
      }
    }
  }
  const roundedDd = Math.abs(maxDdPct) < 0.005 ? 0 : Number(maxDdPct.toFixed(2));

  const rangeCalDays = _calendarDaysBetween(firstPt.date, lastPt.date);
  const allCalDays =
    cleanAll.length >= 2 ? _calendarDaysBetween(cleanAll[0].date, cleanAll[cleanAll.length - 1].date) : rangeCalDays;

  let cagrPct = null;
  let cagrReady = false;
  let cagrScope = "none";
  let cagrUsedDays = rangeCalDays;

  if (rangeCalDays >= minCagrDays && refNav > 0 && lastNav > 0) {
    cagrPct = (Math.pow(lastNav / refNav, 365.25 / rangeCalDays) - 1) * 100;
    cagrReady = Number.isFinite(cagrPct);
    cagrScope = "range";
    cagrUsedDays = rangeCalDays;
  } else if (allCalDays >= minCagrDays && cleanAll.length >= 2) {
    const allLastNav = Number(cleanAll[cleanAll.length - 1].fund_nav);
    if (refBaseNav > 0 && allLastNav > 0) {
      cagrPct = (Math.pow(allLastNav / refBaseNav, 365.25 / allCalDays) - 1) * 100;
      cagrReady = Number.isFinite(cagrPct);
      cagrScope = "all";
      cagrUsedDays = allCalDays;
    }
  }

  return {
    hasPair: true,
    isFromInception,
    returnThb,
    returnPct,
    totalNetCashflowThb: totalNetCf,
    maxDdPct: roundedDd,
    peakDate: roundedDd === 0 ? null : ddPeakDate,
    troughDate: roundedDd === 0 ? null : ddTroughDate,
    cagrPct,
    cagrReady,
    cagrScope,
    cagrDaysElapsed: allCalDays,
    cagrUsedDays,
  };
}

function fmtNavAxis(val, span) {
  const n = Number(val);
  if (!Number.isFinite(n)) return "—";
  if (span < 0.05) return n.toFixed(3);
  return n.toFixed(2);
}

function renderFundNavChartCard(rawFundEntries, fundStatus, rangeBtnsHtml) {
  const baseNav = Number((fundStatus && fundStatus.base_nav) || 10.0);
  const validAll = rawFundEntries.filter(
    (e) =>
      e &&
      e.date &&
      Number.isFinite(Number(e.fund_nav)) &&
      Number(e.fund_nav) > 0 &&
      Number.isFinite(Number(e.total_fund_thb)) &&
      Number(e.total_fund_thb) > 0
  );
  const pts = filterFundNavEntries(rawFundEntries, _state.chartRange);
  const mode = _state.chartMode === "aum" ? "aum" : "nav";
  const modes = [
    { key: "nav", label: t("port.chartModeNav") },
    { key: "aum", label: t("port.chartModeAum") },
  ];
  const modeBtnsHtml = modes
    .map(
      (m) =>
        `<button type="button" class="port-chart-mode-btn ${mode === m.key ? "active" : ""}" data-chart-mode="${m.key}" aria-pressed="${mode === m.key ? "true" : "false"}">${esc(m.label)}</button>`
    )
    .join("");
  const pendingHtml =
    fundStatus && fundStatus.pending_eod_reconcile
      ? `<span class="port-chart-pending-badge" id="port-fund-pending-badge">⏳ ${esc(t("port.pendingZeroDiff"))}</span>`
      : "";

  if (!pts.length) {
    return `
      <section id="port-eod-chart-card" class="card port-chart-card">
        <div class="card-head">
          <div class="card-title">${svgIcon("portfolio", 16)} ${esc(t("port.chartTitleFund"))}</div>
          <div class="port-chart-ranges" role="group" aria-label="${esc(pickLang("ช่วงเวลา", "Range"))}">${rangeBtnsHtml}</div>
        </div>
        <div class="muted" style="font-size:12px;padding:10px 0">${esc(t("port.chartEmpty"))}</div>
      </section>
    `;
  }

  const metrics = computeFundNavMetrics(pts, validAll, 30, baseNav);
  const lastPt = pts[pts.length - 1];
  const lastNav = Number(lastPt.fund_nav);
  const lastVal = Number(lastPt.total_fund_thb);

  const retValTxt = !metrics.hasPair
    ? "—"
    : `${metrics.returnPct >= 0 ? "+" : ""}${metrics.returnPct.toFixed(2)}%`;
  const retCls = !metrics.hasPair ? "muted" : metrics.returnPct >= 0 ? "txt-green" : "txt-red";
  const retSubTxt = !metrics.hasPair
    ? t("port.ddNeedTwo")
    : `${metrics.returnThb >= 0 ? "+" : "-"}฿${fmtInt(Math.abs(metrics.returnThb))}`;

  const cagrLabel = metrics.cagrScope === "all" ? t("port.metricCagrAll") : t("port.metricCagr");
  const cagrValTxt = metrics.cagrReady
    ? `${metrics.cagrPct >= 0 ? "+" : ""}${metrics.cagrPct.toFixed(2)}%`
    : t("port.cagrWait", { n: metrics.cagrDaysElapsed });
  const cagrCls = !metrics.cagrReady ? "muted" : metrics.cagrPct >= 0 ? "txt-green" : "txt-red";
  const cagrSubTxt = metrics.cagrReady
    ? `${metrics.cagrUsedDays} ${t("common.days")}`
    : t("port.cagrDaysRatio", { n: metrics.cagrDaysElapsed });

  const ddValTxt = !metrics.hasPair
    ? "—"
    : metrics.maxDdPct === 0
      ? "0.00%"
      : `${metrics.maxDdPct.toFixed(2)}%`;
  const ddCls = !metrics.hasPair ? "muted" : metrics.maxDdPct < 0 ? "txt-red" : "txt-green";
  const ddSubTxt = !metrics.hasPair
    ? t("port.ddNeedTwo")
    : metrics.maxDdPct === 0
      ? t("port.ddZeroSub")
      : `${String(metrics.peakDate || "").slice(5)}→${String(metrics.troughDate || "").slice(5)}`;

  const kpisHtml = `
    <div id="port-eod-metrics" class="port-chart-kpis">
      <div class="port-chart-kpi">
        <span class="port-chart-kpi-label">${esc(t("port.metricReturnTwr"))}</span>
        <strong class="port-chart-kpi-val ${retCls}" id="port-metric-return">${esc(retValTxt)}</strong>
        <span class="port-chart-kpi-sub">${esc(retSubTxt)}</span>
      </div>
      <div class="port-chart-kpi">
        <span class="port-chart-kpi-label">${esc(cagrLabel)}</span>
        <strong class="port-chart-kpi-val ${cagrCls}" id="port-metric-cagr">${esc(cagrValTxt)}</strong>
        <span class="port-chart-kpi-sub">${esc(cagrSubTxt)}</span>
      </div>
      <div class="port-chart-kpi">
        <span class="port-chart-kpi-label">${esc(t("port.metricMaxDd"))}</span>
        <strong class="port-chart-kpi-val ${ddCls}" id="port-metric-maxdd">${esc(ddValTxt)}</strong>
        <span class="port-chart-kpi-sub">${esc(ddSubTxt)}</span>
      </div>
    </div>
  `;

  const heroPrimaryTxt = mode === "nav" ? `NAV ${lastNav.toFixed(4)}` : `฿${fmtMoney(lastVal)}`;
  const pillCls = !metrics.hasPair ? "pill-muted" : metrics.returnPct >= 0 ? "pill-green" : "pill-red";
  const pillTxt = !metrics.hasPair
    ? pickLang("วันแรกที่บันทึก", "Day 1 recorded")
    : mode === "nav"
      ? `${retValTxt} TWR`
      : `${retSubTxt} (${retValTxt} TWR)`;

  const activeIdx =
    _state.chartSelectedIdx !== null && _state.chartSelectedIdx >= 0 && _state.chartSelectedIdx < pts.length
      ? _state.chartSelectedIdx
      : pts.length - 1;
  const activePt = pts[activeIdx];

  const vals = pts.map((p) => Number(mode === "nav" ? p.fund_nav : p.total_fund_thb));
  let rawMin = Math.min(...vals);
  let rawMax = Math.max(...vals);
  if (mode === "nav") {
    rawMin = Math.min(rawMin, baseNav);
    rawMax = Math.max(rawMax, baseNav);
  }
  const span = rawMax - rawMin;
  const pad =
    mode === "nav"
      ? span > 0
        ? Math.max(0.01, span * 0.22)
        : 0.05
      : span > 0
        ? span * 0.16
        : Math.max(1000, rawMax * 0.02);
  const minY = Math.max(0, rawMin - pad);
  const maxY = rawMax + pad;
  const yRange = maxY - minY || 1;

  const W = 360;
  const H = 128;
  const L = 46;
  const R = 12;
  const T = 12;
  const B = 22;
  const plotW = W - L - R;
  const plotH = H - T - B;

  const coords = pts.map((p, idx) => {
    const v = Number(mode === "nav" ? p.fund_nav : p.total_fund_thb);
    const x = pts.length === 1 ? L + plotW / 2 : L + (idx / (pts.length - 1)) * plotW;
    const y = T + (1 - (v - minY) / yRange) * plotH;
    const cf = Number(p.net_cashflow_thb || 0);
    return { x: Number(x.toFixed(1)), y: Number(y.toFixed(1)), pt: p, idx, hasCf: Math.abs(cf) >= 0.01 };
  });

  const lineColor = metrics.hasPair && metrics.returnPct < 0 ? "#B91C1C" : "#1B4332";
  const linePtsAttr = coords.map((c) => `${c.x},${c.y}`).join(" ");
  const firstC = coords[0];
  const lastC = coords[coords.length - 1];
  const areaPath =
    coords.length >= 2
      ? `M ${firstC.x} ${T + plotH} L ${coords.map((c) => `${c.x} ${c.y}`).join(" L ")} L ${lastC.x} ${T + plotH} Z`
      : "";
  const activeC = coords[activeIdx];
  const midYVal = (minY + maxY) / 2;
  const fmtY = (val) => (mode === "nav" ? fmtNavAxis(val, span) : fmtShortThb(val));

  const baseNavY =
    mode === "nav" && baseNav >= minY && baseNav <= maxY
      ? Number((T + (1 - (baseNav - minY) / yRange) * plotH).toFixed(1))
      : null;

  const activeNav = Number(activePt.fund_nav);
  const activeCf = Number(activePt.net_cashflow_thb || 0);
  const activeDayRet =
    activePt.daily_return_pct !== null && activePt.daily_return_pct !== undefined && Number.isFinite(Number(activePt.daily_return_pct))
      ? Number(activePt.daily_return_pct)
      : null;

  const splitParts = [];
  if (activePt.kss_margin_net_equity !== null && activePt.kss_margin_net_equity !== undefined) {
    splitParts.push(`KSS ฿${fmtInt(activePt.kss_margin_net_equity)}`);
  }
  if (activePt.lib_cash_net_equity !== null && activePt.lib_cash_net_equity !== undefined) {
    splitParts.push(`LIB ฿${fmtInt(activePt.lib_cash_net_equity)}`);
  }
  if (activePt.bbl_cash_thb !== null && activePt.bbl_cash_thb !== undefined) {
    splitParts.push(`BBL ฿${fmtInt(activePt.bbl_cash_thb)}`);
  }

  const cfTagHtml =
    Math.abs(activeCf) >= 0.01
      ? `<span class="port-chart-cf-tag">${esc(activeCf > 0 ? t("port.cashflowIn") : t("port.cashflowOut"))} ${activeCf > 0 ? "+" : "-"}฿${fmtInt(Math.abs(activeCf))}</span>`
      : "";
  const dayRetHtml =
    activeDayRet !== null
      ? `<span class="muted">${esc(t("port.dayReturn"))} <strong class="${activeDayRet >= 0 ? "txt-green" : "txt-red"}">${activeDayRet >= 0 ? "+" : ""}${activeDayRet.toFixed(2)}%</strong></span>`
      : "";

  return `
    <section id="port-eod-chart-card" class="card port-chart-card">
      <div class="card-head">
        <div>
          <div class="card-title">${svgIcon("portfolio", 16)} ${esc(t("port.chartTitleFund"))}</div>
          <div class="field-row" style="gap:6px;margin-top:2px;flex-wrap:wrap">
            <strong class="tabular-nums" style="font-size:14px">${esc(heroPrimaryTxt)}</strong>
            <span class="pill ${pillCls}" style="font-size:10.5px">${esc(pillTxt)}</span>
            ${pendingHtml}
          </div>
        </div>
      </div>

      <div class="port-chart-controls">
        <div class="port-chart-modes" role="group" aria-label="${esc(pickLang("โหมดกราฟ", "Chart mode"))}">${modeBtnsHtml}</div>
        <div class="port-chart-ranges" role="group" aria-label="${esc(pickLang("ช่วงเวลากราฟ", "Chart range"))}">${rangeBtnsHtml}</div>
      </div>

      <div class="port-chart-svg-wrap">
        <svg class="port-chart-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(t("port.chartTitleFund"))}">
          <defs>
            <linearGradient id="portEqGrad" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stop-color="${lineColor}" stop-opacity="0.22" />
              <stop offset="100%" stop-color="${lineColor}" stop-opacity="0.02" />
            </linearGradient>
          </defs>
          <line x1="${L}" y1="${T}" x2="${W - R}" y2="${T}" class="port-chart-grid" />
          <line x1="${L}" y1="${(T + plotH / 2).toFixed(1)}" x2="${W - R}" y2="${(T + plotH / 2).toFixed(1)}" class="port-chart-grid" />
          <line x1="${L}" y1="${T + plotH}" x2="${W - R}" y2="${T + plotH}" class="port-chart-grid" />
          ${
            baseNavY !== null
              ? `<line x1="${L}" y1="${baseNavY}" x2="${W - R}" y2="${baseNavY}" stroke="#9CA3AF" stroke-width="1" stroke-dasharray="3 3" opacity="0.7" />`
              : ""
          }
          <text x="${L - 5}" y="${T + 4}" text-anchor="end" class="port-chart-ylabel">${esc(fmtY(maxY))}</text>
          <text x="${L - 5}" y="${(T + plotH / 2 + 3).toFixed(1)}" text-anchor="end" class="port-chart-ylabel">${esc(fmtY(midYVal))}</text>
          <text x="${L - 5}" y="${T + plotH + 3}" text-anchor="end" class="port-chart-ylabel">${esc(fmtY(minY))}</text>
          ${
            pts.length === 1
              ? `<line x1="${L}" y1="${activeC.y}" x2="${W - R}" y2="${activeC.y}" stroke="${lineColor}" stroke-width="1.5" stroke-dasharray="4 3" opacity="0.65" />`
              : `<path d="${areaPath}" fill="url(#portEqGrad)" /><polyline fill="none" stroke="${lineColor}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" points="${linePtsAttr}" />`
          }
          <line x1="${activeC.x}" y1="${T}" x2="${activeC.x}" y2="${T + plotH}" stroke="${lineColor}" stroke-width="1" stroke-dasharray="2 2" opacity="0.7" />
          ${coords
            .map((c) => {
              const isCfDot = mode === "aum" && c.hasCf;
              const strokeCol = isCfDot ? "#D97706" : lineColor;
              const fillCol = c.idx === activeIdx ? strokeCol : isCfDot ? "#FEF3C7" : "#FFFFFF";
              const r = c.idx === activeIdx ? 4.8 : isCfDot ? 3.8 : pts.length <= 15 ? 3.2 : 2.2;
              const titleTxt = `${c.pt.date}: NAV ${Number(c.pt.fund_nav).toFixed(4)} · ฿${fmtMoney(c.pt.total_fund_thb)}`;
              return `
              <circle
                cx="${c.x}"
                cy="${c.y}"
                r="${r}"
                fill="${fillCol}"
                stroke="${strokeCol}"
                stroke-width="2"
                data-eq-idx="${c.idx}"
                style="cursor:pointer"
              ><title>${esc(titleTxt)}</title></circle>`;
            })
            .join("")}
          <text x="${L}" y="${H - 4}" text-anchor="start" class="port-chart-xlabel">${esc(pts[0].date.slice(5))}</text>
          ${pts.length >= 2 ? `<text x="${W - R}" y="${H - 4}" text-anchor="end" class="port-chart-xlabel">${esc(pts[pts.length - 1].date.slice(5))}</text>` : ""}
        </svg>
      </div>

      <div id="port-eod-point-detail" class="port-chart-detail">
        <span><strong>${esc(activePt.date)}</strong> · NAV <strong>${activeNav.toFixed(4)}</strong> · ${esc(t("port.totalFundShort"))} <strong>฿${fmtMoney(activePt.total_fund_thb)}</strong></span>
        <div class="field-row" style="gap:6px;flex-wrap:wrap">
          ${dayRetHtml}
          ${cfTagHtml}
          ${splitParts.length ? `<span class="muted">${esc(splitParts.join(" · "))}</span>` : ""}
        </div>
      </div>
      ${kpisHtml}
      ${
        pts.length === 1
          ? `<div class="muted" style="font-size:11.5px;margin-top:4px">${esc(t("port.chartOneDay"))}</div>`
          : ""
      }
    </section>
  `;
}

function renderPortfolioEodChart() {
  const ranges = [
    { key: "7D", label: "7D" },
    { key: "1M", label: "1M" },
    { key: "3M", label: "3M" },
    { key: "ALL", label: t("port.rangeAll") },
  ];
  const rangeBtnsHtml = ranges
    .map(
      (rk) =>
        `<button type="button" class="port-chart-range-btn ${_state.chartRange === rk.key ? "active" : ""}" data-chart-range="${rk.key}">${esc(rk.label)}</button>`
    )
    .join("");

  const fundStatus = (_state.eodHistory && _state.eodHistory.fund_nav_status) || null;
  const rawFundEntries = (_state.eodHistory && _state.eodHistory.fund_nav_history) || [];
  if (fundStatus && fundStatus.available && rawFundEntries.length > 0) {
    return renderFundNavChartCard(rawFundEntries, fundStatus, rangeBtnsHtml);
  }

  const rawEntries = (_state.eodHistory && _state.eodHistory.entries) || [];
  const validAll = rawEntries.filter(
    (e) => e && e.date && e.total_net_equity !== null && e.total_net_equity !== undefined && Number.isFinite(Number(e.total_net_equity))
  );
  const pts = filterEodChartEntries(rawEntries, _state.chartRange);

  if (!pts.length) {
    return `
      <section id="port-eod-chart-card" class="card port-chart-card">
        <div class="card-head">
          <div class="card-title">${svgIcon("portfolio", 16)} ${esc(t("port.chartTitle"))}</div>
          <div class="port-chart-ranges" role="group" aria-label="${esc(pickLang("ช่วงเวลา", "Range"))}">${rangeBtnsHtml}</div>
        </div>
        <div class="muted" style="font-size:12px;padding:10px 0">${esc(t("port.chartEmpty"))}</div>
      </section>
    `;
  }

  const firstVal = Number(pts[0].total_net_equity);
  const lastVal = Number(pts[pts.length - 1].total_net_equity);
  const delta = lastVal - firstVal;
  const deltaPct = firstVal > 0 ? (delta / firstVal) * 100 : 0;
  const deltaCls = pts.length < 2 ? "pill-muted" : delta >= 0 ? "pill-green" : "pill-red";
  const deltaText =
    pts.length < 2
      ? pickLang("วันแรกที่บันทึก", "Day 1 recorded")
      : `${delta >= 0 ? "+" : "-"}฿${fmtMoney(Math.abs(delta))} (${deltaPct >= 0 ? "+" : ""}${deltaPct.toFixed(2)}%)`;

  const metrics = computeEodMetrics(pts, validAll, 30);
  const retValTxt = !metrics.hasPair
    ? "—"
    : `${metrics.returnPct >= 0 ? "+" : ""}${metrics.returnPct.toFixed(2)}%`;
  const retCls = !metrics.hasPair ? "muted" : metrics.returnPct >= 0 ? "txt-green" : "txt-red";
  const retSubTxt = !metrics.hasPair
    ? t("port.ddNeedTwo")
    : `${metrics.returnThb >= 0 ? "+" : "-"}฿${fmtInt(Math.abs(metrics.returnThb))}`;

  const cagrLabel = metrics.cagrScope === "all" ? t("port.metricCagrAll") : t("port.metricCagr");
  const cagrValTxt = metrics.cagrReady
    ? `${metrics.cagrPct >= 0 ? "+" : ""}${metrics.cagrPct.toFixed(2)}%`
    : t("port.cagrWait", { n: metrics.cagrDaysElapsed });
  const cagrCls = !metrics.cagrReady ? "muted" : metrics.cagrPct >= 0 ? "txt-green" : "txt-red";
  const cagrSubTxt = metrics.cagrReady
    ? `${metrics.cagrUsedDays} ${t("common.days")}`
    : t("port.cagrDaysRatio", { n: metrics.cagrDaysElapsed });

  const ddValTxt = !metrics.hasPair
    ? "—"
    : metrics.maxDdPct === 0
      ? "0.00%"
      : `${metrics.maxDdPct.toFixed(2)}%`;
  const ddCls = !metrics.hasPair ? "muted" : metrics.maxDdPct < 0 ? "txt-red" : "txt-green";
  const ddSubTxt = !metrics.hasPair
    ? t("port.ddNeedTwo")
    : metrics.maxDdPct === 0
      ? t("port.ddZeroSub")
      : `${String(metrics.peakDate || "").slice(5)}→${String(metrics.troughDate || "").slice(5)}`;

  const kpisHtml = `
    <div id="port-eod-metrics" class="port-chart-kpis">
      <div class="port-chart-kpi">
        <span class="port-chart-kpi-label">${esc(t("port.metricReturn"))}</span>
        <strong class="port-chart-kpi-val ${retCls}" id="port-metric-return">${esc(retValTxt)}</strong>
        <span class="port-chart-kpi-sub">${esc(retSubTxt)}</span>
      </div>
      <div class="port-chart-kpi">
        <span class="port-chart-kpi-label">${esc(cagrLabel)}</span>
        <strong class="port-chart-kpi-val ${cagrCls}" id="port-metric-cagr">${esc(cagrValTxt)}</strong>
        <span class="port-chart-kpi-sub">${esc(cagrSubTxt)}</span>
      </div>
      <div class="port-chart-kpi">
        <span class="port-chart-kpi-label">${esc(t("port.metricMaxDd"))}</span>
        <strong class="port-chart-kpi-val ${ddCls}" id="port-metric-maxdd">${esc(ddValTxt)}</strong>
        <span class="port-chart-kpi-sub">${esc(ddSubTxt)}</span>
      </div>
    </div>
  `;

  const activeIdx =
    _state.chartSelectedIdx !== null && _state.chartSelectedIdx >= 0 && _state.chartSelectedIdx < pts.length
      ? _state.chartSelectedIdx
      : pts.length - 1;
  const activePt = pts[activeIdx];

  const vals = pts.map((p) => Number(p.total_net_equity));
  const rawMin = Math.min(...vals);
  const rawMax = Math.max(...vals);
  const span = rawMax - rawMin;
  const pad = span > 0 ? span * 0.16 : Math.max(1000, rawMax * 0.02);
  const minY = Math.max(0, rawMin - pad);
  const maxY = rawMax + pad;
  const yRange = maxY - minY || 1;

  const W = 360;
  const H = 128;
  const L = 46;
  const R = 12;
  const T = 12;
  const B = 22;
  const plotW = W - L - R;
  const plotH = H - T - B;

  const coords = pts.map((p, idx) => {
    const x = pts.length === 1 ? L + plotW / 2 : L + (idx / (pts.length - 1)) * plotW;
    const y = T + (1 - (Number(p.total_net_equity) - minY) / yRange) * plotH;
    return { x: Number(x.toFixed(1)), y: Number(y.toFixed(1)), pt: p, idx };
  });

  const lineColor = pts.length >= 2 && delta < 0 ? "#B91C1C" : "#1B4332";
  const linePtsAttr = coords.map((c) => `${c.x},${c.y}`).join(" ");
  const firstC = coords[0];
  const lastC = coords[coords.length - 1];
  const areaPath =
    coords.length >= 2
      ? `M ${firstC.x} ${T + plotH} L ${coords.map((c) => `${c.x} ${c.y}`).join(" L ")} L ${lastC.x} ${T + plotH} Z`
      : "";
  const activeC = coords[activeIdx];
  const midYVal = (minY + maxY) / 2;

  const kssM = activePt.kss_margin_net_equity;
  const libC = activePt.lib_cash_net_equity;
  const splitParts = [];
  if (kssM !== null && kssM !== undefined) splitParts.push(`KSS Margin ฿${fmtInt(kssM)}`);
  if (libC !== null && libC !== undefined) splitParts.push(`LIB Cash ฿${fmtInt(libC)}`);

  return `
    <section id="port-eod-chart-card" class="card port-chart-card">
      <div class="card-head">
        <div>
          <div class="card-title">${svgIcon("portfolio", 16)} ${esc(t("port.chartTitle"))}</div>
          <div class="field-row" style="gap:6px;margin-top:2px;flex-wrap:wrap">
            <strong class="tabular-nums" style="font-size:14px">฿${fmtMoney(lastVal)}</strong>
            <span class="pill ${deltaCls}" style="font-size:10.5px">${esc(deltaText)}</span>
          </div>
        </div>
        <div class="port-chart-ranges" role="group" aria-label="${esc(pickLang("ช่วงเวลากราฟ", "Chart range"))}">${rangeBtnsHtml}</div>
      </div>

      <div class="port-chart-svg-wrap">
        <svg class="port-chart-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(t("port.chartTitle"))}">
          <defs>
            <linearGradient id="portEqGrad" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stop-color="${lineColor}" stop-opacity="0.22" />
              <stop offset="100%" stop-color="${lineColor}" stop-opacity="0.02" />
            </linearGradient>
          </defs>
          <line x1="${L}" y1="${T}" x2="${W - R}" y2="${T}" class="port-chart-grid" />
          <line x1="${L}" y1="${(T + plotH / 2).toFixed(1)}" x2="${W - R}" y2="${(T + plotH / 2).toFixed(1)}" class="port-chart-grid" />
          <line x1="${L}" y1="${T + plotH}" x2="${W - R}" y2="${T + plotH}" class="port-chart-grid" />
          <text x="${L - 5}" y="${T + 4}" text-anchor="end" class="port-chart-ylabel">${esc(fmtShortThb(maxY))}</text>
          <text x="${L - 5}" y="${(T + plotH / 2 + 3).toFixed(1)}" text-anchor="end" class="port-chart-ylabel">${esc(fmtShortThb(midYVal))}</text>
          <text x="${L - 5}" y="${T + plotH + 3}" text-anchor="end" class="port-chart-ylabel">${esc(fmtShortThb(minY))}</text>
          ${
            pts.length === 1
              ? `<line x1="${L}" y1="${activeC.y}" x2="${W - R}" y2="${activeC.y}" stroke="${lineColor}" stroke-width="1.5" stroke-dasharray="4 3" opacity="0.65" />`
              : `<path d="${areaPath}" fill="url(#portEqGrad)" /><polyline fill="none" stroke="${lineColor}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" points="${linePtsAttr}" />`
          }
          <line x1="${activeC.x}" y1="${T}" x2="${activeC.x}" y2="${T + plotH}" stroke="${lineColor}" stroke-width="1" stroke-dasharray="2 2" opacity="0.7" />
          ${coords
            .map(
              (c) => `
              <circle
                cx="${c.x}"
                cy="${c.y}"
                r="${c.idx === activeIdx ? 4.8 : pts.length <= 15 ? 3.2 : 2.2}"
                fill="${c.idx === activeIdx ? lineColor : "#FFFFFF"}"
                stroke="${lineColor}"
                stroke-width="2"
                data-eq-idx="${c.idx}"
                style="cursor:pointer"
              ><title>${esc(c.pt.date)}: ฿${esc(fmtMoney(c.pt.total_net_equity))}</title></circle>`
            )
            .join("")}
          <text x="${L}" y="${H - 4}" text-anchor="start" class="port-chart-xlabel">${esc(pts[0].date.slice(5))}</text>
          ${pts.length >= 2 ? `<text x="${W - R}" y="${H - 4}" text-anchor="end" class="port-chart-xlabel">${esc(pts[pts.length - 1].date.slice(5))}</text>` : ""}
        </svg>
      </div>

      <div id="port-eod-point-detail" class="port-chart-detail">
        <span><strong>${esc(activePt.date)}</strong> · ${esc(t("port.netEquity"))} <strong>฿${fmtMoney(activePt.total_net_equity)}</strong></span>
        ${splitParts.length ? `<span class="muted">${esc(splitParts.join(" · "))}</span>` : ""}
      </div>
      ${kpisHtml}
      ${
        pts.length === 1
          ? `<div class="muted" style="font-size:11.5px;margin-top:4px">${esc(t("port.chartOneDay"))}</div>`
          : ""
      }
    </section>
  `;
}

export async function renderPortfolioView(container, ctx) {
  const { toast, confirmSheet, navigate, refreshStatus = null, initialFetch = true, isCurrent = () => true, syncNav = null } = ctx;

  const loadData = async (forceSbl = false) => {
    if (_state.loading) return;
    _state.loading = true;
    _state.error = "";
    paint();
    try {
      const [portRes, histRes] = await Promise.allSettled([
        miniappApi.getPortfolio("all", null, forceSbl),
        miniappApi.getNetEquityHistory(0),
        typeof refreshStatus === "function" ? refreshStatus(false) : Promise.resolve(null),
      ]);
      if (histRes.status === "fulfilled" && histRes.value) {
        _state.eodHistory = histRes.value;
        _state.chartSelectedIdx = null;
      }
      if (portRes.status === "rejected") {
        throw portRes.reason;
      }
      _state.data = portRes.value;
      _state.lastUpdatedMs = Date.now();
      _state.lastUpdatedAt = formatBkkDateTime(_state.lastUpdatedMs);
      _state.error = "";
      _state.stale = false;
    } catch (err) {
      _state.error = err?.message || "เชื่อมต่อไม่สำเร็จ";
      toast(`❌ ดึงพอร์ตไม่สำเร็จ: ${_state.error}`, "err");
    } finally {
      _state.loading = false;
    }
    paint();
  };

  const paint = () => {
    if (!isCurrent() || !container.isConnected) return;
    if (syncNav) syncNav();
    const d = _state.data;
    const brokers = (d && d.brokers) || {};
    const kssAccts = Array.isArray(d && d.kss_accounts) ? d.kss_accounts : [];
    const activeKss = (brokers.kss && brokers.kss.account_no) || (d && d.kss_active_account) || "";
    const sblLotsBySym = {};
    const rawSblLots = d && d.sbl && Array.isArray(d.sbl.lots) ? d.sbl.lots : [];
    for (const lot of rawSblLots) {
      const symKey = String(lot.symbol || "").trim().toUpperCase();
      const rem = Number(lot.remaining_qty ?? lot.borrow_qty ?? 0);
      if (!symKey || rem <= 0) continue;
      if (!sblLotsBySym[symKey]) sblLotsBySym[symKey] = [];
      sblLotsBySym[symKey].push({
        lot_id: String(lot.lot_id || lot.broker_tx_id || symKey).trim(),
        ref_no: String(lot.broker_tx_id || lot.lot_id || "").trim(),
        qty: rem,
      });
    }
    const allRows = d ? collectAllRows(d) : [];

    const filteredRows = allRows.filter((r) => {
      const brk = String(r.broker || "kss").toLowerCase();
      if (_state.brokerFilter !== "all" && brk !== _state.brokerFilter) return false;
      if (_state.typeFilter === "sbl") {
        const pt = String(r.position_type || "").toUpperCase();
        return Number(r.borrow_qty || 0) > 0 || pt === "SHORT" || pt === "BORROWED";
      }
      return true;
    });

    const activeChip =
      _state.typeFilter === "sbl"
        ? "sbl"
        : _state.brokerFilter === "kss"
          ? "kss"
          : _state.brokerFilter === "lib"
            ? "lib"
            : "all";

    container.innerHTML = `
      ${
        _state.error
          ? renderErrorRetryCard({
              title: d ? "รีเฟรชพอร์ตไม่สำเร็จ (แสดงข้อมูลล่าสุดเดิม)" : "ดึงข้อมูลพอร์ตไม่สำเร็จ",
              message: _state.error,
              retryId: "port-retry-btn",
            })
          : ""
      }
      ${
        d
          ? renderIntegratedSummary(d, allRows)
          : _state.error
            ? ""
            : `<section class="card"><div class="muted">${esc(_state.loading ? t("port.loading") : t("port.empty"))}</div></section>`
      }
      ${renderPortfolioEodChart()}

      ${
        d
          ? `
        <div class="port-filter-strip" role="tablist" aria-label="${esc(pickLang("ตัวกรองพอร์ต", "Portfolio filter"))}">
          <button class="port-chip ${activeChip === "all" ? "active" : ""}" data-qchip="all" type="button">${esc(t("port.tabAll"))} (${fmtInt(allRows.length)})</button>
          <button class="port-chip ${activeChip === "kss" ? "active" : ""}" data-qchip="kss" type="button">KSS</button>
          <button class="port-chip ${activeChip === "lib" ? "active" : ""}" data-qchip="lib" type="button">LIB</button>
          <button class="port-chip ${activeChip === "sbl" ? "active" : ""}" data-qchip="sbl" type="button">${esc(t("port.tabSbl"))}</button>
        </div>

        <section class="card port-table-card">
          ${
            (() => {
              const offlineList = resolveOfflineBrokers(d);
              const allOffline = Number((d.summary || {}).available_count ?? Object.values(brokers).filter((b) => b && b.available).length) === 0;
              const filterBrokerOffline =
                (_state.brokerFilter === "kss" && brokers.kss && !brokers.kss.available) ||
                (_state.brokerFilter === "lib" && brokers.lib && !brokers.lib.available);
              const partialNoteHtml =
                !allOffline && offlineList.length > 0 && filteredRows.length > 0
                  ? `<div class="port-partial-note">${svgIcon("alert", 13)} <span>${esc(
                      t("port.partialHoldingsNote", {
                        brokers: offlineList
                          .map((o) => {
                            const st = String(o.state || "").toUpperCase();
                            const stLbl = st === "SESSION_EXPIRED" ? t("brokers.expired") : t("brokers.offline");
                            return `${o.label} ${stLbl}`;
                          })
                          .join(", "),
                      })
                    )}</span></div>`
                  : "";
              if (filteredRows.length === 0) {
                const emptyMsg = allOffline || filterBrokerOffline ? t("port.holdingsOffline") : t("port.filterEmpty");
                return `<div class="muted" style="padding:14px 12px">${esc(emptyMsg)}</div>`;
              }
              const sessionExpiredBrokers = new Set(
                Object.entries(brokers)
                  .filter(([, bk]) => bk && bk.session_expired)
                  .map(([slug]) => String(slug).toLowerCase())
              );
              for (const item of (d.summary && d.summary.session_expired_brokers) || []) {
                if (item && item.broker) sessionExpiredBrokers.add(String(item.broker).toLowerCase());
              }
              return `
                ${partialNoteHtml}
                <div class="port-table">
                  <div class="port-thead">
                    <span>${esc(pickLang("หลักทรัพย์", "Ticker"))}</span>
                    <span style="text-align:right">${esc(pickLang("กำไร/ขาดทุน", "P&L (%)"))}</span>
                    <span style="text-align:right">${esc(pickLang("จัดการ", "Action"))}</span>
                  </div>
                  ${filteredRows
                    .map((row, idx) =>
                      renderPositionRow(
                        row,
                        idx,
                        activeKss,
                        sblLotsBySym[String(row.symbol || "").toUpperCase()] || [],
                        kssAccts,
                        sessionExpiredBrokers
                      )
                    )
                    .join("")}
                </div>
              `;
            })()
          }
        </section>
      `
          : ""
      }
    `;

    const detailsBtn = container.querySelector("#port-toggle-details-btn");
    if (detailsBtn) {
      detailsBtn.onclick = () => {
        _state.summaryExpanded = !_state.summaryExpanded;
        paint();
      };
    }

    const syncBtn = container.querySelector("#port-sync-btn");
    if (syncBtn) {
      syncBtn.onclick = () => loadData(true);
    }

    const retryBtn = container.querySelector("#port-retry-btn");
    if (retryBtn) {
      retryBtn.onclick = () => loadData(true);
    }

    container.querySelectorAll("[data-chart-mode]").forEach((btn) => {
      btn.onclick = () => {
        _state.chartMode = btn.dataset.chartMode === "aum" ? "aum" : "nav";
        paint();
      };
    });

    container.querySelectorAll("[data-chart-range]").forEach((btn) => {
      btn.onclick = () => {
        _state.chartRange = btn.dataset.chartRange || "1M";
        _state.chartSelectedIdx = null;
        paint();
      };
    });

    container.querySelectorAll("[data-eq-idx]").forEach((dot) => {
      dot.onclick = () => {
        const idx = Number(dot.dataset.eqIdx);
        if (Number.isFinite(idx)) {
          _state.chartSelectedIdx = idx;
          paint();
        }
      };
    });

    container.querySelectorAll("[data-qchip]").forEach((btn) => {
      btn.onclick = () => {
        const mode = btn.dataset.qchip;
        if (mode === "kss" || mode === "lib") {
          _state.brokerFilter = mode;
          _state.typeFilter = "all";
        } else if (mode === "sbl") {
          _state.brokerFilter = "all";
          _state.typeFilter = "sbl";
        } else {
          _state.brokerFilter = "all";
          _state.typeFilter = "all";
        }
        _state.expandedRowKey = null;
        paint();
      };
    });

    container.querySelectorAll("[data-expand-row]").forEach((btn) => {
      btn.onclick = (e) => {
        e.stopPropagation();
        const key = btn.dataset.expandRow;
        _state.expandedRowKey = _state.expandedRowKey === key ? null : key;
        paint();
      };
    });

    container.querySelectorAll("[data-row-toggle]").forEach((rowEl) => {
      rowEl.onclick = (e) => {
        if (e.target.closest("button, a, select, input, [data-sym-actions]")) return;
        const key = rowEl.dataset.rowToggle;
        _state.expandedRowKey = _state.expandedRowKey === key ? null : key;
        paint();
      };
    });

    container.querySelectorAll("[data-jump-brokers]").forEach((btn) => {
      btn.onclick = () => navigate("brokers");
    });

    container.querySelectorAll("[data-smart-reconnect]").forEach((btn) => {
      btn.onclick = async () => {
        const slug = String(btn.dataset.smartReconnect || "").toLowerCase();
        if (!slug) return;
        const origHtml = btn.innerHTML;
        btn.disabled = true;
        btn.textContent = pickLang(`⏳ กำลังต่อ ${slug.toUpperCase()}...`, `⏳ Reconnecting ${slug.toUpperCase()}...`);
        try {
          const res = await miniappApi.loginBroker(slug, false);
          if (typeof refreshStatus === "function") {
            await refreshStatus(false);
          }
          const st = String(res?.result?.state || "").toUpperCase();
          if (res?.result?.healed_zero_otp) {
            toast(`✅ ${t("brokers.healedZeroOtp", { broker: slug.toUpperCase() })}`, "ok");
            await loadData(true);
            return;
          }
          if (st === "AUTHENTICATED") {
            toast(`✅ ${t("brokers.reconnectBroker", { broker: slug.toUpperCase() })}`, "ok");
            await loadData(true);
            return;
          }
          toast(
            pickLang(
              `📩 กรุณากรอกรหัส OTP ด้านบนเพื่อยืนยัน ${slug.toUpperCase()}`,
              `📩 Enter the OTP above to complete ${slug.toUpperCase()} sign-in`
            ),
            "ok"
          );
        } catch (err) {
          toast(`❌ ${err?.message || "Reconnect failed"}`, "err");
        } finally {
          if (btn.isConnected) {
            btn.disabled = false;
            btn.innerHTML = origHtml;
          }
        }
      };
    });

    container.querySelectorAll("[data-trade-go]").forEach((btn) => {
      btn.onclick = () => {
        _state.expandedRowKey = null;
        navigate("trade", JSON.parse(btn.dataset.tradeGo));
      };
    });

    container.querySelectorAll("[data-sbl-return]").forEach((btn) => {
      btn.onclick = () => {
        const payload = JSON.parse(btn.dataset.sblReturn);
        const refs = Array.isArray(payload.refs) ? payload.refs.filter(Boolean) : [];
        const fifoHint =
          refs.length > 1
            ? `FIFO อัตโนมัติ ${refs.length} สัญญา (${refs.slice(0, 3).join(", ")}${refs.length > 3 ? "…" : ""})`
            : refs.length === 1
              ? `สัญญา ${refs[0]}`
              : "FIFO อัตโนมัติ (ค้นหาจากชื่อหุ้น)";
        confirmSheet({
          title: `ยืนยันคืนหุ้น SBL ${payload.symbol}`,
          body: `ขอคืนหุ้นยืม ${payload.symbol} จำนวน ${fmtInt(payload.volume)} หุ้น (${fifoHint} · Krungsri Margin)`,
          confirmLabel: "ยืนยันคืนหุ้น",
          busyTitle: `⏳ กำลังคืนหุ้น SBL ${payload.symbol}...`,
          onConfirm: async () => {
            const res = await miniappApi.sblAction({
              action: "return",
              symbol: payload.symbol,
              volume: payload.volume,
              amount_mode: "volume",
            });
            const retRefs = Array.isArray(res.lots_returned)
              ? res.lots_returned.map((l) => l.ref_no).filter((r) => r && r !== payload.symbol)
              : [];
            const refNote = retRefs.length ? retRefs.join(", ") : "ค้นหาจากชื่อหุ้น";
            try {
              await loadData(true);
            } catch (_ignored) {
              // SBL return succeeded; keep result summary visible even if refresh lags.
            }
            return {
              ok: true,
              dryRun: Boolean(res.dry_run),
              title: res.dry_run ? "🧪 [DRY-RUN] คืนหุ้น SBL สำเร็จ" : "✅ คืนหุ้น SBL สำเร็จ",
              detail: `${payload.symbol} จำนวน ${fmtInt(res.volume)} หุ้น`,
              details: [
                { label: "หุ้น", value: payload.symbol },
                { label: "จำนวนที่คืน", value: `${fmtInt(res.volume)} หุ้น` },
                { label: "Ref.no", value: refNote },
                { label: "โหมด", value: res.dry_run ? "DRY-RUN" : "LIVE (MainSBL)" },
              ],
              ctas: [{ label: "🔄 โหลดพอร์ตซ้ำ", onClick: () => loadData(true) }],
              closeLabel: "ปิด",
            };
          },
        });
      };
    });
  };

  if ((!_state.data || _state.stale) && initialFetch) {
    _state.stale = false;
    await loadData(false);
  } else {
    paint();
  }
}
