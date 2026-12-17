# Gmail OAuth setup (per-customer sender accounts)

You need one Google Cloud OAuth client (the app's identity) and two different Gmail accounts (Customer A's and Customer B's senders). You also need two recipient inboxes you control, which must be different from the sender accounts.

## 1. Google Cloud project

1. Go to <https://console.cloud.google.com/> and create a project (e.g. `competitive-analysis-poc`).
2. APIs & Services → Library → enable Gmail API.
3. Google Auth Platform → Branding (older consoles: *OAuth consent screen*):
   - App name, support email, developer contact email.
   - User type: External. Publishing status: Testing.
4. **Audience → Test users → Add users:** add the two Gmail sender accounts (Customer A and Customer B). Only these accounts can complete the consent flow while the app is in Testing.
5. **Data access → Add scopes:** `openid`, `.../auth/userinfo.email`, `https://www.googleapis.com/auth/gmail.send`.
6. **Clients → Create client:**
   - Application type: Web application.
   - Authorised redirect URI: `http://localhost:8000/gmail/callback`. It must exactly match `GOOGLE_REDIRECT_URI`.
7. Copy the client ID and client secret into `.env` as `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`, then restart the backend.

## 2. Connect each customer's account

```bash
python scripts/demo.py customers   # registers Customer A and B
python scripts/demo.py connect     # prints one consent URL per customer
```

Open Customer A's URL in a browser, sign in as Gmail account A, and allow "Send email on your behalf". The callback page confirms *"Reports for customer 'Customer A' will now be sent from …"*. Then do the same with Customer B's URL and Gmail account B. A private window helps keep the two Google sessions apart. Run `python scripts/demo.py connect` again to see both connected senders.

With curl, call `GET /gmail/connect` with the customer's bearer token, then open the returned `authorization_url`.

## 3. Known limitations (Testing mode)

| Limitation | Effect | How the PoC handles it |
|---|---|---|
| Only listed test users can consent | Any other Google account gets `access_denied` | Add both sender accounts as test users |
| `gmail.send` is a restricted scope on an unverified app | Consent screen shows "Google hasn't verified this app" | Click *Advanced → Go to … (unsafe)*; fine for a PoC |
| Refresh tokens issued in Testing mode expire after 7 days | Sends after a week fail | Backend marks the connection `needs_reauth` and returns `GMAIL_REAUTH_REQUIRED`; reconnect via `/gmail/connect` |
| Gmail daily sending limits | Large volumes are rejected | Recorded as `GMAIL_SEND_REJECTED`; never reported as sent |

For production, the app would need Google verification (including a security assessment for restricted scopes), or Google Workspace domain-wide delegation for company-owned mailboxes.
