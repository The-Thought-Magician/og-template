# Certificates from an ACME server

- This part issues certificates from an ACME server (RFC 8555) when its https address is set.
- With no address, every certificate comes from our own authority, as before.
- Code: `api/app/cloud/network/acme.py` (the client), `acme_account.py` (the account key and the call), `tables_acme.py` (the table), `settings_acme.py` (the settings).
- All four clouds' certificate calls take this path, because they all call `authority.issue` or `authority.issue_keyed`.
- Oracle has no setting of its own for it; the refusal of the earlier pass is gone.

## Settings

- `NETWORK_ACME_DIRECTORY`: the https address of the directory. Empty means off.
- `NETWORK_ACME_EMAIL`: the contact address sent with the account. Empty means none is sent.
- `NETWORK_ACME_CHALLENGE`: `http-01` (default) or `dns-01`.
- `NETWORK_ACME_POLL_SECONDS`: seconds between two checks, default 2.
- `NETWORK_ACME_TRUST_CONFIG`: the full name of a Certificate Manager trust config, `projects/P/locations/L/trustConfigs/N`. When set, the ACME client trusts only that config's anchors and intermediates for the directory's https; empty means the machine's own CA list.

## How a name is proved

- `http-01`: the CA asks for `http://<name>/.well-known/acme-challenge/<token>` on port 80.
  - Our proxy answers it from `acme.ANSWERS`, for any host, and it runs while the directory is set and the challenge is `http-01`, even when no gateway or balancer is on.
  - The proxy listens on 127.0.0.1 and `NETWORK_PROXY_PORT` (8450), so the owner forwards port 80 of the name to that port.
- `dns-01`: the CA asks for a TXT record at `_acme-challenge.<name>`.
  - Our DNS server answers it from `acme.ANSWERS`, only for a name in a zone it holds, and it runs while the directory is set and the challenge is `dns-01`.
  - A name outside our zones gets REFUSED, with the AA bit clear, even when an answer is waiting.
  - The DNS server listens on 127.0.0.1 and `NETWORK_DNS_PORT` (8453), so the owner delegates the zone to this machine and forwards port 53 to that port.
- Answers are kept in memory for the length of one order. They are not in the database.
- A name the order did not ask for gets no answer; a token that is not a plain token is refused.

## The account key

- One account key per directory and contact address, made on first use, P-256, kept in `network_acme_accounts`, sealed with CLOUD_SECRET through `auth.box`.
- Two calls at once make one key: the insert does nothing when the row exists, and the row is read again.
- The key is kept in the database and not in a file, so a restore of the database brings the account back.

## What the client does

- It signs every request as a JWS (ES256), with a nonce used once. A refused nonce (`badNonce`) is retried once.
- It orders the names, proves each one, sends a CSR with the names, and downloads the chain.
- The leaf key is new for each certificate. Amazon, Google and Azure drop it, as they did for our own authority; Oracle returns it, as Oracle does.

## Limits and refusals

- Wildcard names are refused for now.
- A name must be a plain lowercase host name; at most 100 names per order.
- An address that is not https is refused.
- The certificate lifetime is set by the server, so `NETWORK_CERTIFICATE_DAYS` does not apply to ACME.
- Documents over 1 MB are refused; one request waits at most 30 seconds.
- An order polls at most 30 times, so it ends in a plain sentence when the CA is slow.
- A refusal reaches the caller as the cloud's own bad-request code, with the CA's sentence, and the call's database changes are rolled back.
- An order runs inside the call's transaction, so the call holds its database transaction while the CA answers.

## Not confirmed

- Which public certificate authority the owner will use, and its rate limits.
- The flow was checked line by line against the text of RFC 8555 (sections 6.2, 6.3, 6.5, 7.2, 7.4, 7.4.2, 7.5.1, 8.1, 8.3 and 8.4): the nonce, badNonce retry, POST-as-GET, the challenge's `{}` payload, the finalize CSR in base64url DER, the certificate download media type, the dns-01 record name and value, and the http-01 path all match.
- The status values of RFC 8555 section 7.1.6 and any Retry-After header were not in the text read; the poll does not honour Retry-After.
- The flow has not been checked against a real server.
- Whether the CA's account and order answers match the fake server of the tests in every detail (for example the `Location` headers and the order states).
- The owner's port forwarding (port 80 to 8450, port 53 to 8453) is a manual step; nothing sets it up.
