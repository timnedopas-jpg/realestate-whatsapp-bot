"""WhatsApp booking API for a real-estate agency.

Flow: WhatsApp (Meta) -> POST /webhook/whatsapp -> lead + message saved
      client or agent  -> POST /viewings          -> viewing slot booked once
"""

import hashlib
import hmac
import os
import sqlite3
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from app.db import connect, init_db


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(title="Real-estate WhatsApp bot", lifespan=lifespan)


def app_secret() -> bytes:
    # Read from the environment (.env on the server), never hard-coded.
    return os.getenv("WHATSAPP_APP_SECRET", "").encode()


@app.get("/health")
def health():
    """Liveness + readiness: answers ok only if the database answers too."""
    with connect() as conn:
        conn.execute("SELECT 1").fetchone()
    return {"status": "ok"}


@app.get("/listings")
def list_listings(city: str | None = None):
    query = "SELECT id, title, city, price_eur FROM listings"
    params: tuple = ()
    if city:
        query += " WHERE city = ?"
        params = (city,)
    with connect() as conn:
        return [dict(row) for row in conn.execute(query, params)]


@app.post("/webhook/whatsapp")
async def whatsapp_webhook(request: Request):
    raw = await request.body()

    # 1. Only Meta can sign with our app secret. No valid signature -> 401.
    signature = request.headers.get("X-Hub-Signature-256", "")
    expected = "sha256=" + hmac.new(app_secret(), raw, hashlib.sha256).hexdigest()
    if not app_secret() or not hmac.compare_digest(signature, expected):
        raise HTTPException(status_code=401, detail="invalid signature")

    payload = await request.json()
    try:
        msg = payload["entry"][0]["changes"][0]["value"]["messages"][0]
        phone, message_id, body = msg["from"], msg["id"], msg["text"]["body"]
    except (KeyError, IndexError, TypeError):
        # Status updates and other events have no text message: acknowledge them.
        return {"status": "ignored"}

    with connect() as conn:
        conn.execute("INSERT OR IGNORE INTO leads (phone) VALUES (?)", (phone,))
        lead_id = conn.execute("SELECT id FROM leads WHERE phone = ?", (phone,)).fetchone()["id"]
        # 2. Idempotent: the same message_id delivered twice is stored once.
        cur = conn.execute(
            "INSERT OR IGNORE INTO messages (message_id, lead_id, body) VALUES (?, ?, ?)",
            (message_id, lead_id, body),
        )
    # 3. Always 200 to Meta, otherwise it keeps retrying.
    return {"status": "stored" if cur.rowcount else "duplicate"}


class ViewingIn(BaseModel):
    listing_id: int
    phone: str = Field(min_length=6)
    slot: str = Field(description="ISO date-time, e.g. 2026-12-18T17:00")


@app.post("/viewings", status_code=201)
def book_viewing(data: ViewingIn):
    with connect() as conn:
        if not conn.execute("SELECT 1 FROM listings WHERE id = ?", (data.listing_id,)).fetchone():
            raise HTTPException(status_code=404, detail="listing not found")
        conn.execute("INSERT OR IGNORE INTO leads (phone) VALUES (?)", (data.phone,))
        lead_id = conn.execute("SELECT id FROM leads WHERE phone = ?", (data.phone,)).fetchone()["id"]
        try:
            # No "check, then insert": the UNIQUE (listing_id, slot) rule decides.
            cur = conn.execute(
                "INSERT INTO viewings (listing_id, lead_id, slot) VALUES (?, ?, ?)",
                (data.listing_id, lead_id, data.slot),
            )
        except sqlite3.IntegrityError:
            raise HTTPException(status_code=409, detail="slot already booked")
    return {"id": cur.lastrowid, "listing_id": data.listing_id, "slot": data.slot}
