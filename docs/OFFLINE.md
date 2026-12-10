# Offline mode: how the app talks to the server

For the frontend developer. The server side is built (migration 0005). The phone side, meaning
the local copy of the data, the queue of actions and the sync screen, is the app's job.

## The idea

1. While online, the app keeps a copy of `GET /app/state` on the phone.
2. Without network, the person keeps working. Each action is saved in a queue on the phone
   (in IndexedDB, for example) and also applied to the local copy, so the screens update.
3. When the network comes back, the app sends the queue to `POST /sync`, oldest first. Then it
   reloads `GET /app/state`. The server's answer is the truth; the local copy was only a guess.

## `POST /api/v1/sync`

The person must be signed in with a role chosen, as for every other call.

```json
{
  "items": [
    {
      "clientRef": "a1b2c3d4-0001",
      "kind": "sale",
      "recordedAt": "2026-12-10T09:15:00+01:00",
      "body": { "items": [{ "productId": "…", "qty": 10 }], "payMode": "full",
                "payment": { "amount": 125000, "method": "cash" } }
    }
  ]
}
```

- `clientRef`: made on the phone when the action is recorded, and never reused. 8 to 80
  characters from `A-Z a-z 0-9 . _ : -` (a UUID is fine). Unique per person.
- `kind`: one of the kinds below.
- `recordedAt`: when the person did it, with a time zone. Must be within the last 3 days, and not
  more than 5 minutes ahead of the server.
- `body`: the same JSON the online endpoint takes, plus the extra fields listed below.
- At most 50 items per call; send more in several calls, in order.

| kind | Online endpoint it replaces | Who (active role) | Extra in `body` |
| --- | --- | --- | --- |
| `sale` | `POST /sales` | POS | `clientRef` may be left out; if given it must equal the item's |
| `order_arrive` | `POST /orders/:id/arrive` | PO | `order`: the order's id or number |
| `order_count` | `POST /orders/:id/count` | Manager | `order`: the order's id or number |
| `loss` | `POST /stock-requests` (kind loss) | Manager | `kind` not needed |
| `stock_count` | `POST /stock-requests` (kind count) | Manager | `kind` not needed |
| `spot_check` | `POST /spot-checks` | PO | none |
| `spot_check_apply` | `POST /spot-checks/:id/apply` | PO | `checkId`, or `checkRef` = the `clientRef` of a `spot_check` item sent earlier |
| `expense` | `POST /expenses` | PO | none |

Anything else (voids, approvals, payments with a PIN, people, settings, sign-in) is answered
`NEEDS_NETWORK`. The app should not offer those screens without network.

## The answer

Always HTTP 200 once the batch itself is valid, with one result per item, in the same order:

```json
{
  "results": [
    { "clientRef": "a1b2c3d4-0001", "status": "accepted", "result": { "...": "same body as the online endpoint" } },
    { "clientRef": "a1b2c3d4-0002", "status": "flagged", "result": { }, "flag": "Too little stock on record: Malt drink 33cl · 24-pack 5 packs short" },
    { "clientRef": "a1b2c3d4-0003", "status": "rejected", "error": { "code": "TOO_OLD", "message": "…", "details": {} } },
    { "clientRef": "a1b2c3d4-0004", "status": "retry", "error": { "code": "TRY_AGAIN", "message": "Send this again." } }
  ],
  "serverTime": "2026-12-10T10:02:11+00:00"
}
```

- `accepted`: saved. Remove it from the queue.
- `flagged`: saved, but a PO will check it. Remove it from the queue and show the `flag` text.
  Today this only happens for a sale when the system had too little stock: the sale is kept, the
  gap is recorded, and the POs are told.
- `rejected`: not saved, and sending it again gives the same answer. Remove it from the queue
  and show the message so the person can redo it. The person and the POs also get a notice.
- `retry`: the server was busy. Keep it in the queue and send it again later.

Safe to resend: if the connection drops before the answer arrives, send the same items again.
Each `clientRef` is applied at most once, and the server returns the first answer. Reusing a
`clientRef` for a different action gives `IDEMPOTENCY_CONFLICT`.

Errors for the whole batch (nothing was processed): 401 not signed in, 403 no role chosen, 400 a
malformed batch (for example the same `clientRef` twice in one call, or more than 50 items).

## Photos

Photos are uploaded before the items that use them. `POST /uploads` now takes an optional
`clientRef`. Sending the same upload again with the same `clientRef` returns the same `fileId`
(HTTP 200 instead of 201), so a retry makes no copy. `upload` is `null` once the photo is
already in use. Then put the `fileId` in the item's body. The 8 MB limit stays; shrink photos
on the phone.

## Rules the app enforces (the server can't see the phone)

- One person per phone. Don't allow sign-out while the queue has unsent items.
- After 3 days without network, ask the person to get online before recording more. The server
  refuses items older than 3 days.
- Only send items from the person who is signed in. Each receipt belongs to that person.

## Good to know

- An offline sale keeps the time it happened, so daily reports count it on the right day.
- A stock count or spot check done offline is compared with the stock as it was at `recordedAt`,
  not when it synced. A spot check applied offline counts if it was pressed within its 24 hours.
- Prices: the server always uses today's prices. If a price changed while the phone was offline,
  a "full payment" sale at the old price is rejected and must be redone.
