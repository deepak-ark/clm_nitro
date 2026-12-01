import sys
import os

# Add project root to path
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from services.response_guard import clamp_llm_response

def test_clamp():
    # Test 1: Single sentence (should remain)
    t1 = "Hello world."
    assert clamp_llm_response(t1) == "Hello world."
    print("Test 1 Passed")

    # Test 2: Multi-sentence (should remain)
    t2 = "First sentence. Second sentence."
    assert clamp_llm_response(t2) == "First sentence. Second sentence."
    print("Test 2 Passed")

    # Test 3: Filler removal
    t3 = "Sure, I can help. Do this."
    assert clamp_llm_response(t3) == "Do this."
    print("Test 3 Passed")

    # Test 4: Truncation at word limit (simulate by lowering max words temporarily or just checking logic)
    # We will trust the logic for now, but ensure it doesn't crash on long text
    long_text = "Word " * 120
    clamped = clamp_llm_response(long_text)
    assert len(clamped.split()) == 100
    print("Test 4 Passed (Length check)")

if __name__ == "__main__":
    test_clamp()
