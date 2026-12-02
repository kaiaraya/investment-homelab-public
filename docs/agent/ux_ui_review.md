# InvestmentHomelab & Trading Runbook — UX/UI Review Profile

Project-specific extension loaded by the global `ux-ui-review` skill (`~/.gemini/config/skills/ux-ui-review/SKILL.md`).

## In-Scope UI Surfaces
Activate the `ux-ui-review` gate whenever a task creates or modifies:
- LINE MiniApp (`app/miniapp/static/*`)
- LINE OA Rich Menu (`app/services/line_cli/rich_menu.py`)
- LINE Flex Cards (`app/services/line_cli/cards.py`, `app/services/line_service.py`, `trading-runbook/ops/*_cron.py`)
- Homelab Web Console (`app/console.py`)
- Trading Runbook Site (`ops/site/*.html`, `ops/console/static/*.html`, `weekly/index.html`, `latest_dashboard.html`)

## Project Capture Command
Run the repo's mocked-API multi-viewport Playwright audit capture into the current conversation's scratch directory (never commit screenshots into git):

```bash
.venv/bin/python scripts/ux_ui_audit_capture.py \
  --out <artifact_dir>/scratch/ux_audit \
  --runbook-dir <runbook_html_dir>
```

Captures:
- LINE OA Rich Menu (`2500×1686`, 2 tabs: Main & More)
- LINE MiniApp mobile (`390×844`) across tabs, Inbox drawer, TH/EN switch, EOD ranges, and Schedule day types
- Homelab Web Console (`/console`, `1440×900`)
- Trading Runbook HTML pages (mobile + desktop)

## Project-Specific Rubric Extensions
Pass these rules to the independent `ux-ui-reviewer` subagent on top of the global Universal 6-Point Rubric:
1. **Theme Fidelity (Warm Ivory & Forest)**:
   - Canvas `#F7F5F0`, elevated cards `#FFFFFF`, subtle tracks `#EFECE6`, borders `#E6E2D8`.
   - Forest brand `#1B4332` strictly separated from semantic Gain `#15803D` / Loss `#B91C1C` / Warn `#B45309`.
   - Zero leftover dark legacy hexes: `#06090e`, `#0d131f`, `#0f172a`, `#070c16`, `#38bdf8`.
2. **Iconography & Visual Craft**:
   - Consistent minimalist SVG icons matching the Warm Ivory & Forest theme (no mismatched raw emojis in Rich Menu or primary chrome).
3. **Natural Thai & English Copy**:
   - Concise Thai financial-app phrasing free of robotic AI explanations or dev jargon; complete English switch parity with zero untranslated placeholder keys.
4. **Functional State Clarity**:
   - Schedule strictly separates Trading Day vs Saturday vs Sunday vs SET Market Holiday without mixing jobs.
   - `tabular-nums` on all financial figures.

## Hard Gate
Never deploy Rich Menu to LINE OA, restart production Gateway for final handoff, or mark Trello cards `Completed` until the Reviewer subagent issues `Verdict: APPROVED`.
