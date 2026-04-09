"""
main.py — Entry point for the AI Study Tool.

Pipeline:
  Session Select → PDF Summarize → Document Reader → QA Generator → Flashcards → Quiz
"""

import tkinter as tk
from app import StudyToolApp


def main():
    root = tk.Tk()
    root.title("AI Study Tool")
    StudyToolApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
