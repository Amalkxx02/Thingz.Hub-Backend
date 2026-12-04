import logging
import httpx

from app.common.utils import Email
from app.core.config import settings

logger = logging.getLogger(__name__)

BREVO_EMAIL_URL = "https://api.brevo.com/v3/smtp/email"


async def send_mail(subject: str, html_content: str, email: Email, name: str) -> bool:
    """Send a transactional email via the Brevo v3 API."""
    payload = {
        "sender": {
            "name": settings.EMAIL_FROM_NAME,
            "email": settings.EMAIL_FROM_ADDRESS,
        },
        "to": [{"email": str(email), "name": name}],
        "subject": subject,
        "htmlContent": html_content,
    }
    headers = {
        "accept": "application/json",
        "content-type": "application/json",
        "api-key": settings.EMAIL_API_KEY,
    }

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(BREVO_EMAIL_URL, json=payload, headers=headers)
            response.raise_for_status()
        return True
    except httpx.HTTPError as exc:
        logger.error("Failed to send email to %s: %s", email, exc)
        return False
