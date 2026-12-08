# 1. Install dependencies
!pip install -q curl_cffi tqdm

# 2. Import required modules
from curl_cffi import requests
import os
import re
import time
import json
from datetime import date, timedelta
from urllib.parse import urljoin
from tqdm.auto import tqdm
from google.colab import drive

# 3. Configurations
PAGE_URL = "https://www.bseindia.com/corporates/ann.html"
API_ROOT = "https://api.bseindia.com/BseIndiaAPI/api"
SCRIP_CODE = "500325"  # Reliance Industries Limited
FROM_DATE = date(2019, 1, 1)
TO_DATE = date.today()
WINDOW_DAYS = 90
SUBMISSION_TYPES = (
    ("0", "Announcement", "AnnSubCategoryGetData/w"),
    ("1", "Announcement-xbrl", "XbrlAnnouncementCategory/w"),
)

BROWSER_PROFILE = "chrome120"
MAX_PAGES_LIMIT = 5000

# Google Drive Base Path
DRIVE_BASE_PATH = "/content/drive/My Drive/BSE_Corporate_Announcements"
PROGRESS_FILE = os.path.join(DRIVE_BASE_PATH, "bse_scraper_progress.json")

# 4. Helper Functions
def safe_folder(name):
    cleaned = (name or "Unknown").strip().replace("/", " - ").replace("\\", " - ")
    cleaned = re.sub(r'[<>:"|?*]', "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return cleaned or "Unknown"

def pdf_url(item):
    attachment = (item.get("ATTACHMENTNAME") or "").strip()
    if attachment.lower().endswith(".pdf"):
        flag = item.get("PDFFLAG")
        if flag == 1:
            return urljoin(PAGE_URL, f"/xml-data/corpfiling/AttachHis/{attachment}")
        if flag == 2:
            news_dt = item.get("NEWS_DT") or ""
            year, month = news_dt[:4], str(int(news_dt[5:7])) if len(news_dt) >= 7 else "1"
            return urljoin(
                PAGE_URL,
                f"/xml-data/corpfiling/CorpAttachment/{year}/{month}/{attachment}",
            )
        return urljoin(PAGE_URL, f"/xml-data/corpfiling/AttachLive/{attachment}")

    pdf_name = (item.get("PDF_NAME") or "").strip()
    if pdf_name.lower().split("?")[0].endswith(".pdf"):
        if pdf_name.startswith("http"):
            return pdf_name
        return urljoin("https://www.bseindia.com/", pdf_name.lstrip("/"))
    return None

def year_quarter(item):
    news_dt = item.get("NEWS_DT") or item.get("News_submission_dt") or ""
    year = news_dt[:4] or "Unknown"
    month = int(news_dt[5:7]) if len(news_dt) >= 7 else 0
    quarter = f"Q{(month - 1) // 3 + 1}" if month else "Unknown"
    return year, quarter

def date_windows(start, end, days=WINDOW_DAYS):
    windows = []
    while start <= end:
        stop = min(start + timedelta(days=days - 1), end)
        windows.append((start.strftime("%Y%m%d"), stop.strftime("%Y%m%d")))
        start = stop + timedelta(days=1)
    return windows

def load_progress():
    if os.path.exists(PROGRESS_FILE):
        try:
            with open(PROGRESS_FILE, "r") as f:
                return json.load(f)
        except Exception as e:
            print(f"Warning: Failed to load progress file: {e}")
    return {"completed_batches": [], "downloaded_pdfs": []}

def save_progress(progress):
    try:
        os.makedirs(DRIVE_BASE_PATH, exist_ok=True)
        with open(PROGRESS_FILE, "w") as f:
            json.dump(progress, f, indent=2)
    except Exception as e:
        print(f"Warning: Failed to save progress file: {e}")

def fetch_announcements_robust(session, endpoint, page, from_day, to_day, segment):
    url = f"{API_ROOT}/{endpoint}"
    params = {
        "pageno": str(page),
        "strCat": "-1",
        "strPrevDate": str(from_day),
        "strScrip": str(SCRIP_CODE),
        "strSearch": "P",
        "strToDate": str(to_day),
        "strType": str(segment),
        "subcategory": "-1"
    }
    headers = {
        'accept': 'application/json, text/plain, */*',
        'accept-language': 'en-US,en;q=0.9',
        'referer': 'https://www.bseindia.com/',
        'origin': 'https://www.bseindia.com',
        'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'sec-fetch-dest': 'empty',
        'sec-fetch-mode': 'cors',
        'sec-fetch-site': 'same-site'
    }

    # Enforce D26: Acquisition rules, max 1 req/sec
    time.sleep(1.0)

    backoff = 2
    for attempt in range(3):
        try:
            response = session.get(url, params=params, headers=headers, impersonate=BROWSER_PROFILE, timeout=30)
            if response.status_code == 200:
                return response.json()
            elif response.status_code in [403, 429, 503]:
                print(f"\nReceived HTTP {response.status_code}. Rate limit / block detected. Backing off for {backoff} seconds...")
                time.sleep(backoff)
                backoff *= 2
            else:
                return {"error": f"HTTP {response.status_code}"}
        except Exception as e:
            print(f"\nConnection error on page {page}: {e}. Retrying...")
            time.sleep(backoff)
            backoff *= 2

    return {"error": "Blocked/Max retries exceeded"}

# 5. Core Execution Logic
def start_to_end_scraping():
    # Mount Google Drive
    print("Mounting Google Drive...")
    drive.mount('/content/drive')

    # Load Progress State (D50/63/66 & Continue capabilities)
    progress = load_progress()
    completed_batches = set(progress.get("completed_batches", []))
    downloaded_pdfs = set(progress.get("downloaded_pdfs", []))
    print(f"Loaded progress state. Resuming: {len(completed_batches)} completed batches, {len(downloaded_pdfs)} downloads.")

    pdf_count = 0
    session = requests.Session()

    print("Initializing browser-like TLS session with BSE India...")
    try:
        landing = session.get(
            PAGE_URL,
            headers={
                'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
                'accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
                'accept-language': 'en-US,en;q=0.9'
            },
            impersonate=BROWSER_PROFILE,
            timeout=25
        )
        print(f"BSE Landing Page handshake completed with Status: {landing.status_code}")
    except Exception as e:
        print(f"Warning during session startup: {e}")

    segment_value = "1"
    segment_label = "Corporates"

    # D50: Newest First - We generate date windows and process them in reverse chronological order
    windows = date_windows(FROM_DATE, TO_DATE)
    windows.reverse() # Process newest time window first

    total_jobs = len(SUBMISSION_TYPES) * len(windows)

    with tqdm(total=total_jobs, desc="Overall Progress", unit="batch") as pbar:
        for _value, label, endpoint in SUBMISSION_TYPES:
            for from_day, to_day in windows:
                batch_key = f"{{label}}_{{from_day}}_{{to_day}}"
                if batch_key in completed_batches:
                    pbar.update(1)
                    continue

                pbar.set_postfix_str(f"{{label}} ({{from_day}}->{{to_day}})")
                page = 1
                block_alert = False

                while page <= MAX_PAGES_LIMIT:
                    data = fetch_announcements_robust(session, endpoint, page, from_day, to_day, segment_value)
                    if "error" in data:
                        print(f"\nStopping batch because of fetch failure: {{data['error']}}")
                        if "Blocked" in data['error']:
                            block_alert = True
                        break

                    rows = data.get("Table") or []
                    if not rows:
                        break

                    for item in rows:
                        if str(item.get("SCRIP_CD", SCRIP_CODE)) != SCRIP_CODE:
                            continue

                        link = pdf_url(item)
                        if not link:
                            continue

                        year, quarter = year_quarter(item)
                        folder = os.path.join(
                            DRIVE_BASE_PATH,
                            safe_folder(segment_label),
                            safe_folder(label),
                            year,
                            quarter,
                            safe_folder(item.get("CATEGORYNAME")),
                            safe_folder(item.get("SUBCATNAME")),
                        )
                        os.makedirs(folder, exist_ok=True)
                        filename = link.split("/")[-1].split("?")[0]
                        path = os.path.join(folder, filename)

                        # Skip if already marked down or file exists
                        if link in downloaded_pdfs or os.path.exists(path):
                            continue

                        try:
                            # Enforce D26: 1 req/sec limit before download
                            time.sleep(1.0)
                            download_headers = {
                                'referer': 'https://www.bseindia.com/',
                                'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
                            }
                            response = session.get(
                                link,
                                headers=download_headers,
                                impersonate=BROWSER_PROFILE,
                                timeout=30
                            )
                            if response.status_code == 200 and response.content.startswith(b"%PDF"):
                                with open(path, "wb") as f:
                                    f.write(response.content)
                                pdf_count += 1
                                downloaded_pdfs.add(link)
                        except Exception as e:
                            pass

                    page += 1

                if block_alert:
                    print("\nPersistent block/refusal detected. Halting work as per Acquisition Policy (D26).")
                    # Save current work progress state
                    progress["completed_batches"] = list(completed_batches)
                    progress["downloaded_pdfs"] = list(downloaded_pdfs)
                    save_progress(progress)
                    return

                # Batch finished successfully
                completed_batches.add(batch_key)
                progress["completed_batches"] = list(completed_batches)
                progress["downloaded_pdfs"] = list(downloaded_pdfs)
                save_progress(progress)
                pbar.update(1)

    print(f"\nScraping Completed! Total PDFs downloaded successfully directly to Google Drive: {{pdf_count}}")

if __name__ == "__main__":
    start_to_end_scraping()
