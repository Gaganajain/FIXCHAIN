# Bharosa demo (about 5 minutes)

Bharosa is the customer- and merchant-facing layer on top of FIXCHAIN. All money is simulated.

**Why (evidence slide):** 12,528 Google Play reviews of Paytm and Paytm for Business, 18 Aug – 17 Dec 2026.
Payments complaints rose from 27% to 36% of negative reviews, and 43% of them mention money lost or charged.
For merchants, support that can't resolve anything (32%) and Soundbox rent and charges (about 30%) are the top
problems.

## 1. The counter: one payment, two sides (sign in as Platform Admin → Bharosa Counter)
1. **Customer pays ₹500 (bank slow).** The phone says it's pending and asks not to pay again. The Soundbox says
   *"₹500 पेंडिंग है, कन्फ़र्म होने पर ही सामान दें"*. It never promises the shop money the bank hasn't confirmed.
2. **Customer taps pay again.** The first tap only warns that paying again could charge twice. Tap again to pay
   anyway: the retry is linked to the first payment.
3. **Bank completes the 1st payment.** Both payments succeeded. Bharosa checks the rules (same payer, shop, amount,
   within 15 minutes, both SUCCESS, not yet paid out, within the limit) and returns the extra ₹500 on its own.
   The Soundbox explains: *"एक ही ग्राहक से ₹500 दो बार आए… आपके ₹500 सुरक्षित हैं"*.
   - Alternative, **3b Bank fails the 1st payment**: the second payment completes the sale, nothing needs refunding,
     and the customer is told the bank returns any debit.
4. Toggle **हिन्दी / English** and the speaker icon (the Soundbox speaks through the browser's voice).

## 2. Soundbox rent: explain, fix, pause or stop (Customer App → Ramesh Kirana Store)
1. Send *"Soundbox ka ₹145 kyun kata? Free bola tha"*. Bharosa reads the statement and explains the valid 1 Dec rent
   (free period ended 30 Nov). It flags the 15 Nov charge as wrong (taken during the free period) and **returns
   ₹145 on its own**, then re-reads the statement to verify.
2. Send *"Soundbox band karna hai"*. **One** save offer: pause for 2 months with no rent, or stop. Reply **STOP**
   and the rent stops today, pickup is booked, and there's no second attempt to keep them.
3. **Guardrail live:** a second wrong charge in the same year is *refused* by the rule (once a year, up to ₹145).
   It goes to Resolution & Approvals as a Tier 2 `fee_waiver` for a human approver.

## 3. Duplicate payment from the customer's side (Customer App → Priya)
- *"Mera ₹500 do baar kat gaya, UTR 412345678906"*: linked payments are found and the duplicate is returned from
  the shop's unsettled payout.
- *"₹500 twice debited. UTR 412345678907"*: the duplicate was already paid out to the shop's bank, so Paytm can't
  pull it back. It becomes a Tier 2 refund request for approval.

## The safety design
- The model never grants itself permission. Every action has a tier in `ops/policy.py`.
- Tier 1 money actions (`fee_reversal_small`, `duplicate_refund_hold`) are capped by hard rules in
  `ops/actions.py` (`policy.AUTO_LIMITS`). Breaking any rule **refuses** the action and records why.
- One honest save offer, then cancellation exactly as asked (no subscription trap).

Tests: `backend/tests/test_bharosa.py` (13 tests) alongside the original 66.
