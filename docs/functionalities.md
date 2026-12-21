# About Project

Simple RaGaaS(hereby known as RaGaaS or Project) is a rag as a service platform which allows users to upload their documents and create rag(retrieval augmented generation) system on top of it. The entire project is centered around following main functionalities:

1. Authn/Authz
2. Data ingestion
3. Data retrieval

Project doesn't have any UI component to it and is Rest API only. Users are free to build their own UI as they see fit using our Rest API's.

Flows of the project are explained below:

## Index flow

Documents are ingested in an index. Before, ingesting documents, user must create an index. Following endpoints are related to index operations.

### POST /index

Creates an index.

Request:

1. index_name (str): Required. Name of the index. Unique per user. 
2. embedding_model (str | None): Optional. Embedding model to use.
3. embedding_dimensions (int | None): Optional.

Response:

HTTP Status: 201 when created successfully. 400 Bad Request on invalid index name, invalid model name or invalid dimensions. 500 Internal server error in case of any unknown errors. Other 400s to indicate other errors.

Logic:

index_name: Should only contain lowercase alphabets, numerals, dashes and underscores. Other cases are invalid and program should return 400 bad request with appropriate error message.
embedding_model and embedding_dimensions: User provides it, if user doesn't provide it then it should use default models. Also, model name and dimensions which user provides should be valid. This logic is explained below:

1. Valid models along with dimensions are to be configured in config.py file as a dict. e.g.
   {"model-v1": [256, 512, 1024], "model-v2": [512, 2048]}. Just create a variable, I'll fill in the data.
2. Default model name and default embedding dimension should also be specified in config.py file as well as .env file, I'll fill in the values.
3. Default model and dimensions should be used in case user doesn't provide values in request.
4. If a user provided value doesn't matches the valid models/dimensions then throw out a 400 bad request error. e.g. if user provides model as model-v3 but it doesn't exists then throw an error, if model provides model-v2 but with dimension as 256, then also throw an error because 256 isn't a valid dimension of model-v2.

### GET /index

Request:

1. index_name (str): Required. Name of the index.

Response:

1. index_name
2. embedding_model
3. embedding_dimensions
4. document_count

HTTP Status: 200 OK if index name is found for a given user. 404 if index not found for a given user, 400 if there's any error in index name criteria(specified above) or if index name is missing. 500 if internal error is there and other http status codes appropriately.

### DELETE /index

1. index_name (str): Required. Name of the index.

Response:

HTTP Status 204 NOT FOUND on successful delete, 404 if index not found for a given user, 400 if there's any error in index name criteria(specified above) or if index name is missing. 500 if internal error is there and other http status codes appropriately.

Deletes associated files from s3.

---

## Ingest flow

### POST /ingest

Description: Endpoint to upload file and related metadata for ingestion.

Request:

1. index (str): Required. Name of the index to which the document should be uploaded.
2. chunking_configuration (dict | None): Optional. JSON representing the chunking configuration to be used. Following fields are present.
   1. chunking_strategy (str | None): Optional. Name of the chunking strategy.
   2. chunk_overlap (int | None): Optional. Number of character overlap which should be there in chunks. 
   3. chunk_size (int | None): Optional. Size of each chunk.
   4. recursive_chunking_delimiters (list[str] | None): Optional. Delimiter list to be used for recursive chunking.

Response:

HTTP Status:

201 - Ok created

400 - Bad request when:
- index name is missing, invalid, doesn't exist for the user, or belongs to another user
- chunking_configuration is invalid JSON, contains unknown fields, or chunking_configuration.chunking_strategy / chunking_configuration.chunk_overlap / chunking_configuration.chunk_size is invalid
- index already has the maximum allowed documents (MAX_DOCUMENTS_PER_INDEX, default 20)

401 - Unauthorized when the bearer token is missing, invalid, or expired

409 - Conflict when a document with identical content (same sha256) already exists in the index

413 - Content Too Large when file size exceeds 5MB

415 - Unsupported Media Type when file extension is not .pdf, .md, or .txt

422 - Unprocessable Content when filename is blank, PDF magic bytes are invalid, or .md/.txt content is not valid UTF-8

500 - Internal errors

502 - Bad Gateway when uploading the file to S3 fails or enqueueing the ingestion job in SQS fails

503 - Service Unavailable when S3 or SQS configuration is missing or invalid

Body:

1. message: Message indicating that file was accepted for processing.
2. document_id: UUID of the persisted document queued for processing.
3. status: Current document status (`queued` when the job is accepted).
4. filename: Original file name,
5. index: Index name
6. size_in_bytes: size of file in bytes
7. sha256: sha256 of the file
8. s3_uri: Full s3 url of the file

Logic:

1. Request must be processed only if index name exists for a given user.
2. Count of document_count for the index should be <= 20. An index can have atmost 20 files associated to it.
2. Uploaded should only be pdf, md or txt. 
3. File validations which must be done.
- Extension validation -- accept only pdf, md or txt.
- Magic byte validation for pdf.
- md and txt must be in utf-8 only.
- File size must be <= 5MB. Validation should be done at two levels -- transport level and explicity size check in code.
4. Upload file to s3 using streaming multiplart upload with filename in this format user_content/{user_id}/{index}/{sha256}{extension}
5. {extension} includes prefix dot to e.g. .pdf, .md etc.
6. Persist the document row with status `queued`, increment index document_count, then enqueue the document_id in SQS only after the document row is committed.

Chunking configuration logic:
1. chunking_strategy : Valid chunking strategies are semantic, recursive and fixed. If user doesn't provides a chunking strategy then use fixed. Default chunking strategy(fixed) should be specified in config file and in .env file too(configurable). Valid chunking strategies should be specified as a set in config file only not in env.
2. chunk_overlap: Character overlap between chunks. Default is 128. Min is 0, Max is 256. Default should be put in config.py and .env too.
3. chunk_size: Size of chunks. Min is 0, Max is 4096. Default is 512.

#### Document queue

Document is now queued to SQS. Only document.id is sent to queue

### GET /ingest/{document_id}

Accepts document_id as path variable and returns current status of the document.
User is only allowed to know status of documents associated with him.

Response body is exactly similar to that of POST /ingest, with `message`
indicating that the document status was retrieved and `status` reflecting the
current document state (`queued`, `processing`, `indexed`, or `failed`).

HTTP Status:

200 OK - If document_id was found for the user.

401 Unauthorized - When the bearer token is missing, invalid, or expired.

404 Not Found - When the document does not exist or belongs to another user.

422 Unprocessable Content - When document_id is not a valid UUID.

500 Internal Server Error - For unexpected internal errors.

Body:

1. message: Message indicating that the document status was retrieved.
2. document_id: UUID of the document.
3. status: Current document status (`queued`, `processing`, `indexed`, or `failed`).
4. filename: Original file name.
5. index: Index name.
6. size_in_bytes: Size of file in bytes.
7. sha256: SHA-256 of the file.
8. s3_uri: Full S3 URL of the file.

---

## Retrieval flow

### POST /retrieve

Description: Endpoint to retrieve the most relevant indexed chunks from one of the user's indexes using semantic (vector) search.

Request (JSON body):

1. index (str): Required. Name of the index to search. Must belong to the authenticated user.
2. query (str): Required. Natural-language query text to embed and search. Whitespace is stripped and the value must be non-empty; maximum length is 8000 characters.
3. top_k (int): Optional. Maximum number of chunks to return. Default is 5; minimum is 1 and maximum is 50.

Example request:

```json
{
  "index": "test_index_2",
  "query": "a story about love and longing",
  "top_k": 5
}
```

Response:

HTTP Status:

200 - OK when the query was processed successfully. This includes an empty index, which returns an empty `results` list.

400 - Bad request when the index name is missing/invalid according to the index name rules.

401 - Unauthorized when the bearer token is missing, invalid, or expired.

404 - Not Found when the index does not exist or belongs to another user.

422 - Unprocessable Content when the request body is invalid, such as:
- index is missing
- query is missing, blank, or longer than 8000 characters
- top_k is less than 1 or greater than 50
- unknown fields are present

500 - Internal Server Error for unexpected internal errors.

502 - Bad Gateway when the embedding provider fails while embedding the query.

503 - Service Unavailable when the index uses an unsupported embedding model/dimensions or the embedding provider is not configured.

Body:

1. index: Name of the searched index.
2. query: Query text that was searched.
3. results: List of matching chunks ordered by nearest distance first. Each result contains:
   1. chunk_id: UUID of the chunk.
   2. document_id: UUID of the document the chunk belongs to.
   3. filename: Original filename of the document.
   4. chunk_index: Index of the chunk within the document.
   5. content: Chunk text.
   6. metadata: Citation metadata stored with the chunk (`page_number`, `char_count`, `start_index`, `end_index`).
   7. distance: Cosine distance from the query vector (`<=>`).
   8. score: Similarity score calculated as `1 - distance`.

Example response:

```json
{
  "index": "test_index_2",
  "query": "a story about love and longing",
  "results": [
    {
      "chunk_id": "...",
      "document_id": "...",
      "filename": "oldlove.txt",
      "chunk_index": 0,
      "content": "...",
      "metadata": {
        "page_number": null,
        "char_count": 640,
        "start_index": 0,
        "end_index": 640
      },
      "distance": 0.19,
      "score": 0.81
    }
  ]
}
```

Logic:

1. Validate the request body:
   - `index` is required and must be 1–64 characters.
   - `query` is stripped of surrounding whitespace and must be non-empty and at most 8000 characters.
   - `top_k` defaults to 5 and must be between 1 and 50.
   - Unknown fields are rejected.
2. Authenticate the request using the bearer token and resolve the current user.
3. Resolve the index by name for the authenticated user:
   - Validate the index name format (lowercase letters, digits, dashes, underscores).
   - Query `indexes` with both `user_id` and `name` so an index owned by another user is treated as not found.
   - Invalid index name returns 400; missing or other-user index returns 404.
4. Validate the index's embedding configuration:
   - Read `embedding_model` and `embedding_dimensions` from the index row. The index is the source of truth for embedding configuration.
   - Confirm the model/dimensions pair is supported by the configured allowlist.
   - If the index uses an unsupported configuration (for example a legacy Titan-based index), return 503.
5. Embed the query text:
   - Call the embedding provider with the same `embedding_model` and `embedding_dimensions` stored on the index.
   - Embedding the query with the same model/dimensions used during ingestion ensures the query vector and stored chunk vectors are comparable.
   - Validate that exactly one vector of the expected dimensions was returned.
   - Provider failures return 502; configuration failures return 503.
6. Search the `chunks` table with pgvector cosine distance:
   - Build the distance expression using the validated index dimension:
     ```sql
     SELECT
         chunks.id,
         chunks.document_id,
         documents.filename,
         chunks.chunk_index,
         chunks.content,
         chunks.metadata,
         CAST(chunks.embedding AS VECTOR(1536))
             <=> CAST(:query_vector AS VECTOR(1536)) AS distance
     FROM chunks
     JOIN documents ON documents.id = chunks.document_id
     WHERE chunks.index_id = :index_id
       AND chunks.embedding_dimensions = 1536
       AND documents.status = 'indexed'
     ORDER BY distance
     LIMIT :top_k;
     ```
   - The dimension is taken from the validated index row and never from client input.
   - `<=>` computes cosine distance, where a smaller value means greater similarity.
   - Filter by `index_id` so only chunks in the requested index are searched.
   - Filter by `embedding_dimensions` and repeat the `VECTOR(N)` cast so the query can use the matching partial HNSW index (for example `chunks_embedding_1536_hnsw`).
   - Filter by `documents.status = 'indexed'` defensively so only chunks from fully indexed documents are returned.
   - Before running the query, set:
     ```sql
     SET LOCAL hnsw.iterative_scan = strict_order;
     ```
     The partial HNSW index is shared by all indexes with the same dimension, and the `index_id` filter is applied after HNSW candidate generation. Iterative scanning keeps searching until enough matching rows for the requested index are found, while `strict_order` preserves exact distance ordering.
   - For small tables, Postgres may still choose an exact sequential scan; results remain correct.
7. Convert each row into a result:
   - `distance` is the cosine distance returned by pgvector.
   - `score` is calculated as `1 - distance`.
   - `metadata` is the chunk's stored citation metadata.
8. Return 200 OK with the index name, original query, and results ordered nearest first. If the index has no indexed chunks, return 200 OK with `results: []`.

End-to-end flow:

```text
POST /retrieve
  -> validate request body
  -> authenticate user
  -> resolve owned index by name
  -> validate index embedding model/dimensions
  -> embed query with index model/dimensions
  -> cosine-distance search over chunks for that index
  -> join document filename and chunk metadata
  -> calculate score = 1 - distance
  -> return top_k results nearest first
```

---