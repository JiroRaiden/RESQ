"""Every sentence RESQ can send to a customer, in four languages.

Messages come from this file only. The LLM does not write them, so it cannot make a
promise. {placeholders} are filled just before sending.
"""

from datetime import date

LANGUAGE_FALLBACK = "en"

DAYS = {
    "en": ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"),
    "hinglish": ("Somvaar", "Mangalvaar", "Budhvaar", "Guruvaar", "Shukravaar", "Shanivaar", "Ravivaar"),
    "hi": ("सोमवार", "मंगलवार", "बुधवार", "गुरुवार", "शुक्रवार", "शनिवार", "रविवार"),
    "ta": ("திங்கள்", "செவ்வாய்", "புதன்", "வியாழன்", "வெள்ளி", "சனி", "ஞாயிறு"),
}
_EN_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September",
              "October", "November", "December")
MONTHS = {
    "en": _EN_MONTHS, "hinglish": _EN_MONTHS,
    "hi": ("जनवरी", "फ़रवरी", "मार्च", "अप्रैल", "मई", "जून", "जुलाई", "अगस्त", "सितंबर", "अक्टूबर", "नवंबर", "दिसंबर"),
    "ta": ("ஜனவரி", "பிப்ரவரி", "மார்ச்", "ஏப்ரல்", "மே", "ஜூன்", "ஜூலை", "ஆகஸ்ட்", "செப்டம்பர்", "அக்டோபர்", "நவம்பர்", "டிசம்பர்"),
}
SLOTS = {
    "en": {"morning": "morning", "afternoon": "afternoon", "evening": "evening"},
    "hinglish": {"morning": "subah", "afternoon": "dopahar", "evening": "shaam"},
    "hi": {"morning": "सुबह", "afternoon": "दोपहर", "evening": "शाम"},
    "ta": {"morning": "காலை", "afternoon": "மதியம்", "evening": "மாலை"},
}


def say_date(day: date, language: str) -> str:
    return f"{DAYS[language][day.weekday()]}, {day.day} {MONTHS[language][day.month - 1]}"


TEXT: dict[str, dict[str, str]] = {
    # Sent once at most in a conversation
    "reminder": {
        "en": "Hello again from Dellivery. We are waiting for your reply about your {brand} order ({item}), so that we can arrange the next step. We will not send another reminder. Reply STOP to end these messages.",
        "hinglish": "Dellivery se phir namaste. Aapke {brand} order ({item}) ke liye hum aapke jawab ka intezaar kar rahe hain, taaki aage ka intezaam kar sakein. Hum dobara yaad nahi dilayenge. Messages rokne ke liye STOP likhein.",
        "hi": "Dellivery से फिर नमस्ते। आपके {brand} ऑर्डर ({item}) के लिए हम आपके जवाब का इंतज़ार कर रहे हैं, ताकि आगे का इंतज़ाम कर सकें। हम दोबारा याद नहीं दिलाएंगे। संदेश रोकने के लिए STOP लिखें।",
        "ta": "Dellivery-இலிருந்து மீண்டும் வணக்கம். உங்கள் {brand} ஆர்டர் ({item}) குறித்து அடுத்த ஏற்பாட்டைச் செய்ய உங்கள் பதிலுக்காகக் காத்திருக்கிறோம். மீண்டும் நினைவூட்ட மாட்டோம். செய்திகளை நிறுத்த STOP என்று அனுப்புங்கள்.",
    },
    # Spoken by the voice fallback
    "call": {
        "en": "Hello, this is Dellivery, calling about your {brand} order. Please reply to our message to arrange the delivery.",
        "hinglish": "Namaste, Dellivery se, aapke {brand} order ke baare mein. Delivery ke liye kripya hamare message ka jawab dein.",
        "hi": "नमस्ते, हम Dellivery से आपके {brand} ऑर्डर के बारे में कॉल कर रहे हैं। डिलीवरी के लिए कृपया हमारे संदेश का जवाब दें।",
        "ta": "வணக்கம், உங்கள் {brand} ஆர்டர் பற்றி Dellivery-இலிருந்து அழைக்கிறோம். டெலிவரிக்கு எங்கள் செய்திக்குப் பதில் அனுப்புங்கள்.",
    },
    "call_keys": {
        "en": "Press 1 if you want our team to contact you. Press 9 if you want no more messages.",
        "hinglish": "Hamari team se baat karne ke liye 1 dabayein. Aage message na paane ke liye 9 dabayein.",
        "hi": "हमारी टीम से बात करने के लिए 1 दबाएँ। आगे संदेश न पाने के लिए 9 दबाएँ।",
        "ta": "எங்கள் குழு உங்களைத் தொடர்பு கொள்ள 1 அழுத்துங்கள். இனி செய்திகள் வேண்டாம் என்றால் 9 அழுத்துங்கள்.",
    },

    # Openings
    "open_CUSTOMER_NOT_REACHABLE": {
        "en": "Hello! This is Dellivery, writing about your {brand} order ({item}). We tried to deliver it but could not reach you. Which day and time suit you for another delivery: morning, afternoon or evening? Reply STOP to end these messages.",
        "hinglish": "Namaste! Dellivery se, aapke {brand} order ({item}) ke baare mein. Humne deliver karne ki koshish ki, lekin aapse baat nahi ho payi. Dobara kis din aur kis samay bhejein: subah, dopahar ya shaam? Messages rokne ke liye STOP likhein.",
        "hi": "नमस्ते! हम Dellivery से आपके {brand} ऑर्डर ({item}) के बारे में लिख रहे हैं। हमने डिलीवरी की कोशिश की, लेकिन आपसे संपर्क नहीं हो पाया। दोबारा किस दिन और किस समय भेजें: सुबह, दोपहर या शाम? संदेश रोकने के लिए STOP लिखें।",
        "ta": "வணக்கம்! உங்கள் {brand} ஆர்டர் ({item}) பற்றி Dellivery-இலிருந்து எழுதுகிறோம். டெலிவரி செய்ய முயன்றோம், ஆனால் உங்களைத் தொடர்பு கொள்ள முடியவில்லை. மீண்டும் எந்த நாள், எந்த நேரத்தில் வரலாம்: காலை, மதியம் அல்லது மாலை? செய்திகளை நிறுத்த STOP என்று அனுப்புங்கள்.",
    },
    "open_FUTURE_DELIVERY_REQUESTED": {
        "en": "Hello! This is Dellivery, writing about your {brand} order ({item}). You asked us to deliver it later. Which day and time suit you: morning, afternoon or evening? Reply STOP to end these messages.",
        "hinglish": "Namaste! Dellivery se, aapke {brand} order ({item}) ke baare mein. Aapne delivery baad mein karne ko kaha tha. Kis din aur kis samay bhejein: subah, dopahar ya shaam? Messages rokne ke liye STOP likhein.",
        "hi": "नमस्ते! हम Dellivery से आपके {brand} ऑर्डर ({item}) के बारे में लिख रहे हैं। आपने डिलीवरी बाद में करने को कहा था। किस दिन और किस समय भेजें: सुबह, दोपहर या शाम? संदेश रोकने के लिए STOP लिखें।",
        "ta": "வணக்கம்! உங்கள் {brand} ஆர்டர் ({item}) பற்றி Dellivery-இலிருந்து எழுதுகிறோம். பின்னர் டெலிவரி செய்யுமாறு கேட்டிருந்தீர்கள். எந்த நாள், எந்த நேரம் வசதி: காலை, மதியம் அல்லது மாலை? செய்திகளை நிறுத்த STOP என்று அனுப்புங்கள்.",
    },
    "open_ADDRESS_ISSUE": {
        "en": "Hello! This is Dellivery, writing about your {brand} order ({item}). We could not find your address. Please send the full address with house number, a nearby landmark and the 6-digit pincode. Reply STOP to end these messages.",
        "hinglish": "Namaste! Dellivery se, aapke {brand} order ({item}) ke baare mein. Humein aapka address nahi mila. Kripya poora address bhejein: ghar ka number, paas ka landmark aur 6 digit ka pincode. Messages rokne ke liye STOP likhein.",
        "hi": "नमस्ते! हम Dellivery से आपके {brand} ऑर्डर ({item}) के बारे में लिख रहे हैं। हमें आपका पता नहीं मिला। कृपया पूरा पता भेजें: मकान नंबर, पास का लैंडमार्क और 6 अंकों का पिनकोड। संदेश रोकने के लिए STOP लिखें।",
        "ta": "வணக்கம்! உங்கள் {brand} ஆர்டர் ({item}) பற்றி Dellivery-இலிருந்து எழுதுகிறோம். உங்கள் முகவரியைக் கண்டுபிடிக்க முடியவில்லை. வீட்டு எண், அருகிலுள்ள அடையாளம், 6 இலக்க பின்கோடு ஆகியவற்றுடன் முழு முகவரியை அனுப்புங்கள். செய்திகளை நிறுத்த STOP என்று அனுப்புங்கள்.",
    },
    "open_CUSTOMER_REFUSED": {
        "en": "Hello! This is Dellivery, writing about your {brand} order ({item}). Our courier noted that it was not accepted at delivery. Would you still like to receive it? If yes, tell us a day and time. If not, we can return it. Reply STOP to end these messages.",
        "hinglish": "Namaste! Dellivery se, aapke {brand} order ({item}) ke baare mein. Courier ke mutabik delivery ke samay order liya nahi gaya. Kya aapko yeh order chahiye? Agar haan, to din aur samay batayein. Agar nahi, to hum ise wapas bhej denge. Messages rokne ke liye STOP likhein.",
        "hi": "नमस्ते! हम Dellivery से आपके {brand} ऑर्डर ({item}) के बारे में लिख रहे हैं। कूरियर के अनुसार डिलीवरी के समय ऑर्डर लिया नहीं गया। क्या आपको यह ऑर्डर चाहिए? अगर हाँ, तो दिन और समय बताएँ। अगर नहीं, तो हम इसे वापस भेज देंगे। संदेश रोकने के लिए STOP लिखें।",
        "ta": "வணக்கம்! உங்கள் {brand} ஆர்டர் ({item}) பற்றி Dellivery-இலிருந்து எழுதுகிறோம். டெலிவரியின் போது ஆர்டர் பெறப்படவில்லை என்று கூரியர் பதிவு செய்துள்ளார். இந்த ஆர்டர் உங்களுக்கு வேண்டுமா? ஆம் என்றால் நாளையும் நேரத்தையும் சொல்லுங்கள். இல்லை என்றால் திருப்பி அனுப்பலாம். செய்திகளை நிறுத்த STOP என்று அனுப்புங்கள்.",
    },
    "open_COD_NOT_READY": {
        "en": "Hello! This is Dellivery, writing about your {brand} order ({item}). Cash of ₹{amount} was not ready at delivery. Would you like to pay online instead? If you prefer cash, tell us a day and time when it will be ready. Reply STOP to end these messages.",
        "hinglish": "Namaste! Dellivery se, aapke {brand} order ({item}) ke baare mein. Delivery ke samay ₹{amount} cash taiyaar nahi tha. Kya aap online pay karna chahenge? Agar cash dena hai, to din aur samay batayein. Messages rokne ke liye STOP likhein.",
        "hi": "नमस्ते! हम Dellivery से आपके {brand} ऑर्डर ({item}) के बारे में लिख रहे हैं। डिलीवरी के समय ₹{amount} नकद तैयार नहीं था। क्या आप ऑनलाइन भुगतान करना चाहेंगे? अगर नकद देना है, तो दिन और समय बताएँ। संदेश रोकने के लिए STOP लिखें।",
        "ta": "வணக்கம்! உங்கள் {brand} ஆர்டர் ({item}) பற்றி Dellivery-இலிருந்து எழுதுகிறோம். டெலிவரியின் போது ₹{amount} பணம் தயாராக இல்லை. ஆன்லைனில் பணம் செலுத்த விரும்புகிறீர்களா? பணமாகவே தர விரும்பினால், நாளையும் நேரத்தையும் சொல்லுங்கள். செய்திகளை நிறுத்த STOP என்று அனுப்புங்கள்.",
    },
    "open_OTHER": {
        "en": "Hello! This is Dellivery, writing about your {brand} order ({item}). We could not deliver it. Would you like us to try again? If yes, tell us a day and time. Reply STOP to end these messages.",
        "hinglish": "Namaste! Dellivery se, aapke {brand} order ({item}) ke baare mein. Delivery nahi ho payi. Kya hum dobara koshish karein? Agar haan, to din aur samay batayein. Messages rokne ke liye STOP likhein.",
        "hi": "नमस्ते! हम Dellivery से आपके {brand} ऑर्डर ({item}) के बारे में लिख रहे हैं। डिलीवरी नहीं हो पाई। क्या हम दोबारा कोशिश करें? अगर हाँ, तो दिन और समय बताएँ। संदेश रोकने के लिए STOP लिखें।",
        "ta": "வணக்கம்! உங்கள் {brand} ஆர்டர் ({item}) பற்றி Dellivery-இலிருந்து எழுதுகிறோம். டெலிவரி செய்ய முடியவில்லை. மீண்டும் முயலலாமா? ஆம் என்றால் நாளையும் நேரத்தையும் சொல்லுங்கள். செய்திகளை நிறுத்த STOP என்று அனுப்புங்கள்.",
    },
    # Questions
    "ask_day_slot": {
        "en": "Which day and time suit you for delivery: morning, afternoon or evening? Available days: {options}.",
        "hinglish": "Delivery kis din aur kis samay chahiye: subah, dopahar ya shaam? Uplabdh din: {options}.",
        "hi": "डिलीवरी किस दिन और किस समय चाहिए: सुबह, दोपहर या शाम? उपलब्ध दिन: {options}।",
        "ta": "டெலிவரி எந்த நாள், எந்த நேரம் வேண்டும்: காலை, மதியம் அல்லது மாலை? கிடைக்கும் நாட்கள்: {options}.",
    },
    "ask_day": {
        "en": "Which day suits you? Available days: {options}.",
        "hinglish": "Kaunsa din theek rahega? Uplabdh din: {options}.",
        "hi": "कौन सा दिन ठीक रहेगा? उपलब्ध दिन: {options}।",
        "ta": "எந்த நாள் வசதி? கிடைக்கும் நாட்கள்: {options}.",
    },
    "ask_slot": {
        "en": "What time on {date}: morning, afternoon or evening?",
        "hinglish": "{date} ko kis samay: subah, dopahar ya shaam?",
        "hi": "{date} को किस समय: सुबह, दोपहर या शाम?",
        "ta": "{date} அன்று எந்த நேரம்: காலை, மதியம் அல்லது மாலை?",
    },
    "date_ambiguous": {
        "en": "I want to get the day right. Which one do you mean: {options}?",
        "hinglish": "Din sahi se samajhna zaroori hai. Aapka matlab kaunsa din hai: {options}?",
        "hi": "हम दिन सही से समझना चाहते हैं। आपका मतलब कौन सा दिन है: {options}?",
        "ta": "நாளைச் சரியாகக் குறிக்க விரும்புகிறோம். எந்த நாளைச் சொல்கிறீர்கள்: {options}?",
    },
    "date_window": {
        "en": "We can only book delivery up to 3 days ahead. Please choose one of these days: {options}.",
        "hinglish": "Hum sirf agle 3 din tak ki delivery book kar sakte hain. Inmein se ek din chunein: {options}.",
        "hi": "हम केवल अगले 3 दिनों तक की डिलीवरी बुक कर सकते हैं। इनमें से एक दिन चुनें: {options}।",
        "ta": "அடுத்த 3 நாட்களுக்குள் மட்டுமே டெலிவரி பதிவு செய்ய முடியும். இவற்றில் ஒரு நாளைத் தேர்ந்தெடுங்கள்: {options}.",
    },
    "date_sunday": {
        "en": "We do not deliver on Sundays. Please choose one of these days: {options}.",
        "hinglish": "Ravivaar ko delivery nahi hoti. Inmein se ek din chunein: {options}.",
        "hi": "रविवार को डिलीवरी नहीं होती। इनमें से एक दिन चुनें: {options}।",
        "ta": "ஞாயிற்றுக்கிழமை டெலிவரி இல்லை. இவற்றில் ஒரு நாளைத் தேர்ந்தெடுங்கள்: {options}.",
    },
    "slot_passed": {
        "en": "That time has already passed today. Please choose a later time or another day: {options}.",
        "hinglish": "Aaj ka woh samay nikal chuka hai. Baad ka samay ya koi aur din chunein: {options}.",
        "hi": "आज का वह समय निकल चुका है। बाद का समय या कोई और दिन चुनें: {options}।",
        "ta": "இன்று அந்த நேரம் கடந்துவிட்டது. பிந்தைய நேரம் அல்லது வேறு நாளைத் தேர்ந்தெடுங்கள்: {options}.",
    },
    "ask_line1": {
        "en": "Please send your full address with house or flat number, street and area.",
        "hinglish": "Kripya apna poora address bhejein: ghar ya flat number, gali aur area.",
        "hi": "कृपया अपना पूरा पता भेजें: मकान या फ़्लैट नंबर, गली और इलाका।",
        "ta": "வீட்டு எண், தெரு, பகுதி ஆகியவற்றுடன் உங்கள் முழு முகவரியை அனுப்புங்கள்.",
    },
    "ask_house": {
        "en": "Thank you. What is the house or flat number?",
        "hinglish": "Shukriya. Ghar ya flat ka number kya hai?",
        "hi": "धन्यवाद। मकान या फ़्लैट का नंबर क्या है?",
        "ta": "நன்றி. வீடு அல்லது பிளாட் எண் என்ன?",
    },
    "ask_landmark": {
        "en": "Which landmark is near your address? For example, a shop, school or temple.",
        "hinglish": "Aapke address ke paas kaunsa landmark hai? Jaise dukaan, school ya mandir.",
        "hi": "आपके पते के पास कौन सा लैंडमार्क है? जैसे दुकान, स्कूल या मंदिर।",
        "ta": "உங்கள் முகவரிக்கு அருகில் என்ன அடையாளம் உள்ளது? உதாரணம்: கடை, பள்ளி அல்லது கோயில்.",
    },
    "ask_pincode": {
        "en": "What is the 6-digit pincode of this address?",
        "hinglish": "Is address ka 6 digit ka pincode kya hai?",
        "hi": "इस पते का 6 अंकों का पिनकोड क्या है?",
        "ta": "இந்த முகவரியின் 6 இலக்க பின்கோடு என்ன?",
    },
    "bad_pincode": {
        "en": "{pincode} is not a valid pincode. A pincode has 6 digits. Please check and send it again.",
        "hinglish": "{pincode} sahi pincode nahi hai. Pincode 6 digit ka hota hai. Kripya check karke dobara bhejein.",
        "hi": "{pincode} सही पिनकोड नहीं है। पिनकोड 6 अंकों का होता है। कृपया जाँचकर दोबारा भेजें।",
        "ta": "{pincode} சரியான பின்கோடு அல்ல. பின்கோடு 6 இலக்கங்கள் கொண்டது. சரிபார்த்து மீண்டும் அனுப்புங்கள்.",
    },
    "not_serviceable": {
        "en": "We do not deliver to pincode {pincode}. Please check it, or send another address where you can receive the order.",
        "hinglish": "Pincode {pincode} par hamari delivery nahi hai. Kripya pincode check karein, ya koi aur address bhejein jahan order mil sake.",
        "hi": "पिनकोड {pincode} पर हमारी डिलीवरी नहीं है। कृपया पिनकोड जाँचें, या कोई और पता भेजें जहाँ ऑर्डर मिल सके।",
        "ta": "{pincode} பின்கோடு பகுதிக்கு எங்கள் டெலிவரி இல்லை. பின்கோடைச் சரிபாருங்கள், அல்லது ஆர்டரைப் பெறக்கூடிய வேறு முகவரியை அனுப்புங்கள்.",
    },
    "ask_city": {
        "en": "Which city is pincode {pincode} in?",
        "hinglish": "Pincode {pincode} kis sheher ka hai?",
        "hi": "पिनकोड {pincode} किस शहर का है?",
        "ta": "{pincode} பின்கோடு எந்த நகரம்?",
    },
    "ask_payment": {
        "en": "You can pay ₹{amount} online, or keep cash ready and choose a delivery day. Which do you prefer?",
        "hinglish": "Aap ₹{amount} online pay kar sakte hain, ya cash taiyaar rakhkar delivery ka din chun sakte hain. Kya karna chahenge?",
        "hi": "आप ₹{amount} ऑनलाइन दे सकते हैं, या नकद तैयार रखकर डिलीवरी का दिन चुन सकते हैं। आप क्या चाहेंगे?",
        "ta": "₹{amount} ஆன்லைனில் செலுத்தலாம், அல்லது பணத்தைத் தயாராக வைத்து டெலிவரி நாளைத் தேர்ந்தெடுக்கலாம். எது வசதி?",
    },
    "ask_choice": {
        "en": "Should we deliver your order again, or return it? For delivery, tell us a day and time.",
        "hinglish": "Order dobara deliver karein ya wapas bhej dein? Delivery ke liye din aur samay batayein.",
        "hi": "ऑर्डर दोबारा डिलीवर करें या वापस भेज दें? डिलीवरी के लिए दिन और समय बताएँ।",
        "ta": "ஆர்டரை மீண்டும் டெலிவரி செய்யவா, அல்லது திருப்பி அனுப்பவா? டெலிவரிக்கு நாளையும் நேரத்தையும் சொல்லுங்கள்.",
    },
    "ask_change": {
        "en": "No problem, nothing has been changed. What should we correct?",
        "hinglish": "Koi baat nahi, abhi kuch badla nahi gaya hai. Kya sahi karna hai?",
        "hi": "कोई बात नहीं, अभी कुछ बदला नहीं गया है। क्या सही करना है?",
        "ta": "பரவாயில்லை, இன்னும் எதுவும் மாற்றப்படவில்லை. எதைத் திருத்த வேண்டும்?",
    },
    "not_understood": {
        "en": "Sorry, I did not understand that.",
        "hinglish": "Maaf kijiye, main samajh nahi paaya.",
        "hi": "माफ़ कीजिए, यह समझ नहीं आया।",
        "ta": "மன்னிக்கவும், அது புரியவில்லை.",
    },
    # Voice notes and other messages that are not text
    "voice_unclear": {
        "en": "Sorry, I could not understand the voice note. Please type your message.",
        "hinglish": "Maaf kijiye, voice note samajh nahi aaya. Kripya message likhkar bhejein.",
        "hi": "माफ़ कीजिए, वॉइस नोट समझ नहीं आया। कृपया संदेश लिखकर भेजें।",
        "ta": "மன்னிக்கவும், குரல் பதிவு புரியவில்லை. தயவுசெய்து செய்தியை எழுதி அனுப்புங்கள்.",
    },
    "only_text": {
        "en": "Sorry, I cannot read that kind of message here. Please type your answer.",
        "hinglish": "Maaf kijiye, main yahan aisa message nahi padh sakta. Kripya jawab likhkar bhejein.",
        "hi": "माफ़ कीजिए, यहाँ इस तरह का संदेश नहीं पढ़ा जा सकता। कृपया जवाब लिखकर भेजें।",
        "ta": "மன்னிக்கவும், இந்த வகைச் செய்தியை இங்கே படிக்க முடியாது. தயவுசெய்து பதிலை எழுதி அனுப்புங்கள்.",
    },
    "type_yes": {
        "en": "Thank you. A voice note can be misheard, so please type YES to confirm.",
        "hinglish": "Shukriya. Voice note sunne mein galti ho sakti hai, isliye confirm karne ke liye HAAN likhkar bhejein.",
        "hi": "धन्यवाद। वॉइस नोट सुनने में गलती हो सकती है, इसलिए पुष्टि के लिए हाँ लिखकर भेजें।",
        "ta": "நன்றி. குரல் பதிவைத் தவறாகக் கேட்டிருக்கலாம், எனவே உறுதிசெய்ய ஆம் என்று எழுதி அனுப்புங்கள்.",
    },
    # Summaries that need a yes
    "sum_address": {
        "en": "New address: {address}", "hinglish": "Naya address: {address}",
        "hi": "नया पता: {address}", "ta": "புதிய முகவரி: {address}",
    },
    "sum_payment": {
        "en": "Payment: ₹{amount} online instead of cash", "hinglish": "Payment: cash ki jagah ₹{amount} online",
        "hi": "भुगतान: नकद की जगह ₹{amount} ऑनलाइन", "ta": "கட்டணம்: பணத்திற்குப் பதிலாக ₹{amount} ஆன்லைனில்",
    },
    "sum_reattempt": {
        "en": "Delivery: {date}, {slot}", "hinglish": "Delivery: {date}, {slot}",
        "hi": "डिलीवरी: {date}, {slot}", "ta": "டெலிவரி: {date}, {slot}",
    },
    "confirm": {
        "en": "Please check:\n{summary}\nIs this correct? Reply YES to confirm.",
        "hinglish": "Kripya check karein:\n{summary}\nKya yeh sahi hai? Confirm karne ke liye HAAN likhein.",
        "hi": "कृपया जाँच लें:\n{summary}\nक्या यह सही है? पुष्टि के लिए हाँ लिखें।",
        "ta": "சரிபாருங்கள்:\n{summary}\nஇது சரியா? உறுதிசெய்ய ஆம் என்று அனுப்புங்கள்.",
    },
    "confirm_rto": {
        "en": "Understood. We will return this order to {brand}, and it will not be delivered. Is that correct? Reply YES to confirm. If you would like it after all, tell us a delivery day.",
        "hinglish": "Theek hai. Hum yeh order {brand} ko wapas bhej denge aur delivery nahi hogi. Kya yeh sahi hai? Confirm karne ke liye HAAN likhein. Agar order chahiye, to delivery ka din batayein.",
        "hi": "ठीक है। हम यह ऑर्डर {brand} को वापस भेज देंगे और डिलीवरी नहीं होगी। क्या यह सही है? पुष्टि के लिए हाँ लिखें। अगर ऑर्डर चाहिए, तो डिलीवरी का दिन बताएँ।",
        "ta": "புரிந்தது. இந்த ஆர்டரை {brand} நிறுவனத்திற்குத் திருப்பி அனுப்புவோம், டெலிவரி செய்யப்படாது. இது சரியா? உறுதிசெய்ய ஆம் என்று அனுப்புங்கள். ஆர்டர் வேண்டுமென்றால் டெலிவரி நாளைச் சொல்லுங்கள்.",
    },
    "confirm_not_ordered": {
        "en": "Thank you for telling us. Sometimes a family member places the order. Please confirm that nobody at your home ordered this and that we should return it to {brand}. Is that correct?",
        "hinglish": "Batane ke liye shukriya. Kabhi kabhi ghar ke kisi sadasya ne order kiya hota hai. Kripya confirm karein ki ghar mein kisi ne yeh order nahi kiya aur hum ise {brand} ko wapas bhej dein. Kya yeh sahi hai?",
        "hi": "बताने के लिए धन्यवाद। कभी-कभी घर के किसी सदस्य ने ऑर्डर किया होता है। कृपया पुष्टि करें कि घर में किसी ने यह ऑर्डर नहीं किया और हम इसे {brand} को वापस भेज दें। क्या यह सही है?",
        "ta": "தெரிவித்ததற்கு நன்றி. சில நேரம் வீட்டில் வேறு ஒருவர் ஆர்டர் செய்திருக்கலாம். வீட்டில் யாரும் இதை ஆர்டர் செய்யவில்லை, இதை {brand} நிறுவனத்திற்குத் திருப்பி அனுப்பலாம் என்பதை உறுதிசெய்யுங்கள். இது சரியா?",
    },
    # Results. These are sent only after the TMS has confirmed the change.
    "done_reattempt": {
        "en": "Done. Your delivery is booked for {date}, {slot}. Please keep your phone reachable.",
        "hinglish": "Ho gaya. Aapki delivery {date}, {slot} ke liye book ho gayi hai. Kripya phone chalu rakhein.",
        "hi": "हो गया। आपकी डिलीवरी {date}, {slot} के लिए बुक हो गई है। कृपया फ़ोन चालू रखें।",
        "ta": "பதிவு செய்யப்பட்டது. உங்கள் டெலிவரி {date}, {slot} நேரத்திற்குப் பதிவாகியுள்ளது. தொலைபேசியை இயக்கத்தில் வைத்திருங்கள்.",
    },
    "done_address": {
        "en": "Your address has been updated.", "hinglish": "Aapka address update ho gaya hai.",
        "hi": "आपका पता अपडेट हो गया है।", "ta": "உங்கள் முகவரி புதுப்பிக்கப்பட்டது.",
    },
    "done_prepaid": {
        "en": "Your order is switched to online payment. Please pay ₹{amount} here: {link}",
        "hinglish": "Aapka order online payment par badal diya gaya hai. Kripya ₹{amount} yahan pay karein: {link}",
        "hi": "आपका ऑर्डर ऑनलाइन भुगतान पर बदल दिया गया है। कृपया ₹{amount} यहाँ दें: {link}",
        "ta": "உங்கள் ஆர்டர் ஆன்லைன் கட்டணத்திற்கு மாற்றப்பட்டது. ₹{amount} இங்கே செலுத்துங்கள்: {link}",
    },
    "done_rto": {
        "en": "Done. This order will be returned to {brand}. You do not need to do anything else. Thank you.",
        "hinglish": "Ho gaya. Yeh order {brand} ko wapas bheja jayega. Aapko aur kuch nahi karna hai. Shukriya.",
        "hi": "हो गया। यह ऑर्डर {brand} को वापस भेजा जाएगा। आपको और कुछ नहीं करना है। धन्यवाद।",
        "ta": "முடிந்தது. இந்த ஆர்டர் {brand} நிறுவனத்திற்குத் திருப்பி அனுப்பப்படும். நீங்கள் வேறு எதுவும் செய்ய வேண்டியதில்லை. நன்றி.",
    },
    "already_booked": {
        "en": "Your delivery is booked for {date}, {slot}.",
        "hinglish": "Aapki delivery {date}, {slot} ke liye book hai.",
        "hi": "आपकी डिलीवरी {date}, {slot} के लिए बुक है।",
        "ta": "உங்கள் டெலிவரி {date}, {slot} நேரத்திற்குப் பதிவாகியுள்ளது.",
    },
    "kept_order": {
        "en": "All right, we will not return it.", "hinglish": "Theek hai, hum order wapas nahi bhejenge.",
        "hi": "ठीक है, हम ऑर्डर वापस नहीं भेजेंगे।", "ta": "சரி, ஆர்டரைத் திருப்பி அனுப்ப மாட்டோம்.",
    },
    # Limits and endings
    "no_promise": {
        "en": "I cannot offer a discount or refund. We can deliver the order again or return it.",
        "hinglish": "Main discount ya refund nahi de sakta. Hum order dobara deliver kar sakte hain ya wapas bhej sakte hain.",
        "hi": "हम छूट या रिफंड नहीं दे सकते। हम ऑर्डर दोबारा डिलीवर कर सकते हैं या वापस भेज सकते हैं।",
        "ta": "தள்ளுபடி அல்லது பணத்தைத் திருப்பித் தர எங்களால் முடியாது. ஆர்டரை மீண்டும் டெலிவரி செய்யலாம் அல்லது திருப்பி அனுப்பலாம்.",
    },
    "redirect": {
        "en": "I can only help with your {brand} delivery.",
        "hinglish": "Main sirf aapki {brand} delivery mein madad kar sakta hoon.",
        "hi": "हम केवल आपकी {brand} डिलीवरी में मदद कर सकते हैं।",
        "ta": "உங்கள் {brand} டெலிவரி தொடர்பாக மட்டுமே உதவ முடியும்.",
    },
    "status": {
        "en": "Your order is with us, but the last delivery attempt failed.",
        "hinglish": "Aapka order hamare paas hai, lekin pichhli delivery nahi ho payi thi.",
        "hi": "आपका ऑर्डर हमारे पास है, लेकिन पिछली डिलीवरी नहीं हो पाई थी।",
        "ta": "உங்கள் ஆர்டர் எங்களிடம் உள்ளது, ஆனால் கடந்த டெலிவரி முயற்சி தோல்வியடைந்தது.",
    },
    "calm": {
        "en": "I am sorry for the trouble.", "hinglish": "Pareshani ke liye maaf kijiye.",
        "hi": "परेशानी के लिए माफ़ कीजिए।", "ta": "சிரமத்திற்கு மன்னிக்கவும்.",
    },
    "abuse_close": {
        "en": "I am sorry for the trouble. I will end this chat now. If you need help with this order, please contact {contact}.",
        "hinglish": "Pareshani ke liye maaf kijiye. Main yeh chat yahin band kar raha hoon. Is order mein madad chahiye to {contact} se sampark karein.",
        "hi": "परेशानी के लिए माफ़ कीजिए। हम यह चैट यहीं समाप्त कर रहे हैं। इस ऑर्डर में मदद चाहिए तो {contact} से संपर्क करें।",
        "ta": "சிரமத்திற்கு மன்னிக்கவும். இந்த உரையாடலை இத்துடன் முடிக்கிறோம். இந்த ஆர்டருக்கு உதவி வேண்டுமென்றால் {contact}-ஐத் தொடர்பு கொள்ளுங்கள்.",
    },
    "opted_out": {
        "en": "Understood. We will not send you any more messages about this order.",
        "hinglish": "Theek hai. Ab hum is order ke baare mein aapko koi message nahi bhejenge.",
        "hi": "ठीक है। अब हम इस ऑर्डर के बारे में आपको कोई संदेश नहीं भेजेंगे।",
        "ta": "சரி. இந்த ஆர்டர் பற்றி இனி உங்களுக்கு எந்தச் செய்தியும் அனுப்ப மாட்டோம்.",
    },
    "handoff": {
        "en": "A member of our team will look at this and contact you.",
        "hinglish": "Hamari team ise dekhegi aur aapse sampark karegi.",
        "hi": "हमारी टीम इसे देखेगी और आपसे संपर्क करेगी।",
        "ta": "எங்கள் குழுவினர் இதைப் பார்த்து உங்களைத் தொடர்பு கொள்வார்கள்.",
    },
    "unclear_write": {
        "en": "We have your request, but we could not confirm it in our system yet. Please do not rely on it until our team contacts you.",
        "hinglish": "Aapki request mil gayi hai, lekin system mein abhi confirm nahi ho payi. Jab tak hamari team aapse sampark na kare, ise pakka na samjhein.",
        "hi": "आपका अनुरोध मिल गया है, लेकिन सिस्टम में अभी इसकी पुष्टि नहीं हो पाई है। जब तक हमारी टीम आपसे संपर्क न करे, इसे पक्का न समझें।",
        "ta": "உங்கள் கோரிக்கை கிடைத்தது, ஆனால் எங்கள் அமைப்பில் இன்னும் உறுதிசெய்ய முடியவில்லை. எங்கள் குழு தொடர்பு கொள்ளும் வரை இதை உறுதியானதாகக் கருத வேண்டாம்.",
    },
    "change_booked": {
        "en": "Your delivery is already booked for {date}, {slot}, so I cannot change the day here. The current booking stays in place. A member of our team will contact you about the change.",
        "hinglish": "Aapki delivery pehle se {date}, {slot} ke liye book hai, isliye main yahan din nahi badal sakta. Abhi ki booking bani rahegi. Badlaav ke liye hamari team aapse sampark karegi.",
        "hi": "आपकी डिलीवरी पहले से {date}, {slot} के लिए बुक है, इसलिए यहाँ दिन नहीं बदला जा सकता। मौजूदा बुकिंग बनी रहेगी। बदलाव के लिए हमारी टीम आपसे संपर्क करेगी।",
        "ta": "உங்கள் டெலிவரி ஏற்கனவே {date}, {slot} நேரத்திற்குப் பதிவாகியுள்ளதால் இங்கே நாளை மாற்ற முடியாது. தற்போதைய பதிவு தொடரும். மாற்றம் குறித்து எங்கள் குழு உங்களைத் தொடர்பு கொள்ளும்.",
    },
    "ended": {
        "en": "This chat has ended. For more help, please contact {contact}.",
        "hinglish": "Yeh chat khatam ho chuki hai. Aur madad ke liye {contact} se sampark karein.",
        "hi": "यह चैट समाप्त हो चुकी है। और मदद के लिए {contact} से संपर्क करें।",
        "ta": "இந்த உரையாடல் முடிந்துவிட்டது. மேலும் உதவிக்கு {contact}-ஐத் தொடர்பு கொள்ளுங்கள்.",
    },
}
CONTACT = {"en": "the Dellivery support team", "hinglish": "Dellivery support team",
           "hi": "Dellivery सहायता टीम", "ta": "Dellivery உதவிக் குழு"}


def render(key: str, language: str, **values) -> str:
    return TEXT[key][language].format(**values)
