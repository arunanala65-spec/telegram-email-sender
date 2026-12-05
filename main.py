"""
Telegram Email Sender Bot — kirim email dari Telegram pakai akunmu sendiri.
=============================================================================
Provider: SendGrid, AWS SES, Resend, Mailjet, Mailgun, Brevo (bonus), SMTP biasa.
HTML letter source: paste HTML, upload file .html, atau template bawaan/tersimpan.
Variabel template: {{name}}, {{email}}, {{subject}}.

Butuh BOT_TOKEN dari @BotFather (env var di host). JANGAN paste token di chat.
Batas aman: maks 50 penerima per kirim, lampiran maks 5 MB, bulk personal
dikirim 1-per-1 dengan jeda. Hanya kirim ke penerima yang memang mau menerima
email kamu — patuhi kuota & kebijakan tiap provider.

Env:
  BOT_TOKEN        (wajib)
  OWNER_ID         ID Telegram pemilik (log & kontrol penuh)
  ALLOWED_USER_IDS daftar ID yang boleh pakai, pisah koma (kosong = semua)
  LOG_CHAT_ID      chat tujuan forward log (opsional)
  MAX_RECIPIENTS   default 50
  BULK_DELAY       jeda detik antar email bulk, default 1.0
"""

import asyncio
import html as html_lib
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import db
from senders import (
    PROVIDER_LABELS,
    SenderError,
    build_msg,
    dispatch,
    html_to_text,
    mask,
    run_test,
    valid_email,
)
from templates import BUILTIN, apply_vars

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
OWNER_ID_ENV = os.environ.get("OWNER_ID", "").strip()
ALLOWED_USER_IDS = {
    int(x) for x in os.environ.get("ALLOWED_USER_IDS", "").replace(",", " ").split() if x.strip().isdigit()
}
LOG_CHAT_ID_ENV = os.environ.get("LOG_CHAT_ID", "").strip()
MAX_RECIPIENTS = int(os.environ.get("MAX_RECIPIENTS", "50"))
BULK_DELAY = float(os.environ.get("BULK_DELAY", "1.0"))
MAX_HTML_BYTES = 200_000
MAX_ATTACH_BYTES = 5 * 1024 * 1024
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_FILE = os.path.join(BASE_DIR, "logs", "sender.log")

logging.basicConfig(format="%(asctime)s | %(levelname)s | %(message)s", level=logging.INFO)
log = logging.getLogger("email-sender-bot")
_executor = ThreadPoolExecutor(max_workers=8)

PROVIDERS = ["sendgrid", "ses", "resend", "mailjet", "mailgun", "smtp", "brevo"]
KEY_HINTS = {
    "sendgrid": "Kirim API key SendGrid kamu (format SG.xxxx). Pesan key akan dihapus otomatis.",
    "resend": "Kirim API key Resend kamu (format re_xxxx). Pesan key akan dihapus otomatis.",
    "brevo": "Kirim API key Brevo kamu (format xkeysib-xxxx). Pesan key akan dihapus otomatis.",
    "mailjet": "Kirim dalam format: apikey:secretkey\nContoh: 3f9a...:8b2c...",
    "mailgun": "Kirim dalam format: apikey domain [us|eu]\nContoh: key-xxxx mg.domainmu.com us\n(domain boleh menyusul, tapi wajib sebelum kirim)",
    "ses": "Kirim dalam format: AKIA...:secretkey [region]\nContoh: AKIAXXXX:abcd1234 ap-south-1\n(region default ap-south-1)",
    "smtp": "Kirim dalam format: host:port:username:password\nContoh: smtp.gmail.com:587:emailmu@gmail.com:apppassword\n(Gmail wajib App Password, bukan password biasa)",
}


async def run_sync(fn, *args):
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_executor, fn, *args)


def get_owner_id():
    if OWNER_ID_ENV:
        try:
            return int(OWNER_ID_ENV)
        except ValueError:
            pass
    if ALLOWED_USER_IDS:
        return sorted(ALLOWED_USER_IDS)[0]
    return None


def is_allowed(update: Update) -> bool:
    if not ALLOWED_USER_IDS:
        return True
    return bool(update.effective_user and update.effective_user.id in ALLOWED_USER_IDS)


def is_owner(update: Update) -> bool:
    owner = get_owner_id()
    return bool(owner and update.effective_user and update.effective_user.id == owner)


async def try_delete(update: Update):
    try:
        await update.message.delete()
    except Exception:
        pass


def _now_str() -> str:
    return datetime.now(timezone(timedelta(hours=7))).strftime("%Y-%m-%d %H:%M:%S WIB")


def file_log(line: str):
    try:
        os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"[{_now_str()}] {line}\n")
    except Exception:
        pass


async def forward_log(context: ContextTypes.DEFAULT_TYPE, text: str):
    if not LOG_CHAT_ID_ENV:
        return
    try:
        await context.bot.send_message(chat_id=int(LOG_CHAT_ID_ENV), text=text)
    except Exception:
        pass


def main_keyboard() -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton("🔑 Provider & Key"), KeyboardButton("📧 From & Subjek")],
        [KeyboardButton("📄 HTML Letter"), KeyboardButton("🧩 Template")],
        [KeyboardButton("✉️ Kirim Email"), KeyboardButton("📨 Bulk Personal")],
        [KeyboardButton("🧪 Tes Koneksi"), KeyboardButton("📊 Status & Log")],
        [KeyboardButton("❓ Bantuan"), KeyboardButton("🗑 Hapus Data")],
    ]
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


def provider_keyboard() -> InlineKeyboardMarkup:
    btns = [[InlineKeyboardButton(PROVIDER_LABELS[p], callback_data=f"prov:{p}")] for p in PROVIDERS]
    return InlineKeyboardMarkup(btns)


def parse_emails(text: str):
    parts = re.split(r"[\n,;]+", text or "")
    return [p.strip() for p in parts if p.strip()]


def creds_summary(provider: str, creds: dict) -> str:
    if not provider:
        return "belum dipilih"
    if not creds:
        return "key belum diisi"
    if provider in ("sendgrid", "resend", "brevo"):
        return mask(creds.get("api_key", ""))
    if provider == "mailjet":
        return f"{mask(creds.get('api_key', ''))} / {mask(creds.get('secret_key', ''))}"
    if provider == "mailgun":
        return f"{mask(creds.get('api_key', ''))} • {creds.get('domain') or '(domain kosong)'} ({creds.get('region', 'us')})"
    if provider == "ses":
        return f"{mask(creds.get('access_key_id', ''))} • {creds.get('region', 'ap-south-1')}"
    if provider == "smtp":
        return f"{creds.get('host', '')}:{creds.get('port', '')} • {creds.get('user', '')}"
    return "terisi"


def status_text(user: dict) -> str:
    prov = user.get("provider") or ""
    label = PROVIDER_LABELS.get(prov, prov or "belum dipilih")
    html_len = len(user.get("html") or "")
    lines = [
        "📊 <b>Status kamu</b>",
        f"Provider: <b>{html_lib.escape(label)}</b>",
        f"Key: <code>{html_lib.escape(creds_summary(prov, user.get('creds') or {}))}</code>",
        f"From: <b>{html_lib.escape(user.get('from_email') or '(kosong)')}</b>"
        + (f" ({html_lib.escape(user['from_name'])})" if user.get("from_name") else ""),
        f"Reply-To: {html_lib.escape(user.get('reply_to') or '-')}",
        f"Subjek: {html_lib.escape(user.get('subject') or '(kosong)')}",
        f"HTML letter: {'✅ ' + html_lib.escape(user.get('html_name') or 'custom') + f' ({html_len} karakter)' if html_len else '❌ kosong'}",
    ]
    return "\n".join(lines)


def missing_parts(user: dict):
    miss = []
    if not user.get("provider"):
        miss.append("provider")
    elif not user.get("creds"):
        miss.append("API key")
    if not user.get("from_email"):
        miss.append("From")
    if not user.get("subject"):
        miss.append("subjek")
    if not user.get("html"):
        miss.append("HTML letter")
    return miss


def parse_key_input(provider: str, text: str) -> dict:
    text = (text or "").strip()
    if provider in ("sendgrid", "resend", "brevo"):
        if not text:
            raise SenderError("Key kosong.")
        return {"api_key": text.split()[0]}
    if provider == "mailjet":
        if ":" not in text:
            raise SenderError("Format Mailjet: apikey:secretkey")
        ak, sk = text.split(":", 1)
        if not ak.strip() or not sk.strip():
            raise SenderError("Format Mailjet: apikey:secretkey")
        return {"api_key": ak.strip(), "secret_key": sk.strip()}
    if provider == "mailgun":
        parts = text.split()
        if not parts:
            raise SenderError("Key Mailgun kosong.")
        out = {"api_key": parts[0], "domain": "", "region": "us"}
        for p in parts[1:]:
            if p.lower() in ("us", "eu"):
                out["region"] = p.lower()
            elif "." in p:
                out["domain"] = p
        return out
    if provider == "ses":
        parts = text.split()
        if not parts or ":" not in parts[0]:
            raise SenderError("Format SES: AKIA...:secretkey [region]")
        ak, sk = parts[0].split(":", 1)
        region = parts[1] if len(parts) > 1 else "ap-south-1"
        return {"access_key_id": ak.strip(), "secret_access_key": sk.strip(), "region": region}
    if provider == "smtp":
        parts = text.split(":", 3)
        if len(parts) < 4:
            raise SenderError("Format SMTP: host:port:username:password")
        host, port, user, pw = [p.strip() for p in parts]
        if not host or not user or not pw:
            raise SenderError("Format SMTP: host:port:username:password")
        return {"host": host, "port": port or "587", "user": user, "pass": pw}
    raise SenderError("Provider tidak dikenal.")


# ------------------------------------------------------------------ handlers
async def deny(update: Update):
    await update.effective_message.reply_text(
        "Bot ini private, cuy — ID kamu belum masuk daftar yang boleh pakai. "
        "Kirim /myid ke pemilik bot biar ditambahkan."
    )


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update):
        await deny(update)
        return
    context.user_data.pop("await", None)
    text = (
        "Halo tuan! 👋 Ini <b>Telegram Email Sender</b> — kirim email langsung dari Telegram "
        "pakai akunmu sendiri.\n\n"
        "Provider: <b>SendGrid, AWS SES, Resend, Mailjet, Mailgun, SMTP biasa</b> (+ Brevo bonus).\n"
        "Suratnya pakai <b>HTML letter source</b>: paste kode HTML, upload file .html, "
        "atau pakai template. Variabel <code>{{name}}</code>, <code>{{email}}</code>, "
        "<code>{{subject}}</code> bisa dipakai buat personalisasi.\n\n"
        "Alur santuy:\n"
        "1️⃣ 🔑 Provider &amp; Key — pilih provider, masukkan API key\n"
        "2️⃣ 📧 From &amp; Subjek — alamat pengirim (wajib terverifikasi di provider) + subjek\n"
        "3️⃣ 📄 HTML Letter — paste/upload/template\n"
        "4️⃣ 🧪 Tes Koneksi — pastikan key &amp; kuota aman\n"
        "5️⃣ ✉️ Kirim Email / 📨 Bulk Personal (maks 50 penerima per kirim)\n\n"
        "Key kamu disimpan lokal di host bot ini (bisa dihapus kapan aja via 🗑 Hapus Data) "
        "dan pesan berisi key dihapus otomatis. Hanya kirim ke orang yang memang mau "
        "menerima email kamu ya — patuhi kuota provider."
    )
    await update.effective_message.reply_text(
        text, parse_mode=ParseMode.HTML, reply_markup=main_keyboard()
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update):
        await deny(update)
        return
    text = (
        "❓ <b>Bantuan</b>\n\n"
        "<b>Perintah:</b>\n"
        "/start — menu utama\n"
        "/provider — pilih provider + isi key\n"
        "/from — atur From, nama, Reply-To, subjek\n"
        "/html — atur HTML letter (paste / upload .html)\n"
        "/template — template bawaan &amp; tersimpan\n"
        "/kirim — kirim ke 1–50 penerima (1 email, banyak To)\n"
        "/bulk — bulk personal: upload .txt (email atau email,nama per baris), dikirim 1-per-1\n"
        "/tes — tes koneksi &amp; kuota provider\n"
        "/status — status konfigurasi + log kirim terakhir\n"
        "/hapus — hapus key, letter, dan template kamu dari bot\n"
        "/myid — ID Telegram kamu\n"
        "/cancel — batalkan langkah yang lagi jalan\n\n"
        "<b>Format key:</b>\n"
        "• SendGrid/Resend/Brevo: API key saja\n"
        "• Mailjet: <code>apikey:secretkey</code>\n"
        "• Mailgun: <code>key domain us|eu</code>\n"
        "• AWS SES: <code>AKIA...:secret [region]</code>\n"
        "• SMTP: <code>host:port:user:pass</code>\n\n"
        "<b>HTML letter:</b> paste kode HTML langsung, atau upload file <code>.html</code>. "
        "Pakai <code>{{name}}</code> biar tiap penerima dapat sapaan personal di mode bulk.\n\n"
        "<b>Lampiran:</b> kirim file apa aja (maks 5 MB) sebelum /kirim — file terakhir "
        "otomatis jadi lampiran kiriman berikutnya.\n\n"
        "Catatan: From wajib terverifikasi di provider (domain/email). "
        "SES sandbox hanya bisa kirim ke alamat terverifikasi."
    )
    await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=main_keyboard())


async def cmd_myid(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    await update.effective_message.reply_text(
        f"ID Telegram kamu: <code>{u.id}</code>\nUsername: @{u.username or '-'}",
        parse_mode=ParseMode.HTML,
    )


async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop("await", None)
    context.user_data.pop("pending_send", None)
    await update.effective_message.reply_text("Oke, dibatalkan. Balik ke menu ya.", reply_markup=main_keyboard())


async def cmd_provider(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update):
        await deny(update)
        return
    user = db.get_user(update.effective_user.id)
    cur = PROVIDER_LABELS.get(user.get("provider") or "", "belum dipilih")
    await update.effective_message.reply_text(
        f"🔑 Provider sekarang: <b>{html_lib.escape(cur)}</b>\n"
        f"Key: <code>{html_lib.escape(creds_summary(user.get('provider') or '', user.get('creds') or {}))}</code>\n\n"
        "Pilih provider yang mau dipakai:",
        parse_mode=ParseMode.HTML, reply_markup=provider_keyboard(),
    )


async def cmd_from(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update):
        await deny(update)
        return
    context.user_data["await"] = "from_email"
    await update.effective_message.reply_text(
        "📧 Kirim <b>alamat From</b> kamu (wajib sudah terverifikasi di provider).\n"
        "Contoh: <code>halo@domainmu.com</code>\n\nKetik /cancel buat batal.",
        parse_mode=ParseMode.HTML,
    )


async def cmd_html(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update):
        await deny(update)
        return
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("✍️ Paste HTML sekarang", callback_data="html:paste")],
        [InlineKeyboardButton("📎 Upload file .html", callback_data="html:upload")],
        [InlineKeyboardButton("🧩 Pakai template", callback_data="html:template")],
        [InlineKeyboardButton("👁 Lihat letter aktif", callback_data="html:view")],
        [InlineKeyboardButton("💾 Simpan letter jadi template", callback_data="html:save")],
    ])
    user = db.get_user(update.effective_user.id)
    cur = user.get("html_name") or ("custom" if user.get("html") else "kosong")
    await update.effective_message.reply_text(
        f"📄 HTML letter aktif: <b>{html_lib.escape(cur)}</b> ({len(user.get('html') or '')} karakter)\n\nMau ngapain?",
        parse_mode=ParseMode.HTML, reply_markup=kb,
    )


async def cmd_template(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update):
        await deny(update)
        return
    user = db.get_user(update.effective_user.id)
    rows = [[InlineKeyboardButton(f"🧩 {v['name']}", callback_data=f"tpl:builtin:{k}")]
            for k, v in BUILTIN.items()]
    saved = db.list_templates(update.effective_user.id)
    for t in saved:
        rows.append([InlineKeyboardButton(f"💾 {t['name']}", callback_data=f"tpl:saved:{t['id']}")])
    await update.effective_message.reply_text(
        "🧩 Pilih template buat jadi HTML letter aktif.\n"
        "Variabel <code>{{name}}</code>, <code>{{email}}</code>, <code>{{subject}}</code> otomatis diganti saat kirim.",
        parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(rows),
    )


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update):
        await deny(update)
        return
    user = db.get_user(update.effective_user.id)
    text = status_text(user)
    logs = db.recent_log(update.effective_user.id, 5)
    if logs:
        text += "\n\n<b>Log terakhir:</b>"
        for r in logs:
            icon = "✅" if r["status"] == "terkirim" else "❌"
            text += f"\n{icon} {html_lib.escape(r['provider'])} → {html_lib.escape(r['recipients'][:60])} | {html_lib.escape(r['subject'][:40])}"
    miss = missing_parts(user)
    if miss:
        text += f"\n\n⚠️ Belum lengkap: {', '.join(miss)}"
    await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=main_keyboard())


async def cmd_hapus(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update):
        await deny(update)
        return
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("🗑 Ya, hapus semua", callback_data="wipe:yes"),
        InlineKeyboardButton("Batal", callback_data="wipe:no"),
    ]])
    await update.effective_message.reply_text(
        "Hapus semua data kamu dari bot ini? (key, From, subjek, HTML letter, template tersimpan). "
        "Log kirim tetap ada tanpa key.",
        reply_markup=kb,
    )


async def cmd_tes(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update):
        await deny(update)
        return
    user = db.get_user(update.effective_user.id)
    if not user.get("provider") or not user.get("creds"):
        await update.effective_message.reply_text("Pilih provider & isi key dulu ya (🔑 Provider & Key).")
        return
    msg = await update.effective_message.reply_text("🧪 Ngetes koneksi... bentar ya.")
    try:
        out = await run_sync(run_test, user["provider"], user["creds"])
        await msg.edit_text(f"✅ {out}")
    except SenderError as e:
        await msg.edit_text(f"❌ Tes gagal: {e}")
    except Exception as e:
        await msg.edit_text(f"❌ Tes gagal: {e}")


async def cmd_kirim(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update):
        await deny(update)
        return
    user = db.get_user(update.effective_user.id)
    miss = missing_parts(user)
    if miss:
        await update.effective_message.reply_text(
            f"Belum bisa kirim, cuy — yang kurang: {', '.join(miss)}.\nLengkapi dulu lewat menu ya."
        )
        return
    context.user_data["await"] = "to_list"
    await update.effective_message.reply_text(
        f"✉️ Kirim penerima (To), pisah koma/baris baru. Maks {MAX_RECIPIENTS} alamat.\n"
        "Contoh:\n<code>a@mail.com, b@mail.com</code>\n\n"
        "Catatan: mode ini 1 email buat semua To (alamat saling terlihat). "
        "Buat kiriman personal 1-per-1 pakai 📨 Bulk Personal.",
        parse_mode=ParseMode.HTML,
    )


async def cmd_bulk(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update):
        await deny(update)
        return
    user = db.get_user(update.effective_user.id)
    miss = missing_parts(user)
    if miss:
        await update.effective_message.reply_text(
            f"Belum bisa bulk, cuy — yang kurang: {', '.join(miss)}.\nLengkapi dulu lewat menu ya."
        )
        return
    context.user_data["await"] = "bulk_list"
    await update.effective_message.reply_text(
        f"📨 Bulk personal: upload file <code>.txt</code> atau paste daftarnya di sini.\n"
        f"Satu baris = satu penerima, maks {MAX_RECIPIENTS} baris. Format:\n"
        "<code>email@mail.com\nemail2@mail.com,Nama Penerima</code>\n\n"
        "Tiap penerima dapat email sendiri-sendiri, <code>{{name}}</code> &amp; <code>{{email}}</code> "
        f"di letter otomatis diganti. Jeda {BULK_DELAY} detik antar email biar aman dari limit provider.",
        parse_mode=ParseMode.HTML,
    )


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not is_allowed(update):
        await deny(update)
        return
    uid = update.effective_user.id
    data = q.data or ""

    if data.startswith("prov:"):
        prov = data.split(":", 1)[1]
        if prov not in PROVIDERS:
            return
        db.save_user(uid, provider=prov)
        context.user_data["await"] = f"key:{prov}"
        await q.message.reply_text(
            f"Provider dipilih: <b>{html_lib.escape(PROVIDER_LABELS[prov])}</b>.\n\n{KEY_HINTS[prov]}\n\nKetik /cancel buat batal.",
            parse_mode=ParseMode.HTML,
        )
        return

    if data == "html:paste":
        context.user_data["await"] = "html_paste"
        await q.message.reply_text(
            "✍️ Paste kode HTML letter kamu sekarang (satu pesan). "
            "Bisa pakai <code>{{name}}</code>, <code>{{email}}</code>, <code>{{subject}}</code>.",
            parse_mode=ParseMode.HTML,
        )
        return
    if data == "html:upload":
        context.user_data["await"] = "html_upload"
        await q.message.reply_text("📎 Upload file <code>.html</code> kamu sekarang.", parse_mode=ParseMode.HTML)
        return
    if data == "html:template":
        await cmd_template(update, context)
        return
    if data == "html:view":
        user = db.get_user(uid)
        if not user.get("html"):
            await q.message.reply_text("Letter aktif masih kosong, cuy.")
            return
        preview = html_to_text(user["html"])[:1500]
        await q.message.reply_text(
            f"👁 <b>Preview teks</b> ({html_lib.escape(user.get('html_name') or 'custom')}):\n\n{html_lib.escape(preview)}",
            parse_mode=ParseMode.HTML,
        )
        # kirim source-nya sebagai file biar gampang diedit ulang
        import io
        bio = io.BytesIO(user["html"].encode("utf-8"))
        bio.name = "letter.html"
        await context.bot.send_document(chat_id=update.effective_chat.id, document=bio,
                                        caption="Source HTML letter aktif")
        return
    if data == "html:save":
        user = db.get_user(uid)
        if not user.get("html"):
            await q.message.reply_text("Letter aktif masih kosong — isi dulu baru simpan.")
            return
        context.user_data["await"] = "template_name"
        await q.message.reply_text("💾 Kasih nama buat template ini:")
        return

    if data.startswith("tpl:builtin:"):
        key = data.split(":", 2)[2]
        tpl = BUILTIN.get(key)
        if tpl:
            db.save_user(uid, html=tpl["html"], html_name=tpl["name"])
            await q.message.reply_text(
                f"✅ Template <b>{html_lib.escape(tpl['name'])}</b> jadi letter aktif. "
                "Edit isinya via 📄 HTML Letter → paste, atau langsung kirim buat tes.",
                parse_mode=ParseMode.HTML,
            )
        return
    if data.startswith("tpl:saved:"):
        tpl_id = int(data.split(":", 2)[2])
        tpl = db.get_template(uid, tpl_id)
        if tpl:
            db.save_user(uid, html=tpl["html"], html_name=tpl["name"])
            await q.message.reply_text(f"✅ Template tersimpan <b>{html_lib.escape(tpl['name'])}</b> jadi letter aktif.",
                                       parse_mode=ParseMode.HTML)
        return

    if data == "wipe:yes":
        db.delete_user(uid)
        context.user_data.clear()
        await q.message.reply_text("🗑 Beres — key, letter, dan template kamu sudah dihapus dari bot ini.")
        return
    if data == "wipe:no":
        await q.message.reply_text("Oke, nggak jadi dihapus.")
        return

    if data == "send:confirm":
        pending = context.user_data.get("pending_send")
        if not pending:
            await q.message.reply_text("Nggak ada kiriman yang nunggu konfirmasi.")
            return
        context.user_data.pop("pending_send", None)
        await execute_send(update, context, pending)
        return
    if data == "send:cancel":
        context.user_data.pop("pending_send", None)
        await q.message.reply_text("Oke, kiriman dibatalkan.")
        return
    if data == "bulk:confirm":
        pending = context.user_data.get("pending_bulk")
        if not pending:
            await q.message.reply_text("Nggak ada bulk yang nunggu konfirmasi.")
            return
        context.user_data.pop("pending_bulk", None)
        await execute_bulk(update, context, pending)
        return
    if data == "bulk:cancel":
        context.user_data.pop("pending_bulk", None)
        await q.message.reply_text("Oke, bulk dibatalkan.")
        return


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update):
        await deny(update)
        return
    text = (update.message.text or "").strip()
    uid = update.effective_user.id
    await_state = context.user_data.get("await")

    # menu buttons (reply keyboard)
    menu_map = {
        "🔑 Provider & Key": cmd_provider,
        "📧 From & Subjek": cmd_from,
        "📄 HTML Letter": cmd_html,
        "🧩 Template": cmd_template,
        "✉️ Kirim Email": cmd_kirim,
        "📨 Bulk Personal": cmd_bulk,
        "🧪 Tes Koneksi": cmd_tes,
        "📊 Status & Log": cmd_status,
        "❓ Bantuan": cmd_help,
        "🗑 Hapus Data": cmd_hapus,
    }
    if text in menu_map and not await_state:
        await menu_map[text](update, context)
        return

    if not await_state:
        await update.effective_message.reply_text(
            "Pilih menu di bawah ya, tuan — atau ketik /help buat lihat perintah.",
            reply_markup=main_keyboard(),
        )
        return

    # --- guided inputs ---
    if await_state.startswith("key:"):
        prov = await_state.split(":", 1)[1]
        await try_delete(update)
        try:
            creds = parse_key_input(prov, text)
        except SenderError as e:
            await update.effective_message.reply_text(f"❌ {e}\n\n{KEY_HINTS[prov]}")
            return
        # gabung dengan creds lama provider yang sama (mis. Mailgun domain menyusul)
        user = db.get_user(uid)
        old = user.get("creds") or {}
        if user.get("provider") == prov:
            merged = {**old, **{k: v for k, v in creds.items() if v}}
        else:
            merged = creds
        db.save_user(uid, provider=prov, creds=merged)
        context.user_data.pop("await", None)
        file_log(f"key-set user={uid} provider={prov} key={mask(merged.get('api_key') or merged.get('access_key_id') or merged.get('user') or '')}")
        await update.effective_message.reply_text(
            f"✅ Key <b>{html_lib.escape(PROVIDER_LABELS[prov])}</b> tersimpan: "
            f"<code>{html_lib.escape(creds_summary(prov, merged))}</code>\n"
            "Pesan key kamu sudah dihapus. Lanjut 🧪 Tes Koneksi buat mastiin aman.",
            parse_mode=ParseMode.HTML, reply_markup=main_keyboard(),
        )
        return

    if await_state == "from_email":
        if not valid_email(text):
            await update.effective_message.reply_text("Format emailnya belum bener, cuy. Coba lagi: contoh <code>halo@domainmu.com</code>", parse_mode=ParseMode.HTML)
            return
        db.save_user(uid, from_email=text)
        context.user_data["await"] = "from_name"
        await update.effective_message.reply_text(
            "Nama pengirimnya apa? (boleh kosong — kirim <code>-</code> buat lewati)\nContoh: <code>RIUH MAGZ</code>",
            parse_mode=ParseMode.HTML,
        )
        return
    if await_state == "from_name":
        db.save_user(uid, from_name="" if text == "-" else text[:80])
        context.user_data["await"] = "subject"
        await update.effective_message.reply_text("Subjek emailnya apa?")
        return
    if await_state == "subject":
        if not text:
            await update.effective_message.reply_text("Subjek nggak boleh kosong.")
            return
        db.save_user(uid, subject=text[:200])
        context.user_data["await"] = "reply_to"
        await update.effective_message.reply_text(
            "Reply-To (opsional — kirim <code>-</code> buat lewati):", parse_mode=ParseMode.HTML
        )
        return
    if await_state == "reply_to":
        if text != "-" and not valid_email(text):
            await update.effective_message.reply_text("Reply-To harus email valid, atau kirim <code>-</code> buat lewati.", parse_mode=ParseMode.HTML)
            return
        db.save_user(uid, reply_to="" if text == "-" else text)
        context.user_data.pop("await", None)
        user = db.get_user(uid)
        await update.effective_message.reply_text(
            "✅ From &amp; subjek beres.\n\n" + status_text(user),
            parse_mode=ParseMode.HTML, reply_markup=main_keyboard(),
        )
        return

    if await_state == "html_paste":
        if len(text.encode("utf-8")) > MAX_HTML_BYTES:
            await update.effective_message.reply_text("HTML-nya kegedean (maks 200 KB). Upload sebagai file .html aja ya.")
            return
        if "<" not in text:
            await update.effective_message.reply_text(
                "Ini kayaknya bukan HTML (nggak ada tag). Tetap disimpan sebagai teks polos — "
                "kirim ulang kalau mau ganti, atau /cancel."
            )
        db.save_user(uid, html=text, html_name="custom (paste)")
        context.user_data.pop("await", None)
        await update.effective_message.reply_text(
            f"✅ HTML letter tersimpan ({len(text)} karakter). Cek via 📄 HTML Letter → Lihat letter aktif.",
            reply_markup=main_keyboard(),
        )
        return

    if await_state == "template_name":
        user = db.get_user(uid)
        tid = db.save_template(uid, text[:80] or "Tanpa nama", user.get("html") or "")
        context.user_data.pop("await", None)
        await update.effective_message.reply_text(f"✅ Template tersimpan (ID {tid}). Ambil lagi via 🧩 Template.", reply_markup=main_keyboard())
        return

    if await_state == "to_list":
        emails = parse_emails(text)
        bad = [e for e in emails if not valid_email(e)]
        if bad:
            await update.effective_message.reply_text(f"Alamat ini nggak valid: {', '.join(bad[:5])}. Perbaiki lalu kirim ulang.")
            return
        if not emails:
            await update.effective_message.reply_text("Daftar penerima kosong.")
            return
        if len(emails) > MAX_RECIPIENTS:
            await update.effective_message.reply_text(f"Kebanyakan — maks {MAX_RECIPIENTS} penerima per kirim. Kamu kirim {len(emails)}.")
            return
        context.user_data.pop("await", None)
        user = db.get_user(uid)
        context.user_data["pending_send"] = {"to": emails}
        att = context.user_data.get("attachment")
        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton("🚀 Kirim sekarang", callback_data="send:confirm"),
            InlineKeyboardButton("Batal", callback_data="send:cancel"),
        ]])
        await update.effective_message.reply_text(
            "Siap kirim?\n\n"
            f"Provider: <b>{html_lib.escape(PROVIDER_LABELS.get(user.get('provider') or '', ''))}</b>\n"
            f"From: <b>{html_lib.escape(user.get('from_email') or '')}</b>\n"
            f"Ke: <b>{len(emails)} penerima</b> ({html_lib.escape(', '.join(emails[:3]))}{'...' if len(emails) > 3 else ''})\n"
            f"Subjek: {html_lib.escape(user.get('subject') or '')}\n"
            f"Lampiran: {html_lib.escape(att['filename']) if att else 'tidak ada'}",
            parse_mode=ParseMode.HTML, reply_markup=kb,
        )
        return

    if await_state == "bulk_list":
        await handle_bulk_text(update, context, text)
        return

    if await_state == "html_upload":
        await update.effective_message.reply_text("Upload file <code>.html</code>-nya sebagai dokumen ya, bukan teks. Atau /cancel.", parse_mode=ParseMode.HTML)
        return

    await update.effective_message.reply_text("Hmm, langkah ini nggak dikenali. /cancel lalu mulai lagi dari menu ya.")


async def handle_bulk_text(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str):
    uid = update.effective_user.id
    rows = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        if "," in line:
            email, name = line.split(",", 1)
            rows.append((email.strip(), name.strip()))
        elif ";" in line:
            email, name = line.split(";", 1)
            rows.append((email.strip(), name.strip()))
        else:
            rows.append((line, ""))
    bad = [e for e, _ in rows if not valid_email(e)]
    if bad:
        await update.effective_message.reply_text(f"Baris ini nggak valid: {', '.join(bad[:5])}. Format: email atau email,Nama")
        return
    if not rows:
        await update.effective_message.reply_text("Daftar bulk kosong.")
        return
    if len(rows) > MAX_RECIPIENTS:
        await update.effective_message.reply_text(f"Kebanyakan — maks {MAX_RECIPIENTS} per batch. Kamu kirim {len(rows)}. Pecah jadi beberapa batch ya.")
        return
    context.user_data.pop("await", None)
    user = db.get_user(uid)
    context.user_data["pending_bulk"] = {"rows": rows}
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton(f"🚀 Kirim ke {len(rows)} orang", callback_data="bulk:confirm"),
        InlineKeyboardButton("Batal", callback_data="bulk:cancel"),
    ]])
    sample = ", ".join(e for e, _ in rows[:3])
    await update.effective_message.reply_text(
        "Siap bulk personal?\n\n"
        f"Provider: <b>{html_lib.escape(PROVIDER_LABELS.get(user.get('provider') or '', ''))}</b>\n"
        f"From: <b>{html_lib.escape(user.get('from_email') or '')}</b>\n"
        f"Penerima: <b>{len(rows)} orang</b> ({html_lib.escape(sample)}{'...' if len(rows) > 3 else ''})\n"
        f"Subjek: {html_lib.escape(user.get('subject') or '')}\n"
        "Tiap orang dapat email sendiri, {{name}}/{{email}} diganti otomatis.",
        parse_mode=ParseMode.HTML, reply_markup=kb,
    )


async def on_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update):
        await deny(update)
        return
    doc = update.message.document
    if not doc:
        return
    uid = update.effective_user.id
    fname = (doc.file_name or "").lower()
    await_state = context.user_data.get("await")

    try:
        tg_file = await doc.get_file()
        data = bytes(await tg_file.download_as_bytearray())
    except Exception as e:
        await update.effective_message.reply_text(f"File gagal diunduh: {e}")
        return

    # HTML letter upload
    if fname.endswith((".html", ".htm")) or await_state == "html_upload":
        if len(data) > MAX_HTML_BYTES:
            await update.effective_message.reply_text("File HTML kegedean (maks 200 KB).")
            return
        try:
            html_text = data.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            html_text = data.decode("utf-8", errors="replace")
        db.save_user(uid, html=html_text, html_name=doc.file_name or "upload.html")
        context.user_data.pop("await", None)
        await update.effective_message.reply_text(
            f"✅ HTML letter dari <b>{html_lib.escape(doc.file_name or 'file')}</b> tersimpan ({len(html_text)} karakter).",
            parse_mode=ParseMode.HTML, reply_markup=main_keyboard(),
        )
        return

    # Bulk list upload
    if fname.endswith(".txt") and await_state == "bulk_list":
        try:
            text = data.decode("utf-8", errors="replace")
        except Exception:
            text = ""
        await handle_bulk_text(update, context, text)
        return

    # Anything else = attachment for next send
    if len(data) > MAX_ATTACH_BYTES:
        await update.effective_message.reply_text("Lampiran kegedean (maks 5 MB).")
        return
    context.user_data["attachment"] = {
        "filename": doc.file_name or "lampiran",
        "data": data,
        "content_type": doc.mime_type or "application/octet-stream",
    }
    await update.effective_message.reply_text(
        f"📎 Lampiran <b>{html_lib.escape(doc.file_name or 'file')}</b> siap ({len(data) // 1024} KB) — "
        "bakal ikut di kiriman berikutnya (✉️ Kirim Email / 📨 Bulk Personal).",
        parse_mode=ParseMode.HTML,
    )


async def execute_send(update: Update, context: ContextTypes.DEFAULT_TYPE, pending: dict):
    uid = update.effective_user.id
    user = db.get_user(uid)
    to = pending.get("to") or []
    att = context.user_data.pop("attachment", None)
    attachments = [att] if att else []
    msg = await update.effective_message.reply_text("🚀 Lagi ngirim... bentar ya.")
    try:
        m = build_msg(user.get("from_email"), user.get("from_name"), to, [], [],
                      user.get("subject"), user.get("html"), user.get("reply_to") or "")
        out = await run_sync(dispatch, user["provider"], user["creds"], m, attachments)
        db.log_send(uid, user["provider"], ", ".join(to), user.get("subject") or "", "terkirim", out.get("message_id") or "")
        file_log(f"send ok user={uid} provider={user['provider']} to={len(to)} id={out.get('message_id') or '-'}")
        await forward_log(context, f"✉️ Terkirim via {user['provider']} ke {len(to)} penerima. Subjek: {user.get('subject')}")
        mid = f"\nMessage ID: <code>{html_lib.escape(out.get('message_id') or '-')}</code>" if out.get("message_id") else ""
        await msg.edit_text(f"✅ Terkirim ke {len(to)} penerima via {PROVIDER_LABELS.get(user['provider'], user['provider'])}.{mid}",
                            parse_mode=ParseMode.HTML)
    except SenderError as e:
        db.log_send(uid, user.get("provider") or "", ", ".join(to), user.get("subject") or "", "gagal", str(e))
        await msg.edit_text(f"❌ Gagal kirim: {e}")
    except Exception as e:
        db.log_send(uid, user.get("provider") or "", ", ".join(to), user.get("subject") or "", "gagal", str(e))
        await msg.edit_text(f"❌ Gagal kirim: {e}")


async def execute_bulk(update: Update, context: ContextTypes.DEFAULT_TYPE, pending: dict):
    uid = update.effective_user.id
    user = db.get_user(uid)
    rows = pending.get("rows") or []
    att = context.user_data.pop("attachment", None)
    attachments = [att] if att else []
    msg = await update.effective_message.reply_text(f"🚀 Bulk jalan: 0/{len(rows)}...")
    ok, fail = [], []
    for i, (email, name) in enumerate(rows, 1):
        try:
            html = apply_vars(user.get("html") or "", name=name, email=email, subject=user.get("subject") or "")
            subject = apply_vars(user.get("subject") or "", name=name, email=email)
            m = build_msg(user.get("from_email"), user.get("from_name"), [email], [], [],
                          subject, html, user.get("reply_to") or "")
            await run_sync(dispatch, user["provider"], user["creds"], m, attachments)
            ok.append(email)
        except Exception as e:
            fail.append((email, str(e)[:120]))
        if i % 10 == 0 or i == len(rows):
            try:
                await msg.edit_text(f"🚀 Bulk jalan: {i}/{len(rows)} (✅ {len(ok)} ❌ {len(fail)})...")
            except Exception:
                pass
        if i < len(rows):
            await asyncio.sleep(BULK_DELAY)
    db.log_send(uid, user.get("provider") or "", f"bulk {len(ok)}/{len(rows)}",
                user.get("subject") or "", "terkirim" if ok else "gagal",
                f"ok={len(ok)} fail={len(fail)}")
    file_log(f"bulk done user={uid} provider={user.get('provider')} ok={len(ok)} fail={len(fail)}")
    await forward_log(context, f"📨 Bulk selesai via {user.get('provider')}: ✅ {len(ok)} ❌ {len(fail)} dari {len(rows)}.")
    text = f"✅ Bulk selesai: {len(ok)} terkirim, {len(fail)} gagal dari {len(rows)}."
    if fail:
        text += "\n\nGagal:\n" + "\n".join(f"• {e}: {err}" for e, err in fail[:10])
    await msg.edit_text(text)


def main():
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN belum diset. Isi env BOT_TOKEN dari @BotFather di host (jangan di chat).")
    db.init_db()
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("myid", cmd_myid))
    app.add_handler(CommandHandler("cancel", cmd_cancel))
    app.add_handler(CommandHandler("provider", cmd_provider))
    app.add_handler(CommandHandler("from", cmd_from))
    app.add_handler(CommandHandler("html", cmd_html))
    app.add_handler(CommandHandler("template", cmd_template))
    app.add_handler(CommandHandler("kirim", cmd_kirim))
    app.add_handler(CommandHandler("bulk", cmd_bulk))
    app.add_handler(CommandHandler("tes", cmd_tes))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(CommandHandler("hapus", cmd_hapus))
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(MessageHandler(filters.Document.ALL, on_document))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    log.info("Telegram Email Sender Bot jalan (polling).")
    app.run_polling()


if __name__ == "__main__":
    main()
