"""
flashcard_utils.py — Flashcard data helpers: parsing, saving, stats tracking,
quiz pool rebalancing, and AI-powered answer grading.
"""

import json
import os
from config import client, MODEL


def parse_cards(data):
    cards = []
    for i, item in enumerate(data):
        keys  = list(item.keys())
        q_key = next((k for k in keys if k.lower().startswith("q")), keys[0] if keys else None)
        a_key = next((k for k in keys if k.lower().startswith("a")), keys[1] if len(keys) > 1 else None)
        q = item.get(q_key, "") if q_key else ""
        a = item.get(a_key, "") if a_key else ""
        if q or a:
            cards.append({"id": i, "question": q, "answer": a, "raw": item})
    return cards


def save_cards_json(cards, filepath):
    with open(filepath, "w", encoding="utf-8") as fh:
        json.dump([c["raw"] for c in cards], fh, indent=2, ensure_ascii=False)


def load_json_safe(path):
    if not os.path.exists(path):
        return []
    try:
        return json.load(open(path, "r", encoding="utf-8"))
    except Exception:
        return []


def ensure_stats(entry):
    for k in ("correct", "total", "confidence"):
        if k not in entry:
            entry[k] = 0


def rebalance_quiz(comfortable, uncomfortable, updated_entry, threshold=0.75):
    qkey = next((k for k in updated_entry if k.startswith("question")), None)
    if not qkey:
        return comfortable, uncomfortable
    qtxt = updated_entry[qkey]

    def qtext(e):
        k = next((x for x in e if x.startswith("question")), None)
        return e.get(k, "") if k else ""

    comfortable   = [e for e in comfortable   if qtext(e) != qtxt]
    uncomfortable = [e for e in uncomfortable if qtext(e) != qtxt]
    if updated_entry.get("confidence", 0) > threshold:
        comfortable.append(updated_entry)
    else:
        uncomfortable.append(updated_entry)
    return comfortable, uncomfortable


def grade_with_llm(question, correct_answer, user_answer):
    system_prompt = (
        "You are a strict but fair quiz grader.\n"
        "Decide whether the student's answer is correct.\n\n"
        "Rules:\n"
        "- Exact wording is NOT required.\n"
        "- Mark CORRECT if the student conveys the same core meaning or key facts.\n"
        "- Mark WRONG if key facts are missing, incorrect, or off-topic.\n"
        "- Respond ONLY with valid JSON, no markdown:\n"
        '{"correct": true, "explanation": "one sentence reason"}'
    )
    user_prompt = (
        f"Question: {question}\n"
        f"Reference answer: {correct_answer}\n"
        f"Student answer: {user_answer}\n\nIs the student correct?"
    )
    r = client.chat.completions.create(
        model=MODEL,
        messages=[{"role": "system", "content": system_prompt},
                  {"role": "user",   "content": user_prompt}],
        temperature=0.0, max_tokens=150,
    )
    raw = r.choices[0].message.content.strip().strip("`").strip()
    if raw.lower().startswith("json"):
        raw = raw[4:].strip()
    result = json.loads(raw)
    return bool(result["correct"]), result.get("explanation", "")
