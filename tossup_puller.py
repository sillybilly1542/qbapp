#!/usr/bin/env python3
"""
Fetch quizbowl tossups from the QBReader API based on user-provided
search text, categories, subcategories, alternate subcategories, and
difficulties, then save the results as JSON in a `data/` folder next
to this script.

Run with:
    python3 app.py

Requires:
    pip install requests questionary
"""

import json
import os
import sys
from datetime import datetime

import requests
import questionary

API_URL = "https://www.qbreader.org/api/query"

# Official QBReader top-level categories
CATEGORIES = [
    "Literature",
    "History",
    "Science",
    "Fine Arts",
    "Religion",
    "Mythology",
    "Philosophy",
    "Social Science",
    "Current Events",
    "Geography",
    "Other Academic",
    "Trash",
]

# Subcategories that exist under each category. Categories not listed
# here (Religion, Mythology, Philosophy, Current Events, Geography,
# Other Academic) don't have subcategories of their own in QBReader.
SUBCATEGORIES_BY_CATEGORY = {
    "Literature": [
        "American Literature",
        "British Literature",
        "Classical Literature",
        "European Literature",
        "World Literature",
        "Other Literature",
    ],
    "History": [
        "American History",
        "Ancient History",
        "European History",
        "World History",
        "Other History",
    ],
    "Science": ["Biology", "Chemistry", "Physics", "Other Science"],
    "Fine Arts": ["Visual Fine Arts", "Auditory Fine Arts", "Other Fine Arts"],
    "Social Science": ["Social Science"],
    "Trash": [
        "Movies",
        "Music",
        "Sports",
        "Television",
        "Video Games",
        "Other Pop Culture",
    ],
}

# Every subcategory under Literature can carry one of these alternate
# subcategories.
_LITERATURE_ALTS = ["Drama", "Long Fiction", "Poetry", "Short Fiction", "Misc Literature"]

# Alternate subcategories, keyed by the specific subcategory they attach to.
ALTERNATES_BY_SUBCATEGORY = {
    "Other Science": ["Math", "Astronomy", "Computer Science", "Earth Science", "Engineering", "Misc Science"],
    "Other Fine Arts": ["Architecture", "Dance", "Film", "Jazz", "Musicals", "Opera", "Photography", "Misc Arts"],
    "Social Science": ["Anthropology", "Economics", "Linguistics", "Psychology", "Sociology", "Other Social Science"],
    **{lit_subcat: _LITERATURE_ALTS for lit_subcat in SUBCATEGORIES_BY_CATEGORY["Literature"]},
}

# QBReader difficulties are integers 0-10
DIFFICULTIES = [str(i) for i in range(0, 11)]

MAX_ALLOWED_RETURN_LENGTH = 10000
DEFAULT_MAX_RETURN_LENGTH = 25


def prompt_search_text() -> str:
    """Ask for the free-text search query. Blank is allowed (means 'any')."""
    text = input("Search text (leave blank to match any question): ").strip()
    return text


def prompt_checkbox(message: str, choices: list[str]) -> list[str]:
    """
    Show an arrow-key + spacebar checkbox menu (like the shadcn CLI add-
    components picker). Returns the list of selected values, or an
    empty list if the user selects nothing (meaning "no filter").
    """
    selected = questionary.checkbox(message, choices=choices).ask()

    # questionary returns None if the user hits Ctrl+C
    if selected is None:
        print("\nCancelled.")
        sys.exit(0)

    return selected


def prompt_subcategories(categories: list[str]) -> list[str]:
    """
    If any selected category has subcategories, offer them in a checkbox
    menu. Returns an empty list if there's nothing to offer, or if the
    user selects nothing.
    """
    available = []
    for cat in categories:
        available.extend(SUBCATEGORIES_BY_CATEGORY.get(cat, []))

    if not available:
        return []

    return prompt_checkbox(
        "Select subcategories (↑/↓ to move, space to toggle, enter to confirm; none = all):",
        available,
    )


def prompt_alternate_subcategories(subcategories: list[str]) -> list[str]:
    """
    If any selected subcategory has alternate subcategories (e.g. Social
    Science -> Psychology), offer them in a checkbox menu.
    """
    available = []
    for subcat in subcategories:
        for alt in ALTERNATES_BY_SUBCATEGORY.get(subcat, []):
            if alt not in available:
                available.append(alt)

    if not available:
        return []

    return prompt_checkbox(
        "Select alternate subcategories (↑/↓ to move, space to toggle, enter to confirm; none = all):",
        available,
    )


def prompt_max_count() -> int:
    """
    Ask how many tossups to fetch. Blank defaults to QBReader's own
    default (25). Keeps asking until a valid positive integer (or
    blank) is entered.
    """
    while True:
        raw = input(
            f"Max number of tossups to fetch "
            f"(blank for default of {DEFAULT_MAX_RETURN_LENGTH}, "
            f"max {MAX_ALLOWED_RETURN_LENGTH}): "
        ).strip()

        if raw == "":
            return DEFAULT_MAX_RETURN_LENGTH

        if raw.isdigit() and int(raw) > 0:
            return min(int(raw), MAX_ALLOWED_RETURN_LENGTH)

        print("Please enter a positive whole number, or leave blank.")


def fetch_tossups(
    query_string: str,
    categories: list[str],
    subcategories: list[str],
    alternate_subcategories: list[str],
    difficulties: list[str],
    max_count: int,
) -> dict:
    """Call the QBReader /api/query endpoint and return the JSON response."""
    params = {
        "questionType": "tossup",
        "q": query_string,
        "searchType": "answer",
        "maxReturnLength": max_count,
    }

    if categories:
        params["categories"] = ",".join(categories)

    if subcategories:
        params["subcategories"] = ",".join(subcategories)

    if alternate_subcategories:
        params["alternateSubcategories"] = ",".join(alternate_subcategories)

    if difficulties:
        params["difficulties"] = ",".join(difficulties)

    response = requests.get(API_URL, params=params, timeout=30)
    response.raise_for_status()
    return response.json()


def prompt_output_filename() -> str:
    """
    Ask what to name the output file. Blank falls back to a timestamped
    default name. Strips any .json extension the user adds (it gets
    re-added) and strips characters that aren't safe in filenames.
    """
    default_name = f"tossups_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    raw = input(f"Name for the output file (blank for '{default_name}.json'): ").strip()

    if raw == "":
        return default_name

    # Drop a trailing .json if they typed one, since we add it ourselves
    if raw.lower().endswith(".json"):
        raw = raw[: -len(".json")]

    # Keep it filesystem-safe: letters, numbers, dashes, underscores, spaces
    safe_name = "".join(c for c in raw if c.isalnum() or c in " -_").strip()

    return safe_name if safe_name else default_name


def save_results(data: dict, filename: str) -> str:
    """Write the fetched data to data/<filename>.json next to this script."""
    base_dir = os.path.dirname(os.path.abspath(__file__))
    data_dir = os.path.join(base_dir, "data")
    os.makedirs(data_dir, exist_ok=True)

    out_path = os.path.join(data_dir, f"{filename}.json")

    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)

    return out_path


def main():
    print("=== QBReader Tossup Fetcher ===\n")

    query_string = prompt_search_text()

    categories = prompt_checkbox(
        "Select categories (↑/↓ to move, space to toggle, enter to confirm; none = all):",
        CATEGORIES,
    )

    subcategories = prompt_subcategories(categories) if categories else []
    alternate_subcategories = prompt_alternate_subcategories(subcategories) if subcategories else []

    difficulties = prompt_checkbox(
        "Select difficulties (↑/↓ to move, space to toggle, enter to confirm; none = all):",
        DIFFICULTIES,
    )

    max_count = prompt_max_count()

    filename = prompt_output_filename()

    print("\nFetching tossups from QBReader...")
    try:
        data = fetch_tossups(
            query_string, categories, subcategories, alternate_subcategories, difficulties, max_count
        )
    except requests.exceptions.RequestException as e:
        print(f"Error fetching data from QBReader: {e}")
        sys.exit(1)

    tossup_count = data.get("tossups", {}).get("count", 0)
    print(f"Found {tossup_count} matching tossup(s).")

    out_path = save_results(data, filename)
    print(f"Saved results to: {out_path}")


if __name__ == "__main__":
    main()
