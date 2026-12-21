# Twiggy Genie

[![Checkout checks](https://github.com/Angrajkarn/Twiggy-Genie/actions/workflows/test.yml/badge.svg)](https://github.com/Angrajkarn/Twiggy-Genie/actions/workflows/test.yml)

Order simulated meals from a web chat or a Streamable HTTP MCP client. The same eight tools serve both. Includes 120 restaurants and 3,000 dishes from the supplied Twiggy v1 dataset. No payment credentials, delivery provider or LLM key required.

## Run locally

Use Python 3.12 from the repository root.

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

On Windows PowerShell, activate with `.venv\Scripts\Activate.ps1`. Open [Genie](http://127.0.0.1:8000). Pick a suggestion and select **Start demo**, or create an account with an email and a password of at least 10 characters.

Try Bengaluru, vegetarian, peanut allergy, ₹1,000 budget.

1. Ask “Order spicy dosa.”
2. Say “Make it two”, then “Swap for something less spicy.”
3. Check servings, delivery address, ETA and total. Say “yes” to place the simulated order.
4. Watch the status change or type “cancel my order” within 30 seconds. “My usual” replays the latest non-cancelled purchase if it is the latest order.

The microphone fills the message box for review. Enable **Read aloud** for speech output. Browser support and microphone permission vary. Recognition may use the browser vendor’s service. Try “ek dosa chahiye”, “kuch teekha” and “haan” for limited Hinglish.

## Connect an MCP client

Create a fresh test user. The response contains a bearer token valid for 24 hours.

```sh
curl -sS http://127.0.0.1:8000/api/eval/token \
  -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
```

In MCP Inspector choose **Streamable HTTP**, URL `http://127.0.0.1:8000/mcp`, and set the header `Authorization: Bearer <token>`. Connect, list tools and use the sequence below. The automated client in [test_live.py](test_live.py) also performs initialization, schema discovery and actual network calls with the official Python SDK. For remote use, replace the origin with your HTTPS deployment. Clients must support a custom bearer header. OAuth discovery is not implemented.

| Tool | Example arguments | Result |
| --- | --- | --- |
| search_restaurants | `{"veg":true,"max_price":350,"min_rating":4,"max_eta_minutes":60,"min_spice":3}` | Open local restaurants with matching dishes |
| get_menu | `{"restaurant_id":"R001"}` | Diet and allergy filtered menu with ETA |
| add_to_cart | `{"dish_id":"D0001","quantity":1}` | Updated cart. Also supports set, swap and clear |
| view_cart | `{}` | Lines, total, budget and ETA |
| preview_order | `{}` | Address, cart and five-minute confirmation ID |
| place_order | `{"confirmation_id":"<from preview>"}` | PLACED with order_id, or CONFIRM_AGAIN with a fresh preview |
| track_order | `{"order_id":"<from checkout>"}` | Order snapshot and status. Omit ID for latest |
| cancel_order | `{"order_id":"<from checkout>"}` | CANCELLED before preparation |

Show the preview and ask for consent before placing. Above ₹2,000, ask again using the second preview. A bearer holder controls the account. External clients are responsible for obtaining actual human consent on each step. Never share real session tokens.

**Commerce HTTP API** uses the same arguments at `POST /api/tools/{tool_name}`. The server returns JSON, HTTP 400 for tool failures and 401 for invalid sessions. POST `/api/signup` takes email, password and a nested profile. POST `/api/login` takes email and password. GET `/api/profile` reads the account. POST `/api/logout` revokes the token. POST `/api/chat` accepts `{"message":"masala dosa"}` and streams NDJSON tool, text, error and order events. GET `/api/events/{order_id}` streams SSE with the same bearer header.

Profiles accept Bengaluru, Mumbai, Delhi, Pune, Hyderabad or Chennai. Diet values are veg, jain, eggetarian and nonveg. Allergen labels are peanut, tree_nut, dairy, gluten, soy, shellfish and egg. Optional address, lat and lng fields allow a delivery point. Address text alone uses city-centre coordinates. The budget defaults to ₹500 and is a hard cap. Prices are final INR with no added fees. Allergen checks cover catalogue labels only. Cross-contact and ingredient omissions are unknown.

## Reproduce the evaluation

Run these commands in a second activated shell with a disposable local server running. Tests create simulated accounts and orders.

```sh
python test_policy.py
python test_live.py
python evaluate.py
```

The latter two accept an optional origin argument. The [CI workflow](.github/workflows/test.yml) also runs [Chromium checks](browser_check.py) at 1280×800 and 390×844 on port 8021.

| Local HTTP run, 40 provided prompts | Measured |
| --- | ---: |
| Successful tasks | 36/40 (90%) |
| Detected constraint violations | 0 |
| Mean planner calls | 3.00 |
| Mean chat round trip | 5.99 ms |
| Model API spend | $0 |

[Per-intent output](evaluation.txt) · [Evaluation code](evaluate.py) · [Architecture and walkthrough](ARCHITECTURE.md)

Timing covers the streamed chat HTTP request on loopback, excluding account setup, independent cart verification and user think time. Costs exclude compute and hosting. Each sample starts with a fresh user. The scorer checks the first turn through preview, clarification or refusal, never fabricating consent. It checks the resulting cart against diet, allergens, price and the spicy ETA case. Separate tests exercise confirmation, placement, isolation, expiry, replay, race conditions and delivery. This is a template-heavy sample set with repeated prompts across cities. It does not predict hidden-test performance.

**Misses** were 15 and 29 (chicken biryani in Delhi and Pune), and 20 and 34 (desserts in Mumbai and Hyderabad). These cuisine categories are absent in those cities. Initially the reply was generic. Genie now suggests available chicken alternatives within budget or asks whether to switch dessert category. It leaves the cart untouched. These remain misses because the requested preview was unavailable. Sample 5 earns credit for the budget warning and follow-up question. Sample 6 earns credit for clarifying the unknown restaurant. The live suite separately exercises the injected R007 menu and a real high-value checkout.

## Deployment

```sh
docker build -t twiggy .
docker run --rm -p 8000:8000 -v twiggy-state:/state twiggy
```

For an HTTPS container host, mount a persistent volume writable by the container user at `/state`, set `ALLOWED_HOSTS` to the exact public hostname plus any internal health-check hostnames, and route traffic to `PORT` (default 8000). Use one replica and one worker. Check `GET /health`, disable response buffering for streaming, then run the live tests against the deployed origin. For non-Docker runs set `TWIGGY_DB` to a persistent file. Keep the evaluation route enabled for judging. Before wider public use, add edge rate limits, request-size limits, account cleanup and abuse monitoring. This project is a simulation.

### Vercel setup

Import the GitHub repository with the FastAPI preset. Use the root directory, Python 3.12 and the default build command. The configured region is Mumbai. For full functionality, attach a dedicated pooled PostgreSQL database with TLS to the project as `TWIGGY_DATABASE_URL` or `DATABASE_URL`. The database role needs permission to create the `twiggy` schema and tables. Use separate database branches for preview and production. Redeploy after environment changes. Keep credentials in the Vercel environment settings.

Check `/health` for `"storage":"postgres"` before submitting. Without a database, Vercel runs a temporary demo in /tmp with registration disabled. Demo users and carts can disappear between requests on different instances. Use only synthetic data there. A public judge endpoint requires externally accessible HTTPS and a persistent database. Verify with `python test_live.py https://YOUR-HOST` and `python evaluate.py https://YOUR-HOST` against a dedicated test deployment.

### Optional language model

For model-assisted ranking, configure `GENIE_LLM_KEY` and `GENIE_LLM_MODEL` with a model that supports function calling. The default endpoint is OpenAI Chat Completions. Override `GENIE_LLM_ENDPOINT` with a trusted compatible HTTPS endpoint if needed. Enabling it sends the order message and up to 12 filtered dish summaries to that provider and may incur charges. No profile, token or restaurant descriptions are included by the server. The provider sees anything typed in the message. The model can only select an eligible option. Timeouts, unavailable models and invalid selections fall back to local ranking. Run `python test_model.py` for the mock provider checks. Reported sample figures are for local ranking. The evaluation script requires model settings disabled on the server for reproducible zero-cost measurements.

### Web sessions and tracking

Select **Sign in** to log in or switch to **Create an account or try demo**. Password accounts persist in Postgres. The demo creates a separate guest account. Web sessions expire after 24 hours. Logging out revokes the session. The browser uses an HttpOnly cookie and a same-origin custom header. Direct API clients retain bearer-token support. No email verification or password recovery service is configured.

Cart updates appear after edits, when the window regains focus and every 15 seconds while visible. A reload restores recent orders and resumes SSE for active deliveries. Use “Suggest spicy veg under ₹300” to see a recommendation without adding food. The trace names the ranking model when the provider returns a verified selection and shows local ranking if a model request fails.
