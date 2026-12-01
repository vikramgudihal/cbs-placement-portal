"""Hybrid Password Recovery Helpers (Email OTP + Admin-Issued One-Time Codes/Links)."""
import hashlib
import hmac
import html
import os
import secrets
import smtplib
import ssl
from email.message import EmailMessage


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
    msg["Subject"] = f"CBS 3i-cell Password Recovery Code: {otp_code}"
    msg["From"] = f"{cfg['from_name']} <{cfg['sender']}>"
    msg["To"] = recipient

    msg.set_content(
        f"Hello {display_name},\n\n"
        f"We received a password reset request for your CBS 3i-cell Placement Portal account.\n\n"
        f"Your 6-Digit One-Time Recovery Code: {otp_code}\n"
        f"(Valid for {validity_minutes} minutes, single use)\n\n"
        f"Or reset directly using this secure one-time link:\n{reset_link}\n\n"
        f"If you did not request this reset, please ignore this email or alert the CBS Placement Office.\n"
        f"Never share this code with anyone.\n"
    )

    msg.add_alternative(
        f"""
        <div style="font-family: 'Segoe UI', Arial, sans-serif; max-width: 560px; margin: 0 auto; border: 1px solid #e2e8f0; border-radius: 14px; overflow: hidden; color: #0f172a;">
          <div style="background: linear-gradient(135deg, #1e3a8a, #2563eb); padding: 20px 24px; color: #ffffff;">
            <div style="font-size: 12px; font-weight: 700; letter-spacing: 0.06em; text-transform: uppercase; opacity: 0.9;">Chetan Business School &bull; 3i-cell</div>
            <h2 style="margin: 6px 0 0 0; font-size: 20px; font-weight: 800;">Password Recovery Request</h2>
          </div>
          <div style="padding: 24px;">
            <p style="margin: 0 0 14px 0; font-size: 15px;">Hello <strong>{safe_name}</strong>,</p>
            <p style="margin: 0 0 18px 0; font-size: 14px; color: #475569; line-height: 1.55;">
              Use the 6-digit One-Time Verification Code below on the Forgot Password page (expires in <strong>{validity_minutes} minutes</strong>):
            </p>
            <div style="text-align: center; margin: 18px 0; padding: 16px; background: #eff6ff; border: 1.5px dashed #3b82f6; border-radius: 12px;">
              <div style="font-size: 32px; font-weight: 900; letter-spacing: 8px; color: #1d4ed8; font-family: monospace;">{otp_code}</div>
            </div>
            <p style="margin: 18px 0 14px 0; font-size: 14px; color: #475569;">Or click the button below for 1-click recovery:</p>
            <div style="text-align: center; margin-bottom: 20px;">
              <a href="{reset_link}" style="display: inline-block; background: #2563eb; color: #ffffff; text-decoration: none; font-weight: 700; padding: 12px 24px; border-radius: 10px; font-size: 14px;">Reset Password Securely</a>
            </div>
            <p style="margin: 0; font-size: 12px; color: #64748b; border-top: 1px solid #e2e8f0; padding-top: 14px; line-height: 1.5;">
              Security Notice: Never share this code or link with anyone. If you didn&rsquo;t request this, you can safely ignore this message.
            </p>
          </div>
        </div>
        """,
        subtype="html",
    )

    try:
        context = ssl.create_default_context()
        if cfg["port"] == 465:
            with smtplib.SMTP_SSL(cfg["host"], cfg["port"], timeout=10, context=context) as server:
                server.login(cfg["sender"], cfg["password"])
                server.send_message(msg)
        else:
            with smtplib.SMTP(cfg["host"], cfg["port"], timeout=10) as server:
                server.ehlo()
                server.starttls(context=context)
                server.ehlo()
                server.login(cfg["sender"], cfg["password"])
                server.send_message(msg)
        return True, None
    except Exception as exc:
        return False, str(exc)
