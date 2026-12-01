from services.followup_calling import (
    FOLLOWUP_STAGE_DEFS,
    build_followup_greeting,
    build_followup_instructions,
)
from services.openai_realtime import COREL_INTENT_ROUTER_INSTRUCTIONS
from services.openai_realtime import build_response_create_event
from services.user_transcript_guard import (
    has_not_decision_maker_intent,
    is_meaningful_followup_answer,
)


def test_quality_rules_apply_to_every_followup_stage():
    for stage in FOLLOWUP_STAGE_DEFS:
        prompt = build_followup_instructions(stage)
        assert "Track every answer across the whole conversation" in prompt
        assert "keep that language/style for the entire call" in prompt
        assert "natural phone-call modulation" in prompt
        assert "Never ignore the answer" in prompt
        assert "opening already asks question 1" in prompt
        assert "self-corrected or contradictory" in prompt


def test_seven_day_greeting_does_not_duplicate_time_salutation():
    greeting = build_followup_greeting(7).lower()
    assert not greeting.startswith(("good morning", "good afternoon", "good evening"))


def test_general_calls_share_quality_rules():
    prompt = COREL_INTENT_ROUTER_INSTRUCTIONS
    assert "Lock that language/style for the rest of the call" in prompt
    assert "Treat information already supplied anywhere in the call as answered" in prompt
    assert "natural phone-call modulation" in prompt


def test_response_event_can_override_instructions_for_question_state():
    event = build_response_create_event("Question 1 answered; ask question 2")
    assert event == {
        "type": "response.create",
        "response": {"instructions": "Question 1 answered; ask question 2"},
    }


def test_short_scripted_answers_advance_question_state():
    for answer in ("Yes.", "No", "I received it", "3", "Tomorrow", "Good"):
        assert is_meaningful_followup_answer(answer)

    for non_answer in (
        "Hello",
        "What?",
        "Please repeat",
        "Who is this?",
        "Hmm?",
        "boom",
        "Oh",
        "Anvi",
    ):
        assert not is_meaningful_followup_answer(non_answer)


def test_question_specific_validation_blocks_plausible_hallucinations():
    binary_key = "license_certificate_received"
    assert is_meaningful_followup_answer("Yes", binary_key)
    assert is_meaningful_followup_answer("I have received it", binary_key)
    assert not is_meaningful_followup_answer("I love you", binary_key)
    assert not is_meaningful_followup_answer("Hello hello", binary_key)

    assert is_meaningful_followup_answer("Three", "team_size")
    assert is_meaningful_followup_answer("I'm working myself only", "team_size")
    assert is_meaningful_followup_answer("I'm a single person", "team_size")
    assert is_meaningful_followup_answer("No other one", "team_size")
    assert not is_meaningful_followup_answer("I love you", "team_size")


def test_negative_binary_answers_advance_instead_of_triggering_an_improvised_question():
    assert is_meaningful_followup_answer(
        "I don't because I have another email", "receiving_emails"
    )
    assert is_meaningful_followup_answer(
        "Right now I am not facing any challenges", "challenges_present"
    )


def test_not_decision_maker_intent_diverts_the_questionnaire():
    for answer in (
        "I'm not the decision maker",
        "I'm not part of that",
        "This is not my responsibility",
        "You have to call Mr Raman",
    ):
        assert has_not_decision_maker_intent(answer)

    assert not has_not_decision_maker_intent("I am the decision maker")
    assert not has_not_decision_maker_intent("We have one designer")
