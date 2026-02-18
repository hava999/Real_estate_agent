import os
import re
import requests
from datetime import datetime, timezone
from dotenv import load_dotenv
from fastapi import FastAPI, Request
from twilio.twiml.messaging_response import MessagingResponse
from openai import OpenAI

load_dotenv()

app = FastAPI()
client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))

AIRTABLE_TOKEN = os.getenv("AIRTABLE_TOKEN")
AIRTABLE_BASE_ID = os.getenv("AIRTABLE_BASE_ID")
PROPERTIES_TABLE = os.getenv("AIRTABLE_PROPERTIES_TABLE", "Properties")
LEADS_TABLE = os.getenv("AIRTABLE_LEADS_TABLE", "Leads")
BOOKING_LINK = os.getenv("BOOKING_LINK", "")

AIRTABLE_API = "https://api.airtable.com/v0"
HEADERS = {"Authorization": f"Bearer {AIRTABLE_TOKEN}", "Content-Type": "application/json"}

SYSTEM_PROMPT = """You are an AI admin assistant for a real estate agent in Australia.
Rules:
- Be friendly, professional, concise (WhatsApp style).
- DO NOT invent facts (price, availability, inspection times). Use only provided Airtable fields.
- If the user didn’t specify the property clearly, ask which address/link they mean.
- Always ask 2-3 short qualification questions (budget, timeline, pre-approval, preferred suburb).
- Offer next step: inspection booking link or a call.
- If status is not 'available', be transparent and offer alternatives.
"""

def airtable_list_records(table_name: str, max_records: int = 50):
    url = f"{AIRTABLE_API}/{AIRTABLE_BASE_ID}/{table_name}"
    params = {"pageSize": min(max_records, 100)}
    out = []
    while True:
        r = requests.get(url, headers=HEADERS, params=params, timeout=20)
        r.raise_for_status()
        data = r.json()
        out.extend(data.get("records", []))
        offset = data.get("offset")
        if not offset or len(out) >= max_records:
            break
        params["offset"] = offset
    return out[:max_records]

def airtable_create_lead(phone_number: str, notes: str = "", source: str = "whatsapp"):
    # Optional: create or update a lead record; for demo we simply create a new lead.
    url = f"{AIRTABLE_API}/{AIRTABLE_BASE_ID}/{LEADS_TABLE}"
    payload = {
        "records": [{
            "fields": {
                "phone_number": phone_number,
                "source": source,
                "status": "new",
                "last_contacted": datetime.now(timezone.utc).isoformat(),
                "notes": notes[:9000],
            }
        }]
    }
    try:
        requests.post(url, headers=HEADERS, json=payload, timeout=20).raise_for_status()
    except Exception:
        # Don’t break the demo if Leads table fields differ
        pass

def normalize(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip().lower())

def find_property(user_text: str, properties: list[dict]):
    t = normalize(user_text)

    # 1) match property_id like P1 / p2
    m = re.search(r"\b(p\d+)\b", t)
    if m:
        pid = m.group(1).upper()
        for p in properties:
            fields = p.get("fields", {})
            if (fields.get("property_id") or "").upper() == pid:
                return fields

    # 2) loose address match
    for p in properties:
        fields = p.get("fields", {})
        addr = normalize(fields.get("address"))
        if addr and addr[:12] in t:
            return fields

    return None

def property_context(fields: dict | None) -> str:
    if not fields:
        return "No property matched yet."

    def g(k): return (fields.get(k) or "").strip()
    return "\n".join([
        f"property_id: {g('property_id')}",
        f"address: {g('address')}",
        f"status: {g('status')}",
        f"price_text: {g('price_text')}",
        f"inspection_times: {g('inspection_times')}",
        f"listing_url: {g('listing_url')}",
        f"photos_link: {g('photos_link')}",
        f"description: {g('description')}",
    ])

def draft_reply(user_text: str, matched_property: dict | None) -> str:
    ctx = property_context(matched_property)
    booking_line = f"Booking link (if suitable): {BOOKING_LINK}" if BOOKING_LINK else ""

    user_prompt = f"""
User message: {user_text}

Known property context (from Airtable):
{ctx}

{booking_line}

Write the WhatsApp reply now.
"""
    resp = client.chat.completions.create(
        model="gpt-4.1-mini",
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        temperature=0.3,
    )
    return resp.choices[0].message.content.strip()

@app.post("/whatsapp")
async def whatsapp_webhook(request: Request):
    form = await request.form()
    user_text = (form.get("Body") or "").strip()
    from_number = (form.get("From") or "").strip()

    # Load properties live from Airtable (for demo size this is fine)
    props = airtable_list_records(PROPERTIES_TABLE, max_records=50)
    matched = find_property(user_text, props)

    # Optional: log lead (won't break if fields differ)
    airtable_create_lead(phone_number=from_number, notes=user_text, source="whatsapp")

    reply = draft_reply(user_text, matched)

    twiml = MessagingResponse()
    twiml.message(reply)
    return str(twiml)
