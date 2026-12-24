# Local AI Stack Setup & Runbook (Person 2)

This guide covers running the local embedding model (`intfloat/e5-small-v2`) and local quantized SLM (`phi4-mini:3.8b-q4_K_M`) for the NL2SQL pipeline without waiting for Person 1's PostgreSQL database.

## 1. Hardware Target & Design Choices

* **Target GPU:** NVIDIA RTX 3050 (4 GB VRAM) + 16 GB system RAM.
* **Main LLM:** `phi4-mini:3.8b-q4_K_M` (~2.32 GB GGUF Q4_K_M via Ollama). At a 4096-token context length (`NL2SQL_LLM_CONTEXT_LENGTH=4096`), it fits comfortably within 4 GB VRAM with Ollama managing layer offloading.
* **Embedding Model:** `intfloat/e5-small-v2` (384 dimensions, ~133 MB) running on **CPU** (`NL2SQL_EMBEDDING_DEVICE=cpu`) via `sentence-transformers` so that all 4 GB of VRAM remains dedicated to the SLM.
* **Model Cache Location:** Cached under `.models/hf_cache` inside the workspace (`D:`) via `NL2SQL_MODEL_CACHE_DIR` to avoid filling `C:`.

## 2. Installation

```powershell
# Core + dev + local embedding dependencies
.\.venv\Scripts\python.exe -m pip install -e ".[dev,local-embeddings]"

# Optional grammatical NLU parser (supported Python 3.11-3.13)
.\.venv\Scripts\python.exe -m pip install -e ".[grammar-nlu]"
```

The `grammar-nlu` extra installs CPU-oriented spaCy 3.8 and the matching
`en_core_web_sm` 3.8.0 pipeline. The model package is a separate wheel (about
12 MB) and its release requires spaCy `>=3.8,<3.9`; spaCy 3.8 does not declare
Python 3.14 support. The current Python 3.14 environment therefore uses the
rule-based fallback unless a compatible future spaCy/model release is adopted.

For offline deployments, download and verify the complete dependency closure,
including spaCy, the model wheel, and transitive dependencies, on an approved
connected machine. Transfer them through the organization's package process
and install from the local wheelhouse. Do not rely on runtime model downloads.
If spaCy or the model is unavailable, `NLUExtractor` emits a `RuntimeWarning`
and deliberately uses the deterministic rule-based fallback; callers that
require dependency parsing can instantiate it with `require_grammar=True` to
fail clearly instead.

Pull the main SLM in Ollama:

```powershell
ollama pull phi4-mini:3.8b-q4_K_M
```

## 3. Configuration

Copy `.env.example` to `.env` (never commit `.env`):

```powershell
Copy-Item .env.example .env
```

Key environment variables (all prefixed with `NL2SQL_`):

| Variable | Default | Purpose |
|---|---|---|
| `NL2SQL_MODEL_PROFILE` | `phi-4-mini-instruct` | Logical profile (`phi-4-mini-instruct`, `gemma-3-4b-it`, `llama-3.2-3b-instruct`, `granite-3.3-2b-instruct`, `custom`) |
| `NL2SQL_LLM_BASE_URL` | `http://localhost:11434/v1` | OpenAI-compatible server URL (Ollama, `llama-server`, `vLLM`, or API) |
| `NL2SQL_LLM_MODEL_ID` | `phi4-mini:3.8b-q4_K_M` | Exact runtime model tag/ID (overrides profile default) |
| `NL2SQL_LLM_API_KEY` | `ollama` | API key if required by serving runtime |
| `NL2SQL_LLM_CONTEXT_LENGTH` | `4096` | Context window size configured for local VRAM budget |
| `NL2SQL_LLM_TEMPERATURE` | `0.0` | Sampling temperature |
| `NL2SQL_LLM_MAX_TOKENS` | `1024` | Max output tokens per generation |
| `NL2SQL_EMBEDDING_BACKEND` | `local` | `local` (`sentence-transformers`) or `openai_compatible` |
| `NL2SQL_EMBEDDING_MODEL_ID` | `intfloat/e5-small-v2` | Local or remote embedding model |
| `NL2SQL_EMBEDDING_PREFIX_MODE` | `e5` | `e5` (`query:`/`passage:`), `nomic`, or `none` |
| `NL2SQL_EMBEDDING_DEVICE` | `cpu` | `cpu`, `cuda`, or `auto` |
| `NL2SQL_EMBEDDING_BATCH_SIZE` | `32` | Document batch size |
| `NL2SQL_EMBEDDING_DIMENSIONS` | `384` | Expected embedding vector dimension |
| `NL2SQL_MODEL_CACHE_DIR` | `.models/hf_cache` | Local HuggingFace weight cache directory |
| `NL2SQL_RETRIEVAL_TOP_K` | `6` | Number of semantic chunks retrieved per query |

## 4. Starting & Running

Ensure Ollama is running (`ollama serve` if not already running as a desktop service), then run the component/integration smoke test:

```powershell
# Default model (phi4-mini:3.8b-q4_K_M)
.\.venv\Scripts\python.exe -m scripts.smoke_test_live

# Switch to another locally available model (e.g. llama3.2:3b) without code changes
.\.venv\Scripts\python.exe -m scripts.smoke_test_live --profile llama-3.2-3b-instruct --model-id llama3.2:3b

# Run the 10-case banking domain SLM benchmark (Phi-4-mini vs Llama-3.2-3B)
.\.venv\Scripts\python.exe -m scripts.benchmark_models
```

## 5. Running Tests

```powershell
# Fast mocked unit tests for CI (no live model/server needed)
.\.venv\Scripts\python.exe -m pytest -m "not live" -v

# Live model & inference integration tests (requires local weights + Ollama)
.\.venv\Scripts\python.exe -m pytest -m "live" -v
```
