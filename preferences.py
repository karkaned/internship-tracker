"""Job preferences belong to the current workspace's SQLite database."""

import json

OPTIONS = {
    "work_modes": ("Remote", "Hybrid", "On-site"),
    "roles": ("Backend", "Frontend", "Full-Stack", "Software Engineering", "AI",
              "ML", "Data", "QA", "Web Development"),
    "employment_types": ("Internship", "Full-time", "Part-time"),
    "work_authorizations": ("CPT", "OPT", "STEM OPT"),
}
SPONSORSHIP = ("Yes", "No", "Unknown")


def load_preferences(db):
    row = db.execute("SELECT settings FROM job_preferences WHERE id = 1").fetchone()
    if row:
        return json.loads(row["settings"])
    return {
        **{name: [] for name in OPTIONS},
        "locations": [],
        "custom_titles": [],
        "anywhere_usa": False,
        "future_sponsorship": "Unknown",
    }


def parse_lines(text):
    """Keep commas within each location. Ignore blank lines and repeated entries."""
    if len(text.replace("\r\n", "\n")) > 1000:
        raise ValueError("Use at most 1,000 characters per list.")
    entries = {}
    for line in text.splitlines():
        value = " ".join(line.split())
        if len(value) > 100 or "\x00" in value:
            raise ValueError("Use up to 100 characters per entry.")
        if value:
            entries.setdefault(value.casefold(), value)
    return list(entries.values())


def save_preferences(db, form):
    settings = {}
    for name, options in OPTIONS.items():
        selected = set(form.getlist(name))
        if not selected.issubset(options):
            raise ValueError("Select only the listed options.")
        settings[name] = [option for option in options if option in selected]

    for name in ("locations", "custom_titles"):
        settings[name] = parse_lines(form.get(name, ""))
    if form.getlist("anywhere_usa") not in ([], ["yes"]):
        raise ValueError("Invalid nationwide preference.")
    settings["anywhere_usa"] = "anywhere_usa" in form

    sponsorship = form.get("future_sponsorship") or "Unknown"
    if sponsorship not in SPONSORSHIP or len(form.getlist("future_sponsorship")) > 1:
        raise ValueError("Choose one future sponsorship preference.")
    settings["future_sponsorship"] = sponsorship

    with db:
        db.execute("""
            INSERT INTO job_preferences (id, settings) VALUES (1, ?)
            ON CONFLICT(id) DO UPDATE SET settings = excluded.settings
        """, (json.dumps(settings),))
