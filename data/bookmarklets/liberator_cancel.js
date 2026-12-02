// Liberator cancel order via POST /va/order/cancelled → re-read (anti-mock, LIB-RCA-022)
// arg: {orderNo, pin, accountNo?}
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
    const pin = String(raw.pin || '').trim();
    if (!orderNo) return { ok: false, step: 'validate', error: 'NO_ORDER_NO' };
    if (!pin) return { ok: false, step: 'validate', error: 'NO_PIN' };

    const accountNo = await resolveAccountNo(raw.accountNo);
    if (!accountNo) return { ok: false, step: 'profile', error: 'NO_ACCOUNT', errMsg: 'ไม่สามารถอ่านเลขบัญชี Liberator จาก /va/profile ได้', apiToken: tok };

    const canJson = await safeFetchJson(base + '/va/order/cancelled', { method: 'POST', headers: H, body: JSON.stringify({ orderNo: [orderNo], pin }) });
    if (canJson._httpError || canJson._httpStatus === 401 || canJson.errorCode !== 0) {
        return {
            ok: false,
            step: 'cancel',
            httpStatus: canJson.httpStatus || canJson._httpStatus || 0,
            wafBlocked: Boolean(canJson.wafBlocked),
            errorCode: canJson.errorCode,
            error: canJson.error || null,
            errMsg: String(canJson.errMsg || canJson.message || canJson.error || 'cancel failed'),
            apiToken: tok,
        };
    }

    const readJson = await safeFetchJson(base + '/va/order', { method: 'POST', headers: H, body: JSON.stringify({ accountNo }) });
    const list = Array.isArray(readJson?.result?.list) ? readJson.result.list : [];
    const match = list.find(o => String(o.orderNo) === orderNo);
    return {
        ok: true,
        orderNo,
        accountNo,
        cancelled: match ? match.cancelled : null,
        balance: match ? match.balance : null,
        verified: !!(match && (match.cancelled > 0 || match.status === 'XC' || match.status === 'C' || match.balance === 0)),
        list,
    };
})()
