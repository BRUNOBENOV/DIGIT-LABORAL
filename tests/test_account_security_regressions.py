"""Synthetic account-security regressions; no production data."""
from datetime import UTC, datetime

from app.auth import hash_password, verify_password
from app.models import PasswordResetToken, User, UserSecurity
from app.security_service import create_password_reset, build_totp_secret, verify_totp
from tests.test_labor_suite import web_case, token


def test_password_reset_invalidates_all_old_links(web_case):
    client, db, box, *_ = web_case
    user = box["user"]
    user.password_hash = hash_password("SyntheticOldPassword!99")
    first, raw_first = create_password_reset(db, user, "127.0.0.1")
    second, raw_second = create_password_reset(db, user, "127.0.0.1")
    ids = [first.id, second.id]
    user_id = user.id
    db.commit()
    url = "/reset-password/" + raw_first
    csrf = token(client, url)
    new_password = "SyntheticNewPassword!99"
    result = client.post(url, data={"csrf_token": csrf,
        "password": new_password, "password_confirm": new_password}, follow_redirects=False)
    assert result.status_code == 303, result.text[:400]
    db.expire_all()
    assert verify_password(new_password, db.get(User, user_id).password_hash)
    assert all(db.get(PasswordResetToken, id_).used_at is not None for id_ in ids)
    second_url = "/reset-password/" + raw_second
    result = client.post(second_url, data={"csrf_token": csrf,
        "password": "SyntheticThirdPassword!99", "password_confirm": "SyntheticThirdPassword!99"},
        follow_redirects=False)
    assert result.status_code != 303
    db.expire_all()
    assert verify_password(new_password, db.get(User, user_id).password_hash)


def test_totp_invalid_unicode_or_secret_is_safe():
    assert not verify_totp(build_totp_secret(), "１２３４５６")
    assert not verify_totp("invalid!secret", "123456")


def test_pending_2fa_rejected_after_security_version_changes(web_case):
    client, db, box, *_ = web_case
    user = box["user"]
    user.password_hash = hash_password("SyntheticPassword!99")
    security = UserSecurity(user_id=user.id, totp_enabled=True, totp_secret=build_totp_secret())
    db.add(security)
    db.commit()
    csrf = token(client, "/login")
    response = client.post("/login", data={"csrf_token":csrf,
        "email":user.email, "password":"SyntheticPassword!99"}, follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/login/2fa"
    csrf = token(client, "/login/2fa")
    security.session_version += 1
    db.commit()
    response = client.post("/login/2fa", data={"csrf_token":csrf,"code":"123456"}, follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/login"
