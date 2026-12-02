import { miniappApi } from "../api.js";
import { pickLang, t } from "../i18n.js";
import { svgIcon } from "../icons.js";
import { esc, fmtInt, fmtMoney, getShortUptickTicks, renderErrorRetryCard, runLockedButton } from "../utils.js";

let _state = {
  brokerFilter: "all",
  statusFilter: "open",
  data: null,
  loading: false,
  error: "",
  pendingNegoOrderNo: null,
  lastUpdatedAt: "",
};

function _nowTimeBkk() {
  try {
    return new Date().toLocaleTimeString("th-TH", {
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hour12: false,
    });
  } catch (_err) {
    return "";
  }
}

function renderOrderCard(o) {
  const kind = String(o.kind || "").toLowerCase();
  const side = String(o.side || "").toUpperCase();
  const isOpen = Boolean(o.cancellable);
  const pillCls =
    kind === "matched"
      ? "pill-green"
      : kind === "cancelled" || kind === "rejected"
        ? "pill-muted"
        : "pill-amber";
  const sideCls =
    side === "BUY" || side === "COVER" ? "txt-green" : side === "SHORT" ? "txt-amber" : "txt-red";

  const statusRaw = String(o.status || kind.toUpperCase()).toUpperCase();
  const statusDisplay =
    statusRaw === "OPEN"
      ? pickLang("รอจับคู่", "OPEN")
      : statusRaw === "MATCHED"
        ? pickLang("จับคู่แล้ว", "MATCHED")
        : statusRaw === "CANCELLED"
          ? pickLang("ยกเลิกแล้ว", "CANCELLED")
          : o.status || kind.toUpperCase();

  return `
    <section class="card">
      <div class="card-head">
        <div class="field-row">
          <strong class="${sideCls}">${esc(side)}</strong>
          <strong style="font-size:15px">${esc(o.symbol)}</strong>
          <span class="pill pill-muted">${esc(String(o.broker || "").toUpperCase())}</span>
          ${o.session_expired ? `<span class="pill pill-cached-tag">CACHED</span>` : ""}
        </div>
        <span class="pill ${pillCls}">${esc(statusDisplay)}</span>
      </div>
      <div class="meta-row">
        <span>#${esc(o.order_no)}</span>
        <span>${esc(t("orders.price"))} <strong>฿${fmtMoney(o.price)}</strong></span>
        <span>${esc(t("orders.matched"))} ${fmtInt(o.matched_volume)}/${fmtInt(o.volume)} (${esc(t("orders.pending"))} ${fmtInt(o.balance)})</span>
      </div>
      ${
        o.session_expired && (kind === "open" || kind === "partial")
          ? `<div class="order-cached-hint">${esc(t("orders.reconnectToAct", { broker: String(o.broker || "").toUpperCase() }))}</div>`
          : ""
      }
      ${
        isOpen
          ? `<div class="btn-row">
               <button class="btn btn-ghost" data-nego-order='${esc(JSON.stringify(o))}' type="button">${esc(t("orders.amend"))}</button>
               <button class="btn btn-danger-soft" data-cancel-order='${esc(JSON.stringify(o))}' type="button">${esc(t("orders.cancel"))}</button>
             </div>`
          : ""
      }
    </section>
  `;
}

export async function renderOrdersView(container, ctx) {
  const { params = {}, toast, confirmSheet, navigate, refreshStatus = null, initialFetch = true, isCurrent = () => true, syncNav = null } = ctx;

  if (params._consumePrefill && (params.nego_order_no || params.order_no || params.status_filter)) {
    if (params.nego_order_no || params.order_no) {
      _state.pendingNegoOrderNo = String(params.nego_order_no || params.order_no);
    }
    if (["open", "matched", "all"].includes(String(params.status_filter || "").toLowerCase())) {
      _state.statusFilter = String(params.status_filter).toLowerCase();
    }
    delete params._consumePrefill;
  }

  const openFastNegoSheet = (o) => {
    const side = String(o.side || "").toUpperCase();
    const isShort = side === "SHORT";
    let quote = null;
    let quoteErr = "";
    let loadingQuote = true;
    let mode = "custom";
    let customPrice = String(o.price ?? "");
    let controlsRef = null;

    confirmSheet({
      title: t("orders.amendTitle", { side, sym: o.symbol, no: o.order_no }),
      confirmLabel: t("orders.amendConfirm"),
      danger: false,
      busyTitle: t("orders.amendBusy", { sym: o.symbol, no: o.order_no }),
      renderBody: (bodyEl, controls) => {
        controlsRef = controls;

        const paintSheet = () => {
          const q = quote;
          const activeRules = (ctx.statusData && ctx.statusData.trading_rules) || {};
          const uptickTicks =
            q && q.short_uptick_ticks !== undefined
              ? (Number(q.short_uptick_ticks) === 1 ? 1 : 0)
              : getShortUptickTicks(activeRules, o.symbol);
          const lureOk = Boolean(q && q.lure_plan && q.lure_plan.ok);
          const matchAllowed = q ? (q.match_allowed !== undefined ? Boolean(q.match_allowed) : !isShort) : !isShort;
          const matchOk = Boolean(q && q.match_plan && q.match_plan.ok && matchAllowed);
          const numPx = Number(customPrice);
          const canSubmit =
            mode === "lure"
              ? lureOk
              : mode === "match"
                ? matchOk
                : Number.isFinite(numPx) && numPx > 0;
          controls.setConfirmEnabled(canSubmit);

          const modeSummary =
            mode === "lure" && lureOk
              ? t("orders.modeLure", { px: fmtMoney(q.lure_plan.price) })
              : mode === "match" && matchOk
                ? t("orders.modeMatch", { px: fmtMoney(q.match_plan.price) })
                : t("orders.modeCustom", { px: Number.isFinite(numPx) && numPx > 0 ? fmtMoney(numPx) : "—" });
          controls.setConfirmLabel(modeSummary);

          const strictReason = q && q.strict_uptick_reason ? ` (${esc(q.strict_uptick_reason)})` : "";
          const shortBannerHtml = isShort
            ? uptickTicks === 0
              ? `<div class="txt-sky" style="font-size:12px">${esc(pickLang(matchOk ? "SHORT (+0): วาง ≥ Last หรือจับคู่ทันที (Bid1 ≥ Last)" : "SHORT (+0): วาง ≥ Last แบบ Lure (Bid1 < Last)", matchOk ? "SHORT (+0): Place ≥ Last or Match immediately (Bid1 ≥ Last)" : "SHORT (+0): Place ≥ Last using Lure (Bid1 < Last)"))}</div>`
              : `<div class="txt-amber" style="font-size:12px">${esc(pickLang(`SHORT (+1 Strict Uptick${strictReason}): ตั้ง Lure > Last เท่านั้น`, `SHORT (+1 Strict Uptick${strictReason}): Lure > Last only`))}</div>`
            : "";

          const matchBtnHtml = matchOk
            ? `<button id="nego-match-btn" class="btn btn-success ${mode === "match" ? "pill-sky" : ""}" type="button">Match ฿${fmtMoney(q.match_plan.price)}</button>`
            : "";

          bodyEl.innerHTML = `
            <div style="display:flex;flex-direction:column;gap:10px">
              <div class="meta-row">
                <span class="pill pill-muted">${esc(String(o.broker || "").toUpperCase())}</span>
                <span>${esc(t("orders.origPrice"))} <strong>฿${fmtMoney(o.price)}</strong></span>
                <span><strong>${esc(t("orders.remainingShares", { vol: fmtInt(o.balance) }))}</strong></span>
              </div>
              ${shortBannerHtml}
              ${loadingQuote ? `<div class="muted" style="font-size:12px">${esc(t("orders.loadingQuote"))}</div>` : ""}
              ${quoteErr ? `<div class="txt-amber" style="font-size:12px">${esc(t("orders.quoteFail", { err: quoteErr }))}</div>` : ""}
              <div class="quote-strip">
                <button class="quote-box" data-fill-px="${q?.bid_1 ?? ""}" ${!q?.bid_1 ? "disabled" : ""} type="button">
                  <small>Bid1</small><strong>${q?.bid_1 ? `฿${fmtMoney(q.bid_1)}` : "—"}</strong>
                </button>
                <button class="quote-box" data-fill-px="${q?.last ?? ""}" ${!q?.last ? "disabled" : ""} type="button">
                  <small>Last</small><strong>${q?.last ? `฿${fmtMoney(q.last)}` : "—"}</strong>
                </button>
                <button class="quote-box" data-fill-px="${q?.offer_1 ?? ""}" ${!q?.offer_1 ? "disabled" : ""} type="button">
                  <small>Offer1</small><strong>${q?.offer_1 ? `฿${fmtMoney(q.offer_1)}` : "—"}</strong>
                </button>
              </div>
              <div class="btn-row">
                <button id="nego-lure-btn" class="btn btn-amber ${mode === "lure" ? "pill-sky" : ""}" ${!lureOk ? "disabled" : ""} type="button">
                  Lure ${lureOk ? `฿${fmtMoney(q.lure_plan.price)}` : `(${esc(q?.lure_plan?.reason || pickLang("รอราคา", "Waiting"))})`}
                </button>
                ${matchBtnHtml}
              </div>
              <div class="field-col">
                <label class="field-label" for="nego-custom-px">${esc(t("orders.customPxLabel"))}</label>
                <div class="price-stepper">
                  <button id="nego-tick-down" class="btn btn-ghost" type="button">- Tick</button>
                  <input id="nego-custom-px" class="text-input" type="number" step="0.01" min="0.01" value="${esc(customPrice)}" inputmode="decimal">
                  <button id="nego-tick-up" class="btn btn-ghost" type="button">+ Tick</button>
                </div>
              </div>
            </div>
          `;

          bodyEl.querySelectorAll("[data-fill-px]").forEach((box) => {
            box.onclick = () => {
              const val = box.dataset.fillPx;
              if (!val) return;
              mode = "custom";
              customPrice = String(val);
              paintSheet();
            };
          });

          const lureBtn = bodyEl.querySelector("#nego-lure-btn");
          if (lureBtn && lureOk) {
            lureBtn.onclick = () => {
              mode = "lure";
              customPrice = String(q.lure_plan.price);
              paintSheet();
            };
          }

          const matchBtn = bodyEl.querySelector("#nego-match-btn");
          if (matchBtn && matchOk) {
            matchBtn.onclick = () => {
              mode = "match";
              customPrice = String(q.match_plan.price);
              paintSheet();
            };
          }

          const pxInput = bodyEl.querySelector("#nego-custom-px");
          if (pxInput) {
            pxInput.oninput = () => {
              mode = "custom";
              customPrice = pxInput.value;
              const n = Number(customPrice);
              controls.setConfirmEnabled(Number.isFinite(n) && n > 0);
              controls.setConfirmLabel(`✅ กำหนดเอง → ฿${Number.isFinite(n) && n > 0 ? fmtMoney(n) : "—"}`);
            };
          }

          const tickDown = bodyEl.querySelector("#nego-tick-down");
          const tickUp = bodyEl.querySelector("#nego-tick-up");
          const stepTick = async (dir) => {
            const cur = Number((pxInput && pxInput.value) || customPrice || o.price || 0);
            if (!Number.isFinite(cur) || cur <= 0) {
              toast("กรุณาระบุราคาก่อนปรับ Tick", "err");
              return;
            }
            if (tickDown) tickDown.disabled = true;
            if (tickUp) tickUp.disabled = true;
            try {
              const q2 = await miniappApi.getNegoQuote(o.broker, o.symbol, o.side, cur);
              const nxt = dir > 0 ? q2.tick_up : q2.tick_down;
              if (nxt) {
                mode = "custom";
                customPrice = String(nxt);
              }
            } catch (err) {
              toast(`❌ ปรับ Tick ไม่สำเร็จ: ${err.message}`, "err");
            } finally {
              paintSheet();
            }
          };
          if (tickDown) tickDown.onclick = () => stepTick(-1);
          if (tickUp) tickUp.onclick = () => stepTick(1);
        };

        paintSheet();
        miniappApi
          .getNegoQuote(o.broker, o.symbol, o.side, o.price)
          .then((qData) => {
            quote = qData;
            quoteErr = "";
          })
          .catch((err) => {
            quoteErr = err?.message || "ไม่สามารถดึง Quote ได้";
            toast(`❌ ดึงราคาสดไม่สำเร็จ: ${quoteErr}`, "err");
          })
          .finally(() => {
            loadingQuote = false;
            if (controlsRef && bodyEl.isConnected) paintSheet();
          });
      },
      onConfirm: async () => {
        const targetPx =
          mode === "lure" && quote?.lure_plan?.ok
            ? quote.lure_plan.price
            : mode === "match" && quote?.match_plan?.ok
              ? quote.match_plan.price
              : Number(customPrice);
        const res = await miniappApi.executeNego({
          broker: o.broker,
          order_no: o.order_no,
          symbol: o.symbol,
          side: o.side,
          volume: o.balance,
          old_price: o.price,
          mode,
          custom_price: mode === "custom" ? Number(customPrice) : null,
        });
        try {
          await loadData();
        } catch (_ignored) {
          // Amend succeeded; preserve result summary even if refresh fails.
        }
        const noChange = Boolean(res && res.no_change);
        const isDry = Boolean(res && res.dry_run);
        return {
          ok: true,
          kind: noChange ? "warn" : isDry ? "dry" : "ok",
          dryRun: isDry,
          title: noChange
            ? "⏭️ ราคาเดิมตรงเป้าหมายแล้ว"
            : isDry
              ? "🧪 [DRY-RUN] ต่อราคาแล้ว"
              : "✅ แก้ราคาสำเร็จ",
          detail:
            res?.message ||
            `${o.side} ${o.symbol} #${o.order_no}: ฿${fmtMoney(o.price)} → ฿${fmtMoney(targetPx)}`,
          details: [
            { label: "ออเดอร์", value: `#${o.order_no} (${o.side} ${o.symbol})` },
            { label: "ราคา", value: `฿${fmtMoney(o.price)} → ฿${fmtMoney(res?.new_price ?? targetPx)}` },
            { label: "โหมด", value: `${mode.toUpperCase()}${isDry ? " · DRY-RUN" : ""}` },
          ],
          ctas: [{ label: "⏱️ ไปหน้า Schedule", onClick: () => navigate("nego") }],
          closeLabel: "ปิด",
        };
      },
    });
  };

  const paint = () => {
    if (!isCurrent() || !container.isConnected) return;
    if (syncNav) syncNav();
    const d = _state.data;
    const allOrders = (d && d.orders) || [];
    const brokers = (d && d.brokers) || {};
    const sessionExpList = Array.isArray(d && d.session_expired_brokers) ? d.session_expired_brokers : [];
    const isSessionExpiredCached = Boolean(d && d.session_expired && sessionExpList.length > 0);
    const isOffHoursCached = Boolean(d && (d.off_hours_cached || (d.stale_cached && !isSessionExpiredCached)));
    const cachedShortTs = d && d.cached_as_of ? String(d.cached_as_of).replace("T", " ").slice(0, 16) : "";
    const expSlugs = Array.from(new Set(sessionExpList.map((x) => String(x.broker || "").toLowerCase()).filter(Boolean)));
    const expNames = expSlugs.map((s) => s.toUpperCase()).join(" + ");
    const tsSuffix = cachedShortTs ? ` · ${pickLang(`ข้อมูล ณ ${cachedShortTs}`, `As of ${cachedShortTs}`)}` : "";
    const downMsgs = Object.values(brokers)
      .filter((b) => b && !b.available)
      .map((b) => `${String(b.broker || "").toUpperCase()}: ${b.error || "Session Down"}`);

    const filtered = allOrders.filter((o) => {
      if (_state.brokerFilter !== "all" && o.broker !== _state.brokerFilter) return false;
      if (_state.statusFilter === "open") return o.kind === "open" || o.kind === "partial";
      if (_state.statusFilter === "matched") return o.kind === "matched";
      return true;
    });

    container.innerHTML = `
      <section class="card orders-filter-card">
        <div class="orders-head-row">
          <div>
            <div class="card-title">${svgIcon("orders", 17)} ${esc(t("orders.title", { count: filtered.length }))}</div>
            ${_state.lastUpdatedAt ? `<div class="muted" style="font-size:11.5px">${esc(t("orders.updatedAt", { time: _state.lastUpdatedAt }))}</div>` : ""}
          </div>
          <div class="orders-head-controls">
            <select id="orders-broker-select" class="select-input select-compact" aria-label="${esc(t("common.allBrokers"))}">
              <option value="all" ${_state.brokerFilter === "all" ? "selected" : ""}>${esc(t("common.allBrokers"))}</option>
              <option value="kss" ${_state.brokerFilter === "kss" ? "selected" : ""}>KSS</option>
              <option value="lib" ${_state.brokerFilter === "lib" ? "selected" : ""}>LIB</option>
            </select>
            <button id="orders-sync-btn" class="pill-btn pill-sky ${_state.loading ? "is-loading" : ""}" type="button" ${_state.loading ? 'disabled aria-busy="true"' : ""}>
              ${svgIcon("refresh", 13, _state.loading ? "spin-inline" : "")}<span>${esc(_state.loading ? t("common.syncing") : t("common.refresh"))}</span>
            </button>
          </div>
        </div>
        <div class="seg-bar seg-compact">
          <button class="seg-btn ${_state.statusFilter === "open" ? "active" : ""}" data-sfilter="open" type="button">${esc(t("orders.tabOpen", { count: (d && d.counts?.open) || 0 }))}</button>
          <button class="seg-btn ${_state.statusFilter === "matched" ? "active" : ""}" data-sfilter="matched" type="button">${esc(t("orders.tabMatched", { count: (d && d.counts?.matched) || 0 }))}</button>
          <button class="seg-btn ${_state.statusFilter === "all" ? "active" : ""}" data-sfilter="all" type="button">${esc(t("orders.tabAll", { count: (d && d.counts?.total) || 0 }))}</button>
        </div>
      </section>

      ${
        isSessionExpiredCached
          ? `<section class="session-drop-banner" id="orders-session-drop-banner" role="alert">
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
             </section>`
          : ""
      }

      ${
        isOffHoursCached
          ? `<section class="card" id="orders-offhours-cache-banner">
               <div class="field-row" style="gap:6px">
                 <span class="pill pill-amber">${esc(pickLang("ข้อมูลปิดตลาดล่าสุด", "Cached EOD"))}</span>
                 <span class="muted" style="font-size:12px">${esc(
                   pickLang(
                     `โบรกเกอร์ปิดปรับปรุงช่วงค่ำ${cachedShortTs ? ` · ข้อมูล ณ ${cachedShortTs}` : ""}`,
                     `Broker off-hours maintenance${cachedShortTs ? ` · As of ${cachedShortTs}` : ""}`
                   )
                 )}</span>
               </div>
             </section>`
          : ""
      }

      ${
        downMsgs.length
          ? `<section class="card card-danger">
               <div class="card-title">${svgIcon("alert", 16)} ${esc(t("orders.brokerWarn"))}</div>
               <div class="muted">${esc(downMsgs.join(" · "))}</div>
               <button class="btn btn-primary" data-jump-brokers="1" type="button">${svgIcon("brokers", 15)} ${esc(t("common.checkBrokers"))}</button>
             </section>`
          : ""
      }

      ${
        _state.error
          ? renderErrorRetryCard({
              title: pickLang("โหลดคำสั่งซื้อขายไม่สำเร็จ", "Failed to load orders"),
              message: _state.error,
              retryId: "orders-retry-btn",
            })
          : ""
      }

      ${
        !d
          ? _state.error
            ? ""
            : `<section class="card"><div class="muted">${esc(_state.loading ? t("common.loading") : t("orders.emptyAll"))}</div></section>`
          : filtered.length === 0
            ? `<section class="card"><div class="muted">${esc(_state.statusFilter === "open" ? t("orders.emptyOpen") : _state.statusFilter === "matched" ? t("orders.emptyMatched") : t("orders.emptyAll"))}</div></section>`
            : filtered.map(renderOrderCard).join("")
      }
    `;

    container.querySelectorAll("[data-sfilter]").forEach((btn) => {
      btn.onclick = () => {
        _state.statusFilter = btn.dataset.sfilter;
        paint();
      };
    });
    const brokerSel = container.querySelector("#orders-broker-select");
    if (brokerSel) {
      brokerSel.onchange = () => {
        _state.brokerFilter = brokerSel.value;
        paint();
      };
    }

    const syncBtn = container.querySelector("#orders-sync-btn");
    if (syncBtn) syncBtn.onclick = () => loadData();

    const retryBtn = container.querySelector("#orders-retry-btn");
    if (retryBtn) retryBtn.onclick = () => loadData();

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
            await loadData();
            return;
          }
          if (st === "AUTHENTICATED") {
            toast(`✅ ${t("brokers.reconnectBroker", { broker: slug.toUpperCase() })}`, "ok");
            await loadData();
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

    container.querySelectorAll("[data-nego-order]").forEach((btn) => {
      btn.onclick = () => {
        const o = JSON.parse(btn.dataset.negoOrder);
        openFastNegoSheet(o);
      };
    });

    container.querySelectorAll("[data-cancel-order]").forEach((btn) => {
      btn.onclick = () => {
        const o = JSON.parse(btn.dataset.cancelOrder);
        confirmSheet({
          title: `ยกเลิกออเดอร์ #${o.order_no}?`,
          body: `${o.side} ${o.symbol} จำนวนค้าง ${fmtInt(o.balance)} หุ้น @ ฿${fmtMoney(o.price)} (${String(o.broker).toUpperCase()})`,
          confirmLabel: "ยืนยันยกเลิก",
          danger: true,
          busyTitle: `⏳ กำลังยกเลิกออเดอร์ #${o.order_no}...`,
          onConfirm: async () => {
            const res = await miniappApi.cancelOrder(o.broker, o.order_no, o.symbol);
            try {
              await loadData();
            } catch (_ignored) {
              // Cancel succeeded; preserve clear confirmation summary.
            }
            const isDry = Boolean(res && res.dry_run);
            return {
              ok: true,
              dryRun: isDry,
              title: isDry ? "🧪 [DRY-RUN] ยกเลิกออเดอร์แล้ว" : "✅ ยกเลิกออเดอร์สำเร็จ",
              detail: `#${o.order_no} (${o.side} ${o.symbol} ${fmtInt(o.balance)} หุ้น)`,
              details: [
                { label: "เลขออเดอร์", value: `#${o.order_no}` },
                { label: "หุ้น / ฝั่ง", value: `${o.symbol} · ${o.side}` },
                { label: "จำนวน", value: `${fmtInt(o.balance)} หุ้น` },
                { label: "โบรกเกอร์", value: String(o.broker || "").toUpperCase() },
              ],
              ctas: [{ label: "🔄 รีเฟรช Orders", onClick: () => loadData() }],
              closeLabel: "ปิด",
            };
          },
        });
      };
    });
  };

  const loadData = async () => {
    if (_state.loading) return;
    _state.loading = true;
    _state.error = "";
    paint();
    try {
      const [ordRes] = await Promise.allSettled([
        miniappApi.getOrders("all"),
        typeof refreshStatus === "function" ? refreshStatus(false) : Promise.resolve(null),
      ]);
      if (ordRes.status === "rejected") {
        throw ordRes.reason;
      }
      _state.data = ordRes.value;
      _state.lastUpdatedAt = _nowTimeBkk();
      _state.error = "";
    } catch (err) {
      _state.error = err?.message || "เชื่อมต่อไม่สำเร็จ";
      toast(`❌ อ่านออเดอร์ไม่สำเร็จ: ${_state.error}`, "err");
    } finally {
      _state.loading = false;
    }
    paint();

    if (isCurrent() && _state.pendingNegoOrderNo && _state.data) {
      const targetNo = _state.pendingNegoOrderNo;
      _state.pendingNegoOrderNo = null;
      const match = (_state.data.orders || []).find(
        (x) => String(x.order_no) === targetNo && x.cancellable
      );
      if (match) {
        openFastNegoSheet(match);
      }
    }
  };

  if (initialFetch) {
    await loadData();
  } else {
    paint();
  }
}
