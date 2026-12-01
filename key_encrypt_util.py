"""
═══════════════════════════════════════════════════════════════
  Key Encryption Utility — corelSupport
═══════════════════════════════════════════════════════════════

This utility helps you encrypt/decrypt API keys for safe storage.

USAGE:
  1) Generate a new encryption key (one-time, store in .env as ENCRYPTION_KEY):
     python key_encrypt_util.py generate-key

  2) Encrypt an API key:
     python key_encrypt_util.py encrypt "sk-proj-your-openai-key-here"

  3) Decrypt (verify) an encrypted value:
     python key_encrypt_util.py decrypt "gAAAAABm..."

  4) Encrypt with a specific encryption key:
     python key_encrypt_util.py encrypt "your-api-key" --key "your-encryption-key"

HOW IT WORKS:
  - Uses Fernet (AES-128-CBC + HMAC-SHA256) from the `cryptography` library.
  - Encryption key is stored as ENCRYPTION_KEY in .env.
  - Encrypted values (ciphertext) are stored as OPENAI_API_KEY_ENC, etc.
  - Without ENCRYPTION_KEY, the ciphertext is completely unreadable.
  - Even if .env file is leaked, keys cannot be decrypted without ENCRYPTION_KEY.

SECURITY:
  - ENCRYPTION_KEY should ideally be set as an OS-level environment variable
    (not in .env) for maximum security.
  - For convenience in development, it can be in .env — still far better than
    plaintext or reversed strings.
"""

import sys
import os
from cryptography.fernet import Fernet, InvalidToken
from dotenv import load_dotenv

load_dotenv()


def generate_key() -> str:
    """Generate a new Fernet encryption key."""
    return Fernet.generate_key().decode("utf-8")


def encrypt_value(plaintext: str, encryption_key: str) -> str:
    """Encrypt a plaintext string using Fernet symmetric encryption."""
    f = Fernet(encryption_key.encode("utf-8"))
    return f.encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt_value(ciphertext: str, encryption_key: str) -> str:
    """Decrypt a Fernet-encrypted string."""
    f = Fernet(encryption_key.encode("utf-8"))
    return f.decrypt(ciphertext.encode("utf-8")).decode("utf-8")


def get_encryption_key() -> str:
    """Get encryption key from environment."""
    key = os.getenv("ENCRYPTION_KEY", "").strip()
    if not key:
        print("[ERROR] ENCRYPTION_KEY not found in environment/.env")
        print("        Run: python key_encrypt_util.py generate-key")
        sys.exit(1)
    return key


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(0)

    command = sys.argv[1].lower()

    if command == "generate-key":
        key = generate_key()
        print("=" * 60)
        print("  NEW ENCRYPTION KEY (add to .env as ENCRYPTION_KEY):")
        print("=" * 60)
        print(f"\n  ENCRYPTION_KEY={key}\n")
        print("=" * 60)
        print("  IMPORTANT: Keep this key safe. Without it, encrypted")
        print("  values cannot be decrypted.")
        print("=" * 60)

    elif command == "encrypt":
        if len(sys.argv) < 3:
            print("Usage: python key_encrypt_util.py encrypt \"your-api-key\"")
            sys.exit(1)
        plaintext = sys.argv[2]
        if "--key" in sys.argv:
            idx = sys.argv.index("--key")
            enc_key = sys.argv[idx + 1]
        else:
            enc_key = get_encryption_key()
        encrypted = encrypt_value(plaintext, enc_key)
        print("=" * 60)
        print("  ENCRYPTED VALUE:")
        print("=" * 60)
        print(f"\n  {encrypted}\n")
        print("  Store this in .env as the _ENC variable.")
        print("=" * 60)

    elif command == "decrypt":
        if len(sys.argv) < 3:
            print("Usage: python key_encrypt_util.py decrypt \"encrypted-value\"")
            sys.exit(1)
        ciphertext = sys.argv[2]
        if "--key" in sys.argv:
            idx = sys.argv.index("--key")
            enc_key = sys.argv[idx + 1]
        else:
            enc_key = get_encryption_key()
        try:
            decrypted = decrypt_value(ciphertext, enc_key)
            print("=" * 60)
            print("  DECRYPTED VALUE:")
            print("=" * 60)
            print(f"\n  {decrypted}\n")
            print("=" * 60)
        except InvalidToken:
            print("[ERROR] Decryption failed — wrong key or corrupted ciphertext.")
            sys.exit(1)

    else:
        print(f"Unknown command: {command}")
        print("Available: generate-key, encrypt, decrypt")
        sys.exit(1)
