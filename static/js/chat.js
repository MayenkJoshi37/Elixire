const chatBox = document.getElementById("chat-box");
const input = document.getElementById("user-input");
const sendBtn = document.getElementById("send-btn");
const langDisplay = document.getElementById("lang-display");

function escapeHtml(value) {
    const div = document.createElement("div");
    div.textContent = value;
    return div.innerHTML;
}

function bubble(sender, content, isUser) {
    const div = document.createElement("div");
    div.className = `p-5 rounded-2xl max-w-[80%] bubble-pop shadow ${
        isUser
            ? "ml-auto bg-white text-gray-900"
            : "bg-white/10 text-white backdrop-blur-lg border border-white/10"
    }`;

    const bodyHtml = isUser ? escapeHtml(content) : content;
    div.innerHTML = `<strong>${escapeHtml(sender)}:</strong><br>${bodyHtml}`;
    chatBox.appendChild(div);
    chatBox.scrollTop = chatBox.scrollHeight;
}

function typing() {
    const t = document.createElement("div");
    t.id = "typing";
    t.className = "p-4 rounded-xl text-gray-300 italic";
    t.textContent = "Assistant is typing...";
    chatBox.appendChild(t);
    chatBox.scrollTop = chatBox.scrollHeight;
}

function stopTyping() {
    const t = document.getElementById("typing");
    if (t) t.remove();
}

async function sendMessage() {
    const text = input.value.trim();
    if (!text) return;

    bubble("You", text, true);
    input.value = "";
    typing();
    sendBtn.disabled = true;

    try {
        const resp = await fetch("/chat", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ message: text })
        });
        const data = await resp.json().catch(() => ({}));

        if (!resp.ok || !data.success) {
            bubble("Assistant", escapeHtml(data.error || "Unable to process that request."), false);
            return;
        }

        langDisplay.classList.remove("hidden");
        langDisplay.innerText = `Detected Language: ${data.original_language}`;
        bubble("Assistant", data.answer, false);
    } catch {
        bubble("Assistant", "Could not reach the server. Please try again.", false);
    } finally {
        stopTyping();
        sendBtn.disabled = false;
    }
}

sendBtn.onclick = sendMessage;
input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") sendMessage();
});
