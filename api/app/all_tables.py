"""Every module that defines tables.

Importing this one puts all of them on Base, for the migrations and for the tests.
A module with tables that is missing here fails tests/test_all_tables.py.
"""

import app.cloud.compute.tables_amazon_async  # noqa: F401
import app.cloud.compute.tables_amazon_containers  # noqa: F401
import app.cloud.compute.tables_amazon_lambda  # noqa: F401
import app.cloud.compute.tables_azure  # noqa: F401
import app.cloud.compute.tables_azure_containers  # noqa: F401
import app.cloud.compute.tables_azure_pipelines  # noqa: F401
import app.cloud.compute.tables_azure_registry  # noqa: F401
import app.cloud.compute.tables_azure_registry_runs  # noqa: F401
import app.cloud.compute.tables_azure_vms  # noqa: F401
import app.cloud.compute.tables_compute  # noqa: F401
import app.cloud.compute.tables_google_containers  # noqa: F401
import app.cloud.compute.tables_google_functions  # noqa: F401
import app.cloud.compute.tables_google_gen1  # noqa: F401
import app.cloud.compute.tables_google_triggers  # noqa: F401
import app.cloud.compute.tables_google_vms  # noqa: F401
import app.cloud.compute.tables_oracle_containers  # noqa: F401
import app.cloud.compute.tables_oracle_devops  # noqa: F401
import app.cloud.compute.tables_oracle_functions  # noqa: F401
import app.cloud.compute.tables_oracle_vms  # noqa: F401
import app.cloud.compute.tables_registry  # noqa: F401
import app.cloud.data.tables_amazon  # noqa: F401
import app.cloud.data.tables_azure  # noqa: F401
import app.cloud.data.tables_firestore  # noqa: F401
import app.cloud.data.tables_google  # noqa: F401
import app.cloud.data.tables_oracle  # noqa: F401
import app.cloud.identity.tables_amazon  # noqa: F401
import app.cloud.identity.tables_azure  # noqa: F401
import app.cloud.identity.tables_azure_signin  # noqa: F401
import app.cloud.identity.tables_google  # noqa: F401
import app.cloud.identity.tables_oracle  # noqa: F401
import app.cloud.mailai.tables_amazon  # noqa: F401
import app.cloud.mailai.tables_azure  # noqa: F401
import app.cloud.network.tables_acme  # noqa: F401
import app.cloud.network.tables_amazon  # noqa: F401
import app.cloud.network.tables_azure  # noqa: F401
import app.cloud.network.tables_google  # noqa: F401
import app.cloud.network.tables_oracle  # noqa: F401
import app.cloud.sql.tables_azure  # noqa: F401
import app.cloud.sql.tables_google  # noqa: F401
import app.cloud.sql.tables_oracle  # noqa: F401
import app.cloud.sql.tables_sql_amazon  # noqa: F401
import app.errors.tables_errors  # noqa: F401
import app.mailserver.tables_imap  # noqa: F401
import app.mailserver.tables_mail  # noqa: F401
import app.store.tables_store  # noqa: F401
from app.models import Base

__all__ = ["Base"]
