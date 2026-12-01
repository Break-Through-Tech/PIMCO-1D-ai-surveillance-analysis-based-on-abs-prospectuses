# ABS Intelligence: AI Surveillance for ABS Prospectuses

An end-to-end project prototype developed for the PIMCO challenge as part of
Break Through Tech AI Studio. It turns a library of SEC asset-backed securities
(ABS) prospectuses into a searchable index and a Streamlit dashboard with
evidence-grounded question answering.

## What the project does

- Parses prospectus HTML into clean, page-aware text while preserving tables.
- Extracts deal metadata into a structured filing index, with quality flags for
  fields that may need review.
- Supports keyword and regular-expression search, with filters for issuer,
  asset class, and filing year.
- Provides a Streamlit interface with a market overview, keyword search,
  document explorer, and AI Assistant.
- Answers natural-language questions using retrieved prospectus passages.
  Retrieval combines semantic and keyword search, with question rewriting and
  local reranking; answers include source details so users can inspect the
  supporting filing, page, and section.

The current index contains 121 filings from 15 issuers across 7 asset classes.
The source corpus is SEC `424H` HTML, not the `424B` PDF corpus described in the
original challenge brief. HTML was used because the local filings preserve
useful page and table structure.

This is a research prototype, not a production surveillance system. Metadata
quality flags require review, and retrieval and answer quality still need to
be evaluated against the team's held-out question set.

## Run the web app

Use Python 3.12 for the project environment. From the repository root, create
the virtual environment and install dependencies:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

Start the app:

```powershell
python -m streamlit run app.py
```

Open the local URL Streamlit prints (by default, `http://localhost:8501`).
Stop the server with `Ctrl+C`.

The market overview, keyword search, and document explorer use the local
filings index. The AI Assistant additionally needs an OpenAI API key and a
locally generated embedding index.

### Configure the API key

Create a `.env` file in the repository root and add your key:

```text
OPENAI_API_KEY=your-openai-api-key
```

The app and command-line Q&A tools load this file automatically. `.env` is
Git-ignored; keep the key local and do not commit or share it. Restart the app
after changing the file. OpenAI API usage may incur charges.

### Build the local AI index

The embedding index is generated locally and is not required for the
dashboard's non-AI pages. If it has not already been built, run:

```powershell
python notebooks/chunk_filings.py
python notebooks/embed_chunks.py
```

Embedding uses the OpenAI API. For a small smoke test, both commands accept a
`--limit` option; for example, `--limit 2` processes only two filing files.
The AI Assistant requires `data/embeddings/vectors.npy` and its matching
metadata files. On its first AI search, the app may also download its local
reranking model.

If the clean text or metadata index needs to be regenerated, run:

```powershell
python notebooks/parse_filings.py
python notebooks/extract_metadata.py
```

## Use search from the command line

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

Semantic retrieval and Q&A use the generated embedding index:

```powershell
python notebooks/search_embeddings.py --query "How are collections held before distribution?" --top-k 5
python notebooks/answer_questions.py --query "Which deals use physical custody?" --top-k 5
```

The answer command uses retrieved passages rather than sending the entire
corpus to the language model. Ask for citations and review the linked source
filings when validating results.

## Tests

Run the QA tests and lexical-search tests from the repository root:

```powershell
python -m unittest discover -s tests -p "test_*.py"
python -m unittest notebooks.test_search_filings
```

These tests check code behavior; they are not a substitute for evaluating
retrieval precision and answer support on the team's held-out questions.

## Repository map

| Path | Purpose |
|---|---|
| `app.py` | Streamlit application |
| `src/extraction/` | HTML parsing and extraction helpers |
| `src/qa/` | Semantic retrieval, reranking, and evidence-grounded answers |
| `src/config/` | Issuer and company configuration |
| `notebooks/parse_filings.py` | Parse source HTML into clean text |
| `notebooks/extract_metadata.py` | Build the metadata index |
| `notebooks/search_filings.py` | Keyword, regex, and metadata-filter search |
| `notebooks/chunk_filings.py` | Create page-aware, section-tagged chunks |
| `notebooks/embed_chunks.py` | Generate the local vector index |
| `notebooks/search_embeddings.py` | Semantic and keyword evidence retrieval |
| `notebooks/answer_questions.py` | Command-line question answering |
| `data/*.htm` | Source SEC HTML filings |
| `data/clean_text/` | Parsed, page-aware filing text |
| `data/filings_index.csv` | Structured filing metadata |
| `data/chunks/`, `data/embeddings/` | Generated local retrieval assets |

## References

- [SEC EDGAR search](https://www.sec.gov/edgar/search/)
- [Challenge project overview](Challenge-Project-Overview.md)

## Acknowledgements

Developed for the PIMCO challenge as part of the Break Through Tech AI Studio
program.
