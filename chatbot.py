"""Task 1 - Simple console chat using the OpenAI Responses API.

The API key is read from the OPENAI_API_KEY environment variable
(never hard-code it in source files):

    export OPENAI_API_KEY="sk-..."
    python3 chatbot.py
"""
import os
import sys

from openai import OpenAI, OpenAIError

MODEL = os.environ.get("OPENAI_MODEL", "gpt-4.1-nano")  # low-cost model

api_key = os.environ.get("OPENAI_API_KEY")
if not api_key:
    sys.exit("Error: please set the OPENAI_API_KEY environment variable first.")

client = OpenAI(api_key=api_key)

# Conversation history - the developer message sets the assistant's behaviour.
conversation_history = [
    {"role": "developer", "content": "You are a helpful academic assistant. Answer clearly and concisely."},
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
            response = client.responses.create(
                model=MODEL,
                input=conversation_history,
                max_output_tokens=500,  # limit the size (and cost) of each reply
                store=False,            # we manage the history ourselves
            )
        except OpenAIError as err:
            conversation_history.pop()  # drop the unanswered prompt so the history stays consistent
            print("\033[91mError:\033[0m", err)
            continue

        ai_reply = response.output_text
        print("\033[94mAI:\033[0m", ai_reply)

        conversation_history.append({"role": "assistant", "content": ai_reply})

except KeyboardInterrupt:
    pass

print("\nThank You. \nBye Bye...")
