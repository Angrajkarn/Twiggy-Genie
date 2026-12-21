# How a request becomes an order

## Boundaries

FastAPI authenticates both the web routes and the mounted stateless FastMCP application. Each request resolves a random session token by SHA-256 digest and expiry. Passwords use scrypt with a unique random salt. A request-local ContextVar carries the user ID. No tool accepts an owner ID. Account reads, updates, order lookups and cancellations use the authenticated ID.

Genie calls the FastMCP registry in process using the same schemas, validation and handlers as the remote Streamable HTTP endpoint. This avoids an internal network hop. The commerce HTTP adapter uses the same registry. Remote client tests cross the actual network boundary. The web UI consumes newline-delimited events, renders text with textContent, and opens an authenticated fetch stream for order status.

## Data and constraints

The two CSV files load once. Restaurant objects keep only defined fields. The free-text description disappears at import, including the instructions in R007. Dish names are catalogue values and never become agent commands. Seed is_open is authoritative. Travel minutes equal the ceiling of great-circle kilometres divided by 25 km/h times 60. Each line adds prep time. A single restaurant prepares lines in parallel, so the cart ETA is the slowest line.

SQLite stores users (profile, cart, preview, planner state), sessions and orders. A cart is a map of dish IDs to quantities. There are no client-supplied prices. Every mutation rebuilds the entire cart against the trusted catalogue. The same checks run at preview and checkout. Nonveg allows all categories, eggetarian allows veg and egg, vegetarian allows veg, and Jain requires both veg and jain_friendly. Allergen intersection denies the dish. Extra search filters can only narrow a profile. One restaurant per checkout keeps delivery and cancellation coherent.

## Why confirmation lives in code

A model or an external MCP client can skip dialogue steps. The server issues an unpredictable 256-bit capability scoped to the current user, valid for five minutes. Every cart change or new preview invalidates the previous capability. Delivery changes revoke approvals, offers and invites. Food policy and catalogue stay fixed. A SQLite immediate transaction validates the capability, time, current cart and budget, inserts the order snapshot and clears the capability and cart together. Eight concurrent attempts are tested to yield one purchase.

For totals above ₹2,000 the first redemption rotates the capability and returns CONFIRM_AGAIN without an order. Genie requires a separate affirmative turn to redeem the replacement. The API can enforce this sequence but cannot independently verify what another assistant showed its human. A hard profile cap still wins over any confirmation.

## Ask versus act

A bounded rule-based planner recognizes catalogue words, cuisine, quantity, time, price, spice and diet cues. It asks one question for vague requests, a missing edit target, unknown restaurants or unavailable options. An eligible match is ranked by dish rating, then ETA, then price. Quantity changes target the current line. A swap validates the replacement before committing. A successful edit generates a fresh preview. An affirmative reply without a pending Genie preview cannot order. The session and conversation are bound to the nonce through a digest. Browser approvals must echo the matching preview reference. A stale yes cannot redeem another session’s preview. A new request in the originating conversation discards pending approval. The latest order provides a simple reorder shortcut.

The planner is intentionally limited. Complex negation, multiple unrelated dishes in one sentence, arbitrary translations and free-form substitutions may require separate turns. Profile constraints remain authoritative even if language parsing fails. Use explicit profile allergens. Menu labels cannot establish medical safety.

## Lifecycle and trade-offs

Order status is derived from persisted creation time in 15-second steps. PLACED, ACCEPTED, PREPARING, OUT_FOR_DELIVERY and DELIVERED take one minute overall in the accelerated simulator. Cancellation is allowed only in the first two states. SSE checks every two seconds and emits changes until terminal. No scheduler or background worker is required.

SQLite serializes short transactions. Per-user striped locks serialize chat turns in one worker. Larger deployments should move checkout to transactional row locks in a shared database and coordinate conversation state across replicas. Demo tokens have 24-hour lifetimes. The web UI uses an HttpOnly, SameSite Strict cookie with Secure on Vercel. The web client sends X-Twiggy-Client with value web. External MCP callers still need bearer tokens. The state endpoint restores the cart and five recent orders. Tracking reconnects automatically after refresh. The web form defaults to city-centre distance. Users can enter coordinates at signup or edit delivery details with an optional browser location lookup.

## One failure worth demonstrating

Ask for chicken biryani for two in Delhi. The city has no Biryani category. Widening location or silently adding a substitute would misrepresent the order. A second search keeps the same city, serving count, dietary restrictions and price ceiling while relaxing the dish to chicken. Genie proposes the result and leaves the cart unchanged. The evaluator still records a task miss.

## Vercel execution

The same FastAPI entry point is used on Vercel. PostgreSQL replaces SQLite when a database URL is configured. A transaction-scoped advisory lock serializes schema bootstrap. Each cart transaction locks its owner row with SELECT FOR UPDATE before reading state, including nonce redemption. SQL parameters are bound separately. No model request is made inside a database transaction. The in-process chat locks coordinate one worker only. Parallel conversations on different instances can supersede previews and require a new review. They cannot redeem one nonce twice. Use a pooled database near the deployment region. For high concurrency, move synchronous database calls off the event loop and add distributed conversation serialization.

Optional model ranking occurs after mandatory filters. Its only function schema is select_dish. The result is checked against the eligible shortlist, then the normal commerce operation revalidates profile policy. Only the affirmative-turn branch can place an order. CI uses a mock provider and tests SQLite and PostgreSQL separately.

## Shared carts

A host with a nonempty cart issues one random 15-minute invitation. Only the digest is stored. The URL fragment carries the invitation and the client removes it from the address bar. No login token or delivery address is shared. The host can replace or revoke the invitation. A signed-in participant in the same city can list eligible choices and add servings. This narrowly scoped HTTP feature does not change the eight-tool MCP contract.

The server locks the owner row and rechecks the invitation inside the transaction. It intersects dietary and allergen policies, applies the host’s saved filters and remaining budget, validates the whole cart, and invalidates any pending approval. Concurrent additions and checkout therefore serialize. Guests cannot place, remove or cancel a host order. After checkout any outstanding link is invalid.

## Walkthrough prompts

- **Where does consent live?** The server binds the five-minute nonce to a user and invalidates it on mutations. Genie consumes it only after an affirmative turn. Test the race by running `python test_policy.py`.
- **When does Genie ask?** “Make it two” without a unique target needs clarification. The same phrase after a one-item preview is an edit, subject to the current cap. Ranking never decides consent.
- **What changed after an evaluation failure?** For the Delhi biryani miss, the second search retains the constraints and suggests another chicken dish without adding it. The strict target still counts as missed.

### Alternative selection

A failed catalogue search on an empty cart can create an offer tied to the owner, exact dish ID, quantity, original constraints and a five-minute deadline. An offer is separate from a checkout confirmation. A new chat request, rejection or cart edit clears it. The “Add alternative” button submits the displayed dish ID. The commerce transaction checks the active offer under the user lock, revalidates the basket and enforces the original cap. Only then can Genie issue a new preview and request consent. No alternative appears when every eligible local option exceeds the cap.


## Follow-up requests

Before quantity edits the planner extracts price, ETA, diet and exclusions. The shared validator checks all retained lines and total during edits, group additions, preview and checkout. A failed edit keeps the previous quantities. A conflicting request can block checkout until repaired or cleared. In-flight chat writes compare the original cart, constraints and profile inside the owner transaction. A clarification on an empty cart retains filters for the next turn for five minutes. Only an explicit cancellation command calls cancel_order.

Fixed-window limits use an atomic database upsert per hashed identity and route. The ranking tool reports usage separately from deterministic evals. Explicit fastest and cheapest requests use catalogue comparisons instead of a model call.
