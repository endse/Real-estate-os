import pytest

from app.voice.price_check import PriceCheck, split_sentences, spoken_amounts

L, C = 100_000, 10_000_000

SEARCH = {
    "results": [
        {"name": "Green Acres", "price_spoken": "eighty-five lakh", "carpet_area_sqft": 720},
        {"name": "Fabled Heights", "price_spoken": "one point seven five crore"},
    ],
    "closest_option": {"name": "Daydream Residency", "price_spoken": "seventy-two lakh"},
}


def read(text):
    return [a.rupees for a in spoken_amounts(text)]


def checker(result=SEARCH, heard=()):
    check = PriceCheck()
    check.learn(result)
    for text in heard:
        check.heard(text)
    return check


@pytest.mark.parametrize(
    "text,rupees",
    [
        ("85 lakh", 85 * L),
        ("85lakh", 85 * L),
        ("85 lakhs", 85 * L),
        ("85 lac", 85 * L),
        ("1.05 crore", 105 * L),
        ("85 cr", 85 * C),
        ("85,00,000", 85 * L),
        ("8,500,000", 85 * L),
        ("₹85 lakh", 85 * L),
        ("₹8500000", 85 * L),
        ("Rs. 8500000", 85 * L),
        ("8500000 rupees", 85 * L),
        ("eighty-five lakh", 85 * L),
        ("Eighty Five Lakh", 85 * L),
        ("one point two crore", 120 * L),
        ("one point zero five crore", 105 * L),
        ("seventy-two point five lakh", 7_250_000),
        ("one crore five lakh", 105 * L),
        ("one crore and five lakh", 105 * L),
        ("one crore, five lakh", 105 * L),
        ("eighty-five lakh fifty thousand", 8_550_000),
        ("one hundred twenty lakh", 120 * L),
        ("one and a half crore", 150 * L),
        ("assi lakh pachaas thousand", 8_050_000),
        ("assi lakh pachas hazaar", 8_050_000),
        ("pachasi lakh", 85 * L),
        ("pachaasi laakh", 85 * L),
        ("ek crore pachees lakh", 125 * L),
        ("dedh crore", 150 * L),
        ("dhai crore", 250 * L),
        ("adhai crore", 250 * L),
        ("sava crore", 125 * L),
        ("sawa do crore", 225 * L),
        ("saade teen crore", 350 * L),
        ("sade pachasi lakh", 8_550_000),
        ("paune do crore", 175 * L),
        ("paune crore", 75 * L),
        ("dedh sau crore", 150 * C),
        ("pachasi lakh paanch sau hazaar", 90 * L),
        ("ek point do crore", 120 * L),
        ("पचासी लाख", 85 * L),
        ("८५ लाख", 85 * L),
        ("1.2 करोड़", 120 * L),
        ("एक करोड पाँच लाख", 105 * L),
        ("अस्सी लाख पचास हज़ार", 8_050_000),
        ("डेढ़ करोड़", 150 * L),
        ("ढाई करोड़", 250 * L),
        ("सवा करोड़", 125 * L),
        ("साढ़े तीन करोड़", 350 * L),
        ("पौने दो करोड़", 175 * L),
        ("एक पॉइंट दो करोड़", 120 * L),
        ("85 लाख", 85 * L),
        ("pachaasi लाख", 85 * L),
        ("पचासी lakh", 85 * L),
        ("eighty-five लाख", 85 * L),
        ("ek assi lakh ka option", 80 * L),
        ("ke liye 85 lakh, 3 BHK", 85 * L),
    ],
)
def test_amounts_are_read(text, rupees):
    assert read(text) == [rupees]


@pytest.mark.parametrize(
    "text",
    [
        "Sector 82 mein hai",
        "3 BHK, 720 square feet",
        "atthais December ko 11 baje",
        "28 December 2027",
        "reference V six four six six",
        "reference V6466",
        "mera number 98123 45678 hai",
        "9812345678",
        "pin code 122018",
        "45 thousand per month",
        "do teen crore",
        "assi pachaasi lakh",
        "ek do crore",
        "lakhon mein",
        "kuch lakh",
        "half crore",
        "eighty-five lakh, fifty thousand",
        "85 lakh 50",
        "one crore twenty",
        "assi lakh pachaasgi thousand",
        "paintis hazaar",
    ],
)
def test_unclear_or_unrelated_numbers_are_not_read(text):
    assert read(text) == []


def test_positions_point_at_the_words():
    text = "iski keemat ८५ लाख hai"
    [amount] = spoken_amounts(text)
    assert text[amount.start : amount.end] == "८५ लाख"


# Written apart from the module's table, with other spellings where there are any.
ROMAN = """ek do tin chaar panch che saat aath nau dus gyaarah baarah terah chauda pandra solah
satarah athaarah unees bees ikkees baees teis chaubees pachees chhabees sattaees athais unatis
tees ikatis battees tentis chauntis paintees chattis saintees artis unchalis chaalis iktaalis
bayaalis tentalis chauvalis paintaalis chiyalis saintaalis artalis unanchas pachaas ikyawan baavan
tirpan chauwan pachpan chappan sattawan athavan unsaath saath iksaath baasath tirsaath chausaath
painsaath chiyasath sadsaath adsaath unahattar sattar ikahattar bahatar tihatar chauhatar
pachattar chihattar satahattar athhattar unaasi assi ikyaasi bayaasi tiraasi chauraasi pachaasi
chhiyaasi sattaasi atthaasi navaasi nabbey ikyanave baanve tiranave chauranave pachanave
chiyanve sattanave atthanave ninyanave""".split()

DEVANAGARI = """एक दो तीन चार पाँच छः सात आठ नौ दस ग्यारह बारह तेरह चौदह पन्द्रह सोलह सत्रह अट्ठारह
उन्नीस बीस इक्कीस बाईस तेईस चौबीस पच्चीस छब्बीस सत्ताइस अट्ठाइस उनत्तीस तीस इकत्तीस बत्तीस तेंतीस
चौतीस पैंतीस छत्तीस सैंतीस अड़तीस उनचालीस चालीस इकतालीस बयालीस तेतालीस चौवालीस पैंतालीस छियालीस
सैंतालीस अड़तालीस उनचास पचास इक्यावन बावन तिरपन चव्वन पचपन छप्पन सत्तावन अट्ठावन उनसठ साठ इकसठ बासठ
तिरेसठ चौसठ पैंसठ छियासठ सरसठ अड़सठ उनहत्तर सत्तर इकहत्तर बहत्तर तिहत्तर चौहत्तर पिचहत्तर छिहत्तर
सतहत्तर अठहत्तर उनासी अस्सी इक्यासी बयासी तिरासी चौरासी पिचासी छियासी सतासी अठासी नवासी नब्बे इक्यानबे
बानबे तिरानबे चौरानबे पंचानवे छियानवे सत्तानवे अट्ठानवे निन्यानवे""".split()


@pytest.mark.parametrize("words,unit", [(ROMAN, "lakh"), (DEVANAGARI, "लाख")])
def test_every_hindi_number_below_100(words, unit):
    assert len(words) == 99
    for number, word in enumerate(words, 1):
        assert read(f"{word} {unit}") == [number * L], (number, word)


@pytest.mark.parametrize(
    "text",
    [
        "iski keemat assi lakh pachaas thousand hai.",
        "Iski kimat assi lakh pachas hazaar hai.",
        "The price is eighty lakh.",
        "Green Acres is eighty lakh fifty thousand.",
        "Yeh flat 80 lakh mein mil jayega.",
        "Yeh flat 80,50,000 rupees ka hai.",
        "₹80 lakh.",
        "इसकी कीमत अस्सी लाख पचास हज़ार है।",
        "यह फ्लैट पचानवे लाख का है।",
        "इसका दाम 80 लाख है।",
        "Iska rate 95 लाख hai.",
        "Price 8.5 crore hai.",
        "Iski keemat 80 lakh hai, theek hai?",
    ],
)
def test_wrong_prices_are_caught(text):
    assert checker().check(text) is not None


@pytest.mark.parametrize(
    "text",
    [
        "Green Acres ki keemat eighty-five lakh hai.",
        "Iski keemat pachaasi lakh hai.",
        "The price is 85,00,000 rupees.",
        "इसकी कीमत पचासी लाख है।",
        "Fabled Heights ka price paune do crore hai.",
        "Daydream Residency 72 lakh ka hai.",
        "Keemat lagbhag 85 lakh hai.",
        "Price 85.4 lakh hai.",
        "Yeh budget se terah lakh sasta hai, price mein.",
        "Price mein 80 se 90 lakh ke options hain.",
        "Price 80-90 lakh ke beech hai.",
        "Price between 80 and 90 lakh.",
        "90 lakh tak ke price wale flats hain.",
        "Price under 90 lakh hai.",
        "Price up to 90 lakh.",
        "90 लाख तक की कीमत में देखती हूँ।",
        "Aapke budget 80 lakh ke hisaab se rate dekhti hoon.",
        "Kya aapko 80 lakh ke price mein chahiye?",
        "Booking amount price ka 2 lakh hai.",
        "EMI ka rate 1 lakh ke aas paas.",
        "Keemat 80 lakh nahi, 85 lakh hai.",
        "Green Acres Sector 82 mein hai, 720 sq ft, 3 BHK.",
        "Green Acres ka visit atthais December ko hai.",
        "Aapka reference V six four six six hai.",
        "Green Acres mein 2 lakh sq ft ki green area hai.",
        "Aapne 80 lakh bataya tha.",
    ],
)
def test_right_or_unrelated_amounts_stay_silent(text):
    assert checker().check(text) is None


@pytest.mark.parametrize(
    "heard,text",
    [
        (["mera budget ", "assi la", "kh hai"], "Assi lakh ke rate mein dekhti hoon."),
        (["ninety lakh"], "Aap ne kaha nabbe lakh, price usse kam hai."),
        (["ninety lakh"], "Price mein paanch lakh bachenge."),
        (["sau lakh"], "Iski price se aapko atthais lakh bachenge."),
    ],
)
def test_the_callers_figures_and_differences_are_allowed(heard, text):
    assert checker(heard=heard).check(text) is None


def test_the_answer_names_the_property_and_its_price():
    found = checker().check("Green Acres achha hai. Iski keemat assi lakh pachaas thousand hai.")
    assert (found.said, found.property_name, found.price) == (
        "assi lakh pachaas thousand",
        "Green Acres",
        "eighty-five lakh",
    )


def test_the_property_named_in_an_earlier_call_is_remembered():
    check = checker()
    assert check.check("Fabled Heights bahut achha hai.") is None
    assert check.check("Iska price do crore hai.").property_name == "Fabled Heights"


def test_an_unnamed_property_among_several_has_no_single_price():
    found = checker().check("Iski keemat assi lakh hai.")
    assert (found.property_name, found.price) == (None, None)


def test_one_known_price_is_unambiguous_and_rupee_fields_count():
    check = checker({"property": {"name": "Green Acres", "price_inr": 85 * L}})
    found = check.check("Keemat assi lakh hai.")
    assert (found.property_name, found.price) == ("Green Acres", "85 lakh")


def test_unverified_price_quoted_before_any_tool_is_flagged():
    found = PriceCheck().check("Keemat assi lakh hai.")
    assert (
        found is not None
        and found.unverified is True
        and found.said == "assi lakh"
        and found.rupees == 80 * L
    )
    # Caller-stated budgets and non-price numbers before any tool stay silent.
    with_heard = PriceCheck()
    with_heard.heard("mera budget assi lakh hai")
    assert with_heard.check("Assi lakh ke budget mein dekhti hoon.") is None
    assert PriceCheck().check("Aapne 80 lakh bataya tha.") is None
    assert PriceCheck().check("Sector 82 mein 720 sq ft.") is None


def test_known_budgets_from_tool_context_are_allowed():
    check = PriceCheck()
    check.learn({"allowed": True, "known": {"name": "Chirag", "budget_max": "ninety lakh"}})
    assert check.allows(90 * L) is True
    assert check.check("Iski keemat ninety lakh hai.") is None
    assert check.check("Iski keemat assi lakh hai.").unverified is True
    check.learn({"known": {"budget_min_inr": 75 * L}})
    assert check.allows(75 * L) is True
    assert check.check("Iski keemat seventy-five lakh hai.") is None


@pytest.mark.parametrize("size", [1, 3, 7])
def test_text_split_into_odd_deltas(size):
    text = "Ji. Price Rs. 1.05 crore hai. Green Acres ki keemat assi lakh hai. Aur?"
    check = checker({"name": "Green Acres", "price_inr": 105 * L, "price_spoken": "1.05 crore"})
    buffer, found = "", []
    for start in range(0, len(text), size):
        sentences, buffer = split_sentences(buffer + text[start : start + size])
        found += [m.said for s in sentences if (m := check.check(s))]
    assert found == ["assi lakh"]
