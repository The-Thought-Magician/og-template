# Oracle Cloud network calls on our own server

This part answers the API Gateway, Load Balancing, DNS and Certificates Management calls of Oracle Cloud on this machine.
The official OCI Python SDK works against it when only the address and the key change.
Nothing here calls a real Oracle service.

## What is switched on

Every service is off until the owner turns it on.
A call to a service that is off is refused with a sentence that names the variable to set.

- `ORACLE_NETWORK_GATEWAYS_ENABLED=true` turns on API Gateway (gateways, deployments and work requests).
- `ORACLE_NETWORK_BALANCERS_ENABLED=true` turns on Load Balancing (balancers, listeners, hostnames, backend sets and backends).
- `ORACLE_NETWORK_DNS_ENABLED=true` turns on DNS zones and record sets.
- `ORACLE_NETWORK_CERTIFICATES_ENABLED=true` turns on certificates.
- `ORACLE_NETWORK_LOCAL_TARGETS=true` lets a backend or a gateway route point at a loopback or private address.
- `ORACLE_NETWORK_HOST_SUFFIX` (default `local`) is the end of the names our gateways and balancers get.
- `ORACLE_NETWORK_CERTIFICATE_DAYS` (default 90, at most 397) is how long a certificate of our authority lasts when the call does not say.
- Certificates come from an ACME server when `NETWORK_ACME_DIRECTORY` is set (the shared setting, see `network-acme.md`); Oracle has no setting of its own for it.
- A key's network prefix applies to gateways, deployments (by the name of their gateway), load balancers, zones and certificates; a name outside it is refused as not found.

The gateway and the balancer listen through our proxy, which is on 127.0.0.1 and on the port of the shared network settings.
The DNS answers come from our own DNS server, which is also on 127.0.0.1.

## Where it stands

Built, and answered the way Oracle answers:

- Gateways: create, get, list, update, delete, change compartment, and their work requests.
- Deployments: create, get, list, update, delete, change compartment.
- Gateway routes with an HTTP backend (forwarded to an address) or a stock response (answered by the proxy).
- Balancers: create, get, list, update, delete, change compartment.
- Listeners (HTTP only), hostnames, backend sets with the round-robin policy, and backends named `<ip>:<port>`.
- Zones (public, primary), their records, and the changes of record sets: replace, patch with ADD, REMOVE, PROHIBIT and REQUIRE, and delete.
- Certificates: issued by our authority for the names and days the call asks, or imported with their private key.

Not built, and refused with a sentence that names the feature:

- Gateway policies: authentication, rate limits, CORS, validations, transformations, caches and logs.
- Oracle Functions backends.
- Load balancer certificates, TLS on listeners, SSL cipher suites, path routes, rule sets, routing policies, ICMP and network security groups.
- Certificate authorities, CA bundles, associations, revocation and deletion of one version.
- Views, steering policies, resolvers, TSIG keys, zone transfer servers, DNSSEC, zone files and private zones.
- Renewing a certificate by a new configuration, and certificate rules.
- Resource locks, and changing the shape of a balancer.

Accepted, stored as Oracle sends them, and not used:

- Health checkers of backend sets: no health check runs, so every backend is used.
- Shapes and the subnet ids of balancers: the proxy does not use them.

## How a change is kept

Each change runs in one transaction, under a row lock of the thing it changes.
The proxy gets its routing from the rows after each change (`oracle_proxy.py`).
A zone's serial goes up by one with each change of its records, and the DNS server reads the zones again after its next refresh.
A change answers with a work request that is already SUCCEEDED, because nothing runs later.

## Who sees what

Each row belongs to the tenancy of the key that made it, and a key sees only its own tenancy.
A key has no name prefix here; the tenancy is the limit.

## Secrets

A private key of an imported or issued certificate is kept encrypted with the server's key (`auth.box`).
It is never sent back in any answer.

## Limits

- A backend of a balancer speaks HTTP, so by default a backend must pass the public and https rule of pushes and will be refused.
  Set `ORACLE_NETWORK_LOCAL_TARGETS=true` for a machine whose services listen on this machine or on a private network.
- A backend or route that points at a private address is refused unless `ORACLE_NETWORK_LOCAL_TARGETS=true`.
- A deployment's routes are tried with the more literal route first.
- A record set of one name and type has one TTL.

## Not confirmed

- The HTTP status codes of each answer (202, 200, 201 and 204) are what this part chose; the SDK does not name them.
- The error codes of each refusal (`InvalidParameter`, `NotAuthorizedOrNotFound`, `Conflict`, `MethodNotAllowed`) are what this part chose; Oracle's may differ.
- Whether an HTTP backend's url gets the request path added: this part does not add it.
- The result of PROHIBIT and REQUIRE on a failed check, and of REMOVE without an rdata (this part refuses that).
- Whether a records list is paged (this part returns all records).
- Whether a route's methods may include ANY (this part accepts it).
- Whether two deployments of one gateway may share a path prefix (this part refuses that).
- The hosts of each Oracle service (the OCI SDK's endpoint templates were not read in full).

## Files

- `api/app/cloud/network/oracle.py` has the routes and the entry points.
- `api/app/cloud/network/oracle_gateways.py`, `oracle_specs.py` and `oracle_proxy.py` hold the gateways and the proxy routing.
- `api/app/cloud/network/oracle_balancers.py`, `oracle_sets.py` and `oracle_backends.py` hold the balancers.
- `api/app/cloud/network/oracle_dns.py` and `oracle_records.py` hold the zones and the records.
- `api/app/cloud/network/oracle_certs.py` holds the certificates.
- `api/app/cloud/network/oracle_work.py` holds the work requests.
- `api/app/cloud/network/tables_oracle.py` and `settings_oracle.py` hold the tables and the switches.
- `api/tests/cloud/test_network_oracle_units.py` and `test_network_oracle_routes.py` are the tests.
- `api/tests/live/cloud_network_oracle.py` runs the official client against a running server, with the switches on.
  It passed with the official client (oci 2.195.1) on 2027-01-02: one gateway, one zone with a record, and one imported certificate.
