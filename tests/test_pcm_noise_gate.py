from services.pcm_noise_gate import PcmNoiseGate


def test_attack_audio_is_replayed_when_speech_is_confirmed():
    gate = PcmNoiseGate(attack_ms=120, release_ms=800)

    assert gate.filter("start", rms=500, threshold=250, now=10.00) == []
    assert gate.filter("middle", rms=500, threshold=250, now=10.06) == []
    assert gate.filter("confirmed", rms=500, threshold=250, now=10.121) == [
        "start",
        "middle",
        "confirmed",
    ]


def test_short_noise_burst_is_still_discarded():
    gate = PcmNoiseGate(attack_ms=120, release_ms=800)

    assert gate.filter("burst", rms=500, threshold=250, now=10.00) == []
    assert gate.filter("silence", rms=20, threshold=250, now=10.04) == []
    assert gate.filter("speech", rms=500, threshold=250, now=10.20) == []
    assert gate.filter("confirmed", rms=500, threshold=250, now=10.321) == [
        "speech",
        "confirmed",
    ]


def test_release_hysteresis_is_unchanged():
    gate = PcmNoiseGate(attack_ms=0, release_ms=200)

    assert gate.filter("speech", rms=500, threshold=250, now=10.00) == ["speech"]
    assert gate.filter("brief-pause", rms=20, threshold=250, now=10.10) == [
        "brief-pause"
    ]
    assert gate.filter("long-pause", rms=20, threshold=250, now=10.31) == []
    assert gate.is_open is False
