"""SMTP email sender for FacykeOS notifications."""
from __future__ import annotations

import logging
import os
import smtplib
import ssl
import uuid
from datetime import datetime, timezone, timedelta
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email import encoders

logger = logging.getLogger("claudeos.notifications.email")


def _ics_text_line(name: str, value: str) -> str:
    """Serialize a TEXT property with escaping and folding per RFC 5545."""
    value = (value.replace("\\", "\\\\")
             .replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\n")
             .replace(";", "\\;").replace(",", "\\,"))
    folded = []
    octets = 0
    for char in f"{name}:{value}":
        size = len(char.encode("utf-8"))
        if octets + size > 75:
            folded.append("\r\n ")
            octets = 1  # The continuation space counts toward the line limit.
        folded.append(char)
        octets += size
    return "".join(folded)


def _build_ics(summary: str, description: str, dtstart: datetime) -> str:
    """Build an iCalendar (.ics) string for a 30-minute event."""
    dtend = dtstart + timedelta(minutes=30)
    fmt = "%Y%m%dT%H%M%SZ"
    now = datetime.now(timezone.utc)
    uid = f"{uuid.uuid4()}@facykeos"
    summary_line = _ics_text_line("SUMMARY", summary)
    description_line = _ics_text_line("DESCRIPTION", description)
    alarm_description_line = _ics_text_line("DESCRIPTION", summary)
    return (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//FacykeOS//Reminder//EN\r\n"
        "METHOD:REQUEST\r\n"
        "BEGIN:VEVENT\r\n"
        f"UID:{uid}\r\n"
        f"DTSTAMP:{now.strftime(fmt)}\r\n"
        f"DTSTART:{dtstart.strftime(fmt)}\r\n"
        f"DTEND:{dtend.strftime(fmt)}\r\n"
        f"{summary_line}\r\n"
        f"{description_line}\r\n"
        "STATUS:CONFIRMED\r\n"
        "BEGIN:VALARM\r\n"
        "TRIGGER:-PT10M\r\n"
        "ACTION:DISPLAY\r\n"
        f"{alarm_description_line}\r\n"
        "END:VALARM\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )


def send_reminder(
    to: str,
    subject: str,
    body: str,
    smtp_host: str,
    smtp_port: int,
    smtp_user: str,
    smtp_password: str,
    event_time: datetime | None = None,
) -> None:
    """Send a reminder email with optional .ics calendar attachment.

    The sender is SMTP_FROM when set (needed for providers such as Resend, where the SMTP user is
    not an address), otherwise the SMTP user, as before."""
    sender = os.environ.get("SMTP_FROM", "").strip() or smtp_user
    msg = MIMEMultipart("mixed")
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = to
    msg.attach(MIMEText(body, "plain", "utf-8"))

    # Attach .ics if event_time provided
    if event_time:
        ics_content = _build_ics(
            summary=subject.replace("FacykeOS Reminder: ", ""),
            description=body,
            dtstart=event_time,
        )
        ics_part = MIMEBase("text", "calendar", method="REQUEST", name="reminder.ics")
        ics_part.set_payload(ics_content.encode("utf-8"))
        encoders.encode_base64(ics_part)
        ics_part.add_header("Content-Disposition", "attachment", filename="reminder.ics")
        msg.attach(ics_part)

    with smtplib.SMTP(smtp_host, smtp_port, timeout=15) as server:
        server.ehlo()
        server.starttls(context=ssl.create_default_context())
        server.login(smtp_user, smtp_password)
        server.sendmail(sender, to, msg.as_string())

    logger.info("Reminder email sent to %r: %r (calendar=%s)", to, subject, bool(event_time))
