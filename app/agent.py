"""Agent loop: the model asks for a tool, this code decides whether to run it.

Client text -> model -> (tool_use -> check -> run -> tool_result -> model)* -> reply text
"""

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from fastapi import HTTPException

from app.main import ViewingIn, book_viewing, list_listings

TOOLS = [
    json.loads((Path(__file__).resolve().parent.parent / "tools" / f"{name}.json").read_text("utf-8"))
    for name in ("search_listings", "book_viewing")
]

SYSTEM = """You answer clients of a real-estate agency on WhatsApp, briefly and in their language.
If the city is unknown, ask for it before searching. Offer only properties returned by search_listings.
Before booking, ask the client to confirm with a yes, and write the viewing in the question exactly as
"<property title>, DD/MM/YYYY HH:MM". Call book_viewing only after that yes.
Say a viewing is booked only if book_viewing succeeded. If the slot is taken, offer another time.
Today is {today}."""

FALLBACK = "Perdona, no he podido terminar tu consulta. ¿Puedes escribirme otra vez qué necesitas?"

YES = {"sí", "si", "vale", "ok", "confirmo", "confirmado", "claro", "perfecto", "yes", "confirm"}
POLITE = {"gracias", "por", "favor", "thanks", "please"}


class ToolError(Exception):
    """The call was refused; the text tells the model what to do instead."""


@dataclass
class Conversation:
    phone: str  # the WhatsApp sender, never taken from the model
    messages: list = field(default_factory=list)
    shown: dict[int, str] = field(default_factory=dict)  # listing id -> title, only from searches


def is_yes(text: str) -> bool:
    # Strict on purpose: "sí, pero a otra hora" is not a confirmation.
    words = set(re.findall(r"\w+", text.lower()))
    return bool(words & YES) and words <= YES | POLITE


def text_of(content) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(block.text for block in content if block.type == "text")


def search(conv: Conversation, args: dict) -> list[dict]:
    city = args.get("city")
    if not isinstance(city, str) or not city.strip():
        raise ToolError("City is unknown. Ask the client for the city first.")
    listings = list_listings(city.strip())
    conv.shown.update({x["id"]: x["title"] for x in listings})
    return listings


def book(conv: Conversation, args: dict, question: str, answer: str) -> dict:
    listing_id, slot = args.get("listing_id"), args.get("slot")
    if not isinstance(listing_id, int) or listing_id not in conv.shown:
        raise ToolError("This property was not shown to the client. Use search_listings first.")
    try:
        # One format only: "17:00" and "17:00:00" would be two different slots for the UNIQUE rule.
        when = datetime.strptime(slot, "%Y-%m-%dT%H:%M")
    except (TypeError, ValueError):
        raise ToolError("Invalid slot. Use the format 2027-01-08T17:00.") from None
    viewing = f"{conv.shown[listing_id]}, {when:%d/%m/%Y %H:%M}"
    if viewing not in question or not is_yes(answer):
        raise ToolError(f'Not booked: the client has not confirmed. Ask them to answer yes to "{viewing}".')
    return book_viewing(
        ViewingIn(listing_id=listing_id, phone=conv.phone, slot=when.isoformat(timespec="minutes"))
    )


def run_turn(client, model: str, conv: Conversation, text: str, max_rounds: int = 5) -> str:
    """Answer one client message. `client` is an Anthropic client; one round is one model call."""
    question = text_of(conv.messages[-1]["content"]) if conv.messages else ""
    conv.messages.append({"role": "user", "content": text})

    for round_no in range(1, max_rounds + 1):
        response = client.messages.create(
            model=model,
            max_tokens=16000,
            system=SYSTEM.format(today=date.today()),
            tools=TOOLS,
            messages=conv.messages,
        )
        reply = text_of(response.content)
        if response.stop_reason == "end_turn" and reply:
            conv.messages.append({"role": "assistant", "content": response.content})
            return reply
        # In the last round nobody would read the result, so a tool must not run (it could book).
        if response.stop_reason != "tool_use" or round_no == max_rounds:
            break

        results = []
        for call in response.content:
            if call.type != "tool_use":
                continue
            result = {"type": "tool_result", "tool_use_id": call.id}
            try:
                if call.name == "search_listings":
                    output = search(conv, call.input)
                elif call.name == "book_viewing":
                    output = book(conv, call.input, question, text)
                else:
                    raise ToolError(f"Unknown tool: {call.name}")
                result["content"] = json.dumps(output, ensure_ascii=False)
            except ToolError as e:
                result |= {"content": str(e), "is_error": True}
            except HTTPException as e:
                result |= {"content": f"{e.status_code}: {e.detail}", "is_error": True}
            results.append(result)
        conv.messages.append({"role": "assistant", "content": response.content})
        conv.messages.append({"role": "user", "content": results})

    conv.messages.append({"role": "assistant", "content": FALLBACK})
    return FALLBACK
