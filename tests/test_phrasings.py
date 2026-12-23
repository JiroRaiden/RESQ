"""Phrasings written after the parser. It understood 42 of the 51 at the first attempt
and was then corrected, so this file is a regression test and not an accuracy score."""

from datetime import date

import pytest

from app.nlu import Intent as I
from app.nlu import understand

TODAY = date(2026, 12, 23)


def D(day):
    return (date(2026, 12, day),)


PHRASINGS = [
    ("Can the courier come by on Friday after lunch?", dict(dates=D(25))),
    ("I'll be home Thursday, evening is best", dict(dates=D(24),slot="evening")),
    ("drop it off tmrw around 11 am", dict(dates=D(24),slot="morning")),
    ("Please redeliver on 26th December between 5 and 7 pm", dict(dates=D(26),slot="evening")),
    ("day after tmrw, noon", dict(dates=D(25),slot="afternoon")),
    ("Tomorrow won't work. Friday morning?", dict(dates=D(25),slot="morning")),
    ("Sorry was in a meeting, send it again today evening", dict(dates=D(23),slot="evening")),
    ("Kal 11 baje ke aas paas bhej dijiye", dict(dates=D(24),slot="morning")),
    ("shukrawar ko sham me bhejna", dict(dates=D(25),slot="evening")),
    ("bhaiya parson dopahar tak le aana", dict(dates=D(25),slot="afternoon")),
    ("main kal busy hu, parso subah aa jana", dict(dates=D(25),slot="morning")),
    ("aaj hi bhej do shaam tak", dict(dates=D(23),slot="evening")),
    ("Kal subah 9 se 11 ke beech", dict(dates=D(24),slot="morning")),
    ("कल सुबह दस बजे तक भेज देना", dict(dates=D(24),slot="morning")),
    ("शुक्रवार की शाम को ठीक रहेगा", dict(dates=D(25),slot="evening")),
    ("मैं कल बाहर रहूँगा, परसों दोपहर को आइए", dict(dates=D(25),slot="afternoon")),
    ("आज शाम 6 बजे के बाद घर पर हूँ", dict(dates=D(23),slot="evening")),
    ("வெள்ளிக்கிழமை காலை அனுப்புங்கள்", dict(dates=D(25),slot="morning")),
    ("நாளை நான் வீட்டில் இருக்க மாட்டேன், நாளை மறுநாள் மாலை வாருங்கள்", dict(dates=D(25),slot="evening")),
    ("இன்று மாலை 6 மணிக்கு கொண்டு வாருங்கள்", dict(dates=D(23),slot="evening")),
    ("naalaikku saayangalam vaanga", dict(dates=D(24),slot="evening")),
    ("I didn't place this order", dict(i=I.NOT_ORDERED)),
    ("This isn't mine, nobody here ordered anything", dict(i=I.NOT_ORDERED)),
    ("yeh maine nahi mangwaya", dict(i=I.NOT_ORDERED)),
    ("मैंने तो कुछ मंगवाया ही नहीं", dict(i=I.NOT_ORDERED)),
    ("இது என்னுடைய ஆர்டர் இல்லை", dict(i=I.NOT_ORDERED)),
    ("changed my mind, please send it back", dict(i=I.REFUSE)),
    ("I bought it from a shop already, no need", dict(i=I.REFUSE)),
    ("ab zaroorat nahi hai", dict(i=I.REFUSE)),
    ("अब इसकी ज़रूरत नहीं है", dict(i=I.REFUSE)),
    ("எனக்கு இது தேவையில்லை", dict(i=I.REFUSE)),
    ("can I do a UPI transfer?", dict(i=I.PREPAID)),
    ("Google Pay se de doon?", dict(i=I.PREPAID)),
    ("क्या मैं फ़ोनपे से पैसे दे सकता हूँ?", dict(i=I.PREPAID)),
    ("கூகுள் பே மூலம் பணம் அனுப்பலாமா", dict(i=I.PREPAID)),
    ("Don't text me again", dict(i=I.STOP)),
    ("please stop messaging", dict(i=I.STOP)),
    ("mujhe message karna band karo", dict(i=I.STOP)),
    ("मुझे मैसेज करना बंद करो", dict(i=I.STOP)),
    ("எனக்கு மெசேஜ் அனுப்ப வேண்டாம்", dict(i=I.STOP)),
    ("kuch discount milega kya?", dict(i=I.DISCOUNT)),
    ("कुछ पैसे कम करो तो लूंगा", dict(i=I.DISCOUNT)),
    ("What a pathetic service, you people are jokers", dict(i=I.ABUSE)),
    ("kya bakwas service hai", dict(i=I.ABUSE)),
    ("Who is going to win the election?", dict(i=I.OFF_TOPIC)),
    ("My new address is 7B Rose Garden, Lake Road, landmark Axis Bank, 560034", dict(line1="7B Rose Garden, Lake Road",landmark="Axis Bank",pincode="560034")),
    ("Deliver to House No 45, 3rd Main, Indiranagar near Metro Station pin 560038", dict(line1="House No 45, 3rd Main, Indiranagar",landmark="Metro Station",pincode="560038")),
    ("Ghar ka number 22 hai, Shastri Nagar, Post Office ke saamne, 302016", dict(landmark="Post Office",pincode="302016")),
    ("घर नंबर 22, शास्त्री नगर, डाकघर के सामने, 302016", dict(line1="घर नंबर 22, शास्त्री नगर",landmark="डाकघर",pincode="302016")),
    ("எண் 5, பாரதி தெரு, பேருந்து நிலையம் அருகில், 641012", dict(line1="எண் 5, பாரதி தெரு",landmark="பேருந்து நிலையம்",pincode="641012")),
    ("plot no 9 sector 21 opposite big bazaar pincode 226010", dict(line1="plot no 9 sector 21",landmark="big bazaar",pincode="226010")),
]


@pytest.mark.parametrize("text,expected", PHRASINGS, ids=range(1, len(PHRASINGS) + 1))
def test_phrasing_is_understood(text, expected):
    u = understand(text, TODAY)
    for field, value in expected.items():
        assert u.has(value) if field == "i" else getattr(u, field) == value


@pytest.mark.parametrize("text,days,slot", [
    ("come tomorrow before noon", D(24), "morning"), ("tomorrow morning, actually Friday evening", D(25), "evening"),
    ("Kal subah bhejo. Nahi ruko, shaam ko", D(24), "evening"), ("I ordered it, maybe come tomorrow evening", D(24), "evening")])
def test_corrections_and_limits(text, days, slot):
    u = understand(text, TODAY)
    assert (u.dates, u.slot, u.has(I.WHO_ORDERED)) == (days, slot, False)


@pytest.mark.parametrize("text", [
    "don't text me again please", "no more WhatsApp", "take me off your list", "mujhe message nahi chahiye", "मुझे मैसेज नहीं चाहिए", "इसके बाद संदेश न भेजें",
    "எனக்கு இனி மெசேஜ் வேண்டாம்", "மெசேஜ் பண்ணாதீங்க", "leave me alone"])
def test_ways_to_say_stop(text):
    assert understand(text, TODAY).has(I.STOP)


@pytest.mark.parametrize("text", [
    "I did not get your message", "don't message me before 6", "aapka message nahi mila", "deliver near the bus stop, text me when you come",
    "mera phone band tha, message nahi dekha", "tomorrow morning", "stop by tomorrow evening", "मैसेज नहीं मिला", "மெசேஜ் பார்க்கவில்லை"])
def test_opting_out_needs_a_clear_request(text):
    assert not understand(text, TODAY).has(I.STOP)


@pytest.mark.parametrize("text,intent,expected", [
    ("Flat 3, Lake Road, near police station, 226010", I.FRAUD, False), ("I will complain to the police", I.FRAUD, True),
    ("biwi se baat karke bataunga", I.HUMAN, False), ("manager se baat karwao", I.HUMAN, True),
    ("don't remember ordering this", I.NOT_ORDERED, False), ("don't remember ordering this", I.WHO_ORDERED, True),
    ("I never ordered this", I.WHO_ORDERED, False), ("discount do warna nahi lunga", I.REFUSE, False)])
def test_close_calls(text, intent, expected):
    assert understand(text, TODAY).has(intent) is expected
