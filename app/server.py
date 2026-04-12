"""
Server Module (Async Gateway API)

This module acts as the 100% database-agnostic async gateway for the B2B Voice-to-Order agent.
It orchestrates:
1. Audio Transcription via sidecar Whisper microservice.
2. Identity Authentication via proxy Tool calls to the standalone MCP server.
3. LangGraph Execution with dynamic tool-binding and full async/await concurrency.
4. Text-to-Speech synthesis via OpenAI-compatible TTS sidecar (piper voices, fully local).

Connectivity:
- Exposes port 8000 (Gateway)
- Connects to port 8002 (MCP Streamable HTTP)
- Connects to port 8001 (Whisper STT sidecar)
- Connects to port 8003 (TTS sidecar)
"""
import base64
import io
import json
import os
import re
import tempfile
import logging
import asyncio
import traceback
from fastapi import FastAPI, HTTPException, UploadFile, File, Form
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel
from typing import Optional
from openai import OpenAI, AsyncOpenAI

from app.agent.graph import build_graph
from langchain_core.messages import HumanMessage

# Configure Logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI(title="B2B Supply Chain Agent API")

class ChatRequest(BaseModel):
    caller_id: str
    message: str

class ChatResponse(BaseModel):
    caller_id: str
    reply: str
    transcript: Optional[str] = None

# Keep a simple in-memory session store for MVP. In prod, store state in PG.
SESSION_STORE = {}

PROVIDER = os.getenv("MODEL_PROVIDER", "ollama").lower()

# ── Whisper STT client ────────────────────────────────────────────────────────
WHISPER_BASE_URL = os.getenv("WHISPER_BASE_URL", "http://localhost:8001/v1")
WHISPER_MODEL    = os.getenv("WHISPER_MODEL", "base.en")

# Both modes use the OpenAI-compatible transcription API
if PROVIDER == "ollama":
    # Ollama mode: routes to local faster-whisper-server (no data leaves the machine)
    whisper_client = OpenAI(base_url=WHISPER_BASE_URL, api_key="cant-be-empty")
else:
    # Azure mode: routes to Azure AI Speech managed Whisper endpoint
    whisper_client = OpenAI(
        base_url=os.getenv("AZURE_WHISPER_ENDPOINT", WHISPER_BASE_URL),
        api_key=os.getenv("AZURE_WHISPER_KEY", "cant-be-empty"),
    )

# ── TTS client (OpenAI-compatible piper sidecar) ──────────────────────────────
TTS_BASE_URL = os.getenv("TTS_BASE_URL", "http://localhost:8003/v1")
TTS_VOICE    = os.getenv("TTS_VOICE", "alloy")
tts_client   = AsyncOpenAI(base_url=TTS_BASE_URL, api_key="cant-be-empty")

# Strip XML/markdown so the synthesiser reads natural prose
_XML_TAG_RE = re.compile(r"<[^>]+>")
_FENCE_RE   = re.compile(r"```[\s\S]*?```")

def _to_speakable(text: str) -> str:
    text = _FENCE_RE.sub(" order summary generated ", text)
    text = _XML_TAG_RE.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


async def _transcribe(audio_bytes: bytes) -> str:
    """Runs Whisper STT in a thread (OpenAI SDK is synchronous)."""
    def _sync() -> str:
        with tempfile.NamedTemporaryFile(delete=False, suffix=".webm") as tmp:
            tmp.write(audio_bytes)
            tmp_path = tmp.name
        try:
            with open(tmp_path, "rb") as f:
                model_slug = WHISPER_MODEL if PROVIDER == "ollama" \
                    else os.getenv("AZURE_WHISPER_MODEL", "whisper")
                return whisper_client.audio.transcriptions.create(
                    model=model_slug, file=f
                ).text
        finally:
            os.remove(tmp_path)

    return await asyncio.to_thread(_sync)


# ── Endpoints ─────────────────────────────────────────────────────────────────

@app.post("/api/chat", response_model=ChatResponse)
async def chat_endpoint(req: ChatRequest):
    return await process_chat_message(req.caller_id, req.message)


@app.post("/api/voice")
async def voice_endpoint(audio_file: UploadFile = File(...), caller_id: str = Form(...)):
    """
    Streams three SSE events over a single connection — no extra round-trips needed:
      1. {"type": "transcript", "text": "..."}  — emitted immediately after STT
      2. {"type": "reply",      "text": "..."}  — emitted after LangGraph reasoning
      3. {"type": "audio",      "data": "..."}  — base64 MP3, emitted after TTS synthesis
    The frontend shows transcript + reply as text and plays the audio automatically.
    /api/tts remains available for manual replay of individual messages.
    """
    audio_bytes = await audio_file.read()

    async def event_stream():
        # Step 1 — Transcribe audio and surface the text immediately
        try:
            text = await _transcribe(audio_bytes)
        except Exception as e:
            yield f"data: {json.dumps({'type': 'error', 'text': str(e)})}\n\n"
            return

        if not text:
            yield f"data: {json.dumps({'type': 'error', 'text': 'Audio could not be transcribed.'})}\n\n"
            return

        yield f"data: {json.dumps({'type': 'transcript', 'text': text})}\n\n"

        # Step 2 — Run LangGraph reasoning and return the agent reply
        try:
            response = await process_chat_message(caller_id, text)
        except HTTPException as e:
            yield f"data: {json.dumps({'type': 'error', 'text': e.detail})}\n\n"
            return
        except Exception as e:
            yield f"data: {json.dumps({'type': 'error', 'text': str(e)})}\n\n"
            return

        yield f"data: {json.dumps({'type': 'reply', 'text': response.reply})}\n\n"

        # Step 3 — Synthesise TTS in-band so the browser plays without an extra fetch
        try:
            tts_resp = await tts_client.audio.speech.create(
                model="tts-1",
                voice=TTS_VOICE,
                input=_to_speakable(response.reply),
            )
            audio_b64 = base64.b64encode(tts_resp.content).decode()
            yield f"data: {json.dumps({'type': 'audio', 'data': audio_b64})}\n\n"
        except Exception as e:
            # TTS failure is non-fatal — reply text was already delivered
            logger.warning(f"TTS synthesis failed, skipping audio event: {e}")

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/tts")
async def tts_endpoint(req: dict):
    """Synthesise text to MP3 via the local TTS sidecar (piper, OpenAI-compatible)."""
    text = req.get("text", "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="text is required")

    response = await tts_client.audio.speech.create(
        model="tts-1",
        voice=TTS_VOICE,
        input=_to_speakable(text),
    )
    return StreamingResponse(
        io.BytesIO(response.content),
        media_type="audio/mpeg",
        headers={"Content-Disposition": "inline; filename=reply.mp3"},
    )


# ── MCP + LangGraph core ──────────────────────────────────────────────────────

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from langchain_mcp_adapters.tools import load_mcp_tools


async def process_chat_message(caller_id: str, message: str) -> ChatResponse:
    mcp_url = os.getenv("MCP_TOOLS_URL", "http://localhost:8002/mcp/")

    max_retries = 5
    for attempt in range(max_retries):
        try:
            chat_result = None
            pending_http_exc = None

            async with streamable_http_client(mcp_url) as (read_stream, write_stream, _):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    mcp_tools = await load_mcp_tools(session)

                    auth_tool = next((t for t in mcp_tools if t.name == "get_customer_info"), None)
                    if not auth_tool:
                        logger.error(f"Available tools: {[t.name for t in mcp_tools]}")
                        pending_http_exc = HTTPException(
                            status_code=500, detail="Missing Authentication Tool on MCP Server"
                        )
                        break

                    auth_result = await auth_tool.ainvoke({"phone_number": caller_id})
                    logger.info(f"Auth Result: {auth_result}")

                    if isinstance(auth_result, list):
                        auth_text = auth_result[0].get("text", "") if auth_result else ""
                    else:
                        auth_text = str(auth_result)

                    if auth_text == "NOT_FOUND":
                        pending_http_exc = HTTPException(
                            status_code=404, detail="Customer not found by caller ID"
                        )
                        break

                    customer_id_str, company_name = auth_text.split("|")

                    graph = await build_graph(mcp_tools)

                    if caller_id not in SESSION_STORE:
                        logger.info(f"Creating new session for caller_id: {caller_id}")
                        SESSION_STORE[caller_id] = {
                            "messages": [],
                            "customer_id": customer_id_str,
                            "phone_number": caller_id,
                            "cart_skus": [],
                        }

                    state = SESSION_STORE[caller_id]
                    state["messages"].append(HumanMessage(content=message))

                    try:
                        final_state = await graph.ainvoke(state)
                    except Exception as e:
                        logger.error(f"Graph execution failed: {str(e)}")
                        logger.error(traceback.format_exc())
                        pending_http_exc = HTTPException(
                            status_code=500, detail=f"Graph Error: {str(e)}"
                        )
                        break

                    SESSION_STORE[caller_id] = final_state
                    last_message = final_state["messages"][-1]
                    chat_result = ChatResponse(caller_id=caller_id, reply=last_message.content)

            if pending_http_exc:
                raise pending_http_exc
            if chat_result:
                return chat_result

        except HTTPException:
            raise
        except Exception as e:
            if attempt == max_retries - 1:
                logger.error(f"Failed to connect to MCP server after {max_retries} attempts: {str(e)}")
                raise HTTPException(status_code=503, detail=f"MCP Server Unavailable: {str(e)}")
            await asyncio.sleep(2)

    if pending_http_exc:
        raise pending_http_exc


@app.get("/health")
def health_check():
    return {"status": "ok"}

# Mount static files last so it doesn't swallow /api routes
app.mount("/", StaticFiles(directory="app/public", html=True), name="public")
