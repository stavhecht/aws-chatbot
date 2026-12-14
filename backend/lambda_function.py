"""Academic Chat - AWS Lambda backend (Python 3.12).

One Lambda function serves every route of the API Gateway REST API
(Lambda Proxy Integration):

    POST /chat     {"user_prompt": "..."}            -> AI answer (Tasks 2-9)
    GET  /history                                    -> full chat history (Task 14)
    POST /export   {"format": "txt" | "pdf"}         -> pre-signed S3 download link (Tasks 11-12)

User identity (Task 9 / Task 13):
    * When the API is protected by a Cognito authorizer, the user is the
      Cognito "sub" claim taken from the verified ID token (cannot be spoofed).
    * When REQUIRE_AUTH is "false" (lab stages before login was added), the
      browser sends its own persistent "user_id" (UUID kept in localStorage).

Conversation memory (Task 9):
    The complete history is stored in DynamoDB, but only the six most recent
    messages + the new prompt are sent to Gemini. Chat Completions is stateless,
    so no conversation state is kept on Google's side.

AI provider:
    Google Gemini (free AI Studio key) through its OpenAI-compatible endpoint,
    using the `openai` library from the openai Lambda layer.

Environment variables:
    GEMINI_API_KEY   (required)  Google AI Studio API key
    GEMINI_MODEL     (optional)  default "gemini-flash-lite-latest"
    TABLE_NAME       (required)  DynamoDB table (PK user_id:S, SK ts:N)
    EXPORT_BUCKET    (optional)  S3 bucket for TXT/PDF exports
    HISTORY_LIMIT    (optional)  default 6
    REQUIRE_AUTH     (optional)  "true" -> reject requests without Cognito claims
    ALLOWED_ORIGIN   (optional)  CORS origin, default "*"
"""
from __future__ import annotations

import base64
import json
import os
import re
import time
from datetime import datetime, timezone

import boto3
from boto3.dynamodb.conditions import Key
from botocore.config import Config

# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #
REGION = os.environ.get("AWS_REGION", "us-east-1")
MODEL = os.environ.get("GEMINI_MODEL", "gemini-flash-lite-latest")
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
TABLE_NAME = os.environ.get("TABLE_NAME", "ChatHistory")
EXPORT_BUCKET = os.environ.get("EXPORT_BUCKET", "")
HISTORY_LIMIT = int(os.environ.get("HISTORY_LIMIT", "6"))
REQUIRE_AUTH = os.environ.get("REQUIRE_AUTH", "false").lower() == "true"
ALLOWED_ORIGIN = os.environ.get("ALLOWED_ORIGIN", "*")
MAX_PROMPT_CHARS = 4000
MAX_OUTPUT_TOKENS = 800
URL_EXPIRES_SECONDS = 3600

SYSTEM_PROMPT = (
    "You are Academic Chat, a friendly and knowledgeable academic assistant. "
    "Answer clearly and concisely. Use the previous messages of the conversation "
    "as context when the user refers to them."
)

USER_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{8,64}$")

dynamodb = boto3.resource("dynamodb", region_name=REGION)
table = dynamodb.Table(TABLE_NAME)
s3 = boto3.client(
    "s3",
    region_name=REGION,
    endpoint_url=f"https://s3.{REGION}.amazonaws.com",
    config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}),
)

_ai_client = None  # created lazily, reused across warm invocations


class HttpError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def response(status: int, payload: dict) -> dict:
    """Build an API Gateway (Lambda proxy) compatible response with CORS headers."""
    return {
        "statusCode": status,
        "headers": {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": ALLOWED_ORIGIN,
            "Access-Control-Allow-Headers": "Content-Type,Authorization",
            "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
        },
        "body": json.dumps(payload, ensure_ascii=False),
    }


def get_ai_client():
    global _ai_client
    if _ai_client is None:
        api_key = os.environ.get("GEMINI_API_KEY")
        if not api_key:
            raise HttpError(500, "Server misconfigured: GEMINI_API_KEY is not set.")
        from openai import OpenAI  # provided by the openai Lambda layer

        _ai_client = OpenAI(api_key=api_key, base_url=GEMINI_BASE_URL, timeout=25.0, max_retries=1)
    return _ai_client


def parse_body(event: dict) -> dict:
    body = event.get("body")
    if body is None or body == "":
        return {}
    if isinstance(body, dict):  # console test events sometimes pass an object
        return body
    if event.get("isBase64Encoded"):
        body = base64.b64decode(body).decode("utf-8")
    try:
        data = json.loads(body)
    except (TypeError, ValueError):
        raise HttpError(400, "Request body must be valid JSON.")
    if not isinstance(data, dict):
        raise HttpError(400, "Request body must be a JSON object.")
    return data


def get_user(event: dict, body: dict) -> tuple[str, str]:
    """Return (user_id, display_name) for the caller."""
    claims = ((event.get("requestContext") or {}).get("authorizer") or {}).get("claims") or {}
    if claims.get("sub"):
        name = (
            claims.get("name")
            or claims.get("preferred_username")
            or claims.get("email")
            or claims.get("cognito:username")
            or "User"
        )
        return claims["sub"], name

    if REQUIRE_AUTH:
        raise HttpError(401, "Unauthorized: please log in.")

    query = event.get("queryStringParameters") or {}
    user_id = body.get("user_id") or query.get("user_id") or "anonymous"
    if not isinstance(user_id, str) or not USER_ID_PATTERN.match(user_id):
        raise HttpError(400, "Invalid user_id.")
    return user_id, "Guest"


def now_us() -> int:
    """Epoch time in microseconds - used as the DynamoDB sort key (unique & ordered)."""
    return time.time_ns() // 1000


def fmt_ts(ts_us: int) -> str:
    return datetime.fromtimestamp(ts_us / 1_000_000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


# --------------------------------------------------------------------------- #
# DynamoDB access
# --------------------------------------------------------------------------- #
def get_recent_messages(user_id: str, limit: int = HISTORY_LIMIT) -> list[dict]:
    """Most recent `limit` messages, returned oldest -> newest."""
    if limit <= 0:
        return []
    result = table.query(
        KeyConditionExpression=Key("user_id").eq(user_id),
        ScanIndexForward=False,  # newest first
        Limit=limit,
    )
    items = result.get("Items", [])
    items.reverse()
    return items


def get_all_messages(user_id: str) -> list[dict]:
    items, kwargs = [], {"KeyConditionExpression": Key("user_id").eq(user_id), "ScanIndexForward": True}
    while True:
        result = table.query(**kwargs)
        items.extend(result.get("Items", []))
        if "LastEvaluatedKey" not in result:
            return items
        kwargs["ExclusiveStartKey"] = result["LastEvaluatedKey"]


def save_messages(user_id: str, messages: list[tuple[int, str, str]]) -> None:
    with table.batch_writer() as batch:
        for ts, role, content in messages:
            batch.put_item(
                Item={
                    "user_id": user_id,
                    "ts": ts,
                    "role": role,
                    "content": content,
                    "created_at": fmt_ts(ts),
                }
            )


# --------------------------------------------------------------------------- #
# Route handlers
# --------------------------------------------------------------------------- #
def handle_chat(event: dict, body: dict) -> dict:
    user_prompt = body.get("user_prompt")
    if user_prompt is None:
        raise HttpError(400, "Missing 'user_prompt' in request body.")
    if not isinstance(user_prompt, str) or not user_prompt.strip():
        raise HttpError(400, "'user_prompt' must be a non-empty string.")
    user_prompt = user_prompt.strip()
    if len(user_prompt) > MAX_PROMPT_CHARS:
        raise HttpError(400, f"'user_prompt' is too long (max {MAX_PROMPT_CHARS} characters).")

    user_id, _ = get_user(event, body)
    received_ts = now_us()

    history = get_recent_messages(user_id)
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    messages += [{"role": m["role"], "content": m["content"]} for m in history]
    messages.append({"role": "user", "content": user_prompt})

    print(json.dumps({"event": "ai_request", "user_id": user_id,
                      "history_messages_sent": len(history), "model": MODEL}))
    try:
        # Gemini's OpenAI-compatible endpoint has no Responses API, only Chat Completions (stateless).
        ai = get_ai_client().chat.completions.create(
            model=MODEL,
            messages=messages,
            max_tokens=MAX_OUTPUT_TOKENS,
        )
    except HttpError:
        raise
    except Exception as exc:  # openai.APIError (bad key, rate limit), timeouts, ...
        print(json.dumps({"event": "ai_error", "error": repr(exc)}))
        raise HttpError(502, "The AI service is unavailable right now. Please try again.")

    ai_reply = (ai.choices[0].message.content or "").strip() or "(no response)"
    save_messages(user_id, [
        (received_ts, "user", user_prompt),
        (max(now_us(), received_ts + 1), "assistant", ai_reply),
    ])
    return response(200, {"response": ai_reply, "history_used": len(history)})


def handle_history(event: dict, body: dict) -> dict:
    user_id, name = get_user(event, body)
    messages = [
        {"role": m["role"], "content": m["content"], "ts": int(m["ts"])}
        for m in get_all_messages(user_id)
    ]
    return response(200, {"user": name, "messages": messages})


def build_txt(name: str, messages: list[dict]) -> bytes:
    lines = [
        "Academic Chat - Conversation History",
        f"User: {name}",
        f"Exported: {fmt_ts(now_us())}",
        f"Messages: {len(messages)}",
        "=" * 60,
        "",
    ]
    for m in messages:
        who = "You" if m["role"] == "user" else "AI"
        lines.append(f"[{fmt_ts(int(m['ts']))}] {who}:")
        lines.append(m["content"])
        lines.append("")
    return "\n".join(lines).encode("utf-8")


_PDF_REPLACEMENTS = {
    "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
    "\u2013": "-", "\u2014": "-", "\u2026": "...", "\u2022": "*", "\u00a0": " ",
}


def _pdf_safe(text: str) -> str:
    """Core PDF fonts support Latin-1 only - replace anything else."""
    for src, dst in _PDF_REPLACEMENTS.items():
        text = text.replace(src, dst)
    return text.encode("latin-1", "replace").decode("latin-1")


def build_pdf(name: str, messages: list[dict]) -> bytes:
    try:
        from fpdf import FPDF  # provided by the fpdf2 Lambda layer
    except ImportError:
        raise HttpError(501, "PDF export is not available: attach the fpdf2 Lambda layer.")

    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(0, 10, "Academic Chat - Conversation History", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 10)
    pdf.cell(0, 6, _pdf_safe(f"User: {name}"), new_x="LMARGIN", new_y="NEXT")
    pdf.cell(0, 6, f"Exported: {fmt_ts(now_us())}   |   Messages: {len(messages)}",
             new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)
    for m in messages:
        is_user = m["role"] == "user"
        pdf.set_font("Helvetica", "B", 10)
        pdf.set_text_color(0, 70, 160) if is_user else pdf.set_text_color(0, 120, 60)
        pdf.cell(0, 6, f"{'You' if is_user else 'AI'}  -  {fmt_ts(int(m['ts']))}",
                 new_x="LMARGIN", new_y="NEXT")
        pdf.set_text_color(0, 0, 0)
        pdf.set_font("Helvetica", "", 10)
        pdf.multi_cell(0, 5, _pdf_safe(m["content"]), new_x="LMARGIN", new_y="NEXT")
        pdf.ln(3)
    return bytes(pdf.output())


def handle_export(event: dict, body: dict) -> dict:
    query = event.get("queryStringParameters") or {}
    fmt = str(body.get("format") or query.get("format") or "txt").lower()
    if fmt not in ("txt", "pdf"):
        raise HttpError(400, "'format' must be 'txt' or 'pdf'.")
    if not EXPORT_BUCKET:
        raise HttpError(500, "Server misconfigured: EXPORT_BUCKET is not set.")

    user_id, name = get_user(event, body)
    messages = get_all_messages(user_id)
    if not messages:
        raise HttpError(404, "There is no chat history to export yet.")

    if fmt == "txt":
        data, content_type = build_txt(name, messages), "text/plain; charset=utf-8"
    else:
        data, content_type = build_pdf(name, messages), "application/pdf"

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    filename = f"chat-history-{stamp}.{fmt}"
    key = f"exports/{user_id}/{filename}"
    s3.put_object(Bucket=EXPORT_BUCKET, Key=key, Body=data, ContentType=content_type)
    url = s3.generate_presigned_url(
        "get_object",
        Params={
            "Bucket": EXPORT_BUCKET,
            "Key": key,
            "ResponseContentDisposition": f'attachment; filename="{filename}"',
        },
        ExpiresIn=URL_EXPIRES_SECONDS,
    )
    return response(200, {"url": url, "key": key, "format": fmt, "expires_in": URL_EXPIRES_SECONDS})


ROUTES = {
    ("POST", "/chat"): handle_chat,
    ("GET", "/history"): handle_history,
    ("POST", "/export"): handle_export,
}


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #
def lambda_handler(event, context):
    event = event or {}
    method = (event.get("httpMethod") or "POST").upper()
    path = event.get("resource") or event.get("path") or "/chat"

    if method == "OPTIONS":  # CORS pre-flight
        return response(200, {})

    handler = ROUTES.get((method, path.rstrip("/") or "/"))
    if handler is None:
        return response(404, {"error": f"Route {method} {path} not found."})

    try:
        return handler(event, parse_body(event))
    except HttpError as err:
        return response(err.status, {"error": err.message})
    except Exception as exc:
        print(json.dumps({"event": "unhandled_error", "error": repr(exc)}))
        return response(500, {"error": "Internal server error."})
