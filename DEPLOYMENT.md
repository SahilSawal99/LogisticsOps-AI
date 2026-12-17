# Putting the console on the public URL

Right now <https://logisticsops-ai.netlify.app> serves the **demo** in `src/` —
a self-contained page that needs no backend. The real console lives in
`frontend/` and is a dashboard over a database: with no API behind it, a
visitor gets "Something went wrong" and nothing else.

So the order matters. Deploy the backend first, then point Netlify at the
console. Each step below has been written against the actual config in this
repository, but **none of it has been run against a live Render account** —
there isn't one yet.

---

## 1. The backend, on Render

1. Sign in at <https://render.com> with GitHub.
2. **New +** → **Blueprint**, choose this repository. Render reads
   [`render.yaml`](render.yaml) and proposes a web service plus a Postgres
   instance.
3. It will ask for the values marked `sync: false`:

   | variable | what to put |
   |---|---|
   | `API_KEYS` | mint one locally: `cd backend && python -m scripts.mint_api_key you admin`, then paste the digest line it prints — **not** the secret |
   | `CORS_ORIGINS` | `https://logisticsops-ai.netlify.app` |
   | `OPENROUTER_API_KEY` | optional; without it the agent runs on rules and templates |

   Leave the inbound webhook secrets blank unless you are wiring Twilio or
   Mailgun. An unconfigured provider answers 503 rather than accepting
   traffic it cannot verify.

4. **One manual fix.** Render hands out a `postgresql://…` URL and this app
   uses the asyncpg driver, so edit `DATABASE_URL` on the service to read:

   ```
   postgresql+asyncpg://…the rest unchanged…
   ```

   Without the `+asyncpg` the app will not start, and the log will say so.

5. Deploy. First boot runs `alembic upgrade head`, loads the 2,000-row export
   and triages it, which takes about a minute. Then:

   ```bash
   curl https://<your-service>.onrender.com/api/health/ready
   ```

   `200` with `"status": "ready"` means the database is connected.

> The free tier sleeps after 15 minutes idle, so the first request after a
> quiet spell takes ~30 seconds. It is also deleted after 90 days. Fine for a
> demo; not fine for anything holding real approval decisions.

---

## 2. Point Netlify at the console

Only after step 1 answers `200`. Add `netlify.toml` at the repository root:

```toml
[build]
  base    = "frontend"
  command = "npm run build"
  publish = "dist"

[build.environment]
  # Same origin: the proxy below forwards /api to the backend, so the browser
  # never makes a cross-origin request and CORS stays closed.
  VITE_API_URL = ""

# The console is a single-page app: every route it owns must resolve to
# index.html, or a refresh on /approvals is a 404 from Netlify.
[[redirects]]
  from = "/api/*"
  to = "https://<your-service>.onrender.com/api/:splat"
  status = 200
  force = true

[[redirects]]
  from = "/*"
  to = "/index.html"
  status = 200
```

A `netlify.toml` in the repository overrides the dashboard, so this is
reviewable in a pull request and revertible with a revert.

**What visitors will see:** the sign-in screen, because the console requires
an operator key. That is correct — it shows customer complaints and can
approve replies that commit money. If you want something anyone can look at,
keep the demo instead and link to it.

---

## 3. What this costs you

| | free tier |
|---|---|
| Render web service | sleeps when idle, 750 hours/month |
| Render Postgres | 1 GB, **deleted after 90 days** |
| Netlify | 100 GB bandwidth/month |

For anything beyond a demo, the Postgres expiry is the one that matters:
approvals and the audit trail are the only data here that cannot be
regenerated.

---

## Keeping the demo instead

Perfectly reasonable. The page in `src/` shows the same domain, needs no
backend, costs nothing to run and cannot leak customer data because it has
none. Its figures now match what the system actually measures — 29.7%
auto-resolved on the 2,000-row export, not the 48.5% it used to claim.
