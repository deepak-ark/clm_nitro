import os
import json
import asyncio
import base64
from typing import AsyncGenerator, Optional
from cartesia import AsyncCartesia

from config import CARTESIA_API_KEY, CARTESIA_VOICE_ID

class CartesiaWrapper:
    def __init__(self):
        if not CARTESIA_API_KEY:
            raise ValueError("CARTESIA_API_KEY is missing in config/env")
        self.client = AsyncCartesia(api_key=CARTESIA_API_KEY)
        self.voice_id = CARTESIA_VOICE_ID
        self.model_id = "sonic-english" # or sonic-multilingual if needed

    async def stream_tts(self, text_iterator: AsyncGenerator[str, None]) -> AsyncGenerator[bytes, None]:
        """
        Consumes text_iterator (yielding text chunks) and yields audio bytes (mulaw 8khz).
        """
        # Create the websocket context
        # Note: encoding="mulaw", sample_rate=8000 is what Twilio wants.
        # Check if SDK supports "mulaw". If not, we might need "pcm_s16le" + conversion.
        # Assuming "mulaw" is supported as per search results for similar APIs,
        # or we ask for pcm and convert.
        # Let's try to request mulaw directly first. 
        # If Cartesia doesn't support 'mulaw' encoding content-type, we will catch it.
        # But commonly these APIs support "mulaw" or "ulaw".
        # Safe bet: pcm_s16le + audioop/g711, BUT let's trust the search summary or try.
        # Search summary said: "mulaw_8khz" is output format.
        
        output_format = {
            "container": "raw",
            "encoding": "pcm_mulaw",
            "sample_rate": 8000
        }

        # Debug logging to file
        with open("cartesia_debug.log", "a") as f:
            f.write(f"Connecting to Cartesia for voice {self.voice_id}\n")

        print(f"[CARTESIA] Connecting to websocket for voice {self.voice_id}...")
        try:
            ws = await self.client.tts.websocket()
        except Exception as e:
            with open("cartesia_debug.log", "a") as f:
                f.write(f"Connection failed: {e}\n")
            print(f"[CARTESIA] Connection failed: {e}")
            return

        print("[CARTESIA] Connected!")
        
        stream_sid = None 

        async def sender():
            try:
                async for text_chunk in text_iterator:
                    if not text_chunk:
                        continue
                    # Send text chunks as they arrive.
                    print(f"[CARTESIA] Sending text chunk: {text_chunk[:50]}...")
                    with open("cartesia_debug.log", "a") as f:
                        f.write(f"Sending chunk: {text_chunk[:20]}...\n")
                    
                    await ws.send(
                        model_id=self.model_id,
                        transcript=text_chunk,
                        voice={
                            "mode": "id",
                            "id": self.voice_id
                        },
                        output_format=output_format,
                        continue_=True 
                    )
            except Exception as e:
                print(f"[CARTESIA] Sender error: {e}")
                with open("cartesia_debug.log", "a") as f:
                    f.write(f"Sender error: {e}\n")

        # Start sender task
        sender_task = asyncio.create_task(sender())

        try:
            while True:
                # Based on introspection, we likely need to call a receive method or iterate differently.
                # Since 'async for' failed, fallback to explicit receive.
                # However, without exact docs or introspection of 'ws', we try standard pattern.
                # Most async websocket wrappers have .recv() or .receive()
                # But looking at dir(ws) from inspecting might have shown something if it worked.
                # The inspect output failed to show dir(ws) due to 401. 
                # Let's assume .receive() or .recv() exists as standard.
                # If inspect showed 'receive' isn't there, we'd be stuck.
                # But 'AsyncTtsWebsocket' name suggests it behaves like a websocket.
                
                # Let's try: async for output in ws.context_manager? No.
                # Let's try: response = await ws.receive()
                
                output = await ws.receive()
                
                # output is a dict with 'audio', 'context_id', etc.
                audio = output.get("audio") 
                if audio:
                    if isinstance(audio, bytes):
                         yield audio
                    elif isinstance(audio, str):
                         yield base64.b64decode(audio)
                
                if output.get("error"):
                     err = output.get("error")
                     with open("cartesia_debug.log", "a") as f:
                        f.write(f"Cartesia Error received: {err}\n")
                     print(f"[CARTESIA] Error from server: {err}")

        except Exception as e:
            print(f"[CARTESIA] Receiver error: {e}")
            with open("cartesia_debug.log", "a") as f:
                f.write(f"Receiver error: {e}\n")
        finally:
            print("[CARTESIA] Closing websocket")
            if not sender_task.done():
                sender_task.cancel()
            await ws.close()

