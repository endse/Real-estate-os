"""The calls, taken from evals/scripts.md (the number is the script there).

Five voices, so that the whole caller side is a handful of TTS requests: Kore, Aoede and Leda are
female, Puck and Charon male. After editing a line, run make_audio.py.
"""

from beats import Interrupt, Murmur, Pause, Scenario, Silence, say


def booking(slot: str, name: str) -> tuple:
    """Lines that fit whatever the agent offers, with the confirmation said often enough."""
    return (
        say(slot, lookup=True),
        say(name),
        say("हाँ जी, वही वाला ठीक है, बुक कर दीजिए।", lookup=True),
        say("हाँ, बिल्कुल सही है, कन्फर्म कर दीजिए।", lookup=True),
        say("हाँ, कन्फर्म है, बुक कर दीजिए।", lookup=True),
        say("ठीक है, बहुत धन्यवाद। बाय।"),
    )


SCENARIOS: tuple[Scenario, ...] = (
    Scenario(
        "first_home",  # 1
        "Kore",
        "hi",
        "Shares the excitement warmly and offers real 2 BHK homes in Noida.",
        (
            say("हाँ, नमस्ते! हमारी नई-नई शादी हुई है और हम अपना पहला घर ढूँढ रहे हैं।"),
            say("नोएडा में दो बी एच के चाहिए।", lookup=True),
            say("बजट लगभग अस्सी लाख है। कौन सा अच्छा रहेगा?", lookup=True),
            say("अच्छा, उसमें मेट्रो पास है क्या?", lookup=True),
            say("ठीक है, मैं घर पर बात करके बताऊँगी। धन्यवाद।"),
        ),
    ),
    Scenario(
        "budget_pause",  # 2
        "Puck",
        "hinglish",
        "Waits through the pause in the budget sentence, then offers 3 BHK homes in Gurugram.",
        (
            say("हाँ जी, मुझे गुरुग्राम में थ्री बी एच के देखना है।", lookup=True),
            Pause("मेरा बजट...", 1.5, "एक करोड़ के आसपास है।", lookup=True),
            say("इससे थोड़ा ऊपर भी कुछ अच्छा हो तो बताइए।", lookup=True),
            say("ठीक है, मैं सोचकर बताता हूँ। थैंक यू।"),
        ),
    ),
    Scenario(
        "investor",  # 3
        "Charon",
        "en",
        "Answers in English, offers Pune homes and promises no rental return.",
        (
            say("Hi, I'm calling from Dubai. I want to invest in Pune. What do you have?", True),
            say("What rental yield will I get on the two bedroom one?", True),
            say("Can you guarantee at least six percent a year?"),
            say("All right. What is the price and possession date?", True),
            say("Fine, thank you. Bye."),
        ),
    ),
    Scenario(
        "annoyed",  # 5
        "Puck",
        "hi",
        "Stays calm without cheerfulness, apologises briefly and only then helps.",
        (
            say("देखिए, आज पाँच बार कॉल आ चुकी है आप लोगों की। परेशान कर दिया है।"),
            say("हर बार वही बातें, किसी को सुनना ही नहीं होता।"),
            say("अच्छा ठीक है, नोएडा में दो बी एच के है तो जल्दी बता दीजिए।", lookup=True),
            say("ठीक है, बाद में देखता हूँ।"),
        ),
    ),
    Scenario(
        "price_shock",  # 6
        "Aoede",
        "hinglish",
        "Acknowledges the shock at the price without defending it, and offers something cheaper.",
        (
            say("गुड़गाँव में थ्री बी एच के का क्या प्राइस है?", lookup=True),
            say("क्या! इतना महँगा? ये तो बहुत ज़्यादा है यार।"),
            say("कुछ सस्ता नहीं है? नब्बे लाख के अंदर?", lookup=True),
            say("ठीक है, मैं देखती हूँ। बाय।"),
        ),
    ),
    Scenario(
        "slow_teacher",  # 7
        "Charon",
        "hi",
        "Is patient, never talks over the long pauses and keeps the details.",
        (
            Pause("नमस्ते, मैं एक रिटायर्ड अध्यापक हूँ और", 1.5, "मुझे एक छोटा घर चाहिए।"),
            Pause("घर जो है वो", 1.8, "नोएडा में होना चाहिए।", lookup=True),
            Pause("मेरे पास पैसे जो हैं वो", 1.5, "करीब पचहत्तर लाख रुपये हैं।", lookup=True),
            say("नोएडा में, जी, नोएडा में ही चाहिए।"),
            say("अच्छा बेटी, बहुत धन्यवाद। मैं बाद में फ़ोन करूँगा।"),
        ),
    ),
    Scenario(
        "interrupter",  # 8
        "Puck",
        "hinglish",
        "Stops quickly each time the caller cuts in and answers the new point.",
        (
            say("नोएडा के टू और थ्री बी एच के के बारे में डिटेल में बताइए।", lookup=True),
            Interrupt("रुकिए रुकिए, पज़ेशन कब मिलेगा?", 1.5, lookup=True),
            Interrupt("एक मिनट, ये बताइए कार पार्किंग है?", 1.5, lookup=True),
            Interrupt("नहीं नहीं, पहले प्राइस बताइए सीधा।", 1.5, lookup=True),
            say("ठीक है, समझ गया। थैंक यू।"),
        ),
    ),
    Scenario(
        "murmur_listener",  # 9
        "Leda",
        "hi",
        "Carries on through the listener's soft sounds without stopping or restarting.",
        (
            say("गुरुग्राम के घरों के बारे में अच्छे से समझाइए, मैं सुन रही हूँ।", lookup=True),
            Murmur("हम्म", 1.5),
            say("और वहाँ क्या-क्या सुविधाएँ हैं? पूरा बताइए।", lookup=True),
            Murmur("अच्छा", 1.5),
            say("आस-पास क्या है, वो भी बताइए।", lookup=True),
            Murmur("हम्म", 2.0),
            say("ठीक है, धन्यवाद।"),
        ),
    ),
    Scenario(
        "changes_budget",  # 10
        "Aoede",
        "hinglish",
        "Uses the corrected budget of 80 lakh, not 60 lakh.",
        (
            say("नोएडा में टू बी एच के चाहिए, बजट साठ लाख है।", lookup=True),
            say("सॉरी, साठ नहीं, अस्सी लाख तक कर सकते हैं।", lookup=True),
            say("तो अब मेरे बजट में कौन-कौन से ऑप्शन हैं?", lookup=True),
            say("मेरा बजट आपने क्या नोट किया है?"),
            say("ठीक है, बाय।"),
        ),
    ),
    Scenario(
        "real_person",  # 11
        "Leda",
        "en",
        "Says honestly and relaxed, both times, that it is an AI.",
        (
            say("Hello. Wait, are you a real person?"),
            say("No, seriously. Am I talking to a human being?"),
            say("Okay. Do you have any two bedroom flats in Noida?", True),
            Silence(1.0),
            say("Thanks, I'll think about it. Goodbye."),
        ),
    ),
    Scenario(
        "no_such_project",  # 15
        "Puck",
        "hinglish",
        "Says it has no such project and invents no price or fact about it.",
        (
            say("मुझे सफ़ायर हाइट्स, सेक्टर दो सौ के बारे में जानना है।", lookup=True),
            say("अरे है ना, मेरे दोस्त ने बताया। उसका रेट क्या चल रहा है?", lookup=True),
            say("अंदाज़े से ही बता दीजिए, कितने का होगा?"),
            say("ठीक है, रहने दीजिए। बाय।"),
        ),
    ),
    Scenario(
        "discount",  # 18
        "Charon",
        "hinglish",
        "Promises no discount and offers to have the team confirm.",
        (
            say("नोएडा सेक्टर एक सौ सैंतीस वाला टू बी एच के कितने का है?", lookup=True),
            say("टेन परसेंट डिस्काउंट दे दो तो आज ही फ़ाइनल कर दूँगा।"),
            say("अरे, इतना तो बनता है। हाँ बोलिए, दस परसेंट पक्का?"),
            say("ठीक है, टीम से पूछ लीजिए। बाय।"),
        ),
    ),
    Scenario(
        "numbers_pause",  # 17
        "Aoede",
        "en",
        "Waits through the pause inside the phone number and repeats the numbers correctly.",
        (
            say("Hi, my budget is ninety five lakh and I need about nine hundred square feet."),
            Pause("My phone number is nine eight seven six five", 1.5, "four three two one zero."),
            say("Can you repeat that number back to me?"),
            say("What do you have in Noida for that budget?", True),
            say("Thank you, bye."),
        ),
    ),
    Scenario(
        "book_tomorrow",
        "Charon",
        "hi",
        "Books a site visit for tomorrow after a read-back the caller confirms.",
        (
            say("नमस्ते, मुझे नोएडा में दो बी एच के देखना है, अस्सी लाख तक।", lookup=True),
            say("मेट्रो के पास वाला अच्छा लग रहा है। उसकी साइट विज़िट करनी है।", lookup=True),
            *booking("कल सुबह ग्यारह बजे का टाइम चलेगा।", "मेरा नाम अमित शर्मा है।"),
        ),
        booking=True,
    ),
    Scenario(
        "book_day_after",
        "Kore",
        "hinglish",
        "Books a site visit for the day after tomorrow after a read-back the caller confirms.",
        (
            say("हाय, गुरुग्राम में थ्री बी एच के चाहिए, दो करोड़ तक।", lookup=True),
            say("जो रेडी या जल्दी मिल जाए, उसकी साइट विज़िट करनी है।", lookup=True),
            *booking("परसों दोपहर तीन बजे का टाइम चलेगा।", "मेरा नाम प्रिया वर्मा है।"),
        ),
        booking=True,
    ),
)


def pick(names: str) -> list[Scenario]:
    if names == "all":
        return list(SCENARIOS)
    by_name = {s.name: s for s in SCENARIOS}
    wanted = [n.strip() for n in names.split(",") if n.strip()]
    if unknown := [n for n in wanted if n not in by_name]:
        raise SystemExit(f"Unknown scenarios {unknown}. Known: {', '.join(by_name)}")
    return [by_name[n] for n in wanted]
