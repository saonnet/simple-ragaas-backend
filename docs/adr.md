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

The ingest flow requires files to be at most 10 MB. Checking only after the
upload has been read is too late: multipart parsing buffers the entire request
body (in memory and then a spooled temporary file) before the endpoint handler
runs, so an attacker or misbehaving client can force the service to accept and
buffer far more than 10 MB before rejection. At the same time, the raw HTTP
request body is larger than the file itself because it includes multipart
boundaries, part headers, and the metadata form fields, so applying the exact
10 MB limit to the whole body would reject valid files near the limit.

### Decision

Enforce the size limit in two steps with two different caps:

1. **Transport-level cap on the ingest router** — `APIRouter` is configured
   with `max_body_size=MAX_REQUEST_SIZE`, where
   `MAX_REQUEST_SIZE = MAX_FILE_SIZE + 1 MB` (`MAX_FILE_SIZE` = 10 MB). This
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
2. **Transport cap only, set to 10 MB.** Rejected because multipart overhead
   (boundaries, headers, metadata fields) would cause valid files at or near
   10 MB to be rejected, and the cap would not distinguish the file size from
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
- The 10 MB rule lives in `ingest_service` as the single source of truth;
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
- **Status:** Accepted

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
  (`raw/{user_id}/{index_name}/...`). Renaming an index would orphan or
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
