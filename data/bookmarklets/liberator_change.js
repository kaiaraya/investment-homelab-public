// Liberator change order in-place via pre-read POST /va/order → PUT /va/order → re-read (anti-mock, LIB-RCA-022)
// arg: {orderNo, price, volume?, expectedSymbol?, accountNo?, pin}
(async (arg) => {
    const raw = typeof arg === 'string' ? JSON.parse(arg || '{}') : (arg || {});
    const getTok = () => { const m = document.cookie.match(/(?:^|;\s*)api-token=([^;]+)/); return m ? decodeURIComponent(m[1]) : null; };
    const tok = getTok();
    if (!tok) return { ok: false, step: 'auth', httpStatus: 401, errorCode: 'NO_API_TOKEN', error: 'NO_API_TOKEN', errMsg: 'Missing api-token cookie' };

    const H = { 'content-type': 'application/json', 'authorization': 'Bearer ' + tok };
    const base = 'https://webtrade.liberator.co.th';

    const safeFetchJson = async (url, opts) => {
        const resp = await fetch(url, opts);
        const httpStatus = Number(resp.status || 0);
        const text = await resp.text();
        let data = null;
        try { data = JSON.parse(text); } catch (_) { data = null; }
        if (!data || typeof data !== 'object') {
            return {
                _httpError: true,
                httpStatus,
                wafBlocked: httpStatus === 403,
                error: 'HTTP_' + httpStatus,
                errMsg: httpStatus === 403 ? 'Imperva WAF HTTP 403' : ('Non-JSON HTTP ' + httpStatus),
            };
        }
        data._httpStatus = httpStatus;
        return data;
    };

    const resolveAccountNo = async (prefRaw) => {
        const pref = String(prefRaw || '').trim();
        try {
            const prof = await safeFetchJson(base + '/va/profile', { method: 'GET', headers: H });
            if (!prof._httpError && prof.errorCode === 0) {
                const accts = Array.isArray(prof?.result?.accounts) ? prof.result.accounts : [];
                const hit = (pref && accts.find(a => String(a?.accountNo || '').startsWith(pref))) || accts[0];
                if (hit && hit.accountNo) return String(hit.accountNo);
            }
        } catch (_) {}
        if (pref) return pref.length === 7 ? pref + '2' : pref;
        return '';
    };

    const orderNo = String(raw.orderNo || '').trim();
    const price = parseFloat(raw.price);
    const reqVolume = parseInt(raw.volume || 0, 10);
    const expectedSymbol = String(raw.expectedSymbol || raw.symbol || '').trim().toUpperCase();
    const pin = String(raw.pin || '').trim();
    if (!orderNo) return { ok: false, step: 'validate', error: 'NO_ORDER_NO', errMsg: 'Missing orderNo' };
    if (!(price > 0)) return { ok: false, step: 'validate', error: 'INVALID_PRICE', errMsg: 'Invalid price' };
    if (!pin) return { ok: false, step: 'validate', error: 'NO_PIN', errMsg: 'Missing PIN' };

    const accountNo = await resolveAccountNo(raw.accountNo);
    if (!accountNo) return { ok: false, step: 'profile', error: 'NO_ACCOUNT', errMsg: 'ไม่สามารถอ่านเลขบัญชี Liberator จาก /va/profile ได้', apiToken: tok };

    // 1. Pre-read live order row: verify identity, matched==0 (C2), open status, and fallback volume when volume==0
    const preRead = await safeFetchJson(base + '/va/order', { method: 'POST', headers: H, body: JSON.stringify({ accountNo }) });
    if (preRead._httpError || preRead.errorCode !== 0) {
        return {
            ok: false,
            step: 'pre-read',
            httpStatus: preRead.httpStatus || preRead._httpStatus || 0,
            wafBlocked: Boolean(preRead.wafBlocked),
            errorCode: preRead.errorCode,
            error: preRead.error || 'PRE_READ_FAILED',
            errMsg: preRead.errMsg || preRead.message || 'อ่านตารางคำสั่งก่อนแก้ราคาไม่สำเร็จ',
            apiToken: tok,
        };
    }
    const preList = Array.isArray(preRead?.result?.list) ? preRead.result.list : [];
    const target = preList.find(o => String(o.orderNo) === orderNo);
    if (!target) {
        return { ok: false, step: 'pre-read', error: 'ORDER_NOT_FOUND', errMsg: `ไม่พบคำสั่ง #${orderNo} ในตารางคำสั่ง`, apiToken: tok };
    }
    const actualSym = String(target.symbolDisplay || target.symbol || '').trim().toUpperCase();
    if (expectedSymbol && actualSym && actualSym !== expectedSymbol) {
        return {
            ok: false,
            step: 'identity',
            error: 'SYMBOL_MISMATCH',
            expectedSymbol,
            actualSymbol: actualSym,
            errMsg: `ชื่อหุ้นของคำสั่ง #${orderNo} คือ ${actualSym} ไม่ตรงกับ ${expectedSymbol} (ยกเลิกการแก้ราคา)`,
            apiToken: tok,
        };
    }
    const matchedVol = parseInt(target.matched ?? target.matchedVol ?? target.matchedVolume ?? 0, 10) || 0;
    if (matchedVol > 0) {
        return {
            ok: false,
            step: 'state',
            error: 'PARTIAL_MATCHED',
            matched: matchedVol,
            errMsg: `คำสั่ง #${orderNo} จับคู่ไปแล้ว ${matchedVol} หุ้น — งดแก้ราคาอัตโนมัติ`,
            apiToken: tok,
        };
    }
    const st = String(target.status || target.statusShow || '').trim().toUpperCase();
    const closedStatuses = ['M', 'MATCHED', 'C', 'CANCELLED', 'XC', 'R', 'REJECTED', 'E', 'EXPIRED'];
    const balanceVol = parseInt(target.balance ?? target.unmatchedVol ?? target.volume ?? 0, 10) || 0;
    if (closedStatuses.includes(st) || balanceVol <= 0) {
        return {
            ok: false,
            step: 'state',
            error: 'ORDER_NOT_OPEN',
            errMsg: `คำสั่ง #${orderNo} ไม่อยู่ในสถานะรอจับคู่ (${st || 'CLOSED'})`,
            apiToken: tok,
        };
    }

    const effVolume = reqVolume > 0 ? reqVolume : balanceVol;
    if (!(effVolume > 0)) {
        return { ok: false, step: 'validate', error: 'INVALID_VOLUME', errMsg: 'จำนวนหุ้นสำหรับแก้ราคาไม่ถูกต้อง', apiToken: tok };
    }

    // 2. Mutate in-place via PUT /va/order (zero DOM clicks, zero div.overlay deadlock)
    const chgJson = await safeFetchJson(base + '/va/order', {
        method: 'PUT',
        headers: H,
        body: JSON.stringify({ orderNo, volume: effVolume, pin, price, ip: '' }),
    });
    if (chgJson._httpError || chgJson._httpStatus === 401 || chgJson.errorCode !== 0) {
        return {
            ok: false,
            step: 'change',
            httpStatus: chgJson.httpStatus || chgJson._httpStatus || 0,
            wafBlocked: Boolean(chgJson.wafBlocked),
            errorCode: chgJson.errorCode,
            error: chgJson.error || null,
            errMsg: String(chgJson.errMsg || chgJson.message || chgJson.error || 'แก้ราคาไม่สำเร็จ'),
            apiToken: tok,
        };
    }

    // 3. Post-amend re-read (Anti-Mock)
    const readJson = await safeFetchJson(base + '/va/order', { method: 'POST', headers: H, body: JSON.stringify({ accountNo }) });
    const list = Array.isArray(readJson?.result?.list) ? readJson.result.list : [];
    const match = list.find(o => String(o.orderNo) === orderNo);
    const verified = !!(match && Math.abs(parseFloat(match.price) - price) < 1e-6);
    return {
        ok: true,
        orderNo,
        accountNo,
        symbol: actualSym,
        oldPrice: parseFloat(target.price || 0),
        changedPrice: match ? parseFloat(match.price) : null,
        volume: effVolume,
        verified,
        list,
    };
})()
