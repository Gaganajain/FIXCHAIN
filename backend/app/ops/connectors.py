"""Connector gateway - MOCK adapters for the demo (no real bank, NPCI, payment or device system is contacted).

State lives in the `mock_world` table, seeded by demo data and simulation scenarios, so results are deterministic
and verifiable. Every call is recorded in `connector_calls` (redacted). Write operations carry an idempotency
key: repeating one returns the recorded response instead of acting twice.
"""
from __future__ import annotations

import time

from .. import db
from . import core


class ConnectorTimeout(Exception):
    pass


class ConnectorError(Exception):
    pass


def world_get(kind: str, entity_id: str) -> dict | None:
    r = db.one("SELECT state FROM mock_world WHERE kind=? AND entity_id=?", (kind, entity_id))
    return core.loads(r["state"]) if r else None


def world_put(kind: str, entity_id: str, state: dict) -> None:
    with db.tx() as c:
        c.execute("INSERT INTO mock_world (kind, entity_id, state, updated_at) VALUES (?,?,?,?) "
                  "ON CONFLICT(kind, entity_id) DO UPDATE SET state=excluded.state, updated_at=excluded.updated_at",
                  (kind, entity_id, core.dumps(state), db.now()))


def world_put_many(items: list[tuple[str, str, dict]]) -> None:
    now = db.now()
    with db.tx() as c:
        c.executemany("INSERT INTO mock_world (kind, entity_id, state, updated_at) VALUES (?,?,?,?) "
                      "ON CONFLICT(kind, entity_id) DO UPDATE SET state=excluded.state, updated_at=excluded.updated_at",
                      [(k, e, core.dumps(s), now) for k, e, s in items])


def _record(connector: str, op: str, request: dict, response: dict | None, status: str, t0: float,
            key: str | None = None, ticket_id: str | None = None, incident_id: str | None = None) -> None:
    with db.tx() as c:
        c.execute("INSERT OR IGNORE INTO connector_calls (connector, operation, idempotency_key, request, response, status,"
                  " latency_ms, ticket_id, incident_id, ts) VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (connector, op, key, core.dumps(request), core.dumps(response), status, int((time.time() - t0) * 1000),
                   ticket_id, incident_id, db.now()))


def _replay(key: str | None) -> dict | None:
    if not key:
        return None
    r = db.one("SELECT response FROM connector_calls WHERE idempotency_key=? AND status='ok'", (key,))
    return core.loads(r["response"]) if r else None


def _call(connector: str, op: str, request: dict, fn, *, key: str | None = None, ticket_id=None, incident_id=None) -> dict:
    prior = _replay(key)
    if prior is not None:
        return {**prior, "idempotent_replay": True}
    t0 = time.time()
    try:
        resp = fn()
    except ConnectorTimeout:
        _record(connector, op, request, {"error": "timeout"}, "timeout", t0, None, ticket_id, incident_id)
        raise
    except ConnectorError as exc:
        _record(connector, op, request, {"error": str(exc)}, "error", t0, None, ticket_id, incident_id)
        raise
    resp = {**resp, "source": f"mock:{connector}", "checked_at": db.now()}
    _record(connector, op, request, resp, "ok", t0, key, ticket_id, incident_id)
    return resp


# ------------------------------------------------------------------ payments
def payment_status(txn_ref: str, **ids) -> dict:
    """Authoritative (mock) status of a payment: bank-side status and merchant-side order status."""
    def fn():
        w = world_get("txn", txn_ref)
        if w is None:
            from .. import gateway  # the engineering demo's SimPay gateway is also a valid source
            g = gateway.query_status(txn_ref)
            if g:
                o = db.one("SELECT status FROM orders WHERE order_id=?", (g["order_id"],))
                return {"txn_ref": txn_ref, "bank_status": g["status"], "merchant_status": o["status"] if o else None,
                        "amount_paise": g["amount"], "found": True}
            return {"txn_ref": txn_ref, "bank_status": "UNKNOWN", "merchant_status": None, "found": False}
        if w.get("partner_timeout"):
            raise ConnectorTimeout("partner bank did not respond")
        return {"txn_ref": txn_ref, "found": True, **{k: w.get(k) for k in ("bank_status", "merchant_status", "amount_paise", "merchant_id")}}
    return _call("payments", "status", {"txn_ref": txn_ref}, fn, **ids)


def request_reconciliation(txn_ref: str, key: str, **ids) -> dict:
    """Tier 2: re-sync the merchant record from the bank's authoritative status (no money moves)."""
    def fn():
        w = world_get("txn", txn_ref) or {}
        if w.get("bank_status") == "SUCCESS":
            w["merchant_status"] = "PAID"
        elif w.get("bank_status") == "FAILED":
            w["reversal_requested"] = True
        world_put("txn", txn_ref, w)
        return {"txn_ref": txn_ref, "accepted": True, "note": "request accepted - completion must be verified"}
    return _call("payments", "reconcile", {"txn_ref": txn_ref}, fn, key=key, **ids)


# ------------------------------------------------------------------ soundbox
def device_telemetry(device_id: str, **ids) -> dict:
    def fn():
        w = world_get("device", device_id)
        if w is None:
            return {"device_id": device_id, "found": False}
        return {"device_id": device_id, "found": True, **w}
    return _call("soundbox", "telemetry", {"device_id": device_id}, fn, **ids)


def device_remote_restart(device_id: str, key: str, **ids) -> dict:
    """Tier 1: reversible, low-risk. Recovery depends on the device's (seeded) condition."""
    def fn():
        w = world_get("device", device_id) or {}
        if w.get("fault") == "network" and w.get("recoverable", True):
            w.update(online=True, network="ok", fault=None, test_announcement_ok=True)
        w["restarts"] = w.get("restarts", 0) + 1
        world_put("device", device_id, w)
        return {"device_id": device_id, "accepted": True}
    return _call("soundbox", "remote_restart", {"device_id": device_id}, fn, key=key, **ids)


def device_test_announcement(device_id: str, **ids) -> dict:
    def fn():
        w = world_get("device", device_id) or {}
        ok = bool(w.get("online")) and w.get("battery", 100) > 10 and w.get("announcements_ok", True)
        return {"device_id": device_id, "played": ok}
    return _call("soundbox", "test_announcement", {"device_id": device_id}, fn, **ids)


# ------------------------------------------------------------------ QR
def qr_config(qr_id: str, **ids) -> dict:
    def fn():
        w = world_get("qr", qr_id)
        if w is None:
            return {"qr_id": qr_id, "found": False}
        return {"qr_id": qr_id, "found": True, **w}
    return _call("qr", "config", {"qr_id": qr_id}, fn, **ids)


def qr_remap(qr_id: str, target_vpa: str, key: str, **ids) -> dict:
    """Tier 2: configuration change on a merchant account."""
    def fn():
        w = world_get("qr", qr_id) or {}
        w.update(mapped_vpa=target_vpa, vpa_active=True, accepting=True)
        world_put("qr", qr_id, w)
        return {"qr_id": qr_id, "accepted": True, "mapped_vpa": target_vpa}
    return _call("qr", "remap", {"qr_id": qr_id, "target_vpa": target_vpa}, fn, key=key, **ids)


# ------------------------------------------------------------------ settlement
def settlement_status(merchant_id: str, **ids) -> dict:
    def fn():
        w = world_get("settlement", merchant_id)
        if w is None:
            return {"merchant_id": merchant_id, "found": False}
        return {"merchant_id": merchant_id, "found": True, **w}
    return _call("settlement", "status", {"merchant_id": merchant_id}, fn, **ids)


def settlement_escalate_partner(batch_id: str, key: str, **ids) -> dict:
    """Tier 2: formal escalation to the partner bank (operational, no money moved by FIXCHAIN)."""
    def fn():
        for r in db.rows("SELECT entity_id, state FROM mock_world WHERE kind='settlement'"):
            s = core.loads(r["state"])
            if s.get("batch_id") == batch_id and s.get("status") == "HELD_AT_PARTNER":
                s.update(status="RELEASED", escalated=True)
                world_put("settlement", r["entity_id"], s)
        return {"batch_id": batch_id, "accepted": True}
    return _call("settlement", "escalate_partner", {"batch_id": batch_id}, fn, key=key, **ids)


# ------------------------------------------------------------------ platform
def gateway_health(**ids) -> dict:
    def fn():
        p = world_get("gateway", "primary") or {"health": "healthy", "error_rate": 0.002}
        s = world_get("gateway", "secondary") or {"health": "healthy", "error_rate": 0.003}
        active = (world_get("gateway", "routing") or {}).get("active", "primary")
        return {"primary": p, "secondary": s, "active": active}
    return _call("platform", "health", {}, fn, **ids)


def gateway_failover(target: str, key: str, **ids) -> dict:
    def fn():
        world_put("gateway", "routing", {"active": target})
        return {"active": target, "accepted": True}
    return _call("platform", "failover", {"target": target}, fn, key=key, **ids)


def publish_status_banner(text: str, key: str, **ids) -> dict:
    def fn():
        world_put("status_page", "banner", {"text": text, "published_at": db.now()})
        return {"published": True}
    return _call("platform", "status_banner", {"text": text}, fn, key=key, **ids)


# ------------------------------------------------------------------ Bharosa: Soundbox billing (mock)
def _charge_rule(ch: dict, b: dict) -> tuple[bool, str, str]:
    """Deterministic check of one charge against the merchant's own plan terms: (valid, rule_code, rule_text)."""
    d = ch.get("date", "")
    if b.get("free_until") and d <= b["free_until"] and ch.get("reason") == "MONTHLY_RENT":
        return False, "FREE_PERIOD", f"charged during the free period (free until {b['free_until']})"
    if b.get("deactivated_on") and d > b["deactivated_on"]:
        return False, "AFTER_DEACTIVATION", f"charged after deactivation on {b['deactivated_on']}"
    if b.get("paused_until") and b.get("paused_from") and b["paused_from"] <= d <= b["paused_until"]:
        return False, "WHILE_PAUSED", "charged while the plan was paused"
    same = [c for c in b.get("charges", []) if c.get("reason") == ch.get("reason") == "MONTHLY_RENT"
            and c.get("date", "")[:7] == d[:7] and c["id"] < ch["id"]]
    if same:
        return False, "DOUBLE_RENT", f"second rent charge in {d[:7]}"
    code = ch.get("reason") or "OTHER"
    return True, code, {"MONTHLY_RENT": "monthly rent as per plan", "SMS_ALERTS": "SMS alert pack the merchant enabled",
                        "LATE_FEE": "late fee as per plan"}.get(code, "as per plan")


def billing_statement(merchant_id: str, **ids) -> dict:
    def fn():
        b = world_get("billing", merchant_id)
        if b is None:
            return {"merchant_id": merchant_id, "found": False}
        reversed_ids = {r["charge_id"] for r in b.get("reversals", [])}
        charges = []
        for ch in b.get("charges", []):
            ok, code, rule = _charge_rule(ch, b)
            charges.append({**ch, "valid": ok, "rule_code": code, "rule": rule, "reversed": ch["id"] in reversed_ids})
        return {"merchant_id": merchant_id, "found": True, **{k: v for k, v in b.items() if k != "charges"},
                "charges": charges}
    return _call("billing", "statement", {"merchant_id": merchant_id}, fn, **ids)


def billing_reverse_charge(merchant_id: str, charge_id: str, key: str, **ids) -> dict:
    def fn():
        b = world_get("billing", merchant_id) or {}
        ch = next(c for c in b.get("charges", []) if c["id"] == charge_id)
        b.setdefault("reversals", []).append({"charge_id": charge_id, "amount_paise": ch["amount_paise"],
                                              "at": db.now()})
        world_put("billing", merchant_id, b)
        return {"merchant_id": merchant_id, "charge_id": charge_id, "accepted": True,
                "credited_paise": ch["amount_paise"]}
    return _call("billing", "reverse_charge", {"merchant_id": merchant_id, "charge_id": charge_id}, fn, key=key, **ids)


def billing_set_status(merchant_id: str, status: str, key: str, months: int = 0, **ids) -> dict:
    """PAUSED (for `months`) or DEACTIVATED (rent stops today, pickup scheduled)."""
    def fn():
        import datetime as _dt
        b = world_get("billing", merchant_id) or {}
        today = _dt.date.today()
        if status == "PAUSED":
            until = today + _dt.timedelta(days=30 * max(1, months))
            b.update(status="PAUSED", paused_from=today.isoformat(), paused_until=until.isoformat())
        elif status == "DEACTIVATED":
            b.update(status="DEACTIVATED", deactivated_on=today.isoformat(),
                     pickup_on=(today + _dt.timedelta(days=2)).isoformat())
        world_put("billing", merchant_id, b)
        return {"merchant_id": merchant_id, "accepted": True, "status": status}
    return _call("billing", f"set_{status.lower()}", {"merchant_id": merchant_id, "months": months}, fn, key=key, **ids)


# ------------------------------------------------------------------ Bharosa: linked / duplicate payments (mock)
def linked_payments(txn_ref: str, window_s: int, **ids) -> dict:
    """Other payments from the same payer to the same shop for the same amount, within `window_s` seconds."""
    def fn():
        me = world_get("txn", txn_ref)
        if not me or not me.get("payer_id"):
            return {"txn_ref": txn_ref, "linked": []}
        out = []
        for r in db.rows("SELECT entity_id, state FROM mock_world WHERE kind='txn' AND entity_id!=?", (txn_ref,)):
            s = core.loads(r["state"])
            if (s.get("payer_id") == me["payer_id"] and s.get("merchant_id") == me.get("merchant_id")
                    and s.get("amount_paise") == me.get("amount_paise")
                    and abs((s.get("created_at") or 0) - (me.get("created_at") or 0)) <= window_s):
                out.append({"txn_ref": r["entity_id"], **{k: s.get(k) for k in ("bank_status", "merchant_status",
                            "amount_paise", "created_at", "settled", "refund_status")}})
        return {"txn_ref": txn_ref, "self": {k: me.get(k) for k in ("bank_status", "amount_paise", "created_at",
                "settled", "payer_id", "merchant_id")}, "linked": sorted(out, key=lambda x: x.get("created_at") or 0)}
    return _call("payments", "linked", {"txn_ref": txn_ref}, fn, **ids)


def duplicate_refund_hold(dup_txn_ref: str, key: str, **ids) -> dict:
    """Hold the duplicate amount back from the shop's next payout and return it to the payer (mock)."""
    def fn():
        w = world_get("txn", dup_txn_ref) or {}
        w.update(refund_status="REFUNDED_FROM_PAYOUT", refunded_at=db.now())
        world_put("txn", dup_txn_ref, w)
        return {"txn_ref": dup_txn_ref, "accepted": True, "refund_status": w["refund_status"]}
    return _call("payments", "duplicate_refund", {"txn_ref": dup_txn_ref}, fn, key=key, **ids)
