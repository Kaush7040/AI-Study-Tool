"""
app.py — StudyToolApp: the complete Tkinter UI class.
Stages: Splash → Home → New/Resume Session → Upload → Summarizing
        → Reader → Flashcards → Quiz
"""

import os
import re
import json
import threading
import random

import tkinter as tk
from tkinter import filedialog, messagebox, font as tkfont

from constants import (
    BG, SURFACE, SURFACE2, BORDER, BORDER2,
    TEXT, TEXT_DIM, TEXT_MUTED,
    GOLD, VIOLET, TEAL, RED, RED_DIM, GREEN, GREEN_DIM,
    CARD_BG, CARD_BK,
    FONT_BODY, FONT_MONO, FONT_BTN, FONT_SMALL,
    HIGHLIGHT_TAG, HIGHLIGHT_COLOR, HIGHLIGHT_FG,
)
from session_manager         import session_dir, ensure_session_dir, list_sessions
from pdf_summarizer          import summarize_pdf
from qa_generator            import append_qa_from_highlight
from reliable_source_finder  import find_and_download_pdf
from flashcard_utils import (
    parse_cards, save_cards_json, load_json_safe,
    ensure_stats, rebalance_quiz, grade_with_llm,
)


class StudyToolApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("AI Study Tool")
        self.root.configure(bg=BG)
        self.root.geometry("1000x720")
        self.root.minsize(800, 600)

        # Session state
        self.session_name        = None
        self.SUMMARY_FILE        = None
        self.HIGHLIGHTS_FILE     = None
        self.QUESTIONS_FILE      = None
        self.COMFORTABLE_FILE    = None
        self.UNCOMFORTABLE_FILE  = None

        # Reader state
        self.pdf_path       = None
        self.summary_text   = ""
        self.timer_id       = None
        self.session_active = False
        self._remaining_ms  = 30_000
        self.reader_overlay = None

        # Flashcard state
        self.fc_cards         = []
        self.fc_comfortable   = []
        self.fc_uncomfortable = []
        self.fc_index         = 0
        self.fc_flipped       = False
        self._flip_animating  = False
        self._flip_after      = None
        self._toast_after     = None
        self._fc_from_reader  = False  # track where flashcards were launched from

        # Quiz state
        self.qz_comfortable   = []
        self.qz_uncomfortable = []
        self.qz_current       = None
        self.qz_source        = None
        self.qz_session_c     = 0
        self.qz_session_t     = 0

        self._current_stage   = None
        self._baseline        = {}   # widget_id -> (widget, {font, wraplength})
        self._resize_job      = None

        self._build_ui()

        # Snapshot as-built fonts after UI is fully constructed, then show splash
        self.root.after(150, self._snapshot_tree, self.container)
        self._show_stage("splash")

        # Bind resize on the root window
        self.root.bind("<Configure>", self._on_resize)

        self.root.bind("<space>",  self._fc_space)
        self.root.bind("<Return>", self._fc_space)
        self.root.bind("<Left>",   lambda e: self._fc_mark("comfortable"))
        self.root.bind("<Right>",  lambda e: self._fc_mark("uncomfortable"))
        self.root.bind("<Up>",     lambda e: self._fc_prev())
        self.root.bind("<Down>",   lambda e: self._fc_next())

    def _set_session_paths(self, name):
        self.session_name        = name
        d                        = session_dir(name)
        self.SUMMARY_FILE        = os.path.join(d, "summary_output.txt")
        self.HIGHLIGHTS_FILE     = os.path.join(d, "summary_output_highlights.txt")
        self.QUESTIONS_FILE      = os.path.join(d, "qa_output.json")
        self.COMFORTABLE_FILE    = os.path.join(d, "comfortable.json")
        self.UNCOMFORTABLE_FILE  = os.path.join(d, "uncomfortable.json")

    # =========================================================================
    # RESPONSIVE SCALING  (zero-registration auto-walker)
    # =========================================================================
    # Design reference size.  Every font size / wraplength in the codebase is
    # written for a 1000x720 window; _scale_factor() maps the live size onto
    # that baseline so everything grows / shrinks proportionally.
    _BASE_W = 1000
    _BASE_H = 720

    def _scale_factor(self):
        w = max(self.root.winfo_width(),  1)
        h = max(self.root.winfo_height(), 1)
        f = min(w / self._BASE_W, h / self._BASE_H)
        return max(0.50, min(f, 2.5))

    def _snapshot_widget(self, w):
        """Record the as-built font / wraplength of one widget."""
        entry = {}
        try:
            f = w.cget("font")
            if isinstance(f, str):
                fo    = tkfont.nametofont(f)
                fam   = fo.cget("family")
                size  = abs(fo.cget("size"))
                wgt   = fo.cget("weight")
                slant = fo.cget("slant")
                styles = tuple(s for s in (
                    "bold"   if wgt   == "bold"   else None,
                    "italic" if slant == "italic" else None,
                ) if s)
            elif isinstance(f, (list, tuple)) and len(f) >= 2:
                fam    = f[0]
                size   = abs(int(f[1]))
                styles = tuple(f[2:])
            else:
                fam, size, styles = "TkDefaultFont", 10, ()
            if size > 0:
                entry["font"] = (fam, size, styles)
        except (tk.TclError, AttributeError):
            pass
        try:
            wl = w.cget("wraplength")
            wl = int(str(wl))   # Tcl_Obj needs str() first on some platforms
            if wl > 0:
                entry["wraplength"] = wl
        except (tk.TclError, AttributeError, ValueError, TypeError):
            pass
        if entry:
            self._baseline[id(w)] = (w, entry)

    def _snapshot_tree(self, root_widget):
        """Walk the whole widget tree and snapshot every widget."""
        self._snapshot_widget(root_widget)
        for child in root_widget.winfo_children():
            self._snapshot_tree(child)

    def _apply_scale(self):
        """Re-apply scaled fonts/wraplengths to every snapshotted widget."""
        factor = self._scale_factor()
        dead   = []
        for wid, (widget, entry) in self._baseline.items():
            try:
                if "font" in entry:
                    fam, base_size, styles = entry["font"]
                    new_size = max(6, int(round(base_size * factor)))
                    widget.config(font=(fam, new_size) + styles)
                if "wraplength" in entry:
                    widget.config(wraplength=max(40, int(entry["wraplength"] * factor)))
            except (tk.TclError, AttributeError):
                dead.append(wid)
        for wid in dead:
            self._baseline.pop(wid, None)

    def _on_resize(self, event=None):
        """Debounced root-window resize handler."""
        if event and event.widget is not self.root:
            return
        if self._resize_job:
            self.root.after_cancel(self._resize_job)
        self._resize_job = self.root.after(80, self._apply_scale)

    def _reg(self, widget, **_):
        """No-op stub - kept so leftover _reg() calls don't crash."""
        pass

    # ── Stage switcher ────────────────────────────────────────────────────────
    def _show_stage(self, stage):
        all_stages = ("splash", "home", "new_session", "resume_session",
                      "resume_mode", "pdf_source", "pdf_finder",
                      "upload", "summarizing",
                      "reader", "flashcards", "quiz")
        for s in all_stages:
            frame = getattr(self, f"stage_{s}", None)
            if frame:
                frame.place_forget()
        frame = getattr(self, f"stage_{stage}", None)
        if frame:
            frame.place(relx=0, rely=0, relwidth=1, relheight=1)
        self._current_stage = stage

    # =========================================================================
    # UI BUILD
    # =========================================================================
    def _build_ui(self):
        self.container = tk.Frame(self.root, bg=BG)
        self.container.place(relx=0, rely=0, relwidth=1, relheight=1)

        self._build_splash()
        self._build_home()
        self._build_new_session()
        self._build_resume_session()
        self._build_resume_mode()
        self._build_pdf_source()       # NEW: upload-vs-auto choice
        self._build_pdf_finder()       # NEW: auto-find search + progress
        self._build_upload()
        self._build_summarizing()
        self._build_reader()
        self._build_flashcards()
        self._build_quiz()

    # ── Shared widgets ────────────────────────────────────────────────────────
    def _make_header(self, parent, step_num, title, subtitle=""):
        hdr = tk.Frame(parent, bg=SURFACE)
        hdr.pack(fill=tk.X)
        inner = tk.Frame(hdr, bg=SURFACE, pady=16)
        inner.pack(fill=tk.X, padx=32)

        left = tk.Frame(inner, bg=SURFACE)
        left.pack(side=tk.LEFT)
        lbl_step = tk.Label(left, text=f"STEP {step_num}", font=FONT_SMALL, bg=SURFACE, fg=GOLD)
        lbl_step.pack(anchor="w")
        lbl_title = tk.Label(left, text=title, font=("Georgia", 16, "bold"), bg=SURFACE, fg=TEXT)
        lbl_title.pack(anchor="w")
        self._reg(lbl_step,  font=("Courier New", 8))
        self._reg(lbl_title, font=("Georgia", 16, "bold"))
        if subtitle:
            lbl_sub = tk.Label(left, text=subtitle, font=FONT_SMALL, bg=SURFACE, fg=TEXT_DIM)
            lbl_sub.pack(anchor="w", pady=(2, 0))
            self._reg(lbl_sub, font=("Courier New", 8))

        right = tk.Frame(inner, bg=SURFACE)
        right.pack(side=tk.RIGHT)
        for i, lbl in enumerate(["Summarize", "Read", "Flashcards", "Quiz"]):
            active = (i + 1 == step_num)
            dot = tk.Label(right, text=f"{i+1:02d}", font=("Courier New", 7, "bold"),
                     bg=GOLD if active else SURFACE2,
                     fg=BG if active else TEXT_DIM,
                     width=3, pady=3, padx=4)
            dot.pack(side=tk.LEFT, padx=2)
            self._reg(dot, font=("Courier New", 7, "bold"))

        tk.Frame(parent, bg=BORDER, height=1).pack(fill=tk.X)

    def _make_btn(self, parent, text, command, color=GOLD, text_color=BG,
                  width=None, pady=10, padx=24, font=FONT_BTN):
        kw = dict(text=text, font=font, bg=color, fg=text_color,
                  activebackground=color, activeforeground=text_color,
                  relief=tk.FLAT, bd=0, cursor="hand2",
                  pady=pady, padx=padx, command=command)
        if width:
            kw["width"] = width
        return tk.Button(parent, **kw)

    def _back_bar(self, parent, label, command, accent=TEXT_DIM):
        top = tk.Frame(parent, bg=SURFACE, pady=12)
        top.pack(fill=tk.X)
        self._make_btn(top, "<- Back", command,
                       color=SURFACE2, text_color=TEXT_DIM,
                       pady=5, padx=14, font=("Courier New", 9)).pack(side=tk.LEFT, padx=16)
        tk.Label(top, text=label, font=FONT_SMALL, bg=SURFACE, fg=accent).pack(side=tk.LEFT, padx=8)
        tk.Frame(parent, bg=BORDER, height=1).pack(fill=tk.X)
        return top

    # =========================================================================
    # SPLASH / TITLE SCREEN
    # =========================================================================

    # Place your book cover image path here:
    BOOK_COVER_PATH = "make_it_stick_book_cover.jpg"   # e.g. "/path/to/make_it_stick_cover.jpg"

    def _build_splash(self):
        f = tk.Frame(self.container, bg=BG)
        self.stage_splash = f

        f.bind("<Button-1>", self._splash_proceed)
        f.bind("<Key>",      self._splash_proceed)
        f.focus_set()

        # Outer layout: left text + right image, centred
        body = tk.Frame(f, bg=BG)
        body.place(relx=0.5, rely=0.46, anchor="center")

        # LEFT
        left = tk.Frame(body, bg=BG)
        left.pack(side=tk.LEFT, padx=(0, 48), anchor="center")

        rule_top = tk.Frame(left, bg=GOLD, height=2, width=340)
        rule_top.pack(anchor="w", pady=(0, 18))

        lbl_title = tk.Label(left, text="AI Study\nCompanion",
                             font=("Georgia", 46, "bold"),
                             bg=BG, fg=TEXT, justify="left")
        lbl_title.pack(anchor="w")
        self._reg(lbl_title, font=("Georgia", 46, "bold"))

        tk.Frame(left, bg=GOLD, height=2, width=180).pack(anchor="w", pady=(10, 18))

        lbl_insp = tk.Label(left, text="I N S P I R E D   B Y",
                            font=("Courier New", 8, "bold"),
                            bg=BG, fg=GOLD)
        lbl_insp.pack(anchor="w")
        self._reg(lbl_insp, font=("Courier New", 8, "bold"))

        lbl_book = tk.Label(left,
                            text="Make It Stick:\nThe Science of Successful Learning",
                            font=("Georgia", 13, "italic"),
                            bg=BG, fg=TEXT, justify="left")
        lbl_book.pack(anchor="w", pady=(4, 2))
        self._reg(lbl_book, font=("Georgia", 13, "italic"))

        lbl_auth = tk.Label(left,
                            text="Peter C. Brown  \u00b7  Henry L. Roediger III\nMark A. McDaniel",
                            font=("Courier New", 9),
                            bg=BG, fg=TEXT_DIM, justify="left")
        lbl_auth.pack(anchor="w")
        self._reg(lbl_auth, font=("Courier New", 9))

        tk.Frame(left, bg=BORDER, height=1, width=340).pack(anchor="w", pady=(18, 0))

        # RIGHT — image
        right = tk.Frame(body, bg=BG)
        right.pack(side=tk.LEFT, anchor="center")

        self._splash_img_ref   = None
        self._splash_img_label = None
        self._splash_cover_path = self.BOOK_COVER_PATH.strip()
        self._splash_right_frame = right

        cover_path = self._splash_cover_path
        if cover_path and os.path.isfile(cover_path):
            self._load_splash_image(right, cover_path)
        else:
            ph = tk.Frame(right, bg=SURFACE2, width=200, height=290,
                          highlightthickness=1, highlightbackground=BORDER2)
            ph.pack()
            ph.pack_propagate(False)
            lbl_ph = tk.Label(ph, text="[ book cover ]",
                              font=("Courier New", 9),
                              bg=SURFACE2, fg=TEXT_MUTED, justify="center")
            lbl_ph.place(relx=0.5, rely=0.42, anchor="center")
            self._reg(lbl_ph, font=("Courier New", 9))
            lbl_hint = tk.Label(ph,
                                text="Set BOOK_COVER_PATH\nat the top of _build_splash",
                                font=("Courier New", 7),
                                bg=SURFACE2, fg=TEXT_MUTED,
                                justify="center", wraplength=160)
            lbl_hint.place(relx=0.5, rely=0.65, anchor="center")
            self._reg(lbl_hint, font=("Courier New", 7))

        # Bottom prompt
        prompt_frame = tk.Frame(f, bg=BG)
        prompt_frame.place(relx=0.5, rely=0.93, anchor="center")

        self._splash_pulse_on = True
        self._splash_prompt = tk.Label(prompt_frame,
                                       text="click anywhere to begin",
                                       font=("Courier New", 10),
                                       bg=BG, fg=GOLD)
        self._splash_prompt.pack()
        self._reg(self._splash_prompt, font=("Courier New", 10))
        self._splash_pulse()

        for widget in (left, right, prompt_frame):
            widget.bind("<Button-1>", self._splash_proceed)
            for child in widget.winfo_children():
                child.bind("<Button-1>", self._splash_proceed)

    def _load_splash_image(self, parent, path):
        """Load and display the book cover image, resized to fit a 200×290 box."""
        try:
            from PIL import Image, ImageTk
            img = Image.open(path)
            img.thumbnail((200, 290), Image.LANCZOS)
            self._splash_img_ref = ImageTk.PhotoImage(img)
            lbl = tk.Label(parent, image=self._splash_img_ref,
                           bg=BG, relief=tk.FLAT,
                           highlightthickness=1, highlightbackground=BORDER2)
            lbl.pack()
            lbl.bind("<Button-1>", self._splash_proceed)
            self._splash_img_label = lbl
        except ImportError:
            # Pillow not installed — fall back to tk.PhotoImage for PNG/GIF
            try:
                self._splash_img_ref = tk.PhotoImage(file=path)
                lbl = tk.Label(parent, image=self._splash_img_ref,
                               bg=BG, relief=tk.FLAT)
                lbl.pack()
                lbl.bind("<Button-1>", self._splash_proceed)
            except Exception:
                tk.Label(parent, text="(image could not load)",
                         font=("Courier New", 8),
                         bg=BG, fg=TEXT_MUTED).pack()
        except Exception:
            tk.Label(parent, text="(image could not load)",
                     font=("Courier New", 8),
                     bg=BG, fg=TEXT_MUTED).pack()

    def _splash_pulse(self):
        """Gently alternate the prompt text opacity to draw attention."""
        if not hasattr(self, "_splash_prompt"):
            return
        if self._current_stage != "splash":
            return
        self._splash_pulse_on = not self._splash_pulse_on
        fg = GOLD if self._splash_pulse_on else GOLD_DIM if "GOLD_DIM" in dir() else "#5a4a1e"
        try:
            self._splash_prompt.config(fg=fg)
        except tk.TclError:
            return
        self.root.after(800, self._splash_pulse)

    def _splash_proceed(self, event=None):
        """Dismiss splash and go to the home screen."""
        self._show_stage("home")

    # =========================================================================
    # HOME SCREEN
    # =========================================================================
    def _build_home(self):
        f = tk.Frame(self.container, bg=BG)
        self.stage_home = f

        center = tk.Frame(f, bg=BG)
        center.pack(expand=True)

        logo_f = tk.Frame(center, bg=BG)
        logo_f.pack(pady=(60, 6))
        lbl_ai = tk.Label(logo_f, text="AI", font=("Georgia", 52, "bold"), bg=BG, fg=GOLD)
        lbl_ai.pack(side=tk.LEFT)
        lbl_study = tk.Label(logo_f, text=" Study", font=("Georgia", 52, "italic"), bg=BG, fg=TEXT)
        lbl_study.pack(side=tk.LEFT)
        lbl_tool = tk.Label(logo_f, text=" Tool", font=("Georgia", 52), bg=BG, fg=TEXT_DIM)
        lbl_tool.pack(side=tk.LEFT)
        self._reg(lbl_ai,    font=("Georgia", 52, "bold"))
        self._reg(lbl_study, font=("Georgia", 52, "italic"))
        self._reg(lbl_tool,  font=("Georgia", 52))

        lbl_sub = tk.Label(center, text="POWERED BY GROQ  *  LLAMA 3.3 70B",
                 font=("Courier New", 8), bg=BG, fg=TEXT_MUTED)
        lbl_sub.pack(pady=(0, 48))
        self._reg(lbl_sub, font=("Courier New", 8))

        cards_row = tk.Frame(center, bg=BG)
        cards_row.pack()

        self._home_card(cards_row,
            icon="*", title="New Session",
            desc="Upload a PDF, summarize it,\nread and generate flashcards.",
            command=self._go_new_session, accent=GOLD).pack(side=tk.LEFT, padx=16)

        self._home_card(cards_row,
            icon="O", title="Resume Session",
            desc="Continue a previous session\nwith flashcards or quiz.",
            command=self._go_resume_session, accent=VIOLET).pack(side=tk.LEFT, padx=16)

    def _home_card(self, parent, icon, title, desc, command, accent):
        outer = tk.Frame(parent, bg=accent, padx=1, pady=1, cursor="hand2")
        inner = tk.Frame(outer, bg=SURFACE2, padx=36, pady=32, cursor="hand2")
        inner.pack()
        lbl_icon = tk.Label(inner, text=icon, font=("Georgia", 32), bg=SURFACE2, fg=accent)
        lbl_icon.pack()
        lbl_title = tk.Label(inner, text=title, font=("Georgia", 18, "bold"), bg=SURFACE2, fg=TEXT)
        lbl_title.pack(pady=(10, 6))
        lbl_desc = tk.Label(inner, text=desc, font=("Georgia", 10), bg=SURFACE2, fg=TEXT_DIM, justify="center")
        lbl_desc.pack()
        btn = self._make_btn(inner, f"-> {title.upper()}", command,
                       color=accent, text_color=BG, pady=8, padx=20,
                       font=("Courier New", 9, "bold"))
        btn.pack(pady=(18, 0))
        self._reg(lbl_icon,  font=("Georgia", 32))
        self._reg(lbl_title, font=("Georgia", 18, "bold"))
        self._reg(lbl_desc,  font=("Georgia", 10))
        self._reg(btn,       font=("Courier New", 9, "bold"))
        for w in [outer, inner] + list(inner.winfo_children()):
            w.bind("<Button-1>", lambda e, c=command: c())
        return outer

    # =========================================================================
    # NEW SESSION SCREEN
    # =========================================================================
    def _build_new_session(self):
        f = tk.Frame(self.container, bg=BG)
        self.stage_new_session = f

        self._back_bar(f, "NEW SESSION", self._go_home, GOLD)

        center = tk.Frame(f, bg=BG)
        center.pack(expand=True)

        tk.Label(center, text="Name Your Session",
                 font=("Georgia", 28, "italic"), bg=BG, fg=TEXT).pack(pady=(40, 8))
        tk.Label(center, text="A folder will be created at  Sessions/<n>",
                 font=FONT_SMALL, bg=BG, fg=TEXT_DIM).pack(pady=(0, 32))

        wrap = tk.Frame(center, bg=BORDER, padx=1, pady=1)
        wrap.pack()
        self.new_session_name = tk.StringVar()
        self._ns_entry = tk.Entry(wrap, textvariable=self.new_session_name,
                         font=("Georgia", 18), bg=SURFACE2, fg=GOLD,
                         insertbackground=GOLD, relief=tk.FLAT,
                         width=28, justify="center")
        self._ns_entry.pack(ipady=10, ipadx=10)
        self._ns_entry.bind("<Return>", lambda e: self._confirm_new_session())
        self._reg(self._ns_entry, font=("Georgia", 18))

        self.new_session_err = tk.Label(center, text="", font=FONT_SMALL, bg=BG, fg=RED)
        self.new_session_err.pack(pady=8)
        self._reg(self.new_session_err, font=("Courier New", 8))

        btn_ns = self._make_btn(center, "Create Session ->",
                       self._confirm_new_session,
                       pady=12, padx=36,
                       font=("Courier New", 11, "bold"))
        btn_ns.pack()
        self._reg(btn_ns, font=("Courier New", 11, "bold"))

    def _go_new_session(self):
        self.new_session_name.set("")
        self.new_session_err.config(text="")
        self._show_stage("new_session")
        self._ns_entry.focus()

    def _confirm_new_session(self):
        name = self.new_session_name.get().strip()
        if not name:
            self.new_session_err.config(text="Please enter a session name.")
            return
        safe_name = re.sub(r'[\\/:*?"<>|]', '_', name).strip()
        if not safe_name:
            self.new_session_err.config(text="Invalid name. Use letters and numbers.")
            return
        if os.path.exists(session_dir(safe_name)):
            self.new_session_err.config(
                text=f'Session "{safe_name}" already exists. Choose another name.')
            return
        ensure_session_dir(safe_name)
        self._set_session_paths(safe_name)
        self.new_session_err.config(text="")
        self.pdf_path = None
        self.upload_icon.config(text="^", fg=GOLD)
        self.upload_name.config(text="No file selected", fg=TEXT_DIM)
        self.upload_session_lbl.config(text=f"Session: {safe_name}")
        # Show PDF source choice before going to upload
        self._pdf_source_session_lbl.config(text=f"Session: {safe_name}")
        self._show_stage("pdf_source")

    # =========================================================================
    # RESUME SESSION — FOLDER PICKER
    # =========================================================================
    def _build_resume_session(self):
        f = tk.Frame(self.container, bg=BG)
        self.stage_resume_session = f

        self._back_bar(f, "RESUME SESSION", self._go_home, VIOLET)

        lbl_rs_h = tk.Label(f, text="Choose a Session",
                 font=("Georgia", 28, "italic"), bg=BG, fg=TEXT)
        lbl_rs_h.pack(pady=(28, 4))
        lbl_rs_s = tk.Label(f, text="Select a folder from your saved sessions",
                 font=FONT_SMALL, bg=BG, fg=TEXT_DIM)
        lbl_rs_s.pack(pady=(0, 16))
        self._reg(lbl_rs_h, font=("Georgia", 28, "italic"))
        self._reg(lbl_rs_s, font=("Courier New", 8))

        list_outer = tk.Frame(f, bg=BG)
        list_outer.pack(fill=tk.BOTH, expand=True, padx=80, pady=(0, 20))
        self.resume_list_frame = tk.Frame(list_outer, bg=BG)
        self.resume_list_frame.pack(fill=tk.BOTH, expand=True)

        self.resume_err = tk.Label(f, text="", font=FONT_SMALL, bg=BG, fg=RED)
        self.resume_err.pack()

    def _go_resume_session(self):
        self._populate_session_list()
        self._show_stage("resume_session")

    def _populate_session_list(self):
        for w in self.resume_list_frame.winfo_children():
            w.destroy()

        sessions = list_sessions()
        if not sessions:
            tk.Label(self.resume_list_frame,
                     text="No saved sessions found.\nStart a new session first.",
                     font=("Georgia", 13, "italic"), bg=BG, fg=TEXT_DIM,
                     justify="center").pack(expand=True, pady=60)
            return

        canvas = tk.Canvas(self.resume_list_frame, bg=BG, bd=0, highlightthickness=0)
        scroll = tk.Scrollbar(self.resume_list_frame, orient="vertical",
                              command=canvas.yview, bg=SURFACE2, troughcolor=BG)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        canvas.configure(yscrollcommand=scroll.set)

        inner = tk.Frame(canvas, bg=BG)
        cw = canvas.create_window((0, 0), window=inner, anchor="nw")

        def _on_cfg(e):
            canvas.configure(scrollregion=canvas.bbox("all"))
        def _on_canvas_resize(e):
            canvas.itemconfig(cw, width=e.width)

        inner.bind("<Configure>", _on_cfg)
        canvas.bind("<Configure>", _on_canvas_resize)

        for name in sessions:
            self._session_row(inner, name).pack(fill=tk.X, pady=4)

        # Re-snapshot so newly created widgets scale correctly
        self.root.after(50, self._snapshot_tree, inner)

    def _session_row(self, parent, name):
        sdir  = session_dir(name)
        q_count = len(load_json_safe(os.path.join(sdir, "qa_output.json")))
        c_count = len(load_json_safe(os.path.join(sdir, "comfortable.json")))
        u_count = len(load_json_safe(os.path.join(sdir, "uncomfortable.json")))

        row = tk.Frame(parent, bg=SURFACE2, pady=0,
                       highlightthickness=1, highlightbackground=BORDER, cursor="hand2")

        left = tk.Frame(row, bg=SURFACE2)
        left.pack(side=tk.LEFT, padx=16, pady=14, fill=tk.X, expand=True)
        lbl_name = tk.Label(left, text=name, font=("Georgia", 14, "bold"),
                 bg=SURFACE2, fg=TEXT, anchor="w")
        lbl_name.pack(anchor="w")
        meta = f"Questions: {q_count}     Comfortable: {c_count}     Uncomfortable: {u_count}"
        lbl_meta = tk.Label(left, text=meta, font=FONT_SMALL,
                 bg=SURFACE2, fg=TEXT_DIM, anchor="w")
        lbl_meta.pack(anchor="w", pady=(3, 0))
        self._reg(lbl_name, font=("Georgia", 14, "bold"))
        self._reg(lbl_meta, font=("Courier New", 8))

        right = tk.Frame(row, bg=SURFACE2)
        right.pack(side=tk.RIGHT, padx=16)
        btn_sel = self._make_btn(right, "Select ->",
                       lambda n=name: self._select_resume_session(n),
                       color=VIOLET, text_color=BG,
                       pady=7, padx=16, font=("Courier New", 9, "bold"))
        btn_sel.pack()
        self._reg(btn_sel, font=("Courier New", 9, "bold"))

        def on_enter(e): row.config(highlightbackground=VIOLET)
        def on_leave(e): row.config(highlightbackground=BORDER)
        row.bind("<Enter>", on_enter)
        row.bind("<Leave>", on_leave)
        return row

    def _select_resume_session(self, name):
        self._set_session_paths(name)
        self._build_resume_mode_content()
        self._show_stage("resume_mode")

    # =========================================================================
    # RESUME MODE — FLASHCARDS OR QUIZ?
    # =========================================================================
    def _build_resume_mode(self):
        f = tk.Frame(self.container, bg=BG)
        self.stage_resume_mode = f

    def _build_resume_mode_content(self):
        f = self.stage_resume_mode
        for w in f.winfo_children():
            w.destroy()

        self._back_bar(f, f"SESSION: {self.session_name}", self._go_resume_session, GOLD)

        center = tk.Frame(f, bg=BG)
        center.pack(expand=True)

        lbl_rm_h = tk.Label(center, text="What would you like to do?",
                 font=("Georgia", 28, "italic"), bg=BG, fg=TEXT)
        lbl_rm_h.pack(pady=(40, 8))
        lbl_rm_s = tk.Label(center, text=f'Resuming: "{self.session_name}"',
                 font=FONT_SMALL, bg=BG, fg=TEXT_DIM)
        lbl_rm_s.pack(pady=(0, 40))
        self._reg(lbl_rm_h, font=("Georgia", 28, "italic"))
        self._reg(lbl_rm_s, font=("Courier New", 8))

        has_questions = bool(load_json_safe(self.QUESTIONS_FILE))
        has_ratings   = (bool(load_json_safe(self.COMFORTABLE_FILE))
                         or bool(load_json_safe(self.UNCOMFORTABLE_FILE)))

        cards_row = tk.Frame(center, bg=BG)
        cards_row.pack()

        self._mode_card(cards_row,
            icon="[]",
            title="Flashcards",
            desc="Review all questions\nand rate your comfort.",
            command=self._launch_resume_flashcards,
            accent=GOLD, enabled=has_questions).pack(side=tk.LEFT, padx=16)

        self._mode_card(cards_row,
            icon="?",
            title="Quiz",
            desc="Test yourself with\nAI-graded answers.",
            command=self._launch_resume_quiz,
            accent=TEAL, enabled=has_ratings).pack(side=tk.LEFT, padx=16)

        if not has_questions:
            tk.Label(center, text="No questions found in this session yet.",
                     font=FONT_SMALL, bg=BG, fg=RED).pack(pady=(20, 0))

        # Re-snapshot dynamically rebuilt frame so scaling still works
        self.root.after(50, self._snapshot_tree, f)

    def _mode_card(self, parent, icon, title, desc, command, accent, enabled=True):
        dim  = TEXT_MUTED if not enabled else accent
        bgc  = SURFACE2 if enabled else SURFACE

        outer = tk.Frame(parent, bg=dim, padx=1, pady=1,
                         cursor="hand2" if enabled else "arrow")
        inner = tk.Frame(outer, bg=bgc, padx=36, pady=32)
        inner.pack()
        lbl_mc_icon = tk.Label(inner, text=icon, font=("Georgia", 32), bg=bgc, fg=dim)
        lbl_mc_icon.pack()
        lbl_mc_title = tk.Label(inner, text=title, font=("Georgia", 18, "bold"),
                 bg=bgc, fg=TEXT if enabled else TEXT_DIM)
        lbl_mc_title.pack(pady=(10, 6))
        lbl_mc_desc = tk.Label(inner, text=desc, font=("Georgia", 10),
                 bg=bgc, fg=TEXT_DIM, justify="center")
        lbl_mc_desc.pack()
        self._reg(lbl_mc_icon,  font=("Georgia", 32))
        self._reg(lbl_mc_title, font=("Georgia", 18, "bold"))
        self._reg(lbl_mc_desc,  font=("Georgia", 10))

        if enabled:
            btn_mc = self._make_btn(inner, f"-> {title.upper()}", command,
                           color=accent, text_color=BG,
                           pady=8, padx=20,
                           font=("Courier New", 9, "bold"))
            btn_mc.pack(pady=(18, 0))
            self._reg(btn_mc, font=("Courier New", 9, "bold"))
            for w in [outer, inner] + list(inner.winfo_children()):
                w.bind("<Button-1>", lambda e, c=command: c())
        else:
            lbl_na = tk.Label(inner, text="NOT AVAILABLE", font=("Courier New", 8),
                     bg=bgc, fg=TEXT_MUTED)
            lbl_na.pack(pady=(18, 0))
            self._reg(lbl_na, font=("Courier New", 8))
        return outer

    def _launch_resume_flashcards(self):
        all_data = load_json_safe(self.QUESTIONS_FILE)
        if not all_data:
            messagebox.showinfo("No Questions", "No questions found in this session.")
            return
        self.fc_comfortable   = parse_cards(load_json_safe(self.COMFORTABLE_FILE))
        self.fc_uncomfortable = parse_cards(load_json_safe(self.UNCOMFORTABLE_FILE))
        self.fc_cards   = parse_cards(all_data)
        self.fc_index   = 0
        self.fc_flipped = False
        self._flip_animating = False
        self._fc_from_reader = False
        self._show_stage("flashcards")
        self.root.after(100, self._fc_update)

    def _launch_resume_quiz(self):
        self._launch_quiz()

    # =========================================================================
    # PDF SOURCE CHOICE  (upload own PDF  vs  auto-find)
    # =========================================================================
    def _build_pdf_source(self):
        f = tk.Frame(self.container, bg=BG)
        self.stage_pdf_source = f

        top = tk.Frame(f, bg=SURFACE, pady=12)
        top.pack(fill=tk.X)
        self._make_btn(top, "<- Back", self._go_new_session,
                       color=SURFACE2, text_color=TEXT_DIM,
                       pady=5, padx=14, font=("Courier New", 9)).pack(side=tk.LEFT, padx=16)
        self._pdf_source_session_lbl = tk.Label(top, text="", font=FONT_SMALL,
                                                 bg=SURFACE, fg=GOLD)
        self._pdf_source_session_lbl.pack(side=tk.LEFT, padx=8)
        tk.Frame(f, bg=BORDER, height=1).pack(fill=tk.X)

        center = tk.Frame(f, bg=BG)
        center.pack(expand=True)

        lbl_h = tk.Label(center, text="Add a PDF",
                         font=("Georgia", 28, "italic"), bg=BG, fg=TEXT)
        lbl_h.pack(pady=(40, 6))
        lbl_s = tk.Label(center,
                         text="Upload your own file, or let the AI find a reliable source for you.",
                         font=FONT_SMALL, bg=BG, fg=TEXT_DIM)
        lbl_s.pack(pady=(0, 36))

        cards_row = tk.Frame(center, bg=BG)
        cards_row.pack()

        self._source_card(cards_row,
            icon="^",
            title="Upload PDF",
            desc="Choose a PDF file\nfrom your computer.",
            command=lambda: self._show_stage("upload"),
            accent=GOLD).pack(side=tk.LEFT, padx=16)

        self._source_card(cards_row,
            icon="*",
            title="Find PDF Automatically",
            desc="Enter a topic and the AI\nwill find & download a PDF.",
            command=self._go_pdf_finder,
            accent=TEAL).pack(side=tk.LEFT, padx=16)

    def _source_card(self, parent, icon, title, desc, command, accent):
        outer = tk.Frame(parent, bg=accent, padx=1, pady=1, cursor="hand2")
        inner = tk.Frame(outer, bg=SURFACE2, padx=36, pady=32, cursor="hand2")
        inner.pack()
        lbl_icon  = tk.Label(inner, text=icon,  font=("Georgia", 32),       bg=SURFACE2, fg=accent)
        lbl_icon.pack()
        lbl_title = tk.Label(inner, text=title, font=("Georgia", 18, "bold"), bg=SURFACE2, fg=TEXT)
        lbl_title.pack(pady=(10, 6))
        lbl_desc  = tk.Label(inner, text=desc,  font=("Georgia", 10),        bg=SURFACE2, fg=TEXT_DIM,
                              justify="center")
        lbl_desc.pack()
        btn = self._make_btn(inner, f"-> {title.upper()}", command,
                             color=accent, text_color=BG, pady=8, padx=16,
                             font=("Courier New", 9, "bold"))
        btn.pack(pady=(18, 0))
        for w in [outer, inner] + list(inner.winfo_children()):
            w.bind("<Button-1>", lambda e, c=command: c())
        return outer

    # =========================================================================
    # PDF AUTO-FINDER  (search query + live progress log)
    # =========================================================================
    def _build_pdf_finder(self):
        f = tk.Frame(self.container, bg=BG)
        self.stage_pdf_finder = f

        top = tk.Frame(f, bg=SURFACE, pady=12)
        top.pack(fill=tk.X)
        self._make_btn(top, "<- Back", lambda: self._show_stage("pdf_source"),
                       color=SURFACE2, text_color=TEXT_DIM,
                       pady=5, padx=14, font=("Courier New", 9)).pack(side=tk.LEFT, padx=16)
        self._pdf_finder_session_lbl = tk.Label(top, text="", font=FONT_SMALL,
                                                 bg=SURFACE, fg=GOLD)
        self._pdf_finder_session_lbl.pack(side=tk.LEFT, padx=8)
        tk.Frame(f, bg=BORDER, height=1).pack(fill=tk.X)

        center = tk.Frame(f, bg=BG)
        center.pack(expand=True, fill=tk.BOTH, padx=60, pady=20)

        lbl_h = tk.Label(center, text="Find a Reliable PDF",
                         font=("Georgia", 28, "italic"), bg=BG, fg=TEXT)
        lbl_h.pack(pady=(20, 4))
        lbl_s = tk.Label(center,
                         text="Enter a topic and the AI will search, rank, and download the best PDF.",
                         font=FONT_SMALL, bg=BG, fg=TEXT_DIM)
        lbl_s.pack(pady=(0, 24))

        # ── Search input ──────────────────────────────────────────────────────
        wrap = tk.Frame(center, bg=BORDER, padx=1, pady=1)
        wrap.pack()
        self._finder_query = tk.StringVar()
        self._finder_entry = tk.Entry(wrap, textvariable=self._finder_query,
                                       font=("Georgia", 16), bg=SURFACE2, fg=TEAL,
                                       insertbackground=TEAL, relief=tk.FLAT,
                                       width=44, justify="center")
        self._finder_entry.pack(ipady=10, ipadx=10)
        self._finder_entry.bind("<Return>", lambda e: self._start_pdf_finder())

        self._finder_err = tk.Label(center, text="", font=FONT_SMALL, bg=BG, fg=RED)
        self._finder_err.pack(pady=4)

        self._finder_search_btn = self._make_btn(center, "Search & Download ->",
                                                  self._start_pdf_finder,
                                                  color=TEAL, text_color=BG,
                                                  pady=11, padx=32,
                                                  font=("Courier New", 11, "bold"))
        self._finder_search_btn.pack(pady=(0, 20))

        # ── Progress log (hidden until search starts) ─────────────────────────
        log_outer = tk.Frame(center, bg=SURFACE, highlightthickness=1,
                              highlightbackground=BORDER2)
        log_outer.pack(fill=tk.X, pady=(4, 0))
        self._finder_log_var = tk.StringVar(value="")
        self._finder_log_lbl = tk.Label(log_outer, textvariable=self._finder_log_var,
                                         font=FONT_MONO, bg=SURFACE, fg=TEAL,
                                         wraplength=640, justify="left",
                                         anchor="w", padx=16, pady=12)
        self._finder_log_lbl.pack(fill=tk.X)

        # Progress bar
        bar_wrap = tk.Frame(center, bg=BORDER, height=2)
        bar_wrap.pack(fill=tk.X, pady=(6, 0))
        bar_wrap.pack_propagate(False)
        self._finder_bar = tk.Frame(bar_wrap, bg=TEAL, height=2)
        self._finder_bar.place(x=0, y=0, relheight=1, relwidth=0)

        # Source attribution — shown after a successful download
        self._finder_source_lbl = tk.Label(
            center, text="", font=("Courier New", 9),
            bg=BG, fg=TEAL, justify="left", anchor="w",
            wraplength=640, padx=4, pady=6,
        )
        self._finder_source_lbl.pack(fill=tk.X, pady=(8, 0))

    def _go_pdf_finder(self):
        self._pdf_finder_session_lbl.config(text=f"Session: {self.session_name}")
        self._finder_query.set("")
        self._finder_err.config(text="")
        self._finder_log_var.set("")
        self._finder_source_lbl.config(text="")
        self._finder_bar.place(relwidth=0)
        self._finder_search_btn.config(state="normal")
        self._finder_entry.config(state="normal")
        self._show_stage("pdf_finder")
        self._finder_entry.focus()

    def _start_pdf_finder(self):
        query = self._finder_query.get().strip()
        if not query:
            self._finder_err.config(text="Please enter a topic to search for.")
            return
        self._finder_err.config(text="")
        self._finder_search_btn.config(state="disabled")
        self._finder_entry.config(state="disabled")
        self._finder_log_var.set("Starting search...")
        self._finder_bar.place(relwidth=0.05)

        session_folder = session_dir(self.session_name)
        threading.Thread(
            target=self._run_pdf_finder,
            args=(query, session_folder),
            daemon=True,
        ).start()

    def _run_pdf_finder(self, query, output_dir):
        _step = [0]

        def progress(msg):
            _step[0] = min(_step[0] + 1, 9)
            frac = 0.05 + (_step[0] / 10) * 0.90
            self.root.after(0, lambda m=msg, fr=frac: (
                self._finder_log_var.set(f"  {m}"),
                self._finder_bar.place(relwidth=fr),
            ))

        try:
            pdf_path, source_url, source_type = find_and_download_pdf(
                query, output_dir, progress_cb=progress)
        except Exception as ex:
            pdf_path = source_url = source_type = None
            self.root.after(0, lambda: self._finder_log_var.set(
                f"  Error: {ex}"))

        self.root.after(0, lambda: self._pdf_finder_done(pdf_path, source_url, source_type))

    def _pdf_finder_done(self, pdf_path, source_url, source_type):
        self._finder_bar.place(relwidth=1.0)

        if not pdf_path or not os.path.isfile(pdf_path):
            self._finder_log_var.set(
                "  Could not download a PDF. Try a different query or upload your own.")
            self._finder_search_btn.config(state="normal")
            self._finder_entry.config(state="normal")
            return

        # Derive a clean domain label for display
        try:
            from urllib.parse import urlparse
            domain = urlparse(source_url).netloc.lstrip("www.") if source_url else "unknown"
        except Exception:
            domain = "unknown"

        # Pre-load into the upload stage so the normal flow continues
        self.pdf_path = pdf_path
        self.upload_icon.config(text="OK", fg=GREEN)
        self.upload_name.config(text=os.path.basename(pdf_path), fg=GOLD)
        self.upload_session_lbl.config(text=f"Session: {self.session_name}")

        # Show source info in the log and in a dedicated label below the bar
        type_label = source_type.capitalize() if source_type else "Academic"
        self._finder_log_var.set(
            f"  Downloaded: {os.path.basename(pdf_path)}\n"
            f"  Proceeding to session setup..."
        )
        self._finder_source_lbl.config(
            text=f"  Source  [{type_label}]  {domain}\n  {source_url or ''}",
            fg=TEAL,
        )

        # Brief pause so the user can read the source, then go to upload
        self.root.after(2200, lambda: self._show_stage("upload"))

    # =========================================================================
    # STAGE 1: UPLOAD (new session only)
    # =========================================================================
    def _build_upload(self):
        f = tk.Frame(self.container, bg=BG)
        self.stage_upload = f

        top = tk.Frame(f, bg=SURFACE, pady=12)
        top.pack(fill=tk.X)
        btn_back_up = self._make_btn(top, "<- Back", self._go_home,
                       color=SURFACE2, text_color=TEXT_DIM,
                       pady=5, padx=14, font=("Courier New", 9))
        btn_back_up.pack(side=tk.LEFT, padx=16)
        self._reg(btn_back_up, font=("Courier New", 9))
        self.upload_session_lbl = tk.Label(top, text="", font=FONT_SMALL, bg=SURFACE, fg=GOLD)
        self.upload_session_lbl.pack(side=tk.LEFT, padx=8)
        self._reg(self.upload_session_lbl, font=("Courier New", 8))
        tk.Frame(f, bg=BORDER, height=1).pack(fill=tk.X)

        center = tk.Frame(f, bg=BG)
        center.pack(expand=True, fill=tk.BOTH, padx=60, pady=20)

        lbl_up_h = tk.Label(center, text="Upload Document",
                 font=("Georgia", 28, "italic"), bg=BG, fg=TEXT)
        lbl_up_h.pack(pady=(30, 4))
        lbl_up_s = tk.Label(center, text="Select a PDF to begin your study session",
                 font=FONT_SMALL, bg=BG, fg=TEXT_DIM)
        lbl_up_s.pack(pady=(0, 28))
        self._reg(lbl_up_h, font=("Georgia", 28, "italic"))
        self._reg(lbl_up_s, font=("Courier New", 8))

        zw = tk.Frame(center, bg=BORDER, padx=1, pady=1)
        zw.pack()
        zone = tk.Frame(zw, bg=SURFACE, cursor="hand2", padx=60, pady=28)
        zone.pack()
        self.upload_icon = tk.Label(zone, text="^", font=("Georgia", 36), bg=SURFACE, fg=GOLD)
        self.upload_icon.pack()
        self._reg(self.upload_icon, font=("Georgia", 36))
        lbl_click = tk.Label(zone, text="Click to select PDF", font=("Georgia", 13),
                 bg=SURFACE, fg=TEXT)
        lbl_click.pack(pady=(8, 4))
        self._reg(lbl_click, font=("Georgia", 13))
        self.upload_name = tk.Label(zone, text="No file selected", font=FONT_SMALL, bg=SURFACE, fg=TEXT_DIM)
        self.upload_name.pack()
        self._reg(self.upload_name, font=("Courier New", 8))
        for w in [zone, self.upload_icon, self.upload_name]:
            w.bind("<Button-1>", lambda e: self._pick_pdf())

        pct_frame = tk.Frame(center, bg=BG)
        pct_frame.pack(pady=20)
        lbl_pct1 = tk.Label(pct_frame, text="SUMMARY LENGTH", font=FONT_SMALL, bg=BG, fg=TEXT_DIM)
        lbl_pct1.pack(side=tk.LEFT, padx=(0, 12))
        self._reg(lbl_pct1, font=("Courier New", 8))
        self.pct_var = tk.StringVar(value="20")
        pct_entry = tk.Entry(pct_frame, textvariable=self.pct_var,
                 font=("Georgia", 14), bg=SURFACE2, fg=GOLD,
                 insertbackground=GOLD, relief=tk.FLAT, width=5, justify="center")
        pct_entry.pack(side=tk.LEFT)
        self._reg(pct_entry, font=("Georgia", 14))
        lbl_pct2 = tk.Label(pct_frame, text="% OF ORIGINAL", font=FONT_SMALL, bg=BG, fg=TEXT_DIM)
        lbl_pct2.pack(side=tk.LEFT, padx=(8, 0))
        self._reg(lbl_pct2, font=("Courier New", 8))

        self.upload_err = tk.Label(center, text="", font=FONT_SMALL, bg=BG, fg=RED)
        self.upload_err.pack(pady=4)
        self._reg(self.upload_err, font=("Courier New", 8))

        btn_begin = self._make_btn(center, "Begin Study Session ->",
                       self._start_summarization, pady=12, padx=36,
                       font=("Courier New", 11, "bold"))
        btn_begin.pack()
        self._reg(btn_begin, font=("Courier New", 11, "bold"))

    def _pick_pdf(self):
        path = filedialog.askopenfilename(
            title="Select PDF",
            filetypes=[("PDF files", "*.pdf"), ("All files", "*.*")]
        )
        if path:
            self.pdf_path = path
            self.upload_name.config(text=os.path.basename(path), fg=GOLD)
            self.upload_icon.config(text="OK", fg=GREEN)

    def _start_summarization(self):
        if not self.pdf_path:
            self.upload_err.config(text="Please select a PDF file first.")
            return
        try:
            pct = int(self.pct_var.get())
            if not (1 <= pct <= 100):
                raise ValueError
        except ValueError:
            self.upload_err.config(text="Please enter a valid percentage (1-100).")
            return
        self._pct = pct
        self._show_stage("summarizing")
        threading.Thread(target=self._run_summarization, daemon=True).start()

    # =========================================================================
    # STAGE 2: SUMMARIZING
    # =========================================================================
    def _build_summarizing(self):
        f = tk.Frame(self.container, bg=BG)
        self.stage_summarizing = f

        hdr = tk.Frame(f, bg=SURFACE, pady=16)
        hdr.pack(fill=tk.X)
        self.sum_session_lbl = tk.Label(hdr, text="", font=FONT_SMALL, bg=SURFACE, fg=GOLD)
        self.sum_session_lbl.pack(side=tk.LEFT, padx=32)
        self._reg(self.sum_session_lbl, font=("Courier New", 8))
        lbl_sum_h = tk.Label(hdr, text="Summarizing Document",
                 font=("Georgia", 16, "bold"), bg=SURFACE, fg=TEXT)
        lbl_sum_h.pack(side=tk.LEFT)
        self._reg(lbl_sum_h, font=("Georgia", 16, "bold"))
        tk.Frame(f, bg=BORDER, height=1).pack(fill=tk.X)

        center = tk.Frame(f, bg=BG)
        center.pack(expand=True)

        lbl_sum_icon = tk.Label(center, text="O", font=("Georgia", 48), bg=BG, fg=GOLD)
        lbl_sum_icon.pack(pady=(50, 12))
        self._reg(lbl_sum_icon, font=("Georgia", 48))
        lbl_sum_proc = tk.Label(center, text="Processing your document...",
                 font=("Georgia", 18, "italic"), bg=BG, fg=TEXT)
        lbl_sum_proc.pack()
        self._reg(lbl_sum_proc, font=("Georgia", 18, "italic"))

        self.sum_log_var = tk.StringVar(value="Starting...")
        lbl_sum_log = tk.Label(center, textvariable=self.sum_log_var, font=FONT_MONO,
                 bg=BG, fg=TEXT_DIM, wraplength=500, justify="center")
        lbl_sum_log.pack(pady=14)
        self._reg(lbl_sum_log, font=("Courier New", 11), wraplength=500)

        bar_wrap = tk.Frame(center, bg=BORDER, height=2, width=440)
        bar_wrap.pack()
        bar_wrap.pack_propagate(False)
        self._sum_bar = tk.Frame(bar_wrap, bg=GOLD, height=2)
        self._sum_bar.place(x=0, y=0, relheight=1, relwidth=0)

    def _run_summarization(self):
        self.root.after(0, lambda: self.sum_session_lbl.config(
            text=f"Session: {self.session_name}"))
        steps = []

        def log(msg):
            steps.append(msg)
            self.root.after(0, lambda m=msg: self.sum_log_var.set(m))
            frac = min(len(steps) / 12, 0.95)
            self.root.after(0, lambda fr=frac: self._sum_bar.place(relwidth=fr))

        try:
            summarize_pdf(self.pdf_path, self._pct, self.SUMMARY_FILE, progress_cb=log)
            with open(self.SUMMARY_FILE, "r", encoding="utf-8") as fh:
                self.summary_text = fh.read()
            self.root.after(0, lambda: self._sum_bar.place(relwidth=1.0))
            self.root.after(400, self._enter_reader)
        except Exception as ex:
            self.root.after(0, lambda: messagebox.showerror("Error", str(ex)))
            self.root.after(0, lambda: self._show_stage("upload"))

    # =========================================================================
    # STAGE 3: DOCUMENT READER
    # =========================================================================
    def _build_reader(self):
        f = tk.Frame(self.container, bg=BG)
        self.stage_reader = f

        self._make_header(f, 2, "Study Reader",
                          "Read the summary  *  Highlight what you've covered")

        ctrl = tk.Frame(f, bg=SURFACE2, pady=10)
        ctrl.pack(fill=tk.X)
        ctrl_inner = tk.Frame(ctrl, bg=SURFACE2)
        ctrl_inner.pack(fill=tk.X, padx=32)

        self.reader_status = tk.Label(ctrl_inner, text="", font=FONT_SMALL,
                                       bg=SURFACE2, fg=TEXT_DIM)
        self.reader_status.pack(side=tk.LEFT)
        self._reg(self.reader_status, font=("Courier New", 8))

        self.reader_timer_lbl = tk.Label(ctrl_inner, text="",
                                          font=("Courier New", 9, "bold"),
                                          bg=SURFACE2, fg=GOLD)
        self.reader_timer_lbl.pack(side=tk.RIGHT, padx=(8, 0))
        self._reg(self.reader_timer_lbl, font=("Courier New", 9, "bold"))

        btn_conclude = self._make_btn(ctrl_inner, "X  Conclude Session",
                       self._conclude_session,
                       color=RED_DIM, text_color=RED,
                       pady=5, padx=14,
                       font=("Courier New", 9, "bold"))
        btn_conclude.pack(side=tk.RIGHT, padx=8)
        self._reg(btn_conclude, font=("Courier New", 9, "bold"))

        tk.Frame(f, bg=BORDER, height=1).pack(fill=tk.X)

        txt_frame = tk.Frame(f, bg=BG)
        txt_frame.pack(fill=tk.BOTH, expand=True, padx=40, pady=20)

        scroll = tk.Scrollbar(txt_frame, bg=SURFACE, troughcolor=BG,
                              relief=tk.FLAT, bd=0)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)

        self._reader_body_font = tkfont.Font(family="Georgia", size=13)
        self.reader_text = tk.Text(
            txt_frame,
            yscrollcommand=scroll.set,
            bg=BG, fg=TEXT,
            insertbackground=TEXT,
            selectbackground=HIGHLIGHT_COLOR,
            selectforeground=HIGHLIGHT_FG,
            font=self._reader_body_font,
            wrap=tk.WORD,
            padx=28, pady=20,
            relief=tk.FLAT,
            state=tk.DISABLED,
            cursor="arrow",
            spacing2=5,
        )
        self.reader_text.pack(fill=tk.BOTH, expand=True)
        self._reg(self.reader_text, font=("Georgia", 13))
        scroll.config(command=self.reader_text.yview)
        self.reader_text.tag_configure(HIGHLIGHT_TAG,
                                        background=HIGHLIGHT_COLOR,
                                        foreground=HIGHLIGHT_FG)

    def _enter_reader(self):
        self.reader_text.config(state=tk.NORMAL)
        self.reader_text.delete("1.0", tk.END)
        self.reader_text.insert(tk.END, self.summary_text)
        self.reader_text.config(state=tk.DISABLED)
        fname = os.path.basename(self.pdf_path) if self.pdf_path else ""
        self.reader_status.config(text=f"Session: {self.session_name}  *  {fname}")
        self._show_stage("reader")
        self._reader_start_timer()

    def _reader_start_timer(self):
        if self.timer_id:
            self.root.after_cancel(self.timer_id)
        self.session_active = True
        self._remaining_ms  = 60_000
        self._reader_tick()

    def _reader_tick(self):
        if not self.session_active:
            return
        secs = self._remaining_ms // 1000
        m, s = divmod(secs, 60)
        self.reader_timer_lbl.config(text=f"  Next highlight in {m:02d}:{s:02d}")
        if self._remaining_ms <= 0:
            self._reader_prompt_highlight()
            return
        self._remaining_ms -= 1000
        self.timer_id = self.root.after(1000, self._reader_tick)

    def _reader_prompt_highlight(self):
        self.reader_timer_lbl.config(text="  Time to highlight!")
        self.reader_text.config(state=tk.NORMAL, cursor="ibeam")
        overlay = tk.Frame(self.stage_reader, bg=GOLD, pady=10)
        overlay.pack(fill=tk.X, side=tk.BOTTOM)
        self.reader_overlay = overlay
        tk.Label(overlay,
                 text="  Highlight the text you have just read, then click  Save Highlight",
                 bg=GOLD, fg=BG,
                 font=("Georgia", 11, "bold"), padx=16).pack(side=tk.LEFT)
        self._make_btn(overlay, "Save Highlight ->",
                       self._reader_save_highlight,
                       color=BG, text_color=GOLD,
                       pady=5, padx=16,
                       font=("Courier New", 10, "bold")).pack(side=tk.RIGHT, padx=16)

    def _reader_save_highlight(self):
        try:
            selected = self.reader_text.get(tk.SEL_FIRST, tk.SEL_LAST)
        except tk.TclError:
            messagebox.showwarning("No Selection",
                                   "Please select the text you have read before saving.")
            return
        if not selected.strip():
            messagebox.showwarning("Empty Selection", "Selection is empty.")
            return

        with open(self.HIGHLIGHTS_FILE, "a", encoding="utf-8") as lf:
            lf.write(selected.strip() + "\n")

        try:
            start = self.reader_text.index(tk.SEL_FIRST)
            end   = self.reader_text.index(tk.SEL_LAST)
            self.reader_text.tag_add(HIGHLIGHT_TAG, start, end)
        except tk.TclError:
            pass

        self.reader_text.config(state=tk.DISABLED, cursor="arrow")

        if self.reader_overlay:
            self.reader_overlay.destroy()
            self.reader_overlay = None

        self.reader_status.config(text="  Generating questions from highlight...")
        self.reader_timer_lbl.config(text="")
        self.session_active = False

        threading.Thread(target=self._process_highlight,
                         args=(selected.strip(),), daemon=True).start()

    def _process_highlight(self, highlight_text):
        try:
            count = append_qa_from_highlight(highlight_text, self.QUESTIONS_FILE)
            self.root.after(0, lambda: self._launch_flashcards_for_new(count))
        except Exception as ex:
            self.root.after(0, lambda: messagebox.showerror("QA Error", str(ex)))
            self.root.after(0, self._resume_reader)

    def _resume_reader(self):
        fname = os.path.basename(self.pdf_path) if self.pdf_path else ""
        self.reader_status.config(text=f"Session: {self.session_name}  *  {fname}")
        self._reader_start_timer()

    def _conclude_session(self):
        self.session_active = False
        if self.timer_id:
            self.root.after_cancel(self.timer_id)
        if self.reader_overlay:
            self.reader_overlay.destroy()
            self.reader_overlay = None
        self._launch_quiz()

    # =========================================================================
    # STAGE 4: FLASHCARDS
    # =========================================================================
    def _build_flashcards(self):
        f = tk.Frame(self.container, bg=BG)
        self.stage_flashcards = f

        self._make_header(f, 3, "Flashcards",
                          "Rate your comfort  *  Left = Comfortable   Right = Uncomfortable")

        fc_top = tk.Frame(f, bg=BG, pady=8)
        fc_top.pack(fill=tk.X, padx=32)
        self.fc_session_lbl = tk.Label(fc_top, text="", font=FONT_SMALL, bg=BG, fg=GOLD)
        self.fc_session_lbl.pack(side=tk.LEFT)
        self.fc_progress_lbl = tk.Label(fc_top, text="", font=FONT_SMALL, bg=BG, fg=TEXT_DIM)
        self.fc_progress_lbl.pack(side=tk.RIGHT)

        bar_wrap = tk.Frame(f, bg=BORDER, height=2)
        bar_wrap.pack(fill=tk.X, padx=32)
        bar_wrap.pack_propagate(False)
        self.fc_bar = tk.Frame(bar_wrap, bg=GOLD, height=2)
        self.fc_bar.place(x=0, y=0, relheight=1, relwidth=0)

        card_area = tk.Frame(f, bg=BG)
        card_area.pack(fill=tk.BOTH, expand=True, padx=16, pady=12)

        # Comfortable
        com_f = tk.Frame(card_area, bg=GREEN_DIM, cursor="hand2",
                         highlightthickness=1, highlightbackground=GREEN)
        com_f.pack(side=tk.LEFT, padx=8, pady=8)
        tk.Label(com_f, text="OK", font=("Courier New", 18, "bold"),
                 bg=GREEN_DIM, fg=GREEN).pack(pady=(16, 4), padx=16)
        tk.Label(com_f, text="COMFORTABLE", font=FONT_BTN,
                 bg=GREEN_DIM, fg=GREEN).pack(pady=(0, 16), padx=12)
        com_f.bind("<Button-1>", lambda e: self._fc_mark("comfortable"))
        for ch in com_f.winfo_children():
            ch.bind("<Button-1>", lambda e: self._fc_mark("comfortable"))

        # Canvas
        self.fc_canvas = tk.Canvas(card_area, bg=BG, bd=0,
                                    highlightthickness=0, cursor="hand2")
        self.fc_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=12)
        self.fc_canvas.bind("<Button-1>", lambda e: self._fc_flip())
        self.fc_canvas.bind("<Configure>", lambda e: self._fc_draw())

        # Uncomfortable
        unc_f = tk.Frame(card_area, bg=RED_DIM, cursor="hand2",
                         highlightthickness=1, highlightbackground=RED)
        unc_f.pack(side=tk.RIGHT, padx=8, pady=8)
        tk.Label(unc_f, text="X", font=("Courier New", 18, "bold"),
                 bg=RED_DIM, fg=RED).pack(pady=(16, 4), padx=16)
        tk.Label(unc_f, text="UNCOMFORTABLE", font=FONT_BTN,
                 bg=RED_DIM, fg=RED).pack(pady=(0, 16), padx=12)
        unc_f.bind("<Button-1>", lambda e: self._fc_mark("uncomfortable"))
        for ch in unc_f.winfo_children():
            ch.bind("<Button-1>", lambda e: self._fc_mark("uncomfortable"))

        # Footer
        fc_foot = tk.Frame(f, bg=BG, pady=12)
        fc_foot.pack(fill=tk.X, padx=32)
        nav = tk.Frame(fc_foot, bg=BG)
        nav.pack(side=tk.LEFT)
        self.fc_prev_btn = tk.Button(nav, text="<", font=FONT_MONO, bg=SURFACE2,
                                      fg=TEXT_DIM, relief=tk.FLAT, padx=10, pady=4,
                                      cursor="hand2", command=self._fc_prev)
        self.fc_prev_btn.pack(side=tk.LEFT, padx=(0, 4))
        self.fc_next_btn = tk.Button(nav, text=">", font=FONT_MONO, bg=SURFACE2,
                                      fg=TEXT_DIM, relief=tk.FLAT, padx=10, pady=4,
                                      cursor="hand2", command=self._fc_next)
        self.fc_next_btn.pack(side=tk.LEFT)

        self.fc_toast_var = tk.StringVar()
        self.fc_toast = tk.Label(self.root, textvariable=self.fc_toast_var,
                                  font=FONT_SMALL, bg=SURFACE2, fg=TEXT,
                                  padx=16, pady=8,
                                  highlightthickness=1, highlightbackground=BORDER)

    def _launch_flashcards_for_new(self, count):
        """Load only cards not yet in comfortable or uncomfortable."""
        all_data = load_json_safe(self.QUESTIONS_FILE)
        if not all_data:
            self.reader_status.config(text="No questions generated. Resuming...")
            self._resume_reader()
            return

        seen_q = set()
        for entry in (load_json_safe(self.COMFORTABLE_FILE)
                      + load_json_safe(self.UNCOMFORTABLE_FILE)):
            qk = next((k for k in entry if k.startswith("question")), None)
            if qk:
                seen_q.add(entry[qk])

        new_data  = [d for d in all_data
                     if d.get(next((k for k in d if k.startswith("question")), ""), "")
                     not in seen_q]
        new_cards = parse_cards(new_data)

        if not new_cards:
            self._resume_reader()
            return

        self.fc_comfortable   = parse_cards(load_json_safe(self.COMFORTABLE_FILE))
        self.fc_uncomfortable = parse_cards(load_json_safe(self.UNCOMFORTABLE_FILE))
        self.fc_cards   = new_cards
        self.fc_index   = 0
        self.fc_flipped = False
        self._flip_animating = False
        self._fc_from_reader = True
        self._show_stage("flashcards")
        self.root.after(100, self._fc_update)

    def _fc_update(self):
        self.fc_session_lbl.config(text=f"Session: {self.session_name}")

        if self.fc_index >= len(self.fc_cards):
            self._fc_save_all()
            if self._fc_from_reader:
                self._show_stage("reader")
                self._resume_reader()
            else:
                self._build_resume_mode_content()
                self._show_stage("resume_mode")
            return

        self.fc_flipped = False
        total = len(self.fc_cards)
        self.fc_progress_lbl.config(
            text=f"Card {self.fc_index+1}/{total}   Comfortable: {len(self.fc_comfortable)}   Uncomfortable: {len(self.fc_uncomfortable)}")
        self.fc_bar.place(relwidth=self.fc_index / total if total else 0)
        self.fc_prev_btn.config(state="normal" if self.fc_index > 0 else "disabled")
        self.fc_next_btn.config(
            state="normal" if self.fc_index < total - 1 else "disabled")
        self._fc_draw()

    def _fc_draw(self, flip_frac=0.0):
        c = self.fc_canvas
        c.delete("all")
        w = c.winfo_width()
        h = c.winfo_height()
        if w < 10 or h < 10:
            return

        show_back = self.fc_flipped if flip_frac == 0.0 else (flip_frac >= 0.5)
        if flip_frac == 0.0:
            scale_x = 1.0
        elif flip_frac < 0.5:
            scale_x = 1.0 - flip_frac * 2
        else:
            scale_x = (flip_frac - 0.5) * 2

        card_w = int(w * 0.92 * max(scale_x, 0.02))
        card_h = int(h * 0.88)
        cx, cy = w // 2, h // 2
        x0, x1 = cx - card_w // 2, cx + card_w // 2
        y0, y1 = cy - card_h // 2, cy + card_h // 2

        bg_col  = CARD_BK if show_back else CARD_BG
        lbl_col = VIOLET if show_back else GOLD

        c.create_rectangle(x0+6, y0+6, x1+6, y1+6,
                           fill="#000000", outline="", stipple="gray25")
        c.create_rectangle(x0, y0, x1, y1, fill=bg_col, outline=BORDER2, width=1)

        if scale_x > 0.15 and self.fc_index < len(self.fc_cards):
            card  = self.fc_cards[self.fc_index]
            label = "ANSWER" if show_back else "QUESTION"
            text  = card["answer"] if show_back else card["question"]
            hint  = "click to flip back" if show_back else "click to reveal answer"

            c.create_text(cx, y0+28, text=label,
                          font=("Courier New", 8, "bold"),
                          fill=lbl_col, anchor="center")

            max_chars = max(10, card_w // 9)
            words = text.split()
            lines, line, ln = [], [], 0
            for word in words:
                if ln + len(word) + (1 if line else 0) <= max_chars:
                    line.append(word)
                    ln += len(word) + (1 if len(line) > 1 else 0)
                else:
                    if line: lines.append(" ".join(line))
                    line = [word]; ln = len(word)
            if line: lines.append(" ".join(line))

            c.create_text(cx, cy, text="\n".join(lines),
                          font=("Georgia", 15), fill=TEXT, anchor="center",
                          width=card_w - 48, justify="center")
            c.create_text(cx, y1-18, text=hint,
                          font=("Courier New", 7), fill=TEXT_MUTED, anchor="center")

    def _fc_flip(self):
        if self._flip_animating or self.fc_index >= len(self.fc_cards):
            return
        self._flip_animating = True
        self._fc_animate(0.0, going_back=not self.fc_flipped)

    def _fc_animate(self, frac, going_back):
        self._fc_draw(flip_frac=frac)
        frac += 0.08
        if frac < 1.0:
            self._flip_after = self.root.after(12, lambda: self._fc_animate(frac, going_back))
        else:
            self.fc_flipped      = going_back
            self._flip_animating = False
            self._fc_draw()

    def _fc_space(self, event=None):
        if self._current_stage == "flashcards":
            self._fc_flip()

    def _fc_mark(self, category):
        if self.fc_index >= len(self.fc_cards) or self._flip_animating:
            return
        card = self.fc_cards[self.fc_index]
        self.fc_comfortable   = [c for c in self.fc_comfortable   if c["id"] != card["id"]]
        self.fc_uncomfortable = [c for c in self.fc_uncomfortable if c["id"] != card["id"]]
        if category == "comfortable":
            self.fc_comfortable.append(card)
            self._fc_toast("Comfortable")
        else:
            self.fc_uncomfortable.append(card)
            self._fc_toast("Uncomfortable")
        self.fc_index += 1
        self._fc_update()

    def _fc_prev(self):
        if self.fc_index > 0:
            self.fc_index -= 1
            self._fc_update()

    def _fc_next(self):
        if self.fc_index < len(self.fc_cards) - 1:
            self.fc_index += 1
            self._fc_update()

    def _fc_save_all(self):
        save_cards_json(self.fc_comfortable,   self.COMFORTABLE_FILE)
        save_cards_json(self.fc_uncomfortable, self.UNCOMFORTABLE_FILE)

    def _fc_toast(self, msg):
        self.fc_toast_var.set(msg)
        self.fc_toast.place(relx=0.5, rely=0.95, anchor="s")
        if self._toast_after:
            self.root.after_cancel(self._toast_after)
        self._toast_after = self.root.after(1800, lambda: self.fc_toast.place_forget())

    # =========================================================================
    # STAGE 5: QUIZ
    # =========================================================================
    def _build_quiz(self):
        f = tk.Frame(self.container, bg=BG)
        self.stage_quiz = f

        self._make_header(f, 4, "Quiz Mode", "Test your knowledge  *  AI-graded answers")

        qz_top = tk.Frame(f, bg=SURFACE2, pady=8)
        qz_top.pack(fill=tk.X)
        qz_inner = tk.Frame(qz_top, bg=SURFACE2)
        qz_inner.pack(fill=tk.X, padx=32)
        self.qz_session_lbl = tk.Label(qz_inner, text="", font=FONT_SMALL,
                                        bg=SURFACE2, fg=GOLD)
        self.qz_session_lbl.pack(side=tk.LEFT)
        self.qz_score_lbl = tk.Label(qz_inner, text="Session: 0/0",
                                      font=FONT_SMALL, bg=SURFACE2, fg=TEXT_DIM)
        self.qz_score_lbl.pack(side=tk.LEFT, padx=16)
        self.qz_source_lbl = tk.Label(qz_inner, text="",
                                       font=("Georgia", 9, "italic"),
                                       bg=SURFACE2, fg=TEAL)
        self.qz_source_lbl.pack(side=tk.RIGHT)

        tk.Frame(f, bg=BORDER, height=1).pack(fill=tk.X)

        card = tk.Frame(f, bg=BG)
        card.pack(fill=tk.BOTH, expand=True, padx=40, pady=20)

        self.qz_question = tk.Label(
            card, text="",
            bg=SURFACE2, fg=TEXT,
            font=("Georgia", 14),
            wraplength=680, justify="center",
            padx=20, pady=24, relief=tk.FLAT,
        )
        self.qz_question.pack(fill=tk.X, pady=(0, 16))

        self.qz_answer = tk.Text(
            card,
            font=("Georgia", 12),
            bg=SURFACE, fg=TEXT,
            insertbackground=TEXT,
            relief=tk.FLAT, height=4,
            wrap="word", padx=10, pady=8,
        )
        self.qz_answer.pack(fill=tk.X)
        self.qz_answer.bind("<Control-Return>", lambda e: self._qz_submit())

        tk.Label(card, text="Ctrl+Enter to submit  *  type your answer freely",
                 bg=BG, fg=TEXT_MUTED,
                 font=("Courier New", 7, "italic")).pack(anchor="e", pady=(2, 0))

        self.qz_thinking    = tk.Label(card, text="", bg=BG, fg=TEAL,
                                        font=("Georgia", 11, "italic"))
        self.qz_thinking.pack(pady=(8, 0))
        self.qz_feedback    = tk.Label(card, text="", bg=BG,
                                        font=("Georgia", 13, "bold"), pady=4)
        self.qz_feedback.pack()
        self.qz_explanation = tk.Label(card, text="", bg=BG, fg=VIOLET,
                                        font=("Georgia", 10, "italic"),
                                        wraplength=680, justify="center")
        self.qz_explanation.pack()
        self.qz_reveal      = tk.Label(card, text="", bg=BG, fg=GOLD,
                                        font=("Georgia", 10),
                                        wraplength=680, justify="center")
        self.qz_reveal.pack()
        self.qz_stats_lbl   = tk.Label(card, text="", bg=BG, fg=TEXT_DIM,
                                        font=("Courier New", 8))
        self.qz_stats_lbl.pack(pady=(8, 0))

        btn_row = tk.Frame(f, bg=BG, pady=14)
        btn_row.pack()
        self.qz_submit_btn = self._make_btn(btn_row, "Submit Answer",
                                             self._qz_submit, pady=10, padx=24)
        self.qz_submit_btn.grid(row=0, column=0, padx=8)
        self.qz_next_btn   = self._make_btn(btn_row, "Next Question ->",
                                             self._qz_next,
                                             color=SURFACE2, text_color=TEXT_DIM,
                                             pady=10, padx=24)
        self.qz_next_btn.grid(row=0, column=1, padx=8)
        self.qz_next_btn.config(state="disabled")

    def _launch_quiz(self):
        self.qz_comfortable   = load_json_safe(self.COMFORTABLE_FILE)
        self.qz_uncomfortable = load_json_safe(self.UNCOMFORTABLE_FILE)
        for e in self.qz_comfortable + self.qz_uncomfortable:
            ensure_stats(e)
        self.qz_session_c = 0
        self.qz_session_t = 0

        if not self.qz_comfortable and not self.qz_uncomfortable:
            messagebox.showinfo("No Questions",
                                "No rated flashcards found. Complete flashcards first.")
            return

        self.qz_session_lbl.config(text=f"Session: {self.session_name}")
        self._show_stage("quiz")
        self._qz_next_question()

    def _qz_next_question(self):
        all_q = self.qz_comfortable + self.qz_uncomfortable
        if not all_q:
            messagebox.showinfo("Done", "No more questions available.")
            return

        weights = ([(e, 1) for e in self.qz_comfortable]
                   + [(e, 3) for e in self.qz_uncomfortable])
        entries, w = zip(*weights)
        self.qz_current = random.choices(entries, weights=w, k=1)[0]

        qkey = next((k for k in self.qz_current if k.startswith("question")), None)
        self.qz_source = ("comfortable" if self.qz_current in self.qz_comfortable
                          else "uncomfortable")
        self.qz_question.config(text=self.qz_current[qkey] if qkey else "")
        self.qz_answer.config(state="normal")
        self.qz_answer.delete("1.0", "end")
        self.qz_answer.focus()

        for lbl in (self.qz_feedback, self.qz_explanation,
                    self.qz_reveal, self.qz_stats_lbl, self.qz_thinking):
            lbl.config(text="")

        self.qz_submit_btn.config(state="normal")
        self.qz_next_btn.config(state="disabled")
        self.qz_source_lbl.config(
            text="Comfortable" if self.qz_source == "comfortable" else "Uncomfortable")

    def _qz_submit(self):
        if not self.qz_current:
            return
        user_ans = self.qz_answer.get("1.0", "end").strip()
        if not user_ans:
            return

        self.qz_answer.config(state="disabled")
        self.qz_submit_btn.config(state="disabled")
        self.qz_thinking.config(text="  Grading with AI...")
        self.root.update_idletasks()

        qkey = next((k for k in self.qz_current if k.startswith("question")), None)
        akey = next((k for k in self.qz_current if k.startswith("answer")),   None)
        question       = self.qz_current.get(qkey, "") if qkey else ""
        correct_answer = self.qz_current.get(akey, "") if akey else ""

        def _grade():
            try:
                is_correct, explanation = grade_with_llm(
                    question, correct_answer, user_ans)
            except Exception as ex:
                is_correct  = False
                explanation = f"Grading error - {ex}"
            self.root.after(0, lambda: self._qz_apply(is_correct, explanation))

        threading.Thread(target=_grade, daemon=True).start()

    def _qz_apply(self, is_correct, explanation):
        self.qz_thinking.config(text="")
        akey = next((k for k in self.qz_current if k.startswith("answer")), None)
        ensure_stats(self.qz_current)
        self.qz_current["total"] += 1
        self.qz_session_t += 1

        if is_correct:
            self.qz_current["correct"] += 1
            self.qz_session_c += 1
            self.qz_feedback.config(text="Correct!", fg=GREEN)
            self.qz_reveal.config(text="")
        else:
            self.qz_current["correct"] = max(0, self.qz_current["correct"] - 1)
            self.qz_feedback.config(text="Wrong!", fg=RED)
            self.qz_reveal.config(
                text=f"Reference: {self.qz_current.get(akey, '')}" if akey else "")

        self.qz_explanation.config(text=explanation)

        t = self.qz_current["total"]
        self.qz_current["confidence"] = (
            round(self.qz_current["correct"] / t, 4) if t > 0 else 0)
        conf = self.qz_current["confidence"]

        self.qz_stats_lbl.config(
            text=(f"correct: {self.qz_current['correct']}  "
                  f"total: {self.qz_current['total']}  "
                  f"confidence: {conf:.0%}"))

        self.qz_comfortable, self.qz_uncomfortable = rebalance_quiz(
            self.qz_comfortable, self.qz_uncomfortable, self.qz_current)

        json.dump(self.qz_comfortable,
                  open(self.COMFORTABLE_FILE,   "w"), indent=2)
        json.dump(self.qz_uncomfortable,
                  open(self.UNCOMFORTABLE_FILE, "w"), indent=2)

        self.qz_score_lbl.config(
            text=f"Session: {self.qz_session_c}/{self.qz_session_t}")
        self.qz_next_btn.config(state="normal")

    def _qz_next(self):
        self._qz_next_question()

    # ── Nav helpers ───────────────────────────────────────────────────────────
    def _go_home(self):
        self.pdf_path = None
        self.summary_text = ""
        self._show_stage("home")