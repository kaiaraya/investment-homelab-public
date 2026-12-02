# -*- coding: utf-8 -*-
"""Shared broker session daemon: launch Chrome (CDP), login once, keep alive.

Run directly (legacy argv form) or via `scripts/broker_probe.py --broker <slug> start-session`.

Usage:
    .venv/bin/python scripts/broker_cdp/session_daemon.py kss 300
    .venv/bin/python scripts/broker_cdp/session_daemon.py liberator 300
"""
import asyncio
import inspect
import json
import logging
import os
import subprocess
import sys
import time
from typing import List, Optional, Tuple

from playwright.async_api import BrowserContext, async_playwright

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _REPO_ROOT)
from app.core.config import settings  # noqa: E402
from app.services.broker_cdp.login_progress import (  # noqa: E402
    get_login_progress,
    set_login_progress,
)
from scripts.broker_cdp.client import cdp_url_for, is_cdp_available  # noqa: E402
from scripts.broker_cdp.brokers import (  # noqa: E402
    BROKERS,
    LIBERATOR_SESSION_FILE,
    is_authenticated_path,
    kss_try_sso_heal,
    liberator_open_tabs,
    liberator_prune_duplicate_tabs,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("broker_cdp_session_daemon")


def _cleanup_stale_singleton_locks(profile_dir: str) -> None:
    """Remove Chromium Singleton* files when the owning local PID is no longer alive."""
    lock_path = os.path.join(profile_dir, "SingletonLock")
    if not os.path.lexists(lock_path):
        return
    try:
        target = os.readlink(lock_path) if os.path.islink(lock_path) else ""
    except OSError:
        return
    host, sep, pid_str = target.rpartition("-")
    if not sep or not pid_str.isdigit():
        return
    if host and host != os.uname().nodename:
        return
    pid = int(pid_str)
    try:
        os.kill(pid, 0)
        return  # Process is still alive; keep lock intact
    except ProcessLookupError:
        pass
    except PermissionError:
        return  # Alive under another uid

    for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        p = os.path.join(profile_dir, name)
        try:
            if os.path.lexists(p):
                os.unlink(p)
        except OSError as exc:
            logger.warning(f"Failed to remove stale {p}: {exc}")
    logger.info(f"Removed stale Chromium Singleton locks in {profile_dir} (dead PID {pid})")


def _read_log_tail(log_file: str, max_lines: int = 8) -> str:
    try:
        with open(log_file, "r", encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
        return " | ".join(line.strip() for line in lines[-max_lines:] if line.strip())
    except OSError:
        return ""


def _select_chrome_ozone_flag_and_env(base_env: Optional[dict] = None) -> Tuple[str, dict]:
    """Prefer X11/XWayland (`--ozone-platform=x11`) when an X11 socket is live to avoid Wayland `Broken pipe` crashes."""
    try:
        from app.services.broker_cdp.daemon_launcher import _resolve_gui_env

        env = _resolve_gui_env(base_env)
    except Exception:
        env = dict(base_env if base_env is not None else os.environ)

    disp = str(env.get("DISPLAY") or "").strip()
    x11_num = ""
    if disp.startswith(":"):
        x11_num = disp[1:].split(".", 1)[0]
    x11_sock = f"/tmp/.X11-unix/X{x11_num}" if x11_num.isdigit() else ""
    if disp and x11_sock and os.path.exists(x11_sock):
        x11_env = dict(env)
        x11_env.pop("WAYLAND_DISPLAY", None)
        x11_env["XDG_SESSION_TYPE"] = "x11"
        return "--ozone-platform=x11", x11_env
    return "--ozone-platform-hint=auto", env


def launch_chrome_process(broker: str, cdp_port: Optional[int] = None) -> Optional[subprocess.Popen]:
    """Launch Chrome with remote debugging enabled (reuse existing instance if up)."""
    cfg = BROKERS[broker]
    port = cdp_port or cfg["port"]
    profile_dir = cfg["profile_dir"]
    log_file = cfg["log_file"]

    if is_cdp_available(f"http://127.0.0.1:{port}"):
        logger.info(f"Chrome is already running on CDP port {port}. Reusing existing instance.")
        return None

    os.makedirs(profile_dir, exist_ok=True)
    os.makedirs(os.path.dirname(log_file), exist_ok=True)
    _cleanup_stale_singleton_locks(profile_dir)

    chrome_bin = settings.PLAYWRIGHT_CHROME_EXECUTABLE
    if not chrome_bin or not os.path.exists(chrome_bin):
        for candidate in ["/usr/bin/google-chrome", "/usr/bin/chromium-browser", "/usr/bin/chromium"]:
            if os.path.exists(candidate):
                chrome_bin = candidate
                break

    if not chrome_bin or not os.path.exists(chrome_bin):
        raise FileNotFoundError("Google Chrome or Chromium executable not found on host.")

    ozone_flag, chrome_env = _select_chrome_ozone_flag_and_env()
    cmd = [
        chrome_bin,
        f"--remote-debugging-port={port}",
        "--remote-debugging-address=127.0.0.1",
        f"--user-data-dir={profile_dir}",
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--no-first-run",
        "--no-default-browser-check",
        ozone_flag,
        "--window-size=1440,960",
        "about:blank",
    ]
    logger.info(f"Launching {cfg['label']} Chrome: {' '.join(cmd)}")
    log_fp = open(log_file, "a", encoding="utf-8")
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=log_fp, env=chrome_env)
    finally:
        log_fp.close()

    cdp_url = f"http://127.0.0.1:{port}"
    for _ in range(30):
        if is_cdp_available(cdp_url, timeout=1.0):
            logger.info(f"{cfg['label']} Chrome DevTools Protocol ready at {cdp_url}")
            return proc
        exit_code = proc.poll()
        if exit_code is not None:
            tail = _read_log_tail(log_file)
            raise RuntimeError(
                f"Chrome exited early with code {exit_code} before CDP :{port} became ready"
                + (f": {tail}" if tail else "")
            )
        time.sleep(1)

    raise TimeoutError(f"Chrome CDP did not become responsive on port {port} within 30 seconds.")


def _safe_url(page) -> str:
    val = getattr(page, "url", None)
    return val if isinstance(val, str) else ""


async def run_keepalive_loop(
    ctx: BrowserContext,
    interval_seconds: int = 180,
    label: str = "",
    broker: str = "",
    *,
    chrome_proc: Optional[subprocess.Popen] = None,
    cdp_port: Optional[int] = None,
) -> None:
    """Periodic subtle activity + zero-OTP tab self-healing to keep the session alive."""
    logger.info(f"=== {label} Session Keep-Alive active (ping every {interval_seconds}s) ===")
    cycle = 0
    zero_tab_streak = 0
    while True:
        await asyncio.sleep(interval_seconds)
        cycle += 1

        if chrome_proc is not None and chrome_proc.poll() is not None:
            logger.error(
                "[Heartbeat #%s] %s Chrome process exited (code=%s) — terminating daemon loop",
                cycle,
                label,
                chrome_proc.returncode,
            )
            return

        browser_obj = getattr(ctx, "browser", None)
        is_conn_fn = getattr(browser_obj, "is_connected", None) if browser_obj is not None else None
        if callable(is_conn_fn):
            try:
                if is_conn_fn() is False:
                    logger.error("[Heartbeat #%s] %s CDP browser disconnected — terminating daemon loop", cycle, label)
                    return
            except Exception:
                pass

        if cdp_port is not None and not is_cdp_available(f"http://127.0.0.1:{cdp_port}", timeout=1.5):
            logger.error(
                "[Heartbeat #%s] %s CDP port :%s no longer reachable — terminating daemon loop",
                cycle,
                label,
                cdp_port,
            )
            return

        active_tabs = len(ctx.pages)
        logger.info(f"[Heartbeat #{cycle}] {label} active tabs: {active_tabs}")
        if active_tabs == 0:
            zero_tab_streak += 1
            if zero_tab_streak >= 2:
                logger.error(
                    "[Heartbeat #%s] %s has 0 active tabs for %s cycles — exiting zombie daemon loop",
                    cycle,
                    label,
                    zero_tab_streak,
                )
                return
        else:
            zero_tab_streak = 0
        for idx, page in enumerate(ctx.pages):
            try:
                title = await page.title()
                await page.evaluate("() => ({ time: Date.now(), title: document.title })")
                logger.debug(f"  Tab {idx}: {title[:30]} ({_safe_url(page)[:50]})")
            except Exception as e:
                logger.debug(f"  Tab {idx} ping error: {e}")

        # Self-healing check (Zero-OTP — never submits credentials or triggers SMS)
        try:
            if broker == "kss":
                # Anti-Ping-Pong: never auto-reopen Streaming when kicked out by Mobile login.
                # Only heal a missing SBL tab if an existing Streaming tab is genuinely live.
                streaming_pages = [
                    p for p in ctx.pages
                    if is_authenticated_path("kss", "streaming", _safe_url(p))
                ]
                has_sbl = any(
                    is_authenticated_path("kss", "sbl", _safe_url(p))
                    for p in ctx.pages
                )
                if streaming_pages and not has_sbl:
                    from app.services.broker_cdp.session_probe import _verify_tab_liveness
                    verdict = await _verify_tab_liveness(
                        streaming_pages[0],
                        "kss",
                        "streaming",
                        active_check=True,
                    )
                    if verdict.get("state") == "AUTHENTICATED":
                        logger.info(
                            f"[Heartbeat #{cycle}] KSS SBL tab missing while Streaming is live; healing SBL tab"
                        )
                        await kss_try_sso_heal(ctx)
            elif broker == "liberator":
                port_pages = [
                    p for p in ctx.pages
                    if is_authenticated_path("lib", "portfolio", _safe_url(p))
                ]
                if port_pages:
                    try:
                        cookies = await ctx.cookies()
                        api_tok = next(
                            (str(c.get("value") or "") for c in (cookies or []) if str(c.get("name") or "").lower() == "api-token"),
                            "",
                        )
                        tok_valid = bool(api_tok)
                        if tok_valid:
                            from app.brokers.liberator.session_health import is_liberator_token_revoked
                            from app.services.broker_cdp.session_probe import (
                                _LIB_API_PING_JS,
                                _decode_jwt_exp,
                                _is_liberator_auth_error_code,
                                _safe_page_evaluate,
                            )
                            exp = _decode_jwt_exp(api_tok)
                            if exp is not None and exp <= int(time.time()) + 30:
                                tok_valid = False
                            elif is_liberator_token_revoked(api_tok)[0]:
                                tok_valid = False
                            else:
                                ping = await _safe_page_evaluate(port_pages[0], _LIB_API_PING_JS, None, timeout_s=6.0)
                                if ping and ping.get("ok"):
                                    st_code = int(ping.get("http_status") or 0)
                                    err_code = ping.get("error_code")
                                    msg = str(ping.get("message") or "")
                                    if st_code == 401 or (
                                        st_code == 200 and _is_liberator_auth_error_code(err_code, msg)
                                    ):
                                        tok_valid = False
                        if cookies and tok_valid:
                            os.makedirs(os.path.dirname(LIBERATOR_SESSION_FILE), exist_ok=True)
                            with open(LIBERATOR_SESSION_FILE, "w", encoding="utf-8") as f:
                                json.dump({"cookies": cookies}, f, indent=2)
                        elif cookies and not tok_valid:
                            logger.info(
                                f"[Heartbeat #{cycle}] Skipping Liberator cookie persist (api-token missing, expired, or server-revoked)"
                            )
                    except Exception as e:
                        logger.debug(f"Liberator keepalive cookie persist notice: {e}")
                    # Keep Liberator on a single SPA tab (/Market or /Portfolio); /Trade
                    # redirects to /Market so checking "/trade" leaked +1 tab per cycle.
                    closed = await liberator_prune_duplicate_tabs(ctx)
                    if closed:
                        logger.info(
                            f"[Heartbeat #{cycle}] Pruned {closed} duplicate/stale Liberator tab(s)"
                        )
        except Exception as e:
            logger.warning(f"[Heartbeat #{cycle}] {label} self-heal skipped: {e}")


def _write_daemon_pidfile(broker: str) -> None:
    try:
        pid_dir = os.path.join(_REPO_ROOT, "data")
        os.makedirs(pid_dir, exist_ok=True)
        pid_file = os.path.join(pid_dir, f"daemon-{broker}.pid")
        with open(pid_file, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
    except OSError as e:
        logger.warning(f"Could not write pidfile for {broker}: {e}")


async def _invoke_login_hook(
    login_fn,
    ctx: BrowserContext,
    page,
    resume_only: bool,
    *,
    post_login_phase: str = "opening_tabs",
    force_fresh: bool = False,
) -> bool:
    try:
        sig = inspect.signature(login_fn)
        params = sig.parameters
        has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        accepts_resume = "resume_only" in params or has_varkw
        accepts_phase = "post_login_phase" in params or has_varkw
        accepts_fresh = "force_fresh" in params or has_varkw
    except (TypeError, ValueError):
        accepts_resume = True
        accepts_phase = False
        accepts_fresh = False

    kwargs = {}
    if accepts_resume:
        kwargs["resume_only"] = resume_only
    if accepts_phase:
        kwargs["post_login_phase"] = post_login_phase
    if accepts_fresh and force_fresh:
        kwargs["force_fresh"] = True

    if kwargs:
        try:
            return await login_fn(ctx, page, **kwargs)
        except TypeError:
            kwargs.pop("force_fresh", None)
            kwargs.pop("post_login_phase", None)
            if kwargs:
                try:
                    return await login_fn(ctx, page, **kwargs)
                except TypeError:
                    pass
    return await login_fn(ctx, page)


async def start_daemon(
    broker: str,
    keepalive_interval: int = 180,
    resume_only: bool = False,
    *,
    force_fresh: bool = False,
) -> None:
    """Main daemon runner: launch Chrome, login once (or resume-only), open tabs, keep alive."""
    _write_daemon_pidfile(broker)
    cfg = BROKERS[broker]
    if not resume_only:
        set_login_progress(
            broker,
            "launching_chrome",
            f"กำลังเปิด Chrome {cfg['label']}...",
            pid=os.getpid(),
        )
    chrome_proc = launch_chrome_process(broker)

    pw = await async_playwright().start()
    try:
        browser = await pw.chromium.connect_over_cdp(cdp_url_for(broker))
        ctx = browser.contexts[0]
        initial_page = ctx.pages[0] if ctx.pages else await ctx.new_page()

        logged_in = await _invoke_login_hook(
            cfg["login"],
            ctx,
            initial_page,
            resume_only=resume_only,
            post_login_phase="opening_tabs",
            force_fresh=force_fresh,
        )
        if logged_in:
            set_login_progress(
                broker,
                "opening_tabs",
                f"เข้าสู่ระบบ {cfg['label']} สำเร็จ — กำลังเปิดแท็บเทรด...",
                pid=os.getpid(),
            )
            await cfg["open_tabs"](ctx)
            set_login_progress(
                broker,
                "authenticated",
                f"เข้าสู่ระบบ {cfg['label']} และเปิดแท็บพร้อมเทรดแล้ว",
                pid=os.getpid(),
            )
            # B.3 post-login hook: persist balance + holdings into broker_accounts/positions
            # as soon as the session is up. Best-effort — a sync failure must never kill
            # the keep-alive loop (the next /port sync or pre-trade call will retry).
            try:
                from app.services.broker_cdp.sync_service import sync_portfolio_from_cdp
                result = await sync_portfolio_from_cdp(broker)
                logger.info(
                    f"Post-login portfolio sync OK: account={result.get('account_no')} "
                    f"line_available={result.get('line_available')} positions={result.get('positions')}"
                )
            except Exception as e:
                logger.warning(f"Post-login portfolio sync skipped: {type(e).__name__}: {e}")

            # B.7 post-login hook: diff the order ledger against `orders` so any trade the
            # human placed manually on the frontend is recorded as source='manual_sync'.
            # Best-effort — an empty ledger or a broken tab must never kill the keep-alive.
            try:
                from app.services.broker_cdp.sync_service import sync_orders_from_cdp
                ord_result = await sync_orders_from_cdp(broker)
                if ord_result.get("new_manual_count"):
                    logger.info(
                        f"Post-login manual-order sync: {ord_result['new_manual_count']} "
                        f"new manual order(s) for {ord_result.get('account_no')}"
                    )
            except Exception as e:
                logger.warning(f"Post-login order sync skipped: {type(e).__name__}: {e}")
        elif not resume_only:
            prog = get_login_progress(broker)
            if prog and prog.get("phase") == "cooldown_403":
                logger.warning(
                    "%s hit HTTP 403 WAF cooldown — shutting down Chrome :%s to release sockets (LIB-RCA-021).",
                    cfg["label"],
                    cfg["port"],
                )
                if chrome_proc is not None:
                    try:
                        chrome_proc.terminate()
                        chrome_proc.wait(timeout=5)
                    except Exception:
                        try:
                            chrome_proc.kill()
                        except Exception:
                            pass
                return
            if not prog or prog.get("phase") not in ("error", "otp_rejected", "cooldown_403"):
                err = f"เข้าสู่ระบบ {cfg['label']} ไม่สำเร็จ"
                set_login_progress(broker, "error", err, error=err, pid=os.getpid())

        await run_keepalive_loop(
            ctx,
            interval_seconds=keepalive_interval,
            label=cfg["label"],
            broker=broker,
            chrome_proc=chrome_proc,
            cdp_port=cfg["port"],
        )
    finally:
        try:
            await pw.stop()
        except Exception:
            pass
        pid_file = os.path.join(_REPO_ROOT, "data", f"daemon-{broker}.pid")
        try:
            if os.path.exists(pid_file):
                with open(pid_file, "r", encoding="utf-8") as fh:
                    cur_pid = fh.read().strip()
                if cur_pid == str(os.getpid()):
                    os.unlink(pid_file)
        except OSError:
            pass


def parse_daemon_argv(argv: List[str]) -> Tuple[str, int, bool]:
    """Parse CLI argv: `session_daemon.py [broker] [interval] [--resume-only] [--fresh]`."""
    resume_only = False
    positional: List[str] = []
    for arg in argv[1:]:
        if arg == "--resume-only":
            resume_only = True
        elif not arg.startswith("-"):
            positional.append(arg)
    broker = positional[0] if len(positional) > 0 else "kss"
    interval = int(positional[1]) if len(positional) > 1 and positional[1].isdigit() else 180
    return broker, interval, resume_only


if __name__ == "__main__":
    broker, interval, resume_only = parse_daemon_argv(sys.argv)
    force_fresh = ("--fresh" in sys.argv[1:]) or (os.environ.get("HOMELAB_FORCE_FRESH_LOGIN") == "1")
    if broker not in BROKERS:
        print(f"Unknown broker '{broker}'. Choose from: {', '.join(BROKERS)}")
        sys.exit(1)
    try:
        asyncio.run(
            start_daemon(
                broker,
                keepalive_interval=interval,
                resume_only=resume_only,
                force_fresh=force_fresh,
            )
        )
    except KeyboardInterrupt:
        logger.info(f"{BROKERS[broker]['label']} daemon stopped by user.")
