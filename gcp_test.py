"""
GCS (Google Cloud Storage) connectivity test & reusable helper.

Credentials resolution (in order):
  1. GOOGLE_APPLICATION_CREDENTIALS env var (if already set)
  2. rbprj-*.json file in the repo / app root directory
  3. Application Default Credentials (gcloud auth, metadata server, etc.)

Production deployment (Docker on Azure Container Apps):
  - The JSON key file is copied into the image at build time.
  - Set env var  GCS_BUCKET_NAME=saarthifileshare
  - NO proxy or Bosch CA hacks needed — Azure has direct internet access.

Local development:
  - Keep the JSON key file in the repo root.
  - The Bosch corporate proxy intercepts SSL, so we inject the Bosch CA
    bundle if we detect it on disk.
"""

import os
import sys
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

# ── Auto-detect GCS service-account JSON in the repo root ─────────────────
_REPO_DIR = Path(__file__).resolve().parent
_KEY_PATTERN = "rbprj-*.json"

if not os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"):
    _matches = sorted(_REPO_DIR.glob(_KEY_PATTERN))
    if _matches:
        os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = str(_matches[0])
        print(f"[auto] Using GCS key: {_matches[0].name}")

# ── SSL fix — only needed behind Bosch corporate proxy ───────────────────
# In production (Docker on Azure) these paths won't exist → silently skipped.
_BOSCH_CA_PATHS = [
    r"C:\Users\HWB2KOR\.conda\envs\am-saarathi-dev\Library\ssl\cacert.pem",
    os.path.expanduser("~/.conda/envs/am-saarathi-dev/Library/ssl/cacert.pem"),
    "/etc/ssl/certs/ca-certificates.crt",  # Linux fallback
]
for _ca in _BOSCH_CA_PATHS:
    if os.path.exists(_ca):
        os.environ.setdefault("REQUESTS_CA_BUNDLE", _ca)
        os.environ.setdefault("SSL_CERT_FILE", _ca)
        print(f"[local] Using CA bundle: {_ca}")
        break

from google.cloud import storage


def get_gcs_client() -> storage.Client:
    """
    Create a GCS client.

    Auth resolution order (google-cloud-storage SDK default):
      1. GOOGLE_APPLICATION_CREDENTIALS env var → service-account JSON file
      2. Application Default Credentials (gcloud auth, metadata server, etc.)
    """
    return storage.Client()


def get_bucket(client: storage.Client, bucket_name: str | None = None) -> storage.Bucket:
    """Return a Bucket handle; defaults to GCS_BUCKET_NAME env var."""
    bucket_name = bucket_name or os.getenv("GCS_BUCKET_NAME")
    if not bucket_name:
        raise ValueError("GCS_BUCKET_NAME not set")
    return client.bucket(bucket_name)


# ── Quick self-test when run directly ─────────────────────────────────────
if __name__ == "__main__":
    creds = os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "(not set)")
    bucket_name = os.getenv("GCS_BUCKET_NAME", "(not set)")
    print(f"Credentials : {creds}")
    print(f"Bucket      : {bucket_name}")
    print(f"Proxy       : {os.getenv('HTTPS_PROXY', 'none')}")

    if not os.getenv("GOOGLE_APPLICATION_CREDENTIALS"):
        print("\nERROR: No GCS key found.")
        print("Place rbprj-*.json in the repo root, or set GOOGLE_APPLICATION_CREDENTIALS.")
        sys.exit(1)

    client = get_gcs_client()
    bucket = get_bucket(client)

    print(f"\nListing blobs in '{bucket.name}' …")
    blobs = list(bucket.list_blobs(max_results=20))
    for b in blobs:
        print(f"  {b.name}  ({b.size} bytes)")
    print(f"Total: {len(blobs)} files shown")
