"""The Lambda calls this machine does not serve, with the reason in one plain sentence.

Each route is matched by its method and path exactly as Lambda's model gives them (service-2.json).
A refused call is answered with the cloud's own error code, so an SDK shows the reason and stops.
"""

from __future__ import annotations

import re

from app.cloud.call import Refused

F = r"[^/]+"
ROUTES: tuple[tuple[str, str, str], ...] = (
    # Permissions for other accounts and services: this machine has no other account to grant.
    (
        "POST",
        rf"/2015-03-31/functions/{F}/policy",
        "Permissions for other accounts and services are not served on this machine, "
        "because there is no other account to grant them to.",
    ),
    (
        "GET",
        rf"/2015-03-31/functions/{F}/policy",
        "Permissions for other accounts and services are not served on this machine, "
        "because there is no other account to grant them to.",
    ),
    (
        "DELETE",
        rf"/2015-03-31/functions/{F}/policy/{F}",
        "Permissions for other accounts and services are not served on this machine, "
        "because there is no other account to grant them to.",
    ),
    (
        "POST",
        rf"/2026-07-09/resource-policy/{F}",
        "Resource policies are not served on this machine.",
    ),
    (
        "GET",
        rf"/2026-07-09/resource-policy/{F}",
        "Resource policies are not served on this machine.",
    ),
    (
        "PUT",
        rf"/2026-07-09/resource-policy/{F}",
        "Resource policies are not served on this machine.",
    ),
    (
        "DELETE",
        rf"/2026-07-09/resource-policy/{F}",
        "Resource policies are not served on this machine.",
    ),
    (
        "POST",
        rf"/2018-10-31/layers/{F}/versions/{F}/policy",
        "Permissions for other accounts on layer versions are not served on this machine, "
        "because there is no other account to grant them to.",
    ),
    (
        "GET",
        rf"/2018-10-31/layers/{F}/versions/{F}/policy",
        "Permissions for other accounts on layer versions are not served on this machine, "
        "because there is no other account to grant them to.",
    ),
    (
        "DELETE",
        rf"/2018-10-31/layers/{F}/versions/{F}/policy/{F}",
        "Permissions for other accounts on layer versions are not served on this machine, "
        "because there is no other account to grant them to.",
    ),
    # Warm capacity kept ready by the cloud: this machine starts a box when a call needs one.
    (
        "GET",
        rf"/2019-09-30/functions/{F}/provisioned-concurrency",
        "Provisioned concurrency is not served on this machine: calls start their box when "
        "they come.",
    ),
    (
        "PUT",
        rf"/2019-09-30/functions/{F}/provisioned-concurrency",
        "Provisioned concurrency is not served on this machine: calls start their box when "
        "they come.",
    ),
    (
        "DELETE",
        rf"/2019-09-30/functions/{F}/provisioned-concurrency",
        "Provisioned concurrency is not served on this machine: calls start their box when "
        "they come.",
    ),
    # Signed code: there is no signing service on this machine.
    ("POST", r"/2020-04-22/code-signing-configs", "Code signing is not served on this machine."),
    ("GET", r"/2020-04-22/code-signing-configs", "Code signing is not served on this machine."),
    (
        "GET",
        rf"/2020-04-22/code-signing-configs/{F}",
        "Code signing is not served on this machine.",
    ),
    (
        "PUT",
        rf"/2020-04-22/code-signing-configs/{F}",
        "Code signing is not served on this machine.",
    ),
    (
        "DELETE",
        rf"/2020-04-22/code-signing-configs/{F}",
        "Code signing is not served on this machine.",
    ),
    (
        "GET",
        rf"/2020-04-22/code-signing-configs/{F}/functions",
        "Code signing is not served on this machine.",
    ),
    (
        "GET",
        rf"/2020-06-30/functions/{F}/code-signing-config",
        "Code signing is not served on this machine.",
    ),
    (
        "PUT",
        rf"/2020-06-30/functions/{F}/code-signing-config",
        "Code signing is not served on this machine.",
    ),
    (
        "DELETE",
        rf"/2020-06-30/functions/{F}/code-signing-config",
        "Code signing is not served on this machine.",
    ),
    (
        "GET",
        rf"/2021-07-20/functions/{F}/runtime-management-config",
        "Runtime management settings are not served on this machine.",
    ),
    (
        "PUT",
        rf"/2021-07-20/functions/{F}/runtime-management-config",
        "Runtime management settings are not served on this machine.",
    ),
    (
        "GET",
        rf"/2024-08-31/functions/{F}/recursion-config",
        "Recursion settings are not served on this machine.",
    ),
    (
        "PUT",
        rf"/2024-08-31/functions/{F}/recursion-config",
        "Recursion settings are not served on this machine.",
    ),
    (
        "GET",
        rf"/2025-11-30/functions/{F}/function-scaling-config",
        "Function scaling settings are not served on this machine.",
    ),
    (
        "PUT",
        rf"/2025-11-30/functions/{F}/function-scaling-config",
        "Function scaling settings are not served on this machine.",
    ),
    # Capacity providers and durable executions belong to the cloud's own fleets and state machines.
    (
        "POST",
        r"/2025-11-30/capacity-providers",
        "Capacity providers are not served on this machine.",
    ),
    (
        "GET",
        r"/2025-11-30/capacity-providers",
        "Capacity providers are not served on this machine.",
    ),
    (
        "GET",
        rf"/2025-11-30/capacity-providers/{F}",
        "Capacity providers are not served on this machine.",
    ),
    (
        "PUT",
        rf"/2025-11-30/capacity-providers/{F}",
        "Capacity providers are not served on this machine.",
    ),
    (
        "DELETE",
        rf"/2025-11-30/capacity-providers/{F}",
        "Capacity providers are not served on this machine.",
    ),
    (
        "GET",
        rf"/2025-11-30/capacity-providers/{F}/function-versions",
        "Capacity providers are not served on this machine.",
    ),
    (
        "POST",
        rf"/2025-12-01/durable-execution-callbacks/{F}/{F}",
        "Durable executions are not served on this machine.",
    ),
    (
        "POST",
        rf"/2025-12-01/durable-executions/{F}/{F}",
        "Durable executions are not served on this machine.",
    ),
    (
        "GET",
        rf"/2025-12-01/durable-executions/{F}",
        "Durable executions are not served on this machine.",
    ),
    (
        "DELETE",
        rf"/2025-12-01/durable-executions/{F}",
        "Durable executions are not served on this machine.",
    ),
    (
        "GET",
        rf"/2025-12-01/durable-executions/{F}/{F}",
        "Durable executions are not served on this machine.",
    ),
    (
        "POST",
        rf"/2025-12-01/functions/{F}/durable-execution-jobs/{F}",
        "Durable executions are not served on this machine.",
    ),
    (
        "GET",
        rf"/2025-12-01/functions/{F}/durable-execution-jobs",
        "Durable executions are not served on this machine.",
    ),
    (
        "GET",
        rf"/2025-12-01/functions/{F}/durable-execution-jobs/{F}",
        "Durable executions are not served on this machine.",
    ),
    (
        "GET",
        rf"/2025-12-01/functions/{F}/durable-executions",
        "Durable executions are not served on this machine.",
    ),
    (
        "POST",
        rf"/2025-12-01/functions/{F}/durable-executions/{F}",
        "Durable executions are not served on this machine.",
    ),
)
COMPILED: tuple[tuple[str, re.Pattern[str], str], ...] = tuple(
    (method, re.compile(pattern), reason) for method, pattern, reason in ROUTES
)


def refusal(method: str, path: str) -> Refused | None:
    """The refusal for a call this machine does not serve, or None when it is not one of them."""
    for route_method, pattern, reason in COMPILED:
        if route_method == method and pattern.fullmatch(path):
            return Refused("InvalidParameterValueException", reason, 400)
    return None
