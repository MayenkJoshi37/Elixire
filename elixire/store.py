import logging
import os
import re
import shutil
import tempfile
import threading
from typing import Optional
import zipfile

import requests

logger = logging.getLogger(__name__)

CHROMA_PATH = os.getenv("CHROMA_PATH", "./chroma_db")
CHROMA_DB_DOWNLOAD_URL = os.getenv("CHROMA_DB_DOWNLOAD_URL")
CHROMA_DB_DRIVE_FILE_ID = os.getenv("CHROMA_DB_DRIVE_FILE_ID")
CHROMA_COLLECTION_NAME = os.getenv("CHROMA_COLLECTION_NAME", "elixire_docs_bge_large")

_vector_db = None
_collection = None
_chroma_lock = threading.Lock()


def _is_chroma_present(path: str) -> bool:
    return os.path.isdir(path) and len(os.listdir(path)) > 0


def _save_stream_to_file(resp, dest_path: str) -> None:
    with open(dest_path, "wb") as f:
        for chunk in resp.iter_content(chunk_size=32768):
            if chunk:
                f.write(chunk)


def _download_from_google_drive(file_id: str, dest: str, session: Optional[requests.Session] = None) -> None:
    session = session or requests.Session()
    url = "https://docs.google.com/uc?export=download"
    resp = session.get(url, params={"id": file_id}, stream=True, timeout=60)
    token = next((v for k, v in resp.cookies.items() if k.startswith("download_warning")), None)
    if token:
        resp = session.get(url, params={"id": file_id, "confirm": token}, stream=True, timeout=60)
    resp.raise_for_status()
    _save_stream_to_file(resp, dest)


def _download_url_to_file(url: str, dest: str) -> None:
    session = requests.Session()
    if "drive.google.com" in url and "uc?export=download" not in url:
        match = re.search(r"/d/([a-zA-Z0-9_-]+)", url)
        if match:
            _download_from_google_drive(match.group(1), dest, session=session)
            return
    resp = session.get(url, stream=True, timeout=60)
    resp.raise_for_status()
    _save_stream_to_file(resp, dest)


def ensure_chroma_db_available() -> None:
    if _is_chroma_present(CHROMA_PATH):
        return

    download_url = CHROMA_DB_DOWNLOAD_URL
    if not download_url and CHROMA_DB_DRIVE_FILE_ID:
        download_url = f"https://docs.google.com/uc?export=download&id={CHROMA_DB_DRIVE_FILE_ID}"
    if not download_url:
        return

    tmp_dir = tempfile.mkdtemp()
    try:
        zip_path = os.path.join(tmp_dir, "chroma_db.zip")
        _download_url_to_file(download_url, zip_path)
        os.makedirs(CHROMA_PATH, exist_ok=True)
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(CHROMA_PATH)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def get_chroma_collection():
    global _vector_db, _collection
    if _collection is not None:
        return _collection

    with _chroma_lock:
        if _collection is not None:
            return _collection

        try:
            ensure_chroma_db_available()
        except Exception as exc:
            logger.warning("ChromaDB download/extract failed: %s", exc)

        try:
            import chromadb

            _vector_db = chromadb.PersistentClient(path=CHROMA_PATH)
            _collection = _vector_db.get_or_create_collection(
                name=CHROMA_COLLECTION_NAME,
                metadata={"hnsw:space": "cosine"},
            )
        except Exception as exc:
            logger.error("Error initializing ChromaDB PersistentClient: %s", exc)
            _vector_db = None
            _collection = None
    return _collection
