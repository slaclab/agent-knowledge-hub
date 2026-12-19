# ADR-U45: The `/cli` API accepts s3df-oauth2 DPoP-bound tokens beside Dex

**Status:** Accepted
**Date:** 2026-12-19
**Context:** todo/060-cli-accepts-s3df-oauth2-dpop.md

## Context

Signed-in Cogito sessions hold the host's cogito-host access token. s3df-oauth2 issues it and binds
it to a key with DPoP (RFC 9449). The hub's `/cli` API accepted only a Dex RS256 bearer token, so
these sessions needed a separate Dex login. Three facts shape the design:

- Nothing in front of `/cli` checks tokens (ADR-P08, ADR-P10). The HTTPRoute removes `/cli` and
  forwards the request to the backend, which sees an internal host.
- Production runs two backend replicas.
- LiteLLM accepts the same tokens (ai-playground-deploy PR #16), but an authnz gateway in front of
  it verifies the DPoP proof. The hub has no such gateway.

## Decision

- The backend verifies the access token and the proof itself, in `app/dpop.py`, called from
  `get_current_user` when the `Authorization` scheme is `DPoP`.
- The token's audience is the hub's `/cli` resource, `<origin>/cli`. The same value is the base of
  the proof's expected `htu`, which the backend builds from configuration and the raw request path,
  never from the request's own scheme or host.
- Each proof's `jti` goes into a MongoDB collection with a unique index and a TTL index, so no
  replica accepts it twice within the 60-second `iat` window.
- A DPoP-bound token sent as `Bearer` is refused.
- Every 401, on every path, carries a `WWW-Authenticate` challenge (RFC 9110 §15.5.2).
- A DPoP principal may make only the six requests of the `hub-request.sh` route table. Any other
  route answers 403 `insufficient_scope`, so a token the relay signed cannot reach an admin route
  or a route the client never calls. The Dex path has no such limit.
- A DPoP user's admin rights come from `ADMIN_USERS` by `sub`, as on the Dex path. The two ids
  match: for the same person, s3df-oauth2's `sub` equals Dex's `name`.
- The branch is off until `OAUTH2_ISSUER`, `OAUTH2_JWKS_URI` and `OAUTH2_RESOURCE` are all set.

## Rejected alternatives

| Alternative | Fact that rules it out |
|---|---|
| Copy the LiteLLM split: a gateway verifies the proof | No authnz gateway fronts `/cli` |
| Build `htu` from the request URL | The backend sees an internal host and a path with `/cli` removed, so every proof would fail |
| Keep the `jti` cache in each pod's memory | Production runs two replicas, so a replay sent to the other pod would pass |
| Keep the `jti` cache in Redis | The deployment has no Redis |
| Accept the bound token as a bearer token too | That drops the key binding, which is the point of DPoP |
| Make `get_current_user` async | `PyJWKClient` fetches with blocking urllib, which would stall the event loop; only the `jti` insert goes back to the loop, through `anyio.from_thread` |

## Consequences

- A DPoP request costs one MongoDB insert after every other check passes.
- A proof stolen before its first use stays valid for up to twice the window, and the proof does not
  cover the query string or body (RFC 9449 §4.3).
- Dex clients now see a `WWW-Authenticate` header on 401 responses. The status codes and bodies are
  unchanged.
