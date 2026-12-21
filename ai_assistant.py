import json
import os
import google.generativeai as genai

genai.configure(api_key=os.environ.get("GEMINI_API_KEY", ""))
MODEL_NAME = "gemini-2.5-flash"

AVISHA_FACTS = """
Project: Avisha - A Gift of Graceful Living
Developers: Shreenath Bhavana Developers (WER1 Group)
Location: Bhoir Colony, Chinchwad, Pune
Building: 12-storey boutique residential tower, 50 flats, zero shared walls
Configurations: 2 BHK, 2.5 BHK, and 3 BHK with rooftop amenities
Maintenance: Rs. 3 per sq ft + GST for 24 months
Contacts: 8975462525 / 9130109252
Landmarks: Elpro Mall, Podar School, Phoenix Mall, IT Park, Chinchwad Metro, Garden, Temple, Hotels.
Rule: Never invent discounts or final negotiated rates. Say team will confirm final offer on call or site visit.
"""

def _clean_json(text: str) -> str:
    s = (text or "").strip()
    if s.startswith("```json"):
        s = s[7:]
    elif s.startswith("```"):
        s = s[3:]
    if s.endswith("```"):
        s = s[:-3]
    return s.strip()

def parse_erp_message(message: str) -> dict:
    model = genai.GenerativeModel(MODEL_NAME)
    prompt = f"""
Convert this site WhatsApp message (Marathi/Hinglish/English) into ONLY JSON:
{{
  "type": "IN | OUT | PAY | EXP | UNKNOWN",
  "material": "keep exact size like Steel 8mm or Steel 12mm",
  "qty": 0,
  "unit": "Kg | Ton | Bags | Nos | Brass",
  "rate": 0,
  "gst_pct": 0,
  "amount": 0,
  "supplier_or_party": "",
  "category": "Sales | Legal | Contractor | Miscellaneous",
  "description": "",
  "status": "Paid | Pending"
}}
Rules:
- Marketing/Meta Ads/Sales -> EXP, category Sales
- Legal/RERA/Sanction/PMC -> EXP, category Legal
- Labour/Mason/Contractor -> EXP, category Contractor
- Other expense -> EXP, category Miscellaneous
- Stock arrival -> IN; Stock issue -> OUT; Vendor payment -> PAY
Message: {message}
"""
    try:
        res = model.generate_content(prompt)
        return json.loads(_clean_json(res.text))
    except Exception:
        return {"type": "UNKNOWN", "description": message}

def answer_buyer_chat(name: str, message: str, recent_chat: str = "") -> str:
    model = genai.GenerativeModel(MODEL_NAME)
    prompt = f"""
Reply in the user's language (Marathi, Hinglish, or English) in 2-4 short lines for Avisha CRM.
{AVISHA_FACTS}
Lead: {name}
History: {recent_chat}
Message: {message}
"""
    try:
        return model.generate_content(prompt).text.strip()
    except Exception:
        return "Thank you for contacting Avisha, Chinchwad. Our team will call you shortly (8975462525 / 9130109252)."

def build_followup_summary(leads: list) -> str:
    model = genai.GenerativeModel(MODEL_NAME)
    prompt = f"""
Summarize these CRM leads into a short WhatsApp follow-up digest (Hot, Warm, Next Action, Draft reply).
Do not invent discounts.
Leads JSON: {json.dumps(leads, ensure_ascii=False)}
"""
    try:
        return model.generate_content(prompt).text.strip()
    except Exception:
        return "Daily follow-up summary could not be generated."
