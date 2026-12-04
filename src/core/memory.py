class ConversationMemory:
    """
    Maintain conversational context for individual sessions.

    This initial implementation uses in-memory storage.
    Context is cleared when the application restarts.
    """

    def __init__(self):
        self.sessions = {}

    def get_context(self, session_id):
        """
        Retrieve the context associated with a session.
        """

        return self.sessions.get(session_id, {})

    def update_context(self, session_id, new_context):
        """
        Add or update information in a conversation.
        """

        if session_id not in self.sessions:
            self.sessions[session_id] = {}

        self.sessions[session_id].update(new_context)

        return self.sessions[session_id]

    def clear_context(self, session_id):
        """
        Clear the context of a particular session.
        """

        self.sessions.pop(session_id, None)
