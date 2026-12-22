import logging
import os
from typing import Any, List

from flask import Flask, jsonify, render_template, request

from app import (
    format_llm_output,
    generate_response,
    get_relevant_chunks,
    postprocess_answer,
    preprocess_user_query,
)

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s - %(message)s",
)
logger = logging.getLogger("web_server")

app = Flask(
    __name__,
    static_folder="static",
    template_folder="templates",
)

DEFAULT_N_RESULTS = int(os.getenv("DEFAULT_N_RESULTS", "1"))
MAX_N_RESULTS = int(os.getenv("MAX_N_RESULTS", "5"))


@app.route("/health", methods=["GET"])
def health() -> Any:
    return jsonify({"status": "ok"}), 200


@app.route("/", methods=["GET"])
def home():
    return render_template("home.html")


@app.route("/chatbot", methods=["GET"])
def chatbot_page():
    return render_template("chat.html")


@app.route("/chat", methods=["POST"])
def chat():
    try:
        payload = request.get_json(force=True, silent=True)
        if not payload:
            return jsonify({"success": False, "error": "Expected JSON body"}), 400

        user_message = (payload.get("message") or "").strip()
        if not user_message:
            return jsonify({"success": False, "error": "Empty 'message' field"}), 400

        try:
            n_results = int(payload.get("n_results", DEFAULT_N_RESULTS))
        except Exception:
            n_results = DEFAULT_N_RESULTS

        if n_results < 1 or n_results > MAX_N_RESULTS:
            n_results = DEFAULT_N_RESULTS

        logger.info("Received chat request; n_results=%s", n_results)

        query_data = preprocess_user_query(user_message)
        user_query_eng = query_data.get("user_query_eng", user_message)
        original_lang = query_data.get("user_original_query_lang", "en")

        relevant_chunks: List[str] = get_relevant_chunks(user_query_eng, n_results=n_results)
        english_answer = generate_response(user_query_eng, relevant_chunks)
        final_answer = postprocess_answer(english_answer, original_lang)
        formatted_answer = format_llm_output(final_answer)

        return jsonify(
            {
                "success": True,
                "answer": formatted_answer,
                "used_chunks": relevant_chunks,
                "original_language": original_lang,
            }
        ), 200
    except Exception:
        logger.exception("Unhandled error in /chat")
        return jsonify({"success": False, "error": "Internal server error"}), 500


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.getenv("PORT", 8000)),
        debug=os.getenv("FLASK_DEBUG", "false").lower() == "true",
    )
