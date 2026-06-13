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
SCRIPT_DIR    = Path(__file__).parent.resolve()
DATA_DIR = Path.home() / ".qbreader_game"
SETTINGS_FILE = DATA_DIR / "settings.json"

DEFAULT_SETTINGS = {
    "reading_speed": 0.4,   # seconds per word
    "theme": "dark",
    "rebuzz": False,        # continue reading after wrong buzz
}

# ── Helpers ──────────────────────────────────────────────────────────────────

def ensure_data_dir():
    DATA_DIR.mkdir(exist_ok=True)

def load_settings():
    ensure_data_dir()
    if SETTINGS_FILE.exists():
        try:
            with open(SETTINGS_FILE) as f:
                s = json.load(f)
                # fill in any missing keys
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

# ── Folder-aware file tree helpers ───────────────────────────────────────────

def list_question_sets():
    """Legacy flat list — used only for drop-in JSONs next to the script."""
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

def build_tree(root):
    """
    Recursively build a tree of the DATA_DIR folder structure.
    Returns a list of nodes, each a dict:
      { "type": "folder"|"set"|"dropin",
        "path": Path,
        "name": str,
        "children": [...] }   # only for folders
    Drop-in JSONs from SCRIPT_DIR are appended at top level.
    """
    nodes = []
    try:
        entries = sorted(root.iterdir(), key=lambda p: (p.is_file(), p.name.lower()))
    except PermissionError:
        return nodes
    for entry in entries:
        if entry.name.startswith("."):
            continue
        if entry.is_dir():
            nodes.append({
                "type": "folder",
                "path": entry,
                "name": entry.name,
                "children": build_tree(entry),
            })
        elif entry.suffix == ".json" and entry.name != "settings.json":
            nodes.append({
                "type": "set",
                "path": entry,
                "name": entry.stem,
            })
    return nodes

def get_full_tree():
    """Top-level tree including drop-in files from SCRIPT_DIR."""
    ensure_data_dir()
    tree = build_tree(DATA_DIR)
    # Add drop-in files as read-only nodes
    managed_stems = {n["name"] for n in _flat_sets(tree)}
    for p in sorted(SCRIPT_DIR.glob("*.json")):
        if p.stem == "settings" or p.stem in managed_stems:
            continue
        tree.append({
            "type": "dropin",
            "path": p,
            "name": p.stem,
        })
    return tree

def _flat_sets(nodes):
    """Flatten tree into just set/dropin nodes (no folders)."""
    result = []
    for n in nodes:
        if n["type"] == "folder":
            result.extend(_flat_sets(n["children"]))
        else:
            result.append(n)
    return result

def count_questions_in_node(node):
    """Count total questions in a node (recursing into folders)."""
    if node["type"] == "folder":
        return sum(count_questions_in_node(c) for c in node["children"])
    try:
        return len(load_question_set(node["path"]))
    except Exception:
        return 0

def flatten_tree_for_display(nodes, depth=0):
    """
    Produce a flat list of display rows from the tree, respecting
    which folders are open. Each row:
      { "node": node, "depth": int, "index": int }
    Folders track open state in a passed-in set by path string.
    Returns list of row dicts.
    """
    # This is called with open_folders so we can't keep state here;
    # caller does the flattening with open_folders.
    pass  # implemented inline in the UI functions

def load_question_set(path):
    with open(path) as f:
        data = json.load(f)
    # Support top-level list OR {"tossups": [...]}
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and "tossups" in data:
        return data["tossups"]
    return []

def save_question_set(path, questions):
    with open(path, "w") as f:
        json.dump({"tossups": questions}, f, indent=2)

def strip_html(text):
    """Remove HTML tags."""
    return re.sub(r"<[^>]+>", "", text or "")

def extract_bold_text(text):
    """Extract text inside <b> or <u> or <i><b><u> tags — the 'answerline' bold."""
    # Grab contents of <b>...</b> or <u>...</u>
    bold = re.findall(r"<(?:b|u|i)>(.*?)</(?:b|u|i)>", text or "", re.IGNORECASE)
    if bold:
        return " ".join(strip_html(b) for b in bold)
    return strip_html(text)

_IGNORE_ALTS = {"either", "both", "any", "all", "the answer", "these"}

def extract_answer_targets(answer_raw):
    """
    Pull out what the player must match:
    - text inside <u>...</u> (the underlined part is the required answer)
    - also handle [or X] / [accept X] alternates
    Returns deduplicated list of clean strings to fuzzy-match against.
    """
    # Primary: underlined
    underlined = re.findall(r"<u>(.*?)</u>", answer_raw or "", re.IGNORECASE | re.DOTALL)
    targets = []
    seen = set()
    for u in underlined:
        clean = strip_html(u).strip()
        if clean and clean.lower() not in seen:
            targets.append(clean)
            seen.add(clean.lower())

    # Alternates in brackets: [or X] [accept X]
    bracket_alts = re.findall(r"\[(?:or|accept)\s+([^\]]+)\]", answer_raw or "", re.IGNORECASE)
    for alt in bracket_alts:
        clean = strip_html(alt).strip()
        if clean and clean.lower() not in seen and clean.lower() not in _IGNORE_ALTS:
            targets.append(clean)
            seen.add(clean.lower())

    # Fallback: use plain text (no HTML)
    if not targets:
        plain = strip_html(answer_raw).strip()
        # Strip pronunciation hints like (kah-REN-in-uh)
        plain = re.sub(r"\(.*?\)", "", plain).strip()
        # Strip bracketed alternates from plain text
        plain = re.sub(r"\[.*?\]", "", plain).strip()
        if plain and plain.lower() not in seen:
            targets.append(plain)

    return targets

def fuzzy_match(user_input, targets, threshold=0.75):
    """Return True if user_input is close enough to any target."""
    user = user_input.strip().lower()
    for t in targets:
        t_clean = t.strip().lower()
        # Exact
        if user == t_clean:
            return True
        # One is contained in the other (handles "Anna Karenina" vs "anna karenina")
        if user in t_clean or t_clean in user:
            return True
        # Fuzzy ratio
        ratio = SequenceMatcher(None, user, t_clean).ratio()
        if ratio >= threshold:
            return True
    return False

def find_power_mark(text):
    """Return word index where (*) appears (power mark), or None."""
    words = text.split()
    combined = ""
    for i, w in enumerate(words):
        combined += w + " "
        if "(*)" in combined:
            return i
    return None

def clean_question_text(text):
    """Strip HTML for display but keep (*) marker intact."""
    return strip_html(text)

# ── Color pairs (defined once in main) ──────────────────────────────────────
# 1 = normal text on dark bg
# 2 = accent / highlight (cyan)
# 3 = success (green)
# 4 = error (red)
# 5 = warning/yellow
# 6 = dim/grey
# 7 = title bar (blue bg)
# 8 = selected menu item
# 9 = power word highlight (bold yellow)

def init_colors():
    curses.start_color()
    curses.use_default_colors()
    curses.init_pair(1, curses.COLOR_WHITE,   -1)           # normal
    curses.init_pair(2, curses.COLOR_CYAN,    -1)           # accent
    curses.init_pair(3, curses.COLOR_GREEN,   -1)           # success
    curses.init_pair(4, curses.COLOR_RED,     -1)           # error
    curses.init_pair(5, curses.COLOR_YELLOW,  -1)           # warning
    curses.init_pair(6, 8,                    -1)           # dim (color 8 = dark grey on most terminals)
    curses.init_pair(7, curses.COLOR_BLACK,   curses.COLOR_CYAN)    # title bar
    curses.init_pair(8, curses.COLOR_BLACK,   curses.COLOR_WHITE)   # selected
    curses.init_pair(9, curses.COLOR_YELLOW,  -1)           # power mark words

C_NORMAL  = lambda: curses.color_pair(1)
C_ACCENT  = lambda: curses.color_pair(2)
C_OK      = lambda: curses.color_pair(3)
C_ERR     = lambda: curses.color_pair(4)
C_WARN    = lambda: curses.color_pair(5)
C_DIM     = lambda: curses.color_pair(6)
C_TITLE   = lambda: curses.color_pair(7)
C_SEL     = lambda: curses.color_pair(8)
C_POWER   = lambda: curses.color_pair(9)

# ── Drawing helpers ──────────────────────────────────────────────────────────

def safe_addstr(win, y, x, text, attr=0):
    """addstr that won't crash on boundary."""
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
    """Draw a rounded-ish box."""
    attr = color or curses.color_pair(2)
    try:
        win.attron(attr)
        # Corners
        win.addch(y,     x,     curses.ACS_ULCORNER)
        win.addch(y,     x+w-1, curses.ACS_URCORNER)
        win.addch(y+h-1, x,     curses.ACS_LLCORNER)
        win.addch(y+h-1, x+w-1, curses.ACS_LRCORNER)
        # Sides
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
        safe_addstr(win, y, x+2, f" {title} ", attr | curses.A_BOLD)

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
    """Wrap text into lines of at most `width` chars."""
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
    """Simple single-line input. Returns string or None on Escape."""
    h, w = stdscr.getmaxyx()
    if y is None:
        y = h // 2
    if x is None:
        x = max(0, (w - width - 4) // 2)
    bh, bw = 3, width + 4
    draw_box(stdscr, y-1, x, bh, bw, title=prompt, color=C_ACCENT())
    curses.echo()
    curses.curs_set(1)
    stdscr.move(y, x+2)
    stdscr.clrtoeol()
    # prefill
    result = list(prefill)
    # render prefill
    safe_addstr(stdscr, y, x+2, prefill, C_NORMAL())
    stdscr.move(y, x+2+len(result))
    stdscr.refresh()

    while True:
        ch = stdscr.getch()
        if ch in (curses.KEY_ENTER, 10, 13):
            break
        elif ch == 27:  # Escape
            curses.noecho()
            curses.curs_set(0)
            return None
        elif ch in (curses.KEY_BACKSPACE, 127, 8):
            if result:
                result.pop()
                cy, cx = stdscr.getyx()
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

    curses.noecho()
    curses.curs_set(0)
    return "".join(result).strip()

def message_box(stdscr, lines, title="", color=None, wait=True):
    """Show a centered message box. Returns on any keypress if wait=True."""
    h, w = stdscr.getmaxyx()
    bw = min(w - 4, max(40, max(len(l) for l in lines) + 6))
    bh = len(lines) + 4
    by = (h - bh) // 2
    bx = (w - bw) // 2
    attr = color or C_ACCENT()
    # shadow
    win = curses.newwin(bh, bw, by, bx)
    win.bkgd(" ", C_NORMAL())
    draw_box(win, 0, 0, bh, bw, title=title, color=attr)
    for i, line in enumerate(lines):
        lx = max(1, (bw - len(line)) // 2)
        safe_addstr(win, i+2, lx, line, C_NORMAL())
    if wait:
        safe_addstr(win, bh-2, max(1,(bw-22)//2), "[ Press any key ]", C_DIM())
    win.refresh()
    if wait:
        win.getch()
    return win

# ── Menu ─────────────────────────────────────────────────────────────────────

def draw_menu(stdscr, title, items, selected, subtitle=""):
    stdscr.clear()
    h, w = stdscr.getmaxyx()
    draw_title_bar(stdscr, title)
    draw_status_bar(stdscr, " Arrow keys to navigate  Enter to select  Q to quit")

    if subtitle:
        center_text(stdscr, 2, subtitle, C_DIM())

    start_y = max(4, (h - len(items) * 2) // 2)
    for i, item in enumerate(items):
        y = start_y + i * 2
        if i == selected:
            label = f"  ▶  {item}  "
            center_text(stdscr, y, label, C_SEL() | curses.A_BOLD)
        else:
            label = f"     {item}   "
            center_text(stdscr, y, label, C_NORMAL())

    stdscr.refresh()

def menu(stdscr, title, items, subtitle=""):
    """Returns index of selected item, or -1 if quit."""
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
    draw_title_bar(stdscr, "  QBReader  —  Terminal Quiz Bowl  ")
    draw_status_bar(stdscr, "  ↑↓ Navigate   Enter Select   Q Quit")

    # Logo
    logo_start = 2
    for i, line in enumerate(ASCII_LOGO):
        if logo_start + i < h - 2:
            center_text(stdscr, logo_start + i, line, C_ACCENT() | curses.A_BOLD)

    items = ["▶  Play", "＋  Manage Question Sets", "⚙  Settings", "✕  Quit"]
    menu_start = logo_start + len(ASCII_LOGO) + 2

    for i, item in enumerate(items):
        y = menu_start + i * 2
        if y >= h - 2:
            break
        if i == selected:
            center_text(stdscr, y, f"  {item}  ", C_SEL() | curses.A_BOLD)
        else:
            center_text(stdscr, y, f"  {item}  ", C_NORMAL())

    stdscr.refresh()

def main_menu(stdscr):
    selected = 0
    items_count = 4
    while True:
        draw_main_menu(stdscr, selected)
        key = stdscr.getch()
        if key in (curses.KEY_UP, ord("k")):
            selected = (selected - 1) % items_count
        elif key in (curses.KEY_DOWN, ord("j")):
            selected = (selected + 1) % items_count
        elif key in (curses.KEY_ENTER, 10, 13):
            return selected  # 0=play, 1=manage, 2=settings, 3=quit
        elif key in (ord("q"), ord("Q")):
            return 3

# ── Settings ──────────────────────────────────────────────────────────────────

def settings_menu(stdscr, settings):
    PRESET_SPEEDS = [
        ("Slow        (0.6s/word)",   0.6),
        ("Medium      (0.4s/word)",   0.4),
        ("Fast        (0.25s/word)",  0.25),
        ("Very Fast   (0.15s/word)",  0.15),
        ("Custom...",                 None),
    ]
    cursor = 0
    NUM_ROWS = 2  # speed, rebuzz

    while True:
        stdscr.clear()
        h, w = stdscr.getmaxyx()
        draw_title_bar(stdscr, "  Settings  ")
        draw_status_bar(stdscr, "  ↑↓ Navigate   Enter to change   Q/Esc back")

        current_speed = settings.get("reading_speed", 0.4)
        rebuzz_on     = settings.get("rebuzz", False)

        speed_label = next(
            (s[0].strip() for s in PRESET_SPEEDS if s[1] is not None and abs(s[1] - current_speed) < 0.001),
            f"Custom ({current_speed}s/word)"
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
            marker = "▶ " if i == cursor else "  "
            safe_addstr(stdscr, ry,   bx+2, marker + label, row_attr)
            safe_addstr(stdscr, ry+1, bx+6, f"→  {val}",    C_NORMAL())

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
                # Speed: show preset list + custom
                speed_labels = [s[0] for s in PRESET_SPEEDS]
                idx = menu(stdscr, "Select Reading Speed", speed_labels)
                if idx >= 0:
                    chosen_val = PRESET_SPEEDS[idx][1]
                    if chosen_val is None:
                        # Custom entry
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
                # Toggle rebuzz
                settings["rebuzz"] = not settings.get("rebuzz", False)

            save_settings(settings)

# ── Question Set Manager ──────────────────────────────────────────────────────

import shutil as _shutil

def safe_name(s):
    return re.sub(r"[^\w\- ]", "_", s).strip().replace(" ", "_")

def _flatten_for_browser(nodes, open_folders, depth=0):
    rows = []
    for node in nodes:
        rows.append({"node": node, "depth": depth})
        if node["type"] == "folder" and str(node["path"]) in open_folders:
            rows.extend(_flatten_for_browser(node["children"], open_folders, depth + 1))
    return rows

def _context_folder(rows, cursor):
    if not rows:
        return DATA_DIR
    node = rows[cursor]["node"]
    if node["type"] == "folder":
        return node["path"]
    return node["path"].parent

def _pick_destination_folder(stdscr, title="Move to folder"):
    folder_rows = [{"label": "/ (root)", "path": DATA_DIR}]
    def collect_folders(nodes, depth=0):
        for n in nodes:
            if n["type"] == "folder":
                indent = "  " * depth
                folder_rows.append({"label": indent + "  " + n["name"] + "/", "path": n["path"]})
                collect_folders(n["children"], depth + 1)
    collect_folders(get_full_tree())
    labels = [r["label"] for r in folder_rows]
    idx = menu(stdscr, title, labels)
    if idx < 0:
        return None
    return folder_rows[idx]["path"]

def manage_sets_menu(stdscr):
    open_folders = set()
    cursor = 0

    while True:
        tree = get_full_tree()
        rows = _flatten_for_browser(tree, open_folders)

        stdscr.clear()
        h, w = stdscr.getmaxyx()
        draw_title_bar(stdscr, "  Manage Question Sets  ")
        draw_status_bar(stdscr,
            "  Enter/Spc open  N new set  F new folder  R rename  M move  D delete  Q back")
        center_text(stdscr, 2, "Your question library:", C_DIM())

        list_start_y = 4
        list_h = h - 7
        if rows and cursor >= len(rows):
            cursor = max(0, len(rows) - 1)
        scroll = max(0, cursor - list_h + 1)

        if not rows:
            center_text(stdscr, h // 2,
                "No sets yet. Press N to create one or F to make a folder.", C_DIM())
        else:
            for screen_i in range(min(list_h, len(rows) - scroll)):
                row_i = scroll + screen_i
                row = rows[row_i]
                node = row["node"]
                depth = row["depth"]
                y = list_start_y + screen_i
                indent = "  " * depth

                if node["type"] == "folder":
                    arrow = "▼" if str(node["path"]) in open_folders else "▶"
                    count = count_questions_in_node(node)
                    label = f"{indent}{arrow} {node['name']}/  ({count} q)"
                    attr = (C_SEL() | curses.A_BOLD) if row_i == cursor else (C_ACCENT() | curses.A_BOLD)
                elif node["type"] == "dropin":
                    count = count_questions_in_node(node)
                    label = f"{indent}  {node['name']}  ({count} q)  [drop-in]"
                    attr = (C_SEL() | curses.A_BOLD) if row_i == cursor else C_DIM()
                else:
                    count = count_questions_in_node(node)
                    label = f"{indent}  {node['name']}  ({count} q)"
                    attr = (C_SEL() | curses.A_BOLD) if row_i == cursor else C_NORMAL()

                safe_addstr(stdscr, y, 2, label[:w - 4], attr)

        stdscr.refresh()
        key = stdscr.getch()

        if key in (ord("q"), ord("Q"), 27):
            return

        elif key in (curses.KEY_UP, ord("k")):
            cursor = max(0, cursor - 1)

        elif key in (curses.KEY_DOWN, ord("j")):
            cursor = min(max(0, len(rows) - 1), cursor + 1)

        elif key in (curses.KEY_ENTER, 10, 13, ord(" ")):
            if not rows:
                continue
            node = rows[cursor]["node"]
            if node["type"] == "folder":
                fp = str(node["path"])
                if fp in open_folders:
                    open_folders.discard(fp)
                else:
                    open_folders.add(fp)
            elif node["type"] == "dropin":
                message_box(stdscr,
                    ["Drop-in files are read-only.",
                     "Place them next to qbreader.py to use them."],
                    title="Read-only", color=C_WARN())
            else:
                edit_set(stdscr, node["path"])

        elif key in (ord("n"), ord("N")):
            parent = _context_folder(rows, cursor) if rows else DATA_DIR
            name = input_box(stdscr, "New Set Name", width=40)
            if name:
                sn = safe_name(name)
                path = parent / f"{sn}.json"
                if path.exists():
                    message_box(stdscr, [f"\'{sn}\' already exists!"], title="Error", color=C_ERR())
                else:
                    save_question_set(path, [])
                    edit_set(stdscr, path)
                    open_folders.add(str(parent))

        elif key in (ord("f"), ord("F")):
            parent = _context_folder(rows, cursor) if rows else DATA_DIR
            name = input_box(stdscr, "New Folder Name", width=40)
            if name:
                sn = safe_name(name)
                new_dir = parent / sn
                if new_dir.exists():
                    message_box(stdscr, [f"\'{sn}\' already exists!"], title="Error", color=C_ERR())
                else:
                    new_dir.mkdir(parents=True)
                    open_folders.add(str(parent))
                    open_folders.add(str(new_dir))

        elif key in (ord("r"), ord("R")):
            if not rows:
                continue
            node = rows[cursor]["node"]
            if node["type"] == "dropin":
                message_box(stdscr, ["Drop-in files can\'t be renamed here."],
                            title="Read-only", color=C_WARN())
                continue
            new_n = input_box(stdscr, "New Name", prefill=node["name"], width=40)
            if new_n and new_n != node["name"]:
                sn = safe_name(new_n)
                if node["type"] == "folder":
                    new_path = node["path"].parent / sn
                else:
                    new_path = node["path"].parent / f"{sn}.json"
                if new_path.exists():
                    message_box(stdscr, ["Name already taken."], title="Error", color=C_ERR())
                else:
                    if node["type"] == "folder" and str(node["path"]) in open_folders:
                        open_folders.discard(str(node["path"]))
                        open_folders.add(str(new_path))
                    node["path"].rename(new_path)

        elif key in (ord("m"), ord("M")):
            if not rows:
                continue
            node = rows[cursor]["node"]
            if node["type"] == "dropin":
                message_box(stdscr, ["Drop-in files can\'t be moved here."],
                            title="Read-only", color=C_WARN())
                continue
            dest = _pick_destination_folder(stdscr, title="Move '" + node["name"] + "' to...")
            if dest is None:
                continue
            if node["type"] == "folder":
                try:
                    dest.relative_to(node["path"])
                    message_box(stdscr, ["Can\'t move a folder into itself."],
                                title="Error", color=C_ERR())
                    continue
                except ValueError:
                    pass
            new_path = dest / (node["path"].name)
            if new_path.exists():
                message_box(stdscr, ["Something with that name already exists there."],
                            title="Error", color=C_ERR())
            else:
                node["path"].rename(new_path)
                if node["type"] == "folder" and str(node["path"]) in open_folders:
                    open_folders.discard(str(node["path"]))
                    open_folders.add(str(new_path))

        elif key in (ord("d"), ord("D")):
            if not rows:
                continue
            node = rows[cursor]["node"]
            if node["type"] == "dropin":
                message_box(stdscr, ["Drop-in files can\'t be deleted here."],
                            title="Read-only", color=C_WARN())
                continue
            label = node["name"] + ("/" if node["type"] == "folder" else "")
            confirm = menu(stdscr, f"Delete \'{label}\'?", ["Cancel", "Yes, delete it"])
            if confirm == 1:
                if node["type"] == "folder":
                    _shutil.rmtree(node["path"], ignore_errors=True)
                    open_folders.discard(str(node["path"]))
                else:
                    node["path"].unlink()
                cursor = max(0, cursor - 1)

def edit_set(stdscr, path):
    while True:
        questions = load_question_set(path)
        items = [
            "[ + Add Questions (paste JSON) ]",
            "[ ✎ Rename Set ]",
            "[ ✕ Delete Set ]",
            "[ ← Back ]",
        ]
        info = f"{path.stem}  —  {len(questions)} question(s)"
        idx = menu(stdscr, f"Edit: {path.stem}", items, subtitle=info)

        if idx == -1 or idx == 3:
            return
        elif idx == 0:
            add_questions_ui(stdscr, path)
        elif idx == 1:
            new_name = input_box(stdscr, "New Name", prefill=path.stem, width=40)
            if new_name:
                sn = safe_name(new_name)
                new_path = path.parent / f"{sn}.json"
                if new_path.exists():
                    message_box(stdscr, ["Name already taken."], title="Error", color=C_ERR())
                else:
                    path.rename(new_path)
                    path = new_path
        elif idx == 2:
            confirm = menu(stdscr, f"Delete \'{path.stem}\'?", ["Cancel", "Yes, delete it"])
            if confirm == 1:
                path.unlink()
                return


def add_questions_ui(stdscr, path):
    """Multi-line paste interface for JSON."""
    stdscr.clear()
    h, w = stdscr.getmaxyx()
    draw_title_bar(stdscr, f"  Add Questions to: {path.stem}  ")
    draw_status_bar(stdscr, "  Paste JSON then press Ctrl+D (or Ctrl+G) to finish  |  Esc to cancel")

    instructions = [
        "Paste your QBreader JSON below.",
        "Accepted formats:",
        '  • {"tossups": [...]}',
        "  • A raw [...] array of tossup objects",
        "",
        "Press Ctrl+D or Ctrl+G when done. Esc to cancel.",
    ]
    for i, line in enumerate(instructions):
        safe_addstr(stdscr, 2 + i, 2, line, C_DIM())

    safe_addstr(stdscr, 2 + len(instructions) + 1, 2, "JSON Input:", C_ACCENT() | curses.A_BOLD)
    input_y = 2 + len(instructions) + 2

    stdscr.refresh()
    curses.echo()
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
                if ch in (4, 7):  # Ctrl+D or Ctrl+G — done
                    curses.noecho()
                    curses.curs_set(0)
                    raw = "\n".join(lines)
                    _parse_and_save_questions(stdscr, raw, path)
                    return
                elif ch == 27:  # Escape
                    curses.noecho()
                    curses.curs_set(0)
                    return
                elif ch in (curses.KEY_ENTER, 10, 13):
                    lines.append("".join(line_bytes))
                    break
                elif ch in (curses.KEY_BACKSPACE, 127, 8):
                    if line_bytes:
                        line_bytes.pop()
                        cy2, cx2 = stdscr.getyx()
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

    curses.noecho()
    curses.curs_set(0)
    raw = "\n".join(lines)
    _parse_and_save_questions(stdscr, raw, path)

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
        message_box(stdscr, [f"✓  Added {len(new_qs)} question(s).",
                              f"Total: {len(existing)} in '{path.stem}'."],
                    title="Success", color=C_OK())
    except Exception as e:
        message_box(stdscr, ["Could not parse JSON.", str(e)[:60]],
                    title="Parse Error", color=C_ERR())

# ── Play ─────────────────────────────────────────────────────────────────────

def _all_set_paths_in_tree(nodes):
    """Recursively collect all set/dropin paths from tree nodes."""
    result = []
    for n in nodes:
        if n["type"] == "folder":
            result.extend(_all_set_paths_in_tree(n["children"]))
        else:
            result.append(n["path"])
    return result

def _set_paths_in_node(node):
    if node["type"] == "folder":
        return _all_set_paths_in_tree(node["children"])
    return [node["path"]]

def select_sets_to_play(stdscr):
    """Folder-aware multi-select. Returns list of paths to play."""
    open_folders = set()
    selected_paths = set()   # set of Path objects
    cursor = 0

    while True:
        tree = get_full_tree()
        rows = _flatten_for_browser(tree, open_folders)
        all_set_paths = set(str(p) for p in _all_set_paths_in_tree(tree))

        if not rows:
            message_box(stdscr, ["No question sets found.",
                                  "Go to Manage Question Sets to add some."],
                        title="No Sets", color=C_WARN())
            return []

        stdscr.clear()
        h, w = stdscr.getmaxyx()
        draw_title_bar(stdscr, "  Select Question Sets  ")
        draw_status_bar(stdscr,
            "  Space open/toggle  S toggle folder  A toggle all  Enter play  Q cancel")
        center_text(stdscr, 2, "Choose sets or folders to play from:", C_DIM())

        list_start_y = 4
        list_h = h - 7
        if cursor >= len(rows):
            cursor = max(0, len(rows) - 1)
        scroll = max(0, cursor - list_h + 1)

        for screen_i in range(min(list_h, len(rows) - scroll)):
            row_i = scroll + screen_i
            row = rows[row_i]
            node = row["node"]
            depth = row["depth"]
            y = list_start_y + screen_i
            indent = "  " * depth

            node_paths = _set_paths_in_node(node)
            sel_count = sum(1 for p in node_paths if str(p) in selected_paths)
            total_count = len(node_paths)

            if node["type"] == "folder":
                arrow = "▼" if str(node["path"]) in open_folders else "▶"
                q_total = count_questions_in_node(node)
                if sel_count == total_count and total_count > 0:
                    check = "■"
                elif sel_count > 0:
                    check = "▪"
                else:
                    check = "□"
                label = f"{indent}{check} {arrow} {node['name']}/  ({q_total} q)"
                if row_i == cursor:
                    attr = C_SEL() | curses.A_BOLD
                elif sel_count > 0:
                    attr = C_ACCENT() | curses.A_BOLD
                else:
                    attr = C_ACCENT()
            else:
                check = "■" if str(node["path"]) in selected_paths else "□"
                try:
                    count = len(load_question_set(node["path"]))
                except Exception:
                    count = 0
                tag = "  [drop-in]" if node["type"] == "dropin" else ""
                label = f"{indent}{check}  {node['name']}  ({count} q){tag}"
                if row_i == cursor:
                    attr = C_SEL() | curses.A_BOLD
                elif str(node["path"]) in selected_paths:
                    attr = C_OK()
                else:
                    attr = C_NORMAL()

            # left-align with slight indent
            x = max(2, (w - 60) // 2)
            safe_addstr(stdscr, y, x, label[:w - x - 2], attr)

        # Bottom summary
        if selected_paths:
            total_q = 0
            for sp in selected_paths:
                try:
                    total_q += len(load_question_set(Path(sp)))
                except Exception:
                    pass
            center_text(stdscr, h - 3,
                f"Selected: {len(selected_paths)} set(s), {total_q} questions total",
                C_OK() | curses.A_BOLD)

        stdscr.refresh()
        key = stdscr.getch()

        if key in (ord("q"), ord("Q"), 27):
            return []

        elif key in (curses.KEY_UP, ord("k")):
            cursor = max(0, cursor - 1)

        elif key in (curses.KEY_DOWN, ord("j")):
            cursor = min(len(rows) - 1, cursor + 1)

        elif key == ord(" "):
            node = rows[cursor]["node"]
            if node["type"] == "folder":
                fp = str(node["path"])
                if fp in open_folders:
                    open_folders.discard(fp)
                else:
                    open_folders.add(fp)
            else:
                sp = str(node["path"])
                if sp in selected_paths:
                    selected_paths.discard(sp)
                else:
                    selected_paths.add(sp)

        elif key in (ord("s"), ord("S")):
            # Toggle entire folder (or the set if cursor is on a set)
            node = rows[cursor]["node"]
            node_paths = _set_paths_in_node(node)
            str_paths = [str(p) for p in node_paths]
            all_sel = all(sp in selected_paths for sp in str_paths)
            if all_sel:
                for sp in str_paths:
                    selected_paths.discard(sp)
            else:
                for sp in str_paths:
                    selected_paths.add(sp)

        elif key in (ord("a"), ord("A")):
            if selected_paths == all_set_paths:
                selected_paths.clear()
            else:
                selected_paths = set(all_set_paths)

        elif key in (curses.KEY_ENTER, 10, 13):
            if not selected_paths:
                # Nothing selected — select current item and play
                node = rows[cursor]["node"]
                for p in _set_paths_in_node(node):
                    selected_paths.add(str(p))
            return [Path(sp) for sp in selected_paths]


def play_session(stdscr, settings):
    paths = select_sets_to_play(stdscr)
    if not paths:
        return

    all_questions = []
    for p in paths:
        all_questions.extend(load_question_set(p))

    if not all_questions:
        message_box(stdscr, ["The selected sets have no questions."], title="Empty", color=C_WARN())
        return

    random.shuffle(all_questions)

    score = 0
    correct = 0
    wrong = 0
    dead = 0  # read to end without buzzing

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

    # End of session summary
    show_session_summary(stdscr, score, correct, wrong, dead, len(all_questions))

def play_tossup(stdscr, question, qi, total, score, correct, wrong, settings):
    """
    Play a single tossup. Returns: 'correct', 'wrong', 'dead', 'quit'
    """
    raw_text = question.get("question_sanitized") or clean_question_text(question.get("question", ""))
    answer_raw = question.get("answer", question.get("answer_sanitized", ""))
    answer_targets = extract_answer_targets(answer_raw)
    answer_display = strip_html(answer_raw)
    # Clean up pronunciation hints for display
    answer_display = re.sub(r"\(kah[^)]*\)", "", answer_display).strip()

    category = question.get("category", "")
    subcategory = question.get("subcategory", "")
    difficulty = question.get("difficulty", "")
    set_name = question.get("set", {}).get("name", "")

    power_word_index = find_power_mark(raw_text)
    # Remove (*) from display text
    display_text = raw_text.replace("(*)", "").replace("  ", " ").strip()
    words = display_text.split()

    speed = settings.get("reading_speed", 0.4)

    rebuzz_on = settings.get("rebuzz", False)

    # ── Inner helper: read words from start_index, return (buzzed, buzz_index) ──
    def read_words(start_index, revealed_so_far):
        """Stream words one by one. Returns ('buzz', word_i) or ('done', None) or ('quit', None)."""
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
                    break  # timeout — next word

        curses.cbreak()
        return "done", None, revealed

    # ── Main play loop (handles rebuzz) ──────────────────────────────────────
    revealed = []
    next_start = 0

    while True:
        action, buzz_index, revealed = read_words(next_start, revealed)

        if action == "quit":
            return "quit"

        if action == "done":
            # Read to end without buzzing (or after a wrong rebuzz ran out)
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

        # action == "buzz"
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

        # Wrong answer
        if rebuzz_on and buzz_index + 1 < len(words):
            # Show a brief "wrong — resuming" flash, then keep reading
            _show_rebuzz_wrong(stdscr, user_answer, answer_targets)
            next_start = buzz_index + 1
            # revealed already has words up to buzz_index from read_words
            continue
        else:
            show_answer_reveal(stdscr, words, answer_display, answer_targets,
                               buzz_index=buzz_index, user_answer=user_answer,
                               correct=False, dead=False,
                               category=category, subcategory=subcategory,
                               settings=settings)
            return "wrong"

def _show_rebuzz_wrong(stdscr, user_answer, answer_targets):
    """Flash a brief 'wrong — resuming' overlay for rebuzz mode."""
    h, w = stdscr.getmaxyx()
    bw = min(w - 4, 52)
    bh = 5
    by = h // 2 - 2
    bx = (w - bw) // 2
    win = curses.newwin(bh, bw, by, bx)
    win.bkgd(" ", C_NORMAL())
    draw_box(win, 0, 0, bh, bw, title=" ✗ Wrong — resuming... ", color=C_ERR() | curses.A_BOLD)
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

    # Title bar
    left_info = f"  Q {qi}/{total}  |  Score: {score:+d}  |  ✓{correct}  ✗{wrong}"
    draw_title_bar(stdscr, left_info.center(w))

    # Status bar
    if buzzed:
        draw_status_bar(stdscr, "  🔔 BUZZED — type your answer!")
    elif end_of_question:
        draw_status_bar(stdscr, "  End of question — press any key")
    else:
        draw_status_bar(stdscr, "  SPACE/B to buzz   S settings   Q to quit")

    # Meta info
    meta = "  ".join(filter(None, [category, subcategory,
                                    f"Diff: {difficulty}" if difficulty else "",
                                    set_name]))
    safe_addstr(stdscr, 2, 2, meta[:w-4], C_DIM())

    # Question box
    bx, bw = 1, w - 2
    by = 3
    available_h = h - 6  # leave room for title, meta, status
    draw_box(stdscr, by, bx, available_h, bw,
             title="Tossup", color=C_ACCENT())

    text_w = bw - 4
    # Build the revealed text word by word with styling
    # We render the revealed words, highlighting power words

    display_words = []
    for i, word in enumerate(revealed):
        display_words.append(word)
    full_revealed = " ".join(display_words)

    lines = wrap_words(full_revealed, text_w)
    ty = by + 1
    for line in lines:
        if ty >= by + available_h - 1:
            break
        safe_addstr(stdscr, ty, bx + 2, line, C_NORMAL())
        ty += 1

    # Buzz marker
    if buzz_index is not None:
        buzz_word = all_words[buzz_index] if buzz_index < len(all_words) else ""
        buzz_text = f"  ⚡ Buzzed after: \"{buzz_word}\""
        safe_addstr(stdscr, ty + 1, bx + 2, buzz_text[:bw-4], C_WARN() | curses.A_BOLD)

    # Progress bar
    progress = len(revealed) / max(len(all_words), 1)
    bar_w = bw - 4
    filled = int(bar_w * progress)
    bar = "█" * filled + "░" * (bar_w - filled)
    safe_addstr(stdscr, by + available_h - 2, bx + 2, bar[:bar_w], C_ACCENT())

    stdscr.refresh()

def get_buzz_answer(stdscr):
    """Show a buzz prompt and get the player's answer."""
    h, w = stdscr.getmaxyx()
    MAX_ANS = min(50, w - 12)
    bw = MAX_ANS + 20
    bh = 5
    by = h // 2 - 2
    bx = max(0, (w - bw) // 2)

    win = curses.newwin(bh, bw, by, bx)
    win.bkgd(" ", C_NORMAL())
    draw_box(win, 0, 0, bh, bw, title=" ⚡ BUZZ! ⚡ ", color=C_ERR() | curses.A_BOLD)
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
    """Show the full question + answer reveal screen."""
    stdscr.clear()
    h, w = stdscr.getmaxyx()

    if dead:
        title = "  ⏱  Time's Up!  "
        title_attr = C_WARN() | curses.A_BOLD
    elif correct:
        title = "  ✓  Correct! +10  "
        title_attr = C_OK() | curses.A_BOLD
    else:
        title = "  ✗  Wrong! -5  "
        title_attr = C_ERR() | curses.A_BOLD

    draw_title_bar(stdscr, title)
    draw_status_bar(stdscr, "  Any key for next question   S settings   Q to quit")

    # Result badge
    if not dead:
        badge = "✓  CORRECT" if correct else "✗  WRONG"
        badge_attr = C_OK() | curses.A_BOLD if correct else C_ERR() | curses.A_BOLD
        center_text(stdscr, 2, badge, badge_attr)

        if user_answer is not None:
            center_text(stdscr, 3, f"You answered: \"{user_answer}\"", C_NORMAL())

    # Answer
    safe_addstr(stdscr, 5, 2, "ANSWER:", C_ACCENT() | curses.A_BOLD)
    safe_addstr(stdscr, 5, 10, answer_display[:w-14], C_OK() | curses.A_BOLD)

    if answer_targets:
        alts = " / ".join(answer_targets)
        safe_addstr(stdscr, 6, 2, f"Accepts: {alts[:w-12]}", C_DIM())

    # Full question text
    bx, bw = 1, w - 2
    by = 8
    available_h = h - 10
    draw_box(stdscr, by, bx, available_h, bw, title="Full Question", color=C_DIM())

    full_text = " ".join(all_words)
    # Highlight buzz point
    if buzz_index is not None and buzz_index < len(all_words):
        before = " ".join(all_words[:buzz_index+1])
        after_words = all_words[buzz_index+1:]
        after = " ".join(after_words)

        lines_before = wrap_words(before, bw - 4)
        lines_after = wrap_words(after, bw - 4) if after else []

        ty = by + 1
        for line in lines_before:
            if ty >= by + available_h - 1:
                break
            safe_addstr(stdscr, ty, bx + 2, line, C_NORMAL())
            ty += 1
        # Buzz marker inline
        if ty < by + available_h - 1:
            safe_addstr(stdscr, ty, bx + 2, "  ⚡ ← buzzed here", C_WARN() | curses.A_BOLD)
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
            # Redraw the reveal screen after returning from settings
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
        ("Final Score",   f"{score:+d}"),
        ("Correct",       f"{correct}  (+{correct*10} pts)"),
        ("Wrong",         f"{wrong}  (-{wrong*5} pts)"),
        ("Dead (no buzz)",f"{dead}"),
        ("Accuracy",      f"{accuracy:.1f}%"),
        ("Total Questions", str(total)),
    ]

    bw = 50
    bh = len(lines) * 2 + 6
    bx = (w - bw) // 2
    by = (h - bh) // 2

    draw_box(stdscr, by, bx, bh, bw, title="Results", color=C_ACCENT())

    # Trophy
    if accuracy >= 80:
        trophy = "🏆  Excellent!"
        attr = C_OK() | curses.A_BOLD
    elif accuracy >= 50:
        trophy = "👍  Good job!"
        attr = C_WARN() | curses.A_BOLD
    else:
        trophy = "📚  Keep studying!"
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

        if choice == 0:   # Play
            play_session(stdscr, settings)
        elif choice == 1: # Manage
            manage_sets_menu(stdscr)
        elif choice == 2: # Settings
            settings_menu(stdscr, settings)
        elif choice == 3: # Quit
            break

def run():
    curses.wrapper(main)

if __name__ == "__main__":
    run()
