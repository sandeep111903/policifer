import json
from pathlib import Path
from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload

sa_info = json.load(open("secrets/policifer-7efb48c1f055.json"))
scopes = ["https://www.googleapis.com/auth/drive"]
creds = service_account.Credentials.from_service_account_info(sa_info, scopes=scopes)
drive = build("drive", "v3", credentials=creds, cache_discovery=False)

folder_id = "1h7pu8iDXjB6KdwVytb9JO9P1JnEa2WOL"
res = drive.files().list(
    q=f"'{folder_id}' in parents and trashed = false",
    supportsAllDrives=True,
    includeItemsFromAllDrives=True,
    fields="files(id, name, size)"
).execute()

files = res.get("files", [])
print(f"Found {len(files)} files in folder {folder_id}:")
for f in files:
    size_mb = round(int(f.get("size", 0)) / (1024 * 1024), 2) if f.get("size") else 0
    print(f" - {f['name']} (ID: {f['id']}, Size: {size_mb} MB)")

target_dir = Path("data/fin/raw")
target_dir.mkdir(parents=True, exist_ok=True)

targets = [
    ("Greenchoice geïntegreerd jaarverslag 2024.pdf", "greenchoice_2024.pdf"),
    ("openbaarmaking-voorwetenschap_C2602-00615_Alfen Press Release FY25 trading update _final19h00.pdf", "alfen_trading_update_2025.pdf")
]

for orig_name, local_name in targets:
    matched = [f for f in files if orig_name.lower() in f["name"].lower()]
    if not matched:
        print(f"Warning: Could not find '{orig_name}' in Drive folder")
        continue
    file_info = matched[0]
    out_path = target_dir / local_name
    if out_path.exists() and out_path.stat().st_size > 0:
        print(f"Already downloaded: {out_path} ({round(out_path.stat().st_size/(1024*1024), 2)} MB)")
    else:
        print(f"Downloading {file_info['name']} -> {out_path}...")
        req = drive.files().get_media(fileId=file_info["id"], supportsAllDrives=True)
        with open(out_path, "wb") as fh:
            downloader = MediaIoBaseDownload(fh, req)
            done = False
            while not done:
                status, done = downloader.next_chunk()
                if status:
                    print(f"  {int(status.progress() * 100)}%")
        print(f"Downloaded {out_path} successfully.")
