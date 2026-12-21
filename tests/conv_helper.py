"""Chat in one conversation per user, as the app does. An approval only works again inside the conversation
that asked for it (#47), so a test that approves and then sends again must stay in one conversation."""


def chat_in_conversation(svc, user, text):
    convs = svc.__dict__.setdefault("_test_conversations", {})
    if user.id not in convs:
        convs[user.id] = svc.new_conversation(user)["id"]
    return svc.chat(user, text, conversation=convs[user.id])
