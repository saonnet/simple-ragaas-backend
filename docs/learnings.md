# Learnings

A running log of questions and answers from project discussions. Entries are
appended chronologically with the question and the answer given.

---

## Ingest service: leading underscore in function names

### Question

Why do method names in `ingest_service.py` start with `_`? How are they
different from names that don't start with `_`?

### Answer

In `app/services/ingest_service.py`, functions like `_validate_extension` and
`_validate_content` are prefixed with a single underscore to mark them as
**internal/private helpers** of the module. `ingest_file` has no underscore
because it is the module's **public entry point**, called by the controller.

Key points:

- It is a naming convention, not enforced by Python. Calling
  `_validate_extension` from outside the module still works, but it signals
  that external code should not depend on it.
- Tools such as IDEs, linters, and type checkers treat `_`-prefixed names as
  private and may warn on external usage.
- `from module import *` skips underscore-prefixed names.
- These are module-level functions, so there is no class name-mangling. Name
  mangling only applies to double-underscore attributes (`__name`) inside a
  class.
- The intent is to keep the service's public API small: callers use
  `ingest_file`; validation details can be refactored without breaking other
  modules.

---

## Ingest controller: `File(...)` and `Form(...)`

### Question

Why are `File(...)` and `Form(...)` used in the ingest controller's method
arguments? What is the significance of `...`?

### Answer

`File(...)` and `Form(...)` tell FastAPI that the endpoint expects
`multipart/form-data` instead of JSON. FastAPI uses these markers to:

- Parse the uploaded file into an `UploadFile` object (`File(...)`).
- Read a regular form field from the multipart body (`Form(...)`).
- Generate correct OpenAPI documentation for file uploads and form fields.

The `...` is Python's `Ellipsis` literal, used by FastAPI/Pydantic as the
marker for a **required** field. So:

- `file: UploadFile = File(...)` — the `file` upload is required; omitting it
  returns a `422` validation error.
- `index_name: str = Form(...)` — the `index_name` form field is required;
  omitting it returns a `422` validation error.

For an optional field, a default value is supplied instead, e.g.
`index_name: str = Form("default")` or `File(None)` for an optional upload.
`File(...)` and `Form(...)` also require the `python-multipart` package, which
provides multipart form parsing for FastAPI.

---

## Ingest endpoint: validations on file upload

### Question

What validations are performed when a client uploads a file to `POST /ingest`,
where do they live, and what status codes do they return?

### Answer

Validation happens at three layers: transport limits on the router, metadata
validation in the Pydantic schema, and file validation in the service.

**Transport / router level** (`app/controllers/ingest_controller.py`):

- `max_body_size=MAX_REQUEST_SIZE` (5 MB file limit + 1 MB overhead = 6 MB)
  rejects oversized request bodies before the handler runs → `413`.
- `form_limits={"max_files": 1, "max_fields": 10}` caps the multipart form at
  one file and ten text fields → `400` when exceeded.

**Metadata level** (`IngestMetadata` in `app/schemas/ingest.py`, validated by
FastAPI/Pydantic before the handler runs, failures → `422`):

- `index`: required, trimmed, 1–64 chars, `^[a-z0-9_-]+$`.
- `chunking_configuration`: optional JSON string parsed into
  `ChunkingConfiguration`; `chunk_overlap >= 0`, `chunk_size > 0`, delimiter
  list of strings, unknown keys forbidden.
- `embedding_model`: optional, blank strings rejected, trimmed.
- `embedding_dimensions`: optional, must be a positive integer.

**File level** (`app/services/ingest_service.py`, in this order):

| Check | Rule | Error / status |
| --- | --- | --- |
| Filename | Stored filename must be non-empty after stripping | `InvalidRequestError` → 422 |
| Extension | Lowercased suffix must be `.pdf`, `.md`, or `.txt` | `UnsupportedFileTypeError` → 415 |
| Size | `len(content) > 5 * 1024 * 1024` (5 MB) | `FileTooLargeError` → 413 |
| PDF content | Must start with magic bytes `%PDF-` | `InvalidFileContentError` → 422 |
| MD/TXT content | Must decode as strict UTF-8 | `InvalidFileContentError` → 422 |

The controller reads at most `MAX_FILE_SIZE + 1` bytes
(`await file.read(ingest_service.MAX_FILE_SIZE + 1)`), so the overflow check
never requires buffering more than 5 MB + 1 byte in the handler. Checks run
cheapest-first (filename → extension → size → content). The service raises
domain exceptions and the controller maps them to HTTP status codes; all
metadata/Pydantic failures use FastAPI's standard `422` validation error shape,
while service failures return `{"detail": "..."}`. File size uses two layers of
protection (see [ADR-003](adr.md#adr-003-two-step-file-size-validation-for-ingestion)).

---

## Hash vs checksum

### Question

How is file hash different from checksum?

### Answer

https://www.baeldung.com/cs/hash-code-vs-checksum

---

## PostgreSQL `SERIAL` and its MySQL equivalent

### Question

What is the `SERIAL` property in PostgreSQL, and what is its equivalent in
MySQL?

### Answer

`SERIAL` is not a real PostgreSQL data type. It is a shorthand accepted in
`CREATE TABLE` for an auto-incrementing integer backed by a sequence. Writing:

```sql
id SERIAL
```

expands to roughly:

```sql
CREATE SEQUENCE users_id_seq;

CREATE TABLE users (
    id integer NOT NULL DEFAULT nextval('users_id_seq')
);

ALTER SEQUENCE users_id_seq OWNED BY users.id;
```

Every insert that omits `id` takes the next sequence value (1, 2, 3, ...).
Key points:

- The real column type is `integer` (4 bytes, up to ~2.1 billion); `SERIAL`
  only adds the sequence-backed default.
- Rolled-back inserts still consume sequence values, so IDs can have gaps.
- Variants: `SMALLSERIAL` (2 bytes), `SERIAL` (4 bytes), `BIGSERIAL` (8 bytes).
- Postgres 10+ also supports the SQL-standard
  `GENERATED BY DEFAULT AS IDENTITY`, which SQLAlchemy can emit with
  `mapped_column(Identity())`.
- `PRIMARY KEY` already provides the unique constraint and index, so an
  explicit `unique=True`/`index=True` on `id` is redundant.

**MySQL equivalent:** the `AUTO_INCREMENT` column attribute on an integer
column, which is normally the primary key:

```sql
CREATE TABLE users (
    id INT NOT NULL AUTO_INCREMENT,
    PRIMARY KEY (id)
) ENGINE=InnoDB;
```

Differences and gotchas:

- MySQL also has a `SERIAL` keyword, but it is **not** the same as Postgres
  `SERIAL`: in MySQL it means
  `BIGINT UNSIGNED NOT NULL AUTO_INCREMENT UNIQUE` (64-bit, unsigned, and it
  adds its own unique constraint).
- `AUTO_INCREMENT` must be indexed, and a table can have only one such column.
- It is a table/engine property, not a separate sequence object like
  `users_id_seq`; InnoDB (MySQL 8.0+) persists the counter across restarts.
- Gaps are normal (rolled-back inserts, or replication settings such as
  `auto_increment_increment`/`auto_increment_offset`).
- Use `BIGINT UNSIGNED AUTO_INCREMENT` for a larger range. MySQL does not
  support the SQL-standard `GENERATED ... AS IDENTITY` syntax.
- SQLAlchemy emits the right DDL per dialect:
  `Mapped[int] = mapped_column(primary_key=True)` becomes `SERIAL` on
  PostgreSQL and `INTEGER ... AUTO_INCREMENT` on MySQL; `BigInteger` maps to
  `BIGSERIAL`/`BIGINT`.

---

## Google Cloud service account

### Question

What is a Google Cloud service account, and how does this project use one for
Google Cloud Storage?

### Answer

A **service account** is a non-human Google Cloud identity (an IAM principal)
that belongs to a project and is used by applications, VMs, containers, or
workers instead of a person. It has an email address of the form
`name@PROJECT_ID.iam.gserviceaccount.com`, can be granted IAM roles just like a
user, and has no interactive login/password.

Think of it as two separate things:

- **Identity:** the service account itself (`name@project.iam.gserviceaccount.com`).
- **Permissions:** IAM role bindings on resources (for example
  `roles/storage.objectAdmin` on a bucket, or `roles/storage.objectCreator` for
  upload-only).

A service account can authenticate in two main ways:

1. **Service account key (JSON file)** — contains the account's
   `client_email`, `project_id`, and a private key. Applications sign a JWT
   with the private key to obtain short-lived OAuth access tokens. Keys are
   long-lived secrets: if leaked, anyone can impersonate the account until the
   key is revoked, so download only when needed, store outside the repo
   (`.env` only stores its path), restrict file permissions, and rotate/delete
   unused keys.
2. **Application Default Credentials (ADC) / attached identity** — the
   application obtains tokens from the environment without a key file:
   - `GOOGLE_APPLICATION_CREDENTIALS` points to a credentials JSON file; or
   - `gcloud auth application-default login` creates local user ADC; or
   - on GCP compute (Cloud Run, GCE, GKE with Workload Identity), the metadata
     server supplies short-lived tokens for the attached service account.

ADC searches in that order. This is the preferred production approach because
there is no long-lived key to leak: attach the service account directly to the
Cloud Run service/revision and let the client library use ADC.

**In this project:**

- `app/core/config.py` exposes `GCS_BUCKET_NAME`, optional `GCS_PROJECT_ID`,
  and optional `GCS_CREDENTIALS_PATH`.
- `app/services/storage_service.py` creates the client lazily:
  - if `GCS_CREDENTIALS_PATH` is set, it loads that service-account JSON key
    via `storage.Client.from_service_account_json(...)`;
  - otherwise it constructs `storage.Client()` with no explicit credentials,
    which uses **ADC**.
- The service account needs permission on the bucket, e.g.
  `roles/storage.objectCreator` for upload-only or
  `roles/storage.objectAdmin` if objects will be overwritten/deleted. Ingest
  writes objects under `raw/{user_id}/{index}/{sha256}{extension}` and needs
  create (and overwrite when the same content is re-uploaded to the same
  index).

Typical setup commands (least privilege at the bucket level):

```bash
gcloud iam service-accounts create ragaas-storage \
  --display-name="Ragaas Storage"

gcloud storage buckets add-iam-policy-binding gs://YOUR_BUCKET \
  --member="serviceAccount:ragaas-storage@PROJECT_ID.iam.gserviceaccount.com" \
  --role="roles/storage.objectAdmin"

# Only for local/key-based auth (avoid long-lived keys in production):
gcloud iam service-accounts keys create /secure/path/key.json \
  --iam-account=ragaas-storage@PROJECT_ID.iam.gserviceaccount.com
```

Then set `GCS_CREDENTIALS_PATH=/secure/path/key.json` (or leave it blank and
use ADC). On Cloud Run, attach `ragaas-storage` as the revision's service
account and leave `GCS_CREDENTIALS_PATH` unset.

Common pitfalls:

- The JSON key file is **not** the project's general credentials for other
  users; treat it as a secret, never commit it, and don't paste it in chat.
- Granting a role to the service account is separate from creating it — a new
  service account has no bucket permissions until an IAM binding is added.
- A key can be downloaded only at creation; if lost, create a new key and
  delete the old key.
- `gcloud auth application-default login` authenticates as your **user**
  account via ADC, not as a service account; use
  `--impersonate-service-account` or a key for service-account auth.

---

## AWS S3 and IAM user for uploads

### Question

What are Amazon S3 and an AWS IAM user, and why did we create the IAM user?

### Answer

- **Amazon S3** is AWS object storage: buckets hold objects addressed by keys
  (here `raw/{user_id}/{index}/{sha256}{extension}`, returned as `s3_uri`).
- **AWS IAM user** is a long-lived AWS identity for programmatic access. We
  created one to give the app access to the S3 bucket without using the root
  account, with least-privilege S3 permissions and access keys in `.env`.
- It is not an IAM role (roles are assumed for temporary credentials).

---

## PDFs with images and OCR

### Question

How are PDFs containing images handled during text extraction?

### Answer

Currently, images inside PDFs are **not processed**; only embedded text is
extracted with `pypdf`:

- **Text PDFs:** `page.extract_text()` extracts text per page.
- **Mixed PDFs (text pages + image-only pages):** text pages extract normally;
  image-only pages return `""`. They stay in the page list with their page
  number but contribute no text, so chunking should skip empty pages. Images and
  text inside screenshots/scans are ignored.
- **Fully scanned/image-only PDFs:** all pages return empty text, so extraction
  raises `No extractable text found in PDF (possibly scanned; OCR is not
  supported)`. After the configured attempts (3), the document is marked
  `failed` in the database.

The planned approach for image-heavy PDFs is a two-stage pipeline:

1. Try native text extraction first with `pypdf` (fast and free).
2. If pages have no text (or very little text), fall back to OCR per empty page
   while preserving page numbers and recording metadata such as
   `extraction_method: "ocr"`.

For OCR, **Amazon Textract** is the best fit on AWS because files are already
in S3, Textract supports multi-page PDFs (via `StartDocumentTextDetection` for
async jobs), and it needs no local renderer/native OCR dependencies. Costs are
per page, so OCR should be capped per document and only run on empty pages.

Alternatives:

- **Local Tesseract + PDF renderer:** no per-page API cost, but needs system
  packages/native dependencies and a way to render PDF pages to images
  (`pypdf` alone cannot render pages), raising deployment and licensing review.
- **Vision/multimodal model:** useful for diagrams/screenshots later, but more
  expensive and non-deterministic; not a good first OCR solution.
- **Defer OCR:** acceptable for an MVP; scanned PDFs fail clearly.

If OCR is added, likely config would include `OCR_ENABLED`,
`OCR_MAX_PAGES_PER_DOCUMENT`, and per-page/per-chunk `extraction_method` so
clients know which text came from OCR.

---

## Chunking Methods

### Question

List various chunking methods

### Answer

https://medium.com/data-science-collective/the-ultimate-text-chunking-toolkit-15-methods-with-python-code-9ef9d8f6a898


