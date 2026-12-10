# Going live

Plain steps to put Kadabu Central Log on the internet. Do them in order.

## 0. What still blocks go-live

- **WhatsApp business number.** People sign in by sending a code from their own WhatsApp to Kadabu's
  WhatsApp number (section 2a). Until that number is set up with Meta, nobody can sign in.
- **Phone alerts (Web Push)** are built but have not been tried against a real push service. Test on one
  Android phone and one iPhone (the iPhone needs Kadabu added to the Home Screen first) before telling the team.

## 1. The shape

One web address serves both parts, so the sign-in cookie just works:

```
https://app.example.com/          → the app's built files (dist/ from the frontend)
https://app.example.com/api/...   → this backend (gunicorn)
```

Pieces to rent:

| Piece | Why | Examples |
| --- | --- | --- |
| A small Linux server (2 GB RAM) | runs the backend, the worker and the web server | Hetzner, DigitalOcean, AWS Lightsail |
| Managed PostgreSQL 16 | the data, with daily backups | the same provider's managed database |
| Redis | rate limits, SMS and push queue | managed Redis or on the server |
| S3-compatible storage | photos (invoices, damage, receipts) | Cloudflare R2, AWS S3 |
| A domain with HTTPS | | any registrar; Caddy gets the certificate by itself |

## 2. Settings (environment variables)

| Name | Value |
| --- | --- |
| `APP_ENV` | `production` |
| `SECRET_KEY` | 40+ random characters (`python -c "import secrets;print(secrets.token_urlsafe(48))"`) |
| `DATABASE_URL` | `postgresql+psycopg://kadabu_app:...@host:5432/kadabu` (the limited app user, see `scripts/db_roles.sql`) |
| `DATABASE_MIGRATE_URL` | the migration user, only used by `flask db upgrade` |
| `REDIS_URL` | `redis://...` |
| `APP_ORIGIN` | `https://app.example.com` (must be https, no trailing slash) |
| `TRUSTED_PROXIES` | `1` (Caddy sits in front) |
| `SIGNIN_CHANNEL` | `whatsapp` (the default). `sms` only if an SMS company is connected later |
| `WHATSAPP_NUMBER` | the business number people send codes to, in `+234...` form |
| `WHATSAPP_APP_SECRET` | Meta app → App settings → Basic → App secret |
| `WHATSAPP_VERIFY_TOKEN` | any long random text you make up; type the same text into Meta (section 2a) |
| `WHATSAPP_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID` | optional: lets Kadabu reply "you're signed in" on WhatsApp |
| `STORAGE_BACKEND` | `s3` |
| `STORAGE_ENDPOINT` | R2: `https://<account>.r2.cloudflarestorage.com`; AWS: leave empty |
| `STORAGE_BUCKET`, `STORAGE_KEY`, `STORAGE_SECRET` | from the storage provider; the bucket stays private |
| `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY` | make once: `pip install py-vapid && vapid --gen && vapid --applicationServerKey` |
| `VAPID_SUBJECT` | `mailto:` plus an address you read |
| `DISPLAY_TZ` | `Africa/Lagos` |
| `OTP_DEV_CODE` | **leave unset** (the app refuses to start if it is set in production) |

The app checks these at start-up and stops with a clear message if one is wrong.

### 2a. WhatsApp sign-in setup (once)

How it works: the app shows a code like `KADABU 482913` and a button that opens WhatsApp with that
message ready. The person sends it to Kadabu's number. Meta passes the message to the backend, which
checks it came from the phone number being signed in, and the app continues by itself.

Cost: messages people send to a business are free. The optional "you're signed in" reply is a
service message; Meta gives the first 1,000 a month free per business number, which a team this
size won't reach.

1. Get a phone number that is **not** on the normal WhatsApp or WhatsApp Business app (a new SIM is
   easiest). It only needs to receive one SMS or call from Meta to verify it.
2. At developers.facebook.com create an app of type **Business**, add the **WhatsApp** product, and
   add the number under WhatsApp → API Setup. Finish the business verification Meta asks for.
3. WhatsApp → Configuration → Webhook: callback URL `https://app.example.com/api/v1/webhooks/whatsapp`,
   verify token = your `WHATSAPP_VERIFY_TOKEN`. Click Verify, then subscribe to the **messages** field.
4. Put the app secret, verify token and number in the settings above. For replies, also create a
   permanent System User token with `whatsapp_business_messaging` and set `WHATSAPP_TOKEN` and
   `WHATSAPP_PHONE_NUMBER_ID`.
5. Test: sign in on a phone, tap "Send on WhatsApp", send, and the app should continue within seconds.

### Photo bucket CORS

Phones upload photos straight to the bucket, so the bucket must accept uploads from the app's address:

```json
[{ "AllowedOrigins": ["https://app.example.com"], "AllowedMethods": ["POST"], "AllowedHeaders": ["*"], "MaxAgeSeconds": 3000 }]
```

## 3. First deploy

```bash
# on the server
git clone <backend repo> && cd Kadabu-Backend
python3.12 -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt
flask db upgrade                       # uses DATABASE_MIGRATE_URL
flask create-admin "Full Name" "0803 000 0000"   # the first Admin; never run `flask seed` here
gunicorn -w 3 -b 127.0.0.1:8000 wsgi:app
rq worker                              # second process: sends SMS and push
```

Run gunicorn and the worker as services (systemd) so they restart after a reboot.

Build the app on your computer or in CI and copy `dist/` to the server:

```bash
cd kadabu-pwa && npm ci && npm run build      # leave VITE_API_URL empty
```

Caddy (`/etc/caddy/Caddyfile`):

```
app.example.com {
    handle /api/* {
        reverse_proxy 127.0.0.1:8000
    }
    handle {
        root * /srv/kadabu/dist
        try_files {path} /index.html
        file_server
    }
    @sw path /sw.js /push-sw.js /index.html
    header @sw Cache-Control "no-cache"
}
```

`sw.js` and `index.html` must not be cached, or phones keep an old version of the app.

## 4. Before telling the team

- [ ] `https://app.example.com/health` answers OK.
- [ ] Sign in as the Admin (PIN, then code), add one person per role, and sign in as each.
- [ ] One full order: place, invoice photo, departure, arrival, count, mismatch decision.
- [ ] One sale, one credit sale and a payment; one expense claim approved and paid with the Owner PIN.
- [ ] Phone alerts on one Android phone and one iPhone.
- [ ] A database backup restored once into a spare database, to prove backups work.

## 5. Looking after it

- **Backups:** daily automatic database backups, kept 14 days at least. The photo bucket keeps itself.
- **Errors:** the backend logs one JSON line per request; send logs to the provider's log viewer and set an
  alert on many 5xx answers. `/health` can be watched by any uptime checker (e.g. UptimeRobot).
- **Updates:** `git pull && pip install -r requirements.txt && flask db upgrade`, then restart gunicorn and
  the worker. Migrations so far only add things; read each new one before running it.
