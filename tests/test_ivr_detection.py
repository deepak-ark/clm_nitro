from services.ivr_detection import heuristic_ivr_detection, normalize_ivr_analysis


def test_detects_keypad_menu_as_ivr():
    result = heuristic_ivr_detection(
        "Caller: Welcome to Acme. For sales press 1. For support press 2."
    )
    assert result["is_ivr"] is True
    assert result["ivr_confidence"] >= 0.85


def test_does_not_treat_voicemail_as_ivr():
    result = heuristic_ivr_detection(
        "Caller: I cannot answer right now. Please leave a message after the beep."
    )
    assert result["is_ivr"] is False


def test_does_not_treat_normal_conversation_as_ivr():
    result = heuristic_ivr_detection("Caller: Yes, I would like to schedule a demo tomorrow.")
    assert result["is_ivr"] is False


def test_invalid_model_output_uses_fallback():
    result = normalize_ivr_analysis(
        {"is_ivr": "yes", "ivr_confidence": "high"},
        "Caller: Please choose an option. For English press 1.",
    )
    assert result["is_ivr"] is True


def test_valid_model_output_is_normalized():
    result = normalize_ivr_analysis(
        {"is_ivr": True, "ivr_confidence": 2, "ivr_reason": "Automated menu"},
        "Caller: hello",
    )
    assert result == {
        "is_ivr": True,
        "ivr_confidence": 1.0,
        "ivr_reason": "Automated menu",
    }
