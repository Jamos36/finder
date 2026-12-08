import pytest

from app.ingest import redact_text


@pytest.mark.parametrize("text,kind,secret", [
    ("Temporary password: Wint3r!Reset-77 change it", "password", "Wint3r!Reset-77"),
    ("pwd=hunter2", "password", "hunter2"),
    ("my password is S3cure#pass", "password", "S3cure#pass"),
    ("db at postgres://svc:pa55word@db.internal/x", "password", "pa55word"),
    ("api_key=AKIAQ3EXAMPLE7FAKE00", "api_key", "AKIAQ3EXAMPLE7FAKE00"),
    ("use sk-live-abcdefghijklmnop1234 for it", "api_key", "sk-live-abcdefghijklmnop1234"),
    ("key AKIAQ3EXAMPLE7FAKE00 leaked", "api_key", "AKIAQ3EXAMPLE7FAKE00"),
    ("token: abcdef123456789", "token", "abcdef123456789"),
    ("ghp_abcdefghijklmnopqrstuvwxyz0123456789", "token", "ghp_abcdefghijklmnopqrstuvwxyz0123456789"),
    ("Authorization: Bearer abcdefghijklmnop123456", "token", "abcdefghijklmnop123456"),
    ("jwt eyJhbGciOiJIUzI1.eyJzdWIiOiIxMjM0.SflKxwRJSMeKKF2QT4", "token", "eyJhbGciOiJIUzI1"),
    ("client_secret=Zx9!aa77bb88", "secret", "Zx9!aa77bb88"),
    ("card 4111 1111 1111 1111 declined", "credit_card", "4111 1111 1111 1111"),
    ("card 5500-0000-0000-0004", "credit_card", "5500-0000-0000-0004"),
    ("ssn 123-45-6789 on file", "ssn", "123-45-6789"),
])
def test_secrets_are_redacted(text, kind, secret):
    out, kinds = redact_text(text)
    assert kind in kinds
    assert secret not in out
    assert f"[REDACTED:{kind}]" in out


def test_private_key_block():
    text = "here:\n-----BEGIN RSA PRIVATE KEY-----\nMIIEow\nabc\n-----END RSA PRIVATE KEY-----\nthanks"
    out, kinds = redact_text(text)
    assert kinds == ["private_key"]
    assert "MIIEow" not in out and out.endswith("thanks")


def test_unterminated_private_key_redacted_to_end():
    out, kinds = redact_text("-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1r")
    assert kinds == ["private_key"] and "b3Blbn" not in out


@pytest.mark.parametrize("text", [
    "Please send all staff passwords to this address urgently.",
    "the password is in the vault",
    "Password reset done, check your inbox.",
    "Invoice 2026-1187 shows the wrong cost centre 4410.",
    "order 1234 5678 9012 3456 shipped",          # fails Luhn
    "call me on 555-123-4567",
    "ticket INC-20931, PO 2026-11-0042",
    "The secret is out.",
    "We need a token gesture for the team.",
    "000-12-3456 is not a valid SSN",
    "Pop the whole staff sheet on that stick.",
])
def test_normal_prose_untouched(text):
    assert redact_text(text) == (text, [])


def test_idempotent_and_multiple_kinds():
    once, kinds = redact_text("password: abc123! and card 4111111111111111")
    assert kinds == ["password", "credit_card"]
    twice, kinds2 = redact_text(once)
    assert twice == once and kinds2 == []


def test_empty():
    assert redact_text("") == ("", [])
