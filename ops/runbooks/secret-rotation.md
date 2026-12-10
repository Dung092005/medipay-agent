# Secret rotation runbook

Rotate in the provider secret manager, not in Git or `.env.example`.

1. Create a replacement credential with least privilege and record its owner,
   scope and expiry in the provider system.
2. Update Render/API and local ignored `.env` values; restart/recreate the
   service without rebuilding an image containing secrets.
3. Run authenticated `/ready`, `/chat`, `/analyze`, admin and projection smoke.
4. Revoke the old credential and verify an old-token/old-key negative test.
5. Scan tracked files, Docker context, image layers, CI logs and Vercel bundle;
   attach only redacted evidence to the release record.

The Firebase Admin private key supplied during development is a rotation
blocker until this sequence is completed. Do not copy it into this repository.

## Rotating `API_KEY_HASH_PEPPER`

`API_KEY_HASH_PEPPER` is used to compute HMAC-SHA256 digests of user MediPay API keys.
**Impact:** Changing `API_KEY_HASH_PEPPER` immediately invalidates **all** existing user API keys across the platform.

1. Announce a scheduled rotation window to API key users in advance so they can regenerate keys afterward.
2. Generate a new 32+ byte random secret and store it in the Render secret manager (never in Git or `.env.example`).
3. Mark previously active keys as revoked in PostgreSQL (`UPDATE public.api_keys SET revoked_at = now() WHERE revoked_at IS NULL;`) for clean audit history.
4. Restart/recreate the Render API service to pick up the new `API_KEY_HASH_PEPPER`, and flush Redis API key cache entries (`medipay:cache:api_key_auth:*`).
5. Verify an old key receives `401 invalid_api_key` and a newly created key works on `POST /api/v1/chat`.

## Emergency Revocation of All API Keys for a User

If a user account or key set is suspected compromised:

1. Revoke all active keys owned by the target `owner_uid` in PostgreSQL:
   ```sql
   UPDATE public.api_keys
   SET revoked_at = now()
   WHERE owner_uid = '<TARGET_FIREBASE_UID>'
     AND revoked_at IS NULL;
   ```
2. If Redis is enabled, delete cached `medipay:cache:api_key_auth:*` entries (or wait up to 60 seconds, the hard upper bound of L1/L2 positive cache TTL).
3. Verify subsequent requests with the compromised key fail with `401 invalid_api_key`.
