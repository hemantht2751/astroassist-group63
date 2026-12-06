from collections import deque
from dataclasses import dataclass, field
from threading import Lock
from uuid import uuid4


@dataclass
class Conversation:
    user_id: str
    context: dict = field(default_factory=dict)
    history: deque = field(default_factory=lambda: deque(maxlen=4))
    lock: Lock = field(default_factory=Lock)


class ConversationMemory:
    def __init__(self):
        self.sessions = {}
        self.lock = Lock()

    def create(self, user_id):
        session_id = uuid4().hex
        conversation = Conversation(user_id)
        with self.lock:
            self.sessions[session_id] = conversation
        return session_id, conversation

    def for_user(self, session_id, user_id):
        with self.lock:
            conversation = self.sessions.get(session_id)
        if conversation and conversation.user_id == user_id:
            return conversation
        return None
