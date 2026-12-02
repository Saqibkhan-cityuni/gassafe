# CertMinder

Automatic gas safety certificate renewals for UK letting agents and landlords.

**How it works:** it pulls every property and certificate from the agent's software (Arthur Online), or reads uploaded PDFs/photos with AI. It reminds landlords 70 days before expiry, auto-books a local Gas Safe engineer inside the 2-month window (so the landlord keeps their anniversary date), re-offers jobs engineers don't accept, escalates anything still unbooked at 21 days, and resets the date when the engineer uploads the new certificate.

You earn a booking fee on every job (default £15 on top of the engineer's price).

## Run it locally (5 minutes)

```bash
pip install -r requirements.txt
python manage.py migrate
python manage.py seed_demo         # demo agency, 3 engineers, 24 properties
python manage.py run_daily         # sends reminders and books engineers (printed to the console)
python manage.py runserver
```

* Website: http://127.0.0.1:8000
* Agent dashboard: log in as `demo` / `demo-pass-123`
* Admin (approve engineers, see everything): `/admin`, log in as `admin` / `admin-pass-123`
* Engineer portals: links are printed by `seed_demo`

Run the tests with `python manage.py test core`.

## What's in the box

| Part | Where |
|---|---|
| Data model (agency, landlord, property, certificate, engineer, booking, reminder log) | `core/models.py` |
| Arthur Online sync (OAuth, X-EntityID header, paging, token refresh, demo mode) | `core/services/arthur.py` |
| AI certificate reader (Claude for scans/photos, regex fallback for typed PDFs) | `core/services/extractor.py` |
| Daily engine: reminders, auto-booking, re-offers, escalation, completion | `core/services/scheduler.py` |
| Email + SMS (Twilio) with a log so nothing is sent twice | `core/services/notify.py` |
| Website, dashboard, bulk upload, review queue, engineer portal, landlord one-tap page | `core/views.py`, `core/templates/core/` |
| Cron command | `python manage.py run_daily` |

## Going live: your checklist

1. **Arthur:** once support grants API access, register an app under *Settings → OAuth Applications* with redirect URL `https://YOURDOMAIN/arthur/callback/`. Put the client ID and secret in `.env`. Then confirm the certificate field names against a real response and adjust `_map_property()` / `_map_certificate()` in `arthur.py` if needed (that's the only place they're used). Note that Arthur has no sandbox, so test with your first agent's real (read-only) account.
2. **Claude API key:** add `ANTHROPIC_API_KEY` so scans and phone photos can be read.
3. **Twilio:** add credentials for SMS. Use a UK sender number.
4. **Email:** any SMTP provider (Postmark, SendGrid, Amazon SES).
5. **Hosting:** Render, Railway or a small VPS. Set `DJANGO_DEBUG=0`, `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`, Postgres vars and `SITE_URL`, run `python manage.py collectstatic`, then serve with `gunicorn certminder.wsgi`.
6. **Cron:** schedule `python manage.py run_daily` every morning (e.g. 7:30am).
7. **Engineers:** new sign-ups arrive switched off. Check each Gas Safe number on the Gas Safe Register, then tick *active* in the admin.
8. **Legal:** you'll need a data-processing agreement with each agency (you're a GDPR processor), a privacy policy, and terms covering that engineers are independent contractors. Register with the ICO (around £52/year).

## Next features worth building

* Payments: take the landlord's card on the one-tap page (Stripe Checkout) and pay engineers out (Stripe Connect).
* EICR (5-yearly) and EPC tracking; the model already supports both types.
* Reapit and Alto connectors alongside Arthur.
* Tenant access: text the tenant to confirm the visit slot.
