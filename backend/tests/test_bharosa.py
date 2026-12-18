"""Bharosa additions: Soundbox billing (explain, fix, pause/stop with one save offer) and linked duplicate payments.

Offline agents, the same isolated data dir and demo world as the operations tests.
"""
import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app
from app.ops import actions, auth, connectors, simulation, understanding, workers


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        workers.drain(60)
        simulation.reset("pytest")
        yield c
        workers.drain(60)
        simulation.reset("pytest")
        auth._hits.clear()  # don't spend the next module's login rate-limit budget


_TOKENS: dict[str, dict] = {}


def tok(c, user):
    """One demo login per user for the whole module, so the login rate limit is left for the other test modules."""
    if user not in _TOKENS:
        _TOKENS[user] = {"Authorization": "Bearer " + c.post("/api/v1/auth/demo-login",
                                                             json={"username": user}).json()["token"]}
    return _TOKENS[user]


def drain():
    assert workers.drain(90), "agent queue did not drain"


def detail(c, h, tid):
    return c.get(f"/api/v1/tickets/{tid}", headers=h).json()


def new_ticket(c, user, message, locale):
    h = tok(c, user)
    r = c.post("/api/v1/tickets", headers=h, json={"message": message, "locale": locale})
    assert r.status_code == 201
    drain()
    return h, r.json()["id"]


def merchant_id():
    return str(db.one("SELECT id FROM merchants WHERE device_id='SBX-DEMO-0001'")["id"])


def agent_texts(d):
    return [m["body"] for m in d["messages"] if m["role"] == "agent"]


def test_billing_intent_beats_device_words():
    assert understanding.understand_offline("Soundbox band karna hai")["category"] == "DEVICE_BILLING"
    assert understanding.understand_offline("Soundbox ka ₹145 kyun kata?")["primary_symptom"] == "BILLING_QUERY"
    assert understanding.understand_offline("साउंडबॉक्स का किराया क्यों कटा?")["category"] == "DEVICE_BILLING"
    # the example buttons in the Customer App, in all three languages
    for t in ["I want to stop my Soundbox", "साउंडबॉक्स बंद करायचा आहे"]:
        assert understanding.understand_offline(t)["primary_symptom"] == "DEACTIVATE_REQUEST", t
    for t in ["Why was ₹145 Soundbox rent charged? I was told it's free", "साउंडबॉक्सचे ₹145 का कापले? फ्री सांगितले होते"]:
        assert understanding.understand_offline(t)["primary_symptom"] == "BILLING_QUERY", t
    # announcements / power problems stay with the device playbook
    assert understanding.understand_offline("Soundbox bol nahi raha")["category"] == "SOUNDBOX"
    assert understanding.understand_offline("soundbox ki battery charge nahi ho rahi")["category"] == "SOUNDBOX"


def test_charges_explained_and_wrong_one_reversed_automatically(client):
    h, tid = new_ticket(client, "ramesh.merchant", "Soundbox ka ₹145 kyun kata? Free bola tha", "hi")
    d = detail(client, tok(client, "admin"), tid)
    t = d["ticket"]
    assert (t["category"], t["state"]) == ("DEVICE_BILLING", "RESOLVED")
    msgs = agent_texts(d)
    assert any("मासिक किराया" in m for m in msgs), "the valid December rent is explained"
    assert any("नहीं कटने चाहिए" in m for m in msgs), "the November charge is called out as wrong"
    assert any("वापस कर दिए" in m for m in msgs), "and returned"
    acts = {a["action_type"]: a["status"] for a in d["actions"]}
    assert acts["fee_reversal_small"] == "verified" and "fee_waiver" not in acts
    st = connectors.billing_statement(merchant_id())
    assert [c["reversed"] for c in st["charges"]] == [True, False]


def test_auto_limit_cannot_be_bypassed(client):
    mid = merchant_id()
    # a valid charge is never reversed automatically, whatever the agent proposes
    a = actions.propose("fee_reversal_small", {"merchant_id": mid, "charge_id": "CHG-2612-01"}, requested_by="test",
                        key="t:valid-charge")
    assert a["status"] == "blocked" and "matches the plan terms" in a["result"]["error"]


def test_second_wrong_charge_in_a_year_goes_to_a_human(client):
    mid = merchant_id()
    b = connectors.world_get("billing", mid)
    b["charges"].append({"id": "CHG-2612-05", "date": "2026-12-05", "amount_paise": 14500, "reason": "MONTHLY_RENT"})
    connectors.world_put("billing", mid, b)  # a second rent charge in December breaks the plan
    h, tid = new_ticket(client, "ramesh.merchant", "Is mahine do baar rent kyun kata?", "hi")
    appr = tok(client, "rahul.approver")
    d = detail(client, appr, tid)
    assert d["ticket"]["state"] == "APPROVAL_REQUIRED"
    acts = {a["action_type"]: a for a in d["actions"]}
    assert acts["fee_reversal_small"]["status"] == "blocked"
    assert "last 12 months" in acts["fee_reversal_small"]["result"]["error"]
    pend = [p for p in client.get("/api/v1/approvals", headers=appr).json() if p["ticket_id"] == tid]
    assert len(pend) == 1 and pend[0]["action_type"] == "fee_waiver" and pend[0]["tier"] == 2
    assert client.post(f"/api/v1/approvals/{pend[0]['id']}/approve", headers=appr,
                       json={"note": "double rent confirmed"}).status_code == 200
    drain()
    assert detail(client, appr, tid)["ticket"]["state"] == "RESOLVED"


@pytest.mark.parametrize("reply,status", [("PAUSE", "PAUSED"), ("STOP kar do", "DEACTIVATED")])
def test_one_save_offer_then_exactly_what_the_merchant_chose(client, reply, status):
    h, tid = new_ticket(client, "ramesh.merchant", "Mujhe Soundbox band karna hai", "hi")
    d = detail(client, h, tid)
    assert d["ticket"]["state"] == "NEEDS_CUSTOMER"
    assert sum("PAUSE" in m and "STOP" in m for m in agent_texts(d)) == 1, "exactly one save offer"
    r = client.post(f"/api/v1/tickets/{tid}/messages", headers=h, json={"message": reply})
    assert r.status_code == 200
    drain()
    d = detail(client, tok(client, "admin"), tid)
    assert d["ticket"]["state"] == "RESOLVED"
    assert connectors.billing_statement(merchant_id())["status"] == status
    assert sum("PAUSE" in m and "STOP" in m for m in agent_texts(d)) == 1, "no second save attempt"
    # reset the plan for the next parameter
    b = connectors.world_get("billing", merchant_id())
    b.update(status="ACTIVE", deactivated_on=None, paused_from=None, paused_until=None)
    connectors.world_put("billing", merchant_id(), b)


def test_unclear_reply_asks_again_without_acting(client):
    h, tid = new_ticket(client, "ramesh.merchant", "Soundbox nahi chahiye", "hi")
    client.post(f"/api/v1/tickets/{tid}/messages", headers=h, json={"message": "pata nahi"})
    drain()
    d = detail(client, tok(client, "admin"), tid)
    assert d["ticket"]["state"] == "NEEDS_CUSTOMER"
    assert not [a for a in d["actions"] if a["action_type"] in ("plan_pause", "device_deactivation")]


def test_duplicate_payment_returned_from_unsettled_payout(client):
    h, tid = new_ticket(client, "priya.customer", "Mera ₹500 do baar kat gaya, UTR 412345678906", "hi")
    d = detail(client, tok(client, "admin"), tid)
    assert d["ticket"]["state"] == "RESOLVED"
    acts = {a["action_type"]: a["status"] for a in d["actions"]}
    assert acts["linked_payments_check"] == "verified" and acts["duplicate_refund_hold"] == "verified"
    assert connectors.world_get("txn", "412345678906")["refund_status"] == "REFUNDED_FROM_PAYOUT"
    assert not connectors.world_get("txn", "412345678905").get("refund_status"), "the shop keeps the first payment"
    assert any("दो पेमेंट" in m for m in agent_texts(d))


def test_duplicate_already_paid_out_needs_approval(client):
    h, tid = new_ticket(client, "priya.customer", "₹500 twice debited for one purchase. UTR 412345678907", "en")
    appr = tok(client, "rahul.approver")
    d = detail(client, appr, tid)
    assert d["ticket"]["state"] == "APPROVAL_REQUIRED"
    acts = {a["action_type"]: a for a in d["actions"]}
    assert acts["duplicate_refund_hold"]["status"] == "blocked"
    assert "already paid out" in acts["duplicate_refund_hold"]["result"]["error"]
    pend = [p for p in client.get("/api/v1/approvals", headers=appr).json() if p["ticket_id"] == tid]
    assert pend and pend[0]["action_type"] == "refund_request" and "412345678908" in pend[0]["summary"]


def test_single_payment_is_not_treated_as_duplicate(client):
    h, tid = new_ticket(client, "priya.customer", "₹249 debited but shop says not received. UTR 412345678903", "en")
    d = detail(client, tok(client, "admin"), tid)
    assert d["ticket"]["state"] == "RESOLVED"
    assert "duplicate_refund_hold" not in {a["action_type"] for a in d["actions"]}


# ------------------------------------------------------------------ counter demo (two sides, one truth)
def _counter(c, path, body=None):
    h = tok(c, "admin")
    r = c.post(f"/api/v1/counter{path}", headers=h, json=body or {}) if path else c.get("/api/v1/counter", headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def test_counter_pending_never_promises_the_shop(client):
    _counter(client, "/reset")
    s = _counter(client, "/pay", {"amount_paise": 50000, "pending": True})
    box = [m for m in s["log"] if m["side"] == "soundbox"][-1]
    assert "not confirmed" in box["en"] and "कन्फ़र्म होने पर ही" in box["hi"]


def test_counter_retry_warned_then_duplicate_returned(client):
    _counter(client, "/reset")
    _counter(client, "/pay", {"amount_paise": 50000, "pending": True})
    s = _counter(client, "/pay-again", {})
    assert len(s["txns"]) == 1 and s["warned"], "first tap only warns"
    s = _counter(client, "/pay-again", {})
    assert len(s["txns"]) == 2
    s = _counter(client, "/bank", {"outcome": "SUCCESS"})
    later = s["txns"][1]
    assert later["refund_status"] == "REFUNDED_FROM_PAYOUT" and not s["txns"][0].get("refund_status")
    assert "came twice" in [m for m in s["log"] if m["side"] == "soundbox"][-1]["en"]


def test_counter_first_fails_after_retry_no_refund_needed(client):
    _counter(client, "/reset")
    _counter(client, "/pay", {"amount_paise": 50000, "pending": True})
    _counter(client, "/pay-again", {"force": True})
    s = _counter(client, "/bank", {"outcome": "FAILED"})
    assert not any(t.get("refund_status") for t in s["txns"])
    assert "Sale complete" in [m for m in s["log"] if m["side"] == "soundbox"][-1]["en"]
