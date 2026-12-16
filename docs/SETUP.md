# Setup: accounts, keys and where each value goes

Everything runs locally with Docker and no accounts except an LLM key. The accounts below
are for the deployed demo. Each row ends with the `.env` names to fill in. Every service
here has a free tier that is enough for a portfolio demo (checked November 2026; re-check
limits before launch).

> **Security note:** keys go in `.env` (gitignored) locally, and in Vercel / GitHub
> secrets for deployment. Never paste them into issues, commits or chat. If a key was ever
> shared somewhere it shouldn't be, rotate it in that service's console.

---

## 0. NVIDIA NIM (the main LLM, free tier)

1. Go to **https://build.nvidia.com** and sign in (an NVIDIA developer account is free).
2. Open any model page (e.g. *nemotron-3-ultra*) and click **Get API Key**. The key starts
   with `nvapi-`.
3. `.env`: `NVIDIA_API_KEY=…` (base URL `https://integrate.api.nvidia.com/v1` is the default)

NIM's hosted endpoints speak the OpenAI chat API, so the app uses `langchain-openai` with
that base URL. Runs nobody is watching (Slack, the daily schedule, evals) use
`nvidia/nemotron-3.5-lightning-30b-a3b`, then `nemotron-3-ultra`, then Gemini. The free tier
has quota to spare but answers in 5-15 s a call, so the public web demo (`DEMO_LLM_CHAIN`)
tries Gemini first and uses NIM when Gemini is out of quota or overloaded.

## 1. Gemini API (fallback LLM, free tier)

1. Go to **https://aistudio.google.com** and sign in with a Google account.
2. Click **Get API key** → **Create API key**. Don't link a billing account; that keeps
   you on the free tier.
3. `.env`: `GOOGLE_API_KEY=…`

The free tier sets per-project limits on requests per minute and per day. Gemini is the
fallback when NIM is overloaded or rate-limited.
Free-tier prompts may be used by Google to improve its products, so the demo uses fake
data only.

## 2. Ollama Cloud (optional, needs paid credits)

1. **https://ollama.com** → **Sign up**.
2. Avatar → **Settings** → **Keys** → **Add API key**.
3. `.env`: `OLLAMA_API_KEY=…` (base URL is `https://ollama.com`, already the default)

## 3. Supabase (Postgres)

1. **https://supabase.com** → **Start your project** → sign in with GitHub.
2. **New project**. Pick the region your Vercel API function runs in (this repo uses `fra1`,
   so *Central EU (Frankfurt)*), and save the database password somewhere safe.
3. When it's ready, click **Connect** (top bar) → **Connection string** → **Session pooler**
   (port **5432**, works over IPv4 from Vercel). Use it for both `DATABASE_URL` and
   `DATABASE_URL_DIRECT`, with `[YOUR-PASSWORD]` replaced.
4. Sharing the Supabase project with another app? Set `DB_SCHEMA=opsagent` and every
   table lives in its own schema; nothing in `public` is touched.
5. The anon/service-role API keys are **not** needed; the backend talks to Postgres directly.

Free projects pause after 7 idle days; the `keepalive.yml` workflow pings `/api/health` on ops-agent, lead-router and ask-your-data every 2 days, which keeps both Supabase projects awake (lead-router shares this one).

## 4. Upstash (Redis + QStash)

1. **https://console.upstash.com** → sign in.
2. **Redis** → **Create database** → name `ops-agent`, region **eu-central-1** (same region as the database) → Create.
   Under **REST API**, copy:
   - `UPSTASH_REDIS_REST_URL`
   - `UPSTASH_REDIS_REST_TOKEN`
3. **QStash** (left menu) → copy:
   - `QSTASH_TOKEN`
   - `QSTASH_CURRENT_SIGNING_KEY`
   - `QSTASH_NEXT_SIGNING_KEY`
   - set `QSTASH_URL=https://qstash.upstash.io`

The *management API key* (a UUID under Account → Management API) is **not** used by the app.

## 5. Slack (approval buttons)

1. Create a free workspace for the public sandbox: **https://slack.com/get-started** →
   *Create a new workspace* (e.g. "Ops Agent Demo").
2. **https://api.slack.com/apps** → **Create New App** → **From a manifest** → pick the workspace →
   paste `infra/slack-manifest.yaml` (its URLs point at the deployed API; change them for your own deploy).
3. **Install to Workspace** → Allow.
4. Copy:
   - **OAuth & Permissions** → *Bot User OAuth Token* (`xoxb-…`) → `SLACK_BOT_TOKEN`
   - **Basic Information** → *Signing Secret* → `SLACK_SIGNING_SECRET`
5. In Slack, create `#ops-demo` and `/invite @ops-agent`.
6. Your own member ID (profile → ⋯ → *Copy member ID*) → `SLACK_OPS_LEAD_IDS`. Only these people can decide **real** drafts in Slack.
7. For visitors: **Workspace settings → Invitations** → turn on an invite link, and put it in the README.

## 6. Google Cloud (Gmail + Sheets for the real setup)

1. **https://console.cloud.google.com** → project picker → **New project** (`ops-agent`).
2. **APIs & Services → Library**: enable **Gmail API** and **Google Sheets API**.
3. **APIs & Services → OAuth consent screen** (Google Auth Platform):
   - User type **External**; app name *Ops Agent*; your email for support/developer contact.
   - **Audience → Test users → Add users**: add your own Gmail address.
   - Leave publishing status as **Testing** (no Google verification needed for a portfolio).
4. **Credentials → Create credentials → OAuth client ID** → *Web application*:
   - Authorized redirect URIs:
     - `http://localhost:3000/api/auth/google/callback`
     - `https://ops-agent-two.vercel.app/api/auth/google/callback` (your web domain)
   - copy **Client ID** → `GOOGLE_OAUTH_CLIENT_ID`, **Client secret** → `GOOGLE_OAUTH_CLIENT_SECRET`.
5. **Credentials → Create credentials → API key** → *Edit* → restrict to **Google Sheets API**
   → `GOOGLE_SHEETS_API_KEY` (only used to read the public sample sheet).
   The app asks for `gmail.readonly` (threads with your contacts) and `gmail.compose` (save a draft, then
   send it; that is what makes a retry safe). An earlier connection without `gmail.compose` keeps reading
   but can't send: `/admin` shows **Reconnect**.
6. `OPS_LEAD_EMAILS=` your Gmail address (only these accounts can open `/admin`).

⚠️ In *Testing* mode, Google refresh tokens **expire after 7 days**. Reconnect Gmail in
`/admin` shortly before recording the video or demoing the real send.

## 7. Vercel (hosting)

1. **https://vercel.com/signup** → *Continue with GitHub* (Hobby plan).
2. In a terminal: `vercel login`.
3. Deployment is two Vercel projects from this repo (`npx vercel@latest deploy --prod` in each folder):
   - `ops-agent-api`: root directory `backend/` (FastAPI via `api/index.py`, region `fra1`, 300 s max)
   - `ops-agent`: root directory `web/` (Next.js, `vercel.json` sets the framework), with `API_ORIGIN` = the API project URL

4. API project environment: `ENV=prod`, `PUBLIC_BASE_URL` (the API's own URL, where QStash delivers),
   `WEB_ORIGIN` (the web URL), `QSTASH_URL=https://qstash.upstash.io`, and the values from the other sections.
   The API **refuses to start** when `SESSION_SECRET`, `CRON_SECRET`, `TURNSTILE_SECRET_KEY` or the QStash
   signing keys are missing or are the public local ones.
5. Apply database migrations before each deploy that adds one, with the production `DATABASE_URL_DIRECT` and
   `DB_SCHEMA` set: `make migrate`.
6. Once, after the first deploy: `uv run --project backend python scripts/schedule_sweep.py` (production
   environment). It creates the QStash schedule that finishes anything that got stuck.

## 8. Cloudflare Turnstile (bot check on "Run now")

1. **https://dash.cloudflare.com/sign-up** → **Turnstile** (left menu) → **Add widget**.
2. Name `ops-agent`; hostnames: your Vercel domain and `localhost`; mode **Managed**.
3. Copy **Site key** → `NEXT_PUBLIC_TURNSTILE_SITE_KEY` (web project) and
   **Secret key** → `TURNSTILE_SECRET_KEY` (API project).

## 9. Langfuse (LLM tracing, optional)

1. **https://cloud.langfuse.com** → sign up (choose the US or EU region).
2. Create an organisation and project → **Settings → API Keys → Create new API keys**.
3. `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, and `LANGFUSE_HOST`
   (`https://us.cloud.langfuse.com` or `https://cloud.langfuse.com`).

The public **Trace** page in the app works without Langfuse; Langfuse adds token-level
detail for debugging.

## 10. App secrets you generate yourself

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"                        # SESSION_SECRET
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"  # FERNET_KEY
python -c "import secrets; print(secrets.token_urlsafe(24))"                        # CRON_SECRET
```

## 11. GitHub

The repository's Actions need these secrets for the live eval run
(**Settings → Secrets and variables → Actions**): `NVIDIA_API_KEY`, `GOOGLE_API_KEY`.
Add a repository *variable* `DEMO_URL` (the deployed web URL) for the keepalive job.
