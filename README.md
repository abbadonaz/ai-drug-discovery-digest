# AI Drug Discovery Digest

Fetches recent papers from arXiv, PubMed, and ChemRxiv, ranks them for relevance to computational drug discovery, and publishes a static HTML digest. Featured papers get evidence-grounded summaries. Additional papers appear as source links.

## Setup

Use Python 3.11 and [uv](https://docs.astral.sh/uv/). Install the locked dependencies, including the optional OpenAI adapter and test dependencies.

```powershell
uv sync --locked --extra dev --extra openai
uv run --no-sync digest-check-env
```

Omit the OpenAI extra for an Ollama-only installation. The pipeline uses a local MiniLM embedding model with a deterministic hashed fallback. Set `DIGEST_REQUIRE_EMBEDDINGS=true` to require MiniLM. The first MiniLM load may download model files.

## Generate a digest

Run from the repository root. The default lookback is seven days. This example selects OpenAI for paper summaries and limits the run to five featured papers. Set `OPENAI_API_KEY` in your environment before running it.

```powershell
$env:SUMMARY_PROVIDER = "openai"
$env:OPENAI_SUMMARY_MODEL = "gpt-5.4-mini"
$env:MAX_FEATURED_PAPERS = "5"
uv run --no-sync digest-run
```

Use `SUMMARY_PROVIDER=ollama` for local generation. OpenAI uses one Responses request per eligible featured paper and disables automatic SDK retries. The structured summarizer checks returned sections against selected source passages. It labels extractive fallbacks and evidence limitations in the digest. Read the cited source for scientific claims.

Set `LITERATURE_DAYS_BACK` to change the lookback. For a pinned window, set `LITERATURE_REFERENCE_TIME` to an ISO 8601 timestamp with a UTC offset, such as `2026-11-22T23:59:59.999999+01:00`. Set `INCLUDE_SEEN_PAPERS=true` to rank all eligible papers in that window, including papers present in the archive.

Open `docs/index.html` for the overview, `docs/posts/` for weekly digests, and `docs/archive.html` for past issues. The publication manifest at `docs/publication.json` records source coverage and output hashes. Run state and summary JSON live under `data/`. PDF downloads and retrieval caches are generated locally.

## Verify

```powershell
uv run --no-sync python -m pytest -q
uv run --no-sync digest-evaluate
$runId = (Get-Content -Raw docs/publication.json | ConvertFrom-Json).run_id
uv run --no-sync python -m digest_core.publication --run-id $runId
```

The GitHub Actions workflow validates the current run before deploying `docs/` to GitHub Pages. The scheduled workflow uses extractive fallback for generation.

## Personalized pipeline (experimental)

Set `DIGEST_PERSONALIZED=true` before `digest-run` to enable multi-interest ranking and soft diversity selection. `DIGEST_INTEREST_PROFILE` optionally points to a JSON profile (default `config/research_interests.json`). Legacy mode remains the default pending regression and ranking evaluation. Selection uses title/abstract signals, not generated summaries. Scores are preferences, not probabilities or evidence quality. Profile weights are initial hypotheses; evaluate with manually graded relevance labels using `evaluation.personalized.ranking_metrics`. Existing evidence, citation and publication gates remain in place. No deployment credentials or provider settings are changed.

Personalized runs also publish `docs/library.html` and `docs/research_library.json` in the existing manifest/rollback transaction. Coverage starts with new publications; older issue HTML is not silently reinterpreted. Keep the JSON history between runs (ephemeral CI runners need an explicit persistence strategy before enabling this mode in production). Critical-reading prompts are editorial questions, not evidence claims. The source-passages-only scientific summary policy is unchanged.

Record private feedback and evaluate a ranked candidate list:

```powershell
uv run --no-sync python -m evaluation.feedback label https://example.org/paper 3
uv run --no-sync python -m evaluation.feedback evaluate data/clustered_papers.json --k 10
```

Grades: 0 irrelevant, 1 marginal, 2 useful, 3 must read. Unjudged items count as zero for precision/NDCG; report judgment coverage and label-pool recall, not corpus-wide recall. Feedback does not automatically tune weights.

### Feature-branch validation and extended analysis

Feature CI runs on feature branches and PRs without Pages deployment or write permissions. Run the archived-paper comparison with `uv run --no-sync python -m evaluation.compare_rankings --backend hashed`. The 18 title/abstract judgments are assistant-authored provisional grades, not personal feedback or independent validation. Both selectors use the same current scientific eligibility gate. Comparison measures pre-evidence featured selection, not generated summary scores. MiniLM comparison requires a local model. Historical frozen regression replay retains its previous vocabulary and hash backend; run tests with `PYTHONHASHSEED=0` set before launching Python. Personalized runs request up to 10 selected passages within the configured maximum context budget; the extended source reading section groups saved passages by recorded headings and explicitly marks missing information. It does not introduce new model-generated claims.

### Private credentials

Copy `.env.example` to `.env` locally. Select `SUMMARY_PROVIDER=openai` and populate your own `OPENAI_API_KEY` only if using OpenAI. Run `uv run --env-file .env --no-sync digest-run`. Each user's API project pays for their own requests. Do not commit the populated file. See SECURITY.md for the reachable-history audit and incident handling. Feature CI and credential scanning do not deploy or require OpenAI credentials.

### Method-first profile (version 3)

The experimental profile ranks generalizable methods and methodological evaluations ahead of routine applications, using deterministic title/abstract signals. Contribution labels are triage heuristics, not independently verified novelty or scientific quality. The existing comparison includes the previous V2 algorithm on the same current candidate pool. Public analysis uses standard scientific categories and source-grounded, impersonal language. Keep private profiles, ranking diagnostics and local data out of published artifacts and Git commits. Historical published HTML is not automatically rewritten. The scientific summary evidence policy remains unchanged.
