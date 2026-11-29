"""Tests for the Q/A backend in src/qa/.

They use a fake OpenAI client and a tiny index in a temporary folder, so they
need no API key and no real embeddings. Run from the repository root:

    python -m unittest tests/test_qa.py
"""

import json
import math
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
import openai

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from src.qa import answer, rewrite, search
from src.qa.answer import answer_question, stream_answer
from src.qa.search import QAError


# (chunk_id, company, asset_type, filing_date, vector). With the query vector
# [1, 0, 0] the similarity order is t1, x1, f1, t2, b1, f2, w1.
RECORDS = [
    ("t1", "TOYOTA", "auto_loans", "2024-04-18", [1.0, 0.0, 0.0]),
    ("f1", "FORD", "auto_loans", "2024-03-11", [0.9, 0.1, 0.0]),
    ("t2", "TOYOTA", "auto_loans", "2025-01-15", [0.8, 0.2, 0.0]),
    ("b1", "BMW", "auto_leases", "2025-05-29", [0.7, 0.3, 0.0]),
    ("f2", "FORD", "auto_loans", "2025-09-18", [0.6, 0.4, 0.0]),
    ("w1", "WELLS_FARGO", "cmbs", "2026-02-11", [0.0, 1.0, 0.0]),
    # Missing metadata comes through as NaN, as in the real index.
    ("x1", math.nan, math.nan, math.nan, [0.95, 0.05, 0.0]),
]
QUERY_VECTOR = [1.0, 0.0, 0.0]


def openai_failure(error_class, message):
    """An OpenAI error built without a real HTTP request or response, since the
    constructors' arguments differ between openai versions."""
    error = error_class.__new__(error_class)
    Exception.__init__(error, message)
    return error


def write_index(folder: Path, records=RECORDS, model="fake-embedding-model", texts=None) -> None:
    texts = texts or {}
    metadata = [
        {
            "chunk_id": chunk_id,
            "filing_stem": f"{chunk_id}_filing",
            "page_num": number + 1,
            "printed_label": str(number + 1),
            "toc_section": "RISK FACTORS",
            "embed_text": texts.get(chunk_id, f"Passage {chunk_id}"),
            "company": company,
            "deal_name": f"Deal {chunk_id}",
            "asset_type": asset_type,
            "filing_date": filing_date,
        }
        for number, (chunk_id, company, asset_type, filing_date, _) in enumerate(records)
    ]
    np.save(folder / "vectors.npy", np.asarray([r[4] for r in records], dtype=np.float32))
    (folder / "metadata.jsonl").write_text(
        "\n".join(json.dumps(record) for record in metadata), encoding="utf-8"
    )
    (folder / "manifest.json").write_text(json.dumps({"model": model}), encoding="utf-8")


class FakeEmbeddings:
    def __init__(self, vector, error=None):
        self.vector = vector
        self.error = error
        self.calls = []

    def create(self, model, input):
        self.calls.append((model, input))
        if self.error:
            raise self.error
        return SimpleNamespace(data=[SimpleNamespace(embedding=list(self.vector))])


class FakeCompletions:
    """Answers with `pieces` joined (or streamed one by one). `error` is raised
    on the call; `error_after` is raised while streaming, after the first piece.
    A question-rewriting call gets `rewrite_reply` instead (raised if it is an
    exception) and is recorded in rewrite_calls, not calls."""

    def __init__(self, pieces, error=None, error_after=None, rewrite_reply='{"questions": []}'):
        self.pieces = pieces
        self.error = error
        self.error_after = error_after
        self.rewrite_reply = rewrite_reply
        self.calls = []
        self.rewrite_calls = []

    def create(self, model, messages, stream=False):
        if messages[0]["content"] == rewrite.REWRITE_INSTRUCTIONS:
            self.rewrite_calls.append({"model": model, "messages": messages})
            if isinstance(self.rewrite_reply, Exception):
                raise self.rewrite_reply
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=self.rewrite_reply))])
        self.calls.append({"model": model, "messages": messages, "stream": stream})
        if self.error:
            raise self.error
        if not stream:
            message = SimpleNamespace(content="".join(self.pieces))
            return SimpleNamespace(choices=[SimpleNamespace(message=message)])
        return self._stream()

    def _stream(self):
        for number, piece in enumerate(self.pieces):
            if self.error_after and number == 1:
                raise self.error_after
            yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=piece))])


class FakeClient:
    def __init__(self, vector=QUERY_VECTOR, error=None, pieces=("Toyota uses ", "a reserve account ", "[Source 1]."),
                 chat_error=None, chat_error_after=None, rewrite_reply='{"questions": []}'):
        self.embeddings = FakeEmbeddings(vector, error)
        self.chat = SimpleNamespace(
            completions=FakeCompletions(list(pieces), chat_error, chat_error_after, rewrite_reply)
        )


class SearchTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        write_index(self.folder)
        patcher = mock.patch.object(search, "EMBEDDINGS_DIR", self.folder)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = FakeClient()

    def ids(self, **kwargs):
        kwargs.setdefault("client", self.client)
        return [r["chunk_id"] for r in search.retrieve("reserve account", **kwargs)]

    def test_returns_top_k_best_first(self):
        self.assertEqual(self.ids(top_k=3), ["t1", "x1", "f1"])
        self.assertEqual(self.client.embeddings.calls, [("fake-embedding-model", ["reserve account"])])

    def test_passes_chunk_and_index_metadata_through(self):
        result = search.retrieve("q", top_k=1, client=self.client)[0]
        for field in ("chunk_id", "filing_stem", "page_num", "printed_label", "toc_section",
                      "embed_text", "company", "deal_name", "asset_type", "filing_date"):
            self.assertIn(field, result)
        self.assertAlmostEqual(result["similarity"], 1.0, places=5)

    def test_filters_apply_before_search(self):
        # t2 is only 4th overall, but it is the 2nd best TOYOTA chunk.
        self.assertEqual(self.ids(top_k=2, filters={"company": ["TOYOTA"]}), ["t1", "t2"])

    def test_or_within_a_filter_and_across_filters(self):
        filters = {"company": ["TOYOTA", "FORD"], "year": [2025]}
        self.assertEqual(self.ids(top_k=5, filters=filters), ["t2", "f2"])

    def test_single_values_and_string_years(self):
        self.assertEqual(self.ids(top_k=5, filters={"company": "BMW"}), ["b1"])
        self.assertEqual(self.ids(top_k=5, filters={"year": "2026"}), ["w1"])

    def test_fewer_than_top_k_only_when_fewer_chunks_match(self):
        self.assertEqual(len(self.ids(top_k=5)), 5)
        self.assertEqual(self.ids(top_k=5, filters={"asset_type": ["auto_leases"]}), ["b1"])

    def test_no_match_returns_nothing_and_skips_the_embedding_call(self):
        self.assertEqual(self.ids(top_k=5, filters={"company": ["NOT_A_COMPANY"]}), [])
        self.assertEqual(self.client.embeddings.calls, [])

    def test_empty_filters_mean_all(self):
        self.assertEqual(self.ids(top_k=7, filters={"company": [], "year": None}), self.ids(top_k=7))

    def test_missing_values_never_match_a_filter(self):
        everyone = {"company": ["TOYOTA", "FORD", "BMW", "WELLS_FARGO"]}
        self.assertNotIn("x1", self.ids(top_k=7, filters=everyone))
        self.assertNotIn("x1", self.ids(top_k=7, filters={"year": [2024, 2025, 2026]}))

    def test_default_returns_ten_passages(self):
        records = [(f"c{n}", "TOYOTA", "auto_loans", "2024-04-18", [1.0, n / 10, 0.0]) for n in range(12)]
        write_index(self.folder, records=records)
        self.assertEqual(search.DEFAULT_TOP_K, 10)
        self.assertEqual(len(search.retrieve("q", client=self.client)), 10)
        self.assertEqual(len(answer_question("q", client=FakeClient())["sources"]), 10)

    def test_unknown_filter_is_rejected(self):
        with self.assertRaises(ValueError):
            self.ids(top_k=5, filters={"colour": ["red"]})

    def test_filter_options_lists_index_values(self):
        self.assertEqual(search.filter_options(), {
            "company": ["BMW", "FORD", "TOYOTA", "WELLS_FARGO"],
            "asset_type": ["auto_leases", "auto_loans", "cmbs"],
            "year": [2024, 2025, 2026],
        })


class SearchErrorTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        patcher = mock.patch.object(search, "EMBEDDINGS_DIR", self.folder)
        patcher.start()
        self.addCleanup(patcher.stop)

    def assertQAError(self, text, **kwargs):
        with self.assertRaises(QAError) as caught:
            search.retrieve("q", **kwargs)
        self.assertIn(text, str(caught.exception))
        return caught.exception

    def test_missing_index(self):
        error = self.assertQAError("hasn't been built yet", client=FakeClient())
        self.assertIsInstance(error.__cause__, FileNotFoundError)

    def test_damaged_index(self):
        write_index(self.folder)
        np.save(self.folder / "vectors.npy", np.zeros((2, 3), dtype=np.float32))
        self.assertQAError("damaged", client=FakeClient())

    def test_wrong_embedding_size(self):
        write_index(self.folder)
        self.assertQAError("doesn't match the embedding model", client=FakeClient(vector=[1.0, 0.0]))

    def test_missing_api_key(self):
        write_index(self.folder)
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertQAError("API key isn't set")

    def test_openai_failures_become_plain_messages(self):
        write_index(self.folder)
        cases = [
            (openai_failure(openai.AuthenticationError, "bad key"), "rejected the API key"),
            (openai_failure(openai.RateLimitError, "slow down"), "limiting requests"),
            (openai_failure(openai.APIConnectionError, "no network"), "Couldn't reach OpenAI"),
        ]
        for original, text in cases:
            with self.subTest(text=text):
                error = self.assertQAError(text, client=FakeClient(error=original))
                self.assertIs(error.__cause__, original)


class HybridSearchTests(unittest.TestCase):
    """By meaning alone the order is t1, x1, f1, t2, b1, f2, w1 (see RECORDS)."""

    TEXTS = {
        "w1": "The publicly offered notes are issued in minimum denominations of $1,000.",
        "t2": "The reserve account is funded at closing.",
        "b1": "The reserve account balance is $1,316,861,669.06 at the cutoff date.",
        "f2": "The reserve account may be used to cover shortfalls.",
    }

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        write_index(self.folder, texts=self.TEXTS)
        patcher = mock.patch.object(search, "EMBEDDINGS_DIR", self.folder)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = FakeClient()

    def ids(self, query, **kwargs):
        kwargs.setdefault("client", self.client)
        return [r["chunk_id"] for r in search.retrieve(query, **kwargs)]

    def test_hybrid_is_the_default(self):
        query = "minimum denominations"
        self.assertEqual(self.ids(query, top_k=7), self.ids(query, top_k=7, method="hybrid"))

    def test_strong_keyword_match_moves_up(self):
        # w1 is last by meaning, but the only passage with "denominations".
        self.assertEqual(self.ids("minimum denominations", top_k=7, method="meaning")[-1], "w1")
        self.assertEqual(self.ids("minimum denominations", top_k=1), ["w1"])

    def test_without_keyword_matches_hybrid_keeps_the_meaning_order(self):
        query = "the of a"  # stop words only
        self.assertEqual(self.ids(query, top_k=7), self.ids(query, top_k=7, method="meaning"))

    def test_rare_words_count_more_than_common_ones(self):
        # "reserve" is in three passages, the amount in one.
        self.assertEqual(self.ids("reserve $1,316,861,669.06", top_k=1, method="keyword"), ["b1"])

    def test_keyword_method_needs_no_embedding_call(self):
        results = search.retrieve("minimum denominations", top_k=2, method="keyword", client=self.client)
        self.assertEqual(results[0]["chunk_id"], "w1")
        self.assertIsNone(results[0]["similarity"])
        self.assertEqual(self.client.embeddings.calls, [])

    def test_hybrid_reports_meaning_similarity_and_embeds_once(self):
        results = search.retrieve("minimum denominations", top_k=7, client=self.client)
        meaning = {r["chunk_id"]: r["similarity"]
                   for r in search.retrieve("minimum denominations", top_k=7, method="meaning", client=FakeClient())}
        self.assertEqual({r["chunk_id"]: r["similarity"] for r in results}, meaning)
        self.assertEqual(len(self.client.embeddings.calls), 1)

    def test_filters_apply_to_keyword_search_too(self):
        self.assertNotIn("w1", self.ids("minimum denominations", top_k=7, filters={"company": ["TOYOTA", "FORD"]}))
        self.assertNotIn("w1", self.ids("minimum denominations", top_k=7, method="keyword",
                                        filters={"company": ["TOYOTA", "FORD"]}))

    def test_unknown_method_is_rejected(self):
        with self.assertRaises(ValueError):
            self.ids("q", method="magic")

    def test_answer_functions_pass_the_method_through(self):
        answer_question("minimum denominations", top_k=1, method="keyword", client=self.client)
        list(stream_answer("minimum denominations", top_k=1, method="keyword", client=self.client)["answer"])
        self.assertEqual(self.client.embeddings.calls, [])
        prompt = self.client.chat.completions.calls[-1]["messages"][-1]["content"]
        self.assertIn("minimum denominations of $1,000", prompt)


class FakeReranker:
    """Splits text into windows of words and scores each window by how many
    times it says "answer", so tests need no model download."""

    def __init__(self):
        self.calls = []

    def windows(self, text):
        return search.window_texts(text, [m.span() for m in re.finditer(r"\S+", text)])

    def scores(self, query, texts):
        self.calls.append((query, texts))
        return [float(text.count("answer")) for text in texts]


def setUpModule():
    # Re-ranking is on by default; use the fake model everywhere so tests
    # need no download. Tests about loading patch these again themselves.
    for target, value in [("Reranker", FakeReranker), ("_reranker", None)]:
        patcher = mock.patch.object(search, target, value)
        patcher.start()
        unittest.addModuleCleanup(patcher.stop)


def words(count, word="filler"):
    return " ".join([word] * count)


class RerankTests(unittest.TestCase):
    """By meaning alone the order is t1, x1, f1, t2, b1, f2, w1 (see RECORDS)."""

    TEXTS = {
        "f2": "This passage holds the answer.",
        "w1": "The answer, the whole answer.",
    }

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        write_index(self.folder, texts=self.TEXTS)
        self.reranker = FakeReranker()
        for target, value in [("EMBEDDINGS_DIR", self.folder), ("get_reranker", lambda: self.reranker)]:
            patcher = mock.patch.object(search, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = FakeClient()

    def results(self, **kwargs):
        kwargs.setdefault("client", self.client)
        kwargs.setdefault("method", "meaning")
        return search.retrieve("reserve account", **kwargs)

    def ids(self, **kwargs):
        return [r["chunk_id"] for r in self.results(**kwargs)]

    def test_on_by_default(self):
        self.assertEqual(self.ids(top_k=7), self.ids(top_k=7, rerank=True))
        self.assertEqual(len(self.reranker.calls), 2)

    def test_can_be_turned_off(self):
        results = self.results(top_k=3, rerank=False)
        self.assertEqual([r["chunk_id"] for r in results], ["t1", "x1", "f1"])
        self.assertEqual([r["rerank_score"] for r in results], [None] * 3)
        self.assertEqual(self.reranker.calls, [])

    def test_answer_functions_rerank_by_default(self):
        result = answer_question("reserve account", top_k=3, method="meaning", client=self.client)
        self.assertEqual([s["chunk_id"] for s in result["sources"]], ["t1", "x1", "w1"])

    def test_blends_search_and_model_rankings(self):
        # The model ranks w1, f2 first (search: 7th, 6th); the blend lifts
        # them past f1, t2 and b1 but not past the search's top two.
        self.assertEqual(self.ids(top_k=7, rerank=True), ["t1", "x1", "w1", "f2", "f1", "t2", "b1"])

    def test_strong_search_results_are_not_pushed_out(self):
        # Ranked by the model alone, the top two would be w1 and f2.
        self.assertEqual(self.ids(top_k=2, rerank=True), ["t1", "x1"])

    def test_reports_the_model_score(self):
        scores = {r["chunk_id"]: r["rerank_score"] for r in self.results(top_k=7, rerank=True)}
        self.assertEqual(scores, {"w1": 2.0, "f2": 1.0, "t1": 0.0, "x1": 0.0, "f1": 0.0, "t2": 0.0, "b1": 0.0})

    def test_equal_model_scores_keep_the_search_order(self):
        write_index(self.folder)  # no passage says "answer"
        self.assertEqual(self.ids(top_k=7, rerank=True), self.ids(top_k=7, rerank=False))

    def test_similarity_is_kept(self):
        plain = {r["chunk_id"]: r["similarity"] for r in self.results(top_k=7, rerank=False)}
        reranked = {r["chunk_id"]: r["similarity"] for r in self.results(top_k=7, rerank=True)}
        self.assertEqual(reranked, plain)

    def test_only_the_shortlist_is_reranked(self):
        # f2 and w1 are 6th and 7th by meaning, outside a shortlist of 5.
        with mock.patch.object(search, "RERANK_SHORTLIST", 5):
            self.assertEqual(self.ids(top_k=2, rerank=True), ["t1", "x1"])
            self.assertEqual(len(self.reranker.calls[0][1]), 5)

    def test_shortlist_grows_to_top_k(self):
        with mock.patch.object(search, "RERANK_SHORTLIST", 2):
            self.assertEqual(len(self.ids(top_k=4, rerank=True)), 4)

    def test_page_scores_its_best_window_not_the_whole_page(self):
        # "answer" three times far apart beats nothing; twice together wins.
        spread = " ".join(["answer", words(499), "answer", words(499), "answer", words(200)])
        together = "answer answer " + words(100)
        texts = {"t1": spread, "x1": together}
        write_index(self.folder, texts=texts)
        scores = {r["chunk_id"]: r["rerank_score"] for r in self.results(top_k=2, rerank=True)}
        self.assertEqual(scores, {"t1": 1.0, "x1": 2.0})

    def test_answer_functions_pass_rerank_through(self):
        result = answer_question("reserve account", top_k=3, method="meaning", rerank=True, client=self.client)
        self.assertEqual([s["chunk_id"] for s in result["sources"]], ["t1", "x1", "w1"])
        self.assertEqual(result["sources"][2]["rerank_score"], 2.0)
        streamed = stream_answer("reserve account", top_k=3, method="meaning", rerank=True, client=self.client)
        self.assertEqual(streamed["sources"], result["sources"])


class WindowTests(unittest.TestCase):
    def windows(self, count):
        text = " ".join(f"w{n}" for n in range(count))
        return search.window_texts(text, [m.span() for m in re.finditer(r"\S+", text)])

    def test_short_text_is_one_window(self):
        self.assertEqual(self.windows(50), [" ".join(f"w{n}" for n in range(50))])

    def test_long_text_is_covered_by_overlapping_windows(self):
        windows = [window.split() for window in self.windows(1000)]
        self.assertEqual([(w[0], w[-1]) for w in windows], [("w0", "w399"), ("w300", "w699"), ("w600", "w999")])

    def test_windows_never_exceed_the_limit(self):
        self.assertTrue(all(len(w.split()) <= search.WINDOW_TOKENS for w in self.windows(1234)))
        self.assertEqual(self.windows(1234)[-1].split()[-1], "w1233")

    def test_empty_text_is_one_empty_window(self):
        self.assertEqual(search.window_texts("", []), [""])


class RerankerLoadTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(search, "_reranker", None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_loaded_once_and_reused(self):
        with mock.patch.object(search, "Reranker", side_effect=lambda: object()) as factory:
            first = search.get_reranker()
            self.assertIs(search.get_reranker(), first)
        self.assertEqual(factory.call_count, 1)

    def test_missing_package_is_a_plain_error(self):
        with mock.patch.object(search, "Reranker", side_effect=ImportError("no fastembed")):
            with self.assertRaisesRegex(QAError, "pip install -r requirements.txt"):
                search.get_reranker()

    def test_download_failure_is_a_plain_error(self):
        with mock.patch.object(search, "Reranker", side_effect=OSError("network down")):
            with self.assertRaisesRegex(QAError, "Couldn't load the re-ranking model"):
                search.get_reranker()


class RewriteReplyTests(unittest.TestCase):
    def test_reads_the_questions(self):
        self.assertEqual(rewrite._parse('{"questions": ["A?", "B?"]}'), ["A?", "B?"])

    def test_allows_text_around_the_json(self):
        self.assertEqual(rewrite._parse('Here you go:\n```json\n{"questions": ["A?"]}\n```'), ["A?"])

    def test_keeps_at_most_three(self):
        self.assertEqual(rewrite._parse('{"questions": ["A?", "B?", "C?", "D?"]}'), ["A?", "B?", "C?"])

    def test_drops_blanks_and_tidies_spaces(self):
        self.assertEqual(rewrite._parse('{"questions": ["  A    question? ", "", 5]}'), ["A question?"])

    def test_unreadable_replies_give_nothing(self):
        for reply in ["", "no json here", '{"questions": "A?"}', "{not json}", '["A?"]', None]:
            with self.subTest(reply=reply):
                self.assertEqual(rewrite._parse(reply), [])

    def test_sends_the_question_to_the_rewrite_model(self):
        client = FakeClient(rewrite_reply='{"questions": ["A?"]}')
        self.assertEqual(rewrite.rewrite_question("Original?", client), ["A?"])
        call = client.chat.completions.rewrite_calls[0]
        self.assertEqual(call["model"], rewrite.REWRITE_MODEL)
        self.assertEqual(call["messages"][-1]["content"], "Question: Original?")

    def test_failed_call_gives_nothing(self):
        client = FakeClient(rewrite_reply=openai_failure(openai.APIConnectionError, "down"))
        self.assertEqual(rewrite.rewrite_question("Original?", client), [])


def chunks(*ids):
    return [{"chunk_id": chunk_id} for chunk_id in ids]


class CombineTests(unittest.TestCase):
    def ids(self, rankings, top_k):
        return [r["chunk_id"] for r in search.combine_rankings(rankings, top_k)]

    def test_each_part_gets_its_best_chunk_in(self):
        # p3 is only the third part's top chunk, so it would lose on points alone.
        original = chunks("a", "b", "c", "d")
        rankings = [original, chunks("a", "b", "c"), chunks("b", "a", "d"), chunks("p3")]
        self.assertIn("p3", self.ids(rankings, top_k=3))

    def test_found_by_several_searches_ranks_higher(self):
        rankings = [chunks("a", "b", "c"), chunks("c", "x"), chunks("c", "y")]
        self.assertEqual(self.ids(rankings, top_k=5)[0], "c")

    def test_each_chunk_appears_once(self):
        ids = self.ids([chunks("a", "b"), chunks("b", "a"), chunks("a", "b")], top_k=5)
        self.assertEqual(sorted(ids), ["a", "b"])

    def test_part_takes_its_next_best_when_its_best_is_already_in(self):
        rankings = [chunks("a", "b", "c", "d"), chunks("z", "a"), chunks("z", "y")]
        self.assertTrue({"z", "y"} <= set(self.ids(rankings, top_k=2)))

    def test_never_more_than_top_k(self):
        rankings = [chunks("a", "b", "c")] + [chunks(f"p{n}") for n in range(5)]
        self.assertEqual(len(self.ids(rankings, top_k=3)), 3)

    def test_keeps_the_scores_from_the_first_search(self):
        rankings = [[{"chunk_id": "a", "similarity": 0.9}], [{"chunk_id": "a", "similarity": 0.1}]]
        self.assertEqual(search.combine_rankings(rankings, top_k=1)[0]["similarity"], 0.9)


class RewriteSearchTests(unittest.TestCase):
    """Keyword search over a tiny index where each part finds a different page."""

    TEXTS = {
        "w1": "The publicly offered notes are issued in minimum denominations of $1,000.",
        "b1": "The reserve account balance is $1,316,861,669.06 at the cutoff date.",
    }
    QUESTION = "What are the denominations and the reserve balance?"
    PARTS = '{"questions": ["In what minimum denominations are the notes issued?", "What is the reserve account balance?"]}'

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        write_index(self.folder, texts=self.TEXTS)
        patcher = mock.patch.object(search, "EMBEDDINGS_DIR", self.folder)
        patcher.start()
        self.addCleanup(patcher.stop)

    def ask(self, function=answer_question, **kwargs):
        kwargs.setdefault("client", FakeClient(rewrite_reply=self.PARTS))
        result = function(self.QUESTION, top_k=2, method="keyword", **kwargs)
        if function is stream_answer:
            list(result["answer"])
        return result

    def test_on_by_default(self):
        client = FakeClient(rewrite_reply=self.PARTS)
        result = self.ask(client=client)
        self.assertEqual(len(result["search_questions"]), 3)
        self.assertEqual(len(client.chat.completions.rewrite_calls), 1)

    def test_can_be_turned_off(self):
        client = FakeClient(rewrite_reply=self.PARTS)
        result = self.ask(client=client, rewrite=False)
        self.assertEqual(result["search_questions"], [self.QUESTION])
        self.assertEqual(client.chat.completions.rewrite_calls, [])

    def test_searches_with_the_original_and_the_parts(self):
        for function in (answer_question, stream_answer):
            with self.subTest(function=function.__name__):
                result = self.ask(function, rewrite=True)
                self.assertEqual(result["search_questions"], [
                    self.QUESTION,
                    "In what minimum denominations are the notes issued?",
                    "What is the reserve account balance?",
                ])
                self.assertEqual({s["chunk_id"] for s in result["sources"]}, {"w1", "b1"})

    def test_answer_model_still_gets_the_original_question(self):
        client = FakeClient(rewrite_reply=self.PARTS)
        self.ask(client=client, rewrite=True)
        prompt = client.chat.completions.calls[-1]["messages"][-1]["content"]
        self.assertIn(f"User question:\n{self.QUESTION}\n", prompt)
        self.assertNotIn("minimum denominations are the notes issued", prompt)

    def test_a_part_repeating_the_question_is_dropped(self):
        reply = json.dumps({"questions": [" " + self.QUESTION.upper()]})
        result = self.ask(client=FakeClient(rewrite_reply=reply), rewrite=True)
        self.assertEqual(result["search_questions"], [self.QUESTION])

    def test_failed_rewrite_falls_back_to_the_original(self):
        for reply in ["not json", openai_failure(openai.APIConnectionError, "down")]:
            with self.subTest(reply=type(reply).__name__):
                result = self.ask(client=FakeClient(rewrite_reply=reply), rewrite=True)
                self.assertEqual(result["search_questions"], [self.QUESTION])
                self.assertTrue(result["answer"])


SOURCE_FIELDS = {
    "number", "deal_name", "company", "asset_type", "filing_date", "filing", "page",
    "page_label", "section", "chunk_id", "similarity", "rerank_score", "snippet", "text",
}
LONG_TEXT = "The reserve account is funded at closing. " * 20


class AnswerTestCase(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        write_index(self.folder, texts={"t1": LONG_TEXT})
        patcher = mock.patch.object(search, "EMBEDDINGS_DIR", self.folder)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = FakeClient()

    def prompt(self):
        return self.client.chat.completions.calls[-1]["messages"][-1]["content"]


class AnswerTests(AnswerTestCase):
    def test_returns_answer_sources_and_search_questions_only(self):
        result = answer_question("How are reserve accounts funded?", top_k=3, client=self.client)
        self.assertEqual(set(result), {"answer", "sources", "search_questions"})
        self.assertEqual(result["search_questions"], ["How are reserve accounts funded?"])
        self.assertEqual(result["answer"], "Toyota uses a reserve account [Source 1].")

    def test_sources_follow_the_contract(self):
        sources = answer_question("q", top_k=3, client=self.client)["sources"]
        self.assertEqual([s["number"] for s in sources], [1, 2, 3])
        self.assertEqual([s["chunk_id"] for s in sources], ["t1", "x1", "f1"])
        for source in sources:
            self.assertEqual(set(source), SOURCE_FIELDS)
        first = sources[0]
        self.assertEqual((first["deal_name"], first["company"], first["filing"]), ("Deal t1", "TOYOTA", "t1_filing"))
        self.assertEqual((first["page"], first["page_label"], first["section"]), (1, "1", "RISK FACTORS"))

    def test_missing_values_become_none(self):
        missing = answer_question("q", top_k=3, client=self.client)["sources"][1]
        self.assertEqual(missing["chunk_id"], "x1")
        for field in ("company", "asset_type", "filing_date"):
            self.assertIsNone(missing[field])

    def test_snippet_is_short_and_text_is_full(self):
        first = answer_question("q", top_k=1, client=self.client)["sources"][0]
        self.assertEqual(first["text"], LONG_TEXT)
        self.assertLessEqual(len(first["snippet"]), answer.SNIPPET_LENGTH + 1)
        self.assertTrue(first["snippet"].endswith("…"))

    def test_prompt_uses_short_source_labels(self):
        sources = answer_question("q", top_k=3, client=self.client)["sources"]
        prompt = self.prompt()
        blocks = prompt.split("Retrieved evidence:\n")[1].split("\n\n")
        for number, (block, source) in enumerate(zip(blocks, sources), start=1):
            # [Source N] in the prompt is sources[N - 1].
            self.assertTrue(block.startswith(f"[Source {number}]\n"))
            self.assertIn(source["text"], block)
        self.assertNotIn("[Source 1:", prompt)
        self.assertIn("Deal t1 | t1_filing | filed 2024-04-18 | printed page 1 (page 1) | section RISK FACTORS", prompt)

    def test_filters_reach_the_search(self):
        sources = answer_question("q", top_k=5, filters={"company": ["FORD"]}, client=self.client)["sources"]
        self.assertEqual([s["chunk_id"] for s in sources], ["f1", "f2"])

    def test_no_match_answers_without_calling_openai(self):
        result = answer_question("q", filters={"company": ["NOT_A_COMPANY"]}, client=self.client)
        self.assertEqual(result, {"answer": answer.NO_MATCH_ANSWER, "sources": [], "search_questions": ["q"]})
        self.assertEqual(self.client.embeddings.calls, [])
        self.assertEqual(self.client.chat.completions.calls, [])

    def test_default_and_chosen_model(self):
        answer_question("q", client=self.client)
        self.assertEqual(self.client.chat.completions.calls[-1]["model"], answer.DEFAULT_MODEL)
        answer_question("q", model="other-model", client=self.client)
        self.assertEqual(self.client.chat.completions.calls[-1]["model"], "other-model")

    def test_empty_answer_is_an_error(self):
        with self.assertRaises(QAError) as caught:
            answer_question("q", client=FakeClient(pieces=["  "]))
        self.assertIn("empty answer", str(caught.exception))

    def test_openai_failure_is_an_error(self):
        original = openai_failure(openai.APIConnectionError, "no network")
        with self.assertRaises(QAError) as caught:
            answer_question("q", client=FakeClient(chat_error=original))
        self.assertIs(caught.exception.__cause__, original)

    def test_missing_api_key(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            for function in (answer_question, stream_answer):
                with self.subTest(function=function.__name__), self.assertRaises(QAError):
                    function("q")


class StreamTests(AnswerTestCase):
    def test_sources_are_ready_before_any_text(self):
        result = stream_answer("q", top_k=3, client=self.client)
        self.assertEqual(set(result), {"answer", "sources", "search_questions"})
        self.assertEqual([s["chunk_id"] for s in result["sources"]], ["t1", "x1", "f1"])
        self.assertEqual(self.client.chat.completions.calls, [])  # nothing requested yet
        self.assertEqual(list(result["answer"]), ["Toyota uses ", "a reserve account ", "[Source 1]."])
        self.assertTrue(self.client.chat.completions.calls[-1]["stream"])

    def test_pieces_join_up_to_the_full_answer(self):
        streamed = "".join(stream_answer("q", top_k=3, client=self.client)["answer"])
        full = answer_question("q", top_k=3, client=FakeClient())["answer"]
        self.assertEqual(streamed, full)

    def test_same_sources_and_prompt_as_answer_question(self):
        streamed = stream_answer("q", top_k=3, client=self.client)
        list(streamed["answer"])
        stream_prompt = self.prompt()
        full = answer_question("q", top_k=3, client=self.client)
        self.assertEqual(streamed["sources"], full["sources"])
        self.assertEqual(stream_prompt, self.prompt())

    def test_no_match_message_also_streams(self):
        result = stream_answer("q", filters={"year": [1999]}, client=self.client)
        self.assertEqual(result["sources"], [])
        self.assertEqual(list(result["answer"]), [answer.NO_MATCH_ANSWER])
        self.assertEqual(self.client.chat.completions.calls, [])

    def test_failure_mid_answer_is_an_error(self):
        original = openai_failure(openai.APIConnectionError, "dropped")
        pieces = stream_answer("q", client=FakeClient(chat_error_after=original))["answer"]
        self.assertEqual(next(pieces), "Toyota uses ")
        with self.assertRaises(QAError) as caught:
            next(pieces)
        self.assertIs(caught.exception.__cause__, original)

    def test_empty_stream_is_an_error(self):
        pieces = stream_answer("q", client=FakeClient(pieces=[]))["answer"]
        with self.assertRaises(QAError):
            list(pieces)


class InstructionTests(AnswerTestCase):
    QUESTION = "Is the cutoff date April 14, 2024?"
    INSTRUCTIONS = "Start your answer with Yes or No, then explain briefly."

    def test_instructions_reach_the_model_but_not_the_search(self):
        for function in (answer_question, stream_answer):
            with self.subTest(function=function.__name__):
                client = FakeClient()
                with mock.patch.object(answer, "retrieve_many", wraps=search.retrieve_many) as spy:
                    result = function(self.QUESTION, instructions=self.INSTRUCTIONS, client=client)
                    if function is stream_answer:
                        list(result["answer"])
                self.assertEqual(spy.call_args.args[0], [self.QUESTION])  # both searches get the question only
                self.assertEqual(client.embeddings.calls[0][1], [self.QUESTION])
                prompt = client.chat.completions.calls[-1]["messages"][-1]["content"]
                self.assertIn(f"User question:\n{self.QUESTION}\n\nInstructions for this answer:\n{self.INSTRUCTIONS}",
                              prompt)

    def test_no_instructions_section_by_default(self):
        answer_question(self.QUESTION, client=self.client)
        self.assertNotIn("Instructions for this answer", self.prompt())


class CitationTests(AnswerTestCase):
    def test_grouped_citations_are_split(self):
        cases = {
            "A [Sources 1, 5].": "A [Source 1][Source 5].",
            "A [Sources 1,5] B": "A [Source 1][Source 5] B",
            "A [Source 1 and 3]": "A [Source 1][Source 3]",
            "A [Sources 2-4]": "A [Source 2][Source 3][Source 4]",
            "A [Sources 2–4, 6]": "A [Source 2][Source 3][Source 4][Source 6]",
            "A [Source 1; Source 5]": "A [Source 1][Source 5]",
            "A [Source 1, Source 2 & Source 3]": "A [Source 1][Source 2][Source 3]",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(answer.normalize_citations(text), expected)

    def test_other_text_is_left_alone(self):
        for text in ("A [Source 1].", "A [Source 1][Source 5].", "Class A-2 [as defined] notes", "[TABLE_3] 1, 5"):
            with self.subTest(text=text):
                self.assertEqual(answer.normalize_citations(text), text)

    def test_prompt_asks_for_separate_citations(self):
        answer_question("q", client=self.client)
        self.assertIn("never combine them as [Sources 1, 5]", self.prompt())

    def test_full_answer_is_normalized(self):
        client = FakeClient(pieces=["Servicer may be replaced [Sources 1, 5]."])
        result = answer_question("q", client=client)
        self.assertEqual(result["answer"], "Servicer may be replaced [Source 1][Source 5].")

    def test_streamed_citation_split_across_pieces_is_normalized(self):
        pieces = ["Servicer may ", "be replaced [Sour", "ces 1, ", "5] if ", "it fails [Source 2]."]
        streamed = list(stream_answer("q", client=FakeClient(pieces=pieces))["answer"])
        self.assertEqual("".join(streamed), "Servicer may be replaced [Source 1][Source 5] if it fails [Source 2].")
        for piece in streamed:  # no piece carries half a citation
            self.assertEqual(piece.count("["), piece.count("]"))
        full = answer_question("q", client=FakeClient(pieces=pieces))["answer"]
        self.assertEqual("".join(streamed), full)

    def test_unfinished_bracket_at_the_end_is_still_sent(self):
        streamed = list(stream_answer("q", client=FakeClient(pieces=["Done [Source"]))["answer"])
        self.assertEqual("".join(streamed), "Done [Source")


class FrontDoorTests(unittest.TestCase):
    def test_app_can_import_the_backend(self):
        # A fresh process in the repository root, as `streamlit run app.py` would be.
        code = (
            "from src.qa import QAError, answer_question, filter_options, stream_answer\n"
            "import src.qa\n"
            "print(sorted(src.qa.__all__))"
        )
        result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(),
                         "['QAError', 'answer_question', 'filter_options', 'stream_answer']")

    def test_front_door_is_the_same_code(self):
        import src.qa
        self.assertIs(src.qa.answer_question, answer_question)
        self.assertIs(src.qa.stream_answer, stream_answer)
        self.assertIs(src.qa.filter_options, search.filter_options)
        self.assertIs(src.qa.QAError, QAError)


if __name__ == "__main__":
    unittest.main()
