"""The notice a person reads before consenting: section 5 of the Act and rule 3.

Wording exists in English, Hindi and Tamil. A native speaker and a lawyer should review it
before real use. The Act lets people choose English or any Eighth Schedule language.
"""

TEXT = {
    "en": {
        "name": "English", "title": "May we use your data to train an AI model?",
        "who": "{provider} asks for your consent. {consumer} will use it to: {purpose}.",
        "items": "The data we would use", "use": "What this makes possible",
        "how": "Your data stays with {provider}, without your name or contact details. The model "
               "builder receives only combined, blurred numbers.",
        "keep": "Your consent lasts until {until}. You can withdraw at any time, as easily as you "
                "give it: open your consent and press “Withdraw consent”. We then stop using your "
                "data. A sealed copy is kept for {days} days where the law requires it, then deleted.",
        "none": "You can say no. It does not change the care or service you get.",
        "rights": "You can see how your data was used, correct it, have it erased, name someone to "
                  "act for you, or raise a grievance on the same page. We answer within {answer} days.",
        "contact": "Questions: {contact}",
        "board": "If we do not resolve your grievance, you can complain to the Data Protection "
                 "Board of India: dpbi.gov.in",
        "form": {"adult": "I am 18 or older", "yes": "Give consent", "no": "No, I do not agree",
                 "agree": "I have read the notice and agree to this use of my data",
                 "limit": "How many training steps may use my record?", "most": "At most {n}",
                 "any": "No limit", "synthetic": "Also use it to make synthetic (invented) data",
                 "ends": "Your consent ends on {date}. If you do nothing, we stop using your data then."},
    },
    "hi": {
        "name": "हिन्दी", "title": "क्या हम AI मॉडल के प्रशिक्षण के लिए आपके डेटा का उपयोग कर सकते हैं?",
        "who": "{provider} आपकी सहमति माँगता है। {consumer} इसका उपयोग इसके लिए करेगा: {purpose}।",
        "items": "हम कौन-सा डेटा उपयोग करेंगे", "use": "इससे क्या संभव होगा",
        "how": "आपका डेटा {provider} के पास ही रहता है, आपके नाम या संपर्क विवरण के बिना। मॉडल बनाने "
               "वाले को केवल मिले-जुले, धुंधले आँकड़े मिलते हैं।",
        "keep": "आपकी सहमति {until} तक मान्य है। आप इसे कभी भी उतनी ही आसानी से वापस ले सकते हैं जितनी आसानी "
                "से दी थी: अपनी सहमति खोलें और “सहमति वापस लें” दबाएँ। इसके बाद हम आपके डेटा का उपयोग बंद कर "
                "देते हैं। जहाँ कानून की माँग हो, एक सीलबंद प्रति {days} दिन रखी जाती है, फिर हटा दी जाती है।",
        "none": "आप मना कर सकते हैं। इससे आपके इलाज या सेवा पर कोई असर नहीं पड़ेगा।",
        "rights": "उसी पृष्ठ पर आप देख सकते हैं कि आपके डेटा का उपयोग कैसे हुआ, उसे सुधरवा या मिटवा सकते हैं, "
                  "अपनी ओर से काम करने के लिए किसी को नामित कर सकते हैं या शिकायत कर सकते हैं। हम {answer} दिनों में उत्तर देते हैं।",
        "contact": "प्रश्न: {contact}",
        "board": "यदि हम आपकी शिकायत हल न करें, तो आप भारतीय डेटा संरक्षण बोर्ड से शिकायत कर सकते हैं: dpbi.gov.in",
        "form": {"adult": "मेरी आयु 18 वर्ष या अधिक है", "yes": "सहमति दें", "no": "नहीं, मैं सहमत नहीं हूँ",
                 "agree": "मैंने सूचना पढ़ ली है और अपने डेटा के इस उपयोग से सहमत हूँ",
                 "limit": "मेरे रिकॉर्ड का उपयोग कितने प्रशिक्षण चरणों में हो सकता है?", "most": "अधिकतम {n}",
                 "any": "कोई सीमा नहीं", "synthetic": "इससे कृत्रिम (बनावटी) डेटा भी बनाया जा सकता है",
                 "ends": "आपकी सहमति {date} को समाप्त हो रही है। यदि आप कुछ नहीं करते, तो हम तब आपके डेटा का उपयोग "
                         "बंद कर देंगे।"},
    },
    "ta": {
        "name": "தமிழ்", "title": "AI மாதிரியைப் பயிற்றுவிக்க உங்கள் தரவைப் பயன்படுத்தலாமா?",
        "who": "{provider} உங்கள் ஒப்புதலைக் கேட்கிறது. {consumer} இதை இதற்காகப் பயன்படுத்தும்: {purpose}.",
        "items": "நாங்கள் பயன்படுத்தும் தரவு", "use": "இதனால் என்ன சாத்தியமாகும்",
        "how": "உங்கள் பெயரும் தொடர்பு விவரங்களும் இல்லாமல், உங்கள் தரவு {provider} இடமே இருக்கும். மாதிரியை "
               "உருவாக்குபவருக்கு ஒன்றுசேர்க்கப்பட்ட, மங்கலாக்கப்பட்ட எண்கள் மட்டுமே கிடைக்கும்.",
        "keep": "உங்கள் ஒப்புதல் {until} வரை செல்லும். கொடுத்த அளவுக்கே எளிதாக எப்போது வேண்டுமானாலும் திரும்பப் "
                "பெறலாம்: உங்கள் ஒப்புதலைத் திறந்து “ஒப்புதலைத் திரும்பப் பெறு” அழுத்தவும். அதன் பின் உங்கள் தரவைப் "
                "பயன்படுத்துவதை நிறுத்துவோம். சட்டம் கோரும் இடத்தில் மூடி முத்திரையிட்ட நகல் {days} நாட்கள் "
                "வைக்கப்பட்டு, பின் நீக்கப்படும்.",
        "none": "நீங்கள் மறுக்கலாம். உங்கள் சிகிச்சையோ சேவையோ இதனால் மாறாது.",
        "rights": "அதே பக்கத்தில் உங்கள் தரவு எப்படிப் பயன்படுத்தப்பட்டது என்று பார்க்கலாம், திருத்தலாம், நீக்கக் "
                  "கேட்கலாம், உங்களுக்காகச் செயல்பட ஒருவரை நியமிக்கலாம் அல்லது புகார் அளிக்கலாம். {answer} "
                  "நாட்களுக்குள் பதிலளிப்போம்.",
        "contact": "கேள்விகள்: {contact}",
        "board": "உங்கள் புகாரை நாங்கள் தீர்க்காவிட்டால், இந்தியத் தரவுப் பாதுகாப்பு வாரியத்திடம் முறையிடலாம்: "
                 "dpbi.gov.in",
        "form": {"adult": "எனக்கு 18 வயது அல்லது அதற்கு மேல்", "yes": "ஒப்புதல் அளிக்கிறேன்",
                 "no": "இல்லை, நான் ஒப்புக்கொள்ளவில்லை",
                 "agree": "அறிவிப்பைப் படித்தேன், என் தரவை இவ்வாறு பயன்படுத்த ஒப்புக்கொள்கிறேன்",
                 "limit": "எத்தனை பயிற்சிப் படிகள் என் பதிவைப் பயன்படுத்தலாம்?", "most": "அதிகபட்சம் {n}",
                 "any": "வரம்பு இல்லை", "synthetic": "செயற்கைத் தரவு உருவாக்கவும் இதைப் பயன்படுத்தலாம்",
                 "ends": "உங்கள் ஒப்புதல் {date} அன்று முடிகிறது. நீங்கள் எதுவும் செய்யாவிட்டால், அப்போது உங்கள் "
                         "தரவைப் பயன்படுத்துவதை நிறுத்துவோம்."},
    },
}
ORDER = ("who", "how", "keep", "none", "rights", "contact", "board")


def build_notice(spec, contract, provider, language, until):
    """A complete notice as plain data. Its hash goes into the consent."""
    text = TEXT[language]
    facts = {
        "provider": provider, "consumer": contract["consumer"]["id"],
        "purpose": spec["purposeText"][language], "until": until,
        "days": contract["retention"]["days"], "answer": contract["rights"]["answerWithinDays"],
        "contact": contract["rights"]["contact"]}
    return {
        "id": f"{contract['id']}/{provider}/{language}", "language": language,
        "title": text["title"], **{k: text[k].format(**facts) for k in ORDER},
        "itemsTitle": text["items"], "items": spec["fieldText"][language],
        "useTitle": text["use"], "use": spec["useText"][language]}
