# ABS Intelligence: AI Surveillance for ABS Prospectuses

**Team PIMCO 1D | PIMCO Challenge | Break Through Tech AI Studio**

ABS Intelligence is an evidence-first research prototype that searches a library of SEC asset-backed securities (ABS) prospectuses and uses retrieved filing passages to answer plain-English questions. The application combines a Streamlit research workspace with keyword search, semantic retrieval, local reranking, and cited AI answers.

## Team Members

| Team member | GitHub | Project contributions |
|---|---|---|
| [Sajid Patwary](https://github.com/sajid867) | [@sajid867](https://github.com/sajid867) | Streamlit interface, dashboard, document search and discovery workflow |
| [Azal Khaled](https://github.com/Akhaled19) | [@Akhaled19](https://github.com/Akhaled19) | Q&A backend, embeddings, semantic and hybrid retrieval, reranking and answer citations |
| [Nadya Green](https://github.com/hamifan84) | [@hamifan84](https://github.com/hamifan84) | Dataset preparation, HTML parsing, metadata extraction and repository documentation |

## Project Highlights

- Built a page-aware, table-preserving index from SEC ABS prospectus HTML.
- Added metadata filters, regular-expression search and full-text keyword search.
- Implemented hybrid semantic/BM25 retrieval with local cross-encoder reranking.
- Added an inspectable RAG workflow whose answer claims link back to filing, page and section evidence.
- Delivered a Streamlit workspace for market overview, search, document exploration and AI-assisted Q&A.

## Project Overview

### Objective

Analysts may need to search several long prospectuses, navigate dense legal language and tables, and verify that a filing passage supports a conclusion. This project asks whether a lightweight retrieval-augmented system can make that workflow faster while preserving a clear path back to the source.

### Scope and motivation

The intended user is a financial researcher reviewing deal terms across ABS filings. The prototype supports:

- keyword and regular-expression search;
- filtering by issuer, asset class and filing year;
- natural-language questions over indexed prospectus passages; and
- source cards that show deal, issuer, filing date, physical page, printed page, section and retrieved text.

The project is a research prototype, not a production surveillance system. It has not yet been evaluated end-to-end on the challenge's held-out question set.

## Dataset

The source corpus is public SEC EDGAR `424H` HTML prospectuses.

| Dataset property | Current project data |
|---|---|
| Source | SEC EDGAR |
| Filing format | 424H HTML |
| Indexed filings | 121 |
| Issuers | 15 |
| Asset classes | 7 |
| Filing dates | 2024–2026 |
| Storage | `data/*.htm`, parsed text and a structured CSV index |

The HTML corpus differs from the original challenge brief's suggested 424B PDF corpus. HTML was used because these filings preserve useful text, table and page structure in a local, reproducible pipeline.

This is a research sample rather than a complete census of the ABS market.

## Data Exploration and Preprocessing

The preparation pipeline:

1. Downloaded or collected public 424H filing HTML.
2. Parsed HTML while preserving table blocks and inserting physical and printed page markers.
3. Extracted clean text and a structured metadata index.
4. Added quality flags for fields that may need manual review.
5. Split prospectuses into page-aware chunks and attached issuer, deal, filing date, asset class and section metadata.
6. Generated a local vector index for semantic retrieval.

The metadata index contains deal identity, filing date, issuer, asset type and available pool or collateral fields. These fields vary by asset class: auto loans, leases, revolving credit card and device-payment trusts, CMBS and motorcycle loans have different relevant characteristics.

![ABS market overview](screenshots/market-overview.png)

The dashboard view shows 121 indexed filings across 15 issuers and seven asset classes. It also summarizes aggregate principal, weighted-average APR and weighted-average FICO where those fields apply. Some fields are not applicable to particular structures, and metadata quality flags indicate extraction uncertainty.

## Model Development

The system uses a hybrid retrieval-augmented generation (RAG) workflow:

1. Optionally rewrite or split a question into prospectus-oriented search questions.
2. Embed the question and retrieve passages by cosine similarity.
3. Retrieve exact-term evidence using BM25 keyword search.
4. Combine semantic and keyword rankings with reciprocal rank fusion.
5. Rerank a shortlist with the local `Xenova/ms-marco-MiniLM-L-6-v2` cross-encoder.
6. Send only the selected passages and the original question to the answer model.
7. Require the model to cite claims as `[Source N]` and to state when evidence is insufficient or conflicting.

### Implementation choices

| Component | Choice |
|---|---|
| Embeddings | OpenAI `text-embedding-3-small` |
| Keyword search | BM25 |
| Semantic search | Cosine similarity over normalized vectors |
| Rank fusion | Reciprocal rank fusion |
| Reranking | FastEmbed local cross-encoder |
| Answer generation | OpenAI chat completion |
| Interface | Streamlit |

The answer model receives retrieved evidence rather than the complete filing library. This design separates retrieval quality from answer generation and makes each output claim traceable to a source card.

## Code Highlights

| Path | Purpose |
|---|---|
| [`app.py`](app.py) | Streamlit application and user interface |
| [`src/extraction/`](src/extraction) | HTML parsing, table classification and extraction helpers |
| [`src/qa/`](src/qa) | Retrieval, reranking, question rewriting and answer generation |
| [`src/config/`](src/config) | Issuer and company configuration |
| [`notebooks/parse_filings.py`](notebooks/parse_filings.py) | Convert source HTML to clean, page-aware text |
| [`notebooks/extract_metadata.py`](notebooks/extract_metadata.py) | Build the structured filing metadata index |
| [`notebooks/chunk_filings.py`](notebooks/chunk_filings.py) | Create page-aware, section-tagged retrieval chunks |
| [`notebooks/embed_chunks.py`](notebooks/embed_chunks.py) | Generate the local vector index |
| [`notebooks/search_filings.py`](notebooks/search_filings.py) | Keyword, regular-expression and metadata-filter search |
| [`notebooks/search_embeddings.py`](notebooks/search_embeddings.py) | Semantic and hybrid evidence retrieval |
| [`notebooks/answer_questions.py`](notebooks/answer_questions.py) | Command-line grounded Q&A |
| [`tests/test_qa.py`](tests/test_qa.py) | Q&A backend and retrieval tests |
| [`notebooks/test_search_filings.py`](notebooks/test_search_filings.py) | Keyword, regex and indexing tests |

## Setup and Installation

Use Python 3.12. From the repository root on Windows:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

### Configure the AI API

Create a `.env` file in the repository root:

```text
OPENAI_API_KEY=your-openai-api-key
```

The key is Git-ignored and should remain local. OpenAI usage may incur charges.

### Build the local AI index

The market overview, keyword search and document explorer can use the existing local data. The AI Assistant also requires a generated embedding index:

```powershell
python notebooks/chunk_filings.py
python notebooks/embed_chunks.py
```

Both commands accept `--limit` for a small test run, for example `--limit 2`.

If clean text or metadata needs to be regenerated:

```powershell
python notebooks/parse_filings.py
python notebooks/extract_metadata.py
```

## Run the Project

```powershell
python -m streamlit run app.py
```

Open the local URL Streamlit prints, normally `http://localhost:8501`. Stop the server with `Ctrl+C`.

The application includes:

- **Market Overview** for corpus and deal summaries;
- **Keyword Search** for full-text, regex and metadata-filter search;
- **Document Explorer** for browsing and downloading index details; and
- **AI Assistant** for evidence-grounded natural-language questions.

## Command-Line Search

Search all filings:

```powershell
python notebooks/search_filings.py --query custody
```

Combine a query with metadata filters:

```powershell
python notebooks/search_filings.py --query "weighted average" --year 2025 --asset-type auto_loans
python notebooks/search_filings.py --query "physical\s+custody" --regex --company TOYOTA
python notebooks/search_filings.py --asset-type cmbs --max-results 5
```

Run semantic retrieval and grounded Q&A:

```powershell
python notebooks/search_embeddings.py --query "How are collections held before distribution?" --top-k 5
python notebooks/answer_questions.py --query "Which deals use physical custody?" --top-k 5
```

## Tests

Run the automated test suites:

```powershell
python -m unittest discover -s tests -p "test_*.py"
python -m unittest notebooks.test_search_filings
```

These tests verify search behavior, metadata handling, citation formatting and retrieval error handling. They do not establish end-to-end answer accuracy.

## Results and Key Findings

- The current index contains 121 filing records from 15 issuers across seven asset classes.
- The pipeline can return page-aware keyword matches and preserve table context.
- Hybrid retrieval combines semantic meaning with exact terms, numbers and names.
- Local reranking reduces the shortlist before answer generation.
- AI answers include source labels and source cards, making substantive claims inspectable.

No precision, recall, answer accuracy or citation-fidelity score is claimed yet.

The challenge brief calls for roughly 15–20 held-out questions. Retrieval and answer quality still need to be evaluated against those questions with top-k retrieval checks and manual citation audits.

## Discussion and Reflection

### What worked

- Preserving page and table context makes evidence easier to locate.
- Section-aware chunks keep passages more meaningful.
- Combining semantic and keyword search provides complementary retrieval signals.
- Designing citations into the source-card contract makes the answer interface reviewable.

### Limitations

- The corpus is a research sample, not complete ABS market coverage.
- Metadata extraction varies by filing structure and may contain quality flags.
- Table-heavy and legal passages remain difficult to parse and rank.
- A passing test suite does not demonstrate retrieval or answer quality.
- A fluent answer can still be wrong or under-supported if retrieval or citation auditing fails.
- The live AI path depends on an API key and a locally generated index.

## Next Steps

- Reconcile the project brief's earlier 122-filing estimate with the verified 121-row index.
- Annotate a held-out set of about 15–20 questions.
- Report retrieval precision and recall at a chosen top-k.
- Manually audit answer support and citation targets.
- Review metadata quality flags and difficult table-heavy filings.
- Compare retrieval variants and reranking strategies with a documented benchmark.
- Add deployment and conversation history only after the evidence-quality workflow is mature.

## References

- [SEC EDGAR search](https://www.sec.gov/edgar/search/)
- [Challenge project overview](Challenge-Project-Overview.md)
- [ABS prospectus metadata fields](notebooks/metadata_fields.md)
- [PIMCO presentation script](PIMCO%20Presentation/PIMCO-1D-Presentation-Speaker-Script.txt)


## Acknowledgements

Developed for PIMCO as part of the Break Through Tech AI Studio Fall 2026 program.

Special thanks to Challenge Advisor **Alex Zhang** and AI Studio Coach **Darshan Ugale**.
