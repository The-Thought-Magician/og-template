"""Settings of Firestore backups, backup schedules, clone and restore. Off by default.

Read it with load(); the main Settings does not hold these fields.
"""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class FirestoreBackupSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Off: backup schedules, backups, clone and restore are refused until the owner turns them on.
    firestore_backups_enabled: bool = False
    # The most documents one backup may copy. A database above this is skipped, and the skip is
    # written to the log, so that one backup cannot fill the tables.
    firestore_backup_document_limit: int = Field(default=100_000, ge=1, le=5_000_000)


def load() -> FirestoreBackupSettings:
    """The settings from the environment and .env. Each call reads them again."""
    return FirestoreBackupSettings()
