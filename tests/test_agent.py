"""Agent loop with a scripted fake model: no network, no API key, real tools and database."""

import json
from types import SimpleNamespace

import pytest

from app.agent import Conversation, run_turn
from app.db import connect, init_db
from app.main import ViewingIn, book_viewing

PHONE = "34600111222"
OTHER_PHONE = "34600333444"
ATICO = "Ático 2 hab. con terraza"  # listing 3, the only one in Laredo


def say(text):
    return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text=text)])


def use(call_id, name, **args):
    block = SimpleNamespace(type="tool_use", id=call_id, name=name, input=args)
    return SimpleNamespace(stop_reason="tool_use", content=[block])


class FakeModel:
    """Plays the script in order and keeps what it was sent. A call beyond the script fails the test."""

    def __init__(self, *script):
        self.script = list(script)
        self.requests = []
        self.messages = self  # same shape as the real client: client.messages.create(...)

    def create(self, **request):
        self.requests.append({**request, "messages": list(request["messages"])})
        return self.script.pop(0)

    def last_result(self):
        """The single tool_result in the newest request."""
        message = self.requests[-1]["messages"][-1]
        assert message["role"] == "user"
        [result] = message["content"]
        assert result["type"] == "tool_result"
        return result


@pytest.fixture(autouse=True)
def database(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    init_db()


def viewings():
    query = "SELECT listing_id, phone, slot FROM viewings JOIN leads ON leads.id = lead_id"
    with connect() as conn:
        return [tuple(row) for row in conn.execute(query)]


def test_search_then_answer():
    model = FakeModel(use("t1", "search_listings", city="Laredo"), say(f"Tengo {ATICO} por 210.000 €."))

    reply = run_turn(model, "fake", Conversation(PHONE), "Busco piso en Laredo")

    assert reply == f"Tengo {ATICO} por 210.000 €."
    assert len(model.requests) == 2
    result = model.last_result()
    assert result["tool_use_id"] == "t1"
    assert not result.get("is_error")
    assert json.loads(result["content"]) == [
        {"id": 3, "title": ATICO, "city": "Laredo", "price_eur": 210000}
    ]


def test_unknown_city_asks_and_calls_no_tool():
    model = FakeModel(say("¿En qué ciudad buscas?"))
    conv = Conversation(PHONE)

    reply = run_turn(model, "fake", conv, "Hola, busco piso")

    assert reply == "¿En qué ciudad buscas?"
    assert len(model.requests) == 1
    # Only the client's text and the question: no tool call, no tool result.
    assert [m["role"] for m in conv.messages] == ["user", "assistant"]
    assert [b.type for b in conv.messages[1]["content"]] == ["text"]


def test_books_only_after_the_client_confirmed():
    slot = "2027-01-08T17:00"
    question = f"¿Confirmas la visita: {ATICO}, 08/01/2027 17:00?"
    model = FakeModel(
        use("t1", "search_listings", city="Laredo"),
        use("t2", "book_viewing", listing_id=3, slot=slot),  # too early: nobody confirmed
        say(question),
        use("t3", "book_viewing", listing_id=3, slot=slot),  # the client asked for another time
        say(question),
        use("t4", "book_viewing", listing_id=3, slot="2027-01-08T18:00"),  # the yes was for 17:00
        use("t5", "book_viewing", listing_id=3, slot=slot),  # confirmed
        say("Reservado."),
    )
    conv = Conversation(PHONE)

    assert run_turn(model, "fake", conv, "Quiero ver el ático de Laredo el 8 a las 17:00") == question
    assert model.last_result()["is_error"] is True
    assert viewings() == []

    assert run_turn(model, "fake", conv, "Sí, pero mejor a otra hora") == question
    assert model.last_result()["is_error"] is True
    assert viewings() == []

    assert run_turn(model, "fake", conv, "Sí") == "Reservado."
    assert not model.last_result().get("is_error")
    assert viewings() == [(3, PHONE, slot)]


def test_property_not_from_a_search_is_not_booked():
    # The property exists and the client says yes, so only the "came from search" rule can stop it.
    question = f"¿Confirmas {ATICO}, 08/01/2027 17:00?"
    model = FakeModel(
        say(question),
        use("t1", "book_viewing", listing_id=3, slot="2027-01-08T17:00"),
        say("¿En qué ciudad buscas?"),
    )
    conv = Conversation(PHONE)
    run_turn(model, "fake", conv, "Quiero ver un ático el 8 a las 17:00")

    run_turn(model, "fake", conv, "Sí")

    assert model.last_result()["is_error"] is True
    assert viewings() == []


def test_taken_slot_goes_back_as_error_and_another_time_is_offered():
    slot = "2027-01-08T17:00"
    book_viewing(ViewingIn(listing_id=3, phone=OTHER_PHONE, slot=slot))
    offer = f"Esa hora ya está ocupada. ¿Te va bien {ATICO}, 08/01/2027 18:00?"
    model = FakeModel(
        use("t1", "search_listings", city="Laredo"),
        say(f"¿Confirmas {ATICO}, 08/01/2027 17:00?"),
        use("t2", "book_viewing", listing_id=3, slot=slot),
        say(offer),
    )
    conv = Conversation(PHONE)
    run_turn(model, "fake", conv, "Quiero ver el ático de Laredo el 8 a las 17:00")

    reply = run_turn(model, "fake", conv, "Sí")

    result = model.last_result()
    assert result["tool_use_id"] == "t2"
    assert result["is_error"] is True
    assert "409" in result["content"]
    assert reply == offer
    assert viewings() == [(3, OTHER_PHONE, slot)]  # the first booking is untouched, no second one


def test_loop_stops_at_the_round_limit():
    model = FakeModel(*(use(f"t{i}", "search_listings", city="Laredo") for i in range(10)))
    conv = Conversation(PHONE)

    reply = run_turn(model, "fake", conv, "Busco piso en Laredo", max_rounds=3)

    assert len(model.requests) == 3
    assert reply.strip()  # the client is not left without an answer

    # A booking asked for in the last round must not run: the client would never hear about it.
    model.script = [
        say(f"¿Confirmas {ATICO}, 08/01/2027 17:00?"),
        use("last", "book_viewing", listing_id=3, slot="2027-01-08T17:00"),
    ]
    run_turn(model, "fake", conv, "El ático, el 8 a las 17:00")
    run_turn(model, "fake", conv, "Sí", max_rounds=1)
    assert viewings() == []

    # The conversation still works: every tool call in the history has its result.
    history = model.requests[-1]["messages"]
    blocks = [b for m in history if isinstance(m["content"], list) for b in m["content"]]
    asked = [b.id for b in blocks if not isinstance(b, dict) and b.type == "tool_use"]
    answered = [b["tool_use_id"] for b in blocks if isinstance(b, dict)]
    assert asked == answered
