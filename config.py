"""
config.py — Shared runtime configuration: API client, model, and directory paths.
"""

import os
from groq import Groq
from dotenv import load_dotenv

load_dotenv()
client = Groq(api_key=os.getenv("GROQ_API_KEY"))

SCRIPT_DIR   = os.path.dirname(os.path.abspath(__file__))
SESSIONS_DIR = os.path.join(SCRIPT_DIR, "Sessions")
MODEL        = "llama-3.3-70b-versatile"
