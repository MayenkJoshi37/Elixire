from dotenv import load_dotenv

load_dotenv()

from elixire.rag import (  # noqa: E402, F401
    embed_text,
    format_llm_output,
    generate_response,
    get_relevant_chunks,
    normalize_lang_code,
    postprocess_answer,
    preprocess_user_query,
)
from elixire.store import ensure_chroma_db_available, get_chroma_collection  # noqa: E402, F401
