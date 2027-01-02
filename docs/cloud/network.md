# Network part: gateways, load balancers, DNS and certificates

This part answers the calls of four clouds' network services on this machine.
The official Python client of each cloud works against it when only the address and the keys change.
The Amazon live check passed on 2027-01-02 (see [network-amazon.md](network-amazon.md)); the other clouds are tested with a fake, not live.

## What is served

- API gateways: Amazon API Gateway (REST and HTTP APIs), Google API Gateway, Azure API Management, Oracle API Gateway.
- Load balancers: Amazon Elastic Load Balancing (application load balancers), Google Cloud Load Balancing (URL maps and target proxies over HTTP), Azure Application Gateway, Oracle Load Balancer.
- DNS zones: Route 53, Cloud DNS, Azure DNS, and Oracle DNS.
- Certificates: ACM, Certificate Manager, App Service certificate orders, and Oracle certificates, signed by our own authority, or by an ACME server when `NETWORK_ACME_DIRECTORY` is set (see `network-acme.md`).

## What is refused, and why

A call that needs identity, certificates or network work outside this part gets the cloud's own error and a plain sentence.
Examples: API Gateway authorizers, API keys, usage plans, custom domains, VPC links, and WebSocket APIs.
Also refused: HTTPS and TCP balancers, Route 53 alias records, DNSSEC, health checks, private zones, traffic policies, exports of private keys, and real validation checks.
Each refusal is the cloud's own error shape, so the official client reads it as a real error.

## How it runs

- The server claims a call by its path or its signature scope, in one order: Amazon, Google, Azure, Oracle.
- A call signs in with our own key through `app/cloud/auth.py`, then runs in one transaction.
- After the transaction commits, the routing is published from the committed rows, so a rolled-back change is never served.
- The routing of the four clouds is one table, merged in `__init__.py`; two parts that give one name stop the publish and keep the old routing.
- The proxy is an ASGI app on `127.0.0.1` at `NETWORK_PROXY_PORT` (8450), started in the server's process, because the routing is in memory.
- The DNS server is on `127.0.0.1` at `NETWORK_DNS_PORT` (8453), UDP and TCP, and answers from the zones of every cloud whose DNS switch is on.
- The DNS server follows RFC 1035 for the header, names and rcodes, RFC 2308 for negative answers (the SOA, and the lower of its TTL and MINIMUM as the negative TTL, and NODATA for an empty non-terminal), and RFC 6891 for EDNS (an OPT record when the query has one, BADVERS for a version other than 0, FORMERR for a malformed OPT).
- A query for ANY gets one HINFO "RFC8482" record (RFC 8482), and a UDP answer never goes above 512 bytes, so the server cannot amplify.
- It answers only for its zones, and a refusal has the AA bit clear, so it is never an open resolver.
- The proxy checks every target address with the same rule as the push sender, and checks it again when it connects.
- Redirects are not followed, and bodies are limited to 10 MB in both directions.

## Keys and prefixes

- A key has one network prefix, set with `--network PREFIX` when the key is made.
- A key with an empty prefix may use every name; a key with no prefix may use no name.
- Lists show only what the key may use, and a name outside the prefix answers as not found.

## Switches

Everything is off by default.

- `NETWORK_GATEWAYS_ENABLED`, `NETWORK_BALANCERS_ENABLED`, `NETWORK_DNS_ENABLED`, `NETWORK_CERTIFICATES_ENABLED`: Amazon, and Azure for its switches of the same kind.
- `GOOGLE_NETWORK_GATEWAYS_ENABLED`, `GOOGLE_NETWORK_BALANCERS_ENABLED`, `GOOGLE_NETWORK_DNS_ENABLED`, `GOOGLE_NETWORK_CERTIFICATES_ENABLED`: Google.
- `ORACLE_NETWORK_GATEWAYS_ENABLED`, `ORACLE_NETWORK_BALANCERS_ENABLED`, `ORACLE_NETWORK_DNS_ENABLED`, `ORACLE_NETWORK_CERTIFICATES_ENABLED`: Oracle.
- Other settings: `NETWORK_PROXY_PORT` (8450), `NETWORK_DNS_PORT` (8453), `NETWORK_DNS_SUFFIX` (`local`), `NETWORK_CERTIFICATE_DAYS` (90), and the Google and Oracle settings in their own files.
- Azure's limits are in `settings_azure.py`, and Google's and Oracle's in theirs.

## Certificates

- Every certificate comes from our own authority (`authority.py`), whose root key is kept encrypted with `CLOUD_SECRET`.
- Certificate Manager DNS authorizations and issuance configs are checked against our own zones and issuer (see `docs/cloud/network-google.md`); trust configs set the trust of the ACME client when `NETWORK_ACME_TRUST_CONFIG` names one.
- Clients do not trust our root, so a certificate from here is for checks and for names in our own zones.
- ACME is built: with `NETWORK_ACME_DIRECTORY` set, every cloud's certificate calls ask that ACME server (see `network-acme.md`).
- Not confirmed: whether a managed certificate of Google without its key can be served by the proxy; the proxy serves plain HTTP only.

## Tables

The tables are in `tables_amazon.py`, `tables_google.py`, `tables_azure.py` and `tables_oracle.py`, and one migration creates them all (`c5fb074ed916`).
The migration also adds `cloud_keys.network_prefix`.

## Not confirmed

- The proxy's ARN shapes and Route 53 and ELB XML namespaces are written from the cloud's model files; the official clients decide them.
- Google's gRPC clients for API Gateway and Certificate Manager are served by `grpc_google.py`; the live check with the official clients has not been run.
- The list of operations of a Google location is claimed by the secrets part, so network operations are not listed there.
- The number of the Oracle status and error codes follows the facts file, and each is marked there.

## Two writers at once, and name prefixes

- When two calls change one resource at the same time, the one that loses the race is answered with its cloud's conflict (409), and the change it lost is not kept.
- A key with a network prefix sees and changes only the names that start with it; a key with an empty prefix sees every name.
- Oracle answers a name outside the prefix as a missing resource (404), as Oracle does for resources a key may not use.
- Oracle work requests are shown only to a key with an empty prefix, because a work request has no name of its own here.

