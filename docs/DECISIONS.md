# Decisions

Differences from the original build guide, from the production-readiness audit (8 Dec 2026).
Faiz confirmed all suggested defaults on 8 Dec 2026; they are now the rules.

| Decision | Status | Where |
| --- | --- | --- |
| Sign-in codes are 6 digits; 10 wrong codes per phone per day, then a lock and an Admin alert. | Built | `app/auth/otp.py` |
| Session tokens hashed with SHA-256, not Argon2 (salted hashes can't be looked up). | Built | `app/auth/hashing.py` |
| Admin PIN set only after the SMS code. | Built | `app/auth/service.py` |
| An Admin can't change their own roles. Granting `owner` and every phone change need an Owner's approval; a new number works only after a code sent to it. | Built (confirmed) | `app/services/users.py` |
| Counter is never the placing PO or the handover recorder; a decider is never the counter. | Rule + DB CHECK built; endpoints in phase 4 | `app/rules/deciders.py` |
| Every mismatch, at handover or after, is decided by the placing PO (another active PO if they left), never the counter. Owners are told but don't decide. Replaces the earlier Owner-decides-handover rule. | Built (Faiz, 10 Dec 2026) | `app/rules/deciders.py` |
| Drivers are paid outside the app: no "Driver pay" expense type in the starting data. Admins manage expense types. | Built (Faiz, 10 Dec 2026) | `app/cli.py` |
| Spot checks apply `counted − system at check time`; expire after 24 hours; checker can't manage that warehouse. | Rule built; endpoints in phase 5 (24 h confirmed) | `app/rules/deciders.py`, guide |
| Orders can be cancelled before departure. | Confirmed, phase 4 | guide |
| Sale voiding is built before go-live: POS asks with a reason, another PO approves, stock goes back, refund noted. | Built (confirmed) | `app/services/sales.py`, migration 0003 |
| Owners use a PIN before approving or paying claims. The first PIN is set from a sign-in less than 15 minutes old (`POST /auth/owner/pin`); wrong PINs count toward the same lock as Admin PINs. | Built (confirmed) | `app/auth/service.py`, `app/services/expenses.py` |
| Rate limiter lets requests through if Redis is briefly down; database code limits still apply. | Built | `app/config.py` |
| Phone numbers are normalised with a small built-in function, not the `phonenumbers` library. | Built | `app/phones.py` |
| Sign-in is by "reverse" WhatsApp: the app shows a 6-digit code, the person sends it from their own WhatsApp to the business number, Meta's signed webhook proves the sender; only the browser that asked (secret cookie) is signed in. Typing a shown code is refused. Unknown phones get a decoy code. SMS stays available (`SIGNIN_CHANNEL=sms`) but no provider is connected. | Built (Faiz, 10 Dec 2026) | `app/whatsapp.py`, `app/auth/otp.py`, migration 0004 |
| Offline mode: the phone queues actions and sends them to `POST /sync`; the server checks each with the normal rules. Offline: sales, delivery handover and count, stock counts, spot checks (and applying them), losses. Expense claims, delay reports, everything with a PIN, people and phone changes, and sign-in need network. Actions older than 3 days (or in the future) are refused. An offline sale with too little stock on record is kept, the gap is recorded as a `shortfall` movement (stock never goes below zero) and the POs are told. The person and the POs are told about every rejection. One person per phone; the app blocks sign-out while records are unsynced. Photos wait on the phone and upload first. | Built (Faiz, 10 Dec 2026) | `app/services/sync.py`, `app/blueprints/sync.py`, migration 0005, `docs/OFFLINE.md` |
| Organisations above everything, with Kadabu as the only one; top-level tables carry `organisation_id`; numbers and names unique per organisation. | Built (Faiz, 8 Dec 2026) | `app/models/organisations.py`, `app/tenancy.py`, migration 0002 |
| A phone number stays unique across all organisations, so sign-in needs no organisation picker. | Built; revisit if one person works for two organisations | `app/models/people.py` |
