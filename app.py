from functools import lru_cache
import json
import os
import re
import shutil
import tempfile
import threading
import zipfile
from typing import List, Optional

from dotenv import load_dotenv
from google import genai
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_groq import ChatGroq
import requests

load_dotenv()

EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "gemini-embedding-001")
CHROMA_PATH = os.getenv("CHROMA_PATH", "./chroma_db")
CHROMA_DB_DOWNLOAD_URL = os.getenv("CHROMA_DB_DOWNLOAD_URL")
CHROMA_DB_DRIVE_FILE_ID = os.getenv("CHROMA_DB_DRIVE_FILE_ID")
CHROMA_COLLECTION_NAME = os.getenv("CHROMA_COLLECTION_NAME", "elixire_docs_bge_large")

_vector_db = None
_collection = None
_chroma_lock = threading.Lock()


@lru_cache(maxsize=1)
def _get_genai_client():
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("Please set GEMINI_API_KEY in your environment (.env or export).")
    return genai.Client(api_key=api_key)


@lru_cache(maxsize=1)
def _get_groq_llm():
    api_key = os.getenv("GROQ_API_KEY")
    if not api_key:
        raise RuntimeError("Please set GROQ_API_KEY in your environment (.env or export).")
    return ChatGroq(
        model_name=os.getenv("GROQ_MODEL_NAME", "openai/gpt-oss-120b"),
        api_key=api_key,
    )


def _is_chroma_present(path: str) -> bool:
    return os.path.isdir(path) and len(os.listdir(path)) > 0


def _save_stream_to_file(resp, dest_path: str):
    with open(dest_path, "wb") as f:
        for chunk in resp.iter_content(chunk_size=32768):
            if chunk:
                f.write(chunk)


def _download_from_google_drive(file_id: str, dest: str, session: Optional[requests.Session] = None):
    if session is None:
        session = requests.Session()
    url = "https://docs.google.com/uc?export=download"
    resp = session.get(url, params={"id": file_id}, stream=True, timeout=60)
    token = next((v for k, v in resp.cookies.items() if k.startswith("download_warning")), None)
    if token:
        resp = session.get(url, params={"id": file_id, "confirm": token}, stream=True, timeout=60)
    resp.raise_for_status()
    _save_stream_to_file(resp, dest)


def _download_url_to_file(url: str, dest: str):
    session = requests.Session()
    if "drive.google.com" in url and "uc?export=download" not in url:
        match = re.search(r"/d/([a-zA-Z0-9_-]+)", url)
        if match:
            return _download_from_google_drive(match.group(1), dest, session=session)
    resp = session.get(url, stream=True, timeout=60)
    resp.raise_for_status()
    _save_stream_to_file(resp, dest)


def ensure_chroma_db_available():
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


def _init_chroma_if_needed():
    global _vector_db, _collection
    if _collection is not None:
        return _collection

    with _chroma_lock:
        if _collection is not None:
            return _collection

        try:
            ensure_chroma_db_available()
        except Exception as e:
            print(f"[Chroma] Warning: download/extract failed: {e}")

        try:
            import chromadb

            _vector_db = chromadb.PersistentClient(path=CHROMA_PATH)
            _collection = _vector_db.get_or_create_collection(
                name=CHROMA_COLLECTION_NAME,
                metadata={"hnsw:space": "cosine"},
            )
        except Exception as e:
            print(f"[Chroma] Error initializing PersistentClient: {e}")
            _vector_db = None
            _collection = None
    return _collection


def _extract_numeric_list(obj):
    while isinstance(obj, (list, tuple)) and len(obj) == 1:
        obj = obj[0]
    if isinstance(obj, (list, tuple)) and all(isinstance(x, (int, float)) for x in obj):
        return [float(x) for x in obj]
    if hasattr(obj, "values"):
        try:
            return _extract_numeric_list(obj.values)
        except Exception:
            pass
    if hasattr(obj, "value"):
        try:
            return _extract_numeric_list(obj.value)
        except Exception:
            pass

    numeric = []

    def _collect(x):
        if isinstance(x, (int, float)):
            numeric.append(float(x))
        elif isinstance(x, (list, tuple)):
            for item in x:
                _collect(item)
        elif isinstance(x, dict):
            for val in x.values():
                _collect(val)
        elif hasattr(x, "values"):
            _collect(x.values)
        elif hasattr(x, "value"):
            _collect(x.value)

    _collect(obj)
    return numeric


def embed_text(text: str):
    resp = _get_genai_client().models.embed_content(model=EMBEDDING_MODEL, contents=text)
    embeddings = getattr(resp, "embeddings", None)
    if embeddings is None and isinstance(resp, dict):
        embeddings = resp.get("embeddings")
    if embeddings is None:
        raise RuntimeError("Gemini did not return embeddings for the query.")
    if isinstance(embeddings, (list, tuple)) and len(embeddings) == 0:
        return []
    if isinstance(embeddings, (list, tuple)) and all(isinstance(x, (int, float)) for x in embeddings):
        return [float(x) for x in embeddings]

    vec = _extract_numeric_list(embeddings[0])
    if not vec:
        raise RuntimeError("Could not parse embedding returned by Gemini.")
    return vec


def get_relevant_chunks(query: str, n_results: int = 1) -> List[str]:
    coll = _init_chroma_if_needed()
    if coll is None:
        return []

    try:
        query_embedding = embed_text(query)
    except Exception as e:
        print(f"[Embedding] Failed to create embedding: {e}")
        return []

    try:
        results = coll.query(query_embeddings=[query_embedding], n_results=n_results)
        docs = results.get("documents", [[]])[0] if isinstance(results, dict) else []
        return docs or []
    except Exception as e:
        print(f"[Chroma] Query failed: {e}")
        return []


def generate_response(user_message: str, context_chunks: list) -> str:
    context = "\n\n".join(context_chunks)
    system_prompt = f"""
    You are the Elixire Assistant - a helpful chatbot inside Elixire, a pharmacy management solution.
    Give users a simple, concise, and clear answer based strictly on the provided context.

    STRUCTURE:
    1. Provide numbered, actionable steps.
    2. Add up to 1 troubleshooting tip only if critical.

    CONTEXT USE:
    - Base your answer strictly on the provided context.
    - If the query is ambiguous, state one simple assumption before answering.
    - Never invent features or information not present in the context.
    - Never provide medical, legal, or regulatory advice.

    Context:
    {context}
    """

    messages = [
        SystemMessage(content=system_prompt),
        HumanMessage(content=user_message),
    ]
    return _get_groq_llm().invoke(messages).content


def format_llm_output(response: str) -> str:
    response = re.sub(r"<think>.*?</think>", "", response, flags=re.DOTALL)
    response = re.sub(r"\x1b\[1m(.*?)\x1b\[0m", r"<strong>\1</strong>", response)
    response = re.sub(r"\*\*(.*?)\*\*", r"<strong>\1</strong>", response)

    lines = response.split("\n")
    formatted = []
    in_list = False

    for line in lines:
        step = re.match(r"\s*(\d+)\.\s+(.*)", line)
        if step:
            if not in_list:
                formatted.append("<ol class='list-decimal ml-6 space-y-1'>")
                in_list = True
            formatted.append(f"<li>{step.group(2)}</li>")
        else:
            if in_list:
                formatted.append("</ol>")
                in_list = False
            if line.strip():
                formatted.append(f"<p class='my-2'>{line}</p>")

    if in_list:
        formatted.append("</ol>")

    return "\n".join(formatted)


def preprocess_user_query(user_message: str) -> dict:
    system_prompt = """
    You are a query pre-processor for a multilingual assistant.
    - If the user query is in English: refine/clean it.
    - If the user query is not in English: translate it into clear English.
    - Always detect the user's original language (use ISO 639-1 code if possible, else language name).
    - Respond ONLY in valid JSON, no extra text.
    Format:
    {
      "user_query_eng": "<refined_or_translated_query_in_english>",
      "user_original_query_lang": "<detected_language_code_or_name>"
    }
    """
    messages = [
        SystemMessage(content=system_prompt),
        HumanMessage(content=user_message),
    ]
    raw_response = _get_groq_llm().invoke(messages).content.strip()
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", raw_response, re.DOTALL)
    if fence:
        raw_response = fence.group(1).strip()

    try:
        return json.loads(raw_response)
    except json.JSONDecodeError:
        return {
            "user_query_eng": user_message,
            "user_original_query_lang": "en",
        }


def normalize_lang_code(lang: str) -> str:
    lang = lang.strip().lower()
    mapping = {
        "en": "English",
        "english": "English",
        "hi": "Hindi",
        "hindi": "Hindi",
        "mr": "Marathi",
        "marathi": "Marathi",
        "bn": "Bengali",
        "bengali": "Bengali",
        "gu": "Gujarati",
        "gujarati": "Gujarati",
    }
    return mapping.get(lang, lang.capitalize())


def postprocess_answer(answer_eng: str, target_lang: str) -> str:
    target_lang = normalize_lang_code(target_lang)
    if target_lang == "English":
        return answer_eng

    system_prompt = f"""
    You are a translator.
    Convert the following English text into {target_lang}.
    - Use very simple, easy-to-understand words.
    - Avoid complex or formal language.
    - Keep the same numbering, steps, and structure.
    - Do not add extra commentary.
    """

    messages = [
        SystemMessage(content=system_prompt),
        HumanMessage(content=answer_eng),
    ]

    try:
        return _get_groq_llm().invoke(messages).content
    except Exception as e:
        print(f"[Warning] Translation failed: {e}")
        return answer_eng
