// RichMeWell Alert Hub PWA (Warm Ivory & Forest, TH/EN parity, Platform Onboarding Guard)

const BASE = (() => {
  const meta = document.querySelector('meta[name="alerts-base"]');
  const raw = (meta ? meta.getAttribute("content") : "/alerts/") || "/alerts/";
  return raw.endsWith("/") ? raw : `${raw}/`;
})();

const LANG_KEY = "rmw_alerts_lang";

const I18N = {
  th: {
    brandTitle: "RichMeWell Alert Hub",
    brandSub: "ศูนย์แจ้งเตือนแบบเรียลไทม์",
    devicesBtn: "อุปกรณ์",
    logoutBtn: "ออก",
    loading: "กำลังเตรียมศูนย์แจ้งเตือน...",
    drawerTitle: "อุปกรณ์และสิทธิ์รับแจ้งเตือน",
    drawerSub: "จัดการ Web Push บนเครื่องนี้และอุปกรณ์ที่เชื่อมต่อ",
    closeAria: "ปิดหน้าต่าง",
    lineTitle: "เปิดในเบราว์เซอร์ภายนอกก่อน",
    linePill: "เบราว์เซอร์ภายใน LINE",
    lineDesc: "เบราว์เซอร์ในแอป LINE ไม่รองรับการติดตั้ง PWA และ Web Push กรุณาเปิดลิงก์นี้ใน Safari หรือ Chrome",
    lineOpenBtn: "เปิดในเบราว์เซอร์ภายนอก",
    lineCopyBtn: "คัดลอกลิงก์",
    lineCopied: "คัดลอกลิงก์แล้ว วางใน Safari หรือ Chrome ได้เลย",
    iosTitle: "ติดตั้งแอปบนหน้าจอโฮม iPhone ก่อน",
    iosPill: "iOS Safari · แยกที่เก็บข้อมูล",
    iosDesc: "iOS Safari แยกคุกกี้การล็อกอินและสิทธิ์รับแจ้งเตือนระหว่างหน้าเว็บ Safari กับแอปหน้าจอโฮม กรุณาเพิ่มแอปลงหน้าจอโฮมก่อนเข้าสู่ระบบ LINE",
    iosStep1Title: "1. แตะปุ่ม แชร์ (Share)",
    iosStep1Text: "กดไอคอนสี่เหลี่ยมมีลูกศรชี้ขึ้นที่แถบด้านล่างของ Safari",
    iosStep2Title: "2. เลือก \"เพิ่มไปยังหน้าจอโฮม\"",
    iosStep2Text: "เลื่อนลงแล้วแตะ Add to Home Screen จากนั้นกด เพิ่ม (Add)",
    iosStep3Title: "3. เปิดจากไอคอนบนหน้าจอโฮม",
    iosStep3Text: "ปิดหน้าต่าง Safari แล้วเปิด RMW Alerts จากไอคอนใหม่เพื่อเข้าสู่ระบบ LINE และรับ Push",
    loginTitle: "เข้าสู่ระบบ RichMeWell Alert Hub",
    loginDesc: "เชื่อมต่อด้วยบัญชี LINE ที่ได้รับสิทธิ์จาก RichMeWell Admin (@678clhio) เพื่อดูห้องแจ้งเตือนและเปิดรับ Web Push",
    loginBtn: "เข้าสู่ระบบด้วย LINE",
    loginNotConfigured: "ยังไม่ได้ตั้งค่า LINE_LOGIN_CHANNEL_ID บนเซิร์ฟเวอร์",
    loginHint: "สิทธิ์เข้าถึงห้อง #trade, #trust และ #shop อ้างอิงจาก Charter อัตโนมัติ",
    authErrorPrefix: "ไม่สามารถเข้าสู่ระบบ: ",
    roomsLabelPrefix: "ห้องที่ได้รับสิทธิ์: ",
    pushEnableBtn: "เปิดรับแจ้งเตือนบนเครื่องนี้",
    pushTestBtn: "ส่งแจ้งเตือนทดสอบ",
    pushManageBtn: "จัดการอุปกรณ์",
    pushReadyTitle: "พร้อมรับแจ้งเตือนบนเครื่องนี้แล้ว",
    pushReadyDesc: "อุปกรณ์นี้จะรับ Push ตามห้องและระดับความสำคัญที่ตั้งค่าไว้",
    pushNeedTitle: "ยังไม่ได้เปิดรับแจ้งเตือนบนเครื่องนี้",
    pushNeedDesc: "กดปุ่มด้านข้างเพื่ออนุญาต Web Push จากเบราว์เซอร์",
    pushDeniedTitle: "เบราว์เซอร์ปิดกั้นการแจ้งเตือนอยู่",
    pushDeniedDesc: "กรุณาอนุญาต Notifications สำหรับเว็บไซต์นี้ในการตั้งค่าเบราว์เซอร์หรือ iOS Settings",
    pushUnsupportedTitle: "เบราว์เซอร์นี้ไม่รองรับ Web Push",
    pushUnsupportedDesc: "ยังคงอ่านข้อความย้อนหลังในแต่ละห้องได้ตามปกติ",
    pushSubscribedOk: "เปิดรับแจ้งเตือนบนเครื่องนี้เรียบร้อยแล้ว",
    pushSubscribeFail: "ไม่สามารถเปิดรับแจ้งเตือนได้: ",
    pushTestOk: "ส่งแจ้งเตือนทดสอบแล้ว",
    pushTestFail: "ส่งแจ้งเตือนทดสอบไม่สำเร็จ",
    roomTrade: "#trade เทรด",
    roomTrust: "#trust กองทุน",
    roomShop: "#shop ร้านค้า",
    markReadBtn: "อ่านทั้งหมดแล้ว",
    markReadOk: "อัปเดตสถานะอ่านแล้ว",
    mutedOn: "ปิดเสียงแจ้งเตือนอยู่",
    mutedOff: "เปิดเสียงแจ้งเตือน",
    sevInfo: "ทุกระดับ (Info+)",
    sevWarning: "เตือนขึ้นไป (Warning+)",
    sevCritical: "วิกฤตเท่านั้น (Critical)",
    sevPillInfo: "ข้อมูล",
    sevPillWarning: "เตือน",
    sevPillCritical: "วิกฤต",
    openDetail: "เปิดดูรายละเอียด",
    emptyRoom: "ยังไม่มีรายการแจ้งเตือนในห้องนี้",
    noRooms: "บัญชีนี้ยังไม่ได้รับสิทธิ์เข้าถึงห้องแจ้งเตือนใดๆ",
    prefsSaved: "บันทึกการตั้งค่าห้องแล้ว",
    devicesSectionTitle: "อุปกรณ์ที่ลงทะเบียนรับแจ้งเตือน",
    noDevices: "ยังไม่มีอุปกรณ์ที่ลงทะเบียน Push",
    removeDeviceBtn: "ลบออก",
    deviceRemoved: "ลบอุปกรณ์ออกแล้ว",
    deviceThisBrowser: "เบราว์เซอร์นี้",
    createdPrefix: "ลงทะเบียน: ",
    loggedOutToast: "ออกจากระบบแล้ว",
  },
  en: {
    brandTitle: "RichMeWell Alert Hub",
    brandSub: "Real-Time Multi-Room Alerts",
    devicesBtn: "Devices",
    logoutBtn: "Sign Out",
    loading: "Preparing Alert Hub...",
    drawerTitle: "Devices & Push Settings",
    drawerSub: "Manage Web Push permission on this device and linked browsers",
    closeAria: "Close drawer",
    lineTitle: "Open in External Browser First",
    linePill: "LINE In-App Browser",
    lineDesc: "LINE's built-in browser blocks PWA installation and Web Push. Please open this page in Safari or Chrome.",
    lineOpenBtn: "Open in External Browser",
    lineCopyBtn: "Copy Link",
    lineCopied: "Link copied. Paste it in Safari or Chrome.",
    iosTitle: "Add to iPhone Home Screen First",
    iosPill: "iOS Safari · Storage Isolated",
    iosDesc: "iOS Safari isolates login cookies and push permissions from Home Screen apps. Add this app to your Home Screen before signing in with LINE.",
    iosStep1Title: "1. Tap Share in Safari",
    iosStep1Text: "Tap the square-with-arrow Share button on Safari's toolbar.",
    iosStep2Title: "2. Choose \"Add to Home Screen\"",
    iosStep2Text: "Scroll down, tap Add to Home Screen, then confirm Add.",
    iosStep3Title: "3. Launch from the Home Screen Icon",
    iosStep3Text: "Close Safari and open RMW Alerts from your Home Screen icon to sign in with LINE and enable Push.",
    loginTitle: "Sign in to RichMeWell Alert Hub",
    loginDesc: "Authenticate with your authorized RichMeWell Admin (@678clhio) LINE account to view alert rooms and receive Web Push.",
    loginBtn: "Continue with LINE Login",
    loginNotConfigured: "LINE_LOGIN_CHANNEL_ID is not configured on the gateway.",
    loginHint: "Access to #trade, #trust, and #shop rooms is enforced by the Admin Charter.",
    authErrorPrefix: "Sign-in failed: ",
    roomsLabelPrefix: "Authorized rooms: ",
    pushEnableBtn: "Enable Push on This Device",
    pushTestBtn: "Send Test Alert",
    pushManageBtn: "Manage Devices",
    pushReadyTitle: "Push notifications are enabled on this device",
    pushReadyDesc: "You will receive real-time alerts filtered by your per-room settings.",
    pushNeedTitle: "Push notifications are not enabled on this device",
    pushNeedDesc: "Tap the button to grant browser Web Push permission.",
    pushDeniedTitle: "Notifications are blocked in this browser",
    pushDeniedDesc: "Allow Notifications for this site in your browser or iOS Settings.",
    pushUnsupportedTitle: "Web Push is unavailable in this browser",
    pushUnsupportedDesc: "You can still browse real-time alert history in each authorized room.",
    pushSubscribedOk: "Push notifications enabled on this device.",
    pushSubscribeFail: "Failed to enable Push: ",
    pushTestOk: "Test alert dispatched.",
    pushTestFail: "Test alert failed.",
    roomTrade: "#trade Trading",
    roomTrust: "#trust Trust",
    roomShop: "#shop Shop",
    markReadBtn: "Mark All Read",
    markReadOk: "Marked room as read.",
    mutedOn: "Muted",
    mutedOff: "Sound Alerts On",
    sevInfo: "All (Info+)",
    sevWarning: "Warning & Critical",
    sevCritical: "Critical Only",
    sevPillInfo: "Info",
    sevPillWarning: "Warning",
    sevPillCritical: "Critical",
    openDetail: "Open Details",
    emptyRoom: "No alerts in this room yet.",
    noRooms: "This account currently has no authorized alert rooms.",
    prefsSaved: "Room preferences updated.",
    devicesSectionTitle: "Registered Push Devices",
    noDevices: "No registered Push devices yet.",
    removeDeviceBtn: "Remove",
    deviceRemoved: "Device removed.",
    deviceThisBrowser: "This Browser",
    createdPrefix: "Registered: ",
    loggedOutToast: "Signed out.",
  },
};

const EVENT_KEY_LABELS = {
  order_matched: { th: "จับคู่คำสั่งแล้ว", en: "Order Matched" },
  critical_error: { th: "ข้อผิดพลาดวิกฤต", en: "Critical Error" },
  broker_session_drop: { th: "เซสชันโบรกเกอร์หลุด", en: "Broker Session Drop" },
  broker_session_expiring: { th: "เซสชันโบรกเกอร์ใกล้หมดอายุ", en: "Session Expiring" },
  daily_manual: { th: "รันแผนประจำวัน", en: "Daily Manual Run" },
  daily_eod_sync_fail: { th: "ซิงก์ปิดตลาดล้มเหลว", en: "EOD Sync Failed" },
  daily_eod_sync_ok: { th: "ซิงก์ปิดตลาดสำเร็จ", en: "EOD Sync Complete" },
  daily_morning: { th: "แผนลงทุนภาคเช้า", en: "Morning Plan" },
  weekly_run: { th: "สรุปรายสัปดาห์", en: "Weekly Pipeline" },
  snapshot_hitl_ready: { th: "พร้อมสร้าง Snapshot", en: "Snapshot Ready" },
  premarket_login_reminder: { th: "เตือนเข้าสู่ระบบก่อนเปิดตลาด", en: "Pre-Market Login" },
  runbook_exit: { th: "ส่งคำสั่งขายอัตโนมัติ", en: "Runbook Auto-Exit" },
  suggest_entry_ready: { th: "หุ้นเข้าเกณฑ์เปิดไม้", en: "Entry Signal Ready" },
  post_close_sbl: { th: "คืนหุ้น SBL หลังปิดตลาด", en: "Post-Close SBL" },
  eod_summary: { th: "สรุปปิดตลาด EOD", en: "EOD Summary" },
  auto_nego_amended: { th: "ปรับราคาอัตโนมัติ", en: "Auto-Nego Amended" },
  trust_admin: { th: "งานดูแลกองทุน", en: "Trust Admin" },
  trust_registration_request: { th: "คำขอสมัครผู้ลงทุน", en: "Registration Request" },
  trust_plan_change_request: { th: "คำขอเปลี่ยนแผน", en: "Plan Change Request" },
  trust_deposit_notice: { th: "แจ้งฝากเงินลงทุน", en: "Deposit Notice" },
  trust_withdrawal_request: { th: "คำขอถอนเงินกองทุน", en: "Withdrawal Request" },
  shop_order: { th: "ออเดอร์ร้านค้า", en: "Shop Order" },
  shop_order_paid: { th: "ชำระเงินสำเร็จ", en: "Order Paid" },
  shop_order_slip_pending: { th: "รอตรวจสลิป", en: "Slip Review Pending" },
  shop_slip_pending: { th: "รอตรวจสลิป", en: "Slip Review Pending" },
  shop_event: { th: "อัปเดตร้านค้า", en: "Shop Update" },
  pwa_test: { th: "ทดสอบแจ้งเตือน", en: "Test Notification" },
};

function formatEventKeyLabel(eventKey) {
  const key = String(eventKey || "").trim();
  if (!key) return "";
  const entry = EVENT_KEY_LABELS[key.toLowerCase()];
  if (entry) return entry[state.lang] || entry.en || entry.th;
  return key
    .replace(/[_-]+/g, " ")
    .replace(/\s+/g, " ")
    .trim()
    .replace(/\b[a-z]/g, (ch) => ch.toUpperCase());
}

function formatMaskedEndpoint(sub) {
  const raw = String((sub && (sub.endpoint_preview || sub.endpoint)) || "").trim();
  if (!raw) return "";
  if (!/^https?:\/\//i.test(raw)) return raw;
  try {
    const u = new URL(raw);
    const host = (u.hostname || "").toLowerCase();
    const segs = u.pathname.split("/").filter(Boolean);
    const lastSeg = segs.length ? segs[segs.length - 1] : "";
    const tail = lastSeg.length > 14 ? lastSeg.slice(-14) : lastSeg;
    const provider = host.includes("fcm.googleapis.com")
      ? "FCM"
      : host.includes("push.apple.com")
      ? "Apple Push"
      : host.includes("mozilla.com")
      ? "Mozilla Push"
      : host.includes("notify.windows.com")
      ? "Windows Push"
      : host || "Web Push";
    return tail ? `${provider} · ...${tail}` : provider;
  } catch {
    const clean = raw.replace(/\.{3,}$/, "");
    const tail = clean.slice(-14);
    return tail ? `...${tail}` : "";
  }
}

const state = {
  lang: localStorage.getItem(LANG_KEY) === "en" ? "en" : "th",
  session: null,
  rooms: [],
  activeRoom: null,
  messagesByRoom: {},
  prefsByRoom: {},
  subscriptions: [],
  vapidPublicKey: null,
  drawerOpen: false,
  swRegistration: null,
  browserSubscribed: false,
};

function t(key) {
  return (I18N[state.lang] && I18N[state.lang][key]) || I18N.th[key] || key;
}

function escapeHtml(raw) {
  return String(raw ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function showToast(msg, isError = false) {
  const root = document.getElementById("toast-root");
  if (!root) return;
  const el = document.createElement("div");
  el.className = isError ? "toast is-error" : "toast";
  el.textContent = msg;
  root.appendChild(el);
  setTimeout(() => {
    el.remove();
  }, 3200);
}

function detectPlatform() {
  const ua = navigator.userAgent || "";
  const isLineInApp = /Line\//i.test(ua);
  const isIOS =
    /iPad|iPhone|iPod/i.test(ua) ||
    (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  const isStandalone = Boolean(
    (window.matchMedia && window.matchMedia("(display-mode: standalone)").matches) ||
      window.navigator.standalone === true
  );
  return { ua, isLineInApp, isIOS, isStandalone };
}

function formatTimestamp(tsSec) {
  if (!tsSec) return "-";
  try {
    const dt = new Date(Number(tsSec) * 1000);
    return dt.toLocaleString(state.lang === "en" ? "en-GB" : "th-TH", {
      timeZone: "Asia/Bangkok",
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch {
    return String(tsSec);
  }
}

function urlBase64ToUint8Array(base64String) {
  const padding = "=".repeat((4 - (base64String.length % 4)) % 4);
  const base64 = (base64String + padding).replace(/-/g, "+").replace(/_/g, "/");
  const rawData = atob(base64);
  const outputArray = new Uint8Array(rawData.length);
  for (let i = 0; i < rawData.length; ++i) {
    outputArray[i] = rawData.charCodeAt(i);
  }
  return outputArray;
}

async function apiJson(path, options = {}) {
  const resp = await fetch(`${BASE}${path}`, {
    credentials: "same-origin",
    headers: {
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
    ...options,
  });
  const text = await resp.text();
  let data = {};
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    data = { detail: text };
  }
  if (!resp.ok) {
    const err = new Error(data.detail || `HTTP ${resp.status}`);
    err.status = resp.status;
    throw err;
  }
  return data;
}

function syncChromeText() {
  document.documentElement.lang = state.lang;
  const setTxt = (id, val) => {
    const el = document.getElementById(id);
    if (el) el.textContent = val;
  };
  setTxt("brand-title", t("brandTitle"));
  setTxt("brand-sub", t("brandSub"));
  setTxt("devices-btn-label", t("devicesBtn"));
  setTxt("logout-label", t("logoutBtn"));
  setTxt("drawer-title", t("drawerTitle"));
  setTxt("drawer-subtitle", t("drawerSub"));
  setTxt("loading-label", t("loading"));
  setTxt("devices-count-badge", String(state.subscriptions.length));

  const langBtn = document.getElementById("lang-toggle-btn");
  if (langBtn) langBtn.textContent = state.lang === "th" ? "EN" : "TH";

  const devBtn = document.getElementById("devices-drawer-btn");
  const outBtn = document.getElementById("logout-btn");
  const authed = Boolean(state.session && state.session.authenticated);
  if (devBtn) devBtn.classList.toggle("hidden", !authed);
  if (outBtn) outBtn.classList.toggle("hidden", !authed);
}

function buildExternalBrowserUrl() {
  const url = new URL(window.location.href);
  url.searchParams.set("openExternalBrowser", "1");
  return url.toString();
}

function renderLineInAppGuard() {
  const main = document.getElementById("main-content");
  const extUrl = buildExternalBrowserUrl();
  main.innerHTML = `
    <section class="card guard-hero" data-guard="line-inapp">
      <div class="guard-badge-row">
        <div class="guard-icon-circle is-warn" aria-hidden="true">
          <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>
            <polyline points="15 3 21 3 21 9"/>
            <line x1="10" y1="14" x2="21" y2="3"/>
          </svg>
        </div>
        <div>
          <span class="pill pill-warn">${escapeHtml(t("linePill"))}</span>
          <h1 class="section-title" style="margin-top:6px;">${escapeHtml(t("lineTitle"))}</h1>
        </div>
      </div>
      <p class="section-desc">${escapeHtml(t("lineDesc"))}</p>
      <div class="url-box">${escapeHtml(extUrl)}</div>
      <div class="action-stack">
        <a id="open-ext-browser-btn" class="btn btn-primary btn-block" href="${escapeHtml(extUrl)}" target="_blank" rel="noopener noreferrer">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>
            <polyline points="15 3 21 3 21 9"/>
            <line x1="10" y1="14" x2="21" y2="3"/>
          </svg>
          <span>${escapeHtml(t("lineOpenBtn"))}</span>
        </a>
        <button id="copy-ext-url-btn" class="btn btn-secondary btn-block" type="button">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <rect x="9" y="9" width="13" height="13" rx="2"/>
            <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>
          </svg>
          <span>${escapeHtml(t("lineCopyBtn"))}</span>
        </button>
      </div>
    </section>
  `;
  const copyBtn = document.getElementById("copy-ext-url-btn");
  if (copyBtn) {
    copyBtn.addEventListener("click", async () => {
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          await navigator.clipboard.writeText(extUrl);
        }
        showToast(t("lineCopied"));
      } catch {
        showToast(t("lineCopied"));
      }
    });
  }
}

function renderIosOnboardingWizard() {
  const main = document.getElementById("main-content");
  main.innerHTML = `
    <section class="card guard-hero" data-guard="ios-safari">
      <div class="guard-badge-row">
        <div class="guard-icon-circle" aria-hidden="true">
          <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <path d="M4 12v8a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-8"/>
            <polyline points="16 6 12 2 8 6"/>
            <line x1="12" y1="2" x2="12" y2="15"/>
          </svg>
        </div>
        <div>
          <span class="pill pill-forest">${escapeHtml(t("iosPill"))}</span>
          <h1 class="section-title" style="margin-top:6px;">${escapeHtml(t("iosTitle"))}</h1>
        </div>
      </div>
      <p class="section-desc">${escapeHtml(t("iosDesc"))}</p>
      <div class="wizard-steps">
        <div class="wizard-step">
          <span class="step-num tabular-nums">1</span>
          <div class="step-body">
            <div class="step-title">${escapeHtml(t("iosStep1Title"))}</div>
            <div class="step-text">${escapeHtml(t("iosStep1Text"))}</div>
          </div>
        </div>
        <div class="wizard-step">
          <span class="step-num tabular-nums">2</span>
          <div class="step-body">
            <div class="step-title">${escapeHtml(t("iosStep2Title"))}</div>
            <div class="step-text">${escapeHtml(t("iosStep2Text"))}</div>
          </div>
        </div>
        <div class="wizard-step">
          <span class="step-num tabular-nums">3</span>
          <div class="step-body">
            <div class="step-title">${escapeHtml(t("iosStep3Title"))}</div>
            <div class="step-text">${escapeHtml(t("iosStep3Text"))}</div>
          </div>
        </div>
      </div>
    </section>
  `;
}

function renderLoginScreen(authError = "") {
  const main = document.getElementById("main-content");
  const configured = Boolean(state.session && state.session.line_login_configured);
  main.innerHTML = `
    <section class="card login-card guard-hero">
      <div class="guard-badge-row">
        <div class="guard-icon-circle" aria-hidden="true">
          <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <rect x="3" y="11" width="18" height="11" rx="2"/>
            <path d="M7 11V7a5 5 0 0 1 10 0v4"/>
          </svg>
        </div>
        <div>
          <h1 class="section-title">${escapeHtml(t("loginTitle"))}</h1>
          <p class="section-desc">${escapeHtml(t("loginDesc"))}</p>
        </div>
      </div>
      ${
        authError
          ? `<div class="card-subtle" style="border-color:#FCA5A5;background:var(--status-loss-bg);color:var(--status-loss-text);font-size:13px;font-weight:600;">${escapeHtml(
              t("authErrorPrefix") + authError
            )}</div>`
          : ""
      }
      ${
        configured
          ? `<a class="btn btn-primary btn-block" href="${escapeHtml(BASE)}auth/line/login">${escapeHtml(t("loginBtn"))}</a>`
          : `<button class="btn btn-primary btn-block" type="button" disabled>${escapeHtml(t("loginNotConfigured"))}</button>`
      }
      <p class="section-desc" style="font-size:12px;">${escapeHtml(t("loginHint"))}</p>
    </section>
  `;
}

function roomLabel(room) {
  if (room === "trade") return t("roomTrade");
  if (room === "trust") return t("roomTrust");
  if (room === "shop") return t("roomShop");
  return `#${room}`;
}

function severityPillHtml(sev) {
  if (sev === "critical") return `<span class="pill pill-loss">${escapeHtml(t("sevPillCritical"))}</span>`;
  if (sev === "warning") return `<span class="pill pill-warn">${escapeHtml(t("sevPillWarning"))}</span>`;
  return `<span class="pill pill-forest">${escapeHtml(t("sevPillInfo"))}</span>`;
}

function pushStatusMeta() {
  const supported =
    typeof window !== "undefined" &&
    "Notification" in window &&
    "serviceWorker" in navigator &&
    "PushManager" in window;
  if (!supported) {
    return { kind: "unsupported", title: t("pushUnsupportedTitle"), desc: t("pushUnsupportedDesc") };
  }
  const perm = Notification.permission;
  if (perm === "denied") {
    return { kind: "denied", title: t("pushDeniedTitle"), desc: t("pushDeniedDesc") };
  }
  if (perm === "granted" && state.subscriptions.length > 0) {
    return { kind: "ready", title: t("pushReadyTitle"), desc: t("pushReadyDesc") };
  }
  return { kind: "prompt", title: t("pushNeedTitle"), desc: t("pushNeedDesc") };
}

function renderPushBannerHtml() {
  const meta = pushStatusMeta();
  const cls =
    meta.kind === "ready"
      ? "push-banner is-ready"
      : meta.kind === "denied"
      ? "push-banner is-warn"
      : "push-banner";

  let actions = "";
  if (meta.kind === "prompt") {
    actions += `<button id="enable-push-btn" class="btn btn-primary" type="button">${escapeHtml(t("pushEnableBtn"))}</button>`;
  }
  if (state.subscriptions.length > 0 || meta.kind === "ready") {
    actions += `<button id="test-push-btn" class="btn btn-secondary" type="button">${escapeHtml(t("pushTestBtn"))}</button>`;
  }
  actions += `<button id="manage-devices-inline-btn" class="btn btn-ghost" type="button">${escapeHtml(t("pushManageBtn"))}</button>`;

  return `
    <section class="${cls}">
      <div class="push-banner-info">
        <div class="push-banner-title">${escapeHtml(meta.title)}</div>
        <div class="push-banner-desc">${escapeHtml(meta.desc)}</div>
      </div>
      <div class="push-banner-actions">${actions}</div>
    </section>
  `;
}

function renderAuthenticatedApp() {
  const main = document.getElementById("main-content");
  const user = (state.session && state.session.user) || { name: "-", authorized_rooms: [] };
  const initial = (user.name || "R").trim().slice(0, 1).toUpperCase();
  const authorizedSummary = (user.authorized_rooms || []).map((r) => `#${r}`).join(" · ") || "-";

  let roomsSectionHtml = "";
  if (!state.rooms.length) {
    roomsSectionHtml = `<section class="card empty-state">${escapeHtml(t("noRooms"))}</section>`;
  } else {
    const tabsHtml = state.rooms
      .map((r) => {
        const isActive = r.room === state.activeRoom;
        const unread = Number(r.unread_count || 0);
        const badge = unread > 0 ? `<span class="tab-badge tabular-nums">${unread}</span>` : "";
        return `
          <button class="tab-btn ${isActive ? "is-active" : ""}" data-room="${escapeHtml(r.room)}" type="button">
            <span>${escapeHtml(roomLabel(r.room))}</span>
            ${badge}
          </button>
        `;
      })
      .join("");

    const activeSummary = state.rooms.find((r) => r.room === state.activeRoom) || state.rooms[0];
    const pref = state.prefsByRoom[activeSummary.room] || {
      muted: activeSummary.muted,
      min_severity: activeSummary.min_severity || "info",
    };
    const msgs = state.messagesByRoom[activeSummary.room] || [];

    const feedHtml = msgs.length
      ? msgs
          .map((m) => {
            const sevClass = `sev-${escapeHtml(m.severity || "info")}`;
            const eventLabel = formatEventKeyLabel(m.event_key);
            const eventTag = eventLabel ? `<span class="pill pill-muted">${escapeHtml(eventLabel)}</span>` : "";
            const cta = m.action_url
              ? `<div class="alert-cta-row"><a class="btn btn-secondary btn-compact" href="${escapeHtml(
                  m.action_url
                )}" target="_blank" rel="noopener noreferrer">${escapeHtml(t("openDetail"))}</a></div>`
              : "";
            return `
              <article class="alert-card ${sevClass}">
                <div class="alert-card-head">
                  <div class="alert-card-tags">
                    ${severityPillHtml(m.severity)}
                    ${eventTag}
                  </div>
                  <span class="alert-time tabular-nums">${escapeHtml(formatTimestamp(m.created_at))}</span>
                </div>
                <div class="alert-title">${escapeHtml(m.title)}</div>
                <div class="alert-body">${escapeHtml(m.body)}</div>
                ${cta}
              </article>
            `;
          })
          .join("")
      : `<div class="card empty-state">${escapeHtml(t("emptyRoom"))}</div>`;

    roomsSectionHtml = `
      <nav class="rooms-tabs" aria-label="Alert Rooms">${tabsHtml}</nav>
      <section class="card">
        <div class="room-toolbar">
          <div class="room-heading-group">
            <h2 class="section-title" style="margin:0;">${escapeHtml(roomLabel(activeSummary.room))}</h2>
            <span class="pill pill-muted tabular-nums">${Number(activeSummary.unread_count || 0)}</span>
          </div>
          <div class="room-controls-group">
            <button id="mark-read-btn" class="btn btn-secondary btn-compact" type="button">${escapeHtml(
              t("markReadBtn")
            )}</button>
            <button id="toggle-mute-btn" class="btn ${pref.muted ? "btn-danger-outline" : "btn-ghost"} btn-compact" type="button">
              ${escapeHtml(pref.muted ? t("mutedOn") : t("mutedOff"))}
            </button>
            <select id="min-severity-select" class="select-control" aria-label="Minimum alert severity">
              <option value="info" ${pref.min_severity === "info" ? "selected" : ""}>${escapeHtml(t("sevInfo"))}</option>
              <option value="warning" ${pref.min_severity === "warning" ? "selected" : ""}>${escapeHtml(
                t("sevWarning")
              )}</option>
              <option value="critical" ${pref.min_severity === "critical" ? "selected" : ""}>${escapeHtml(
                t("sevCritical")
              )}</option>
            </select>
          </div>
        </div>
      </section>
      <section class="alerts-list">${feedHtml}</section>
    `;
  }

  const safePic = /^https?:\/\//i.test(String(user.picture || "").trim())
    ? String(user.picture).trim()
    : "";
  const nickname = String(user.nickname || "").trim();

  main.innerHTML = `
    <section class="card user-banner">
      <div class="user-meta">
        <div class="user-avatar" aria-hidden="true">
          <span class="user-avatar-initials">${escapeHtml(initial)}</span>
          ${safePic ? `<img class="user-avatar-img" src="${escapeHtml(safePic)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : ""}
        </div>
        <div class="user-copy">
          <div class="user-name-row">
            <span class="user-name">${escapeHtml(user.name)}</span>
            ${nickname ? `<span class="user-nickname-pill">${escapeHtml(nickname)}</span>` : ""}
          </div>
          <div class="user-rooms-summary">${escapeHtml(t("roomsLabelPrefix") + authorizedSummary)}</div>
        </div>
      </div>
      <span class="pill pill-forest tabular-nums">${escapeHtml(t("devicesBtn"))}: ${state.subscriptions.length}</span>
    </section>
    ${renderPushBannerHtml()}
    ${roomsSectionHtml}
  `;

  bindMainHandlers();
  if (state.drawerOpen) renderDrawer();
}

function renderDrawer() {
  const backdrop = document.getElementById("devices-backdrop");
  const body = document.getElementById("drawer-body");
  if (!backdrop || !body) return;
  backdrop.classList.toggle("hidden", !state.drawerOpen);
  if (!state.drawerOpen) return;

  const meta = pushStatusMeta();
  const listHtml = state.subscriptions.length
    ? state.subscriptions
        .map(
          (sub) => `
          <div class="device-row">
            <div class="device-meta">
              <div class="device-name">${escapeHtml(sub.device_label || t("deviceThisBrowser"))}</div>
              <div class="device-detail tabular-nums">${escapeHtml(
                t("createdPrefix") + formatTimestamp(sub.created_at)
              )}</div>
              <div class="device-detail">${escapeHtml(formatMaskedEndpoint(sub))}</div>
            </div>
            <button class="btn btn-danger-outline btn-compact delete-sub-btn" data-sub-id="${escapeHtml(
              sub.id
            )}" type="button">${escapeHtml(t("removeDeviceBtn"))}</button>
          </div>
        `
        )
        .join("")
    : `<div class="card empty-state">${escapeHtml(t("noDevices"))}</div>`;

  body.innerHTML = `
    <div class="card">
      <div class="push-banner-title">${escapeHtml(meta.title)}</div>
      <div class="push-banner-desc" style="margin-bottom:12px;">${escapeHtml(meta.desc)}</div>
      <div class="action-stack">
        ${
          meta.kind === "prompt" || (meta.kind === "ready" && !state.browserSubscribed)
            ? `<button id="drawer-enable-push-btn" class="btn btn-primary btn-block" type="button">${escapeHtml(
                t("pushEnableBtn")
              )}</button>`
            : ""
        }
        ${
          state.subscriptions.length > 0
            ? `<button id="drawer-test-push-btn" class="btn btn-secondary btn-block" type="button">${escapeHtml(
                t("pushTestBtn")
              )}</button>`
            : ""
        }
      </div>
    </div>
    <div>
      <h3 class="section-title" style="font-size:15px;">${escapeHtml(t("devicesSectionTitle"))}</h3>
      <div class="alerts-list">${listHtml}</div>
    </div>
  `;

  const enBtn = document.getElementById("drawer-enable-push-btn");
  if (enBtn) enBtn.addEventListener("click", handleEnablePush);
  const testBtn = document.getElementById("drawer-test-push-btn");
  if (testBtn) testBtn.addEventListener("click", handleTestPush);
  body.querySelectorAll(".delete-sub-btn").forEach((btn) => {
    btn.addEventListener("click", () => handleDeleteSubscription(btn.dataset.subId));
  });
}

function bindMainHandlers() {
  document.querySelectorAll("img.user-avatar-img").forEach((img) => {
    img.addEventListener("error", () => {
      img.remove();
    }, { once: true });
  });

  const enableBtn = document.getElementById("enable-push-btn");
  if (enableBtn) enableBtn.addEventListener("click", handleEnablePush);
  const testBtn = document.getElementById("test-push-btn");
  if (testBtn) testBtn.addEventListener("click", handleTestPush);
  const manageBtn = document.getElementById("manage-devices-inline-btn");
  if (manageBtn) {
    manageBtn.addEventListener("click", () => {
      state.drawerOpen = true;
      renderDrawer();
    });
  }

  document.querySelectorAll(".tab-btn[data-room]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const nextRoom = btn.dataset.room;
      if (!nextRoom || nextRoom === state.activeRoom) return;
      state.activeRoom = nextRoom;
      await loadRoomMessages(nextRoom);
      renderAuthenticatedApp();
    });
  });

  const markBtn = document.getElementById("mark-read-btn");
  if (markBtn) markBtn.addEventListener("click", handleMarkRoomRead);
  const muteBtn = document.getElementById("toggle-mute-btn");
  if (muteBtn) muteBtn.addEventListener("click", handleToggleMute);
  const sevSelect = document.getElementById("min-severity-select");
  if (sevSelect) sevSelect.addEventListener("change", handleSeverityChange);
}

async function detectBrowserPushState() {
  if (!("serviceWorker" in navigator) || !("PushManager" in window)) return;
  try {
    const reg = await navigator.serviceWorker.getRegistration(BASE);
    if (reg) {
      state.swRegistration = reg;
      const sub = await reg.pushManager.getSubscription();
      state.browserSubscribed = Boolean(sub);
    }
  } catch {
    state.browserSubscribed = false;
  }
}

async function handleEnablePush() {
  if (!("Notification" in window) || !("serviceWorker" in navigator) || !("PushManager" in window)) {
    showToast(t("pushUnsupportedTitle"), true);
    return;
  }
  try {
    const perm = await Notification.requestPermission();
    if (perm !== "granted") {
      renderAuthenticatedApp();
      showToast(t("pushDeniedTitle"), true);
      return;
    }

    const reg =
      state.swRegistration ||
      (await navigator.serviceWorker.register(`${BASE}sw.js`, { scope: BASE }));
    state.swRegistration = reg;
    await navigator.serviceWorker.ready;

    const vapid = await apiJson("api/vapid-public-key");
    const pubKey = vapid.public_key || vapid.publicKey;
    state.vapidPublicKey = pubKey;

    const targetKey = urlBase64ToUint8Array(pubKey);
    let sub = await reg.pushManager.getSubscription();
    if (sub && sub.options && sub.options.applicationServerKey) {
      const existingKey = new Uint8Array(sub.options.applicationServerKey);
      const keysMatch =
        existingKey.length === targetKey.length &&
        existingKey.every((b, idx) => b === targetKey[idx]);
      if (!keysMatch) {
        try {
          await sub.unsubscribe();
        } catch {
          // ignore stale unsubscribe error
        }
        sub = null;
      }
    }
    if (!sub) {
      sub = await reg.pushManager.subscribe({
        userVisibleOnly: true,
        applicationServerKey: targetKey,
      });
    }

    const rawSub = sub.toJSON();
    const deviceLabel = `${navigator.platform || "Web"} · ${
      /iPhone|iPad/i.test(navigator.userAgent)
        ? "iOS PWA"
        : /Android/i.test(navigator.userAgent)
        ? "Android"
        : "Desktop"
    }`;
    await apiJson("api/subscriptions", {
      method: "POST",
      body: JSON.stringify({
        endpoint: rawSub.endpoint,
        keys: rawSub.keys,
        device_label: deviceLabel,
      }),
    });
    state.browserSubscribed = true;
    await refreshSubscriptions();
    syncChromeText();
    renderAuthenticatedApp();
    showToast(t("pushSubscribedOk"));
  } catch (err) {
    showToast(`${t("pushSubscribeFail")}${err.message || err}`, true);
  }
}

async function handleTestPush() {
  try {
    const res = await apiJson("api/subscriptions/test", { method: "POST" });
    if (res.sent > 0) {
      showToast(t("pushTestOk"));
    } else {
      showToast(t("pushTestFail"), true);
    }
    await refreshSubscriptions();
    syncChromeText();
    renderAuthenticatedApp();
  } catch (err) {
    showToast(`${t("pushTestFail")}: ${err.message || err}`, true);
  }
}

async function handleDeleteSubscription(subId) {
  if (!subId) return;
  try {
    const targetSub = state.subscriptions.find((s) => String(s.id) === String(subId));
    await apiJson(`api/subscriptions/${encodeURIComponent(subId)}`, { method: "DELETE" });
    await refreshSubscriptions();
    // Unsubscribe browser PushManager when removing this device (or last device)
    if ("serviceWorker" in navigator && "PushManager" in window) {
      try {
        const reg = state.swRegistration || (await navigator.serviceWorker.getRegistration(BASE));
        if (reg) {
          const localSub = await reg.pushManager.getSubscription();
          if (localSub) {
            const localEnd = String(localSub.endpoint || "");
            const targetPreview = String((targetSub && targetSub.endpoint_preview) || "");
            const suffix = targetPreview.includes("...") ? targetPreview.split("...").pop() : "";
            if (state.subscriptions.length === 0 || (suffix && localEnd.endsWith(suffix))) {
              await localSub.unsubscribe();
              state.browserSubscribed = false;
            }
          } else {
            state.browserSubscribed = false;
          }
        }
      } catch {
        if (state.subscriptions.length === 0) state.browserSubscribed = false;
      }
    } else if (state.subscriptions.length === 0) {
      state.browserSubscribed = false;
    }
    syncChromeText();
    renderAuthenticatedApp();
    showToast(t("deviceRemoved"));
  } catch (err) {
    showToast(err.message || "Error", true);
  }
}

async function handleMarkRoomRead() {
  if (!state.activeRoom) return;
  try {
    await apiJson(`api/rooms/${encodeURIComponent(state.activeRoom)}/read`, { method: "POST" });
    state.rooms = state.rooms.map((r) =>
      r.room === state.activeRoom ? { ...r, unread_count: 0 } : r
    );
    renderAuthenticatedApp();
    showToast(t("markReadOk"));
  } catch (err) {
    showToast(err.message || "Error", true);
  }
}

async function saveRoomPreferences(room, muted, minSeverity) {
  try {
    const res = await apiJson(`api/rooms/${encodeURIComponent(room)}/preferences`, {
      method: "PUT",
      body: JSON.stringify({ muted, min_severity: minSeverity }),
    });
    state.prefsByRoom[room] = res.preferences;
    state.rooms = state.rooms.map((r) =>
      r.room === room ? { ...r, muted: res.preferences.muted, min_severity: res.preferences.min_severity } : r
    );
    renderAuthenticatedApp();
    showToast(t("prefsSaved"));
  } catch (err) {
    showToast(err.message || "Error", true);
  }
}

async function handleToggleMute() {
  const room = state.activeRoom;
  if (!room) return;
  const cur = state.prefsByRoom[room] || { muted: false, min_severity: "info" };
  await saveRoomPreferences(room, !cur.muted, cur.min_severity || "info");
}

async function handleSeverityChange(event) {
  const room = state.activeRoom;
  if (!room) return;
  const cur = state.prefsByRoom[room] || { muted: false, min_severity: "info" };
  await saveRoomPreferences(room, Boolean(cur.muted), event.target.value);
}

async function refreshSubscriptions() {
  const data = await apiJson("api/subscriptions");
  state.subscriptions = data.subscriptions || [];
}

async function loadRoomMessages(room) {
  const data = await apiJson(`api/rooms/${encodeURIComponent(room)}/messages?limit=50`);
  state.messagesByRoom[room] = data.messages || [];
  state.prefsByRoom[room] = data.preferences || { muted: false, min_severity: "info" };
}

async function loadAuthenticatedData() {
  const [roomsData, subsData] = await Promise.all([
    apiJson("api/rooms"),
    apiJson("api/subscriptions"),
  ]);
  state.rooms = roomsData.rooms || [];
  state.subscriptions = subsData.subscriptions || [];
  await detectBrowserPushState();

  const urlRoom = new URLSearchParams(window.location.search).get("room");
  if (urlRoom && state.rooms.some((r) => r.room === urlRoom)) {
    state.activeRoom = urlRoom;
  } else if (!state.activeRoom || !state.rooms.some((r) => r.room === state.activeRoom)) {
    state.activeRoom = state.rooms.length ? state.rooms[0].room : null;
  }

  if (state.activeRoom) {
    await loadRoomMessages(state.activeRoom);
  }
}

async function bootstrap() {
  syncChromeText();
  const { isLineInApp, isIOS, isStandalone } = detectPlatform();
  if (isLineInApp) {
    renderLineInAppGuard();
    return;
  }
  if (isIOS && !isStandalone) {
    renderIosOnboardingWizard();
    return;
  }

  const params = new URLSearchParams(window.location.search);
  const authError = params.get("auth_error") || "";
  try {
    state.session = await apiJson("api/session");
  } catch {
    state.session = { authenticated: false, line_login_configured: false };
  }

  syncChromeText();
  if (!state.session.authenticated) {
    renderLoginScreen(authError);
    return;
  }

  await loadAuthenticatedData();
  syncChromeText();
  renderAuthenticatedApp();
}

function bindGlobalEvents() {
  const langBtn = document.getElementById("lang-toggle-btn");
  if (langBtn) {
    langBtn.addEventListener("click", () => {
      state.lang = state.lang === "th" ? "en" : "th";
      localStorage.setItem(LANG_KEY, state.lang);
      syncChromeText();
      const { isLineInApp, isIOS, isStandalone } = detectPlatform();
      if (isLineInApp) {
        renderLineInAppGuard();
      } else if (isIOS && !isStandalone) {
        renderIosOnboardingWizard();
      } else if (!state.session || !state.session.authenticated) {
        renderLoginScreen(new URLSearchParams(window.location.search).get("auth_error") || "");
      } else {
        renderAuthenticatedApp();
      }
    });
  }

  const devBtn = document.getElementById("devices-drawer-btn");
  if (devBtn) {
    devBtn.addEventListener("click", () => {
      state.drawerOpen = true;
      renderDrawer();
    });
  }

  const closeBtn = document.getElementById("drawer-close-btn");
  if (closeBtn) {
    closeBtn.addEventListener("click", () => {
      state.drawerOpen = false;
      renderDrawer();
    });
  }

  const backdrop = document.getElementById("devices-backdrop");
  if (backdrop) {
    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop) {
        state.drawerOpen = false;
        renderDrawer();
      }
    });
  }

  const logoutBtn = document.getElementById("logout-btn");
  if (logoutBtn) {
    logoutBtn.addEventListener("click", async () => {
      try {
        await apiJson("auth/logout", { method: "POST" });
      } catch {
        // ignore
      }
      state.session = { authenticated: false, line_login_configured: state.session?.line_login_configured };
      state.rooms = [];
      state.subscriptions = [];
      state.drawerOpen = false;
      syncChromeText();
      renderDrawer();
      renderLoginScreen();
      showToast(t("loggedOutToast"));
    });
  }
}

bindGlobalEvents();
bootstrap();
