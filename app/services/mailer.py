"""Send one-time codes. Three providers: `console` (logs, for development), `resend`, `smtp`."""

import logging
from email.message import EmailMessage

import httpx

from app.config import settings

log = logging.getLogger("bowenai.mail")

_TEXT = {
    "verify": ("Confirm your email", "Use this code to confirm your email address"),
    "reset": ("Reset your password", "Use this code to reset your password"),
}


class MailError(RuntimeError):
    pass


def compose(name: str, code: str, purpose: str) -> tuple[str, str]:
    subject_tail, intro = _TEXT[purpose]
    subject = f"{settings.APP_NAME}: {subject_tail}"
    body = (
        f"Hello {name},\n\n{intro}:\n\n    {code}\n\n"
        f"The code expires in {settings.OTP_MINUTES} minutes. If you did not ask for it, ignore this email; "
        f"nobody can use it without your password.\n\n{settings.APP_NAME}\n{settings.DISCLAIMER}\n"
    )
    return subject, body


async def send_code(to: str, name: str, code: str, purpose: str) -> None:
    subject, body = compose(name, code, purpose)
    provider = settings.MAIL_PROVIDER
    if provider == "console":
        log.warning("[mail:console] to=%s subject=%r code=%s", to, subject, code)
        return
    try:
        if provider == "resend":
            async with httpx.AsyncClient(timeout=15) as client:
                r = await client.post(
                    "https://api.resend.com/emails",
                    headers={"Authorization": f"Bearer {settings.RESEND_API_KEY}"},
                    json={"from": settings.MAIL_FROM, "to": [to], "subject": subject, "text": body},
                )
                r.raise_for_status()
        else:
            import aiosmtplib

            msg = EmailMessage()
            msg["From"], msg["To"], msg["Subject"] = settings.MAIL_FROM, to, subject
            msg.set_content(body)
            await aiosmtplib.send(
                msg, hostname=settings.SMTP_HOST, port=settings.SMTP_PORT, start_tls=settings.SMTP_PORT != 465,
                use_tls=settings.SMTP_PORT == 465, username=settings.SMTP_USER or None,
                password=settings.SMTP_PASSWORD or None, timeout=15,
            )
    except Exception as exc:
        log.error("sending email failed: %s", type(exc).__name__)
        raise MailError("Could not send the email") from exc
