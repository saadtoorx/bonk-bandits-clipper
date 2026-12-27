"""Keep clips English and clean: a word filter for nudity and sexual content, and a
language check. The AI pickers are also told to reject such moments, but they only
read words, so the filter is the backstop."""

import re

UNSAFE = re.compile(
    r"\b(nude|nudes|nudity|naked|strip(per|pers|ping|tease)?|strip ?club|lap ?dance|topless|"
    r"boob(s|ies)?|tits?|titties|nsfw|porn\w*|sex(y|ual)?|onlyfans|thot|horny|kinky?|"
    r"hooker|brothel|escort|lingerie|thong|bikini|twerk\w*|booty|ass|butt)\b"
    r"|\+ ?18|18 ?\+|\[18\]", re.I)


def unsafe(*texts):
    """The first unsafe word found in any of the texts, or None."""
    for t in texts:
        m = UNSAFE.search(t or "")
        if m:
            return m.group(0)
    return None


def english(lang):
    """True for English, and for an unknown language (None/empty)."""
    return not lang or str(lang).lower().startswith("en")


def allowed(lang, cfg):
    """True when the language is one of cfg["languages"] (default English and Hindi),
    or unknown."""
    if not lang:
        return True
    want = [x.lower() for x in (cfg.get("languages") or ["en", "hi"])]
    return any(str(lang).lower().startswith(w) for w in want)


# ---- Hindi in Roman letters (captions), e.g. "क्या हुआ" -> "kya hua"
_V = {"अ": "a", "आ": "aa", "इ": "i", "ई": "i", "उ": "u", "ऊ": "oo", "ऋ": "ri", "ए": "e",
      "ऐ": "ai", "ओ": "o", "औ": "au", "ऑ": "o", "ॲ": "e"}
_M = {"ा": "a", "ि": "i", "ी": "i", "ु": "u", "ू": "oo", "ृ": "ri", "े": "e", "ै": "ai",
      "ो": "o", "ौ": "au", "ॉ": "o", "ॅ": "e"}
_C = {"क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "n", "च": "ch", "छ": "chh", "ज": "j",
      "झ": "jh", "ञ": "n", "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n", "त": "t",
      "थ": "th", "द": "d", "ध": "dh", "न": "n", "प": "p", "फ": "ph", "ब": "b", "भ": "bh",
      "म": "m", "य": "y", "र": "r", "ल": "l", "व": "v", "श": "sh", "ष": "sh", "स": "s",
      "ह": "h", "क़": "q", "ख़": "kh", "ग़": "gh", "ज़": "z", "फ़": "f", "ड़": "r", "ढ़": "rh"}
_NUKTA, _VIRAMA = "\u093c", "\u094d"
_NASAL = {"ं": "n", "ँ": "n", "ः": "h"}


def roman_hindi(text):
    """Devanagari to casual Roman Hindi; other characters are kept as they are."""
    out, i, n = [], 0, len(text)
    while i < n:
        ch = text[i]
        if i + 1 < n and text[i + 1] == _NUKTA and ch + _NUKTA in _C:
            ch, i = ch + _NUKTA, i + 1
        if ch in _C:
            out.append(_C[ch])
            nxt = text[i + 1] if i + 1 < n else ""
            if nxt in _M:
                out.append(_M[nxt])
                i += 1
            elif nxt == _VIRAMA:
                i += 1
            elif nxt and (nxt in _C or nxt in _NASAL or "\u0900" <= nxt <= "\u097f"):
                out.append("a")      # inherent vowel inside a word
            # at the end of a word the inherent "a" is dropped (kamal -> kamal)
        elif ch in _V:
            out.append(_V[ch])
        elif ch in _NASAL:
            out.append(_NASAL[ch])
        elif ch in ("।", "॥"):
            out.append(".")
        elif "\u0966" <= ch <= "\u096f":
            out.append(str(ord(ch) - 0x966))
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def romanize_words(words, lang):
    """Caption words in Roman letters for Hindi; unchanged otherwise."""
    if not lang or not str(lang).lower().startswith("hi"):
        return words
    return [dict(w, w=roman_hindi(w["w"])) for w in words]


SWEARS = re.compile(r"\b(f+u+c+k\w*|motherf\w*|sh+i+t\w*|bitch\w*|n+i+g+g+\w*|a+s+s+h+o+l+e\w*|dick(?:s|head)?\b|pussy\w*|cunt\w*)", re.I)


def bleep(text):
    """Swear words in captions shown with a star (f*cking): YouTube limits ads on Shorts
    that show strong swearing on screen."""
    return SWEARS.sub(lambda m: m.group(0)[0] + "*" + m.group(0)[2:], text or "")


def bleep_words(words):
    return [dict(w, w=bleep(w["w"])) for w in words]
