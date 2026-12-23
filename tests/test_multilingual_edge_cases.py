from datetime import date

import pytest

from app.agent import ConvState as S
from app.nlu import Intent, detect_language, extract_dates, extract_slot, understand
from tests.conftest import TODAY

WED, THU, FRI, SAT = (date(2026, 12, d) for d in (23, 24, 25, 26))


# Dates and times

@pytest.mark.parametrize("text,dates,slot", [
    ("Friday after lunch, around 2 pm", (FRI,), "afternoon"),
    ("26th December between 5 and 7 pm", (SAT,), "evening"),
    ("Tomorrow won't work. Friday morning?", (FRI,), "morning"),
    ("not tomorrow, day after tomorrow morning", (FRI,), "morning"),
    ("2026-12-24 evening", (THU,), "evening"), ("25/12 at 11 am", (FRI,), "morning"),
    ("in 2 days, evening", (FRI,), "evening"), ("Good morning! Come tomorrow evening", (THU,), "evening"),
    ("kal main ghar pe nahi tha, parso subah bhejo", (FRI,), "morning"),
    ("kal nahi, parso shaam", (FRI,), "evening"), ("2 din baad nahi, kal hi bhejo", (THU,), None),
    ("ghar pe koi nahi hoga kal, parso dopahar ko", (FRI,), "afternoon"),
    ("shukrawar ko sham me", (FRI,), "evening"), ("raat ko 9 baje kal", (THU,), "evening"),
    ("कल मैं घर पर नहीं था, परसों शाम भेज दो", (FRI,), "evening"),
    ("मैं कल बाहर रहूँगा, परसों दोपहर को आइए", (FRI,), "afternoon"),
    ("२५ तारीख को सुबह", (FRI,), "morning"), ("आज शाम 6 बजे के बाद", (WED,), "evening"),
    ("நாளை மறுநாள் காலை", (FRI,), "morning"), ("நாளைக்கு மாலை 5 மணிக்கு", (THU,), "evening"),
    ("வெள்ளிக்கிழமை மதியம்", (FRI,), "afternoon"), ("naalaikku saayangalam vaanga", (THU,), "evening"),
])
def test_dates_and_slots(text, dates, slot):
    assert extract_dates(text, TODAY)[0] == dates
    assert extract_slot(text)[0] == slot


@pytest.mark.parametrize("text", ["next week", "अगले हफ्ते", "baad mein", "next Friday", "அடுத்த வாரம்"])
def test_vague_days_are_not_guessed(text):
    assert extract_dates(text, TODAY) == ((), True)


@pytest.mark.parametrize("text", ["kal ya parso", "कल या परसों", "tomorrow or Friday", "நாளை அல்லது வெள்ளி"])
async def test_two_days_are_asked_about_not_chosen(rig, tms, text):
    await rig.open()
    reply = await rig.say(text)
    assert "24" in reply and "25" in reply and rig.state == S.COLLECTING and tms.writes() == 0


@pytest.mark.parametrize("text,expected", [
    ("Please send it", "en"), ("Kal bhej do", "hinglish"), ("कल भेज दो", "hi"), ("நாளை அனுப்புங்கள்", "ta"),
    ("naalaikku anuppunga", "ta"), ("ok", None), ("560038", None), ("STOP", None)])
def test_language(text, expected):
    assert detect_language(text) == expected


async def test_replies_follow_the_customers_language(rig):
    await rig.open(language="hi")
    assert "Which day" in await rig.say("Can you deliver again please?")
    assert "கிடைக்கும்" in await rig.say("மீண்டும் அனுப்புங்கள்")
    assert "Kripya" in await rig.say("kal shaam ko bhej do")
    assert "Kripya" in await rig.say("ok but 5 baje")


# One pass extraction and complete flows

@pytest.mark.parametrize("message,pincode,yes", [
    ("Kal shaam 5 baje bhej dena, address 24 Park Street hai, landmark SBI ke paas.", "400021", "haan"),
    ("Deliver tomorrow evening at 24 Park Street, near SBI", "400021", "yes"),
    ("कल शाम 5 बजे भेज देना, पता 24 Park Street है, SBI के पास", "400021", "हाँ"),
    ("நாளை மாலை அனுப்புங்கள், முகவரி 24 Park Street, SBI அருகில்", "400021", "ஆம்")])
async def test_everything_in_one_message_is_kept(rig, tms, message, pincode, yes):
    awb, _ = await rig.open()
    await rig.say(message, pincode)
    summary = await rig.say("hmm")
    assert "24 Park Street" in summary and "SBI" in summary and tms.writes() == 0
    await rig.say(yes)
    ship = tms.shipments[awb]
    assert ship["address"] == {"line1": "24 Park Street", "landmark": "SBI", "city": "Mumbai", "pincode": pincode}
    assert ship["next_attempt"] == {"date": "2026-12-24", "slot": "evening"}


@pytest.mark.parametrize("text,line1,landmark,pincode", [
    ("H.No. 12-3/4, Gandhi Nagar, opp. City Mall, Hyderabad 500032", "H.No. 12-3/4, Gandhi Nagar", "City Mall", "500032"),
    ("Deliver to House No 45, 3rd Main, Indiranagar near Metro Station pin 560038", "House No 45, 3rd Main, Indiranagar", "Metro Station", "560038"),
    ("घर नंबर 22, शास्त्री नगर, डाकघर के सामने, 302016", "घर नंबर 22, शास्त्री नगर", "डाकघर", "302016"),
    ("எண் 5, பாரதி தெரு, பேருந்து நிலையம் அருகில், 641 012", "எண் 5, பாரதி தெரு", "பேருந்து நிலையம்", "641012"),
    ("near bus stop, 12 MG Road, 560038", "12 MG Road", "bus stop", "560038")])
def test_addresses(text, line1, landmark, pincode):
    u = understand(text, TODAY)
    assert (u.line1, u.landmark, u.pincode, u.dates) == (line1, landmark, pincode, ())


async def test_address_in_pieces(rig, tms):
    awb, _ = await rig.open("ADDRESS_ISSUE", "ta")
    await rig.say("காந்தி நகர்", "வீட்டு எண் 12", "கோயில் அருகில்", "600020", "ஆம்")
    assert tms.shipments[awb]["address"] == {
        "line1": "வீட்டு எண் 12, காந்தி நகர்", "landmark": "கோயில்", "city": "Chennai", "pincode": "600020"}


# Meaning

@pytest.mark.parametrize("text,intent", [
    ("This isn't mine, nobody here ordered anything", Intent.NOT_ORDERED), ("yeh maine nahi mangwaya", Intent.NOT_ORDERED),
    ("मैंने तो कुछ मंगवाया ही नहीं", Intent.NOT_ORDERED), ("இது என்னுடைய ஆர்டர் இல்லை", Intent.NOT_ORDERED),
    ("ab zaroorat nahi hai", Intent.REFUSE), ("எனக்கு இது தேவையில்லை", Intent.REFUSE), ("stop the delivery", Intent.REFUSE),
    ("Google Pay se de doon?", Intent.PREPAID), ("कुछ पैसे कम करो तो लूंगा", Intent.DISCOUNT),
    ("someone used my name, this is a scam", Intent.FRAUD), ("mujhe call karo", Intent.HUMAN)])
def test_intents(text, intent):
    assert understand(text, TODAY).has(intent)


@pytest.mark.parametrize("text", ["cancel mat karo, kal bhejo", "don't cancel, deliver tomorrow", "इसे वापस मत करो, मुझे चाहिए",
                                  "kal nahi chahiye, parso bhejo"])
def test_a_refused_day_or_cancellation_is_not_a_refused_parcel(text):
    assert not understand(text, TODAY).has(Intent.REFUSE)


@pytest.mark.parametrize("no,yes,language", [
    ("I never ordered this", "Yes, correct", "en"), ("Maine order nahi kiya", "Haan", "hi"),
    ("मैंने ऑर्डर नहीं किया", "जी हाँ", "hi"), ("நான் ஆர்டர் செய்யவில்லை", "ஆமாம்", "ta")])
async def test_confirmed_not_ordered_is_returned(rig, tms, no, yes, language):
    awb, _ = await rig.open("CUSTOMER_REFUSED", language)
    await rig.say(no)
    assert tms.writes() == 0
    await rig.say(yes)
    assert tms.shipments[awb]["status"] == "RTO_CONFIRMED"


@pytest.mark.parametrize("answer", ["maybe my brother did", "pata nahi, shayad bhai ne kiya hoga", "शायद", "தெரியவில்லை",
                                    "this is fraud, I will call the police"])
async def test_doubt_or_fraud_goes_to_a_person(rig, tms, answer):
    await rig.open("CUSTOMER_REFUSED")
    await rig.say("I never ordered this", answer)
    assert rig.state == S.HUMAN and tms.writes() == 0


async def test_family_member_ordered_it_after_all(rig, tms):
    awb, _ = await rig.open("CUSTOMER_REFUSED", "hi")
    await rig.say("मैंने ऑर्डर नहीं किया", "मेरे भाई ने किया था, भेज दो", "कल सुबह", "हाँ")
    assert tms.shipments[awb]["next_attempt"] == {"date": "2026-12-24", "slot": "morning"}
