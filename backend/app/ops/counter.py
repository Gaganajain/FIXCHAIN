"""Bharosa counter demo: one payment, both sides of the counter, the same live truth.

A presenter drives a (mock) payment at a kirana: the customer pays, the bank may hold it PENDING, the customer may
try to pay again, and the bank then completes or fails the first payment. After every step Bharosa tells the customer
(phone) and the shopkeeper (Soundbox) the same status, each in their own words, and never promises an outcome the bank
has not confirmed. A rule-confirmed duplicate is returned automatically through the normal policy-checked action.
All money here is simulated; no bank, NPCI or device system is contacted.
"""
from __future__ import annotations

from .. import db
from . import actions, connectors, core

PAYER = "CUST-COUNTER"
SHOP = "Ramesh Kirana Store"


def _merchant_id() -> int | None:
    m = db.one("SELECT id FROM merchants WHERE device_id='SBX-DEMO-0001'")
    return m["id"] if m else None


def _state() -> dict:
    return connectors.world_get("counter", "demo") or {"txns": [], "log": [], "warned": False}


def _save(s: dict) -> None:
    connectors.world_put("counter", "demo", s)


def _say(s: dict, side: str, en: str, hi: str, tone: str = "info", speak: bool = False) -> None:
    s["log"].append({"ts": db.now(), "side": side, "en": en, "hi": hi, "tone": tone, "speak": speak})
    core.publish("counter.message", f"[counter → {side}] {en}", actor="bharosa", actor_type="agent",
                 level="warn" if tone == "warn" else "info", data={"side": side, "tone": tone}, simulated=True)


def _rs(paise: int) -> str:
    return f"₹{paise / 100:,.0f}"


def _new_txn(s: dict, amount: int, bank_status: str) -> str:
    ref = f"9{int(db.now() * 1000) % 10**11:011d}"
    while connectors.world_get("txn", ref):
        ref = str(int(ref) + 1)
    connectors.world_put("txn", ref, {"bank_status": bank_status, "merchant_status": "PAID" if bank_status == "SUCCESS"
                                      else "PAYMENT_PENDING", "amount_paise": amount, "payer_id": PAYER,
                                      "merchant_id": _merchant_id(), "created_at": db.now(), "settled": False,
                                      "counter": True})
    s["txns"].append(ref)
    return ref


def _txns(s: dict) -> list[dict]:
    return [{"txn_ref": r, **(connectors.world_get("txn", r) or {})} for r in s["txns"]]


def reset(by: str) -> dict:
    for r in _state()["txns"]:
        with db.tx() as c:
            c.execute("DELETE FROM mock_world WHERE kind='txn' AND entity_id=?", (r,))
    _save({"txns": [], "log": [], "warned": False})
    core.publish("counter.reset", "Counter demo reset", actor=by, actor_type="human", simulated=True)
    return state()


def pay(by: str, amount_paise: int, pending: bool) -> dict:
    s = _state()
    amt = _rs(amount_paise)
    ref = _new_txn(s, amount_paise, "PENDING" if pending else "SUCCESS")
    if pending:
        _say(s, "customer", f"Your {amt} is pending at your bank. It will either reach {SHOP} or come back to you. "
             f"Please don't pay again yet - we're tracking it (UTR {ref}).",
             f"आपके {amt} बैंक में पेंडिंग हैं। ये या तो दुकान तक पहुँचेंगे या आपको वापस मिलेंगे। अभी दोबारा पेमेंट न करें, "
             f"हम नज़र रख रहे हैं (UTR {ref})।", "warn")
        _say(s, "soundbox", f"{amt} pending, not confirmed yet. Hand over the goods once it is confirmed.",
             f"{amt} पेंडिंग है, अभी कन्फ़र्म नहीं हुआ। कन्फ़र्म होने पर ही सामान दें।", "warn", speak=True)
    else:
        _say(s, "customer", f"Paid {amt} to {SHOP}.", f"{SHOP} को {amt} का पेमेंट हो गया।", "ok")
        _say(s, "soundbox", f"Received {amt} on Paytm.", f"Paytm पर {amt} प्राप्त हुए।", "ok", speak=True)
    _save(s)
    return state()


def pay_again(by: str, force: bool) -> dict:
    s = _state()
    tx = _txns(s)
    pend = [t for t in tx if t.get("bank_status") == "PENDING"]
    if not tx:
        raise ValueError("Nothing to retry - start with a payment")
    amount = tx[-1]["amount_paise"]
    if pend and not force and not s.get("warned"):
        s["warned"] = True
        _say(s, "customer", f"Wait: your first {_rs(amount)} is still being checked. Paying again now could charge you "
             f"twice. If you still pay, Bharosa will link both payments and return any duplicate.",
             f"रुकिए: आपके पहले {_rs(amount)} की जाँच अभी चल रही है। अभी दोबारा पेमेंट करने से पैसा दो बार कट सकता है। "
             f"फिर भी पेमेंट करें तो Bharosa दोनों को जोड़कर ज़्यादा कटा पैसा वापस करेगा।", "warn")
        _save(s)
        return state()
    ref = _new_txn(s, amount, "SUCCESS")
    _say(s, "customer", f"Second payment of {_rs(amount)} done. It is linked to your first one ({pend[0]['txn_ref']}) "
         f"so you can't lose money twice." if pend else f"Paid {_rs(amount)} to {SHOP}.",
         f"दूसरा पेमेंट {_rs(amount)} हो गया। इसे आपके पहले पेमेंट ({pend[0]['txn_ref']}) से जोड़ दिया है, ताकि पैसा दो बार "
         f"न कटे।" if pend else f"{SHOP} को {_rs(amount)} का पेमेंट हो गया।", "ok")
    _say(s, "soundbox", f"Received {_rs(amount)} on Paytm.", f"Paytm पर {_rs(amount)} प्राप्त हुए।", "ok", speak=True)
    s["warned"] = False
    _save(s)
    core.publish("counter.linked", f"Retry {ref} linked to pending {pend[0]['txn_ref'] if pend else '-'}",
                 actor="bharosa", actor_type="agent", simulated=True)
    return state()


def bank_resolves(by: str, outcome: str) -> dict:
    """The bank finally answers for the oldest pending payment."""
    s = _state()
    pend = [t for t in _txns(s) if t.get("bank_status") == "PENDING"]
    if not pend:
        raise ValueError("No pending payment to resolve")
    first = pend[0]
    w = connectors.world_get("txn", first["txn_ref"])
    w.update(bank_status=outcome, merchant_status="PAID" if outcome == "SUCCESS" else "PAYMENT_FAILED")
    connectors.world_put("txn", first["txn_ref"], w)
    amt = _rs(first["amount_paise"])
    others = [t for t in _txns(s) if t["txn_ref"] != first["txn_ref"] and t.get("bank_status") == "SUCCESS"
              and not t.get("refund_status")]
    if outcome == "FAILED":
        if others:
            _say(s, "customer", f"Your first {amt} failed at the bank, so your second payment completed the purchase. "
                 f"If the first one was debited, your bank returns it automatically - we'll track it until it does.",
                 f"आपका पहला {amt} बैंक में फेल हो गया, इसलिए दूसरे पेमेंट से खरीदारी पूरी हुई। अगर पहला कटा था तो बैंक उसे "
                 f"अपने आप लौटाएगा, हम तब तक नज़र रखेंगे।", "ok")
            _say(s, "soundbox", f"First {amt} did not arrive; the second {amt} was received. Sale complete.",
                 f"पहले {amt} नहीं आए, दूसरे {amt} प्राप्त हुए। बिक्री पूरी।", "ok", speak=True)
        else:
            _say(s, "customer", f"The bank failed this {amt} payment. If money left your account, the bank returns it "
                 f"automatically; we'll track it until it does. You can pay again now.",
                 f"बैंक ने यह {amt} का पेमेंट फेल कर दिया। अगर पैसा कटा है तो बैंक अपने आप लौटाएगा, हम नज़र रखेंगे। अब आप "
                 f"दोबारा पेमेंट कर सकते हैं।", "warn")
            _say(s, "soundbox", f"{amt} did not arrive. Please collect the payment again.",
                 f"{amt} नहीं आए। कृपया पेमेंट दोबारा लें।", "warn", speak=True)
        _save(s)
        return state()
    if not others:
        _say(s, "customer", f"Your {amt} reached {SHOP}.", f"आपके {amt} दुकान तक पहुँच गए।", "ok")
        _say(s, "soundbox", f"Received {amt} on Paytm.", f"Paytm पर {amt} प्राप्त हुए।", "ok", speak=True)
        _save(s)
        return state()
    # both went through: return the later one through the normal policy-checked action
    dup = sorted([first, *others], key=lambda t: t.get("created_at") or 0)[1]
    orig = first if dup["txn_ref"] != first["txn_ref"] else others[0]
    a = actions.propose("duplicate_refund_hold", {"orig_txn_ref": orig["txn_ref"], "dup_txn_ref": dup["txn_ref"],
                                                   "amount_paise": dup["amount_paise"]},
                        requested_by="bharosa", key=f"dup_refund:{dup['txn_ref']}",
                        rationale="Counter retry while pending: both payments SUCCESS - return the later one",
                        simulated=True)
    if a["status"] == "verified":
        _say(s, "customer", f"Both payments went through, so the extra {amt} ({dup['txn_ref']}) is on its way back to "
             f"you automatically. The shop keeps one payment.",
             f"दोनों पेमेंट सफल हुए, इसलिए ज़्यादा कटे {amt} ({dup['txn_ref']}) अपने आप आपको वापस भेजे जा रहे हैं। दुकान "
             f"के पास एक पेमेंट रहेगा।", "ok")
        _say(s, "soundbox", f"{amt} came twice from the same customer. The extra {amt} goes back to them; your {amt} is "
             f"safe.", f"एक ही ग्राहक से {amt} दो बार आए। ज़्यादा {amt} उन्हें वापस जाएँगे, आपके {amt} सुरक्षित हैं।",
             "ok", speak=True)
    else:
        _say(s, "customer", f"Both payments went through. The shop has been asked to approve returning the extra {amt}.",
             f"दोनों पेमेंट सफल हुए। दुकान से ज़्यादा {amt} लौटाने की मंज़ूरी माँगी गई है।", "warn")
        _say(s, "soundbox", f"{amt} came twice. Please approve returning the extra {amt} in your Paytm for Business app.",
             f"{amt} दो बार आए। कृपया Paytm for Business ऐप में ज़्यादा {amt} लौटाने की मंज़ूरी दें।", "warn", speak=True)
    _save(s)
    return state()


def state() -> dict:
    s = _state()
    return {"shop": SHOP, "txns": _txns(s), "log": s["log"], "warned": s.get("warned", False)}
