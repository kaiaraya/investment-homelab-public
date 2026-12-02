// SBL Borrow snippet: checks market-open form, XD/XR & PP, fills symbol (waiting for Telerik autoPostBack), fills qty, and submits PostBack
(async (arg) => {
    const clean = s => (s || '').replace(/\u00a0/g, ' ').trim();

    if (!location.href.toLowerCase().includes('sbl') && !document.querySelector('#MainCenter_lbBorrow') && !document.querySelector('#MainCenter_pnlBorrow')) {
        return { success: false, status: 'NOT_ON_SBL_PAGE', error: 'Not on SBL Real Time page', current_url: location.href };
    }

    const rawArg = typeof arg === 'string' ? JSON.parse(arg || '{}') : (arg || {});
    const symbol = (rawArg.symbol || '').trim().toUpperCase();
    const volume = parseInt(rawArg.volume || rawArg.quantity || rawArg.qty || 0, 10);
    const dryRun = Boolean(rawArg.dry_run || rawArg.dryRun);

    if (!symbol || !/^[A-Z0-9]{2,10}$/.test(symbol)) {
        return { success: false, status: 'INVALID_SYMBOL', error: `Invalid or missing stock symbol: '${symbol}'` };
    }

    if (!volume || volume <= 0 || volume % 100 !== 0) {
        return { success: false, status: 'INVALID_VOLUME', error: `Volume must be positive multiple of 100 shares (got ${volume})` };
    }

    // 0. Pre-open stale DOM guard: if tab was opened before Market Open ("Start"), MainCenter_pnlTran is absent
    const mktStatus = clean(document.querySelector('#MainCenter_lbMktStatus')?.innerText || '');
    if (!document.querySelector('#ctl00_MainCenter_txtSymbol') || !document.querySelector('#MainCenter_lbPP')) {
        return {
            success: false,
            status: 'NEEDS_PAGE_RELOAD',
            mkt_status: mktStatus,
            error: `SBL borrow form not rendered in current DOM (status='${mktStatus || 'unknown'}') — reload MainSBL.aspx`,
        };
    }

    // 1. Mandatory XD/XR risk check from page DOM
    const validCorporateActions = ['XD', 'XR', 'XM', 'XW', 'XB', 'XI', 'XA', 'XE'];
    let xdRiskFound = null;
    document.querySelectorAll('table').forEach(table => {
        if (table.closest('#ctl00_MainCenter_rgTrans_ctl00') || (table.id && table.id.includes('rgTrans'))) return;
        table.querySelectorAll('tr').forEach(tr => {
            const cells = Array.from(tr.querySelectorAll('td, th')).map(c => clean(c.innerText));
            if (cells.length >= 3) {
                const sym = cells[0].toUpperCase();
                const dateStr = cells[1];
                const typeStr = cells[2].toUpperCase();
                if (sym === symbol && validCorporateActions.includes(typeStr)) {
                    xdRiskFound = { symbol: sym, book_date: dateStr, type: typeStr };
                }
            }
        });
    });

    if (xdRiskFound) {
        return {
            success: false,
            status: 'BLOCKED_BY_XD_XR',
            is_blocked: true,
            symbol: symbol,
            corporate_action: xdRiskFound,
            error: `Symbol ${symbol} has upcoming ${xdRiskFound.type} on ${xdRiskFound.book_date} (100% dividend compensation risk)`
        };
    }

    // 2. Extract Purchasing Power (PP)
    const readPP = () => {
        const lbPPText = document.querySelector('#MainCenter_lbPP')?.innerText || '';
        const hdPPVal = document.querySelector('#MainCenter_hdPP')?.value || '';
        const match = lbPPText.match(/PP\s*=\s*([0-9,.]+)/i) || document.body.innerText.match(/PP\s*=\s*([0-9,.]+)/i);
        if (match) return parseFloat(match[1].replace(/,/g, '')) || 0.0;
        if (hdPPVal) return parseFloat(String(hdPPVal).replace(/,/g, '')) || 0.0;
        return 0.0;
    };
    const pp = readPP();
    if (pp <= 0) {
        return {
            success: false,
            status: 'INSUFFICIENT_PURCHASING_POWER',
            purchasing_power: pp,
            mkt_status: mktStatus,
            error: `Purchasing Power is zero or negative (${pp})`
        };
    }

    const extractTransactions = () => {
        const items = [];
        const dataTable = document.querySelector('#ctl00_MainCenter_rgTrans_ctl00');
        if (!dataTable) return items;
        dataTable.querySelectorAll('tbody tr, tr.rgRow, tr.rgAltRow').forEach(tr => {
            const cells = Array.from(tr.querySelectorAll('td')).map(c => clean(c.innerText));
            if (cells.length >= 9) {
                const refNo = cells[0].toUpperCase();
                if (refNo && !/no records|ลำดับ/i.test(refNo)) {
                    const returnBtn = tr.querySelector("a[id*='RadReturn']") ||
                        [...tr.querySelectorAll('a,button')].find(b => /คืน|return/i.test(b.textContent || '')) || null;
                    items.push({
                        ref_no: refNo,
                        tran_date: cells[1] || '',
                        time: cells[2] || '',
                        symbol: (cells[3] || '').toUpperCase(),
                        type: cells[4] || '',
                        quantity: parseInt((cells[5] || '').replace(/,/g, ''), 10) || 0,
                        borrow_price: parseFloat((cells[6] || '').replace(/,/g, '')) || 0.0,
                        borrow_value: parseFloat((cells[7] || '').replace(/,/g, '')) || 0.0,
                        fee_rate: parseFloat(cells[8] || '') || 3.5,
                        close_date: cells[9] || '',
                        has_return_button: !!returnBtn,
                        return_button_id: returnBtn ? returnBtn.id : null
                    });
                }
            }
        });
        return items;
    };

    const consumeRadAlerts = () => {
        const isVis = (node) => {
            if (!node) return false;
            const st = window.getComputedStyle(node);
            if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return false;
            const r = node.getBoundingClientRect();
            return r.width > 0 && r.height > 0;
        };
        const texts = [];
        document.querySelectorAll('.rwDialogText, .rwDialogMessage').forEach(node => {
            if (!isVis(node)) return;
            const t = clean(node.innerText || node.textContent || '');
            if (t) texts.push(t);
        });
        document.querySelectorAll('.rwOkBtn, .rwPopupButton, .RadWindow .rwControlButtons a, [role="dialog"] button').forEach(btn => {
            if (!isVis(btn)) return;
            const lbl = clean(btn.innerText || btn.value || btn.title || '').toLowerCase();
            if (btn.classList.contains('rwOkBtn') || btn.classList.contains('rwPopupButton') || /^(ok|ตกลง|ใช่|yes|close|ปิด)$/i.test(lbl)) {
                try { btn.click(); } catch (e) {}
            }
        });
        return texts;
    };

    const prm = (typeof Sys !== 'undefined' && Sys.WebForms && Sys.WebForms.PageRequestManager) ?
        Sys.WebForms.PageRequestManager.getInstance() : null;

    const waitForEndRequest = (triggerFn, timeoutMs = 6000) => new Promise((resolve) => {
        let done = false;
        let reqStarted = false;
        const finish = (result) => {
            if (!done) {
                done = true;
                if (prm) {
                    try { prm.remove_beginRequest(onBegin); } catch (e) {}
                    try { prm.remove_endRequest(onEnd); } catch (e) {}
                }
                resolve({ ...result, started: reqStarted });
            }
        };
        const onBegin = () => { reqStarted = true; };
        const onEnd = (sender, args) => {
            const err = args && args.get_error ? args.get_error() : null;
            if (err && args.set_errorHandled) {
                try { args.set_errorHandled(true); } catch (e) {}
            }
            if (err) {
                finish({ success: false, status: 'POSTBACK_ERROR', error: err.message || String(err) });
            } else {
                finish({ success: true, status: 'SUBMITTED' });
            }
        };
        if (prm) {
            prm.add_beginRequest(onBegin);
            prm.add_endRequest(onEnd);
        }
        const timer = setTimeout(() => finish({ success: true, status: 'TIMEOUT_RESOLVE' }), timeoutMs);
        try {
            triggerFn(() => reqStarted);
        } catch (ex) {
            clearTimeout(timer);
            finish({ success: false, status: 'TRIGGER_ERROR', error: ex.message || String(ex) });
        }
        if (!prm) {
            setTimeout(() => { clearTimeout(timer); finish({ success: true, status: 'NO_PRM_DELAY' }); }, 450);
        }
    });

    const syncClientState = (csId, patch) => {
        const csEl = document.getElementById(csId);
        if (!csEl) return;
        try {
            const st = JSON.parse(csEl.value || '{}');
            Object.assign(st, patch);
            csEl.value = JSON.stringify(st);
        } catch (e) {}
    };

    const beforeTxs = extractTransactions();
    const beforeRefs = new Set(beforeTxs.map(t => t.ref_no));
    const nativeAlerts = [];
    const origAlert = window.alert;
    window.alert = (msg) => { nativeAlerts.push(clean(String(msg || ''))); };

    try {
        // 3a. Fill Symbol and allow Telerik autoPostBack to settle before touching Qty
        const symInput = document.querySelector('#ctl00_MainCenter_txtSymbol');
        if (!symInput) {
            return { success: false, status: 'FORM_INPUTS_NOT_FOUND', error: 'Could not find ctl00_MainCenter_txtSymbol' };
        }
        if (clean(symInput.value).toUpperCase() !== symbol) {
            const symWait = await waitForEndRequest(() => {
                try {
                    if (typeof $find === 'function') {
                        const radSym = $find('ctl00_MainCenter_txtSymbol');
                        if (radSym && typeof radSym.set_value === 'function') {
                            radSym.set_value(symbol);
                        }
                    }
                } catch (e) {}
                const el = document.querySelector('#ctl00_MainCenter_txtSymbol');
                if (el) {
                    el.focus();
                    el.value = symbol;
                    el.dispatchEvent(new Event('input', { bubbles: true }));
                    el.dispatchEvent(new Event('change', { bubbles: true }));
                    syncClientState('ctl00_MainCenter_txtSymbol_ClientState', {
                        enabled: true,
                        validationText: symbol,
                        valueAsString: symbol,
                        lastSetTextBoxValue: symbol,
                    });
                    el.blur();
                }
                setTimeout(() => {
                    if (prm && !prm.get_isInAsyncPostBack() && typeof __doPostBack === 'function') {
                        const limitVal = document.querySelector('#MainCenter_hdLimit')?.value;
                        if (!limitVal) {
                            try { __doPostBack('ctl00$MainCenter$txtSymbol', ''); } catch (e) {}
                        }
                    }
                }, 120);
            }, 3500);
            if (!symWait.success && symWait.status === 'POSTBACK_ERROR') {
                return { success: false, status: 'SYMBOL_POSTBACK_ERROR', symbol, error: symWait.error };
            }
        }

        const symAlerts = [...nativeAlerts, ...consumeRadAlerts()];
        if (symAlerts.length) {
            return {
                success: false,
                status: 'SYMBOL_REJECTED',
                symbol: symbol,
                volume: volume,
                purchasing_power: readPP(),
                radalerts: symAlerts,
                error: symAlerts.join(' | '),
            };
        }

        // 3b. Re-query Qty after symbol postback (UpdatePanel may have replaced nodes)
        const qtyInput = document.querySelector('#ctl00_MainCenter_txtQty');
        if (!qtyInput) {
            return { success: false, status: 'FORM_INPUTS_NOT_FOUND', error: 'Could not find ctl00_MainCenter_txtQty after symbol lookup' };
        }
        try {
            if (typeof $find === 'function') {
                const radQty = $find('ctl00_MainCenter_txtQty');
                if (radQty && typeof radQty.set_value === 'function') {
                    radQty.set_value(volume);
                }
            }
        } catch (e) {}
        if (!qtyInput.value || qtyInput.value.replace(/,/g, '') !== String(volume)) {
            qtyInput.focus();
            qtyInput.value = String(volume);
        }
        qtyInput.dispatchEvent(new Event('input', { bubbles: true }));
        qtyInput.dispatchEvent(new Event('change', { bubbles: true }));
        syncClientState('ctl00_MainCenter_txtQty_ClientState', {
            enabled: true,
            validationText: String(volume),
            valueAsString: String(volume),
            lastSetTextBoxValue: Number(volume).toLocaleString('en-US'),
        });

        // 4. DRY_RUN early exit (do not submit)
        if (dryRun) {
            return {
                success: true,
                status: 'DRY_RUN_ARMED',
                dry_run: true,
                symbol: symbol,
                volume: volume,
                purchasing_power: readPP(),
                hd_limit: document.querySelector('#MainCenter_hdLimit')?.value || '',
                hd_balance: document.querySelector('#MainCenter_hdBalance')?.value || '',
                message: `[DRY-RUN] SBL borrow form filled for ${symbol} ${volume} shares. PostBack held.`
            };
        }

        // 5. LIVE PostBack Execution
        const lbBorrow = document.querySelector('#MainCenter_lbBorrow');
        if (!lbBorrow) {
            return { success: false, status: 'BORROW_BUTTON_NOT_FOUND', error: 'lbBorrow PostBack trigger not found' };
        }

        const submitResult = await waitForEndRequest(() => {
            lbBorrow.click();
        }, 6500);

        const radAlerts = [];
        let afterTxs = beforeTxs;
        let newContract = null;
        for (let tick = 0; tick < 6; tick++) {
            await new Promise(r => setTimeout(r, 250));
            for (const msg of [...nativeAlerts.splice(0), ...consumeRadAlerts()]) {
                if (msg && !radAlerts.includes(msg)) radAlerts.push(msg);
            }
            afterTxs = extractTransactions();
            newContract = afterTxs.find(t => t.symbol === symbol && !t.close_date && !beforeRefs.has(t.ref_no)) || null;
            if (newContract || radAlerts.length) break;
        }

        const hasErrorAlert = radAlerts.some(m => !/สำเร็จ|success/i.test(m));
        if (!newContract && (hasErrorAlert || !submitResult.success)) {
            return {
                success: false,
                status: 'BORROW_REJECTED',
                symbol: symbol,
                volume: volume,
                purchasing_power: readPP(),
                radalerts: radAlerts,
                error: radAlerts.join(' | ') || submitResult.error || `SBL borrow for ${symbol} (${volume}) was not confirmed in grid`,
            };
        }

        const matchedOpen = newContract || afterTxs.find(t => t.symbol === symbol && !t.close_date) || null;
        return {
            success: true,
            status: newContract ? 'SBL_BORROW_SUBMITTED' : submitResult.status,
            symbol: symbol,
            volume: volume,
            transaction_id: matchedOpen ? matchedOpen.ref_no : null,
            contract: matchedOpen,
            active_borrow_transactions: afterTxs,
            purchasing_power: readPP(),
            radalerts: radAlerts,
            submitted_at: new Date().toISOString()
        };
    } finally {
        window.alert = origAlert;
    }
})()
