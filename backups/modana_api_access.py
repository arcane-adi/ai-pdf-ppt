import os
import httpx
from dotenv import load_dotenv

load_dotenv()

BASE_URL = os.getenv("MODANA_API_BASE_URL")
TOKEN = os.getenv("MODANA_API_TOKEN")

def test_kpis_access():
    url = f"{BASE_URL}/api/operations/kpis"
    print("➡️ Testing access to:", url)

    response = httpx.get(
        url,
        headers={
            "Authorization": f"Bearer {TOKEN}",
            "Content-Type": "application/json",
        },
        timeout=30,
        verify=False,  # 🔥 bypass SSL check
    )

    print("Status:", response.status_code)
    print(response.text)

if __name__ == "__main__":
    test_kpis_access()
