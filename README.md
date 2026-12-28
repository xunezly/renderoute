<div align="center">
  <img src="app/static/favicon.svg" alt="renderoute logo" width="64" height="64" />
  <h1>renderoute</h1>
  <p><strong>A LiteLLM-based web GUI managed AI router.</strong></p>
  <p>
    Connect OpenAI-compatible and Anthropic model providers to <strong>Claude Code</strong>, <strong>OpenAI Chat Completions</strong>, and the <strong>OpenAI Responses API</strong> through one base URL and router API key — built to deploy cleanly on Render with zero Node.js build step.
  </p>

  <p>
    <a href="https://render.com/deploy?repo=https://github.com/xunezly/renderoute">
      <img src="https://render.com/images/deploy-to-render-button.svg" alt="Deploy to Render" />
    </a>
  </p>

  <p>
    <a href="https://github.com/xunezly/renderoute">
      <img src="https://img.shields.io/badge/GitHub-xunezly%2Frenderoute-181717?logo=github&logoColor=white" alt="GitHub Repository" />
    </a>
    <a href="https://t.me/OpenRepos">
      <img src="https://img.shields.io/badge/Telegram-OpenRepos-26A5E4?logo=telegram&logoColor=white" alt="Telegram Channel" />
    </a>
    <img src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white" alt="Python 3.12" />
    <img src="https://img.shields.io/badge/FastAPI-0.168-009688?logo=fastapi&logoColor=white" alt="FastAPI" />
    <img src="https://img.shields.io/badge/LiteLLM-1.115.1-7C5CFF" alt="LiteLLM" />
    <img src="https://img.shields.io/badge/Render-Blueprint%20Ready-46E3B7?logo=render&logoColor=black" alt="Render Ready" />
    <img src="https://img.shields.io/badge/License-MIT-blue" alt="MIT License" />
  </p>
</div>

---
## RendeRoute
All your models. One open-source API.
🌐 Live site & docs: https://renderoute.xunez.app
---
---
## Preview

<p align="center">
  <img src="assets/preview.png" alt="renderoute landing page preview" width="840" />
</p>

---

## What It Does

**renderoute** is a **LiteLLM-based web GUI managed router** that lets developers manage model endpoints in a browser instead of hand-editing proxy YAML files:

1. **Sign in with Google** (Firebase Authentication — email/password user sign-up disabled; accounts are created automatically on first Google login).
2. **Create a router** by entering a name, provider format, upstream base URL, and upstream API key.
3. **Click _Fetch Model_** to pull available model IDs from your provider, add/remove models, and pick a default.
4. **Get one Base URL & one `ro-...` API key** that serves:
   - **Anthropic Messages / Claude Code:** `POST /v1/messages`, `POST /v1/messages/count_tokens`
   - **OpenAI Chat Completions:** `POST /v1/chat/completions`
   - **OpenAI Responses API:** `POST /v1/responses`
   - **Model Discovery:** `GET /v1/models`
   - Plus scoped per-router routes under `/r/<router-slug>/v1/...`

All routing, streaming, tool-calling translation, and protocol conversion are handled strictly by **LiteLLM**.

---

## Key Features

- **Web GUI router management** — create, edit, pause/resume, test, rotate keys, and delete routers with zero config files.
- **One-click model fetching** — queries upstream `/models`, lets you search, toggle, or add custom model IDs manually.
- **Built-in Playground & Activity Logs** — test Anthropic Messages, OpenAI Chat, and OpenAI Responses (including a sample `get_weather` tool call) and inspect latency/status/token logs.
- **Multi-user isolation** — Firebase Google-only login, per-owner router & log isolation, and an atomic **5-router limit per user**.
- **Hardened Admin Security Console (`/admin`)** — separate email/password login at `/admin/login`, shows **total signed-up users**, router/request totals, recent users (no API keys exposed), security audit log, **change admin email/password**, and **revoke all other sessions**. Secured with a dedicated `HttpOnly` / `SameSite=Strict` cookie, `token_version` invalidation, per-session CSRF token, same-origin checks, brute-force rate limiting (5 fails / 15 min → `429`), strict CSP (`script-src 'self'`), and PBKDF2-SHA256 (200k rounds).
- **SEO-ready public docs** — server-rendered landing page (`/`), developer docs (`/docs`, `/docs/claude-code`, `/docs/responses-to-messages`, `/docs/troubleshooting`), `sitemap.xml`, `robots.txt`, JSON-LD, Open Graph tags, and a real HTML/JSON `404` handler.

---

## Tech Stack Details

| Layer | Technology | Purpose |
| :--- | :--- | :--- |
| **Routing Engine** | **LiteLLM (`1.115.1`)** | `litellm.Router` powering `/v1/messages`, `/v1/chat/completions`, `/v1/responses`, streaming, tool calling, and token counting |
| **Backend & API** | **FastAPI (`0.168.5`)** + **Uvicorn (`0.58.0`)** | Async Python 3.12 web server, SSR pages, REST APIs, SSE streaming, and security middleware |
| **HTTP Client & Validation** | **httpx (`0.29.0`)** + **Pydantic (`2.14.4`)** | Upstream `/models` discovery, Google certificate fetching, and request validation |
| **Templates & Frontend** | **Jinja2 (`3.1.6`)** + Vanilla HTML / CSS / JS | Dark Render-inspired UI with **no Node.js build step** required |
| **Icons** | **Lucide Icons** (bundled locally) | Served from `app/static/icons.svg` with zero external icon CDN |
| **User Authentication** | **Firebase Authentication** (Google Sign-In) | Backend RS256 ID-token verification against Google's public certs (no service-account key needed) |
| **Admin Authentication** | Custom PBKDF2-SHA256 + HMAC session cookies | Separate cookie, CSRF tokens, `token_version` revocation, rate limiting, and audit logging |
| **Database** | **SQLite** (default) / **PostgreSQL** (optional) | WAL-mode SQLite out of the box; switch to Postgres via `DATABASE_URL` + `psycopg[binary]` |
| **Hosting & Deploy** | **Render** (`render.yaml` Blueprint) | Free-tier-friendly Python service binding `0.0.0.0:$PORT` with `/healthz` health checks |

---

## Deploy to Render

1. Fork or clone this repository on GitHub.
2. Click the button below to launch the Render Blueprint directly:

   [![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/xunezly/renderoute)

3. In Render, review [`render.yaml`](render.yaml) and set the prompted environment variables:
   - `ADMIN_EMAIL` — your admin panel email
   - `ADMIN_PASSWORD` — strong admin password (you can also change it later inside `/admin`)
   - `SESSION_SECRET` — auto-generated by Render
   - Optional: set `SITE_URL` if you later attach a custom domain (otherwise Render automatically uses your service's `*.onrender.com` URL).
4. **Firebase Console setup** (for Google user sign-in):
   - Open your Firebase project → **Authentication → Sign-in method** → enable **Google**, disable **Email/Password**.
   - Open **Authentication → Settings → Authorized domains** → add your Render/custom domain.
5. **Storage persistence note:** On Render's free tier, local SQLite resets on redeploy. To keep users and routers permanently:
   - **Render Disk (Starter+):** uncomment `disk` and `DATA_DIR=/data` in [`render.yaml`](render.yaml), **or**
   - **PostgreSQL:** set `DATABASE_URL` to a Render Postgres URL and add `psycopg[binary]` to [`requirements.txt`](requirements.txt).

---

## Deploy Locally (Step by Step)

### 1. Clone the repository

```bash
git clone https://github.com/xunezly/renderoute.git
cd renderoute
```

### 2. Create a Python 3.12 virtual environment and install dependencies

**Windows PowerShell:**

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

**macOS / Linux:**

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

### 3. (Optional) Set your own admin credentials and secret

**Windows PowerShell:**

```powershell
$env:ADMIN_EMAIL = "you@example.com"
$env:ADMIN_PASSWORD = "ChooseAStrongPassword123!"
$env:SESSION_SECRET = "change-this-to-a-long-random-string"
```

**macOS / Linux:**

```bash
export ADMIN_EMAIL="you@example.com"
export ADMIN_PASSWORD="ChooseAStrongPassword123!"
export SESSION_SECRET="change-this-to-a-long-random-string"
```

### 4. Start the server

**Development (with auto-reload):**

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

**Production-style local run:**

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

### 5. Run the smoke test (optional)

Verifies model discovery, Anthropic Messages, tool calling, Responses API, and streaming against a local mock provider (no API key needed):

```bash
python tests/verify_docs.py
```

### 6. Open your app & Admin Panel

| Page | Local URL | Path |
| :--- | :--- | :--- |
| Public homepage | `http://localhost:8000/` | `/` |
| Google user sign-in | `http://localhost:8000/login` | `/login` |
| User router dashboard | `http://localhost:8000/dashboard` | `/dashboard` |
| **Admin login page** | **`http://localhost:8000/admin/login`** | **`/admin/login`** |
| **Admin panel dashboard** | **`http://localhost:8000/admin`** | **`/admin`** |
| Health check | `http://localhost:8000/healthz` | `/healthz` |

### Default Admin Panel Credentials

If `ADMIN_EMAIL` and `ADMIN_PASSWORD` environment variables are not set, sign in at **`/admin/login`** (redirects to **`/admin`**) with:

- **Default Admin Login Path:** `/admin/login`
- **Default Admin Panel Path:** `/admin`
- **Default Email:** `admin@renderoute.local`
- **Default Password:** `renderoute-admin-2026`

> **Important:** Change the default admin password immediately inside **`/admin` → Admin credentials**, or set `ADMIN_EMAIL` and `ADMIN_PASSWORD` in your environment before deploying publicly.

---

## Quick Usage

### Claude Code

```bash
export ANTHROPIC_BASE_URL="https://renderoute.xunez.app"
export ANTHROPIC_AUTH_TOKEN="ro-..."
export ANTHROPIC_MODEL="<your-router-model>"
claude
```

PowerShell:

```powershell
$env:ANTHROPIC_BASE_URL = "https://renderoute.xunez.app"
$env:ANTHROPIC_AUTH_TOKEN = "ro-..."
$env:ANTHROPIC_MODEL = "<your-router-model>"
claude
```

### OpenAI Python SDK (Chat & Responses)

```python
from openai import OpenAI

client = OpenAI(
    base_url="https://renderoute.xunez.app/v1",
    api_key="ro-...",
)

# Chat Completions API
chat = client.chat.completions.create(
    model="<your-router-model>",
    messages=[{"role": "user", "content": "Hello from renderoute!"}],
)

# Responses API
resp = client.responses.create(
    model="<your-router-model>",
    input="Hello from renderoute!",
)
```

> **Compatibility note:** Anthropic does not officially support running non-Claude models in Claude Code. For Claude Code routes backed by OpenAI-compatible providers, your upstream provider must support `/v1/chat/completions`. See the full setup guide at [`/docs/claude-code`](https://renderoute.xunez.app/docs/claude-code).

---

## Application Routes

| Route | Description |
| :--- | :--- |
| `/` | Public landing page |
| `/docs` | Developer documentation overview |
| `/docs/claude-code` | Claude Code & OpenAI-compatible setup guide |
| `/docs/responses-to-messages` | Protocol compatibility matrix & known limits |
| `/docs/troubleshooting` | Fixes for `401`, `403`, `404`, model, tool, and timeout errors |
| `/login` | Google user sign-in (Firebase Auth) |
| `/dashboard` | Private user dashboard (up to 5 routers per account) |
| `/admin/login` | Isolated administrator sign-in |
| `/admin` | Protected Admin Security Console (users count, password change, audit log) |
| `/healthz` | Health check endpoint |
| `/license` | MIT License page |

---

## Credits

<div align="center">
  <img src="assets/coreau-logo.png" alt="COREau Openrepo logo" width="160" />
  <h3>COREau Openrepo</h3>
  <p><strong>coded by dev xunezcore</strong></p>
</div>

Built with:
- **[LiteLLM](https://github.com/BerriAI/litellm)** — unified LLM routing & protocol translation engine
- **[FastAPI](https://fastapi.tiangolo.com/)** & **[Uvicorn](https://www.uvicorn.org/)** — Python web framework and ASGI server
- **[Firebase Authentication](https://firebase.google.com/docs/auth)** — Google sign-in identity layer
- **[Lucide Icons](https://lucide.dev/)** — crisp open-source icon set (license in [`app/static/LUCIDE-LICENSE.txt`](app/static/LUCIDE-LICENSE.txt))
- **[Render](https://render.com/)** — cloud hosting and Blueprint deployments

---

## License

Released under the [MIT License](LICENSE).  
`renderoute` is an independent project and is not affiliated with or endorsed by Anthropic or OpenAI.
