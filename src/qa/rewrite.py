"""Rewrite a question into search-friendly parts before searching.

Part of the Q/A backend in src/qa/. One model call rewrites the question in
prospectus wording and splits it only when it asks about several separate
things (at most MAX_PARTS). The search uses the original question plus the
parts; the answer model still receives the original question.
"""

import json
import re

import openai
from openai import OpenAI


# The model that rewrites questions; separate from the answer model so it can
# be changed on its own.
REWRITE_MODEL = "gpt-6-luna"
MAX_PARTS = 3
REWRITE_INSTRUCTIONS = """You turn a user's question about an asset-backed securities prospectus into search queries for that prospectus.

Rules:
1. Split only when the question asks about separate things that are likely described in different parts of the prospectus. Otherwise return one question.
2. Return at most 3 questions.
3. Each question must stand on its own: repeat the subject instead of writing "it" or "they".
4. Use the prospectus's kind of wording, for example "trust collateral agent", "automobile loan contracts", "certificates of title", "account established by the servicer", "sale and servicing agreement".
5. Keep exact details exactly as written: amounts, percentages, dates, class names (such as "Class A-2-B") and party names.
6. Add no facts or assumptions. Only rephrase and split; never guess the answer.
7. Reply with JSON only, in the form {"questions": ["...", "..."]}.

Examples:
Question: Are post-closing substitutions or repurchases permitted, and are they capped and objectively defined?
{"questions": ["Can automobile loan contracts be substituted after the closing date?", "When must the sponsor or servicer repurchase automobile loan contracts, and at what price?", "Are there limits on removing automobile loan contracts from the pool, such as a clean-up call or sales of delinquent contracts?"]}

Question: How are documents custodied?
{"questions": ["How are the original automobile loan contracts and certificates of title held, and by whom, including electronic contracts?"]}

Question: Is the aggregate principal balance of the pool $1,316,861,669.06?
{"questions": ["Is the aggregate principal balance of the pool $1,316,861,669.06?"]}"""


def _parse(reply: str) -> list[str]:
    """The questions in the model's reply, or [] if it can't be read."""
    match = re.search(r"\{.*\}", reply or "", re.DOTALL)  # allow text around the JSON
    if not match:
        return []
    try:
        questions = json.loads(match.group(0)).get("questions")
    except (ValueError, AttributeError):
        return []
    if not isinstance(questions, list):
        return []
    cleaned = [" ".join(q.split()) for q in questions if isinstance(q, str) and q.strip()]
    return cleaned[:MAX_PARTS]


def rewrite_question(question: str, client: OpenAI, model: str = REWRITE_MODEL) -> list[str]:
    """Search-friendly versions of question: one, or up to MAX_PARTS parts.

    Returns [] if the call fails or the reply can't be read, so the caller
    can fall back to searching with the original question alone.
    """
    messages = [
        {"role": "system", "content": REWRITE_INSTRUCTIONS},
        {"role": "user", "content": f"Question: {question}"},
    ]
    try:
        response = client.chat.completions.create(model=model, messages=messages)
    except openai.OpenAIError:
        return []
    return _parse(response.choices[0].message.content)
