"""All paths and settings in one place. Values come from the project's .env file."""
import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parents[2]
load_dotenv(BASE_DIR / ".env")

DATA_DIR = BASE_DIR / "data"
FRONTEND_DIR = BASE_DIR / "frontend"

# Google Gemini (the key itself is read at call time by backend/ai/llm.py)
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")

# Twilio phone calls
TWILIO_AUTH_TOKEN = os.getenv("TWILIO_AUTH_TOKEN", "")
TWILIO_SPEECH_LANGUAGE = os.getenv("TWILIO_SPEECH_LANGUAGE", "en-IN")

# Web voice uploads
MAX_AUDIO_BYTES = 20 * 1024 * 1024
