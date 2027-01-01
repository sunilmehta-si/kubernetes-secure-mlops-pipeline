"""Find personal data in ticket text before it reaches training (gate G1, threat T2).

A deliberately small, dependency-free scanner for the identifiers that most often leak into support tickets: email
addresses, phone numbers, payment card numbers and IBANs. Card numbers must pass the Luhn checksum and IBANs the
mod-97 check, so order numbers and ticket references are not mistaken for them. Findings are always masked: a
report about personal data must not become a copy of it.

Names are found where tickets usually carry them: a self-introduction ("my name is Priya Shah", "my name's Tom",
"this is Tom", or a form's "Name: Priya Shah" line, in capitals too), a greeting ("Dear Ms Okafor") and a
sign-off ("Regards, Jan de Vries", or the name alone on the line below). A name mentioned in
passing ("ask Priya") and street addresses still need a statistical tool such as Presidio and are not covered.
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass

# Letters and digits of any script, as addresses may hold them (josé@example.com, an internationalised domain). An
# underscore after it is Markdown's closing one (_jane@example.com_), unless a word goes on (git@host.repo_name)
EMAIL = re.compile(r"\b[\w.%+-]+@[\w-]+(?:\.[\w-]+)*\.[^\W\d_]{2,}(?!_*[^\W_])")
# +country code (or 00 and the country code, as Europe and India dial abroad: 0044 20 ...; either one in brackets as
# web forms print it: (+44) 20 ...) and 7-14 more digits, the trunk 0 in brackets allowed after it (+44 (0)20 ...) or
# the area code in them (+49 (30) 901820), or 10-11 digits written as a phone number (with spaces, dots or
# dashes): 3-3-4 ((415)555-0134, 415.555.0134), or a national number after its trunk 0 (020 7946 0958, 07700 900123, or
# the area code in brackets: (020) 7946 0958, or a French number's five pairs: 06 12 34 56 78), whose digit count is
# checked in scan. A date (05.11.2026, 09-30-2026) is not the start of one: with the hour written after it, it has as
# many digits
PHONE = re.compile(r"(?<![\w#])(?:(?:\+\d{1,3}|00[1-9]\d{0,2}(?=[\s.-])|\((?:\+|00)[1-9]\d{0,2}\))[\s.-]?(?:\(0\)[\s.-]?)?"
                   r"(?:\d(?:[\s.-]?\d){6,13}|\(\d{1,5}\)[\s.-]?\d(?:[\s.-]?\d){4,11})"
                   r"|(?:\(\d{3}\)[\s.-]?|\(?\d{3}\)?[\s.-])\d{3}[\s.-]\d{4}"
                   r"|(?P<national>(?!0\d[\s.-][0-3]?\d[\s.-](?:19|20)\d\d(?!\d))"
                   r"(?:0[1-9](?P<between>[\s.-])\d\d(?:(?P=between)\d\d){3}(?![\s.-]?\d)"
                   r"|(?:\(0\d{1,5}\)[\s.-]?|0\d{1,5}[\s.-])\d{2,6}(?:[\s.-]\d{2,6}){0,2})))(?!\w)")
# The spaces and dashes a web page, a PDF or a banking app sets inside a number to keep it on one line: no-break,
# figure, thin and narrow no-break spaces, and the hyphen, non-breaking hyphen, figure dash and en dash. scan reads
# each as the plain space or hyphen these patterns know, one character for one, so nothing else in the text moves.
_AS_TYPED = str.maketrans({**dict.fromkeys("\u00a0\u2007\u2009\u202f", " "),
                           **dict.fromkeys("\u2010\u2011\u2012\u2013", "-")})
# Characters that show nothing. A soft hyphen or a joiner is only ever inside a word; a zero-width space is where a web
# page lets a long word break, so it is dropped only between two digits or beside the @, dot or dash of an address, and
# still parts two words elsewhere.
_INVISIBLE = re.compile(r"[\u00ad\u200c\u200d\u2060\ufeff]+|(?<=\d)\u200b+(?=\d)|(?<=[@._-])\u200b+|\u200b+(?=[@._-])")
# A run of digit groups split by single spaces or dashes; the card number is found inside it (see _card_in)
CARD = re.compile(r"(?<!\d)\d+(?:[ -]\d+)*(?!\d)")
# The same number written with dots, as phone numbers are; scan reads the dots as spaces. Only four groups of four, so
# decimals, versions and IP addresses next to each other are not joined into one.
DOTTED_CARD = re.compile(r"(?<![\d.])\d{4}(?:\.\d{4}){3}(?!\.?\d)")
# In groups of four split by spaces or not at all, or each split by a dash: a UUID's dashes do not fall every four.
# Written in capitals or not; the mod-97 check, made on the capitalised value, keeps out words that look like one
IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?:(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,3})?"
                  r"|(?:-[A-Z0-9]{4}){2,7}(?:-[A-Z0-9]{1,3})?)\b", re.IGNORECASE)
# Letters of the Latin alphabets, accented ones included: Élodie, Łukasz, Øyvind and Zoë are names too
_UP = "A-Z" + "".join(c for c in map(chr, range(0xC0, 0x250)) if c.isupper())
_LO = "a-z" + "".join(c for c in map(chr, range(0xC0, 0x250)) if c.islower())
# A capitalised word, allowing O'Brien and D'Angelo (also with ’, as phones type the apostrophe) and Jean-Luc, and
# particles inside a name (van, de, da, al, bin)
_WORD = f"(?:[{_UP}][{_LO}]*['’][{_UP}][{_LO}]+|[{_UP}][{_LO}]+(?:['’-][{_UP}]?[{_LO}]+)?)"
# (on one line: the line after a sign-off or a form's name field is not more of the name)
_NAME = _WORD + r"(?:[ \t]+(?:(?:van|von|de|da|del|di|al|bin|der|den)[ \t]+)?" + _WORD + r"){0,2}"
# A name written in capitals, as forms are filled in: two words or more, since one ("TBD", "USB") is as often no name
_CAPITALS = f"[{_UP}]{{2,}}(?:[ \\t]+[{_UP}]+(?:['’-][{_UP}]+)?){{1,3}}(?![^\\W_])"
_CLOSING = r"(?:[Rr]egards|[Tt]hanks|[Tt]hank you|[Cc]heers|[Ss]incerely|[Ff]aithfully|[Bb]est(?: wishes)?)"
# What stands there is another closing or greeting, not who signs: "Many thanks", "Regards", "Tom" on three lines
_WHO = r"(?!(?i:regards|thanks|cheers|best|warm|warmest|kind|kindest|many|yours|sincerely|hello|hi|dear)\b)"
NAME_CUES = re.compile(
    r"(?:\b(?:[Mm]y name(?:\s+is|['’]s)\s*:?|[Tt]his is|[Ii] am|[Ii]['’]m)\s+(?P<intro>" + _NAME + r")"
    r"|(?m:^)[ \t]*(?:(?i:full|customer)\s+)?(?i:name)[ \t]*:[ \t]*(?P<field>" + _NAME + "|" + _CAPITALS + r")"
    r"|\b(?:[Dd]ear|[Hh]i|[Hh]ello)(?:\s*,\s*|\s+)(?:(?:Mr|Mrs|Ms|Dr)\.?\s+)?(?P<greeting>" + _NAME + r")"
    r"|\b" + _CLOSING + r"\s*,\s*" + _WHO + "(?P<signoff>" + _NAME + r")"
    # or with no comma, when the closing ends its line and the name has one of its own
    r"|(?m:^|[.,!?])[ \t]*(?:(?i:with|kind|kindest|best|warm|warmest|many|yours)[ \t]+){0,2}" + _CLOSING +
    r"[ \t]*(?:[.!][ \t]*)?\r?\n\s*" + _WHO + "(?P<signature>" + _NAME + r")[ \t]*[.,]?[ \t]*(?=\r?\n|\Z))")
# Words that follow those cues without being a person: "this is Urgent", "Thanks, Support Team", "Hi All", and the
# first word of a sentence after "Hi," ("Hi, Can you help")
NOT_A_NAME = {"all", "team", "support", "there", "everyone", "again", "urgent", "still", "not", "unable", "the",
              "a", "an", "sorry", "happy", "billing", "shipping", "security", "account", "technical", "customer",
              "service", "sir", "madam", "you", "your", "it", "my", "our", "we", "please", "regarding", "about",
              "writing", "contacting", "following", "very", "so", "really", "just", "now", "can", "could", "would",
              "will", "is", "are", "do", "does", "did", "when", "how", "what", "why", "where", "good", "thanks",
              "thank", "hope", "hoping"}


@dataclass(frozen=True)
class Finding:
    kind: str
    masked: str


def _luhn(digits: str) -> bool:
    total, double = 0, False
    for d in reversed(digits):
        n = int(d) * (2 if double else 1)
        total += n - 9 if n > 9 else n
        double = not double
    return total % 10 == 0


def _card_in(run: str) -> str | None:
    """The longest stretch of whole digit groups in a run that is a card number (13-19 digits, Luhn). A card is often
    written next to another number, an expiry, a CVV or a reference, and the run as a whole then fails the check."""
    groups = re.split(r"[ -]", run)
    best = (0, None)                            # (groups, digits) of the longest stretch so far, the first if equal
    for start in range(len(groups)):
        digits = ""
        # Only stretches of up to 19 digits are looked at, at most 19 groups from each start: joining every stretch
        # of a run first took time with the cube of its groups, minutes for one pasted column of numbers.
        for size, group in enumerate(groups[start:start + 19], 1):
            digits += group
            if len(digits) > 19:
                break
            if len(digits) >= 13 and size > best[0] and _luhn(digits):
                best = (size, digits)
    return best[1]


def _iban_ok(value: str) -> bool:
    s = value.replace(" ", "").replace("-", "").upper()
    if not 15 <= len(s) <= 34:
        return False
    rearranged = s[4:] + s[:4]
    try:
        return int("".join(str(int(ch, 36)) for ch in rearranged)) % 97 == 1
    except ValueError:      # "İ" or the Kelvin sign: [A-Z] takes them when case is ignored, base 36 does not
        return False


def _iban_in(value: str) -> str | None:
    """The IBAN at the start of a match. The pattern also takes a short word after it ("... 7034 for the refund"),
    which fails mod 97, so words are dropped from the end until the value passes or is too short to be one."""
    while True:
        if _iban_ok(value):
            return value
        cut = max(value.rfind(" "), value.rfind("-"))
        if cut < 0:
            return None
        value = value[:cut]


def _ibans(text: str) -> list[tuple[int, int, str]]:
    """(start, end, value) of every IBAN. The pattern reads any words of four letters or digits as an IBAN's groups,
    so a reference before a real one ("AB12 iban GB82 WEST ...") takes it into its own match: when a match holds no
    IBAN at its start, the search goes on from just after that start, not after the whole match."""
    found, at = [], 0
    while m := IBAN.search(text, at):
        value = _iban_in(m.group())
        if value:
            found.append((m.start(), m.start() + len(value), value))
        at = m.start() + (len(value) if value else 1)
    return found


def _mask(value: str, keep: int = 2) -> str:
    chars = [c for c in value if not c.isspace()]
    if len(chars) <= 2 * keep:      # a two-letter name: its kept ends are all of it, so nothing is kept
        return "***"
    return "".join(chars[:keep]) + "*" * max(3, len(chars) - 2 * keep) + "".join(chars[-keep:])


def scan(text: str) -> list[Finding]:
    # Composed first: macOS writes é as e and a combining accent, which is no letter to the patterns below
    text = unicodedata.normalize("NFC", _INVISIBLE.sub("", text)).translate(_AS_TYPED)
    text = DOTTED_CARD.sub(lambda m: m.group().replace(".", " "), text)
    found = [Finding("email", _mask(m.group(), 1)) for m in EMAIL.finditer(text)]
    ibans = _ibans(text)
    taken = []                                  # spans of cards and IBANs, whose digit groups are not phones
    for m in CARD.finditer(text):
        if any(start <= m.start() < end for start, end, _ in ibans):        # an IBAN's digits are not also a card
            continue
        digits = _card_in(m.group())
        if digits:
            found.append(Finding("payment card", _mask(digits)))
            taken.append((m.start(), m.end()))
    found += [Finding("IBAN", _mask(v.replace("-", "").upper())) for _, _, v in ibans]
    taken += [(start, end) for start, end, _ in ibans]
    for m in NAME_CUES.finditer(text):
        name = next(g for g in (m["intro"], m["field"], m["greeting"], m["signoff"], m["signature"]) if g)
        if name.split()[0].lower() not in NOT_A_NAME:
            found.append(Finding("name", _mask(name, 1)))
    cards = {f.masked for f in found if f.kind == "payment card"}
    for m in PHONE.finditer(text):
        digits = re.sub(r"\D", "", m.group())
        if m["national"] and not 10 <= len(digits) <= 11:          # a date or a short reference, not a phone
            continue
        if any(start <= m.start() < end for start, end in taken):
            continue
        if _mask(digits) not in cards:                          # a card number is not also a phone number
            found.append(Finding("phone", _mask(digits)))
    return found


def summary(texts) -> tuple[int, Counter, list[str]]:
    """(tickets with personal data, findings by kind, up to three masked examples)."""
    rows, kinds, examples = 0, Counter(), []
    for text in texts:
        found = scan(text)
        if found:
            rows += 1
            kinds.update(f.kind for f in found)
            examples += [f"{f.kind} {f.masked}" for f in found][: max(0, 3 - len(examples))]
    return rows, kinds, examples
