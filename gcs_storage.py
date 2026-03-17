"""
Shared Google Cloud Storage helpers for downloading assets (logos, fonts).

Both lualatex_compiler.py and reportlab_pdf_generator.py import from here
instead of having their own Azure download logic.

Bucket layout (GCS_BUCKET_NAME = "saarthifileshare"):
    BoardLogos/   ← logos, images (PNG)
    BoardFonts/    ← TTF / OTF font files

Credentials resolution (in order):
    1. GOOGLE_APPLICATION_CREDENTIALS env var (if already set)
    2. rbprj-100302-a0eb280a6648.json in the repo / app root directory
    3. Application Default Credentials (gcloud auth, metadata server, etc.)

Environment variables:
    GCS_BUCKET_NAME  ← bucket name (default: saarthifileshare)

Local development (Bosch corporate proxy):
    The proxy does SSL interception. If a Bosch CA bundle is found on disk
    it is injected into REQUESTS_CA_BUNDLE / SSL_CERT_FILE automatically.
"""

import glob
import logging
import os
from pathlib import Path
from typing import Dict, List, Optional

from dotenv import load_dotenv

load_dotenv()

# ── Auto-detect GCS service-account JSON in the repo root ─────────────────
_REPO_DIR = Path(__file__).resolve().parent
_KEY_PATTERN = "rbprj-*.json"

if not os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"):
    _matches = sorted(_REPO_DIR.glob(_KEY_PATTERN))
    if _matches:
        os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = str(_matches[0])
        logging.getLogger("market-intelligence-backend").info(
            "Auto-detected GCS key: %s", _matches[0].name
        )

log = logging.getLogger("market-intelligence-backend")

# ── SSL fix for Bosch corporate proxy (no-op in production Docker) ────────
_BOSCH_CA_PATHS = [
    r"C:\Users\HWB2KOR\.conda\envs\am-saarathi-dev\Library\ssl\cacert.pem",
    os.path.expanduser("~/.conda/envs/am-saarathi-dev/Library/ssl/cacert.pem"),
    "/etc/ssl/certs/ca-certificates.crt",
]
for _ca in _BOSCH_CA_PATHS:
    if os.path.exists(_ca):
        os.environ.setdefault("REQUESTS_CA_BUNDLE", _ca)
        os.environ.setdefault("SSL_CERT_FILE", _ca)
        break

# Lazy-initialised GCS client (created on first call)
_gcs_client = None


def _get_gcs_client():
    """Return a cached google.cloud.storage.Client (created once)."""
    global _gcs_client
    if _gcs_client is None:
        try:
            from google.cloud import storage
            _gcs_client = storage.Client()
            log.info("GCS client initialised")
        except Exception as e:
            log.error("Failed to create GCS client: %s", e)
            return None
    return _gcs_client


def _get_bucket():
    """Return the GCS Bucket handle, or None."""
    client = _get_gcs_client()
    if client is None:
        return None
    bucket_name = os.getenv("GCS_BUCKET_NAME", "saarthifileshare")
    return client.bucket(bucket_name)


# ══════════════════════════════════════════════════════════════════════════
# Single-file download
# ══════════════════════════════════════════════════════════════════════════

def download_from_gcs(
    prefix: str, blob_name: str, dest_path: str
) -> bool:
    """
    Download *prefix/blob_name* from GCS to *dest_path*.

    Args:
        prefix:    Folder prefix in the bucket, e.g. "BoardLogos" or "BoardFonts".
        blob_name: Filename inside that prefix, e.g. "bgsw_logo.png".
        dest_path: Local path to write the file to.

    Returns True on success.
    """
    bucket = _get_bucket()
    if bucket is None:
        return False
    gcs_path = f"{prefix}/{blob_name}" if prefix else blob_name
    try:
        blob = bucket.blob(gcs_path)
        blob.download_to_filename(dest_path)
        log.info("Downloaded gs://%s/%s → %s", bucket.name, gcs_path, dest_path)
        return True
    except Exception as e:
        log.error("Failed to download gs://%s/%s: %s", bucket.name, gcs_path, e)
        return False


# ══════════════════════════════════════════════════════════════════════════
# Multi-file download (used by lualatex_compiler)
# ══════════════════════════════════════════════════════════════════════════

def download_multiple_from_gcs(
    prefix: str, filenames: List[str], work_dir: str
) -> Dict[str, bool]:
    """
    Download several files from *prefix/* in GCS into *work_dir*.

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
    bucket = _get_bucket()
    if bucket is None:
        return None

    base, ext = os.path.splitext(font_filename)
    bold_patterns = {
        f"{base}_bold{ext}".lower(),
        f"{base}-bold{ext}".lower(),
        f"{base}bold{ext}".lower(),
    }

    search_prefix = base[:base.find("_")] if "_" in base else base
    try:
        for blob in bucket.list_blobs(prefix=f"BoardFonts/{search_prefix}"):
            # blob.name is like "BoardFonts/BoschSansRegular_bold.ttf"
            name_only = blob.name.split("/", 1)[-1] if "/" in blob.name else blob.name
            if name_only.lower() in bold_patterns:
                log.info("Found bold font in GCS: %s", blob.name)
                return name_only
    except Exception as e:
        log.debug("Could not list font blobs in GCS: %s", e)
    return None
