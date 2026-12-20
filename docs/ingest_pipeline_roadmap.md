# RAG Ingest Pipeline — Roadmap & Architecture Guide

This document is the working plan for turning the current validated upload
endpoint into a scalable, production-style RAG ingestion pipeline hosted on
GCP. It is written so each section doubles as **interview material**: what was
decided, why, what alternatives exist, and where the design breaks under load.

Use it as:

- a build checklist (see [Roadmap](#11-roadmap-from-today-to-a-scalable-pipeline)),
- an architecture reference (sections 3–10),
- an interview crib sheet (section 12).

---

## 1. Where the project is today

Implemented:

- `POST /ingest` accepts multipart `file` + metadata grouped in
  `IngestMetadata` (`index`, optional `chunking_configuration`,
  `embedding_model`, `embedding_dimensions`).
- Validation in `app/services/ingest_service.py`:
  - extension whitelist `.pdf`, `.md`, `.txt`,
  - `%PDF-` magic bytes for PDFs,
  - strict UTF-8 decoding for `.md`/`.txt`,
  - file size ≤ 5 MB, with a transport-level `max_body_size` cap on the
    router and multipart form limits.
- `index` format validation (`^[a-z0-9_-]+$`, max 64 chars), chunking config
  schema, embedding model/dimension validation via Pydantic.
- Thin controller, framework-agnostic service layer, application exceptions
  mapped to 415 / 413 / 422 in `app/controllers/ingest_controller.py`.
- Docs: `docs/functionalities.md`, `docs/adr.md`,
  `docs/project_organisation.md`.

Not implemented yet (this doc's scope):

- persistence (no DB, no object storage),
- actual extraction / chunking / embedding / vector indexing,
- async processing, retries, status tracking,
- auth/tenancy, observability, deployment, tests.

The endpoint currently validates and returns `201` — it is a **contract**, not
a pipeline. Everything below builds behind that contract.

---

## 2. Design principle: validate fast, process asynchronously

Ingestion has two very different halves:

| Half | Work | Latency | Failure mode |
| --- | --- | --- | --- |
| Request path | auth, parse, validate, store raw file, enqueue | 10–200 ms | client error → 4xx |
| Processing path | download, extract, chunk, embed, upsert | seconds–minutes | retryable/infra error → retry/DLQ |

Do **not** extract/embed inside the request. Reasons to articulate in an
interview:

- Uploads are bursty; embedding APIs are rate-limited and slow. Coupling them
  makes the API's p99 latency equal to the slowest document.
- Retrying a failed embedding call should not require re-uploading a file.
- API and workers scale on different signals (requests/s vs queue depth/CPU)
  and should be deployed/scaled independently.
- A document that fails to parse should be recorded as a failed document, not
  lost with the HTTP connection.

**Target request flow:** validate → write original to object storage → insert
`documents` row with status `queued` → enqueue job → return `201` with a
`document_id` and status. Keep `201` (a resource was created); if you model the
response as a job submission instead, `202 Accepted` is also defensible — be
ready to explain the choice.

---

## 3. Target architecture

```text
                    ┌──────────────────────────────────────────┐
  Client ──HTTPS──▶ │ Cloud Run: api (FastAPI)                 │
                    │  auth → validate → hash → GCS write       │
                    │  → Postgres insert(status=queued)         │
                    │  → Cloud Tasks enqueue(document_id)       │
                    └───────────────┬──────────────────────────┘
                                    │ private, OIDC-authenticated task
                                    ▼
            ┌───────────────────────────────────────────────────────┐
            │ Cloud Tasks queue (retries/backoff, rate + concurrency│
            │ caps, dead-letter handling)                           │
            └───────────────┬───────────────────────────────────────┘
                            ▼
            ┌───────────────────────────────────────────────────────┐
            │ Cloud Run: worker (internal only)                     │
            │  1. lease/mark processing (idempotent)                │
            │  2. GCS download                                      │
            │  3. extract text (pdf / md / txt)                     │
            │  4. normalize + chunk (per index config)              │
            │  5. embed batches (Vertex AI, retry + cache)          │
            │  6. upsert chunks+vectors; mark indexed / failed      │
            └──────┬─────────────────┬──────────────────┬───────────┘
                   │                 │                  │
                   ▼                 ▼                  ▼
        Cloud Storage        Cloud SQL Postgres    Vertex AI
        (raw + extracted)    (metadata + pgvector) Embeddings API
```

Retrieval (the next major feature) will query the same Postgres `chunks` table
with pgvector and the same embedding model stored on the index.

---

## 4. GCP service choices (and what you say in the interview)

| Concern | Recommendation (this project) | Why | Alternative / tradeoff |
| --- | --- | --- | --- |
| API + worker compute | **Cloud Run** (two services: public API, internal worker) | scale-to-zero, per-service scaling, IAM + OIDC auth, simple deploys | GKE if you need DaemonSets/mesh; overkill here |
| Batch/reindex jobs | **Cloud Run jobs** | same image, runs to completion, good for backfills | Dataflow for huge datasets |
| Raw files | **Cloud Storage** (private, versioned, lifecycle rules) | cheap durable object store; workers stream objects | Filesystem on a VM (fragile), DB blobs (bad) |
| Job queue | **Cloud Tasks** (one task per document) | per-task retry/backoff, explicit rate + concurrency caps, OIDC to Cloud Run | **Pub/Sub** for high fan-out/throughput, DLQ topics, ordering keys. Discuss when you'd switch |
| Metadata + vectors | **Cloud SQL for PostgreSQL + pgvector** | one transactional store, SQL joins, easy local dev, cheap | **AlloyDB** for higher scale/ScaNN, **Vertex AI Vector Search** fully managed at large scale, dedicated Qdrant/Weaviate |
| Embeddings | **Vertex AI text embedding models** | GCP-native auth (service account), no API keys, batch support, configurable dimensions | OpenAI/Cohere behind a provider interface; keep `embedding_model` + `embedding_dimensions` per index so swapping is explicit |
| OCR (optional) | **Document AI / Cloud Vision** | handles scanned PDFs with no extractable text | fail the doc with a clear "no text extracted" error first |
| Cache / rate limits | **Memorystore Redis** | idempotency keys, per-tenant rate limits, embedding cache | in-process cache only works per instance (unreliable) |
| Secrets | **Secret Manager** | DB creds, third-party keys, rotation | env vars in plaintext (avoid) |
| Networking | **Direct VPC egress / Serverless VPC connector**, private Cloud SQL IP | DB not exposed to internet; least-privilege | public IP + SSL (weaker) |
| Observability | **Cloud Logging + Monitoring + Trace** (OpenTelemetry) | structured logs, metrics, distributed traces | add Sentry for errors if desired |
| Images / CI | **Artifact Registry**, GitHub Actions or **Cloud Build** → Cloud Run revision | immutable images, rollback via revisions/traffic split | Cloud Deploy for staged rollouts |
| Infra | **Terraform** (dev/prod as separate GCP projects) | reproducible, reviewable infra | gcloud scripts for early prototypes only |

Note on migrations: run Alembic migrations as a **Cloud Run job** (or a CI
step) before deploying the new revision, not inside API startup (multiple
replicas racing).

---

## 5. Data model (PostgreSQL)

Minimum schema to aim for:

```text
users
  id             serial pk       -- integer, auto-increment; unique + indexed via pk
  email          varchar(64) unique not null
  email_verified boolean not null default false
  password_hash  varchar(256) not null
  created_at     timestamptz not null default now()
  last_login     timestamptz null

indexes
  id                   uuid pk
  user_id              int fk -> users
  name                 text            -- ^[a-z0-9_-]+$, unique per user
  embedding_model      text
  embedding_dimensions int
  created_at           timestamptz
  document_count       int              -- total docs associated with this index
  unique (user_id, name)

documents
  id             uuid pk
  index_id       uuid fk -> indexes
  user_id        int fk -> users
  filename       text
  content_type   text
  size_bytes     bigint
  s3_uri        text
  sha256         bytea / text
  chunking_configuration jsonb  -- resolved effective config (defaults applied)
  status         text   -- queued | processing | indexed | failed
  error_message  text
  attempts       int    default 0
  chunk_count    int
  created_at     timestamptz
  updated_at     timestamptz
  unique (index_id, sha256)        -- dedupe re-uploads per index

chunks
  id             uuid pk            -- deterministic: uuid5(namespace, f"{document_id}:{chunk_index}")
  document_id    uuid fk -> documents on delete cascade
  index_id       uuid fk -> indexes
  chunk_index    int
  content        text
  token_count    int
  metadata       jsonb              -- page, heading, offsets for citations
  embedding      vector(N)          -- pgvector, column dimension fixed per index
  unique (document_id, chunk_index)
```

Design notes worth saying out loud:

- **Embedding dimension is per index**, not per database. In practice pgvector
  columns have a fixed dimension, so either:
  - enforce a single dimension per deployment (simplest; validate
    `embedding_dimensions` matches backend config), or
  - store vectors in a `chunk_embeddings(chunk_id, model, dimensions,
    embedding)` table / use `vector` without fixed typmod and build expression
    indexes per dimension.
  For a resume project, enforce one configured embedding model/dimension per
  environment and explain the multi-dimension migration path.
- **Indexes:** HNSW on `embedding` (`vector_cosine_ops`); GIN on
  `content` if you add lexical/hybrid search; btree on
  `(index_id, status)` and `(document_id, chunk_index)`.
- **The document row stores the resolved `chunking_configuration`** (the
  request value merged with defaults at ingest time) so processing is
  reproducible even if application defaults change later. The index row stores
  the embedding model used, so retrieval embeds the query with the same model.
- **Tenant isolation** is via `user_id` / `index_id` on every table and every
  query. Optionally add Postgres RLS as defense-in-depth.
- `chunks.metadata` (page/heading) is what makes citations possible later —
  cheap to store now, painful to backfill.

---

## 6. The ingestion pipeline in detail

### 6.1 API request path

1. Authenticate user; resolve tenant.
2. Validate upload (already implemented) and metadata.
3. Compute `sha256(file bytes)`.
4. Verify the index exists and belongs to the user; if it doesn't exist,
   create it if your product allows implicit creation (current API does) —
   storing the metadata from the request converts "config passed on upload"
   into durable index config.
5. If `(index_id, sha256)` already exists and is `indexed`, return the existing
   document (idempotent upload).
6. Stream bytes to `gs://<env>-raw/<user_id>/<index_id>/<document_id>` (do not
   trust the filename for the path).
7. Insert `documents` row (`queued`), enqueue task with `document_id`.
8. Return `201` with `document_id`, `status: "queued"`.

### 6.2 Worker path

1. **Claim work idempotently:** load document; if `indexed`, ack and return
   (at-least-once delivery means duplicates happen). Transition
   `queued → processing` with a conditional update; increment attempts.
2. **Download** raw bytes from GCS.
3. **Extract**
   - `.pdf`: `pypdf`/`pdfplumber`/`PyMuPDF` — detect encrypted, corrupt, or
     zero-text documents. Preserve page numbers.
   - `.md` / `.txt`: decode UTF-8 (handling BOM), normalize newlines/NFC,
     strip NULs/control chars.
   - If extracted text is empty: mark `failed` with a specific error (or route
     to OCR later).
4. **Chunk** using the stored `chunking_configuration`:
   - strategies: recursive character splitting (delimiters, size, overlap),
     token-aware splitting;
   - attach `document_id`, `chunk_index`, page/heading metadata;
   - validate config sanity (overlap < size; clamp extreme values).
5. **Embed** in batches:
   - batch multiple chunk texts per API call (e.g. tens–low hundreds),
   - limit concurrency with a semaphore / Cloud Tasks rate limits,
   - retry only transient errors (429, 5xx, timeouts) with exponential backoff
     + jitter,
   - cache by `hash(chunk_text + model)` in Redis/table to avoid paying twice
     for duplicate chunks,
   - assert returned dimension matches index config.
6. **Upsert atomically-ish:**
   - in a transaction: delete existing chunks for `document_id` (makes
     reprocessing idempotent), insert new chunks + embeddings, mark `indexed`
     with `chunk_count`.
   - Deterministic chunk IDs + delete-then-insert prevent duplicates on retry.
7. **Failure handling:**
   - transient errors: raise → Cloud Tasks retries with backoff (cap attempts);
   - permanent errors (unsupported/corrupt/encrypted/empty): mark `failed` and
     **ack** so it is not retried forever (a "poison" document);
   - after max attempts: dead-letter / mark failed, alert.
   - Log `document_id`, attempt, error class; never log full document text.

Idempotency summary: **at-least-once delivery + idempotent worker = effective
exactly-once indexing.**

---

## 7. Scaling & reliability playbook

What actually limits each component, and the lever to pull:

- **API:** stateless; scale on CPU/concurrency. Set `max_instances` to cap
  cost. Upload size cap at the edge (Cloud Armor / load balancer / app
  `max_body_size`) so oversized bodies are rejected before buffering.
- **Queue:** absorbs bursts. Configure `max_dispatches_per_second` and
  `max_concurrent_dispatches` on the Cloud Tasks queue to protect downstream
  systems (embedding quota, DB pool). Queue depth / age is your key autoscaling
  and alerting signal.
- **Workers:** scale on Cloud Run concurrency; each worker instance should have
  a bounded concurrency for embedding calls (bounded `asyncio` semaphore + HTTP
  client connection limits).
- **Embedding provider:** quotas are the usual bottleneck. Batch requests,
  cache duplicates, retry with backoff, and consider a per-tenant fair-share
  queue so one large uploader doesn't starve others. Mention Vertex AI batch
  predictions for bulk backfills.
- **Database:** Cloud Run concurrency × instances × pool size must stay under
  Cloud SQL `max_connections`. Use a small pool or a pooler (pgBouncer /
  Cloud SQL connector); prefer a queue over holding transactions during
  embedding calls (embed outside the transaction, then short transaction to
  write).
- **Large documents:** enforce page count and extracted-character caps; stream
  from GCS; extract page-by-page to bound memory; reject pathological PDFs.
- **Backpressure:** if queue age/depth exceeds thresholds, return `429`/`503`
  on new uploads for that tenant or all tenants rather than growing unbounded
  backlog. Per-user quotas (documents/day, bytes/day, embeddings/day).
- **Cost controls:** sha256 dedupe, embedding cache, GCS lifecycle rules for
  raw/extracted objects, scale-to-zero, max instances, per-tenant quotas, and
  token counting per document for chargeback/observability.

Failure modes to be able to name: poison PDFs, provider 429 storms, duplicate
task delivery, worker killed mid-upsert (partial chunks → solved by
delete-then-insert transaction), DB connection exhaustion, oversized uploads,
retry amplification.

---

## 8. Security & multi-tenancy

- **Uploads are untrusted.** Beyond current checks: parse PDFs with the real
  extractor at ingest; treat PDF parsers as attack surface (run in the worker,
  with CPU/memory/time limits; pin versions). Consider malware scanning
  (ClamAV-style job/sidecar) if files are ever served back.
- **Storage:** private buckets, uniform bucket-level access, signed URLs if
  clients download originals, never derive object keys from client filenames.
- **Least-privilege service accounts:**
  - API: object create on raw bucket, DB write on documents/indexes, queue
    enqueue;
  - Worker: object read on raw bucket, DB write on chunks/documents, Vertex AI
    user, no public ingress (Cloud Run IAM + OIDC from Cloud Tasks).
- **Tenancy:** every query scoped by authenticated user; index names unique
  per user; vector search filtered by `index_id` (never trust a client-sent
  index id without ownership check). Consider RLS.
- **AuthN/AuthZ:** JWT/API keys (the repo already depends on `pyjwt` and
  `pwdlib`); hash passwords with argon2; rate-limit per key/IP.
- **Secrets:** Secret Manager only.
- **RAG-specific:** retrieved document text is **untrusted data**, not
  instructions. At answer time, delimit/quote retrieved content, never let it
  invoke tools or alter system prompts (prompt injection). Support cascading
  delete (GCS object + DB rows + chunks/vectors) and a retention policy for
  PII.
- **Observability hygiene:** structured logs; avoid logging raw document text
  or secrets.

---

## 9. Observability, SLOs, testing

**Logs:** JSON with `request_id`, `user_id`, `index_id`, `document_id`,
`job_id`, `attempt`, `stage`, `duration_ms`, error class.

**Metrics / dashboards:**
- API: request rate, p50/p95 latency, 4xx by reason, 5xx, upload bytes.
- Queue: depth, oldest message age, retries, dead-letters.
- Pipeline: documents by status, processing latency p95, chunks/doc, extracted
  chars, embedding tokens/requests, provider error rate, cache hit rate.
- DB: connections, slow queries.

**Traces:** API → enqueue → worker → extract/chunk/embed → DB, using
OpenTelemetry → Cloud Trace, propagating a trace/job id through the task.

**Alerts:** dead-letter/`failed` spike, queue age breach, worker 5xx rate,
embedding provider 429 rate, DB connection saturation. SLO example: "95% of
valid uploads reach `indexed` within 5 minutes for documents < 2 MB", with an
error budget and dashboard.

**Testing strategy:**
- unit: validation, chunking edge cases (empty, whitespace, overlap, unicode),
  chunk ID determinism, embedding batching/retry;
- integration: Postgres+pgvector via Docker, fake embedding provider, local
  GCS emulator / task runner; exercise endpoint → worker → DB end to end;
- contract/golden: a corpus of real PDFs (encrypted, scanned, multi-column)
  with expected extracted text/chunk stats;
- load: k6/Locust upload burst; verify backpressure and no duplicate chunks;
- chaos: kill worker mid-job, redeliver task, assert idempotency.

---

## 10. Local development & deployment

**Local:** Docker Compose running Postgres+pgvector (and Redis if used); run
API and worker locally; a `LOCAL` queue mode can invoke the worker directly or
use an emulator. Keep a `FakeEmbeddingProvider` for tests/local (deterministic
vectors).

**Cloud:**
- Projects per env (`raggas-dev`, `raggas-prod`), region close to users.
- Terraform for: GCS buckets, Cloud SQL (private IP, pgvector extension),
  Cloud Tasks queue, service accounts/IAM, Artifact Registry, Secret Manager,
  Cloud Run services, monitoring alerts.
- CI: lint (`ruff`) + tests → build/push image → deploy new Cloud Run revision
  → run migration Cloud Run job. Rollback = shift traffic to previous revision.
- Startup vs readiness: liveness shallow; readiness verifies DB (and maybe
  queue) connectivity.

---

## 11. Roadmap: from today to a scalable pipeline

Work in phases; each phase leaves the repo deployable and testable.

### Phase 0 — Foundations (1–2 days)
- [ ] Add tests for current `/ingest` (valid file, 413/415/422 cases,
      metadata validation, index rules).
- [ ] Structured logging middleware with request id; centralized exception
      handlers.
- [ ] Move settings to `pydantic-settings`; add `gcs_bucket`,
      `database_url`, `tasks_queue`, `embedding_provider` settings.
- [ ] Decide response shape after ingestion (`document_id`, `status`).

### Phase 1 — Persistence & object storage
- [ ] SQLAlchemy models + Alembic migrations for `users`, `indexes`,
      `documents`, `chunks` (pgvector).
- [ ] `app/services/storage_service.py`: GCS upload/download abstraction
      (local filesystem adapter for dev).
- [ ] `POST /ingest` stores file + document row (`queued`); sha256 dedupe;
      create/reuse index config.
- [ ] `GET /documents/{id}` status endpoint (scoped to owner).

### Phase 2 — Async worker & extraction/chunking
- [ ] Worker entrypoint (separate Cloud Run service) with task auth check.
- [ ] Queue abstraction: Cloud Tasks producer + local/direct invoker for dev.
- [ ] `extract_service.py` (PDF/MD/TXT → pages/text), `chunking_service.py`
      (recursive + token-aware, uses stored config).
- [ ] Idempotent state machine (`queued → processing → indexed/failed`),
      attempts, error messages.
- [ ] Golden-file tests for extraction/chunking.

### Phase 3 — Embeddings & vector store
- [ ] `embedding_service.py`: provider interface, Vertex AI implementation,
      fake provider, batching, retries/backoff, dimension validation, cache.
- [ ] Chunk + embedding upsert transaction; deterministic chunk IDs;
      delete-then-insert on reprocess.
- [ ] `POST /documents/{id}/reprocess` (re-run with current index config).
- [ ] pgvector HNSW index; retrieval-ready `chunks` table.

### Phase 4 — Scale, reliability, observability
- [ ] Cloud Tasks retry/backoff + rate/concurrency caps + dead-letter path.
- [ ] Per-tenant quotas and fairness; backpressure responses.
- [ ] Metrics, traces, dashboards, alerts, SLOs; load test; worker-kill
      chaos test.
- [ ] Terraform + CI/CD + Cloud Run jobs for migrations/backfills.

### Phase 5 — Retrieval & answer API (next feature)
- [ ] `POST /query` (or `/retrieve`): embed query with index's model, top-k
      pgvector search filtered by index, return chunks + metadata/citations.
- [ ] Optional hybrid (BM25/tsvector + vector) and rerank.
- [ ] Answer generation (Vertex AI Gemini) with grounded prompt, citations,
      streaming via SSE; treat retrieved text as untrusted.

### Phase 6 — Hardening
- [ ] Auth + tenancy end-to-end, per-user index uniqueness enforcement.
- [ ] Malware scanning, deletion/retention endpoints, PII policy.
- [ ] Cost dashboard and quotas; document operational runbooks.

### Suggested new files (follows `docs/project_organisation.md`)
```text
app/models/{user,index,document,chunk}.py
app/db/session.py              # engine/session dependency
app/services/{storage,extract,chunking,embedding}_service.py
app/services/document_service.py
app/workers/ingest_worker.py   # Cloud Run worker entrypoint
app/schemas/document.py
alembic/                       # migrations
infra/                         # terraform
tests/                         # mirrors app/
```

---

## 12. Interview prep: how to talk about this

### The 60-second narrative
> "It's a multi-tenant RAG-as-a-service API. Uploads are validated at the edge
> and stored in GCS, metadata in Postgres, and a Cloud Tasks job drives a
> stateless Cloud Run worker that extracts, chunks, embeds with Vertex AI in
> batches, and upserts into pgvector. The worker is idempotent because task
> delivery is at-least-once. I decoupled upload from processing because
> embedding latency and rate limits would otherwise dominate API latency and
> make retries require re-uploads."

### High-probability questions & strong answers

- **Why not process synchronously?** latency coupling, burst absorption,
  independent scaling, retry without re-upload, no lost work on client timeout.
- **Why Cloud Tasks instead of Pub/Sub?** per-task retry/backoff and explicit
  dispatch-rate/concurrency caps fit per-document work and protect embedding
  quotas; switch to Pub/Sub when you need high fan-out, long retention/ordering,
  or multiple independent consumers (analytics, notifications, reindexing).
- **How do you avoid duplicate chunks on retries?** at-least-once means
  duplicates; deterministic chunk IDs, a claim/lease transition on status,
  delete-then-insert inside one transaction, and short-circuit if already
  `indexed`.
- **What happens with a corrupt/encrypted/scanned PDF?** extraction errors are
  classified; permanent failures mark `failed` and ack the task (no poison-pill
  retries); empty-text PDFs are either rejected with a clear error or routed to
  OCR as a separate capability.
- **Why pgvector and when would you move?** single transactional store, joins
  with tenancy/status, cheap, great for resume scale; move when corpus/query
  volume outgrows a single Postgres (or when you need managed ANN scale) →
  AlloyDB, Vertex AI Vector Search, or Qdrant. Mention index tradeoffs:
  HNSW (fast queries, memory/build cost, high recall) vs IVFFlat (cheaper
  memory, needs training, recall depends on `lists`/`probes`).
- **How does chunking affect quality and cost?** small chunks → precise
  retrieval but fragmented context; large chunks → more context but diluted
  embeddings and higher token cost; overlap preserves boundary context.
  Config is stored per index so experiments are reproducible; token-aware
  chunking beats raw character counts for model limits.
- **How do you handle embedding provider limits?** batch requests, bounded
  concurrency, retry only 429/5xx with jittered backoff, cache by
  `hash(text+model)`, queue-level rate caps, per-tenant fairness, batch
  inference for backfills. Also dimension validation per index.
- **How is multi-tenancy enforced?** auth → user id on every row/query, indexes
  unique per user, ownership check before accepting an index, vector search
  filtered by index ID, least-privilege IAM, optional RLS.
- **How do you secure untrusted documents?** parse-validate, size/page/text
  caps, sandboxed worker, parser CPU/memory/time limits, private buckets,
  signed URLs, malware scanning, and prompt-injection defense at answer time
  (retrieved content is data, not instructions).
- **How do you know it's healthy?** SLO "95% < 5 min to indexed", metrics for
  queue age/depth, status distribution, embedding errors/cost, p95 worker
  latency; traces across API→queue→worker→DB; alerts on DLQ/failed spikes and
  connection saturation.
- **What breaks at 10x or 100x?** at 10x: DB connections and provider quotas
  (pooler, quotas, more queues/partitioning). At 100x: pgvector on one instance
  → dedicated vector store/sharding; Cloud Tasks → Pub/Sub/Kafka with
  partitioned consumers; separate embedding batch pipeline; maybe GKE for
  custom autoscaling; cost governance and fair queuing become product features.

### Tradeoffs to volunteer (shows depth)
- `201` resource-created vs `202` job-accepted for async ingest.
- Single embedding dimension per deployment vs per-index dimensions (pgvector
  typmod limitation).
- Cloud Tasks vs Pub/Sub; Cloud Run vs GKE; pgvector vs managed vector search.
- Storing raw originals (auditability/reprocess) vs cost/retention.
- Strict validation/parse-on-ingest vs fast accept and fail later.

---

## 13. Cost & scale mental model

Rough drivers to monitor (no exact prices needed in an interview — show the
model):

- storage: raw + extracted bytes in GCS (lifecycle old/raw files if needed);
- DB: Cloud SQL instance size (largest fixed cost), vector index memory;
- compute: Cloud Run requests/CPU-seconds for API + workers (scales to zero,
  cap max instances);
- embeddings: **tokens embedded** — the dominant variable cost; cut via dedupe,
  embedding cache, chunk-size discipline, and not re-embedding unchanged docs;
- egress/API: minimal if everything stays in-region.

Scaling levers in order: batch + cache embeddings → queue rate limits and
worker concurrency → DB pooler/instance sizing → partition queues by tenant or
priority → separate vector store → multi-region only if latency/DR requires.

---

## 14. Definition of "done" for the resume version

- Async ingest with idempotent worker, retries, and dead-letter handling.
- Multi-tenant metadata + vector storage in Postgres/pgvector.
- Batched, cached, retry-aware embeddings behind a provider abstraction.
- Deployed on GCP via Terraform + CI/CD (Cloud Run + GCS + Cloud Tasks +
  Cloud SQL + Vertex AI), with auth, quotas, structured logs, metrics, traces,
  and one documented SLO.
- Tests covering validation, extraction/chunking edge cases, idempotency, and
  an end-to-end ingest; load-test results and an architecture diagram to
  discuss.
