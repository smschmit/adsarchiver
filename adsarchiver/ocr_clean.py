"""Tidy Google ad text read out of screenshots by the scraper's OCR.

Conservative on purpose: it removes clutter that is never ad content and fixes the advertiser's name
when OCR misread it. It keeps everything else, including sitelinks, review summaries, display URLs,
"Top pages" lists, star ratings, prices, promotions and passages too garbled to repair (those need a
person's judgment; see the Nov 30 cleanup of the Competitor Ad Archive).

What it changes:
- logo or favicon characters read as text in front of the advertiser's name ("(fa) Frankenberger ..."),
  and the advertiser's name when it was misread ("IlvyWise", "Qutschool", "[he Princeton Review")
- expand arrows and counters ("More v", "+4 v", a lone "v" or "Vv")
- icons read as letters ("a9" before "Reviewers", "a8" before "Sign up", "Iv"/"[7"/"i»" in "Review insights")
- rating stars read as letters ("4.7 HH Hkh do (13)" -> "4.7 (13)")
- words split by a line break ("e- readers" -> "e-readers")
- text whose UTF-8 was decoded twice ("Sylvan€™s" -> "Sylvan's")
"""
from __future__ import annotations

import re

_MOJIBAKE = [("â€™", "’"), ("â€˜", "‘"), ("â€œ", "“"), ("â€\x9d", "”"), ("â€“", "–"), ("â€”", "—"),
             ("â€¦", "…"), ("€™", "'"), ("Â®", "®"), ("Â ", " ")]
# Short real words that can open an ad; never treated as logo junk.
_WORDS = {"a", "an", "the", "our", "we", "get", "why", "try", "is", "for", "now", "new", "top", "all",
          "you", "your", "who", "how", "see", "no", "not", "and", "are", "can", "do", "go", "in", "on",
          "at", "by", "to", "up", "it", "its", "one", "two", "ten", "fun", "far", "be", "my", "us"}
_JUNK_TOKEN = re.compile(r"^[^A-Za-z]*[A-Za-z]{0,3}[^A-Za-z]*$")
_INSIGHT_ICONS = {"Iv", "lv", "I»", "i»", "l»", "[7", "Is", "ls", "is", "|", "Ii", "li"}
_STARS = re.compile(r"(Rating for \S+ \d\.\d)\s+([^()\n]{1,16}?)\s*(\(\d[\d,.]*K?\))")
_STAR_GLYPH = re.compile(r"(\d\.\d)\s*[*★]\s*(\(\d[\d,.]*K?\))")
_URL = re.compile(r"^(?:https?:?/*)?(?:www\.)?[\w-]+(?:\.[\w-]+)*\.(?:com|org|edu|net|us|io)(?:/\S*)?$", re.I)
_WRAP = re.compile(r"(?<=[A-Za-z0-9])- (?=[A-Za-z0-9])")


def fix_encoding(s: str) -> str:
    for bad, good in _MOJIBAKE:
        s = s.replace(bad, good)
    return s


def _letters(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _close(a: str, b: str) -> int:
    """Edit distance, giving up above 2 (only 0, 1, 2 or 3 are returned)."""
    if abs(len(a) - len(b)) > 2:
        return 3
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        if min(cur) > 2:
            return 3
        prev = cur
    return min(prev[-1], 3)


def name_forms(*names: str | None, domain: str | None = None) -> list[tuple[str, str]]:
    """(letters-only key, display spelling) for each advertiser name and the leading words of it,
    so "Frankenberger Associates Learning Solutions Center" also matches "Frankenberger Associates".
    The site domain's first label ("commlearn" for commlearn.com) catches names the ad shortens;
    it only ever matches exactly, so its lowercase spelling is never written into the text."""
    out, seen = [], set()
    for n in names:
        if not n:
            continue
        words = n.split()
        for k in range(len(words), 0, -1):
            form = " ".join(words[:k])
            key = _letters(form)
            if len(key) >= 5 and key not in seen:
                seen.add(key)
                out.append((key, form))
    if domain:
        stem = _letters(domain.split(".")[0])
        if len(stem) >= 5 and stem not in seen:
            out.append((stem, stem))
    out.sort(key=lambda kf: -len(kf[1].split()))
    return out


def _match_name(tokens: list[str], forms: list[tuple[str, str]]) -> tuple[int, str] | None:
    """If tokens start with an advertiser name, return how many tokens it spans and the spelling to use.
    A name read correctly is kept as written. A misread one (at most one wrong letter per word, two in
    all) is replaced with the known spelling. The match always spans exactly the name's own words."""
    for fkey, form in forms:                                    # longest names first
        words = form.split()
        span = tokens[:len(words)]
        if len(span) < len(words):
            continue
        if _letters(" ".join(span)) == fkey:
            return len(words), " ".join(span)
        if len(fkey) < 7 or form.islower():                     # short names and bare domains: exact only
            continue
        dists = [_close(_letters(t), _letters(w)) for t, w in zip(span, words)]
        if all(d <= 1 for d in dists) and 0 < sum(dists) <= 2:
            return len(words), form
    return None


def _strip_logo(tokens: list[str], forms: list[tuple[str, str]]) -> list[str]:
    for skip in range(0, 4):
        if skip >= len(tokens):
            break
        if skip and not all(_JUNK_TOKEN.match(t) and not (re.fullmatch(r"[A-Za-z]+[.,:;!?]?", t)
                                                          and t.lower().rstrip(".,:;!?") in _WORDS)
                            for t in tokens[:skip]):
            break
        if sum(len(t) for t in tokens[:skip]) > 10:
            break
        m = _match_name(tokens[skip:], forms)
        if m:
            n, spelling = m
            return spelling.split() + tokens[skip + n:]
        if skip and len(tokens) > skip and _URL.search(tokens[skip]):     # logo in front of a display URL
            return tokens[skip:]
    return tokens


def _fix_name_misreads(tokens: list[str], forms: list[tuple[str, str]]) -> list[str]:
    """One-word names misread anywhere in the line ("Why choose IlvyWise?")."""
    singles = [(k, f) for k, f in forms if " " not in f and len(k) >= 6]
    if not singles:
        return tokens
    out = []
    for t in tokens:
        m = re.fullmatch(r"([^A-Za-z0-9]*)([A-Za-z0-9][\w»]*?)([^\w]*)", t)
        if m:
            lead, core, trail = m.groups()
            key = _letters(core)
            for k, f in singles:
                # one misread letter, but not the name plus a suffix ("Kaplans") or a different word
                if key != k and abs(len(key) - len(k)) <= 1 and not key.startswith(k) and _close(key, k) == 1:
                    t = lead + f + trail
                    break
        out.append(t)
    return out


def clean_line(line: str, forms: list[tuple[str, str]]) -> str:
    s = fix_encoding(line)
    tokens = _strip_logo(s.split(), forms)
    tokens = _fix_name_misreads(tokens, forms)
    s = " ".join(tokens)
    s = re.sub(r"\+\d+\s+v\b", "", s)                          # "+4 v" sitelink counter
    s = re.sub(r"\bMore v\b", "More", s)
    s = re.sub(r"(?<=\s)(?:v|Vv)(?=\s|$)", "", s)               # lone expand arrows
    s = re.sub(r"~\s+(?=View \d+ prices?)", "", s)
    s = re.sub(r"\ba9\s+(?=Reviewers)", "", s)
    s = re.sub(r"\ba8\s+(?=Sign up)", "", s, flags=re.I)
    s = re.sub(r"(Review insights)((?:\s+\S+){0,12})",
               lambda m: m.group(1) + " ".join([""] + [w for w in m.group(2).split() if w not in _INSIGHT_ICONS]),
               s)
    s = _STARS.sub(lambda m: f"{m.group(1)} {m.group(3)}" if not re.search(r"\d", m.group(2)) else m.group(0), s)
    s = _STAR_GLYPH.sub(r"\1 \2", s)
    s = _WRAP.sub("-", s)
    return re.sub(r"\s{2,}", " ", s).strip()


def clean_ocr_text(text: str | None, *names: str | None, domain: str | None = None) -> str | None:
    """Clean each line (one line per ad variation) and keep the line breaks.
    names: the advertiser's names (Organizations name, Google account name); domain: its website."""
    if not text:
        return text
    forms = name_forms(*names, domain=domain)
    return "\n".join(clean_line(line, forms) for line in text.split("\n"))
