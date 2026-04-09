"""
qa_generator.py — Generates question-answer pairs from document text using the LLM.
"""

import re
import json
from config import client, MODEL
from flashcard_utils import load_json_safe


def split_into_sentences(text):
    sentences = re.split(r'(?<=[.!?])\s+', text)
    return [s.strip() for s in sentences if s.strip()]


def generate_qa(sentences):
    sentence_text = "\n".join(sentences)
    prompt = f"""You will receive sentences from a document.
Create question-answer pairs that cover EVERY sentence.
Rules:
- Each sentence must be represented in at least one QA pair
- Questions should test understanding
- Answers should be concise but complete
- Return ONLY valid JSON
- Do not include explanations
- Do not wrap the JSON in markdown

Format:
[
{{"question": "...", "answer": "..."}},
{{"question": "...", "answer": "..."}}
]

Sentences:
{sentence_text}"""
    r = client.chat.completions.create(
        model=MODEL,
        messages=[
            {"role": "system", "content": "You are an educational content generator."},
            {"role": "user",   "content": prompt}
        ],
        temperature=0.2
    )
    content = r.choices[0].message.content
    content = content.replace("```json", "").replace("```", "").strip()
    return json.loads(content)


def append_qa_from_highlight(highlight_text, questions_file):
    sentences = split_into_sentences(highlight_text)
    if not sentences:
        return 0
    new_pairs = generate_qa(sentences)
    existing  = load_json_safe(questions_file)
    offset    = len(existing)
    normalized = []
    for i, pair in enumerate(new_pairs):
        idx = offset + i + 1
        normalized.append({
            f"question{idx}": pair.get("question", ""),
            f"answer{idx}":   pair.get("answer",   "")
        })
    existing.extend(normalized)
    with open(questions_file, "w", encoding="utf-8") as fh:
        json.dump(existing, fh, indent=2, ensure_ascii=False)
    return len(new_pairs)
