"""
session_manager.py — Helpers for creating, locating, and listing study sessions.
"""

import os
from config import SESSIONS_DIR


def session_dir(name):
    return os.path.join(SESSIONS_DIR, name)


def ensure_session_dir(name):
    os.makedirs(session_dir(name), exist_ok=True)


def list_sessions():
    if not os.path.exists(SESSIONS_DIR):
        return []
    return sorted([d for d in os.listdir(SESSIONS_DIR)
                   if os.path.isdir(os.path.join(SESSIONS_DIR, d))])
