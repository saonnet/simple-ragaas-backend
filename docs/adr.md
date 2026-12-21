# Architecture Decision Records

This file records significant architecture decisions, the alternatives
considered, and the rationale behind the chosen option.

---

## ADR-001: HTTP APIs live in controllers; no separate views package

- **Date:** 2026-12-16
- **Status:** Accepted

### Context

The project follows an MVC-style layout. An initial scaffold included a
`views/` package containing FastAPI routers, with `controllers/` holding
framework-agnostic business logic. This project is a JSON REST API with no
server-rendered UI, so a dedicated template/view layer is unnecessary.

### Decision

FastAPI routers and endpoint definitions live in `app/controllers/`. Pydantic
models in `app/schemas/` act as the view models that define request/response
shapes. The `app/views/` package was removed.

### Alternatives considered

1. **Keep `views/` for routers (initial scaffolding).** Rejected because it
   adds an extra indirection that does not match FastAPI conventions or the
   project's API-only nature.
2. **Merge routing and business logic in controllers.** Rejected in favour of
   keeping controllers thin; business logic was moved to a service layer
   (see ADR-002).

### Consequences

- Controllers define routes, parse input, delegate to services, and return
  schemas.
- `schemas/` serves as the view-model/serialisation contract.

---

## ADR-002: Business logic belongs in a dedicated service layer

- **Date:** 2026-12-16
- **Status:** Accepted

### Context

Controllers are responsible for HTTP concerns, but business rules (such as
document validation for ingestion) should not be coupled to FastAPI request
handling and should be directly unit-testable.

### Decision

Add `app/services/` where each feature has a `*_service.py` module containing
application/business logic. Controllers call services and map service
exceptions to HTTP responses.

### Alternatives considered

1. **Business logic inside controllers.** Rejected because it couples domain
   rules to the HTTP layer and makes them harder to test and reuse.
2. **Business logic inside models.** Rejected because models should represent
   data/persistence entities, not orchestrate multi-step use cases.

### Consequences

- Controllers remain thin: routing, input parsing, error-to-status mapping.
- Services are framework-agnostic and raise application exceptions defined in
  `app/core/exceptions.py`.
- Schema objects are shared contracts between controllers and services.

### Dependency direction

```text
controllers → services → models / schemas / db / core
```

---

## ADR-003: Two-step file size validation for ingestion

- **Date:** 2026-12-16
- **Status:** Accepted

### Context

The ingest flow requires files to be at most 5 MB. Checking only after the
upload has been read is too late: multipart parsing buffers the entire request
body (in memory and then a spooled temporary file) before the endpoint handler
runs, so an attacker or misbehaving client can force the service to accept and
buffer far more than 5 MB before rejection. At the same time, the raw HTTP
request body is larger than the file itself because it includes multipart
boundaries, part headers, and the metadata form fields, so applying the exact
5 MB limit to the whole body would reject valid files near the limit.

### Decision

Enforce the size limit in two steps with two different caps:

1. **Transport-level cap on the ingest router** — `APIRouter` is configured
   with `max_body_size=MAX_REQUEST_SIZE`, where
   `MAX_REQUEST_SIZE = MAX_FILE_SIZE + 1 MB` (`MAX_FILE_SIZE` = 5 MB). This
   wraps the route in a body-limit middleware and rejects oversized requests
   with `413` before the multipart body is parsed and buffered.
2. **Exact file-size check in the service** — the controller reads at most
   `MAX_FILE_SIZE + 1` bytes from the upload, and
   `ingest_service.ingest_file` rejects `len(content) > MAX_FILE_SIZE` with
   `FileTooLargeError` mapped to `413`. The extra byte is just enough to detect
   that the file overflowed without loading the rest.

The router also sets `form_limits={"max_files": 1, "max_fields": 10}` to bound
the number of multipart parts.

### Alternatives considered

1. **Post-read check only (original implementation).** Rejected because the
   full request body is already buffered by the multipart parser before the
   check runs; it protects the business rule but not memory/disk resources.
2. **Transport cap only, set to 5 MB.** Rejected because multipart overhead
   (boundaries, headers, metadata fields) would cause valid files at or near
   5 MB to be rejected, and the cap would not distinguish the file size from
   metadata size.
3. **Single combined cap on the whole body.** Rejected because the product rule
   is about the file, not the request; a file limit and a request overhead
   allowance need separate constants.
4. **Rely on a reverse proxy/load balancer limit only.** Useful as an
   additional outer layer in production, but rejected as the sole mechanism
   because it is environment-specific, does not measure the file itself, and
   leaves local/test runs unprotected.

### Consequences

- Oversized requests are rejected at the transport layer without buffering the
  full body, while files within the limit are accepted even with multipart
  overhead.
- The 5 MB rule lives in `ingest_service` as the single source of truth;
  `MAX_REQUEST_SIZE` is derived from it so the two limits cannot drift.
- Responses for oversized requests can differ by layer: the middleware returns
  a plain `413 Content Too Large`, while the service check returns a JSON
  `{"detail": ...}` body under `413`.
- The service check remains directly unit-testable; the transport cap requires
  integration tests against the router.
- A reverse proxy or CDN body limit should still be configured in production
  as an outer defense-in-depth layer.

---

## ADR-004: Fixed embedding dimensions and storing chunk data with its embedding

- **Date:** 2026-12-16
- **Status:** Superseded by ADR-010

### Context

The ingest pipeline extracts text from uploaded documents, splits it into
chunks, embeds each chunk, and persists the results for retrieval. The initial
API contract allowed clients to send an optional `embedding_dimensions` value
per ingest request, implying configurable vector dimensions per index.

The planned vector store is Postgres with pgvector, where the straightforward
storage shape is a `chunks` table with a typed `vector(N)` embedding column
alongside the chunk text and metadata. pgvector's `vector(N)` column has a
fixed dimension: supporting multiple dimensions in one table requires an
untyped `vector` column plus per-dimension partial expression indexes (or
separate tables/collections), and queries must repeat the exact cast and
filters to use those indexes. Arbitrary client-provided dimensions would also
require DDL whenever a new dimension appears.

For this project's scope, simplicity and a clean indexed schema matter more
than per-request dimension flexibility.

### Decision

1. **Fixed embedding dimensions.** The embedding dimension is fixed per
   deployment and determined by the configured embedding model. Remove
   `embedding_dimensions` from `POST /ingest` (`docs/functionalities.md`,
   `IngestMetadata`) and from the ingest service/result. Clients may still
   name an `embedding_model`, but the dimension is an operational/deployment
   setting, not a request parameter. The database uses a typed
   `chunks.embedding vector(N)` column where `N` matches the configured model,
   and the worker validates that the embedding provider returns vectors of
   length `N`.
2. **Store chunk text, metadata, and embedding together in `chunks`.** Each
   row keeps `content`, `token_count`, citation `metadata` (page/heading/
   offsets), and `embedding`. The raw uploaded document remains in object
   storage (GCS) and is referenced from `documents`; `chunks` holds the
   extracted, retrieval-ready data.

### Why store chunk info with the embedding

- **Single-query retrieval:** one row provides text, citation metadata, and
  similarity score — no second lookup/fetch from object storage.
- **Transactional consistency:** chunk text and its vector are written,
  reprocessed, and deleted together; no dual-write drift.
- **Re-embedding/migration:** embeddings can be rebuilt from stored chunk text
  without re-downloading or re-parsing the original PDF.
- **Citations and hybrid search:** stored text/metadata enables page/heading
  citations and later lexical search (e.g., `tsvector`/GIN) against the same
  rows.
- **Debuggability:** we can inspect exactly what text produced which vector.
- **Fit for scale:** large text values are TOASTed by Postgres; at resume
  scale, keeping text next to the vector is the standard pgvector pattern.

### Alternatives considered

1. **Configurable dimensions via an untyped `vector` column.** Store
   `embedding vector` and create partial expression HNSW indexes per
   `(embedding_model, embedding_dimensions)`:
   `CREATE INDEX ... USING hnsw ((embedding::vector(1536)) vector_cosine_ops)
   WHERE embedding_model = ... AND embedding_dimensions = 1536`. Rejected for
   the initial version: each supported dimension needs DDL, queries must repeat
   the cast and `WHERE` predicate or fall back to sequential scans, and it
   adds schema and test complexity without a current product need.
2. **Separate `chunk_embeddings` table.** Keep text in `chunks` and store
   `(chunk_id, model, dimensions, embedding)` rows. Rejected for the initial
   version because it adds a join and more moving parts; it is the migration
   path if multiple embeddings per chunk or multiple dimensions are needed.
3. **Store only vectors in the DB and chunk text in object storage.** Rejected:
   retrieval would need extra fetches, transactional consistency and hybrid
   search become harder, and debugging requires reconstructing text from
   storage.
4. **External vector store instead of pgvector.** Rejected at current scale
   because it introduces another service and dual-write/consistency concerns;
   kept as a scale-out option.
5. **Accept arbitrary `embedding_dimensions` from clients.** Rejected because
   it couples storage DDL to untrusted input and forces per-dimension
   indexing.

### Consequences

- API and docs no longer expose `embedding_dimensions`; the configured model
  defines the dimension. Changing model/dimension later requires re-embedding
  (and a schema/migration step for the column type).
- The retrieval query embeds the query with the same configured model as the
  index; mismatched dimensions are prevented at write time.
- One embedding per chunk is supported; **multiple embeddings/dimensions per
  chunk are not** in this design.

### How things change at scale / with multiple chunk dimensions

- **Multiple embedding models or dimensions per chunk:** split embeddings out
  into `chunk_embeddings(chunk_id, model, dimensions, embedding)` with an
  untyped `vector`, a primary key on `(chunk_id, model, dimensions)`, and one
  partial expression HNSW index per supported `(model, dimensions)` pair
  (queries repeat the cast + filters). `chunks` keeps text/metadata. New models
  become new rows, not `ALTER COLUMN TYPE`/backfills of the text table.
  Alternatively, use one table/collection per dimension.
- **Dimension/index limits:** pgvector HNSW/IVFFlat indexes on `vector` support
  at most 2,000 dimensions; above that, index a `halfvec` cast (up to 4,000)
  or use binary quantization/Matryoshka truncation, or use an external vector
  store.
- **Volume:** at 10x documents, keep the single table and tune HNSW/partition
  by `index_id` if needed; at 100x, move vectors to a dedicated store
  (e.g., Qdrant or Vertex AI Vector Search) while keeping text/metadata in
  Postgres, or shard by tenant/index. Dual-write consistency then moves into
  the pipeline (outbox/idempotent indexing).

---

## ADR-005: Integer IDs for users, UUIDs for other resources

- **Date:** 2026-12-19
- **Status:** Accepted

### Context

The `users` table was specified with an integer primary key (`id int unique
primary indexed`), while the wider data model includes resources such as
indexes, documents, and chunks. Those resources have different identity
requirements: users are internal, long-lived rows referenced by many child
tables, whereas indexes/documents/chunks are created by API requests and
background workers and may be exposed in URLs, queue messages, and
deterministic IDs.

A single ID strategy for every table would force a trade-off that fits neither
side well: all-integer IDs are compact but enumerable and require database
coordination to generate in workers; all-UUID IDs are safe to expose and can be
generated anywhere but make every user foreign key and index larger.

### Decision

Use **integer (`SERIAL`) primary keys for `users`**, and **UUID primary keys
for the other resource tables** (`indexes`, `documents`, `chunks`).

- `users.id` is `serial` (integer, auto-incrementing, unique via the primary
  key). Child tables reference it with an `int` foreign key (`user_id`).
- `indexes.id`, `documents.id`, and `chunks.id` are `uuid`.
- Foreign keys between those resource tables stay `uuid`
  (`documents.index_id`, `chunks.document_id`, `chunks.index_id`).
- UUIDs are generated by the database or application/worker as appropriate;
  chunk IDs may be deterministic UUIDv5 values derived from
  `(document_id, chunk_index)` to keep reprocessing idempotent.

### Alternatives considered

1. **Integer IDs for every table.** Rejected: resource IDs would be
   enumerable/guessable when exposed in APIs, leak row counts, and worker-side
   ID generation would require a database round-trip or a shared sequence,
   which complicates distributed/async processing.
2. **UUIDs for every table, including `users`.** Rejected: it contradicts the
   explicit users schema, enlarges every `user_id` foreign key and its indexes
   (16 bytes vs 4), and provides little benefit because user IDs are internal
   and authorization—not ID secrecy—is the security boundary.
3. **Mixed IDs chosen per table ad hoc.** Rejected: a documented rule
   (internal identity → integer, externally visible/generated resource →
   UUID) keeps the schema predictable and avoids accidental type mismatches
   between primary and foreign keys.

### Consequences

- User foreign keys are compact and joins on `user_id` stay cheap.
- Resource IDs can be generated without database coordination, are
  non-enumerable when exposed, and support deterministic chunk IDs for
  idempotent retries.
- The schema intentionally mixes ID types: `users.id` is `integer` while
  `indexes.id`/`documents.id`/`chunks.id` are `uuid`. Foreign keys must match
  their referenced primary key type (`user_id int`, `index_id uuid`,
  `document_id uuid`).
- `SERIAL` caps users at roughly 2.1 billion rows; if that ever becomes a
  concern, migrate `users.id` to `BIGSERIAL`/`BigInteger` (and the `user_id`
  columns with it) in a single migration.
- UUIDv4 values are random, which can fragment B-tree indexes at very high
  insert rates; UUIDv7/ULID or database-generated UUIDs can be adopted later
  without changing the ID type.

---

## ADR-006: Index configuration is immutable after creation

- **Date:** 2026-12-20
- **Status:** Accepted

### Context

An index owns the configuration that gives its data meaning: the embedding
model, the embedding dimensions, and (going forward) the chunking defaults.
Documents and chunks are processed against that configuration, and retrieval
embeds the user's query with the same model before comparing it to the stored
vectors.

Allowing these properties to be updated in place raises questions the current
system cannot answer safely:

- Existing chunk vectors were produced by the old model/dimensions. Changing
  either silently makes old vectors incomparable with new query embeddings, so
  similarity search returns meaningless results until every chunk is
  re-embedded.
- The dimension is part of the storage type (`vector(N)`). Changing it is a
  DDL change plus a full rewrite of the chunk table, not a metadata update.
- `index_name` is part of the S3 object key
  (`user_content/{user_id}/{index_name}/...`). Renaming an index would orphan or
  misattribute every stored object unless storage keys move to the stable
  `indexes.id`.
- Index configuration is a reproducibility contract: clients, retrieval, and
  background workers must be able to assume it stays stable while documents
  are ingested and queried.

### Decision

Treat an index as an **immutable configuration container**. It is created with
its embedding model and dimensions and those values never change.

- `POST /index` is the only endpoint that writes configuration.
- `GET /index` and `DELETE /index` are the only other operations; there is no
  `PATCH`/`PUT`.
- Changing configuration means creating a new index (for example
  `my-index-v2`) and ingesting or reprocessing the documents there.

### Alternatives considered

1. **Allow `PATCH /index` to change model/dimensions.** Rejected: it would
   leave existing vectors in a different space, so the endpoint could not be
   correct without synchronously re-embedding every chunk and altering the
   `vector(N)` column. That is a reindex job, not a metadata update.
2. **Allow in-place change with a "stale" marker until reindexed.** Rejected
   for now: it pushes a mixed-state index onto retrieval and clients, and adds
   status tracking that is not needed while the pipeline is still being built.
3. **Allow renaming only.** Deferred: `index_name` currently appears in S3
   object keys, so renaming requires switching storage keys and references to
   the stable `indexes.id` UUID first. Once that is done, a rename-only
   operation can be added without touching embedding data.
4. **Versioned configuration rows with an "active" pointer.** Rejected as
   premature: it duplicates the create-new-index workflow and complicates
   every query for a capability no client has asked for yet.

### Consequences

- Index semantics are simple: an index ID always maps to exactly one embedding
  space and one set of processing defaults, so retrieval never has to check
  which model a chunk was embedded with.
- Configuration changes are explicit and auditable: a new index is created and
  documents are re-ingested/reprocessed, which naturally re-embeds everything.
- Clients cannot "fix" an index in place; they must create a new one and
  migrate. This is a deliberate trade of convenience for correctness.
- Renaming and any future reindex-in-place workflow remain possible later,
  provided storage keys reference `indexes.id` and re-embedding is handled as
  a tracked background job rather than a synchronous request.

---

## ADR-007: Increment `indexes.document_count` after successful document ingestion

- **Date:** 2026-12-20
- **Status:** Accepted

### Context

`indexes.document_count` serves two purposes: it is returned by `GET /index`,
and it enforces the per-index document cap (`MAX_DOCUMENTS_PER_INDEX`,
configurable, default 20). An earlier implementation reserved a slot by
incrementing `document_count` *before* uploading the file to S3 and decremented
it if the upload failed.

Reserving a slot up front makes failure paths responsible for compensating the
count. If the process crashes or the compensating update fails after the
increment, the count drifts upward and permanently consumes capacity even
though no document exists. It also exposes a count for an upload that has not
succeeded yet.

At the same time, the limit must still hold under concurrent requests, and an
uploaded S3 object must not be left behind when persistence fails or when a
concurrent request consumes the last slot.

### Decision

Increment `document_count` only **after** the file upload succeeds and the
document row is persisted, and do the insert and increment in one transaction:

1. Validate the index ownership, file, chunking configuration, and request
   metadata.
2. Pre-check the limit and duplicate content for fast rejection before
   uploading.
3. Upload the file to S3.
4. In a single database transaction:
   - atomically increment `document_count` with a conditional update
     (`WHERE document_count < MAX_DOCUMENTS_PER_INDEX RETURNING ...`);
   - insert the `documents` row with `status = "queued"` and its metadata
     (`filename`, `content_type`, `size_bytes`, `s3_uri`, `sha256`);
   - commit both together.
5. If the transaction fails (limit race, duplicate race, or database error),
   roll back so neither the row nor the count change persists, and delete the
   just-uploaded S3 object on a best-effort basis. Duplicate-content failures
   do not delete the object because the key is shared with the existing
   document.

"Successful ingestion" here means the document was uploaded and accepted into
the queue. Full text extraction, chunking, and embedding are handled by a
future worker; if the count should later mean only fully indexed documents, the
cap must be enforced against document rows in non-failed states instead.

### Alternatives considered

1. **Reserve a slot before upload and release it on failure (previous
   implementation).** Rejected: it mutates the count for work that has not
   succeeded, requires compensating updates on every failure path, and can
   drift permanently if the process dies between reserve and release.
2. **Increment after upload in a separate transaction from the document
   insert.** Rejected: a crash between the two commits can leave a count
   without a document or a document without a count.
3. **Increment only when the worker marks the document `indexed`.** Deferred:
   it makes queued documents invisible to the cap, so a client could queue more
   than the limit; the cap would have to count document rows rather than rely
   on `document_count`. Worth revisiting once the worker pipeline exists.
4. **Check the count with a `SELECT` and increment later.** Rejected: two
   concurrent requests can both observe a free slot and exceed the cap. The
   conditional `UPDATE` makes the check and increment atomic.

### Consequences

- Failed validation, duplicate content, and failed S3 uploads never change
  `document_count`; there is no reservation or compensation on those paths.
- The document row and count stay consistent because they commit or roll back
  together.
- The per-index cap holds under concurrency without relying on application
  locks.
- Cleanup of an uploaded object after a post-upload failure is best-effort; a
  crash between S3 upload and the database commit can still leave an orphaned
  object, which object-lifecycle rules or a reconciliation job can clean up.
- Duplicate content within an index is rejected (`409`) via
  `unique(index_id, sha256)` without changing the count.
- If documents are later deleted or marked failed, explicit count-maintenance
  logic will be needed.

---

## ADR-008: Use `pypdf` for PDF text extraction instead of PyMuPDF

- **Date:** 2026-12-20
- **Status:** Accepted

### Context

The ingestion worker extracts text page-by-page from uploaded PDFs so chunks can
later carry page numbers for citations. Ingested files are capped at 5 MB and
processed asynchronously, so extraction does not need to be the fastest
possible implementation, but it must be reliable, deployable without system
dependencies, and safe to ship in a hosted service.

The main candidates were `pypdf`, PyMuPDF (`fitz`), and `pdfplumber`.
The deciding constraint was **licensing**: the service may be hosted or offered
commercially, so a permissively licensed library is strongly preferred over a
copyleft dependency.

### Decision

Use **`pypdf`** for PDF text extraction, primarily because it is
**BSD-3-Clause licensed** and therefore safe for hosted/commercial use without
copyleft obligations. It also happens to be pure Python with no native
dependencies and provides the page-by-page API we need:

- Open the PDF with `PdfReader(BytesIO(content))`.
- Reject encrypted PDFs unless the empty password decrypts them.
- Extract each page with `page.extract_text()`, normalize the text, and keep
  1-based page numbers.
- Enforce caps (`MAX_PDF_PAGES`, `MAX_EXTRACTED_CHARS`) and run extraction in a
  worker thread from the async worker.

### Alternatives considered

1. **PyMuPDF (`fitz`).** Rejected primarily because of **licensing**:
   PyMuPDF is AGPL-3.0 or requires a paid commercial license from Artifex.
   Since this project is a network service that may be hosted or offered
   commercially, AGPL adds copyleft obligations we do not want to take on at
   this stage. Native binaries and deployment surface are secondary downsides.
   PyMuPDF is faster and has stronger layout handling, but that advantage does
   not justify the licensing tradeoff for 5 MB files processed asynchronously.
2. **`pdfplumber`.** Deferred. It has better layout and table extraction than
   `pypdf`, but it is heavier (built on `pdfminer.six`) and slower. For basic
   page-level text extraction, `pypdf` is sufficient; we can revisit if layout
   fidelity becomes a quality issue.
3. **`pypdf`.** Chosen: pure Python with no native/system dependencies, BSD-3
   licensed, simple to install and deploy in containers/CI, and provides the
   page-by-page API needed for citation metadata.

### Consequences

- The project avoids AGPL/commercial licensing obligations from PyMuPDF; this
  is the primary reason for the choice.
- No native libraries or system packages are needed to extract PDFs.
- Extraction is slower than PyMuPDF on large or complex PDFs, but this is
  acceptable because extraction runs in the background, files are limited to
  5 MB, and page/character caps bound the work.
- Some complex PDF layouts or encodings may extract with less layout fidelity
  than PyMuPDF would provide. The extraction logic is isolated in
  `app/services/extraction_service.py`, so swapping the backend later is
  contained if quality requirements change.
- Scanned/image-only PDFs still produce no text and fail with a clear error;
  OCR is out of scope.

---

## ADR-009: Do not OCR images inside PDFs in the initial extraction pipeline

- **Date:** 2026-12-20
- **Status:** Accepted

### Context

Uploaded PDFs can contain embedded text, raster images, or a mix of both.
`pypdf` only extracts embedded text; it does not render PDF pages or perform
OCR. Supporting image content would require an OCR backend and, for local OCR,
a PDF renderer plus native system dependencies. It also adds per-page cost and
latency, and requires decisions about caps, retries, and how to represent
OCR-derived text.

### Decision

For the current extraction step, **images inside PDFs are not handled**:

- Only embedded text is extracted, page by page.
- Image-only pages produce empty text but remain in the page list with their
  page number; chunking is expected to skip empty pages.
- Mixed PDFs succeed using only their text pages; content inside images,
  screenshots, or scanned figures is ignored.
- Fully scanned/image-only PDFs fail with
  `No extractable text found in PDF (possibly scanned; OCR is not supported)`
  and, after the configured 3 attempts, are marked `failed`.

The planned later extension is an OCR fallback for empty pages, likely using
Amazon Textract because files are already stored in S3, with per-document OCR
page caps and metadata such as `extraction_method: "ocr"`.

### Alternatives considered

1. **OCR every page with Amazon Textract now.** Deferred: adds per-page cost,
   latency, and AWS setup before the core pipeline is complete; text PDFs do
   not need it.
2. **Local Tesseract plus a PDF page renderer.** Deferred: avoids API cost but
   introduces native dependencies and renderer licensing/deployment review.
3. **Use a multimodal/vision model.** Deferred: expensive and
   non-deterministic; better suited to diagrams/screenshots later than as the
   first OCR mechanism.
4. **Extract embedded images without OCR.** Rejected: image bytes are not
   useful for text retrieval/chunking.

### Consequences

- Scanned PDFs are not searchable and end in `failed`; clients get a clear
  extraction error.
- Mixed PDFs can be partially indexed, containing only text that `pypdf` can
  extract; users may miss information that exists only in images.
- The pipeline stays lightweight and dependency-free for now.
- The extraction service is isolated so an OCR fallback can be added later
  without changing the ingest API or queue contract.

---

## ADR-010: Variable-dimension embeddings use an unconstrained `vector` column with per-dimension partial HNSW indexes

- **Date:** 2026-12-21
- **Status:** Accepted
- **Supersedes:** ADR-004 (physical storage decision only)

### Context

Embedding configuration belongs to an index and is immutable after creation
(ADR-006): `indexes.embedding_model` and `indexes.embedding_dimensions` are the
source of truth, and every document/chunk in an index is embedded with that
model and dimension. The OpenAI `text-embedding-3-small` model supports
`256`, `512`, `1024`, and `1536` dimensions, so different indexes may
legitimately store vectors of different lengths.

pgvector has a physical constraint: a `vector(N)` column has a fixed dimension,
and an HNSW index requires a fixed dimension. A single `chunks` table cannot use
one typed `vector(N)` column for indexes with different dimensions. The design
must therefore choose between:

- one unconstrained `vector` column with per-dimension indexes;
- separate tables/columns per dimension; or
- forcing every index to one dimension.

ADR-004 chose a single fixed dimension and a typed `vector(N)` column. That no
longer matches the product: the API allows per-index dimensions, and the
embedding model exposes several supported sizes. This ADR records the physical
storage decision for the current variable-dimension model.

### Decision

1. **`chunks.embedding` is an unconstrained `vector` column.** It stores the
   vector exactly as returned by the provider, with no padding or truncation.
2. **`chunks.embedding_dimensions` is a denormalized integer copied from the
   owning index at write time.** It is **not** configuration and is not the
   source of truth; `indexes.embedding_dimensions` remains authoritative. The
   worker validates that the two match before inserting chunks. The column
   exists because a pgvector partial index predicate must reference a column on
   the same table; it cannot join to `indexes`.
3. **A check constraint enforces vector length consistency:**
   `CHECK (vector_dims(embedding) = embedding_dimensions)`.
4. **One partial HNSW index per supported dimension**, using cosine distance:
   ```sql
   CREATE INDEX chunks_embedding_256_hnsw
   ON chunks USING hnsw ((embedding::vector(256)) vector_cosine_ops)
   WHERE embedding_dimensions = 256;

   CREATE INDEX chunks_embedding_512_hnsw
   ON chunks USING hnsw ((embedding::vector(512)) vector_cosine_ops)
   WHERE embedding_dimensions = 512;

   CREATE INDEX chunks_embedding_1024_hnsw
   ON chunks USING hnsw ((embedding::vector(1024)) vector_cosine_ops)
   WHERE embedding_dimensions = 1024;

   CREATE INDEX chunks_embedding_1536_hnsw
   ON chunks USING hnsw ((embedding::vector(1536)) vector_cosine_ops)
   WHERE embedding_dimensions = 1536;
   ```
   Each index only contains rows for its dimension, so the cast is safe and the
   index stays compact.
5. **Retrieval reads the index dimension and repeats the exact cast and
   predicate.** The dimension is validated against the fixed supported set
   before it is used to build SQL:
   ```sql
   SELECT id, document_id, content, metadata,
          embedding::vector(1536) <=> :query_vector AS distance
   FROM chunks
   WHERE index_id = :index_id
     AND embedding_dimensions = 1536
   ORDER BY embedding::vector(1536) <=> :query_vector
   LIMIT :k;
   ```
   Repeating both the cast and the `embedding_dimensions` predicate is required
   for the planner to use the matching partial HNSW index. Without them, the
   query falls back to an exact sequential scan.
6. **Filtered ANN queries use iterative index scans when available.** The
   partial HNSW index is shared by all indexes with the same dimension. A query
   filters by `index_id` after HNSW candidate generation, which can reduce
   recall or return fewer than `k` rows when the target index owns a small
   share of the indexed rows. pgvector 0.8+ supports iterative index scans to
   continue scanning until enough filtered rows are found:
   ```sql
   SET LOCAL hnsw.iterative_scan = relaxed_order;  -- or strict_order
   SET LOCAL hnsw.max_scan_tuples = 20000;
   ```
   The default is `off`. `relaxed_order` is faster but may return results
   slightly out of exact distance order; `strict_order` preserves exact
   distance order while continuing to scan.
7. **Exact search remains a supported fallback.** If the dimension is not in the
   indexed set, or the planner cannot use the partial index, the same query
   without the cast still works using pgvector's exact distance operator; it is
   slower but correct.

### Alternatives considered

1. **One typed `vector(1536)` column and force every index to 1536 dimensions.**
   Rejected: it removes a supported product capability (256/512/1024) and would
   require changing the index API or padding vectors.
2. **Separate embedding tables per dimension** (for example
   `chunk_embeddings_1536`). Rejected for the initial implementation: it keeps
   HNSW simple but adds a join, four parallel tables, and dimension-dependent
   application code. It remains a viable migration if dimensions or embedding
   models multiply.
3. **Generated `vector(N)` columns per dimension**, populated only when
   `vector_dims(embedding) = N`, with an HNSW index on each generated column.
   Rejected: it works, but stores a second copy of every vector and adds a
   column/index for every supported dimension. The denormalized integer plus
   partial index achieves the same query behavior with one vector copy.
4. **Unconstrained `vector` column with no ANN index (exact search only).**
   Rejected as the default: it is simple and always correct, but scans every
   chunk in the index and does not meet the intended retrieval latency at scale.
   It is retained as a fallback.
5. **Zero-pad all vectors to 1536 dimensions and use one typed column.**
   Rejected: cosine/L2/inner-product results are preserved by zero padding, but
   it wastes storage for smaller dimensions and makes the stored vector no
   longer match the index's declared dimension.
6. **External vector store.** Deferred: pgvector keeps chunk text, metadata, and
   vectors transactionally consistent in one database; an external store adds a
   second system and dual-write/consistency concerns.

### Consequences

- Each chunk stores exactly one vector plus a 4-byte dimension discriminator;
  no vector duplication and no padding.
- The `chunks.embedding_dimensions` value must be written from the owning
  index and kept consistent. The application validates it and the database
  check constraint rejects mismatched vectors.
- Adding a new supported dimension requires a migration that adds a partial
  HNSW index (and a new value in the application's allowed set). Removing a
  dimension requires dropping its index.
- The storage cast is lossless for matching rows (`embedding::vector(N)` keeps
  the same float4 values and dimensions); accuracy loss comes only from HNSW
  being approximate, not from the unconstrained column.
- HNSW indexes trade recall for speed. Relevant settings:
  - `m` (default 16): maximum graph connections per node; higher improves
    recall but increases memory and build time.
  - `ef_construction` (default 64): candidate list during build; higher builds
    a better graph but slows ingestion/index creation.
  - `hnsw.ef_search` (default 40): candidate list at query time; higher improves
    recall but increases query latency. Tune per workload.
  - `hnsw.iterative_scan` (default `off`): enables continued scanning when a
    post-index filter such as `index_id` removes candidates; use
    `relaxed_order` or `strict_order` for selective filters.
  - `hnsw.max_scan_tuples` (default 20000): bounds the iterative scan work.
  - Index creation is memory-hungry; size `maintenance_work_mem` accordingly.
- Filtering by `index_id` happens after HNSW candidate generation; with many
  indexes sharing one dimension, a selective index can return fewer than `k`
  rows unless iterative scanning is enabled. Partitioning by `index_id` or
  moving to a dedicated vector store removes this post-filter issue at scale.
- HNSW on `vector` supports up to 2,000 dimensions in pgvector; the largest
  supported dimension here is 1,536, so no `halfvec` cast is needed.
- Retrieval SQL must be built from the validated index dimension; never
  interpolate an unvalidated client-supplied dimension into the cast.
- ADR-004 is superseded for physical storage. ADR-006's immutability rule still
  applies: changing an index's model or dimension means creating a new index
  and re-embedding, not altering chunks in place.
- At larger scale, partition `chunks` by `index_id` or dimension, tune HNSW, or
  move vectors to a dedicated store while keeping text/metadata in Postgres.

