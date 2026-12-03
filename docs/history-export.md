# Operator capture history export

The deployed `export_history` POST endpoint uses the same owning Modal operator
proxy authentication as `webhook`: `Modal-Key` and `Modal-Secret` headers. Device
and gateway Bearer credentials do not qualify. Use the deployed endpoint URL
reported by Modal, not a guessed project host. Keep credentials in memory; never
include them in arguments, exports or logs.

Send `{}` for a default page of five records, or `{"limit":1}` for large source
records. Limits are integers1-20. Response has `version:1`, `records` (each a
`key` and original JSON `value`), and `next_after`. Continue using
`{"after":"<next_after>","limit":5}` until `next_after:null`. Cursors are exact
history keys, never paths or arbitrary store prefixes. Invalid input returns422.

Only capture journals, frozen workflow output plans, capture-owner bindings,
immutable filing results and media-capture jobs are exported. Workspace secrets,
client records, credential hashes and catalog caches are excluded. The operation
never changes source state, completes a capture, dispatches work or deletes data.
Treat exports as private source documents and retain full Unicode text, original
UUIDs, complete actor/reference receipts and SHA-256 digests.

Pagination is a live read, not a transaction across all pages. Reconcile each
current journal and receipt against a final bounded recheck before cutover; a
busy or unfinished operation stays on its existing owner until resolved. Do not
infer filing from HTTP acceptance or `completed` alone. Unknown device bindings
remain unknown. A receipt namespace hash is not sufficient proof of a new
client identity. Export does not authorize copying credentials, changing grants,
replaying old captures, shutting down service or deleting originals.
