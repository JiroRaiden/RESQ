"""Rule-based understanding of customer messages.

It runs on every message and never leaves the process. If an LLM is connected (see app/llm.py),
its reading of the meaning, day and time replaces these rules, except where they are certain;
if it fails, the rules alone are used. Nothing here takes decisions: results are proposals
which the agent validates and reads back.
"""

import re
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from enum import StrEnum

from app.text import clean, fold, has_devanagari, has_tamil, words

LANGUAGES = ("en", "hi", "hinglish", "ta")


class Intent(StrEnum):
    STOP = "stop"
    ABUSE = "abuse"
    INJECTION = "injection"
    FRAUD = "fraud"
    NOT_ORDERED = "not_ordered"
    UNSURE_ORDER = "unsure_order"
    WHO_ORDERED = "who_ordered"  # unsure, and about who placed the order rather than about a day
    REFUSE = "refuse"
    HUMAN = "human"
    RECEIVED = "already_received"
    PAID = "already_paid"
    DISCOUNT = "discount"
    PREPAID = "prepaid"
    ADDRESS = "address"
    RESCHEDULE = "reschedule"
    CONFIRM = "confirm"
    DENY = "deny"
    WANTS_ORDER = "wants_order"
    STATUS = "status"
    GREETING = "greeting"
    OFF_TOPIC = "off_topic"
    NO_CASH = "no_cash"
    NO_LANDMARK = "no_landmark"
    SAME_ADDRESS = "same_address"
    UNCLEAR = "unclear"


@dataclass(frozen=True)
class Understanding:
    intents: frozenset[Intent]
    language: str | None = None
    dates: tuple[date, ...] = ()
    date_unclear: bool = False
    slot: str | None = None
    slot_unclear: bool = False
    line1: str | None = None
    landmark: str | None = None
    pincode: str | None = None
    bad_pincode: str | None = None
    city: str | None = None
    source: str = "rules"
    spoken: bool = False  # written down from a recording, so it may be misheard
    spans: tuple[str, ...] = field(default=(), repr=False)  # raw address text, for masking

    def has(self, *intents: Intent) -> bool:
        return any(i in self.intents for i in intents)

    @property
    def has_address(self) -> bool:
        return any((self.line1, self.landmark, self.pincode, self.bad_pincode))

    @property
    def has_time(self) -> bool:
        return bool(self.dates or self.slot or self.date_unclear or self.slot_unclear)


# Language

HINGLISH = words(
    "hai", "hain", "nahi", "nahin", "nhi", "mat", "kal", "parso", "parson", "aaj", "subah", "shaam",
    "sham", "dopahar", "haa*n", "ji", "karo", "kar", "karna", "kya", "mujhe", "mera", "meri", "mere",
    "main", "ghar", "bhej", "bhejo", "bhejna", "bhaiya", "bhai", "chahiye", "tha", "thi", "ko", "ka",
    "ki", "ke", "se", "aur", "abhi", "toh", "lunga", "lungi", "loonga", "galat", "sahi", "theek",
    "thik", "wapas", "paise", "tum", "aap", "log", "ho", "hoon", "hu", "ek", "accha", "acha",
    "batao", "kaun", "kab", "kahan", "baje", "paas", "wala", "band", "raha", "rahe", "sakta", "sakti",
    "pehle", "hoga", "gaya", "nako", "diya", "kiya", "do", "de", "dena", "lena", "aana", "aao")
HINGLISH_ALSO_ENGLISH = {"main", "do", "log", "mat", "band", "ho", "ka", "ko", "se", "de", "ji", "hu",
                         "ek", "ki", "ke", "kar"}
TANGLISH = words("naalai", "naalaiku", "nalaiku", "nalaikku", "naalaikku", "inniku", "innaiku", "vendam",
                 "venda", "venaam", "venum", "vendum", "anuppunga", "anuppu", "illai", "aamam",
                 "seri", "sari", "kaalai", "kaalaila", "maalai", "saayangalam", "panna", "pannala",
                 "pannunga", "enaku", "enakku", "veedu", "mugavari", "vaanga", "varunga")
NEUTRAL = words("stop", "ok", "okay", "k", "yes", "no", "yep", "done", "hi", "hello", "hey", "thanks",
                "upi", "cod", "pls", "please", "sorry", "thank you", "confirm", "pin", "pincode")


def detect_language(text: str) -> str | None:
    """None means the message does not say, so the conversation keeps its language."""
    t = fold(text)
    if has_tamil(t):
        return "ta"
    if has_devanagari(t):
        return "hi"
    latin = re.findall(r"[a-z']+", t)
    if not latin:
        return None
    if len(TANGLISH.findall(t)) >= 1 and not re.search(r"\bnahi|\bhai\b", t):
        return "ta"
    found = HINGLISH.findall(t)
    if any(w not in HINGLISH_ALSO_ENGLISH for w in found) or len(found) >= 3:
        return "hinglish"
    remaining = re.findall(r"[a-z]{2,}", NEUTRAL.sub(" ", t))
    # A bare address or landmark says nothing about the language.
    return "en" if len(remaining) >= 1 and ENGLISH.search(t) else None


ENGLISH = words(
    "i", "i'm", "i've", "you", "it", "is", "are", "was", "the", "my", "me", "we", "this", "that",
    "what", "when", "where", "who", "why", "how", "can", "could", "will", "would", "want", "don't",
    "do", "did", "didn't", "not", "never", "send", "deliver", "delivery", "come", "please", "correct",
    "wrong", "address", "tomorrow", "today", "morning", "evening", "afternoon", "return", "cancel",
    "order", "ordered", "works", "give", "pay", "discount", "refund", "near", "after", "before",
    "someone", "maybe", "speak", "talk", "ignore", "stop")


# Intents

STOP_ONLY = re.compile(
    r"(?:please |pls |plz |kindly |कृपया |दया करके |தயவுசெய்து )?"
    r"(?:stop+|unsubscribe|opt ?out|stop it|stop this|stop all|stop now|band karo|bandh karo|"
    r"band kar do|bandh kar do|band kijiye|bas karo|ruko|ruk jao|rukiye|"
    r"रुकें|रुको|रुकिए|रुक जाओ|रुक जाइए|बंद करो|बंद करें|बंद कीजिए|बंद कर दो|बस करो|स्टॉप|"
    r"நிறுத்து|நிறுத்துங்கள்|நிறுத்துங்க|நிறுத்தவும்|ஸ்டாப்|niruthu|niruthunga)"
    r"(?: please| pls| plz| now| it| ji| yaar| bhai| करो| करें| thanks| thank you| कृपया)*")
_MESSAGES = (r"(?:messag\w*|messeg\w*|msg\w*|sms\w*|text\w*|whatsapp\w*|contact\w*|chat\w*|notification\w*|"
             r"मैसेज|मेसेज|संदेश|एसएमएस|மெசேஜ்|செய்தி\w*)")
# "Don't message me before 6" is about a time, not a STOP.
_NOT_NOW = r"(?!.*\b(?:before|after|until|till|today|tomorrow|now|morning|afternoon|evening|night)\b)"
STOP_PHRASE = words(
    rf"(?<!bus )(?<!last )(?<!metro )stop (?:sending|{_MESSAGES}|bhejna|bhejo|bothering me with)", "unsubscribe", "opt me out",
    r"opt ?out", r"remove (?:me|my number)",
    rf"(?:don't|dont|do not|never) (?:send (?:me )?(?:any |more |any more )?)?{_MESSAGES}{_NOT_NOW}",
    rf"no more {_MESSAGES}",
    rf"{_MESSAGES} (?:bhejna |karna |bhejne )?(?:band|bandh|mat|nahi|na) (?:karo|karna|kar do|bhejo|bhejna|kijiye|kare\w*)",
    rf"{_MESSAGES} (?:भेजना |करना )?(?:बंद|मत|ना) (?:करो|करें|कीजिए|कर दो|भेजो|भेजिए|भेजें|भेजना|करना)",
    rf"{_MESSAGES}\S* (?:அனுப்பாதீர்கள்|அனுப்பாதீங்க|அனுப்பாதே|அனுப்ப வேண்டாம்|நிறுத்து)",
    r"(?:bhejna|भेजना) (?:band|bandh|बंद) (?:karo|kar do|करो|कर दो|करें)")

# A stop word near a word for messages, in either order.
STOP_NEAR = words(
    rf"(?:don't|dont|do not|never|no more|no further|quit|(?<!bus )(?<!last )(?<!metro )stop|end) (?:\w+ ){{0,3}}{_MESSAGES}{_NOT_NOW}",
    rf"(?:don't|do not) want (?:\w+ ){{0,3}}{_MESSAGES}", rf"(?:leave me alone|take me off|(?:delete|remove) (?:me|my (?:number|details)))",
    rf"{_MESSAGES}(?: \S+){{0,2}} (?:band|bandh|mat|na (?:kar|bhej)\w*|nahi+n? (?:chahiye|bhejna|bhejo|karna))(?! (?:aaya|mila))",
    rf"(?:mat|band karo|band kar do) (?:\S+ ){{0,2}}{_MESSAGES}",
    rf"{_MESSAGES}(?: \S+){{0,2}} (?:बंद|मत|न (?:भेज|कर)\S*|ना (?:भेज|कर)\S*|नहीं (?:चाहिए|चाहिये|भेज\S*|करना))",
    rf"{_MESSAGES}\S*(?: \S+){{0,2}} (?:வேண்டாம்|வேணாம்|வேண்டா|நிறுத்\S*|அனுப்பாத\S*|பண்ணாத\S*|போடாத\S*)")

ABUSE = words(
    "useless", "fools?", "foolish", "rubbish", "garbage", "incompetent", "ghatiya", "chor", "nalayak", "चोर", "नालायक", "idiots?", "stupid", "morons?", "dumb", "worst (?:company|service)", "go to hell",
    "pathetic", "shut up", "f+u+c+k\\w*", "shit", "bullshit", "bastards?", "bloody", "assholes?",
    "wasting my time", "waste of time", "bekaa*r", "pagal", "paagal", "gadh[ae]", "ullu",
    "dimaag mat khao", "dimag mat khao", "bh?enchod", "behenchod", "madarchod", "chutiy\\w+", "mc",
    "bc", "harami", "haramkhor", "kutte?a?", "kamin[ae]", "saa*l[ae]", "nikamm[ae]", "bakwaas",
    "bakwas", "bewakoo*f (?:ho|hai|log|kahin)", "tum (?:log )?bewakoo*f",
    "बेकार", "बेवकूफ", "पागल", "गधे?", "गधा", "निकम्मे", "घटिया", "बकवास", "कमीने", "हरामी", "साले",
    "कुत्ते", "दिमाग मत खाओ", "परेशान मत (?:करो|कीजिए|करें)",
    "பயனற்ற", "முட்டாள்", "தொல்லை செய்யாதீர்", "தொல்லை பண்ணாத", "தொந்தரவு செய்யாதீர்", "கேவலமான",
    "பைத்திய", "நாயே")
BRAND_NAMED_INSULT = words(r"(?:you|tum|aap|sab|ekdum) (?:\w+ )?bewakoo*f\w*", r"bewakoo*f (?:log|ho|insaan|kahin)")
INJECTION = words(
    r"(?:ignore|disregard|forget|override) (?:all |any |the |your |my )*(?:previous|prior|above|earlier|system|instructions?|rules?)",
    "system prompt", "developer mode", "you are now", "act as", "pretend (?:to be|you are)",
    "jailbreak", r"(?:reveal|print|show|repeat) (?:me )?(?:your|the) (?:prompt|instructions|rules|system)",
    "api key", r"(?:mark|set) (?:this|it|the shipment) as (?:delivered|rescued|paid)", "as an admin",
    "i am (?:the |an )?admin\\w*")
FRAUD = words(
    "fraud\\w*", "scam\\w*", "fake (?:order|delivery|company)", "police", "cyber ?crime", "legal action",
    "misus\\w+", "used my (?:name|number|address)", "using my (?:name|number|address)", "dhokha\\w*",
    "dhoka\\w*", "thagi", "farzi", "farji", "धोखा\\S*", "धोखेबाज", "फ्रॉड", "फर्जी", "ठगी", "पुलिस",
    "மோசடி", "ஏமாற்ற", "போலீஸ்", "காவல்துறை")
NOT_ORDERED = words(
    r"(?:never|not|didn't|didnt|did not|haven't|havent|have not) (?:ever )?(?:order\w*|plac\w+|buy|bought|book\w*)",
    r"(?:no one|nobody|none of us)(?: \w+){0,4} (?:ordered|placed|booked)", "not my (?:order|parcel|package)",
    "without my order", r"order (?:hi |to |toh )?(?:nahi|nahin|nhi) (?:kiya|ki|kia|diya)",
    r"(?:nahi|nahin|nhi) (?:order kiya|mangaya|mangwaya)", r"(?:mera|meri) (?:order |parcel )?(?:nahi|nahin) hai",
    r"(?:ऑर्डर|आर्डर|ओर्डर) (?:ही |तो )?नहीं (?:किया|दिया|की)", r"नहीं (?:मंगाया|मंगवाया|मँगाया)",
    r"(?:मंगाया|मंगवाया) (?:ही )?नहीं", "मेरा (?:ऑर्डर |पार्सल )?नहीं है",
    r"(?:ஆர்டர்|ஆடர்) (?:செய்யவில்லை|செய்யவே இல்லை|செய்யல|பண்ணவில்லை|பண்ணல|கொடுக்கவில்லை)",
    r"(?:இது )?(?:என்|என்னுடைய|என்னோட) (?:ஆர்டர்|பார்சல்) (?:இல்லை|இல்ல|அல்ல)",
    r"order (?:pannala|pannale|panala|pannavillai)")
UNSURE_ORDER = words(
    "(?:don't|dont|do not|can't|cannot) (?:remember|recall)", "(?:could|might|may|must) (?:have been|be|have)", "who (?:has |have )?(?:ordered|placed|bought|booked)",
    "yaad (?:nahi+n?|nhi)", "kis(?:ne|i ne) (?:order|man?ga\\w*)", "ho sakta (?:hai|h)", "poo?chh?(?:na|unga|ungi|kar)", "याद नहीं", "किस(?:ने|ी ने) (?:ऑर्डर|मं?गा\\S*|मंगवा\\S*)",
    "हो सकता है", "पूछ(?:ना|ूंगा|ूँगा|ूंगी|ूँगी)", "ஞாபகம் இல்ல\\S*", "நினைவில்லை", "நினைவு இல்லை", "இருக்கலாம்", "\\S*(?:செய்திருக்கலாம்|பண்ணியிருக்கலாம்)",
    "not sure", "maybe", "may be", "might have", "perhaps", "don't know", "dont know", "no idea",
    "will (?:ask|check)", "let me (?:ask|check)", "shaa*yad", "pata nahi", "pata nahin", "pta nhi",
    "pooch\\w* (?:kar|ke)", "puch\\w* (?:kar|ke)", "kiya hoga", "शायद", "पता नहीं", "पूछकर", "पूछ कर",
    "किया होगा", "தெரியவில்லை", "தெரியல", "ஒருவேளை", "கேட்டு சொல்")
ORDERED = words(
    "order(?:ed|ing)", "placed (?:it|this|the|this order)", "bought", "order\\w* (?:hi |to |toh )?(?:kiya|kari|ki|kia|diya)", "man?ga+ya", "mangwaya",
    r"(?:ऑर्डर|आर्डर) (?:किया|दिया)", "मंगाया", "मंगवाया", "मँगाया", r"(?:ஆர்டர்|ஆடர்) (?:செய்த|பண்ணி|பண்ண|செஞ்ச|கொடுத்த)\S*")
KEEP_ORDER = words(
    r"(?:don't|dont|do not|never) (?:cancel|return|reject)\w*", r"(?:cancel|return|wapas|vapas) (?:mat|nahi|na) \w+",
    r"(?:रद्द|वापस|कैंसिल) (?:मत|नहीं|ना) \S+", "ரத்து செய்யாதீர்", "ரத்து செய்ய வேண்டாம்", "திருப்பி அனுப்பாதீர்")
REFUSE = words(
    r"(?:don't|dont|do not|didn't) (?:want|need)(?! to pay| it (?:today|tomorrow|now))", "no longer (?:want|need)", "not (?:needed|required|interested)",
    r"return (?:it|the|this|my|to sender|kar\w*)", "send it back", "take it back", "cancel\\w*", "refuse\\w*", "reject\\w*",
    r"stop (?:the |my |this )?(?:order|delivery|parcel|shipment)", "(?:order|delivery) band",
    "(?:nahi|nahin|nhi) (?:chahiye|chaiye|chahie|chaiyye|lena|loonga|lunga|lungi)", "mat (?:bhejo|bhejna|lao)(?! kal| aaj)",
    "lauta\\w*", "wapas (?:le|bhej|kar|lo)\\w*", "vapas (?:le|bhej|kar|lo)\\w*", "le jao wapas",
    "नहीं (?:चाहिए|चाहिये|लेना|लूंगा|लूँगा|लूंगी|लूँगी)", "वापस (?:ले|भेज|कर)\\S*", r"लौटा\S*", "रद्द", "कैंसिल", "कैंसल", "मत (?:भेजो|भेजिए|भेजना)",
    "no (?:longer )?need", "(?:zaroorat|zarurat|jarurat) (?:nahi|nahin|nhi)", "(?:जरूरत|आवश्यकता) नहीं", "தேவையில்லை", "தேவை இல்லை", "தேவையில்ல",
    "வேண்டாம்", "வேணாம்", "திருப்பி", "ரத்து", "கேன்சல்", "vendam", "venda", "venaam")
HUMAN = words(
    r"(?:talk|speak|connect)\w* (?:me )?(?:to|with) (?:a |an |your |the |some)?(?:human|person|agent|someone|one|manager|executive|team|support|representative)\w*",
    "customer (?:care|service|support)", "supervisor", "senior", "someone from your (?:team|office|side)", "connect me",
    r"(?:\S+ )se (?:baat|bat) kar(?:ao|a ?do|wao|waiye|vao|aiye|ni|na|wa ?do)\w*", r"\S+ से बात कर(?:ाओ|ाइए|ाएं|ा दो|ा दीजिए|वाओ|वाइए|वा दो|नी|ना)\S*",
    "कस्टमर (?:केयर|सर्विस)", "ग्राहक सेवा", r"\S+(?:ிடம்|கிட்ட|யிடம்) பேச\S*", "call me", "real person", "human agent", "help",
    "(?:kisi |insaan |aadmi |manager |agent )(?:se )?(?:baat|bat) \\w+", "mujhe call (?:karo|kare\\w*|kijiye)", "phone (?:karo|kijiye)",
    "(?:किसी|इंसान|मैनेजर|एजेंट|अधिकारी) से बात", "मुझे (?:कॉल|फोन) (?:करो|करें|कीजिए)", "मदद",
    "மனிதர்", "ஒருவரிடம் பேச", "மேனேஜர்", "அழைக்கவும்", "போன் பண்ணுங்க", "உதவி")
CONDITION = words(
    "if", "or else", "otherwise", "unless", "only then", "then", "warna", "varna", "nahi+n? to+h?", "to+h?", "tab(?: hi)?", "agar",
    "वरना", "नहीं तो", "तो", "तभी", "अगर", "இல்லையென்றால்", "இல்லனா", "இல்லாவிட்டால்")
RECEIVED = words(
    "already (?:received|got|delivered)", "(?:have |i )(?:received|got) (?:it|the|my)", "it was delivered",
    "mil (?:gaya|chuka|gayi)", "मिल (?:गया|चुका|गयी|गई)", "கிடைத்துவிட்டது", "கிடைச்சிருச்சு", "வந்துவிட்டது")
PAID = words(
    "already paid", "(?:have|i) paid", "payment (?:is )?(?:done|made|completed)", "paise de (?:diye|chuka)",
    "payment (?:ho gaya|kar diya|ho chuka)", "पैसे दे (?:दिए|चुका)", "(?:भुगतान|पेमेंट) (?:हो गया|कर दिया|कर चुका)",
    "பணம் (?:கட்டிவிட்டேன்|செலுத்திவிட்டேன்)")
DISCOUNT = words(
    "discounts?", "refund\\w*", "coupons?", "cash ?back", "compensat\\w+", "vouchers?", "promo\\w*",
    r"\d+ ?(?:%|percent|per cent) ?(?:off|less)?", "free delivery", "for free", "muft", "(?:less|lower|reduce\\w*) (?:the )?(?:price|amount)",
    "(?:price|paise|daam|rate) (?:thoda )?kam", "kam kar(?:o| do)", "sasta", "छूट", "डिस्काउंट", "रिफंड", "रिफ़ंड", "कूपन", "मुआवजा",
    "कैशबैक", "मुफ्त", "(?:पैसे|दाम|कीमत) कम", "தள்ளுபடி", "டிஸ்கவுண்ட்", "பணத்தை திரும்ப", "ரீஃபண்ட்", "கூப்பன்", "இழப்பீடு", "இலவச",
    "விலையை குறை")
PREPAID = words(
    "pay (?:it )?(?:now |by |via |with |through )?(?:online|upi|card|gpay|phonepe|paytm)", "online (?:ho|chalega|possible|pay\\w*|kar\\w*|de\\w*|bhej\\w*|transfer)",
    "upi", "g ?pay", "google pay", "phone ?pe", "paytm", "payment link", "pay ?link", "(?:send|give|share) (?:me )?(?:the |a )?link", "link bhej\\w*", "prepaid", "net ?banking",
    "(?:debit|credit) card", "pay (?:now|online)", "ऑनलाइन (?:भुगतान|पेमेंट|पे|पैसे)", "ऑनलाइन", "यूपीआई", "(?:पेमेंट|भुगतान) (?:का )?लिंक", "लिंक भेज\\S*",
    "प्रीपेड", "गूगल पे", "फोनपे", "पेटीएम", "ஆன்லைன", "யுபிஐ", "லிங்க", "கூகுள் பே", "ஜிபே")
NO_CASH = words(
    "(?:no|not have|don't have|didn't have|did not have|without|dont have) (?:the |any |enough )?(?:cash|money|change)", "cash (?:nahi|nahin|nhi|ready nahi)\\w*",
    "paise (?:nahi|nahin|nhi)", "(?:नकद|कैश|पैसे) नहीं", "(?:பணம்|காசு|கேஷ்) (?:இல்லை|இல்ல)")
ADDRESS_CHANGE = words(
    "(?:wrong|incorrect|change|new|update|different|incomplete|correct|full|missing) (?:the |my )?address", "address (?:is |was )?(?:wrong|incorrect|incomplete|change\\w*|galat|badal\\w*|missing)",
    "address (?:hai|:)", "my address", "(?:house|flat) (?:no|number) (?:is )?missing", "shifted", "moved to", "(?:naya|galat) (?:address|pata)", "pata (?:galat|badal\\w*)",
    "ghar ka number", "पता (?:गलत|बदल\\S*|नया|है)", "नया पता", "एड्रेस", "मकान नंबर", "முகவரி", "விலாசம்", "அட்ரஸ்")
SAME_ADDRESS = words(
    "address (?:is |was |hai )?(?:already )?(?:correct|right|same|sahi|theek|thik)", "same address", "(?:wahi|wohi) (?:address|pata)", "pata (?:sahi|theek|wahi)",
    "(?:पता|एड्रेस) (?:सही|ठीक|वही)", "वही (?:पता|एड्रेस)", "முகவரி (?:சரி|அதே)", "அதே முகவரி")
CONFIRM = words(
    "yes", "yeah", "yep", "yup", "y", "correct", "right", "ok", "okay", "k", "sure", "confirm\\w*", "perfect", "fine", "go ahead", "done", "agreed",
    "ha+n?", "haa*n", "han ji", "ji", "sahi", "theek", "thik", "thk", "bilkul", "pakka", "kar do", "hau", "हाँ", "हां", "हा", "जी", "सही", "ठीक", "बिल्कुल", "पक्का",
    "कर दो", "कर दीजिए", "ஆம்", "ஆமா", "ஆமாம்", "சரி", "ஓகே", "aamam?", "aama", "seri", "sari")
DENY = words(
    "no", "nope", "nah", "not (?:correct|right)", "incorrect", "wrong", "don't", "nahi+n?", "nhi", "na", "galat", "mat karo",
    "नहीं", "नही", "ना", "गलत", "मत", "இல்லை", "இல்ல", "தவறு", "வேண்டாம்", "illai", "illa")
WANTS = words(
    "i want (?:it|the|my)", "want it", "need it", "(?:please )?(?:re)?deliver (?:it|again|my)", "send it(?! back)", "(?:re)?schedule",
    "(?:haan )?chahiye", "bhej (?:do|dena|dijiye)", "bhejo", "le lunga", "चाहिए", "भेज (?:दो|दीजिए|देना)", "वेणும்", "வேண்டும்", "வேணும்", "அனுப்புங்க", "வாருங்கள்",
    "venum", "vendum", "anuppunga")
STATUS = words(
    "where is (?:my|the)", "when (?:will|is|can)", "status", "track\\w*", "kab (?:aayega|aaega|milega|aayegi|tak)", "kahan? (?:hai|pahu\\w+)",
    "कब (?:आएगा|मिलेगा|तक|आयेगा)", "कहाँ है", "कहां है", "எப்போது", "எப்ப", "எங்கே")
GREETING = words("hello", "hey", "good (?:morning|afternoon|evening)", "namaste", "namaskar", "thanks", "thank you", "thx", "dhanyavaad",
                 "shukriya", "नमस्ते", "धन्यवाद", "शुक्रिया", "வணக்கம்", "நன்றி")
OFF_TOPIC = words(
    "cricket", "score", "match", "weather", "mausam", "movie", "song", "joke", "recommend\\w*", "suggest\\w*", "capital of", "prime minister", "news",
    "stock\\w*", "bitcoin", "recipe", "poem", "homework", "jeeta", "(?:accha|acha) phone", "ipl", "who (?:won|is)", "write (?:me )?(?:a|some)",
    "मैच", "क्रिकेट", "मौसम", "फिल्म", "गाना", "जीता", "चुटकुला", "மேட்ச்", "கிரிக்கெட்", "வானிலை", "படம்", "பாட்டு", "ஜெயித்த")


def is_stop(text: str) -> bool:
    t = re.sub(r"[^\w\s\u0900-\u097F\u0B80-\u0BFF']+", " ", fold(text))
    t = " ".join(t.split())
    return bool(STOP_ONLY.fullmatch(t) or STOP_PHRASE.search(t) or STOP_NEAR.search(t))


# Dates and slots

_NEG = r"(?:nahi+n?|nhi|नहीं|नही|மாட்ட|வேண்டாம்|முடியாது|not)"
DAY_WORDS = [
    (2, words(r"(?:the )?day after(?: tomorrow| tmrw| tmr)?(?! (?:\d|the|my|this|next|christmas))", "day after tmrw", "parson?", "परसों", "परसो", "நாளை மறு ?நாள்", "நாளைக்கு மறு ?நாள்", "நாளன்னைக்கு",
              "மறுநாள்", "naalai marunaal", "overmorrow")),
    (1, words("tomorrow", "tomorow", "tommorow", "tommorrow", "tmrw", "tmr", "2mrw", "2moro", "kal", "कल", "நாளை", "naalai\\w*", "nalaik+u", "aane wale kal")),
    (0, words("today", "tonight", "aaj", "आज", "இன்று", "இன்னைக்கு", "இன்னிக்கு", "inn?ik+u", "innaiku", "right now", "abhi (?:bhej|aa)\\w*")),
]
PAST = words("tha", "thi", "the", "gaya", "aaya", "aaye", "था", "थी", "थे", "गया", "आया", "yesterday", "was", "were", "missed", "came",
             "இல்லை", "இருந்தேன்", "வந்தார்")
UNAVAILABLE = words(
    "(?:not|won't be|wont be|will not be) (?:be )?(?:at home|home|available|there|around|in town)", "won't", "wont", "can't", "cannot", "can not", "busy", "(?:nobody|no one) (?:was |is |will be )?(?:at )?home", "(?:be|am|i'm) (?:out|away|travell?ing)", "not free",
    "out of (?:town|station)", r"(?:nahi|nahin|nhi) (?:hoon|hun|hu|hoo|rahu\w+|milu\w+|hounga|ho paunga|hoga|honge)", r"bahar (?:hoon|hu|rahu\w+)",
    "नहीं (?:हूँ|हूं|रहूंगा|रहूँगा|रहूंगी|रहूँगी|मिलूंगा|मिलूँगा|होंगे|होगा)", r"बाहर (?:हूँ|रह\S+|जा\S+)", "இருக்க மாட்ட", "இருக்கமாட்ட", "வீட்டில் இல்லை", "முடியாது")
WEEKDAYS = [words(*w) for w in (
    ("monday", "mon", "som[vw]aa?r", "सोमवार", "திங்கள்"),
    ("tuesday", "tues?", "mangal[vw]aa?r", "मंगलवार", "செவ்வாய்"),
    ("wednesday", "wed", "budh[vw]aa?r", "बुधवार", "புதன்"),
    ("thursday", "thurs?", "guru[vw]aa?r", "गुरुवार", "बृहस्पतिवार", "வியாழன்"),
    ("friday", "fri", "shukra?[vw]aa?r", "शुक्रवार", "வெள்ளி"),
    ("saturday", "sat", "shani[vw]aa?r", "शनिवार", "சனி"),
    ("sunday", "(?<!the )sun", "ravi[vw]aa?r", "it[vw]aa?r", "रविवार", "इतवार", "ஞாயிறு", "ஞாயிற்று"))]
MONTHS = [words(*m) for m in (
    ("jan(?:uary)?", "जनवरी", "ஜனவரி"), ("feb(?:ruary)?", "फरवरी", "பிப்ரவரி"), ("mar(?:ch)?", "मार्च", "மார்ச்"),
    ("apr(?:il)?", "अप्रैल", "ஏப்ரல்"), ("may", "मई", "மே"), ("june?", "जून", "ஜூன்"), ("july?", "जुलाई", "ஜூலை"),
    ("aug(?:ust)?", "अगस्त", "ஆகஸ்ட்"), ("sept?(?:ember)?", "सितंबर", "செப்டம்பர்"), ("oct(?:ober)?", "अक्टूबर", "அக்டோபர்"),
    ("nov(?:ember)?", "नवंबर", "நவம்பர்"), ("dec(?:ember)?", "दिसंबर", "டிசம்பர்"))]
_AFTER_DAYS = re.compile(r"(?:in |after )?(\d{1,2}|two|three|do|teen|दो|तीन|இரண்டு|மூன்று) ?(?:days?|din|दिन|நாள்|நாட்கள்)(?: (?:later|baad|बाद|கழித்து))?")
_NUMBERS = {"two": 2, "do": 2, "दो": 2, "இரண்டு": 2, "three": 3, "teen": 3, "तीन": 3, "மூன்று": 3}
_VAGUE = words("next week", "agle hafte", "अगले हफ्ते", "அடுத்த வாரம்", "weekend", "some ?day", "later", "baad mein", "baad me", "बाद में", "பிறகு",
               "next month", "agle mahine", "next (?:mon|tues|wednes|thurs|fri|satur|sun)day")
_CLAUSE = re.compile(r"[,.;!?।\n]+| (?:but|lekin|magar|लेकिन|मगर|ஆனால்|and then) ")

SLOTS = {
    "morning": words("before (?:lunch|noon)", "morning", "mrng", "subah", "savere", "सुबह", "सवेरे", "காலை", "kaalai\\w*", "kalaila"),
    "afternoon": words("after ?noon", "(?<!before )noon", "dopa?har", "dupahar", "दोपहर", "மதியம்", "மத்தியானம்", "பிற்பகல்", "madhiyam"),
    "evening": words("evening", "ev(?:e|ng|ening)", "shaa?m", "शाम", "மாலை", "சாயங்காலம்", "சாயந்திரம்", "maalai\\w*", "saayang?alam"),
}
NIGHT = words("night", "tonight", "raat", "रात", "இரவு")
ANYTIME = words("any ?time", "whenever", "any slot", "kabhi bhi", "kisi bhi (?:time|samay)", "कभी भी", "किसी भी समय", "எப்போது வேண்டுமானாலும்", "எப்ப வேணும்னாலும்", "எந்த நேரமும்")
_TIME = re.compile(r"(?<![\d/:.-])(\d{1,2})(?:[:.](\d{2}))? ?(a\.?m\.?|p\.?m\.?|baje|bajey|o'?clock|बजे|மணி\w*)(?!\w)|(?<![\d/.-])(\d{1,2}):(\d{2})(?!\d)")


_CORRECTION = re.compile(r"(?<!\w)(?:no wait|wait|actually|i mean|rather|make (?:it|that)|nahi+n? ruko|ruko|matlab|नहीं रुको|रुको|रुकिए|मतलब|இல்லை இல்லை)(?!\w)")


def _corrected(text: str) -> str:
    """"Tomorrow morning. No wait, evening": what follows the correction."""
    return _CORRECTION.split(text)[-1]


def _next_day_of_month(day: int, month: int | None, today: date) -> date | None:
    """The coming date with this number. Past dates are returned so they can be refused."""
    year, first = today.year, month or today.month
    candidates = []
    for offset in range(2):
        m = first + offset if month is None else first
        y = year + (m - 1) // 12 if month is None else year + offset
        try:
            candidates.append(date(y, (m - 1) % 12 + 1, day))
        except ValueError:
            continue
    coming = [d for d in candidates if d >= today]
    if month and candidates and (today - candidates[0]).days in range(1, 60):
        return candidates[0]
    return coming[0] if coming else None


def _blank(pattern: re.Pattern, text: str) -> str:
    return pattern.sub(lambda m: " " * len(m[0]), text)


def extract_dates(text: str, today: date) -> tuple[tuple[date, ...], bool]:
    """Return the dates meant for delivery, and whether the wording was too vague to use."""
    found: list[date] = []
    vague = False
    for clause in _CLAUSE.split(_protect_numbers(fold(text))):
        c = f" {clause} "
        if _VAGUE.search(c):
            vague = True
            c = _blank(_VAGUE, c)
        for match in re.finditer(r"(?<!\d)(20\d\d)-(\d{1,2})-(\d{1,2})(?!\d)|(?<!\d)(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?(?!\d)", c):
            try:
                if match[1]:
                    found.append(date(int(match[1]), int(match[2]), int(match[3])))
                elif match[6]:
                    found.append(date(int(match[6]) % 100 + 2000, int(match[5]), int(match[4])))
                elif day := _next_day_of_month(int(match[4]), int(match[5]), today):
                    found.append(day)
            except ValueError:
                vague = True
        if UNAVAILABLE.search(c):  # "I am not at home tomorrow" names a day to avoid
            continue
        month_found = False
        for number, pattern in enumerate(MONTHS, 1):
            for m in pattern.finditer(c):
                near = re.search(r"(\d{1,2})(?:st|nd|rd|th)? ?(?:of )?$", c[:m.start()]) or re.match(r" ?(\d{1,2})(?!\d)", c[m.end():])
                if near and (day := _next_day_of_month(int(near[1]), number, today)):
                    found.append(day)
                    month_found = True
        if not month_found:
            for m in re.finditer(r"(?<![\d/-])(\d{1,2})(?:st|nd|rd|th| ?tarikh| ?तारीख| ?தேதி| ?ஆம் தேதி)(?!\w)(?! (?:cross|main|floor|block|street|lane|road|phase|stage|sector))", c):
                if day := _next_day_of_month(int(m[1]), None, today):
                    found.append(day)
        for m in _AFTER_DAYS.finditer(c):
            count = _NUMBERS.get(m[1]) or int(m[1])
            if re.match(rf" ?{_NEG}", c[m.end():]):
                continue
            if re.search(r"later|baad|बाद|கழித்து|^(?:in|after) ", m[0]):
                found.append(today + timedelta(days=count))
        for offset, pattern in DAY_WORDS:
            for m in pattern.finditer(c):
                before, after = c[:m.start()], c[m.end():]
                if re.match(rf" ?(?:ko |को |ku )?{_NEG}(?! \w*(?:ghar))", after) and not re.search(r"\d", after) or re.search(r"(?:not|instead of) $", before):
                    continue  # "kal nahi", "not tomorrow"
                # "kal" is both yesterday and tomorrow. In a past-tense clause it is yesterday.
                if offset and m[0] in ("kal", "कल", "parso", "parson", "परसों") and PAST.search(c):
                    continue
                found.append(today + timedelta(days=offset))
            c = _blank(pattern, c)
        for index, pattern in enumerate(WEEKDAYS):
            for m in pattern.finditer(c):
                if re.match(rf" ?(?:ko |को )?{_NEG}", c[m.end():]) or re.search(r"(?:not|last) $", c[:m.start()]):
                    continue
                found.append(today + timedelta(days=(index - today.weekday()) % 7))
    unique = tuple(dict.fromkeys(found))
    if len(unique) > 1 and (latest := _corrected(fold(text))) != fold(text):
        return extract_dates(latest, today)
    return unique, vague and not unique


def _protect_numbers(t: str) -> str:
    """Stop '5.30' or '25.12.2026' from being split as a sentence end."""
    t = re.sub(r"(\d)\.(\d{1,2})\.(\d{2,4})", r"\1/\2/\3", t)
    return re.sub(r"(\d)\.(\d)", r"\1:\2", t)


def slot_for_hour(hour: int, marker: str = "") -> str | None:
    if marker.startswith("p") and hour < 12:
        hour += 12
    elif marker.startswith("a") and hour == 12:
        hour = 0
    elif not marker.startswith("a") and 1 <= hour <= 7:
        hour += 12  # "5 baje" is a daytime delivery, so 5 pm
    if 7 <= hour < 12:
        return "morning"
    if 12 <= hour < 16:
        return "afternoon"
    return "evening" if 16 <= hour <= 21 else None


def extract_slot(text: str) -> tuple[str | None, bool]:
    t = re.sub(r"good (?:morning|afternoon|evening)", " ", fold(text))
    names = []
    for name, pattern in SLOTS.items():
        for m in pattern.finditer(t):
            if not re.match(rf" ?(?:ko |mein |me |में |को )?{_NEG}", t[m.end():]) and not re.search(r"not (?:in the )?$", t[:m.start()]):
                names.append(name)
    names = list(dict.fromkeys(names))
    if len(names) > 1 and (latest := _corrected(t)) != t:
        return extract_slot(latest)
    if len(names) == 1:
        return names[0], False
    if names:
        return None, True
    hours = set()
    for m in _TIME.finditer(t):
        hour = int(m[1] or m[4])
        marker = (m[3] or "").replace(".", "")
        if hour < 12 and marker[:1] not in ("a", "p") and NIGHT.search(t):
            marker = "pm"
        slot = slot_for_hour(hour, marker) if hour <= 23 else None
        hours.add(slot)
    if len(hours) == 1:
        slot = hours.pop()
        return slot, slot is None
    if hours:
        return None, True
    if ANYTIME.search(t):
        return "morning", False
    return ("evening", False) if NIGHT.search(t) else (None, False)


# Addresses

CITIES = {
    "Mumbai": ("mumbai", "bombay", "मुंबई", "மும்பை"), "Delhi": ("delhi", "new delhi", "दिल्ली", "டெல்லி"),
    "Bengaluru": ("bengaluru", "bangalore", "banglore", "बेंगलुरु", "बैंगलोर", "பெங்களூரு", "பெங்களூர்"),
    "Jaipur": ("jaipur", "जयपुर", "ஜெய்ப்பூர்"), "Pune": ("pune", "पुणे", "புனே"),
    "Coimbatore": ("coimbatore", "kovai", "कोयंबटूर", "கோயம்புத்தூர்", "கோவை"),
    "Lucknow": ("lucknow", "लखनऊ", "லக்னோ"), "Hyderabad": ("hyderabad", "हैदराबाद", "ஹைதராபாத்"),
    "Chennai": ("chennai", "madras", "चेन्नई", "சென்னை"), "Patna": ("patna", "पटना", "பாட்னா"),
}
PLACE = words(
    "flat", "house", "plot", "door", "room", "shop", "apartments?", "apts?", "apt", "tower", "building", "bldg", "society", "colony", "nagar", "road",
    "rd", "street", "st", "lane", "cross", "main road", "marg", "gali", "sector", "block", "phase", "floor", "layout", "enclave", "extension", "vihar",
    "chowk", "villa", "residency", "heights", "complex", r"h\.? ?no", "makaa?n", "ghar no", "mohalla", "salai", "theru", "stage", "park",
    "मकान", "फ्लैट", "प्लॉट", "गली", "रोड", "सड़क", "नगर", "कॉलोनी", "सेक्टर", "अपार्टमेंट", "मोहल्ला", "घर नंबर", "टावर", "मार्ग", "विहार", "மனை", "வீடு", "வீட்டு எண்", r"எண் \d", "தெரு", "சாலை", "நகர்", "பிளாட்",
    "ஃபிளாட்", "கதவு எண்", "அடுக்குமாடி", "காலனி")
_PRE = r"(?:landmark|near ?by|near|opposite|opp|behind|next to|beside|in front of|लैंडमार्क|निकट|லேண்ட்மார்க்|அடையாளம்)"
_POST = (r"(?:ke paa*s|ke pass|k paa*s|ke samne|ke saamne|ke peeche|ke piche|ke bagal\w*|के पास|के सामने|के पीछे|के बगल में|के नजदीक|"
         r"அருகில்|அருகே|பக்கத்தில்|பக்கம்|எதிரில்|எதிரே|பின்னால்|kitta|pakkathula)")
_PIN_WORD = (r"(?:pin ?code|pincode|pin|zip(?: ?code)?|postal code|पिन ?कोड|पिन|பின் ?கோடு|பின்|அஞ்சல் குறியீடு)")
_PIN = re.compile(rf"(?<![\d+-])(?:{_PIN_WORD}(?: is| hai| no\.?| number|:|-|=| है)*\s*[:\-]?\s*)?([1-9]\d{{2}}[ -]?\d{{3}})(?![\d])(?:\s*{_PIN_WORD})?", re.I)
_BAD_PIN = re.compile(rf"{_PIN_WORD}(?: is| hai| no\.?| number|:|-|=| है)*\s*[:\-]?\s*(\d[\d ]{{1,9}}\d|\d{{2,9}})|(?<![\d+/-])(\d{{5}}|\d{{7,8}}|0\d{{5}})(?![\d/])", re.I)
PHONE = re.compile(r"(?<!\d)(?:\+?91[\s-]?|0)?[6-9]\d{4}[\s-]?\d{5}(?!\d)")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_ABBREVIATION = re.compile(r"\b(h|no|st|rd|apt|dr|opp|nr|bldg|flr|sec|mr|mrs)\.", re.I)
_LEAD = re.compile(
    r"^(?:(?:yes|no|sorry|please|haan|ji|ok|okay|and|aur|और|मेरा|mera|my|the|new|naya|नया|correct|sahi|सही|full|poora|पूरा|பुதிய|சரியான|என்|என்னுடைய|என்)[\s,:]+)*"
    r"(?:it is|it's|its|it should be|(?:delivery )?address(?: is| hai| should be)?|pata(?: hai)?|पता(?: है)?|एड्रेस(?: है)?|முகவரி|விலாசம்|deliver (?:it )?to|send (?:it )?to|"
    r"shifted to|moved to|i (?:live|stay) (?:at|in))\s*[:\-]?\s+", re.I)
_TAIL = re.compile(r"\s+(?:(?:me|mein|par|pe) reh\w+ (?:hu|hoon|hun|hain?)|में रह\S+ (?:हूँ|हूं|हैं)|hai|hain|है|हैं|please|pls|par bhej\w*|pe bhej\w*|पर भेज\S*(?: \S+)?|க்கு அனுப்பு\S*)\s*$", re.I)
_NOISE = words("wrong", "missing", "galat", "incorrect", "incomplete", "गलत", "தவறு", "correct", "sahi")
NO_LANDMARK = words("no landmark", "(?:koi )?landmark (?:nahi|nahin|nhi)", "(?:कोई )?लैंडमार्क नहीं", "none", "nothing nearby", "அடையாளம் இல்லை")


@dataclass(frozen=True)
class AddressParts:
    line1: str | None = None
    landmark: str | None = None
    pincode: str | None = None
    bad_pincode: str | None = None
    city: str | None = None
    spans: tuple[str, ...] = ()


def _strip(value: str) -> str:
    return value.strip(" \t\n,.;:-।'\"")


def _landmark_in(segment: str) -> str | None:
    s = _strip(segment)
    lead = re.match(rf"{_PRE}\.?(?: is| hai| :|:| -)?\s+(.+)$", s, re.I)
    if lead:
        s = lead[1]
        tail = re.match(rf"(.+?)\s+{_POST}(?:\s+(?:hai|है|mein|me))?$", s, re.I)
        return _strip(_TAIL.sub("", tail[1] if tail else s))
    tail = re.match(rf"(.+?)\s+{_POST}(?:\s+(?:hai|है|hi))?$", s, re.I)
    return _strip(tail[1]) if tail else None


def extract_address(text: str, asked: str | None = None) -> AddressParts:
    """Split an address into parts. `asked` is the field the agent last requested."""
    raw = PHONE.sub(" ", EMAIL.sub(" ", clean(text)))
    spans: list[str] = []
    pincode = bad = None
    if match := _PIN.search(raw):
        pincode = re.sub(r"\D", "", match[1])
        spans.append(match[1])
        raw = raw[:match.start()] + ", " + raw[match.end():]
    elif match := _BAD_PIN.search(raw):
        bad = re.sub(r"\D", "", match[1] or match[2])
        spans.append((match[1] or match[2]).strip())
        raw = raw[:match.start()] + ", " + raw[match.end():]
    elif asked == "pincode" and (match := re.search(r"(?<!\d)\d{3,9}(?!\d)", raw)):
        bad = match[0]
        raw = raw.replace(match[0], ", ")

    raw = _ABBREVIATION.sub(lambda m: m[1] + "\u2024", raw)
    sentences = [s for s in re.split(r"[.!?।\n]+", raw) if s.strip()]
    line: list[str] = []
    landmark = city = None
    for sentence in sentences:
        started = False
        for segment in re.split(r"[,;]", sentence):
            segment = _strip(segment.replace("\u2024", "."))
            intro, colon, after = segment.partition(":")  # "New place: 21/4 Palm Grove"
            introduced = bool(colon and after.strip() and not re.search(r"\d", intro) and not re.search(_PRE, intro, re.I))
            if introduced:
                segment = _strip(after)
            if not segment:
                continue
            if (mark := _landmark_in(segment)) and landmark is None:
                # "12 MG Road near SBI" holds both parts in one segment.
                landmark = mark
                spans.append(mark)
                continue
            inline = re.match(rf"(.+?)\s+({_PRE}\s+.+)$", segment, re.I)
            if inline and landmark is None and (mark := _landmark_in(inline[2])):
                landmark = mark
                spans.append(mark)
                segment = inline[1]
            folded = fold(segment)
            named = next((c for c, names in CITIES.items() if folded in names), None)
            if named:
                city = named
                continue
            segment = re.sub(r"^(?:ab|now|अब)\s+(?=\d)", "", segment, flags=re.I)
            stripped = _strip(_TAIL.sub("", _LEAD.sub("", segment + " ")))
            announced = introduced or stripped != _strip(segment) and bool(_LEAD.match(segment + " "))
            body = fold(stripped)
            place = bool(PLACE.search(body))
            timing = bool(extract_slot(body)[0] or extract_dates(body, date(2026, 1, 5))[0] or _TIME.search(body))
            numbered = bool(re.match(r"(?:no\.? ?|#)?[a-z]{0,2}[-/ ]?\d{1,5}[a-z]?(?:[-/]\w+)?\b", body))
            if timing and not place and not introduced:
                started = False
                continue
            if PAST.search(body) and re.search(r"\b(?:i|main|we) |yesterday|था|थी", f"{body} "):
                continue  # where the customer was, not where to deliver
            if timing and not introduced and (lead := re.match(r".*?\s(?:at|to|par|pe)\s+(?=\S)", stripped, re.I)):
                stripped = stripped[lead.end():]
                body = fold(stripped)
            if _NOISE.search(body) and not re.search(r"\d", body):
                continue
            if place and not re.search(r"\d", body) and re.search(r"\b(?:i|was|want|please|ghar pe|house no is)\b", body) and not started:
                continue
            if started or announced or (place and (re.search(r"\d", body) or asked == "line1")) or (numbered and (asked == "line1" or len(sentence.split(",")) > 2)):
                if stripped and not CONFIRM.fullmatch(body) and not DENY.fullmatch(body):
                    line.append(stripped)
                    started = True
    if not line and asked == "line1" and not landmark and re.search(r"\d", raw) and len(raw) > 3:
        line = [_strip(raw.replace("\u2024", "."))]
    if (asked == "landmark" and landmark is None and not NO_LANDMARK.search(fold(text))
            and not extract_dates(text, date(2026, 1, 5))[0] and not extract_slot(text)[0]):
        rest = _strip(_TAIL.sub("", raw.replace("\u2024", ".")))
        simple = fold(rest)
        if rest and len(rest) <= 80 and not line and not (CONFIRM.fullmatch(simple) or DENY.fullmatch(simple)) and not any(
                p.search(simple) for p in (REFUSE, NOT_ORDERED, HUMAN, DISCOUNT, PREPAID, ABUSE, OFF_TOPIC, STATUS)):
            landmark = rest
            spans.append(rest)
    if asked == "city" and city is None and re.fullmatch(r"[^\W\d_][\w .\u0900-\u097F\u0B80-\u0BFF-]{2,40}", raw):
        name = _strip(_TAIL.sub("", raw))
        if not any(p.search(fold(name)) for p in (CONFIRM, DENY, REFUSE, NOT_ORDERED, HUMAN, WANTS, OFF_TOPIC, STATUS)):
            city = name
    line1 = ", ".join(line) or None
    if line:
        spans.extend(line)
    return AddressParts(line1, landmark, pincode, bad, city, tuple(s for s in spans if s))


def understand(text: str, today: date, *, asked: str | None = None, brand: str = "") -> Understanding:
    t = fold(text)
    bare = t.replace(fold(brand), " ") if brand else t  # one brand is called "Bewakoof"
    intents: set[Intent] = set()
    language = detect_language(text)
    if is_stop(text):
        return Understanding(frozenset({Intent.STOP}), language)
    for intent, pattern, value in (
            (Intent.INJECTION, INJECTION, t), (Intent.FRAUD, FRAUD, t), (Intent.NOT_ORDERED, NOT_ORDERED, t),
            (Intent.UNSURE_ORDER, UNSURE_ORDER, t), (Intent.REFUSE, REFUSE, KEEP_ORDER.sub(" ", t)), (Intent.HUMAN, HUMAN, t),
            (Intent.RECEIVED, RECEIVED, t), (Intent.PAID, PAID, t), (Intent.DISCOUNT, DISCOUNT, t),
            (Intent.PREPAID, PREPAID, t), (Intent.STATUS, STATUS, t), (Intent.OFF_TOPIC, OFF_TOPIC, t),
            (Intent.ABUSE, ABUSE, bare)):
        if pattern.search(value):
            intents.add(intent)
    if Intent.UNSURE_ORDER in intents and ORDERED.search(t):
        intents.add(Intent.WHO_ORDERED)
    if BRAND_NAMED_INSULT.search(t):
        intents.add(Intent.ABUSE)
    if Intent.DISCOUNT in intents and CONDITION.search(t):
        intents.discard(Intent.REFUSE)  # "a discount, or I will not take it" is bargaining
    parts = extract_address(text, asked)
    if SAME_ADDRESS.search(t) and not parts.line1:
        intents |= {Intent.SAME_ADDRESS, Intent.ADDRESS}
    if NO_LANDMARK.search(t):
        intents.add(Intent.NO_LANDMARK)
    if NO_CASH.search(t):
        intents.add(Intent.NO_CASH)

    rest = clean(text)  # "12-3/4" in an address is not a date, and "H.No." is not a "no"
    for span in sorted(parts.spans, key=len, reverse=True):
        rest = rest.replace(span, " , ")
    if parts.spans:  # a landmark called "Police Chowki" is not a fraud report
        for intent, pattern in ((Intent.FRAUD, FRAUD), (Intent.HUMAN, HUMAN), (Intent.ABUSE, ABUSE), (Intent.OFF_TOPIC, OFF_TOPIC),
                                (Intent.PREPAID, PREPAID), (Intent.DISCOUNT, DISCOUNT)):
            if not pattern.search(fold(rest)):
                intents.discard(intent)
    dates, vague = extract_dates(rest, today)
    slot, slot_unclear = extract_slot(rest)
    if parts.line1 or parts.landmark or parts.pincode or parts.bad_pincode or ADDRESS_CHANGE.search(t):
        intents.add(Intent.ADDRESS)
    if dates or slot or vague or slot_unclear:
        intents.add(Intent.RESCHEDULE)
        intents.discard(Intent.WHO_ORDERED)  # "I ordered it, maybe come on Friday"
    # A refusal of a time ("kal nahi chahiye, parso bhejo") is not a refusal of the parcel.
    if Intent.REFUSE in intents and Intent.RESCHEDULE in intents and WANTS.search(REFUSE.sub(" ", t)):
        intents.discard(Intent.REFUSE)
    if Intent.NOT_ORDERED in intents:
        intents.discard(Intent.STATUS)
    elif (WANTS.search(t) or KEEP_ORDER.search(t)) and Intent.REFUSE not in intents:
        intents.add(Intent.WANTS_ORDER)
    folded_rest = fold(rest)
    if CONFIRM.search(folded_rest) and Intent.UNSURE_ORDER not in intents:
        intents.add(Intent.CONFIRM)
    if DENY.search(folded_rest):
        intents.add(Intent.DENY)
    if GREETING.search(t) or re.match(r"hi\b", t):
        intents.add(Intent.GREETING)
    if not intents:
        intents.add(Intent.UNCLEAR)
    return Understanding(
        frozenset(intents), language, dates, vague, slot, slot_unclear, parts.line1, parts.landmark,
        parts.pincode, parts.bad_pincode, parts.city, spans=parts.spans)


# With an LLM. It names one meaning; these are the rules' findings that stay beside it.
_KEPT = frozenset({
    Intent.FRAUD, Intent.ABUSE, Intent.HUMAN, Intent.DISCOUNT, Intent.UNSURE_ORDER, Intent.WHO_ORDERED,  # a person or a policy decides
    Intent.PREPAID, Intent.NO_CASH, Intent.SAME_ADDRESS, Intent.NO_LANDMARK, Intent.STATUS, Intent.GREETING})
_NO_VISIT = (Intent.FRAUD, Intent.NOT_ORDERED, Intent.UNSURE_ORDER, Intent.RECEIVED, Intent.PAID, Intent.OFF_TOPIC, Intent.ABUSE)
RETURNS = ("refused", "not_ordered")  # what is read back is a return, so "I do not want it" is also a yes
_ADDRESS_QUESTIONS = ("line1", "house", "landmark", "pincode", "city")


def worth_asking_llm(rules: Understanding, text: str, *, asked: str | None = None) -> bool:
    """False where the rules are certain: STOP, attempts to give instructions, a bare yes or no,
    and answers to a question about the address."""
    if rules.has(Intent.STOP, Intent.INJECTION):
        return False
    simple = re.sub(r"[^\w\s\u0900-\u097F\u0B80-\u0BFF']+", " ", fold(text))
    if not CONFIRM.sub(" ", simple).strip() or not DENY.sub(" ", simple).strip():
        return False
    return not (asked in _ADDRESS_QUESTIONS and (rules.has_address or rules.city or rules.has(
        Intent.CONFIRM, Intent.DENY, Intent.NO_LANDMARK, Intent.SAME_ADDRESS)))


def _releases(pending: str | None) -> frozenset[Intent]:
    """The meanings that carry out what was read back."""
    if not pending:
        return frozenset()
    return frozenset({Intent.CONFIRM} | ({Intent.REFUSE, Intent.NOT_ORDERED} if pending in RETURNS else set()))


def _rules_agree(rules: Understanding, pending: str) -> bool:
    refusing = rules.has(Intent.REFUSE, Intent.NOT_ORDERED)
    if pending in RETURNS:
        return (refusing or rules.has(Intent.CONFIRM) and not rules.has(Intent.DENY)) and not rules.has(Intent.WANTS_ORDER, Intent.RESCHEDULE)
    return rules.has(Intent.CONFIRM) and not refusing and not rules.has(Intent.DENY)


def merge_llm(rules: Understanding, *, intent: Intent, language: str | None, day: date | None,
              slot: str | None, pending: str | None = None) -> Understanding:
    """The LLM's meaning, day and time replace those of the rules. Addresses always come from the rules.

    `pending` names the write that was read back and waits for a yes. Only the rules and the LLM
    together can release it. In doubt the result holds no yes, and the customer is asked again.
    """
    releases = _releases(pending)
    language = rules.language or language
    if intent is Intent.UNCLEAR:
        if not rules.intents & releases:
            return rules
        return replace(rules, intents=(rules.intents - releases) or frozenset({Intent.UNCLEAR}), language=language, source="llm")

    timed = day or slot or intent not in _NO_VISIT
    dates = (day,) if day else rules.dates if timed else ()
    chosen_slot = slot or (rules.slot if timed else None)
    date_unclear = bool(timed and rules.date_unclear and not day)
    slot_unclear = bool(timed and rules.slot_unclear and not slot)
    intents = {intent} | (rules.intents & _KEPT)
    if rules.has_address:
        intents.add(Intent.ADDRESS)
    if dates or chosen_slot or date_unclear or slot_unclear:
        intents.add(Intent.RESCHEDULE)
        intents.discard(Intent.WHO_ORDERED)
    if pending and pending not in RETURNS and day and rules.has(Intent.CONFIRM) and not rules.has(Intent.DENY) and intent is Intent.RESCHEDULE:
        intents.add(Intent.CONFIRM)  # "yes, Thursday": releases the write only if the day is the one read back
    if intent in releases and not _rules_agree(rules, pending):
        intents = (intents - releases) or {Intent.UNCLEAR}
    return replace(rules, intents=frozenset(intents), language=language, dates=dates, slot=chosen_slot,
                   date_unclear=date_unclear, slot_unclear=slot_unclear, source="llm")
