"""
Built-in HTML letter templates + variable replacement.
Variables: {{name}}, {{email}}, {{subject}} — diganti per penerima
saat kirim bulk personal. Di kirim biasa, {{name}} diganti nama
penerima kalau diisi, sisanya dibiarkan apa adanya.
"""

BUILTIN = {
    "simple": {
        "name": "Simple Letter",
        "html": """<!DOCTYPE html>
<html><head><meta charset="utf-8"></head>
<body style="font-family:Arial,sans-serif;color:#222;line-height:1.6;max-width:600px;margin:0 auto;padding:24px">
<h2>Halo {{name}},</h2>
<p>Ini isi surat kamu. Ganti paragraf ini dengan pesanmu sendiri.</p>
<p>Salam,<br>Tim Kami</p>
</body></html>""",
    },
    "promo": {
        "name": "Promo / Penawaran",
        "html": """<!DOCTYPE html>
<html><head><meta charset="utf-8"></head>
<body style="font-family:Arial,sans-serif;color:#222;line-height:1.6;max-width:600px;margin:0 auto;padding:24px">
<div style="background:#111827;color:#fff;padding:20px;border-radius:12px;text-align:center">
<h1 style="margin:0">Penawaran Spesial</h1>
<p style="margin:8px 0 0">Khusus buat kamu, {{name}}!</p>
</div>
<p style="margin-top:20px">Tulis detail promo kamu di sini: diskon, periode, syarat.</p>
<p style="text-align:center;margin:24px 0">
<a href="https://example.com" style="background:#2563eb;color:#fff;padding:12px 28px;border-radius:8px;text-decoration:none;font-weight:bold">Lihat Promo</a>
</p>
<p style="color:#6b7280;font-size:13px">Email ini dikirim ke {{email}}. Abaikan kalau bukan kamu.</p>
</body></html>""",
    },
    "newsletter": {
        "name": "Newsletter",
        "html": """<!DOCTYPE html>
<html><head><meta charset="utf-8"></head>
<body style="font-family:Georgia,serif;color:#1f2937;line-height:1.7;max-width:620px;margin:0 auto;padding:24px">
<h1 style="border-bottom:3px solid #111827;padding-bottom:10px">Newsletter Mingguan</h1>
<p>Halo {{name}}, ini kabar terbaru minggu ini.</p>
<h3>Judul Artikel 1</h3>
<p>Ringkasan singkat artikel pertama...</p>
<h3>Judul Artikel 2</h3>
<p>Ringkasan singkat artikel kedua...</p>
<p style="color:#6b7280;font-size:13px">Sampai jumpa minggu depan!</p>
</body></html>""",
    },
    "invoice": {
        "name": "Invoice / Tagihan",
        "html": """<!DOCTYPE html>
<html><head><meta charset="utf-8"></head>
<body style="font-family:Arial,sans-serif;color:#222;line-height:1.6;max-width:600px;margin:0 auto;padding:24px">
<h2>Invoice</h2>
<p>Halo {{name}}, berikut rincian tagihan kamu:</p>
<table style="width:100%;border-collapse:collapse">
<tr><td style="border:1px solid #ddd;padding:8px">Item</td><td style="border:1px solid #ddd;padding:8px">Rp 0</td></tr>
<tr><td style="border:1px solid #ddd;padding:8px"><b>Total</b></td><td style="border:1px solid #ddd;padding:8px"><b>Rp 0</b></td></tr>
</table>
<p style="margin-top:16px">Terima kasih sudah memakai layanan kami.</p>
</body></html>""",
    },
    "otp": {
        "name": "Kode Verifikasi (OTP)",
        "html": """<!DOCTYPE html>
<html><head><meta charset="utf-8"></head>
<body style="font-family:Arial,sans-serif;color:#222;line-height:1.6;max-width:520px;margin:0 auto;padding:24px;text-align:center">
<h2>Kode Verifikasi</h2>
<p>Halo {{name}}, kode verifikasi kamu:</p>
<p style="font-size:32px;letter-spacing:8px;font-weight:bold;background:#f3f4f6;padding:16px;border-radius:10px">123456</p>
<p style="color:#6b7280;font-size:13px">Kode berlaku 10 menit. Jangan bagikan ke siapa pun.</p>
</body></html>""",
    },
}


def apply_vars(html: str, name: str = "", email: str = "", subject: str = "") -> str:
    out = html or ""
    out = out.replace("{{name}}", name or "Kak")
    out = out.replace("{{email}}", email or "")
    out = out.replace("{{subject}}", subject or "")
    return out
