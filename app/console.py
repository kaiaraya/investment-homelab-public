CONSOLE_HTML = r"""<!DOCTYPE html>
<html lang="th">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Investment Homelab - Operations & Capability Cockpit</title>
    <link rel="preconnect" href="https://fonts.googleapis.com">
    <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
    <link href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;600;700;800&family=JetBrains+Mono:wght@400;500;600;700&display=swap" rel="stylesheet">
    <style>
        :root {
            color-scheme: light;
            accent-color: #1B4332;
            --bg-canvas: #F7F5F0;
            --bg-surface: #FFFFFF;
            --bg-subtle: #EFECE6;
            --border-default: #E6E2D8;
            --border-control: #B8B2A6;
            --brand-primary: #1B4332;
            --brand-primary-hover: #143326;
            --brand-soft: #E8F0EC;
            --text-primary: #1C1917;
            --text-secondary: #57534E;
            --text-muted: #635E59;
            --text-muted-surface: #635E59;
            --status-gain: #166534;
            --status-gain-bg: #DCFCE7;
            --status-loss: #B91C1C;
            --status-loss-bg: #FEE2E2;
            --status-warn: #92400E;
            --status-warn-bg: #FEF3C7;
            /* Legacy variable aliases mapped to Warm Ivory & Forest */
            --bg-primary: var(--bg-canvas);
            --bg-secondary: var(--bg-subtle);
            --bg-card: var(--bg-surface);
            --bg-card-hover: #FCFBF9;
            --accent-blue: var(--brand-primary);
            --accent-cyan: var(--brand-primary);
            --accent-green: var(--status-gain);
            --accent-emerald: var(--status-gain);
            --accent-red: var(--status-loss);
            --accent-amber: var(--status-warn);
            --accent-purple: var(--brand-primary);
            --accent-violet: var(--brand-primary-hover);
            --border-color: var(--border-default);
            --border-glow: rgba(27, 67, 50, 0.28);
        }

        * { box-sizing: border-box; margin: 0; padding: 0; }

        ::selection {
            background: var(--brand-soft);
            color: var(--brand-primary);
        }

        body {
            font-family: 'Plus Jakarta Sans', 'Noto Sans Thai', -apple-system, BlinkMacSystemFont, sans-serif;
            background-color: var(--bg-canvas);
            color: var(--text-primary);
            min-height: 100vh;
            padding: 24px 28px 60px;
            -webkit-font-smoothing: antialiased;
        }

        .container { max-width: 1480px; margin: 0 auto; }

        /* Header */
        header {
            display: flex;
            justify-content: space-between;
            align-items: center;
            padding-bottom: 22px;
            border-bottom: 1px solid var(--border-default);
            margin-bottom: 24px;
            flex-wrap: wrap;
            gap: 16px;
        }

        .logo-area h1 {
            font-size: 23px;
            font-weight: 800;
            letter-spacing: -0.5px;
            color: var(--brand-primary);
            display: flex;
            align-items: center;
            gap: 10px;
        }

        .logo-area p {
            color: var(--text-secondary);
            font-size: 13px;
            margin-top: 4px;
            display: flex;
            align-items: center;
            gap: 8px;
            flex-wrap: wrap;
        }

        .header-actions {
            display: flex;
            align-items: center;
            gap: 12px;
            flex-wrap: wrap;
        }

        .badge-bar { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }

        .badge {
            display: inline-flex;
            align-items: center;
            gap: 6px;
            padding: 5px 11px;
            border-radius: 9999px;
            font-size: 11.5px;
            font-weight: 600;
            color: var(--text-secondary);
            background: var(--bg-subtle);
            border: 1px solid var(--border-default);
            font-family: 'JetBrains Mono', monospace;
            font-variant-numeric: tabular-nums;
        }

        .badge-green { color: var(--status-gain); border-color: #BBF7D0; background: var(--status-gain-bg); }
        .badge-blue { color: var(--brand-primary); border-color: #C7DCD0; background: var(--brand-soft); }
        .badge-purple { color: var(--brand-primary); border-color: #C7DCD0; background: var(--brand-soft); }
        .badge-cyan { color: var(--text-secondary); border-color: var(--border-default); background: var(--bg-subtle); }
        .badge-amber { color: var(--status-warn); border-color: #FDE68A; background: var(--status-warn-bg); }
        .badge-red { color: var(--status-loss); border-color: #FECACA; background: var(--status-loss-bg); }

        .pulse-dot {
            width: 8px; height: 8px; border-radius: 50%;
            background-color: var(--status-gain);
            box-shadow: 0 0 0 3px rgba(21, 128, 61, 0.18);
            animation: pulse 2s infinite;
        }

        @keyframes pulse {
            0%, 100% { opacity: 1; transform: scale(1); }
            50% { opacity: 0.65; transform: scale(0.92); }
        }

        @keyframes spin {
            to { transform: rotate(360deg); }
        }

        .btn-spinner {
            display: inline-block;
            width: 13px;
            height: 13px;
            border: 2px solid rgba(255, 255, 255, 0.35);
            border-top-color: #FFFFFF;
            border-radius: 50%;
            animation: spin 0.6s linear infinite;
            vertical-align: middle;
            margin-right: 6px;
        }

        .btn-locked, button:disabled {
            opacity: 0.6 !important;
            cursor: not-allowed !important;
            pointer-events: none !important;
        }

        /* Master Connect All Button */
        .btn-master-connect {
            background: var(--brand-primary);
            color: #FFFFFF;
            font-weight: 700;
            font-size: 13.5px;
            padding: 9px 18px;
            border-radius: 10px;
            border: 1px solid var(--brand-primary-hover);
            box-shadow: 0 4px 14px rgba(27, 67, 50, 0.22);
            cursor: pointer;
            transition: all 0.2s ease;
            display: inline-flex;
            align-items: center;
            gap: 8px;
        }

        .btn-master-connect:hover {
            transform: translateY(-1px);
            box-shadow: 0 6px 18px rgba(27, 67, 50, 0.28);
            background: var(--brand-primary-hover);
        }

        /* Grid Layout */
        .grid {
            display: grid;
            grid-template-columns: repeat(12, 1fr);
            gap: 18px;
            margin-bottom: 22px;
        }

        .grid-brokers {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(320px, 1fr));
            gap: 16px;
            margin-bottom: 22px;
        }

        @media (max-width: 600px) {
            .grid-brokers { grid-template-columns: 1fr; }
        }

        .price-flash-up {
            animation: flashGreen 0.9s ease;
        }

        .price-flash-down {
            animation: flashRed 0.9s ease;
        }

        @keyframes flashGreen {
            0% { background-color: var(--status-gain-bg); color: var(--status-gain); }
            100% { background-color: transparent; }
        }

        @keyframes flashRed {
            0% { background-color: var(--status-loss-bg); color: var(--status-loss); }
            100% { background-color: transparent; }
        }

        .col-2 { grid-column: span 2; }
        .col-3 { grid-column: span 3; }
        .col-4 { grid-column: span 4; }
        .col-6 { grid-column: span 6; }
        .col-8 { grid-column: span 8; }
        .col-12 { grid-column: span 12; }

        @media (max-width: 1200px) {
            .col-3 { grid-column: span 6; }
            .col-4 { grid-column: span 6; }
        }

        @media (max-width: 800px) {
            .col-2, .col-3, .col-4, .col-6, .col-8 { grid-column: span 12; }
        }

        /* Cards */
        .card {
            background: var(--bg-surface);
            border: 1px solid var(--border-default);
            border-radius: 14px;
            padding: 18px 20px;
            transition: border-color 0.2s, box-shadow 0.2s;
            box-shadow: 0 2px 10px rgba(28, 25, 23, 0.05);
            position: relative;
        }

        .card:hover {
            border-color: var(--border-control);
        }

        .card-header {
            display: flex;
            justify-content: space-between;
            align-items: center;
            margin-bottom: 12px;
            gap: 8px;
        }

        .card-title {
            font-size: 14px;
            font-weight: 700;
            color: var(--text-primary);
            display: flex;
            align-items: center;
            gap: 8px;
            letter-spacing: -0.2px;
        }

        .card-tag {
            font-size: 10.5px;
            font-weight: 700;
            color: var(--brand-primary);
            text-transform: uppercase;
            letter-spacing: 0.5px;
            padding: 2px 8px;
            border-radius: 6px;
            background: var(--brand-soft);
            border: 1px solid #C7DCD0;
        }

        /* Status Pills */
        .status-pill {
            display: inline-flex;
            align-items: center;
            gap: 5px;
            padding: 3px 8px;
            border-radius: 6px;
            font-size: 11px;
            font-weight: 700;
            font-family: 'JetBrains Mono', monospace;
            letter-spacing: 0.2px;
            font-variant-numeric: tabular-nums;
            background: var(--bg-subtle);
            color: var(--text-secondary);
            border: 1px solid var(--border-default);
        }

        .status-READY, .status-LOGGED_IN, .status-ONLINE, .status-ACTIVE, .status-CONNECTED, .status-FILLED, .status-WIFI, .status-AUTHENTICATED, .status-SESSION_SAVED {
            background: var(--status-gain-bg);
            color: var(--status-gain);
            border: 1px solid #BBF7D0;
        }

        .status-TAILSCALE {
            background: var(--brand-soft);
            color: var(--brand-primary);
            border: 1px solid #C7DCD0;
        }

        .status-STANDBY {
            background: var(--bg-subtle);
            color: var(--text-secondary);
            border: 1px solid var(--border-default);
        }

        .status-AWAITING_OTP, .status-WAITING, .status-DEGRADED, .status-PENDING, .status-SCHEDULED {
            background: var(--status-warn-bg);
            color: var(--status-warn);
            border: 1px solid #FDE68A;
            animation: pulse-border 1.5s infinite;
        }

        .status-DISCONNECTED, .status-OFFLINE, .status-FAILED, .status-REJECTED, .status-CANCELLED {
            background: var(--status-loss-bg);
            color: var(--status-loss);
            border: 1px solid #FECACA;
        }

        @keyframes pulse-border {
            0%, 100% { border-color: var(--status-warn); }
            50% { border-color: #FDE68A; }
        }

        /* Buttons */
        .btn {
            display: inline-flex;
            align-items: center;
            justify-content: center;
            gap: 6px;
            padding: 7px 13px;
            border-radius: 8px;
            font-size: 12px;
            font-weight: 600;
            cursor: pointer;
            border: 1px solid transparent;
            transition: all 0.2s ease;
            text-decoration: none;
            font-family: inherit;
        }

        .btn-icon {
            width: 14px;
            height: 14px;
            flex-shrink: 0;
            display: inline-block;
            vertical-align: -2px;
        }

        .btn-primary { background: var(--brand-primary); color: #FFFFFF; }
        .btn-primary:hover { background: var(--brand-primary-hover); transform: translateY(-1px); }

        .btn-success, .btn-green { background: var(--status-gain); color: #FFFFFF; }
        .btn-success:hover, .btn-green:hover { background: #14532D; transform: translateY(-1px); }

        .btn-danger { background: var(--status-loss); color: #FFFFFF; }
        .btn-danger:hover { background: #991B1B; transform: translateY(-1px); }

        .btn-amber { background: var(--status-warn); color: #FFFFFF; }
        .btn-amber:hover { background: #78350F; transform: translateY(-1px); }

        .btn-purple { background: var(--brand-primary); color: #FFFFFF; }
        .btn-purple:hover { background: var(--brand-primary-hover); transform: translateY(-1px); }

        .btn-secondary {
            background: var(--bg-surface);
            color: var(--text-primary);
            border: 1px solid var(--border-control);
        }
        .btn-secondary:hover {
            background: var(--bg-subtle);
            border-color: var(--brand-primary);
            color: var(--brand-primary);
        }

        .btn-sm { padding: 5px 9px; font-size: 11px; border-radius: 6px; }

        /* Form Inputs */
        label { display: block; font-size: 11.5px; font-weight: 600; color: var(--text-secondary); margin-bottom: 5px; }

        input, select, textarea {
            width: 100%;
            padding: 8px 12px;
            background: var(--bg-surface);
            border: 1px solid var(--border-control);
            border-radius: 7px;
            color: var(--text-primary);
            font-size: 12.5px;
            font-family: inherit;
            outline: none;
            transition: border-color 0.2s, box-shadow 0.2s;
            font-variant-numeric: tabular-nums;
        }

        input::placeholder, textarea::placeholder {
            color: var(--text-muted-surface);
        }

        input:focus, select:focus, textarea:focus {
            border-color: var(--brand-primary);
            box-shadow: 0 0 0 3px rgba(27, 67, 50, 0.14);
        }

        /* HITL OTP Banner */
        .hitl-banner {
            display: none;
            background: var(--status-warn-bg);
            border: 2px solid var(--status-warn);
            border-radius: 12px;
            padding: 16px 20px;
            margin-bottom: 22px;
            color: var(--text-primary);
            animation: glow 2s infinite alternate;
        }

        .hitl-banner.active { display: block; }

        @keyframes glow {
            from { box-shadow: 0 2px 10px rgba(180, 83, 9, 0.12); }
            to { box-shadow: 0 4px 18px rgba(180, 83, 9, 0.26); }
        }

        /* Sentinel Cards Info Grid */
        .sentinel-info {
            display: flex;
            flex-direction: column;
            gap: 6px;
            font-size: 11.5px;
            margin: 10px 0 14px;
            background: var(--bg-subtle);
            padding: 10px 12px;
            border-radius: 8px;
            border: 1px solid var(--border-default);
        }

        .sentinel-row {
            display: flex;
            justify-content: space-between;
            align-items: center;
        }

        .sentinel-label { color: var(--text-secondary); font-size: 11px; }
        .sentinel-val {
            color: var(--text-primary);
            font-family: 'JetBrains Mono', monospace;
            font-size: 11px;
            font-weight: 600;
            font-variant-numeric: tabular-nums;
        }

        /* Tables */
        table { width: 100%; border-collapse: collapse; font-size: 12px; }
        th {
            text-align: left;
            padding: 9px 11px;
            background: var(--bg-subtle);
            color: var(--text-secondary);
            border-bottom: 1px solid var(--border-default);
            font-weight: 700;
            font-size: 11px;
            text-transform: uppercase;
            letter-spacing: 0.4px;
            font-variant-numeric: tabular-nums;
        }
        td {
            padding: 9px 11px;
            border-bottom: 1px solid var(--border-default);
            color: var(--text-primary);
            font-variant-numeric: tabular-nums;
        }
        tr:hover td { background: #FAF8F4; }

        /* Terminal Console */
        .console-output {
            background: var(--bg-subtle);
            border: 1px solid var(--border-default);
            border-radius: 10px;
            padding: 12px 14px;
            font-family: 'JetBrains Mono', monospace;
            font-size: 11.5px;
            color: var(--text-primary);
            height: 220px;
            overflow-y: auto;
            white-space: pre-wrap;
            word-break: break-word;
            line-height: 1.55;
            font-variant-numeric: tabular-nums;
        }

        /* Toast */
        .toast {
            position: fixed;
            bottom: 24px;
            right: 24px;
            padding: 12px 18px;
            border-radius: 10px;
            font-size: 12.5px;
            font-weight: 600;
            background: var(--brand-primary);
            border: 1px solid var(--brand-primary-hover);
            color: #FFFFFF;
            box-shadow: 0 8px 24px rgba(27, 67, 50, 0.25);
            display: flex;
            align-items: center;
            gap: 10px;
            z-index: 2000;
            opacity: 0;
            transform: translateY(12px);
            transition: all 0.3s cubic-bezier(0.16, 1, 0.3, 1);
            pointer-events: none;
        }
        .toast.show { opacity: 1; transform: translateY(0); }

        /* Watchlist Tabs & Multi-Account Cockpit Styles */
        .fav-tabs {
            display: flex;
            gap: 8px;
            border-bottom: 1px solid var(--border-default);
            margin-bottom: 16px;
            overflow-x: auto;
            padding-bottom: 8px;
        }
        .fav-tab-btn {
            background: var(--bg-surface);
            border: 1px solid var(--border-default);
            color: var(--text-secondary);
            padding: 8px 16px;
            border-radius: 8px;
            font-size: 13px;
            font-weight: 600;
            cursor: pointer;
            display: flex;
            align-items: center;
            gap: 8px;
            transition: all 0.2s ease;
            white-space: nowrap;
        }
        .fav-tab-btn:hover {
            background: var(--bg-subtle);
            color: var(--text-primary);
            border-color: var(--border-control);
        }
        .fav-tab-btn.active {
            background: var(--brand-primary);
            border-color: var(--brand-primary);
            color: #FFFFFF;
            box-shadow: 0 2px 8px rgba(27, 67, 50, 0.2);
        }
        .fav-tab-badge {
            background: rgba(28, 25, 23, 0.08);
            padding: 2px 7px;
            border-radius: 9999px;
            font-size: 11px;
            font-family: 'JetBrains Mono', monospace;
            font-variant-numeric: tabular-nums;
        }
        .fav-tab-btn.active .fav-tab-badge {
            background: rgba(255, 255, 255, 0.2);
            color: #FFFFFF;
        }
        .tick-flash-up {
            animation: flashGreen 1.2s ease-out;
        }
        .tick-flash-down {
            animation: flashRed 1.2s ease-out;
        }
        .capacity-bar {
            width: 120px;
            height: 6px;
            background: var(--border-default);
            border-radius: 3px;
            overflow: hidden;
            display: inline-block;
            vertical-align: middle;
            margin-left: 6px;
        }
        .capacity-fill {
            height: 100%;
            background: var(--brand-primary);
            border-radius: 3px;
            transition: width 0.3s ease;
        }

        /* Master Readiness Checklist Banner */
        .readiness-banner {
            background: var(--bg-surface);
            border: 1px solid var(--border-default);
            border-radius: 14px;
            padding: 16px 20px;
            margin-bottom: 22px;
            box-shadow: 0 2px 10px rgba(28, 25, 23, 0.05);
            transition: border-color 0.3s ease;
        }
        .readiness-grid {
            display: grid;
            grid-template-columns: 1fr 1fr;
            gap: 14px;
            align-items: center;
        }
        @media (max-width: 960px) {
            .readiness-grid { grid-template-columns: 1fr; }
        }
        .readiness-step {
            display: flex;
            align-items: center;
            gap: 12px;
            padding: 10px 14px;
            border-radius: 10px;
            background: var(--bg-subtle);
            border: 1px solid var(--border-default);
            transition: all 0.2s ease;
        }
        .readiness-step.step-success {
            background: var(--status-gain-bg);
            border-color: #BBF7D0;
        }
        .readiness-step.step-warning {
            background: var(--status-warn-bg);
            border-color: #FDE68A;
        }
        .readiness-icon {
            font-size: 22px;
            display: flex;
            align-items: center;
            justify-content: center;
            width: 40px;
            height: 40px;
            border-radius: 10px;
            background: var(--bg-surface);
            border: 1px solid var(--border-default);
            flex-shrink: 0;
        }
        .readiness-details {
            flex: 1;
            min-width: 0;
        }
        .readiness-title {
            font-size: 13px;
            font-weight: 700;
            color: var(--text-primary);
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 8px;
        }
        .readiness-subtitle {
            font-size: 11px;
            color: var(--text-secondary);
            margin-top: 3px;
            white-space: nowrap;
            overflow: hidden;
            text-overflow: ellipsis;
        }

        /* CLI Test Runner Panel */
        .cli-runner-card {
            background: var(--bg-surface);
            border: 1px solid var(--border-default);
            border-radius: 14px;
            padding: 18px 20px;
            margin-bottom: 22px;
            box-shadow: 0 2px 10px rgba(28, 25, 23, 0.05);
        }
        .cli-cmd-row {
            display: flex;
            justify-content: space-between;
            align-items: center;
            background: var(--bg-subtle);
            border: 1px solid var(--border-default);
            border-radius: 8px;
            padding: 8px 12px;
            gap: 12px;
            transition: all 0.15s ease;
        }
        .cli-cmd-row:hover {
            border-color: var(--brand-primary);
            background: var(--brand-soft);
        }
        .cli-cmd-text {
            font-family: 'JetBrains Mono', monospace;
            font-size: 11.5px;
            color: var(--brand-primary);
            font-weight: 600;
            white-space: nowrap;
            overflow-x: auto;
            font-variant-numeric: tabular-nums;
        }
        .cli-cmd-label {
            font-size: 11px;
            color: var(--text-secondary);
            font-weight: 600;
            margin-bottom: 2px;
        }
    </style>
</head>
<body>

<div class="container">
    <!-- Header -->
    <header>
        <div class="logo-area">
            <h1>⚡ Investment Homelab - Operations Cockpit</h1>
            <p>
                <span>6-Pillars Modular Architecture</span>
                <span>•</span>
                <span style="color: var(--brand-primary); font-weight: 600;">Settrade Open API (MQTT Ticks)</span>
                <span>•</span>
                <span style="color: var(--text-secondary); font-weight: 600;">Playwright Runbooks</span>
                <span>•</span>
                <span style="color: var(--status-gain); font-weight: 600;">Sandbox Verified</span>
            </p>
        </div>

        <div class="header-actions">
            <div class="badge-bar">
                <div class="badge badge-green">
                    <div class="pulse-dot"></div> Gateway Online
                </div>
                <div class="badge badge-cyan" id="sseBadge" title="Server-Sent Events Market Stream">
                    <div class="pulse-dot"></div> SSE Live Stream
                </div>
                <div class="badge badge-purple" title="FastMCP Remote Server">
                    🛡️ Remote MCP (/sse)
                </div>
                <div class="badge badge-blue">
                    📦 SQLite Ready
                </div>
                <div class="badge badge-cyan">
                    🌐 100.88.217.33
                </div>
                <a href="/docs" target="_blank" class="btn btn-secondary btn-sm"><svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2 3h6a4 4 0 0 1 4 4v14a3 3 0 0 0-3-3H2z"/><path d="M22 3h-6a4 4 0 0 0-4 4v14a3 3 0 0 1 3-3h7z"/></svg> Docs</a>
            </div>

            <div style="display: flex; gap: 8px; align-items: center;">
                <button class="btn btn-danger" id="btnEmergencyPanic" onclick="triggerKillSwitch()" style="background: #B91C1C; color: #FFFFFF; font-weight: 700; border: 1px solid #991B1B; padding: 10px 16px; border-radius: 8px; cursor: pointer; display: flex; align-items: center; gap: 6px; box-shadow: 0 2px 10px rgba(185, 28, 28, 0.22);">
                    <svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polygon points="7.86 2 16.14 2 22 7.86 22 16.14 16.14 22 7.86 22 2 16.14 2 7.86 7.86 2"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg>
                    <span>PANIC KILL SWITCH</span>
                </button>
                <button class="btn btn-secondary btn-sm" id="btnResetKillSwitch" onclick="resetKillSwitch()" style="display: none; border-color: #166534; color: #166534;">
                    <svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/></svg>
                    <span>Reset Panic</span>
                </button>
                <button class="btn btn-secondary" id="btnReloadGateway" onclick="reloadGateway()" title="Restart the uvicorn gateway process in-place (os.execv)" style="border-color: var(--brand-primary); color: var(--brand-primary); font-weight: 700; padding: 10px 16px; border-radius: 8px;">
                    <svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polyline points="23 4 23 10 17 10"/><polyline points="1 20 1 14 7 14"/><path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15"/></svg>
                    <span>Reload</span>
                </button>
                <button class="btn-master-connect" id="btnMasterConnect" onclick="triggerConnectAll()">
                    <svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/></svg>
                    <span>Connect All Brokers (CDP)</span>
                </button>
            </div>
        </div>
    </header>

    <!-- Master Readiness Checklist Banner (Step 1 Krungsri -> Step 2 Ready) -->
    <div class="readiness-banner" id="masterReadinessBanner">
        <div class="readiness-grid">
            <!-- Step 1: Krungsri (Streaming) Session Gate -->
            <div class="readiness-step" id="step2KssCard">
                <div class="readiness-icon" id="step2KssIcon">🔑</div>
                <div class="readiness-details">
                    <div class="readiness-title">
                        <span>1. Krungsri (Streaming) Session</span>
                        <span id="step2KssBadge" class="status-pill status-PENDING">CHECKING</span>
                    </div>
                    <div class="readiness-subtitle" id="step2KssDesc">Portfolio Accounts (<REDACTED_KSS_ACCT> / <REDACTED_KSS_ACCT>)</div>
                </div>
            </div>

            <!-- Step 2: Master System Readiness Indicator -->
            <div class="readiness-step step-warning" id="step3ReadyCard">
                <div class="readiness-icon" id="step3ReadyIcon">⏳</div>
                <div class="readiness-details">
                    <div class="readiness-title">
                        <span>2. Operations Cockpit Status</span>
                        <span id="step3ReadyBadge" class="status-pill status-PENDING">CHECKING</span>
                    </div>
                    <div class="readiness-subtitle" id="step3ReadyDesc">Verifying broker sessions &amp; control panel APIs…</div>
                </div>
            </div>
        </div>
    </div>

    <!-- Block 1.5: Pillar x Broker Feature Matrix + Component Toggles (2026-10-10) -->
    <div class="card" id="controlPanel" style="margin-bottom: 16px;">
        <div style="display:flex; justify-content:space-between; align-items:flex-start; flex-wrap:wrap; gap:10px;">
            <div>
                <div style="font-size:15px; font-weight:700; color: var(--text-primary);">🧩 Pillar × Broker — Feature Matrix</div>
                <div style="font-size:11.5px; color: var(--text-muted); margin-top:3px;">
                    สถานะที่ยืนยันด้วยการทดสอบจริง · 🟢 live &nbsp; 🧪 sandbox &nbsp; ⏳ pending &nbsp; ⛔ disabled &nbsp; ➖ n/a
                </div>
            </div>
            <div style="display:flex; gap:8px; align-items:center;">
                <span class="badge badge-purple" id="tradingModeBadge" title="เปลี่ยนได้ทาง LINE เท่านั้น">MODE: -</span>
                <button class="btn btn-secondary btn-sm" id="btnRefreshControl" onclick="loadControlPanel()"><svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polyline points="23 4 23 10 17 10"/><polyline points="1 20 1 14 7 14"/><path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15"/></svg> Refresh</button>
            </div>
        </div>

        <div style="overflow-x:auto; margin-top:12px;">
            <table id="featureMatrixTable" style="width:100%; border-collapse:collapse; font-size:12px; font-family:'JetBrains Mono', monospace;">
                <thead id="featureMatrixHead"></thead>
                <tbody id="featureMatrixBody">
                    <tr><td style="color: var(--text-muted); padding:8px;">Loading feature matrix…</td></tr>
                </tbody>
            </table>
        </div>

        <div style="margin-top:20px; padding-top:16px; border-top:1px solid var(--border-color);">
            <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px;">
                <div style="font-size:14px; font-weight:700; color: var(--text-primary);">⚙️ Component Toggles</div>
                <div style="font-size:11px; color: var(--text-muted);" id="componentHint">Daemon = ต้องกด 🔄 Reload · Safety/LINE = มีผลทันที</div>
            </div>
            <div id="componentToggles" style="margin-top:12px; display:grid; grid-template-columns: repeat(auto-fit, minmax(330px, 1fr)); gap:12px;">
                <div style="color: var(--text-muted); font-size:12px;">Loading components…</div>
            </div>
        </div>
    </div>


    <!-- Block 2: HITL Emergency & OTP Interception Banner -->
    <div class="hitl-banner" id="hitlOtpBanner">
        <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px;">
            <div>
                <div style="display: flex; align-items: center; gap: 8px;">
                    <span style="font-size: 18px;">🚨</span>
                    <strong style="font-size: 15px; color: #92400E;">AI Escalation: Krungsri (Streaming) 2FA SMS OTP Required</strong>
                    <span class="badge badge-amber" id="otpRefBadge" style="font-size: 13px; font-weight: 700;">Ref: -</span>
                </div>
                <div style="font-size: 12px; color: var(--text-secondary); margin-top: 4px;">
                    ระบบต้องการรหัส OTP เพื่อยืนยันตัวตน (หาก KDE Connect ดึงผ่าน D-Bus ไม่สำเร็จ ให้กรอก 6 หลักด้านขวา)
                </div>
            </div>
            <div style="display: flex; gap: 8px; align-items: center;">
                <input type="text" id="manualOtpInput" maxlength="6" placeholder="<REDACTED_KRUNGSRI_PIN>" style="width: 140px; font-family: 'JetBrains Mono'; font-size: 16px; font-weight: 700; text-align: center; letter-spacing: 2px;">
                <button class="btn btn-amber" onclick="submitManualOtp()"><svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 2l-2 2m-7.61 7.61a5.5 5.5 0 1 1-7.778 7.778 5.5 5.5 0 0 1 7.777-7.777zm0 0L15.5 7.5m0 0l3 3L22 7l-3-3m-3.5 3.5L19 4"/></svg> Submit OTP</button>
                <button class="btn btn-secondary btn-sm" onclick="dismissOtpBanner()">ปิดแจ้งเตือน</button>
            </div>
        </div>
    </div>

    <!-- Block 2.5: HITL Live Order Confirmation Banner & Multi-Order Queue -->
    <div class="hitl-banner" id="hitlOrderBanner" style="border-left: 4px solid #92400E; background: #FEF3C7; padding: 16px 20px;">
        <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 14px; margin-bottom: 12px;">
            <div style="display: flex; align-items: center; gap: 10px;">
                <span style="font-size: 22px;">⚠️</span>
                <div>
                    <div style="display: flex; align-items: center; gap: 8px;">
                        <strong style="font-size: 16px; color: #92400E;">Live Trade Confirmation Required (HITL Gate)</strong>
                        <span class="badge badge-amber" id="hitlOrderBadge" style="font-size: 12px; font-weight: 700;">0 ORDERS</span>
                    </div>
                    <div style="font-size: 12px; color: var(--text-secondary); margin-top: 2px;">
                        ระบบส่งแจ้งเตือนด่วนไปยังมือถือ Xiaomi Mi 10T แล้ว กรุณาตรวจสอบรายละเอียดและกด Confirm เพื่อส่งคำสั่งเข้าสู่ตลาด
                    </div>
                </div>
            </div>
            <div id="hitlBatchActions" style="display: none; gap: 8px;">
                <button class="btn btn-green btn-sm" onclick="confirmAllHitlOrders()" style="font-weight: 700; padding: 7px 16px;">
                    <svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>
                    <span>Confirm All</span>
                </button>
                <button class="btn btn-danger btn-sm" onclick="rejectAllHitlOrders()" style="padding: 7px 14px;">
                    <svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/></svg>
                    <span>Cancel All</span>
                </button>
            </div>
        </div>
        <!-- Dynamic Multi-Order List -->
        <div id="hitlOrdersList" style="display: flex; flex-direction: column; gap: 8px;">
            <!-- Populated dynamically via checkPendingHitlOrders() -->
        </div>
    </div>

    <!-- Block 1: Unified Sentinel & Connection Cockpit (2 Cards in a row) -->
    <div class="grid-brokers">
        <!-- 1. Krungsri (Streaming) -->
        <div class="card" style="border-left: 3px solid #1B4332;">
            <div class="card-header">
                <div class="card-title">
                    <span>🏢 Krungsri (Streaming)</span>
                </div>
                <span id="kssStatusPill" class="status-pill status-PENDING">CHECKING</span>
            </div>
            <div class="sentinel-info">
                <div class="sentinel-row">
                    <span class="sentinel-label">Active Account:</span>
                    <span class="sentinel-val" id="kssAccount">Cash / Margin</span>
                </div>
                <div class="sentinel-row">
                    <span class="sentinel-label">Current OTP Ref:</span>
                    <span class="sentinel-val" id="kssRefCode" style="color: #92400E; font-weight: 700;">-</span>
                </div>
                <div class="sentinel-row">
                    <span class="sentinel-label">Heartbeat:</span>
                    <span class="sentinel-val" id="kssHeartbeat">-</span>
                </div>
            </div>
            <div style="display: flex; gap: 6px;">
                <button class="btn btn-primary btn-sm" style="flex: 1;" onclick="triggerLoginBroker('KRUNGSRI')"><svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 3h4a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2h-4"/><polyline points="10 17 15 12 10 7"/><line x1="15" y1="12" x2="3" y2="12"/></svg> Login</button>
                <button class="btn btn-danger btn-sm" onclick="triggerLogoutAll()"><svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M18.36 6.64a9 9 0 1 1-12.73 0"/><line x1="12" y1="2" x2="12" y2="12"/></svg> Disconnect</button>
            </div>
        </div>

        <!-- 2. Liberator Securities (WebTrade) -->
        <div class="card" style="border-left: 3px solid #92400E;">
            <div class="card-header">
                <div class="card-title">
                    <span>🦁 Liberator WebTrade</span>
                </div>
                <span id="libStatusPill" class="status-pill status-STANDBY">STANDBY</span>
            </div>
            <div class="sentinel-info">
                <div class="sentinel-row">
                    <span class="sentinel-label">Active Account:</span>
                    <span class="sentinel-val" id="libAccount">Cash / SBL</span>
                </div>
                <div class="sentinel-row">
                    <span class="sentinel-label">Platform:</span>
                    <span class="sentinel-val" style="color: #92400E;">WebTrade PWA</span>
                </div>
                <div class="sentinel-row">
                    <span class="sentinel-label">Heartbeat:</span>
                    <span class="sentinel-val" id="libHeartbeat">-</span>
                </div>
            </div>
            <div style="display: flex; gap: 6px;">
                <button class="btn btn-amber btn-sm" style="flex: 1;" onclick="triggerLoginBroker('LIBERATOR')"><svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg> Launch WebTrade</button>
                <button class="btn btn-secondary btn-sm" onclick="checkUnifiedHealth()"><svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polyline points="23 4 23 10 17 10"/><polyline points="1 20 1 14 7 14"/><path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15"/></svg> Check</button>
            </div>
        </div>
    </div>

    <!-- Terminal CLI Test Runner & Command Cheat Sheet -->
    <div class="card cli-runner-card" style="border-left: 3px solid #1B4332;">
        <div class="card-header" style="margin-bottom: 12px;">
            <div class="card-title">
                <span>💻 Terminal CLI Test Runner</span>
                <span class="card-tag" id="cliRunnerStatusTag" style="color: #92400E; background: #FEF3C7; border-color: #FDE68A;">Checking Readiness…</span>
            </div>
            <span class="badge badge-purple">Safe Post-Startup Execution</span>
        </div>
        <p id="cliRunnerDesc" style="font-size: 12px; color: var(--text-secondary); margin-bottom: 14px;">
            กำลังตรวจสอบสถานะระบบและ API กด <b>Copy</b> คำสั่งด้านล่างไปรันใน Terminal เพื่อตรวจสอบหรือทดสอบระบบได้:
        </p>
        <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(420px, 1fr)); gap: 10px;">
            <div class="cli-cmd-row">
                <div style="min-width: 0;">
                    <div class="cli-cmd-label">🔍 Live SBL Inventory & Short Audit (Krungsri)</div>
                    <div class="cli-cmd-text">python -m scripts.krungsri.test_sbl_live_audit</div>
                </div>
                <button class="btn btn-secondary btn-sm" onclick="copyCliCmd(this, 'python -m scripts.krungsri.test_sbl_live_audit')"><svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg> Copy</button>
            </div>
            <div class="cli-cmd-row">
                <div style="min-width: 0;">
                    <div class="cli-cmd-label">⚡ Homelab Pre-Flight Inspection</div>
                    <div class="cli-cmd-text">python scripts/preflight_check.py</div>
                </div>
                <button class="btn btn-secondary btn-sm" onclick="copyCliCmd(this, 'python scripts/preflight_check.py')"><svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg> Copy</button>
            </div>
            <div class="cli-cmd-row">
                <div style="min-width: 0;">
                    <div class="cli-cmd-label">🤖 End-to-End AutoTrade Workflow (Shared)</div>
                    <div class="cli-cmd-text">python -m scripts.shared.run_autotrade_e2e_test</div>
                </div>
                <button class="btn btn-secondary btn-sm" onclick="copyCliCmd(this, 'python -m scripts.shared.run_autotrade_e2e_test')"><svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg> Copy</button>
            </div>
            <div class="cli-cmd-row">
                <div style="min-width: 0;">
                    <div class="cli-cmd-label">🏢 Krungsri Real Money CLI</div>
                    <div class="cli-cmd-text">python -m app.brokers.krungsri.cli status</div>
                </div>
                <button class="btn btn-secondary btn-sm" onclick="copyCliCmd(this, 'python -m app.brokers.krungsri.cli status')"><svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg> Copy</button>
            </div>
            <div class="cli-cmd-row">
                <div style="min-width: 0;">
                    <div class="cli-cmd-label">🕊️ Liberator 0% Comm CLI</div>
                    <div class="cli-cmd-text">python -m app.brokers.liberator.cli status</div>
                </div>
                <button class="btn btn-secondary btn-sm" onclick="copyCliCmd(this, 'python -m app.brokers.liberator.cli status')"><svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg> Copy</button>
            </div>
            <div class="cli-cmd-row">
                <div style="min-width: 0;">
                    <div class="cli-cmd-label">🎯 Liberator Session Check</div>
                    <div class="cli-cmd-text">python -m app.brokers.liberator.cli status --json</div>
                </div>
                <button class="btn btn-secondary btn-sm" onclick="copyCliCmd(this, 'python -m app.brokers.liberator.cli status --json')"><svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg> Copy</button>
            </div>
        </div>
    </div>

    <!-- Block 3.5: Krungsri SSO SBL Real-time Radar & Corporate Actions (XD/XR) Shield -->
    <div class="card sbl-radar-card" style="border-left: 3px solid #92400E; margin-bottom: 24px;">
        <div class="card-header" style="margin-bottom: 12px; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px;">
            <div class="card-title">
                <span>🎯 Krungsri SSO SBL Real-time Radar & Risk Shield</span>
                <span class="card-tag" style="color: #92400E; background: #FEF3C7; border-color: #FDE68A;">Member Portal Real Time</span>
            </div>
            <div style="display: flex; gap: 8px; align-items: center; flex-wrap: wrap;">
                <span class="badge badge-green" id="sblPpBadge">PP: ฿96,885.94</span>
                <span class="badge badge-blue" id="sblAccountBadge">Acc: 302495 (อารยะ สวัสดิชัย)</span>
                <button class="btn btn-amber btn-sm" id="btnSyncSbl" onclick="syncSblOnDemand()" style="font-weight: 700;">
                    <svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polyline points="23 4 23 10 17 10"/><polyline points="1 20 1 14 7 14"/><path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15"/></svg>
                    <span>On-Demand Sync SBL</span>
                </button>
            </div>
        </div>

        <!-- Corporate Actions XD/XR Warning Banner -->
        <div id="sblXdXrBanner" style="background: #FEE2E2; border: 1px solid #FECACA; border-radius: 8px; padding: 12px 16px; margin-bottom: 16px;">
            <div style="display: flex; align-items: center; gap: 8px; font-weight: 700; color: #B91C1C; margin-bottom: 6px; font-size: 13px; flex-wrap: wrap;">
                <span>⛔ CORPORATE ACTIONS (XD/XR) HARD BLOCK ACTIVE</span>
                <span style="font-size: 11px; background: #FFFFFF; padding: 2px 8px; border-radius: 4px; color: #B91C1C; border: 1px solid #FECACA;">Protected against 100% Dividend Liability</span>
            </div>
            <div style="font-size: 12px; color: #7F1D1D; margin-bottom: 8px;">
                หุ้นด้านล่างนี้อยู่ในบัญชี XD/XR ของ บล.กรุงศรี ระบบจะ <b>บล็อกคำสั่งยืมและขายชอร์ต (Short Sell) อัตโนมัติ</b> เพื่อป้องกันการเสียสิทธิ์และชดเชยเงินปันผล:
            </div>
            <div id="sblBlockedSymbolsList" style="display: flex; gap: 8px; flex-wrap: wrap;">
                <!-- Filled dynamically by JS -->
            </div>
        </div>

        <!-- Quick Symbol SBL Risk Auditor -->
        <div style="display: flex; gap: 10px; align-items: center; background: var(--bg-subtle); padding: 12px; border-radius: 8px; border: 1px solid var(--border-default); margin-bottom: 16px; flex-wrap: wrap;">
            <span style="font-size: 12px; font-weight: 600; color: var(--text-secondary);">🔍 ตรวจสอบหุ้นเดี่ยว:</span>
            <input type="text" id="sblAuditSymbolInput" placeholder="พิมพ์ชื่อหุ้น เช่น SAWAD หรือ BDMS" style="background: var(--bg-surface); border: 1px solid var(--border-control); color: var(--text-primary); padding: 6px 12px; border-radius: 6px; font-family: 'JetBrains Mono', monospace; text-transform: uppercase; font-size: 13px; width: 220px;" onkeydown="if(event.key==='Enter') checkSymbolSblRisk()">
            <button class="btn btn-secondary btn-sm" onclick="checkSymbolSblRisk()">ตรวจสอบความเสี่ยง</button>
            <div id="sblAuditResultBadge" style="font-size: 12px; font-weight: 600;"></div>
        </div>

        <!-- Pool Statistics -->
        <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 12px; margin-bottom: 14px;">
            <div style="background: var(--bg-subtle); border: 1px solid var(--border-default); border-radius: 8px; padding: 10px 14px;">
                <div style="font-size: 11px; color: var(--text-secondary); text-transform: uppercase; font-weight: 600;">SET 50 Inventory</div>
                <div style="font-size: 18px; font-weight: 700; color: #1B4332; font-variant-numeric: tabular-nums;" id="sblSet50Count">-</div>
            </div>
            <div style="background: var(--bg-subtle); border: 1px solid var(--border-default); border-radius: 8px; padding: 10px 14px;">
                <div style="font-size: 11px; color: var(--text-secondary); text-transform: uppercase; font-weight: 600;">SET 100 Inventory</div>
                <div style="font-size: 18px; font-weight: 700; color: #1B4332; font-variant-numeric: tabular-nums;" id="sblSet100Count">-</div>
            </div>
            <div style="background: var(--bg-subtle); border: 1px solid var(--border-default); border-radius: 8px; padding: 10px 14px;">
                <div style="font-size: 11px; color: var(--text-secondary); text-transform: uppercase; font-weight: 600;">NEW SEC Inventory</div>
                <div style="font-size: 18px; font-weight: 700; color: #1B4332; font-variant-numeric: tabular-nums;" id="sblNewSecCount">-</div>
            </div>
            <div style="background: var(--bg-subtle); border: 1px solid var(--border-default); border-radius: 8px; padding: 10px 14px;">
                <div style="font-size: 11px; color: var(--text-secondary); text-transform: uppercase; font-weight: 600;">Corporate Actions (XD/XR)</div>
                <div style="font-size: 18px; font-weight: 700; color: #B91C1C; font-variant-numeric: tabular-nums;" id="sblXdCount">-</div>
            </div>
        </div>

        <div style="font-size: 11px; color: var(--text-muted); text-align: right;" id="sblLastUpdated">
            Last Updated: -
        </div>
    </div>



    <!-- Block 4: Execution Engine & Tactical Operations Cockpit (Pillar 3 & Pillar 6) -->
    <div class="grid">
        <!-- Left: Quick Order Test Box (Pillar 3 Sandbox Execution) -->
        <div class="col-6">
            <div class="card" style="border-left: 3px solid #1B4332;">
                <div class="card-header">
                    <div class="card-title">
                        <span>🚀 Direct Order Execution (Sandbox / Broker)</span>
                        <span class="card-tag">Pillar 3 Engine</span>
                    </div>
                </div>
                <p style="font-size: 12px; color: var(--text-secondary); margin-bottom: 12px;">
                    ส่งคำสั่งซื้อขายจริงบน Krungsri (Streaming) หรือ Liberator พร้อมระบบตรวจ Pre-Trade Guardrails
                </p>

                <div class="grid" style="gap: 8px; margin-bottom: 8px;">
                    <div class="col-6">
                        <label>เลือกโบรกเกอร์เป้าหมาย</label>
                        <select id="quickBroker">
                            <option value="TRADEMAN">Krungsri (Streaming · กระดานจริง)</option>
                            <option value="LIBERATOR">Liberator (กระดานจริง)</option>
                        </select>
                    </div>
                    <div class="col-6">
                        <label>ประเภทบัญชี</label>
                        <select id="quickAccountType" onchange="onQuickAccountTypeChange()">
                            <option value="EQUITY">Equity (หุ้นทั่วไป)</option>
                            <option value="DERIVATIVES">Derivatives (TFEX อนุพันธ์)</option>
                            <option value="CASH">Cash Balance (Krungsri <REDACTED_KSS_ACCT>)</option>
                            <option value="MARGIN">Credit Balance SBL (Krungsri <REDACTED_KSS_ACCT>)</option>
                        </select>
                    </div>
                </div>

                <div class="grid" style="gap: 8px; margin-bottom: 10px;">
                    <div class="col-3">
                        <label>Symbol</label>
                        <input type="text" id="quickSymbol" value="CPALL" oninput="onQuickSymbolInput()" style="text-transform: uppercase;">
                    </div>
                    <div class="col-3" id="quickSideCol">
                        <label id="quickSideLabel">Side</label>
                        <select id="quickSide">
                            <option value="BUY">BUY (ซื้อ)</option>
                            <option value="SELL">SELL (ขาย)</option>
                            <option value="OPEN_SHORT">OPEN_SHORT (ยืมขาย SBL)</option>
                            <option value="COVER">COVER (ซื้อคืน SBL)</option>
                        </select>
                    </div>
                    <div class="col-2" id="quickPositionCol" style="display: none;">
                        <label>Position (TFEX)</label>
                        <select id="quickPosition">
                            <option value="AUTO">AUTO (ตรวจพอร์ตอัตโนมัติ)</option>
                            <option value="OPEN">OPEN (เปิดสัญญา)</option>
                            <option value="CLOSE">CLOSE (ปิดสัญญา)</option>
                        </select>
                    </div>
                    <div class="col-2" id="quickVolCol">
                        <label id="quickVolumeLabel">Volume (หุ้น)</label>
                        <input type="number" id="quickVolume" value="100" step="100" min="1">
                    </div>
                    <div class="col-2">
                        <label>Price (บาท)</label>
                        <input type="number" id="quickPrice" step="0.01" value="50.00">
                    </div>
                </div>

                <div style="display: flex; gap: 8px; margin-bottom: 12px; flex-wrap: wrap;">
                    <button class="btn btn-primary" id="btnExecuteQuickOrder" style="flex: 1; min-width: 220px;" onclick="executeQuickOrder()">
                        <svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/></svg>
                        <span>Submit Order with Pre-Trade Guardrails</span>
                    </button>
                    <button class="btn btn-secondary btn-sm" onclick="setQuickPreset('CPALL', 'BUY', 100, 50.00, 'EQUITY')">Preset CPALL</button>
                    <button class="btn btn-secondary btn-sm" onclick="setQuickPreset('TRUE', 'BUY', 100, 13.20, 'EQUITY')">Preset TRUE</button>
                    <button class="btn btn-secondary btn-sm" style="border-color: var(--brand-primary); color: var(--brand-primary);" onclick="setQuickPreset('SPALIU26', 'LONG', 1, 16.00, 'DERIVATIVES', 'AUTO')">Preset SPALIU26 (TFEX)</button>
                    <button class="btn btn-secondary btn-sm" style="border-color: var(--brand-primary); color: var(--brand-primary);" onclick="setQuickPreset('S50U26', 'LONG', 1, 950.00, 'DERIVATIVES', 'AUTO')">Preset S50U26 (TFEX)</button>
                </div>

                <div style="font-size: 11px; color: var(--text-muted); display: flex; gap: 12px;">
                    <span id="quickGuardrailHint">🛡️ Guardrails: Volume % 100 == 0 (Board lot required)</span>
                    <span>•</span>
                    <span>Max Value: ฿1,000,000</span>
                    <span>•</span>
                    <span>TypeSafe Isolated</span>
                </div>
            </div>
        </div>

        <!-- Right: Tactical Strategy Tools & Live Execution Log (Pillar 6) -->
        <div class="col-6">
            <div class="card" style="border-left: 3px solid #1B4332;">
                <div class="card-header">
                    <div class="card-title">
                        <span>🎯 Tactical Strategy Tools & Runbook Log</span>
                        <span class="card-tag">Pillar 6: Tactics</span>
                    </div>
                    <button class="btn btn-secondary btn-sm" onclick="clearConsoleLog()">ล้าง Log</button>
                </div>

                <div style="display: flex; gap: 8px; margin-bottom: 10px; flex-wrap: wrap;">
                    <button class="btn btn-purple btn-sm" onclick="triggerPriceNegotiation()">
                        <svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polyline points="17 1 21 5 17 9"/><path d="M3 11V9a4 4 0 0 1 4-4h14"/><polyline points="7 23 3 19 7 15"/><path d="M21 13v2a4 4 0 0 1-4 4H3"/></svg>
                        <span>สั่งต่อราคาคำสั่งค้าง (Pillar 6.1)</span>
                    </button>
                    <button class="btn btn-amber btn-sm" onclick="triggerEodCleanup()">
                        <svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg>
                        <span>เคลียร์คำสั่งค้างก่อนปิดวัน (Pillar 6.2)</span>
                    </button>
                </div>

                <!-- Natural Language Tactical Action Exit Card (Pillar 6.3) -->
                <div style="margin-bottom: 12px; padding: 12px; background: var(--bg-subtle); border: 1px solid var(--border-default); border-radius: 8px;">
                    <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px; flex-wrap: wrap; gap: 6px;">
                        <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
                            <span style="font-weight: 700; color: var(--brand-primary); font-size: 13px;">⚡ Natural Language Tactical Action Exit (Pillar 6.3)</span>
                            <span style="background: #DCFCE7; color: #166534; border: 1px solid #BBF7D0; font-size: 10px; font-weight: 700; padding: 2px 8px; border-radius: 9999px;">🤖 AUTO-TRADE READY</span>
                        </div>
                        <button class="btn btn-secondary btn-sm" onclick="pasteSampleActionExit()" style="font-size: 11px; padding: 2px 8px;"><svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2"/><rect x="8" y="2" width="8" height="4" rx="1"/></svg> ใส่ตัวอย่าง Krungsri</button>
                    </div>
                    <textarea id="actionExitTextInput" rows="4" style="width: 100%; background: var(--bg-surface); border: 1px solid var(--border-control); border-radius: 6px; color: var(--text-primary); font-family: 'JetBrains Mono', monospace; font-size: 12px; padding: 8px; resize: vertical; box-sizing: border-box;" placeholder="วางข้อความ Action Exits ประจำวัน เช่น:
🏛️ [พอร์ต Krungsri Margin - KSS]
🚨 Action Exits วันนี้:
• [Timeout] SAWAD (LONG): SELL 2,200 หุ้น @ 22.30 (+0.45% / +0.22x ATR) 👉 ครบ 10 วันทำการ ปิดล็อกกำไรปลดล็อกเงินสด
• [Timeout] COCOCO (LONG): SELL 8,800 หุ้น @ 5.60 (-0.88% / -0.47x ATR) 👉 ครบ 10 วันทำการ ปิดรอบปลดล็อกเงินสด
• [Weed-out] AAV (LONG): SELL 57,000 หุ้น @ 0.84 (-2.33% / -0.64x ATR) 👉 ถือ 7 วัน > 5D ขาดทุนเกิน -1.0% ตัดทิ้งคัดกรองไม้แย่"></textarea>
                    <div style="display: flex; justify-content: space-between; align-items: center; margin-top: 8px; flex-wrap: wrap; gap: 8px;">
                        <div style="font-size: 11px; color: var(--text-secondary);">
                            <span>🛡️ 09:45 Pre-Flight Session Check | Win: 10:00-10:30 (Offer 1) | Loss: 10:30-12:00 (Offer 1 / Bid 1)</span>
                        </div>
                        <button class="btn btn-purple btn-sm" id="btnParseActionExit" onclick="submitNaturalLanguageActionExit()" style="font-weight: 700; padding: 6px 14px;">
                            <svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><line x1="22" y1="2" x2="11" y2="13"/><polygon points="22 2 15 22 11 13 2 9 22 2"/></svg>
                            <span>Parse &amp; Auto-Schedule (ยิงอัตโนมัติตามเวลา)</span>
                        </button>
                    </div>
                </div>

                <div class="console-output" id="consoleLog">⚡ Operations Cockpit พร้อมทำงาน...
• Settrade Open API: WebSocket MQTT Engine สตรีมราคา ticks อัตโนมัติ
• Playwright Engine: พร้อมส่งคำสั่งจริงบนกระดานจำลอง Sandbox
• KDE Connect: เชื่อมต่อ D-Bus เพื่อรับ OTP อัตโนมัติ</div>
            </div>
        </div>
    </div>

    <!-- Block 5: SQLite Database Orders Journal -->
    <div class="grid">
        <div class="col-12">
            <div class="card">
                <div class="card-header">
                    <div class="card-title">
                        <span>📋 Database Orders Journal (SQLite)</span>
                    </div>
                    <div style="display: flex; gap: 8px; align-items: center;">
                        <button class="btn btn-secondary btn-sm" onclick="loadOrdersHistory()"><svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polyline points="23 4 23 10 17 10"/><polyline points="1 20 1 14 7 14"/><path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15"/></svg> Refresh Journal</button>
                        <button class="btn btn-danger btn-sm" onclick="clearOrdersDatabase()"><svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/></svg> Clear Journal</button>
                    </div>
                </div>

                <div style="overflow-x: auto;">
                    <table>
                        <thead>
                            <tr>
                                <th>Order ID</th>
                                <th>Side</th>
                                <th>Symbol</th>
                                <th>Volume</th>
                                <th>Price</th>
                                <th>Status</th>
                                <th>Broker/Source</th>
                                <th>Note / Error</th>
                                <th>Timestamp</th>
                            </tr>
                        </thead>
                        <tbody id="ordersTableBody">
                            <tr>
                                <td colspan="9" style="text-align: center; color: var(--text-muted); padding: 18px;">
                                    กำลังโหลดรายการคำสั่งจาก SQLite...
                                </td>
                            </tr>
                        </tbody>
                    </table>
                </div>
            </div>
        </div>
    </div>
</div>

<div class="toast" id="toast">Message</div>

<script>
    const API_BASE = '/api/v1';

    function showToast(msg) {
        const t = document.getElementById('toast');
        t.textContent = msg;
        t.classList.add('show');
        setTimeout(() => t.classList.remove('show'), 3200);
    }

    function appendLog(msg, type = "info") {
        const el = document.getElementById('consoleLog');
        const ts = new Date().toLocaleTimeString();
        let prefix = "ℹ️";
        if (type === "success") prefix = "✅";
        if (type === "warn") prefix = "⚠️";
        if (type === "error") prefix = "❌";
        el.textContent = `[${ts}] ${prefix} ${msg}\n` + el.textContent;
    }

    function clearConsoleLog() {
        document.getElementById('consoleLog').textContent = "⚡ Log cleared.";
    }

    function copyCliCmd(btn, cmd) {
        if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(cmd).then(() => {
                const orig = btn.innerHTML;
                btn.innerHTML = '<svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg> Copied!';
                btn.style.borderColor = "#166534";
                btn.style.color = "#166534";
                showToast(`📋 Copied: ${cmd}`);
                setTimeout(() => {
                    btn.innerHTML = orig;
                    btn.style.borderColor = "";
                    btn.style.color = "";
                }, 2000);
            }).catch(() => {
                prompt("Copy command:", cmd);
            });
        } else {
            prompt("Copy command:", cmd);
        }
    }

    // --------------------------------------------------------------------------
    // Honest Cockpit Readiness State (aggregates session + admin control APIs)
    // --------------------------------------------------------------------------
    const cockpitHealthState = {
        sessionReady: null,
        sessionError: null,
        featureMatrixOk: null,
        featureMatrixErr: null,
        componentsOk: null,
        componentsErr: null,
    };

    function updateCockpitReadinessUI() {
        const step3Badge = document.getElementById('step3ReadyBadge');
        const step3Card = document.getElementById('step3ReadyCard');
        const step3Desc = document.getElementById('step3ReadyDesc');
        const step3Icon = document.getElementById('step3ReadyIcon');
        const banner = document.getElementById('masterReadinessBanner');
        const cliTag = document.getElementById('cliRunnerStatusTag');
        const cliDesc = document.getElementById('cliRunnerDesc');

        const apiFailures = [];
        if (cockpitHealthState.sessionError) apiFailures.push(`session (${cockpitHealthState.sessionError})`);
        if (cockpitHealthState.featureMatrixOk === false) apiFailures.push(`feature-matrix (${cockpitHealthState.featureMatrixErr || 'error'})`);
        if (cockpitHealthState.componentsOk === false) apiFailures.push(`components (${cockpitHealthState.componentsErr || 'error'})`);

        const hasApiFailure = apiFailures.length > 0;
        const allOk = cockpitHealthState.sessionReady === true
            && cockpitHealthState.featureMatrixOk === true
            && cockpitHealthState.componentsOk === true;

        if (step3Badge) {
            if (hasApiFailure) {
                const isPartial = cockpitHealthState.sessionReady === true || cockpitHealthState.featureMatrixOk === true || cockpitHealthState.componentsOk === true;
                step3Badge.textContent = isPartial ? "PARTIAL / CHECK LOGS" : "DEGRADED";
                step3Badge.className = "status-pill status-DEGRADED";
                if (step3Icon) step3Icon.textContent = "⚠️";
                if (step3Desc) step3Desc.textContent = `Check API logs: ${apiFailures.join(" · ")}`;
                if (step3Card) {
                    step3Card.className = "readiness-step step-warning";
                    step3Card.style.background = "#FEF3C7";
                    step3Card.style.borderColor = "#FDE68A";
                }
                if (banner) banner.style.borderColor = "#FDE68A";
            } else if (allOk) {
                step3Badge.textContent = "ALL SYSTEMS GO";
                step3Badge.className = "status-pill status-READY";
                if (step3Icon) step3Icon.textContent = "🟢";
                if (step3Desc) step3Desc.textContent = "Ready for Terminal CLI Execution & SBL Audits";
                if (step3Card) {
                    step3Card.className = "readiness-step step-success";
                    step3Card.style.background = "#DCFCE7";
                    step3Card.style.borderColor = "#BBF7D0";
                }
                if (banner) banner.style.borderColor = "#BBF7D0";
            } else {
                step3Badge.textContent = "INITIALIZING";
                step3Badge.className = "status-pill status-PENDING";
                if (step3Icon) step3Icon.textContent = "⏳";
                const pendingItems = [];
                if (cockpitHealthState.sessionReady !== true) pendingItems.push("Krungsri Session");
                if (cockpitHealthState.featureMatrixOk === null) pendingItems.push("Feature Matrix");
                if (cockpitHealthState.componentsOk === null) pendingItems.push("Components");
                if (step3Desc) step3Desc.textContent = `Pending: ${pendingItems.join(" + ") || "Checking…"}`;
                if (step3Card) {
                    step3Card.className = "readiness-step step-warning";
                    step3Card.style.background = "#FEF3C7";
                    step3Card.style.borderColor = "#FDE68A";
                }
                if (banner) banner.style.borderColor = "#FDE68A";
            }
        }

        if (cliTag) {
            if (hasApiFailure) {
                cliTag.textContent = "Check Logs (Degraded)";
                cliTag.style.color = "#92400E";
                cliTag.style.background = "#FEF3C7";
                cliTag.style.borderColor = "#FDE68A";
                if (cliDesc) cliDesc.innerHTML = `พบ API บางส่วนไม่พร้อม (${apiFailures.join(", ")}) — ตรวจสอบ Log หรือใช้คำสั่ง <b>Copy</b> ด้านล่างเพื่อดีบัก:`;
            } else if (allOk) {
                cliTag.textContent = "Verified Ready for Run";
                cliTag.style.color = "#1B4332";
                cliTag.style.background = "#E8F0EC";
                cliTag.style.borderColor = "#C7DCD0";
                if (cliDesc) cliDesc.innerHTML = "ระบบผ่านการตรวจสอบ Hardware Bridge และ Krungsri Session เรียบร้อยแล้ว สามารถกด <b>Copy</b> คำสั่งด้านล่างไปรันใน Terminal เพื่อทดสอบระบบได้ทันที:";
            } else {
                cliTag.textContent = "Awaiting Session";
                cliTag.style.color = "#92400E";
                cliTag.style.background = "#FEF3C7";
                cliTag.style.borderColor = "#FDE68A";
            }
        }
    }

    // --------------------------------------------------------------------------
    // Unified Health & Sentinel
    // --------------------------------------------------------------------------
    async function checkUnifiedHealth() {
        try {
            const res = await fetch(`${API_BASE}/session/health`);
            if (!res.ok) {
                cockpitHealthState.sessionReady = false;
                cockpitHealthState.sessionError = `HTTP ${res.status}`;
                updateCockpitReadinessUI();
                return;
            }
            const data = await res.json();
            cockpitHealthState.sessionError = null;

            // Krungsri (Streaming) — key name is frozen for console back-compat
            const kss = data.krungsri_trademan || {};
            const kssPill = document.getElementById('kssStatusPill');
            kssPill.textContent = kss.status || "DISCONNECTED";
            kssPill.className = `status-pill status-${kss.status}`;
            document.getElementById('kssHeartbeat').textContent = kss.last_heartbeat ? new Date(kss.last_heartbeat).toLocaleTimeString() : "-";
            document.getElementById('kssRefCode').textContent = kss.current_otp_ref || "-";

            // Liberator
            const lib = (data.brokers && data.brokers.liberator) ? data.brokers.liberator : {};
            const libPill = document.getElementById('libStatusPill');
            if (libPill) {
                const libStatus = lib.status || "STANDBY";
                libPill.textContent = libStatus;
                libPill.className = `status-pill status-${libStatus}`;
                const libHb = document.getElementById('libHeartbeat');
                if (libHb) libHb.textContent = lib.last_heartbeat ? new Date(lib.last_heartbeat).toLocaleTimeString() : "-";
                const libAcc = document.getElementById('libAccount');
                if (libAcc) libAcc.textContent = lib.is_configured ? "<REDACTED_LIBERATOR_USERNAME> (Cash)" : "Not Configured";
            }

            // Check for HITL OTP condition
            if (kss.status === "AWAITING_OTP" || (kss.current_otp_ref && kss.current_otp_ref !== "-")) {
                const banner = document.getElementById('hitlOtpBanner');
                banner.classList.add('active');
                document.getElementById('otpRefBadge').textContent = `Ref: ${kss.current_otp_ref}`;
            } else {
                const banner = document.getElementById('hitlOtpBanner');
                if (!banner.dataset.manualKeep) {
                    banner.classList.remove('active');
                }
            }

            // Check for pending Live Orders awaiting HITL confirmation
            checkPendingHitlOrders();

            // Update Master Readiness Checklist Banner
            const step2Badge = document.getElementById('step2KssBadge');
            const step2Card = document.getElementById('step2KssCard');
            const isKssReady = kss.status === "AUTHENTICATED" || kss.status === "CONNECTED";

            if (step2Badge) {
                step2Badge.textContent = isKssReady ? "AUTHENTICATED" : (kss.status || "DISCONNECTED");
                step2Badge.className = `status-pill status-${isKssReady ? 'READY' : (kss.status || 'OFFLINE')}`;
                if (step2Card) step2Card.className = `readiness-step ${isKssReady ? 'step-success' : 'step-warning'}`;
            }

            cockpitHealthState.sessionReady = isKssReady;
            updateCockpitReadinessUI();

        } catch (e) {
            console.warn("Unified health check error:", e);
            cockpitHealthState.sessionReady = false;
            cockpitHealthState.sessionError = e.message || "offline";
            updateCockpitReadinessUI();
        }
    }

    // --------------------------------------------------------------------------
    // UI Concurrency & Button Lock Guard
    // --------------------------------------------------------------------------
    const inFlightHitlOrders = new Set();
    const lockedButtons = new WeakSet();

    async function withButtonLock(btn, loadingHtml, asyncFn) {
        if (!btn) return await asyncFn();
        if (btn.disabled || lockedButtons.has(btn)) return;
        
        lockedButtons.add(btn);
        btn.disabled = true;
        btn.classList.add('btn-locked');
        const origHtml = btn.innerHTML;
        btn.innerHTML = `<span class="btn-spinner"></span> ${loadingHtml}`;

        try {
            return await asyncFn();
        } finally {
            btn.innerHTML = origHtml;
            btn.disabled = false;
            btn.classList.remove('btn-locked');
            lockedButtons.delete(btn);
        }
    }

    async function triggerConnectAll() {
        const btn = document.getElementById('btnMasterConnect');
        await withButtonLock(btn, "Connecting All Sessions...", async () => {
            showToast("⚡ กำลังเชื่อมต่อทุกโบรกเกอร์ (KSS :9333, LIB :9334)...");
            appendLog("Triggered 1-Click Connect All Brokers (CDP) [KSS :9333, LIB :9334]...");
            try {
                const res = await fetch(`${API_BASE}/session/connect-all`, { method: 'POST' });
                const data = await res.json();
                appendLog(`Connect All Completed: ${JSON.stringify(data.actions)}`, "success");

                let otpNotice = null;
                for (const b of ['krungsri', 'liberator']) {
                    const act = data.actions?.[b];
                    if (act && (act.state === 'OTP_PAGE' || act.state === 'LOGIN_PAGE')) {
                        otpNotice = `${b.toUpperCase()} (:${act.port || ''}): ${act.message || 'เปิดหน้า login แล้ว รอ OTP ที่การ์ด LINE'}`;
                        break;
                    }
                }
                if (otpNotice) {
                    showToast(otpNotice);
                    appendLog(otpNotice, "warn");
                } else {
                    showToast("เชื่อมต่อทุกโบรกเกอร์ (CDP) เรียบร้อยแล้ว!");
                }
                checkUnifiedHealth();
            } catch (e) {
                appendLog(`Connect All failed: ${e.message}`, "error");
                showToast(`เชื่อมต่อล้มเหลว: ${e.message}`);
            }
        });
    }

    async function triggerLoginBroker(platform, forceFresh = true) {
        const btn = window.event?.currentTarget;
        await withButtonLock(btn, "Logging in...", async () => {
            showToast(`กำลังเริ่มล็อกอิน ${platform}...`);
            appendLog(`Initiating fresh login for ${platform}...`);
            try {
                const res = await fetch(`${API_BASE}/session/login-broker`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ platform: platform, force_fresh: forceFresh })
                });
                const data = await res.json();
                if (data.success) {
                    appendLog(`Login initiated for ${platform}: ${data.message || 'Success'}`, "success");
                    showToast(`สั่งล็อกอิน ${platform} สำเร็จ`);
                } else {
                    appendLog(`Login status for ${platform}: ${data.message || data.status}`, "warn");
                    showToast(data.message || "กำลังรอดำเนินการ");
                }
                setTimeout(checkUnifiedHealth, 1500);
            } catch (e) {
                appendLog(`Login error for ${platform}: ${e.message}`, "error");
            }
        });
    }

    async function triggerLogoutAll() {
        if (!confirm("ต้องการตัดการเชื่อมต่อและปิดเบราว์เซอร์ทั้งหมดใช่หรือไม่?")) return;
        const btn = window.event?.currentTarget;
        await withButtonLock(btn, "Disconnecting...", async () => {
            try {
                const res = await fetch(`${API_BASE}/session/logout`, { method: 'POST' });
                const data = await res.json();
                appendLog(`Sessions terminated: ${data.message}`, "warn");
                showToast("ปิดเซสชันทั้งหมดเรียบร้อยแล้ว");
                checkUnifiedHealth();
            } catch (e) {
                appendLog(`Logout error: ${e.message}`, "error");
            }
        });
    }

    // --------------------------------------------------------------------------
    // OTP Submission
    // --------------------------------------------------------------------------
    async function submitManualOtp() {
        const input = document.getElementById('manualOtpInput');
        const code = input.value.trim();
        if (code.length !== 6 || isNaN(code)) {
            showToast("กรุณากรอกรหัส OTP ให้ครบ 6 หลัก");
            return;
        }

        const btn = window.event?.currentTarget;
        await withButtonLock(btn, "Submitting OTP...", async () => {
            showToast(`กำลังส่ง OTP ${code} ไปยังระบบล็อกอิน...`);
            appendLog(`Submitting manual OTP ${code} to session...`);
            try {
                const res = await fetch(`${API_BASE}/session/submit-otp`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ otp: code })
                });
                const data = await res.json();
                if (res.ok) {
                    appendLog(`OTP ${code} submitted successfully!`, "success");
                    showToast("ส่ง OTP สำเร็จ!");
                    input.value = "";
                    dismissOtpBanner();
                    setTimeout(checkUnifiedHealth, 1500);
                } else {
                    appendLog(`Failed to submit OTP: ${data.detail}`, "error");
                    showToast(`ส่ง OTP ล้มเหลว: ${data.detail}`);
                }
            } catch (e) {
                appendLog(`OTP submission error: ${e.message}`, "error");
            }
        });
    }

    function dismissOtpBanner() {
        const b = document.getElementById('hitlOtpBanner');
        if (b) {
            b.classList.remove('active');
            b.dataset.manualKeep = "";
        }
    }

    // --------------------------------------------------------------------------
    // HITL Live Order Confirmation Handlers
    // --------------------------------------------------------------------------
    let pendingHitlOrders = [];
    let currentPendingHitlOrder = null;

    async function checkPendingHitlOrders() {
        try {
            const res = await fetch(`${API_BASE}/orders/hitl/pending`);
            if (!res.ok) return;
            pendingHitlOrders = await res.json();
            const banner = document.getElementById('hitlOrderBanner');
            const list = document.getElementById('hitlOrdersList');
            const badge = document.getElementById('hitlOrderBadge');
            const batchActions = document.getElementById('hitlBatchActions');

            if (pendingHitlOrders && pendingHitlOrders.length > 0) {
                currentPendingHitlOrder = pendingHitlOrders[0];
                if (banner) banner.classList.add('active');
                if (badge) badge.innerText = `${pendingHitlOrders.length} ORDER${pendingHitlOrders.length > 1 ? 'S' : ''} PENDING`;
                if (batchActions) batchActions.style.display = pendingHitlOrders.length > 1 ? 'flex' : 'none';

                if (list) {
                    list.innerHTML = pendingHitlOrders.map(o => {
                        const isBuy = ['BUY', 'LONG', 'COVER'].includes(o.side.toUpperCase());
                        const sideColor = isBuy ? '#166534' : '#B91C1C';
                        const posBadge = o.position ? `<span class="badge" style="background: #EFECE6; color: #57534E; border-color: #E6E2D8; font-weight: 700; font-size: 11px;">${o.position}</span>` : '';
                        const isSubmitting = inFlightHitlOrders.has(o.order_id);

                        const tagBadge = o.tag ? `<span class="badge" style="background: #FEF3C7; color: #92400E; border-color: #FDE68A; font-weight: 700; font-size: 11px;">[${o.tag}]</span>` : '';
                        const windowBadge = o.window ? (
                            o.is_profit
                                ? `<span class="badge" style="background: #DCFCE7; color: #166534; border-color: #BBF7D0; font-weight: 700; font-size: 11px;">🟢 ${o.window}</span>`
                                : `<span class="badge" style="background: #FEE2E2; color: #B91C1C; border-color: #FECACA; font-weight: 700; font-size: 11px;">🔴 ${o.window}</span>`
                        ) : '';
                        const pnlBadge = (o.pnl_pct != null) ? `<span style="font-size: 12px; color: ${o.pnl_pct >= 0 ? '#166534' : '#B91C1C'}; font-weight: 600; font-variant-numeric: tabular-nums;">(${o.pnl_pct > 0 ? '+' : ''}${o.pnl_pct}%)</span>` : '';
                        const reasonRow = o.reason ? `<div style="font-size: 11.5px; color: #57534E; width: 100%; margin-top: 4px; display: flex; gap: 8px; flex-wrap: wrap;"><span>👉 ${o.reason}</span> <span style="color: #B8B2A6;">|</span> <span style="color: #1C1917; font-weight: 600;">Rule: ${o.pricing_rule || 'Passive Offer1 Queue'}</span></div>` : '';

                        const confirmBtnHtml = isSubmitting
                            ? `<button class="btn btn-green btn-sm btn-locked" id="btnConfirm_${o.order_id}" disabled style="font-weight: 700; padding: 6px 14px; font-size: 13px;">
                                 <span class="btn-spinner"></span> Submitting...
                               </button>`
                            : `<button class="btn btn-green btn-sm" id="btnConfirm_${o.order_id}" onclick="confirmSingleHitlOrder('${o.order_id}')" style="font-weight: 700; padding: 6px 14px; font-size: 13px;">
                                 <svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg> Confirm
                               </button>`;

                        const rejectBtnHtml = isSubmitting
                            ? `<button class="btn btn-secondary btn-sm btn-locked" disabled style="background: #FEE2E2; color: #B91C1C; border: 1px solid #FECACA; opacity: 0.5; padding: 6px 10px; font-size: 13px;">
                                 <svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg> Cancel
                               </button>`
                            : `<button class="btn btn-secondary btn-sm" onclick="rejectSingleHitlOrder('${o.order_id}')" style="background: #FEE2E2; color: #B91C1C; border: 1px solid #FECACA; padding: 6px 10px; font-size: 13px;">
                                 <svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg> Cancel
                               </button>`;

                        return `
                            <div style="display: flex; flex-direction: column; background: #FFFFFF; border: 1px solid ${isSubmitting ? '#1B4332' : '#E6E2D8'}; border-radius: 8px; padding: 10px 14px; gap: 6px; transition: all 0.2s ease; box-shadow: 0 1px 4px rgba(28, 25, 23, 0.05);">
                                <div style="display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap;">
                                    <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
                                        <span class="badge" style="background: #E8F0EC; color: #1B4332; border-color: #C7DCD0; font-weight: 700; font-size: 11.5px;">${o.broker || 'BROKER'}</span>
                                        ${tagBadge}
                                        ${windowBadge}
                                        <span style="color: ${sideColor}; font-weight: 800; font-size: 14.5px;">[${o.side}]</span>
                                        ${posBadge}
                                        <strong style="font-size: 15px; color: #1C1917; font-variant-numeric: tabular-nums;">${o.volume.toLocaleString()} ${o.symbol}</strong>
                                        <span style="color: #1B4332; font-weight: 700; font-size: 14px; font-variant-numeric: tabular-nums;">@ ฿${Number(o.price).toFixed(2)}</span>
                                        ${pnlBadge}
                                        <span style="color: #635E59; font-size: 11.5px; font-family: 'JetBrains Mono';">(${o.order_id})</span>
                                    </div>
                                    <div style="display: flex; gap: 8px; align-items: center;">
                                        ${confirmBtnHtml}
                                        ${rejectBtnHtml}
                                    </div>
                                </div>
                                ${reasonRow}
                            </div>
                        `;
                    }).join('');
                }
            } else {
                pendingHitlOrders = [];
                currentPendingHitlOrder = null;
                if (banner) banner.classList.remove('active');
            }
        } catch (e) {
            console.debug("Check pending hitl orders:", e);
        }
    }

    async function confirmSingleHitlOrder(orderId) {
        if (inFlightHitlOrders.has(orderId)) return;
        inFlightHitlOrders.add(orderId);

        const btn = document.getElementById(`btnConfirm_${orderId}`);
        if (btn) {
            btn.disabled = true;
            btn.classList.add('btn-locked');
            btn.innerHTML = `<span class="btn-spinner"></span> ⏳ Submitting...`;
        }

        const card = btn?.closest('div[style*="justify-content: space-between"]');
        if (card) {
            const cancelBtn = card.querySelector("button[onclick*='rejectSingleHitlOrder']");
            if (cancelBtn) {
                cancelBtn.disabled = true;
                cancelBtn.classList.add('btn-locked');
            }
        }

        try {
            showToast(`⏳ กำลังส่งคำสั่ง ${orderId} เข้าสู่ตลาด...`);
            const res = await fetch(`${API_BASE}/orders/hitl/${orderId}/confirm`, { method: 'POST' });
            const data = await res.json();
            if (data.success) {
                showToast(`✅ ยืนยันคำสั่ง ${orderId} สำเร็จ ส่งเข้าตลาดเรียบร้อย!`);
                appendLog(`Live Order ${orderId} Confirmed & Executed on ${data.message || 'broker'}`, "success");
            } else {
                showToast(`❌ ยืนยันคำสั่งล้มเหลว: ${data.message || 'Error'}`);
                appendLog(`Live Order ${orderId} confirmation failed: ${data.message}`, "error");
            }
        } catch (e) {
            showToast(`Error: ${e.message}`);
        } finally {
            inFlightHitlOrders.delete(orderId);
            checkPendingHitlOrders();
            loadOrdersHistory();
        }
    }

    async function rejectSingleHitlOrder(orderId) {
        if (inFlightHitlOrders.has(orderId)) return;
        if (!confirm(`ต้องการยกเลิกคำสั่ง ${orderId} ใช่หรือไม่?`)) return;
        inFlightHitlOrders.add(orderId);

        const btn = window.event?.currentTarget;
        if (btn) {
            btn.disabled = true;
            btn.classList.add('btn-locked');
            btn.innerHTML = `<span class="btn-spinner"></span> ⏳ Cancelling...`;
        }

        try {
            const res = await fetch(`${API_BASE}/orders/hitl/${orderId}/reject`, { method: 'POST' });
            if (res.ok) {
                showToast(`ยกเลิกคำสั่ง ${orderId} เรียบร้อยแล้ว`);
                appendLog(`Live Order ${orderId} cancelled by user`, "warn");
            }
        } catch (e) {
            showToast(`Error: ${e.message}`);
        } finally {
            inFlightHitlOrders.delete(orderId);
            checkPendingHitlOrders();
            loadOrdersHistory();
        }
    }

    async function confirmAllHitlOrders() {
        if (!pendingHitlOrders || pendingHitlOrders.length === 0) return;
        if (!confirm(`ต้องการยืนยันส่งคำสั่งทั้งหมด (${pendingHitlOrders.length} รายการ) เข้าสู่ตลาดทันทีใช่หรือไม่?`)) return;
        const btn = window.event?.currentTarget;
        await withButtonLock(btn, "Submitting All...", async () => {
            for (const o of [...pendingHitlOrders]) {
                await confirmSingleHitlOrder(o.order_id);
            }
        });
    }

    async function rejectAllHitlOrders() {
        if (!pendingHitlOrders || pendingHitlOrders.length === 0) return;
        if (!confirm(`ต้องการยกเลิกคำสั่งทั้งหมด (${pendingHitlOrders.length} รายการ) ใช่หรือไม่?`)) return;
        const btn = window.event?.currentTarget;
        await withButtonLock(btn, "Cancelling All...", async () => {
            for (const o of [...pendingHitlOrders]) {
                await rejectSingleHitlOrder(o.order_id);
            }
        });
    }

    // Backwards-compatible aliases
    const confirmHitlOrder = () => pendingHitlOrders[0] && confirmSingleHitlOrder(pendingHitlOrders[0].order_id);
    const rejectHitlOrder = () => pendingHitlOrders[0] && rejectSingleHitlOrder(pendingHitlOrders[0].order_id);

    // --------------------------------------------------------------------------
    // Natural Language Tactical Action Exit Handlers (Pillar 6.3)
    // --------------------------------------------------------------------------
    function pasteSampleActionExit() {
        const sample = `🏛️ [พอร์ต Krungsri Margin - KSS]\n🚨 Action Exits วันนี้:\n• [Timeout] SAWAD (LONG): SELL 2,200 หุ้น @ 22.30 (+0.45% / +0.22x ATR) 👉 ครบ 10 วันทำการ ปิดล็อกกำไรปลดล็อกเงินสด\n• [Timeout] COCOCO (LONG): SELL 8,800 หุ้น @ 5.60 (-0.88% / -0.47x ATR) 👉 ครบ 10 วันทำการ ปิดรอบปลดล็อกเงินสด\n• [Weed-out] AAV (LONG): SELL 57,000 หุ้น @ 0.84 (-2.33% / -0.64x ATR) 👉 ถือ 7 วัน > 5D ขาดทุนเกิน -1.0% ตัดทิ้งคัดกรองไม้แย่`;
        const el = document.getElementById('actionExitTextInput');
        if (el) el.value = sample;
    }

    async function submitNaturalLanguageActionExit() {
        const input = document.getElementById('actionExitTextInput');
        const text = input ? input.value.trim() : '';
        if (!text) {
            alert('กรุณากรอกข้อความ Action Exit Briefing');
            return;
        }
        const btn = document.getElementById('btnParseActionExit');
        if (btn) {
            btn.disabled = true;
            btn.innerHTML = '<span class="btn-spinner"></span> กำลังวิเคราะห์และตั้งเวลา Auto-Trade...';
        }
        try {
            const res = await fetch(`${API_BASE}/orders/action-exit/natural-language`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ text: text, auto_schedule: true })
            });
            const data = await res.json();
            if (data.success) {
                appendLog(`⏰ [Action Exit Auto-Scheduled] สำเร็จ ${data.queued_count} รายการ (Win: ${data.profitable_count} ไม้, Loss: ${data.losing_count} ไม้) สำหรับ ${data.broker} Margin -> ตั้งเวลาส่งอัตโนมัติเรียบร้อย!`, "info");
                showToast(`ตั้งเวลา Auto-Trade สำเร็จ ${data.queued_count} รายการ พร้อมยิงอัตโนมัติ!`);
                checkPendingHitlOrders();
                loadOrdersHistory();
            } else {
                appendLog(`❌ [Action Exit Error] ${data.message || data.error}`, "error");
                alert(data.message || data.error);
            }
        } catch (e) {
            appendLog(`❌ [Action Exit Failed] ${e.message}`, "error");
        } finally {
            if (btn) {
                btn.disabled = false;
                btn.innerHTML = '<svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><line x1="22" y1="2" x2="11" y2="13"/><polygon points="22 2 15 22 11 13 2 9 22 2"/></svg> <span>Parse &amp; Auto-Schedule (ยิงอัตโนมัติตามเวลา)</span>';
            }
        }
    }

    async function dispatchOrderNow(orderId) {
        if (!confirm(`ต้องการสั่งยิงคำสั่ง ${orderId} เข้าสู่ตลาดทันทีใช่หรือไม่?`)) return;
        try {
            const res = await fetch(`${API_BASE}/orders/action-exit/${orderId}/dispatch-now`, { method: 'POST' });
            const data = await res.json();
            if (data.success) {
                showToast(`ยิงคำสั่งสำเร็จ: ${data.broker_order_no || 'Submitted'}`);
                appendLog(`⚡ [Manual Dispatch] สั่งยิงคำสั่ง ${orderId} สำเร็จ: Order #${data.broker_order_no}`, "info");
                loadOrdersHistory();
            } else {
                showToast(`เกิดข้อผิดพลาด: ${data.message || data.error}`);
                appendLog(`❌ [Manual Dispatch Failed] ${data.message || data.error}`, "error");
            }
        } catch (e) {
            showToast(`Error: ${e.message}`);
        }
    }

    // --------------------------------------------------------------------------
    // Order Placement & Execution (Pillar 3) - Dynamic TypeSafe Asset Segregation
    // --------------------------------------------------------------------------
    function isTfexSymbol(sym) {
        if (!sym) return false;
        const s = sym.trim().toUpperCase();
        return /^(S50|GO|SV|USD|[A-Z]{2,6})([HMUZ]\d{2,4}|\d{2,4})$/i.test(s) || s.startsWith('S50') || s.startsWith('SET50') || s.includes('TFEX');
    }

    function onQuickAccountTypeChange() {
        const acc = document.getElementById('quickAccountType').value;
        const sym = document.getElementById('quickSymbol').value.trim().toUpperCase();
        const isDeriv = (acc === 'DERIVATIVES') || isTfexSymbol(sym);

        const sideSelect = document.getElementById('quickSide');
        const posCol = document.getElementById('quickPositionCol');
        const volLabel = document.getElementById('quickVolumeLabel');
        const volInput = document.getElementById('quickVolume');
        const hint = document.getElementById('quickGuardrailHint');

        if (isDeriv) {
            sideSelect.innerHTML = `
                <option value="LONG">LONG (เก็งขาขึ้น)</option>
                <option value="SHORT">SHORT (เก็งขาลง)</option>
            `;
            if (posCol) posCol.style.display = 'block';
            if (volLabel) volLabel.innerText = 'Volume (สัญญา)';
            if (volInput) { volInput.step = '1'; if (parseInt(volInput.value) > 10) volInput.value = '1'; }
            if (hint) hint.innerHTML = '🛡️ Guardrails: 1 contract minimum (TFEX Derivatives)';
        } else {
            sideSelect.innerHTML = `
                <option value="BUY">BUY (ซื้อ)</option>
                <option value="SELL">SELL (ขาย)</option>
                <option value="OPEN_SHORT">OPEN_SHORT (ยืมขาย SBL)</option>
                <option value="COVER">COVER (ซื้อคืน SBL)</option>
            `;
            if (posCol) posCol.style.display = 'none';
            if (volLabel) volLabel.innerText = 'Volume (หุ้น)';
            if (volInput) { volInput.step = '100'; if (parseInt(volInput.value) < 100) volInput.value = '100'; }
            if (hint) hint.innerHTML = '🛡️ Guardrails: Volume % 100 == 0 (Board lot required)';
        }
    }

    function onQuickSymbolInput() {
        const sym = document.getElementById('quickSymbol').value.trim().toUpperCase();
        const accSelect = document.getElementById('quickAccountType');
        if (isTfexSymbol(sym)) {
            if (accSelect.value !== 'DERIVATIVES') {
                accSelect.value = 'DERIVATIVES';
                onQuickAccountTypeChange();
            }
        } else if (sym.length >= 3 && !isTfexSymbol(sym)) {
            if (accSelect.value === 'DERIVATIVES') {
                accSelect.value = 'EQUITY';
                onQuickAccountTypeChange();
            }
        }
    }

    function setQuickPreset(symbol, side, vol, price, accType = 'EQUITY', position = 'AUTO') {
        document.getElementById('quickSymbol').value = symbol;
        document.getElementById('quickAccountType').value = accType;
        onQuickAccountTypeChange();
        document.getElementById('quickSide').value = side;
        const posEl = document.getElementById('quickPosition');
        if (posEl) posEl.value = position;
        document.getElementById('quickVolume').value = vol;
        document.getElementById('quickPrice').value = price;
        showToast(`Preset: ${side} ${vol} ${symbol} @ ฿${price} (${accType})`);
    }

    async function executeQuickOrder() {
        const broker = document.getElementById('quickBroker').value;
        const accountType = document.getElementById('quickAccountType').value;
        const symbol = document.getElementById('quickSymbol').value.trim().toUpperCase();
        const side = document.getElementById('quickSide').value;
        const posEl = document.getElementById('quickPosition');
        const position = (accountType === 'DERIVATIVES' || isTfexSymbol(symbol)) ? (posEl ? posEl.value : 'AUTO') : null;
        const volume = parseInt(document.getElementById('quickVolume').value);
        const price = parseFloat(document.getElementById('quickPrice').value);

        if (!symbol) { showToast("กรุณาระบุ Symbol"); return; }
        if (isNaN(volume) || volume <= 0) { showToast("Volume ไม่ถูกต้อง"); return; }
        if (isNaN(price) || price <= 0) { showToast("Price ไม่ถูกต้อง"); return; }

        const submitBtn = document.getElementById('btnExecuteQuickOrder') || window.event?.currentTarget;
        await withButtonLock(submitBtn, "Submitting Order...", async () => {
            const posText = position ? ` [${position}]` : '';
            appendLog(`⚡ Submitting Order: ${side}${posText} ${volume} ${symbol} @ ฿${price} on ${broker}...`);
            showToast(`กำลังส่งคำสั่ง ${side}${posText} ${symbol}...`);

            try {
                const res = await fetch(`${API_BASE}/orders/quick-execute`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        broker, account_type: accountType,
                        symbol, side, position, volume, price
                    })
                });
                const data = await res.json();
                if (data.success) {
                    appendLog(`✅ Order Submitted! Order ID: ${data.order_id || 'N/A'}, Status: ${data.status || 'DONE'}`, "success");
                    showToast(`ส่งคำสั่ง ${symbol} สำเร็จ (${data.status || 'DONE'})`);
                    checkPendingHitlOrders();
                    setTimeout(loadOrdersHistory, 1200);
                } else {
                    appendLog(`❌ Order Rejected / Failed: ${data.error || data.detail || 'Validation Guardrail'}`, "error");
                    showToast(`คำสั่งถูกปฏิเสธ: ${data.error || data.detail}`);
                }
            } catch (e) {
                appendLog(`❌ Execution exception: ${e.message}`, "error");
            }
        });
    }

    // --------------------------------------------------------------------------
    // Tactical Strategy (Pillar 6)
    // --------------------------------------------------------------------------
    async function triggerPriceNegotiation() {
        const btn = window.event?.currentTarget;
        await withButtonLock(btn, "Negotiating...", async () => {
            appendLog("🤝 Running Pillar 6.1: Price Negotiation Round...");
            showToast("กำลังรันการต่อราคาคำสั่งค้าง (Pillar 6.1)...");
            try {
                const res = await fetch(`${API_BASE}/phase3/negotiate`, { method: 'POST' });
                const data = await res.json();
                appendLog(`Negotiation complete: ${data.length || 0} order(s) evaluated`, "success");
                showToast(`ต่อราคาเสร็จสิ้น (${data.length || 0} รายการ)`);
                loadOrdersHistory();
            } catch (e) {
                appendLog(`Negotiation error: ${e.message}`, "error");
            }
        });
    }

    async function triggerEodCleanup() {
        if (!confirm("ยืนยันการเคลียร์คำสั่งค้างสิ้นวัน (EOD Cleanup)?")) return;
        const btn = window.event?.currentTarget;
        await withButtonLock(btn, "Cleaning...", async () => {
            appendLog("⏰ Running Pillar 6.2: EOD Cleanup...");
            showToast("กำลังยกเลิกคำสั่งค้างก่อนปิดวัน...");
            try {
                const res = await fetch(`${API_BASE}/orders/eod/expire`, { method: 'POST' });
                const data = await res.json();
                appendLog(`EOD Cleanup complete: Expired ${data.expired_count} pending day orders`, "warn");
                showToast(`ยกเลิกคำสั่งค้างเรียบร้อย (${data.expired_count} รายการ)`);
                loadOrdersHistory();
            } catch (e) {
                appendLog(`EOD Cleanup error: ${e.message}`, "error");
            }
        });
    }

    // --------------------------------------------------------------------------
    // Orders Database Journal
    // --------------------------------------------------------------------------
    async function loadOrdersHistory() {
        try {
            const res = await fetch(`${API_BASE}/orders?limit=30`);
            if (!res.ok) return;
            const orders = await res.json();
            const tbody = document.getElementById('ordersTableBody');

            if (orders.length === 0) {
                tbody.innerHTML = `<tr><td colspan="9" style="text-align: center; color: var(--text-muted); padding: 18px;">ยังไม่มีประวัติคำสั่งซื้อขายในระบบ</td></tr>`;
                return;
            }

            tbody.innerHTML = orders.map(o => {
                const side = o.side || o.action || 'BUY';
                const sideColor = (side === 'BUY' || side === 'COVER') ? '#166534' : '#B91C1C';
                return `
                    <tr>
                        <td style="font-family: 'JetBrains Mono'; font-weight: 600; color: #57534E;">${o.order_id ? o.order_id.slice(0, 8) : '-'}</td>
                        <td style="color: ${sideColor}; font-weight: 700;">${side}</td>
                        <td style="font-weight: 700; font-family: 'JetBrains Mono';">${o.symbol}</td>
                        <td style="font-family: 'JetBrains Mono';">${(o.volume || 0).toLocaleString()}</td>
                        <td style="font-family: 'JetBrains Mono';">฿${(o.price || 0).toFixed(2)}</td>
                        <td>
                            <span class="status-pill status-${o.status}">${o.status}</span>
                            ${o.status === 'SCHEDULED' ? `<button onclick="dispatchOrderNow('${o.order_id}')" class="btn btn-purple btn-sm" style="font-size: 9px; padding: 2px 6px; margin-top: 4px; display: inline-flex; border-radius: 4px;"><svg class="btn-icon" style="width:10px;height:10px;" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/></svg> ยิงทันที</button>` : ''}
                        </td>
                        <td style="font-size: 11px; color: #1B4332; font-weight: 600;">${o.source || '-'}</td>
                        <td style="font-size: 11px; color: var(--text-muted);">${o.error_message || o.strategy_note || '-'}</td>
                        <td style="font-size: 11px; color: var(--text-muted);">${o.created_at ? new Date(o.created_at).toLocaleTimeString() : '-'}</td>
                    </tr>
                `;
            }).join('');
        } catch (e) {
            console.warn("Load orders history error:", e);
        }
    }

    async function clearOrdersDatabase() {
        if (!confirm("ต้องการล้างประวัติคำสั่งและบันทึกทดสอบทั้งหมดในฐานข้อมูลใช่หรือไม่?")) return;
        try {
            const res = await fetch(`${API_BASE}/orders/clear`, { method: 'DELETE' });
            if (res.ok) {
                showToast("ล้างประวัติเรียบร้อยแล้ว");
                loadOrdersHistory();
            }
        } catch (e) {
            showToast(`เกิดข้อผิดพลาด: ${e.message}`);
        }
    }

    // --------------------------------------------------------------------------
    // Operations Cockpit Live-Event Stream (SSE)
    // --------------------------------------------------------------------------
    let sseSource = null;

    function initSSE() {
        if (sseSource) {
            try { sseSource.close(); } catch (e) {}
        }
        try {
            sseSource = new EventSource(`${API_BASE}/cockpit/stream`);
            sseSource.onopen = () => {
                appendLog("⚡ Connected to Operations Cockpit live-event stream", "success");
            };
            sseSource.addEventListener('hitl_order_pending', (e) => {
                try {
                    const evt = JSON.parse(e.data);
                    showToast(`⚠️ คำสั่งจริงรอยืนยัน: ${evt.symbol || ''} ${evt.side || ''}`);
                } catch (err) {
                    showToast("⚠️ มีคำสั่งซื้อขายจริงรอคุณกดยืนยันบนหน้าจอ!");
                }
                checkPendingHitlOrders();
                loadOrdersHistory();
            });
            sseSource.onerror = () => {};
        } catch (err) {
            console.warn("SSE init error:", err);
        }
    }


    async function triggerKillSwitch() {
        if (!confirm("🚨 ยืนยันการสั่ง EMERGENCY KILL SWITCH หรือไม่?\\nระบบจะหยุดการเทรดอัตโนมัติทั้งหมดทันที และส่งคำขอยกเลิกออเดอร์ค้างทั้งหมด!")) return;
        try {
            const res = await fetch("/api/v1/agentic/kill-switch/activate", {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({reason: "Triggered from Web Console Emergency Button", triggered_by: "WEB_CONSOLE"})
            });
            const data = await res.json();
            showToast("🚨 EMERGENCY KILL SWITCH ACTIVATED!");
            appendLog(`🚨 EMERGENCY KILL SWITCH ACTIVATED: ${JSON.stringify(data)}`, "error");
            checkKillSwitchStatus();
        } catch(err) {
            alert("Error activating kill switch: " + err);
        }
    }

    async function resetKillSwitch() {
        if (!confirm("ยืนยันการปลดล็อก Emergency Kill Switch หรือไม่?")) return;
        try {
            const res = await fetch("/api/v1/agentic/kill-switch/reset", {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({authorized_by: "WEB_CONSOLE"})
            });
            const data = await res.json();
            showToast("✅ Emergency Kill Switch Reset!");
            appendLog(`✅ Kill Switch Reset: ${JSON.stringify(data)}`, "success");
            checkKillSwitchStatus();
        } catch(err) {
            alert("Error resetting kill switch: " + err);
        }
    }

    async function checkKillSwitchStatus() {
        try {
            const res = await fetch("/api/v1/agentic/kill-switch/status");
            const data = await res.json();
            const panicBtn = document.getElementById("btnEmergencyPanic");
            const resetBtn = document.getElementById("btnResetKillSwitch");
            const panicIcon = '<svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polygon points="7.86 2 16.14 2 22 7.86 22 16.14 16.14 22 7.86 22 2 16.14 2 7.86 7.86 2"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg>';
            if (data.is_active) {
                panicBtn.innerHTML = `${panicIcon}<span>KILL SWITCH ACTIVE (FROZEN)</span>`;
                panicBtn.style.background = "#991B1B";
                panicBtn.style.border = "2px solid #7F1D1D";
                resetBtn.style.display = "inline-flex";
            } else {
                panicBtn.innerHTML = `${panicIcon}<span>PANIC KILL SWITCH</span>`;
                panicBtn.style.background = "#B91C1C";
                panicBtn.style.border = "1px solid #991B1B";
                resetBtn.style.display = "none";
            }
        } catch(err) {}
    }

    // --------------------------------------------------------------------------
    // Krungsri SSO SBL Real-time Radar & Risk Shield Handlers
    // --------------------------------------------------------------------------
    async function loadSblRealtime() {
        try {
            const res = await fetch("/api/v1/simulation/live/probe/krungsri-sbl/cached");
            const data = await res.json();
            if (data.status === "SUCCESS" && data.data) {
                renderSblData(data.data);
            }
        } catch (e) {
            console.error("Error loading SBL cached:", e);
        }
    }

    async function syncSblOnDemand() {
        const btn = document.getElementById("btnSyncSbl");
        if (btn) {
            btn.disabled = true;
            btn.innerText = "⏳ กำลังดึงข้อมูลจาก Krungsri SBL...";
        }
        try {
            const res = await fetch("/api/v1/simulation/live/probe/krungsri-sbl/sync", { method: "POST" });
            const data = await res.json();
            if (data.success) {
                renderSblData(data);
                showToast("✅ อัปเดตข้อมูล Krungsri SBL Real Time เรียบร้อยแล้ว!");
            } else {
                alert("SBL Sync Error: " + (data.error || "Unknown"));
            }
        } catch (e) {
            alert("SBL Sync Failed: " + e);
        } finally {
            if (btn) {
                btn.disabled = false;
                btn.innerHTML = '<svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polyline points="23 4 23 10 17 10"/><polyline points="1 20 1 14 7 14"/><path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15"/></svg> <span>On-Demand Sync SBL</span>';
            }
        }
    }

    function renderSblData(data) {
        if (!data) return;
        const pp = data.purchasing_power || 0;
        const ppBadge = document.getElementById("sblPpBadge");
        if (ppBadge) ppBadge.innerText = `PP: ฿${pp.toLocaleString('en-US', {minimumFractionDigits: 2})}`;

        const accBadge = document.getElementById("sblAccountBadge");
        if (accBadge) accBadge.innerText = `Acc: ${data.account_no || '302495'} (${data.account_name || 'คุณอารยะ สวัสดิชัย'})`;

        const counts = data.counts || {};
        if (document.getElementById("sblSet50Count")) document.getElementById("sblSet50Count").innerText = `${counts.set50 || 0} หุ้น`;
        if (document.getElementById("sblSet100Count")) document.getElementById("sblSet100Count").innerText = `${counts.set100 || 0} หุ้น`;
        if (document.getElementById("sblNewSecCount")) document.getElementById("sblNewSecCount").innerText = `${counts.newsec || 0} หุ้น`;
        if (document.getElementById("sblXdCount")) document.getElementById("sblXdCount").innerText = `${counts.xd_xr_risks || 0} หุ้นเสี่ยง`;

        const listEl = document.getElementById("sblBlockedSymbolsList");
        if (listEl && data.xd_xr_inventory) {
            listEl.innerHTML = "";
            data.xd_xr_inventory.forEach(item => {
                const badge = document.createElement("span");
                badge.style.cssText = "background: #FFFFFF; border: 1px solid #FCA5A5; color: #B91C1C; padding: 4px 10px; border-radius: 6px; font-weight: 700; font-family: 'JetBrains Mono', monospace; font-size: 11.5px;";
                badge.innerHTML = `⛔ ${item.symbol} <span style="font-weight: 400; opacity: 0.85;">(${item.type} ${item.book_date})</span>`;
                listEl.appendChild(badge);
            });
        }

        const updatedEl = document.getElementById("sblLastUpdated");
        if (updatedEl && data.timestamp) {
            const dt = new Date(data.timestamp);
            updatedEl.innerText = `Last Updated: ${dt.toLocaleString('th-TH')}`;
        }
    }

    async function checkSymbolSblRisk() {
        const input = document.getElementById("sblAuditSymbolInput");
        const badge = document.getElementById("sblAuditResultBadge");
        if (!input || !badge) return;
        const sym = (input.value || "").trim().toUpperCase();
        if (!sym) return;

        badge.innerHTML = "⏳ ตรวจสอบ...";
        badge.style.color = "#57534E";

        try {
            const res = await fetch(`/api/v1/simulation/live/probe/krungsri-sbl/check-risk?symbol=${sym}`);
            const data = await res.json();
            const r = data.risk_info;
            if (r.is_blocked) {
                badge.innerHTML = `<span style="color: #B91C1C; background: #FEE2E2; padding: 4px 10px; border-radius: 6px; border: 1px solid #FECACA;">${r.badge}: ${r.reason}</span>`;
            } else {
                badge.innerHTML = `<span style="color: #166534; background: #DCFCE7; padding: 4px 10px; border-radius: 6px; border: 1px solid #BBF7D0;">${r.badge}: ${r.reason}</span>`;
            }
        } catch (e) {
            badge.innerHTML = `<span style="color: #92400E;">Error: ${e}</span>`;
        }
    }

    // --------------------------------------------------------------------------
    // Pillar × Broker Feature Matrix + Component Toggles (2026-10-10)
    // --------------------------------------------------------------------------
    async function loadControlPanel() {
        await Promise.all([loadFeatureMatrix(), loadComponents()]);
    }

    async function loadFeatureMatrix() {
        const head = document.getElementById('featureMatrixHead');
        const body = document.getElementById('featureMatrixBody');
        if (!head || !body) return;
        try {
            const res = await fetch(`${API_BASE}/admin/feature-matrix`);
            if (!res.ok) throw new Error(`HTTP ${res.status}`);
            const data = await res.json();
            const brokers = data.brokers || [];
            const meta = data.status_meta || {};

            let htr = '<tr><th style="text-align:left; padding:8px 10px; color:var(--text-secondary); border-bottom:1px solid var(--border-color);">Pillar</th>';
            brokers.forEach(b => {
                const dim = b.in_use ? '' : 'opacity:0.5;';
                htr += `<th style="text-align:center; padding:8px 10px; color:var(--text-secondary); border-bottom:1px solid var(--border-color); ${dim}">${b.name}</th>`;
            });
            head.innerHTML = htr + '</tr>';

            body.innerHTML = '';
            (data.pillars || []).forEach(p => {
                let row = `<td style="padding:8px 10px; border-bottom:1px solid var(--border-color); vertical-align:top;">
                    <div style="font-weight:700; color:var(--text-primary);">${p.pillar} · ${p.name}</div>
                    <div style="font-size:10.5px; color:var(--text-muted);">${p.notes || ''}</div>
                </td>`;
                brokers.forEach(b => {
                    const status = (p.cells && p.cells[b.key]) || 'na';
                    const m = meta[status] || { icon: '❔', label: status, color: '#57534E' };
                    row += `<td style="text-align:center; padding:8px 10px; border-bottom:1px solid var(--border-color);">
                        <span title="${m.label}" style="color:${m.color}; font-weight:700; font-size:14px;">${m.icon}</span>
                        <div style="font-size:9.5px; color:var(--text-muted);">${m.label}</div>
                    </td>`;
                });
                const tr = document.createElement('tr');
                tr.innerHTML = row;
                body.appendChild(tr);
            });
            cockpitHealthState.featureMatrixOk = true;
            cockpitHealthState.featureMatrixErr = null;
            updateCockpitReadinessUI();
        } catch (e) {
            body.innerHTML = `<tr><td style="color:#B91C1C; padding:8px;">Feature matrix error: ${e.message}</td></tr>`;
            cockpitHealthState.featureMatrixOk = false;
            cockpitHealthState.featureMatrixErr = e.message;
            updateCockpitReadinessUI();
        }
    }

    async function loadComponents() {
        const wrap = document.getElementById('componentToggles');
        if (!wrap) return;
        try {
            const res = await fetch(`${API_BASE}/admin/components`);
            if (!res.ok) throw new Error(`HTTP ${res.status}`);
            const data = await res.json();

            const modeBadge = document.getElementById('tradingModeBadge');
            if (modeBadge) {
                const mode = String(data.trading_mode || '?').toUpperCase();
                modeBadge.textContent = `MODE: ${mode}`;
                modeBadge.className = mode === 'LIVE' ? 'badge badge-red' : 'badge badge-blue';
                modeBadge.title = data.trading_mode_note || '';
            }

            const groupLabels = {};
            (data.groups || []).forEach(g => { groupLabels[g.key] = g.label; });

            wrap.innerHTML = '';
            (data.components || []).forEach(c => {
                const enabled = !!c.enabled;
                const card = document.createElement('div');
                card.style.cssText = 'background: var(--bg-secondary); border:1px solid var(--border-color); border-radius:10px; padding:12px 14px;';
                const badgeClass = c.restart_required ? 'badge-amber' : 'badge-green';
                const badgeText = c.restart_required ? 'ต้อง Reload' : 'มีผลทันที';
                const envKey = c.env_key || c.key || '';
                const desc = c.description || '';
                const grp = (c.group && (groupLabels[c.group] || c.group)) || '';
                card.innerHTML = `
                    <div style="display:flex; justify-content:space-between; align-items:center; gap:10px;">
                        <div>
                            <div style="font-size:13px; font-weight:700; color:var(--text-primary);">${c.label || c.key || ''}</div>
                            ${envKey ? `<div style="font-size:10.5px; color:var(--text-muted); font-family:'JetBrains Mono',monospace;">${envKey}</div>` : ''}
                        </div>
                        <input type="checkbox" ${enabled ? 'checked' : ''}
                            onchange="toggleComponent('${c.key || ''}', this.checked, this)"
                            title="${enabled ? 'ON' : 'OFF'}"
                            style="width:20px; height:20px; accent-color:#1B4332; cursor:pointer; flex:0 0 auto;">
                    </div>
                    ${desc ? `<div style="font-size:11px; color:var(--text-secondary); margin-top:8px;">${desc}</div>` : ''}
                    <div style="margin-top:8px; display:flex; gap:6px; flex-wrap:wrap;">
                        <span class="badge ${badgeClass}" style="font-size:10px;">${badgeText}</span>
                        ${grp ? `<span class="badge" style="font-size:10px;">${grp}</span>` : ''}
                    </div>`;
                wrap.appendChild(card);
            });
            cockpitHealthState.componentsOk = true;
            cockpitHealthState.componentsErr = null;
            updateCockpitReadinessUI();
        } catch (e) {
            wrap.innerHTML = `<div style="color:#B91C1C; font-size:12px;">Component load error: ${e.message}</div>`;
            cockpitHealthState.componentsOk = false;
            cockpitHealthState.componentsErr = e.message;
            updateCockpitReadinessUI();
        }
    }

    async function toggleComponent(key, enabled, el) {
        if (el) el.disabled = true;
        try {
            const res = await fetch(`${API_BASE}/admin/components/${key}`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ enabled: !!enabled })
            });
            const data = await res.json();
            if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
            showToast(data.message || 'อัปเดตเรียบร้อย');
            appendLog(`[Component] ${data.env_written} (restart_required=${data.restart_required})`, 'success');
            await loadComponents();
        } catch (e) {
            if (el) el.checked = !enabled;  // revert on failure
            showToast(`❌ ${e.message}`);
            appendLog(`Component toggle failed: ${e.message}`, 'error');
        } finally {
            if (el) el.disabled = false;
        }
    }

    function reloadGateway() {
        if (!confirm('🔄 ยืนยันการ Reload Gateway หรือไม่?\n\nโปรเซส uvicorn จะถูก re-exec (os.execv) — คำสั่งจะถูกตัดชั่วครู่ แล้วหน้าเว็บ reconnect เองใน 1-3 วินาที')) return;
        const btn = document.getElementById('btnReloadGateway');
        const reloadBtnHtml = '<svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polyline points="23 4 23 10 17 10"/><polyline points="1 20 1 14 7 14"/><path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15"/></svg> <span>Reload</span>';
        if (btn) { btn.disabled = true; btn.innerHTML = '<span class="btn-spinner" style="border-color: rgba(27,67,50,0.25); border-top-color: #1B4332;"></span> Reloading…'; }
        appendLog('🔄 Reloading gateway process (os.execv)…', 'warn');
        fetch(`${API_BASE}/admin/reload`, { method: 'POST' })
            .then(r => r.json())
            .then(d => {
                showToast(d.message || 'กำลัง reload…');
                appendLog(`Reload scheduled: ${d.command}`, 'warn');
                let tries = 0;
                const iv = setInterval(async () => {
                    tries += 1;
                    try {
                        const h = await fetch('/health', { cache: 'no-store' });
                        if (h.ok) {
                            clearInterval(iv);
                            appendLog('✅ Gateway back online — reloading page', 'success');
                            setTimeout(() => location.reload(), 400);
                        }
                    } catch (e) { /* gateway still restarting */ }
                    if (tries > 40) {
                        clearInterval(iv);
                        appendLog('⚠️ Gateway ไม่กลับมาภายใน ~20 วินาที', 'error');
                        if (btn) { btn.disabled = false; btn.innerHTML = reloadBtnHtml; }
                    }
                }, 500);
            })
            .catch(e => {
                showToast(`Reload error: ${e.message}`);
                appendLog(`Reload error: ${e.message}`, 'error');
                if (btn) { btn.disabled = false; btn.innerHTML = reloadBtnHtml; }
            });
    }

    // --------------------------------------------------------------------------
    // Initial Load
    // --------------------------------------------------------------------------
    checkUnifiedHealth();
    loadControlPanel();
    loadOrdersHistory();
    initSSE();
    checkKillSwitchStatus();
    loadSblRealtime();

    // High frequency health refresh
    setInterval(() => {
        checkUnifiedHealth();
        checkKillSwitchStatus();
    }, 3000);
</script>
</body>
</html>
"""
