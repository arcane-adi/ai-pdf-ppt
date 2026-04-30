from __future__ import annotations

import itertools
import logging
import os
import sys
from functools import lru_cache
from pathlib import Path
from typing import IO, Optional

from dotenv import load_dotenv
from azure.storage.blob import (
    BlobServiceClient,
    ContainerClient,
    ContentSettings,
    generate_blob_sas,
    BlobSasPermissions,
)
from azure.identity import (
    ClientSecretCredential,
    DefaultAzureCredential,
    ManagedIdentityCredential,
)

load_dotenv()

logger = logging.getLogger(__name__)

# ─── Local SSL helper (Bosch corporate proxy) ────────────────────────────
_BOSCH_CA_PATHS = [
    Path.home() / ".conda/envs/am-saarathi-dev/Library/ssl/cacert.pem",
    Path("/etc/ssl/certs/ca-certificates.crt"),
]


def _apply_local_ca_bundle() -> None:
    """Inject Bosch CA bundle for local development behind corporate proxy.

    In production containers these paths won't exist → no-op.
    """
    for ca in _BOSCH_CA_PATHS:
        if ca.exists():
            ca_str = str(ca)
            os.environ.setdefault("REQUESTS_CA_BUNDLE", ca_str)
            os.environ.setdefault("SSL_CERT_FILE", ca_str)
            logger.debug("Using local CA bundle: %s", ca_str)
            return
    logger.debug("No local CA bundle found — using system defaults.")


_apply_local_ca_bundle()


# ─── Stub for backward compatibility ─────────────────────────────────────
def _find_sa_key_in_data():
    """Stub: GCP service-account key discovery — not used with Azure."""
    return None


# ─── Singleton client ────────────────────────────────────────────────────
def _build_credential():
    """Pick the best Azure AD credential for the current environment.

    Priority:
      1. Service Principal — AZURE_CLIENT_ID + AZURE_TENANT_ID + AZURE_CLIENT_SECRET
      2. User-assigned Managed Identity — AZURE_MANAGED_IDENTITY_CLIENT_ID
      3. DefaultAzureCredential (system-assigned MI, CLI, etc.)
    """
    client_id = os.getenv("AZURE_CLIENT_ID")
    tenant_id = os.getenv("AZURE_TENANT_ID")
    client_secret = os.getenv("AZURE_CLIENT_SECRET")

    if all([client_id, tenant_id, client_secret]):
        logger.info("Using Service Principal credential (client_id=%s).", client_id)
        return ClientSecretCredential(
            tenant_id=tenant_id,
            client_id=client_id,
            client_secret=client_secret,
        )

    mi_client_id = os.getenv("AZURE_MANAGED_IDENTITY_CLIENT_ID")
    if mi_client_id:
        logger.info(
            "Using User-Assigned Managed Identity (client_id=%s).", mi_client_id
        )
        return ManagedIdentityCredential(client_id=mi_client_id)

    logger.info("Using DefaultAzureCredential (system-assigned MI / fallback chain).")
    return DefaultAzureCredential()


@lru_cache(maxsize=1)
def get_gcs_client() -> BlobServiceClient:
    """Create (or return cached) Azure BlobServiceClient via Azure AD auth.

    Environment variables:
      AZURE_STORAGE_ACCOUNT_URL  — blob endpoint (required)

    Auth (one of):
      AZURE_CLIENT_ID + AZURE_TENANT_ID + AZURE_CLIENT_SECRET  — service principal
      AZURE_MANAGED_IDENTITY_CLIENT_ID                          — user-assigned MI
      (none)                                                    — DefaultAzureCredential
    """
    account_url = os.getenv(
        "AZURE_STORAGE_ACCOUNT_URL",
        "https://bdosaarthisadev1.blob.core.windows.net",
    )
    credential = _build_credential()
    client = BlobServiceClient(account_url=account_url, credential=credential)
    logger.info("Azure BlobServiceClient initialised (account=%s).", client.account_name)
    return client


def get_bucket(
    client: BlobServiceClient | None = None,
    bucket_name: str | None = None,
) -> ContainerClient:
    """Return an Azure ContainerClient (equivalent of a GCS Bucket handle).

    Parameters
    ----------
    client : BlobServiceClient, optional
        Reuses the singleton when *None*.
    bucket_name : str, optional
        Falls back to **AZURE_STORAGE_CONTAINER_NAME** env var
        (default: ``saarthi-datafiles``).

    Raises
    ------
    ValueError
        If no container name can be determined.
    """
    client = client or get_gcs_client()
    container_name = bucket_name or os.getenv(
        "AZURE_STORAGE_CONTAINER_NAME", "saarthi-datafiles"
    )
    if not container_name:
        raise ValueError(
            "Container name not provided and AZURE_STORAGE_CONTAINER_NAME env var is not set."
        )
    return client.get_container_client(container_name)


# ─── Convenience helpers ─────────────────────────────────────────────────
def upload_blob(
    source_file: str | Path | IO[bytes],
    destination_blob_name: str,
    bucket_name: str | None = None,
    content_type: str | None = None,
) -> str:
    """Upload a local file or file-like object to Azure Blob Storage.

    Returns the HTTPS URI of the uploaded blob.
    """
    container = get_bucket(bucket_name=bucket_name)
    blob_client = container.get_blob_client(destination_blob_name)
    content_settings = ContentSettings(content_type=content_type) if content_type else None

    if isinstance(source_file, (str, Path)):
        with open(source_file, "rb") as f:
            blob_client.upload_blob(f, overwrite=True, content_settings=content_settings)
    else:
        blob_client.upload_blob(
            source_file, overwrite=True, content_settings=content_settings
        )

    account_name = get_gcs_client().account_name
    uri = (
        f"https://{account_name}.blob.core.windows.net"
        f"/{container.container_name}/{destination_blob_name}"
    )
    logger.info("Uploaded → %s", uri)
    return uri


def download_blob(
    source_blob_name: str,
    destination_file: str | Path,
    bucket_name: str | None = None,
) -> Path:
    """Download a blob to a local file. Returns the destination Path."""
    container = get_bucket(bucket_name=bucket_name)
    blob_client = container.get_blob_client(source_blob_name)
    dest = Path(destination_file)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "wb") as f:
        blob_client.download_blob().readinto(f)
    logger.info("Downloaded %s → %s", source_blob_name, dest)
    return dest


def list_blobs(
    prefix: str | None = None,
    bucket_name: str | None = None,
    max_results: int | None = None,
) -> list:
    """List blobs in the container, optionally filtered by *prefix*."""
    container = get_bucket(bucket_name=bucket_name)
    blobs = container.list_blobs(name_starts_with=prefix)
    if max_results is not None:
        blobs = itertools.islice(blobs, max_results)
    return list(blobs)


def blob_exists(blob_name: str, bucket_name: str | None = None) -> bool:
    """Check whether a blob exists in the container."""
    container = get_bucket(bucket_name=bucket_name)
    return container.get_blob_client(blob_name).exists()


def delete_blob(blob_name: str, bucket_name: str | None = None) -> None:
    """Delete a blob from the container."""
    container = get_bucket(bucket_name=bucket_name)
    container.get_blob_client(blob_name).delete_blob()
    logger.info("Deleted blob: %s/%s", container.container_name, blob_name)


def generate_signed_url(
    blob_name: str,
    expiration_minutes: int = 60,
    bucket_name: str | None = None,
) -> str:
    """Generate a SAS URL for temporary read access to a private blob.

    Uses a user-delegation key (Azure AD) — works with service principals
    and managed identities without requiring storage account keys.
    """
    import datetime

    client = get_gcs_client()
    container = get_bucket(client=client, bucket_name=bucket_name)
    container_name = container.container_name
    account_name = client.account_name

    now = datetime.datetime.now(datetime.timezone.utc)
    expiry = now + datetime.timedelta(minutes=expiration_minutes)

    udk = client.get_user_delegation_key(key_start_time=now, key_expiry_time=expiry)
    sas_token = generate_blob_sas(
        account_name=account_name,
        container_name=container_name,
        blob_name=blob_name,
        user_delegation_key=udk,
        permission=BlobSasPermissions(read=True),
        expiry=expiry,
    )

    url = (
        f"https://{account_name}.blob.core.windows.net"
        f"/{container_name}/{blob_name}?{sas_token}"
    )
    logger.info(
        "SAS URL generated for %s (expires in %d min).", blob_name, expiration_minutes
    )
    return url


# ─── CLI self-test ────────────────────────────────────────────────────────
if __name__ == "__main__":
    logging.basicConfig(level=logging.DEBUG, format="%(levelname)s | %(name)s | %(message)s")

    print("=" * 60)
    print("Azure Blob Storage connectivity check")
    print("=" * 60)
    print(
        f"  AZURE_STORAGE_ACCOUNT_URL   : "
        f"{os.getenv('AZURE_STORAGE_ACCOUNT_URL', 'https://bdosaarthisadev1.blob.core.windows.net (default)')}"
    )
    print(
        f"  AZURE_STORAGE_CONTAINER_NAME: "
        f"{os.getenv('AZURE_STORAGE_CONTAINER_NAME', 'saarthi-datafiles (default)')}"
    )
    print(f"  HTTPS_PROXY                 : {os.getenv('HTTPS_PROXY', '(none)')}")
    print()

    try:
        client = get_gcs_client()
        container = get_bucket(client)
        blobs = list_blobs(max_results=20)
        print(f"Listing blobs in '{container.container_name}':")
        for b in blobs:
            print(f"  {b.name}  ({b.size:,} bytes)")
        print(f"\nTotal: {len(blobs)} blob(s) shown  ✓")
    except Exception as exc:
        print(f"\nFAILED: {exc}")
        sys.exit(1)
