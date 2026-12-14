"""Offline unit tests for backend/lambda_function.py.

boto3 and openai (used for Gemini) are replaced with in-memory fakes, so no AWS account,
network access or API key is needed:

    python3 -m unittest discover -s tests -v
"""
import json
import os
import sys
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "backend"))


# --------------------------------------------------------------------------- #
# Fakes
# --------------------------------------------------------------------------- #
class FakeKey:
    def __init__(self, name):
        self.name = name

    def eq(self, value):
        return (self.name, value)


class FakeBatch:
    def __init__(self, table):
        self.table = table

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def put_item(self, Item):
        self.table.items.append(dict(Item))


class FakeTable:
    def __init__(self):
        self.items = []

    def batch_writer(self):
        return FakeBatch(self)

    def query(self, KeyConditionExpression, ScanIndexForward=True, Limit=None, ExclusiveStartKey=None):
        _, user_id = KeyConditionExpression
        rows = sorted((i for i in self.items if i["user_id"] == user_id),
                      key=lambda i: i["ts"], reverse=not ScanIndexForward)
        return {"Items": rows[:Limit] if Limit else rows}


class FakeS3:
    def __init__(self):
        self.objects = {}

    def put_object(self, Bucket, Key, Body, ContentType):
        self.objects[Key] = (Body, ContentType)

    def generate_presigned_url(self, op, Params, ExpiresIn):
        return f"https://{Params['Bucket']}.s3.amazonaws.com/{Params['Key']}?signed"


FAKE_TABLE, FAKE_S3 = FakeTable(), FakeS3()
AI_CALLS = []

boto3 = types.ModuleType("boto3")
boto3.resource = lambda *a, **k: types.SimpleNamespace(Table=lambda name: FAKE_TABLE)
boto3.client = lambda *a, **k: FAKE_S3
conditions = types.ModuleType("boto3.dynamodb.conditions")
conditions.Key = FakeKey
botocore_config = types.ModuleType("botocore.config")
botocore_config.Config = lambda **k: None


class FakeCompletions:
    def create(self, **kwargs):
        AI_CALLS.append(kwargs)
        prompt = kwargs["messages"][-1]["content"]
        if prompt == "FAIL":
            raise RuntimeError("boom")
        message = types.SimpleNamespace(content=f"echo: {prompt}")
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=message)])


openai = types.ModuleType("openai")
openai.OpenAI = lambda **k: types.SimpleNamespace(chat=types.SimpleNamespace(completions=FakeCompletions()))

sys.modules.update({
    "boto3": boto3, "boto3.dynamodb": types.ModuleType("boto3.dynamodb"),
    "boto3.dynamodb.conditions": conditions, "botocore": types.ModuleType("botocore"),
    "botocore.config": botocore_config, "openai": openai,
})
os.environ.update({"GEMINI_API_KEY": "test-key", "EXPORT_BUCKET": "test-bucket", "REQUIRE_AUTH": "false"})

import lambda_function as lf  # noqa: E402


def call(method, path, body=None, claims=None, query=None, raw_body=None):
    event = {"httpMethod": method, "resource": path, "queryStringParameters": query,
             "body": raw_body if raw_body is not None else (json.dumps(body) if body is not None else None)}
    if claims:
        event["requestContext"] = {"authorizer": {"claims": claims}}
    res = lf.lambda_handler(event, None)
    return res["statusCode"], json.loads(res["body"]), res["headers"]


USER_A = "aaaaaaaa-1111-2222-3333-444444444444"
USER_B = "bbbbbbbb-1111-2222-3333-444444444444"


class LambdaTests(unittest.TestCase):
    def setUp(self):
        FAKE_TABLE.items.clear()
        FAKE_S3.objects.clear()
        AI_CALLS.clear()
        lf.REQUIRE_AUTH = False

    # ---- Task 2/3/6: input validation & basic response -------------------
    def test_console_test_event_from_lab(self):
        res = lf.lambda_handler({"body": "{\"user_prompt\":\"What is AWS Lambda?\"}"}, None)
        self.assertEqual(res["statusCode"], 200)
        self.assertEqual(json.loads(res["body"])["response"], "echo: What is AWS Lambda?")
        self.assertEqual(res["headers"]["Access-Control-Allow-Origin"], "*")

    def test_missing_body(self):
        status, data, _ = call("POST", "/chat")
        self.assertEqual(status, 400)
        self.assertIn("user_prompt", data["error"])

    def test_invalid_json(self):
        status, data, _ = call("POST", "/chat", raw_body="{not json")
        self.assertEqual(status, 400)

    def test_empty_or_wrong_type_prompt(self):
        self.assertEqual(call("POST", "/chat", {"user_prompt": "   "})[0], 400)
        self.assertEqual(call("POST", "/chat", {"user_prompt": 42})[0], 400)
        self.assertEqual(call("POST", "/chat", {"user_prompt": "x" * 5000})[0], 400)

    def test_ai_failure_returns_502_and_saves_nothing(self):
        status, _, _ = call("POST", "/chat", {"user_prompt": "FAIL", "user_id": USER_A})
        self.assertEqual(status, 502)
        self.assertEqual(FAKE_TABLE.items, [])

    def test_options_preflight_and_unknown_route(self):
        self.assertEqual(call("OPTIONS", "/chat")[0], 200)
        self.assertEqual(call("DELETE", "/chat")[0], 404)

    # ---- Task 9: memory --------------------------------------------------
    def test_only_six_recent_messages_are_sent(self):
        for i in range(5):
            call("POST", "/chat", {"user_prompt": f"q{i}", "user_id": USER_A})
        self.assertEqual(len(FAKE_TABLE.items), 10)  # full history stored

        status, data, _ = call("POST", "/chat", {"user_prompt": "what was my last question?", "user_id": USER_A})
        self.assertEqual(status, 200)
        sent = AI_CALLS[-1]["messages"]
        self.assertEqual(sent[0]["role"], "system")
        self.assertEqual(len(sent), 8)  # system + 6 history + current prompt
        self.assertEqual([m["content"] for m in sent[1:7]],
                         ["q2", "echo: q2", "q3", "echo: q3", "q4", "echo: q4"])
        self.assertEqual(data["history_used"], 6)

    def test_users_have_separate_histories(self):
        call("POST", "/chat", {"user_prompt": "I am A", "user_id": USER_A})
        call("POST", "/chat", {"user_prompt": "I am B", "user_id": USER_B})
        self.assertEqual(len(AI_CALLS[-1]["messages"]), 2)  # system + prompt: B saw nothing of A
        _, hist, _ = call("GET", "/history", query={"user_id": USER_B})
        self.assertEqual([m["content"] for m in hist["messages"]], ["I am B", "echo: I am B"])

    def test_invalid_user_id_rejected(self):
        self.assertEqual(call("POST", "/chat", {"user_prompt": "hi", "user_id": "../../x"})[0], 400)

    # ---- Task 13-15: Cognito identity ------------------------------------
    def test_cognito_claims_override_body_user_id(self):
        lf.REQUIRE_AUTH = True
        claims = {"sub": "cognito-sub-123", "name": "Stav"}
        call("POST", "/chat", {"user_prompt": "secret", "user_id": USER_B}, claims=claims)
        self.assertTrue(all(i["user_id"] == "cognito-sub-123" for i in FAKE_TABLE.items))
        _, hist, _ = call("GET", "/history", claims=claims)
        self.assertEqual(hist["user"], "Stav")
        self.assertEqual(len(hist["messages"]), 2)

    def test_require_auth_rejects_anonymous(self):
        lf.REQUIRE_AUTH = True
        self.assertEqual(call("POST", "/chat", {"user_prompt": "hi", "user_id": USER_A})[0], 401)

    # ---- Task 11/12: exports ---------------------------------------------
    def test_export_txt_is_stored_in_s3_with_link(self):
        call("POST", "/chat", {"user_prompt": "hello", "user_id": USER_A})
        status, data, _ = call("POST", "/export", {"format": "txt", "user_id": USER_A})
        self.assertEqual(status, 200)
        self.assertTrue(data["key"].startswith(f"exports/{USER_A}/") and data["key"].endswith(".txt"))
        body, ctype = FAKE_S3.objects[data["key"]]
        self.assertIn("text/plain", ctype)
        self.assertIn("You:\nhello", body.decode())
        self.assertIn("AI:\necho: hello", body.decode())

    def test_export_validation(self):
        self.assertEqual(call("POST", "/export", {"format": "doc", "user_id": USER_A})[0], 400)
        self.assertEqual(call("POST", "/export", {"format": "txt", "user_id": USER_A})[0], 404)

    def test_export_pdf(self):
        call("POST", "/chat", {"user_prompt": "hello “quotes” — ✓", "user_id": USER_A})
        status, data, _ = call("POST", "/export", {"format": "pdf", "user_id": USER_A})
        try:
            import fpdf  # noqa: F401
        except ImportError:
            self.assertEqual(status, 501)  # layer not attached -> clear error
            return
        self.assertEqual(status, 200)
        body, ctype = FAKE_S3.objects[data["key"]]
        self.assertEqual(ctype, "application/pdf")
        self.assertTrue(body.startswith(b"%PDF"))


if __name__ == "__main__":
    unittest.main()
