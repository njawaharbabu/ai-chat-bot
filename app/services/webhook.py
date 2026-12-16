"""Optional webhook dispatcher for pushing escalated cases to the client's Professional Workbench."""

import hashlib
import hmac
import json
import logging
from typing import Any, Dict

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)


async def dispatch_workbench_webhook(settings: Settings, payload: Dict[str, Any]) -> bool:
    """Send an HMAC-signed JSON payload to CLIENT_WEBHOOK_URL if configured."""
    if not settings.client_webhook_url:
        return False

    body = json.dumps(payload, default=str).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if settings.client_webhook_secret:
        sig = hmac.new(settings.client_webhook_secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
        headers["X-NRI-Desk-Signature"] = sig

    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(settings.client_webhook_url, content=body, headers=headers)
            resp.raise_for_status()
        return True
    except Exception as exc:
        logger.warning("Failed to dispatch workbench webhook: %s", exc)
        return False
