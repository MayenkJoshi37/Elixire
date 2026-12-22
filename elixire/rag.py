from functools import lru_cache
import html
import json
import logging
import os
import re
from typing import List

from google import genai
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_groq import ChatGroq

from elixire.store import get_chroma_collection

logger = logging.getLogger(__name__)

EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "gemini-embedding-001")

LANG_MAP = {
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


@lru_cache(maxsize=1)
def _get_genai_client():
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("Please set GEMINI_API_KEY in your environment.")
    return genai.Client(api_key=api_key)


@lru_cache(maxsize=1)
def _get_groq_llm():
    api_key = os.getenv("GROQ_API_KEY")
    if not api_key:
        raise RuntimeError("Please set GROQ_API_KEY in your environment.")
    return ChatGroq(
        model_name=os.getenv("GROQ_MODEL_NAME", "openai/gpt-oss-120b"),
        api_key=api_key,
    )


def _extract_numeric_list(obj) -> List[float]:
    while isinstance(obj, (list, tuple)) and len(obj) == 1:
        obj = obj[0]
    if isinstance(obj, (list, tuple)) and all(isinstance(x, (int, float)) for x in obj):
        return [float(x) for x in obj]
    for attr in ("values", "value"):
        if hasattr(obj, attr):
            try:
                return _extract_numeric_list(getattr(obj, attr))
            except Exception:
                pass

    numeric: List[float] = []

    def _collect(item):
        if isinstance(item, (int, float)):
            numeric.append(float(item))
        elif isinstance(item, (list, tuple)):
            for sub in item:
                _collect(sub)
        elif isinstance(item, dict):
            for val in item.values():
                _collect(val)
        elif hasattr(item, "values"):
            _collect(item.values)
        elif hasattr(item, "value"):
            _collect(item.value)

    _collect(obj)
    return numeric


def embed_text(text: str) -> List[float]:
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
    coll = get_chroma_collection()
    if coll is None:
        return []

    try:
        query_embedding = embed_text(query)
    except Exception as exc:
        logger.warning("Failed to create embedding: %s", exc)
        return []

    try:
        results = coll.query(query_embeddings=[query_embedding], n_results=n_results)
        docs = results.get("documents", [[]])[0] if isinstance(results, dict) else []
        return docs or []
    except Exception as exc:
        logger.warning("ChromaDB query failed: %s", exc)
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
    cleaned = re.sub(r"<think>.*?</think>", "", response, flags=re.DOTALL)
    # Escape raw HTML first so model output cannot inject arbitrary tags into chat UI.
    escaped = html.escape(cleaned)
    escaped = re.sub(r"\x1b\[1m(.*?)\x1b\[0m", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"\*\*(.*?)\*\*", r"<strong>\1</strong>", escaped)

    formatted = []
    in_list = False

    for line in escaped.split("\n"):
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
        return {"user_query_eng": user_message, "user_original_query_lang": "en"}


def normalize_lang_code(lang: str) -> str:
    key = lang.strip().lower()
    return LANG_MAP.get(key, key.capitalize())


def postprocess_answer(answer_eng: str, target_lang: str) -> str:
    normalized = normalize_lang_code(target_lang)
    if normalized == "English":
        return answer_eng

    system_prompt = f"""
    You are a translator.
    Convert the following English text into {normalized}.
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
    except Exception as exc:
        logger.warning("Translation failed: %s", exc)
        return answer_eng
