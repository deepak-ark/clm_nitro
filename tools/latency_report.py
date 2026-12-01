"""
Summarise reply latency from the app log.

Usage (run on the server, from the project folder):
    python tools/latency_report.py uvicorn.log
    python tools/latency_report.py uvicorn.log --last 300     # only the newest 300 turns

Reads the "[TURN] ..." lines the media stream prints for every bot reply and
prints, per stage, the median / 90th percentile / worst time, plus the slowest
turns and counts of the events that explain missed or late replies.
"""
import re
import statistics
import sys
from collections import Counter

STAGES = [
    ("stop->transcript", "caller stopped -> transcript ready (speech-to-text)"),
    ("transcript->llm_first_token", "transcript -> model's first word"),
    ("first_token->first_sentence_to_tts", "first word -> first sentence sent to TTS"),
    ("to_tts->first_audio", "sent to TTS -> first audio out (Cartesia)"),
    ("TOTAL stop->first_audio", "TOTAL after 'speech stopped' event"),
]
TAGS = [
    "NOISE BURST IGNORED",
    "Short sound turned out to be a real answer",
    "Interrupted before the caller heard it",
    "[TURN-MERGE] joined pieces",
    "looks unfinished",
    "[GATE] open",
    "Caller redirected",
    "Caller volunteered team size",
    "HALLUCINATION IGNORED",
    "ECHO IGNORED",
    "Presence prompt requested",
    "[SILENCE]",
    "stream chunk send failed",
    "[DB-BG]",
    "[CARTESIA] error",
]
MS = r"(\d+)ms"


def pct(values, q):
    if not values:
        return None
    values = sorted(values)
    return values[min(len(values) - 1, int(round((len(values) - 1) * q)))]


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return
    path = sys.argv[1]
    last = None
    if "--last" in sys.argv:
        last = int(sys.argv[sys.argv.index("--last") + 1])

    turns, tag_counts = [], Counter()
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            for tag in TAGS:
                if tag in line:
                    tag_counts[tag] += 1
            if "[TURN]" not in line:
                continue
            row = {"line": line.strip()}
            for key, _ in STAGES:
                m = re.search(re.escape(key) + "=" + MS, line)
                if m:
                    row[key] = int(m.group(1))
            # Python prints the text with ' quotes, or " quotes if it contains '
            m = re.search(r"heard=(?:'(.*?)'|\"(.*?)\") speech=", line)
            row["heard"] = (m.group(1) or m.group(2) or "") if m else ""
            turns.append(row)

    if last:
        turns = turns[-last:]
    if not turns:
        print("No [TURN] lines found. Deploy the latest routes/media_stream_routes.py,")
        print("restart, make a few calls, then run this again.")
        return

    print(f"{len(turns)} bot replies measured\n")
    print(f"{'stage':<62}{'median':>8}{'p90':>8}{'worst':>8}")
    for key, label in STAGES:
        vals = [t[key] for t in turns if key in t]
        if vals:
            print(
                f"{label:<62}{statistics.median(vals):>7.0f}ms"
                f"{pct(vals, 0.9):>7.0f}ms{max(vals):>7.0f}ms"
            )
    print("\n(Add the VAD wait on top: the system also waits for the caller to pause"
          " before the 'speech stopped' event.)")

    totals = [(t.get("TOTAL stop->first_audio", 0), t) for t in turns]
    totals.sort(key=lambda x: x[0], reverse=True)
    print("\nSlowest 5 replies:")
    for total, t in totals[:5]:
        print(f"  {total}ms  heard={t['heard']!r}")
        print(f"    {t['line'][:400]}")

    print("\nEvent counts in this log:")
    for tag, n in tag_counts.most_common():
        print(f"  {n:>5}  {tag}")


if __name__ == "__main__":
    main()
