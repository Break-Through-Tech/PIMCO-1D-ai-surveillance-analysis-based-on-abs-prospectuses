"""Answer questions from retrieved filing passages, with [Source N] citations.

Part of the Q/A backend in src/qa/. The command line for this module is
notebooks/answer_questions.py.

The completion model receives only the retrieved passages, never the whole
corpus. [Source N] in an answer refers to sources[N - 1].
"""

import math
import re
from collections.abc import Iterator

import openai
from openai import OpenAI

from src.qa.rewrite import REWRITE_MODEL, rewrite_question
from src.qa.search import DEFAULT_TOP_K, QAError, openai_client, openai_error, retrieve_many


DEFAULT_MODEL = "gpt-6-luna"
SNIPPET_LENGTH = 300
NO_MATCH_ANSWER = "No filing passages match this question and these filters, so there is no evidence to answer from."
EMPTY_ANSWER_MESSAGE = "The model returned an empty answer. Please try again."
SYSTEM_PROMPT = (
    "You are a careful financial-document research assistant. "
    "Use only the retrieved evidence and always cite claims."
)
# A citation naming several sources, e.g. "[Sources 1, 5]", "[Source 1 and 3]",
# "[Sources 2-4]" or "[Source 1; Source 5]".
_GROUPED_CITATION = re.compile(
    r"\[\s*Sources?\s+(\d+(?:\s*(?:,|;|&|and|-|–)\s*(?:Sources?\s+)?\d+)+)\s*\]",
    re.IGNORECASE,
)
# A "[" this many characters before the end with no "]" is not a citation.
_LONGEST_CITATION = 60


def _value(record: dict, field: str):
    """A metadata value, with NaN (how the index stores missing values) as None."""
    value = record.get(field)
    if isinstance(value, float) and math.isnan(value):
        return None
    return value


def _snippet(text: str) -> str:
    text = " ".join(text.split())
    if len(text) <= SNIPPET_LENGTH:
        return text
    return text[:SNIPPET_LENGTH].rsplit(" ", 1)[0] + "…"


def to_source(number: int, record: dict) -> dict:
    """The source entry the frontend receives for one retrieved chunk."""
    text = _value(record, "embed_text") or ""
    return {
        "number": number,
        "deal_name": _value(record, "deal_name"),
        "company": _value(record, "company"),
        "asset_type": _value(record, "asset_type"),
        "filing_date": _value(record, "filing_date"),
        "filing": _value(record, "filing_stem"),
        "page": _value(record, "page_num"),
        "page_label": _value(record, "printed_label"),
        "section": _value(record, "toc_section"),
        "chunk_id": _value(record, "chunk_id"),
        "similarity": record["similarity"],
        "rerank_score": record.get("rerank_score"),
        "snippet": _snippet(text),
        "text": text,
    }


def _details(source: dict) -> str:
    page = f"page {source['page']}"
    if source["page_label"]:
        page = f"printed page {source['page_label']} ({page})"
    parts = [
        source["deal_name"] or source["company"],
        source["filing"],
        f"filed {source['filing_date']}" if source["filing_date"] else None,
        page,
        f"section {source['section']}" if source["section"] else None,
    ]
    return " | ".join(part for part in parts if part)


def build_prompt(question: str, sources: list[dict], instructions: str | None = None) -> str:
    evidence = [
        f"[Source {source['number']}]\n{_details(source)}\n{source['text']}"
        for source in sources
    ]
    extra = f"Instructions for this answer:\n{instructions}\n\n" if instructions else ""
    return (
        "Answer the user's question using only the supplied evidence. "
        "Do not rely on outside knowledge and do not invent facts. "
        "If the evidence is insufficient or conflicting, say so clearly. "
        "Cite every substantive claim with the short label of its source, "
        "exactly in the form [Source 1], and only cite sources listed below. "
        "Cite each source separately, for example [Source 1][Source 5]; "
        "never combine them as [Sources 1, 5]. "
        "Keep the answer concise.\n\n"
        f"User question:\n{question}\n\n"
        + extra
        + "Retrieved evidence:\n"
        + "\n\n".join(evidence)
    )


def _split_citation(match: re.Match) -> str:
    numbers = []
    for part in re.split(r"\s*(?:,|;|&|and)\s*", match.group(1), flags=re.IGNORECASE):
        part = re.sub(r"(?i)sources?\s+", "", part).strip()
        if span := re.fullmatch(r"(\d+)\s*[-–]\s*(\d+)", part):  # a range such as 2-4
            low, high = sorted((int(span[1]), int(span[2])))
            numbers += range(low, high + 1)
        else:
            numbers.append(int(part))
    return "".join(f"[Source {number}]" for number in numbers)


def normalize_citations(text: str) -> str:
    """Rewrite citations naming several sources as one [Source N] per source,
    so the frontend can always match [Source N] to sources[N - 1]."""
    return _GROUPED_CITATION.sub(_split_citation, text)


def _messages(question: str, sources: list[dict], instructions: str | None) -> list[dict]:
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": build_prompt(question, sources, instructions)},
    ]


def search_questions(question: str, rewrite: bool, client: OpenAI | None) -> list[str]:
    """The questions to search with: the original, plus its rewritten parts
    when rewrite is on (duplicates of the original are dropped)."""
    if not rewrite:
        return [question]
    parts = rewrite_question(question, client or openai_client(), REWRITE_MODEL)
    same = " ".join(question.split()).lower()
    return [question] + [part for part in parts if part.lower() != same]


def _find_sources(
    queries: list[str],
    top_k: int,
    filters: dict | None,
    method: str,
    rerank: bool,
    client: OpenAI | None,
) -> list[dict]:
    records = retrieve_many(
        queries, top_k=top_k, filters=filters, method=method, rerank=rerank, client=client
    )
    return [to_source(number, record) for number, record in enumerate(records, start=1)]


def answer_question(
    question: str,
    *,
    top_k: int = DEFAULT_TOP_K,
    filters: dict | None = None,
    method: str = "hybrid",
    rerank: bool = True,
    rewrite: bool = False,
    instructions: str | None = None,
    model: str = DEFAULT_MODEL,
    client: OpenAI | None = None,
) -> dict:
    """Return {"answer": text, "sources": [...], "search_questions": [...]}
    with the complete answer.

    method is the search method (see search.retrieve); leave it as "hybrid"
    except when testing. rerank (on by default) reorders the passages with
    the re-ranking model (see search.retrieve); False is for testing.
    rewrite=True (off by default while it is tested) has a model rewrite the
    question in prospectus wording, splitting it into up to three parts
    when it asks about separate things; the search uses the original plus
    the parts, and the answer still uses the original. "search_questions"
    lists the questions searched, for testing and logs.
    instructions, e.g. "Start your answer with Yes or No.", go to the model
    only; the search uses the question alone. Raises QAError with a
    plain-language message when something goes wrong.
    """
    queries = search_questions(question, rewrite, client)
    sources = _find_sources(queries, top_k, filters, method, rerank, client)
    if not sources:
        return {"answer": NO_MATCH_ANSWER, "sources": [], "search_questions": queries}

    client = client or openai_client()
    try:
        messages = _messages(question, sources, instructions)
        response = client.chat.completions.create(model=model, messages=messages)
    except openai.OpenAIError as error:
        raise openai_error(error) from error
    answer = response.choices[0].message.content
    if not answer or not answer.strip():
        raise QAError(EMPTY_ANSWER_MESSAGE)
    return {"answer": normalize_citations(answer.strip()), "sources": sources, "search_questions": queries}


def _held_back(text: str) -> int:
    """Where a possibly unfinished citation starts at the end of text, or len(text)."""
    start = text.rfind("[")
    if start == -1 or "]" in text[start:] or len(text) - start > _LONGEST_CITATION:
        return len(text)
    return start


def _stream_pieces(client: OpenAI, model: str, messages: list[dict]) -> Iterator[str]:
    received = False
    pending = ""  # text held back because a citation may be split across pieces
    try:
        stream = client.chat.completions.create(model=model, messages=messages, stream=True)
        for chunk in stream:
            piece = chunk.choices[0].delta.content if chunk.choices else None
            if not piece:
                continue
            received = True
            pending += piece
            cut = _held_back(pending)
            if cut:
                yield normalize_citations(pending[:cut])
                pending = pending[cut:]
    except openai.OpenAIError as error:
        raise openai_error(error) from error
    if not received:
        raise QAError(EMPTY_ANSWER_MESSAGE)
    if pending:
        yield normalize_citations(pending)


def stream_answer(
    question: str,
    *,
    top_k: int = DEFAULT_TOP_K,
    filters: dict | None = None,
    method: str = "hybrid",
    rerank: bool = True,
    rewrite: bool = False,
    instructions: str | None = None,
    model: str = DEFAULT_MODEL,
    client: OpenAI | None = None,
) -> dict:
    """Return {"answer": iterator of text pieces, "sources": [...],
    "search_questions": [...]}.

    The search runs straight away, so sources are ready before any text
    arrives. The answer is requested when the iterator is first read, so a
    QAError can also be raised while reading it. method, rerank, rewrite and
    instructions work as in answer_question().
    """
    queries = search_questions(question, rewrite, client)
    sources = _find_sources(queries, top_k, filters, method, rerank, client)
    if not sources:
        return {"answer": iter([NO_MATCH_ANSWER]), "sources": [], "search_questions": queries}

    client = client or openai_client()
    messages = _messages(question, sources, instructions)
    return {"answer": _stream_pieces(client, model, messages), "sources": sources, "search_questions": queries}
