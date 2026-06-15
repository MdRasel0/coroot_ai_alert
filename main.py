"""
Coroot -> Claude -> Slack + Telegram alert bridge.

Coroot fires a webhook on incidents. This service:
  1. Receives the incident payload.
  2. On WARNING/CRITICAL, asks Claude for a likely root cause + first remediation steps.
  3. Posts an enriched message to Slack and Telegram.
  4. On OK (incident resolved), posts a short "recovered" notice (no LLM call).

All config is via environment variables (see README.md).
"""

import os
import logging
import httpx
from fastapi import FastAPI, Request, HTTPException

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("coroot-bridge")

# ---- Config ---------------------------------------------------------------
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-4-6")
ANTHROPIC_VERSION = os.environ.get("ANTHROPIC_VERSION", "2023-06-01")

SLACK_WEBHOOK_URL = os.environ.get("SLACK_WEBHOOK_URL", "")  # incoming webhook URL
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

# Optional shared secret so only Coroot can call us (set the same value as an
# HTTP header in the Coroot webhook integration).
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "")

ENABLE_AI = bool(ANTHROPIC_API_KEY) and os.environ.get("ENABLE_AI", "true").lower() == "true"

app = FastAPI(title="coroot-alert-bridge")

STATUS_EMOJI = {"CRITICAL": "🔴", "WARNING": "🟠", "OK": "🟢"}


# ---- Claude ---------------------------------------------------------------
async def get_resolution_suggestion(client: httpx.AsyncClient, app_id: str,
                                     status: str, details: str) -> str:
    if not ENABLE_AI:
        return ""
    prompt = (
        "You are a senior SRE assisting an on-call DevOps engineer. A monitoring "
        "system (Coroot) just reported a problem. Give a concise, practical response "
        "with: (1) the 1-3 most likely causes, and (2) the concrete first commands or "
        "checks to run. Assume a Kubernetes environment. Keep it under 140 words, no "
        "preamble, plain text suitable for a chat message.\n\n"
        f"Service: {app_id}\nSeverity: {status}\nReported checks: {details}"
    )
    try:
        resp = await client.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": ANTHROPIC_API_KEY,
                "anthropic-version": ANTHROPIC_VERSION,
                "content-type": "application/json",
            },
            json={
                "model": CLAUDE_MODEL,
                "max_tokens": 400,
                "messages": [{"role": "user", "content": prompt}],
            },
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
        return "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text").strip()
    except Exception as e:  # never let the LLM step block the alert
        log.warning("Claude call failed: %s", e)
        return ""


# ---- Notifiers ------------------------------------------------------------
async def send_slack(client: httpx.AsyncClient, text: str) -> None:
    if not SLACK_WEBHOOK_URL:
        return
    try:
        r = await client.post(SLACK_WEBHOOK_URL, json={"text": text}, timeout=15)
        r.raise_for_status()
    except Exception as e:
        log.error("Slack send failed: %s", e)


async def send_telegram(client: httpx.AsyncClient, text: str) -> None:
    if not (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID):
        return
    try:
        r = await client.post(
            f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
            json={"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML",
                  "disable_web_page_preview": True},
            timeout=15,
        )
        r.raise_for_status()
    except Exception as e:
        log.error("Telegram send failed: %s", e)


# ---- Routes ---------------------------------------------------------------
@app.get("/healthz")
async def healthz():
    return {"ok": True, "ai": ENABLE_AI, "slack": bool(SLACK_WEBHOOK_URL),
            "telegram": bool(TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID)}


@app.post("/coroot/webhook")
async def coroot_webhook(request: Request):
    if WEBHOOK_SECRET and request.headers.get("x-webhook-secret") != WEBHOOK_SECRET:
        raise HTTPException(status_code=401, detail="bad secret")

    payload = await request.json()
    status = str(payload.get("status", "")).upper()
    app_id = payload.get("application", "unknown")
    details = payload.get("details", "") or "(no details provided)"
    url = payload.get("url", "")
    emoji = STATUS_EMOJI.get(status, "⚪")

    log.info("incident received: %s %s", status, app_id)

    if status == "OK":
        text = f"{emoji} <b>RESOLVED</b>\nService: <code>{app_id}</code>"
        if url:
            text += f"\n{url}"
    else:
        header = f"{emoji} <b>{status}</b>\nService: <code>{app_id}</code>\nChecks: {details}"
        async with httpx.AsyncClient() as client:
            suggestion = await get_resolution_suggestion(client, app_id, status, details)
        text = header
        if suggestion:
            text += f"\n\n💡 <b>Suggested resolution</b>\n{suggestion}"
        if url:
            text += f"\n\n🔗 {url}"

    async with httpx.AsyncClient() as client:
        await send_slack(client, _strip_html(text))   # Slack incoming webhooks use plain/mrkdwn
        await send_telegram(client, text)

    return {"delivered": True}


def _strip_html(s: str) -> str:
    """Telegram uses HTML parse_mode; Slack incoming webhooks don't. Convert the
    few tags we use into Slack-friendly text."""
    return (s.replace("<b>", "*").replace("</b>", "*")
             .replace("<code>", "`").replace("</code>", "`"))
