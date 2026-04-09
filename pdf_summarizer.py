"""
pdf_summarizer.py — PDF text extraction and AI-powered chunked summarization.
"""

import pdfplumber
from config import client, MODEL


def extract_pdf_text(pdf_path):
    text = ""
    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages:
            content = page.extract_text()
            if content:
                text += content + "\n"
    return text


def count_words(text):
    return len(text.split())


def chunk_text(text, chunk_size=4000):
    chunks, start = [], 0
    while start < len(text):
        chunks.append(text[start:start + chunk_size])
        start += chunk_size
    return chunks


def summarize_chunk(chunk, target_words):
    prompt = f"""Summarize the following document section.
Your summary should be approximately {target_words} words long.
Preserve the key ideas and important details.

TEXT:
{chunk}"""
    r = client.chat.completions.create(model=MODEL, messages=[{"role": "user", "content": prompt}])
    return r.choices[0].message.content


def create_final_summary(text, target_words):
    prompt = f"""Create a final polished summary from the following combined summaries.
The final summary should be approximately {target_words} words long.
Make it coherent and well structured.

TEXT:
{text}"""
    r = client.chat.completions.create(model=MODEL, messages=[{"role": "user", "content": prompt}])
    return r.choices[0].message.content


def summarize_pdf(pdf_path, percent, summary_out_path, progress_cb=None):
    def log(msg):
        if progress_cb:
            progress_cb(msg)

    log("Extracting PDF text...")
    text = extract_pdf_text(pdf_path)
    original_wc = count_words(text)
    target_wc   = int(original_wc * (percent / 100))
    log(f"Original: {original_wc} words -> Target: {target_wc} words")

    chunks = chunk_text(text)
    log(f"Split into {len(chunks)} chunks")
    words_per_chunk = max(50, target_wc // len(chunks))

    summaries = []
    for i, chunk in enumerate(chunks):
        log(f"Summarizing chunk {i+1}/{len(chunks)}...")
        summaries.append(summarize_chunk(chunk, words_per_chunk))

    log("Generating final summary...")
    final = create_final_summary("\n".join(summaries), target_wc)
    with open(summary_out_path, "w", encoding="utf-8") as fh:
        fh.write(final)
    log("Done! Summary saved.")
    return final
