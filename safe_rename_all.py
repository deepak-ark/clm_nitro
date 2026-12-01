import os
import glob

# Collect all files
files = glob.glob(r"c:\xampp\htdocs\python\CS\corelSupport\routes\*.py")
files.extend(glob.glob(r"c:\xampp\htdocs\python\CS\corelSupport\services\*.py"))
files.append(r"c:\xampp\htdocs\python\CS\corelSupport\main.py")

skip_files = [
    r"c:\xampp\htdocs\python\CS\corelSupport\routes\media_stream_routes.py",
    r"c:\xampp\htdocs\python\CS\corelSupport\routes\call_routes.py"
]

for p in files:
    if any(True for skip in skip_files if skip.lower() == p.lower()):
        continue
    if not os.path.exists(p):
        continue
    
    with open(p, "r", encoding="utf-8") as f:
        c = f.read()

    if not c.strip():
        continue
        
    c = c.replace('twilio_service', 'exotel_service')
    c = c.replace('twilio_status', 'exotel_status')
    c = c.replace('twilio_', 'exotel_')
    c = c.replace('Twilio', 'Exotel')
    c = c.replace('TWILIO', 'EXOTEL')
    c = c.replace('twilio', 'exotel')

    with open(p, "w", encoding="utf-8") as f:
        f.write(c)

print("Safe rename completed.")
