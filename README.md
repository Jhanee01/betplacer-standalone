# BetPlacer Standalone

A Windows desktop app that turns messages from a Telegram channel into actions on a website,
without anyone at the keyboard. It listens to a channel, parses each new signal, carries it out
in a real browser session (Playwright), and reports back. If an action fails, you get a push
notification on your phone.

The current integrations are two Hungarian online sportsbooks, so here a "signal" is a betting tip.
The rest of the app (the listener, parser, browser engine, notifications, remote control and
self-updater) doesn't depend on that.

> 🇭🇺 The Hungarian user guide is in [README.hu.md](README.hu.md).

## How it works

```mermaid
flowchart LR
    TG[Telegram channel] -->|Telethon| W[telegram_watcher]
    W --> P[tip_parser<br/>structured signal]
    P --> E[engine per site<br/>Playwright browser]
    E -->|OK / FAIL| UI[desktop dashboard<br/>PySide6]
    E -->|failure| N[notifier<br/>own Telegram bot → phone push]
    UI --- R[remote<br/>FastAPI · live log + restart]
    E --> S[account_sync<br/>daily reconciliation]
```

1. **Listen.** A Telegram user session (Telethon) watches the configured channel.
2. **Parse.** `tip_parser` turns the free-text message into a structured signal.
3. **Act.** A per-site engine logs in once, keeps the browser session alive, finds the event and
   submits the action.
4. **Report.** Results appear in the dashboard with a colour-coded log. Failures go to your own
   Telegram bot, so they show up as push notifications.
5. **Reconcile.** Every morning `account_sync` compares the app's own log of placed actions with
   the account history on the site, then sends a summary that flags any mismatch.

## Features

- **No-code setup.** `install.bat` installs Python 3.13 if needed (no admin rights) and the
  Chromium browser. A 5-step wizard handles the Telegram login, site credentials, alert bot and
  default amount.
- **Desktop dashboard (PySide6):** status, balances, open items, history, and a separate amount
  for each strategy and each site.
- **Push alerts on failure** through a bot you create yourself. Telegram doesn't push your own
  Saved Messages to your phone, but it does push messages from a bot.
- **Remote control from your phone:** a mobile web page with a live log and a Restart button,
  served over a private Tailscale network and protected by a generated token. Requests from
  the local network are rejected, even with a valid token.
- **Encrypted credentials.** Passwords, tokens, and login sessions are encrypted on disk with
  Windows DPAPI.
- **Stays awake.** While it runs, the app keeps Windows from sleeping
  (`SetThreadExecutionState`). The display can still turn off.
- **Self-updating** from GitHub Releases. The Update button downloads the new version and swaps
  it in, keeping user data.
- **Manual Vegas sign-in when a human check is required.** If the site asks for a Cloudflare check,
  the app doesn't try to pass it. It opens the sign-in page in a separate Chrome window, puts
  the password on the clipboard for 10 minutes, and disconnects from the browser until you have
  signed in. The check fails while an automation tool is attached, so this is the only way it
  passes. The app notices the sign-in by itself, closes the window and carries on. If Vegas logs
  you out between tips, the app tries to sign back in and messages you on Telegram within
  minutes when it needs you.
- **Keeps the Vegas session alive.** Vegas asks once an hour whether you want to continue and
  logs out anyone who doesn't answer within 30 seconds. The app confirms that one dialog, and it
  mutes the sound of its own Vegas window.
- **Dry-run mode** (`--dry-run`) runs the whole pipeline without submitting anything.

## Quick start

Requires Windows 10/11.

```bat
install.bat          :: one-time: Python, packages, Chromium (~5–15 min)
run.bat              :: start the app; the setup wizard opens on first run
```

Command-line options:

```bash
python main.py               # GUI (same as run.bat)
python main.py --stake 1000  # override the amount for this run
python main.py --dry-run     # test mode, submits nothing
python main.py --setup       # re-run the setup wizard
python main.py --no-gui      # console only
```

Optional `.env` settings for remote control:

```
RIM_REMOTE_PORT=8765       # preferred port (moves to the next free one if taken)
RIM_REMOTE_ENABLED=false   # turn remote control off
RIM_REMOTE_TOKEN=...       # access token (generated on first run)
RIM_REMOTE_LAN=1           # also accept the local network (plain HTTP, not recommended)
```

## Project layout

```
main.py / launcher.py   entry points
gui.py, main_view.py    desktop UI (PySide6 + qt-material)
setup_wizard.py         first-run wizard
telegram_watcher.py     channel listener (Telethon)
tip_parser.py           message → structured signal
betplacer_core.py       run loop, sleep prevention, orchestration
bet_engine.py           site engine #1 (Playwright)
vegas_engine.py         site engine #2 (Playwright)
account_sync.py         daily reconciliation report
stake_store.py          amount per strategy and site
dashboard_state.py      state shared between the core and the UI
notifier.py             alert bot
titoktar.py             encrypts credentials and sessions on disk (DPAPI)
remote/                 FastAPI server + mobile page
updater.py              GitHub Releases self-updater
```

## Stack

Python · Playwright · Telethon · PySide6 · FastAPI/uvicorn · Tailscale · GitHub Releases

## Security

Credentials in `.env`, the Telegram session (`telegram_session.dat`), and the saved Vegas session
are encrypted with Windows DPAPI. The key belongs to the signed-in Windows user, so a copied
folder or backup is unreadable on another machine or account. Older plaintext files are converted
on the first start. After moving to a new machine, the setup wizard asks for the details again.

Screenshots, console logs, and the Vegas Chrome profile are not encrypted. Their folders are
limited to the current Windows user, administrators, and the system.

DPAPI does not protect against software running under your own Windows account. Malware there can
read whatever the app can read.

All of these files are git-ignored, and release packages contain only files tracked in git.
