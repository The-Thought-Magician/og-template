# Network on Amazon's API: gateways, load balancers, DNS and certificates

This part lets the Amazon clients of API Gateway, Elastic Load Balancing, Route 53 and ACM
make and change their objects on this server.
Nothing is called on a real cloud, and nothing is on until the owner turns it on.

## What it is

- An API gateway is our own proxy on its own port, bound to 127.0.0.1.
- A load balancer is a listener on that same proxy, chosen by the host name it is sent to.
- DNS zones are answered by our own small DNS server, also on 127.0.0.1.
- Certificates come from our own authority, from `app/cloud/network/authority.py`.

## Off by default

Each service has its own switch, and every call to a switched-off service is refused with a plain
sentence that says which switch to set.

| Setting | Default | What it turns on |
| --- | --- | --- |
| NETWORK_GATEWAYS_ENABLED | false | API Gateway, REST and HTTP |
| NETWORK_BALANCERS_ENABLED | false | Elastic Load Balancing |
| NETWORK_DNS_ENABLED | false | Route 53 zones and records |
| NETWORK_CERTIFICATES_ENABLED | false | ACM certificates |
| NETWORK_PROXY_PORT | 8450 | The port of the proxy, on 127.0.0.1 |
| NETWORK_DNS_SUFFIX | local | The end of the names we give: `<name>.<region>.elb.<suffix>` |
| NETWORK_CERTIFICATE_DAYS | 90 | How many days a certificate lasts |

The proxy follows the address rule of push.
A target must be an https address with a public name or a public IP address.
Set CLOUD_PUSH_LOCAL=true to let plain http and private addresses through, for a test on one machine.

## Keys

A key may use the names that start with its network prefix.
An empty prefix means every name; a key with no prefix may use no network name.
The owner sets the prefix with `--network PREFIX` when the key is made.

## API Gateway (REST and HTTP)

Served for REST APIs: the API, its resources, methods, integrations (MOCK, HTTP and HTTP_PROXY),
method and integration responses, deployments, stages, and tags.
Served for HTTP APIs: the API, routes, integrations (HTTP_PROXY and HTTP), stages (with
AutoDeploy or a deployment), deployments, and tags.
Invoke a stage at `/gateway/<api id>/<stage>/<path>` on the proxy port.

Refused, with their reasons: authorizers, API keys and usage plans, custom domain names,
VPC links, Lambda and AWS service integrations, caches, canary releases, access logs,
velocity templates, importing a definition, documentation, models, request validators, and
stage variables.

MOCK answers with the status in its request template (200 when there is none), and with the body of its response template.
It does not evaluate templates; a template with a `$` is refused.

## Elastic Load Balancing (application balancers)

Served: balancers, target groups, IP targets, HTTP listeners, rules with host-header, path-pattern
and http-request-method conditions, forward and fixed-response actions, priorities, tags, and the
deletion protection attribute.

A listener is one port.
A client picks it with the Host header, as `<name>.<region>.elb.<suffix>:<port>`, and port 80 when the header has no port.
The listener port is not opened on the machine; only the proxy port is.

A load balancer target is reached over plain http, so it is accepted only when CLOUD_PUSH_LOCAL is true.
Health checks are recorded but not run.
Every target stays `initial`, which is what ELB shows before its first check.

Refused: HTTPS and TCP listeners, certificates on listeners, trust stores, instance targets,
capacity reservations, and weighted forwarding.
Subnets and security groups are recorded and returned; nothing uses them.

## Route 53

Served: public hosted zones (create, get, list, list by name, count, comment, delete), record
sets (A, AAAA, CNAME, MX, NS, PTR, SRV, TXT, SPF, CAA), change batches of CREATE, DELETE and UPSERT
that succeed or fail as one, GetChange, and tags on zones.

A new zone gets its name servers and its start of authority: `ns-1.<suffix>` and `ns-2.<suffix>`.
A CNAME cannot share its name with another type, and the apex NS and SOA cannot be changed.
Our DNS server answers for every zone, through `route53_zones`.

Refused: private zones, alias records, weighted, failover, geolocation and latency sets,
health checks, DNSSEC, traffic policies, query logging, reusable delegation sets, and change lists.

## ACM

Served: RequestCertificate, DescribeCertificate, GetCertificate, ListCertificates,
DeleteCertificate, RenewCertificate (same ARN), ImportCertificate (the key must match),
tags, and an idempotency token for one hour.

A certificate is issued at once by our authority.
The names are not checked against DNS, so validation is reported as `SUCCESS`; no record is needed.
Only the certificate and its chain are kept; no private key is kept for an issued certificate, as ACM does.
Transparency logs are not written, so only `DISABLED` is accepted.

Refused: exporting a private key, email and DNS validation checks, private certificate
authorities, inventory, and account configuration.

## Errors

Each service shows its errors the way its own client reads them.
API Gateway and ACM answer JSON, with the error name in the `x-amzn-errortype` header.
Route 53 and Elastic Load Balancing answer XML with a `Code` element.

## Not confirmed

- The path of a request to an HTTP_PROXY integration is sent as it is, without the route's path added.
  The AWS behavior is not confirmed from the model files alone.
- The Route 53 XML namespace is taken from the documented examples.
  The SDK does not check it.
- The serial of a zone's start of authority stays 1.
- The name and the order of the limits (50 balancers, 50 listeners, 100 rules and target groups, 100
  certificates, 1000 targets) are this server's own; they are not Amazon's published numbers.
- The authority's issue call returns the certificate and its chain as a pair; the Azure part has to confirm it.

## Live check

`tests/live/cloud_network_amazon.py` runs the official SDK clients against a running server.
It is run with the keys the server prints.
Passed with the official client (boto3 1.45.11) on 2027-01-02: 5 of 5 checks, against our server on localhost, with local targets off (`CLOUD_PUSH_LOCAL` unset).
