"""
Provider senders — Telegram Email Sender Bot
=============================================
Send email via YOUR OWN accounts only:
SendGrid, AWS SES, Resend, Mailjet, Mailgun, Brevo (bonus), generic SMTP.

Every function takes (creds, msg, attachments) and returns
{"ok": True, "message_id": "...", "detail": "..."} or raises SenderError
with a user-friendly Indonesian message. Secrets are never logged here.
"""

import base64
import hashlib
import hmac
import re
import smtplib
import ssl
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import formataddr

import requests

TIMEOUT = 25
EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


class SenderError(Exception):
    pass


def valid_email(e: str) -> bool:
    return bool(EMAIL_RE.match((e or "").strip()))


def html_to_text(html: str) -> str:
    t = html or ""
    t = re.sub(r"<br\s*/?>", "\n", t, flags=re.I)
    t = re.sub(r"</p>", "\n\n", t, flags=re.I)
    t = re.sub(r"<[^>]+>", "", t)
    t = t.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    return t.strip()


def mask(secret: str) -> str:
    s = (secret or "").strip()
    if len(s) <= 12:
        return "***"
    return f"{s[:6]}...{s[-4:]}"


def _http_post_json(url, headers, payload):
    try:
        r = requests.post(url, headers=headers, json=payload, timeout=TIMEOUT)
    except requests.RequestException as e:
        raise SenderError(f"Network error: {e}")
    if not r.ok:
        raise SenderError(f"HTTP {r.status_code}: {(r.text or '')[:300]}")
    mid = ""
    try:
        j = r.json()
        mid = str(j.get("id") or j.get("message_id") or j.get("MessageId") or j.get("messageId") or "")
    except Exception:
        mid = (r.text or "")[:120]
    return mid


# ------------------------------------------------------------------ SMTP
def send_smtp(creds, msg, attachments=None):
    host = (creds.get("host") or "").strip()
    port = int(creds.get("port") or 587)
    user = (creds.get("user") or "").strip()
    password = creds.get("pass") or ""
    if not host or not user or not password:
        raise SenderError("SMTP butuh host, username, dan password. Format: host:port:user:pass")
    em = EmailMessage()
    em["From"] = msg["from"]
    em["To"] = ", ".join(msg["to"])
    if msg.get("cc"):
        em["Cc"] = ", ".join(msg["cc"])
    if msg.get("reply_to"):
        em["Reply-To"] = msg["reply_to"]
    em["Subject"] = msg["subject"]
    em.set_content(msg["text"])
    em.add_alternative(msg["html"], subtype="html")
    for att in attachments or []:
        maintype, _, subtype = (att.get("content_type") or "application/octet-stream").partition("/")
        em.add_attachment(att["data"], maintype=maintype or "application",
                          subtype=subtype or "octet-stream", filename=att["filename"])
    ctx = ssl.create_default_context()
    try:
        if port == 465:
            with smtplib.SMTP_SSL(host, port, timeout=TIMEOUT, context=ctx) as s:
                s.login(user, password)
                s.send_message(em)
        else:
            with smtplib.SMTP(host, port, timeout=TIMEOUT) as s:
                s.ehlo()
                try:
                    s.starttls(context=ctx)
                    s.ehlo()
                except smtplib.SMTPException:
                    pass  # server tanpa STARTTLS: lanjut plain (port 25 lokal dll)
                s.login(user, password)
                s.send_message(em)
    except smtplib.SMTPAuthenticationError:
        raise SenderError("SMTP login gagal (auth error). Cek username/password — untuk Gmail pakai App Password.")
    except smtplib.SMTPException as e:
        raise SenderError(f"SMTP error: {e}")
    except OSError as e:
        raise SenderError(f"SMTP connect gagal: {e}")
    return {"ok": True, "message_id": "", "detail": "SMTP OK"}


def test_smtp(creds):
    host = (creds.get("host") or "").strip()
    port = int(creds.get("port") or 587)
    user = (creds.get("user") or "").strip()
    password = creds.get("pass") or ""
    if not host or not user or not password:
        raise SenderError("SMTP butuh host, username, dan password.")
    ctx = ssl.create_default_context()
    try:
        if port == 465:
            with smtplib.SMTP_SSL(host, port, timeout=TIMEOUT, context=ctx) as s:
                s.login(user, password)
        else:
            with smtplib.SMTP(host, port, timeout=TIMEOUT) as s:
                s.ehlo()
                try:
                    s.starttls(context=ctx)
                    s.ehlo()
                except smtplib.SMTPException:
                    pass
                s.login(user, password)
    except smtplib.SMTPAuthenticationError:
        raise SenderError("SMTP login gagal (auth error).")
    except (smtplib.SMTPException, OSError) as e:
        raise SenderError(f"SMTP test gagal: {e}")
    return "Koneksi SMTP OK (login berhasil)."


# ------------------------------------------------------------------ SES
# Plain SigV4-signed HTTPS calls (no AWS SDK) to keep the bot small
# enough for tiny free hosts (128 MB RAM), same pattern as the checker bot.
def _ses_creds(creds):
    ak = (creds.get("access_key_id") or "").strip()
    sk = (creds.get("secret_access_key") or "").strip()
    region = (creds.get("region") or "ap-south-1").strip() or "ap-south-1"
    if not ak or not sk:
        raise SenderError("AWS SES butuh Access Key ID dan Secret Access Key. Format: AKIA...:secret [region]")
    return ak, sk, region


def _ses_call(ak, sk, region, action, params=None):
    """POST one SES Query API action. Return (status_code, xml_root_or_none, raw_text)."""
    host = f"email.{region}.amazonaws.com"
    body = urllib.parse.urlencode({"Action": action, "Version": "2010-12-01", **(params or {})})
    now = datetime.now(timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")
    payload_hash = hashlib.sha256(body.encode()).hexdigest()
    canonical_headers = f"content-type:application/x-www-form-urlencoded\nhost:{host}\nx-amz-date:{amz_date}\n"
    signed_headers = "content-type;host;x-amz-date"
    canonical_request = f"POST\n/\n\n{canonical_headers}\n{signed_headers}\n{payload_hash}"
    scope = f"{date_stamp}/{region}/ses/aws4_request"
    string_to_sign = f"AWS4-HMAC-SHA256\n{amz_date}\n{scope}\n{hashlib.sha256(canonical_request.encode()).hexdigest()}"

    def _sign(key, msg):
        return hmac.new(key, msg.encode(), hashlib.sha256).digest()

    k_signing = _sign(_sign(_sign(_sign(("AWS4" + sk).encode(), date_stamp), region), "ses"), "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode(), hashlib.sha256).hexdigest()
    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "X-Amz-Date": amz_date,
        "Authorization": f"AWS4-HMAC-SHA256 Credential={ak}/{scope}, SignedHeaders={signed_headers}, Signature={signature}",
    }
    try:
        r = requests.post(f"https://{host}/", data=body, headers=headers, timeout=TIMEOUT)
    except requests.RequestException as e:
        raise SenderError(f"SES network error: {e}")
    try:
        root = ET.fromstring(r.text)
    except ET.ParseError:
        root = None
    return r.status_code, root, r.text or ""


def _xml_text(root, tag):
    if root is None:
        return None
    for el in root.iter():
        if el.tag.endswith("}" + tag) or el.tag == tag:
            return (el.text or "").strip()
    return None


def _ses_raise(status, root, raw):
    code = _xml_text(root, "Code") or f"HTTP {status}"
    msg = _xml_text(root, "Message") or raw[:200]
    raise SenderError(f"SES error {code}: {msg[:200]}")


def send_ses(creds, msg, attachments=None):
    ak, sk, region = _ses_creds(creds)
    if attachments:
        em = EmailMessage()
        em["From"] = msg["from"]
        em["To"] = ", ".join(msg["to"])
        if msg.get("cc"):
            em["Cc"] = ", ".join(msg["cc"])
        if msg.get("reply_to"):
            em["Reply-To"] = msg["reply_to"]
        em["Subject"] = msg["subject"]
        em.set_content(msg["text"])
        em.add_alternative(msg["html"], subtype="html")
        for att in attachments:
            maintype, _, subtype = (att.get("content_type") or "application/octet-stream").partition("/")
            em.add_attachment(att["data"], maintype=maintype or "application",
                              subtype=subtype or "octet-stream", filename=att["filename"])
        params = {"RawMessage.Data": base64.b64encode(em.as_bytes()).decode()}
        status, root, raw = _ses_call(ak, sk, region, "SendRawEmail", params)
    else:
        params = {
            "Source": msg["from"],
            "Message.Subject.Data": msg["subject"],
            "Message.Subject.Charset": "UTF-8",
            "Message.Body.Html.Data": msg["html"],
            "Message.Body.Html.Charset": "UTF-8",
            "Message.Body.Text.Data": msg["text"],
            "Message.Body.Text.Charset": "UTF-8",
        }
        for i, e in enumerate(msg["to"], 1):
            params[f"Destination.ToAddresses.member.{i}"] = e
        for i, e in enumerate(msg.get("cc") or [], 1):
            params[f"Destination.CcAddresses.member.{i}"] = e
        for i, e in enumerate(msg.get("bcc") or [], 1):
            params[f"Destination.BccAddresses.member.{i}"] = e
        if msg.get("reply_to"):
            params["ReplyToAddresses.member.1"] = msg["reply_to"]
        status, root, raw = _ses_call(ak, sk, region, "SendEmail", params)
    if status != 200:
        _ses_raise(status, root, raw)
    return {"ok": True, "message_id": _xml_text(root, "MessageId") or "", "detail": "SES OK"}


def test_ses(creds):
    ak, sk, region = _ses_creds(creds)
    status, root, raw = _ses_call(ak, sk, region, "GetSendQuota")
    if status != 200:
        _ses_raise(status, root, raw)
    lines = [f"SES OK ({region}). Kuota 24 jam: {_xml_text(root, 'Max24HourSend')} "
             f"(terkirim {_xml_text(root, 'SentLast24Hours')})",
             f"Rate maks: {_xml_text(root, 'MaxSendRate')}/detik"]
    try:
        s2, root2, _ = _ses_call(ak, sk, region, "ListIdentities", {"MaxItems": "10"})
        if s2 == 200 and root2 is not None:
            idents = [(el.text or "").strip() for el in root2.iter()
                      if (el.tag.endswith("}member") or el.tag == "member")]
            if idents:
                lines.append("Verified: " + ", ".join(idents[:5]))
            else:
                lines.append("Verified sender: belum ada — verifikasi email/domain dulu di SES console.")
    except SenderError:
        pass
    return "\n".join(lines)


# ------------------------------------------------------------------ SendGrid
def send_sendgrid(creds, msg, attachments=None):
    key = (creds.get("api_key") or "").strip()
    if not key:
        raise SenderError("API key SendGrid belum diisi.")
    pers = {"to": [{"email": e} for e in msg["to"]]}
    if msg.get("cc"):
        pers["cc"] = [{"email": e} for e in msg["cc"]]
    if msg.get("bcc"):
        pers["bcc"] = [{"email": e} for e in msg["bcc"]]
    payload = {
        "personalizations": [pers],
        "from": {"email": msg["from_email"], "name": msg.get("from_name") or None},
        "subject": msg["subject"],
        "content": [
            {"type": "text/plain", "value": msg["text"]},
            {"type": "text/html", "value": msg["html"]},
        ],
    }
    if msg.get("reply_to"):
        payload["reply_to"] = {"email": msg["reply_to"]}
    if attachments:
        payload["attachments"] = [{
            "content": base64.b64encode(a["data"]).decode(),
            "filename": a["filename"],
            "type": a.get("content_type") or "application/octet-stream",
            "disposition": "attachment",
        } for a in attachments]
    mid = _http_post_json("https://api.sendgrid.com/v3/mail/send",
                          {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}, payload)
    return {"ok": True, "message_id": mid, "detail": "SendGrid OK"}


def test_sendgrid(creds):
    key = (creds.get("api_key") or "").strip()
    if not key:
        raise SenderError("API key SendGrid belum diisi.")
    try:
        r = requests.get("https://api.sendgrid.com/v3/user/credits",
                         headers={"Authorization": f"Bearer {key}"}, timeout=TIMEOUT)
    except requests.RequestException as e:
        raise SenderError(f"Network error: {e}")
    if r.status_code == 401:
        raise SenderError("SendGrid: API key tidak valid (401).")
    if r.status_code == 403:
        return "SendGrid: key valid tapi scope terbatas (403 di credits). Kirim masih bisa jalan kalau scope Mail Send aktif."
    if not r.ok:
        raise SenderError(f"SendGrid HTTP {r.status_code}: {(r.text or '')[:200]}")
    j = r.json() if r.text else {}
    return f"SendGrid OK. Sisa kredit: {j.get('remain')} / {j.get('total')} (terpakai {j.get('used')})."


# ------------------------------------------------------------------ Resend
def send_resend(creds, msg, attachments=None):
    key = (creds.get("api_key") or "").strip()
    if not key:
        raise SenderError("API key Resend belum diisi.")
    payload = {"from": msg["from"], "to": msg["to"], "subject": msg["subject"],
               "html": msg["html"], "text": msg["text"]}
    if msg.get("cc"):
        payload["cc"] = msg["cc"]
    if msg.get("bcc"):
        payload["bcc"] = msg["bcc"]
    if msg.get("reply_to"):
        payload["reply_to"] = msg["reply_to"]
    if attachments:
        payload["attachments"] = [{
            "filename": a["filename"],
            "content": base64.b64encode(a["data"]).decode(),
        } for a in attachments]
    mid = _http_post_json("https://api.resend.com/emails",
                          {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}, payload)
    return {"ok": True, "message_id": mid, "detail": "Resend OK"}


def test_resend(creds):
    key = (creds.get("api_key") or "").strip()
    if not key:
        raise SenderError("API key Resend belum diisi.")
    try:
        r = requests.get("https://api.resend.com/domains",
                         headers={"Authorization": f"Bearer {key}"}, timeout=TIMEOUT)
    except requests.RequestException as e:
        raise SenderError(f"Network error: {e}")
    if r.status_code in (401, 403):
        raise SenderError(f"Resend: API key ditolak (HTTP {r.status_code}).")
    if not r.ok:
        raise SenderError(f"Resend HTTP {r.status_code}: {(r.text or '')[:200]}")
    j = r.json() if r.text else {}
    doms = j.get("data") or []
    if doms:
        names = ", ".join(f"{d.get('name')} ({d.get('status')})" for d in doms[:5])
        return f"Resend OK. Domain: {names}"
    return "Resend OK (key valid). Belum ada domain — pakai onboarding@resend.dev untuk tes, atau verifikasi domain sendiri."


# ------------------------------------------------------------------ Mailgun
def send_mailgun(creds, msg, attachments=None):
    key = (creds.get("api_key") or "").strip()
    domain = (creds.get("domain") or "").strip()
    region = (creds.get("region") or "us").strip().lower()
    if not key or not domain:
        raise SenderError("Mailgun butuh API key dan domain. Format: key [domain] [us|eu]")
    base = "https://api.eu.mailgun.net" if region == "eu" else "https://api.mailgun.net"
    data = [("from", msg["from"]), ("subject", msg["subject"]),
            ("html", msg["html"]), ("text", msg["text"])]
    for e in msg["to"]:
        data.append(("to", e))
    for e in msg.get("cc") or []:
        data.append(("cc", e))
    for e in msg.get("bcc") or []:
        data.append(("bcc", e))
    if msg.get("reply_to"):
        data.append(("h:Reply-To", msg["reply_to"]))
    files = [("attachment", (a["filename"], a["data"], a.get("content_type") or "application/octet-stream"))
             for a in attachments or []]
    try:
        r = requests.post(f"{base}/v3/{domain}/messages", auth=("api", key),
                          data=data, files=files or None, timeout=TIMEOUT)
    except requests.RequestException as e:
        raise SenderError(f"Network error: {e}")
    if not r.ok:
        raise SenderError(f"Mailgun HTTP {r.status_code}: {(r.text or '')[:300]}")
    mid = ""
    try:
        mid = str((r.json() or {}).get("id") or "")
    except Exception:
        pass
    return {"ok": True, "message_id": mid, "detail": "Mailgun OK"}


def test_mailgun(creds):
    key = (creds.get("api_key") or "").strip()
    domain = (creds.get("domain") or "").strip()
    region = (creds.get("region") or "us").strip().lower()
    if not key:
        raise SenderError("API key Mailgun belum diisi.")
    base = "https://api.eu.mailgun.net" if region == "eu" else "https://api.mailgun.net"
    try:
        r = requests.get(f"{base}/v3/domains", params={"limit": 10}, auth=("api", key), timeout=TIMEOUT)
    except requests.RequestException as e:
        raise SenderError(f"Network error: {e}")
    if r.status_code == 401:
        raise SenderError("Mailgun: API key tidak valid (401) — cek juga region US/EU.")
    if not r.ok:
        raise SenderError(f"Mailgun HTTP {r.status_code}: {(r.text or '')[:200]}")
    j = r.json() if r.text else {}
    items = j.get("items") or []
    names = ", ".join(f"{it.get('name')} ({it.get('state')})" for it in items[:5]) or "tidak ada"
    extra = f" Domain terpilih: {domain}." if domain else " Isi domain pengirim dulu sebelum kirim."
    return f"Mailgun OK ({region.upper()}). Domain: {names}.{extra}"


# ------------------------------------------------------------------ Mailjet
def send_mailjet(creds, msg, attachments=None):
    ak = (creds.get("api_key") or "").strip()
    sk = (creds.get("secret_key") or "").strip()
    if not ak or not sk:
        raise SenderError("Mailjet butuh API key dan Secret key. Format: apikey:secretkey")
    m = {
        "From": {"Email": msg["from_email"], "Name": msg.get("from_name") or None},
        "Subject": msg["subject"],
        "HTMLPart": msg["html"],
        "TextPart": msg["text"],
        "To": [{"Email": e} for e in msg["to"]],
        "Cc": [{"Email": e} for e in msg.get("cc") or []],
        "Bcc": [{"Email": e} for e in msg.get("bcc") or []],
    }
    if msg.get("reply_to"):
        m["ReplyTo"] = {"Email": msg["reply_to"]}
    if attachments:
        m["Attachments"] = [{
            "ContentType": a.get("content_type") or "application/octet-stream",
            "Filename": a["filename"],
            "Base64Content": base64.b64encode(a["data"]).decode(),
        } for a in attachments]
    auth = base64.b64encode(f"{ak}:{sk}".encode()).decode()
    try:
        r = requests.post("https://api.mailjet.com/v3.1/send",
                          headers={"Authorization": f"Basic {auth}", "Content-Type": "application/json"},
                          json={"Messages": [m]}, timeout=TIMEOUT)
    except requests.RequestException as e:
        raise SenderError(f"Network error: {e}")
    if not r.ok:
        raise SenderError(f"Mailjet HTTP {r.status_code}: {(r.text or '')[:300]}")
    mid = ""
    try:
        j = r.json() or {}
        msgs = j.get("Messages") or []
        if msgs:
            to = msgs[0].get("To") or []
            if to:
                mid = str(to[0].get("MessageID") or "")
    except Exception:
        pass
    return {"ok": True, "message_id": mid, "detail": "Mailjet OK"}


def test_mailjet(creds):
    ak = (creds.get("api_key") or "").strip()
    sk = (creds.get("secret_key") or "").strip()
    if not ak or not sk:
        raise SenderError("Mailjet butuh API key dan Secret key.")
    try:
        r = requests.get("https://api.mailjet.com/v3/REST/apikey", auth=(ak, sk), timeout=TIMEOUT)
    except requests.RequestException as e:
        raise SenderError(f"Network error: {e}")
    if r.status_code in (401, 403):
        raise SenderError(f"Mailjet: key ditolak (HTTP {r.status_code}).")
    if not r.ok:
        raise SenderError(f"Mailjet HTTP {r.status_code}: {(r.text or '')[:200]}")
    return "Mailjet OK (key valid). Sisa kredit hanya terlihat di dashboard Mailjet."


# ------------------------------------------------------------------ Brevo (bonus)
def send_brevo(creds, msg, attachments=None):
    key = (creds.get("api_key") or "").strip()
    if not key:
        raise SenderError("API key Brevo belum diisi.")
    payload = {
        "sender": {"email": msg["from_email"], "name": msg.get("from_name") or None},
        "subject": msg["subject"],
        "htmlContent": msg["html"],
        "textContent": msg["text"],
        "to": [{"email": e} for e in msg["to"]],
        "cc": [{"email": e} for e in msg.get("cc") or []],
        "bcc": [{"email": e} for e in msg.get("bcc") or []],
    }
    if msg.get("reply_to"):
        payload["replyTo"] = {"email": msg["reply_to"]}
    if attachments:
        payload["attachment"] = [{"content": base64.b64encode(a["data"]).decode(), "name": a["filename"]}
                                 for a in attachments]
    mid = _http_post_json("https://api.brevo.com/v3/smtp/email",
                          {"api-key": key, "Content-Type": "application/json"}, payload)
    return {"ok": True, "message_id": mid, "detail": "Brevo OK"}


def test_brevo(creds):
    key = (creds.get("api_key") or "").strip()
    if not key:
        raise SenderError("API key Brevo belum diisi.")
    try:
        r = requests.get("https://api.brevo.com/v3/account", headers={"api-key": key}, timeout=TIMEOUT)
    except requests.RequestException as e:
        raise SenderError(f"Network error: {e}")
    if r.status_code in (401, 403):
        raise SenderError(f"Brevo: key ditolak (HTTP {r.status_code}).")
    if not r.ok:
        raise SenderError(f"Brevo HTTP {r.status_code}: {(r.text or '')[:200]}")
    j = r.json() if r.text else {}
    plan = ""
    try:
        p = (j.get("plan") or [{}])[0]
        plan = f" Plan: {p.get('type')} sisa {p.get('credits')} kredit."
    except Exception:
        pass
    return f"Brevo OK.{plan}"


# ------------------------------------------------------------------ dispatch
SENDERS = {
    "smtp": send_smtp,
    "ses": send_ses,
    "sendgrid": send_sendgrid,
    "resend": send_resend,
    "mailgun": send_mailgun,
    "mailjet": send_mailjet,
    "brevo": send_brevo,
}
TESTERS = {
    "smtp": test_smtp,
    "ses": test_ses,
    "sendgrid": test_sendgrid,
    "resend": test_resend,
    "mailgun": test_mailgun,
    "mailjet": test_mailjet,
    "brevo": test_brevo,
}
PROVIDER_LABELS = {
    "sendgrid": "SendGrid",
    "ses": "AWS SES",
    "resend": "Resend",
    "mailjet": "Mailjet",
    "mailgun": "Mailgun",
    "smtp": "SMTP biasa",
    "brevo": "Brevo (bonus)",
}


def build_msg(from_email, from_name, to, cc, bcc, subject, html, reply_to=""):
    from_email = (from_email or "").strip()
    if not valid_email(from_email):
        raise SenderError("From tidak valid. Isi alamat pengirim yang sudah terverifikasi di provider.")
    to = [e.strip() for e in (to or []) if e and e.strip()]
    cc = [e.strip() for e in (cc or []) if e and e.strip()]
    bcc = [e.strip() for e in (bcc or []) if e and e.strip()]
    if not to:
        raise SenderError("Isi minimal 1 penerima (To).")
    for e in to + cc + bcc:
        if not valid_email(e):
            raise SenderError(f"Alamat tidak valid: {e}")
    subject = (subject or "").strip()
    if not subject:
        raise SenderError("Isi subjek email.")
    html = (html or "").strip()
    if not html:
        raise SenderError("Isi HTML letter dulu (menu HTML / template).")
    reply_to = (reply_to or "").strip()
    if reply_to and not valid_email(reply_to):
        raise SenderError(f"Reply-To tidak valid: {reply_to}")
    return {
        "from": formataddr((from_name or "", from_email)),
        "from_email": from_email,
        "from_name": (from_name or "").strip(),
        "to": to, "cc": cc, "bcc": bcc,
        "subject": subject, "html": html, "text": html_to_text(html),
        "reply_to": reply_to,
    }


def dispatch(provider, creds, msg, attachments=None):
    fn = SENDERS.get(provider)
    if not fn:
        raise SenderError(f"Provider tidak dikenal: {provider}")
    return fn(creds, msg, attachments)


def run_test(provider, creds):
    fn = TESTERS.get(provider)
    if not fn:
        raise SenderError(f"Provider tidak dikenal: {provider}")
    return fn(creds)
