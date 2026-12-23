# TODO #060 — The `/cli` API Accepts s3df-oauth2 DPoP-Bound Tokens Beside Dex

> **Priority:** 🟡 P2 — Medium
> **Status:** 🔄 In Progress
> **Branch:** `feat/cli-dpop-auth` (merged to `main` for 0.22.0)
> **PR:** —
> **Created:** 2026-12-19
> **Shipped:** —

---

## Provenance

**Raised by:** the k8s-auth session for cogito TODO #372, on 2026-12-19, relayed with the owner's agreement. The owner asked for this plan before any code.

**Decided by the owner on 2026-12-19:** the token audience is the hub's `/cli` resource, not the bare origin (see Key Decisions › Audience).

**Related work:** the branch `feat/cogito-token-helper` (cogito #347) is unmerged. It makes `skill/hub-request.sh` ask `/usr/local/bin/cogito-token` for a Dex token first. This task changes what the backend accepts. In a Cogito session the harness relay, not `hub-request.sh`, adds the token and proof (Open Questions › Client path).

---

## Handoff

**State on 2026-12-19:** Slices 1 and 2 are built and merged for release 0.22.0, which goes to dev. The prod settings are written but not applied.

**Next steps:**
1. Confirm with the k8s-auth session that dev tokens for `https://agent-knowledge-hub-dev.slac.stanford.edu/cli` come from `https://sdf-authnz-dev.slac.stanford.edu/oauth2`. Dev's settings assume it, as LiteLLM's do. Tokens from the prod issuer would be refused on `iss`.
2. When the Cogito relay is ready, run the dev live check with a real cogito-host token through the relay.
3. Slice 3: once k8s-auth registers the prod resource and the owner approves, release to prod. Release 0.22.1 or later, never 0.22.0: 0.22.0's website runs Node.js 20 and logs session cookies and tokens. The prod overlays already hold the settings.
4. Point `skill/hub-request.sh` at the relay URL in Cogito sessions, in its own task, and reconcile it with the unmerged `feat/cogito-token-helper` branch.

---

## Problem Statement

Signed-in Cogito sessions hold the host's cogito-host token, which s3df-oauth2 issues and binds to a key with DPoP (RFC 9449). The hub's `/cli` API accepts only a Dex RS256 bearer JWT, so these sessions need a separate Dex login to use the catalog. Nothing in front of `/cli` checks tokens: the HTTPRoute rewrites `/cli/…` to `/…` and forwards it to the backend (ADR-P08, ADR-P10). The backend must do the whole check, including the DPoP proof.

### What fails today

| Scenario | Current behaviour | Desired behaviour |
|---|---|---|
| `Authorization: DPoP <s3df-oauth2 token>` with a valid `DPoP` proof | HTTP 401 `Authentication required`: `get_current_user` reads only `Bearer` | Accepted; the user is the token's `sub` |
| `Authorization: Bearer <s3df-oauth2 token>` without a proof | HTTP 401 from `_validate_slac_jwt` (wrong issuer) | HTTP 401: a DPoP-bound token sent as a bearer token is refused |
| Dex bearer token, or the frontend's `X-Internal-Secret` | Accepted | Unchanged |
| Any 401 | No `WWW-Authenticate` header, which RFC 9110 §15.5.2 requires | A challenge per FR-6 |

---

## Goals

1. The backend accepts an s3df-oauth2 access token sent with `Authorization: DPoP` when the token and its proof both pass every check in FR-2 and FR-3.
2. The Dex bearer path and the `X-Internal-Secret` path accept and refuse the same requests as today. The only change on the Dex path is the `WWW-Authenticate` challenge on its 401 responses (FR-6).
3. The k8s-auth session gets the four facts it asked for (see Handoff to cogito).

## Non-Goals

- Server-issued DPoP nonces (`DPoP-Nonce`, RFC 9449 §8). The proof `iat` window and the `jti` cache bound replay without them.
- Changes to `skill/hub-request.sh`. In a Cogito session the harness relay sends the request and adds the token and proof (Open Questions › Client path), so the client change is pointing `hub-request.sh` at the relay's URL. That change lands in its own task.
- DPoP on the web UI. The frontend keeps the `X-Internal-Secret` path.
- Removing the Dex path.

---

## Handoff to cogito (answers to the k8s-auth request)

| Asked | Answer |
|---|---|
| Resource URL | `https://agent-knowledge-hub.slac.stanford.edu/cli` (prod), `https://agent-knowledge-hub-dev.slac.stanford.edu/cli` (dev). Stage has no s3df-oauth2 resource and keeps Dex only |
| `/cli` paths and methods | The route table in `skill/hub-request.sh` (the `case "$1 $2"` block) is the allow-list. Today it holds `GET /cli/api/skills/summary`, `GET /cli/api/skills/<slug>`, `GET /cli/api/skillsets/<slug>`, `POST /cli/api/skills`, `POST /cli/api/skills/<slug>/rate`, `POST /cli/api/me/installs/<slug>`. `<slug>` is one path segment of `[a-z0-9-]` |
| Do user ids match `sub`? | Not verified. The hub's user id is the Dex `name` claim, stripped (`_validate_slac_jwt`). Measured facts › User id holds the check that settles it |
| PR link | None yet; this plan comes first |

---

## User Stories

1. As a Cogito user, I want catalog commands to work with the host's sign-in, so that I do not run a second Dex login.
2. As a non-Cogito user with a Dex token file, I want the client to keep working unchanged.
3. As a hub operator, I want a stolen access token to be useless without its private key, so that a leaked log line or header cannot act as the user.
4. As a hub operator, I want a captured request (token plus proof) to be refused when replayed, so that it cannot be sent again to any replica.
5. As a hub operator, I want a token issued for another resource (LiteLLM, another app) to be refused, so that one service's token cannot call the hub.
6. As a hub operator, I want each 401 to log which check failed, without logging the token or proof, so that I can diagnose sign-in failures.
7. As the k8s-auth maintainer, I want the hub's allow-list of paths, so that the signer signs nothing else.

---

## Requirements

### Functional

**FR-1 — Scheme dispatch and header parsing.**
Where: `get_current_user` in `backend/app/auth.py`, as a new branch beside Path 3 and after Path 2 (`X-Internal-Secret`). Path 2 keeps precedence, so frontend requests behave as today.
- The `Authorization` scheme name is matched case-insensitively (RFC 9110 §11.1). The value must split into exactly two parts, and the token must match the JWS compact charset.
- Scheme `DPoP` goes to the new verifier (FR-2, FR-3). `request.headers.getlist("dpop")` must have length 1, and a value containing `,` is refused.
- Scheme `Bearer` goes to `_validate_slac_jwt` as today. If the bearer token's unverified `iss` is the s3df-oauth2 issuer, the request gets 401 with no Dex lookup. That stops a DPoP-bound token from being used as a plain bearer token.
- On success the verifier sets `request.state.user` as Path 3 does, so `user_id_key_func` rate-limits per user. `is_admin` comes from `settings.admin_user_set`, as on the Dex path (owner, 2026-12-19).
- A verified DPoP `User` is cached on `request.state`. A second call in the same request returns it without verifying again, so `get_optional_user`'s direct call to `get_current_user` cannot consume the `jti` twice.
- The DEBUG header dump at the top of `get_current_user` adds `dpop` to its redacted names, beside `authorization` and `x-internal-secret`.

**FR-2 — Access token checks.** A new function, with its own `PyJWKClient(..., timeout=5)` cached at module level like `_get_jwks_client`:
- The JOSE header `typ` is `at+jwt` or `application/at+jwt`, compared case-insensitively (RFC 9068 §4, RFC 7515 §4.1.9). The algorithm is RS256 only.
- The signature verifies against `settings.oauth2_jwks_uri`.
- `iss` equals `settings.oauth2_issuer`, and `aud` contains `settings.oauth2_resource`.
- `exp`, `iat`, `sub` and `cnf.jkt` are present. `exp` is in the future. This decode does not use the proof's leeway (FR-3).
- `client_id` is in `settings.oauth2_client_ids` (default `cogito-host`), as the LiteLLM hook requires.
- The user id is `sub`, stripped, which must match the regex Path 2 applies to `X-Forwarded-User`. The hub does not lowercase `sub`, which the LiteLLM hook does, because the hub does not lowercase the Dex `name` and the two match exactly (Measured facts › User id equals `sub`).
- A JWKS fetch failure answers 503, not 401, as the LiteLLM hook does, so an outage is not reported as a bad sign-in.

**FR-3 — DPoP proof checks (RFC 9449 §4.3).** Exactly one `DPoP` header is present (FR-1), and:
- The proof carries `jti`, `htm`, `htu`, `iat` and `ath` (§4.3 item 3). A proof missing any of them is refused. `ath` and `cnf.jkt` are base64url without padding (RFC 7515 §2).
- The proof's JOSE header has `typ` `dpop+jwt` and `alg` `ES256`, the only member of the allow-list, because the cogito-host signer signs with ES256 only (Measured facts › Proof as signed). Its `jwk` carries none of `d`, `p`, `q`, `dp`, `dq`, `qi`, `oth`, `k`. The `jwk`'s `kty` and `crv` must match `alg` (ES256 requires EC P-256; `oct` is always refused), so the key is used with one algorithm (RFC 8725 §3.1). The key is built with `PyJWK(jwk, algorithm=alg)`.
- The signature verifies with that `jwk`.
- `htm` equals the request method.
- `htu`, with its query and fragment removed, equals `settings.oauth2_resource` + the request's raw path (`request.scope["raw_path"]`, still percent-encoded; `request.url.path` is decoded and is not used). Both sides pass through RFC 3986 §6.2.2 and §6.2.3 normalization before the comparison (RFC 9449 §4.3 SHOULD; owner, 2026-12-19): lowercase scheme and host, drop the default port `:443`, uppercase percent-encoding hex digits, decode percent-encoded unreserved characters, and remove dot segments. The backend never builds `htu` from the request's own scheme or host: behind the HTTPRoute it sees the internal host and a path with `/cli` removed.
- `iat` is a JSON number within ±`settings.dpop_max_age_seconds` of the server clock. The proof is decoded with PyJWT's own `iat` check off (`options={"verify_iat": False}`), and the window is checked by hand, because PyJWT refuses any `iat` later than now without leeway. Re-check this behaviour against PyJWT 2.15.1; the reviewers read 2.12.1 from `backend/.venv`.
- `ath` equals base64url(SHA-256(access token)). The k8s-auth request omitted this check, but RFC 9449 §4.3 requires it whenever a proof comes with an access token.
- The RFC 7638 SHA-256 thumbprint of `jwk`, base64url-encoded, equals the token's `cnf.jkt` (RFC 9449 §6.1). The thumbprint input holds only the required members, in lexicographic order, with no whitespace: EC `{"crv","kty","x","y"}`, RSA `{"e","kty","n"}`, OKP `{"crv","kty","x"}` (RFC 8037 §2). A unit test checks the function against the RFC 7638 §3.1 example value.
- `jti` has not been seen within the window by any replica (FR-4).
- Order: proof header and `jwk` shape, then `htm`, `htu`, `iat` and `ath`, then the access token (FR-2, the first network use), then the thumbprint against `cnf.jkt`, then the proof signature, then the `jti` insert. A malformed request makes no JWKS lookup.

**FR-4 — Replay cache shared by replicas.**
- A new Beanie document `DpopProofJti` holds `jti` (unique index) and `expires_at` (TTL index, `expireAfterSeconds=0`).
- `jti` must be a string of 1 to 128 characters.
- Inserting a duplicate `jti` raises `DuplicateKeyError`, which maps to 401. Any other insert error answers 503 and never authenticates the request.
- The insert runs only after every other check passes, so a malformed request writes nothing.
- `expires_at` is the proof's `iat` plus the window, so the TTL monitor deletes each entry once the window has passed.
- A test asserts the index spec: `unique=True` on `jti` and `expireAfterSeconds=0` on `expires_at`.

**FR-5 — Configuration.**
- New keys in `backend/app/config.py`: `oauth2_issuer`, `oauth2_jwks_uri`, `oauth2_resource`, `oauth2_client_ids` and `dpop_max_age_seconds` (default 60, owner 2026-12-19).
- The branch is on only when `oauth2_issuer`, `oauth2_jwks_uri` and `oauth2_resource` are all set and all three are `https` URLs. `oauth2_resource` is stored without a trailing slash. Otherwise the branch is off, one startup log line says why, and `Authorization: DPoP` gets 401. Stage stays off.
- Values go in `kubernetes/overlays/{dev,prod}/backend-deployment.yaml` env, and the prod copy in ai-playground-deploy. None of them is secret.

**FR-6 — Errors (owner, 2026-12-19: follow RFC 9110 on every path).**
- Every 401 carries a `WWW-Authenticate` challenge (RFC 9110 §15.5.2) and a generic body. This includes the Dex Bearer path, which sends no challenge today.

  | Case | Challenge |
  |---|---|
  | No credentials | `Bearer, DPoP algs="<allow-list>"`, no error (RFC 9449 §7.2) |
  | DPoP access token fails a check | `DPoP error="invalid_token", algs="<allow-list>"` (RFC 9068 §4) |
  | DPoP proof fails a check | `DPoP error="invalid_dpop_proof", algs="<allow-list>"` (RFC 9449 §7.1) |
  | Bearer token fails a check, including the s3df-oauth2 `iss` refusal | `Bearer error="invalid_token"` |
  | Any case while the branch is off (FR-5) | As above, with no challenge naming DPoP |

- The error code names the class of failure, never the check.
- The log line names the failed check, and never the token, the proof, or the text of a PyJWT exception, which can embed the proof's `jwk` or header.
- The client's existing handling of 401 (exit 5) needs no change.

**FR-7 — Route allow-list (owner, 2026-12-19).**
- A DPoP principal may make only the six requests in the route table of `skill/hub-request.sh`, as the backend sees them after the HTTPRoute removes `/cli`:
  - `GET /api/skills/summary`
  - `GET /api/skills/<slug>`
  - `GET /api/skillsets/<slug>`
  - `POST /api/skills`
  - `POST /api/skills/<slug>/rate`
  - `POST /api/me/installs/<slug>`

  `<slug>` is one segment of `[a-z0-9-]`.
- The check runs before every other DPoP check. It needs no network, and a refused route spends no `jti`.
- Any other method and path answers 403 with `WWW-Authenticate: DPoP error="insufficient_scope", algs="ES256"` (RFC 6750 §3.1). On a route whose user is optional, the request is served as anonymous.
- The Dex and `X-Internal-Secret` paths have no route limit.

### Non-functional

- **NFR-1:** A request costs one extra Mongo insert after the checks pass, plus nothing else on the network. JWKS fetches are cached as the Dex path caches them.
- **NFR-2:** No token, proof or `jti` value appears in any log line at any level.
- **NFR-3:** No blocking call runs on the event loop. If Slice 1 makes `get_current_user` async, the JWKS lookup and all signature verification go through `starlette.concurrency.run_in_threadpool`, because `PyJWKClient` fetches with blocking urllib.

### Acceptance criteria

Every AC is verified by a test in a new `backend/tests/test_auth_dpop.py`. The fixtures generate an RSA issuer key and patch the new JWKS client getter, as `backend/tests/test_auth.py` `_mock_jwks` does for Dex. respx is not used, because `PyJWKClient` fetches with urllib, which respx does not intercept. A client EC key signs the proofs. The tests use the existing Mongo test fixture for the replay cache.

| AC | Given / when | Then |
|---|---|---|
| AC-1 | A valid token and proof for `GET /cli/api/skills/summary` | 200; the user is `sub` |
| AC-2 | The same token and proof sent twice | First 200, second 401 |
| AC-3 | `aud` is another resource | 401 |
| AC-4 | `htu` names another path, another host, or the internal URL | 401 |
| AC-4b | `htu` differs from the expected URI only by host case, an explicit `:443`, or a query string | 200 |
| AC-5 | `htm` differs from the method | 401 |
| AC-6 | The proof `iat` is outside the window, in either direction | 401 |
| AC-7 | The proof is signed by a key whose thumbprint is not `cnf.jkt` | 401 |
| AC-8 | `ath` is missing or wrong, or the proof lacks `jti`, `htm`, `htu` or `iat` | 401 |
| AC-9 | Proof `alg` is `none` or HS256, a `jwk` carries private members, or `kty`/`crv` do not match `alg` | 401 |
| AC-10 | The s3df-oauth2 token is sent as `Bearer` with no proof | 401; no Dex JWKS fetch |
| AC-11 | `typ` is neither `at+jwt` nor `application/at+jwt` (for example an ID token) | 401 |
| AC-12 | Any of the three required keys is unset, or a URL is not `https`, and a request sends `DPoP` | 401 |
| AC-13 | The existing Dex and `X-Internal-Secret` tests | Pass; the only change is the challenge header in AC-17 |
| AC-14 | Any refusal, and a successful request (AC-1), with logging captured at DEBUG | No log record contains the token or proof text |
| AC-15 | `client_id` is not in `oauth2_client_ids` | 401 |
| AC-16 | The JWKS endpoint is unreachable, or the `jti` insert fails with an error other than a duplicate key | 503 |
| AC-17 | A refused DPoP token, a refused proof, a refused Bearer token, and no credentials | Each 401 carries its FR-6 challenge |
| AC-18 | `get_current_user` runs twice in one DPoP request | One `jti` insert; both calls return the same user |
| AC-19 | Scheme `dpop` or `DPOP`; two `DPoP` headers; a `DPoP` value with a comma | First accepted; the other two refused |
| AC-20 | A DPoP request to any route outside FR-7, such as an admin route or `DELETE /api/skills/<slug>` | 403 `insufficient_scope`; no JWKS lookup |

---

## Measured facts — read 2026-12-19, re-derive before implementing

| Fact | Value | How |
|---|---|---|
| Backend replicas | prod 2, dev 1, stage 1 | `grep -rn replicas kubernetes/overlays/*/backend-deployment.yaml` |
| `/cli` prefix | Removed before the backend sees the path | Comments in `kubernetes/overlays/*/ingress-api.yaml`; the HTTPRoute in #052 › Measured facts |
| JWT libraries | `pyjwt==2.15.1`, `cryptography==50.0.2` | `grep -in '^pyjwt\|^cryptography' backend/requirements.lock` |
| Hub user id source | Dex `name` claim, stripped | `_validate_slac_jwt` in `backend/app/auth.py` |
| User id equals `sub` | Yes. For the owner, the s3df-oauth2 token has `sub` `ytl` and the Dex token has `name` `ytl`. Dex's own `sub` is opaque. The s3df-oauth2 token has no `name` claim | Measured by the owner on production, 2026-12-19, printing claims only; relayed by the k8s-auth session |
| Access token as minted | Header `typ` `at+jwt`, `alg` `RS256`. `iss` `https://sdf-authnz.slac.stanford.edu/oauth2`, `client_id` `cogito-host`, `aud` the resource as a single string, `scope` `access_as_user`, `cnf` `{jkt}` | Same measurement |
| Proof as signed | `alg` `ES256` only, `jwk` `kty` `EC` `crv` `P-256`, `typ` `dpop+jwt`. Claims `jti`, `htm`, `htu`, `iat`, `ath` | Same measurement |
| `aud` comparison | PyJWT 2.15.1 compares a string `aud` to the expected audience by exact equality: `<origin>/cli` passes, while `<origin>/cli/` and `<origin>` are refused | A local probe against the locked PyJWT, 2026-12-19 |
| Issuers | `https://sdf-authnz-dev.slac.stanford.edu/oauth2` (dev) and `https://sdf-authnz.slac.stanford.edu/oauth2` (prod). Each discovery document names `<issuer>/jwks` as its `jwks_uri` and lists `ES256` and `EdDSA` under `dpop_signing_alg_values_supported`. Each JWKS holds one RSA signing key, which PyJWT 2.15.1 loads as RS256 | The public discovery documents and JWKS, read 2026-12-19. The dev values mirror LiteLLM's dev overlay (`S3DF_OAUTH2_*` in ai-playground-deploy) |
| Reference pattern | ai-playground-deploy `kubernetes/overlays/prod/litellm/etc/custom_auth.py`, `_authenticate_dpop` (merged in PR #16) | Read with the owner's permission. It checks token `alg` RS256, `typ` `at+jwt`, `iss`, `aud`, `exp`, `iat`, `sub`, `cnf.jkt` shape and `client_id`. It does **not** verify the proof: the authnz gateway in front of LiteLLM does, and forwards `X-Auth-Request-Dpop-Jkt` |

---

## Design

### Architecture

```
client --DPoP token + proof--> HTTPRoute (/cli removed) --> backend get_current_user
                                                         |
              Path 2: X-Internal-Secret matches ---------+--> User (unchanged)
              Authorization: DPoP -----------------------+--> verify token (FR-2)
                                                         |    verify proof (FR-3)
                                                         |    insert jti (FR-4) --> Mongo
              Authorization: Bearer, iss not s3df-oauth2 +--> _validate_slac_jwt (unchanged)
```

Modules:

| Module | New or changed | Interface | Tested alone |
|---|---|---|---|
| `backend/app/dpop.py` | New | `verify_dpop(request, token) -> str` (user id); raises `HTTPException(401)` | Yes |
| `backend/app/models/dpop_jti.py` | New | Beanie document; registered in `init_beanie` | Through AC-2 |
| `backend/app/auth.py` | Changed | `get_current_user` gains the dispatch in FR-1 | Through AC-10, AC-13 |
| `backend/app/config.py` | Changed | Keys in FR-5 | Through AC-12 |

`get_current_user` is synchronous today, and the `jti` insert is async. Slice 1 either makes `get_current_user` async under NFR-3, or keeps it synchronous and runs only the `jti` insert in a small async dependency. The second keeps the blocking JWKS client in FastAPI's worker thread, as today, and is the reviewers' preferred option. On 2026-12-19 the only direct caller was `get_optional_user`; re-check with `grep -rn "get_current_user(" backend/app` before choosing.

### Key Decisions

| Decision | Chosen | Rejected, and the fact that rules it out |
|---|---|---|
| Audience | `<origin>/cli` (owner, 2026-12-19) | Bare origin: the owner chose the narrower resource. A token for the web UI, if one is ever issued, would need its own resource |
| `htu` source | `settings.oauth2_resource` + path | Request URL: the backend sees an internal host and no `/cli` prefix, so every proof would fail |
| Replay cache | Mongo collection with a TTL index | Memory in each pod: prod runs 2 replicas, so a replay sent to the other pod passes. Redis: the deployment has none |
| Who verifies the proof | The backend (FR-3) | Reuse the LiteLLM split, where the authnz gateway verifies it: no authnz gateway fronts `/cli` (ADR-P08, ADR-P10) |
| Bearer use of a bound token | Refused | Accepted as bearer: drops the key binding, which is the point of DPoP |
| JWKS library | `PyJWKClient`, as the Dex path uses | A new dependency: PyJWT 2.15.1 already verifies RS256 and EC with `cryptography`. RFC 7638 thumbprints are about 10 lines |

The ADR for these decisions is written in Slice 1. The next free number is the next `adr-u*` after the highest in `docs/adr/` on the merged tree (`ls docs/adr/ | sort`).

### Trade-offs

- One Mongo write per DPoP request costs latency in return for replay protection across replicas. The CLI sends a few requests per command.
- Without server nonces, a captured request can be replayed until it reaches the cache. It cannot be replayed after it. A proof stolen before its first use stays valid for up to twice `dpop_max_age_seconds` (an `iat` dated ahead by the full window). The proof does not cover the query string or the request body (RFC 9449 §4.3).

---

## Implementation Plan

**Placement invariant:** each requirement, test and doc edit lands in the slice where its statement first becomes true.

| Slice | Content | Depends on |
|---|---|---|
| 1 | `dpop.py`, `dpop_jti.py`, config keys, dispatch in `auth.py`, `test_auth_dpop.py` (AC-1 to AC-20), the ADR, a CHANGELOG entry. Config off by default | — |
| 2 | Env values in the dev overlay; release to dev; live check with a real cogito-host token from the k8s-auth side | Slice 1; k8s-auth registers the dev resource (`sub` mapping settled 2026-12-19) |
| 3 | Env values in the prod overlays (this repository and ai-playground-deploy); release to prod | Slice 2 passes; the owner approves |

## Implementation Checklist

- [x] Read ai-playground-deploy PR #16 `custom_auth.py` (owner permission)
- [x] Settle the client path and proof algorithm with the k8s-auth session (2026-12-19)
- [x] Slice 1, tests first (2026-12-19). `get_current_user` stays synchronous; the `jti` insert reaches the event loop through `anyio.from_thread.run` from FastAPI's worker thread, instead of a separate async dependency, so no route signature changes
- [x] Slice 2 dev settings: `OAUTH2_*` in this repository's `kubernetes/overlays/dev/kustomization.yaml` and in ai-playground-deploy's `kubernetes/overlays/dev/agent-knowledge-hub/backend-deployment.yaml` (2026-12-19)
- [ ] Slice 2 release to dev
- [ ] Slice 2 live check on dev with a real cogito-host token
- [x] Slice 3 prod settings written, not applied: `OAUTH2_*` in this repository's `kubernetes/overlays/prod/kustomization.yaml` and in ai-playground-deploy's `kubernetes/overlays/prod/agent-knowledge-hub/backend-deployment.yaml` (2026-12-19)
- [ ] Slice 3 prod apply, after the dev live check passes, k8s-auth registers the prod resource, and the owner approves

---

## Risk Register

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| `sub` differs from the Dex `name` for some users | Low (matched for the owner, 2026-12-19) | Ids split, or one person's `sub` equals another person's `name`. That acts as the other person on ownership checks, and as an admin if the other person is in `admin_user_set` | The measured-facts check gates Slice 2's dev settings (owner, 2026-12-19). No other guard exists |
| Clock skew between the signer and the pod | Low | Valid proofs refused | `dpop_max_age_seconds` is configurable. No guard exists today |
| The `jti` collection grows | Low | Mongo storage | The TTL index removes entries after the window |
| The branch on `feat/cogito-token-helper` merges first and conflicts with the relay client path | Medium | Rework in the client | The relay path is a separate route in `hub-request.sh` for Cogito sessions; the #347 helper stays the Dex fallback. Reconcile both in the client task |

## Open Questions

None open. The k8s-auth session answered both on 2026-12-19:

1. **Client path.** The session's harness relay sends the request itself. In a Cogito session `hub-request.sh` sends the request with no `Authorization` header to a loopback or Unix-socket URL the relay gives the harness. The relay adds `Authorization: DPoP <token>` and a fresh proof from the host's signer, with `htu` `https://agent-knowledge-hub.slac.stanford.edu/cli/api/...` and `ath` set, and forwards it to the hub. The token and key never enter the harness or a process argument, so ADR-U42 holds. Outside Cogito, `hub-request.sh` keeps the Dex path. Cogito builds the relay and the signer's allow-list of the six paths. k8s-auth registers both resources on the cogito-host client.
2. **Proof algorithm.** ES256 only (FR-3).

## Definition of Done

- [ ] AC-1 to AC-20 pass in CI on the PR head commit
- [ ] Dex and `X-Internal-Secret` tests pass unchanged
- [ ] `/security-review` run on the diff
- [ ] Dev live check passes with a real token (Slice 2)
- [ ] ADR merged; CHANGELOG entry written
- [ ] Handoff facts sent to the k8s-auth session in the PR description


## Problems & Solutions

### Problem: the security review of Slice 1 (4cb603c) found two unauthenticated 500s and three hardening gaps

**Found:** 2026-12-19, by the `/security-review` pass the Definition of Done requires. It found no authentication bypass.

| Finding | Fix |
|---|---|
| A proof `iat` written as a huge JSON integer raised `OverflowError` before any key check, so anyone could get a 500 | `iat` is converted to a float inside a `try`, and an overflow is refused |
| A `NaN` or infinite `iat` passed the window check and could crash the `jti` insert | `iat` must be finite |
| `htu` is compared on the normalized path, but the router does not remove dot segments, so `%2E%2E` could route a request elsewhere than the URI the proof names | A request path that has dot segments after percent-decoding is refused |
| The `jti` entry expired at `iat` plus the window, which a MongoDB clock ahead of a replica's could cut short | The entry lives until `max(iat, now)` plus the window plus 60 seconds |
| The access token's character set was not checked (FR-1) | Checked before verification |

Not fixed: while the issuer's JWKS endpoint is down, each DPoP request that gets through the checks done before the network call costs a blocking fetch of up to 5 seconds in a worker thread. The Dex client has the same behaviour. Outside an outage, PyJWT refreshes the JWKS at most once every 30 seconds.

---

## Board Review

**Verdict:** CLEAR WITH WARNINGS
**Date:** 2026-12-19
**Rounds:** 1 (the owner limited the board to one round unless a reviewer raised a blocker; none did)
**Not run:** codebase-arch-review, codebase-eng-review, doc-review, codebase-ux-review. The owner asked for a limited board.

| Reviewer | Result | Amended | Key findings |
|---|---|---|---|
| security-review | ⚠️ WARN | 11 design / 5 precision | No authentication bypass. Risks were the blocking JWKS client in an async path, the DEBUG header dump logging `DPoP`, and `sub` against `name` as an impersonation risk |
| standards-review | ⚠️ WARN | 7 design / 3 precision | RFC 9068 §4 `invalid_token` challenge, `application/at+jwt`, RFC 9110 §15.5.2 challenge on every 401, `htu` normalization over the raw path |

**Owner decisions (2026-12-19):**

| Question | Decision |
|---|---|
| Which 401 responses carry a challenge | Every 401, per RFC 9110, including the Dex Bearer path (FR-6) |
| `htu` comparison | Normalize both sides over the raw path (FR-3) |
| Admin rights for DPoP principals | Same as Dex: `admin_user_set` by `sub`. The security reviewer's `is_admin=False` amendment was not applied |
| When to settle `sub` against `name` | Before Slice 2 turns the branch on in dev |

**Accepted warnings:** The applied design amendments were not re-reviewed, because the board ran one round. The `sub` mapping is unmeasured and now gates Slice 2.
**Unresolved decisions:** none
**Amendments:** 17 design / 8 precision applied. One design amendment was rejected by owner decision: `is_admin=False` and its AC. Duplicate proposals for FR-3 `jwk` and `htu` were merged.

### Follow-ups (non-blocking)

- ~~Add a server-side `(method, path)` allow-list for DPoP principals.~~ Done in FR-7 and AC-20, 2026-12-19.
- Store SHA-256(`jti`) instead of the raw value (RFC 9449 §11.1 guidance).
- Also refuse any Bearer token whose unverified payload carries `cnf.jkt`, which is the RFC 9449 §7.2 test for a bound token. Document in FR-1 that §7.2 holds on stage because the Dex path refuses the token's `iss`.
- Decouple the `htu` base from `oauth2_resource` (`dpop_htu_base`) if the audience ever stops being `<origin>/cli`.
- Return 400 `invalid_request` when two `Authorization` headers arrive (RFC 9449 Figure 19).
- Use `re.fullmatch` for the `sub` check.
- Set `timeout=5` on the existing Dex `PyJWKClient` too; it uses the 30 s default today. This is outside this task.
- Re-check the PyJWT `iat` behaviour against 2.15.1: `backend/.venv` holds 2.12.1 while the lock pins 2.15.1.

### Reviewer output

<details>
<summary>security-review — Round 1 (PASS WITH WARNINGS)</summary>

## Summary
- The proof and token checks in FR-2 and FR-3 are complete against RFC 9449 §4.3: `ath`, the `cnf.jkt` thumbprint, `htu` built from configuration, and a `jti` cache shared by replicas are all present. The core verification design is sound.
- The most serious defect is the async decision in the Design section. If `get_current_user` becomes `async`, the synchronous `PyJWKClient` fetch (urllib, default timeout 30 s) and the RSA/EC verification run on the event loop, so one slow JWKS response stalls every request on the pod.
- The plan treats the `sub` versus Dex `name` question as a data-split risk. It is an authorization risk: `is_admin` and per-user ownership both key on that string. DPoP principals also reach every backend route, admin routes included, because `/cli/(.*)` forwards everything and no route check runs server-side.
- The existing DEBUG header dump in `get_current_user` redacts `Authorization` but not `DPoP`. It would log every proof on every request, successful ones included. AC-14 only covers refusals, so the tests would not catch this.
- Several smaller gaps need a sentence each: what happens when Mongo fails on the `jti` insert (it must fail closed), a type and length cap on `jti`, how header parsing works, PyJWT's `iat` leeway semantics, and the respx fixture, which cannot stub urllib.

## Issues
- major | DoS / async | The Design offers "make `get_current_user` async" as an option. `PyJWKClient` fetches with blocking `urllib` (PyJWT 2.15.1, `timeout` default 30 s; the Dex client at `backend/app/auth.py:27` sets none). Inside an `async def` dependency, a JWKS fetch or a hung s3df-oauth2 endpoint blocks the event loop for the whole pod, Dex and `X-Internal-Secret` traffic included. Today `get_current_user` is sync, so FastAPI runs it in the threadpool and this cannot happen.
- major | authz / identity mapping | The Risk Register rates "`sub` differs from the Dex `name`" as a split of installs and ratings. The same string feeds `is_admin = user_id in settings.admin_user_set` and every owner check in the routers. If the s3df-oauth2 `sub` namespace differs from Dex `name` (case, a domain suffix, federated or service identities), one person's `sub` can equal another person's Dex `name`, which is impersonation and possibly admin. The measurement has to gate any environment that holds real users or a non-empty admin set, not only the lowercasing decision.
- major | authz / confused deputy | The handoff calls the `hub-request.sh` route table "the allow-list", but nothing in the backend enforces it. The ingress forwards `/cli(/|$)(.*)` verbatim, so a DPoP principal can call any route, including `admin.py` (router-level `require_admin`) and `labels.py` admin endpoints. The token belongs to a host that runs an AI agent. Whether that agent may act with the user's admin rights should be a stated decision, not an accident of dispatch. See Decision 1.
- major | logging leakage | `backend/app/auth.py:92-96` redacts only `x-internal-secret` and `authorization` in the DEBUG header dump. The `DPoP` header (the full proof JWS, including `jti`, `ath` and the public key) would be logged on every request. This breaks NFR-2 on the success path, and AC-14 tests refusals only.
- medium | logging leakage | PyJWT exception text carries attacker input. For example, `PyJWK` raises `InvalidKeyError(f"kty is not found: {self._jwk_data}")`, which embeds the proof's `jwk`. The existing Dex path logs `str(exc)` (`auth.py:53`, `:74`). If the new verifier copies that pattern, it breaks NFR-2. Log the check name only.
- medium | replay cache / fail-closed | FR-4 maps `DuplicateKeyError` to 401 but says nothing about other insert failures (Mongo unreachable, write concern timeout, a `jti` over the index key limit). These must refuse, and 503 fits FR-2's JWKS precedent. A broad `except` that falls through to success would silently disable replay protection.
- medium | replay cache / integrity | Replay protection depends entirely on the unique index on `jti`. Beanie creates it in `init_beanie` at startup. If an earlier collection or a failed index build leaves it missing, duplicates insert silently and AC-2 still passes under `mongomock_motor`, depending on how it builds indexes. The plan needs a check, at startup or in a test against the real index spec, that the `jti` index is `unique` and the `expires_at` index has `expireAfterSeconds`.
- medium | input validation | `jti` is attacker-chosen. Require a `str` of bounded length, for example 1 to 128 characters, before the insert. Otherwise a long value raises a non-duplicate write error, which leads back to the fail-closed point above, or bloats the collection.
- medium | replay / double evaluation | `get_optional_user` calls `get_current_user(request)` directly (`auth.py:181`), outside FastAPI's per-request dependency cache. Any route that depends on both `get_optional_user` and `get_current_user`/`require_admin` would run the DPoP verifier twice. The second run hits its own `jti` and answers 401, or `None` from the optional path. No route does this today (checked with grep), but nothing prevents it. Cache the verified `User` on `request.state` and return it on a second call in the same request.
- minor | proof validation | PyJWT 2.15.1 `_validate_iat` raises `ImmatureSignatureError` when `iat > now + leeway`, with a default leeway of 0. Called without `leeway`, the library refuses a proof dated 1 s in the future, against FR-3's "±`dpop_max_age_seconds`". `int(payload["iat"])` also accepts the string `"123"`. The verifier should disable PyJWT's `iat` check, or pass `leeway`, and apply its own ±window check to a numeric `iat`.
- minor | proof validation | FR-3 needs `kty`/`crv` pinned to the `alg` allow-list (for example `kty=EC, crv=P-256` for ES256), with `oct` refused outright. "No private members" should name the set: `d`, `p`, `q`, `dp`, `dq`, `qi`, `oth`, `k`. If RS256 proofs are allowed (Open Question 2), cap the modulus size and fix `e` to 65537, so that an attacker-supplied key cannot make verification expensive before the thumbprint check rejects it.
- minor | check ordering / DoS | The plan fixes only that the `jti` insert comes last. The cheap local checks (proof header shape, `typ`, `alg`, `jwk` members, `htm`, `htu`, `iat`, and `ath` against the presented token) should run before any JWKS lookup. A malformed request then costs no network round trip and no RSA verification. PyJWT 2.15.1's 30 s `cooldown_duration` already limits forced refetches on an unknown `kid`, so this is hardening rather than a hole.
- minor | header parsing | FR-1 does not define how `Authorization` is parsed. Specify: the scheme compared case-insensitively (RFC 9110 §11.1; the LiteLLM hook does this), exactly two space-separated parts, and the token checked against the JWS compact charset. For the proof, use `request.headers.getlist("dpop")`, require length 1, and refuse a value that contains a comma. A proxy that merges duplicate headers joins them with commas, and a JWS never contains one.
- minor | htu | Starlette's `request.url.path` is the percent-decoded `scope["path"]`. The client signs the encoded URL. Slugs are `[a-z0-9-]` today, so no path collides, but building `htu` from `scope["raw_path"]` keeps the comparison byte-exact and avoids a `%2F`-style mismatch between the bytes signed and the path routed.
- minor | trade-off accuracy | Trade-offs says that a proof stolen before first use "is still valid for up to the `iat` window". With a ±W window, a proof dated `now+W` is accepted from `iat−W` to `iat+W`, so its lifetime is up to 2W (120 s at the default). The proof also does not cover the query string or the request body, so within that lifetime a captured, unused proof can carry a different body to `POST /api/skills`. RFC 9449 accepts both. State them.
- minor | test feasibility | The AC fixtures "serve the issuer key through a respx-stubbed JWKS". `PyJWKClient` fetches with `urllib`, not `httpx`, so respx cannot intercept it. The existing `backend/tests/test_auth.py` patches `app.auth._get_jwks_client` (`_mock_jwks`, `_mock_jwks_unreachable`). The new tests should patch the new client getter the same way.

## Opportunities
- Set `timeout=5` and keep `cooldown_duration` explicit on the new `PyJWKClient`, matching the LiteLLM hook (`timeout=5`). The same one-line change on the Dex client (`auth.py:27`, currently 30 s) would help, but it is outside this task. Report it only.
- Keep `get_current_user` synchronous and do the `jti` insert in a small separate `async` dependency that runs only when the DPoP branch authenticated (for example, it reads a `request.state.dpop_pending_jti` marker). This avoids converting `get_optional_user` and every direct caller, and it keeps the JWKS fetch in the threadpool. The alternative is `async` plus `run_in_threadpool` around the verifier's sync part.
- The Bearer-path `iss` refusal in FR-1 is defense in depth: the Dex path already refuses an s3df-oauth2 token on signature, `iss` and `aud`. Its real value is AC-10 (no Dex JWKS fetch), which is cheap. Keep it, but it should not be counted as the control that preserves the key binding.
- Server-side route allow-list for DPoP principals: a set of `(method, path-regex)` pairs mirroring the `hub-request.sh` table, checked in the DPoP branch. It makes the handoff's "allow-list" true on both ends and costs about 10 lines. If the owner prefers not to, Decision 1's `is_admin=False` default covers the highest-impact part.
- `re.match(r"^...$", s)` matches `s` with a trailing `\n`. The new `sub` check should use `re.fullmatch`. The value is stripped first, so the plan as written is safe, but `fullmatch` does not depend on the strip.
- An authnz/oauth2-proxy gateway in front of `/cli` would let the hub copy the LiteLLM split exactly (gateway verifies the proof, hook checks `cnf.jkt` against a forwarded header). That is more infrastructure than about 150 lines of verifier, and the hub has no such gateway today (ADR-P08, ADR-P10). The plan's choice is the cheaper one.

## Decisions Required
### Decision: Authority of DPoP principals on admin and non-CLI routes
- **Severity:** judgement-call
- **Question:** Should a request authenticated by an s3df-oauth2 DPoP token (held by a Cogito host that runs an AI agent) get admin rights when `sub` is in `admin_user_set`, and may it call routes outside the `hub-request.sh` table?
- **Options:** A) The DPoP branch always sets `is_admin=False`; routes are otherwise unrestricted. B) Option A plus a server-side `(method, path)` allow-list matching the `hub-request.sh` table. C) Same authority as the Dex path (the plan as written).
- **Assumed:** A. It removes the highest-impact consequence of a signer that signs more than intended, or of a `sub` collision. It costs no CLI function, because no `hub-request.sh` route needs admin. B is listed under Opportunities.
- **Impact if wrong:** If the owner picks C, admins can use admin endpoints from Cogito sessions. The Amendment line on FR-1 `is_admin` is then dropped. If the owner picks B, Slice 1 gains the allow-list and one AC.

### Decision: When the `sub` versus `name` measurement must happen
- **Severity:** judgement-call
- **Question:** Must "User id equals `sub`" be measured, and the mapping settled, before the branch is enabled anywhere with real users (dev in Slice 2), or only before prod?
- **Options:** A) Before Slice 2 enables the env values on dev. B) Before Slice 3 only.
- **Assumed:** A. Dev has real SLAC users signing in, and a collision there is still impersonation.
- **Impact if wrong:** With B, Slice 2 may run with a mismatched mapping for a while. The data written under the wrong ids would need cleanup.

## Amendments
- design: Design › "`get_current_user` is synchronous today…" paragraph. Constrain the async option so that blocking work cannot reach the event loop.
    Current: "Slice 1 either makes `get_current_user` async (FastAPI accepts both, and its callers are dependencies only) or runs the DPoP branch as a separate async dependency."
    Replace: "Slice 1 either makes `get_current_user` async, with the JWKS lookup and all signature verification run through `starlette.concurrency.run_in_threadpool`, or keeps it synchronous and runs only the `jti` insert in a separate async dependency. `PyJWKClient` fetches with blocking urllib, so calling it directly from an `async def` stalls the pod's event loop. The new `PyJWKClient` sets `timeout=5`."
- design: FR-1, third bullet. Default DPoP principals to non-admin (Decision 1).
    Current: "`is_admin` comes from `settings.admin_user_set` as today."
    Replace: "`is_admin` is always `False` for a DPoP principal (Decision 1 of the round-1 security review); the Dex and `X-Internal-Secret` paths keep `settings.admin_user_set`. AC-17: a DPoP request whose `sub` is in `admin_user_set` gets 403 from an admin route."
- design: FR-1, new bullet. Redact the proof in the existing DEBUG header dump.
    Current: (none)
    Replace: "- The DEBUG header dump at the top of `get_current_user` adds `dpop` to its redacted names beside `authorization` and `x-internal-secret`. AC-14 also covers a successful request (AC-1) logged at DEBUG."
- design: FR-1, new bullet. Define header parsing.
    Current: (none)
    Replace: "- The `Authorization` scheme is compared case-insensitively (RFC 9110 §11.1), the value must split into exactly two parts, and the token must match the JWS compact charset. `request.headers.getlist(\"dpop\")` must have length 1, and a value containing `,` is refused."
- design: FR-1, new bullet. Evaluate once per request.
    Current: (none)
    Replace: "- A verified DPoP `User` is cached on `request.state`, and a second call in the same request returns it without re-verifying, so `get_optional_user`'s direct call to `get_current_user` cannot consume the `jti` twice."
- design: FR-3, `jwk` bullet. Pin the key type and name the private members.
    Current: "an asymmetric `alg` from an explicit allow-list (Open Question 2), and a public `jwk` with no private members."
    Replace: "an asymmetric `alg` from an explicit allow-list (Open Question 2), and a public `jwk` whose `kty`/`crv` match that `alg` (`oct` is always refused) and which carries none of `d`, `p`, `q`, `dp`, `dq`, `qi`, `oth`, `k`. If RS256 is allowed, the modulus is 2048 to 4096 bits and `e` is 65537."
- design: FR-3, `iat` bullet. Fix the PyJWT leeway interaction and the claim type.
    Current: "`iat` lies within ±`settings.dpop_max_age_seconds` of the server clock."
    Replace: "`iat` is a JSON number and lies within ±`settings.dpop_max_age_seconds` of the server clock. The proof is decoded with PyJWT's own `iat` check off (`options={\"verify_iat\": False}`), or with `leeway=settings.dpop_max_age_seconds`, because PyJWT 2.15.1 otherwise refuses any `iat` later than now. `jti`, `htm`, `htu`, `iat` and `ath` are required claims."
- design: FR-3, new bullet. Order the checks.
    Current: (none)
    Replace: "- Order: proof header and `jwk` shape, then `htm`, `htu`, `iat` and `ath`, then the access token (FR-2, the first network use), then the thumbprint against `cnf.jkt`, then the proof signature, then the `jti` insert. A malformed request makes no JWKS lookup."
- design: FR-4. Fail closed, validate `jti`, and verify the indexes.
    Current: "- Inserting a duplicate `jti` raises `DuplicateKeyError`, which maps to 401."
    Replace: "- `jti` must be a string of 1 to 128 characters. Inserting a duplicate `jti` raises `DuplicateKeyError`, which maps to 401. Any other insert error answers 503 and never authenticates the request. A test asserts that the `DpopProofJti` index spec has `unique=True` on `jti` and `expireAfterSeconds=0` on `expires_at`."
- design: FR-6, second bullet. Ban exception text in logs.
    Current: "The log line names the failed check and never the token or proof."
    Replace: "The log line names the failed check and never the token, the proof, or the text of a PyJWT exception, which can embed the proof's `jwk` or header."
- design: Risk Register, first row. Restate the impact as an authorization risk and gate on it (Decision 2).
    Current: "| `sub` differs from the Dex `name` for some users | Medium | A user's installs and ratings split across two ids | The measured-facts check before Slice 2. No guard exists today |"
    Replace: "| `sub` differs from the Dex `name` for some users | Medium | Ids split, or one person's `sub` equals another person's `name`, which acts as that person on ownership checks | The measured-facts check gates Slice 2's dev env values; DPoP principals are never admin (FR-1). No other guard exists |"
- precision: FR-5, second bullet. The https check names "the two URLs", but three settings are URLs.
    Current: "and the two URLs are `https`."
    Replace: "and all three are `https` URLs; `oauth2_resource` is stored without a trailing slash."
- precision: FR-6, first bullet. Scope the challenge header to the DPoP branch so AC-13 stays true.
    Current: "Every refusal answers HTTP 401 with `WWW-Authenticate: DPoP algs=\"<allow-list>\"`"
    Replace: "Every refusal from the DPoP branch (and the FR-1 Bearer-`iss` refusal) answers HTTP 401 with `WWW-Authenticate: DPoP algs=\"<allow-list>\"`; Dex-path refusals are unchanged"
- precision: Trade-offs, second bullet. Correct the proof lifetime and name what the proof does not cover.
    Current: "A proof stolen before the first use is still valid for up to the `iat` window."
    Replace: "A proof stolen before the first use is still valid for up to twice `dpop_max_age_seconds` (an `iat` dated ahead by the full window), and the proof does not cover the query string or the request body (RFC 9449 §4.3)."
- precision: FR-3, `htu` bullet. Use the raw path.
    Current: "`htu` equals `settings.oauth2_resource` + `request.url.path`"
    Replace: "`htu` equals `settings.oauth2_resource` + the request's raw path (`request.scope[\"raw_path\"]`, decoded as ASCII)"
- precision: Acceptance criteria intro. respx cannot stub `PyJWKClient`.
    Current: "The fixtures generate an RSA issuer key served through a respx-stubbed JWKS"
    Replace: "The fixtures generate an RSA issuer key and patch the new JWKS client getter, as `backend/tests/test_auth.py` `_mock_jwks` does for Dex (`PyJWKClient` fetches with urllib, which respx does not intercept)"

TOTAL: 11 design, 5 precision

## Status
PASS WITH WARNINGS

</details>

<details>
<summary>standards-review — Round 1 (PASS WITH WARNINGS)</summary>

## Summary

- The DPoP proof checks in FR-3 and FR-4 match RFC 9449 §4.3 items 1–12, §7.2 (a bound token sent as Bearer is refused) and §11.1 (the `iat` window and a `jti` cache shared by replicas). Leaving out server nonces conforms, because §4.3 item 10 applies only "if the server provided a nonce value".
- Two MUST-level deviations, both fixed by amendments: FR-6 omits the `error="invalid_token"` code that RFC 9068 §4 requires, and does not give every 401 a matching challenge as RFC 9110 §15.5.2 requires (Bearer and no-credential refusals are unspecified, and the Bearer path sends no challenge today).
- FR-2 refuses `typ: application/at+jwt`, which RFC 9068 §4 says must be accepted.
- `htu` is compared as an exact string with no RFC 3986 normalization (RFC 9449 §4.3 SHOULD) and against the ASGI-decoded path. Today's slugs hide the problem.
- The plan does not pin the RFC 7638 thumbprint member sets, does not tie the proof key to its `alg` (RFC 8725 §3.1), and does not say that missing `jti`/`htm`/`htu`/`iat` claims are refused. All cited RFCs are current; neither erratum affects the design.

```
Standards Review complete — Mode: Codebase
─────────────────────────────────────────────────────
Register:      9 standards (named in plan: 3, implied: 6, omitted by cap: 0)
Verified:      9 against source · unverified: 0 · obsolete or superseded cited: 0
Results:       conforms 3 · documented deviation 0 · undocumented 5 (MUST 2, SHOULD 2, other 1) · not addressed 3
─────────────────────────────────────────────────────
Status: PASS WITH WARNINGS
```

> Mode: Codebase

### Standards register

Every row was checked against the RFC text fetched from rfc-editor.org on 2026-12-19. Status and `Updated by` come from the rfc-editor.org JSON metadata. Errata come from errata.rfc-editor.org.

| Standard | Version and status | Where the plan relies on it | Named in plan? | Result |
|---|---|---|---|---|
| RFC 9449 (DPoP) | Proposed Standard, Sep 2023. Not obsoleted or updated. One verified erratum (7646, §4.2, "authentication server" changed to "authorization server"), which has no effect here | FR-3, FR-4, FR-6, Non-Goals | yes | Conforms on §4.2/§4.3 checks 1–12, §7.2 and §11.1. Deviates from §4.3 htu normalization (SHOULD) and §7.1 `error` parameter (SHOULD) |
| RFC 9068 (JWT access token profile) | Proposed Standard, Oct 2021. Not obsoleted or updated. One erratum (8802), rejected | FR-2, AC-11 | yes | Deviates from §4 on `typ` (MUST accept `application/at+jwt` too) and on the error code (MUST `invalid_token`) |
| RFC 7638 (JWK thumbprint) | Proposed Standard. Not updated | FR-3 thumbprint, Key Decisions › JWKS library | yes | Conforms in intent. Member sets per key type are not pinned |
| RFC 8037 §2 (OKP thumbprint members) | Proposed Standard | Thumbprint, if the allow-list ever holds EdDSA | no | Not addressed. Matters only if Open Question 2 picks EdDSA |
| RFC 8725 (JWT BCP, BCP 225) | Best Current Practice. Not updated | FR-2 RS256 only; FR-3 alg allow-list; FR-1 bearer issuer split | no | Conforms to §3.1, §3.11, §3.12. §3.1 "each key MUST be used with exactly one algorithm" needs the proof `jwk` tied to the header `alg` |
| RFC 9110 (HTTP Semantics) | Internet Standard (STD 97) | §11.1 scheme matching, §15.5.2 401 challenge, §7.1 target URI for `htu` | no | Deviates: §15.5.2 MUST send a challenge on every 401; §11.1 scheme is case-insensitive |
| RFC 6750 (Bearer) | Proposed Standard. Updated by RFC 8996 and RFC 9700, neither of which touches §3 | Error codes that RFC 9068 §4 and RFC 9449 §7.1 point to | no | Not addressed (see RFC 9068 row) |
| RFC 3986 §6.2.2–6.2.3 (URI normalization) | Internet Standard (STD 66) | `htu` comparison | no | Not addressed |
| RFC 7515 §2 (base64url, no padding) | Proposed Standard | `ath`, `cnf.jkt` | no | Not stated. Implied by "base64url" |

Omitted by the cap: none. Considered and ruled out: RFC 8707 (resource indicators: the AS sets `aud`, and the hub only compares it), RFC 7800 (`cnf` structure, used only through RFC 9449 §6.1), RFC 9700 (OAuth security BCP; nothing here departs from it).

## Issues

- major | errors | RFC 9068 §4 says "in case of any failure in the validation checks listed above, the [server] response MUST include the error code "invalid_token"". FR-6 specifies `WWW-Authenticate: DPoP algs="<allow-list>"` with no `error` parameter, so token failures do not conform. RFC 9449 §7.1 adds that an `error` parameter "SHOULD be included" when the request carried a token and that `invalid_dpop_proof` marks a bad proof. The error code names the failed class (token or proof), not the check, so it does not conflict with the generic body or NFR-2.
- major | errors | RFC 9110 §15.5.2: "The server generating a 401 response MUST send a WWW-Authenticate header field ... containing at least one challenge applicable to the target resource." FR-6 says "every refusal" but does not say which challenge a Bearer refusal or a request with no credentials gets. A DPoP-only challenge on a Dex Bearer failure points the client at the wrong scheme, and advertising DPoP while the branch is off (FR-5, stage) offers a scheme the server refuses. RFC 9449 §7.2 RECOMMENDS: no credentials → `Bearer, DPoP algs="…"` with no error; a mechanism that is unambiguous gets the error on its own challenge. The Bearer path sends no `WWW-Authenticate` at all today (`get_current_user` raises a bare `HTTPException(401)`); that existing gap is outside this task, but FR-6 makes the hub's 401s a contract and should cover them.
- minor | token typ | RFC 9068 §4: "The resource server MUST verify that the "typ" header value is "at+jwt" or "application/at+jwt" and reject tokens carrying any other value." FR-2 and AC-11 accept only `at+jwt`, so a conforming token typed `application/at+jwt` would be refused. RFC 7515 §4.1.9 also makes the `application/` prefix optional and the media type case-insensitive.
- minor | htu | RFC 9449 §4.3: "servers SHOULD employ syntax-based normalization (Section 6.2.2 of [RFC3986]) and scheme-based normalization (Section 6.2.3 of [RFC3986]) before comparing the htu claim." FR-3 compares strings exactly and does not record that choice, which is an undocumented SHOULD deviation. A client that sends `https://Agent-Knowledge-Hub.slac.stanford.edu:443/cli/...` is refused. A second, related defect: Starlette's `request.url.path` is `scope["path"]`, which ASGI percent-decodes, while the client signs the encoded URI. Today's slugs are `[a-z0-9-]`, so nothing breaks yet; the first path segment that needs encoding will fail.
- minor | scheme | RFC 9110 §11.1: an auth scheme "uses a case-insensitive token to identify the authentication scheme". FR-1 dispatches on the literal prefix `Authorization: DPoP`, as Path 3 does for `Bearer ` today. Downgrade safety holds either way, because a lowercase `bearer` request falls through to 401 today. The cost is interoperability with a client that sends `dpop`.
- minor | proof claims | RFC 9449 §4.3 item 3 requires "All required claims per Section 4.2 are contained in the JWT", which are `jti`, `htm`, `htu`, `iat`, and `ath` when a token is presented. FR-3 lists checks on each claim but never states that a missing `jti`, `htm`, `htu` or `iat` is refused. Only AC-8 tests a missing claim (`ath`).
- minor | thumbprint | RFC 7638 §3 and §3.2 fix the input as only the required members, ordered lexicographically, with no whitespace, hashed as UTF-8: EC `crv,kty,x,y`, RSA `e,kty,n`, and OKP `crv,kty,x` (RFC 8037 §2). RFC 9449 §6.1 requires `jkt` to be the base64url SHA-256 thumbprint. FR-3 says "RFC 7638 SHA-256 thumbprint" and Key Decisions says "about 10 lines", but neither pins the member sets or limits `kty` to what the allow-list implies. PyJWT has no thumbprint helper: no `thumbprint` symbol exists in the installed `backend/.venv` copy (2.12.1). The plan's 2.15.1 was not checked.
- minor | proof key and alg | RFC 8725 §3.1 says "each key MUST be used with exactly one algorithm, and this MUST be checked". FR-3 checks `alg` against an allow-list and checks that `jwk` is public, but does not say the `jwk`'s `kty`/`crv` must match the header `alg` (for example, ES256 requires EC P-256). Building the key as `PyJWK(jwk, algorithm=header_alg)` makes PyJWT enforce the match.

## Opportunities

- Bearer downgrade (RFC 9449 §7.2) conforms. The plan keys refusal on the unverified `iss`, while the RFC's test is whether the token is "DPoP-bound". Also refusing any Bearer token whose unverified payload carries `cnf.jkt` would match the RFC's wording directly and would keep holding if another bound-token issuer appeared. When the branch is off, no `iss` pre-check runs, but the Dex path still refuses the token on `iss`, so §7.2 holds there too. Writing that sentence into FR-1 would document why stage conforms.
- PyJWT's `_validate_iat` raises `ImmatureSignatureError` when `iat > now + leeway` and never checks an old `iat` (read in the installed `backend/.venv` copy of `jwt/api_jwt.py`). The proof's ±window therefore needs `leeway=dpop_max_age_seconds` on the proof decode only, plus a manual lower-bound check, or `verify_iat` off and both bounds checked by hand. The access-token decode must not inherit that leeway. Recording this in FR-3 would save the implementer a surprise.
- RFC 9449 §11.1 says a server tracking `jti` values "should reject DPoP proof JWTs with unnecessarily large jti values or store only a hash thereof" (lowercase, so guidance, not a requirement). Storing SHA-256(`jti`) in `DpopProofJti` bounds index entry size and keeps the raw value out of the database as well as the logs, which suits NFR-2. The risk is small, because the insert runs only after every check passes.
- RFC 9449 §11.1 scopes `jti` uniqueness "in the context of the target URI". A global unique index is stricter and conforms. Nothing to change. This bullet only records that the choice was checked.
- `htu` is built from `settings.oauth2_resource`, which is also the expected `aud`. The two match only because the owner chose `<origin>/cli` as the audience. A separate `dpop_htu_base` setting, or a startup check that `oauth2_resource` has no trailing slash, would prevent a doubled `/` and would decouple the two if the audience ever changes.
- Neither RFC 9068 §4 nor RFC 9449 §7.1 says what to do when two `Authorization` headers arrive. RFC 9449 §7.2 Figure 19 shows a 400 `invalid_request` for that case. `request.headers.get` takes the first header, so the code silently picks one. This is an optional hardening.
- The installed `backend/.venv` holds PyJWT 2.12.1, but the plan's Measured facts says `pyjwt==2.15.1` from `backend/requirements.lock`. Library-behaviour findings above were read from 2.12.1, so recheck them against the locked version before relying on them.

## Decisions Required

### Decision: htu comparison — normalize or exact match
- **Severity:** judgement-call
- **Question:** Should the backend normalize `htu` per RFC 3986 §6.2.2–6.2.3 before comparing (RFC 9449 §4.3 SHOULD), or keep exact string equality and record the deviation?
- **Options:** A) Normalize both sides: lowercase scheme and host, drop the default port `:443`, uppercase percent-encoding hex, decode percent-encoded unreserved characters, remove dot segments, drop query and fragment from the claim; build the server side from the raw (still encoded) request path. B) Keep exact match and add a Key Decisions row: the only client is the cogito signer, which emits one fixed form, so a non-normalized URI is refused.
- **Assumed:** A. It is a small pure function with direct unit tests, and it removes the decoded-path mismatch described in Issues.
- **Impact if wrong:** With B, a client emitting `:443`, mixed-case host or encoded characters gets 401 with nothing in the plan explaining why; the amendment's AC-4b row is dropped and a Key Decisions row is added instead.

### Decision: WWW-Authenticate challenges on Bearer and no-credential 401s
- **Severity:** judgement-call
- **Question:** Should this task make every 401 from `get_current_user` carry a challenge per RFC 9110 §15.5.2 and RFC 9449 §7.2, including the Dex Bearer path that sends none today, or limit FR-6 to refusals on the DPoP path?
- **Options:** A) All 401s: no credentials → `Bearer, DPoP algs="…"` (DPoP part only when the branch is on); Bearer failure → `Bearer error="invalid_token"`; DPoP token failure → `DPoP error="invalid_token", algs="…"`; DPoP proof failure → `DPoP error="invalid_dpop_proof", algs="…"`. B) DPoP refusals only; file the existing Bearer gap as a follow-up.
- **Assumed:** A. FR-6 already says "every refusal", adding a response header does not break AC-13 (the existing tests assert status codes and bodies), and RFC 9449 §7.2 frames challenges as a property of a server that supports both schemes.
- **Impact if wrong:** With B, the Bearer and no-credential paths keep violating RFC 9110 §15.5.2, and FR-6 must be reworded to name only the DPoP path.

## Amendments

- design: FR-6 › first bullet — conform to RFC 9068 §4, RFC 9449 §7.1–7.2 and RFC 9110 §15.5.2.
    Current: `- Every refusal answers HTTP 401 with \`WWW-Authenticate: DPoP algs="<allow-list>"\` (RFC 9449 §7.1) and a generic body.`
    Replacement: `- Every 401 carries a \`WWW-Authenticate\` challenge (RFC 9110 §15.5.2) and a generic body. No credentials: \`Bearer, DPoP algs="<allow-list>"\`, with no error (RFC 9449 §7.2). A failed DPoP token check: \`DPoP error="invalid_token", algs="<allow-list>"\` (RFC 9068 §4 requires \`invalid_token\`). A failed proof check: \`DPoP error="invalid_dpop_proof", algs="<allow-list>"\` (RFC 9449 §7.1). A failed Bearer check: \`Bearer error="invalid_token"\`. While the branch is off (FR-5), no challenge names DPoP. The error code names the class of failure, never the check.`
- design: Acceptance criteria — add a row after AC-16 so the challenge contract has a test.
    Current: `| AC-16 | The JWKS endpoint is unreachable | 503 |`
    Replacement: `| AC-16 | The JWKS endpoint is unreachable | 503 |` followed by `| AC-17 | A refused token, a refused proof, a refused Bearer token, and no credentials | Each 401 carries the FR-6 challenge: \`invalid_token\`, \`invalid_dpop_proof\`, \`Bearer error="invalid_token"\`, and \`Bearer, DPoP algs=…\` with no error |`
- design: FR-2 › first bullet — accept both `typ` values RFC 9068 §4 requires.
    Current: `- The JOSE header \`typ\` is \`at+jwt\` (RFC 9068). The algorithm is RS256 only.`
    Replacement: `- The JOSE header \`typ\` is \`at+jwt\` or \`application/at+jwt\`, compared case-insensitively (RFC 9068 §4; RFC 7515 §4.1.9). Any other value is refused. The algorithm is RS256 only.`
- design: FR-3 › `htu` bullet — normalize per RFC 9449 §4.3 (Decision: htu comparison, option A).
    Current: `- \`htu\` equals \`settings.oauth2_resource\` + \`request.url.path\`, with no query or fragment. The backend never builds \`htu\` from the request's own scheme or host: behind the HTTPRoute it sees the internal host and a path with \`/cli\` removed.`
    Replacement: `- \`htu\`, with its query and fragment removed, equals \`settings.oauth2_resource\` + the request's raw path (\`request.scope["raw_path"]\`, still percent-encoded; not \`request.url.path\`, which ASGI decodes). Both sides pass through RFC 3986 §6.2.2 and §6.2.3 normalization before comparison (RFC 9449 §4.3 SHOULD): lowercase scheme and host, drop the default port \`:443\`, uppercase percent-encoding hex digits, decode percent-encoded unreserved characters, and remove dot segments. The backend never builds \`htu\` from the request's own scheme or host: behind the HTTPRoute it sees the internal host and a path with \`/cli\` removed.`
- design: Acceptance criteria — add a row after AC-4 that tests the normalization.
    Current: `| AC-4 | \`htu\` names another path, another host, or the internal URL | 401 |`
    Replacement: `| AC-4 | \`htu\` names another path, another host, or the internal URL | 401 |` followed by `| AC-4b | \`htu\` differs from the expected URI only by host case, an explicit \`:443\`, or a query string | 200 |`
- design: FR-1 › first bullet — match the scheme case-insensitively (RFC 9110 §11.1).
    Current: `- \`Authorization: DPoP <token>\` goes to the new verifier (FR-2, FR-3).`
    Replacement: `- \`Authorization: DPoP <token>\` goes to the new verifier (FR-2, FR-3). The scheme name is matched case-insensitively (RFC 9110 §11.1), so \`dpop\` and \`DPOP\` also reach it.`
- design: FR-3 › first bullet — tie the proof key to its algorithm (RFC 8725 §3.1).
    Current: `- The proof's JOSE header has \`typ\` \`dpop+jwt\`, an asymmetric \`alg\` from an explicit allow-list (Open Question 2), and a public \`jwk\` with no private members.`
    Replacement: `- The proof's JOSE header has \`typ\` \`dpop+jwt\`, an asymmetric \`alg\` from an explicit allow-list (Open Question 2), and a public \`jwk\` with no private members (\`d\`, \`p\`, \`q\`, \`dp\`, \`dq\`, \`qi\`, \`oth\`, \`k\`). The \`jwk\`'s \`kty\` and \`crv\` must match \`alg\` (for example, ES256 requires EC P-256), so the key is used with exactly one algorithm (RFC 8725 §3.1); build it with \`PyJWK(jwk, algorithm=alg)\`.`
- precision: FR-3 — state that all claims required by RFC 9449 §4.2 must be present, and how `ath` is encoded. Add as a new first bullet under "Exactly one `DPoP` header is present, and:".
    Current: (no bullet)
    Replacement: `- The proof carries \`jti\`, \`htm\`, \`htu\`, \`iat\` and \`ath\` (RFC 9449 §4.3 item 3); a proof missing any of them is refused. \`ath\` and \`cnf.jkt\` are base64url without padding (RFC 7515 §2).`
- precision: Acceptance criteria › AC-8 — cover the other required claims.
    Current: `| AC-8 | \`ath\` is missing or wrong | 401 |`
    Replacement: `| AC-8 | \`ath\` is missing or wrong, or the proof lacks \`jti\`, \`htm\`, \`htu\` or \`iat\` | 401 |`
- precision: FR-3 › thumbprint bullet — pin the RFC 7638 input.
    Current: `- The RFC 7638 SHA-256 thumbprint of \`jwk\` equals the token's \`cnf.jkt\`.`
    Replacement: `- The RFC 7638 SHA-256 thumbprint of \`jwk\`, base64url-encoded, equals the token's \`cnf.jkt\` (RFC 9449 §6.1). The thumbprint input holds only the required members, in lexicographic order, with no whitespace: EC \`{"crv","kty","x","y"}\`, RSA \`{"e","kty","n"}\`, OKP \`{"crv","kty","x"}\` (RFC 8037 §2). A \`kty\` that no allowed \`alg\` uses is refused. A unit test checks the function against the RFC 7638 §3.1 example value.`

TOTAL: 7 design, 3 precision

## Status
PASS WITH WARNINGS — no MUST-level deviation is left that an amendment does not fix. The warnings are the two judgement-call decisions, htu normalization and the 401 challenge scope, and the SHOULD-level items that stay open until the amendments are applied.

</details>
