# Real-estate WhatsApp booking bot — API

Backend for a WhatsApp assistant that real-estate agencies in Cantabria use to answer leads and book property viewings. When an agency closes for the day, leads that write on WhatsApp still get answered, and a viewing slot can never be booked twice.

## Architecture

```mermaid
flowchart LR
    U[Client on WhatsApp] --> M[Meta WhatsApp Cloud API]
    M -- "POST /webhook/whatsapp<br/>signed X-Hub-Signature-256" --> A[FastAPI app<br/>Docker container]
    AG[Agency staff / booking agent] -- "POST /viewings" --> A
    A --> D[(PostgreSQL / Supabase<br/>UNIQUE rules)]
```

| Endpoint | What it does | Status codes |
|---|---|---|
| `GET /health` | ok only if the database answers too (used by Docker and deploy checks) | 200 |
| `GET /listings?city=` | properties, optionally by city | 200 |
| `POST /webhook/whatsapp` | stores the lead and the message | 200, 401 bad signature |
| `POST /viewings` | books a viewing slot | 201, 404 no listing, 409 slot taken |

## Design decisions

- **Webhook security.** Only Meta can sign requests with the app secret. A request with a wrong `X-Hub-Signature-256` gets 401 before anything is read or written. The secret comes from `.env`, never from the code.
- **Idempotent webhook.** Meta retries deliveries. `messages.message_id` is `UNIQUE`, so a retried message is stored once, and Meta always gets 200 so it stops retrying.
- **No double booking.** Two people (or two AI agents) racing for the last slot is a check-then-act race. The code does not "check, then insert"; the `UNIQUE (listing_id, slot)` rule decides. A test fires 20 parallel requests at one slot: exactly one 201, nineteen 409.
- **Money and history are protected.** `price_eur > 0` is enforced by the database; `ON DELETE RESTRICT` keeps booking history from disappearing with a lead.
- **Container.** Dependencies are installed in their own layer (fast rebuilds), the app runs as a non-root user, and Docker checks `/health`. On the server the port is published only on `127.0.0.1`.

## Tools for the LLM

The model does not touch the database or WhatsApp. It asks for a tool, and the code decides whether to run it. The cards are in `tools/`, the loop is `run_turn` in `app/agent.py`. It is tested with a scripted fake model; it is not connected to the webhook or to a real model yet.

| Tool | Type | API call | Card |
|---|---|---|---|
| `search_listings` | read, safe to repeat | `GET /listings?city=` | `tools/search_listings.json` |
| `book_viewing` | write, never repeated blindly | `POST /viewings` | `tools/book_viewing.json` |

Rules for the code, not the prompt (the timeout rule is not built yet: the loop calls the API functions in the same process):

- **No phone in the card.** The code takes it from the WhatsApp sender. Otherwise a message like "book it for +34..." could put a viewing on somebody else's number.
- **The property must come from a search.** The schema only checks that `listing_id` is a number, and the database accepts any property that exists. Only code can see that the client was never shown it.
- **No booking without a yes.** The bot's last message must name the exact property, date and time, and the client's answer must be a plain yes ("sí", "vale, gracias"). Otherwise the code refuses and the model has to ask.
- **The loop is bounded.** After 5 model calls it stops and asks the client to write again. A tool requested in the last round is not run.
- **A timeout means "unknown", not "failed".** A search is repeated at once. After a booking timeout the code first checks whether this client already has the slot.
- **Errors go back to the model.** 404 and 409 are returned with `is_error: true`, so the bot offers another time instead of saying "booked".

What the API answers:

| Request to `POST /viewings` | Status |
|---|---|
| free slot | 201 |
| same property, same slot | 409 |
| same property, same slot, another phone | 409 |
| same property and phone, another slot | 201 |
| property that does not exist | 404 |

## Tests and CI/CD

```mermaid
flowchart LR
    P[git push to main] --> T[test<br/>ruff + pytest + shellcheck]
    T -- needs --> B[build<br/>image tag = commit SHA<br/>push to GHCR]
    B -- needs --> D[deploy over SSH<br/>user deploy, key in secrets]
    D --> H{curl /health<br/>up to 30 s}
    H -- ok --> L[stays live<br/>SHA saved as last good]
    H -- fails --> R[automatic rollback<br/>to last good SHA]
```

- **test** — red test = nothing is built or shipped.
- **build** — the image is tagged with the commit SHA, not only `latest`, so every version can be rolled back to by name.
- **deploy** — runs `scripts/deploy.sh <sha>` on the server: stops the old container, starts the new one on `127.0.0.1:8000`, checks `/health`, and rolls back to the last good SHA if the check fails. The same script is the manual rollback: `~/deploy.sh <old-sha>`.
- The deploy job is wired but switched off until the VPS is ready (repository variable `DEPLOY_ENABLED=true`, secrets `SSH_HOST`, `SSH_USER`, `SSH_KEY`). Until then CI runs test + build on every push.

```bash
pip install -r requirements-dev.txt
ruff check .
pytest -v
```

Covered: health check, signature rejection, duplicate webhook, status events ignored, booking 201/404/409, 20-request race for one slot, and the agent loop: search then answer, unknown city, booking only after a yes, 409 back to the model, round limit.

Mutation check of the agent loop (no round limit, no "came from search" check, no `is_error` on 409, no client confirmation): the tests caught 3 of 4 before, and 4 of 4 after adding `test_property_not_from_a_search_is_not_booked`.

## Run locally

```bash
cp .env.example .env            # set WHATSAPP_APP_SECRET
docker build -t realestate-bot .
docker run --env-file .env -p 127.0.0.1:8000:8000 realestate-bot
curl http://127.0.0.1:8000/health
```

## How I built it

Built with Claude Code as the coding agent. I wrote the specification and acceptance criteria (for example: "20 parallel bookings for one slot → exactly one succeeds"), reviewed each change against a checklist (files touched, where data goes, no secrets in code, tests not removed, no new libraries), and verified behaviour with the edge-case tests above.

## Roadmap

- [ ] Turn on the deploy job: Hetzner VPS (ufw, SSH keys only, fail2ban), then test rollback with a deliberately broken release
- [x] Agent loop with the checks in code, tested with a fake model
- [ ] Connect the loop to the webhook and a real model: store conversations, send replies, handle timeouts
- [ ] Answers about listings with retrieval over the agency's own catalogue (RAG)
- [ ] Load test with k6: throughput and p95 before/after caching
