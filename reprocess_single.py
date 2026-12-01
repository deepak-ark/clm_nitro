"""
Reprocess a SINGLE follow-up call to regenerate question responses.

Usage:
    python reprocess_single.py <call_sid>

Example:
    python reprocess_single.py 459005e1e7f9b1fbb0a6d109ffba1a6n

This will:
1. Fetch the transcript from the messages table
2. Send it to GPT-4o-mini for structured extraction
3. Save/update question responses in user_call_question_responses table
"""
import asyncio
import sys

sys.path.insert(0, ".")

from services.followup_calling import process_followup_call_data
from services.db_mysql import fetch_messages_for_call_sid, fetch_followup_log_by_call_sid


async def run(call_sid: str):
    print(f"\n{'='*60}")
    print(f"  Reprocessing follow-up call: {call_sid}")
    print(f"{'='*60}\n")

    # Step 1: Check if follow-up log exists
    ctx = fetch_followup_log_by_call_sid(call_sid)
    if not ctx:
        print("[ERROR] No user_call_logs row found for this call_sid.")
        print("        This call may not be a follow-up call, or the SID is wrong.")
        return

    print(f"  Found user_call_log: id={ctx['id']}, stage={ctx['call_number_type']}-day, phone={ctx.get('phone','')}")
    print(f"  call_status={ctx.get('call_status')}, completed_at={ctx.get('completed_at')}")

    # Step 2: Check if messages exist
    msgs = fetch_messages_for_call_sid(call_sid)
    human_msgs = [m for m in msgs if (m.get("role") or "") == "human"]
    ai_msgs = [m for m in msgs if (m.get("role") or "") == "ai"]

    print(f"\n  Messages in DB: {len(msgs)} total ({len(human_msgs)} human, {len(ai_msgs)} ai)")

    if not human_msgs:
        print("\n[ERROR] No human messages found. Nothing to extract.")
        return

    print("\n  Transcript preview:")
    for m in msgs:
        role = m.get("role", "")
        text = (m.get("text") or "")[:80]
        if role in ("human", "ai"):
            label = "Customer" if role == "human" else "Agent"
            print(f"    {label}: {text}")

    # Step 3: Run GPT analysis
    print(f"\n  Running GPT analysis (model=gpt-4o-mini)...")
    try:
        result = await process_followup_call_data(call_sid)
    except Exception as e:
        print(f"\n[ERROR] process_followup_call_data failed: {e}")
        return

    if result.get("ok"):
        q_count = result.get("question_response_count", 0)
        r_count = result.get("request_count", 0)
        print(f"\n  [SUCCESS] Saved {q_count} question responses, {r_count} action requests")
        print(f"\n  Done! Download the report again to see updated data.")
    else:
        print(f"\n  [FAILED] {result.get('error', 'Unknown error')}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python reprocess_single.py <call_sid>")
        print("Example: python reprocess_single.py 459005e1e7f9b1fbb0a6d109ffba1a6n")
        sys.exit(1)

    call_sid = sys.argv[1].strip()
    asyncio.run(run(call_sid))
