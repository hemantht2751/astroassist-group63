const chat = document.querySelector(".chat-section");
const form = document.querySelector("#chat-form");
const input = document.querySelector("#chat-message");
const send = document.querySelector("#chat-send");
const newChat = document.querySelector("#new-chat");
const myBookings = document.querySelector("#my-bookings");
const copyChat = document.querySelector("#copy-chat");
const starter = document.querySelector("#chat-starter");
const log = document.querySelector("#chat-log");
const feedback = document.querySelector("#chat-feedback");
const backendStatus = document.querySelector("#backend-status");

const statusLabels = {
    COMPLETED: "Completed",
    NEEDS_INPUT: "Needs input",
    NEEDS_CONFIRMATION: "Awaiting confirmation",
    REJECTED: "Request rejected",
};
const orchestrationLabels = { gemini: "Gemini", rules: "Rules" };
const timeFormat = new Intl.DateTimeFormat("en-US", {
    timeZone: "Asia/Kolkata",
    hour: "numeric",
    minute: "2-digit",
    hourCycle: "h12",
});
const dayFormat = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Kolkata",
    day: "numeric",
    month: "short",
});

let sessionId;
const transcript = [];

function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
}

function promptButton(label, prompt, accessibleLabel) {
    const button = element("button", "secondary-button result-action", label);
    button.type = "button";
    button.dataset.prompt = prompt;
    if (accessibleLabel) button.setAttribute("aria-label", accessibleLabel);
    return button;
}

function formatWindow({ start, end }) {
    const startAt = new Date(start);
    const endAt = new Date(end);
    const startDay = dayFormat.format(startAt);
    const endDayLabel = dayFormat.format(endAt);
    const endDay = startDay === endDayLabel ? "" : endDayLabel + ", ";
    return startDay + ", " + timeFormat.format(startAt) +
        " – " + endDay + timeFormat.format(endAt) + " IST";
}

function telescopeCard(telescope, selectionPrompt) {
    const card = element("li", "result-card");
    const title = element("strong", "result-title");
    title.append(element("span", "telescope-code", telescope.code), telescope.name);
    card.append(
        title,
        element("p", "result-meta", telescope.aperture_mm + " mm " + telescope.telescope_type),
        element("p", "result-meta", telescope.supported_equipment.join(" · ")),
        element("p", "catalog-status", "Catalog status · " + telescope.operational_status + " · " + telescope.availability_status),
    );
    if (selectionPrompt) {
        card.append(promptButton("Select " + telescope.code, selectionPrompt));
    }
    return card;
}

function targetCard(target, bookable = false) {
    const card = element("li", "result-card");
    card.append(element("strong", "result-title", target.name));
    if (target.category) {
        card.append(element("p", "result-meta", target.category));
    }
    for (const window of target.windows || []) {
        card.append(element("p", "result-meta", formatWindow(window)));
    }
    if (bookable) {
        card.append(promptButton("Book " + target.name, "Book " + target.name));
    }
    return card;
}

function slotCard(target, slot) {
    const card = element("li", "result-card");
    const minutes = (Date.parse(slot.end) - Date.parse(slot.start)) / 60000;
    const prompt = "Can I observe " + target.name + " on " + slot.start.slice(0, 10) +
        " at " + slot.start.slice(11, 16) + " for " + minutes + " minutes?";
    const time = formatWindow(slot);
    card.append(
        element("strong", "result-title", time),
        element("p", "result-meta", minutes + " minutes · " + target.name),
        promptButton("Check this time", prompt, "Check " + target.name + " on " + time),
    );
    return card;
}

function reservationSummary(reservation) {
    const period = formatWindow({ start: reservation.start_time, end: reservation.end_time });
    const status = reservation.status.toLowerCase();
    return `${reservation.booking_id} · ${reservation.target_name} · ${reservation.telescope_id} · ${period} · ${status}`;
}

function reservationCard(reservation, action) {
    const id = reservation.booking_id;
    const card = element("li", action ? "result-card booking-review" : "result-card");
    const period = formatWindow({ start: reservation.start_time, end: reservation.end_time });
    card.append(
        element("strong", "result-title", reservation.target_name + " · " + reservation.telescope_id),
        element("p", "result-meta", period),
        element("p", "catalog-status", id + " · " + reservation.status.toLowerCase()),
    );
    if (action || reservation.status === "CONFIRMED") {
        const actions = element("div", "reservation-actions");
        if (action) {
            const confirm = action === "cancel" ? "Confirm cancellation" : "Confirm reschedule";
            actions.append(promptButton(confirm, confirm), promptButton("Discard change", "Discard reservation change"));
        } else {
            actions.append(
                promptButton("Reschedule", "Reschedule reservation " + id, "Reschedule " + id),
                promptButton("Cancel", "Cancel reservation " + id, "Cancel " + id),
            );
        }
        card.append(actions);
    }
    return card;
}

function replyContent(result) {
    const data = result.data || {};
    if (result.module === "reservations") {
        const reservations = data.reservations || (data.reservation ? [data.reservation] : []);
        return {
            message: result.message,
            cards: reservations.map(reservation => reservationCard(reservation, data.action)),
            original: [result.message, ...reservations.map(reservationSummary)].join("\n"),
        };
    }
    if (result.status === "NEEDS_CONFIRMATION" && data.draft) {
        const review = element("li", "result-card booking-review");
        review.append(
            promptButton("Confirm booking", "Confirm booking"),
            promptButton("Discard draft", "Discard draft"),
        );
        return { message: result.message, cards: [review] };
    }
    if (data.telescopes?.length) {
        const count = data.telescopes.length;
        const defaultMessage = count === 1 ? "1 telescope matches your search." : count + " telescopes match your search.";
        const message = data.custom_message ? result.message : defaultMessage;
        const selectionCommand = result.module === "booking" ? "Select " : "Book with ";
        return { message, cards: data.telescopes.map(telescope => telescopeCard(telescope, selectionCommand + telescope.code)) };
    }
    if (data.suggested_slots?.length && data.target) {
        return {
            message: "Suggested visibility times for " + data.target.name + ".",
            cards: data.suggested_slots.map(slot => slotCard(data.target, slot)),
        };
    }
    if (data.targets?.length) {
        const message = data.custom_message ? result.message : "Visible targets in the demo.";
        return { message, cards: data.targets.map(target => targetCard(target, Boolean(data.bookable))) };
    }
    if (data.telescope && data.eligible === undefined) {
        return { message: "Telescope specifications", cards: [telescopeCard(data.telescope)] };
    }
    return { message: result.message, cards: [] };
}

function showLoadingBubble() {
    removeLoadingBubble();
    const entry = element("article", "chat-turn chat-turn-loading");
    entry.setAttribute("aria-label", "AstroAssist is thinking");
    const heading = element("div", "turn-heading");
    heading.append(element("strong", "", "AstroAssist"));
    const dots = element("div", "typing-indicator");
    dots.setAttribute("aria-hidden", "true");
    dots.append(element("span"), element("span"), element("span"));
    entry.append(heading, dots);
    starter.hidden = true;
    log.hidden = false;
    log.append(entry);
    log.scrollTop = log.scrollHeight;
}

function removeLoadingBubble() {
    log.querySelector(".chat-turn-loading")?.remove();
}

function showTurn(speaker, message, { label, tone, simulated, orchestration, cards = [], original = message } = {}) {
    const isUser = speaker === "You";
    if (isUser) {
        for (const button of log.querySelectorAll(".booking-review button")) button.disabled = true;
    }
    const entry = element("article", isUser ? "chat-turn chat-turn-user" : "chat-turn");
    const heading = element("div", "turn-heading");
    heading.append(element("strong", "", speaker));
    if (label) {
        heading.append(element("span", "turn-status turn-status-" + tone, label));
    }
    if (simulated) {
        heading.append(element("span", "turn-status turn-status-demo", "Simulated"));
    }
    if (orchestration) {
        heading.append(element("span", "turn-status turn-status-demo", orchestration));
    }
    entry.append(heading, element("p", "turn-message", message));
    if (cards.length) {
        if (cards.length > 1) entry.classList.add("chat-turn-with-results");
        const list = element("ul", "result-grid");
        list.setAttribute("role", "list");
        list.append(...cards);
        entry.append(list);
    }

    const labels = [label, simulated ? "Simulated" : null, orchestration].filter(Boolean);
    transcript.push(speaker + (labels.length ? " [" + labels.join(" · ") + "]" : "") + ": " + original);
    starter.hidden = true;
    log.hidden = false;
    log.append(entry);
    log.scrollTop = entry.offsetHeight > log.clientHeight - 24 ? entry.offsetTop - 12 : log.scrollHeight;
    copyChat.disabled = false;
}

function showReply(result, ok) {
    const { message, cards, original = result.message } = replyContent(result);
    showTurn("AstroAssist", message, {
        label: ok ? statusLabels[result.status] : "Request failed",
        tone: ok ? result.status.toLowerCase() : "rejected",
        simulated: result.data?.simulated,
        orchestration: orchestrationLabels[result.orchestration],
        cards,
        original,
    });
}

async function checkBackendHealth() {
    try {
        const response = await fetch("/api/health");
        if (!response.ok || !(await response.json()).success) {
            throw new Error("Backend health check failed");
        }
        backendStatus.textContent = "Online";
        backendStatus.dataset.state = "online";
    } catch {
        backendStatus.textContent = "Unavailable";
        backendStatus.dataset.state = "offline";
    }
}

async function sendMessage(message) {
    const response = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message, session_id: sessionId }),
    });
    const result = await response.json();
    if (result.error_code === "SESSION_NOT_FOUND" && sessionId) {
        sessionId = undefined;
        showTurn("AstroAssist", "The previous session ended. Starting a new one.");
        return sendMessage(message);
    }
    if (result.session_id) sessionId = result.session_id;
    showReply(result, response.ok);
}

async function submitMessage(message) {
    if (!message || send.disabled) return;
    showTurn("You", message);
    input.value = "";
    send.disabled = true;
    newChat.disabled = true;
    myBookings.disabled = true;
    feedback.textContent = "Checking…";
    showLoadingBubble();
    try {
        await sendMessage(message);
    } catch {
        removeLoadingBubble();
        showTurn("AstroAssist", "The chat request failed. Please try again.", {
            label: "Connection error",
            tone: "rejected",
        });
        if (!input.value) {
            input.value = message;
            input.focus({ preventScroll: true });
        }
    } finally {
        removeLoadingBubble();
        send.disabled = false;
        newChat.disabled = false;
        myBookings.disabled = false;
        feedback.textContent = "";
        if (!input.value) input.focus({ preventScroll: true });
    }
}

form.addEventListener("submit", event => {
    event.preventDefault();
    submitMessage(input.value.trim());
});

chat.addEventListener("click", event => {
    const button = event.target.closest("button[data-prompt]");
    if (button) submitMessage(button.dataset.prompt);
});

newChat.addEventListener("click", () => {
    sessionId = undefined;
    transcript.length = 0;
    log.replaceChildren();
    log.hidden = true;
    starter.hidden = false;
    input.value = "";
    copyChat.disabled = true;
    feedback.textContent = "New chat started.";
    input.focus();
});

copyChat.addEventListener("click", async () => {
    try {
        await navigator.clipboard.writeText(transcript.join("\n\n"));
        feedback.textContent = "Transcript copied.";
    } catch {
        feedback.textContent = "Couldn’t copy. Select the messages to copy them.";
    }
});

checkBackendHealth();
