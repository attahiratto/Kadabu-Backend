# tests/test_phase2_signin.py
"""Guide acceptance tests "Sign-in and roles", plus audit fixes C1, C3, H2, H5, H7, M8, M15, M16."""

from datetime import timedelta

import pytest
from sqlalchemy import func, select, update

from app.auth.hashing import token_digest
from app.auth.otp import issue_code
from app.auth.sessions import now
from app.extensions import db
from app.models import Notification, OtpCode, Session, User, UserRole
from tests.conftest import ORIGIN, admin_sign_in, last_code, sign_in

OWNER = "+2348030001002"
MUSA = "+2348030001003"  # admin + po
ABDULLAHI = "+2348030001012"  # po
HAUWA = "+2348030001006"  # manager, Maiduguri
SANI = "+2348030001007"  # manager, Kaduna
FATIMA = "+2348030001009"  # manager, not joined, invite KD7Q2M
AISHA = "+2348030001010"  # pos, Maiduguri
API = "/api/v1"


def post(c, path, body=None):
    return c.post(API + path, json=body or {}, headers=ORIGIN)


def patch(c, path, body):
    return c.patch(API + path, json=body, headers=ORIGIN)


def user(phone):
    return db.session.execute(select(User).where(User.phone == phone, User.removed_at.is_(None))).scalar_one()


# ---- SMS codes (C1) ----


def test_unknown_phone_same_response_and_no_sms(app, client, seeded):
    known = post(client, "/auth/otp/send", {"phone": "0803 000 1002"})
    unknown = post(client, "/auth/otp/send", {"phone": "0803 999 9999"})
    assert known.status_code == unknown.status_code == 200
    assert known.json == unknown.json
    assert [to for to, _ in app.extensions["sms_outbox"]] == [OWNER]


def test_code_is_six_digits_and_stored_hashed(app, client, seeded):
    post(client, "/auth/otp/send", {"phone": OWNER})
    code = last_code(app, OWNER)
    assert len(code) == 6
    row = db.session.execute(select(OtpCode)).scalar_one()
    assert code not in row.code_hash and row.code_hash.startswith("$argon2id$")


def test_four_digit_code_refused(app, client, seeded):
    post(client, "/auth/otp/send", {"phone": OWNER})
    assert post(client, "/auth/otp/verify", {"phone": OWNER, "code": "1234"}).status_code == 400


def test_five_wrong_tries_lock_the_code(app, client, seeded):
    post(client, "/auth/otp/send", {"phone": OWNER})
    good = last_code(app, OWNER)
    bad = "000000" if good != "000000" else "111111"
    for _ in range(5):
        assert post(client, "/auth/otp/verify", {"phone": OWNER, "code": bad}).json["error"]["code"] == "CODE_WRONG"
    r = post(client, "/auth/otp/verify", {"phone": OWNER, "code": good})
    assert r.status_code == 401 and r.json["error"]["code"] == "CODE_EXPIRED"


def test_daily_cap_across_codes(app, client, seeded):
    """10 wrong tries a day per phone in total, however many codes are sent."""
    for _ in range(2):
        issue_code(OWNER, "signin")
        for _ in range(5):
            post(client, "/auth/otp/verify", {"phone": OWNER, "code": "000000"})
    issue_code(OWNER, "signin")
    r = post(client, "/auth/otp/verify", {"phone": OWNER, "code": last_code(app, OWNER)})
    assert r.status_code == 429
    alerts = db.session.execute(select(Notification).where(Notification.user_id == user(MUSA).id)).scalars().all()
    assert any("locked" in n.text for n in alerts)


def test_only_newest_code_works(app, client, seeded):
    issue_code(OWNER, "signin")
    first = last_code(app, OWNER)
    issue_code(OWNER, "signin")
    second = last_code(app, OWNER)
    if first != second:
        assert post(client, "/auth/otp/verify", {"phone": OWNER, "code": first}).status_code == 401
    assert post(client, "/auth/otp/verify", {"phone": OWNER, "code": second}).status_code == 200


def test_expired_code_refused(app, client, seeded):
    post(client, "/auth/otp/send", {"phone": OWNER})
    db.session.execute(update(OtpCode).values(expires_at=now() - timedelta(seconds=1)))
    db.session.commit()
    r = post(client, "/auth/otp/verify", {"phone": OWNER, "code": last_code(app, OWNER)})
    assert r.json["error"]["code"] == "CODE_EXPIRED"


def test_send_limit_per_phone_is_same_for_unknown_phones(app, client, seeded):
    for phone in (OWNER, "+2348039999999"):
        codes = [post(client, "/auth/otp/send", {"phone": phone}).status_code for _ in range(4)]
        assert codes == [200, 200, 200, 429]


def test_dev_code_only_in_dev(app, client, seeded):
    app.config["OTP_DEV_CODE"] = "999999"
    try:
        post(client, "/auth/otp/send", {"phone": OWNER})
        assert post(client, "/auth/otp/verify", {"phone": OWNER, "code": "999999"}).status_code == 200
        cfg = app.extensions["kadabu_config"]
        cfg.APP_ENV = "staging"
        c2 = app.test_client()
        post(c2, "/auth/otp/send", {"phone": SANI})
        assert post(c2, "/auth/otp/verify", {"phone": SANI, "code": "999999"}).status_code == 401
    finally:
        app.config["OTP_DEV_CODE"] = None
        app.extensions["kadabu_config"].APP_ENV = "test"


# ---- Sessions (H5) ----


def test_session_cookie_flags_and_hashed_token(app, seeded):
    c = app.test_client()
    post(c, "/auth/otp/send", {"phone": OWNER})
    r = post(c, "/auth/otp/verify", {"phone": OWNER, "code": last_code(app, OWNER)})
    cookie = r.headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie
    token = cookie.split("kadabu_session=")[1].split(";")[0]
    s = db.session.execute(select(Session)).scalar_one()
    assert s.token_hash == token_digest(token) and token not in s.token_hash
    assert r.json["activeRole"] == "owner"
    assert c.get(API + "/me").json["user"]["phone"] == OWNER


def test_logout_ends_session(app, seeded):
    c = sign_in(app, OWNER)
    assert post(c, "/auth/logout").status_code == 200
    assert c.get(API + "/me").status_code == 401


def test_forged_cookie_rejected(app, client, seeded):
    client.set_cookie("kadabu_session", "x" * 43)
    assert client.get(API + "/me").status_code == 401


# ---- Invites ----


def test_invite_works_once_sets_joined_and_notifies_admins(app, client, seeded):
    assert user(FATIMA).joined_at is None
    post(client, "/auth/otp/send", {"phone": FATIMA})
    assert last_code(app, FATIMA) is None  # not joined: normal sign-in sends nothing
    post(client, "/auth/invite", {"phone": FATIMA, "inviteCode": "kd7q2m"})
    r = post(client, "/auth/otp/verify", {"phone": FATIMA, "code": last_code(app, FATIMA)})
    assert r.status_code == 200 and r.json["activeRole"] == "manager"
    db.session.expire_all()
    fatima = user(FATIMA)
    assert fatima.joined_at is not None and fatima.invite_code_hash is None
    assert db.session.execute(
        select(Notification).where(Notification.kind == "joined", Notification.user_id == user(MUSA).id)
    ).scalar_one()
    app.extensions["sms_outbox"].clear()
    post(client, "/auth/invite", {"phone": FATIMA, "inviteCode": "KD7Q2M"})
    assert last_code(app, FATIMA) is None


def test_wrong_invite_sends_nothing(app, client, seeded):
    r = post(client, "/auth/invite", {"phone": FATIMA, "inviteCode": "AAAAAA"})
    assert r.status_code == 200 and last_code(app, FATIMA) is None


# ---- Roles and Admin sign-in ----


def test_admin_only_user_refused_normal_signin(app, client, seeded):
    u = user(SANI)
    u.role_rows = [UserRole(role="admin")]
    db.session.commit()
    post(client, "/auth/otp/send", {"phone": SANI})
    r = post(client, "/auth/otp/verify", {"phone": SANI, "code": last_code(app, SANI)})
    assert r.status_code == 403 and r.json["error"]["code"] == "ADMIN_SIGNIN_REQUIRED"


def test_musa_signs_in_as_po_and_admin_needs_pin(app, seeded):
    c = sign_in(app, MUSA)
    assert c.get(API + "/me").json["activeRole"] == "po"
    r = post(c, "/auth/role", {"role": "admin"})
    assert r.status_code == 403 and r.json["error"]["code"] == "PIN_REQUIRED"
    assert post(c, "/auth/role", {"role": "admin", "pin": "9999"}).json["error"]["code"] == "PIN_WRONG"
    assert post(c, "/auth/role", {"role": "admin", "pin": "1234"}).status_code == 200
    assert c.get(API + "/users").status_code == 200


def test_cannot_switch_to_role_not_held(app, seeded):
    c = sign_in(app, ABDULLAHI)
    assert post(c, "/auth/role", {"role": "owner"}).status_code == 403


def test_admin_pin_then_code(app, seeded):
    c = admin_sign_in(app, MUSA)
    assert c.get(API + "/users").status_code == 200


def test_admin_verification_expires(app, seeded):
    c = admin_sign_in(app, MUSA)
    db.session.execute(update(Session).values(admin_verified_until=now() - timedelta(minutes=1)))
    db.session.commit()
    r = c.get(API + "/users")
    assert r.status_code == 403 and r.json["error"]["code"] == "PIN_REQUIRED"


def test_pin_set_only_after_sms_code(app, client, seeded):
    """Audit H2: knowing the phone is not enough to set an Admin's first PIN."""
    musa = user(MUSA)
    musa.pin_hash = None
    db.session.commit()
    attacker = app.test_client()
    r = post(attacker, "/auth/admin/pin", {"phone": MUSA, "pin": "4321"})
    assert r.status_code == 200 and r.json["next"] == "code"  # SMS goes to the real Admin
    assert post(attacker, "/auth/admin/pin/set", {"pin": "4321", "pinRepeat": "4321"}).status_code == 401
    db.session.expire_all()
    assert user(MUSA).pin_hash is None
    # The real Admin has the SMS:
    r = post(client, "/auth/otp/verify", {"phone": MUSA, "code": last_code(app, MUSA)})
    assert r.json["pinSetupRequired"] is True and r.json["activeRole"] is None
    assert client.get(API + "/users").status_code == 403
    assert post(client, "/auth/admin/pin/set", {"pin": "2468", "pinRepeat": "2469"}).status_code == 400
    r = post(client, "/auth/admin/pin/set", {"pin": "2468", "pinRepeat": "2468"})
    assert r.status_code == 200 and r.json["activeRole"] == "admin"
    assert client.get(API + "/users").status_code == 200


def test_pin_tries_limited_per_phone_and_ip(app, client, seeded):
    codes = [post(client, "/auth/admin/pin", {"phone": MUSA, "pin": "0000"}).status_code for _ in range(6)]
    assert codes == [401] * 5 + [429]


def test_non_admin_pin_attempt_looks_like_wrong_pin(app, client, seeded):
    r = post(client, "/auth/admin/pin", {"phone": ABDULLAHI, "pin": "1234"})
    assert r.json["error"]["code"] == "PIN_WRONG" and last_code(app, ABDULLAHI) is None


# ---- People: Admin safeguards (C3, M15) ----


def test_admin_cannot_change_own_roles(app, seeded):
    c = admin_sign_in(app, MUSA)
    mid = str(user(MUSA).id)
    assert patch(c, f"/users/{mid}", {"roles": ["po"]}).json["error"]["code"] == "NOT_YOUR_DECISION"
    assert patch(c, f"/users/{mid}", {"roles": ["admin", "po", "owner"]}).status_code == 403
    assert c.delete(f"{API}/users/{mid}", headers=ORIGIN).status_code == 403


def test_last_owner_and_last_admin_cannot_be_removed(app, seeded):
    c = admin_sign_in(app, MUSA)
    owner_id = str(user(OWNER).id)
    r = c.delete(f"{API}/users/{owner_id}", headers=ORIGIN)
    assert r.status_code == 409 and r.json["error"]["code"] == "LAST_OF_ROLE"
    # A second admin cannot remove Musa's admin role if Musa is the only other one... add Abdullahi as admin first.
    a = user(ABDULLAHI)
    a.role_rows.append(UserRole(role="admin"))
    a.pin_hash = user(MUSA).pin_hash
    db.session.commit()
    c2 = admin_sign_in(app, ABDULLAHI)
    assert patch(c2, f"/users/{user(MUSA).id}", {"roles": ["po"]}).status_code == 200
    r = patch(c, f"/users/{a.id}", {"roles": ["po"]})  # Musa's session lost admin
    assert r.status_code in (401, 403)
    assert (
        db.session.execute(select(func.count()).select_from(UserRole).where(UserRole.role == "admin")).scalar_one() == 1
    )


def test_removing_user_ends_their_sessions(app, seeded):
    victim = sign_in(app, ABDULLAHI)
    assert victim.get(API + "/me").status_code == 200
    c = admin_sign_in(app, MUSA)
    assert c.delete(f"{API}/users/{user(ABDULLAHI).id}", headers=ORIGIN).status_code == 200
    assert victim.get(API + "/me").status_code == 401
    app.extensions["sms_outbox"].clear()
    post(app.test_client(), "/auth/otp/send", {"phone": ABDULLAHI})
    assert last_code(app, ABDULLAHI) is None  # removed users can't sign in


def test_removing_role_ends_sessions(app, seeded):
    victim = sign_in(app, MUSA)
    # Musa can't edit himself; make Abdullahi an admin to edit Musa
    a = user(ABDULLAHI)
    a.role_rows.append(UserRole(role="admin"))
    a.pin_hash = user(MUSA).pin_hash
    db.session.commit()
    c = admin_sign_in(app, ABDULLAHI)
    assert patch(c, f"/users/{user(MUSA).id}", {"roles": ["admin"]}).status_code == 200
    assert victim.get(API + "/me").status_code == 401


def test_owner_phone_change_needs_owner_approval_and_new_number_code(app, seeded):
    owner_session = sign_in(app, OWNER)
    c = admin_sign_in(app, MUSA)
    attacker_phone = "+2348039990000"
    r = patch(c, f"/users/{user(OWNER).id}", {"phone": attacker_phone})
    assert r.status_code == 200 and r.json["pendingApprovals"]
    db.session.expire_all()
    assert user(OWNER).phone == OWNER  # nothing changed yet
    assert any(to == OWNER and "change the phone number" in t for to, t in app.extensions["sms_outbox"])
    # The new number cannot sign in before an Owner approves.
    post(app.test_client(), "/auth/otp/send", {"phone": attacker_phone})
    assert last_code(app, attacker_phone) is None
    # The Admin can't approve their own request (and isn't an owner anyway).
    req_id = r.json["pendingApprovals"][0]
    assert post(c, f"/user-changes/{req_id}/decide", {"approve": True}).status_code == 403
    # The Owner approves; then the new number signs in and old sessions end.
    assert post(owner_session, f"/user-changes/{req_id}/decide", {"approve": True}).json["status"] == "approved"
    new = sign_in(app, attacker_phone)
    assert new.get(API + "/me").json["user"]["phone"] == attacker_phone
    assert owner_session.get(API + "/me").status_code == 401


def test_owner_can_reject_phone_change(app, seeded):
    owner_session = sign_in(app, OWNER)
    c = admin_sign_in(app, MUSA)
    req_id = patch(c, f"/users/{user(OWNER).id}", {"phone": "+2348039990000"}).json["pendingApprovals"][0]
    assert post(owner_session, f"/user-changes/{req_id}/decide", {"approve": False}).json["status"] == "rejected"
    post(app.test_client(), "/auth/otp/send", {"phone": "+2348039990000"})
    assert last_code(app, "+2348039990000") is None


def test_staff_phone_change_needs_owner_approval_and_code_from_new_number(app, seeded):
    owner_session = sign_in(app, OWNER)
    c = admin_sign_in(app, MUSA)
    r = patch(c, f"/users/{user(SANI).id}", {"phone": "0803 777 0001"})
    assert r.status_code == 200
    db.session.expire_all()
    assert user(SANI).phone == SANI
    post(app.test_client(), "/auth/otp/send", {"phone": "+2348037770001"})
    assert last_code(app, "+2348037770001") is None  # not before an Owner approves
    assert (
        post(owner_session, f"/user-changes/{r.json['pendingApprovals'][0]}/decide", {"approve": True}).status_code
        == 200
    )
    new = sign_in(app, "+2348037770001")
    assert new.get(API + "/me").json["user"]["name"] == "Sani Danjuma"
    assert any("phone number was changed" in n.text for n in db.session.execute(select(Notification)).scalars())


def test_granting_owner_needs_owner_approval(app, seeded):
    owner_session = sign_in(app, OWNER)
    c = admin_sign_in(app, MUSA)
    r = patch(c, f"/users/{user(ABDULLAHI).id}", {"roles": ["po", "owner"]})
    assert r.status_code == 200 and r.json["user"]["roles"] == ["po"]
    req_id = r.json["pendingApprovals"][0]
    assert post(owner_session, f"/user-changes/{req_id}/decide", {"approve": True}).json["status"] == "applied"
    db.session.expire_all()
    assert user(ABDULLAHI).roles == {"po", "owner"}


def test_creating_user_returns_invite_once_and_warnings(app, seeded):
    c = admin_sign_in(app, MUSA)
    wh = str(user(HAUWA).warehouse_id)
    r = post(
        c, "/users", {"name": "New Person", "phone": "0803 555 0001", "roles": ["po", "manager"], "warehouseId": wh}
    )
    assert r.status_code == 201
    assert len(r.json["inviteCode"]) == 6 and r.json["warnings"]
    assert post(c, "/users", {"name": "Dup", "phone": "0803 555 0001", "roles": ["po"]}).status_code == 409
    assert post(c, "/users", {"name": "No WH", "phone": "0803 555 0002", "roles": ["pos"]}).status_code == 400
    owner_notes = db.session.execute(select(Notification).where(Notification.user_id == user(OWNER).id)).scalars().all()
    assert any("Procurement Officer" in n.text for n in owner_notes)


def test_warehouse_change_ends_sessions(app, seeded):
    victim = sign_in(app, HAUWA)
    c = admin_sign_in(app, MUSA)
    kaduna = str(user(SANI).warehouse_id)
    assert patch(c, f"/users/{user(HAUWA).id}", {"warehouseId": kaduna}).status_code == 200
    assert victim.get(API + "/me").status_code == 401


# ---- Permissions matrix: every "—" cell for people and setup ----


@pytest.mark.parametrize("phone", [OWNER, ABDULLAHI, HAUWA, AISHA])
def test_non_admins_get_403_on_admin_endpoints(app, seeded, phone):
    c = sign_in(app, phone)
    uid = str(user(SANI).id)
    calls = [
        c.get(API + "/users"),
        post(c, "/users", {"name": "X", "phone": "0803 555 0009", "roles": ["po"]}),
        patch(c, f"/users/{uid}", {"name": "Y"}),
        c.delete(f"{API}/users/{uid}", headers=ORIGIN),
        post(c, f"/users/{uid}/invite-code"),
        post(c, "/warehouses", {"name": "W", "state": "S", "city": "C"}),
        post(c, "/products", {"name": "P", "priceNaira": 1}),
        post(c, "/expense-types", {"name": "E"}),
    ]
    assert [r.status_code for r in calls] == [403] * len(calls)


def test_everyone_can_read_products_and_warehouses(app, seeded):
    for phone in (OWNER, ABDULLAHI, HAUWA, AISHA):
        c = sign_in(app, phone)
        assert c.get(API + "/products").status_code == 200
        assert c.get(API + "/warehouses").status_code == 200


def test_expense_types_hidden_from_manager_and_pos(app, seeded):
    assert sign_in(app, HAUWA).get(API + "/expense-types").status_code == 403
    assert sign_in(app, ABDULLAHI).get(API + "/expense-types").status_code == 200


def test_not_signed_in_gets_401(client, seeded):
    assert client.get(API + "/users").status_code == 401


# ---- Setup and strict validation (M5) ----


@pytest.mark.parametrize("price", ["12500", 12500.5, True, -1])
def test_money_must_be_whole_naira(app, seeded, price):
    c = admin_sign_in(app, MUSA)
    r = post(c, "/products", {"name": "Bad", "priceNaira": price})
    assert r.status_code == 400 and r.json["error"]["code"] == "VALIDATION"


def test_unknown_fields_refused(app, seeded):
    c = admin_sign_in(app, MUSA)
    assert post(c, "/products", {"name": "X", "priceNaira": 1, "isAdmin": True}).status_code == 400


def test_product_crud_and_archive_rules(app, seeded):
    c = admin_sign_in(app, MUSA)
    p = post(c, "/products", {"name": "Juice", "priceNaira": 9000}).json
    assert patch(c, f"/products/{p['id']}", {"priceNaira": 9500}).json["priceNaira"] == 9500
    assert c.delete(f"{API}/products/{p['id']}", headers=ORIGIN).status_code == 200
    assert all(x["id"] != p["id"] for x in c.get(API + "/products").json["items"])


def test_warehouse_with_staff_cannot_be_archived(app, seeded):
    c = admin_sign_in(app, MUSA)
    wh = str(user(HAUWA).warehouse_id)
    r = c.delete(f"{API}/warehouses/{wh}", headers=ORIGIN)
    assert r.status_code == 409 and r.json["error"]["code"] == "IN_USE"


def test_every_change_is_audited(app, seeded):
    from app.models import AuditLog

    c = admin_sign_in(app, MUSA)
    post(c, "/expense-types", {"name": "Parking"})
    row = db.session.execute(select(AuditLog).where(AuditLog.action == "expense_type.create")).scalar_one()
    assert row.actor_id == user(MUSA).id and row.actor_role == "admin"
