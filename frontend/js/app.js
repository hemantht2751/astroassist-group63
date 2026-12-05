const form = document.querySelector("#chat-form");
const input = document.querySelector("#chat-message");
const send = document.querySelector("#chat-send");
const log = document.querySelector("#chat-log");
const backendStatus = document.querySelector("#backend-status");
let sessionId;

function showMessage(speaker, message) {
    const entry = document.createElement("p");
    const label = document.createElement("strong");
    entry.className = speaker === "You" ? "chat-turn chat-turn-user" : "chat-turn";
    label.textContent = speaker;
    entry.append(label, document.createTextNode(message));
    log.append(entry);
    log.scrollTop = log.scrollHeight;
}

async function checkBackendHealth() {
    try {
        const response = await fetch("/api/health");
        if (!response.ok || !(await response.json()).success) {
            throw new Error("Backend health check failed");
        }
        backendStatus.textContent = "Online";
        backendStatus.parentElement.classList.add("status-online");
    } catch {
        backendStatus.textContent = "Unavailable";
    }
}

async function sendMessage(message) {
    const reply = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message, session_id: sessionId }),
    });
    const result = await reply.json();
    if (result.error_code === "SESSION_NOT_FOUND" && sessionId) {
        sessionId = undefined;
        showMessage("AstroAssist", "The previous session ended. Starting a new one.");
        return sendMessage(message);
    }
    if (result.session_id) {
        sessionId = result.session_id;
    }
    showMessage("AstroAssist", result.message);
}

form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const message = input.value.trim();
    if (!message || send.disabled) return;

    showMessage("You", message);
    input.value = "";
    send.disabled = true;
    try {
        await sendMessage(message);
    } catch {
        showMessage("AstroAssist", "The chat request failed. Please try again.");
        if (!input.value) input.value = message;
    } finally {
        send.disabled = false;
        if (!input.value) input.focus();
    }
});

for (const example of document.querySelectorAll("[data-prompt]")) {
    example.addEventListener("click", () => {
        input.value = example.dataset.prompt;
        input.focus();
    });
}

checkBackendHealth();
