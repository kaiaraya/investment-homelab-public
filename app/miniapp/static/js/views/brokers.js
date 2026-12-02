import { miniappApi } from "../api.js";
import { isEn, pickLang, t } from "../i18n.js";
import { svgIcon } from "../icons.js";
import { renderOtpWidget } from "../otp_widget.js";
import { markPortfolioStale } from "./portfolio.js";

const _uiState = {
  brokerAdv: { kss: false, lib: false },
  sysAdvOpen: false,
  ruleOpenTicks: null,
  ruleTicks: null,
  ruleAutoMinus10: null,
};

function _extractBrokerAcctNo(raw) {
  const txt = String(raw || "").trim();
  if (!txt || txt === "—" || txt === "-") return "";
  return txt.replace(/\s*\((?:margin|cash|credit[^)]*)\)\s*$/i, "").trim();
}

let _cooldownTimerId = null;

function _formatMmSs(totalSeconds) {
  const sec = Math.max(0, Math.ceil(Number(totalSeconds || 0)));
  const mm = Math.floor(sec / 60);
  const ss = String(sec % 60).padStart(2, "0");
  return `${mm}:${ss}`;
}

const _bkkDateFmt = new Intl.DateTimeFormat("en-CA", {
  timeZone: "Asia/Bangkok",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
});
const _bkkTimeFmt = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Bangkok",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});

function _formatHealthyExpiryText(expEpoch, expHhmm) {
  if (!expHhmm) return "";
  const nowMs = Date.now();
  const todayYmd = _bkkDateFmt.format(new Date(nowMs));
  const tmrYmd = _bkkDateFmt.format(new Date(nowMs + 86400 * 1000));
  if (Number(expEpoch || 0) > 0) {
    const expYmd = _bkkDateFmt.format(new Date(Number(expEpoch) * 1000));
    if (expYmd === todayYmd) {
      return t("brokers.validUntilPill", { time: expHhmm });
    }
    return t("brokers.validTomorrowPill", { time: expHhmm });
  }
  const nowHm = _bkkTimeFmt.format(new Date(nowMs));
  if (expHhmm <= nowHm) {
    return t("brokers.validTomorrowPill", { time: expHhmm });
  }
  return t("brokers.validUntilPill", { time: expHhmm });
}

function _resolveCooldownState(cdp, lp) {
  const wc = (cdp && cdp.waf_cooldown) || {};
  const lpPhase = String((lp && lp.phase) || "");
  const untilEpoch = Number(wc.cooldown_until || (lp && lp.cooldown_until) || 0);
  let remaining = 0;
  if (untilEpoch > 0) {
    remaining = Math.max(0, Math.ceil(untilEpoch - Date.now() / 1000));
  } else if (wc.active && Number(wc.remaining_seconds || 0) > 0) {
    remaining = Math.ceil(Number(wc.remaining_seconds));
  } else if (lpPhase === "cooldown_403" && Number(lp.cooldown_remaining_seconds || 0) > 0) {
    remaining = Math.ceil(Number(lp.cooldown_remaining_seconds));
  }
  const active = remaining > 0;
  const completed = !active && lpPhase === "cooldown_403";
  return { active, completed, remaining, untilEpoch };
}

function _stopCooldownTicker() {
  if (_cooldownTimerId !== null) {
    clearInterval(_cooldownTimerId);
    _cooldownTimerId = null;
  }
}

function _syncCooldownTicker(container, ctx) {
  _stopCooldownTicker();
  if (!container) return;
  const bannerEl = container.querySelector("[data-cooldown-until]");
  if (!bannerEl) return;
  const untilEpoch = Number(bannerEl.getAttribute("data-cooldown-until") || 0);
  if (!untilEpoch || untilEpoch <= Date.now() / 1000) return;

  _cooldownTimerId = setInterval(() => {
    if (!document.body.contains(bannerEl)) {
      _stopCooldownTicker();
      return;
    }
    const rem = Math.max(0, Math.ceil(untilEpoch - Date.now() / 1000));
    const mmss = _formatMmSs(rem);
    const badgeEl = container.querySelector("[data-cooldown-mmss]");
    if (badgeEl) {
      badgeEl.textContent = t("brokers.cooldownLeft", { time: mmss });
    }
    const btnLblEl = container.querySelector('[data-cooldown-btn-label="lib"]');
    if (btnLblEl) {
      btnLblEl.textContent = t("brokers.cooldownBtnWait", { time: mmss });
    }
    if (rem <= 0) {
      _stopCooldownTicker();
      if (ctx && typeof ctx.refreshStatus === "function") {
        ctx.refreshStatus();
      }
    }
  }, 1000);
}

function getLoginSteps() {
  return [
    { num: 1, label: pickLang("เปิดเบราว์เซอร์", "Launch") },
    { num: 2, label: pickLang("ส่งรหัสผ่าน", "Sign In") },
    { num: 3, label: pickLang("รอ OTP", "OTP") },
    { num: 4, label: pickLang("พร้อมใช้งาน", "Ready") },
  ];
}

function renderLoginStepper(lp, isAuth) {
  if (!lp) return "";
  const phase = String(lp.phase || "");
  if (phase === "idle" || (isAuth && phase === "authenticated")) return "";
  if (phase === "cooldown_403") return "";

  const isErr = phase === "error" || phase === "otp_rejected";
  const curStep = Number(lp.step || 0);
  const stepsHtml = getLoginSteps().map((st) => {
    const done = !isErr && curStep > st.num;
    const active = curStep === st.num && !isErr;
    const errHere = isErr && (curStep === st.num || (curStep === 0 && st.num === 2));
    const cls = errHere ? "is-error" : done ? "is-done" : active ? "is-current" : "";
    return `
      <div class="stepper-node ${cls}">
        <span class="stepper-dot">${errHere ? "!" : done ? "✓" : st.num}</span>
        <span class="stepper-lbl">${esc(st.label)}</span>
      </div>
    `;
  }).join("");

  const msgTxt = lp.error || lp.message || "";
  const retryBadge = Number(lp.attempt || 1) > 1 ? pickLang(` · ครั้งที่ ${lp.attempt}`, ` · Attempt ${lp.attempt}`) : "";
  return `
    <div class="login-stepper ${isErr ? "has-error" : ""}" data-login-stepper="${esc(lp.broker || "")}">
      <div class="stepper-track">${stepsHtml}</div>
      ${
        msgTxt
          ? `<div class="${isErr ? "broker-login-error" : "stepper-msg"}">${esc(msgTxt)}${esc(retryBadge)}</div>`
          : ""
      }
    </div>
  `;
}

function esc(val) {
  return String(val ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function stateBadge(state) {
  const s = String(state || "UNKNOWN").toUpperCase();
  if (s === "AUTHENTICATED") return { cls: "pill-green", label: t("brokers.online") };
  if (s === "SESSION_EXPIRED") return { cls: "pill-amber", label: t("brokers.expired") };
  if (s === "OTP_PAGE") return { cls: "pill-amber", label: t("brokers.awaitingOtp") };
  if (s === "LOGIN_PAGE") return { cls: "pill-amber", label: t("brokers.loggingIn") };
  if (s === "NO_TARGET_TAB") return { cls: "pill-amber", label: pickLang("ยังไม่เปิดหน้าเว็บ", "No Tab") };
  if (s === "DAEMON_DOWN") return { cls: "pill-red", label: t("brokers.offline") };
  return { cls: "pill-muted", label: esc(s) };
}

function renderBrokerCard(b, defaultSlug = "", lp = null, queueActive = false, data = null) {
  const slug = b.slug || defaultSlug;
  const cdp = b.cdp || {};
  const cd = slug === "lib" ? _resolveCooldownState(cdp, lp) : { active: false, completed: false, remaining: 0, untilEpoch: 0 };
  const mainState = cdp.state || (b.authenticated ? "AUTHENTICATED" : "DAEMON_DOWN");
  const isAuth = mainState === "AUTHENTICATED";
  const isWriteRevoked = slug === "lib" && Boolean(cdp.write_revoked);
  const isReadAlive = slug === "lib" && Boolean(cdp.read_alive);
  const expBeforeClose = slug === "lib" && isAuth && Boolean(cdp.expires_before_market_close);
  const expHhmm = slug === "lib" ? String(cdp.token_expires_hhmm || "").trim() : "";
  const badge = cd.active
    ? { cls: "pill-amber", label: esc(t("brokers.coolingDown")) }
    : isWriteRevoked && isReadAlive
      ? { cls: "pill-amber", label: esc(t("brokers.splitBrainPill")) }
      : expBeforeClose
        ? { cls: "pill-amber", label: esc(t("brokers.expiringTodayPill", { time: expHhmm || "17:15" })) }
        : stateBadge(mainState);
  const daemonUp = Boolean(cdp.daemon_up) || mainState !== "DAEMON_DOWN";
  const advOpen = Boolean(_uiState.brokerAdv[slug]);
  const loginActive = Boolean(lp && lp.is_active) && !isAuth;
  const hasError = (Boolean(lp && lp.phase === "error") || cd.completed) && !isAuth;

  const subStateText = (raw) => {
    const u = String(raw || "").toUpperCase();
    if (u === "AUTHENTICATED") return pickLang("พร้อมใช้", "Ready");
    if (u === "SESSION_EXPIRED") return pickLang("หมดอายุ", "Expired");
    if (u === "OTP_PAGE") return pickLang("รอ OTP", "OTP");
    if (u === "LOGIN_PAGE") return pickLang("กำลังเข้าระบบ", "Signing In");
    if (u === "DAEMON_DOWN") return pickLang("ออฟไลน์", "Offline");
    return raw;
  };
  const subPills = [];
  if (slug === "kss") {
    const strBadge = stateBadge(cdp.state || mainState);
    const sblState = (cdp.sbl && cdp.sbl.state) || "DAEMON_DOWN";
    const sblBadge = stateBadge(sblState);
    subPills.push(`<span class="pill ${strBadge.cls}">Streaming: ${esc(subStateText(cdp.state || mainState))}</span>`);
    subPills.push(`<span class="pill ${sblBadge.cls}">SBL: ${esc(subStateText(sblState))}</span>`);
  } else if (isWriteRevoked && isReadAlive && !cd.active) {
    subPills.push(`<span class="pill pill-green">${esc(t("brokers.readAliveSubPill"))}</span>`);
    subPills.push(`<span class="pill pill-amber">${esc(t("brokers.writeRevokedSubPill"))}</span>`);
    if (expHhmm) {
      const expPillTxt = _formatHealthyExpiryText(cdp.token_exp, expHhmm);
      if (expPillTxt) {
        subPills.push(`<span class="pill pill-muted" style="font-variant-numeric:tabular-nums">${esc(expPillTxt)}</span>`);
      }
    }
  } else {
    const portPillBadge = cd.active ? { cls: "pill-amber" } : stateBadge(mainState);
    const portTxt = cd.active ? t("brokers.coolingDown") : subStateText(mainState);
    subPills.push(`<span class="pill ${portPillBadge.cls}">${esc(pickLang("พอร์ต", "Portfolio"))}: ${esc(portTxt)}</span>`);
    if (isAuth && !cd.active) {
      subPills.push(`<span class="pill pill-green">${esc(t("brokers.writeReadySubPill"))}</span>`);
    }
    if (isAuth && expHhmm && !expBeforeClose) {
      const expPillTxt = _formatHealthyExpiryText(cdp.token_exp, expHhmm);
      if (expPillTxt) {
        subPills.push(`<span class="pill pill-muted" style="font-variant-numeric:tabular-nums">${esc(expPillTxt)}</span>`);
      }
    }
  }

  const pidTxt = cdp.pid ? `PID ${esc(cdp.pid)}` : "PID -";
  const hbTxt = b.heartbeat ? `Heartbeat ${esc(b.heartbeat)}` : "No heartbeat";
  const rawAcct = String(b.account || "").trim();
  const acctDisplay = rawAcct;
  const acctTxt = acctDisplay ? `${pickLang("บัญชี", "Account")} ${esc(acctDisplay)}` : "";

  const kssSwitchHtml =
    slug === "kss" && isAuth
      ? `
        <div class="broker-locked-note" id="brokers-kss-locked-badge">
          ${svgIcon("shield", 13)}
          <span>${esc(t("brokers.kssLockedBadge"))}</span>
        </div>
      `
      : "";

  const isExpired = mainState === "SESSION_EXPIRED";
  const brokerLabel = b.label || (slug === "kss" ? "Krungsri (KSS)" : "Liberator");
  const rawDrop = String(cdp.drop_reason || "").trim();
  const dropReason = isExpired
    ? (() => {
        if (!rawDrop) return t("brokers.expiredDefaultHint");
        const isEn = pickLang("th", "en") === "en";
        if (isEn && /[ก-๙]/.test(rawDrop)) {
          const codeMatch = rawDrop.match(/\((HTTP\s*\d+|code\s*[\w-]+)\)/i);
          const suffix = codeMatch ? ` (${codeMatch[1]})` : "";
          if (/ฟอร์มเข้าสู่ระบบ/.test(rawDrop)) {
            return `Session ended — redirected to sign-in screen${suffix}`;
          }
          if (/ล็อกอินซ้ำ|อุปกรณ์อื่น|หมดอายุ|ถูกยกเลิก|ถูกเพิกถอน|ถูกยึด/.test(rawDrop)) {
            return `Session expired or signed in on another device${suffix}`;
          }
          return t("brokers.expiredDefaultHint");
        }
        return rawDrop
          .replace(/^(Krungsri\s*\(KSS\)|Liberator\s*\(LIB\)|Liberator|KSS)\s*[:—-]?\s*/i, "")
          .trim() || t("brokers.expiredDefaultHint");
      })()
    : "";
  const expiredAlertHtml =
    isWriteRevoked && isReadAlive && !cd.active
      ? `
      <div class="broker-expired-strip" role="alert">
        ${svgIcon("alert", 14)}
        <span>${esc(t("brokers.splitBrainHint"))}</span>
      </div>
    `
      : isExpired
        ? `
      <div class="broker-expired-strip" role="alert">
        ${svgIcon("alert", 14)}
        <span>${esc(dropReason)}</span>
      </div>
    `
        : expBeforeClose
      ? `
      <div class="broker-expired-strip" role="status">
        ${svgIcon("alert", 14)}
        <span>${esc(t("brokers.expiringBeforeCloseHint", { time: expHhmm || "17:15" }))}</span>
      </div>
    `
      : cd.active
        ? `
      <div class="broker-cooldown-banner" role="status" data-cooldown-until="${esc(cd.untilEpoch || Math.ceil(Date.now() / 1000) + cd.remaining)}">
        <div class="broker-cooldown-head">
          <div class="broker-cooldown-title">${svgIcon("alert", 15)} <span>${esc(t("brokers.cooldownTitle"))}</span></div>
          <span class="broker-cooldown-timer" data-cooldown-mmss aria-live="off">${esc(t("brokers.cooldownLeft", { time: _formatMmSs(cd.remaining) }))}</span>
        </div>
        <div class="broker-cooldown-copy">${esc(t("brokers.cooldownHint"))}</div>
      </div>
    `
        : cd.completed
          ? `
      <div class="broker-expired-strip" role="status">
        ${svgIcon("refresh", 14)}
        <span>${esc(t("brokers.cooldownReadyHint"))}</span>
      </div>
    `
          : "";

  const isLibReclaim = slug === "lib" && (isExpired || isWriteRevoked) && !cd.active;
  const cdMmSs = cd.active ? _formatMmSs(cd.remaining) : "";
  const btnLabel = cd.active
    ? `${svgIcon("schedule", 14)} <span data-cooldown-btn-label="${esc(slug)}">${esc(t("brokers.cooldownBtnWait", { time: cdMmSs }))}</span>`
    : loginActive
      ? esc(t("common.loading"))
      : isLibReclaim
        ? `${svgIcon("key", 14)} ${esc(t("brokers.reclaimOtp"))}`
        : expBeforeClose
          ? `${svgIcon("refresh", 14)} ${esc(t("brokers.renewForDay"))}`
          : isExpired
            ? `${svgIcon("refresh", 14)} ${esc(t("brokers.reconnect"))}`
            : hasError
              ? esc(pickLang("ลองเข้าสู่ระบบใหม่", "Retry Sign In"))
              : daemonUp
                ? esc(t("brokers.resume"))
                : esc(t("brokers.login"));
  const btnCls = cd.active
    ? "btn-cooldown-wait"
    : expBeforeClose || isExpired || isWriteRevoked || hasError
      ? "btn-amber"
      : "btn-primary";
  const primaryBtnAction = isLibReclaim ? "reclaim-otp" : "login";

  const primaryActionHtml =
    isAuth && !expBeforeClose
      ? slug === "lib"
        ? `
      <div class="btn-row">
        <button class="btn btn-ghost" data-action="check-authority" data-broker="lib" type="button" ${cd.active || loginActive || queueActive ? "disabled" : ""}>
          ${svgIcon("shield", 14)} ${esc(t("brokers.checkAuthority"))}
        </button>
      </div>
    `
        : ""
      : `
      <div class="btn-row">
        <button class="btn ${btnCls}" data-action="${primaryBtnAction}" data-broker="${esc(slug)}" data-force="false" ${cd.active ? `data-cooldown-btn="${esc(slug)}"` : ""} type="button" ${cd.active || loginActive || queueActive ? "disabled" : ""}>
          ${btnLabel}
        </button>
      </div>
    `;

  const advPanelHtml = advOpen
    ? `
      <div class="adv-panel" data-broker-adv-panel="${esc(slug)}">
        <div class="meta-row" style="margin:0">
          <span>Port :${esc(b.port)}</span>
          <span>${pidTxt}</span>
          <span>${hbTxt}</span>
        </div>
        <div class="btn-row">
          ${
            slug === "lib"
              ? `<button class="btn btn-amber" data-action="force-fresh-otp" data-broker="lib" type="button" ${cd.active || loginActive ? "disabled" : ""}>${svgIcon("key", 14)} ${esc(t("brokers.forceFreshOtp"))}</button>`
              : `${
                  isAuth
                    ? `<button class="btn btn-primary" data-action="login" data-broker="${esc(slug)}" data-force="false" type="button">${esc(t("brokers.resume"))}</button>`
                    : ""
                }
                <button class="btn btn-amber" data-action="force-login" data-broker="${esc(slug)}" type="button">${esc(t("brokers.relogin"))}</button>`
          }
          ${
            daemonUp
              ? `<button class="btn btn-ghost" data-action="stop" data-broker="${esc(slug)}" type="button">${esc(pickLang("หยุดโปรเซส", "Stop"))}</button>`
              : ""
          }
        </div>
      </div>
    `
    : "";

  return `
    <section class="card" data-broker-card="${esc(slug)}">
      <div class="card-head">
        <div>
          <div class="card-title">${svgIcon("brokers", 16)} ${esc(b.label || slug.toUpperCase())}</div>
          ${acctTxt ? `<div class="muted" style="font-size:11.5px">${acctTxt}</div>` : ""}
        </div>
        <span class="pill ${badge.cls}">${badge.label}</span>
      </div>
      <div class="sub-pills">${subPills.join("")}</div>
      ${expiredAlertHtml}
      ${kssSwitchHtml}
      ${renderLoginStepper(lp, isAuth)}
      ${primaryActionHtml}
      <button class="adv-toggle" data-broker-adv="${esc(slug)}" type="button" aria-expanded="${advOpen ? "true" : "false"}">
        <span>${svgIcon("sliders", 13)} ${esc(pickLang("ตั้งค่าเพิ่มเติม", "Advanced"))} ${advOpen ? svgIcon("chevronDown", 13) : svgIcon("chevronRight", 13)}</span>
        <span class="muted" style="font-weight:500">${esc(
          isAuth
            ? pickLang("เชื่อมต่ออยู่", "Online")
            : isExpired
              ? ""
              : daemonUp
                ? badge.label
                : t("brokers.daemonOff")
        )}</span>
      </button>
      ${advPanelHtml}
    </section>
  `;
}

function resolveEffectiveOtp(data, ctx) {
  const pendingOtp = data && data.pending_otp;
  const focusOtp = Boolean(ctx && ctx.params && ctx.params.focus === "otp");
  const showOtpBox = Boolean(pendingOtp) || focusOtp;
  const effectivePending =
    pendingOtp ||
    (focusOtp
      ? {
          broker: "KRUNGSRI",
          broker_label: "กรอก OTP ล่าสุด",
          ref: null,
          expires_in_seconds: 180,
          submitted: false,
        }
      : null);
  return { showOtpBox, effectivePending };
}

/** Update only #brokers-otp-card in-place so OTP never gets stuck and dropdowns never close. */
export function syncBrokersOtpSlot(container, data, ctx) {
  if (!container) return false;
  const card = container.querySelector("#brokers-otp-card");
  const host = container.querySelector("#brokers-otp-host");
  if (!card || !host) return false;
  const { showOtpBox, effectivePending } = resolveEffectiveOtp(data, ctx);
  if (!showOtpBox || !effectivePending) {
    card.classList.add("hidden");
    renderOtpWidget(host, { pending: null });
    return true;
  }
  card.classList.remove("hidden");
  renderOtpWidget(host, {
    pending: effectivePending,
    compact: false,
    error: (ctx && ctx.otpError) || "",
    prefix: "card-otp",
    onSubmit: (otp, broker) =>
      ctx && ctx.submitOtp
        ? ctx.submitOtp(otp, broker)
        : miniappApi.submitOtp(otp, broker).then(() => ctx && ctx.refreshStatus && ctx.refreshStatus()),
  });
  return true;
}

function _sigLoginProg(item) {
  if (!item) return null;
  return {
    phase: item.phase || "",
    step: item.step || 0,
    error: item.error || "",
    ref: item.ref || "",
    attempt: item.attempt || 1,
    cdActive: Number(item.cooldown_remaining_seconds || 0) > 0,
    cdUntil: item.cooldown_until || 0,
  };
}

/** Deterministic snapshot key so idle 3s polls skip redundant DOM wipes. */
export function brokersRenderSignature(data, ctx) {
  const brokers = (data && data.brokers) || {};
  const kss = brokers.kss || {};
  const lib = brokers.lib || {};
  const lp = (data && data.login_progress) || {};
  const pending = data && data.pending_otp;
  const qa = (ctx && ctx.queueAll) || {};
  return JSON.stringify({
    kss: {
      auth: Boolean(kss.authenticated),
      acct: kss.account || "",
      state: kss.cdp?.state || "",
      drop: kss.cdp?.drop_reason || "",
      sbl: kss.cdp?.sbl?.state || "",
      pid: _uiState.brokerAdv.kss ? kss.cdp?.pid || "" : "",
      hb: _uiState.brokerAdv.kss ? kss.heartbeat || "" : "",
    },
    lib: {
      auth: Boolean(lib.authenticated),
      acct: lib.account || "",
      state: lib.cdp?.state || "",
      drop: lib.cdp?.drop_reason || "",
      writeRevoked: Boolean(lib.cdp?.write_revoked),
      readAlive: Boolean(lib.cdp?.read_alive),
      expClose: Boolean(lib.cdp?.expires_before_market_close),
      expHm: lib.cdp?.token_expires_hhmm || "",
      cdActive: Boolean(lib.cdp?.waf_cooldown?.active),
      cdUntil: lib.cdp?.waf_cooldown?.cooldown_until || 0,
      pid: _uiState.brokerAdv.lib ? lib.cdp?.pid || "" : "",
      hb: _uiState.brokerAdv.lib ? lib.heartbeat || "" : "",
    },
    lp: { kss: _sigLoginProg(lp.kss), lib: _sigLoginProg(lp.lib) },
    relay: data?.otp_relay || null,
    ks: Boolean(data?.kill_switch?.is_active),
    pending: pending ? { broker: pending.broker || "", ref: pending.ref || "", sub: Boolean(pending.submitted) } : null,
    focusOtp: Boolean(ctx?.params?.focus === "otp"),
    otpError: (ctx && ctx.otpError) || "",
    qa: { active: Boolean(qa.active), step: qa.step || "", error: qa.error || "" },
    kssActive: data?.kss_active_account || "",
    kssAccounts: data?.kss_accounts || null,
    routing: data?.account_routing || null,
    rules: data?.trading_rules || null,
    adv: { ..._uiState.brokerAdv, sys: _uiState.sysAdvOpen },
  });
}

export function renderBrokersView(container, data, ctx) {
  const brokers = (data && data.brokers) || {};
  const kss = brokers.kss || { slug: "kss", label: "Krungsri (KSS)", port: 9333, cdp: {} };
  const lib = brokers.lib || { slug: "lib", label: "Liberator", port: 9334, cdp: {} };
  const lp = (data && data.login_progress) || {};
  const relay = (data && data.otp_relay) || {};
  const queueAll = ctx.queueAll || { active: false, step: null, error: null };

  const libCdTop = _resolveCooldownState(lib.cdp || {}, lp.lib);
  const bothOfflineActionable = !kss.authenticated && !lib.authenticated && !libCdTop.active;
  const showConnectAllCard = Boolean(queueAll.active || queueAll.error || bothOfflineActionable);
  const { showOtpBox, effectivePending } = resolveEffectiveOtp(data, ctx);

  const otpHtml = `<section class="card card-otp ${showOtpBox ? "" : "hidden"}" id="brokers-otp-card"><div id="brokers-otp-host"></div></section>`;

  const connectAllHtml =
    !showConnectAllCard
      ? ""
      : `
      <section class="card card-connect-all">
        ${
          queueAll.active
            ? `
            <div class="card-head" style="margin-bottom:6px">
              <div class="card-title">${esc(t("brokers.connectingAll"))}</div>
              <span class="pill pill-amber">${queueAll.step === "lib" ? "2/2 LIB" : "1/2 KSS"}</span>
            </div>
            <div class="muted" style="font-size:12px;margin-bottom:8px">
              ${esc(queueAll.step === "lib" ? pickLang("Krungsri พร้อมแล้ว กำลังต่อ Liberator...", "Krungsri ready — connecting Liberator...") : pickLang("กำลังเชื่อมต่อ Krungsri ก่อน จากนั้นจะต่อ Liberator ให้อัตโนมัติ", "Connecting Krungsri first, then Liberator automatically."))}
            </div>
            <button id="cancel-connect-all-btn" class="btn btn-ghost btn-sm" type="button">${esc(t("sheet.cancel"))}</button>
          `
            : `
            <div class="btn-row">
              <button id="connect-all-btn" class="btn btn-primary" type="button">
                ${svgIcon("key", 15)} ${esc(t("brokers.connectAll"))}
              </button>
            </div>
            ${
              queueAll.error
                ? `<div class="broker-login-error" style="margin-top:8px">${esc(pickLang(`หยุดที่ ${String(queueAll.step || "").toUpperCase()}: ${queueAll.error}`, `Stopped at ${String(queueAll.step || "").toUpperCase()}: ${queueAll.error}`))}</div>`
                : ""
            }
          `
        }
      </section>
    `;

  const relayPill = relay.ready
    ? `<span class="pill pill-green">${esc(pickLang(`พร้อม (${relay.channel || "miniapp"})`, `Ready (${relay.channel || "miniapp"})`))}</span>`
    : `<span class="pill pill-red">${esc(pickLang(`ไม่พร้อม (${relay.reason || "disabled"})`, `Unavailable (${relay.reason || "disabled"})`))}</span>`;

  const routing = (data && data.account_routing) || {};
  const shortAcctNo = _extractBrokerAcctNo(routing.short_account_no || kss.account || "");
  const longAcctNo = _extractBrokerAcctNo(routing.long_account_no || lib.account || "");

  const routingCardHtml = `
    <section class="card" id="brokers-routing-card">
      <div class="card-head" style="margin-bottom:6px">
        <div class="card-title">${svgIcon("shield", 16)} ${esc(t("brokers.routingTitle"))}</div>
        <span class="pill pill-sky">${esc(t("brokers.routingLockedPill"))}</span>
      </div>
      <div class="muted" style="font-size:12px;margin-bottom:10px">
        ${esc(t("brokers.routingDesc"))}
      </div>
      <div class="routing-locked-list">
        <div class="routing-locked-row" data-routing-side="short">
          <div class="routing-locked-role">
            <span class="pill pill-amber">SHORT</span>
            <span class="routing-locked-role-text">${esc(t("brokers.routingShortRole"))}</span>
          </div>
          <div class="routing-locked-target">
            <div class="routing-locked-broker">${esc(t("brokers.routingKssCredit"))}</div>
            ${shortAcctNo ? `<div class="routing-locked-acct tabular-nums">${esc(t("brokers.routingAcctNo", { acct: shortAcctNo }))}</div>` : ""}
          </div>
        </div>
        <div class="routing-locked-row" data-routing-side="long">
          <div class="routing-locked-role">
            <span class="pill pill-green">LONG</span>
            <span class="routing-locked-role-text">${esc(t("brokers.routingLongRole"))}</span>
          </div>
          <div class="routing-locked-target">
            <div class="routing-locked-broker">${esc(t("brokers.routingLibCash"))}</div>
            ${longAcctNo ? `<div class="routing-locked-acct tabular-nums">${esc(t("brokers.routingAcctNo", { acct: longAcctNo }))}</div>` : ""}
          </div>
        </div>
      </div>
    </section>
  `;

  const trRules = (data && data.trading_rules) || {
    short_open_uptick_ticks: 1,
    short_uptick_ticks: 0,
    auto_minus10_strict: true,
    auto_strict_details: [],
    auto_strict_symbols: [],
  };
  const activeOpenTicks =
    _uiState.ruleOpenTicks !== null
      ? Number(_uiState.ruleOpenTicks)
      : trRules.short_open_uptick_ticks !== undefined
        ? (Number(trRules.short_open_uptick_ticks) === 1 ? 1 : 0)
        : 1;
  const activeRuleTicks =
    _uiState.ruleTicks !== null
      ? Number(_uiState.ruleTicks)
      : Number(trRules.short_uptick_ticks) === 1
        ? 1
        : 0;
  const autoMinus10 =
    _uiState.ruleAutoMinus10 !== null
      ? Boolean(_uiState.ruleAutoMinus10)
      : trRules.auto_minus10_strict !== false;
  const autoDetails = Array.isArray(trRules.auto_strict_details) ? trRules.auto_strict_details : [];
  const autoAsOf = trRules.auto_strict_as_of || "";
  const autoBadgesHtml = !autoMinus10
    ? `<span class="muted" style="font-size:11px">${esc(pickLang("ปิดตรวจ -10% อัตโนมัติ", "Auto -10% check off"))}</span>`
    : autoDetails.length
      ? autoDetails
          .map((d) => `<span class="pill pill-amber">${esc(d.symbol)} (${Number(d.pct_change).toFixed(1)}%)</span>`)
          .join(" ")
      : `<span class="muted" style="font-size:11px">${esc(
          pickLang(
            `ไม่พบหุ้นปิดร่วง ≤ -10% ล่าสุด${autoAsOf ? ` (${autoAsOf})` : ""}`,
            `No stocks down ≤ -10% recently${autoAsOf ? ` (${autoAsOf})` : ""}`
          )
        )}</span>`;

  container.innerHTML = `
    ${otpHtml}
    ${connectAllHtml}
    ${renderBrokerCard(kss, "kss", lp.kss || null, Boolean(queueAll.active), data)}
    ${renderBrokerCard(lib, "lib", lp.lib || null, Boolean(queueAll.active), data)}
    ${routingCardHtml}
    <section class="card">
      <div class="card-head">
        <div class="field-row" style="gap:8px">
          <div class="card-title">${svgIcon("sliders", 16)} ${esc(pickLang("กฎการเทรดและระบบ", "Trading Rules & System"))}</div>
        </div>
        <button class="pill-btn pill-sky" data-action="refresh" type="button">${svgIcon("refresh", 13)} ${esc(t("common.refresh"))}</button>
      </div>
      <button id="brokers-sys-adv-toggle" class="adv-toggle" type="button" aria-expanded="${_uiState.sysAdvOpen ? "true" : "false"}">
        <span>${svgIcon("sliders", 13)} ${esc(pickLang("ตั้งค่าระบบและกฎการเทรด", "System & Trading Rules"))} ${_uiState.sysAdvOpen ? svgIcon("chevronDown", 13) : svgIcon("chevronRight", 13)}</span>
        <span class="muted" style="font-weight:500">${esc(pickLang("กฎ Short Sell · ระบบ", "Short Rules · System"))}</span>
      </button>
      ${
        _uiState.sysAdvOpen
          ? `<div id="brokers-sys-adv-panel" class="adv-panel">
               <div class="field-col" style="padding:10px;border-radius:10px;border:1px solid var(--border);background:var(--bg-canvas)">
                 <div class="field-row" style="justify-content:space-between;margin-bottom:4px">
                   <strong style="font-size:12.5px">${esc(pickLang("กฎ Short Sell (SET Uptick)", "Short Sell Policy (SET Uptick)"))}</strong>
                   <span class="pill ${activeRuleTicks === 0 ? "pill-green" : "pill-amber"}">Open +${activeOpenTicks} · Nego +${activeRuleTicks}</span>
                 </div>
                 <label class="field-label" for="rule-open-uptick-select">${esc(pickLang("ตอนเปิด Short ใหม่ (Suggest / Quick)", "New Short Entry (Suggest / Quick)"))}</label>
                 <select id="rule-open-uptick-select" class="select-input">
                   <option value="1" ${activeOpenTicks === 1 ? "selected" : ""}>+1 Strict Uptick (Last+1 / Offer 2)</option>
                   <option value="0" ${activeOpenTicks === 0 ? "selected" : ""}>+0 Zero-Plus (≥ Last)</option>
                 </select>
                 <label class="field-label" for="rule-uptick-select" style="margin-top:6px">${esc(pickLang("ตอนต่อราคา Short (Orders / Auto-Nego)", "Short Price Amend (Orders / Auto-Nego)"))}</label>
                 <select id="rule-uptick-select" class="select-input">
                   <option value="0" ${activeRuleTicks === 0 ? "selected" : ""}>+0 Zero-Plus (Last · Bid1=Last)</option>
                   <option value="1" ${activeRuleTicks === 1 ? "selected" : ""}>+1 Strict Uptick (${esc(pickLang("ทุกตัว > Last", "All > Last"))})</option>
                 </select>
                 <label class="toggle-row" for="rule-auto-minus10" style="margin-top:6px">
                   <input id="rule-auto-minus10" type="checkbox" ${autoMinus10 ? "checked" : ""}>
                   <span>${esc(pickLang("ตรวจหุ้นปิดร่วง ≥ 10% เมื่อวานอัตโนมัติ (ปรับ Nego เป็น +1)", "Auto-enforce +1 Nego for stocks down ≥ 10% yesterday"))}</span>
                 </label>
                 <div id="rule-auto-strict-list" class="field-row" style="gap:5px;flex-wrap:wrap;margin-top:4px">${autoBadgesHtml}</div>
                 <button id="rule-save-btn" class="btn btn-primary btn-sm" type="button" style="margin-top:8px">${esc(pickLang("บันทึกกฎ Short Sell", "Save Short Sell Rules"))}</button>
               </div>
               <div class="meta-row" style="margin:0">
                 <span>OTP Relay: ${relayPill}</span>
                 <span>Build: <span class="pill pill-muted">v${esc(ctx.assetVersion || "dev")}</span></span>
               </div>
               <button class="btn btn-ghost" data-action="hard-reload" type="button">${svgIcon("refresh", 14)} ${esc(pickLang("โหลดหน้าเว็บใหม่ (Clear WebView)", "Reload App (Clear WebView)"))}</button>
             </div>`
          : ""
      }
    </section>
  `;

  container.querySelectorAll("[data-broker-adv]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const slug = btn.dataset.brokerAdv;
      _uiState.brokerAdv[slug] = !_uiState.brokerAdv[slug];
      renderBrokersView(container, data, ctx);
    });
  });

  const sysAdvBtn = container.querySelector("#brokers-sys-adv-toggle");
  if (sysAdvBtn) {
    sysAdvBtn.addEventListener("click", () => {
      _uiState.sysAdvOpen = !_uiState.sysAdvOpen;
      renderBrokersView(container, data, ctx);
    });
  }

  const otpHost = container.querySelector("#brokers-otp-host");
  if (otpHost && effectivePending) {
    renderOtpWidget(otpHost, {
      pending: effectivePending,
      compact: false,
      error: ctx.otpError || "",
      prefix: "card-otp",
      onSubmit: (otp, broker) =>
        ctx.submitOtp
          ? ctx.submitOtp(otp, broker)
          : miniappApi.submitOtp(otp, broker).then(() => ctx.refreshStatus()),
    });
  }

  const connectAllBtn = container.querySelector("#connect-all-btn");
  if (connectAllBtn && ctx.startConnectAllQueue) {
    connectAllBtn.addEventListener("click", () => ctx.startConnectAllQueue());
  }
  const cancelAllBtn = container.querySelector("#cancel-connect-all-btn");
  if (cancelAllBtn && ctx.cancelConnectAllQueue) {
    cancelAllBtn.addEventListener("click", () => ctx.cancelConnectAllQueue());
  }

  const ruleOpenSel = container.querySelector("#rule-open-uptick-select");
  if (ruleOpenSel) {
    ruleOpenSel.addEventListener("change", () => {
      _uiState.ruleOpenTicks = Number(ruleOpenSel.value) === 1 ? 1 : 0;
    });
  }
  const ruleSel = container.querySelector("#rule-uptick-select");
  if (ruleSel) {
    ruleSel.addEventListener("change", () => {
      _uiState.ruleTicks = Number(ruleSel.value) === 1 ? 1 : 0;
    });
  }
  const ruleMinus10El = container.querySelector("#rule-auto-minus10");
  if (ruleMinus10El) {
    ruleMinus10El.addEventListener("change", () => {
      _uiState.ruleAutoMinus10 = Boolean(ruleMinus10El.checked);
    });
  }
  const ruleSaveBtn = container.querySelector("#rule-save-btn");
  if (ruleSaveBtn) {
    ruleSaveBtn.addEventListener("click", async () => {
      const openTicks = Number(container.querySelector("#rule-open-uptick-select")?.value) === 1 ? 1 : 0;
      const ticks = Number(container.querySelector("#rule-uptick-select")?.value) === 1 ? 1 : 0;
      const autoMinus = Boolean(container.querySelector("#rule-auto-minus10")?.checked ?? true);
      const orig = ruleSaveBtn.innerHTML;
      ruleSaveBtn.disabled = true;
      ruleSaveBtn.textContent = "⏳ กำลังบันทึก...";
      try {
        const res = await miniappApi.saveTradingRules({
          short_open_uptick_ticks: openTicks,
          short_uptick_ticks: ticks,
          auto_minus10_strict: autoMinus,
        });
        _uiState.ruleOpenTicks = null;
        _uiState.ruleTicks = null;
        _uiState.ruleAutoMinus10 = null;
        await ctx.refreshStatus();
        const saved = (res && res.trading_rules) || {};
        const autoCnt = Array.isArray(saved.auto_strict_symbols) ? saved.auto_strict_symbols.length : 0;
        const detail = `เปิด +${openTicks} · ต่อ +${ticks}${autoMinus ? ` · Auto -10% (${autoCnt} ตัว)` : ""}`;
        ctx.toast(`✅ บันทึกกฎ Short Sell แล้ว (${detail})`, "ok");
        if (ctx.setLastResult) ctx.setLastResult({ kind: "ok", title: "✅ บันทึกกฎ Short Sell แล้ว", detail });
      } catch (err) {
        ctx.toast(`❌ ${err.message}`, "err");
        if (ctx.setLastResult) ctx.setLastResult({ kind: "err", title: "❌ บันทึกกฎ Short Sell ไม่สำเร็จ", detail: err.message });
      } finally {
        ruleSaveBtn.disabled = false;
        ruleSaveBtn.innerHTML = orig;
      }
    });
  }

  container.querySelectorAll("[data-action]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const act = btn.dataset.action;
      const broker = btn.dataset.broker;
      if (act === "refresh") {
        await ctx.refreshStatus(true);
        return;
      }
      if (act === "hard-reload") {
        const url = new URL(window.location.href);
        url.searchParams.set("tab", "brokers");
        url.searchParams.set("_r", String(Date.now()));
        window.location.replace(url.toString());
        return;
      }
      if (act === "login") {
        await runBrokerAction(btn, () => miniappApi.loginBroker(broker, false, false), ctx, `เริ่ม Login ${broker.toUpperCase()}...`);
        return;
      }
      if (act === "reclaim-otp") {
        await runBrokerAction(
          btn,
          () => miniappApi.loginBroker(broker, false, true),
          ctx,
          t("brokers.reclaimOtp")
        );
        return;
      }
      if (act === "check-authority") {
        const origHtml = btn.innerHTML;
        btn.disabled = true;
        btn.textContent = `⏳ ${t("brokers.checkingAuthority")}`;
        try {
          const chk = await miniappApi.checkBrokerAuthority(broker);
          try {
            await ctx.refreshStatus(true);
          } catch (_ignored) {}
          if (chk && chk.ok) {
            const okMsg = chk.message || t("brokers.authorityOkToast");
            ctx.toast(`✅ ${okMsg}`, "ok");
            if (ctx.setLastResult) ctx.setLastResult({ kind: "ok", title: `✅ ${t("brokers.checkAuthority")}`, detail: okMsg });
          } else if (chk && chk.write_revoked) {
            const revMsg = chk.message || t("brokers.authorityRevokedToast");
            ctx.toast(`⚠️ ${t("brokers.authorityRevokedToast")}`, "err");
            if (ctx.setLastResult) ctx.setLastResult({ kind: "warn", title: `⚠️ ${t("brokers.splitBrainPill")}`, detail: revMsg });
          } else {
            const warnMsg = (chk && chk.message) || t("common.actionFailed");
            ctx.toast(`⚠️ ${warnMsg}`, chk && chk.waf_blocked ? "ok" : "err");
            if (ctx.setLastResult) ctx.setLastResult({ kind: chk && chk.waf_blocked ? "warn" : "err", title: `⚠️ ${t("brokers.checkAuthority")}`, detail: warnMsg });
          }
        } catch (err) {
          ctx.toast(`❌ ${err.message}`, "err");
          if (ctx.setLastResult) ctx.setLastResult({ kind: "err", title: `❌ ${t("brokers.checkAuthority")}`, detail: err.message });
        } finally {
          btn.disabled = false;
          btn.innerHTML = origHtml;
        }
        return;
      }
      if (act === "force-fresh-otp") {
        ctx.confirmSheet({
          title: t("brokers.forceFreshTitle"),
          body: t("brokers.forceFreshBody"),
          confirmLabel: `🔑 ${t("brokers.forceFreshConfirm")}`,
          danger: true,
          busyTitle: `⏳ ${t("brokers.reclaimOtp")}...`,
          onConfirm: () =>
            runBrokerAction(
              btn,
              () => miniappApi.loginBroker(broker, false, true),
              ctx,
              t("brokers.reclaimOtp"),
              { modalMode: true }
            ),
        });
        return;
      }
      if (act === "force-login") {
        ctx.confirmSheet({
          title: `ยืนยัน Force Login (${broker.toUpperCase()})`,
          body: "จะปิด Chrome CDP เดิมแล้วเปิดใหม่พร้อมเข้าระบบ (อาจส่ง SMS OTP ตาม Invariant 9) ยืนยันหรือไม่?",
          confirmLabel: "⚡ Force Login",
          danger: true,
          busyTitle: `⏳ กำลัง Force Login ${broker.toUpperCase()}...`,
          onConfirm: () =>
            runBrokerAction(btn, () => miniappApi.loginBroker(broker, true), ctx, `Force Login ${broker.toUpperCase()}`, { modalMode: true }),
        });
        return;
      }
      if (act === "stop") {
        ctx.confirmSheet({
          title: `ปิดพัก Chrome CDP (${broker.toUpperCase()})`,
          body: "ปิดบราวเซอร์เพื่อคืน RAM โดย Gateway :8000 ยังคงออนไลน์ 24 ชม.",
          confirmLabel: "🛑 ปิดพัก Chrome",
          busyTitle: `⏳ กำลังปิดพัก ${broker.toUpperCase()}...`,
          onConfirm: () =>
            runBrokerAction(btn, () => miniappApi.stopBroker(broker), ctx, `ปิดพัก ${broker.toUpperCase()} แล้ว`, { modalMode: true }),
        });
        return;
      }
    });
  });

  _syncCooldownTicker(container, ctx);
}

async function runBrokerAction(btn, fn, ctx, successTitle, { modalMode = false } = {}) {
  const orig = btn.innerHTML;
  btn.disabled = true;
  if (!modalMode) btn.textContent = pickLang("⏳ กำลังส่ง...", "⏳ Sending...");
  try {
    const res = await fn();
    const state = res?.result?.state || (res?.kill_switch?.is_active !== undefined ? (res.kill_switch.is_active ? "HALTED" : "NORMAL") : "");
    const statusVal = String(res?.result?.status || "").toLowerCase();
    const lpPhase = String(res?.result?.login_progress?.phase || "");
    const lpErr = res?.result?.error || res?.result?.login_progress?.error;
    if (statusVal === "cooldown_403" || String(state).toUpperCase() === "COOLDOWN_403" || lpPhase === "cooldown_403") {
      try {
        await ctx.refreshStatus(true);
      } catch (_ignored) {}
      throw new Error(lpErr || t("brokers.cooldownHint"));
    }
    const failed =
      res?.ok === false ||
      statusVal === "crashed" ||
      statusVal === "timeout" ||
      String(state).toUpperCase() === "DAEMON_DOWN" ||
      res?.result?.login_progress?.phase === "error";
    if (failed) {
      throw new Error(
        lpErr ||
          res?.detail ||
          pickLang(
            `ไม่สามารถเปิดระบบได้ (สถานะ: ${state || statusVal || "FAILED"})`,
            `Unable to start session (state: ${state || statusVal || "FAILED"})`
          )
      );
    }
    const detail = state ? `${pickLang("สถานะ", "State")}: ${state}` : (res?.message || "");
    try {
      await ctx.refreshStatus(true);
    } catch (_ignored) {}
    if (modalMode) {
      return {
        ok: true,
        title: `✅ ${successTitle}`,
        detail: detail || successTitle,
        details: state ? [{ label: pickLang("สถานะล่าสุด", "Latest State"), value: String(state) }] : [],
        closeLabel: pickLang("ปิด", "Close"),
      };
    }
    const healedZeroOtp = Boolean(res?.result?.healed_zero_otp);
    const resolvedTitle = healedZeroOtp
      ? t("brokers.healedZeroOtp", { broker: "KSS" })
      : successTitle;
    const msg = `✅ ${resolvedTitle}${state && !healedZeroOtp ? ` (${state})` : ""}`;
    ctx.toast(msg, "ok");
    if (ctx.setLastResult) ctx.setLastResult({ kind: "ok", title: `✅ ${resolvedTitle}`, detail });
    return undefined;
  } catch (err) {
    if (modalMode) throw err;
    ctx.toast(`❌ ${err.message}`, "err");
    if (ctx.setLastResult) {
      ctx.setLastResult({
        kind: "err",
        title: pickLang("❌ ดำเนินการไม่สำเร็จ", "❌ Action failed"),
        detail: err.message,
      });
    }
    return undefined;
  } finally {
    btn.disabled = false;
    btn.innerHTML = orig;
  }
}
