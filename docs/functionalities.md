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