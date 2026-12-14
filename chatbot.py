"""Task 1 - Simple console chat using Google Gemini (free AI Studio key).

Gemini is called through its OpenAI-compatible endpoint, so the same `openai`
library is used. The API key is read from the GEMINI_API_KEY environment
variable (never hard-code it in source files):

    export GEMINI_API_KEY="..."      # https://aistudio.google.com/apikey
    python3 chatbot.py
"""
import os
import sys

from openai import OpenAI, OpenAIError

MODEL = os.environ.get("GEMINI_MODEL", "gemini-flash-lite-latest")  # low-cost model, free tier

api_key = os.environ.get("GEMINI_API_KEY")
if not api_key:
    sys.exit("Error: please set the GEMINI_API_KEY environment variable first.")

client = OpenAI(api_key=api_key, base_url="https://generativelanguage.googleapis.com/v1beta/openai/")

# Conversation history - the system message sets the assistant's behaviour.
conversation_history = [
    {"role": "system", "content": "You are a helpful academic assistant. Answer clearly and concisely."},
]

try:
    while True:
        user_prompt = input("\033[96mEnter your prompt (or 'exit' to quit):\033[0m ").strip()
        if user_prompt.lower() == "exit":
            break
        if not user_prompt:
            continue

        conversation_history.append({"role": "user", "content": user_prompt})

        try:
            # Gemini's OpenAI-compatible endpoint offers Chat Completions (no Responses API).
            response = client.chat.completions.create(
                model=MODEL,
                messages=conversation_history,
                max_tokens=500,  # limit the size of each reply
            )
        except OpenAIError as err:
            conversation_history.pop()  # drop the unanswered prompt so the history stays consistent
            print("\033[91mError:\033[0m", err)
            continue

        ai_reply = response.choices[0].message.content or ""
        print("\033[94mAI:\033[0m", ai_reply)

        conversation_history.append({"role": "assistant", "content": ai_reply})

except KeyboardInterrupt:
    pass

print("\nThank You. \nBye Bye...")
