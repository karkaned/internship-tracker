"""Turn untrusted posting snippets into plain text and rank them locally."""

import re
from datetime import date
from html import unescape
from urllib.parse import parse_qsl, urlencode, urlsplit

from preferences import OPTIONS


def plain(value, limit=300):
    if not isinstance(value, str):
        return ""
    value = value[:8000].encode("utf-8", "replace").decode().replace("\x00", "")
    text = re.sub(r"<[^>]*>", " ", unescape(value))
    return " ".join(text.split())[:limit]


def safe_link(value):
    """Validate the original URL without decoding, rebuilding or shortening it."""
    if not isinstance(value, str) or "\\" in value:
        return ""
    if any(c.isspace() or ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in value):
        return ""
    try:
        url = urlsplit(value)
        if (url.scheme in ("https", "http") and url.hostname and not url.username
                and "@" not in url.netloc and url.port != 0):
            return value
    except ValueError:
        pass
    return ""


# Only classify direct statements. A mention, question or condition is insufficient.
PROGRAMS = r"(?:stem opt|opt|cpt)(?:(?:\s*[/,&]\s*| and | or )(?:stem opt|opt|cpt))*"
SPONSOR = r"(?:(?:future|visa|work visa|employment) )*sponsorship"
EMPLOYER = r"(?:(?:we|the company|employer) )?"


def eligibility(snippet):
    evidence = {name: set() for name in (*OPTIONS["work_authorizations"], "Sponsorship")}
    for line in re.split(r"[.!;\n|•]+", snippet.casefold().replace("’", "'")):
        line = line.strip(" :-")
        if re.fullmatch(rf"(?:{SPONSOR}(?: is|:)? (?:available|offered|provided|yes)|"
                        rf"{EMPLOYER}(?:offer|provide|offers|provides) {SPONSOR}|"
                        rf"we (?:will )?sponsor (?:work )?visas)", line):
            evidence["Sponsorship"].add("Yes")
        elif re.fullmatch(rf"(?:no {SPONSOR}(?: (?:is )?(?:available|offered|provided))?|"
                          rf"{SPONSOR}(?: is|:)? (?:not (?:available|offered|provided)|unavailable|no)|"
                          rf"{EMPLOYER}(?:do not|does not|will not|cannot|can't|don't) (?:offer|provide) {SPONSOR}|"
                          rf"we (?:do not|will not|cannot|can't|don't) sponsor (?:work )?visas)", line):
            evidence["Sponsorship"].add("No")

        for answer, pattern in [
            ("Yes", rf"({PROGRAMS})(?: candidates| students| applicants)?(?: are| is|:)? (?:accepted|eligible|welcome|supported|yes)"),
            ("Yes", rf"{EMPLOYER}accepts? ({PROGRAMS})(?: candidates| students| applicants)?"),
            ("No", rf"({PROGRAMS})(?: candidates| students| applicants)?(?: are| is|:)? (?:not accepted|not eligible|not supported|no)"),
            ("No", rf"(?:no|we do not accept) ({PROGRAMS})(?: candidates| students| applicants)?"),
        ]:
            match = re.fullmatch(pattern, line)
            if match:
                for name in re.findall(r"stem opt|opt|cpt", match[1]):
                    evidence[name.upper()].add(answer)

    return {name: next(iter(values)) if len(values) == 1 else "Unknown"
            for name, values in evidence.items()}


def normalize_job(item):
    title = plain(item.get("title"))
    link = safe_link(item.get("link"))
    if not title or not link:
        return None
    location = plain(item.get("location"))
    snippet = plain(item.get("snippet"), 5000)
    details = " ".join([title, location, snippet]).casefold()
    details = re.sub(r"\b(?:no|not|non|isn't)[ -](?:a )?(?:remote|hybrid|on[ -]?site)\b", "", details)
    if re.search(r"\bhybrid\b", details):
        mode = "Hybrid"
    elif re.search(r"\b(?:on[ -]?site|in[ -]person|in[ -]office)\b", details):
        mode = "On-site"
    elif re.search(r"\b(?:remote|work from home|fully distributed)\b", details):
        mode = "Remote"
    else:
        mode = "Unknown"

    kind = plain(item.get("type"), 80)
    # Prefer the provider's type and title over incidental schedule mentions.
    schedule = " ".join([kind, title])
    if not re.search(r"\b(?:full|part)[ -]?time\b", schedule, re.I):
        schedule += " " + snippet
    employment = [label for label, pattern in (
        ("Internship", r"\bintern(?:ships?|s)?\b"),
        ("Full-time", r"\bfull[ -]?time\b"),
        ("Part-time", r"\bpart[ -]?time\b"),
    ) if re.search(pattern, schedule, re.I)]
    if kind and not re.fullmatch(r"full[ -]?time|part[ -]?time|internship", kind, re.I):
        employment.append(kind)
    try:
        # Only the calendar date is displayed. Jooble may send seven fractional digits.
        updated = date.fromisoformat(plain(item.get("updated"))[:10]).isoformat()
    except ValueError:
        updated = ""
    identifier = item.get("id")
    return {
        "id": str(identifier)[:100] if isinstance(identifier, (str, int)) else "",
        "title": title, "company": plain(item.get("company")), "link": link,
        "location": location, "mode": mode, "employment": employment,
        "salary": plain(item.get("salary"), 120), "source": plain(item.get("source"), 120),
        "updated": updated, "snippet": snippet, "eligibility": eligibility(snippet),
    }


def identity_keys(job):
    """Normalize only the comparison key. The card uses the untouched job link."""
    url = urlsplit(job["link"])
    params = [(k, v) for k, v in parse_qsl(url.query)
              if not k.casefold().startswith("utm_") and k.casefold() not in ("ref", "source")]
    yield ("url", url.netloc.casefold(), url.path.rstrip("/"), urlencode(sorted(params)))
    if job["id"]:
        yield ("id", job["id"])
    if job["company"] and job["location"]:
        yield tuple(job[field].casefold() for field in ("company", "title", "location"))


def score(job, prefs):
    """Prefer matches. Keep incomplete postings visible, including unknown eligibility."""
    points = 0
    title = job["title"].casefold().replace("-", " ")
    if any(re.search(r"(?<!\w)" + re.escape(role.casefold().replace("-", " ")) + r"(?!\w)", title)
           for role in prefs["roles"] + prefs["custom_titles"]):
        points += 5
    if not prefs["anywhere_usa"] and any(
        location.casefold() in job["location"].casefold() for location in prefs["locations"]
    ):
        points += 3
    if job["mode"] in prefs["work_modes"]:
        points += 3
    if set(job["employment"]).intersection(prefs["employment_types"]):
        points += 3
    eligibility = job["eligibility"]
    selected = [eligibility[name] for name in prefs["work_authorizations"]]
    if "Yes" in selected:
        points += 3
    elif selected and all(value == "No" for value in selected):
        points -= 4
    if prefs["future_sponsorship"] == "Yes":
        points += {"Yes": 4, "No": -5, "Unknown": 0}[eligibility["Sponsorship"]]
    return points


def recommend(jobs, prefs):
    seen = set()
    results = []
    for job in sorted(jobs, key=lambda job: score(job, prefs), reverse=True):
        keys = set(identity_keys(job))
        if seen.isdisjoint(keys):
            results.append(job)
        seen.update(keys)
    return results
