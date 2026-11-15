import json
from google.oauth2 import service_account
from googleapiclient.discovery import build

sa_info = json.load(open("secrets/policifer-7efb48c1f055.json"))
scopes = ["https://www.googleapis.com/auth/drive"]
creds = service_account.Credentials.from_service_account_info(sa_info, scopes=scopes)
drive = build("drive", "v3", credentials=creds, cache_discovery=False)

folder_id = "1mhAP-wSX7nXrlLxMNZf_JKiQuIcAxfe6"

try:
    meta = drive.files().get(
        fileId=folder_id,
        supportsAllDrives=True,
        fields="id, name, mimeType, owners, shared"
    ).execute()
    print("Folder metadata:", meta)
except Exception as e:
    print(f"Error accessing folder {folder_id}: {e}")

# Also search for any files/folders accessible with name containing 'Sample' or 'hypercred' or 'Report'
try:
    drives_list = drive.drives().list(pageSize=10).execute()
    print("Shared Drives:", drives_list.get('drives', []))
except Exception as e:
    print("Error listing shared drives:", e)

print("\nAccessible files across drive:")
try:
    res = drive.files().list(
        supportsAllDrives=True,
        includeItemsFromAllDrives=True,
        corpora="allDrives",
        pageSize=50,
        fields="files(id, name, mimeType, parents, size)"
    ).execute()
    for f in res.get("files", []):
        size_mb = round(int(f.get('size', 0)) / (1024 * 1024), 2) if f.get('size') else 0
        print(f"  [{f.get('mimeType')}] {f.get('name')} (id={f.get('id')}, size={size_mb} MB, parents={f.get('parents')})")
except Exception as e:
    print("Error searching allDrives:", e)



