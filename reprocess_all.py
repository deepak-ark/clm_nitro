"""
Reprocess ALL follow-up calls that have human messages but no Q&A responses saved.
Run on server: python reprocess_all.py

Processes ALL pending calls (no limit). Shows progress and ETA.
"""
import asyncio, sys, time
sys.path.insert(0, '.')

from services.db_mysql import _get_conn
from services.followup_calling import process_followup_call_data

async def run():
    conn = _get_conn()

    # Count total first
    # Finds calls that either:
    # 1. Have NO rows at all in user_call_question_responses, OR
    # 2. Have rows but ALL answer_text are blank/NULL (partial GPT failure)
    with conn.cursor() as cur:
        cur.execute("""
            SELECT COUNT(*) FROM user_call_logs ucl
            WHERE ucl.call_status = 1
              AND ucl.last_call_sid IS NOT NULL
              AND EXISTS (
                SELECT 1 FROM messages m
                WHERE m.call_sid = ucl.last_call_sid AND m.role = 'human'
                  AND LENGTH(TRIM(m.text)) > 0
              )
              AND NOT EXISTS (
                SELECT 1 FROM user_call_question_responses qr
                WHERE qr.call_sid = ucl.last_call_sid
                  AND qr.answered_flag = 1
                  AND LENGTH(TRIM(COALESCE(qr.answer_text, ''))) > 0
              )
        """)
        total_count = cur.fetchone()[0]

    print(f"Total calls needing reprocessing: {total_count}")
    if total_count == 0:
        print("Nothing to do.")
        conn.close()
        return

    # Fetch all — no limit
    # Same broader criteria: no answered responses with non-empty answer_text
    with conn.cursor(dictionary=True) as cur:
        cur.execute("""
            SELECT ucl.id, ucl.phone, ucl.call_number_type, ucl.last_call_sid
            FROM user_call_logs ucl
            WHERE ucl.call_status = 1
              AND ucl.last_call_sid IS NOT NULL
              AND EXISTS (
                SELECT 1 FROM messages m
                WHERE m.call_sid = ucl.last_call_sid AND m.role = 'human'
                  AND LENGTH(TRIM(m.text)) > 0
              )
              AND NOT EXISTS (
                SELECT 1 FROM user_call_question_responses qr
                WHERE qr.call_sid = ucl.last_call_sid
                  AND qr.answered_flag = 1
                  AND LENGTH(TRIM(COALESCE(qr.answer_text, ''))) > 0
              )
            ORDER BY ucl.id DESC
        """)
        rows = cur.fetchall()
    conn.close()

    print(f"Estimated time: {total_count * 3 // 60}m {(total_count * 3) % 60}s - {total_count * 5 // 60}m {(total_count * 5) % 60}s")
    print("Processing...")
    print()

    success = 0
    failed = 0
    skipped = 0
    start_time = time.time()

    for idx, r in enumerate(rows, 1):
        sid = r['last_call_sid']
        elapsed = time.time() - start_time
        avg = elapsed / idx if idx > 1 else 3
        remaining = int(avg * (len(rows) - idx))
        eta = f"{remaining//60}m {remaining%60}s"

        print(f"[{idx}/{len(rows)}] stage={r['call_number_type']} phone={r['phone']} ETA={eta}", end=' ')
        try:
            result = await process_followup_call_data(sid)
            if result.get('ok'):
                q = result.get('question_response_count', 0)
                print(f"-> {q} Q saved")
                success += 1
            else:
                print(f"-> skip ({result.get('error','')})")
                skipped += 1
        except Exception as e:
            print(f"-> ERROR: {e}")
            failed += 1

    total_time = int(time.time() - start_time)
    print()
    print(f"Completed in {total_time//60}m {total_time%60}s")
    print(f"Success: {success} | Skipped: {skipped} | Errors: {failed}")

asyncio.run(run())
