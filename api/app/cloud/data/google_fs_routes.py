"""The REST routes of Firestore backups, backup schedules, clone and restore. google.py adds them
to its admin table; each builds the request the handler reads, as the table in google.py does."""

from typing import Any

DB = r"projects/(?P<p>[^/]+)/databases/(?P<d>[^/:]+)"
# (HTTP method, path after /v1/, gRPC method, builder(groups, body, query)).
ROUTES: list[tuple[str, str, str, Any]] = [
    (
        "POST",
        r"projects/(?P<p>[^/]+)/databases:clone",
        "CloneDatabase",
        lambda g, b, q: {**b, "parent": "projects/{p}".format(**g)},
    ),
    (
        "POST",
        r"projects/(?P<p>[^/]+)/databases:restore",
        "RestoreDatabase",
        lambda g, b, q: {**b, "parent": "projects/{p}".format(**g)},
    ),
    (
        "GET",
        DB + r"/backupSchedules",
        "ListBackupSchedules",
        lambda g, b, q: {"parent": "projects/{p}/databases/{d}".format(**g)},
    ),
    (
        "POST",
        DB + r"/backupSchedules",
        "CreateBackupSchedule",
        lambda g, b, q: {"parent": "projects/{p}/databases/{d}".format(**g), "backupSchedule": b},
    ),
    (
        "GET",
        DB + r"/backupSchedules/(?P<s>[^/]+)",
        "GetBackupSchedule",
        lambda g, b, q: {"name": "projects/{p}/databases/{d}/backupSchedules/{s}".format(**g)},
    ),
    (
        "PATCH",
        DB + r"/backupSchedules/(?P<s>[^/]+)",
        "UpdateBackupSchedule",
        lambda g, b, q: {
            "name": "projects/{p}/databases/{d}/backupSchedules/{s}".format(**g),
            "backupSchedule": b,
            "updateMask": q.get("updateMask", ""),
        },
    ),
    (
        "DELETE",
        DB + r"/backupSchedules/(?P<s>[^/]+)",
        "DeleteBackupSchedule",
        lambda g, b, q: {"name": "projects/{p}/databases/{d}/backupSchedules/{s}".format(**g)},
    ),
    (
        "GET",
        r"projects/(?P<p>[^/]+)/locations/(?P<l>[^/]+)/backups",
        "ListBackups",
        lambda g, b, q: {**q, "parent": "projects/{p}/locations/{l}".format(**g)},
    ),
    (
        "GET",
        r"projects/(?P<p>[^/]+)/locations/(?P<l>[^/]+)/backups/(?P<k>[^/]+)",
        "GetBackup",
        lambda g, b, q: {"name": "projects/{p}/locations/{l}/backups/{k}".format(**g)},
    ),
    (
        "DELETE",
        r"projects/(?P<p>[^/]+)/locations/(?P<l>[^/]+)/backups/(?P<k>[^/]+)",
        "DeleteBackup",
        lambda g, b, q: {"name": "projects/{p}/locations/{l}/backups/{k}".format(**g)},
    ),
]
