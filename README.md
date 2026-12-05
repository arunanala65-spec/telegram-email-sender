# Telegram Email Sender Bot

Bot Telegram buat kirim email pakai akunmu sendiri — langsung dari chat, tanpa buka dashboard provider.

**Provider:** SendGrid · AWS SES · Resend · Mailjet · Mailgun · Brevo (bonus) · SMTP biasa
**Surat:** HTML letter source — paste kode HTML, upload file `.html`, atau template (bawaan/tersimpan), dengan variabel `{{name}}`, `{{email}}`, `{{subject}}`.

## Fitur

- 🔑 Pilih provider + simpan API key per user (pesan key dihapus otomatis, key ditampilkan masked)
- 📧 Atur From (wajib terverifikasi di provider), nama pengirim, Reply-To, subjek
- 📄 HTML letter: paste / upload `.html` / template, preview teks + unduh source, simpan jadi template
- ✉️ Kirim Email: 1 email ke 1–50 penerima
- 📨 Bulk Personal: upload `.txt` (`email` atau `email,Nama` per baris, maks 50/batch), dikirim 1-per-1 dengan jeda, variabel diganti per penerima
- 📎 Lampiran: kirim file (maks 5 MB) sebelum kirim, otomatis ikut
- 🧪 Tes Koneksi: cek key & kuota (SendGrid credits, SES quota, Resend domains, Mailgun domains, Mailjet key, Brevo account, SMTP login)
- 📊 Status & log kirim terakhir; 🗑 Hapus Data menghapus key/letter/template dari bot

Batas aman bawaan: maks 50 penerima per kirim, HTML maks 200 KB, lampiran maks 5 MB. Patuhi kuota & kebijakan tiap provider, dan hanya kirim ke penerima yang memang mau menerima email kamu.

## Format key

| Provider | Format yang dikirim ke bot |
|---|---|
| SendGrid | `SG.xxxx` |
| Resend | `re_xxxx` |
| Brevo | `xkeysib-xxxx` |
| Mailjet | `apikey:secretkey` |
| Mailgun | `key-xxxx domain us` (atau `eu`) |
| AWS SES | `AKIA...:secretkey ap-south-1` (region opsional) |
| SMTP | `host:port:username:password` (Gmail wajib App Password) |

## Jalankan lokal

```bash
pip install -r requirements.txt
BOT_TOKEN=token_dari_BotFather OWNER_ID=123456789 python main.py
```

## Deploy (gratis)

Bot ini polling biasa (tanpa webhook/port) — cocok buat worker gratis:

- **Deployka / Railway / Render (worker):** deploy repo ini, entrypoint `python main.py` (sudah ada `Procfile`; sengaja tanpa Dockerfile biar auto-builder Deployka yang jalan), isi env `BOT_TOKEN`, `OWNER_ID`, `ALLOWED_USER_IDS`. AWS SES diimplementasikan pakai SigV4 + requests (tanpa boto3) biar ringan di host 128 MB.
- Jangan commit `.env` asli. Token hanya lewat env var host, jangan pernah lewat chat.

## Env

| Var | Wajib | Keterangan |
|---|---|---|
| `BOT_TOKEN` | ✅ | Token dari @BotFather |
| `OWNER_ID` | disarankan | ID Telegram pemilik |
| `ALLOWED_USER_IDS` | disarankan | ID yang boleh pakai (pisah koma). Kosong = semua boleh |
| `LOG_CHAT_ID` | ❌ | Chat tujuan forward log kirim |
| `MAX_RECIPIENTS` | ❌ | Default 50 |
| `BULK_DELAY` | ❌ | Jeda detik antar email bulk, default 1.0 |
| `DB_PATH` | ❌ | Lokasi file SQLite (default `data/sender.db`) |

## Catatan keamanan

- API key tersimpan di SQLite lokal host (mode 600). Host yang kamu pakai = pihak yang bisa membaca key itu — pakai host yang kamu percaya, dan hapus data dari bot (`/hapus`) kalau pindah host.
- Log (`logs/sender.log` + tabel `send_log`) tidak berisi key.
- From wajib terverifikasi di provider; AWS SES sandbox hanya bisa kirim ke alamat terverifikasi.

## Tes

```bash
python test_senders.py
```

Semua tes memakai mock — tidak ada email beneran yang terkirim.
