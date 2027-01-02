# Azure network on this server

This page is about the Azure part of the network service in `python -m app.cloud`.
It covers DNS zones, API Management, Application Gateways and App Service certificate orders.

## What it does

The server answers the Azure Resource Manager calls of these services, at the address the client is given.
An app that uses the official `azure-mgmt-dns`, `azure-mgmt-apimanagement`, `azure-mgmt-network` or `azure-mgmt-certificateregistration` client changes only the address and the credentials.
The calls are at `/subscriptions/...` and `/providers/...`.
Sign-in is the same token address as Key Vault's, with the scope `https://management.azure.com/.default`.

| Service | What is run here | Where it is served |
| --- | --- | --- |
| DNS zones and record sets | Public zones; A, AAAA, CAA, CNAME, MX, NS, PTR, SRV, TXT and SOA | Our DNS server, on 127.0.0.1 |
| API Management | Services, APIs and operations, one gateway each | Our proxy, on its own port |
| Application Gateways | Listeners, basic routing rules and backend pools | Our proxy, on its own port |
| Certificate orders | Certificates from our own authority, for names in our zones | The order itself |

## Setup

1. Turn on the services you need in the environment: `NETWORK_DNS_ENABLED`, `NETWORK_GATEWAYS_ENABLED` (API Management), `NETWORK_BALANCERS_ENABLED` (Application Gateways) and `NETWORK_CERTIFICATES_ENABLED`.
   All four are false by default, and a call to a service that is off is refused with `ServiceDisabled`.
2. Make a client for the app with `key add --cloud azure --network PREFIX`.
   An empty prefix lets the client use every name.
3. Put the tenant, the client id and the client secret in the app's environment, with `AZURE_AUTHORITY_HOST` set to the server's address.
4. The proxy listens on `127.0.0.1` on `NETWORK_PROXY_PORT` (8450 by default).

## Settings

- `NETWORK_DNS_SUFFIX` (local) is the end of the names our gateways and name servers use.
- `NETWORK_PROXY_PORT` (8450) is the one port of our proxy, and of every listener.
- `NETWORK_CERTIFICATE_DAYS` (90) is how long a certificate from our authority lasts.
- `NETWORK_AZURE_LOCATION` (local) is the one location this server answers for. Any other location is refused.
- `NETWORK_AZURE_ZONE_LIMIT` (50), `NETWORK_AZURE_RECORD_SET_LIMIT` (10000), `NETWORK_AZURE_RECORD_VALUE_LIMIT` (100), `NETWORK_AZURE_SERVICE_LIMIT` (5), `NETWORK_AZURE_API_LIMIT` (200), `NETWORK_AZURE_GATEWAY_LIMIT` (10) and `NETWORK_AZURE_ORDER_LIMIT` (100) are the limits.

## Names

Every name is unique on this server, across subscriptions and resource groups.
A zone, an API Management service, an Application Gateway and a certificate order each have one name here.
Azure compares names without case, so `Shop` and `shop` are the same.

## Calls that are refused

A call that this server cannot run is refused with a plain sentence, and never kept and ignored.

- API Management: backup, restore, SKU lists, the migration to stv2, SSO tokens, and network configuration updates.
- API Management: policies at any level, an OpenAPI import, subscription keys (`subscriptionRequired` must be false), SOAP or WebSocket APIs, and `https` as a protocol.
- API Management: more than one unit, the `Isolated` SKU, more than one region, virtual networks, custom host names and certificates.
- Application Gateways: HTTPS listeners, path rules, redirects, rewrite rules, health probes, WAF, autoscale, zones, private link, subnets, public addresses, and any frontend port other than the proxy port.
- Application Gateways: a frontend address other than `127.0.0.1`, and a backend that push's address rule would refuse.
- DNS: private zones, virtual networks, creating an SOA record set, a CNAME at the apex, and a CNAME beside another record at the same name.
- DNS: a quote or a backslash in a TXT or CAA value, and record sets or values past the limits.
- Certificate orders: a CSR, a key other than 2048 bits, a product other than the standard single name, `validityInYears`, automatic renewal, Key Vault links, and a name outside our zones.
- Every other Azure call on these services, such as diagnostics, detectors, emails and site seals.

## How the proxy routes calls

- An API's operations are gateway routes under `/gateway/<service>/<api>/`.
  The operation's URL template is matched, and the request goes to the API's `serviceUrl` with the rest of the path.
- The gateway address of a service is `http://127.0.0.1:<NETWORK_PROXY_PORT>/gateway/<service>`.
  An API is called at that address plus its id.
  Azure's own form uses the API's path under a host name, and this server has no such host name, so the address differs here.
- A listener of an Application Gateway is keyed by its host name and the proxy port.
  Each basic rule sends the listener's host to the backend addresses of its pool, on the port of its HTTP settings.
- A backend address follows push's rule: https only, a public name or address, and no user name or password.
  With `CLOUD_PUSH_LOCAL` on, http and private addresses are allowed, as they are for pushes.
  The proxy checks the address again when it sends.

## How the DNS server reads the zones

- The DNS server reads the zones through `zones_source`, which the server adds to its sources.
- A new zone gets its start of authority and its two name servers at once.
- Each change to a record set counts one more in the zone's SOA serial, so resolvers see the change.

## Certificates

- Our own authority (`authority.py`) signs the certificate, and its root is made on first use.
- The root's key is kept encrypted with `CLOUD_SECRET`, and the server gives the secret to the authority at start.
- A certificate is for the name in its common name and its alternative names, for server authentication.
- The key of a certificate is not kept, because no listener of this server serves TLS yet.
- Clients do not trust our root, so a certificate from here proves the name and nothing more.
- ACME is built: with `NETWORK_ACME_DIRECTORY` set, the certificate orders ask that ACME server (see `network-acme.md`); with it empty, they come from our authority.

## Not confirmed

- The token's audience for the resource manager is `https://management.azure.com` or the same with a slash. Both are accepted.
- The name of the error for a bad api-version is `InvalidApiVersionParameter`. The spec read does not name it.
- A PUT answered with 201 and no polling header is taken as finished. Whether the SDK's poller agrees is not confirmed.
- Record name length and the characters of a zone name follow the DNS rules, not a spec line.
- The certificate product values in the spec are `StandardDomainValidatedSsl` and `StandardDomainValidatedWildCardSsl`. Only the first is run here.
- The record set limit and the value limit are our own numbers, not Azure's.
- The name servers we report are `ns1` and `ns2` under the suffix, and are not confirmed to answer on the network.
- Azure may refuse a zone that still has record sets. Here the zone goes with its record sets.

## Name prefixes of a key

- A key with a network prefix sees and changes the API Management services, and their APIs and operations, only for a service name with that prefix.
- The APIs of a service are checked against the name of the service, so a key cannot list or change the APIs of another key's service.
- A two-writer race on one service is answered with the Azure conflict (409), not a failure.

## Live check

On 2027-01-02 the official clients passed `tests/live/cloud_network_azure.py` (azure-mgmt-dns 9.0.0, azure-mgmt-network 34.0.0, azure-mgmt-apimanagement 5.0.0, azure-mgmt-certificateregistration 1.0.0), 12 checks.
