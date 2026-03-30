"""
Azure Blob Storage connectivity test & reusable helper.

Credentials resolution (in order):
  1. Service Principal — AZURE_CLIENT_ID + AZURE_TENANT_ID + AZURE_CLIENT_SECRET
  2. User-assigned Managed Identity — AZURE_MANAGED_IDENTITY_CLIENT_ID
  3. DefaultAzureCredential (system-assigned MI, CLI, etc.)

Production deployment (Docker on Azure Container Apps):
  - Set env vars for Azure AD auth (service principal or managed identity).
  - Set AZURE_STORAGE_ACCOUNT_URL and AZURE_STORAGE_CONTAINER_NAME.
  - NO GCS key files or proxy hacks needed — Azure has direct access.

Local development:
  - Configure Azure AD credentials in .env or use az login.
  - The Bosch corporate proxy intercepts SSL, so we inject the Bosch CA
    bundle if we detect it on disk.
"""

import os
import sys
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

# ── SSL fix — only needed behind Bosch corporate proxy ───────────────────
_BOSCH_CA_PATHS = [
    Path.home() / ".conda/envs/am-saarathi-dev/Library/ssl/cacert.pem",
    Path("/etc/ssl/certs/ca-certificates.crt"),
]
for _ca in _BOSCH_CA_PATHS:
    if _ca.exists():
        ca_str = str(_ca)
        os.environ.setdefault("REQUESTS_CA_BUNDLE", ca_str)
        os.environ.setdefault("SSL_CERT_FILE", ca_str)
        print(f"[local] Using CA bundle: {ca_str}")
        break

from azure.storage.blob import BlobServiceClient
from azure.identity import (
    ClientSecretCredential,
    DefaultAzureCredential,
    ManagedIdentityCredential,
)


def _build_credential():
    """Pick the best Azure AD credential for the current environment."""
    client_id = os.getenv("AZURE_CLIENT_ID")
    tenant_id = os.getenv("AZURE_TENANT_ID")
    client_secret = os.getenv("AZURE_CLIENT_SECRET")

    if all([client_id, tenant_id, client_secret]):
        print(f"[auth] Using Service Principal (client_id={client_id})")
        return ClientSecretCredential(
            tenant_id=tenant_id,
            client_id=client_id,
            client_secret=client_secret,
        )

    mi_client_id = os.getenv("AZURE_MANAGED_IDENTITY_CLIENT_ID")
    if mi_client_id:
        print(f"[auth] Using User-Assigned Managed Identity (client_id={mi_client_id})")
        return ManagedIdentityCredential(client_id=mi_client_id)

    print("[auth] Using DefaultAzureCredential (system-assigned MI / fallback chain)")
    return DefaultAzureCredential()


def get_blob_service_client() -> BlobServiceClient:
    """Create an Azure BlobServiceClient."""
    account_url = os.getenv(
        "AZURE_STORAGE_ACCOUNT_URL",
        "https://bdosaarthisadev1.blob.core.windows.net",
    )
    credential = _build_credential()
    return BlobServiceClient(account_url=account_url, credential=credential)


def get_container(client: BlobServiceClient, container_name: str | None = None):
    """Return a ContainerClient; defaults to AZURE_STORAGE_CONTAINER_NAME env var."""
    container_name = container_name or os.getenv("AZURE_STORAGE_CONTAINER_NAME", "saarthi-datafiles")
    if not container_name:
        raise ValueError("AZURE_STORAGE_CONTAINER_NAME not set")
    return client.get_container_client(container_name)


# ── Quick self-test when run directly ─────────────────────────────────────
if __name__ == "__main__":
    account_url = os.getenv(
        "AZURE_STORAGE_ACCOUNT_URL",
        "https://bdosaarthisadev1.blob.core.windows.net (default)",
    )
    container_name = os.getenv("AZURE_STORAGE_CONTAINER_NAME", "saarthi-datafiles (default)")

    print("=" * 60)
    print("Azure Blob Storage connectivity check")
    print("=" * 60)
    print(f"  Account URL    : {account_url}")
    print(f"  Container      : {container_name}")
    print(f"  HTTPS_PROXY    : {os.getenv('HTTPS_PROXY', '(none)')}")
    print()

    try:
        client = get_blob_service_client()
        container = get_container(client)

        print(f"Listing blobs in '{container.container_name}' ...")
        blobs = []
        for i, b in enumerate(container.list_blobs()):
            if i >= 20:
                break
            blobs.append(b)
        for b in blobs:
            print(f"  {b.name}  ({b.size:,} bytes)")
        print(f"\nTotal: {len(blobs)} blob(s) shown")
    except Exception as exc:
        print(f"\nFAILED: {exc}")
        sys.exit(1)
