// Liberator write-authority pre-check via POST /va/check-pin (LIB-RCA-022)
// arg: {pin}
(async (arg) => {
    const raw = typeof arg === 'string' ? JSON.parse(arg || '{}') : (arg || {});
    const getTok = () => { const m = document.cookie.match(/(?:^|;\s*)api-token=([^;]+)/); return m ? decodeURIComponent(m[1]) : null; };
    const tok = getTok();
    if (!tok) return { ok: false, step: 'auth', httpStatus: 401, errorCode: 'NO_API_TOKEN', error: 'NO_API_TOKEN', errMsg: 'Missing api-token cookie' };

    const pin = String(raw.pin || '').trim();
    if (!pin) return { ok: false, step: 'validate', error: 'NO_PIN', errMsg: 'Missing Liberator PIN' };

    const ctrl = typeof AbortController !== 'undefined' ? new AbortController() : null;
    const timer = ctrl ? setTimeout(() => ctrl.abort(), 8000) : null;
    try {
        const resp = await fetch('https://webtrade.liberator.co.th/va/check-pin', {
            method: 'POST',
            headers: { 'content-type': 'application/json', 'authorization': 'Bearer ' + tok },
            body: JSON.stringify({ pin }),
            signal: ctrl ? ctrl.signal : undefined,
        });
        const httpStatus = Number(resp.status || 0);
        const text = await resp.text();
        let data = null;
        try { data = JSON.parse(text); } catch (_) { data = null; }
        if (!data || typeof data !== 'object') {
            return {
                ok: false,
                step: 'check-pin',
                httpStatus,
                wafBlocked: httpStatus === 403,
                error: 'HTTP_' + httpStatus,
                errMsg: httpStatus === 403 ? 'Imperva WAF HTTP 403' : ('Non-JSON HTTP ' + httpStatus),
                apiToken: tok,
            };
        }
        if (httpStatus === 401 || data.errorCode !== 0) {
            return {
                ok: false,
                step: 'check-pin',
                httpStatus,
                errorCode: data.errorCode,
                errMsg: String(data.errMsg || data.message || data.errorMessage || ('HTTP ' + httpStatus)),
                apiToken: tok,
            };
        }
        return { ok: true, httpStatus, result: data.result ?? true };
    } catch (err) {
        return { ok: false, step: 'check-pin', error: 'FETCH_ERROR', errMsg: String(err), apiToken: tok };
    } finally {
        if (timer) clearTimeout(timer);
    }
})()
