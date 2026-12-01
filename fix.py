import os

def fix_services():
    targets = [
        r'c:\xampp\htdocs\python\CS\corelSupport\services\db_mysql.py', 
        r'c:\xampp\htdocs\python\CS\corelSupport\services\followup_calling.py', 
        r'c:\xampp\htdocs\python\CS\corelSupport\services\queue_service.py', 
        r'c:\xampp\htdocs\python\CS\corelSupport\services\queue_runner.py', 
        r'c:\xampp\htdocs\python\CS\corelSupport\services\call_summary_service.py', 
        r'c:\xampp\htdocs\python\CS\corelSupport\services\followup_runner.py'
    ]
    for p in targets:
        if os.path.exists(p):
            with open(p, 'r', encoding='utf-8') as f:
                c = f.read()
            c = c.replace('twilio_service', 'exotel_service')
            c = c.replace('twilio_status', 'exotel_status')
            c = c.replace('twilio_', 'exotel_')
            c = c.replace('Twilio', 'Exotel')
            c = c.replace('TWILIO', 'EXOTEL')
            c = c.replace('twilio', 'exotel')
            with open(p, 'w', encoding='utf-8') as f:
                f.write(c)

def fix_media():
    path = r'c:\xampp\htdocs\python\CS\corelSupport\routes\media_stream_routes.py'
    with open(path, 'r', encoding='utf-8') as f:
        c = f.read()

    c = c.replace('twilio_service', 'exotel_service')
    c = c.replace('twilio_hangup_only', 'exotel_hangup_only')
    c = c.replace('twilio_status', 'exotel_status')
    c = c.replace('twilio_', 'exotel_')
    c = c.replace('Twilio', 'Exotel')
    c = c.replace('TWILIO', 'EXOTEL')
    c = c.replace('twilio', 'exotel')

    c = c.replace('ULAW_SAMPLE_RATE = 8000', 'PCM16_BYTES_PER_SEC = 16000')
    c = c.replace('_estimate_ulaw_seconds_from_b64', '_estimate_pcm16_seconds_from_b64')
    c = c.replace('float(byte_len) / float(ULAW_SAMPLE_RATE)', 'float(byte_len) / float(PCM16_BYTES_PER_SEC)')

    old_start_block = """                if event == "start":
                    start = data.get("start", {})
                    call_sid = start.get("callSid")
                    stream_sid = start.get("streamSid")
                    print(f"[WS] START call_sid={call_sid} stream_sid={stream_sid}")"""
    new_start_block = """                if event in ("start", "connected"):
                    start = data.get("start", {}) or data
                    if not call_sid:
                        call_sid = start.get("callSid") or start.get("call_sid") or data.get("callSid")
                    if not stream_sid:
                        stream_sid = start.get("streamSid") or start.get("stream_sid") or data.get("streamSid")
                    if openai_ws:
                        continue
                    print(f"[WS] START/CONNECTED call_sid={call_sid} stream_sid={stream_sid}")"""
    c = c.replace(old_start_block, new_start_block)

    with open(path, 'w', encoding='utf-8') as f:
        f.write(c)

if __name__ == "__main__":
    fix_services()
    fix_media()
    print("Fix completed.")
