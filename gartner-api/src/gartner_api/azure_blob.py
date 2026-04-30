"""Azure Blob Storage helpers.

Provides get_container_client() — a ContainerClient pointed at the
configured storage account and container.

Environment variables:
  AZURE_STORAGE_ACCOUNT_URL    — e.g. https://bdosaarthisadev1.blob.core.windows.net
  AZURE_STORAGE_CONTAINER_NAME — container name (default: saarthi-datafiles)
"""
from __future__ import annotations

from .gcp_test import get_bucket


def get_container_client():
    """Return an Azure ContainerClient for the configured blob container.

    Uses DefaultAzureCredential and reads AZURE_STORAGE_ACCOUNT_URL /
    AZURE_STORAGE_CONTAINER_NAME from the environment (or .env file).
    """
    return get_bucket()
