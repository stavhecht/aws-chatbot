# 🎓 Academic Chat – Full-Stack Serverless Chat Application

AWS Academy lab: **Amplify → API Gateway (REST) → Lambda (Python 3.12) → DynamoDB / S3 / Google Gemini**, with Cognito login.

```mermaid
flowchart LR
    U["Browser<br/>frontend/index.html"] -- "hosted on" --> AMP["AWS Amplify (Gen1)"]
    U -- "login (Hosted UI, PKCE)" --> COG["Amazon Cognito"]
    U -- "POST /chat · GET /history · POST /export<br/>Authorization: ID token" --> APIGW["API Gateway REST<br/>Cognito authorizer + CORS"]
    APIGW -- "Lambda proxy" --> L["Lambda academic-chat-api<br/>layers: openai, fpdf2"]
    L -- "last 6 msgs + prompt (stateless)" --> OAI["Google Gemini<br/>OpenAI-compatible Chat Completions<br/>gemini-flash-lite-latest"]
    L -- "read / write history" --> DDB[("DynamoDB<br/>academic-chat-history")]
    L -- "TXT / PDF + pre-signed URL" --> S3[("S3<br/>exports bucket")]
```

## Project layout

| Path | Purpose | Lab task |
|---|---|---|
| [chatbot.py](chatbot.py) | Console chat with Gemini (key from `GEMINI_API_KEY`) | 1 |
| [backend/lambda_function.py](backend/lambda_function.py) | Lambda: chat, memory, history, TXT/PDF export, Cognito identity | 2–3, 6, 9, 11–14 |
| [layers/openai-2.24.0-layer-python-12.zip](layers/) | Provided `openai` layer (used as the client for Gemini's OpenAI-compatible API) | 4–5 |
| [scripts/build_pdf_layer.sh](scripts/build_pdf_layer.sh) | Builds the `fpdf2` PDF layer for Python 3.12 / x86_64 | 12 |
| [frontend/index.html](frontend/index.html) + [config.js](frontend/config.js) | "Academic Chat" web UI (login, user name, history, downloads) | 8, 10–15 |
| [infra/template.yaml](infra/template.yaml) | CloudFormation for everything (uses **LabRole**, no IAM creation) | 4–15 |
| [scripts/deploy.sh](scripts/deploy.sh) / [destroy.sh](scripts/destroy.sh) | One-command deploy / tear-down | all |
| [events/](events/) | Ready-made Lambda console test events | 3, 6 |
| [tests/test_lambda.py](tests/test_lambda.py) | Offline unit tests (fakes for boto3/Gemini) | – |

## API

| Method & path | Body / query | Returns |
|---|---|---|
| `POST /chat` | `{"user_prompt": "..."}` | `{"response": "...", "history_used": 6}` |
| `GET /history` | – | `{"user": "Stav", "messages": [{"role","content","ts"}]}` |
| `POST /export` | `{"format": "txt" \| "pdf"}` | `{"url": "<pre-signed S3 link, 1h>", "key": "exports/<user>/..."}` |

Errors return `{"error": "..."}` with `400` (missing/invalid input), `401` (not logged in), `404`, `501` (PDF layer missing), `502` (Gemini failure). All responses include CORS headers.

In **guest mode** (`EnableAuth=false`) the browser also sends `user_id` (random UUID saved in `localStorage`). With **auth enabled** the user is the Cognito `sub` from the verified token, so a body `user_id` is ignored and others can't read your history.

### DynamoDB design (Task 9)
Table `academic-chat-history` — partition key `user_id` (S), sort key `ts` (N, epoch µs). Every prompt and answer is stored; for each request the Lambda queries `ScanIndexForward=False, Limit=6`, so Gemini receives only the system prompt + the **6 most recent messages + the new prompt**. Chat Completions is stateless (nothing is stored on Google's side), so the history is managed only in DynamoDB. CloudWatch logs show `history_messages_sent` for verification.

---

## Quick start

### Task 1 – local console chat
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install openai
export GEMINI_API_KEY="..."   # free key: https://aistudio.google.com/apikey
python3 chatbot.py
```

### Option A – automatic deployment (recommended)
1. Start the AWS Academy Learner Lab, open **AWS Details → AWS CLI**, and paste the credentials into `~/.aws/credentials` (they expire with the lab session).
2. Deploy (region `us-east-1`):
   ```bash
   echo 'GEMINI_API_KEY=...' > .env      # git-ignored; or export it in your shell
   ./scripts/deploy.sh                    # full app with Cognito login (Tasks 13–15)
   # ENABLE_AUTH=false ./scripts/deploy.sh   # guest mode (state of Tasks 7–12)
   ```
   The script builds the PDF layer, packages the Lambda code and layers, deploys the stack, redeploys the API stage, writes `frontend/config.js`, and publishes the site to Amplify. It prints the website URL at the end.
3. Open the website → **Log in / Sign up** → create a user (name + email + password, confirm with the emailed code).

Local frontend test: `cd frontend && python3 -m http.server 8000` → http://localhost:8000/ (already registered as a Cognito callback URL).

### Option B – manual console steps (following the lab PDF)
| Task | What to do |
|---|---|
| 2 | Lambda → Create function `open-ai-python-3-12`, runtime **Python 3.12**, role **LabRole**. Paste `backend/lambda_function.py`. Configuration → Env vars: `GEMINI_API_KEY`, `TABLE_NAME`. Timeout → **30 s**. |
| 3 | Test with [events/chat-valid.json](events/chat-valid.json) → fails with `No module named 'openai'` (expected). |
| 4–5 | Layers → Create layer `openai-layer`, upload `layers/openai-2.24.0-layer-python-12.zip`, runtime Python 3.12 → add it to the function. |
| 6 | Re-run the test, plus [chat-missing-prompt.json](events/chat-missing-prompt.json) and [chat-invalid-json.json](events/chat-invalid-json.json) → `400`. With login enabled (`REQUIRE_AUTH=true`), `chat-valid.json` returns `401`; use [chat-logged-in.json](events/chat-logged-in.json), which carries the claims API Gateway would add. |
| 7 | API Gateway → REST API → resources `/chat` (POST), `/history` (GET), `/export` (POST), each **Lambda proxy integration** → *Enable CORS* on each resource → Deploy to stage `prod`. Test with `curl -X POST <url>/chat -d '{"user_prompt":"hi"}'`. |
| 8 | Put the invoke URL in `frontend/config.js` (`auth: null`) and open `index.html`. |
| 9 | DynamoDB → create table (`user_id` String, `ts` Number). Set `TABLE_NAME` env var. |
| 10 | Amplify (Gen1) → *Deploy without Git* → drag-and-drop a zip of the `frontend/` folder. |
| 11 | S3 → create bucket, set `EXPORT_BUCKET` env var (files are kept under `exports/<user_id>/`). |
| 12 | `./scripts/build_pdf_layer.sh` → upload `layers/fpdf2-layer-python-3-12.zip` as layer `fpdf2-layer` and add it. |
| 13 | Cognito → User pool (email sign-in, `name` attribute required) + app client (public, code grant, scopes `openid email profile`, callback = Amplify URL) + domain. API Gateway → Authorizer (Cognito, header `Authorization`) on all non-OPTIONS methods → redeploy. Set `REQUIRE_AUTH=true`. Fill `auth` in `config.js`. |
| 14–15 | Already in the code: `GET /history` runs after login, and the header shows the Cognito `name` claim. |

---

## Verification checklist
- **Memory**: ask `1+1=?`, `2+2=?`, … then "what was my last question?" ✔
- **Context limit**: after more than 3 Q&A pairs the AI no longer remembers the first one; CloudWatch shows `history_messages_sent: 6`.
- **Separate users**: a different browser or user gets an empty history.
- **TXT/PDF**: the buttons download the file; the objects stay in the S3 exports bucket.
- **Private & portable**: log in on another device → same history; someone else opening the URL must log in and sees only their own chat; API calls without a token → `401`.
- **Unit tests**: `python3 -m unittest discover -s tests -v`

## Notes
- Never commit the Gemini key. It lives only in `.env` / your shell env and the Lambda env var (`NoEcho` in CloudFormation).
- **Lab deviation:** the lab asks for OpenAI's Responses API with `store=False`. This project uses a free Google AI Studio Gemini key instead. Gemini's OpenAI-compatible endpoint offers only Chat Completions, which is stateless, so the "history only from DynamoDB" rule still holds.
- The PDF uses the built-in Helvetica font, which only supports Latin-1. Characters outside it (emoji, Hebrew) show up as `?` in the PDF; the TXT export keeps full UTF-8.
- `scripts/destroy.sh` deletes the stack but **keeps** the exports bucket (by design).
