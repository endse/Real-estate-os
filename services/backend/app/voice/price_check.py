"""Finds a wrong property price in what the agent said. Pure functions, no I/O.

A false alarm makes the agent "correct" a right price, so anything unclear is left alone.
"""

import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

LAKH = 100_000
CRORE = 10_000_000
_MAX_RUPEES = 1000 * CRORE


def _fold(word: str) -> str:
    """One spelling per word: no case, joiners or nukta, and chandrabindu as anusvara."""
    word = unicodedata.normalize("NFD", word.casefold())
    return word.translate({0x093C: None, 0x200C: None, 0x200D: None, 0x0901: 0x0902})


# Romanised Hindi 1 to 99: one entry per number, spellings separated by "/".
_ROMAN = """
ek do teen/tin char/chaar paanch/panch chhe/che/chah/chhah/chha/chheh saat aath nau das/dus
gyarah/gyaarah/gyara barah/baarah terah chaudah/chauda/choudah pandrah/pandra/pandhrah solah
satrah/satarah atharah/athaarah/atthaarah/attharah/athara unnis/unees/unnees bees
ikkis/ikkees/ikis bais/baais/baees teis/teyis/teiss/tevis/teees chaubis/chaubees/choubis
pachis/pachees/pacchis/pachchees/pachchis chhabbis/chhabees/chabbis/chhabbees
sattais/sattaees/sataais atthais/athais/atthaais/athaees untis/unatis/untees/unattis tees
ikattis/ikatis/iktees/ikkattis/iktis battis/battees taintis/tentis/taitis/taintees
chautis/chauntis/chautees/chauntees paintis/paintees/pentis chhattis/chattis/chhatis/chhattees
saintis/saintees/sentis adtis/adtees/artis/athtis untalis/unchalis/untaalis/unchaalis
chalis/chaalis/chalees/chaalees iktalis/iktaalis/ikatalis/iktalees
bayalis/bayaalis/byalis/bayalees taintalis/tentalis/taintaalis/taintalees
chavalis/chauvalis/chawalis/chavaalis/chauvalees paintalis/paintaalis/paintalees/pentalis
chhiyalis/chhiyaalis/chiyalis/chhiyalees saintalis/saintaalis/saintalees/sentalis
adtalis/adtaalis/artalis/adtalees unchas/unanchas/unchaas pachas/pachaas
ikyavan/ikyawan/ikkyavan/ikyaavan bavan/baavan/bawan tirepan/tirpan/trepan
chauvan/chauwan/chavan pachpan chhappan/chappan sattavan/sattawan/satavan
atthavan/athavan/atthawan unsath/unsaath/unsatth saath/saatth iksath/iksaath/ikasath
basath/baasath/basaath/baasaath tirsath/tirsaath/tiresath chausath/chausaath/chaunsath
painsath/painsaath/pensath chhiyasath/chhiyasaath/chiyasath/chhiyaasath sadsath/sadsaath/sarsath
adsath/adsaath/arsath unhattar/unahattar/unhatar sattar ikhattar/ikahattar/ikhatar
bahattar/bahatar tihattar/tihatar chauhattar/chauhatar
pachhattar/pachattar/pichattar/pachahattar/pachhatar chhihattar/chihattar/chhiyattar
satattar/satahattar/satatar athattar/athhattar/athahattar/athatar unasi/unaasi/unnasi/unyasi
assi/asi ikyasi/ikyaasi/ikkyasi bayasi/bayaasi/byasi tirasi/tiraasi/tirashi chaurasi/chauraasi
pachasi/pachaasi/pichasi/pachyasi chhiyasi/chhiyaasi/chiyasi sattasi/sattaasi/satasi
atthasi/atthaasi/athasi navasi/navaasi/nawasi nabbe/nabbey/nabe
ikyanve/ikyanave/ikyaanve/ikanve banve/baanve/banave/baanave tiranve/tiranave
chauranve/chauranave pachanve/pachanave/pichanve/pachaanve
chhiyanve/chhiyanave/chiyanve/chhiyaanve sattanve/sattanave/satanve atthanve/atthanave/athanve
ninyanve/ninyanave/ninanve/ninyaanve
""".split()

_DEVANAGARI = """
एक दो तीन चार पांच/पाच छह/छः/छे/छै सात आठ नौ दस ग्यारह बारह तेरह चौदह पंद्रह/पन्द्रह सोलह सत्रह
अठारह/अट्ठारह उन्नीस बीस इक्कीस बाईस तेईस चौबीस पच्चीस छब्बीस सत्ताईस/सत्ताइस अट्ठाईस/अट्ठाइस/अठाईस
उनतीस/उनत्तीस तीस इकतीस/इकत्तीस बत्तीस तैंतीस/तेंतीस चौंतीस/चौतीस पैंतीस छत्तीस सैंतीस अड़तीस
उनतालीस/उनचालीस चालीस इकतालीस बयालीस तैंतालीस/तेतालीस चवालीस/चौवालीस/चौआलीस पैंतालीस छियालीस सैंतालीस
अड़तालीस उनचास पचास इक्यावन बावन तिरेपन/तिरपन चौवन/चव्वन पचपन छप्पन सत्तावन अट्ठावन उनसठ साठ इकसठ
बासठ तिरसठ/तिरेसठ चौंसठ/चौसठ पैंसठ छियासठ सड़सठ/सरसठ अड़सठ उनहत्तर सत्तर इकहत्तर बहत्तर तिहत्तर
चौहत्तर पचहत्तर/पिचहत्तर छिहत्तर सतहत्तर अठहत्तर उन्यासी/उनासी/उन्नासी अस्सी इक्यासी बयासी तिरासी
चौरासी पचासी/पिचासी छियासी सत्तासी/सतासी अट्ठासी/अठासी नवासी नब्बे इक्यानवे/इक्यानबे बानवे/बानबे
तिरानवे/तिरानबे चौरानवे/चौरानबे पचानवे/पंचानवे छियानवे सत्तानवे अट्ठानवे निन्यानवे
""".split()

_HINDI = {
    _fold(spelling): number
    for table in (_ROMAN, _DEVANAGARI)
    for number, entry in enumerate(table, 1)
    for spelling in entry.split("/")
}
_HINDI |= {"shunya": 0, "sifar": 0, _fold("शून्य"): 0}
_HINDI |= {spelling.replace("nve", "nwe"): n for spelling, n in _HINDI.items() if "nve" in spelling}

_ENGLISH_UNITS = {
    word: number
    for number, word in enumerate(
        "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen"
        " fifteen sixteen seventeen eighteen nineteen".split()
    )
}
_ENGLISH_TENS = {
    word: 10 * number
    for number, word in enumerate(
        "twenty thirty forty fifty sixty seventy eighty ninety".split(), 2
    )
}


def _words(text: str) -> frozenset[str]:
    return frozenset(_fold(w) for w in text.split())


_HUNDRED = _words("hundred sau सौ")
_CRORE_WORDS = _words("crore crores cr cror karod karor karoad करोड़ क्रोर")
_LAKH_WORDS = _words("lakh lakhs lac lacs laakh लाख")
_THOUSAND = _words("thousand hazaar hazar hajaar hajar हज़ार")
_UNITS = _CRORE_WORDS | _LAKH_WORDS | _THOUSAND
_POINT = _words("point dashamlav पॉइंट प्वाइंट पोइंट दशमलव")
_AND = _words("and aur और")
_ONE_AND_HALF = _words("dedh derh डेढ़")
_TWO_AND_HALF = _words("dhai adhai dhaai adhaai ढाई अढ़ाई")
_OFFSETS = {
    **dict.fromkeys(_words("sava sawa सवा"), Decimal("0.25")),
    **dict.fromkeys(_words("saade sade sadhe saadhe साढ़े"), Decimal("0.5")),
    **dict.fromkeys(_words("paune pone paunay पौने"), Decimal("-0.25")),
}
_FRACTIONS = _words("half quarter aadha adha आधा")
_ARTICLES = _words("a ek एक")
_RUPEE = _words("₹ rs inr rupees rupee rupaye rupaiye रुपये रुपए रुपया")
_NUMBERISH = (
    frozenset(_HINDI)
    | frozenset(_ENGLISH_UNITS)
    | frozenset(_ENGLISH_TENS)
    | frozenset(_OFFSETS)
    | _ONE_AND_HALF
    | _TWO_AND_HALF
    | _HUNDRED
    | _POINT
    | _FRACTIONS
)
# A number straight after an amount that belongs to these is not the rest of the amount.
_NOT_THE_REST = _words("bhk बीएचके dum mein में hi ही bedroom")

_TOKEN = re.compile(
    r"[0-9]+(?:,[0-9]+)*(?:\.[0-9]+)?|[A-Za-z]+|[\u0900-\u0963\u0971-\u097f\u200c\u200d]+|\S"
)
_GROUPED = re.compile(r"(\d{1,2}(,\d\d)*,\d{3}|\d{1,3}(,\d{3})+)(\.\d+)?")
_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
_STOPS = frozenset(",;:.?!।…()\"'")


@dataclass(frozen=True)
class Amount:
    rupees: int
    start: int
    end: int


@dataclass(frozen=True)
class _Token:
    word: str
    start: int
    end: int


def _tokens(text: str) -> list[_Token]:
    text = text.translate(_DIGITS)
    return [_Token(_fold(m.group()), *m.span()) for m in _TOKEN.finditer(text)]


def _is_digits(word: str) -> bool:
    return word[:1].isdigit()


def _numberish(word: str) -> bool:
    return _is_digits(word) or word in _NUMBERISH


class _Reader:
    def __init__(self, text: str) -> None:
        self.tokens = _tokens(text)

    def word(self, i: int) -> str:
        return self.tokens[i].word if 0 <= i < len(self.tokens) else ""

    def glued(self, i: int) -> bool:
        """Digits stuck to a letter, as in a reference such as V6466."""
        if not 0 < i < len(self.tokens) or not _is_digits(self.word(i)):
            return False
        before = self.tokens[i - 1]
        return before.end == self.tokens[i].start and before.word.isalpha()

    def small(self, i: int) -> tuple[int, int] | None:
        """A number below 100 in words, and the next position."""
        word = self.word(i)
        if word in _ENGLISH_TENS:
            j = i + 2 if self.word(i + 1) == "-" else i + 1
            ones = _ENGLISH_UNITS.get(self.word(j), 0)
            if 0 < ones < 10:
                return _ENGLISH_TENS[word] + ones, j + 1
            return _ENGLISH_TENS[word], i + 1
        value = _ENGLISH_UNITS.get(word, _HINDI.get(word))
        return None if value is None else (value, i + 1)

    def integer(self, i: int) -> tuple[int, int] | None:
        if self.word(i) in _HUNDRED:
            found = (1, i)
        else:
            found = self.small(i)
        if found is None:
            return None
        value, j = found
        if self.word(j) not in _HUNDRED:
            return value, j
        value, j = value * 100, j + 1
        rest = self.small(j + 1 if self.word(j) in _AND else j)
        return (value + rest[0], rest[1]) if rest else (value, j)

    def decimals(self, i: int) -> tuple[str, int] | None:
        """The digits after "point"."""
        digits = ""
        while True:
            word = self.word(i)
            if _is_digits(word) and word.isdigit():
                digits, i = digits + word, i + 1
            elif found := self.small(i):
                digits, i = digits + str(found[0]), found[1]
            else:
                return (digits, i) if digits else None

    def quantity(self, i: int) -> tuple[Decimal, int] | None:
        """What stands before "lakh", "crore" or "thousand", and the next position."""
        word = self.word(i)
        if word in _ONE_AND_HALF or word in _TWO_AND_HALF:
            value = Decimal("1.5" if word in _ONE_AND_HALF else "2.5")
            if self.word(i + 1) in _HUNDRED:
                return value * 100, i + 2
            return value, i + 1
        if word in _OFFSETS:
            offset = _OFFSETS[word]
            if self.word(i + 1) in _UNITS and offset != Decimal("0.5"):
                return 1 + offset, i + 1
            found = self.quantity(i + 1)
            if not found or found[0] != int(found[0]):
                return None
            return found[0] + offset, found[1]
        if _is_digits(word):
            if self.glued(i):
                return None
            value, j = Decimal(word.replace(",", "")), i + 1
            if self.word(j) in _HUNDRED:
                value, j = value * 100, j + 1
        elif found := self.integer(i):
            value, j = Decimal(found[0]), found[1]
        else:
            return None
        if self.word(j) in _POINT:
            after = self.decimals(j + 1)
            if not after or value != int(value):
                return None
            value, j = Decimal(f"{int(value)}.{after[0]}"), after[1]
        if self.word(j) in _AND:
            half = j + 2 if self.word(j + 1) == "a" else j + 1
            if self.word(half) == "half":
                value, j = value + Decimal("0.5"), half + 1
        return value, j

    def part(self, i: int, units: frozenset[str]) -> tuple[Decimal, str, int] | None:
        found = self.quantity(i)
        if not found:
            return None
        value, j = found
        if self.word(j) == "-":
            j += 1
        return (value, self.word(j), j + 1) if self.word(j) in units else None

    def compound(self, i: int) -> tuple[int, int] | None:
        """An amount such as "one crore five lakh fifty thousand"."""
        first = self.part(i, _CRORE_WORDS | _LAKH_WORDS)
        if not first:
            return None
        value, unit, j = first
        total = value * (CRORE if unit in _CRORE_WORDS else LAKH)
        allowed = [(_LAKH_WORDS, LAKH), (_THOUSAND, 1000)]
        if unit in _LAKH_WORDS:
            allowed = allowed[1:]
        for units, size in allowed:
            k = j + 1 if self.word(j) in _AND else j
            # "one crore, five lakh" is one price; "1.25 crore, 72 lakh" lists two.
            if size == LAKH and self.word(j) == ",":
                small = self.part(j + 1, units)
                k = j + 1 if small and small[0] < 10 else j
            if found := self.part(k, units):
                total, j = total + found[0] * size, found[2]
                if units is _THOUSAND:
                    rest = self.integer(j)
                    if rest and 100 <= rest[0] < 1000:
                        total, j = total + rest[0], rest[1]
        return int(total), j

    def figure(self, i: int) -> tuple[int, int] | None:
        """A rupee figure written out in full, such as 85,00,000."""
        word = self.word(i)
        if not _is_digits(word) or self.glued(i):
            return None
        marked = self.word(i - 1) in _RUPEE or self.word(i + 1) in _RUPEE
        if self.word(i - 1) == "." and self.word(i - 2) == "rs":
            marked = True
        if not (marked or _GROUPED.fullmatch(word)):
            return None
        value = Decimal(word.replace(",", ""))
        return (int(value), i + 1) if value >= LAKH else None

    def unclear(self, i: int, j: int, value: int) -> bool:
        """Whether the words around tokens i to j might change the amount read from them."""
        before = self.word(i - 1)
        if before == "-" and _numberish(self.word(i - 2)):
            pass  # a range, which the context check deals with
        elif _numberish(before) or before in _UNITS:
            count = self.quantity(i)
            article = before in _ARTICLES and (
                _is_digits(self.word(i)) or bool(count) and count[0] >= 10
            )
            if not article:
                return True
        after = self.word(j)
        if _numberish(after) and self.word(j + 1) not in _NOT_THE_REST:
            return True
        if after in _AND and (self.word(j + 1) == "a" or self.word(j + 1) in _FRACTIONS):
            return True
        # "85 lakh, fifty thousand": one amount or two?
        return after == "," and self.part(j + 1, _THOUSAND) is not None


def spoken_amounts(text: str) -> list[Amount]:
    """The amounts of money in a text, in whole rupees. What cannot be read for sure is left out."""
    reader = _Reader(text)
    found: list[tuple[int, int, int]] = []  # rupees, first token, next token
    used: set[int] = set()
    i = 0
    while i < len(reader.tokens):
        match = reader.compound(i) or reader.figure(i)
        if not match:
            i += 1
            continue
        value, j = match
        found.append((value, i, j))
        used.update(range(i, j))
        i = j
    # A unit left over close by means part of the amount was not understood.
    loose = {k for k, t in enumerate(reader.tokens) if t.word in _UNITS and k not in used}

    def near_loose(i: int, j: int) -> bool:
        for step, k in ((-1, i - 1), (1, j)):
            for _ in range(3):
                if reader.word(k) in _STOPS:
                    break
                if k in loose:
                    return True
                k += step
        return False

    return [
        Amount(value, reader.tokens[i].start, reader.tokens[j - 1].end)
        for value, i, j in found
        if 0 < value <= _MAX_RUPEES and not reader.unclear(i, j, value) and not near_loose(i, j)
    ]


_ABBREVIATIONS = frozenset({"rs", "sq", "ft", "dr", "mr", "mrs", "no", "approx"})
_SENTENCE_END = re.compile(r"[!?।…\n]+|\.+(?=\s)")


def split_sentences(text: str) -> tuple[list[str], str]:
    """The finished sentences, and what may still be growing."""
    sentences, start = [], 0
    for match in _SENTENCE_END.finditer(text):
        if match.group().startswith("."):
            last = re.search(r"[A-Za-z]*$", text[start : match.start()]).group()
            if last.casefold() in _ABBREVIATIONS:
                continue
        sentences.append(text[start : match.end()])
        start = match.end()
    return sentences, text[start:]


_PRICE_WORDS = _words(
    "price prices priced keemat kimat qeemat kimmat keematein कीमत क़ीमत कीमतें daam दाम rate rates"
    " रेट cost costs costing प्राइस"
) | (_RUPEE - {"rs", "inr"})
_PRICE_PAIRS = {
    (_fold(a), _fold(b)) for a, b in (("mein", "mil"), ("ka", "hai"), ("में", "मिल"), ("का", "है"))
} | {("mein", "milega"), ("mein", "milta"), (_fold("में"), _fold("मिलेगा"))}
# The amount is a bracket, an estimate, the caller's budget or a denial, not a quoted price.
_BEFORE = _words(
    "under below within above over between upto starting starts from around about approximately"
    " approx roughly almost lagbhag kareeb karib maximum max minimum min budget than not nahi"
    " लगभग करीब बजट नहीं अंडर"
)
_AFTER = _words(
    "tak andar kam zyada jyada zyaada sasta sasti mehnga mehenga upar neeche niche aas"
    " beech budget more less extra cheaper under over above below nahi nahin not difference farak"
    " तक अंदर कम ज्यादा ज़्यादा सस्ता सस्ती महंगा ऊपर नीचे आस बीच बजट नहीं फर्क"
)
# Money or counts that are not the price of a property, anywhere in the same clause.
_OTHER_MONEY = _words(
    "emi loan booking token down discount maintenance registry stamp salary income charges charge"
    " advance deposit parking downpayment ईएमआई लोन बुकिंग टोकन डिस्काउंट मेंटेनेंस रजिस्ट्री सैलरी"
    " पार्किंग"
)
_NOT_MONEY = _words("sq sqft square gaj yard yards feet ft log people families गज वर्ग फीट लोग")
_FROM_TO = _words("se to से")


@dataclass(frozen=True)
class Misquote:
    said: str
    property_name: str | None
    price: str | None
    """The right price in the tool's words, if it is clear which one is meant."""
    rupees: int | None = None
    unverified: bool = False
    """True when the agent quoted a property price before any tool returned a price."""


@dataclass(frozen=True)
class _Price:
    rupees: int
    spoken: str


def _close(amount: int, reference: int) -> bool:
    return abs(amount - reference) <= min(reference // 100, LAKH // 2)


def _spoken_form(rupees: int) -> str:
    for size, unit in ((CRORE, "crore"), (LAKH, "lakh")):
        if rupees >= size:
            return f"{Decimal(rupees) / size:f} {unit}"
    return f"{rupees} rupees"


class PriceCheck:
    """The prices of one call: what the tools returned and what the caller said."""

    def __init__(self) -> None:
        self._prices: dict[str | None, list[_Price]] = {}  # by property name
        self._caller: set[int] = set()
        self._caller_text = ""
        self._named_before: list[str] = []

    def learn(self, result: Any) -> None:
        if isinstance(result, list | tuple):
            for item in result:
                self.learn(item)
        if not isinstance(result, dict):
            return
        name = result.get("name")
        name = name if isinstance(name, str) and name.strip() else None
        rupees = result.get("price_inr")
        rupees = rupees if type(rupees) is int and rupees > 0 else None
        spoken = result.get("price_spoken")
        if isinstance(spoken, str):
            amounts = spoken_amounts(spoken)
            if rupees is None and len(amounts) == 1:
                rupees = amounts[0].rupees
        else:
            spoken = _spoken_form(rupees) if rupees else None
        if rupees and spoken:
            price = _Price(rupees, spoken)
            if name:
                self._prices[name] = [price]  # the latest answer wins
            else:
                self._prices.setdefault(None, []).append(price)
        for key in ("budget_min_inr", "budget_max_inr"):
            val = result.get(key)
            if type(val) is int and val > 0:
                self.allow_amount(val)
        for key in ("budget_min", "budget_max"):
            val = result.get(key)
            if isinstance(val, str):
                self._caller.update(a.rupees for a in spoken_amounts(val))
        for value in result.values():
            self.learn(value)

    def allow_amount(self, rupees: int) -> None:
        if type(rupees) is int and rupees > 0:
            self._caller.add(rupees)

    def allows(self, rupees: int | None) -> bool:
        return rupees is not None and self._allowed(rupees)

    def heard(self, text: str) -> None:
        """Caller words, which may be fragments."""
        self._caller_text = (self._caller_text + text)[-300:]
        self._caller.update(a.rupees for a in spoken_amounts(self._caller_text))

    def trusted(self) -> list[tuple[str | None, str]]:
        """(property name, price in the tool's words) for every price learned."""
        return [(name, p.spoken) for name, prices in self._prices.items() for p in prices]

    def states(self, text: str, rupees: int) -> bool:
        return any(_close(a.rupees, rupees) for a in spoken_amounts(text))

    def check(self, text: str) -> Misquote | None:
        """The first wrong price in a text of whole sentences."""
        sentences, rest = split_sentences(text)
        first = None
        for sentence in [*sentences, rest]:
            if not sentence.strip():
                continue
            named = self._names_in(sentence)
            first = first or self._check_sentence(sentence, named)
            self._named_before = named
        return first

    def _names_in(self, sentence: str) -> list[str]:
        words = f" {' '.join(t.word for t in _tokens(sentence))} "
        return [
            name
            for name in self._prices
            if name and f" {' '.join(t.word for t in _tokens(name))} " in words
        ]

    def _allowed(self, amount: int) -> bool:
        known = [p.rupees for prices in self._prices.values() for p in prices]
        others = [*known, *self._caller]
        if any(_close(amount, value) for value in others):
            return True
        return any(_close(amount, abs(a - b)) for a in known for b in others if a != b)

    def _check_sentence(self, sentence: str, named: list[str]) -> Misquote | None:
        amounts = spoken_amounts(sentence)
        for amount in amounts:
            if self._allowed(amount.rupees) or not _quotes_a_price(sentence, amount, bool(named)):
                continue
            if not self._prices:
                return Misquote(
                    sentence[amount.start : amount.end],
                    None,
                    None,
                    amount.rupees,
                    unverified=True,
                )
            names = named or self._named_before
            name = names[0] if len(names) == 1 else None
            if name:
                right = self._prices[name][0]
            else:
                every = {p.rupees: (n, p) for n, ps in self._prices.items() for p in ps}
                name, right = next(iter(every.values())) if len(every) == 1 else (None, None)
            # The right price in the same breath is a correction, not a misquote.
            if right and any(_close(a.rupees, right.rupees) for a in amounts):
                continue
            return Misquote(
                sentence[amount.start : amount.end],
                name,
                right.spoken if right else None,
                right.rupees if right else None,
            )
        return None


def _quotes_a_price(sentence: str, amount: Amount, named: bool) -> bool:
    tokens = _tokens(sentence)
    first = next(k for k, t in enumerate(tokens) if t.start >= amount.start)
    last = next(k for k, t in enumerate(tokens) if t.end >= amount.end)
    words = [t.word for t in tokens]
    before, after = words[:first], words[last + 1 :]

    # The clause the amount is in.
    head = next((k for k in range(len(before) - 1, -1, -1) if before[k] in _STOPS), -1)
    tail = next((k for k, w in enumerate(after) if w in _STOPS), len(after))
    lead, trail = before[head + 1 :], after[:tail]
    if after[tail : tail + 1] == ["?"]:
        return False
    if _OTHER_MONEY.intersection(lead + trail) or _NOT_MONEY.intersection(trail[:2]):
        return False
    if _BEFORE.intersection(lead[-3:]) or ("up", "to") in zip(lead[-3:], lead[-2:], strict=False):
        return False
    if _AFTER.intersection(trail[:3]) or "-" in trail[:1]:
        return False
    if lead and lead[-1] in _FROM_TO | {"-"} | _AND:
        earlier = lead[-2] if len(lead) > 1 else ""
        joined = lead[-1] not in _AND or "between" in lead
        if joined and (_numberish(earlier) or earlier in _UNITS):
            return False
    if trail and trail[0] in _FROM_TO and (trail[0] != "to" or any(map(_numberish, trail[1:2]))):
        return False

    if named:
        return True
    near = words[max(0, first - 8) : first] + words[last + 1 : last + 6]
    close = words[max(0, first - 4) : first] + ["|"] + words[last + 1 : last + 5]
    return (
        bool(_PRICE_WORDS.intersection(near))
        or words[first] == "₹"
        or "₹" in sentence[amount.start - 2 : amount.start]
        or bool(_RUPEE.intersection(words[first : last + 1]))
        or any(pair in _PRICE_PAIRS for pair in zip(close, close[1:], strict=False))
    )
