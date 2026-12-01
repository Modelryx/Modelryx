# Retained revision-index generations

Administrators can build a candidate revision index while the live index remains
available, activate the complete candidate atomically, and roll back to a retained
generation. This version qualifies the two revision projections (AI documents and
canonical knowledge chunks) for up to 1000 active, ready revisions. A larger corpus
is rejected explicitly. Manually published procedures, standards and other knowledge
sources are preserved, but are not rebuilt by revision generations. They retain
lexical retrieval when their old vectors do not match the active embedding space.

## Build and switch

All routes below require an authenticated administrator and use the prefix
`/api/v1/ai/index-generations`.

1. `POST /` with `{}` creates a baseline using the current embedding configuration
   and freezes the source manifest. The deployed route has no trailing slash;
   use `POST /api/v1/ai/index-generations`.
2. `POST /{id}/build?limit=1` builds at most one revision per call. The limit can be
   increased up to 10. Repeat until the response reports `READY`. Progress and
   sanitized failures persist in the database. Failed provider requests can be
   retried with the same build route; an interrupted batch rolls back and can resume.
3. `POST /{id}/activate` validates the source manifest, archive contents and complete
   coverage, restores both projections and changes the active configuration pointer
   in one transaction. The first activation must match the configured embedding
   space, establishing a retained baseline before switching models.
4. Create a candidate with `{"model":"new-model","space_version":"2"}`, build it,
   review coverage/errors, then explicitly activate it. Drafts never select the
   live model. Chat configuration and engineering records are unaffected.
5. Roll back by activating the retained baseline ID through the same activation
   route. There is no separate bypass for rollback: source, gateway, preprocessing
   and integrity checks apply equally in both directions.

`GET /` lists generations with bounded `limit`/`offset` pagination and the active
generation ID. `GET /{id}` shows build progress and sanitized failures. `DELETE /{id}`
deletes a draft or retained archive and its chunks. Active archives cannot be
deleted until a different generation is activated. Generation operations are audited.

## Validity and isolation

A generation manifest binds revision/item data, extracted metadata, content
snapshot identities, attached artifacts and processing evidence. Source changes
mark a draft `STALE` or cause activation/rollback to return 409. Create a new
generation from current evidence instead of replaying old engineering facts.
Even a previously complete retained generation is not a valid rollback target
after its source manifest changes. It can be replaced by a newly built generation
using the former model configuration and current sources.

Archives are internal, withdrawn knowledge envelopes stored in the existing
derived-knowledge tables. They are excluded from search and the public knowledge
source reader, including administrator source reads. Only the generation API
exposes their management metadata. No schema replacement is required. Archives
contain engineering text and vectors and remain until explicitly deleted; database
backups have their own retention policy.

Archive integrity checks cover content, metadata and stored float32 vectors.
Missing/corrupt chunks or incomplete embeddings cannot activate. The builders
reuse existing projection code inside savepoints and roll back temporary writes;
failures preserve live results. Restoring a candidate preserves canonical source
identities and existing knowledge relationships. Activation is serialized with
application writes across API replicas using a PostgreSQL transaction advisory
lock. Reads remain available through PostgreSQL MVCC. Creating the source manifest
and activating a candidate briefly pause writes; building can delay edits to the
revision being indexed while source locks are held. Use small batches and plan
generation switches for an appropriate operational window.

After activation, the active generation selects the embedding model and space
version for retrieval, refresh and duplicate vectors. Changing the environment's
model/version alone does not override it. Gateway URLs and secrets are not accepted
from generation requests. Changing the configured gateway disables active vectors
and preserves lexical retrieval until a matching generation is activated. Rollback
to an archive from another gateway requires restoring that gateway configuration
first. Credential rotation alone does not change an embedding-space fingerprint.

This is bounded revision-index qualification. Large-corpus performance, independent
knowledge-source generations, automated generation retention and production rollout
evidence remain further work. Reviewed feedback/memory and model training are separate
backlog items; generation building does not train a model or activate learned policy.
