import requests
import threading

from typing import Optional, Literal
import logging

from bs4 import BeautifulSoup

# locks to ensure we're not uploading multiple copies of the same file
_uploading_lock = threading.Lock()
_uploading_set = set()

def upload_catbox_file(
    file_path: str,
    ttl: Literal['1h', '12h', '24h', '72h', 'indefinite'] = None
) -> Optional[str]:
    with _uploading_lock:
        if file_path in _uploading_set:
            return None
        _uploading_set.add(file_path)

    if ttl == "indefinite":
        url = "https://catbox.moe/user/api.php"
        data = {
            "reqtype": "fileupload"
        }
    else:
        url = "https://litterbox.catbox.moe/resources/internals/api.php"
        data = {
            "reqtype": "fileupload",
            "time": ttl
        }

    try:
        with open(file_path, "rb") as f:
            files = {"fileToUpload": (file_path, f)}
            logging.debug("Uploading to catbox: %s", file_path)
            response = requests.post(url, data=data, files=files, timeout=30)

        response.raise_for_status()
        logging.info("Successful catbox upload: %s", file_path)
        return response.text

    except requests.exceptions.RequestException:
        logging.error("Catbox upload failed: %s", file_path)
        return None

    finally:
        with _uploading_lock:
            _uploading_set.discard(file_path)

def upload_tmpfiles_file(
    file_path: str,
    ttl: Literal[3600, 86400, 172800] = 3600
) -> Optional[str]:
    with _uploading_lock:
        if file_path in _uploading_set:
            return None
        _uploading_set.add(file_path)

    url = "https://tmpfiles.org/api/v1/upload"

    try:
        with open(file_path, "rb") as f:
            files = {"file": (file_path, f)}
            data = {"expire": ttl}
            logging.debug("Uploading to tmpfiles: %s", file_path)
            response = requests.post(url, files=files, data=data, timeout=30)

        response.raise_for_status()
        try:
            payload = response.json()
        except (ValueError, IndexError, TypeError):
            logging.error("tmpfiles upload returned invalid json data")
            return None

        if payload.get("status") != "success":
            logging.error("tmpfiles upload failed: %s", payload)
            return None

        # if initial upload was a success:
        image_page_url = response.json().get("data", {}).get("url")
        embedded_response = requests.get(image_page_url, timeout=30)
        embedded_response.raise_for_status()

        soup = BeautifulSoup(embedded_response.text, "html.parser")
        direct_image_object = soup.find("img", id="img_preview")

        if not direct_image_object:
            logging.error("tmpfiles upload failed: couldn't create soup")
            return None

        direct_image_url = direct_image_object.get("src")

        if not direct_image_url:
            logging.error("tmpfiles upload failed: couldn't retrive image link out of soup")
            return None

        logging.info("Sucessful tmpfiles upload: %s", file_path)
        return direct_image_url

    except requests.exceptions.RequestException:
        logging.error("tmpfiles upload failed: %s", file_path)
        return None

    finally:
        with _uploading_lock:
            _uploading_set.discard(file_path)