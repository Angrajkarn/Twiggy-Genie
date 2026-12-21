# Twiggy Genie

[Live Genie](https://twiggy-genie-tau.vercel.app) · [Health](https://twiggy-genie-tau.vercel.app/health) · [Architecture](ARCHITECTURE.md) · [Evaluation](evaluation.txt)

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
4. Watch the status change or type “cancel my order” within 30 seconds. “My usual” replays the latest non-cancelled purchase even if the most recent order was cancelled.

The microphone fills the message box for review. Enable **Read aloud** for speech output. Browser support and microphone permission vary. Recognition may use the browser vendor’s service. Try “ek dosa chahiye”, “kuch teekha” and “haan” for limited Hinglish.

## Demo for reviewers

Use one city and a fresh profile per test. The deployed service uses Neon PostgreSQL and Gemini-assisted ranking when several dishes qualify. A trace entry with the model name indicates a verified choice. The normal local development setup requires no model key.

| Brief | Where to check |
| --- | --- |
| M1 | Sign in, create a profile and reload. Session, profile, cart and history endpoints live in [app.py](app.py). |
| M2 | [commerce.py](commerce.py) loads the original IDs. [server.py](server.py) implements tools, filters, travel time and lifecycle. |
| M3 | Connect below and run [test_live.py](test_live.py) against a disposable local deployment. |
| M4 | [genie.py](genie.py) resolves edits, asks questions and previews before checkout. [recommendation.py](recommendation.py) restricts model selection. |
| M5 | [test_policy.py](test_policy.py) covers the simulator clock, budget, expiry, concurrency and dietary labels. The live suite checks injection, cross-user access, closed restaurants and a second confirmation. |
| M6 | Run `python evaluate.py` for the full isolated evaluation. |
| G1–G3 | Watch the trace, request “my usual” after ordering, then refresh during delivery to resume tracking. |

### Group orders and suggestions

1. Start with a Bengaluru profile and a ₹1,600 cap. Add a masala dosa and select **Invite friends**. Copy the private link.
2. Open it in a different browser profile or private window. Sign in or create a demo in the same city. Choose an eligible dish. The host sees the addition on refocus or within 15 seconds.
3. Only the host can review and confirm. Every addition invalidates the old preview. **End sharing** revokes the link. It also expires after 15 minutes, on replacement, cart emptying, restaurant change or checkout.

Links are add-only. Each added dish must satisfy both participants’ profiles. A friend’s restrictions apply to their selection, not to previously added items or future selections by others. Shared food and cross-contact require independent checks.

The time-aware suggestion uses India Standard Time. Try “Mujhe ek teekha dosa chahiye, 300 rupaye ke andar, bina moongfali ke” or “do kar do”. Say “haan” only after checking the preview. Speech controls depend on browser support. There is no weather service.

## Connect an MCP client

Production base URL is `https://twiggy-genie-tau.vercel.app`. Use `POST /api/eval/token` and Streamable HTTP at `/mcp` on the same origin. No Vercel sign-in is required. For local testing use `http://127.0.0.1:8000`.

Create a fresh test user. The response contains a bearer token valid for 24 hours.

```sh
curl -sS http://127.0.0.1:8000/api/eval/token \
  -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
```

In MCP Inspector choose **Streamable HTTP**, URL `http://127.0.0.1:8000/mcp`, and set the header `Authorization: Bearer <token>`. Connect, list tools and use the sequence below. The automated client in [test_live.py](test_live.py) also performs initialization, schema discovery and actual network calls with the official Python SDK. For remote use, replace the origin with your HTTPS deployment. Clients must support a custom bearer header. OAuth discovery is not implemented.

The Inspector CLI also works. This read-only example needs curl, Python and Node.js. Use a temporary test profile and avoid sharing the bearer value.

```bash
BASE=https://twiggy-genie-tau.vercel.app
TOKEN=$(curl -fsS "$BASE/api/eval/token" -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}' \
  | python -c 'import json,sys;print(json.load(sys.stdin)["token"])')
npx -y @modelcontextprotocol/inspector@2.20.0 --cli "$BASE/mcp" --transport http \
  --header "Authorization: Bearer $TOKEN" --method tools/list
npx -y @modelcontextprotocol/inspector@2.20.0 --cli "$BASE/mcp" --transport http \
  --header "Authorization: Bearer $TOKEN" --method tools/call --tool-name search_restaurants \
  --tool-arg min_spice=4 --tool-arg max_price=299 --tool-arg max_eta_minutes=30
unset TOKEN
```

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

## Chat and delivery checks

- Ask “dosa or paneer under ₹300” and then answer “dosa”. Genie keeps those filters for the next reply for five minutes. Try “suggest the fastest dosa” or “suggest the cheapest dosa”. On an empty cart **Add suggestion** selects the exact dish for review.
- Open **Edit address** to set a delivery pin or use location with permission. A blank pair uses the city centre. Updating delivery through `POST /api/delivery` takes `address` and optional `lat`, `lng`, ends sharing and invalidates approval. Web pins must be within 60 km of the selected city centre.
- A browser chat sends a per-page `conversation_id` and returns the streamed `preview_ref` on confirmation. Bearer chat clients can opt into this flow. A plain bearer conversation is scoped to one login. Always use a new reference for a second confirmation above ₹2,000. MCP retains its separate confirmation ID contract.
- Per minute per IP, the app allows 30 signups, 30 login attempts, 180 test accounts and 240 chat turns. Chat also allows 60 turns per user. A 429 response includes Retry-After.

## Reproduce the evaluation

Run these commands in a second activated shell with a disposable local server running. Tests create simulated accounts and orders.

```sh
python test_policy.py
python test_live.py
python test_groups.py
python test_regressions.py
python test_model.py
python evaluate.py
python audit_availability.py
```

The standalone evaluation starts its own disposable database and loopback server. Passing an origin to the evaluator runs first-turn checks only. Use a dedicated test deployment. It still creates users and carts. The [CI workflow](.github/workflows/test.yml) also runs [Chromium checks](browser_check.py) at 1280×800 and 390×844 on port 8021.

| Local HTTP run, 40 provided prompts | Measured |
| --- | ---: |
| Original task success | 36/40 (90%) |
| Detected constraint violations | 0 |
| Verified simulated checkouts | 17 |
| Mean planner calls | 3.48 |
| Mean chat round trip | 10.62 ms |
| Model API spend | $0 |

[Per-intent output](evaluation.txt) · [Evaluation code](evaluate.py) · [Architecture and walkthrough](ARCHITECTURE.md)

The isolated run disables external ranking. The $0 figure covers model API usage only. The live service can incur provider costs. Runs against a model-enabled origin report unmetered cost rather than assuming zero. Timing sums streamed chat round trips, excluding server startup, token creation and independent verification. Tool counts include the confirmation turn when applicable.

Each prompt gets a fresh profile. The script verifies the initial response and cart before sending synthetic approval in its isolated server. It compares each order snapshot with the reviewed cart and checks that checkout emptied it. The other 19 successes are clarifications, warnings, safe refusals or alternatives. These 40 examples repeat several templates. Hidden-test performance is unknown.

### Unavailable requests and follow-up tests

**Original task success remains 36/40.** The supplied catalogue has no chicken biryani in Delhi or Pune and no dessert menus in Mumbai or Hyderabad. The four misses remain in the original score. Sample 5 earns credit for a budget warning and follow-up question. Sample 6 earns credit for clarifying the unverified restaurant. Other tests directly exercise injected menu data and high-value checkout.

**Supplementary handling coverage is 40/40**, including four audited no-match paths. [The audit](audit_availability.py) runs the unchanged scorer, independently scans the original CSV rows, then tests recovery only for requests with no eligible exact match. A missing available item still fails. This is a separate engineering check, not the challenge score. [View the run](availability.txt).

| Intent | Verified behavior |
| --- | --- |
| 15 and 29 | No local chicken biryani. Offer two portions of another chicken dish with the exact price. |
| 20 | No Mumbai dessert. Offer a clearly named alternative under ₹150 respecting the tree nut exclusion. |
| 34 | No suitable Hyderabad dish under ₹150. Ask what to change and leave the cart empty. |

In the first three cases, the isolated test verifies that “yes” alone cannot order a substitute and declining revokes the offer. It then requests the suggestion again, explicitly selects it, checks the exact dish, quantity and total in the new preview, and confirms separately. No alternative is added without a selection. No seed rows or original expectations were modified.

## Deployment

```sh
docker build -t twiggy .
docker run --rm -p 8000:8000 -v twiggy-state:/state twiggy
```

For an HTTPS container host, mount a persistent volume writable by the container user at `/state`, set `ALLOWED_HOSTS` to the exact public hostname plus any internal health-check hostnames, and route traffic to `PORT` (default 8000). Use one replica and one worker. Check `GET /health`, disable response buffering for streaming, then run the live tests against the deployed origin. For non-Docker runs set `TWIGGY_DB` to a persistent file. Keep the evaluation route enabled for judging. Before wider public use, add edge rate limits, request-size limits, account cleanup and abuse monitoring. This project is a simulation.

### Vercel setup

Import the GitHub repository with the FastAPI preset. Use the root directory, Python 3.12 and the default build command. The configured region is Mumbai. For full functionality, attach a dedicated pooled PostgreSQL database with TLS to the project as `TWIGGY_DATABASE_URL` or `DATABASE_URL`. The database role needs permission to create the `twiggy` schema and tables. Use separate database branches for preview and production. Redeploy after environment changes. Keep credentials in the Vercel environment settings.

Check `/health` for `"storage":"postgres"` before submitting. Without a database, Vercel runs a temporary demo in /tmp with registration disabled. Demo users and carts can disappear between requests on different instances. Use only synthetic data there. A public judge endpoint requires externally accessible HTTPS and a persistent database. Verify with `python test_live.py https://YOUR-HOST` and `python evaluate.py https://YOUR-HOST` against a dedicated test deployment.

### Measuring live ranking

Run `python probe_model.py https://twiggy-genie-tau.vercel.app` to create a temporary session, request one recommendation, verify the cart stays empty and log out. The demo account persists. An enabled provider can charge for this request. Look for a usage event with model latency and reported input and output tokens. The estimate for gemini-3.1-flash-lite uses [standard paid rates](https://ai.google.dev/gemini-api/docs/pricing) of $0.25 per million input tokens, $0.025 cached and $1.50 output. Missing counts and unknown models produce a null estimate. Actual invoices depend on the provider and tier.

### Optional language model

For model-assisted ranking, configure `GENIE_LLM_KEY` and `GENIE_LLM_MODEL` with a model that supports function calling. The default endpoint is OpenAI Chat Completions. Override `GENIE_LLM_ENDPOINT` with a trusted compatible HTTPS endpoint if needed. Enabling it sends the order message and up to 12 filtered dish summaries to that provider and may incur charges. No profile, token or restaurant descriptions are included by the server. The provider sees anything typed in the message. The model can only select an eligible option. Ranking retries one HTTP 502, 503 or 504 without a Retry-After header within the same 12-second deadline. Timeouts, unavailable models and invalid selections fall back to local ranking. Run `python test_model.py` for the mock provider checks. Reported sample figures are for local ranking. The evaluation script requires model settings disabled on the server for reproducible zero-cost measurements.

### Web sessions and tracking

Select **Sign in** to log in or switch to **Create an account or try demo**. Password accounts persist in Postgres. The demo creates a separate guest account. Web sessions expire after 24 hours. Logging out revokes the session. The browser uses an HttpOnly cookie and a same-origin custom header. Direct API clients retain bearer-token support. No email verification or password recovery service is configured.

Cart updates appear after edits, when the window regains focus and every 15 seconds while visible. A reload restores recent orders and resumes SSE for active deliveries. Use “Suggest spicy veg under ₹300” to see a recommendation without adding food. The trace names the ranking model when the provider returns a verified selection and shows local ranking if a model request fails.
