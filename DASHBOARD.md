# Manual-trading dashboard

Open it from phone or laptop at `/journal`. Password-protected, HTTPS. The server cannot trade or control anything.

| Tab | What it shows |
|---|---|
| Dashboard | Candle charts (7 layouts, 1m to D, EMA / RSI, your entries, SL and TP), watchlist, market pulse, open positions, stat cards with rule meters, open and closed trades of both accounts |
| Journal | The uploaded trade history, calendar, charts and notes |
| Payout | Statement: profit x share (80 %) - Rise fee (3.5 %) - withdrawal fee ($10), all editable; next payout date and available profit on top, firm rules (checked 4 Dec 2026), history |
| Calculator | Trade planner: lot size for a chosen risk, target / stop result, 1R-3R prices, today's daily-loss room |
| Rules | FundedNext 15K, FTMO 100K Standard, FTMO 100K Swing and FundingPips 100K 2-Step side by side (checked 4 Dec 2026). The last three are also selectable in Payout and Calculator as plans, without live data. The top bar stays in place when scrolling |

## Live data (desktop widgets)
1. Open both MT5 terminals and log in.
2. Run `start_mt5_widgets_two.bat` (FundedNext + FTMO). `--publish` sends each account to the website every 3 s.

The widgets only read from MT5; they never log in, send, change or close orders. They use `DASHBOARD_URL` and
`DASHBOARD_PUSH_TOKEN`. The footer shows `web ✓`, or `web ✕` with the reason. A card turns to "Not updating" after 20 s.
Every 30 s they also send price candles (up to 6 markets, 300 per timeframe, `copy_rates_from_pos`) to
`/api/bars`; a market MT5 does not already provide is skipped. The server keeps live data and candles in memory only. Each widget also saves `state/live/<name>.json` on the PC.

## Live data without widget windows
`start_mt5_feed.bat` runs the same read-only reader hidden (`tools/mt5_feed.py`, one process per terminal).
`install_mt5_feed.bat` also starts it with Windows; `stop_mt5_feed.bat` stops it; `uninstall_mt5_feed.bat` removes it.
Status is in `logs/mt5_feed_<name>.log` (`reading account ... | web ✓`). Close the widgets when using it. The feed has
no on-screen alerts. The PC and both MT5 terminals must be on. No EA is installed in MT5.

## Start button
Run `install_start_button.bat` once on the PC. The Start button on the website then opens a `goldfeed://` link that runs
`start_mt5_feed.bat` (read-only data feed, no trading). The browser asks before opening it. It cannot work from a phone.
Remove: `uninstall_start_button.bat`. The button shows "Data on" while live data is arriving.

## Charts, payout, calculator
- Each chart zooms and scrolls on its own; the Sync and Time buttons link them again.
- Click a drawing to select it: drag to move, drag an end to reshape, recolour, Delete key or right click (Edit tool on touch).
- HD candles by default; colours per market or for all charts; profit text on trade arrows is off until switched on.
- Drawing tools (level, trend line, box, Fib, measure), EMA 9/21/50, SMA 200, Bollinger, RSI / MACD / Stochastic / ATR,
  candle style and colours. Drawings and choices are saved in that browser only.
- Payout shows the next payout date, available profit and what would arrive first. The slider ends at the available profit.
- `$ USD / ₹ INR` shows amounts in rupees at the market rate from open.er-api.com (or your own rate under Payout >
  Fees & options). Input boxes and rule texts stay in dollars. A bank or Rise rate is usually lower than the market rate.

## Ask Claude (MCP)
`.mcp.json` registers `trading-dashboard` (`mcp_server/dashboard_mcp.py`): read-only tools for live accounts, closed
trades, journal, payouts, `payout_estimate` and `trade_plan`, from files on this PC (live while the widgets run). The old VPS bot server is no longer registered.

## Payout data
`data/dashboard/journal_src/payouts.json` (git-ignored) holds the account terms and payout history. It is a snapshot
with a "checked" date, uploaded by `tools/push_journal.py`. Firm fee rules are written in the page; re-check them.

```
This PC                                  Oracle Cloud VM                          You
 tools/push_journal.py   ──HTTPS push──▶  dashboard/cloud_app.py + Caddy   ◀───  browser (PC and phone)
 run by hand after new trades             stores trades, charts and notes
```

The bot dashboard (live status, charts, Start / Pause / Stop, account switch) and the `/crypto` airdrop page are
**no longer served**. Their PC-side code (`dashboard/publisher.py`, `dashboard/data.py`, `dashboard/index.html`) is
still in the repo. A publisher left running gets "404 not found" and affects nothing else.

## What the page shows
Stat tiles, running net P/L, a calendar, filters (account, win / loss, side), the trade table, a chart pop-up and a
notes form per trade.

## Notes
- Saved on the server, so phone and PC show the same notes. The page says "Saved" only after the server confirms.
- Only the fields you changed are sent, so editing different fields on two devices keeps both.
- **Back up notes** downloads them as a file; **Restore notes** uploads such a file (tickets not in the journal are
  skipped, empty fields do not erase anything).
- Uploading new trades never changes or deletes notes.

## Updating the trades
While the feed runs, the server adds each newly closed trade to the journal by itself (not for demo or trial
accounts). Those trades have no chart screenshot; stop and target are filled only if the server saw the position
open. A later upload keeps them. Screenshots and payout history still need the upload below.

Source folder on the PC (git-ignored): `data/dashboard/journal_src/`
- `final.json` trades, `charts\*.png` chart images
- `about.json` the "checked" date and the lines under "What to know about this data"

```powershell
venv\Scripts\python tools\push_journal.py --dry-run   # counts and size only
venv\Scripts\python tools\push_journal.py             # upload
```
It uses `DASHBOARD_URL` and `DASHBOARD_PUSH_TOKEN` from `.env` or `.env.dashboard`. Account ids are not uploaded.
Needs Pillow in the venv. Limits: 8 MiB gzipped, 16 MiB unpacked.

The desktop widget (`tools/mt5_widget.py`) has an **Open journal** button.

## Server files
In `DASHBOARD_DATA_DIR` (`/opt/trader-dashboard/data/dashboard`): `journal.json`, `journal_notes.json`.
If `journal_notes.json` is ever unreadable the page shows an error and the server leaves the file untouched; repair or
move it by hand.

## Update the running server (container `trader-dashboard`)
Copy only the two changed files, then restart only that container. Do **not** re-run `dashboard_setup_docker.sh` for an
update: it recreates the container and prints the password and token.
```bash
sudo cp /opt/trader-dashboard/dashboard/cloud_app.py ~/cloud_app.py.bak     # backup first
sudo cp ~/new/cloud_app.py ~/new/journal.html /opt/trader-dashboard/dashboard/
sudo docker restart trader-dashboard
```

## First-time setup
`deploy/dashboard_setup_docker.sh` (VM whose ports 80/443 are served by a Caddy container) or
`deploy/dashboard_setup.sh` (empty VM). Copy `dashboard/` and the script to the VM and run it.

## Safety
- Viewing and saving notes need the login; uploading trades needs the secret token.
- Notes are accepted only as JSON from the journal's own address, so other websites cannot post them.
- Trades, charts and notes are never committed (`data/dashboard/` is git-ignored).
