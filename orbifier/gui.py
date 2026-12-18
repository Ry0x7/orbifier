"""
gui.py – Orbifier desktop GUI (tkinter, 2D pixel-art style).

Everything is drawn with stdlib tkinter: no PIL, no bundled fonts.
Network / file / launch work runs on daemon threads; results come back to
the Tk main thread through a queue polled with ``root.after``.

The CLI (``--cli``) renders the same Quest Board and launches through the same
non-interactive blocks in discord_db / faker / steam / quest_launch.
"""

import queue
import sys
import time
import threading
import traceback
import tkinter as tk
import tkinter.font as tkfont
import webbrowser
from pathlib import Path
from tkinter import messagebox, filedialog

from . import config, ui, user_settings
from . import steam
from .ui import Colors
from .errors import OrbifierError
from .discord_db import DiscordGamesDB
from .faker import GameFaker, is_process_elevated, ELEVATED_WARNING
from .quest_board import QuestBoard, load_quest_board
from .quest_launch import launch_quest, register_launched
from .quests import QuestTracker, format_mmss, RUNNING, DONE, STOPPED
from .updater import auto_update

# ── Palette ───────────────────────────────────────────────────────────────────
BG         = "#1a1b26"
PANEL      = "#24283b"
PANEL_DARK = "#16161e"
BORDER     = "#414868"
SHADOW     = "#0d0e14"
CYAN       = "#7dcfff"
MAGENTA    = "#bb9af7"
GREEN      = "#9ece6a"
RED        = "#f7768e"
YELLOW     = "#e0af68"
TEXT       = "#c0caf5"
MUTED      = "#565f89"
WHITE      = "#e6f7ff"

# ── Geometry ──────────────────────────────────────────────────────────────────
WIN_W, WIN_H         = 800, 560   # minimum client size
DEFAULT_W, DEFAULT_H = 900, 640   # initial client size where the display allows it
HOST_H               = 392        # screen area at the minimum window size
LOG_H                = 136        # log panel
STATUS_H             = 32         # status bar
PX                   = 3         # chunky border thickness
BTN_SHADOW           = 4         # drop-shadow / press offset


def initial_window_size(screen_w: int, screen_h: int) -> tuple[int, int]:
    """Initial client size, clamped to the display and the minimum window."""
    width = min(DEFAULT_W, max(WIN_W, screen_w - 80))
    height = min(DEFAULT_H, max(WIN_H, screen_h - 120))
    return width, height

FONT_CANDIDATES = (("Press Start 2P", 8), ("Fixedsys", 10), ("Terminal", 10))
FONT_FALLBACK   = ("Consolas", 10)

# ── 5x7 bitmap glyphs for pixel text ──────────────────────────────────────────
_GLYPHS = {
    "A": [".###.", "#...#", "#...#", "#####", "#...#", "#...#", "#...#"],
    "B": ["####.", "#...#", "#...#", "####.", "#...#", "#...#", "####."],
    "C": [".###.", "#...#", "#....", "#....", "#....", "#...#", ".###."],
    "D": ["####.", "#...#", "#...#", "#...#", "#...#", "#...#", "####."],
    "E": ["#####", "#....", "#....", "####.", "#....", "#....", "#####"],
    "F": ["#####", "#....", "#....", "####.", "#....", "#....", "#...."],
    "G": [".###.", "#...#", "#....", "#.###", "#...#", "#...#", ".####"],
    "H": ["#...#", "#...#", "#...#", "#####", "#...#", "#...#", "#...#"],
    "I": [".###.", "..#..", "..#..", "..#..", "..#..", "..#..", ".###."],
    "J": ["..###", "...#.", "...#.", "...#.", "...#.", "#..#.", ".##.."],
    "K": ["#...#", "#..#.", "#.#..", "##...", "#.#..", "#..#.", "#...#"],
    "L": ["#....", "#....", "#....", "#....", "#....", "#....", "#####"],
    "M": ["#...#", "##.##", "#.#.#", "#.#.#", "#...#", "#...#", "#...#"],
    "N": ["#...#", "#...#", "##..#", "#.#.#", "#..##", "#...#", "#...#"],
    "O": [".###.", "#...#", "#...#", "#...#", "#...#", "#...#", ".###."],
    "P": ["####.", "#...#", "#...#", "####.", "#....", "#....", "#...."],
    "Q": [".###.", "#...#", "#...#", "#...#", "#.#.#", "#..#.", ".##.#"],
    "R": ["####.", "#...#", "#...#", "####.", "#.#..", "#..#.", "#...#"],
    "S": [".####", "#....", "#....", ".###.", "....#", "....#", "####."],
    "T": ["#####", "..#..", "..#..", "..#..", "..#..", "..#..", "..#.."],
    "U": ["#...#", "#...#", "#...#", "#...#", "#...#", "#...#", ".###."],
    "V": ["#...#", "#...#", "#...#", "#...#", "#...#", ".#.#.", "..#.."],
    "W": ["#...#", "#...#", "#...#", "#.#.#", "#.#.#", "#.#.#", ".#.#."],
    "X": ["#...#", "#...#", ".#.#.", "..#..", ".#.#.", "#...#", "#...#"],
    "Y": ["#...#", "#...#", ".#.#.", "..#..", "..#..", "..#..", "..#.."],
    "Z": ["#####", "....#", "...#.", "..#..", ".#...", "#....", "#####"],
    "0": [".###.", "#...#", "#..##", "#.#.#", "##..#", "#...#", ".###."],
    "1": ["..#..", ".##..", "..#..", "..#..", "..#..", "..#..", ".###."],
    "2": [".###.", "#...#", "....#", "...#.", "..#..", ".#...", "#####"],
    "3": ["####.", "....#", "....#", ".###.", "....#", "....#", "####."],
    "4": ["...#.", "..##.", ".#.#.", "#..#.", "#####", "...#.", "...#."],
    "5": ["#####", "#....", "####.", "....#", "....#", "#...#", ".###."],
    "6": [".###.", "#....", "#....", "####.", "#...#", "#...#", ".###."],
    "7": ["#####", "....#", "...#.", "..#..", ".#...", ".#...", ".#..."],
    "8": [".###.", "#...#", "#...#", ".###.", "#...#", "#...#", ".###."],
    "9": [".###.", "#...#", "#...#", ".####", "....#", "....#", ".###."],
    " ": [".....", ".....", ".....", ".....", ".....", ".....", "....."],
    ".": [".....", ".....", ".....", ".....", ".....", ".##..", ".##.."],
    "-": [".....", ".....", ".....", ".###.", ".....", ".....", "....."],
    ":": [".....", ".##..", ".##..", ".....", ".##..", ".##..", "....."],
    "!": ["..#..", "..#..", "..#..", "..#..", "..#..", ".....", "..#.."],
    "/": ["....#", "...#.", "...#.", "..#..", ".#...", ".#...", "#...."],
    "&": [".##..", "#..#.", "#.#..", ".#...", "#.#.#", "#..#.", ".##.#"],
    "<": ["...#.", "..#..", ".#...", "#....", ".#...", "..#..", "...#."],
    ">": [".#...", "..#..", "...#.", "....#", "...#.", "..#..", ".#..."],
}
GLYPH_W, GLYPH_H = 5, 7


def pixel_text_width(text: str, scale: int) -> int:
    """Width in screen pixels of *text* rendered with draw_pixel_text."""
    return max(0, len(text) * (GLYPH_W + 1) * scale - scale)


def draw_pixel_text(canvas, x, y, text, scale, color, shadow=None, tags=()):
    """Draw *text* on *canvas* from the 5x7 glyph table. Returns the width."""
    if shadow:
        draw_pixel_text(canvas, x + scale, y + scale, text, scale, shadow, None, tags)
    cx = x
    for ch in text.upper():
        rows = _GLYPHS.get(ch, _GLYPHS[" "])
        for ry, row in enumerate(rows):
            # merge horizontal runs into one rectangle (fewer canvas items)
            run_start = None
            for rx, cell in enumerate(row + "."):
                if cell == "#" and run_start is None:
                    run_start = rx
                elif cell != "#" and run_start is not None:
                    canvas.create_rectangle(
                        cx + run_start * scale, y + ry * scale,
                        cx + rx * scale, y + (ry + 1) * scale,
                        fill=color, width=0, tags=tags,
                    )
                    run_start = None
        cx += (GLYPH_W + 1) * scale
    return pixel_text_width(text, scale)


# ── Orb sprite (16x16 palette indices) ────────────────────────────────────────
# 0 transparent · 1 outline · 2 deep · 3 body · 4 rim light · 5 specular · 6 halo
ORB_SPRITE = [
    "0000006666000000",
    "0000661111660000",
    "0006112222116000",
    "0061223333221600",
    "0612335533332160",
    "0612355333333216",
    "6123553333333216",
    "6123533333333216",
    "6123333333334216",
    "6122333333344216",
    "0612233333442160",
    "0612223334422160",
    "0061222244221600",
    "0006112222116000",
    "0000661111660000",
    "0000006666000000",
]

# Glow cycle: each frame overrides some palette entries.
ORB_BASE_PALETTE = {"1": SHADOW, "2": "#3d2a6b", "3": MAGENTA, "4": CYAN, "5": WHITE, "6": BG}
ORB_GLOW_FRAMES = [
    {"6": "#2a2f4a", "5": WHITE, "4": CYAN},
    {"6": "#5b4a8a", "5": CYAN, "4": "#a9e1ff"},
    {"6": MAGENTA, "5": WHITE, "4": WHITE},
    {"6": "#5b4a8a", "5": CYAN, "4": "#a9e1ff"},
]


class OrbLogo(tk.Canvas):
    """Animated pixel orb drawn from ORB_SPRITE."""

    def __init__(self, master, scale=5, bg=BG, interval=260):
        size = len(ORB_SPRITE) * scale
        super().__init__(master, width=size, height=size, bg=bg,
                         highlightthickness=0, bd=0)
        self._interval = interval
        self._frame = 0
        for y, row in enumerate(ORB_SPRITE):
            for x, idx in enumerate(row):
                if idx == "0":
                    continue
                self.create_rectangle(
                    x * scale, y * scale, (x + 1) * scale, (y + 1) * scale,
                    fill=ORB_BASE_PALETTE[idx], width=0, tags=(f"pal{idx}",),
                )
        self._animate()

    def _animate(self):
        for idx, color in ORB_GLOW_FRAMES[self._frame].items():
            self.itemconfigure(f"pal{idx}", fill=color)
        self._frame = (self._frame + 1) % len(ORB_GLOW_FRAMES)
        self.after(self._interval, self._animate)


# ── Widgets ───────────────────────────────────────────────────────────────────

class PixelButton(tk.Canvas):
    """Flat chunky button: 3px border, drop shadow, hover colour, press offset."""

    def __init__(self, master, text, command, width=300, height=56,
                 color=CYAN, scale=3, bg=BG):
        super().__init__(master, width=width, height=height, bg=bg,
                         highlightthickness=0, bd=0, cursor="hand2")
        self.text, self.command, self.color, self.scale = text, command, color, scale
        self._bw, self._bh = width, height
        self._hover = self._pressed = False
        self.enabled = True
        self._draw()
        self.bind("<Enter>", lambda _e: self._set(hover=True))
        self.bind("<Leave>", lambda _e: self._set(hover=False, pressed=False))
        self.bind("<ButtonPress-1>", lambda _e: self._set(pressed=True))
        self.bind("<ButtonRelease-1>", self._on_release)

    def set_enabled(self, enabled: bool) -> None:
        """Enable or disable clicks and draw the disabled (muted) state."""
        self.enabled = bool(enabled)
        self._hover = self._pressed = False
        self.configure(cursor="hand2" if self.enabled else "arrow")
        self._draw()

    def _set(self, hover=None, pressed=None):
        if not self.enabled:
            return
        if hover is not None:
            self._hover = hover
        if pressed is not None:
            self._pressed = pressed
        self._draw()

    def _on_release(self, event):
        if not self.enabled:
            return
        was_pressed = self._pressed
        self._set(pressed=False)
        inside = 0 <= event.x < self._bw and 0 <= event.y < self._bh
        if was_pressed and inside and self.command:
            self.command()

    def invoke(self):
        """Programmatic click (used by tests / keyboard shortcuts)."""
        if self.enabled and self.command:
            self.command()

    def _draw(self):
        self.delete("all")
        w, h, s = self._bw, self._bh, BTN_SHADOW
        off = s if self._pressed else 0
        color = self.color if self.enabled else MUTED
        if not self._pressed:
            self.create_rectangle(s, s, w, h, fill=SHADOW, width=0)
        x0, y0, x1, y1 = off, off, w - s + off, h - s + off
        face = color if (self._hover and self.enabled) else PANEL
        ink = BG if (self._hover and self.enabled) else color
        self.create_rectangle(x0, y0, x1, y1, fill=color, width=0)
        self.create_rectangle(x0 + PX, y0 + PX, x1 - PX, y1 - PX, fill=face, width=0)
        # notch the corners so the outline reads as pixel art, not a box
        for cx, cy in ((x0, y0), (x1 - PX, y0), (x0, y1 - PX), (x1 - PX, y1 - PX)):
            self.create_rectangle(cx, cy, cx + PX, cy + PX, fill=self["bg"], width=0)
        tw = pixel_text_width(self.text, self.scale)
        th = GLYPH_H * self.scale
        tx = x0 + ((x1 - x0) - tw) // 2
        ty = y0 + ((y1 - y0) - th) // 2
        draw_pixel_text(self, tx, ty, self.text, self.scale, ink)


class QuestPanel(tk.Frame):
    """ACTIVE QUESTS list: one row per launched game process.

    Rows are created/destroyed only when the quest set changes; refresh()
    redraws the row canvases in place so the STOP buttons keep working.
    """

    ROW_H     = 30
    BLOCKS    = 20      # progress bar segments
    BLOCK_W   = 8
    BLOCK_GAP = 2
    STATUS_COLOR = {RUNNING: CYAN, DONE: GREEN, STOPPED: RED}

    def __init__(self, master, app, max_rows, view_all=False):
        super().__init__(master, bg=BORDER, padx=PX, pady=PX)
        self.app, self.max_rows = app, max_rows
        inner = tk.Frame(self, bg=PANEL_DARK)
        inner.pack(fill="both", expand=True)

        head = tk.Frame(inner, bg=PANEL_DARK)
        head.pack(side="top", fill="x", padx=6, pady=(4, 2))
        self.head_c = tk.Canvas(head, width=420, height=24, bg=PANEL_DARK,
                                highlightthickness=0, bd=0)
        self.head_c.pack(side="left")
        PixelButton(head, "STOP ALL", app.stop_all_quests, width=124, height=26,
                    color=RED, scale=2, bg=PANEL_DARK).pack(side="right")
        if view_all:
            PixelButton(head, "VIEW ALL", lambda: app.show("active"), width=124, height=26,
                        color=CYAN, scale=2, bg=PANEL_DARK).pack(side="right", padx=(0, 8))

        self.body = tk.Frame(inner, bg=PANEL_DARK)
        self.body.pack(side="top", fill="both", expand=True, padx=6, pady=(0, 4))
        self.empty = tk.Label(
            self.body,
            text="No active quests yet. Launch one from Game Database or Quest Board.",
            bg=PANEL_DARK, fg=MUTED, font=app.font_small, anchor="w",
        )
        self.rows: dict = {}   # qid -> (frame, canvas, button)
        self.refresh()

    def refresh(self) -> None:
        tracker = self.app.quests
        shown = tracker.quests[: self.max_rows]
        shown_ids = [q.qid for q in shown]

        for qid in list(self.rows):
            if qid not in shown_ids:
                self.rows.pop(qid)[0].destroy()
        for quest in shown:
            if quest.qid not in self.rows:
                self.rows[quest.qid] = self._make_row(quest)
                self.rows[quest.qid][0].pack(side="top", fill="x", pady=1)

        if shown:
            self.empty.pack_forget()
        else:
            self.empty.pack(side="top", fill="x", pady=4)

        c = self.head_c
        c.delete("all")
        x = draw_pixel_text(c, 0, 5, "ACTIVE QUESTS", 2, CYAN)
        x += 12 + draw_pixel_text(c, x + 12, 5, str(len(tracker.quests)), 2, MAGENTA)
        extra = len(tracker.quests) - len(shown)
        if extra > 0:
            draw_pixel_text(c, x + 16, 5, f"{extra} MORE", 2, MUTED)

        for quest in shown:
            self._draw_row(quest)

    def _make_row(self, quest):
        frame = tk.Frame(self.body, bg=PANEL_DARK)
        canvas = tk.Canvas(frame, width=640, height=self.ROW_H - 4, bg=PANEL_DARK,
                           highlightthickness=0, bd=0)
        canvas.pack(side="left")
        btn = PixelButton(frame, "STOP", lambda qid=quest.qid: self.app.stop_quest(qid),
                          width=96, height=self.ROW_H - 4, color=RED, scale=2, bg=PANEL_DARK)
        btn.pack(side="right")
        return frame, canvas, btn

    def _draw_row(self, quest):
        tracker = self.app.quests
        _frame, c, btn = self.rows[quest.qid]
        status = tracker.status(quest)
        h = self.ROW_H - 4
        c.delete("all")
        name = quest.name if len(quest.name) <= 26 else quest.name[:25] + "~"
        c.create_text(4, h // 2, text=name, anchor="w", fill=TEXT, font=self.app.font_small)

        bx, by = 236, 5
        filled = round(tracker.fraction_left(quest) * self.BLOCKS)
        if status == RUNNING:
            filled = max(1, filled)
        for i in range(self.BLOCKS):
            x0 = bx + i * (self.BLOCK_W + self.BLOCK_GAP)
            if status == DONE:
                fill = GREEN
            elif i < filled:
                fill = CYAN if status == RUNNING else MUTED
            else:
                fill = PANEL
            c.create_rectangle(x0, by, x0 + self.BLOCK_W, h - by, fill=fill, width=0)

        ty = (h - GLYPH_H * 2) // 2
        draw_pixel_text(c, 452, ty, format_mmss(tracker.remaining(quest)), 2, WHITE)
        draw_pixel_text(c, 532, ty, status, 2, self.STATUS_COLOR[status])

        label = "CLEAR" if status == STOPPED else "STOP"
        if btn.text != label:
            btn.text = label
            btn.color = MUTED if status == STOPPED else RED
            btn._draw()


def _tag_for_color(color) -> str:
    """Map an ANSI colour from ui.Colors to a log tag."""
    return {
        Colors.GREEN: "ok", Colors.YELLOW: "warn", Colors.RED: "err",
        Colors.CYAN: "info", Colors.MAGENTA: "tip", Colors.GRAY: "muted",
    }.get(color, "plain")


def _pick_font_family(root) -> tuple:
    families = set(tkfont.families(root))
    for family, size in FONT_CANDIDATES:
        if family in families:
            return (family, size)
    if sys.platform != "win32":
        for family in ("DejaVu Sans Mono", "Liberation Mono", "Ubuntu Mono", "Monospace"):
            if family in families:
                return (family, FONT_FALLBACK[1])
    return FONT_FALLBACK


# ── Application ───────────────────────────────────────────────────────────────

class OrbifierApp:
    """Single-window app: a header-less screen host, shared log and status bar."""

    def __init__(self, root: tk.Tk, check_updates: bool = True):
        self.root = root
        self.font = _pick_font_family(root)
        self.font_small = (self.font[0], max(8, self.font[1] - 1))

        root.title("Orbifier")
        try:
            base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
            if sys.platform == "win32":
                root.iconbitmap(str(base / "docs" / "orbifier.ico"))
            else:
                png = base / "docs" / "orbifier.png"
                if png.is_file():
                    self._icon_image = tk.PhotoImage(file=str(png))
                    root.iconphoto(True, self._icon_image)
        except Exception:
            pass  # icon is cosmetic; keep the Tk default if it cannot load
        root.minsize(WIN_W, WIN_H)
        width, height = initial_window_size(root.winfo_screenwidth(), root.winfo_screenheight())
        root.geometry(f"{width}x{height}")
        root.resizable(True, True)
        root.configure(bg=BG)

        self.faker = GameFaker()
        self.db: DiscordGamesDB | None = None
        self.db_loading = False
        self.busy_count = 0
        self._busy_phase = 0
        self._queue: "queue.Queue" = queue.Queue()

        self.db_results: list = []
        self.steam_results: list = []
        self.output_directory = tk.StringVar(value=self._default_output_dir())

        self.quest_board_data: QuestBoard | None = None
        self.quest_board_loading = False
        self.quest_board_error = ""
        self.quest_board_fetched_at = 0.0
        self.quest_board_results: list = []

        self.quests = QuestTracker(config.QUEST_MINUTES * 60)
        self.quest_panels: list = []

        self._build_layout()
        self.screens = {
            "home":     self._build_home(),
            "database": self._build_database(),
            "quests":   self._build_quests(),
            "manual":   self._build_manual(),
            "steam":    self._build_steam(),
            "credits":  self._build_credits(),
            "active":   self._build_active(),
            "settings": self._build_settings(),
        }
        self.current = None
        # Show the effective config in the per-launch fields, so they read as
        # "25" rather than "25.0" and follow any saved override.
        self._apply_settings_to_gui()

        # Route every print_color() from the service modules into the log panel.
        ui.set_output_hook(lambda text, color: self.post(
            lambda: self.log(str(text).strip("\n"), _tag_for_color(color))))
        root.protocol("WM_DELETE_WINDOW", self.close)

        self.show("home")
        self.log(f"Orbifier v{config.VERSION} ready.", "ok")
        if user_settings.LOAD_ERROR:
            self.log(f"[!] {user_settings.LOAD_ERROR}", "warn")
        self.log(
            "[!] Educational use only. Use at your own risk; faking game activity "
            "may violate Discord's Terms of Service.",
            "warn",
        )
        if is_process_elevated():
            self.log(f"[!] {ELEVATED_WARNING}", "warn")
        self._drain_queue()
        self._animate_busy()
        self._tick_quests()
        if check_updates:
            self._start_update_check()

    # ── threading plumbing ────────────────────────────────────────────────────
    def post(self, fn) -> None:
        """Schedule *fn* on the Tk main thread (safe from any thread)."""
        self._queue.put(fn)

    def _drain_queue(self):
        try:
            while True:
                fn = self._queue.get_nowait()
                try:
                    fn()
                except Exception as e:  # never let a callback kill the pump
                    self.log(f"[ERROR] UI callback failed: {e}", "err")
        except queue.Empty:
            pass
        self.root.after(30, self._drain_queue)

    def run_task(self, label: str, fn, on_done=None, on_error=None) -> None:
        """Run *fn* on a daemon thread; deliver its result to *on_done* on the UI thread.

        Errors are logged to the log panel; *on_error* (if given) is then called
        on the UI thread with no arguments.
        """
        self._busy(+1, label)

        def worker():
            try:
                result = fn()
            except SystemExit:
                # updater restarts the app via sys.exit(0) after launching the new exe
                self.post(self.close)
                return
            except OrbifierError as e:
                self.post(lambda e=e: self.log(f"[ERROR] {e}", "err"))
                if on_error is not None:
                    self.post(on_error)
            except Exception as e:
                traceback.print_exc()
                self.post(lambda e=e: self.log(f"[ERROR] Unexpected error: {e}", "err"))
                if on_error is not None:
                    self.post(on_error)
            else:
                if on_done is not None:
                    self.post(lambda: on_done(result))
            finally:
                self.post(lambda: self._busy(-1))

        threading.Thread(target=worker, daemon=True).start()

    def _busy(self, delta: int, label: str = "") -> None:
        self.busy_count = max(0, self.busy_count + delta)
        if self.busy_count and label:
            self.status_var.set(label.upper())
        elif not self.busy_count:
            self.status_var.set("READY")

    def _guard_busy(self) -> bool:
        if self.busy_count:
            self.log("[!] Wait for the current task to finish.", "warn")
            return True
        return False

    def _animate_busy(self):
        c = self.busy_canvas
        blocks = c.find_withtag("blk")
        if self.busy_count:
            self._busy_phase = (self._busy_phase + 1) % len(blocks)
            for i, item in enumerate(blocks):
                dist = (self._busy_phase - i) % len(blocks)
                c.itemconfigure(item, fill=CYAN if dist == 0 else MAGENTA if dist == 1
                                else "#3d2a6b" if dist == 2 else PANEL)
        else:
            for item in blocks:
                c.itemconfigure(item, fill=PANEL)
            c.itemconfigure(blocks[0], fill=GREEN)
        self.root.after(120, self._animate_busy)

    # ── layout ────────────────────────────────────────────────────────────────
    def _build_layout(self):
        self.host = tk.Frame(self.root, bg=BG, width=WIN_W, height=HOST_H)
        self.host.pack(side="top", fill="both", expand=True)
        self.host.pack_propagate(False)

        log_wrap = tk.Frame(self.root, bg=BG, width=WIN_W, height=LOG_H)
        log_wrap.pack(side="top", fill="x")
        log_wrap.pack_propagate(False)
        self.log_wrap = log_wrap
        border = tk.Frame(log_wrap, bg=BORDER, padx=PX, pady=PX)
        border.pack(fill="both", expand=True, padx=12, pady=(0, 4))
        self.log_text = tk.Text(
            border, bg=PANEL_DARK, fg=TEXT, font=self.font_small, relief="flat",
            bd=0, padx=8, pady=4, wrap="word", state="disabled", cursor="arrow",
            highlightthickness=0, insertbackground=CYAN,
        )
        self.log_text.pack(fill="both", expand=True)
        for tag, color in (("ok", GREEN), ("warn", YELLOW), ("err", RED),
                           ("info", CYAN), ("tip", MAGENTA), ("muted", MUTED),
                           ("plain", TEXT)):
            self.log_text.tag_configure(tag, foreground=color)

        status = tk.Frame(self.root, bg=PANEL, height=STATUS_H)
        status.pack(side="bottom", fill="x")
        status.pack_propagate(False)
        self.status_bar = status
        tk.Frame(status, bg=BORDER, height=PX).pack(side="top", fill="x")
        self.status_var = tk.StringVar(value="READY")
        tk.Label(status, textvariable=self.status_var, bg=PANEL, fg=CYAN,
                 font=self.font_small, anchor="w").pack(side="left", padx=12)
        tk.Label(status, text=f"v{config.VERSION}  ·  {config.DEVELOPER}  ·  Educational use only", bg=PANEL,
                 fg=MUTED, font=self.font_small).pack(side="right", padx=12)
        self.busy_canvas = tk.Canvas(status, width=8 * 10, height=12, bg=PANEL,
                                     highlightthickness=0, bd=0)
        self.busy_canvas.pack(side="right", padx=8)
        for i in range(8):
            self.busy_canvas.create_rectangle(i * 10, 2, i * 10 + 8, 10, fill=PANEL,
                                              width=0, tags=("blk",))

    def log(self, message: str, tag: str = "plain") -> None:
        t = self.log_text
        t.configure(state="normal")
        t.insert("end", message + "\n", tag)
        t.configure(state="disabled")
        t.see("end")

    def show(self, name: str) -> None:
        if self.current:
            self.screens[self.current].pack_forget()
        self.current = name
        self.screens[name].pack(fill="both", expand=True)
        hook = getattr(self, f"_on_show_{name}", None)
        if hook:
            hook()

    def close(self) -> None:
        self._stop_quests_for_exit()
        if hasattr(self, "tray") and self.tray:
            try:
                self.tray.stop()
                self.tray = None
            except Exception:
                pass
        ui.set_output_hook(None)
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def _tray_button_label(self) -> str:
        from .tray import TrayIcon
        return "TRAY" if TrayIcon.is_supported() else "MINIMIZE"

    def hide_to_tray(self) -> None:
        """Minimize the main Orbifier window to system tray (or taskbar if unavailable)."""
        from .tray import TrayIcon

        if sys.platform != "win32" and not TrayIcon.is_supported():
            self.root.iconify()
            return
        self._saved_geometry = self.root.geometry()
        self.root.withdraw()
        try:
            active = len(self.quests.quests)
            tip = f"Orbifier ({active} active quest{'s' if active != 1 else ''})"

            def _open():
                self.root.after(0, self.restore_from_tray)

            def _exit():
                self.root.after(0, self.close)

            base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
            icon_name = "orbifier.ico" if sys.platform == "win32" else "orbifier.png"
            icon_file = base / "docs" / icon_name
            self.tray = TrayIcon(
                tooltip=tip,
                icon_path=str(icon_file) if icon_file.exists() else None,
                on_open=_open,
                on_exit=_exit,
            )
            self.tray.start()
            if not self.tray._running:
                self.tray = None
                self.root.deiconify()
                self.root.iconify()
        except Exception as e:
            self.log(f"[!] Could not hide to tray: {e}", "warn")
            self.root.deiconify()

    def restore_from_tray(self) -> None:
        """Restore the main window from system tray."""
        if hasattr(self, "tray") and self.tray:
            self.tray.stop()
            self.tray = None
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    # ── shared building helpers ──────────────────────────────────────────────
    def _screen(self, title: str, active_button: bool = True) -> tk.Frame:
        """Sub-screen frame with a pixel header, a BACK and an ACTIVE button."""
        frame = tk.Frame(self.host, bg=BG)
        header = tk.Frame(frame, bg=BG)
        header.pack(side="top", fill="x", padx=12, pady=(10, 6))
        OrbLogo(header, scale=2).pack(side="left")
        title_c = tk.Canvas(header, width=pixel_text_width(title, 4) + 8, height=7 * 4 + 8,
                            bg=BG, highlightthickness=0, bd=0)
        title_c.pack(side="left", padx=12)
        draw_pixel_text(title_c, 2, 2, title, 4, CYAN, shadow=ORB_BASE_PALETTE["2"])
        PixelButton(header, "BACK", lambda: self.show("home"), width=120, height=40,
                    color=MAGENTA, scale=2).pack(side="right")
        if active_button:
            PixelButton(header, "ACTIVE", lambda: self.show("active"), width=120, height=40,
                        color=GREEN, scale=2).pack(side="right", padx=(0, 8))
        tray_label = self._tray_button_label()
        PixelButton(header, tray_label, self.hide_to_tray, width=110 if tray_label == "MINIMIZE" else 90,
                    height=40, color=CYAN, scale=2).pack(side="right", padx=(0, 8))
        tk.Frame(frame, bg=BORDER, height=PX).pack(side="top", fill="x", padx=12, pady=(0, 8))
        return frame

    def _label(self, master, text, fg=MUTED):
        return tk.Label(master, text=text, bg=BG, fg=fg, font=self.font, anchor="w")

    def _entry(self, master, width=40):
        return tk.Entry(
            master, width=width, bg=PANEL_DARK, fg=TEXT, font=self.font,
            relief="flat", bd=0, highlightthickness=PX, highlightbackground=BORDER,
            highlightcolor=CYAN, insertbackground=CYAN, insertwidth=6,
            selectbackground=MAGENTA, selectforeground=BG,
        )

    def _listbox(self, master, height=8):
        return tk.Listbox(
            master, height=height, width=1, bg=PANEL_DARK, fg=TEXT, font=self.font,
            relief="flat", bd=0, highlightthickness=PX, highlightbackground=BORDER,
            highlightcolor=CYAN, selectbackground=MAGENTA, selectforeground=BG,
            activestyle="none", exportselection=False,
        )

    def _row(self, frame, pady=4):
        row = tk.Frame(frame, bg=BG)
        row.pack(side="top", fill="x", padx=12, pady=pady)
        return row

    # ── Home ──────────────────────────────────────────────────────────────────
    def _build_home(self) -> tk.Frame:
        frame = tk.Frame(self.host, bg=BG)
        top = tk.Frame(frame, bg=BG)
        top.pack(side="top", fill="x", pady=(14, 4), padx=12)
        tray_label = self._tray_button_label()
        PixelButton(top, tray_label, self.hide_to_tray, width=120 if tray_label == "MINIMIZE" else 100,
                    height=40, color=CYAN, scale=2).pack(side="right")
        self.home_settings_button = PixelButton(
            top, "SETTINGS", lambda: self.show("settings"),
            width=140, height=40, color=YELLOW, scale=2)
        self.home_settings_button.pack(side="right", padx=(0, 8))
        self.home_logo = OrbLogo(top, scale=6)
        self.home_logo.pack(side="left", padx=(0, 18))
        title = "ORBIFIER"
        c = tk.Canvas(top, width=pixel_text_width(title, 8) + 10, height=96,
                      bg=BG, highlightthickness=0, bd=0)
        c.pack(side="left")
        draw_pixel_text(c, 2, 4, title, 8, CYAN, shadow=MAGENTA)
        sub = f"V{config.VERSION}  -  DISCORD QUEST HELPER"
        draw_pixel_text(c, 4, 7 * 8 + 18, sub, 2, MUTED)
        tk.Label(frame, text="EDUCATIONAL USE ONLY  -  USE AT YOUR OWN RISK", bg=BG, fg=RED,
                 font=self.font_small).pack(side="top")

        grid = tk.Frame(frame, bg=BG)
        grid.pack(side="top", pady=(8, 0))
        buttons = [
            ("GAME DATABASE", "database", CYAN),
            ("QUEST BOARD", "quests", MAGENTA),
            ("MANUAL EXE", "manual", GREEN),
            ("STEAM QUEST", "steam", MAGENTA),
            ("ACTIVE QUESTS", "active", GREEN),
            ("CREDITS", "credits", YELLOW),
        ]
        self.home_buttons = {}
        for i, (text, target, color) in enumerate(buttons):
            btn = PixelButton(grid, text, lambda t=target: self.show(t),
                              width=240, height=48, color=color, scale=2)
            btn.grid(row=i // 3, column=i % 3, padx=6, pady=4)
            self.home_buttons[target] = btn

        self.home_quests = QuestPanel(frame, self, max_rows=2, view_all=True)
        self.home_quests.pack(side="top", fill="x", padx=12, pady=(10, 0))
        self.quest_panels.append(self.home_quests)
        return frame

    # ── Settings ──────────────────────────────────────────────────────────────
    def _default_output_dir(self) -> str:
        """Output folder used when no override is saved (blank means desktop)."""
        raw = str(config.OUTPUT_DIR or "").strip()
        if raw:
            return str(Path(raw).expanduser())
        return str(self.faker.desktop_path / config.FAKE_EXE_DIR)

    def _build_settings(self) -> tk.Frame:
        frame = self._screen("SETTINGS")

        row = self._row(frame, pady=4)
        self._label(row, "DEFAULT TIMER (MIN)").pack(side="left")
        self.settings_minutes = self._entry(row, width=6)
        self.settings_minutes.pack(side="left", padx=8, ipady=3)
        self.settings_autoclose = tk.BooleanVar(value=config.AUTO_CLOSE)
        tk.Checkbutton(row, text="AUTO-CLOSE WHEN THE TIMER ENDS",
                       variable=self.settings_autoclose, bg=BG, fg=TEXT,
                       selectcolor=PANEL_DARK, activebackground=BG,
                       activeforeground=TEXT,
                       font=self.font_small).pack(side="left", padx=4)

        row = self._row(frame, pady=4)
        self._label(row, "SELF-DESTRUCT DELAY (SEC)").pack(side="left")
        self.settings_delay = self._entry(row, width=6)
        self.settings_delay.pack(side="left", padx=8, ipady=3)
        tk.Label(row, text="Extra seconds after 00:00 before auto-close (0 = at 00:00).",
                 bg=BG, fg=MUTED, font=self.font_small).pack(side="left", padx=4)

        row = self._row(frame, pady=4)
        self.settings_autoclean = tk.BooleanVar(value=config.AUTO_CLEAN)
        tk.Checkbutton(row, text="AUTO-CLEAN FILES AFTER A STOP",
                       variable=self.settings_autoclean, bg=BG, fg=TEXT,
                       selectcolor=PANEL_DARK, activebackground=BG,
                       activeforeground=TEXT,
                       font=self.font_small).pack(side="left", padx=4)
        self.settings_close_on_exit = tk.BooleanVar(value=config.CLOSE_QUESTS_ON_EXIT)
        tk.Checkbutton(row, text="STOP QUESTS WHEN ORBIFIER CLOSES",
                       variable=self.settings_close_on_exit, bg=BG, fg=TEXT,
                       selectcolor=PANEL_DARK, activebackground=BG,
                       activeforeground=TEXT,
                       font=self.font_small).pack(side="left", padx=16)

        row = self._row(frame, pady=4)
        self.settings_check_updates = tk.BooleanVar(value=config.CHECK_UPDATES)
        tk.Checkbutton(row, text="CHECK FOR UPDATES AT STARTUP",
                       variable=self.settings_check_updates, bg=BG, fg=TEXT,
                       selectcolor=PANEL_DARK, activebackground=BG,
                       activeforeground=TEXT,
                       font=self.font_small).pack(side="left", padx=4)
        tk.Label(row, text="Takes effect next launch.", bg=BG, fg=MUTED,
                 font=self.font_small).pack(side="left", padx=8)

        self.settings_output = tk.StringVar(value=str(config.OUTPUT_DIR or ""))
        self._directory_row(frame, self.settings_output, "DEFAULT OUTPUT FOLDER")
        sep = "\\" if sys.platform == "win32" else "/"
        self._label(self._row(frame, pady=2),
                    f"Blank uses Desktop{sep}{config.FAKE_EXE_DIR}.", fg=MUTED).pack(side="left")

        actions = self._row(frame, pady=14)
        PixelButton(actions, "SAVE", self.settings_save,
                    width=120, height=38, color=GREEN, scale=2).pack(side="left")
        PixelButton(actions, "RESET", self.settings_reset,
                    width=120, height=38, color=RED, scale=2).pack(side="left", padx=8)
        self.settings_status_var = tk.StringVar(value="Settings loaded.")
        tk.Label(actions, textvariable=self.settings_status_var, bg=BG, fg=MUTED,
                 font=self.font_small, wraplength=WIN_W - 300, justify="left",
                 anchor="w").pack(side="left", fill="x", expand=True, padx=12)

        tk.Label(frame, text=f"Saved file: {user_settings.settings_path()}", bg=BG, fg=MUTED,
                 font=self.font_small, wraplength=WIN_W - 48, justify="left",
                 anchor="w").pack(side="bottom", fill="x", padx=12, pady=(0, 8))
        return frame

    def _on_show_settings(self) -> None:
        self.settings_minutes.delete(0, "end")
        self.settings_minutes.insert(0, f"{config.QUEST_MINUTES:g}")
        self.settings_delay.delete(0, "end")
        self.settings_delay.insert(0, f"{config.self_destruct_delay_s():g}")
        self.settings_autoclose.set(bool(config.AUTO_CLOSE))
        self.settings_autoclean.set(bool(config.AUTO_CLEAN))
        self.settings_close_on_exit.set(bool(config.CLOSE_QUESTS_ON_EXIT))
        self.settings_check_updates.set(bool(config.CHECK_UPDATES))
        self.settings_output.set(str(config.OUTPUT_DIR or ""))
        self.settings_status_var.set("Settings loaded.")

    def settings_save(self) -> None:
        """Validate, persist, then apply the on-screen settings."""
        values = {
            "QUEST_MINUTES": self.settings_minutes.get().strip(),
            "SELF_DESTRUCT_DELAY": self.settings_delay.get().strip(),
            "AUTO_CLOSE": self.settings_autoclose.get(),
            "AUTO_CLEAN": self.settings_autoclean.get(),
            "CLOSE_QUESTS_ON_EXIT": self.settings_close_on_exit.get(),
            "OUTPUT_DIR": self.settings_output.get().strip(),
            "CHECK_UPDATES": self.settings_check_updates.get(),
        }
        try:
            clean = user_settings.validate(values)
            path = user_settings.save_overrides(clean)
            config.apply_overrides(clean)
        except ValueError as e:
            self.settings_status_var.set(str(e))
            self.log(f"[!] {e}", "warn")
            return
        self._apply_settings_to_gui()
        self.settings_output.set(str(config.OUTPUT_DIR or ""))
        self.settings_status_var.set(f"Saved to {path}")
        self.log(f"[OK] Settings saved to {path}", "ok")
        self.log("[*] Update-check changes apply on the next launch.", "info")

    def settings_reset(self) -> None:
        """Delete the saved file and restore the built-in defaults."""
        if not messagebox.askyesno(
            "Orbifier - Reset Settings",
            "Delete the saved settings file and restore the built-in defaults?",
            parent=self.root,
        ):
            self.log("[!] Reset cancelled.", "warn")
            return
        try:
            user_settings.delete_overrides()
            config.reset_overrides()
        except ValueError as e:
            self.settings_status_var.set(str(e))
            self.log(f"[!] {e}", "warn")
            return
        self._on_show_settings()
        self._apply_settings_to_gui()
        self.settings_status_var.set("Reset to built-in defaults.")
        self.log("[OK] Settings reset to built-in defaults.", "ok")

    def _apply_settings_to_gui(self) -> None:
        """Push the effective config into the shared widgets and tracker."""
        minutes = f"{config.QUEST_MINUTES:g}"
        for entry in (self.db_minutes, self.manual_minutes, self.steam_minutes):
            entry.delete(0, "end")
            entry.insert(0, minutes)
        for var in (self.db_autoclose, self.manual_autoclose, self.steam_autoclose):
            var.set(bool(config.AUTO_CLOSE))
        self.quests.duration = float(config.QUEST_MINUTES) * 60
        self.output_directory.set(self._default_output_dir())

    # ── Database ──────────────────────────────────────────────────────────────
    def _build_database(self) -> tk.Frame:
        frame = self._screen("GAME DATABASE")
        self._directory_row(frame, self.output_directory, "OUTPUT FOLDER")
        row = self._row(frame)
        self._label(row, "GAME NAME").pack(side="left")
        self.db_query = self._entry(row, width=44)
        self.db_query.pack(side="left", padx=8, ipady=4)
        self.db_query.bind("<Return>", lambda _e: self.db_search())
        PixelButton(row, "SEARCH", self.db_search, width=120, height=38,
                    scale=2).pack(side="left")

        self.db_list = self._listbox(frame, height=6)
        self.db_list.pack(side="top", fill="both", expand=True, padx=12, pady=4)

        settings_row = self._row(frame, pady=4)
        self._label(settings_row, "OVERRIDE EXE").pack(side="left")
        self.db_override = self._entry(settings_row, width=16)
        self.db_override.pack(side="left", padx=8, ipady=4)
        self._label(settings_row, "MIN").pack(side="left", padx=(4, 0))
        self.db_minutes = self._entry(settings_row, width=3)
        self.db_minutes.insert(0, str(config.QUEST_MINUTES))
        self.db_minutes.pack(side="left", padx=4, ipady=4)
        self.db_autoclose = tk.BooleanVar(value=config.AUTO_CLOSE)
        tk.Checkbutton(settings_row, text="AUTO-CLOSE", variable=self.db_autoclose,
                       bg=BG, fg=TEXT, selectcolor=PANEL_DARK,
                       activebackground=BG, activeforeground=TEXT,
                       font=self.font_small).pack(side="left", padx=8)

        actions = self._row(frame, pady=(2, 4))
        self.db_info = tk.StringVar(value="Loading...")
        tk.Label(actions, textvariable=self.db_info, bg=BG, fg=MUTED,
                 font=self.font_small, anchor="w").pack(side="left")
        PixelButton(actions, "DELETE", self.db_delete, width=90, height=38,
                    color=RED, scale=2).pack(side="right", padx=(4, 0))
        PixelButton(actions, "LAUNCH", self.db_launch, width=110, height=38,
                    color=GREEN, scale=2).pack(side="right")
        return frame

    def _on_show_database(self):
        self.db_query.focus_set()
        self.ensure_db_loaded()

    def ensure_db_loaded(self):
        if self.db is not None or self.db_loading:
            return
        self.db_loading = True
        self.db_info.set("Loading...")

        def done(db):
            self.db = db
            self.db_loading = False
            self.db_info.set(f"{db.source} · {len(db.games):,} games")
            self.log("[*] Search by game name or abbreviation.", "info")
            if self.current == "quests":
                self._quest_selection_changed()

        def failed():
            self.db_loading = False
            self.db_info.set("Load failed. Press SEARCH to retry.")
            if self.current == "quests":
                self._quest_selection_changed()

        self.run_task("Loading game database", DiscordGamesDB, done, failed)

    def db_search(self):
        query = self.db_query.get().strip()
        if self.db is None:
            self.log(
                "[!] The game database is not loaded yet. Loading it now; "
                "press SEARCH again when it finishes.",
                "warn",
            )
            self.ensure_db_loaded()
            return
        if not query:
            self.log("[!] Enter a game name to search.", "warn")
            return
        self.db_results = self.db.search_games(query)
        self.db_list.delete(0, "end")
        if not self.db_results:
            self.log(f"[!] No games match \"{query}\". Try a shorter name or an abbreviation.", "warn")
            return
        for game in self.db_results:
            exe = self.db.get_win32_executable(game) or "no executable"
            self.db_list.insert("end", f"{game.get('name', 'Unknown')} — {exe}"
                                       f" · app ID {game.get('id', 'N/A')}")
        self.db_list.selection_set(0)
        found = f"{len(self.db_results)} {'game' if len(self.db_results) == 1 else 'games'}"
        self.log(f"[OK] Found {found} for \"{query}\".", "ok")

    def db_launch(self):
        if self._guard_busy():
            return
        sel = self.db_list.curselection()
        if self.db is None or not sel:
            self.log("[!] Search and select a game first.", "warn")
            return
        game = self.db_results[sel[0]]
        exe_name = self.db_override.get().strip() or self.db.get_win32_executable(game)
        if not exe_name:
            no_exe = "No Windows executable" if sys.platform == "win32" else "No executable found"
            self.log(f"[!] {no_exe} for this game. Enter one in OVERRIDE EXE.", "warn")
            return
        try:
            target = self.faker.game_path(exe_name, Path(self.output_directory.get()))
        except ValueError as e:
            self.log(str(e), "err")
            return
        exe_hint = ""
        candidates = self.db._filter_win32_exes(game, skip_patterns=True)
        if not self.db_override.get().strip() and len(candidates) > 1:
            shown = ", ".join(candidates[:5])
            if len(candidates) > 5:
                shown += f" (+{len(candidates) - 5} more)"
            exe_hint = (f"\nThis game has {len(candidates)} executables: {shown}\n"
                        "The first one is used. Type another in OVERRIDE EXE to change it.\n")
        try:
            mins = float(self.db_minutes.get().strip())
            if mins <= 0:
                mins = config.QUEST_MINUTES
        except ValueError:
            mins = config.QUEST_MINUTES
        auto_close = self.db_autoclose.get()

        if not messagebox.askyesno(
            "Orbifier - Launch Game",
            f"Game: {game.get('name')}\nDiscord app ID: {game.get('id')}\n"
            "The quest only progresses when this app ID matches the game it names.\n\n"
            f"Executable: {exe_name}\nPath: {target}\n"
            f"Timer: {mins:g} minutes  ·  Auto-close: {'Yes' if auto_close else 'No'}\n"
            f"{exe_hint}"
            "\nCreate and launch?",
            parent=self.root,
        ):
            self.log("[!] Launch cancelled.", "warn")
            return
        self._create_and_launch(
            exe_name,
            "[OK] Game process launched.",
            minutes=mins,
            auto_close=auto_close,
        )

    def db_delete(self):
        if self._guard_busy():
            return
        sel = self.db_list.curselection()
        if not sel:
            self.log("[!] Search and select a game first.", "warn")
            return
        game = self.db_results[sel[0]]
        override = self.db_override.get().strip()
        exe_name = override or self.db.get_win32_executable(game)
        if not exe_name:
            no_exe = "No Windows executable" if sys.platform == "win32" else "No executable found"
            self.log(f"[!] {no_exe}. Enter one in OVERRIDE EXE.", "warn")
            return
        output_dir = Path(self.output_directory.get())
        try:
            target = self.faker.game_path(exe_name, output_dir)
        except ValueError as e:
            self.log(str(e), "err")
            return

        if not target.exists() and not (target.parent.exists() and target.parent != output_dir):
            self.log(f"[!] No game file found at {target}.", "warn")
            return

        if not messagebox.askyesno(
            "Orbifier - Delete Game File",
            f"Game: {game.get('name')}\nExecutable: {exe_name}\nPath: {target}\n\n"
            "Delete the game file and its helper files?",
            parent=self.root,
        ):
            self.log("[!] Delete cancelled.", "warn")
            return

        def work():
            for q in list(self.quests.quests):
                if q.exe_path and Path(q.exe_path).resolve() == target.resolve():
                    self.quests.stop(q)
            return self.faker.delete_fake_game(exe_name, output_dir=output_dir)

        def done(res):
            if res.get("executable") and res["executable"][1]:
                self.log(f"[OK] Deleted game file: {res['executable'][0].name}.", "ok")
                if res.get("folder") and res["folder"][1]:
                    self.log(f"[OK] Removed empty folder: {res['folder'][0].name}.", "ok")
            else:
                self.log("[*] No game files were deleted.", "info")

        self.run_task(f"Deleting {exe_name}", work, done)

    # ── Quest Board ───────────────────────────────────────────────────────────
    def _build_quests(self) -> tk.Frame:
        frame = self._screen("QUEST BOARD")

        row = self._row(frame, pady=2)
        self._label(row, "REGION").pack(side="left")
        self.quest_region_var = tk.StringVar(value="ALL")
        self.quest_region_menu = tk.OptionMenu(
            row, self.quest_region_var, "ALL", "GLOBAL",
            command=lambda _value: self._refresh_quest_list(),
        )
        self.quest_region_menu.configure(
            bg=PANEL_DARK, fg=TEXT, activebackground=PANEL, activeforeground=CYAN,
            font=self.font, relief="flat", bd=0, highlightthickness=PX,
            highlightbackground=BORDER, width=10, anchor="w",
        )
        self.quest_region_menu["menu"].configure(
            bg=PANEL_DARK, fg=TEXT, activebackground=MAGENTA,
            activeforeground=BG, font=self.font,
        )
        self.quest_region_menu.pack(side="left", padx=(8, 12), ipady=2)

        self.quest_desktop_only = tk.BooleanVar(value=True)
        tk.Checkbutton(
            row, text="DESKTOP ONLY", variable=self.quest_desktop_only,
            command=self._refresh_quest_list, bg=BG, fg=TEXT,
            selectcolor=PANEL_DARK, activebackground=BG, activeforeground=TEXT,
            font=self.font_small,
        ).pack(side="left")

        PixelButton(row, "REFRESH", self.quest_refresh, width=110, height=32,
                    color=CYAN, scale=2).pack(side="right")

        self._label(row, "SEARCH").pack(side="left", padx=(12, 0))
        self.quest_search_entry = self._entry(row, width=24)
        self.quest_search_entry.pack(side="left", fill="x", expand=True, padx=(8, 0), ipady=2)
        self.quest_search_entry.bind(
            "<KeyRelease>", lambda _e: self._refresh_quest_list())
        self.quest_search_entry.bind("<Escape>", self._clear_quest_search)
        self.quest_status_var = tk.StringVar(value="Loading quests...")
        self.quest_status_label = tk.Label(
            frame, textvariable=self.quest_status_var, bg=BG, fg=MUTED,
            font=self.font_small, anchor="w", justify="left",
            wraplength=WIN_W - 48,
        )
        self.quest_status_label.pack(side="top", fill="x", padx=12)

        tk.Label(
            frame, text=self._quest_header_text(), bg=BG, fg=MUTED,
            font=self.font, anchor="w",
        ).pack(side="top", fill="x", padx=(15, 12), pady=(2, 0))

        list_wrap = tk.Frame(frame, bg=BG)
        list_wrap.pack(side="top", fill="both", expand=True, padx=12, pady=(4, 2))
        self.quest_list = self._listbox(list_wrap, height=3)
        quest_scroll = tk.Scrollbar(
            list_wrap, orient="vertical", command=self.quest_list.yview,
            bg=PANEL_DARK, troughcolor=BG, activebackground=CYAN,
            highlightthickness=0, bd=0, width=12,
        )
        self.quest_list.configure(yscrollcommand=quest_scroll.set)
        quest_scroll.pack(side="right", fill="y", padx=(4, 0))
        self.quest_list.pack(side="left", fill="both", expand=True)
        self.quest_list.bind("<<ListboxSelect>>", self._quest_selection_changed)
        self.quest_list.bind("<MouseWheel>", self._scroll_quest_list)
        self.quest_list.bind("<Button-4>", self._scroll_quest_list)
        self.quest_list.bind("<Button-5>", self._scroll_quest_list)

        self.quest_detail_var = tk.StringVar(
            value="Select a quest to see its app ID, reward, and launch options."
        )
        self.quest_detail_label = tk.Label(
            frame, textvariable=self.quest_detail_var, bg=BG, fg=TEXT,
            font=self.font_small, anchor="w", justify="left",
            wraplength=WIN_W - 48,
        )
        self.quest_detail_label.pack(side="top", fill="x", padx=12, pady=(2, 2))
        frame.bind("<Configure>", self._resize_quest_detail)

        actions = self._row(frame, pady=6)
        self.quest_launch_btn = PixelButton(
            actions, "DESKTOP LAUNCH", self.quest_launch, width=190, height=36,
            color=GREEN, scale=2,
        )
        self.quest_launch_btn.pack(side="right", padx=(6, 0))
        self.quest_launch_btn.set_enabled(False)
        self.quest_steam_btn = PixelButton(
            actions, "STEAM LAUNCH", self.quest_steam_launch, width=170, height=36,
            color=MAGENTA, scale=2,
        )
        self.quest_steam_btn.pack(side="right", padx=6)
        self.quest_steam_btn.set_enabled(False)
        self.quest_find_btn = PixelButton(
            actions, "OPEN DATABASE", self.quest_find_game, width=170, height=36,
            color=CYAN, scale=2,
        )
        self.quest_find_btn.pack(side="right", padx=6)
        self.quest_find_btn.set_enabled(False)
        return frame

    def _scroll_quest_list(self, event):
        """Scroll the Quest Board list on Windows, macOS, and X11/Linux."""
        num = getattr(event, "num", None)
        if num == 4:
            self.quest_list.yview_scroll(-1, "units")
            return "break"
        if num == 5:
            self.quest_list.yview_scroll(1, "units")
            return "break"
        delta = getattr(event, "delta", 0)
        if delta:
            step = int(-delta / 120) or (-1 if delta > 0 else 1)
            self.quest_list.yview_scroll(step, "units")
            return "break"
        return None

    def _resize_quest_detail(self, event):
        """Keep the quest detail and status text inside the window width."""
        wrap = max(400, event.width - 48)
        self.quest_detail_label.configure(wraplength=wrap)
        self.quest_status_label.configure(wraplength=wrap)

    def _on_show_quests(self):
        self.ensure_db_loaded()
        self.ensure_quests_loaded()
        self.quest_list.focus_set()

    def ensure_quests_loaded(self, force: bool = False):
        """Load the board in the background, reusing the session cache."""
        if self.quest_board_loading:
            return
        fresh = (
            self.quest_board_data is not None
            and time.monotonic() - self.quest_board_fetched_at < config.QUEST_CACHE_SECONDS
        )
        if fresh and not force:
            self._refresh_quest_list()
            return

        self.quest_board_loading = True
        self.quest_board_error = ""
        self.quest_status_var.set("Loading active quests...")
        self.quest_launch_btn.set_enabled(False)
        self.quest_steam_btn.set_enabled(False)
        self.quest_find_btn.set_enabled(False)

        def done(board):
            self.quest_board_loading = False
            self.quest_board_error = ""
            self.quest_board_data = board
            self.quest_board_fetched_at = time.monotonic()
            self._rebuild_quest_region_menu(board)
            self._refresh_quest_list()
            skipped = board.skipped
            suffix = ""
            if skipped:
                suffix = f" ({skipped} malformed {'entry' if skipped == 1 else 'entries'} skipped)"
            quests = f"{len(board.quests)} active {'quest' if len(board.quests) == 1 else 'quests'}"
            regions = f"{len(board.regions)} {'region' if len(board.regions) == 1 else 'regions'}"
            self.log(f"[OK] Loaded {quests} across {regions}{suffix}.", "ok")
            self.log("[*] Regions are informational only; Discord decides eligibility.", "info")

        def failed():
            self.quest_board_loading = False
            self.quest_board_error = (
                "Quest data is unavailable. Check your connection, then press REFRESH."
            )
            if self.quest_board_data is None:
                self.quest_list.delete(0, "end")
            self.quest_status_var.set("Could not load quests. Press REFRESH to retry.")
            self._quest_selection_changed()

        self.run_task("Loading quest board", load_quest_board, done, failed)

    def quest_refresh(self):
        self.ensure_quests_loaded(force=True)

    def _rebuild_quest_region_menu(self, board: QuestBoard):
        menu = self.quest_region_menu["menu"]
        menu.delete(0, "end")
        values = ["ALL", "GLOBAL", *board.regions]
        if self.quest_region_var.get() not in values:
            self.quest_region_var.set("ALL")
        for value in values:
            menu.add_command(
                label=value,
                command=lambda v=value: self._set_quest_region(v),
            )

    def _set_quest_region(self, value: str):
        self.quest_region_var.set(value)
        self._refresh_quest_list()

    def _refresh_quest_list(self):
        board = self.quest_board_data
        if board is None:
            self.quest_board_results = []
            self.quest_list.delete(0, "end")
            self._quest_selection_changed()
            return

        region = self.quest_region_var.get()
        desktop_only = bool(self.quest_desktop_only.get())
        query = self._quest_search_query()
        results = board.filter(region=region, desktop_only=desktop_only, query=query)
        self.quest_board_results = results

        self.quest_list.delete(0, "end")
        for quest in results:
            self.quest_list.insert("end", self._quest_row_text(quest))
        if results:
            self.quest_list.selection_set(0)
            self.quest_list.activate(0)
        self._quest_selection_changed()

        unfiltered = board.filter(region=region, desktop_only=desktop_only)
        hidden = len(board.filter(region=region, desktop_only=False)) - len(unfiltered)
        search_hidden = len(unfiltered) - len(results)
        status = f"{len(results)} {'quest' if len(results) == 1 else 'quests'}"
        if desktop_only and hidden:
            status += f" · {hidden} hidden by DESKTOP ONLY"
        if query and search_hidden:
            status += f" · {search_hidden} hidden by SEARCH"
        try:
            status += f" · updated {board.fetched_at.astimezone():%H:%M}"
        except Exception:
            pass
        self.quest_status_var.set(status)

    def _quest_selection_changed(self, _event=None):
        quest = self._selected_quest()
        if quest is None:
            if self.quest_board_error:
                message = self.quest_board_error
            elif self.quest_board_loading:
                message = "Loading active quests..."
            elif self.quest_board_data is None:
                message = "Select a quest to see its app ID, reward, and launch options."
            elif not self.quest_board_data.quests:
                message = "No active quests right now. Press REFRESH to check again."
            elif self.quest_board_results:
                message = "Select a quest to see its app ID, reward, and launch options."
            elif self._quest_search_query():
                message = (
                    "No quests match this search. Clear SEARCH (Esc) or try a "
                    "different quest or game name."
                )
            else:
                message = (
                    "No quests match these filters. Try another region or turn off "
                    "DESKTOP ONLY."
                )
            self.quest_detail_var.set(message)
            self.quest_launch_btn.set_enabled(False)
            self.quest_steam_btn.set_enabled(False)
            self.quest_find_btn.set_enabled(False)
            return

        self.quest_detail_var.set(self._quest_detail_text(quest))
        self.quest_find_btn.set_enabled(True)
        self.quest_launch_btn.set_enabled(self._can_launch_quest(quest))
        self.quest_steam_btn.set_enabled(self._can_steam_launch(quest))

    def _selected_quest(self):
        sel = self.quest_list.curselection()
        if not sel or not 0 <= sel[0] < len(self.quest_board_results):
            return None
        return self.quest_board_results[sel[0]]

    def _can_launch_quest(self, quest) -> bool:
        if not quest.supported or self.db is None:
            return False
        game = self.db.get_game_by_app_id(quest.app_id)
        return bool(game and self.db.get_win32_executable(game))

    @staticmethod
    def _can_steam_launch(quest) -> bool:
        """Steam launches only need the app ID from the quest's store link."""
        return bool(quest and quest.supported and quest.steam_app_id)

    def _quest_detail_text(self, quest) -> str:
        if self.db is None:
            desktop = ("Loading the game database..." if self.db_loading
                       else "Game database not loaded. Press OPEN DATABASE to retry.")
        else:
            game = self.db.get_game_by_app_id(quest.app_id)
            if game is None:
                desktop = "Not in the game database. Press OPEN DATABASE to search for it."
            else:
                exe = self.db.get_win32_executable(game)
                if exe:
                    candidates = len(self.db._filter_win32_exes(game, skip_patterns=True))
                    more = (f" ({candidates} available; set an override in Game Database)"
                            if candidates > 1 else "")
                    desktop = exe + more
                else:
                    no_exe = "No Windows executable" if sys.platform == "win32" else "No executable found"
                    desktop = f"{no_exe}. Try Steam launch or OPEN DATABASE."

        tasks = quest.task_labels()
        if not quest.supported:
            tasks += " · Orbifier can only launch desktop quests"
        if quest.age_gate:
            tasks += " · 18+"
        variants = (f" · {quest.variant_count} regional variants"
                    if quest.variant_count > 1 else "")
        steam = f"app ID {quest.steam_app_id}" if quest.steam_app_id else "no store link"
        return (
            f"{quest.name}{variants}\n"
            f"Game: {quest.app_name} · app ID {quest.app_id}\n"
            f"Reward: {quest.reward or 'No reward listed'} · Task: {tasks}\n"
            f"Region: {quest.availability.label()} · Ends: {quest.expires_label()}\n"
            f"Desktop: {desktop}\n"
            f"Steam: {steam}"
        )

    # Fixed column widths for the quest list (name, game, region); the end
    # date is the last column and needs no padding. Long values truncate
    # with "~" so every row's columns start at the same character.
    QUEST_COL_WIDTHS = (30, 20, 12)

    @staticmethod
    def _quest_col(text, width: int) -> str:
        text = str(text)
        if len(text) > width:
            return text[: width - 1] + "~"
        return text.ljust(width)

    @classmethod
    def _quest_header_text(cls) -> str:
        quest_w, game_w, region_w = cls.QUEST_COL_WIDTHS
        return (
            f"{cls._quest_col('QUEST', quest_w)} "
            f"{cls._quest_col('GAME', game_w)} "
            f"{cls._quest_col('REGION', region_w)} ENDS"
        )

    def _quest_search_query(self) -> str:
        entry = getattr(self, "quest_search_entry", None)
        return entry.get().strip() if entry is not None else ""

    def _clear_quest_search(self, _event=None):
        entry = getattr(self, "quest_search_entry", None)
        if entry is not None and entry.get():
            entry.delete(0, "end")
            self._refresh_quest_list()

    @classmethod
    def _quest_row_text(cls, quest) -> str:
        quest_w, game_w, region_w = cls.QUEST_COL_WIDTHS
        marker = "" if quest.supported else " · not a desktop quest"
        return (
            f"{cls._quest_col(quest.name, quest_w)} "
            f"{cls._quest_col(quest.app_name, game_w)} "
            f"{cls._quest_col(quest.availability.label(), region_w)} "
            f"{quest.ends_text()}{marker}"
        )

    def quest_launch(self):
        if self._guard_busy():
            return
        quest = self._selected_quest()
        if quest is None:
            self.log("[!] Select a quest first.", "warn")
            return
        if not quest.supported:
            self.log("[!] Orbifier can only launch desktop quests.", "warn")
            self.log("[*] Turn off DESKTOP ONLY to inspect other quest types.", "info")
            return
        if self.db is None:
            self.log("[!] The game database is still loading. Try again in a moment.", "warn")
            return

        output_dir = Path(self.output_directory.get())
        minutes = quest.recommended_minutes(config.QUEST_MINUTES)
        self.log(
            f"[*] Preparing {quest.name} · app ID {quest.app_id} · {minutes:g} min.",
            "info",
        )

        def work():
            return self._board_launch(quest, "desktop", output_dir=output_dir)

        def done(result):
            self._refresh_quests()
            self.log(f"[OK] Launched {quest.name}.", "ok")
            self.log("[!] Discord must be running for detection to work.", "warn")
            self.log(self._keep_running_hint(), "info")

        self.run_task(f"Launching {quest.name}", work, done, self._refresh_quests)

    def _board_launch(self, quest, mode: str, *, output_dir=None, steam_path=None,
                      manifest_mode: str = "installed", minutes=None):
        """The GUI's single path into the shared Quest Board launch core."""
        return launch_quest(
            quest, mode,
            db=self.db, faker=self.faker,
            output_dir=output_dir, steam_path=steam_path,
            minutes=minutes,
            auto_close=bool(config.AUTO_CLOSE),
            manifest_mode=manifest_mode, tracker=self.quests,
        )

    def _steam_path_for_launch(self) -> Path | None:
        """Steam library for one-click launches: the field, else auto-detection."""
        entry = getattr(self, "steam_path", None)
        raw = entry.get().strip() if entry is not None else ""
        path = Path(raw) if raw else steam.get_steam_path()
        if path is None:
            self.log("[!] Steam was not detected. Set STEAM PATH on Steam Quest.", "warn")
            return None
        if not steam.is_steam_library(path):
            self.log(
                f"[!] Steam library not found: {path}. "
                "Choose the Steam folder that contains steamapps.",
                "warn",
            )
            return None
        if entry is not None and not raw:
            entry.insert(0, str(path))
        return path

    def quest_steam_launch(self) -> None:
        """Create the Steam manifest + exe for the selected quest and start it."""
        if self._guard_busy():
            return
        quest = self._selected_quest()
        if quest is None:
            self.log("[!] Select a quest first.", "warn")
            return
        if not self._can_steam_launch(quest):
            self.log("[!] This quest has no Steam store link.", "warn")
            return
        steam_path = self._steam_path_for_launch()
        if steam_path is None:
            self.show("steam")
            return

        appid = int(quest.steam_app_id)
        manifest_var = getattr(self, "steam_installed", None)
        manifest_mode = "installed" if manifest_var is None or manifest_var.get() else "legacy"
        self.log(f"[*] Preparing Steam app ID {appid} for {quest.name}.", "info")

        def work():
            return self._board_launch(
                quest, "steam", steam_path=steam_path, manifest_mode=manifest_mode,
            )

        def done(result):
            self._refresh_quests()
            self.log(f"[OK] Launched {result.name} through Steam (app ID {result.steam_app_id}).", "ok")
            self.log("[!] Discord must be running for detection to work.", "warn")
            self.log("[*] Delete the manifest from Steam Quest when you are done.", "info")

        self.run_task(f"Preparing Steam app ID {appid}", work, done, self._refresh_quests)

    def quest_find_game(self):
        quest = self._selected_quest()
        if quest is None:
            self.log("[!] Select a quest first.", "warn")
            return
        self.db_query.delete(0, "end")
        self.db_query.insert(0, quest.app_name)
        self.show("database")
        self.log(
            f"[*] Opening Game Database for {quest.app_name} (app ID {quest.app_id}).",
            "info",
        )

    # ── Manual ────────────────────────────────────────────────────────────────
    @staticmethod
    def _keep_running_hint() -> str:
        if sys.platform == "win32":
            return "[*] Keep it running or in the tray until the quest completes."
        return "[*] Keep it running (or minimized) until the quest completes."

    def _build_manual(self) -> tk.Frame:
        frame = self._screen("MANUAL EXE")
        self._directory_row(frame, self.output_directory, "OUTPUT FOLDER")
        examples = (
            "Examples: TslGame.exe (PUBG), League of Legends.exe, Overwatch.exe"
            if sys.platform == "win32"
            else "Examples: cs2, dota2, TslGame.exe (Proton)"
        )
        for line, fg in (
            ("Enter the exact executable name Discord expects.", TEXT),
            (examples, MUTED),
            ("Copy the name from the game's install folder.", MUTED),
        ):
            self._label(self._row(frame, pady=2), line, fg=fg).pack(side="left")
        row = self._row(frame, pady=16)
        self._label(row, "EXE NAME").pack(side="left")
        self.manual_exe = self._entry(row, width=24)
        self.manual_exe.pack(side="left", padx=4, ipady=4)
        self.manual_exe.bind("<Return>", lambda _e: self.manual_launch())
        self._label(row, "MIN").pack(side="left", padx=(4, 0))
        self.manual_minutes = self._entry(row, width=4)
        self.manual_minutes.insert(0, str(config.QUEST_MINUTES))
        self.manual_minutes.pack(side="left", padx=4, ipady=4)
        self.manual_autoclose = tk.BooleanVar(value=config.AUTO_CLOSE)
        tk.Checkbutton(row, text="AUTO-CLOSE", variable=self.manual_autoclose, bg=BG, fg=TEXT,
                       selectcolor=PANEL_DARK, activebackground=BG, activeforeground=TEXT,
                       font=self.font_small).pack(side="left", padx=4)
        PixelButton(row, "DELETE", self.manual_delete, width=90, height=38,
                    color=RED, scale=2).pack(side="left", padx=4)
        PixelButton(row, "LAUNCH", self.manual_launch, width=120, height=38,
                    color=GREEN, scale=2).pack(side="left", padx=4)
        return frame

    def _on_show_manual(self):
        self.manual_exe.focus_set()

    def manual_launch(self):
        if self._guard_busy():
            return
        exe_name = self.manual_exe.get().strip()
        if not exe_name:
            self.log("[!] Enter an executable name first.", "warn")
            return
        try:
            target = self.faker.game_path(exe_name, Path(self.output_directory.get()))
        except ValueError as e:
            self.log(str(e), "err")
            return
        try:
            mins = float(self.manual_minutes.get().strip())
            if mins <= 0:
                mins = config.QUEST_MINUTES
        except ValueError:
            mins = config.QUEST_MINUTES
        auto_close = self.manual_autoclose.get()

        if not messagebox.askyesno(
            "Orbifier - Launch Game",
            f"Executable: {exe_name}\nPath: {target}\n"
            f"Timer: {mins:g} minutes  ·  Auto-close: {'Yes' if auto_close else 'No'}\n\n"
            "Create and launch?",
            parent=self.root,
        ):
            self.log("[!] Launch cancelled.", "warn")
            return
        self._create_and_launch(
            exe_name,
            "[OK] Game process launched.",
            minutes=mins,
            auto_close=auto_close,
        )

    def manual_delete(self):
        if self._guard_busy():
            return
        exe_name = self.manual_exe.get().strip()
        if not exe_name:
            self.log("[!] Enter an executable name first.", "warn")
            return
        output_dir = Path(self.output_directory.get())
        try:
            target = self.faker.game_path(exe_name, output_dir)
        except ValueError as e:
            self.log(str(e), "err")
            return

        if not target.exists() and not (target.parent.exists() and target.parent != output_dir):
            self.log(f"[!] No game file found at {target}.", "warn")
            return

        if not messagebox.askyesno(
            "Orbifier - Delete Game File",
            f"Executable: {exe_name}\nPath: {target}\n\n"
            "Delete the game file and its helper files?",
            parent=self.root,
        ):
            self.log("[!] Delete cancelled.", "warn")
            return

        def work():
            for q in list(self.quests.quests):
                if q.exe_path and Path(q.exe_path).resolve() == target.resolve():
                    self.quests.stop(q)
            return self.faker.delete_fake_game(exe_name, output_dir=output_dir)

        def done(res):
            if res.get("executable") and res["executable"][1]:
                self.log(f"[OK] Deleted game file: {res['executable'][0].name}.", "ok")
                if res.get("folder") and res["folder"][1]:
                    self.log(f"[OK] Removed empty folder: {res['folder'][0].name}.", "ok")
            else:
                self.log("[*] No game files were deleted.", "info")

        self.run_task(f"Deleting {exe_name}", work, done)

    def _create_and_launch(
        self,
        exe_name: str,
        done_msg: str,
        minutes: float = 20.0,
        auto_close: bool = True,
    ) -> None:
        """Shared by Database and Manual: copy to the selected folder and launch."""
        faker = self.faker
        output_dir = Path(self.output_directory.get())
        duration_s = max(1.0, float(minutes) * 60.0)
        start_time = time.time()

        def work():
            path = faker.create_fake_game(exe_name, output_dir=output_dir)
            if not path:
                return False
            proc = faker.launch_executable(
                path,
                duration_s=duration_s,
                start_time=start_time,
                auto_close=auto_close,
                announce=False,
            )
            return path, proc

        def done(ok):
            if not ok:
                return
            path, proc = ok
            if not proc or proc.poll() is not None:
                # launch_executable() already reported the reason. Remove the
                # copied exe/helpers rather than leaving a dead setup behind.
                faker.delete_fake_game(exe_name, output_dir=output_dir)
                self.log(f"[!] {exe_name} did not start. No quest was tracked.", "warn")
                return
            self._track_quest(path, proc, duration_s=duration_s, auto_close=auto_close,
                              cleanup_root=output_dir)
            self.log(done_msg, "ok")
            self.log("[!] Discord must be running for detection to work.", "warn")
            self.log(self._keep_running_hint(), "info")

        self.run_task(f"Creating {exe_name}", work, done)

    # ── Steam ─────────────────────────────────────────────────────────────────
    def _directory_row(self, frame, variable, label):
        row = self._row(frame, pady=2)
        self._label(row, label).pack(side="left")
        entry = self._entry(row, width=38)
        entry.configure(textvariable=variable)
        entry.pack(side="left", fill="x", expand=True, padx=8, ipady=3)

        def browse():
            chosen = filedialog.askdirectory(parent=self.root, initialdir=variable.get() or str(Path.home()))
            if chosen:
                variable.set(chosen)

        PixelButton(row, "BROWSE", browse, width=100, height=30, scale=2).pack(side="right")

    def _build_steam(self) -> tk.Frame:
        frame = self._screen("STEAM QUEST")
        row = self._row(frame, pady=2)
        self._label(row, "STEAM PATH").pack(side="left")
        self.steam_path = self._entry(row, width=34)
        self.steam_path.pack(side="left", padx=8, ipady=3)
        PixelButton(row, "DETECT", self.steam_detect, width=120, height=36,
                    scale=2).pack(side="left")
        def browse_steam():
            chosen = filedialog.askdirectory(parent=self.root, title="Select Steam library or steamapps folder")
            if chosen:
                self.steam_path.delete(0, "end")
                self.steam_path.insert(0, chosen)
        PixelButton(row, "BROWSE", browse_steam, width=100, height=36,
                    scale=2).pack(side="left", padx=4)

        row2 = self._row(frame, pady=2)
        self._label(row2, "NAME / APP ID").pack(side="left")
        self.steam_query = self._entry(row2, width=36)
        self.steam_query.pack(side="left", padx=8, ipady=3)
        self.steam_query.bind("<Return>", lambda _e: self.steam_search())
        PixelButton(row2, "SEARCH", self.steam_search, width=120, height=36,
                    scale=2).pack(side="left")

        self.steam_list = self._listbox(frame, height=3)
        self.steam_list.pack(side="top", fill="both", expand=True, padx=12, pady=4)

        details = self._row(frame, pady=2)
        self._label(details, "INSTALL FOLDER").pack(side="left")
        self.steam_install = self._entry(details, width=26)
        self.steam_install.pack(side="left", padx=4, ipady=3)
        self._label(details, "Blank uses the detected folder.", fg=MUTED).pack(side="left")

        mode_row = self._row(frame, pady=2)
        self.steam_installed = tk.BooleanVar(value=True)
        tk.Checkbutton(mode_row, text="INSTALLED MANIFEST (RECOMMENDED) · UNCHECK FOR LEGACY",
                       variable=self.steam_installed, bg=BG, fg=TEXT, selectcolor=PANEL_DARK,
                       activebackground=BG, activeforeground=TEXT,
                       font=self.font_small).pack(side="left")

        manual_row = self._row(frame, pady=2)
        self.steam_manual = tk.BooleanVar(value=False)
        tk.Checkbutton(manual_row, text="MANUAL SETUP (NO STEAM LOOKUP)",
                       variable=self.steam_manual, bg=BG, fg=TEXT, selectcolor=PANEL_DARK,
                       activebackground=BG, activeforeground=TEXT,
                       font=self.font_small).pack(side="left")
        self._label(manual_row, "GAME NAME").pack(side="left", padx=(8, 0))
        self.steam_name = self._entry(manual_row, width=22)
        self.steam_name.pack(side="left", padx=4, ipady=3)

        row3 = self._row(frame, pady=2)
        self._label(row3, "OVERRIDE EXE").pack(side="left")
        self.steam_override = self._entry(row3, width=20)
        self.steam_override.pack(side="left", padx=4, ipady=3)
        self._label(row3, "MIN").pack(side="left", padx=(4, 0))
        self.steam_minutes = self._entry(row3, width=4)
        self.steam_minutes.insert(0, str(config.QUEST_MINUTES))
        self.steam_minutes.pack(side="left", padx=4, ipady=3)
        self.steam_autoclose = tk.BooleanVar(value=config.AUTO_CLOSE)
        tk.Checkbutton(row3, text="AUTO-CLOSE", variable=self.steam_autoclose, bg=BG, fg=TEXT,
                       selectcolor=PANEL_DARK, activebackground=BG, activeforeground=TEXT,
                       font=self.font_small).pack(side="left", padx=4)
        PixelButton(row3, "DELETE", self.steam_delete, width=90, height=38,
                    color=RED, scale=2).pack(side="right", padx=(4, 0))
        PixelButton(row3, "CREATE & LAUNCH", self.steam_create, width=180, height=38,
                    color=GREEN, scale=2).pack(side="right")
        return frame

    def _on_show_steam(self):
        if not self.steam_path.get().strip():
            self.steam_detect()
        self.log("[*] Steam Quest writes a manifest and a game file into your Steam library.", "info")
        self.log("[*] Search for the base game, not a demo or DLC.", "info")

    def steam_detect(self):
        def done(path):
            if path and steam.is_steam_library(path):
                self.steam_path.delete(0, "end")
                self.steam_path.insert(0, str(path))
                self.log(f"[OK] Steam library: {path}", "ok")
            else:
                self.log("[!] Steam was not detected. Enter the path manually.", "warn")

        self.run_task("Detecting Steam", steam.get_steam_path, done)

    def steam_search(self):
        query = self.steam_query.get().strip()
        if not query:
            self.log("[!] Enter a game name or Steam app ID.", "warn")
            return

        def done(results):
            self.steam_results = results
            self.steam_list.delete(0, "end")
            if not results:
                self.log(f"[!] No Steam results match \"{query}\".", "warn")
                return
            for game in results:
                self.steam_list.insert("end", f"{game['name']} · app ID {game['id']}")
            self.steam_list.selection_set(0)
            found = f"{len(results)} {'result' if len(results) == 1 else 'results'}"
            self.log(f"[OK] Found {found}.", "ok")

        if query.isascii() and query.isdigit() and int(query) > 0:
            done([{"id": int(query), "name": f"App {int(query)}"}])
        else:
            self.run_task(f"Searching Steam for '{query}'", lambda: steam.search_steam_games(query), done)

    def steam_create(self):
        if self._guard_busy():
            return
        raw_path = self.steam_path.get().strip()
        sel = self.steam_list.curselection()
        if not raw_path:
            self.log("[!] Set STEAM PATH first.", "warn")
            return
        if self.steam_manual.get():
            self._steam_create_manual(Path(raw_path))
            return
        if not sel:
            self.log("[!] Search and select a game first.", "warn")
            return
        steam_path = Path(raw_path)
        if not steam.is_steam_library(steam_path):
            self.log(
                f"[!] Steam library not found: {steam_path}. Check STEAM PATH.",
                "warn",
            )
            return
        game = self.steam_results[sel[0]]
        appid = int(game["id"])
        override = self.steam_override.get().strip()
        install_override = self.steam_install.get().strip()
        self.log(f"[*] Selected {game['name']} (Steam app ID {appid}).", "info")

        def got_info(info):
            if not info:
                # CLI asks for these interactively; GUI falls back to the search
                # result name and the override field.
                self.log("[!] Could not fetch Steam app info.", "warn")
                self.log("[*] Using the search name. Set OVERRIDE EXE to the real path.", "info")
                info = {"name": game["name"], "installdir": game["name"],
                        "executable": "Game.exe", "depot_id": None}
                known = steam.known_steam_app(appid)
                if known:
                    info.update(known)
            else:
                info = dict(info)
            if override:
                info["executable"] = override.replace("\\", "/")
            else:
                info["executable"] = steam.resolve_steam_executable(appid, info, db=self.db)
            if install_override:
                info["installdir"] = install_override
            info["installdir"] = steam.sanitize_installdir(info["installdir"])
            self._steam_confirm_and_write(steam_path, appid, info)

        self.run_task(f"Fetching Steam app info for {appid}",
                      lambda: steam.fetch_steam_app_info(appid), got_info)

    def _steam_create_manual(self, steam_path: Path):
        """Create the Steam files from typed values, without any Steam lookup."""
        if not steam.is_steam_library(steam_path):
            self.log(f"[!] Steam library not found: {steam_path}. Check STEAM PATH.", "warn")
            return
        sel = self.steam_list.curselection()
        query = self.steam_query.get().strip()
        if query.isascii() and query.isdigit():
            raw_id = query
        elif sel:
            raw_id = self.steam_results[sel[0]]["id"]
        else:
            raw_id = ""
        try:
            info = steam.manual_steam_info(
                raw_id, self.steam_install.get(), self.steam_override.get(),
                self.steam_name.get(),
            )
        except ValueError as e:
            self.log(f"[!] {e}", "warn")
            return
        self.log(f"[*] Manual setup for Steam app ID {int(raw_id)}.", "info")
        self._steam_confirm_and_write(steam_path, int(raw_id), info)

    def _steam_confirm_and_write(self, steam_path: Path, appid: int, info: dict):
        try:
            fake_exe_path = steam.steam_fake_exe_path(steam_path, info["installdir"], info["executable"])
        except ValueError as e:
            self.log(str(e), "err")
            return
        acf_path = steam.steamapps_path(steam_path) / f"appmanifest_{appid}.acf"
        manifest_mode = "installed" if self.steam_installed.get() else "legacy"
        warn = "" if steam.is_steam_library(steam_path) else "\n\nSteam library not found. Check STEAM PATH."
        overwrite_note = ("\n\nExisting files at these paths will be replaced."
                          if (acf_path.exists() or fake_exe_path.exists()) else "")

        try:
            mins = float(self.steam_minutes.get().strip())
            if mins <= 0:
                mins = config.QUEST_MINUTES
        except ValueError:
            mins = config.QUEST_MINUTES
        auto_close = self.steam_autoclose.get()

        if not messagebox.askyesno(
            "Orbifier - Steam Quest",
            f"Name: {info['name']}\nInstall folder: {info['installdir']}\n"
            f"Executable: {info['executable']}\n\nManifest: {acf_path}\n"
            f"Manifest mode: {manifest_mode.title()}\n"
            f"Game file: {fake_exe_path}\n"
            f"Timer: {mins:g} minutes  ·  Auto-close: {'Yes' if auto_close else 'No'}{warn}{overwrite_note}\n\n"
            "Create and launch?",
            parent=self.root,
        ):
            self.log("[!] Launch cancelled.", "warn")
            return
        faker = self.faker
        duration_s = max(1.0, float(mins) * 60.0)
        start_time = time.time()

        def work():
            acf = steam.generate_appmanifest(appid, info["name"], info["installdir"],
                                             steam_path, depot_id=info.get("depot_id"),
                                             manifest_mode=manifest_mode)
            if not acf:
                ui.print_color("[ERROR] Could not create the Steam manifest.", Colors.RED)
                return False
            if not steam.create_steam_fake_exe(faker, fake_exe_path, info["executable"]):
                acf.unlink(missing_ok=True)
                return False
            return faker.launch_executable(
                fake_exe_path,
                duration_s=duration_s,
                start_time=start_time,
                auto_close=auto_close,
                announce=False,
            )

        def done(proc):
            if not proc:
                # launch_executable() already reported the reason. Roll the
                # created setup back so a dead copy does not linger.
                steam.delete_steam_game(steam_path, appid, info["installdir"],
                                        info["executable"])
                self.log(f"[!] {info['name']} did not start. The Steam files were removed.", "warn")
                return
            self._track_quest(fake_exe_path, proc, duration_s=duration_s, auto_close=auto_close,
                              cleanup_root=steam.steamapps_path(steam_path) / "common")
            self.log(f"[OK] Launched {info['name']} through Steam.", "ok")
            self.log("[!] Discord must be running for detection to work.", "warn")
            self.log(self._keep_running_hint(), "info")

        self.run_task("Preparing Steam files", work, done)

    def steam_delete(self):
        if self._guard_busy():
            return
        raw_path = self.steam_path.get().strip()
        sel = self.steam_list.curselection()
        if not raw_path:
            self.log("[!] Set STEAM PATH first.", "warn")
            return
        manual_id = self.steam_query.get().strip()
        if self.steam_manual.get() and not sel and manual_id.isascii() and manual_id.isdigit():
            typed_name = self.steam_name.get().strip() or f"App {int(manual_id)}"
            self.steam_results = [{"id": int(manual_id), "name": typed_name}]
            sel = (0,)
        if not sel:
            self.log("[!] Search and select a game first.", "warn")
            return
        steam_path = Path(raw_path)
        game = self.steam_results[sel[0]]
        appid = int(game["id"])
        override = self.steam_override.get().strip()
        install_override = self.steam_install.get().strip()

        name = game["name"]
        installdir = install_override or name
        executable = override or "Game.exe"
        known = steam.known_steam_app(appid)
        if known:
            name = known["name"]
            if not install_override:
                installdir = known["installdir"]
            if not override:
                executable = known["executable"]
        elif not override and self.db is not None:
            executable = steam.resolve_steam_executable(
                appid, {"installdir": installdir, "executable": executable}, db=self.db,
            )

        installdir = steam.sanitize_installdir(installdir)
        try:
            fake_exe_path = steam.steam_fake_exe_path(steam_path, installdir, executable)
        except ValueError as e:
            self.log(str(e), "err")
            return
        acf_path = steam.steamapps_path(steam_path) / f"appmanifest_{appid}.acf"
        install_dir = steam.steamapps_path(steam_path) / "common" / installdir

        acf_exists = acf_path.exists()
        exe_exists = fake_exe_path.exists()
        folder_exists = install_dir.exists()

        if not (acf_exists or exe_exists or folder_exists):
            self.log(f"[!] No Steam files found for {name} (app ID {appid}).", "warn")
            return

        msg = (
            f"Delete the Steam setup for {name} (app ID {appid})?\n\n"
            f"Manifest: {acf_path} ({'found' if acf_exists else 'not found'})\n"
            f"Game file: {fake_exe_path} ({'found' if exe_exists else 'not found'})\n"
            f"Folder: {install_dir} ({'found' if folder_exists else 'not found'})\n\n"
            "The manifest and game file will be deleted."
        )
        if not messagebox.askyesno("Orbifier - Delete Steam Files", msg, parent=self.root):
            self.log("[!] Delete cancelled.", "warn")
            return

        def work():
            # Stop any running quest for this exe first
            for q in list(self.quests.quests):
                if q.exe_path and Path(q.exe_path).resolve() == fake_exe_path.resolve():
                    self.quests.stop(q)
            return steam.delete_steam_game(steam_path, appid, installdir, executable)

        def done(res):
            deleted_any = False
            if res.get("manifest") and res["manifest"][1]:
                self.log(f"[OK] Deleted manifest: {res['manifest'][0].name}.", "ok")
                deleted_any = True
            if res.get("executable") and res["executable"][1]:
                self.log(f"[OK] Deleted game file: {res['executable'][0].name}.", "ok")
                deleted_any = True
            if res.get("folder") and res["folder"][1]:
                self.log(f"[OK] Removed empty folder: {res['folder'][0].name}.", "ok")
                deleted_any = True
            if not deleted_any:
                self.log("[*] No Steam files were deleted.", "info")

        self.run_task(f"Deleting {name}", work, done)

    # ── Active quests ─────────────────────────────────────────────────────────
    def _build_active(self) -> tk.Frame:
        frame = self._screen("ACTIVE QUESTS", active_button=False)
        self.active_quests = QuestPanel(frame, self, max_rows=8)
        self.active_quests.pack(side="top", fill="both", expand=True, padx=12, pady=(0, 8))
        self.quest_panels.append(self.active_quests)
        return frame

    def _track_quest(
        self,
        exe_path: Path,
        proc,
        duration_s: float | None = None,
        auto_close: bool = True,
        cleanup_root: Path | None = None,
    ) -> None:
        """Register a launched game process in the ACTIVE QUESTS panels."""
        if not proc:
            return
        register_launched(
            self.quests, self.faker, exe_path, proc,
            duration_s=duration_s if duration_s is not None else self.quests.duration,
            auto_close=auto_close,
            cleanup_root=cleanup_root,
        )
        self._refresh_quests()

    def _refresh_quests(self) -> None:
        for panel in self.quest_panels:
            panel.refresh()

    def _tick_quests(self):
        # Auto-stop completed quests when auto-close is enabled; files are only
        # removed when AUTO_CLEAN is on.
        auto_done = [
            q for q in list(self.quests.quests)
            if getattr(q, "auto_close", True) and self.quests.status(q) == DONE
        ]
        if auto_done:
            self._stop_quests(auto_done)
            for q in auto_done:
                if config.AUTO_CLEAN:
                    self.log(f"[OK] {q.name} finished. Process closed and files removed.", "ok")
                else:
                    self.log(f"[OK] {q.name} finished. Process closed; files kept.", "ok")

        if config.AUTO_CLEAN:
            stopped = [q for q in list(self.quests.quests)
                       if self.quests.status(q) == STOPPED]
            if stopped:
                self._stop_quests(stopped)

        self._refresh_quests()
        self.root.after(1000, self._tick_quests)

    def stop_quest(self, qid: int) -> None:
        quest = self.quests.get(qid)
        if quest is not None:
            self._stop_quests([quest])

    def stop_all_quests(self) -> None:
        if not self.quests.quests:
            self.log("[!] No active quests to stop.", "warn")
            return
        self._stop_quests(list(self.quests.quests))

    def _stop_quests_for_exit(self) -> None:
        """Stop every quest on shutdown when the setting asks for it."""
        if not config.CLOSE_QUESTS_ON_EXIT:
            return
        self.quests.stop_all(clean_files=config.AUTO_CLEAN)

    def _stop_quests(self, quests) -> None:
        """Drop the rows now; terminate the processes and delete the exes off-thread."""
        for quest in quests:
            self.quests.remove(quest)
        self._refresh_quests()
        tracker = self.quests
        clean_files = config.AUTO_CLEAN

        def worker():
            for quest in quests:
                tracker.cleanup(quest, clean_files=clean_files)
                self.post(lambda n=quest.name: self.log(f"[OK] Stopped {n}.", "ok"))

        threading.Thread(target=worker, daemon=True).start()

    # ── Credits ───────────────────────────────────────────────────────────────
    def _build_credits(self) -> tk.Frame:
        frame = self._screen("CREDITS")
        row = tk.Frame(frame, bg=BG)
        row.pack(side="bottom", fill="x", padx=12, pady=(0, 10))
        PixelButton(row, "SUPPORT ON KO-FI", lambda: webbrowser.open(config.KOFI_URL),
                    width=300, height=40, color=MAGENTA, scale=2).pack(side="left")
        self._label(row, config.KOFI_URL).pack(side="left", padx=12)
        border = tk.Frame(frame, bg=BORDER, padx=PX, pady=PX)
        border.pack(side="top", fill="both", expand=True, padx=12, pady=(0, 8))
        text = tk.Text(border, bg=PANEL_DARK, fg=TEXT, font=self.font_small,
                       relief="flat", bd=0, padx=8, pady=4, wrap="word",
                       highlightthickness=0, cursor="arrow")
        text.pack(fill="both", expand=True)
        text.insert("1.0", ui.credits_text(ui._NoColors, enter_prompt=False).strip("\n"))
        text.configure(state="disabled")
        return frame

    # ── Updater ───────────────────────────────────────────────────────────────
    def _start_update_check(self):
        if not getattr(sys, "frozen", False):
            self.log("[*] Update check skipped: running from source.", "muted")
            return
        self.log("[*] Checking for updates...", "muted")
        self.run_task("Checking for updates", auto_update,
                      lambda _r: self.log("[OK] Update check complete.", "muted"))


def run_gui() -> None:
    """Create the Orbifier window and run the Tk main loop."""
    root = tk.Tk()
    OrbifierApp(root, check_updates=config.CHECK_UPDATES)
    root.mainloop()
