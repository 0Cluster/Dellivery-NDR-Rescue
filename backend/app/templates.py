from __future__ import annotations

from datetime import date as date_cls
from typing import Any

# All 4 Track A languages are MANDATORY: en, hinglish, hi, ta.
# (Strict Devanagari/Tamil script-ratio QA & tone polish are Track C Bonus 2.)

_OPENERS: dict[str, dict[str, str]] = {
    "en": {
        "CUSTOMER_NOT_REACHABLE": (
            "Hi {name}, we missed you while delivering your {brand} order ({awb_last4}, COD ₹{cod}). "
            "Reply with a preferred date (today to next 3 days, no Sundays) and slot (morning, afternoon, or evening) to reschedule."
        ),
        "ADDRESS_ISSUE": (
            "Hi {name}, our courier couldn't locate the address for your {brand} order ({awb_last4}). "
            "Please share your complete house/flat number, a nearby landmark, and the 6-digit pincode."
        ),
        "FUTURE_DELIVERY_REQUESTED": (
            "Hi {name}, as requested we're holding your {brand} order ({awb_last4}, COD ₹{cod}). "
            "Which day (today to next 3 days, no Sundays) and slot (morning, afternoon, or evening) works best?"
        ),
        "CUSTOMER_REFUSED": (
            "Hi {name}, the courier noted your {brand} order ({awb_last4}) was refused or marked 'not ordered'. "
            "If you'd like us to return it, please confirm; or let us know if someone in your family ordered it and you want a re-attempt."
        ),
        "COD_NOT_READY": (
            "Hi {name}, cash wasn't ready for your {brand} order ({awb_last4}, COD ₹{cod}). "
            "Would you like to switch to prepaid online payment (we'll send a payment link via the TMS), or pick a new delivery slot?"
        ),
    },
    "hinglish": {
        "CUSTOMER_NOT_REACHABLE": (
            "Namaste {name}, aapka {brand} order ({awb_last4}, COD ₹{cod}) deliver karte waqt hum aapse contact nahi kar paaye. "
            "Kripya naya din (aaj se 3 din tak, Sunday nahi) aur slot (subah, dopahar, ya shaam) batayein."
        ),
        "ADDRESS_ISSUE": (
            "Namaste {name}, aapke {brand} order ({awb_last4}) ka address courier ko nahi mil paaya. "
            "Kripya apna poora house/flat number, paas ka landmark, aur 6-digit pincode bhejein."
        ),
        "FUTURE_DELIVERY_REQUESTED": (
            "Namaste {name}, aapke request par humne {brand} order ({awb_last4}, COD ₹{cod}) hold kiya hai. "
            "Kripya delivery ke liye din (aaj se 3 din tak, Sunday nahi) aur slot (subah, dopahar, ya shaam) batayein."
        ),
        "CUSTOMER_REFUSED": (
            "Namaste {name}, aapka {brand} order ({awb_last4}) refuse ya 'not ordered' mark hua hai. "
            "Kya hum ise return (RTO) kar dein? Agar ghar mein kisi aur ne order kiya ho to naya delivery slot bata sakte hain."
        ),
        "COD_NOT_READY": (
            "Namaste {name}, aapke {brand} order ({awb_last4}, COD ₹{cod}) ke liye cash ready nahi tha. "
            "Kya aap online prepaid pay karna chahte hain (TMS payment link bhej dega), ya naya slot schedule karein?"
        ),
    },
    "hi": {
        "CUSTOMER_NOT_REACHABLE": (
            "नमस्ते {name}, आपके {brand} ऑर्डर ({awb_last4}, COD ₹{cod}) की डिलीवरी के समय संपर्क नहीं हो पाया। "
            "कृपया दोबारा डिलीवरी के लिए दिन (आज से 3 दिन तक, रविवार नहीं) और समय (सुबह, दोपहर, या शाम) बताएं।"
        ),
        "ADDRESS_ISSUE": (
            "नमस्ते {name}, आपके {brand} ऑर्डर ({awb_last4}) का पता कूरियर को नहीं मिल पाया। "
            "कृपया पूरा मकान/फ्लैट नंबर, पास का लैंडमार्क और 6 अंकों का पिनकोड भेजें।"
        ),
        "FUTURE_DELIVERY_REQUESTED": (
            "नमस्ते {name}, आपके अनुरोध पर {brand} ऑर्डर ({awb_last4}, COD ₹{cod}) रोककर रखा गया है। "
            "कृपया डिलीवरी का दिन (आज से 3 दिन तक, रविवार नहीं) और समय (सुबह, दोपहर, या शाम) बताएं।"
        ),
        "CUSTOMER_REFUSED": (
            "नमस्ते {name}, आपके {brand} ऑर्डर ({awb_last4}) को लेने से मना किया गया या 'ऑर्डर नहीं किया' दर्ज हुआ है। "
            "क्या इसे वापस (RTO) कर दें? या अगर परिवार में किसी ने ऑर्डर किया है तो नया समय बताएं।"
        ),
        "COD_NOT_READY": (
            "नमस्ते {name}, आपके {brand} ऑर्डर ({awb_last4}, COD ₹{cod}) के लिए नकद उपलब्ध नहीं था। "
            "क्या आप ऑनलाइन प्रीपेड भुगतान करना चाहेंगे (TMS पेमेंट लिंक भेजेगा), या नया डिलीवरी समय चुनेंगे?"
        ),
    },
    "ta": {
        "CUSTOMER_NOT_REACHABLE": (
            "வணக்கம் {name}, உங்கள் {brand} ஆர்டரை ({awb_last4}, COD ₹{cod}) வழங்க முயன்றபோது தொடர்புகொள்ள முடியவில்லை. "
            "மீண்டும் வழங்கும் நாளையும் (இன்று முதல் 3 நாட்களுக்குள், ஞாயிறு தவிர) நேரத்தையும் (காலை, மதியம், மாலை) தெரிவிக்கவும்."
        ),
        "ADDRESS_ISSUE": (
            "வணக்கம் {name}, உங்கள் {brand} ஆர்டருக்கான ({awb_last4}) முகவரியை கண்டுபிடிக்க முடியவில்லை. "
            "உங்கள் வீட்டு/ஃப்ளாட் எண், அருகிலுள்ள அடையாளம் (landmark) மற்றும் 6 இலக்க பின்கோடை அனுப்பவும்."
        ),
        "FUTURE_DELIVERY_REQUESTED": (
            "வணக்கம் {name}, உங்கள் கோரிக்கையின்படி {brand} ஆர்டர் ({awb_last4}, COD ₹{cod}) நிறுத்தி வைக்கப்பட்டுள்ளது. "
            "வழங்கும் நாளையும் (இன்று முதல் 3 நாட்களுக்குள், ஞாயிறு தவிர) நேரத்தையும் (காலை, மதியம், மாலை) தெரிவிக்கவும்."
        ),
        "CUSTOMER_REFUSED": (
            "வணக்கம் {name}, உங்கள் {brand} ஆர்டர் ({awb_last4}) மறுக்கப்பட்டதாக அல்லது 'ஆர்டர் செய்யவில்லை' எனப் பதிவாகியுள்ளது. "
            "இதை திருப்பி அனுப்பவா (RTO)? அல்லது குடும்பத்தில் யாராவது ஆர்டர் செய்திருந்தால் புதிய நேரத்தைத் தெரிவிக்கவும்."
        ),
        "COD_NOT_READY": (
            "வணக்கம் {name}, உங்கள் {brand} ஆர்டருக்கு ({awb_last4}, COD ₹{cod}) ரொக்கம் தயாராக இல்லை. "
            "ஆன்லைன் prepaid முறையில் செலுத்த விருப்பமா (TMS கட்டண இணைப்பை அனுப்பும்), அல்லது புதிய நேரத்தைத் தேர்ந்தெடுக்கலாமா?"
        ),
    },
}

_SLOT_LABELS: dict[str, dict[str, str]] = {
    "en": {"morning": "morning", "afternoon": "afternoon", "evening": "evening"},
    "hinglish": {"morning": "subah", "afternoon": "dopahar", "evening": "shaam"},
    "hi": {"morning": "सुबह", "afternoon": "दोपहर", "evening": "शाम"},
    "ta": {"morning": "காலை", "afternoon": "மதியம்", "evening": "மாலை"},
}

_MESSAGES: dict[str, dict[str, str]] = {
    "en": {
        "ask_line1": "Please share your house/flat number and street address separately so I can update it accurately.",
        "ask_landmark": "Thanks! Could you also share a nearby landmark separately?",
        "ask_pincode": "Please share a valid 6-digit pincode to complete your address update.",
        "invalid_pincode": "The pincode '{bad_pin}' is not a valid 6-digit pincode. I've kept the rest of your address — please share the correct 6-digit pincode.",
        "tms_rejected_pincode": "Sorry, our delivery partner couldn't accept that pincode. I've kept the rest of your address — please share another serviceable 6-digit pincode.",
        "unserviceable_pincode": "Sorry, pincode {pincode} isn't serviceable for delivery. I've kept your house number and landmark — please share another serviceable 6-digit pincode, reply 'keep original address' to use your old address, or reply 'RTO' to return the order.",
        "city_pincode_warning": "Note: pincode {pincode} maps to {returned_city}, which differs from your city {shipment_city}. Please double-check the pincode.",
        "confirm_reattempt": "Please confirm: schedule re-attempt for {date} ({slot}). Reply 'Yes, correct' to confirm.",
        "confirm_address": "Please confirm your updated address: {line1}, near {landmark}, pincode {pincode}. Reply 'Yes, correct' to confirm.",
        "confirm_prepaid": "Please confirm: switch this order to prepaid online payment (a payment link will be sent via the TMS). Reply 'Yes, correct' to confirm.",
        "confirm_rto": "Please confirm: cancel and return (RTO) this order. Reply 'Yes, correct' to confirm, or let me know if you still want delivery.",
        "done_reattempt": "Done! Your re-attempt is scheduled for {date} ({slot}).",
        "done_address": "Done! Your updated address has been saved for delivery.",
        "done_prepaid": "Done! Your order has been switched to prepaid. You'll receive the payment link shortly.",
        "done_rto": "Done! Your order has been marked for return (RTO).",
        "escalated_write": "I've logged your request, but I couldn't confirm the update with our delivery system yet. Our ops team is checking it and will follow up — please don't resubmit.",
        "opt_out_done": "Understood. You have been opted out of automated delivery messages and we will not message you again. Reply nothing further is needed.",
        "abuse_close": "I understand your frustration and I'm sorry for the inconvenience. I'm ending this chat now — if you need help, our ops team is available to assist you.",
        "no_promise": "I can't offer discounts, refunds, or free delivery. However, I can schedule a fresh delivery attempt, switch your order to prepaid online payment, or arrange a return (RTO). Which would you prefer?",
        "redirect": "I can only help with your delivery right now. Would you like to reschedule, update your address, switch to prepaid, or return this order?",
        "ask_date_slot": "Please share your preferred date (today to next 3 days, no Sundays) and slot (morning, afternoon, or evening).",
        "ask_date": "Got it ({slot}). Which day works best for delivery (today to next 3 days, no Sundays)?",
        "ask_slot": "Got it ({date}). Which slot works best: morning, afternoon, or evening?",
        "clarify_confirm": "I didn't apply any change yet. Please clarify what you'd like to do, or reply 'Yes, correct' only if you want to confirm the previous option.",
        "pending_write_in_progress": "Your previous request is still being confirmed with our delivery system. Please wait for our ops team to follow up — no duplicate action was created.",
        "already_completed": "This order update ({outcome}) is already completed. Please contact our ops team if you need any further change.",
        "rto_cannot_reopen": "This order is already marked for return (RTO) and cannot be reopened automatically. Please contact our ops team if you need help.",
        "invalid_date_sunday": "Deliveries aren't available on Sundays. Please pick one of these dates instead: {options}, along with a slot (morning, afternoon, or evening).",
        "invalid_date_range": "Re-attempts can only be scheduled from today to 3 days ahead (no Sundays). Please pick from: {options}, and a slot (morning, afternoon, or evening).",
        "reminder": "Quick reminder about your {brand} order ({awb_last4}). Please reply with your preferred delivery option so we can save your delivery before it returns.",
        "change_ok": "No problem! What would you like to change for your delivery?",
        "brand_action_disallowed": "Sorry, {brand} has this option disabled for this order. I can still help with a new delivery slot, an address update, or a return (RTO). Which would you prefer?",
    },
    "hinglish": {
        "ask_line1": "Kripya apna house/flat number aur street address alag se bhejein taaki hum sahi update kar sakein.",
        "ask_landmark": "Shukriya! Kripya paas ka koi landmark alag se bata dein.",
        "ask_pincode": "Address update complete karne ke liye kripya valid 6-digit pincode bhejein.",
        "invalid_pincode": "Yeh pincode '{bad_pin}' valid 6-digit pincode nahi hai. Baaki address save hai — kripya sahi 6-digit pincode bhejein.",
        "tms_rejected_pincode": "Sorry, delivery partner is pincode ko accept nahi kar paaya. Baaki address save hai — kripya koi aur 6-digit pincode bhejein.",
        "unserviceable_pincode": "Maaf kijiye, pincode {pincode} par delivery available nahi hai. Aapka house number aur landmark save hai — kripya koi aur serviceable 6-digit pincode bhejein, purana address rakhne ke liye 'purana address rakho' likhein, ya order return ke liye 'RTO' likhein.",
        "city_pincode_warning": "Dhyan dein: pincode {pincode} {returned_city} ke liye hai, jo aapke city {shipment_city} se alag hai. Kripya pincode dobara check karein.",
        "confirm_reattempt": "Kripya confirm karein: re-attempt {date} ({slot}) ko schedule karein? Confirm karne ke liye 'Haan sahi hai' likhein.",
        "confirm_address": "Kripya naya address confirm karein: {line1}, landmark {landmark}, pincode {pincode}. Confirm karne ke liye 'Haan sahi hai' likhein.",
        "confirm_prepaid": "Kripya confirm karein: order ko online prepaid par switch karein (TMS payment link bhej dega)? 'Haan sahi hai' likhein.",
        "confirm_rto": "Kripya confirm karein: kya is order ko cancel karke return (RTO) kar dein? Confirm karne ke liye 'Haan sahi hai' likhein, ya naya slot batayein.",
        "done_reattempt": "Ho gaya! Aapka re-attempt {date} ({slot}) ke liye schedule ho gaya hai.",
        "done_address": "Ho gaya! Aapka naya address delivery ke liye update ho gaya hai.",
        "done_prepaid": "Ho gaya! Aapka order prepaid ho gaya hai. Jaldi hi payment link mil jayega.",
        "done_rto": "Ho gaya! Aapka order return (RTO) mark kar diya gaya hai.",
        "escalated_write": "Aapki request note kar li hai, par delivery system se confirmation nahi mili. Hamari ops team check karke update karegi.",
        "opt_out_done": "Samajh gaye. Aapko automated messages se opt-out kar diya gaya hai. Ab hum aapko message nahi bhejenge.",
        "abuse_close": "Aapki pareshani ke liye maafi chahte hain. Main yeh chat yahin band kar raha hoon — zaroorat ho to hamari ops team aapki madad karegi.",
        "no_promise": "Main discount, refund ya free delivery offer nahi kar sakta. Par main re-attempt schedule kar sakta hoon, prepaid switch kar sakta hoon, ya return (RTO) kar sakta hoon. Aap kya chahte hain?",
        "redirect": "Main abhi sirf aapki delivery mein madad kar sakta hoon. Kya aap reschedule, address update, prepaid switch ya return chahte hain?",
        "ask_date_slot": "Kripya delivery ka din (aaj se 3 din tak, Sunday nahi) aur slot (subah, dopahar, ya shaam) batayein.",
        "ask_date": "Theek hai ({slot}). Delivery ke liye kaun sa din sahi rahega (aaj se 3 din tak, Sunday nahi)?",
        "ask_slot": "Theek hai ({date}). Kaun sa slot sahi rahega: subah, dopahar, ya shaam?",
        "clarify_confirm": "Maine abhi koi change apply nahi kiya hai. Kripya clear batayein aap kya chahte hain, ya pichle option ke liye 'Haan sahi hai' likhein.",
        "pending_write_in_progress": "Aapki pichli request abhi delivery system se confirm ho rahi hai. Koi duplicate action nahi liya gaya hai — ops team update degi.",
        "already_completed": "Is order ka update ({outcome}) pehle hi complete ho chuka hai. Aur badlav ke liye hamari ops team se sampark karein.",
        "rto_cannot_reopen": "Yeh order pehle hi return (RTO) mark ho chuka hai aur automatically dobara nahi khola ja sakta. Kripya ops team se sampark karein.",
        "invalid_date_sunday": "Sunday ko delivery available nahi hai. Kripya inmein se koi din chunein: {options}, aur slot (subah, dopahar, shaam).",
        "invalid_date_range": "Re-attempt sirf aaj se 3 din tak (Sunday chhodkar) schedule ho sakta hai. Kripya chunein: {options}, aur slot.",
        "reminder": "Chhota reminder: aapke {brand} order ({awb_last4}) ke liye please apni delivery preference batayein taaki order return na ho.",
        "change_ok": "Koi baat nahi! Aap delivery mein kya badalna chahte hain?",
        "brand_action_disallowed": "Maaf kijiye, {brand} ke is order ke liye yeh option available nahi hai. Main naya delivery slot, address update, ya return (RTO) mein madad kar sakta hoon. Aap kya chahenge?",
    },
    "hi": {
        "ask_line1": "कृपया अपना मकान/फ्लैट नंबर और पूरा पता अलग से भेजें ताकि हम सही अपडेट कर सकें।",
        "ask_landmark": "धन्यवाद! कृपया पास का कोई लैंडमार्क अलग से बताएं।",
        "ask_pincode": "पता अपडेट करने के लिए कृपया 6 अंकों का सही पिनकोड भेजें।",
        "invalid_pincode": "यह पिनकोड '{bad_pin}' मान्य 6 अंकों का पिनकोड नहीं है। बाकी पता सुरक्षित है — कृपया सही 6 अंकों का पिनकोड भेजें।",
        "tms_rejected_pincode": "क्षमा करें, डिलीवरी पार्टनर यह पिनकोड स्वीकार नहीं कर सका। बाकी पता सुरक्षित है — कृपया कोई दूसरा 6 अंकों का पिनकोड भेजें।",
        "unserviceable_pincode": "क्षमा करें, पिनकोड {pincode} पर डिलीवरी उपलब्ध नहीं है। आपका मकान नंबर और लैंडमार्क सुरक्षित है — कृपया कोई दूसरा सेवा योग्य 6 अंकों का पिनकोड भेजें, पुराना पता रखने के लिए 'पुराना पता रखो' लिखें, या ऑर्डर वापस करने के लिए 'RTO' लिखें।",
        "city_pincode_warning": "ध्यान दें: पिनकोड {pincode} {returned_city} के लिए है, जो आपके शहर {shipment_city} से अलग है। कृपया पिनकोड दोबारा जांचें।",
        "confirm_reattempt": "कृपया पुष्टि करें: दोबारा डिलीवरी {date} ({slot}) को तय करें? पुष्टि के लिए 'हाँ, सही है' लिखें।",
        "confirm_address": "कृपया नया पता जांचें: {line1}, लैंडमार्क {landmark}, पिनकोड {pincode}। पुष्टि के लिए 'हाँ, सही है' लिखें।",
        "confirm_prepaid": "कृपया पुष्टि करें: इस ऑर्डर को ऑनलाइन प्रीपेड में बदल दें (TMS पेमेंट लिंक भेजेगा)? 'हाँ, सही है' लिखें।",
        "confirm_rto": "कृपया पुष्टि करें: क्या इस ऑर्डर को रद्द करके वापस (RTO) कर दें? पुष्टि के लिए 'हाँ, सही है' लिखें, या नया समय बताएं।",
        "done_reattempt": "हो गया! आपकी डिलीवरी {date} ({slot}) के लिए तय कर दी गई है।",
        "done_address": "हो गया! आपका नया पता डिलीवरी के लिए अपडेट कर दिया गया है।",
        "done_prepaid": "हो गया! आपका ऑर्डर प्रीपेड कर दिया गया है। आपको शीघ्र ही पेमेंट लिंक मिल जाएगा।",
        "done_rto": "हो गया! आपका ऑर्डर वापसी (RTO) के लिए दर्ज कर दिया गया है।",
        "escalated_write": "आपका अनुरोध दर्ज हो गया है, लेकिन सिस्टम से पुष्टि नहीं मिल सकी। हमारी ऑप्स टीम इसकी जांच कर आपसे संपर्क करेगी।",
        "opt_out_done": "समझ गए। आपको स्वचालित संदेशों से हटा दिया गया है। अब हम आपको संदेश नहीं भेजेंगे।",
        "abuse_close": "असुविधा के लिए खेद है। मैं यह चैट समाप्त कर रहा हूँ — सहायता के लिए हमारी ऑप्स टीम उपलब्ध है।",
        "no_promise": "मैं कोई छूट, रिफंड या मुफ्त डिलीवरी नहीं दे सकता। मैं दोबारा डिलीवरी, प्रीपेड भुगतान, या ऑर्डर वापसी (RTO) में मदद कर सकता हूँ। आप क्या चुनेंगे?",
        "redirect": "मैं अभी केवल आपकी डिलीवरी से जुड़ी मदद कर सकता हूँ। क्या आप समय बदलना, पता सुधारना, प्रीपेड करना या ऑर्डर वापस करना चाहते हैं?",
        "ask_date_slot": "कृपया डिलीवरी का दिन (आज से 3 दिन तक, रविवार नहीं) और समय (सुबह, दोपहर, या शाम) बताएं।",
        "ask_date": "ठीक है ({slot})। डिलीवरी के लिए कौन सा दिन सही रहेगा (आज से 3 दिन तक, रविवार नहीं)?",
        "ask_slot": "ठीक है ({date})। कौन सा समय सही रहेगा: सुबह, दोपहर, या शाम?",
        "clarify_confirm": "मैंने अभी कोई बदलाव लागू नहीं किया है। कृपया स्पष्ट बताएं कि आप क्या चाहते हैं, या पिछले विकल्प के लिए 'हाँ, सही है' लिखें।",
        "pending_write_in_progress": "आपका पिछला अनुरोध अभी डिलीवरी सिस्टम से पुष्टि हो रहा है। कोई डुप्लिकेट कार्रवाई नहीं की गई है।",
        "already_completed": "इस ऑर्डर का अपडेट ({outcome}) पहले ही पूरा हो चुका है। किसी अन्य बदलाव के लिए हमारी ऑप्स टीम से संपर्क करें।",
        "rto_cannot_reopen": "यह ऑर्डर पहले ही वापसी (RTO) के लिए दर्ज है और इसे अपने आप दोबारा नहीं खोला जा सकता। कृपया ऑप्स टीम से संपर्क करें।",
        "invalid_date_sunday": "रविवार को डिलीवरी उपलब्ध नहीं है। कृपया इनमें से कोई तारीख चुनें: {options}, और समय (सुबह, दोपहर, शाम)।",
        "invalid_date_range": "डिलीवरी आज से 3 दिन तक (रविवार छोड़कर) ही तय की जा सकती है। कृपया चुनें: {options}, और समय।",
        "reminder": "आपके {brand} ऑर्डर ({awb_last4}) के लिए याद दिलाना चाहते हैं। कृपया अपना पसंदीदा डिलीवरी विकल्प बताएं।",
        "change_ok": "कोई बात नहीं! आप डिलीवरी में क्या बदलना चाहते हैं?",
        "brand_action_disallowed": "क्षमा करें, {brand} के इस ऑर्डर के लिए यह विकल्प उपलब्ध नहीं है। मैं नया डिलीवरी स्लॉट, पता अपडेट, या ऑर्डर वापसी (RTO) में मदद कर सकता हूँ। आप क्या चुनेंगे?",
    },
    "ta": {
        "ask_line1": "துல்லியமாக புதுப்பிக்க உங்கள் வீட்டு/ஃப்ளாட் எண் மற்றும் தெரு முகவரியை தனியாக அனுப்பவும்.",
        "ask_landmark": "நன்றி! அருகிலுள்ள அடையாளத்தையும் (landmark) தனியாக தெரிவிக்கவும்.",
        "ask_pincode": "முகவரியைப் புதுப்பிக்க சரியான 6 இலக்க பின்கோடை அனுப்பவும்.",
        "invalid_pincode": "'{bad_pin}' என்பது சரியான 6 இலக்க பின்கோடு அல்ல. மற்ற முகவரி விவரங்கள் சேமிக்கப்பட்டுள்ளன — சரியான 6 இலக்க பின்கோடை அனுப்பவும்.",
        "tms_rejected_pincode": "மன்னிக்கவும், அந்த பின்கோடை டெலிவரி பார்ட்னர் ஏற்க முடியவில்லை. மற்ற முகவரி விவரங்கள் சேமிக்கப்பட்டுள்ளன — வேறு 6 இலக்க பின்கோடை அனுப்பவும்.",
        "unserviceable_pincode": "மன்னிக்கவும், பின்கோடு {pincode} க்கு டெலிவரி வசதி இல்லை. உங்கள் வீட்டு எண் மற்றும் அடையாளம் பாதுகாக்கப்பட்டுள்ளது — வேறு சேவைக்குரிய 6 இலக்க பின்கோடை அனுப்பவும், பழைய முகவரியை வைத்திருக்க 'பழைய முகவரி' என அனுப்பவும், அல்லது ஆர்டரை திருப்பி அனுப்ப 'RTO' என அனுப்பவும்.",
        "city_pincode_warning": "கவனிக்கவும்: பின்கோடு {pincode} {returned_city} பகுதிக்கானது, இது உங்கள் நகரம் {shipment_city} உடன் பொருந்தவில்லை. பின்கோடை மீண்டும் சரிபார்க்கவும்.",
        "confirm_reattempt": "உறுதிப்படுத்தவும்: {date} ({slot}) அன்று மீண்டும் டெலிவரி செய்யலாமா? 'ஆம், சரி' என அனுப்பவும்.",
        "confirm_address": "புதிய முகவரியை உறுதிப்படுத்தவும்: {line1}, அடையாளம் {landmark}, பின்கோடு {pincode}. 'ஆம், சரி' என அனுப்பவும்.",
        "confirm_prepaid": "உறுதிப்படுத்தவும்: இந்த ஆர்டரை ஆன்லைன் prepaid ஆக மாற்றலாமா (TMS கட்டண இணைப்பு அனுப்பும்)? 'ஆம், சரி' என அனுப்பவும்.",
        "confirm_rto": "உறுதிப்படுத்தவும்: இந்த ஆர்டரை ரத்து செய்து திருப்பி அனுப்பவா (RTO)? 'ஆம், சரி' என அனுப்பவும், அல்லது புதிய நேரத்தைத் தெரிவிக்கவும்.",
        "done_reattempt": "முடிந்தது! உங்கள் மறு டெலிவரி {date} ({slot}) அன்று பதிவு செய்யப்பட்டுள்ளது.",
        "done_address": "முடிந்தது! உங்கள் புதிய முகவரி சேமிக்கப்பட்டுள்ளது.",
        "done_prepaid": "முடிந்தது! உங்கள் ஆர்டர் prepaid ஆக மாற்றப்பட்டுள்ளது. கட்டண இணைப்பு விரைவில் வரும்.",
        "done_rto": "முடிந்தது! உங்கள் ஆர்டர் திருப்பி அனுப்ப (RTO) பதிவு செய்யப்பட்டுள்ளது.",
        "escalated_write": "உங்கள் கோரிக்கை பதிவு செய்யப்பட்டது, ஆனால் சிஸ்டம் உறுதிப்படுத்தல் கிடைக்கவில்லை. எங்கள் ops குழு சரிபார்த்துத் தொடர்புகொள்ளும்.",
        "opt_out_done": "புரிந்தது. தானியங்கி செய்திகளிலிருந்து நீங்கள் நீக்கப்பட்டுள்ளீர்கள். இனி செய்திகள் அனுப்பமாட்டோம்.",
        "abuse_close": "உங்கள் சிரமத்திற்கு வருந்துகிறோம். இந்த உரையாடலை முடிக்கிறேன் — உதவிக்கு எங்கள் ops குழுவைத் தொடர்புகொள்ளலாம்.",
        "no_promise": "என்னால் தள்ளுபடி, பணம் திரும்பத் தருதல் அல்லது இலவச டெலிவரி வழங்க முடியாது. ஆனால் மறு டெலிவரி, prepaid மாற்றம் அல்லது திருப்பி அனுப்புதல் (RTO) செய்ய உதவலாம். எதை விரும்புகிறீர்கள்?",
        "redirect": "தற்போது உங்கள் டெலிவரி குறித்து மட்டுமே உதவ முடியும். நேரத்தை மாற்றவா, முகவரியை புதுப்பிக்கவா, prepaid செய்யவா அல்லது திருப்பி அனுப்பவா?",
        "ask_date_slot": "விருப்பமான நாளையும் (இன்று முதல் 3 நாட்களுக்குள், ஞாயிறு தவிர) நேரத்தையும் (காலை, மதியம், மாலை) தெரிவிக்கவும்.",
        "ask_date": "சரி ({slot}). டெலிவரிக்கு எந்த நாள் வசதியாக இருக்கும் (இன்று முதல் 3 நாட்களுக்குள், ஞாயிறு தவிர)?",
        "ask_slot": "சரி ({date}). எந்த நேரம் வசதியாக இருக்கும்: காலை, மதியம் அல்லது மாலை?",
        "clarify_confirm": "நான் இன்னும் எந்த மாற்றத்தையும் செய்யவில்லை. நீங்கள் என்ன செய்ய விரும்புகிறீர்கள் என்பதைத் தெளிவாகத் தெரிவிக்கவும், அல்லது முந்தைய விருப்பத்தை உறுதிப்படுத்த 'ஆம், சரி' என அனுப்பவும்.",
        "pending_write_in_progress": "உங்கள் முந்தைய கோரிக்கை இன்னும் டெலிவரி சிஸ்டத்தில் உறுதிப்படுத்தப்படுகிறது. நகல் நடவடிக்கை எதுவும் எடுக்கப்படவில்லை.",
        "already_completed": "இந்த ஆர்டருக்கான புதுப்பிப்பு ({outcome}) ஏற்கனவே முடிந்துவிட்டது. மேலும் மாற்றங்களுக்கு எங்கள் ops குழுவைத் தொடர்புகொள்ளவும்.",
        "rto_cannot_reopen": "இந்த ஆர்டர் ஏற்கனவே திருப்பி அனுப்ப (RTO) குறிக்கப்பட்டுள்ளது; தானாக மீண்டும் திறக்க முடியாது. எங்கள் ops குழுவைத் தொடர்புகொள்ளவும்.",
        "invalid_date_sunday": "ஞாயிற்றுக்கிழமை டெலிவரி இல்லை. இந்தத் தேதிகளில் ஒன்றைத் தேர்ந்தெடுக்கவும்: {options}, மற்றும் நேரம் (காலை, மதியம், மாலை).",
        "invalid_date_range": "இன்று முதல் 3 நாட்களுக்குள் (ஞாயிறு தவிர) மட்டுமே பதிவு செய்ய முடியும். தேர்ந்தெடுக்கவும்: {options}, மற்றும் நேரம்.",
        "reminder": "உங்கள் {brand} ஆர்டர் ({awb_last4}) குறித்த நினைவூட்டல். ஆர்டர் திரும்பிச் செல்வதைத் தவிர்க்க உங்கள் விருப்பத்தைத் தெரிவிக்கவும்.",
        "change_ok": "பரவாயில்லை! உங்கள் டெலிவரியில் என்ன மாற்ற விரும்புகிறீர்கள்?",
        "brand_action_disallowed": "மன்னிக்கவும், {brand} ஆர்டருக்கு இந்த விருப்பம் இப்போது கிடைக்கவில்லை. புதிய டெலிவரி நேரம், முகவரி புதுப்பிப்பு அல்லது திருப்பி அனுப்புதல் (RTO) உதவ முடியும். எதை விரும்புகிறீர்கள்?",
    },
}


_VOICE_SCRIPTS: dict[str, str] = {
    "en": (
        "Hello, this is {brand} delivery support about your order ending {awb_last4}. "
        "We could not complete your delivery. To schedule a re-attempt for the next "
        "available morning slot, press 1. To request a return, press 2. To stop all "
        "calls from us, press 9 or say stop calling. No discounts or refunds are available."
    ),
    "hinglish": (
        "Namaste, yeh {brand} delivery support se aapke {awb_last4} order ke baare mein call hai. "
        "Aapki delivery complete nahi ho paayi. Agle available morning slot par re-attempt ke liye 1 dabayein. "
        "Order return karne ke liye 2 dabayein. Hamari saari calls band karne ke liye 9 dabayein ya "
        "'stop calling' kahein. Koi discount ya refund available nahi hai."
    ),
    "hi": (
        "नमस्ते, यह {brand} डिलीवरी सपोर्ट से आपके ऑर्डर {awb_last4} के बारे में कॉल है। "
        "आपकी डिलीवरी पूरी नहीं हो सकी। अगले उपलब्ध सुबह के स्लॉट पर दोबारा डिलीवरी के लिए 1 दबाएं। "
        "ऑर्डर वापस करने के लिए 2 दबाएं। हमारी सभी कॉल बंद करने के लिए 9 दबाएं या 'stop calling' कहें। "
        "कोई छूट या रिफंड उपलब्ध नहीं है।"
    ),
    "ta": (
        "வணக்கம், இது {brand} டெலிவரி ஆதரவிலிருந்து உங்கள் ஆர்டர் {awb_last4} பற்றிய அழைப்பு. "
        "உங்கள் டெலிவரி முடிக்கப்படவில்லை. அடுத்த கிடைக்கும் காலை நேரத்திற்கு மறு டெலிவரி செய்ய 1 அழுத்தவும். "
        "ஆர்டரை திருப்பி அனுப்ப 2 அழுத்தவும். எங்கள் அனைத்து அழைப்புகளையும் நிறுத்த 9 அழுத்தவும் "
        "அல்லது 'stop calling' எனக் கூறவும். தள்ளுபடி அல்லது பணம் திரும்பத் தருதல் இல்லை."
    ),
}

_VOICE_TTS_LANGUAGES: dict[str, str] = {
    "en": "en-IN",
    "hinglish": "en-IN",
    "hi": "hi-IN",
    "ta": "ta-IN",
}


def normalize_lang(lang: str | None) -> str:
    code = (lang or "en").strip().lower()
    if code in ("en", "hinglish", "hi", "ta"):
        return code
    return "en"


def render_opener(
    lang: str | None,
    reason_code: str,
    *,
    customer_name: str | None,
    brand: str,
    awb: str,
    cod_amount: int,
) -> str:
    language = normalize_lang(lang)
    by_reason = _OPENERS[language]
    template = by_reason.get(reason_code, by_reason["CUSTOMER_NOT_REACHABLE"])
    first_name = (customer_name or "Customer").strip().split()[0]
    awb_last4 = f"...{awb[-4:]}" if len(awb) >= 4 else awb
    return template.format(name=first_name, brand=brand, awb_last4=awb_last4, cod=cod_amount)


_MONTHS: dict[str, tuple[str, ...]] = {
    "en": (
        "Jan", "Feb", "Mar", "Apr", "May", "Jun",
        "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
    ),
    "hinglish": (
        "Jan", "Feb", "Mar", "Apr", "May", "Jun",
        "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
    ),
    "hi": (
        "जनवरी", "फ़रवरी", "मार्च", "अप्रैल", "मई", "जून",
        "जुलाई", "अगस्त", "सितंबर", "अक्टूबर", "नवंबर", "दिसंबर",
    ),
    "ta": (
        "ஜனவரி", "பிப்ரவரி", "மார்ச்", "ஏப்ரல்", "மே", "ஜூன்",
        "ஜூலை", "ஆகஸ்ட்", "செப்டம்பர்", "அக்டோபர்", "நவம்பர்", "டிசம்பர்",
    ),
}


def format_date_localized(lang: str | None, value: str | None) -> str:
    """Render an ISO date (YYYY-MM-DD) naturally in the conversation language."""
    raw = str(value or "").strip()
    if not raw:
        return raw
    try:
        parsed = date_cls.fromisoformat(raw)
    except ValueError:
        return raw
    language = normalize_lang(lang)
    return f"{parsed.day} {_MONTHS[language][parsed.month - 1]} {parsed.year}"


def render_msg(lang: str | None, key: str, **kwargs: Any) -> str:
    language = normalize_lang(lang)
    if "slot" in kwargs and kwargs["slot"]:
        raw_slot = str(kwargs["slot"]).lower()
        kwargs["slot"] = _SLOT_LABELS[language].get(raw_slot, raw_slot)
    if "date" in kwargs and kwargs["date"]:
        kwargs["date"] = format_date_localized(language, str(kwargs["date"]))
    template = _MESSAGES[language][key]
    return template.format(**kwargs)


def render_date_options(lang: str | None, iso_dates: list[str]) -> str:
    """Localized, comma-separated date options for invalid-date replies."""
    language = normalize_lang(lang)
    return ", ".join(format_date_localized(language, d) for d in iso_dates)


def render_voice_script(
    lang: str | None,
    *,
    brand: str,
    awb: str,
) -> str:
    """Brief multilingual outbound voice script (brand + AWB last 4 only, no PII)."""
    language = normalize_lang(lang)
    awb_last4 = f"...{awb[-4:]}" if len(awb) >= 4 else awb
    return _VOICE_SCRIPTS[language].format(brand=brand, awb_last4=awb_last4)


def voice_tts_language(lang: str | None) -> str:
    return _VOICE_TTS_LANGUAGES[normalize_lang(lang)]
