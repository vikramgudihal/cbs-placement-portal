"""Hybrid Password Recovery Helpers (Email OTP + Admin-Issued One-Time Codes/Links)."""
import hashlib
import hmac
import html
import os
import secrets
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from urllib.parse import urlsplit


def get_smtp_config():
    """Read optional SMTP/Gmail App Password configuration cleanly from environment."""
    sender = (os.environ.get("SMTP_USER") or os.environ.get("MAIL_SENDER") or "").strip()
    password = (os.environ.get("SMTP_PASSWORD") or os.environ.get("MAIL_APP_PASSWORD") or "").strip()
    host = (os.environ.get("SMTP_HOST") or "smtp.gmail.com").strip()
    try:
        port = int((os.environ.get("SMTP_PORT") or "587").strip())
    except ValueError:
        port = 587
    from_name = (os.environ.get("SMTP_FROM_NAME") or "CBS 3i-cell Placement Portal").strip()
    return {
        "configured": bool(sender and password),
        "sender": sender,
        "password": password,
        "host": host,
        "port": port,
        "from_name": from_name,
    }


def is_smtp_configured():
    """Return True when outbound SMTP credentials are present in environment variables."""
    return get_smtp_config()["configured"]


def generate_otp_code(length=6):
    """Generate a cryptographically random numeric OTP/PIN string."""
    upper = 10 ** max(4, min(8, int(length)))
    return f"{secrets.randbelow(upper):0{max(4, min(8, int(length)))}d}"


def hash_recovery_secret(raw_secret, secret_key):
    """Create a keyed HMAC-SHA256 digest so raw OTPs/JTIs are never stored in MongoDB."""
    key_bytes = str(secret_key or "").encode("utf-8")
    msg_bytes = str(raw_secret or "").strip().encode("utf-8")
    return hmac.new(key_bytes, msg_bytes, hashlib.sha256).hexdigest()


def verify_recovery_secret(stored_hash, raw_secret, secret_key):
    """Constant-time comparison for hashed OTPs, PINs, or single-use JTIs."""
    if not stored_hash or not raw_secret:
        return False
    expected = hash_recovery_secret(raw_secret, secret_key)
    return hmac.compare_digest(str(stored_hash), expected)


def validate_new_password(password):
    """Enforce consistent strong password policy across signup and password reset."""
    pwd = str(password or "")
    if len(pwd) < 8:
        return False, "Security Requirement: Password must be at least 8 characters long."
    if not (any(c.isalpha() for c in pwd) and any(c.isdigit() for c in pwd)):
        return False, "Security Requirement: Password must combine letters and numbers."
    return True, ""


def _send_email_messages(messages, cfg=None):
    """Send one or more EmailMessage objects over a single reused SMTP TLS/SSL session."""
    cfg = cfg or get_smtp_config()
    if not cfg.get("configured"):
        return False, "SMTP credentials not configured."
    if not messages:
        return True, None

    try:
        context = ssl.create_default_context()
        if cfg["port"] == 465:
            with smtplib.SMTP_SSL(cfg["host"], cfg["port"], timeout=8, context=context) as server:
                server.login(cfg["sender"], cfg["password"])
                for msg in messages:
                    server.send_message(msg)
        else:
            with smtplib.SMTP(cfg["host"], cfg["port"], timeout=8) as server:
                server.ehlo()
                server.starttls(context=context)
                server.ehlo()
                server.login(cfg["sender"], cfg["password"])
                for msg in messages:
                    server.send_message(msg)
        return True, None
    except Exception as exc:
        return False, str(exc)


def _resolve_public_logo_url(reference_url=None):
    """
    Resolve a public HTTPS logo URL for email headers without binary MIME attachments.
    Returns None on localhost/private origins so emails render a crisp HTML crest instead
    of a broken image icon or spam-triggering attachment.
    """
    candidates = [
        reference_url,
        os.environ.get("PORTAL_PUBLIC_URL"),
        os.environ.get("VERCEL_PROJECT_PRODUCTION_URL"),
        os.environ.get("VERCEL_URL"),
    ]
    for raw in candidates:
        val = str(raw or "").strip()
        if not val:
            continue
        if "://" not in val:
            val = f"https://{val}"
        try:
            parsed = urlsplit(val)
        except Exception:
            continue
        host = (parsed.hostname or "").lower()
        if not host or host in {"localhost", "127.0.0.1", "0.0.0.0", "::1"} or host.endswith(".local"):
            continue
        return f"https://{parsed.netloc}/static/images/cbs_official_seal.png"
    return None


def _apply_standard_email_headers(msg, cfg, to_addr, subject, bcc_addrs=None):
    """Set RFC-compliant transactional headers to maximize inbox delivery."""
    sender = cfg["sender"]
    sender_domain = sender.split("@", 1)[1] if "@" in sender else None
    msg["Subject"] = str(subject or "CBS 3i-cell Notification").strip()
    msg["From"] = f"{cfg['from_name']} <{sender}>"
    msg["To"] = str(to_addr).strip()
    msg["Reply-To"] = sender
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=sender_domain)
    if bcc_addrs:
        msg["Bcc"] = ", ".join(bcc_addrs)


def _build_email_header_html(badge_text, headline, badge_color="#2563eb", logo_url=None):
    """Render shared CBS 3i-cell branded email header using HTTPS logo or crisp HTML crest."""
    safe_badge = html.escape(str(badge_text or "CBS 3i-cell Update"))
    safe_headline = html.escape(str(headline or "Placement Cell Notification"))
    if logo_url:
        safe_logo_url = html.escape(str(logo_url), quote=True)
        crest_inner = (
            f'<img src="{safe_logo_url}" alt="CBS" width="42" height="42" '
            'style="display: block; width: 42px; height: 42px; border: 0; border-radius: 50%; margin: 0 auto;" />'
        )
    else:
        crest_inner = (
            '<div style="width: 42px; height: 42px; line-height: 42px; text-align: center; '
            'font-size: 13px; font-weight: 900; color: #1d4ed8; font-family: Arial, sans-serif; '
            'letter-spacing: -0.3px;">CBS</div>'
        )
    logo_cell = (
        '<td style="width: 58px; vertical-align: middle; padding-right: 12px;">'
        '<div style="width: 48px; height: 48px; background-color: #ffffff; border-radius: 50%; '
        'padding: 3px; box-sizing: border-box; text-align: center; border: 1px solid #dbeafe;">'
        f"{crest_inner}"
        "</div></td>"
    )
    return (
        f'<div style="background-color: #0f172a; background: linear-gradient(135deg, #0f172a, {badge_color}); padding: 18px 22px; color: #ffffff;">'
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="border-collapse: collapse;">'
        f"<tr>{logo_cell}"
        '<td style="vertical-align: middle;">'
        f'<div style="font-size: 11px; font-weight: 700; letter-spacing: 0.06em; text-transform: uppercase; color: #dbeafe;">{safe_badge}</div>'
        f'<h2 style="margin: 4px 0 0 0; font-size: 18px; font-weight: 800; color: #ffffff; line-height: 1.3;">{safe_headline}</h2>'
        "</td></tr></table></div>"
    )


def _build_branded_email_message(
    cfg,
    subject,
    headline,
    body_paragraphs,
    to_addr,
    bcc_addrs=None,
    cta_label=None,
    cta_url=None,
    badge_text="CBS 3i-cell Update",
    badge_color="#2563eb",
):
    """Build a crisp branded HTML + plain-text email with zero binary attachments."""
    msg = EmailMessage()
    _apply_standard_email_headers(msg, cfg, to_addr, subject, bcc_addrs=bcc_addrs)

    clean_lines = [str(p).strip() for p in (body_paragraphs or []) if str(p or "").strip()]
    plain_parts = [str(headline or "").strip(), ""] + clean_lines
    if cta_label and cta_url:
        plain_parts.extend(["", f"{cta_label}: {cta_url}"])
    plain_parts.extend(["", "Chetan Business School (CBS 3i-cell) Placement Portal"])
    msg.set_content("\n".join(plain_parts))

    logo_url = _resolve_public_logo_url(cta_url)
    header_html = _build_email_header_html(badge_text, headline, badge_color=badge_color, logo_url=logo_url)
    safe_paras_html = "".join(
        f'<p style="margin: 0 0 12px 0; font-size: 14px; color: #334155; line-height: 1.6;">{html.escape(line)}</p>'
        for line in clean_lines
    )
    cta_html = ""
    if cta_label and cta_url:
        safe_cta = html.escape(str(cta_label))
        safe_url = html.escape(str(cta_url), quote=True)
        cta_html = (
            f'<div style="text-align: center; margin: 20px 0 8px 0;">'
            f'<a href="{safe_url}" style="display: inline-block; background-color: {badge_color}; color: #ffffff; '
            f'text-decoration: none; font-weight: 700; padding: 11px 22px; border-radius: 10px; font-size: 14px;">'
            f'{safe_cta}</a></div>'
        )

    html_body = (
        '<div style="font-family: \'Segoe UI\', Arial, sans-serif; max-width: 560px; margin: 0 auto; '
        'border: 1px solid #e2e8f0; border-radius: 14px; overflow: hidden; color: #0f172a; background-color: #ffffff;">'
        f"{header_html}"
        '<div style="padding: 22px 24px; background-color: #ffffff;">'
        f"{safe_paras_html}{cta_html}"
        '<p style="margin: 18px 0 0 0; font-size: 12px; color: #64748b; border-top: 1px solid #e2e8f0; padding-top: 12px; line-height: 1.5;">'
        "Official automated notice from Chetan Business School (CBS 3i-cell) Placement Portal."
        "</p></div></div>"
    )
    msg.add_alternative(html_body, subtype="html")
    return msg


def send_portal_email(
    to_emails,
    subject,
    headline,
    body_paragraphs,
    cta_label=None,
    cta_url=None,
    badge_text="CBS 3i-cell Update",
    badge_color="#2563eb",
    use_bcc=False,
    bcc_chunk_size=45,
):
    """Send single or fast BCC-batched portal notification emails using configured SMTP."""
    cfg = get_smtp_config()
    if not cfg["configured"]:
        return False, "SMTP credentials not configured."

    if isinstance(to_emails, str):
        raw_list = [to_emails]
    else:
        raw_list = list(to_emails or [])

    recipients = []
    seen = set()
    for addr in raw_list:
        cleaned = str(addr or "").strip()
        lowered = cleaned.lower()
        if cleaned and "@" in cleaned and lowered not in seen:
            seen.add(lowered)
            recipients.append(cleaned)

    if not recipients:
        return False, "No valid recipient email addresses."

    messages = []
    if use_bcc and len(recipients) > 1:
        chunk_size = max(1, int(bcc_chunk_size))
        for i in range(0, len(recipients), chunk_size):
            batch = recipients[i : i + chunk_size]
            messages.append(
                _build_branded_email_message(
                    cfg=cfg,
                    subject=subject,
                    headline=headline,
                    body_paragraphs=body_paragraphs,
                    to_addr=cfg["sender"],
                    bcc_addrs=batch,
                    cta_label=cta_label,
                    cta_url=cta_url,
                    badge_text=badge_text,
                    badge_color=badge_color,
                )
            )
    else:
        for addr in recipients:
            messages.append(
                _build_branded_email_message(
                    cfg=cfg,
                    subject=subject,
                    headline=headline,
                    body_paragraphs=body_paragraphs,
                    to_addr=addr,
                    cta_label=cta_label,
                    cta_url=cta_url,
                    badge_text=badge_text,
                    badge_color=badge_color,
                )
            )

    return _send_email_messages(messages, cfg)


def send_recovery_email(to_email, user_name, otp_code, reset_link, validity_minutes=10):
    """
    Send password recovery OTP + single-use reset link over SMTP TLS/SSL.
    Returns (True, None) on success or (False, reason) cleanly without crashing callers.
    """
    cfg = get_smtp_config()
    if not cfg["configured"]:
        return False, "SMTP credentials not configured."

    recipient = str(to_email or "").strip()
    if not recipient or "@" not in recipient:
        return False, "Invalid recipient email address."

    display_name = str(user_name or "Candidate").strip()
    safe_name = html.escape(display_name)
    msg = EmailMessage()
    _apply_standard_email_headers(
        msg,
        cfg,
        recipient,
        f"CBS 3i-cell Password Recovery Code: {otp_code}",
    )

    msg.set_content(
        f"Hello {display_name},\n\n"
        f"We received a password reset request for your CBS 3i-cell Placement Portal account.\n\n"
        f"Your 6-Digit One-Time Recovery Code: {otp_code}\n"
        f"(Valid for {validity_minutes} minutes, single use)\n\n"
        f"Or reset directly using this secure one-time link:\n{reset_link}\n\n"
        f"If you did not request this reset, please ignore this email or alert the CBS Placement Office.\n"
        f"Never share this code with anyone.\n"
    )

    logo_url = _resolve_public_logo_url(reset_link)
    header_html = _build_email_header_html(
        "Chetan Business School • 3i-cell",
        "Password Recovery Request",
        badge_color="#2563eb",
        logo_url=logo_url,
    )
    safe_reset_url = html.escape(str(reset_link), quote=True)
    html_body = (
        '<div style="font-family: \'Segoe UI\', Arial, sans-serif; max-width: 560px; margin: 0 auto; '
        'border: 1px solid #e2e8f0; border-radius: 14px; overflow: hidden; color: #0f172a; background-color: #ffffff;">'
        f"{header_html}"
        '<div style="padding: 24px; background-color: #ffffff;">'
        f'<p style="margin: 0 0 14px 0; font-size: 15px;">Hello <strong>{safe_name}</strong>,</p>'
        '<p style="margin: 0 0 18px 0; font-size: 14px; color: #475569; line-height: 1.55;">'
        f"Use the 6-digit One-Time Verification Code below on the Forgot Password page (expires in <strong>{validity_minutes} minutes</strong>):"
        "</p>"
        '<div style="text-align: center; margin: 18px 0; padding: 16px; background-color: #eff6ff; border: 1.5px dashed #3b82f6; border-radius: 12px;">'
        f'<div style="font-size: 32px; font-weight: 900; letter-spacing: 8px; color: #1d4ed8; font-family: monospace;">{otp_code}</div>'
        "</div>"
        '<p style="margin: 18px 0 14px 0; font-size: 14px; color: #475569;">Or click the button below for 1-click recovery:</p>'
        '<div style="text-align: center; margin-bottom: 20px;">'
        f'<a href="{safe_reset_url}" style="display: inline-block; background-color: #2563eb; color: #ffffff; text-decoration: none; font-weight: 700; padding: 12px 24px; border-radius: 10px; font-size: 14px;">Reset Password Securely</a>'
        "</div>"
        '<p style="margin: 0; font-size: 12px; color: #64748b; border-top: 1px solid #e2e8f0; padding-top: 14px; line-height: 1.5;">'
        "Security Notice: Never share this code or link with anyone. If you didn&rsquo;t request this, you can safely ignore this message."
        "</p></div></div>"
    )
    msg.add_alternative(html_body, subtype="html")

    return _send_email_messages([msg], cfg)
