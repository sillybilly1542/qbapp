#!/usr/bin/env python3
"""
QBReader-style terminal quiz game.
Navigate with arrow keys, Enter to select, Space to buzz.
"""

import curses
import json
import os
import re
import time
import random
import threading
from pathlib import Path
from difflib import SequenceMatcher

# ── Data directory ───────────────────────────────────────────────────────────
SCRIPT_DIR = Path(__file__).parent.resolve()
DATA_DIR = Path.home() / ".qbreader_game"
SETTINGS_FILE = DATA_DIR / "settings.json"

DEFAULT_SETTINGS = {
    "reading_speed": 0.4,
    "theme": "dark",
    "rebuzz": False,
}

# ── Helpers ───────────────────────────────────────────────────────────────────

def ensure_data_dir():
    DATA_DIR.mkdir(exist_ok=True)

def load_settings():
    ensure_data_dir()
    if SETTINGS_FILE.exists():
        try:
            with open(SETTINGS_FILE) as f:
                s = json.load(f)
            for k, v in DEFAULT_SETTINGS.items():
                s.setdefault(k, v)
            return s
        except Exception:
            pass
    return dict(DEFAULT_SETTINGS)

def save_settings(settings):
    ensure_data_dir()
    with open(SETTINGS_FILE, "w") as f:
        json.dump(settings, f, indent=2)

def list_question_sets():
    ensure_data_dir()
    seen_stems = set()
    sets = []
    for p in sorted(DATA_DIR.glob("*.json")):
        if p.name == "settings.json":
            continue
        sets.append(p)
        seen_stems.add(p.stem)
    for p in sorted(SCRIPT_DIR.glob("*.json")):
        if p.stem == "settings" or p.stem in seen_stems:
            continue
        sets.append(p)
        seen_stems.add(p.stem)
    return sets

def load_question_set(path):
    with open(path) as f:
        data = json.load(f)
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and "tossups" in data:
        return data["tossups"]
    return []

def save_question_set(path, questions):
    with open(path, "w") as f:
        json.dump({"tossups": questions}, f, indent=2)

def strip_html(text):
    return re.sub(r"<[^>]+>", "", text or "")

_IGNORE_ALTS = {"either", "both", "any", "all", "the answer", "these"}

def extract_answer_targets(answer_raw):
    underlined = re.findall(r"<u>(.*?)</u>", answer_raw or "", re.IGNORECASE | re.DOTALL)
    targets = []
    seen = set()
    for u in underlined:
        clean = strip_html(u).strip()
        if clean and clean.lower() not in seen:
            targets.append(clean)
            seen.add(clean.lower())
    bracket_alts = re.findall(r"\[(?:or|accept)\s+([^\]]+)\]", answer_raw or "", re.IGNORECASE)
    for alt in bracket_alts:
        clean = strip_html(alt).strip()
        if clean and clean.lower() not in seen and clean.lower() not in _IGNORE_ALTS:
            targets.append(clean)
            seen.add(clean.lower())
    if not targets:
        plain = strip_html(answer_raw).strip()
        plain = re.sub(r"\(.*?\)", "", plain).strip()
        plain = re.sub(r"\[.*?\]", "", plain).strip()
        if plain and plain.lower() not in seen:
            targets.append(plain)
    return targets

def fuzzy_match(user_input, targets, threshold=0.75):
    user = user_input.strip().lower()
    for t in targets:
        t_clean = t.strip().lower()
        if user == t_clean:
            return True
        if user in t_clean or t_clean in user:
            return True
        ratio = SequenceMatcher(None, user, t_clean).ratio()
        if ratio >= threshold:
            return True
    return False

def find_power_mark(text):
    words = text.split()
    combined = ""
    for i, w in enumerate(words):
        combined += w + " "
        if "(*)" in combined:
            return i
    return None

def clean_question_text(text):
    return strip_html(text)

# ── Colors ────────────────────────────────────────────────────────────────────

def init_colors():
    curses.start_color()
    curses.use_default_colors()
    curses.init_pair(1, curses.COLOR_WHITE,  -1)
    curses.init_pair(2, curses.COLOR_CYAN,   -1)
    curses.init_pair(3, curses.COLOR_GREEN,  -1)
    curses.init_pair(4, curses.COLOR_RED,    -1)
    curses.init_pair(5, curses.COLOR_YELLOW, -1)
    curses.init_pair(6, 8,                   -1)
    curses.init_pair(7, curses.COLOR_BLACK,  curses.COLOR_CYAN)
    curses.init_pair(8, curses.COLOR_BLACK,  curses.COLOR_WHITE)
    curses.init_pair(9, curses.COLOR_YELLOW, -1)

def C_NORMAL():  return curses.color_pair(1)
def C_ACCENT():  return curses.color_pair(2)
def C_OK():      return curses.color_pair(3)
def C_ERR():     return curses.color_pair(4)
def C_WARN():    return curses.color_pair(5)
def C_DIM():     return curses.color_pair(6)
def C_TITLE():   return curses.color_pair(7)
def C_SEL():     return curses.color_pair(8)
def C_POWER():   return curses.color_pair(9)

# ── Drawing helpers ───────────────────────────────────────────────────────────

def safe_addstr(win, y, x, text, attr=0):
    try:
        h, w = win.getmaxyx()
        if y < 0 or y >= h or x < 0 or x >= w:
            return
        max_len = w - x - 1
        if max_len <= 0:
            return
        win.addstr(y, x, text[:max_len], attr)
    except curses.error:
        pass

def draw_box(win, y, x, h, w, title="", color=None):
    attr = color or curses.color_pair(2)
    try:
        win.attron(attr)
        win.addch(y,     x,     curses.ACS_ULCORNER)
        win.addch(y,     x+w-1, curses.ACS_URCORNER)
        win.addch(y+h-1, x,     curses.ACS_LLCORNER)
        win.addch(y+h-1, x+w-1, curses.ACS_LRCORNER)
        for i in range(1, w-1):
            win.addch(y,     x+i, curses.ACS_HLINE)
            win.addch(y+h-1, x+i, curses.ACS_HLINE)
        for i in range(1, h-1):
            win.addch(y+i, x,     curses.ACS_VLINE)
            win.addch(y+i, x+w-1, curses.ACS_VLINE)
        win.attroff(attr)
    except curses.error:
        pass
    if title:
        safe_addstr(win, y, x+2, " " + title + " ", attr | curses.A_BOLD)

def draw_title_bar(win, text):
    h, w = win.getmaxyx()
    bar = text.center(w)
    safe_addstr(win, 0, 0, bar, C_TITLE() | curses.A_BOLD)

def draw_status_bar(win, left="", right=""):
    h, w = win.getmaxyx()
    bar = left.ljust(w - len(right) - 1) + right
    safe_addstr(win, h-1, 0, bar[:w-1], C_TITLE())

def center_text(win, y, text, attr=0):
    _, w = win.getmaxyx()
    x = max(0, (w - len(text)) // 2)
    safe_addstr(win, y, x, text, attr)

def wrap_words(text, width):
    words = text.split()
    lines = []
    current = ""
    for word in words:
        if not current:
            current = word
        elif len(current) + 1 + len(word) <= width:
            current += " " + word
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines

def input_box(stdscr, prompt, y=None, x=None, width=50, prefill=""):
    h, w = stdscr.getmaxyx()
    if y is None:
        y = h // 2
    if x is None:
        x = max(0, (w - width - 4) // 2)
    bh, bw = 3, width + 4
    draw_box(stdscr, y-1, x, bh, bw, title=prompt, color=C_ACCENT())
    curses.curs_set(1)
    result = list(prefill)
    safe_addstr(stdscr, y, x+2, prefill, C_NORMAL())
    stdscr.move(y, x+2+len(result))
    stdscr.refresh()
    while True:
        ch = stdscr.getch()
        if ch in (curses.KEY_ENTER, 10, 13):
            break
        elif ch == 27:
            curses.curs_set(0)
            return None
        elif ch in (curses.KEY_BACKSPACE, 127, 8):
            if result:
                result.pop()
                stdscr.move(y, x+2)
                stdscr.addstr(" " * min(width, w - x - 3))
                stdscr.move(y, x+2)
                safe_addstr(stdscr, y, x+2, "".join(result), C_NORMAL())
                stdscr.move(y, x+2+len(result))
                stdscr.refresh()
        elif 32 <= ch <= 126:
            if len(result) < width:
                result.append(chr(ch))
                safe_addstr(stdscr, y, x+2, "".join(result), C_NORMAL())
                stdscr.move(y, x+2+len(result))
                stdscr.refresh()
    curses.curs_set(0)
    return "".join(result).strip()

def message_box(stdscr, lines, title="", color=None, wait=True):
    h, w = stdscr.getmaxyx()
    bw = min(w - 4, max(40, max(len(l) for l in lines) + 6))
    bh = len(lines) + 4
    by = (h - bh) // 2
    bx = (w - bw) // 2
    attr = color or C_ACCENT()
    win = curses.newwin(bh, bw, by, bx)
    win.bkgd(" ", C_NORMAL())
    draw_box(win, 0, 0, bh, bw, title=title, color=attr)
    for i, line in enumerate(lines):
        lx = max(1, (bw - len(line)) // 2)
        safe_addstr(win, i+2, lx, line, C_NORMAL())
    if wait:
        safe_addstr(win, bh-2, max(1,(bw-17)//2), "[ Press any key ]", C_DIM())
    win.refresh()
    if wait:
        win.getch()
    return win

# ── Menu ──────────────────────────────────────────────────────────────────────

def draw_menu(stdscr, title, items, selected, subtitle=""):
    stdscr.clear()
    h, w = stdscr.getmaxyx()
    draw_title_bar(stdscr, title)
    draw_status_bar(stdscr, "  Arrow keys to navigate  Enter to select  Q to quit")
    if subtitle:
        center_text(stdscr, 2, subtitle, C_DIM())
    start_y = max(4, (h - len(items) * 2) // 2)
    for i, item in enumerate(items):
        y = start_y + i * 2
        if i == selected:
            center_text(stdscr, y, "  >> " + item + "  ", C_SEL() | curses.A_BOLD)
        else:
            center_text(stdscr, y, "     " + item + "   ", C_NORMAL())
    stdscr.refresh()

def menu(stdscr, title, items, subtitle=""):
    selected = 0
    while True:
        draw_menu(stdscr, title, items, selected, subtitle)
        key = stdscr.getch()
        if key in (curses.KEY_UP, ord("k")):
            selected = (selected - 1) % len(items)
        elif key in (curses.KEY_DOWN, ord("j")):
            selected = (selected + 1) % len(items)
        elif key in (curses.KEY_ENTER, 10, 13):
            return selected
        elif key in (ord("q"), ord("Q")):
            return -1

# ── Main Menu ─────────────────────────────────────────────────────────────────

ASCII_LOGO = [
    "  ██████╗ ██████╗ ██████╗ ███████╗ █████╗ ██████╗ ███████╗██████╗  ",
    " ██╔═══██╗██╔══██╗██╔══██╗██╔════╝██╔══██╗██╔══██╗██╔════╝██╔══██╗ ",
    " ██║   ██║██████╔╝██████╔╝█████╗  ███████║██║  ██║█████╗  ██████╔╝ ",
    " ██║▄▄ ██║██╔══██╗██╔══██╗██╔══╝  ██╔══██║██║  ██║██╔══╝  ██╔══██╗ ",
    "  ╚██████╔╝██████╔╝██║  ██║███████╗██║  ██║██████╔╝███████╗██║  ██║ ",
    "   ╚══▀▀═╝ ╚═════╝ ╚═╝  ╚═╝╚══════╝╚═╝  ╚═╝╚═════╝ ╚══════╝╚═╝  ╚═╝ ",
]

def draw_main_menu(stdscr, selected):
    stdscr.clear()
    h, w = stdscr.getmaxyx()
    draw_title_bar(stdscr, "  QBReader  --  Terminal Quiz Bowl  ")
    draw_status_bar(stdscr, "  up/down Navigate   Enter Select   Q Quit")
    logo_start = 2
    for i, line in enumerate(ASCII_LOGO):
        if logo_start + i < h - 2:
            center_text(stdscr, logo_start + i, line, C_ACCENT() | curses.A_BOLD)
    items = ["Play", "+ Manage Question Sets", "Settings", "Quit"]
    menu_start = logo_start + len(ASCII_LOGO) + 2
    for i, item in enumerate(items):
        y = menu_start + i * 2
        if y >= h - 2:
            break
        if i == selected:
            center_text(stdscr, y, "  >> " + item + "  ", C_SEL() | curses.A_BOLD)
        else:
            center_text(stdscr, y, "     " + item + "  ", C_NORMAL())
    stdscr.refresh()

def main_menu(stdscr):
    selected = 0
    while True:
        draw_main_menu(stdscr, selected)
        key = stdscr.getch()
        if key in (curses.KEY_UP, ord("k")):
            selected = (selected - 1) % 4
        elif key in (curses.KEY_DOWN, ord("j")):
            selected = (selected + 1) % 4
        elif key in (curses.KEY_ENTER, 10, 13):
            return selected
        elif key in (ord("q"), ord("Q")):
            return 3

# ── Settings ──────────────────────────────────────────────────────────────────

def settings_menu(stdscr, settings):
    PRESET_SPEEDS = [
        ("Slow        (0.6s/word)",  0.6),
        ("Medium      (0.4s/word)",  0.4),
        ("Fast        (0.25s/word)", 0.25),
        ("Very Fast   (0.15s/word)", 0.15),
        ("Custom...",                None),
    ]
    cursor = 0
    NUM_ROWS = 2

    while True:
        stdscr.clear()
        h, w = stdscr.getmaxyx()
        draw_title_bar(stdscr, "  Settings  ")
        draw_status_bar(stdscr, "  up/down Navigate   Enter to change   Q/Esc back")

        current_speed = settings.get("reading_speed", 0.4)
        rebuzz_on     = settings.get("rebuzz", False)

        speed_label = next(
            (s[0].strip() for s in PRESET_SPEEDS
             if s[1] is not None and abs(s[1] - current_speed) < 0.001),
            "Custom (" + str(current_speed) + "s/word)"
        )
        rebuzz_label = "ON  (wrong buzz resumes reading)" if rebuzz_on else "OFF (wrong buzz ends question)"

        rows = [
            ("Reading Speed", speed_label),
            ("Rebuzz",        rebuzz_label),
        ]

        bw = min(w - 4, 64)
        bx = (w - bw) // 2
        by = 3
        draw_box(stdscr, by, bx, NUM_ROWS * 3 + 4, bw, title="Game Settings", color=C_ACCENT())

        for i, (label, val) in enumerate(rows):
            ry = by + 2 + i * 3
            row_attr = (C_SEL() | curses.A_BOLD) if i == cursor else (C_ACCENT() | curses.A_BOLD)
            marker = ">> " if i == cursor else "   "
            safe_addstr(stdscr, ry,   bx+2, marker + label, row_attr)
            safe_addstr(stdscr, ry+1, bx+6, "->  " + val,   C_NORMAL())

        stdscr.refresh()
        key = stdscr.getch()

        if key in (ord("q"), ord("Q"), 27):
            save_settings(settings)
            return
        elif key in (curses.KEY_UP, ord("k")):
            cursor = (cursor - 1) % NUM_ROWS
        elif key in (curses.KEY_DOWN, ord("j")):
            cursor = (cursor + 1) % NUM_ROWS
        elif key in (curses.KEY_ENTER, 10, 13):
            if cursor == 0:
                speed_labels = [s[0] for s in PRESET_SPEEDS]
                idx = menu(stdscr, "Select Reading Speed", speed_labels)
                if idx >= 0:
                    chosen_val = PRESET_SPEEDS[idx][1]
                    if chosen_val is None:
                        raw = input_box(stdscr, "Seconds per word (e.g. 0.3)", width=30)
                        if raw:
                            try:
                                val = float(raw)
                                if 0.05 <= val <= 5.0:
                                    settings["reading_speed"] = round(val, 3)
                                else:
                                    message_box(stdscr, ["Enter a value between 0.05 and 5.0"],
                                                title="Out of range", color=C_WARN())
                            except ValueError:
                                message_box(stdscr, ["Not a valid number."],
                                            title="Error", color=C_ERR())
                    else:
                        settings["reading_speed"] = chosen_val
            elif cursor == 1:
                settings["rebuzz"] = not settings.get("rebuzz", False)
            save_settings(settings)

# ── Question Set Manager ──────────────────────────────────────────────────────

def manage_sets_menu(stdscr):
    while True:
        sets = list_question_sets()
        items = [p.stem for p in sets] + ["[ + Create New Set ]"]
        idx = menu(stdscr, "Manage Question Sets", items,
                   subtitle="Select a set to edit/delete, or create a new one")
        if idx == -1:
            return
        if idx == len(sets):
            name = input_box(stdscr, "New Set Name", width=40)
            if name:
                safe = re.sub(r"[^\w\-]", "_", name)
                path = DATA_DIR / (safe + ".json")
                if path.exists():
                    message_box(stdscr, ["'" + safe + "' already exists!"],
                                title="Error", color=C_ERR())
                else:
                    save_question_set(path, [])
                    edit_set(stdscr, path)
        else:
            edit_set(stdscr, sets[idx])

def edit_set(stdscr, path):
    while True:
        questions = load_question_set(path)
        items = [
            "[ + Add Questions (paste JSON) ]",
            "[ Rename Set ]",
            "[ Delete Set ]",
            "[ Back ]",
        ]
        info = path.stem + "  --  " + str(len(questions)) + " question(s)"
        idx = menu(stdscr, "Edit: " + path.stem, items, subtitle=info)
        if idx == -1 or idx == 3:
            return
        elif idx == 0:
            add_questions_ui(stdscr, path)
        elif idx == 1:
            new_name = input_box(stdscr, "New Name", prefill=path.stem, width=40)
            if new_name:
                safe = re.sub(r"[^\w\-]", "_", new_name)
                new_path = path.parent / (safe + ".json")
                path.rename(new_path)
                path = new_path
        elif idx == 2:
            confirm = menu(stdscr, "Delete '" + path.stem + "'?",
                           ["Cancel", "Yes, delete it"])
            if confirm == 1:
                path.unlink()
                return

def add_questions_ui(stdscr, path):
    stdscr.clear()
    h, w = stdscr.getmaxyx()
    draw_title_bar(stdscr, "  Add Questions to: " + path.stem + "  ")
    draw_status_bar(stdscr, "  Paste JSON then press Ctrl+D to finish  |  Esc to cancel")
    instructions = [
        "Paste your QBreader JSON below.",
        "Accepted formats:",
        '  {"tossups": [...]}  or  a raw [...] array',
        "",
        "Press Ctrl+D or Ctrl+G when done. Esc to cancel.",
    ]
    for i, line in enumerate(instructions):
        safe_addstr(stdscr, 2 + i, 2, line, C_DIM())
    safe_addstr(stdscr, 2 + len(instructions) + 1, 2, "JSON Input:", C_ACCENT() | curses.A_BOLD)
    input_y = 2 + len(instructions) + 2
    stdscr.refresh()
    curses.curs_set(1)
    lines = []
    cy = input_y
    while cy < h - 2:
        stdscr.move(cy, 2)
        stdscr.clrtoeol()
        stdscr.refresh()
        try:
            line_bytes = []
            while True:
                ch = stdscr.getch()
                if ch in (4, 7):
                    curses.curs_set(0)
                    _parse_and_save_questions(stdscr, "\n".join(lines), path)
                    return
                elif ch == 27:
                    curses.curs_set(0)
                    return
                elif ch in (curses.KEY_ENTER, 10, 13):
                    lines.append("".join(line_bytes))
                    break
                elif ch in (curses.KEY_BACKSPACE, 127, 8):
                    if line_bytes:
                        line_bytes.pop()
                        stdscr.move(cy, 2)
                        stdscr.clrtoeol()
                        safe_addstr(stdscr, cy, 2, "".join(line_bytes), C_NORMAL())
                        stdscr.move(cy, 2 + len(line_bytes))
                        stdscr.refresh()
                elif 32 <= ch <= 126:
                    line_bytes.append(chr(ch))
                    safe_addstr(stdscr, cy, 2, "".join(line_bytes), C_NORMAL())
                    stdscr.move(cy, 2 + len(line_bytes))
                    stdscr.refresh()
        except Exception:
            break
        cy += 1
    curses.curs_set(0)
    _parse_and_save_questions(stdscr, "\n".join(lines), path)

def _parse_and_save_questions(stdscr, raw, path):
    try:
        data = json.loads(raw)
        if isinstance(data, list):
            new_qs = data
        elif isinstance(data, dict) and "tossups" in data:
            new_qs = data["tossups"]
        else:
            raise ValueError("Unrecognized format")
        existing = load_question_set(path)
        existing.extend(new_qs)
        save_question_set(path, existing)
        message_box(stdscr,
                    ["Added " + str(len(new_qs)) + " question(s).",
                     "Total: " + str(len(existing)) + " in '" + path.stem + "'."],
                    title="Success", color=C_OK())
    except Exception as e:
        message_box(stdscr, ["Could not parse JSON.", str(e)[:60]],
                    title="Parse Error", color=C_ERR())

# ── Play ──────────────────────────────────────────────────────────────────────

def select_sets_to_play(stdscr):
    sets = list_question_sets()
    if not sets:
        message_box(stdscr, ["No question sets found.",
                              "Go to 'Manage Question Sets' to add some."],
                    title="No Sets", color=C_WARN())
        return []

    selected = set()
    cursor = 0

    while True:
        stdscr.clear()
        h, w = stdscr.getmaxyx()
        draw_title_bar(stdscr, "  Select Question Sets  ")
        draw_status_bar(stdscr, "  Space toggle   A toggle all   Enter play   Q cancel")
        center_text(stdscr, 2, "Choose one or more sets to play from:", C_DIM())

        # ----- centered grid layout -----

        rows_per_col = max(1, (h - 8) // 2)

        labels = []
        max_width = 0

        for i, p in enumerate(sets):
            check = "[x]" if i in selected else "[ ]"
            count = len(load_question_set(p))
            label = f"{check} {p.stem} ({count})"
            labels.append(label)
            max_width = max(max_width, len(label))

        num_cols = (len(sets) + rows_per_col - 1) // rows_per_col

        col_width = max_width + 6
        grid_width = num_cols * col_width

        start_x = max(0, (w - grid_width) // 2)
        start_y = 4

        for i, p in enumerate(sets):
            row = i % rows_per_col
            col = i // rows_per_col

            y = start_y + row * 2
            x = start_x + col * col_width

            label = labels[i]

            if i == cursor:
                safe_addstr(
                    stdscr,
                    y,
                    x,
                    label.ljust(col_width - 1),
                    C_SEL() | curses.A_BOLD,
                )
            else:
                attr = C_ACCENT() if i in selected else C_NORMAL()
                safe_addstr(
                    stdscr,
                    y,
                    x,
                    label.ljust(col_width - 1),
                    attr,
                )
        if selected:
            total = sum(len(load_question_set(sets[i])) for i in selected)
            center_text(stdscr, h-3,
                        "Selected: " + str(len(selected)) + " set(s), " + str(total) + " questions",
                        C_OK())

        stdscr.refresh()
        key = stdscr.getch()

        if key in (curses.KEY_UP, ord("k")):
            cursor = (cursor - 1) % len(sets)

        elif key in (curses.KEY_DOWN, ord("j")):
            cursor = (cursor + 1) % len(sets)

        elif key in (curses.KEY_LEFT, ord("h")):
            cursor = max(0, cursor - rows_per_col)

        elif key in (curses.KEY_RIGHT, ord("l")):
            cursor = min(len(sets) - 1, cursor + rows_per_col)
        elif key == ord(" "):
            if cursor in selected:
                selected.discard(cursor)
            else:
                selected.add(cursor)
        elif key in (curses.KEY_ENTER, 10, 13):
            if not selected:
                selected.add(cursor)
            return [sets[i] for i in sorted(selected)]
        elif key in (ord("a"), ord("A")):
            if len(selected) == len(sets):
                selected.clear()
            else:
                selected = set(range(len(sets)))
        elif key in (ord("q"), ord("Q"), 27):
            return []

def play_session(stdscr, settings):
    paths = select_sets_to_play(stdscr)
    if not paths:
        return
    all_questions = []
    for p in paths:
        all_questions.extend(load_question_set(p))
    if not all_questions:
        message_box(stdscr, ["The selected sets have no questions."],
                    title="Empty", color=C_WARN())
        return
    random.shuffle(all_questions)
    score = 0
    correct = 0
    wrong = 0
    dead = 0
    for qi, question in enumerate(all_questions):
        result = play_tossup(stdscr, question, qi + 1, len(all_questions),
                             score, correct, wrong, settings)
        if result == "quit":
            break
        elif result == "correct":
            score += 10
            correct += 1
        elif result == "wrong":
            score -= 5
            wrong += 1
        elif result == "dead":
            dead += 1
    show_session_summary(stdscr, score, correct, wrong, dead, len(all_questions))

def play_tossup(stdscr, question, qi, total, score, correct, wrong, settings):
    raw_text = question.get("question_sanitized") or clean_question_text(question.get("question", ""))
    answer_raw = question.get("answer", question.get("answer_sanitized", ""))
    answer_targets = extract_answer_targets(answer_raw)
    answer_display = strip_html(answer_raw)
    answer_display = re.sub(r"\(kah[^)]*\)", "", answer_display).strip()

    category    = question.get("category", "")
    subcategory = question.get("subcategory", "")
    difficulty  = question.get("difficulty", "")
    set_name    = question.get("set", {}).get("name", "")

    power_word_index = find_power_mark(raw_text)
    display_text = raw_text.replace("(*)", "").replace("  ", " ").strip()
    words = display_text.split()

    rebuzz_on = settings.get("rebuzz", False)

    def read_words(start_index, revealed_so_far):
        speed = settings.get("reading_speed", 0.4)
        revealed = list(revealed_so_far)
        curses.halfdelay(max(1, int(speed * 10)))
        for word_i in range(start_index, len(words)):
            revealed.append(words[word_i])
            is_power = (power_word_index is not None and word_i <= power_word_index)
            draw_tossup_screen(stdscr, revealed, words, word_i, is_power,
                               qi, total, score, correct, wrong,
                               category, subcategory, difficulty, set_name,
                               buzzed=False, buzz_index=None)
            start = time.time()
            remaining = speed
            while remaining > 0:
                ch = stdscr.getch()
                elapsed = time.time() - start
                remaining = speed - elapsed
                if ch in (ord(" "), ord("b")):
                    curses.cbreak()
                    return "buzz", word_i, revealed
                elif ch in (ord("q"), ord("Q")):
                    curses.cbreak()
                    return "quit", None, revealed
                elif ch in (ord("s"), ord("S")):
                    curses.cbreak()
                    settings_menu(stdscr, settings)
                    new_speed = settings.get("reading_speed", 0.4)
                    curses.halfdelay(max(1, int(new_speed * 10)))
                    draw_tossup_screen(stdscr, revealed, words, word_i, is_power,
                                       qi, total, score, correct, wrong,
                                       category, subcategory, difficulty, set_name,
                                       buzzed=False, buzz_index=None)
                    start = time.time()
                elif ch == -1:
                    break
        curses.cbreak()
        return "done", None, revealed

    revealed = []
    next_start = 0

    while True:
        action, buzz_index, revealed = read_words(next_start, revealed)

        if action == "quit":
            return "quit"

        if action == "done":
            draw_tossup_screen(stdscr, words, words, len(words)-1, False,
                               qi, total, score, correct, wrong,
                               category, subcategory, difficulty, set_name,
                               buzzed=False, buzz_index=None, end_of_question=True)
            show_answer_reveal(stdscr, words, answer_display, answer_targets,
                               buzz_index=None, user_answer=None,
                               correct=False, dead=True,
                               category=category, subcategory=subcategory,
                               settings=settings)
            return "dead"

        draw_tossup_screen(stdscr, revealed, words, buzz_index, False,
                           qi, total, score, correct, wrong,
                           category, subcategory, difficulty, set_name,
                           buzzed=True, buzz_index=buzz_index)

        user_answer = get_buzz_answer(stdscr)
        if user_answer is None:
            user_answer = ""

        is_correct = fuzzy_match(user_answer, answer_targets) if user_answer else False

        if is_correct:
            show_answer_reveal(stdscr, words, answer_display, answer_targets,
                               buzz_index=buzz_index, user_answer=user_answer,
                               correct=True, dead=False,
                               category=category, subcategory=subcategory,
                               settings=settings)
            return "correct"

        if rebuzz_on and buzz_index + 1 < len(words):
            _show_rebuzz_wrong(stdscr, user_answer)
            next_start = buzz_index + 1
            continue
        else:
            show_answer_reveal(stdscr, words, answer_display, answer_targets,
                               buzz_index=buzz_index, user_answer=user_answer,
                               correct=False, dead=False,
                               category=category, subcategory=subcategory,
                               settings=settings)
            return "wrong"

def _show_rebuzz_wrong(stdscr, user_answer):
    h, w = stdscr.getmaxyx()
    bw = min(w - 4, 52)
    bh = 5
    by = h // 2 - 2
    bx = (w - bw) // 2
    win = curses.newwin(bh, bw, by, bx)
    win.bkgd(" ", C_NORMAL())
    draw_box(win, 0, 0, bh, bw, title="Wrong -- resuming...", color=C_ERR() | curses.A_BOLD)
    msg = 'You said: "' + user_answer + '"'
    safe_addstr(win, 2, max(1, (bw - len(msg)) // 2), msg, C_NORMAL())
    win.refresh()
    time.sleep(1.2)

def draw_tossup_screen(stdscr, revealed, all_words, current_word_i,
                        is_power, qi, total, score, correct, wrong,
                        category, subcategory, difficulty, set_name,
                        buzzed=False, buzz_index=None, end_of_question=False):
    stdscr.clear()
    h, w = stdscr.getmaxyx()
    left_info = "  Q " + str(qi) + "/" + str(total) + "  |  Score: " + ("+" if score >= 0 else "") + str(score) + "  |  correct:" + str(correct) + "  wrong:" + str(wrong)
    draw_title_bar(stdscr, left_info.center(w))
    if buzzed:
        draw_status_bar(stdscr, "  BUZZED -- type your answer!")
    elif end_of_question:
        draw_status_bar(stdscr, "  End of question -- press any key")
    else:
        draw_status_bar(stdscr, "  SPACE or B to buzz   S settings   Q to quit")
    meta = "  ".join(filter(None, [category, subcategory,
                                    ("Diff: " + str(difficulty)) if difficulty else "",
                                    set_name]))
    safe_addstr(stdscr, 2, 2, meta[:w-4], C_DIM())
    bx, bw = 1, w - 2
    by = 3
    available_h = h - 6
    draw_box(stdscr, by, bx, available_h, bw, title="Tossup", color=C_ACCENT())
    text_w = bw - 4
    full_revealed = " ".join(revealed)
    lines = wrap_words(full_revealed, text_w)
    ty = by + 1
    for line in lines:
        if ty >= by + available_h - 1:
            break
        safe_addstr(stdscr, ty, bx + 2, line, C_NORMAL())
        ty += 1
    if buzz_index is not None:
        buzz_word = all_words[buzz_index] if buzz_index < len(all_words) else ""
        buzz_text = '  Buzzed after: "' + buzz_word + '"'
        safe_addstr(stdscr, ty + 1, bx + 2, buzz_text[:bw-4], C_WARN() | curses.A_BOLD)
    progress = len(revealed) / max(len(all_words), 1)
    bar_w = bw - 4
    filled = int(bar_w * progress)
    bar = "#" * filled + "-" * (bar_w - filled)
    safe_addstr(stdscr, by + available_h - 2, bx + 2, bar[:bar_w], C_ACCENT())
    stdscr.refresh()

def get_buzz_answer(stdscr):
    h, w = stdscr.getmaxyx()
    MAX_ANS = min(50, w - 12)
    bw = MAX_ANS + 20
    bh = 5
    by = h // 2 - 2
    bx = max(0, (w - bw) // 2)
    win = curses.newwin(bh, bw, by, bx)
    win.bkgd(" ", C_NORMAL())
    draw_box(win, 0, 0, bh, bw, title="BUZZ!", color=C_ERR() | curses.A_BOLD)
    safe_addstr(win, 2, 3, "Answer: ", C_ERR() | curses.A_BOLD)
    win.refresh()
    curses.curs_set(1)
    answer_chars = []
    ans_x = 11
    win.move(2, ans_x)
    win.refresh()
    while True:
        ch = win.getch()
        if ch in (curses.KEY_ENTER, 10, 13):
            break
        elif ch == 27:
            curses.curs_set(0)
            return None
        elif ch in (curses.KEY_BACKSPACE, 127, 8):
            if answer_chars:
                answer_chars.pop()
                win.move(2, ans_x)
                win.addstr(" " * MAX_ANS)
                win.move(2, ans_x)
                try:
                    win.addstr("".join(answer_chars), C_NORMAL() | curses.A_BOLD)
                except curses.error:
                    pass
                win.move(2, ans_x + len(answer_chars))
                win.refresh()
        elif 32 <= ch <= 126:
            if len(answer_chars) < MAX_ANS:
                answer_chars.append(chr(ch))
                try:
                    win.addstr(chr(ch), C_NORMAL() | curses.A_BOLD)
                except curses.error:
                    pass
                win.refresh()
    curses.curs_set(0)
    return "".join(answer_chars).strip()

def show_answer_reveal(stdscr, all_words, answer_display, answer_targets,
                        buzz_index, user_answer, correct, dead,
                        category, subcategory, settings=None):
    stdscr.clear()
    h, w = stdscr.getmaxyx()
    if dead:
        title = "  Time's Up!  "
        title_attr = C_WARN() | curses.A_BOLD
    elif correct:
        title = "  Correct! +10  "
        title_attr = C_OK() | curses.A_BOLD
    else:
        title = "  Wrong! -5  "
        title_attr = C_ERR() | curses.A_BOLD
    draw_title_bar(stdscr, title)
    draw_status_bar(stdscr, "  Any key for next question   S settings   Q to quit session")
    if not dead:
        badge = "CORRECT" if correct else "WRONG"
        badge_attr = C_OK() | curses.A_BOLD if correct else C_ERR() | curses.A_BOLD
        center_text(stdscr, 2, badge, badge_attr)
        if user_answer is not None:
            center_text(stdscr, 3, 'You answered: "' + user_answer + '"', C_NORMAL())
    safe_addstr(stdscr, 5, 2, "ANSWER:", C_ACCENT() | curses.A_BOLD)
    safe_addstr(stdscr, 5, 10, answer_display[:w-14], C_OK() | curses.A_BOLD)
    if answer_targets:
        alts = " / ".join(answer_targets)
        safe_addstr(stdscr, 6, 2, ("Accepts: " + alts)[:w-4], C_DIM())
    bx, bw = 1, w - 2
    by = 8
    available_h = h - 10
    draw_box(stdscr, by, bx, available_h, bw, title="Full Question", color=C_DIM())
    full_text = " ".join(all_words)
    if buzz_index is not None and buzz_index < len(all_words):
        before = " ".join(all_words[:buzz_index+1])
        after  = " ".join(all_words[buzz_index+1:])
        lines_before = wrap_words(before, bw - 4)
        lines_after  = wrap_words(after,  bw - 4) if after else []
        ty = by + 1
        for line in lines_before:
            if ty >= by + available_h - 1:
                break
            safe_addstr(stdscr, ty, bx + 2, line, C_NORMAL())
            ty += 1
        if ty < by + available_h - 1:
            safe_addstr(stdscr, ty, bx + 2, "  << buzzed here", C_WARN() | curses.A_BOLD)
            ty += 1
        for line in lines_after:
            if ty >= by + available_h - 1:
                break
            safe_addstr(stdscr, ty, bx + 2, line, C_DIM())
            ty += 1
    else:
        lines = wrap_words(full_text, bw - 4)
        ty = by + 1
        for line in lines:
            if ty >= by + available_h - 1:
                break
            safe_addstr(stdscr, ty, bx + 2, line, C_NORMAL())
            ty += 1
    stdscr.refresh()
    while True:
        ch = stdscr.getch()
        if ch in (ord("q"), ord("Q")):
            return "quit"
        elif ch in (ord("s"), ord("S")):
            settings_menu(stdscr, settings)
            show_answer_reveal(stdscr, all_words, answer_display, answer_targets,
                               buzz_index=buzz_index, user_answer=user_answer,
                               correct=correct, dead=dead,
                               category=category, subcategory=subcategory,
                               settings=settings)
            return
        elif ch != -1:
            return

def show_session_summary(stdscr, score, correct, wrong, dead, total):
    stdscr.clear()
    h, w = stdscr.getmaxyx()
    draw_title_bar(stdscr, "  Session Summary  ")
    draw_status_bar(stdscr, "  Press any key to return to main menu")
    answered = correct + wrong
    accuracy = (correct / answered * 100) if answered > 0 else 0
    lines = [
        ("Final Score",    ("+" if score >= 0 else "") + str(score)),
        ("Correct",        str(correct) + "  (+" + str(correct*10) + " pts)"),
        ("Wrong",          str(wrong)   + "  (-" + str(wrong*5)   + " pts)"),
        ("Dead (no buzz)", str(dead)),
        ("Accuracy",       str(round(accuracy, 1)) + "%"),
        ("Total Questions",str(total)),
    ]
    bw = 50
    bh = len(lines) * 2 + 6
    bx = (w - bw) // 2
    by = (h - bh) // 2
    draw_box(stdscr, by, bx, bh, bw, title="Results", color=C_ACCENT())
    if accuracy >= 80:
        trophy = "Excellent!"
        attr = C_OK() | curses.A_BOLD
    elif accuracy >= 50:
        trophy = "Good job!"
        attr = C_WARN() | curses.A_BOLD
    else:
        trophy = "Keep studying!"
        attr = C_ERR() | curses.A_BOLD
    center_text(stdscr, by + 1, trophy, attr)
    for i, (label, value) in enumerate(lines):
        y = by + 3 + i * 2
        label_x = bx + 4
        value_x = bx + bw - len(value) - 4
        safe_addstr(stdscr, y, label_x, label, C_DIM())
        safe_addstr(stdscr, y, value_x, value, C_NORMAL() | curses.A_BOLD)
    stdscr.refresh()
    stdscr.getch()

# ── Entry point ───────────────────────────────────────────────────────────────

def main(stdscr):
    curses.curs_set(0)
    init_colors()
    settings = load_settings()
    ensure_data_dir()
    while True:
        choice = main_menu(stdscr)
        if choice == 0:
            play_session(stdscr, settings)
        elif choice == 1:
            manage_sets_menu(stdscr)
        elif choice == 2:
            settings_menu(stdscr, settings)
        elif choice == 3:
            break

def run():
    curses.wrapper(main)

if __name__ == "__main__":
    run()
