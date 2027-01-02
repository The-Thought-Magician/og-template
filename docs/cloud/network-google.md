# Network calls of Google Cloud

This part answers the network calls of Google Cloud on our own server: Cloud DNS, the global
external Application Load Balancer (through Compute Engine), API Gateway, and Certificate Manager.
The official client of each service is meant to work with only the address and the key changed.

This part is tested with a fake, not live.

## What is served

- Cloud DNS (`/dns/v1/projects/...`): managed zones, record sets, changes, and the zone's operations.
  The zone's records are answered by our own DNS server, on 127.0.0.1 only.
- Compute load balancing (`/compute/v1/projects/.../global/...`): forwarding rules, HTTP target proxies,
  URL maps, backend services, zonal network endpoint groups (internet endpoints only), and operations.
  The proxy serves the rules on 127.0.0.1 on the port of the forwarding rule.
- API Gateway (`/v1/projects/.../locations/.../apis|gateways`): APIs, their configs (OpenAPI 2.0 as JSON),
  and gateways. The proxy serves each gateway at `/gateway/<project>.<location>.<api>/<gateway>/`.
- Certificate Manager (`/v1/projects/.../locations/.../certificates|certificateMaps`): certificates
  (self-managed, or managed by our authority), certificate maps, and their entries.
- The operations of API Gateway and Certificate Manager, whose names start with `net-`.

Every change finishes when the call answers, so each operation is already DONE.

## Switches and settings

All four services are off until the owner turns them on. A call to a switched-off service is refused
with a plain sentence that names the variable.

| Variable | Default | Meaning |
| --- | --- | --- |
| GOOGLE_NETWORK_GATEWAYS_ENABLED | false | API Gateway |
| GOOGLE_NETWORK_BALANCERS_ENABLED | false | Compute load balancing and its backends |
| GOOGLE_NETWORK_DNS_ENABLED | false | Cloud DNS and our DNS server |
| GOOGLE_NETWORK_CERTIFICATES_ENABLED | false | Certificate Manager |
| GOOGLE_NETWORK_LOCAL_TARGETS | false | Allows plain HTTP and private addresses as targets |
| GOOGLE_NETWORK_NAME_SERVER | ns1.local. | The name server that zones list in their NS records |
| GOOGLE_NETWORK_CERTIFICATE_DAYS | 90 | Life of a certificate from our authority |
| GOOGLE_NETWORK_MAX_DOCUMENT_BYTES | 1048576 | Largest document a client may send |
| GOOGLE_NETWORK_MAX_RRSETS_PER_ZONE | 10000 | Most record sets in one zone |

The network keys use one name prefix, as the Amazon part does: a key with no prefix may use nothing,
and an empty prefix means every name.

## Addresses

- A backend or a target must be an https address with a name, with no user and no password.
- A number in a target or an endpoint must be a public address, unless GOOGLE_NETWORK_LOCAL_TARGETS is true.
- Plain HTTP targets are refused unless GOOGLE_NETWORK_LOCAL_TARGETS is true.
- The rules follow the push part (`split_url` and the public-address check).
- The proxy checks the name again when it connects.

## What is refused, and why

A call that sets a feature this machine cannot run is refused with a plain sentence and Google's
`UNIMPLEMENTED` status (501). Nothing is accepted and then ignored.

- Cloud CDN, Cloud Armor, Identity-Aware Proxy, mutual TLS, service mesh, and session affinity other than NONE.
- Health checks: a health check cannot be created, and a backend service with one is refused,
  because no probe runs here. `getHealth` is refused.
- HTTPS target proxies and their certificate calls: the proxy serves plain HTTP only, so TLS is not
  run yet.
- Regional and internal load balancing, VPC networks and subnets, Private Service Connect.
- Per-backend capacity limits, connection balancing, and a timeout other than 30 seconds.
- Redirects, header rules, weighted routes, custom error pages, and URL map tests.
- Wildcard host names in a URL map: the proxy keys its listeners by exact host name.
- Certificate Manager DNS authorizations with PER_PROJECT_RECORD, and issuance configs that name Google's certificate authority service.
- Trust configs with allowlisted certificates or SPIFFE trust stores, and mutual TLS on balancers (the proxy serves plain HTTP only).
- Cloud DNS DNSSEC, forwarding, peering, Service Directory, and query logging.
- DNS record types SOA (written by the zone), HTTPS, SVCB, and the rest not in the supported list.
- Any OpenAPI document in YAML, and any backend setting other than `address`, `deadline`,
  `protocol` and `path_translation` (append only).
- Lists across all scopes (`aggregatedList`), and list of the operations of a location (see below).

## Proxy and DNS server

- The proxy serves the routes from `google_config.config(session, settings)`, as a `proxy.Config`.
- A listener is `<host>:<port>` for each exact host that a URL map lists; a host not listed gets the
  proxy's not-found answer. The default service of a URL map applies to the listed hosts only.
  Google's default for every other host is not reproduced, because the proxy keys listeners by host.
- The backend's endpoints are read from its network endpoint groups when the configuration is built.
- The DNS server answers A, AAAA, CNAME, MX, NS, PTR, SRV, TXT, SPF and CAA records, with NXDOMAIN,
  NODATA and the zone SOA, one label of wildcard, and truncation over UDP.
- The DNS server does not do updates, transfers, recursion, DNSSEC, or EDNS options.

## Limits and choices

- Cloud DNS: a change is one batch in one transaction, after the zone's row is locked.
  A deletion must match the record set as it is stored.
- A zone's NS and SOA records are made by the zone; a client cannot change them.
- Two zones with one name on this machine are refused, whatever their project.
- Certificates: a self-managed certificate is checked (the key must belong to it) and its key is
  sealed with CLOUD_SECRET. A managed certificate is issued by the authority for its domains.
  The authority keeps its own keys, so a managed certificate has no key here and the proxy cannot serve it yet.
- A forwarding rule listens on one port, not a range. The address of every rule is 127.0.0.1.
- A gateway's defaultHostname is not returned: gateways are served by path, not by host name.
- A network endpoint group keeps its endpoints in its document under `endpoints`, and its `size`.
- Operations of API Gateway and Certificate Manager are named `net-...`; an operation list of a
  location is shared with Secret Manager's backups and is answered by the join, not here.

## Not confirmed

- The discovery documents of Cloud DNS v1, Compute v1, API Gateway v1 and Certificate Manager v1 were
  read on 2027-01-01 from `https://www.googleapis.com/discovery/v1/apis/dns/v1/rest`,
  `https://www.googleapis.com/discovery/v1/apis/compute/v1/rest`,
  `https://apigateway.googleapis.com/$discovery/rest?version=v1` and
  `https://certificatemanager.googleapis.com/$discovery/rest?version=v1`.
- The official client's shipped code was not read, because no client was installed.
  The live script uses google-api-python-client with its bundled discovery documents.
- Whether API Gateway appends the request path to the backend address. This part appends it
  (Google's default `APPEND_PATH_TO_ADDRESS`); the proxy's `append` flag decides what is sent.
- Whether Cloud DNS creates a record set with no `ttl`. This part uses 300 seconds.
- The default of a backend service's `loadBalancingScheme` is taken as EXTERNAL; not confirmed for every client.
- The DNS server's reply to a name that is the zone apex with a wildcard present is not checked against a real resolver.

## Tests and checks

- `tests/cloud/test_network_google_units.py` covers the address reader, values, filters, targets,
  OpenAPI, DNS data and server, key checks, operations, and references. It needs no database.
- `tests/cloud/test_network_writers_google.py` covers two writers at once and a name outside the prefix, through Cloud DNS's door.
- The other handlers that touch the database have no test of their own yet. Their coverage is the goal,
  not a result.
- `tests/cloud/test_network_acme_db.py` covers the ACME account key, which all four clouds share.
- `tests/live/cloud_network_google.py` runs the official client against a running server.
- Tested with the official client on 2027-01-02, see "Tests with the official client" below.

## gRPC tables (API Gateway and Certificate Manager)

- The official Python clients of these two services speak gRPC, so the tables are in `api/app/cloud/network/grpc_google.py`.
- The service and message tables were read from the googleapis repository, master branch, on 2027-01-01: `google/cloud/apigateway/v1/apigateway.proto`, `apigateway_service.proto`, `google/cloud/certificatemanager/v1/certificate_manager.proto`, `certificate_issuance_config.proto` and `trust_config.proto`.
- On the same day, every message field (name, number) and every enum value of the tables was compared with those files by a reading script; the differences found were fixed: `ServingState` is a top-level enum, and the two fields of `CertificateMap.GclbTarget` and the field `certificate_authority_config` of `CertificateIssuanceConfig` were missing.
- Each method is named with its request and response message; `google.longrunning.Operation` and `google.protobuf.Empty` are named, not tabled.
- `grpc_handlers(sessions, settings)` serves the tables over gRPC: each method becomes the REST call its route takes (`form`), run through `app/cloud/grpc/rest.py` with the same sign-in, key and switch checks. Operations are served once for all parts, by `app/cloud/grpc/operations.py`.
- Nested messages of the issuance and trust config messages are not tabled (for example `CertificateAuthorityConfig`); those calls are refused in this part.
- Certificate Manager DNS authorizations, issuance configs and trust configs are written here, with their REST paths and fields read from `google/cloud/certificatemanager/v1/*.proto` on 2027-01-01.
  - A DNS authorization gives one CNAME, `_acme-challenge.<domain>.`, that points at a token under `NETWORK_DNS_SUFFIX`; a managed certificate that lists it is issued only when that CNAME is in a zone our DNS server answers from.
  - An issuance config gives the lifetime (whole days, at most 397) and the key algorithm; our authority applies the lifetime and makes RSA_2048 keys; with ACME the config needs ECDSA_P256 and its lifetime is only checked, because the CA sets it.
  - A trust config gives the anchors and intermediates that `NETWORK_ACME_TRUST_CONFIG` names; the ACME client then trusts only those for the directory's https.
  - Not confirmed: the REST paths and fields were read from the proto files, not from the REST reference pages, which moved and were not read.
- `tests/live/cloud_network_google_grpc.py` runs the official clients of API Gateway and Certificate Manager over gRPC, with a bearer token and without TLS on 127.0.0.1.

### Not confirmed for gRPC

- Tested with the official clients on 2027-01-02: `google-cloud-api-gateway` 1.18.0 and `google-cloud-certificate-manager` 1.16.0, over gRPC on 127.0.0.1 with no TLS. `tests/live/cloud_network_google_grpc.py` passed 20 of 20 checks.
- The first run failed on the script, not the server: it sent no OpenAPI document, no certificate for the map entry, and it expected UNIMPLEMENTED for an empty trust config, which is INVALID_ARGUMENT as Google answers an invalid config. Repeated fields reach the server.
- The operation message of `google.longrunning` was not read from its own .proto.
- The class names of the official clients' gRPC transports used by the live script (`ApiGatewayServiceGrpcTransport`, `CertificateManagerGrpcTransport`) were not read from the installed packages; the live script checks them.
- Whether the official clients accept a plain gRPC channel with a bearer token in the metadata, without TLS, was not confirmed.

## Tests with the official client

Tested with the official client: google-api-python-client 2.204.1 (Cloud DNS v1) on 2027-01-02, 8 checks passed. The API Gateway and Certificate Manager gRPC script passed 20 of 20 checks on the same day (see the gRPC tables above).
