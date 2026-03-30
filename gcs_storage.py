"""
Shared Azure Blob Storage helpers for downloading assets (logos, fonts).

Both lualatex_compiler.py and reportlab_pdf_generator.py import from here
instead of having their own download logic.

Container layout (AZURE_STORAGE_CONTAINER_NAME = "saarthi-datafiles"):
    BoardLogos/   <- logos, images (PNG)
    BoardFonts/   <- TTF / OTF font files

Credentials resolution (in order):
    1. Service Principal — AZURE_CLIENT_ID + AZURE_TENANT_ID + AZURE_CLIENT_SECRET
    2. User-assigned Managed Identity — AZURE_MANAGED_IDENTITY_CLIENT_ID
    3. DefaultAzureCredential (system-assigned MI, CLI, etc.)

Environment variables:
    AZURE_STORAGE_ACCOUNT_URL       — blob endpoint (required)
    AZURE_STORAGE_CONTAINER_NAME    — container name (default: saarthi-datafiles)

Local development (Bosch corporate proxy):
    The proxy does SSL interception. If a Bosch CA bundle is found on disk
    it is injected into REQUESTS_CA_BUNDLE / SSL_CERT_FILE automatically.
"""

from __future__ import annotations
import logging
import os
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional

from dotenv import load_dotenv
from azure.storage.blob import BlobServiceClient, ContainerClient, ContentSettings
from azure.identity import (
    ClientSecretCredential,
    DefaultAzureCredential,
    ManagedIdentityCredential,
)

load_dotenv()

log = logging.getLogger("market-intelligence-backend")

# ── SSL fix for Bosch corporate proxy (no-op in production Docker) ────────
_BOSCH_CA_PATHS = [
    Path.home() / ".conda/envs/am-saarathi-dev/Library/ssl/cacert.pem",
    Path("/etc/ssl/certs/ca-certificates.crt"),
]

for _ca in _BOSCH_CA_PATHS:
    if _ca.exists():
        ca_str = str(_ca)
        os.environ.setdefault("REQUESTS_CA_BUNDLE", ca_str)
        os.environ.setdefault("SSL_CERT_FILE", ca_str)
        log.debug("Using local CA bundle: %s", ca_str)
        break


# ── Azure AD credential builder ──────────────────────────────────────────
def _build_credential():
    """Pick the best Azure AD credential for the current environment."""
    client_id = os.getenv("AZURE_CLIENT_ID")
    tenant_id = os.getenv("AZURE_TENANT_ID")
    client_secret = os.getenv("AZURE_CLIENT_SECRET")

    if all([client_id, tenant_id, client_secret]):
        log.info("Using Service Principal credential (client_id=%s).", client_id)
        return ClientSecretCredential(
            tenant_id=tenant_id,
            client_id=client_id,
            client_secret=client_secret,
        )

    mi_client_id = os.getenv("AZURE_MANAGED_IDENTITY_CLIENT_ID")
    if mi_client_id:
        log.info("Using User-Assigned Managed Identity (client_id=%s).", mi_client_id)
        return ManagedIdentityCredential(client_id=mi_client_id)

    log.info("Using DefaultAzureCredential (system-assigned MI / fallback chain).")
    return DefaultAzureCredential()


# ── Singleton client ─────────────────────────────────────────────────────
@lru_cache(maxsize=1)
def _get_blob_service_client() -> BlobServiceClient:
    """Create (or return cached) Azure BlobServiceClient via Azure AD auth."""
    account_url = os.getenv(
        "AZURE_STORAGE_ACCOUNT_URL",
        "https://bdosaarthisadev1.blob.core.windows.net",
    )
    credential = _build_credential()
    client = BlobServiceClient(account_url=account_url, credential=credential)
    log.info("Azure BlobServiceClient initialised (account=%s).", client.account_name)
    return client


def _get_container() -> ContainerClient | None:
    """Return an Azure ContainerClient, or None on failure."""
    try:
        client = _get_blob_service_client()
        container_name = os.getenv("AZURE_STORAGE_CONTAINER_NAME", "saarthi-datafiles")
        if not container_name:
            raise ValueError(
                "Container name not provided and AZURE_STORAGE_CONTAINER_NAME is not set."
            )
        return client.get_container_client(container_name)
    except Exception as e:
        log.error("Failed to get Azure container client: %s", e)
        return None


# ══════════════════════════════════════════════════════════════════════════
# Single-file download
# ══════════════════════════════════════════════════════════════════════════

def download_from_gcs(
    prefix: str, blob_name: str, dest_path: str
) -> bool:
    """
    Download *prefix/blob_name* from Azure Blob Storage to *dest_path*.

    Args:
        prefix:    Folder prefix in the container, e.g. "BoardLogos" or "BoardFonts".
        blob_name: Filename inside that prefix, e.g. "bgsw_logo.png".
        dest_path: Local path to write the file to.

    Returns True on success.
    """
    container = _get_container()
    if container is None:
        return False
    blob_path = f"{prefix}/{blob_name}" if prefix else blob_name
    try:
        blob_client = container.get_blob_client(blob_path)
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with open(dest, "wb") as f:
            blob_client.download_blob().readinto(f)
        log.info(
            "Downloaded %s/%s → %s", container.container_name, blob_path, dest_path
        )
        return True
    except Exception as e:
        log.error(
            "Failed to download %s/%s: %s", container.container_name, blob_path, e
        )
        return False


# ══════════════════════════════════════════════════════════════════════════
# Multi-file download (used by lualatex_compiler)
# ══════════════════════════════════════════════════════════════════════════

def download_multiple_from_gcs(
    prefix: str, filenames: List[str], work_dir: str
) -> Dict[str, bool]:
    """
    Download several files from *prefix/* in Azure Blob Storage into *work_dir*.

    Returns a dict  {filename: success_bool}.
    """
    results: Dict[str, bool] = {}
    for fname in filenames:
        dest = os.path.join(work_dir, fname)
        results[fname] = download_from_gcs(prefix, fname, dest)
    return results


# ══════════════════════════════════════════════════════════════════════════
# Bold-font discovery (used by reportlab_pdf_generator)
# ══════════════════════════════════════════════════════════════════════════

def find_bold_font_in_gcs(font_filename: str) -> Optional[str]:
    """
    Check if a bold variant of *font_filename* exists under ``BoardFonts/``
    by listing blobs with a matching prefix.  Returns the blob name
    (without the ``BoardFonts/`` prefix) if found, else ``None``.
    """
    container = _get_container()
    if container is None:
        return None

    base, ext = os.path.splitext(font_filename)
    bold_patterns = {
        f"{base}_bold{ext}".lower(),
        f"{base}-bold{ext}".lower(),
        f"{base}bold{ext}".lower(),
    }

    search_prefix = base[: base.find("_")] if "_" in base else base
    try:
        for blob in container.list_blobs(name_starts_with=f"BoardFonts/{search_prefix}"):
            name_only = blob.name.split("/", 1)[-1] if "/" in blob.name else blob.name
            if name_only.lower() in bold_patterns:
                log.info("Found bold font in Azure: %s", blob.name)
                return name_only
    except Exception as e:
        log.debug("Could not list font blobs in Azure: %s", e)
    return None
