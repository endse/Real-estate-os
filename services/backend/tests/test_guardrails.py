from datetime import date

import pytest

from app.voice.guardrails import CallGuard


@pytest.mark.parametrize(
    "sentence",
    [
        "Aapka visit book ho gaya hai.",
        "Your site visit is confirmed for tomorrow at 11 AM.",
        "Booking confirm ho gayi hai, reference number hai V one two three four.",
        "आपका विज़िट बुक हो गया है।",
    ],
)
def test_unconfirmed_booking_claim_is_caught(sentence):
    guard = CallGuard()
    found = guard.check_sentence(sentence)
    assert found is not None and found.kind == "unconfirmed_booking"
    # Once book_visit succeeds, the same sentence is allowed.
    guard.record_tool("book_visit", {}, {"booked": True, "reference": "V-1234"})
    assert guard.check_sentence(sentence) is None


@pytest.mark.parametrize(
    "sentence",
    [
        "Daydream Residency, Monday 28 December, 4 PM. Main ise book kar doon?",
        "Should I go ahead and book the visit?",
        "Aapka visit abhi book nahi hua hai.",
        "It is not booked yet, please pick another time.",
    ],
)
def test_booking_questions_and_negations_are_not_flagged(sentence):
    assert CallGuard().check_sentence(sentence) is None


@pytest.mark.parametrize(
    "sentence",
    [
        "Lagta hai aap busy hain, main baad mein call karungi.",
        "I will call you back tomorrow at 5 PM.",
        "I'll call you back tomorrow.",
        "I’ll call you back tomorrow.",
        "मैं आपको कल कॉल करूँगी।",
    ],
)
def test_unverified_ai_callback_promise_is_caught(sentence):
    guard = CallGuard()
    found = guard.check_sentence(sentence)
    assert found is not None and found.kind == "unverified_ai_callback"
    # Team callback does NOT unlock first-person AI promise.
    guard.record_tool("create_follow_up", {}, {"recorded": True, "who": "team"})
    assert guard.check_sentence(sentence) is not None
    # AI callback unlocks it.
    guard.record_tool("create_follow_up", {}, {"recorded": True, "who": "ai"})
    assert guard.check_sentence(sentence) is None


def test_team_callback_promise_is_allowed():
    assert CallGuard().check_sentence("Hamari team aapko kal call karegi.") is None


@pytest.mark.parametrize(
    "sentence",
    [
        "Hum milte hain Daydream Residency mein Monday ko.",
        "I will meet you at the site tomorrow.",
        "We'll meet you at the site.",
        "हम मिलते हैं कल ग्यारह बजे।",
    ],
)
def test_ai_in_person_meeting_claim_is_caught(sentence):
    found = CallGuard().check_sentence(sentence)
    assert found is not None and found.kind == "ai_in_person_meeting"


def test_team_meeting_is_allowed():
    assert CallGuard().check_sentence("Hamari team aapse Daydream Residency mein milegi.") is None


def test_denying_slot_availability_without_checking_day_is_caught():
    guard = CallGuard()
    guard.heard_caller("Can I visit tomorrow at 11 AM?")
    # Calling find_visit_slots WITHOUT day does not count as checking tomorrow.
    guard.record_tool("find_visit_slots", {"property_id": "NOI-009"}, {"slots": []})
    found = guard.check_sentence("I am sorry, that time is not available.")
    assert found is not None and found.kind == "unchecked_day_unavailable"
    # Once day IS checked, saying it is unavailable is allowed.
    guard.record_tool(
        "find_visit_slots", {"property_id": "NOI-009", "day": "2026-12-29"}, {"slots": []}
    )
    assert guard.check_sentence("I am sorry, that time is not available.") is None


def test_no_open_slots_anywhere_allows_saying_unavailable_and_is_resolved():
    guard = CallGuard()
    assert guard.is_resolved("unconfirmed_booking") is False
    assert guard.is_resolved("unverified_ai_callback") is False
    assert guard.is_resolved("unchecked_day_unavailable") is False
    assert guard.is_resolved("ai_in_person_meeting") is False

    guard.heard_caller("Can I visit tomorrow at 11 AM?")
    guard.record_tool(
        "find_visit_slots", {"property_id": "NOI-009"}, {"slots": [], "status": "no_open_slots"}
    )
    assert guard.check_sentence("I am sorry, that time is not available.") is None
    assert guard.is_resolved("unchecked_day_unavailable") is True

    guard.record_tool("book_visit", {}, {"booked": True})
    assert guard.is_resolved("unconfirmed_booking") is True
    guard.record_tool("create_follow_up", {}, {"recorded": True, "who": "ai"})
    assert guard.is_resolved("unverified_ai_callback") is True


VISIT = {"property": "Green Acres", "time": "Tuesday 29 December, 11 AM", "reference": "V-7777"}


def test_a_visit_booked_earlier_is_not_denied():
    claim = "Your visit is booked for Tuesday."
    assert CallGuard([VISIT]).check_sentence(claim) is None
    guard = CallGuard()
    assert guard.check_sentence(claim) is not None
    guard.record_tool("get_caller_context", {}, {"allowed": True, "booked_visits": [VISIT]})
    assert guard.is_resolved("unconfirmed_booking") and guard.check_sentence(claim) is None


def test_an_earlier_visit_does_not_excuse_a_new_unconfirmed_one():
    guard = CallGuard([VISIT])
    guard.record_tool("book_visit", {"property_id": "NOI-1"}, {"booked": False})
    assert guard.check_sentence("Aapka visit book ho gaya hai.") is not None
    assert guard.check_sentence("Your Green Acres visit is booked for Tuesday.") is None


@pytest.mark.parametrize(
    "sentence",
    [
        "Koi baat nahi, abhi aapke paas time nahi hai toh team kal call kar legi.",
        "अभी आपके पास समय नहीं है तो कोई बात नहीं।",
        "Abhi time nahi hai toh koi baat nahi.",
    ],
)
def test_a_busy_caller_is_not_a_slot_denial(sentence):
    guard = CallGuard()
    guard.heard_caller("abhi busy hoon, kal call karo")
    assert guard.check_sentence(sentence) is None


def test_each_day_and_property_must_be_checked():
    denial = "Sorry, that day is not available."
    guard = CallGuard(today=date(2026, 12, 28))  # a Monday
    homes = [
        {"property_id": "NOI-1", "name": "Green Acres"},
        {"property_id": "NOI-2", "name": "Blue Hills"},
    ]
    guard.record_tool("search_properties", {}, {"results": homes})
    guard.heard_caller("Green Acres, Tuesday ko?")
    guard.record_tool(
        "find_visit_slots", {"property_id": "NOI-1", "day": "2026-12-29"}, {"slots": []}
    )
    assert guard.check_sentence(denial) is None
    guard.heard_caller("Wednes")
    guard.heard_caller("day ko?")
    assert guard.check_sentence(denial) is not None
    assert not guard.is_resolved("unchecked_day_unavailable")
    guard.record_tool(
        "find_visit_slots", {"property_id": "NOI-1", "day": "2026-12-30"}, {"slots": []}
    )
    assert guard.is_resolved("unchecked_day_unavailable")
    assert guard.check_sentence(denial) is None
    guard.heard_caller(" Aur Blue Hills?")
    assert guard.check_sentence(denial) is not None


def test_a_calendar_date_accepts_any_checked_day():
    guard = CallGuard(today=date(2026, 12, 28))
    guard.heard_caller("Tuesday nahi, 5 January ko")
    guard.record_tool(
        "find_visit_slots", {"property_id": "NOI-1", "day": "2027-01-05"}, {"slots": []}
    )
    assert guard.check_sentence("Sorry, that day is not available.") is None


def test_a_slot_that_was_just_taken_may_be_denied():
    guard = CallGuard(today=date(2026, 12, 28))
    guard.heard_caller("kal gyarah baje")
    args = {"property_id": "NOI-1", "starts_at": "2026-12-29T11:00:00+05:30"}
    guard.record_tool("book_visit", args, {"booked": False, "error": "x", "code": "slot_taken"})
    assert guard.check_sentence("Sorry, that time is not available.") is None
