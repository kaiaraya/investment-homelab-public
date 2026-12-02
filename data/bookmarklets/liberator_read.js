// Liberator read open orders via POST /va/order — dynamic accountNo + safe JSON (anti-mock source of truth)
// returns {ok, errorCode, errMsg, list, orderNos}
(async (arg) => {
    const raw = typeof arg === 'string' ? JSON.parse(arg || '{}') : (arg || {});
    const getTok = () => { const m = document.cookie.match(/(?:^|;\s*)api-token=([^;]+)/); return m ? decodeURIComponent(m[1]) : null; };
    const tok = getTok();
    if (!tok) return { ok: false, error: 'NO_API_TOKEN', errorCode: 'NO_API_TOKEN' };
    const H = { 'content-type': 'application/json', 'authorization': 'Bearer ' + tok };
    const base = 'https://webtrade.liberator.co.th';
    const safeFetchJson = async (url, opts) => {
        const resp = await fetch(url, opts);
        const httpStatus = Number(resp.status || 0);
        const text = await resp.text();
        try { return { ...(JSON.parse(text) || {}), _httpStatus: httpStatus }; }
        catch (_) { return { _httpError: true, httpStatus, errorCode: -1, errMsg: 'HTTP ' + httpStatus }; }
    };
    const pref = String(raw.accountNo || '').trim();
    let accountNo = '';
    try {
        const prof = await safeFetchJson(base + '/va/profile', { method: 'GET', headers: H });
        if (!prof._httpError && prof.errorCode === 0) {
            const accts = Array.isArray(prof?.result?.accounts) ? prof.result.accounts : [];
            const hit = (pref && accts.find(a => String(a?.accountNo || '').startsWith(pref))) || accts[0];
            if (hit && hit.accountNo) accountNo = String(hit.accountNo);
        }
    } catch (_) {}
    if (!accountNo && pref) accountNo = pref.length === 7 ? pref + '2' : pref;
    if (!accountNo) return { ok: false, error: 'NO_ACCOUNT', errorCode: -1, errMsg: 'NO_ACCOUNT', list: [], orderNos: [] };
    const j = await safeFetchJson(base + '/va/order', {
        method: 'POST',
        headers: H,
        body: JSON.stringify({ accountNo }),
    });
    if (j._httpError) return { ok: false, errorCode: j.errorCode, errMsg: j.errMsg || '', list: [], orderNos: [] };
    const list = Array.isArray(j.result?.list) ? j.result.list : [];
    return { ok: j.errorCode === 0, accountNo, errorCode: j.errorCode, errMsg: j.errMsg || '', list, orderNos: list.map(o => String(o.orderNo)) };
})()
