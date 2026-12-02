// Liberator place order via /va/order/pre-place → /va/order/place → re-read (anti-mock, LIB-RCA-022)
// arg: {symbol, side: 'Buy'|'Sell', volume, price, pin, dryRun?, accountNo?}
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

    const symbol = String(raw.symbol || '').trim().toUpperCase();
    const sideRaw = String(raw.side || '').toUpperCase();
    const side = (sideRaw === 'SELL' || sideRaw === 'S') ? 'Sell' : 'Buy';
    const volume = parseInt(raw.volume || 0, 10);
    const price = parseFloat(raw.price);
    const pin = String(raw.pin || '').trim();
    const dryRun = Boolean(raw.dryRun);

    if (!symbol) return { ok: false, step: 'validate', error: 'NO_SYMBOL' };
    if (!volume || volume <= 0 || volume % 100 !== 0) return { ok: false, step: 'validate', error: 'INVALID_VOLUME', volume };
    if (!(price > 0)) return { ok: false, step: 'validate', error: 'INVALID_PRICE', price };
    if (!pin) return { ok: false, step: 'validate', error: 'NO_PIN' };

    const accountNo = await resolveAccountNo(raw.accountNo);
    if (!accountNo) return { ok: false, step: 'profile', error: 'NO_ACCOUNT', errMsg: 'ไม่สามารถอ่านเลขบัญชี Liberator จาก /va/profile ได้', apiToken: tok };

    const payload = {
        accountNo, icebergVol: 0, volume, symbol, side, pin, price,
        priceType: 'Limit', validityType: 'Day', nvdr: false, ip: ''
    };

    const preJson = await safeFetchJson(base + '/va/order/pre-place', { method: 'POST', headers: H, body: JSON.stringify(payload) });
    if (preJson._httpError || preJson._httpStatus === 401 || preJson.errorCode !== 0) {
        return {
            ok: false,
            step: 'pre-place',
            httpStatus: preJson.httpStatus || preJson._httpStatus || 0,
            wafBlocked: Boolean(preJson.wafBlocked),
            errorCode: preJson.errorCode,
            error: preJson.error || null,
            errMsg: String(preJson.errMsg || preJson.message || preJson.error || 'pre-place failed'),
            apiToken: tok,
        };
    }

    if (dryRun) return { ok: true, dryRun: true, accountNo, preview: preJson.result };

    const now = new Date();
    const p = n => String(n).padStart(2, '0');
    const tstamp = `${now.getFullYear()}-${p(now.getMonth()+1)}-${p(now.getDate())} ${p(now.getHours())}:${p(now.getMinutes())}:${p(now.getSeconds())}.${String(now.getMilliseconds()).padStart(3,'0')}`;
    const placeJson = await safeFetchJson(base + '/va/order/place', { method: 'POST', headers: H, body: JSON.stringify({ ...payload, tstamp }) });
    if (placeJson._httpError || placeJson._httpStatus === 401 || placeJson.errorCode !== 0) {
        return {
            ok: false,
            step: 'place',
            httpStatus: placeJson.httpStatus || placeJson._httpStatus || 0,
            wafBlocked: Boolean(placeJson.wafBlocked),
            errorCode: placeJson.errorCode,
            error: placeJson.error || null,
            errMsg: String(placeJson.errMsg || placeJson.message || placeJson.error || 'place failed'),
            apiToken: tok,
        };
    }

    const readJson = await safeFetchJson(base + '/va/order', { method: 'POST', headers: H, body: JSON.stringify({ accountNo }) });
    const list = Array.isArray(readJson?.result?.list) ? readJson.result.list : [];
    const sideCode = side === 'Buy' ? 'B' : 'S';
    const match = list.find(o => o.symbol === symbol && o.side === sideCode && Math.abs(parseFloat(o.price) - price) < 1e-6 && o.status === 'PENDING');
    return { ok: true, accountNo, preview: preJson.result, orderNo: match ? match.orderNo : null, verified: !!match, list };
})()
