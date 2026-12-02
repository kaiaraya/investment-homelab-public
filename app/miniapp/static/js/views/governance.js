import { apiRequest, miniappApi } from "../api.js";
import { pickLang, t } from "../i18n.js";
import { esc } from "../utils.js";

const VALID_BIZ = new Set(["team", "comms", "business"]);
const BIZ_ALIASES = { overview: "team", core: "team", shop: "business" };
const DEFAULT_STORE_NAME = "RichMeWell Shop";
// All swatches verified >= 6.37:1 WCAG AA contrast against #FFFFFF
const AVATAR_TONES = [
  { bg: "#1B4332", fg: "#FFFFFF" },
  { bg: "#2D6A4F", fg: "#FFFFFF" },
  { bg: "#245A43", fg: "#FFFFFF" },
  { bg: "#5C4738", fg: "#FFFFFF" },
  { bg: "#7C5230", fg: "#FFFFFF" },
];

let _cachedGovRes = null;
let _activeBiz = "team";
let _lastParamBiz = null;

function _normalizeBizTab(raw) {
  const k = String(raw || "").trim().toLowerCase();
  const mapped = BIZ_ALIASES[k] || k;
  return VALID_BIZ.has(mapped) ? mapped : "team";
}
let _bcAudience = "all_admins";
let _bcCustomUids = new Set();
let _bcTitle = "";
let _bcBody = "";
let _bcCta = "";
let _bcPreset = "";
let _bcTitleDirty = false;
let _bcBodyDirty = false;
let _editingNicknameUid = "";

function _storeName(gov) {
  const s = String(gov?.shop_store_name || "").trim();
  return s || DEFAULT_STORE_NAME;
}

function _safePhotoUrl(rawUrl) {
  const s = String(rawUrl || "").trim();
  if (!s) return "";
  if (/^(https?:\/\/|\/|data:image\/)/i.test(s)) return s;
  return "";
}

function _safeExternalUrl(rawUrl) {
  const s = String(rawUrl || "").trim();
  if (!s) return "";
  if (/^https?:\/\//i.test(s)) return s;
  return "";
}

function _initialsFromName(name) {
  let clean = String(name || "")
    .replace(/\([^)]*\)/g, " ")
    .replace(/\[[^\]]*\]/g, " ")
    .replace(/[^\p{L}\p{M}\p{N}\s]/gu, " ")
    .replace(/\s+/g, " ")
    .trim();
  if (!clean) return "?";

  const withoutHonorific = clean.replace(/^คุณ(?=\s*[\p{L}])/u, "").trim();
  if (withoutHonorific) clean = withoutHonorific;

  const leadingBaseLetter = (word) => {
    const base = String(word || "")
      .replace(/^[^A-Za-z0-9\u0E01-\u0E2E]+/u, "")
      .replace(/[\u0E31\u0E34-\u0E3A\u0E47-\u0E4E]/g, "");
    const stripped = base || String(word || "").replace(/[^\p{L}\p{N}]/gu, "");
    return Array.from(stripped)[0] || "";
  };

  const parts = clean.split(/\s+/).filter(Boolean);
  if (parts.length >= 2) {
    const first = leadingBaseLetter(parts[0]);
    const second = leadingBaseLetter(parts[1]);
    return ((first + second) || first || "?").toUpperCase();
  }
  const single = parts[0] || clean;
  if (/[\u0E00-\u0E7F]/.test(single)) {
    return (leadingBaseLetter(single) || "?").toUpperCase();
  }
  const latinChars = Array.from(single.replace(/[^A-Za-z0-9]/g, ""));
  return (latinChars.slice(0, 2).join("") || "?").toUpperCase();
}

function _toneForSeed(seed) {
  const s = String(seed || "");
  let h = 0;
  for (let i = 0; i < s.length; i += 1) {
    h = (h * 31 + s.charCodeAt(i)) >>> 0;
  }
  return AVATAR_TONES[h % AVATAR_TONES.length];
}

function _memberDisplayName(m) {
  const lineDn = String(m?.line_display_name || "").trim();
  const disp = String(m?.display_name || "").trim();
  if (lineDn) return lineDn;
  if (disp) return disp;
  return String(m?.investor_id || "Member");
}

function _renderAvatarHtml(member, sizeCls = "") {
  const name = _memberDisplayName(member);
  const initials = _initialsFromName(name);
  const tone = _toneForSeed(member?.investor_id || name);
  const pic = _safePhotoUrl(member?.picture_url);
  return `
    <span class="gov-avatar ${sizeCls}" style="--av-bg:${tone.bg};--av-fg:${tone.fg};">
      <span class="gov-avatar-initials" aria-hidden="true">${esc(initials)}</span>
      ${pic ? `<img class="gov-avatar-img" src="${esc(pic)}" alt="" referrerpolicy="no-referrer">` : ""}
    </span>
  `;
}

function _wireAvatarFallbacks(root) {
  if (!root) return;
  root.querySelectorAll("img.gov-avatar-img").forEach((img) => {
    img.addEventListener("error", () => {
      img.remove();
    }, { once: true });
  });
}

function _shortOaName(acct) {
  const dom = String(acct?.domain || "").toUpperCase();
  const key = String(acct?.key || "").toLowerCase();
  if (dom === "MEMBER_TRUST" || key.endsWith("_trust")) return "RichMeWell";
  if (dom === "SHOP_CUSTOMER" || key.endsWith("_shop")) return String(acct?.label || "").trim() || "RichMeWell Shop";
  if (dom === "ADMIN_PRIMARY" || key.endsWith("_admin")) return "RichMeWell Admin";
  if (dom === "ADMIN_FAILOVER" || key === "homelab_alerts") return "Homelab Alerts";
  return String(acct?.label || "LINE OA");
}

function _oaRoleTag(acct) {
  const dom = String(acct?.domain || "").toUpperCase();
  const key = String(acct?.key || "").toLowerCase();
  if (dom === "MEMBER_TRUST" || key.endsWith("_trust")) return t("gov.oaRoleTrust");
  if (dom === "SHOP_CUSTOMER" || key.endsWith("_shop")) return t("gov.oaRoleShop");
  if (dom === "ADMIN_PRIMARY" || key.endsWith("_admin")) return t("gov.oaRolePrimary");
  if (dom === "ADMIN_FAILOVER" || key === "homelab_alerts") return t("gov.oaRoleFailover");
  return pickLang("ระบบ", "System");
}

function _oaStatusMeta(acct) {
  const st = String(acct?.status || "").toUpperCase();
  if (st === "EXHAUSTED") {
    return { cls: "is-loss", pillCls: "pill-red", label: t("gov.statusFull") };
  }
  if (st === "WARNING") {
    return { cls: "is-warn", pillCls: "pill-amber", label: t("gov.statusLow") };
  }
  if (st === "UNCONFIGURED") {
    return { cls: "is-muted is-unconfigured", pillCls: "pill-muted gov-pill-pending", label: t("gov.statusPending") };
  }
  if (st === "ERROR") {
    return { cls: "is-muted", pillCls: "pill-muted", label: t("gov.statusError") };
  }
  return { cls: "is-gain", pillCls: "pill-green", label: t("gov.statusReady") };
}

function _svgUserPlus(size = 15) {
  return `<svg class="ui-ico" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M16 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/><circle cx="8.5" cy="7" r="4"/><line x1="20" y1="8" x2="20" y2="14"/><line x1="23" y1="11" x2="17" y2="11"/></svg>`;
}

function _svgTrash(size = 15) {
  return `<svg class="ui-ico" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="3 6 5 6 21 6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/><line x1="10" y1="11" x2="10" y2="17"/><line x1="14" y1="11" x2="14" y2="17"/></svg>`;
}

function _linkInputError(inputEl, shown) {
  if (!inputEl) return;
  const errorId = inputEl.dataset?.error;
  if (!errorId) return;
  const ids = (inputEl.getAttribute("aria-describedby") || "")
    .split(/\s+/)
    .filter((id) => id && id !== errorId);
  if (shown) ids.push(errorId);
  if (ids.length) inputEl.setAttribute("aria-describedby", ids.join(" "));
  else inputEl.removeAttribute("aria-describedby");
}

function _svgRefresh() {
  return `<svg class="ui-ico" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12a9 9 0 0 0-9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/><path d="M3 12a9 9 0 0 0 9 9 9.75 9.75 0 0 0 6.74-2.74L21 16"/><path d="M16 16h5v5"/></svg>`;
}

function _svgLock(size = 14) {
  return `<svg class="ui-ico" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/></svg>`;
}

function _svgStore(size = 18) {
  return `<svg class="ui-ico" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 9l1.5-5h15L21 9"/><path d="M3 9h18v2a2.5 2.5 0 0 1-5 0 2.5 2.5 0 0 1-5 0 2.5 2.5 0 0 1-5 0 2.5 2.5 0 0 1-3 0V9z"/><path d="M5 13.5V20h14v-6.5"/></svg>`;
}

function _svgTrend(size = 18) {
  return `<svg class="ui-ico" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 3v18h18"/><path d="M7 15l4-4 3 3 5-6"/></svg>`;
}

function _svgSprout(size = 18) {
  return `<svg class="ui-ico" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 21V10"/><path d="M12 12C7.5 12 5 9 5 5.5 8.5 5.5 11.5 7.5 12 12Z"/><path d="M12 10.5C16.5 10.5 19 8 19 4.5 15.5 4.5 12.5 6.5 12 10.5Z"/></svg>`;
}

function _svgUsers(size = 15) {
  return `<svg class="ui-ico" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>`;
}

function _svgPercent(size = 15) {
  return `<svg class="ui-ico" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="19" y1="5" x2="5" y2="19"/><circle cx="6.5" cy="6.5" r="2.5"/><circle cx="17.5" cy="17.5" r="2.5"/></svg>`;
}

function _svgTerminal(size = 18) {
  return `<svg class="ui-ico" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="3"/><polyline points="8 9 11.5 12 8 15"/><line x1="13" y1="15" x2="17" y2="15"/></svg>`;
}

function _svgTag(size = 15) {
  return `<svg class="ui-ico" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20.59 13.41l-7.17 7.17a2 2 0 0 1-2.83 0L2 12V2h10l8.59 8.59a2 2 0 0 1 0 2.82z"/><circle cx="7" cy="7" r="1.5"/></svg>`;
}

function _svgBell(size = 13) {
  return `<svg class="ui-ico" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 8a6 6 0 0 0-12 0c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.73 21a2 2 0 0 1-3.46 0"/></svg>`;
}

function _svgShield(size = 18) {
  return `<svg class="ui-ico" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>`;
}

function _svgSend(size = 16) {
  return `<svg class="ui-ico" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="22" y1="2" x2="11" y2="13"/><polygon points="22 2 15 22 11 13 2 9 22 2"/></svg>`;
}

function _normMemberRoles(m) {
  const isOwner = Boolean(m?.is_owner);
  if (isOwner) {
    return { trade: "OWNER", trust: "OWNER", shop: "OWNER" };
  }
  const raw = m?.roles && typeof m.roles === "object" ? m.roles : {};
  const shopFallback = m?.has_shop_access ? (String(m?.role || "").toUpperCase() === "SHOP_OPERATOR" ? "SHOP_OPERATOR" : "SHOP_MANAGER") : "NONE";
  return {
    trade: String(raw.trade || m?.trade_role || "NONE").toUpperCase(),
    trust: String(raw.trust || m?.trust_role || "NONE").toUpperCase(),
    shop: String(raw.shop || m?.shop_role || shopFallback).toUpperCase(),
  };
}

function _shopRoleState(m, allowedSet = null) {
  const isOwner = Boolean(m?.is_owner);
  const statusVal = isOwner ? "ACTIVE" : String(m?.status || "ACTIVE").toUpperCase();
  const isRevoked = !isOwner && (statusVal === "REVOKED" || m?.oa_status === "revoked");
  if (isRevoked) {
    return { isOwner: false, isRevoked: true, shopRole: "NONE", isManager: false, isOperator: false, isActiveShop: false };
  }
  const hasRolesObj = Boolean(m?.roles && typeof m.roles === "object");
  if (hasRolesObj) {
    const shopRole = isOwner ? "OWNER" : String(m.roles.shop || m.shop_role || "NONE").toUpperCase();
    const isManager = isOwner || shopRole === "OWNER" || shopRole === "SHOP_MANAGER";
    const isOperator = !isOwner && shopRole === "SHOP_OPERATOR";
    return { isOwner, isRevoked: false, shopRole, isManager, isOperator, isActiveShop: isManager || isOperator };
  }
  const rawRole = String(m?.role || "").toUpperCase();
  const isOperator = !isOwner && (Boolean(m?.is_shop_operator) || rawRole === "SHOP_OPERATOR");
  const hasAccess = isOwner || Boolean(m?.has_shop_access || (allowedSet && allowedSet.has(m?.line_uid)));
  const isManager = isOwner || (!isOperator && hasAccess);
  return {
    isOwner,
    isRevoked: false,
    shopRole: isOwner ? "OWNER" : (isOperator ? "SHOP_OPERATOR" : (isManager ? "SHOP_MANAGER" : "NONE")),
    isManager,
    isOperator,
    isActiveShop: isManager || isOperator,
  };
}

function _formatShopCountBadge(hasOwner, nonOwnerMgr, opCount, notifyCount) {
  const mgrPart = hasOwner
    ? (nonOwnerMgr > 0
      ? pickLang(`Owner + ${nonOwnerMgr} ผู้ดูแล`, `Owner + ${nonOwnerMgr} ${nonOwnerMgr === 1 ? "Manager" : "Managers"}`)
      : pickLang("Owner", "Owner"))
    : pickLang(`${nonOwnerMgr} ผู้ดูแล`, `${nonOwnerMgr} ${nonOwnerMgr === 1 ? "Manager" : "Managers"}`);
  const opPart = opCount > 0
    ? pickLang(` · ${opCount} พนักงาน`, ` · ${opCount} ${opCount === 1 ? "Operator" : "Operators"}`)
    : "";
  const notifyPart = pickLang(` · แจ้งเตือน ${notifyCount}`, ` · ${notifyCount} Notify`);
  return `${mgrPart}${opPart}${notifyPart}`;
}

function _computeBroadcastPreview(members, audience, customSet) {
  let send = 0;
  let revoked = 0;
  let unfollowed = 0;
  for (const m of members) {
    const uid = String(m?.line_uid || "").trim();
    if (!uid) continue;
    const isOwner = Boolean(m?.is_owner);
    const isRevoked = !isOwner && (String(m?.status || "").toUpperCase() === "REVOKED" || m?.oa_status === "revoked");
    const isFollowing = isOwner || Boolean(m?.is_following ?? (m?.oa_status !== "unfollowed"));
    const roles = _normMemberRoles(m);

    if (audience === "custom") {
      if (isRevoked) {
        if (customSet.has(uid)) revoked += 1;
        continue;
      }
      if (!customSet.has(uid)) continue;
      if (!isFollowing) {
        unfollowed += 1;
        continue;
      }
      send += 1;
      continue;
    }

    if (isRevoked) {
      revoked += 1;
      continue;
    }
    const inScope =
      audience === "shop_team"
        ? roles.shop !== "NONE"
        : audience === "trust_team"
          ? roles.trust !== "NONE"
          : (roles.trade !== "NONE" || roles.trust !== "NONE" || roles.shop !== "NONE");
    if (!inScope) continue;
    if (!isFollowing) {
      unfollowed += 1;
      continue;
    }
    send += 1;
  }
  return { send, revoked, unfollowed };
}

function _renderCharterMemberCard(m) {
  const uid = String(m?.line_uid || "").trim();
  const displayName = _memberDisplayName(m);
  const nickname = String(m?.nickname || "").trim();
  const isOwner = Boolean(m?.is_owner);
  const statusVal = isOwner ? "ACTIVE" : String(m?.status || "ACTIVE").toUpperCase();
  const isRevoked = statusVal === "REVOKED" || m?.oa_status === "revoked";
  const isFollowing = isOwner || Boolean(m?.is_following ?? (m?.oa_status !== "unfollowed"));
  const roles = _normMemberRoles(m);
  const pwaCount = Math.max(0, Number(m?.pwa_device_count || 0));
  const maskedUid = uid ? `${uid.slice(0, 6)}…${uid.slice(-4)}` : "";
  const isEditingNick = Boolean(uid && _editingNicknameUid === uid);

  const oaPillCls = isRevoked ? "is-revoked" : (isFollowing ? "is-following" : "is-unfollowed");
  const oaPillTxt = isRevoked
    ? t("gov.oaRevoked")
    : (isFollowing ? t("gov.oaFollowing") : t("gov.oaUnfollowed"));

  const roleDisabled = isOwner || isRevoked ? "disabled" : "";
  const tradeOpts = isOwner
    ? `<option value="OWNER" selected>${esc(t("gov.roleOwner"))}</option>`
    : `<option value="NONE" selected>${esc(t("gov.roleNone"))}</option>`;
  const trustOpts = isOwner
    ? `<option value="OWNER" selected>${esc(t("gov.roleOwner"))}</option>`
    : `
      <option value="NONE" ${roles.trust === "NONE" ? "selected" : ""}>${esc(t("gov.roleNone"))}</option>
      <option value="TRUST_ADMIN" ${roles.trust === "TRUST_ADMIN" ? "selected" : ""}>${esc(t("gov.roleTrustAdmin"))}</option>
    `;
  const shopOpts = isOwner
    ? `<option value="OWNER" selected>${esc(t("gov.roleOwner"))}</option>`
    : `
      <option value="NONE" ${roles.shop === "NONE" ? "selected" : ""}>${esc(t("gov.roleNone"))}</option>
      <option value="SHOP_OPERATOR" ${roles.shop === "SHOP_OPERATOR" ? "selected" : ""}>${esc(t("gov.roleShopOperator"))}</option>
      <option value="SHOP_MANAGER" ${roles.shop === "SHOP_MANAGER" ? "selected" : ""}>${esc(t("gov.roleShopManager"))}</option>
    `;

  let actionHtml = "";
  if (isOwner) {
    actionHtml = `<span class="gov-owner-lock-pill">${_svgLock(12)}<span>${esc(t("gov.roleOwner"))}</span></span>`;
  } else if (isRevoked) {
    actionHtml = isFollowing
      ? `<button type="button" class="gov-restore-btn" data-restore-uid="${esc(uid)}">${_svgRefresh()}<span>${esc(t("gov.restoreBtn"))}</span></button>`
      : `<span class="muted" style="font-size:12px;">${esc(t("gov.needFollowToRestore"))}</span>`;
  } else {
    actionHtml = `<button type="button" class="gov-offboard-btn" data-offboard-uid="${esc(uid)}" data-offboard-name="${esc(displayName)}">${_svgLock(13)}<span>${esc(t("gov.offboardBtn"))}</span></button>`;
  }

  const nickEditorHtml = isEditingNick
    ? `
      <div class="gov-nick-editor" data-nick-editor-uid="${esc(uid)}">
        <label class="gov-field-label" for="gov-nick-input-${esc(uid)}">${esc(t("gov.nickLabel"))}</label>
        <input id="gov-nick-input-${esc(uid)}" type="text" class="gov-text-input gov-nick-input" maxlength="40" value="${esc(nickname)}" placeholder="${esc(t("gov.nickPlaceholder"))}">
        <div class="gov-nick-editor-actions">
          <button type="button" class="btn btn-primary gov-nick-save-btn" data-nick-save-uid="${esc(uid)}">${esc(t("gov.nickSaveBtn"))}</button>
          <button type="button" class="btn btn-ghost gov-nick-cancel-btn" data-nick-cancel-uid="${esc(uid)}">${esc(t("gov.nickCancelBtn"))}</button>
        </div>
      </div>
    `
    : "";

  const footLeftHtml = isRevoked
    ? `<span class="gov-revoked-reason">${esc(m?.revoke_reason || t("gov.oaRevoked"))}</span>`
    : isEditingNick
      ? `<span class="gov-nick-editing-hint">${esc(t("gov.nickEditing"))}</span>`
      : `<button type="button" class="gov-nick-edit-btn" data-nick-edit-uid="${esc(uid)}" aria-label="${esc(`${displayName} ${nickname ? t("gov.nickEditBtn") : t("gov.nickAddBtn")}`)}">${esc(nickname ? t("gov.nickEditBtn") : t("gov.nickAddBtn"))}</button>`;

  const pwaLabel = pwaCount === 1 ? t("gov.pwaDeviceOne") : t("gov.pwaDevices", { count: pwaCount });

  return `
    <article class="gov-charter-card ${isRevoked ? "is-revoked" : ""}" data-charter-uid="${esc(uid)}">
      <div class="gov-charter-card-head">
        <div class="gov-member-row-head">
          ${_renderAvatarHtml(m)}
          <div class="gov-member-meta" title="${esc(maskedUid)}">
            <div class="gov-member-name-line gov-charter-name-line">
              <span class="gov-member-name">${esc(displayName)}</span>
              ${nickname ? `<span class="gov-nickname-pill">${esc(nickname)}</span>` : ""}
            </div>
            ${isOwner ? `<div class="gov-member-role-caption">${esc(pickLang("สิทธิ์สูงสุดทุกธุรกิจ", "Full access"))}</div>` : ""}
          </div>
        </div>
        <div class="gov-charter-badges">
          <span class="gov-oa-pill ${oaPillCls}">${esc(oaPillTxt)}</span>
          <span class="gov-pwa-pill">${_svgBell(12)}<span>${esc(pwaLabel)}</span></span>
        </div>
      </div>

      ${nickEditorHtml}

      <div class="gov-role-grid">
        <label class="gov-role-field">
          <span class="gov-role-label">${esc(t("gov.roleTrade"))}</span>
          <select class="gov-role-select" data-charter-role-uid="${esc(uid)}" data-biz="trade" disabled aria-label="${esc(`${displayName} ${t("gov.roleTrade")}`)}">
            ${tradeOpts}
          </select>
        </label>
        <label class="gov-role-field">
          <span class="gov-role-label">${esc(t("gov.roleTrust"))}</span>
          <select class="gov-role-select" data-charter-role-uid="${esc(uid)}" data-biz="trust" ${roleDisabled} aria-label="${esc(`${displayName} ${t("gov.roleTrust")}`)}">
            ${trustOpts}
          </select>
        </label>
        <label class="gov-role-field">
          <span class="gov-role-label">${esc(t("gov.roleShop"))}</span>
          <select class="gov-role-select" data-charter-role-uid="${esc(uid)}" data-biz="shop" ${roleDisabled} aria-label="${esc(`${displayName} ${t("gov.roleShop")}`)}">
            ${shopOpts}
          </select>
        </label>
      </div>

      <div class="gov-charter-foot">
        ${footLeftHtml}
        ${actionHtml}
      </div>
    </article>
  `;
}

function _renderCharterCardHtml(members) {
  const activeMembers = [];
  const archivedMembers = [];
  for (const m of members) {
    const isOwner = Boolean(m?.is_owner);
    const statusVal = isOwner ? "ACTIVE" : String(m?.status || "ACTIVE").toUpperCase();
    const isRevoked = statusVal === "REVOKED" || m?.oa_status === "revoked";
    const isFollowing = isOwner || Boolean(m?.is_following ?? (m?.oa_status !== "unfollowed"));
    const isArchived = m?.section === "archived" || (!isOwner && (isRevoked || !isFollowing));
    if (isArchived) {
      archivedMembers.push(m);
    } else {
      activeMembers.push(m);
    }
  }

  const rowsHtml = activeMembers.length
    ? activeMembers.map(_renderCharterMemberCard).join("")
    : `<div class="muted gov-empty-members">${esc(t("gov.charterNoActive"))}</div>`;

  const archiveHtml = archivedMembers.length
    ? `
      <details id="gov-charter-archive" class="gov-charter-archive">
        <summary class="gov-charter-archive-summary">
          <span>${esc(t("gov.charterArchiveTitle", { count: archivedMembers.length }))}</span>
          <span class="gov-charter-archive-chev" aria-hidden="true">▾</span>
        </summary>
        <div class="gov-charter-list gov-charter-archive-list">
          ${archivedMembers.map(_renderCharterMemberCard).join("")}
        </div>
      </details>
    `
    : "";

  return `
    <section id="gov-charter-card" class="card gov-card" aria-labelledby="gov-charter-title">
      <div class="gov-card-head">
        <div class="gov-card-head-with-icon">
          <div class="gov-biz-icon is-forest">${_svgShield(18)}</div>
          <div class="gov-card-head-copy">
            <h2 id="gov-charter-title" class="gov-card-title">${esc(t("gov.charterTitle"))}</h2>
            <div class="gov-card-sub">${esc(t("gov.charterSub"))}</div>
          </div>
        </div>
        <button type="button" id="gov-refresh-followers-btn" class="btn btn-ghost gov-refresh-btn">
          ${_svgRefresh()}
          <span>${esc(t("gov.charterRefreshBtn"))}</span>
        </button>
      </div>
      <div id="gov-charter-oa-badge" class="gov-oa-only-badge">${esc(t("gov.charterOaBadge"))}</div>
      <div class="gov-charter-hint">${esc(t("gov.charterOnboardingHint"))}</div>
      <div id="gov-charter-grid" class="gov-charter-list">
        ${rowsHtml}
      </div>
      ${archiveHtml}
    </section>
  `;
}

function _renderBroadcastCardHtml(members, data) {
  if (data?.is_owner === false) return "";
  const preview = _computeBroadcastPreview(members, _bcAudience, _bcCustomUids);
  const customChecksHtml = _bcAudience === "custom"
    ? `
      <div class="gov-bc-custom-list">
        ${members
          .filter((m) => String(m?.status || "ACTIVE").toUpperCase() !== "REVOKED" && (m?.is_owner || m?.is_following !== false))
          .map((m) => {
            const uid = String(m.line_uid || "");
            const checked = _bcCustomUids.has(uid);
            return `
              <label class="gov-check-pill ${checked ? "is-checked" : ""}">
                <input type="checkbox" class="gov-chk-input" name="gov_bc_target_uid" value="${esc(uid)}" ${checked ? "checked" : ""}>
                <span class="gov-check-pill-text"><span>${esc(_memberDisplayName(m))}</span></span>
              </label>
            `;
          })
          .join("")}
      </div>
    `
    : "";

  return `
    <section id="gov-broadcast-card" class="card gov-card" aria-labelledby="gov-bc-heading">
      <div class="gov-card-head">
        <div class="gov-card-head-with-icon">
          <div class="gov-biz-icon is-forest">${_svgSend(17)}</div>
          <div class="gov-card-head-copy">
            <h2 id="gov-bc-heading" class="gov-card-title">${esc(t("gov.broadcastTitle"))}</h2>
            <div class="gov-card-sub">${esc(t("gov.broadcastSub"))}</div>
          </div>
        </div>
      </div>

      <div class="gov-audience-pills" role="group" aria-label="${esc(t("gov.broadcastTitle"))}">
        <button type="button" class="gov-aud-pill ${_bcAudience === "all_admins" ? "is-active" : ""}" data-bc-aud="all_admins">${esc(t("gov.audAll"))}</button>
        <button type="button" class="gov-aud-pill ${_bcAudience === "shop_team" ? "is-active" : ""}" data-bc-aud="shop_team">${esc(t("gov.audShop"))}</button>
        <button type="button" class="gov-aud-pill ${_bcAudience === "trust_team" ? "is-active" : ""}" data-bc-aud="trust_team">${esc(t("gov.audTrust"))}</button>
        <button type="button" class="gov-aud-pill ${_bcAudience === "custom" ? "is-active" : ""}" data-bc-aud="custom">${esc(t("gov.audCustom"))}</button>
      </div>

      ${customChecksHtml}

      <button type="button" id="gov-bc-preset-pwa" class="btn btn-secondary gov-bc-preset-btn ${_bcPreset === "install_pwa" ? "is-active" : ""}" aria-pressed="${_bcPreset === "install_pwa" ? "true" : "false"}">
        ${_svgBell(15)}
        <span>${esc(t("gov.bcPresetPwa"))}</span>
      </button>

      ${_bcPreset === "install_pwa" ? `
        <div id="gov-bc-preset-note" class="gov-bc-preset-note">
          <span class="gov-bc-preset-note-text">${_svgBell(14)}<span>${esc(t("gov.bcPresetPwaBadge"))}</span></span>
          <button type="button" id="gov-bc-preset-clear" class="gov-bc-preset-clear" aria-label="${esc(t("gov.bcPresetClear"))}" title="${esc(t("gov.bcPresetClear"))}">&times;</button>
        </div>
      ` : ""}

      <div class="gov-field-stack">
        <label class="gov-field-label" for="gov-bc-title">${esc(t("gov.bcTitleLabel"))}</label>
        <input id="gov-bc-title" type="text" class="gov-text-input" maxlength="120" value="${esc(_bcTitle)}" placeholder="${esc(t("gov.bcTitlePh"))}">
      </div>

      <div class="gov-field-stack">
        <label class="gov-field-label" for="gov-bc-body">${esc(t("gov.bcBodyLabel"))}</label>
        <textarea id="gov-bc-body" class="gov-bc-textarea" maxlength="1500" placeholder="${esc(t("gov.bcBodyPh"))}">${esc(_bcBody)}</textarea>
      </div>

      <div class="gov-field-stack">
        <label class="gov-field-label" for="gov-bc-cta">${esc(t("gov.bcCtaLabel"))}</label>
        <input id="gov-bc-cta" type="url" class="gov-text-input" maxlength="500" value="${esc(_bcCta)}" placeholder="https://...">
      </div>

      <div id="gov-bc-preview" class="gov-bc-preview-bar">
        ${esc(t("gov.bcPreviewText", { send: preview.send, revoked: preview.revoked, quota: preview.send }))}
      </div>

      <button type="button" id="gov-bc-send-btn" class="btn btn-primary gov-btn-full">
        ${_svgSend(16)}
        <span>${esc(t("gov.bcSendBtn"))}</span>
      </button>
    </section>
  `;
}

function _renderQuotaCardHtml(qData, isLoading = false) {
  const accts = Array.isArray(qData?.accounts) ? qData.accounts : [];
  const pool = qData?.admin_pool || {};
  const poolLimit = Number(pool.limit || 0);
  const poolRem = Number(pool.remaining || 0);

  let bodyHtml = "";
  if (isLoading && !accts.length) {
    bodyHtml = `<div class="muted gov-loading-note">${esc(t("gov.quotaLoading"))}</div>`;
  } else if (!accts.length) {
    bodyHtml = `<div class="muted gov-loading-note">${esc(t("gov.quotaEmpty"))}</div>`;
  } else {
    const kpiCards = accts.map((a) => {
      const meta = _oaStatusMeta(a);
      const isShopUnconf =
        (String(a?.domain || "").toUpperCase() === "SHOP_CUSTOMER" || String(a?.key || "").toLowerCase().endsWith("_shop")) &&
        String(a?.status || "").toUpperCase() === "UNCONFIGURED";
      const hasLim = a.limit != null && Number(a.limit) > 0;
      const lim = hasLim ? Number(a.limit) : 0;
      const rem = hasLim ? Math.max(0, Number(a.remaining ?? 0)) : null;
      const used = a.used != null ? Math.max(0, Number(a.used)) : null;
      const pctRem = hasLim ? Math.max(0, Math.min(100, Math.round((rem / lim) * 100))) : 0;
      const valueHtml = hasLim
        ? `<span class="gov-kpi-rem">${esc(rem)}</span><span class="gov-kpi-lim">/${esc(lim)}</span>`
        : used != null
          ? `<span class="gov-kpi-rem">${esc(used)}</span>`
          : `<span class="gov-kpi-rem">—</span>`;
      const handleText = String(a.handle || "").trim() || (isShopUnconf ? t("gov.oaShopPendingHandle") : "");

      return `
        <article class="gov-quota-kpi ${meta.cls}" role="listitem" data-oa-key="${esc(a.key || "")}">
          <div class="gov-kpi-top">
            <span class="gov-kpi-name">${esc(_shortOaName(a))}</span>
            <span class="gov-kpi-dot ${meta.cls}" aria-hidden="true"></span>
          </div>
          <div class="gov-kpi-handle">${esc(handleText)}</div>
          <div class="gov-kpi-value gov-tabular" aria-label="${esc(_shortOaName(a))} ${esc(hasLim ? `${rem}/${lim}` : meta.label)}">${valueHtml}</div>
          <div class="gov-kpi-bar" aria-hidden="true">
            <span class="gov-kpi-bar-fill ${meta.cls}" style="width:${hasLim ? pctRem : 0}%;"></span>
          </div>
          <div class="gov-kpi-foot">
            <span class="gov-kpi-role">${esc(_oaRoleTag(a))}</span>
            <span class="gov-kpi-badge ${meta.pillCls}">${esc(meta.label)}</span>
          </div>
        </article>
      `;
    }).join("");

    const poolNote = poolLimit > 0
      ? pickLang(
          `Admin Pool คงเหลือ ${poolRem}/${poolLimit} ข้อความ/เดือน · แยกโควต้า Trust OA & Shop OA อิสระ (แชท 1:1 & Rich Menu ฟรี)`,
          `Admin Pool ${poolRem}/${poolLimit} msgs left/mo · Trust OA & Shop OA keep separate quotas (1:1 chat & Rich Menu free)`
        )
      : pickLang(
          qData?.recommendation_th || "แชท 1:1 และ Rich Menu ไม่เสียโควต้าข้อความ",
          qData?.recommendation_en || "1:1 replies & Rich Menu consume 0 message quota"
        );

    bodyHtml = `
      <div class="gov-quota-kpi-grid" role="list">
        ${kpiCards}
      </div>
      <div class="gov-quota-footnote">
        <span>${esc(poolNote)}</span>
      </div>
    `;
  }

  return `
    <section class="card gov-card" aria-labelledby="gov-quota-title">
      <div class="gov-card-head">
        <div class="gov-card-head-copy">
          <h2 id="gov-quota-title" class="gov-card-title">${esc(t("gov.quotaTitle"))}</h2>
          <div class="gov-card-sub">${esc(t("gov.quotaSub"))}</div>
        </div>
        <button type="button" id="gov-refresh-btn" class="btn btn-ghost gov-refresh-btn" aria-label="${esc(t("gov.quotaRefreshAria"))}">
          ${_svgRefresh()}
          <span>${pickLang("รีเฟรช", "Refresh")}</span>
        </button>
      </div>
      <div id="gov-quotas-grid" class="gov-quotas-container">
        ${bodyHtml}
      </div>
    </section>
  `;
}

function _renderRoleSummaryStripHtml(members) {
  const active = (Array.isArray(members) ? members : []).filter((m) => m.section === "active");
  const shopCount = active.filter((m) => {
    const r = _normMemberRoles(m);
    return r.shop && r.shop !== "NONE";
  }).length;
  const trustCount = active.filter((m) => {
    const r = _normMemberRoles(m);
    return r.trust && r.trust !== "NONE";
  }).length;
  const pwaReadyCount = active.filter((m) => Number(m.pwa_device_count || 0) > 0).length;

  return `
    <div class="gov-kpi-strip" aria-label="${esc(t("gov.tabTeam"))}">
      <div class="gov-kpi-tile">
        <span class="gov-kpi-val is-forest">${active.length}</span>
        <span class="gov-kpi-label">${esc(t("gov.kpiActiveTeam"))}</span>
      </div>
      <div class="gov-kpi-tile">
        <span class="gov-kpi-val">${shopCount}</span>
        <span class="gov-kpi-label">${esc(t("gov.kpiShopTeam"))}</span>
      </div>
      <div class="gov-kpi-tile">
        <span class="gov-kpi-val">${trustCount}</span>
        <span class="gov-kpi-label">${esc(t("gov.kpiTrustTeam"))}</span>
      </div>
      <div class="gov-kpi-tile">
        <span class="gov-kpi-val is-forest">${pwaReadyCount}</span>
        <span class="gov-kpi-label">${esc(t("gov.kpiPwaReady"))}</span>
      </div>
    </div>
    <div class="gov-alert-scope-note" role="note">
      ${_svgBell(15)}
      <span>${esc(t("gov.alertScopeHint"))}</span>
    </div>
  `;
}

function _renderRichMenuSyncCardHtml() {
  return `
    <section class="card gov-card gov-richmenu-card" aria-labelledby="gov-richmenu-title">
      <div class="gov-card-head">
        <div class="gov-card-head-copy">
          <h2 id="gov-richmenu-title" class="gov-card-title">${esc(t("gov.richMenuCardTitle"))}</h2>
          <div class="gov-card-sub">${esc(t("gov.richMenuCardSub"))}</div>
        </div>
      </div>
      <button type="button" id="m-gov-sync-menu-btn" class="btn btn-secondary gov-btn-full">
        ${pickLang("ซิงก์ Rich Menu (4 แท็บ + ผู้ดูแลร้าน)", "Sync Rich Menu (4-Tab + Managers)")}
      </button>
    </section>
  `;
}

function _renderAlertHubCardHtml(data, members) {
  const active = (Array.isArray(members) ? members : []).filter((m) => m.section === "active");
  const totalDevices = active.reduce((acc, m) => acc + Math.max(0, Number(m.pwa_device_count || 0)), 0);
  const rawBase = String(data?.alerts_public_url || "").trim().replace(/\/+$/, "");
  const alertUrl = rawBase ? _safeExternalUrl(`${rawBase}/?openExternalBrowser=1`) : "";

  return `
    <section class="card gov-card gov-alerthub-card" aria-labelledby="gov-alerthub-title">
      <div class="gov-card-head">
        <div class="gov-card-head-with-icon">
          <div class="gov-biz-icon is-forest">${_svgBell(18)}</div>
          <div class="gov-card-head-copy">
            <h2 id="gov-alerthub-title" class="gov-card-title">${esc(t("gov.alertHubTitle"))}</h2>
            <div class="gov-card-sub">${esc(t("gov.alertHubSub"))}</div>
          </div>
        </div>
      </div>
      <div class="gov-alerthub-foot">
        <span class="pill pill-green gov-tabular">${esc(t("gov.alertHubDevices", { count: totalDevices }))}</span>
        ${alertUrl ? `
          <a
            id="gov-open-alerthub-btn"
            class="btn btn-primary gov-alerthub-cta"
            href="${esc(alertUrl)}"
            target="_blank"
            rel="noopener noreferrer"
          >
            <span>${esc(t("gov.alertHubOpen"))}</span>
          </a>
        ` : ""}
      </div>
    </section>
  `;
}

function _renderShopSettingsCardHtml(members, gov) {
  const storeName = _storeName(gov);
  const activeMembers = (Array.isArray(members) ? members : []).filter((m) => m.section === "active");
  const primarySeller =
    activeMembers.find((m) => m.is_primary_seller) ||
    activeMembers.find((m) => !m.is_owner && _normMemberRoles(m).shop === "SHOP_MANAGER") ||
    null;
  const sellerName = primarySeller ? _memberDisplayName(primarySeller) : "Anya";
  const feeVal = String(gov?.shop_platform_fee_pct || "0.00");

  return `
    <section class="card gov-card" aria-labelledby="gov-shop-card-title">
      <div class="gov-card-head">
        <div class="gov-card-head-with-icon">
          <div class="gov-biz-icon is-forest">${_svgStore(18)}</div>
          <div class="gov-card-head-copy">
            <h2 id="gov-shop-card-title" class="gov-card-title">
              ${pickLang("ตั้งค่าร้าน · ", "Store Settings · ")}<span id="gov-shop-title-name">${esc(storeName)}</span>
            </h2>
            <div class="gov-card-sub">${pickLang("ชื่อร้านค้า · ผู้รับรายรับหลัก · ค่าบริการแพลตฟอร์ม", "Store Name · Primary Seller · Platform Fee")}</div>
          </div>
        </div>
      </div>

      <form id="gov-miniapp-form" class="gov-shop-form" novalidate>
        <div class="gov-section-box">
          <div class="gov-section-head">
            <div class="gov-section-title-wrap">
              <span class="gov-section-ico">${_svgTag(15)}</span>
              <label class="gov-section-title" for="m-gov-store-name">${pickLang("ชื่อร้านค้า", "Store Name")}</label>
            </div>
          </div>
          <p id="m-gov-store-name-hint" class="gov-section-desc">
            ${pickLang(
              "แสดงบนหน้าร้านค้า, Rich Menu และการ์ดแจ้งเตือนออเดอร์ (1–120 ตัวอักษร)",
              "Shown on storefront, Rich Menu, and order alerts (1–120 characters)."
            )}
          </p>
          <input
            id="m-gov-store-name"
            name="shop_store_name"
            type="text"
            class="gov-text-input"
            value="${esc(storeName)}"
            required
            maxlength="120"
            autocomplete="off"
            aria-invalid="false"
            aria-describedby="m-gov-store-name-hint"
            data-error="m-gov-store-name-error"
          >
          <div id="m-gov-store-name-error" class="gov-error-msg">
            ${pickLang("กรุณาระบุชื่อร้านค้า (ต้องไม่เป็นค่าว่างและไม่เกิน 120 ตัวอักษร)", "Please enter a store name (1–120 characters).")}
          </div>
        </div>

        <div class="gov-section-box">
          <div class="gov-section-head">
            <div class="gov-section-title-wrap">
              <span class="gov-section-ico">${_svgPercent(15)}</span>
              <span class="gov-section-title">${pickLang("ผลประโยชน์ & ค่าบริการแพลตฟอร์ม", "Revenue & Platform Fee")}</span>
            </div>
          </div>

          <div class="gov-seller-strip">
            <div class="gov-seller-left">
              ${primarySeller ? _renderAvatarHtml(primarySeller, "is-sm") : `<span class="gov-avatar is-sm" style="--av-bg:#2D6A4F;--av-fg:#FFFFFF;"><span class="gov-avatar-initials">AN</span></span>`}
              <div class="gov-seller-copy">
                <div class="gov-seller-label">${pickLang("ผู้รับรายรับหลักของร้าน", "Primary Shop Seller")}</div>
                <div class="gov-seller-name">${esc(sellerName)}</div>
              </div>
            </div>
            <span class="pill pill-green">${pickLang("ยอดขายสุทธิ + ค่าส่ง 100%", "Net Sales + 100% Shipping")}</span>
          </div>

          <label class="gov-fee-field" for="m-gov-fee-pct">
            <div class="gov-fee-row">
              <div class="gov-fee-copy">
                <span class="gov-fee-label">${pickLang("ค่าบริการแพลตฟอร์ม (%)", "Platform Fee (%)")}</span>
                <span class="gov-fee-hint">${pickLang("หักจากยอดสินค้าก่อนค่าส่ง (0.00–50.00%) โอนเข้า Owner", "Of product subtotal before shipping (0.00–50.00%), settled to Owner")}</span>
              </div>
              <div class="gov-fee-input-wrap">
                <input
                  id="m-gov-fee-pct"
                  type="number"
                  inputmode="decimal"
                  step="0.01"
                  min="0"
                  max="50"
                  value="${esc(feeVal)}"
                  class="gov-fee-input"
                  required
                >
                <span class="gov-fee-suffix" aria-hidden="true">%</span>
              </div>
            </div>
          </label>
        </div>

        <div class="gov-form-actions">
          <button type="submit" id="m-gov-save-btn" class="btn btn-primary gov-btn-full">
            ${pickLang("บันทึกการตั้งค่าร้านค้า", "Save Shop Settings")}
          </button>
        </div>
      </form>
    </section>
  `;
}

function _renderOwnerToolsCardHtml(data) {
  const isOwner = Boolean(data?.is_owner);
  if (!isOwner) return "";
  const trustUrl = _safeExternalUrl(data?.trust_admin_url);
  const shopUrl = _safeExternalUrl(data?.shop_admin_url);
  const agenticUrl = _safeExternalUrl(data?.agentic_url);
  if (!trustUrl && !shopUrl && !agenticUrl) return "";

  const rows = [];
  if (trustUrl) {
    rows.push(`
      <a id="gov-open-trust-admin-btn" class="gov-tool-row" href="${esc(trustUrl)}" target="_blank" rel="noopener noreferrer">
        <div class="gov-tool-left">
          <div class="gov-biz-icon is-forest">${_svgSprout(18)}</div>
          <div class="gov-tool-copy">
            <span class="gov-tool-name">Trust Admin (:8490)</span>
            <span class="gov-tool-desc">${esc(t("gov.toolTrustDesc"))}</span>
          </div>
        </div>
        <span class="gov-tool-cta-pill">${esc(t("gov.toolOpen"))}</span>
      </a>
    `);
  }
  if (shopUrl) {
    rows.push(`
      <a id="gov-open-shop-admin-btn" class="gov-tool-row" href="${esc(shopUrl)}" target="_blank" rel="noopener noreferrer">
        <div class="gov-tool-left">
          <div class="gov-biz-icon is-forest">${_svgStore(18)}</div>
          <div class="gov-tool-copy">
            <span class="gov-tool-name">Shop Admin (:8495)</span>
            <span class="gov-tool-desc">${esc(t("gov.toolShopDesc"))}</span>
          </div>
        </div>
        <span class="gov-tool-cta-pill">${esc(t("gov.toolOpen"))}</span>
      </a>
    `);
  }
  if (agenticUrl) {
    rows.push(`
      <a id="gov-open-agentic-btn" class="gov-tool-row" href="${esc(agenticUrl)}" target="_blank" rel="noopener noreferrer">
        <div class="gov-tool-left">
          <div class="gov-biz-icon is-forest">${_svgTerminal(18)}</div>
          <div class="gov-tool-copy">
            <span class="gov-tool-name">Agentic</span>
            <span class="gov-tool-desc">${esc(t("gov.toolAgenticDesc"))}</span>
          </div>
        </div>
        <span class="gov-tool-cta-pill">${esc(t("gov.toolOpen"))}</span>
      </a>
    `);
  }

  return `
    <section class="card gov-card gov-agentic-card" aria-labelledby="gov-tools-title">
      <div class="gov-card-head">
        <div class="gov-card-head-copy">
          <h2 id="gov-tools-title" class="gov-card-title">${esc(t("gov.toolsTitle"))}</h2>
          <div class="gov-card-sub">${esc(t("gov.toolsSub"))}</div>
        </div>
        <span class="gov-access-pill is-owner-only">
          ${_svgLock(12)}
          <span>${pickLang("เฉพาะ Owner เท่านั้น", "Owner Only")}</span>
        </span>
      </div>
      <div class="gov-tools-list">
        ${rows.join("")}
      </div>
    </section>
  `;
}

export function renderGovernanceView(main, ctx = {}) {
  const { toast, confirmSheet, params = {}, initialFetch = true } = ctx;
  const rawParamBiz = String(params.biz || "").trim().toLowerCase();
  if (rawParamBiz && rawParamBiz !== _lastParamBiz) {
    _activeBiz = _normalizeBizTab(rawParamBiz);
    _lastParamBiz = rawParamBiz;
  } else if (!VALID_BIZ.has(_activeBiz)) {
    _activeBiz = "team";
  }

  let _loading = false;
  let _loadError = "";
  let _announceTimer = null;

  function _announceFormError(text) {
    const region = main.querySelector("#gov-a11y-announcer");
    if (!region) return;
    clearTimeout(_announceTimer);
    region.textContent = "";
    if (!text) return;
    _announceTimer = setTimeout(() => {
      region.textContent = text;
    }, 300);
  }

  function _validateStoreNameInput(inputEl, { markInteracted = false, announce = false } = {}) {
    if (!inputEl) return true;
    const trimmed = String(inputEl.value || "").trim();
    const valid = trimmed.length >= 1 && trimmed.length <= 120;
    const errMsg = pickLang("กรุณาระบุชื่อร้านค้า (1–120 ตัวอักษร)", "Please enter a store name (1–120 characters)");
    inputEl.setCustomValidity(valid ? "" : errMsg);
    const showErr = !valid && (markInteracted || inputEl.classList.contains("user-invalid-fallback"));
    if (markInteracted) {
      inputEl.classList.toggle("user-invalid-fallback", !valid);
    } else if (valid) {
      inputEl.classList.remove("user-invalid-fallback");
    }
    inputEl.setAttribute("aria-invalid", showErr ? "true" : "false");
    _linkInputError(inputEl, showErr);
    const errEl = main.querySelector("#m-gov-store-name-error");
    if (errEl) errEl.classList.toggle("is-visible", showErr);
    if (showErr && announce) _announceFormError(errMsg);
    else if (valid) _announceFormError("");
    return valid;
  }

  function _paint() {
    const data = _cachedGovRes || {};
    const gov = data.governance || {};
    const storeName = _storeName(gov);
    const members = Array.isArray(data.group_members) ? data.group_members : [];
    const charterMembers = Array.isArray(data.charter_members) ? data.charter_members : members;
    const quotas = data.quotas || {};

    if (_bcPreset === "install_pwa") {
      if (!_bcTitleDirty) _bcTitle = t("gov.bcPresetPwaTitle");
      if (!_bcBodyDirty) _bcBody = t("gov.bcPresetPwaBody");
    }

    const bizTabsHtml = `
      <nav class="gov-biz-tabs" role="tablist" aria-label="${pickLang("เลือกมุมมอง Charter", "Charter Section")}">
        <button type="button" role="tab" aria-selected="${_activeBiz === "team" ? "true" : "false"}" class="gov-biz-tab ${_activeBiz === "team" ? "is-active" : ""}" data-gov-biz="team">
          ${esc(t("gov.tabTeam"))}
        </button>
        <button type="button" role="tab" aria-selected="${_activeBiz === "comms" ? "true" : "false"}" class="gov-biz-tab ${_activeBiz === "comms" ? "is-active" : ""}" data-gov-biz="comms">
          ${esc(t("gov.tabComms"))}
        </button>
        <button type="button" role="tab" aria-selected="${_activeBiz === "business" ? "true" : "false"}" class="gov-biz-tab ${_activeBiz === "business" ? "is-active" : ""}" data-gov-biz="business">
          ${esc(t("gov.tabBusiness"))}
        </button>
      </nav>
    `;

    const errorHtml = _loadError
      ? `<section class="card card-danger"><div style="color:var(--status-loss);font-weight:700;">${esc(_loadError)}</div></section>`
      : "";

    let bodySections = "";
    if (_activeBiz === "comms") {
      bodySections =
        _renderAlertHubCardHtml(data, charterMembers) +
        _renderBroadcastCardHtml(charterMembers, data) +
        _renderQuotaCardHtml(quotas, _loading);
    } else if (_activeBiz === "business") {
      bodySections =
        _renderShopSettingsCardHtml(charterMembers, gov) +
        _renderOwnerToolsCardHtml(data);
    } else {
      bodySections =
        _renderRoleSummaryStripHtml(charterMembers) +
        _renderCharterCardHtml(charterMembers) +
        _renderRichMenuSyncCardHtml();
    }

    main.innerHTML = `
      <div class="gov-shell-wrap">
        <div id="gov-a11y-announcer" class="visually-hidden" aria-live="polite"></div>
        ${bizTabsHtml}
        ${errorHtml}
        ${bodySections}
      </div>
    `;

    _wireAvatarFallbacks(main);

    const _updateBcPreview = () => {
      const pvEl = main.querySelector("#gov-bc-preview");
      if (!pvEl) return;
      const pv = _computeBroadcastPreview(charterMembers, _bcAudience, _bcCustomUids);
      pvEl.textContent = t("gov.bcPreviewText", { send: pv.send, revoked: pv.revoked, quota: pv.send });
    };

    main.querySelectorAll("[data-gov-biz], [data-gov-switch-biz]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const next = _normalizeBizTab(btn.dataset.govBiz || btn.dataset.govSwitchBiz || "team");
        if (VALID_BIZ.has(next) && next !== _activeBiz) {
          _activeBiz = next;
          _paint();
        }
      });
    });

    main.querySelector("#gov-refresh-btn")?.addEventListener("click", () => loadGov(true));

    // Charter: Refresh OA Followers
    main.querySelector("#gov-refresh-followers-btn")?.addEventListener("click", async () => {
      const btn = main.querySelector("#gov-refresh-followers-btn");
      if (btn) btn.disabled = true;
      try {
        const res = await apiRequest("/api/v1/miniapp/governance/refresh-followers", { method: "POST", body: {} });
        if (_cachedGovRes) {
          _cachedGovRes = {
            ..._cachedGovRes,
            charter_members: Array.isArray(res?.charter_members) ? res.charter_members : _cachedGovRes.charter_members,
            group_members: Array.isArray(res?.group_members) ? res.group_members : _cachedGovRes.group_members,
          };
        }
        if (toast) toast(t("gov.charterRefreshOk"), "ok");
        _paint();
      } catch (err) {
        if (toast) toast(err.message || pickLang("รีเฟรชผู้ติดตามไม่สำเร็จ", "Failed to refresh followers"), "err");
      } finally {
        if (btn) btn.disabled = false;
      }
    });

    // Charter: Per-business role selects
    main.querySelectorAll(".gov-role-select[data-charter-role-uid]").forEach((sel) => {
      sel.addEventListener("change", async () => {
        const uid = String(sel.dataset.charterRoleUid || "").trim();
        const biz = String(sel.dataset.biz || "").trim();
        const val = String(sel.value || "NONE").trim().toUpperCase();
        if (!uid || !biz) return;
        sel.disabled = true;
        try {
          const res = await apiRequest("/api/v1/miniapp/governance/roles", {
            method: "POST",
            body: { line_uid: uid, [biz]: val },
          });
          if (_cachedGovRes) {
            _cachedGovRes = {
              ..._cachedGovRes,
              governance: res?.governance || _cachedGovRes.governance,
              charter_members: Array.isArray(res?.charter_members) ? res.charter_members : _cachedGovRes.charter_members,
              group_members: Array.isArray(res?.group_members) ? res.group_members : _cachedGovRes.group_members,
            };
          }
          if (toast) toast(t("gov.roleSaved"), "ok");
          _paint();
        } catch (err) {
          if (toast) toast(err.message || pickLang("อัปเดตบทบาทไม่สำเร็จ", "Role update failed"), "err");
          await loadGov(false);
        } finally {
          sel.disabled = false;
        }
      });
    });

    // Charter: 1-click Safe Offboard with 5-layer explanation modal
    main.querySelectorAll(".gov-offboard-btn[data-offboard-uid]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const uid = String(btn.dataset.offboardUid || "").trim();
        const name = String(btn.dataset.offboardName || uid).trim();
        if (!uid) return;
        let reasonVal = "";

        const runOffboard = async () => {
          btn.disabled = true;
          try {
            const res = await apiRequest("/api/v1/miniapp/governance/offboard", {
              method: "POST",
              body: { line_uid: uid, reason: reasonVal },
            });
            if (_cachedGovRes) {
              _cachedGovRes = {
                ..._cachedGovRes,
                governance: res?.governance || _cachedGovRes.governance,
                charter_members: Array.isArray(res?.charter_members) ? res.charter_members : _cachedGovRes.charter_members,
                group_members: Array.isArray(res?.group_members) ? res.group_members : _cachedGovRes.group_members,
              };
            }
            if (toast) toast(t("gov.offboardOk"), "ok");
            _paint();
            const ck = res?.checklist || {};
            return {
              ok: true,
              title: t("gov.offboardOk"),
              detail: name,
              kvDetails: [
                { k: pickLang("1. ล้างบทบาททั้งหมด", "1. Roles Cleared"), v: ck.roles_cleared ? "OK" : "-" },
                { k: pickLang("2. ล็อก Rich Menu", "2. Rich Menu Locked"), v: ck.rich_menu_locked ? "OK" : "Fallback" },
                { k: pickLang("3. ลบ PWA Push", "3. Push Subscriptions Purged"), v: ck.push_purged ? "OK" : "0 devices" },
                { k: pickLang("4. เพิกถอนเซสชัน", "4. Sessions Revoked"), v: ck.sessions_revoked ? "OK" : "-" },
                { k: pickLang("5. ตัดจาก Broadcast", "5. Broadcast Excluded"), v: ck.broadcast_excluded ? "OK" : "-" },
              ],
            };
          } catch (err) {
            if (toast) toast(err.message || pickLang("ถอดสิทธิ์ไม่สำเร็จ", "Offboard failed"), "err");
            throw err;
          } finally {
            btn.disabled = false;
          }
        };

        if (typeof confirmSheet === "function") {
          confirmSheet({
            title: t("gov.offboardTitle"),
            confirmLabel: t("gov.offboardConfirm"),
            danger: true,
            renderBody: (bodyEl) => {
              bodyEl.innerHTML = `
                <p style="font-size:13px;font-weight:700;margin-bottom:6px;">
                  ${esc(pickLang(`ยืนยันถอดสิทธิ์ ${name} ทันทีด้วยระบบแยก 5 ชั้น:`, `Confirm 5-layer isolation offboarding for ${name}:`))}
                </p>
                <ol class="gov-offboard-modal-list">
                  <li>${esc(pickLang("ล้างสิทธิ์ Trade / Trust / Shop เป็นไม่มีสิทธิ์ทันที", "Clear Trade / Trust / Shop roles to No Access"))}</li>
                  <li>${esc(pickLang("ล็อก Rich Menu บน RichMeWell Admin (@678clhio) เป็นเมนูพื้นฐาน", "Lock Rich Menu on RichMeWell Admin (@678clhio) to locked default"))}</li>
                  <li>${esc(pickLang("ลบอุปกรณ์แจ้งเตือน PWA Push ทั้งหมดทันที", "Purge all PWA Web Push subscriptions immediately"))}</li>
                  <li>${esc(pickLang("เพิกถอนคุกกี้และเซสชันทุกโดเมนทันที", "Revoke all cross-domain sessions immediately"))}</li>
                  <li>${esc(pickLang("ตัดชื่อออกจากการส่ง Broadcast ทีมงานอัตโนมัติ", "Exclude from future Team Broadcasts automatically"))}</li>
                </ol>
                <div class="gov-offboard-tip">
                  ${esc(pickLang(
                    "หมายเหตุ: การยังเป็นเพื่อนใน LINE OA จะไม่มีสิทธิ์เข้าถึงข้อมูลใดๆ ทั้งสิ้น (หากต้องการซ่อนแชท 1:1 ถาวร สามารถกด Block เพิ่มใน LINE OA Manager ได้)",
                    "Note: Remaining a LINE OA follower grants 0 system access. For 1:1 chat hiding, you may also block the user in LINE OA Manager."
                  ))}
                </div>
                <label class="gov-field-stack">
                  <span class="gov-field-label">${esc(pickLang("เหตุผลในการถอดสิทธิ์ (ไม่บังคับ)", "Reason (optional)"))}</span>
                  <input id="gov-offboard-reason-input" type="text" class="gov-text-input" maxlength="200" placeholder="${esc(pickLang("เช่น พนักงานลาออก / สิ้นสุดหน้าที่", "e.g. Staff departed"))}">
                </label>
              `;
              bodyEl.querySelector("#gov-offboard-reason-input")?.addEventListener("input", (ev) => {
                reasonVal = String(ev.target.value || "").trim();
              });
            },
            onConfirm: runOffboard,
          });
        } else {
          runOffboard();
        }
      });
    });

    // Charter: Restore member
    main.querySelectorAll(".gov-restore-btn[data-restore-uid]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const uid = String(btn.dataset.restoreUid || "").trim();
        if (!uid) return;
        btn.disabled = true;
        try {
          const res = await apiRequest("/api/v1/miniapp/governance/restore", {
            method: "POST",
            body: { line_uid: uid },
          });
          if (_cachedGovRes) {
            _cachedGovRes = {
              ..._cachedGovRes,
              governance: res?.governance || _cachedGovRes.governance,
              charter_members: Array.isArray(res?.charter_members) ? res.charter_members : _cachedGovRes.charter_members,
              group_members: Array.isArray(res?.group_members) ? res.group_members : _cachedGovRes.group_members,
            };
          }
          if (toast) toast(t("gov.restoreOk"), "ok");
          _paint();
        } catch (err) {
          if (toast) toast(err.message || pickLang("กู้คืนสิทธิ์ไม่สำเร็จ", "Restore failed"), "err");
        } finally {
          btn.disabled = false;
        }
      });
    });

    // Charter: Inline Owner nickname edit / save / cancel
    main.querySelectorAll(".gov-nick-edit-btn[data-nick-edit-uid]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const uid = String(btn.dataset.nickEditUid || "").trim();
        if (!uid) return;
        _editingNicknameUid = _editingNicknameUid === uid ? "" : uid;
        _paint();
        if (_editingNicknameUid) {
          main.querySelector(`.gov-nick-editor[data-nick-editor-uid="${CSS.escape(uid)}"] .gov-nick-input`)?.focus();
        }
      });
    });

    main.querySelectorAll(".gov-nick-cancel-btn[data-nick-cancel-uid]").forEach((btn) => {
      btn.addEventListener("click", () => {
        _editingNicknameUid = "";
        _paint();
      });
    });

    main.querySelectorAll(".gov-nick-save-btn[data-nick-save-uid]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const uid = String(btn.dataset.nickSaveUid || "").trim();
        if (!uid) return;
        const editor = btn.closest(".gov-nick-editor");
        const input = editor?.querySelector(".gov-nick-input");
        const nickname = String(input?.value || "").trim().slice(0, 40);
        btn.disabled = true;
        try {
          const res = await apiRequest("/api/v1/miniapp/governance/nickname", {
            method: "POST",
            body: { line_uid: uid, nickname },
          });
          if (_cachedGovRes) {
            _cachedGovRes = {
              ..._cachedGovRes,
              charter_members: Array.isArray(res?.charter_members) ? res.charter_members : _cachedGovRes.charter_members,
              group_members: Array.isArray(res?.group_members) ? res.group_members : _cachedGovRes.group_members,
            };
          }
          _editingNicknameUid = "";
          if (toast) toast(t("gov.nickSaved"), "ok");
          _paint();
        } catch (err) {
          if (toast) toast(err.message || pickLang("อัปเดตชื่อเล่นไม่สำเร็จ", "Failed to update note"), "err");
        } finally {
          btn.disabled = false;
        }
      });
    });

    main.querySelectorAll(".gov-nick-editor .gov-nick-input").forEach((inp) => {
      inp.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter") {
          ev.preventDefault();
          inp.closest(".gov-nick-editor")?.querySelector(".gov-nick-save-btn")?.click();
        } else if (ev.key === "Escape") {
          ev.preventDefault();
          _editingNicknameUid = "";
          _paint();
        }
      });
    });

    // Team Broadcast card wiring
    main.querySelectorAll(".gov-aud-pill[data-bc-aud]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const nextAud = String(btn.dataset.bcAud || "all_admins");
        if (nextAud !== _bcAudience) {
          _bcAudience = nextAud;
          _paint();
        }
      });
    });

    main.querySelectorAll('input[name="gov_bc_target_uid"]').forEach((chk) => {
      chk.addEventListener("change", () => {
        const uid = String(chk.value || "").trim();
        if (!uid) return;
        if (chk.checked) _bcCustomUids.add(uid);
        else _bcCustomUids.delete(uid);
        chk.closest(".gov-check-pill")?.classList.toggle("is-checked", chk.checked);
        _updateBcPreview();
      });
    });

    const bcTitleEl = main.querySelector("#gov-bc-title");
    const bcBodyEl = main.querySelector("#gov-bc-body");
    const bcCtaEl = main.querySelector("#gov-bc-cta");
    bcTitleEl?.addEventListener("input", () => {
      _bcTitle = String(bcTitleEl.value || "");
      _bcTitleDirty = _bcPreset === "install_pwa" ? _bcTitle !== t("gov.bcPresetPwaTitle") : Boolean(_bcTitle.trim());
    });
    bcBodyEl?.addEventListener("input", () => {
      _bcBody = String(bcBodyEl.value || "");
      _bcBodyDirty = _bcPreset === "install_pwa" ? _bcBody !== t("gov.bcPresetPwaBody") : Boolean(_bcBody.trim());
    });
    bcCtaEl?.addEventListener("input", () => { _bcCta = String(bcCtaEl.value || ""); });

    main.querySelector("#gov-bc-preset-pwa")?.addEventListener("click", () => {
      _bcPreset = "install_pwa";
      _bcTitleDirty = false;
      _bcBodyDirty = false;
      _bcTitle = t("gov.bcPresetPwaTitle");
      _bcBody = t("gov.bcPresetPwaBody");
      _paint();
    });

    main.querySelector("#gov-bc-preset-clear")?.addEventListener("click", () => {
      _bcPreset = "";
      if (!_bcTitleDirty) _bcTitle = "";
      if (!_bcBodyDirty) _bcBody = "";
      _bcTitleDirty = false;
      _bcBodyDirty = false;
      _paint();
    });

    main.querySelector("#gov-bc-send-btn")?.addEventListener("click", async () => {
      const sendBtn = main.querySelector("#gov-bc-send-btn");
      const title = String(bcTitleEl?.value || _bcTitle || "").trim();
      const body = String(bcBodyEl?.value || _bcBody || "").trim();
      const ctaUrl = String(bcCtaEl?.value || _bcCta || "").trim();
      if (!title || !body) {
        if (toast) toast(pickLang("กรุณากรอกหัวข้อและเนื้อหาข้อความ", "Please enter broadcast title and message"), "err");
        return;
      }
      if (sendBtn) sendBtn.disabled = true;
      try {
        const res = await apiRequest("/api/v1/miniapp/governance/broadcast", {
          method: "POST",
          body: {
            title,
            body,
            audience: _bcAudience,
            target_uids: _bcAudience === "custom" ? Array.from(_bcCustomUids) : null,
            cta_url: ctaUrl,
            cta_preset: _bcPreset,
          },
        });
        if (toast) {
          toast(
            t("gov.bcSentOk", {
              sent: Number(res?.sent_count || 0),
              revoked: Number(res?.skipped_revoked || 0),
              quota: Number(res?.quota_used_delta || 0),
            }),
            "ok"
          );
        }
        _bcTitle = "";
        _bcBody = "";
        _bcCta = "";
        _bcPreset = "";
        _bcTitleDirty = false;
        _bcBodyDirty = false;
        _paint();
      } catch (err) {
        if (toast) toast(err.message || pickLang("ส่งประกาศทีมไม่สำเร็จ", "Team broadcast failed"), "err");
      } finally {
        if (sendBtn) sendBtn.disabled = false;
      }
    });

    // Store Name post-interaction validation + live header preview
    const storeInput = main.querySelector("#m-gov-store-name");
    if (storeInput) {
      storeInput.addEventListener("blur", () => {
        _validateStoreNameInput(storeInput, { markInteracted: true, announce: true });
      });
      storeInput.addEventListener("input", () => {
        _validateStoreNameInput(storeInput, { markInteracted: false });
        const titleNameEl = main.querySelector("#gov-shop-title-name");
        if (titleNameEl) {
          const liveVal = String(storeInput.value || "").trim() || storeName;
          titleNameEl.textContent = liveVal;
        }
      });
    }

    main.querySelector("#gov-miniapp-form")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const sInput = main.querySelector("#m-gov-store-name");
      if (sInput && !_validateStoreNameInput(sInput, { markInteracted: true })) {
        sInput.focus();
        return;
      }

      const saveBtn = main.querySelector("#m-gov-save-btn");
      if (saveBtn) saveBtn.disabled = true;
      try {
        const cleanStoreName = String(sInput?.value || storeName).trim();
        const feeVal = Number(main.querySelector("#m-gov-fee-pct")?.value || 0).toFixed(2);

        const savedRes = await miniappApi.saveGovernanceSettings({
          shop_store_name: cleanStoreName,
          shop_platform_fee_pct: feeVal,
        });
        if (_cachedGovRes) {
          _cachedGovRes = {
            ..._cachedGovRes,
            governance: savedRes.governance || _cachedGovRes.governance,
            charter_members: Array.isArray(savedRes.charter_members)
              ? savedRes.charter_members
              : _cachedGovRes.charter_members,
            group_members: Array.isArray(savedRes.group_members)
              ? savedRes.group_members
              : _cachedGovRes.group_members,
          };
        }
        if (toast) {
          toast(
            savedRes.rich_menu_synced
              ? pickLang("บันทึกการตั้งค่าร้านค้าและซิงก์ Rich Menu แล้ว", "Shop settings saved & Rich Menu synced")
              : pickLang("บันทึกการตั้งค่าร้านค้าเรียบร้อยแล้ว", "Shop settings saved"),
            "ok"
          );
        }
        await loadGov(false);
      } catch (err) {
        if (toast) toast(err.message || pickLang("บันทึกไม่สำเร็จ", "Save failed"), "err");
      } finally {
        if (saveBtn) saveBtn.disabled = false;
      }
    });

    main.querySelector("#m-gov-sync-menu-btn")?.addEventListener("click", async () => {
      const btn = main.querySelector("#m-gov-sync-menu-btn");
      if (btn) btn.disabled = true;
      try {
        const res = await miniappApi.syncAdminRichMenus();
        const linkedCnt = Array.isArray(res.linked_manager_uids)
          ? res.linked_manager_uids.length
          : res.sister_linked
            ? 1
            : 0;
        const unlinkedCnt = Array.isArray(res.unlinked_manager_uids)
          ? res.unlinked_manager_uids.length
          : 0;
        if (toast) {
          const msg = unlinkedCnt > 0
            ? pickLang(
                `ซิงก์ Rich Menu 4 แท็บแล้ว (ผู้ดูแลร้าน ${linkedCnt} คน · ถอดสิทธิ์ ${unlinkedCnt} คน)`,
                `Synced 4-tab Rich Menu (${linkedCnt} managers linked, ${unlinkedCnt} unlinked)`
              )
            : pickLang(
                `ซิงก์ Rich Menu 4 แท็บสำเร็จ (Owner + ผู้ดูแลร้าน ${linkedCnt} คน)`,
                `Synced 4-tab Rich Menu (Owner + ${linkedCnt} shop managers)`
              );
          toast(msg, "ok");
        }
      } catch (err) {
        if (toast) {
          toast(
            pickLang(`ซิงก์ Rich Menu ไม่สำเร็จ: ${err.message}`, `Rich Menu sync failed: ${err.message}`),
            "err"
          );
        }
      } finally {
        if (btn) btn.disabled = false;
      }
    });
  }

  async function loadGov(forceRefresh = false) {
    _loading = true;
    _loadError = "";
    if (!_cachedGovRes) _paint();
    const refBtn = main.querySelector("#gov-refresh-btn");
    const profBtn = main.querySelector("#gov-refresh-profiles-btn");
    if (refBtn) refBtn.disabled = true;
    if (profBtn) profBtn.disabled = true;
    try {
      const res = await miniappApi.getGovernance(forceRefresh);
      if (ctx.isCurrent && !ctx.isCurrent()) return;
      _cachedGovRes = res;
      _loading = false;
      _paint();
      if (forceRefresh && toast) {
        toast(pickLang("อัปเดตโควต้าและรูปโปรไฟล์แล้ว", "Quotas and profile photos refreshed"), "ok");
      }
    } catch (err) {
      if (ctx.isCurrent && !ctx.isCurrent()) return;
      _loading = false;
      _loadError = err.message || pickLang("โหลดข้อมูล Chapter ไม่สำเร็จ", "Failed to load Chapter data");
      _paint();
    }
  }

  if (!initialFetch && _cachedGovRes) {
    _paint();
  } else {
    loadGov(false);
  }
}
