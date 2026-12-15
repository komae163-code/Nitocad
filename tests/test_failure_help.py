"""A failed build explains itself: what went wrong, that nothing was charged, how to fix it, and tappable next steps."""
import failure_help as FH

REASON = "Post-build geometry verification failed: 4 degenerate (zero-area) faces You were not charged."


def test_the_geometry_failure_from_the_screenshot_is_explained():
    h = FH.help_for(REASON, "I want to build a helicopter")
    t = h["text"]
    assert h["category"] == "geometry"
    assert "you were not charged" in t.lower()
    assert "What went wrong" in t and "4 faces" in t and "How to fix it" in t and "What I suggest" in t
    assert "Technical detail" in t and "degenerate" in t


def test_options_repeat_the_request_so_a_tap_has_something_to_work_on():
    h = FH.help_for(REASON, "RC helicopter with a 600 mm rotor")
    c = h["choices"][0]
    assert c["options"] == ["Simpler version", "Build in steps", "Try again"]
    assert all(s.startswith("RC helicopter with a 600 mm rotor") for s in c["say"])
    assert c["say"][2] == "RC helicopter with a 600 mm rotor"          # Try again sends the request as it was
    assert len(c["options"]) == len(c["say"])


def test_each_kind_of_failure_gets_its_own_explanation():
    assert FH.category("The AI took too long to answer") == "slow"
    assert FH.category("The AI could not be reached: the AI provider is limiting requests right now") == "ai_down"
    assert FH.category("Could not determine part type from description") == "no_match"
    assert FH.category("You have used all your credits.") == "credits"
    assert FH.category("That model needs the Pro plan.") == "plan"
    assert FH.category("The code did not build.") == "code"
    assert FH.category("the dishwasher exploded") == "other"


def test_credit_and_plan_failures_offer_no_chat_buttons_because_the_fix_is_not_a_message():
    for r in ("You have used all your credits.", "That model needs the Pro plan."):
        assert FH.help_for(r)["choices"] == []


def test_meta_marks_the_message_as_an_error_and_carries_the_choices():
    text, meta = FH.meta_for(REASON, "a helicopter")
    assert meta["error"] is True and meta["choices"] and "not charged" in text.lower()


def test_the_charge_sentence_is_never_repeated_and_nothing_raises():
    t = FH.help_for("weird thing You were not charged.", "")["text"]
    assert t.lower().count("not charged") == 1
    assert FH.help_for(None, None)["text"]                              # type: ignore[arg-type]


def test_next_step_is_one_short_sentence_for_messages_with_little_room():
    s = FH.next_step(REASON)
    assert s.startswith("To fix it:") and "\n" not in s and len(s) < 160
