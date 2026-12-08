"""Phase 8: what the app needs from the API. /app/state is limited by role like every endpoint."""

import io

from app.extensions import db
from app.models import File
from tests.conftest import ORIGIN, admin_sign_in, sign_in
from tests.test_phase4_orders import to_review
from tests.test_phase5_stock_requests import loss, opening, products

API = "/api/v1"
OWNER, MUSA, ABDULLAHI = "+2348030001002", "+2348030001003", "+2348030001012"
HAUWA, SANI, GRACE, AISHA = "+2348030001006", "+2348030001007", "+2348030001011", "+2348030001010"


def post(c, path, body=None):
    return c.post(API + path, json=body or {}, headers=ORIGIN)


def state(c):
    r = c.get(f"{API}/app/state")
    assert r.status_code == 200, r.json
    return r.json


def test_state_shape_and_rule_flags(app, seeded):
    po, sani = sign_in(app, ABDULLAHI), sign_in(app, SANI)
    o = to_review(app, po, sani, seeded)
    s = state(po)
    assert s["v"] == 17 and s["me"]["activeRole"] == "po"
    (order,) = s["orders"]
    assert order["id"] == o["number"] and order["status"] == "review" and order["can"]["decideMismatch"] is True
    assert order["review"]["photo"].startswith("/api/v1/files/") and order["review"]["decider"] == "po"
    assert all(set(i) == {"p", "q", "h", "r"} for i in order["items"])
    assert any(e["kind"] == "photo" for e in order["events"])
    assert {u["name"] for u in s["users"]} >= {"Sani Danjuma", "Alhaji Umar Bello"}
    assert all("invite" not in u for u in s["users"])  # only Admins see who hasn't joined
    assert s["notes"] and s["notes"][0]["order"] == o["number"]
    assert s["expenses"] == [] and s["sales"] == []
    assert state(sani)["orders"][0]["can"]["decideMismatch"] is False


def test_managers_and_pos_see_only_their_warehouse(app, seeded):
    kad, mai = seeded["warehouses"]["Kaduna"].id, seeded["warehouses"]["Maiduguri"].id
    opening(kad, {products()[0].id: 50})
    opening(mai, {products()[0].id: 70})
    sani = sign_in(app, SANI)
    loss(app, sani, products()[0].id)
    hauwa = state(sign_in(app, HAUWA))
    assert set(hauwa["stock"]) == {str(mai)} and hauwa["stockReqs"] == [] and hauwa["orders"] == []
    grace = state(sign_in(app, GRACE))
    assert set(grace["stock"]) == {str(kad)} and grace["stockReqs"] == [] and grace["drivers"] == []
    po = state(sign_in(app, ABDULLAHI))
    assert set(po["stock"]) == {str(kad), str(mai)} and po["stockReqs"][0]["can"]["decide"] is True
    assert po["stockReqs"][0]["lines"] == [{"p": str(products()[0].id), "q": 5}]


def test_admin_sees_people_not_business_data(app, seeded):
    s = state(admin_sign_in(app, MUSA))
    assert s["stock"] == {} and s["orders"] == [] and s["sales"] == []
    fatima = next(u for u in s["users"] if u["name"] == "Fatima Garba")
    assert fatima["invite"] == "pending" and fatima["joined"] is False


def test_state_needs_a_role(app, seeded):
    assert app.test_client().get(f"{API}/app/state").status_code == 401


def test_order_messages(app, seeded):
    po, sani = sign_in(app, ABDULLAHI), sign_in(app, SANI)
    o = to_review(app, po, sani, seeded)
    r = post(sani, f"/orders/{o['number']}/messages", {"text": "Two cartons crushed at the back"})
    assert r.status_code == 200 and r.json["events"][-1]["text"] == "Two cartons crushed at the back"
    assert post(sign_in(app, HAUWA), f"/orders/{o['number']}/messages", {"text": "hi"}).status_code == 404
    assert post(sign_in(app, GRACE), f"/orders/{o['number']}/messages", {"text": "hi"}).status_code == 403
    assert post(sani, f"/orders/{o['number']}/messages", {"text": ""}).status_code == 400


def test_photo_upload_in_development_and_redirect_link(app, seeded):
    po = sign_in(app, ABDULLAHI)
    jpeg = b"\xff\xd8\xff" + b"0" * 997
    r = post(po, "/uploads", {"kind": "invoice", "mime": "image/jpeg", "bytes": len(jpeg)})
    up = r.json["upload"]
    assert up["url"] == "/api/v1/dev/uploads"
    form = {**up["fields"], "file": (io.BytesIO(jpeg), "invoice.jpg")}
    assert po.post(up["url"], data=form, headers=ORIGIN).status_code == 204
    assert (
        po.post(up["url"], data={**up["fields"], "file": (io.BytesIO(jpeg), "x.jpg")}, headers=ORIGIN).status_code
        == 403
    )
    f = db.session.get(File, r.json["fileId"])
    assert f is not None
    link = po.get(f"{API}/files/{f.id}?redirect=1")
    assert link.status_code == 302 and link.headers["Location"].endswith(f.storage_key)
    assert po.get(link.headers["Location"]).data == jpeg
    other = sign_in(app, SANI)
    assert other.get(f"{API}/files/{f.id}?redirect=1").status_code == 404  # not attached: uploader only


def test_po_sees_only_sales_waiting_for_a_void_decision(app, seeded):
    mai = seeded["warehouses"]["Maiduguri"].id
    p = products()[0]
    opening(mai, {p.id: 20})
    aisha = sign_in(app, AISHA)
    body = {"items": [{"productId": str(p.id), "qty": 1}], "payMode": "full"}
    pay = {"amount": p.price_naira, "method": "cash"}
    keep = post(aisha, "/sales", {**body, "clientRef": "sale-keep-0001", "payment": pay}).json
    gone = post(aisha, "/sales", {**body, "clientRef": "sale-void-0001", "payment": pay}).json
    po = sign_in(app, ABDULLAHI)
    assert state(po)["sales"] == []
    assert post(aisha, f"/sales/{gone['number']}/void-request", {"reason": "Entered twice"}).status_code == 200
    (sale,) = state(po)["sales"]
    assert sale["id"] == gone["number"] and sale["voidRequested"] is True and sale["can"]["decideVoid"] is True
    assert keep["number"] not in {x["id"] for x in state(po)["sales"]}
    assert post(po, f"/sales/{gone['number']}/void", {"approve": True}).status_code == 200
    assert state(po)["sales"] == []


def test_create_first_admin_once(app):
    runner = app.test_cli_runner()
    r = runner.invoke(args=["create-admin", "Musa Abdullahi", "0803 000 1003"])
    assert r.exit_code == 0, r.output
    from app.models import User

    u = db.session.query(User).filter(User.phone == MUSA).one()
    assert u.has_role("admin") and u.pin_hash is None and u.joined_at is not None
    again = runner.invoke(args=["create-admin", "Someone Else", "0803 000 1099"])
    assert again.exit_code != 0 and "already exists" in again.output
