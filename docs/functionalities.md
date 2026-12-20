# About Project

Simple RaGaaS(hereby known as RaGaaS or Project) is a rag as a service platform which allows users to upload their documents and create rag(retrieval augmented generation) system on top of it. The entire project is centered around following main functionalities:

1. Authn/Authz
2. Data ingestion
3. Data retrieval

Project doesn't have any UI component to it and is Rest API only. Users are free to build their own UI as they see fit using our Rest API's.

Flows of the project are explained below:

# Ingest flow

API Endpoint: /ingest
API Method: POST

Create an api which allows users to a file for ingestion. Right now, the endpoint should only accept the file and index name. Following checks should be made:

1. File should only be pdf, md or txt.
2. Do extension validation and magic byte validation for pdf file.
3. Ensure that md and txt are in utf-8 only.
4. Ensure that file size is less than 10MB.

If file passes the checks, return 201 created, if not not return appropriate error code.

## Request of ingest flow

Request to /ingest should contain the uploaded file and the following data.

1. index (str): Required. Name of the index to which the document should be uploaded. This name is unique per user. Index name can only have lowercase alphabets, numbers, underscores and hyphens.
2. chunking_configuration (dict | None): Optional. JSON representing the chunking configuration to be used.
   1. chunking_strategy (str | None): Optional. Name of the chunking strategy. Defaults to None.
   2. chunk_overlap (int | None): Optional. Number of character overlap which should be there in chunks. Defaults to None.
   3. chunk_size (int | None): Optional. Size of each chunk. Defaults to None.
   4. recursive_chunking_delimiters (list[str] | None): Optional. Delimiter list to be used for recursive chunking. Defaults to None.
3. embedding_model (str | None): Optional. Embedding model to use. Defaults to None.

---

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

HTTP Status: 200 OK if index name is found for a given user. 404 if index not found for a given user, 400 if there's any error in index name criteria(specified above) or if index name is missing. 500 if internal error is there and other http status codes appropriately.

### DELETE /index

1. index_name (str): Required. Name of the index.

Response:

HTTP Status 204 NOT FOUND on successful delete, 404 if index not found for a given user, 400 if there's any error in index name criteria(specified above) or if index name is missing. 500 if internal error is there and other http status codes appropriately.