import json
import os
import re
import httpx

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()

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


def _extract_gst_info(text: str) -> tuple[str, float]:
    lower = (text or "").lower()
    if re.search(r"\b(non[\s-]?gst|not\s+gst|nongst)\b", lower):
        return "Non-GST", 0.0
    pct_match = re.search(r"\bgst\s*(\d+(?:\.\d+)?)\s*%|\b(\d+(?:\.\d+)?)\s*%\s*gst\b", lower)
    if pct_match:
        return "GST", float(pct_match.group(1) or pct_match.group(2))
    if re.search(r"\bgst\b", lower):
        return "GST", 18.0
    return "Non-GST", 0.0


def _split_notes(text: str) -> tuple[str, str]:
    if " - " in text:
        a, b = text.split(" - ", 1)
        return a.strip(), b.strip()
    if "-" in text and not re.search(r"\d-\d", text):
        a, b = text.split("-", 1)
        return a.strip(), b.strip()
    return text.strip(), ""


def _fallback_parse_erp(message: str) -> dict:
    txt = (message or "").strip()
    cmd_match = re.match(r"^(IN|OUT|PAY|EXP|CONT|AAVK|AAVAK|आवक)\b[\s:,-]*(.*)$", txt, flags=re.IGNORECASE)
    if not cmd_match:
        return {"type": "UNKNOWN", "description": txt}

    raw_cmd = cmd_match.group(1).upper()
    cmd = "IN" if raw_cmd in ("AAVK", "AAVAK", "आवक") else raw_cmd

    rest_full = cmd_match.group(2).strip()
    rest, note_text = _split_notes(rest_full)
    gst_type, gst_pct = _extract_gst_info(txt)
    cleaned = re.sub(
        r"\b(non[\s-]?gst|not\s+gst|nongst|gst(?:\s*\d+(?:\.\d+)?\s*%)?|\d+(?:\.\d+)?\s*%\s*gst)\b",
        " ",
        rest,
        flags=re.IGNORECASE,
    )
    parts = [p for p in cleaned.split() if p]

    if cmd == "IN":
        qty, unit, rate = 0.0, "Nos", 0.0
        material = cleaned.strip() or "Material"
        vendor = ""
        num_idx = [i for i, tok in enumerate(parts) if re.fullmatch(r"\d+(?:\.\d+)?", tok)]
        if num_idx:
            qi = num_idx[0]
            qty = float(parts[qi])
            material = " ".join(parts[:qi]).strip() or "Material"
            idx = qi + 1
            if idx < len(parts) and not re.fullmatch(r"\d+(?:\.\d+)?", parts[idx]):
                unit = parts[idx]
                idx += 1
            if idx < len(parts) and re.fullmatch(r"\d+(?:\.\d+)?", parts[idx]):
                rate = float(parts[idx])
                idx += 1
            vendor = " ".join(parts[idx:]).strip()
        return {
            "type": "IN",
            "material": material,
            "qty": qty,
            "unit": unit,
            "rate": rate,
            "amount": qty * rate if qty and rate else 0.0,
            "gst_type": gst_type,
            "gst_pct": gst_pct,
            "supplier_or_party": vendor,
            "description": note_text or txt,
        }

    if cmd == "OUT":
        qty, unit, work_area = 0.0, "Nos", "Site"
        material = cleaned.strip() or "Material"
        num_idx = [i for i, tok in enumerate(parts) if re.fullmatch(r"\d+(?:\.\d+)?", tok)]
        if num_idx:
            qi = num_idx[0]
            qty = float(parts[qi])
            material = " ".join(parts[:qi]).strip() or "Material"
            after = parts[qi + 1 :]
            if after:
                unit = after[0]
                if len(after) > 1:
                    work_area = " ".join(after[1:]).strip()
        return {
            "type": "OUT",
            "material": material,
            "qty": qty,
            "unit": unit,
            "work_area": work_area,
            "description": note_text or txt,
        }

    if cmd == "PAY":
        amount, mode, vendor_parts = 0.0, "UPI", []
        for tok in parts:
            if amount == 0.0 and re.fullmatch(r"\d+(?:\.\d+)?", tok):
                amount = float(tok)
            elif tok.lower() in ("upi", "cash", "neft", "rtgs", "cheque", "chq", "dd"):
                mode = tok.upper()
            else:
                vendor_parts.append(tok)
        return {
            "type": "PAY",
            "supplier_or_party": " ".join(vendor_parts).strip() or "Vendor",
            "amount": amount,
            "mode": mode,
            "gst_type": gst_type,
            "gst_pct": gst_pct,
            "description": note_text or txt,
        }

    if cmd == "CONT":
        amount, c_parts = 0.0, []
        for tok in parts:
            if amount == 0.0 and re.fullmatch(r"\d+(?:\.\d+)?", tok):
                amount = float(tok)
            else:
                c_parts.append(tok)
        return {
            "type": "CONT",
            "supplier_or_party": " ".join(c_parts).strip() or "Contractor",
            "amount": amount,
            "description": note_text or txt,
        }

    amount, mode, extra = 0.0, "UPI", []
    category = parts[0] if parts else "Miscellaneous"
    for i, tok in enumerate(parts):
        if i == 0:
            continue
        if amount == 0.0 and re.fullmatch(r"\d+(?:\.\d+)?", tok):
            amount = float(tok)
        elif tok.lower() in ("upi", "cash", "neft", "rtgs", "cheque", "chq", "dd"):
            mode = tok.upper()
        else:
            extra.append(tok)
    return {
        "type": "EXP",
        "category": category.capitalize(),
        "amount": amount,
        "mode": mode,
        "gst_type": gst_type,
        "gst_pct": gst_pct,
        "status": "Paid",
        "description": note_text or (" ".join(extra).strip()) or category,
    }


def _gemini_generate(prompt: str, json_mode: bool = False) -> str:
    if not GEMINI_API_KEY:
        return ""
    url = f"[https://generativelanguage.googleapis.com/v1beta/models/](https://generativelanguage.googleapis.com/v1beta/models/){GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}"
    cfg = {"temperature": 0.1} if json_mode else {"temperature": 0.4}
    if json_mode:
        cfg["responseMimeType"] = "application/json"
    try:
        with httpx.Client(timeout=15.0) as client:
            resp = client.post(url, json={"contents": [{"parts": [{"text": prompt}]}], "generationConfig": cfg})
            if resp.status_code >= 400:
                return ""
            cands = resp.json().get("candidates", [])
            if not cands:
                return ""
            return cands[0]["content"]["parts"][0]["text"].strip()
    except Exception:
        return ""


def parse_erp_message(message: str) -> dict:
    fallback = _fallback_parse_erp(message)
    prompt = (
        "Convert this site WhatsApp message (Marathi/Hinglish/English) into JSON with keys: "
        "type (IN|OUT|PAY|EXP|CONT|UNKNOWN), material, qty, unit, rate, amount, "
        "supplier_or_party, category, mode, gst_type (GST|Non-GST), gst_pct, description.\n"
        f"Message: {message}"
    )
    raw = _gemini_generate(prompt, json_mode=True)
    if not raw:
        return fallback
    try:
        parsed = json.loads(_clean_json(raw))
    except Exception:
        return fallback
    if not isinstance(parsed, dict):
        return fallback
    p_type = str(parsed.get("type", "")).upper().strip()
    if p_type not in ("IN", "OUT", "PAY", "EXP", "CONT"):
        return fallback
    merged = {**fallback, **{k: v for k, v in parsed.items() if v not in (None, "")}}
    merged["type"] = p_type
    if not merged.get("gst_type"):
        merged["gst_type"] = fallback["gst_type"]
    if not merged.get("description"):
        merged["description"] = fallback["description"]
    return merged


def answer_buyer_chat(name: str, message: str, recent_chat: str = "") -> str:
    prompt = (
        f"{AVISHA_FACTS}\n"
        "Reply briefly, politely, and clearly in the buyer's language.\n"
        f"Buyer: {name}\nRecent chat:\n{recent_chat}\nBuyer message: {message}"
    )
    return _gemini_generate(prompt, json_mode=False)


def build_followup_summary(leads: list) -> str:
    total = len(leads or [])
    hot = sum(1 for l in (leads or []) if l.get("temperature") == "Hot")
    visits = sum(1 for l in (leads or []) if "Site Visit" in str(l.get("lead_status", "")))
    return (
        "📋 *AVISHA Follow-up Digest*\n"
        f"• Total Leads: *{total}*\n"
        f"• Hot Leads: *{hot}*\n"
        f"• Site Visits: *{visits}*"
    )
