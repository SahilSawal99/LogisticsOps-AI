# Deployment

There are three deployable pieces. Only one of them is deployed today.

| piece | lives in | deployed? | who reaches it |
|---|---|---|---|
| **Public customer app** | `src/` | **Yes** — <https://logisticsops-ai.netlify.app>, auto-deployed from `main` | anyone |
| **Backend API** | `backend/` | **No** | the public app, via a Netlify proxy; operators |
| **Operations console** | `frontend/` | **No** | operators only, with a key |

Because the backend is not deployed, the public site's chat cannot answer.
When LOG-002 was audited, `POST /api/chat` on the live site returned the
Netlify 404 page. The app handles that honestly — the visitor reads "The
service could not be reached" and is told nothing was changed on their order —
but it does not work until step 1 is done.

**None of the steps below has been run against a live Render account** — there
isn't one. Each was written against the actual configuration in this
repository and, where it could be, checked locally.

---

## 1. The backend, on Render

1. Click this, and sign in to Render with GitHub when it asks:

   [![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/SahilSawal99/LogisticsOps-AI)

   It opens Render's Blueprint flow for this repository directly. Render
   reads [`render.yaml`](render.yaml) and proposes a web service plus a
   Postgres instance. (The long way round is **New +** → **Blueprint** →
   choose this repository; it ends in the same place.)
2. Review what it proposes; nothing needs changing.
3. Decide what this deployment *is*, because the blueprint cannot:

   | `APP_MODE` | when | what changes |
   |---|---|---|
   | `production` (blueprint default) | real customers, real order system | Stub order data and demo customer auth are refused. Until a real order provider is configured, order questions get an honest "integration not configured" (from LOG-002 Phase 2). |
   | `demo` | a public showcase | Stub order data is allowed and every response labels it as demo data. |

   This is the main decision in this whole document. See
   [`docs/BLOCKERS.md`](docs/BLOCKERS.md).

4. It will ask for the values marked `sync: false`:

   | variable | what to put |
   |---|---|
   | `API_KEYS` | **optional — leave it blank.** Render generates `OPERATOR_KEY` itself (`generateValue: true` in `render.yaml`), and the backend turns that into an admin operator key, so the service starts authenticated with nothing typed in. Add `API_KEYS` digest lines later for one key per person. To sign in to the console, reveal `OPERATOR_KEY` under the service's **Environment** tab. |
   | `CORS_ORIGINS` | only the origins whose *browser* calls this API directly — the operations console, if you deploy it. **Not** the public site: it goes through the Netlify proxy, which CORS does not govern. Never `*`. |
   | `OPENROUTER_API_KEY` | optional; without it the agent answers from rules and templates, and every response says so in `answer_source` |

   Leave the inbound webhook secrets blank unless you are wiring Twilio or
   Mailgun. An unconfigured provider answers 503 rather than accepting
   traffic it cannot verify.

5. Nothing to edit in `DATABASE_URL`. Render supplies `postgresql://…`, and
   the app rewrites it to the async driver itself (an earlier version of this
   guide asked for a manual edit; missing it crashed the service at boot with
   `No module named 'psycopg'`). The service also listens on the `$PORT`
   Render assigns.

6. Deploy. First boot runs `alembic upgrade head`, loads the 2,000-row export
   and triages it, which takes about a minute. Then:

   ```bash
   curl https://<your-service>.onrender.com/api/health/ready
   ```

   `200` with `"status": "ready"` means the database is connected.

**If it refuses to start**, the log lists every reason at once, for example:

```text
RuntimeError: This configuration must not run:
  - CUSTOMER_AUTH_MODE=demo with APP_MODE=production. ...
  - API_KEYS is empty with APP_MODE=production. ...
```

Each line names the variable and what to set it to. None prints a secret.

> The free tier sleeps after 15 minutes idle and takes a while to wake. The
> public app handles that: it starts waking the backend as soon as the page
> opens, and if a message is sent while it is still asleep the chat says
> "Starting the service up…" and waits up to 90 seconds before sending —
> once, so the message is never recorded twice. The app itself is live about
> two seconds after its container starts; the rest is Render. The free
> Postgres is deleted after 90 days. Fine for a demo; not fine for anything
> holding real approval decisions.

---

## 2. Connect the public site to it

Only after step 1 answers `200`.

In Netlify: **Site configuration → Environment variables → Add a variable**

| key | value |
|---|---|
| `BACKEND_ORIGIN` | `https://<your-service>.onrender.com` — https, no trailing path |

Then **Deploys → Trigger deploy**. That is the whole step; nothing in the
repository needs editing.

What happens: the build command is
[`scripts/netlify-build.sh`](scripts/netlify-build.sh), not `npm run build`.
After building, it writes `dist/_redirects`:

```text
/api/*  https://<your-service>.onrender.com/api/:splat  200!
/*  /index.html  200
```

The first line is a proxy, not a redirect: the browser asks the Netlify site
for `/api/chat`, and Netlify's servers fetch it from Render. The browser never
makes a cross-origin request, so there is no CORS preflight and the backend's
`CORS_ORIGINS` does not need to list the site.

Why a script and not `netlify.toml`: Netlify does not expand environment
variables inside `netlify.toml`, and it reads that file *before* the build
runs, so it cannot be edited during one. `_redirects` is read from the publish
directory *after* the build. The order of the two lines matters — Netlify takes
the first match — and CI checks it on every pull request.

With `BACKEND_ORIGIN` unset the build still succeeds, prints a warning, and
writes only the second line. The site then behaves exactly as it does today.
An `http://` origin fails the build rather than proxying in cleartext.

**Verify it:**

```bash
curl -s -X POST https://logisticsops-ai.netlify.app/api/chat \
  -H 'Content-Type: application/json' \
  --data '{"message":"how do returns work"}' | head -c 400
```

A JSON body with `"answer"`, `"decision"` and `"answer_source"` means the path
works end to end. The HTML 404 page means `BACKEND_ORIGIN` was not set when
the site was built.

---

## 3. The operations console (optional)

`frontend/` is an operator dashboard over customer complaints that can
approve replies committing money. **It must not be the public Netlify site**,
and an earlier version of this document said to make it exactly that.

It ships with its own [`Dockerfile`](frontend/Dockerfile) and
[`nginx.conf`](frontend/nginx.conf), which proxies `/api/` to the backend the
same way. `docker compose up` runs all three pieces locally on
<http://localhost:8080>. Deploying it publicly is a separate decision, not
made here; if you do, add its origin to the backend's `CORS_ORIGINS` only if
its browser calls the API directly rather than through its own proxy.

---

## 4. What this costs you

| | free tier |
|---|---|
| Render web service | sleeps when idle, 750 hours/month |
| Render Postgres | 1 GB, **deleted after 90 days** |
| Netlify | 100 GB bandwidth/month |

For anything beyond a demo, the Postgres expiry is the one that matters:
approvals and the audit trail are the only data here that cannot be
regenerated.

---

## Running it locally

```bash
docker compose up        # postgres + backend + console on :8080
npm run dev              # the public customer app on :5173, using that backend
```

`npm run dev` proxies `/api/*` to the compose stack's nginx on :8080 (see
`vite.config.ts`). Point it elsewhere with `DEV_API_TARGET`, e.g.
`DEV_API_TARGET=http://localhost:8000 npm run dev` for a backend run with
uvicorn directly.

`docker-compose.yml` sets `APP_MODE=demo`, because its order data is stub
data. It still requires `API_KEYS` — demo mode does not relax authentication.

**Put `API_KEYS` in a `.env` file at the repository root** (gitignored), not
only in the shell you happen to run compose from:

```bash
cd backend && python -m scripts.mint_api_key you admin   # prints the secret once, and the line below
cd .. && echo 'API_KEYS=<the digest line it printed>' > .env && chmod 600 .env
```

Compose substitutes `${API_KEYS}` from that file in any terminal. Without it,
a `docker compose up` from a new terminal starts the backend with an empty key
list, and it refuses to start: `API_KEYS is empty with APP_MODE=production`
(or `with DEBUG off` on older images).

**Use `docker compose up`, not `docker run` on the image.** The image carries
no configuration by design — no database address, no keys — so running it
alone exits at once with that same refusal. That is the safety check working,
not a broken image.

**After a code change, rebuild:** `docker compose up -d --build`. An image
built before a migration was added cannot start against a database that has
it: the backend crash-loops on `Can't locate revision identified by '...'`,
because the database is a version ahead of the code inside the image.

For the backend alone with no key, set `APP_MODE=test` **and** `DEBUG=true`.
Since LOG-002, `DEBUG=true` on its own no longer permits an open API: it means
verbose errors, not permission.
