"""
Unit tests tanpa kirim email beneran — semua HTTP/SMTP/SES di-mock.
Jalankan: python -m pytest test_senders.py -q   (atau: python test_senders.py)
"""
import sys
from unittest.mock import MagicMock, patch

sys.path.insert(0, ".")
import senders
from senders import SenderError, build_msg, html_to_text, valid_email
from templates import apply_vars


def make_msg(**kw):
    base = dict(from_email="halo@domainku.com", from_name="Tes",
                to=["a@mail.com"], cc=[], bcc=[], subject="Halo {{name}}",
                html="<p>Halo {{name}} ({{email}})</p>", reply_to="")
    base.update(kw)
    return build_msg(**base)


def test_valid_email():
    assert valid_email("a@mail.com")
    assert not valid_email("bukan-email")
    assert not valid_email("")


def test_html_to_text():
    assert html_to_text("<p>Halo<br>dunia</p>") == "Halo\ndunia"


def test_apply_vars():
    out = apply_vars("<p>{{name}} {{email}} {{subject}}</p>", name="Budi", email="b@mail.com", subject="Promo")
    assert out == "<p>Budi b@mail.com Promo</p>"


def test_build_msg_rejects_bad_from():
    try:
        make_msg(from_email="jelek")
        assert False, "harusnya error"
    except SenderError:
        pass


def test_build_msg_rejects_empty_subject():
    try:
        make_msg(subject="  ")
        assert False, "harusnya error"
    except SenderError:
        pass


def test_sendgrid_payload():
    m = make_msg()
    fake = MagicMock(ok=True, status_code=202, text="")
    fake.json.return_value = {}
    with patch("senders.requests.post", return_value=fake) as p:
        out = senders.send_sendgrid({"api_key": "SG.test"}, m, [])
    assert out["ok"]
    url = p.call_args[0][0]
    assert url == "https://api.sendgrid.com/v3/mail/send"
    payload = p.call_args[1]["json"]
    assert payload["from"]["email"] == "halo@domainku.com"
    assert payload["personalizations"][0]["to"] == [{"email": "a@mail.com"}]


def test_resend_payload():
    m = make_msg()
    fake = MagicMock(ok=True, status_code=200, text='{"id":"re_1"}')
    fake.json.return_value = {"id": "re_1"}
    with patch("senders.requests.post", return_value=fake) as p:
        out = senders.send_resend({"api_key": "re_test"}, m, [])
    assert out["message_id"] == "re_1"
    assert p.call_args[0][0] == "https://api.resend.com/emails"


def test_mailjet_payload():
    m = make_msg()
    fake = MagicMock(ok=True, status_code=200, text="{}")
    fake.json.return_value = {"Messages": [{"To": [{"MessageID": 42}]}]}
    with patch("senders.requests.post", return_value=fake) as p:
        out = senders.send_mailjet({"api_key": "ak", "secret_key": "sk"}, m, [])
    assert out["message_id"] == "42"
    payload = p.call_args[1]["json"]
    assert payload["Messages"][0]["HTMLPart"] == m["html"]


def test_mailgun_requires_domain():
    m = make_msg()
    try:
        senders.send_mailgun({"api_key": "key-x", "domain": ""}, m, [])
        assert False, "harusnya error"
    except SenderError:
        pass


def test_mailgun_payload():
    m = make_msg()
    fake = MagicMock(ok=True, status_code=200, text='{"id":"<mg1>"}')
    fake.json.return_value = {"id": "<mg1>"}
    with patch("senders.requests.post", return_value=fake) as p:
        out = senders.send_mailgun({"api_key": "key-x", "domain": "mg.domainku.com", "region": "us"}, m, [])
    assert out["message_id"] == "<mg1>"
    assert "mg.domainku.com/messages" in p.call_args[0][0]


def test_smtp_mock():
    m = make_msg()
    with patch("senders.smtplib.SMTP") as cls:
        inst = cls.return_value.__enter__.return_value
        out = senders.send_smtp({"host": "smtp.x.com", "port": "587", "user": "u", "pass": "p"}, m, [])
    assert out["ok"]
    inst.login.assert_called_once_with("u", "p")
    inst.send_message.assert_called_once()


def test_ses_mock():
    import xml.etree.ElementTree as ET
    m = make_msg()
    root = ET.fromstring(
        '<SendEmailResponse xmlns="https://email.amazonaws.com/doc/2010-12-01/">'
        "<SendEmailResult><MessageId>ses-1</MessageId></SendEmailResult></SendEmailResponse>"
    )
    with patch("senders._ses_call", return_value=(200, root, "")) as c:
        out = senders.send_ses({"access_key_id": "AKIA", "secret_access_key": "s"}, m, [])
    assert out["message_id"] == "ses-1"
    # SendEmail params must carry destination + subject + html
    params = c.call_args[0][4]
    assert params["Destination.ToAddresses.member.1"] == "a@mail.com"
    assert params["Message.Subject.Data"] == m["subject"]


def test_http_error_surfaces():
    m = make_msg()
    fake = MagicMock(ok=False, status_code=401, text="unauthorized")
    with patch("senders.requests.post", return_value=fake):
        try:
            senders.send_sendgrid({"api_key": "SG.bad"}, m, [])
            assert False, "harusnya error"
        except SenderError as e:
            assert "401" in str(e)


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in fns:
        try:
            fn()
            print(f"PASS {fn.__name__}")
        except Exception as e:
            failed += 1
            print(f"FAIL {fn.__name__}: {e}")
    print(f"\n{len(fns) - failed}/{len(fns)} passed")
    sys.exit(1 if failed else 0)
