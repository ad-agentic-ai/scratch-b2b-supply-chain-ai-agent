# B2B Supply Chain AI Agent

An agentic voice-to-order system for B2B supply chain operations. A caller holds the mic button, speaks their order, and the agent authenticates the customer, resolves part numbers, applies contractual pricing, suggests upsells, and returns an EDI-formatted response — all spoken back via server-side TTS.

| Voice UI | Multi-turn conversation → EDI order |
|:-:|:-:|
| ![Voice Ordering UI](docs/screenshot.png) | ![Live conversation producing EDI output](docs/screenshot2.png) |

## Architecture

### System overview

```mermaid
graph TD
    User((Caller)) -->|Hold-to-speak| UI[Voice UI]
    UI -->|Audio blob| API[FastAPI Gateway :8000]

    subgraph "Speech"
        API -->|POST /v1/audio/transcriptions| STT[STT sidecar :8001]
        API -->|POST /v1/audio/speech| TTS[TTS sidecar :8003]
    end

    subgraph "Reasoning"
        API -->|LangGraph| LLM["Gemma 4 (Ollama or Azure MaaS)"]
    end

    subgraph "MCP Tool Registry :8002"
        API -->|Streamable HTTP| MCP[FastMCP server]
        MCP -->|SQL| DB[(PostgreSQL 18)]
    end

    STT -->|Transcript SSE event| API
    LLM -->|Chain of thought| API
    MCP -->|Tool result| API
    TTS -->|MP3 stream| API
    API -->|Reply SSE event + audio| UI
```

### Services

| Container | Image | Port | Role |
|---|---|---|---|
| `agent-api` | project image | 8000 | FastAPI gateway — orchestrates STT, LLM, MCP, TTS |
| `stt-server` | `fedirz/faster-whisper-server:latest-cpu` | 8001 | OpenAI-compatible Whisper STT |
| `mcp-server` | project image | 8002 | FastMCP tool registry + PostgreSQL business logic |
| `tts-server` | `ghcr.io/matatonic/openedai-speech` | 8003 | OpenAI-compatible piper TTS (CPU, fully local) |
| `db` | `postgres:18-alpine` | 5432 | Seed data: customers, products, upsell companions |

### Voice-to-order data flow

`/api/voice` opens one SSE connection and streams three events — transcript, reply, then audio — with no extra round-trips from the browser.

```mermaid
sequenceDiagram
    participant U as Voice UI
    participant S as FastAPI Gateway
    participant STT as stt-server
    participant M as mcp-server
    participant D as PostgreSQL
    participant L as Gemma 4
    participant TTS as tts-server

    note over U: user holds mic button, then releases
    U->>S: POST /api/voice (audio blob + caller_id)
    activate S

    %% Step 1: transcribe
    S->>STT: POST /v1/audio/transcriptions
    STT-->>S: "I need a 12-inch gasket"
    S-->>U: SSE type=transcript (user bubble)

    %% Step 2: authenticate (server.py, before graph)
    S->>M: MCP get_customer_info(caller_id)
    M->>D: SELECT * FROM customers WHERE phone = ?
    D-->>M: customer row
    M-->>S: "uuid|Global Manufacturing"

    %% Step 3: LangGraph reasoning
    S->>L: graph.ainvoke(state + MCP tools bound)
    L->>M: MCP resolve_logical_part("12-inch gasket")
    M->>D: SELECT sku WHERE logical_name ILIKE ?
    D-->>M: "GASK-12-IND"
    M-->>L: sku
    L->>M: MCP get_b2b_price(customer_id, "GASK-12-IND")
    M->>D: SELECT base_price, apply contract discount
    D-->>M: price row
    M-->>L: "$127.50 (Base: $150.00, Discount: 15%)"
    L->>M: MCP get_upsell_recommendations(["GASK-12-IND"])
    M->>D: SELECT companion products
    D-->>M: companions
    M-->>L: "Consider suggesting: Sealing Compound"
    L-->>S: AIMessage (reply text + EDI XML)
    S-->>U: SSE type=reply (agent bubble)

    %% Step 4: TTS in-band
    S->>TTS: POST /v1/audio/speech (reply text)
    TTS-->>S: MP3 bytes
    S-->>U: SSE type=audio (base64 MP3, auto-plays)
    deactivate S

    %% /api/tts — independent replay path
    note over U: page load, welcome bubble, or reply bubble triggers POST /api/tts
    U->>S: POST /api/tts (text)
    S->>TTS: POST /v1/audio/speech
    TTS-->>S: MP3 bytes
    S-->>U: audio/mpeg, browser plays
```

### MCP tools

| Tool | Purpose |
|---|---|
| `get_customer_info(phone_number)` | Looks up a caller by phone, returns `uuid\|company_name` |
| `resolve_logical_part(logical_name)` | Fuzzy-matches a spoken part name to a canonical SKU |
| `get_b2b_price(customer_id, sku)` | Applies contractual discount to base price |
| `get_upsell_recommendations(cart_skus)` | Returns companion-product suggestions |

The MCP server uses **Streamable HTTP** transport (replaced legacy SSE). The endpoint is `POST /mcp/`.

---

## Model choices

Three inference tasks — STT, LLM reasoning, and TTS — each have a local and a cloud option. The table below explains what runs where, why, and what it costs.

### STT (speech-to-text)

| Mode | Model | Weights on disk | RAM at inference | Where it runs | Why | Approx. cost |
|---|---|---|---|---|---|---|
| Ollama (A) | **Whisper `base.en`** via `faster-whisper-server` | ~145 MB | ~300 MB (CPU) | CPU inside Docker | Zero-latency local transcription; no data leaves the machine; 74 M params — fast enough on CPU for short B2B utterances | Free |
| Azure (B) | **Azure AI Speech — Whisper** managed endpoint | none (cloud) | none (cloud) | Azure region | Removes CPU burden from the host; same OpenAI-compatible API so no code change; scales to zero when idle | AUD $0.54 / audio-hour (Australia Southeast; pay-per-second) |

`base.en` is chosen over `small` or `medium` because B2B part names and order phrases are short and domain-specific — the larger models add latency without meaningful accuracy gain for this vocabulary.

### LLM (reasoning & tool use)

| Mode | Model | Weights on disk | RAM / VRAM at inference | Where it runs | Why | Approx. cost |
|---|---|---|---|---|---|---|
| Ollama (A) | **Gemma 4 27B** (`gemma4` tag, Q4_K_M quant) | ~17 GB | ~20 GB unified memory | Ollama on macOS host, Apple Silicon GPU | Fully offline; Metal GPU gives acceptable throughput; same model family as the cloud path so prompt behaviour is consistent | Free (hardware already owned) |
| Azure (B) | **Gemma 4 27B** via Azure AI MaaS serverless endpoint | none (cloud) | none (cloud) | Azure AI Model Catalog | No GPU provisioning; pay-per-token; endpoint is OpenAI-compatible so `ChatOpenAI` client needs only a `base_url` swap | AUD $0.30 / 1M input tokens, AUD $1.20 / 1M output tokens (Australia Southeast; MaaS serverless — no reserved capacity) |

> **Hardware note:** 20 GB unified memory headroom requires an M2/M3 Pro or Max (36 GB+). On a 16 GB machine, drop to `gemma4:12b` (~8 GB, Q4_K_M) — reduce quality but the tool-calling capability is retained.

Gemma 4 is chosen over GPT-4o or Llama because:
- It supports native tool calling (required for MCP tool dispatch in LangGraph).
- It is available both locally via Ollama **and** as a managed serverless endpoint in Azure AI, so the same model runs in both modes — no behavioural drift between dev and prod.
- The 27B Q4_K_M quantisation fits in Apple Silicon unified memory (M2/M3 Pro, 36 GB+) without significant quality loss.

### TTS (text-to-speech)

| Mode | Model | Weights on disk | RAM at inference | Where it runs | Why | Approx. cost |
|---|---|---|---|---|---|---|
| Both (A + B) | **Piper** voices via `openedai-speech` sidecar | ~50 MB per voice | ~150 MB (CPU) | CPU inside Docker (local) or Container Apps internal ingress (Azure) | Fully offline, no API key, zero marginal cost per synthesis; piper voices start in seconds; `EXTRA_ARGS=--xtts_device none` disables the 2 GB xtts download on first boot | Free |

OpenAI TTS or Azure Neural TTS could be swapped in by pointing `TTS_BASE_URL` at the respective endpoint — the sidecar is OpenAI-compatible so no server code changes are needed. The local piper sidecar is kept as the default because TTS is called on every single response and per-character cloud pricing would add up quickly at scale.

---

## Running locally

### Mode A — Ollama (fully offline)

Runs the entire stack on your machine. Gemma 4 runs via Ollama on the host so Docker can access your Apple Silicon GPU via `host.docker.internal`.

1. Install Ollama and pull the model:
   ```bash
   ollama pull gemma4
   ```
2. Start the cluster (default mode):
   ```bash
   docker compose up --build
   ```
3. Open [http://localhost:8000](http://localhost:8000) and hold the mic button to place an order.

> **Note (Mac):** Ollama must run natively on macOS, not inside Docker — the compose file routes to `host.docker.internal:11434` to reach the Metal GPU. The STT and TTS sidecars run in Docker and are CPU-only.

### Mode B — Azure Managed Gemma 4

Runs DB, MCP server, STT, and TTS locally in Docker; delegates LLM inference to Azure AI Gemma 4 MaaS.

```bash
MODEL_PROVIDER=azure \
AZURE_GEMMA_ENDPOINT="https://..." \
AZURE_GEMMA_KEY="..." \
docker compose up --build
```

### Mode C — uv native + SQLite (zero infrastructure)

Fastest dev loop: the Python microservices run natively via `uv` and use **SQLite** (Python built-in)
instead of PostgreSQL — no database container needed.

Only the lightweight speech sidecars (Whisper STT + Piper TTS) run in Docker,
and even those are optional if you're only testing the MCP tool layer or the `/api/chat` endpoint.

**Step 1 (optional)** — start speech sidecars:
```bash
docker compose -f docker-compose.yml -f docker-compose.mode-c.yml up -d
```

**Step 2** — run the Python services natively (each in its own terminal):
```bash
# Terminal 1 — MCP Tool Server (auto-seeds supply_chain.db on first boot)
uv run uvicorn app.mcp_server:app --host 0.0.0.0 --port 8002

# Terminal 2 — API Gateway
uv run uvicorn app.server:app --host 0.0.0.0 --port 8000
```

The MCP server defaults to `DATABASE_URL=sqlite:///./supply_chain.db` when no `DATABASE_URL`
environment variable is set, so no extra configuration is required.

> **Note (Mac):** Ollama must still run natively on macOS for LLM inference (`ollama pull gemma4`).
> For Azure LLM, set `MODEL_PROVIDER=azure` and the relevant `AZURE_GEMMA_*` variables in your shell before starting Terminal 2.


### Stopping

**Mode A / Mode B** — stop and remove all containers and volumes:
```bash
docker compose down -v
```
> Omit `-v` to keep the PostgreSQL data volume (e.g. if you want to restart without re-seeding).

**Mode C** — stop the native processes and (optionally) the speech sidecars:
```bash
# Ctrl+C in each uvicorn terminal, then:
docker compose -f docker-compose.yml -f docker-compose.mode-c.yml down

# To also delete the local SQLite database:
rm -f supply_chain.db
```

### Environment variables

| Variable | Default | Description |
|---|---|---|
| `MODEL_PROVIDER` | `ollama` | `ollama` or `azure` |
| `OLLAMA_BASE_URL` | `http://host.docker.internal:11434` | Ollama host |
| `OLLAMA_MODEL` | `gemma4` | Model tag |
| `MCP_TOOLS_URL` | `http://localhost:8002/mcp/` | MCP Streamable HTTP endpoint |
| `WHISPER_BASE_URL` | `http://localhost:8001/v1` | STT sidecar base URL |
| `WHISPER_MODEL` | `base.en` | Whisper model slug |
| `TTS_BASE_URL` | `http://localhost:8003/v1` | TTS sidecar base URL |
| `TTS_VOICE` | `alloy` | Piper voice name |
| `DB_PASSWORD` | `YourSecurePassword123!` | PostgreSQL password (override via `.env`) |
| `DEV` | `true` (docker-compose), `false` (docker build) | Set to include/exclude dev dependencies in Docker builds. Docker Compose defaults to dev mode; use `DEV=false` to disable. |

---

## Tests

```bash
uv sync --dev

# Standalone MCP tests only (no Docker required — point at a running mcp-server)
uv run pytest tests/test_mcp_standalone.py -v

# Full integration suite (boots Docker Compose cluster automatically with dev dependencies)
uv run pytest tests/test_integration.py -v

# To disable dev dependencies in Docker (production-like):
DEV=false docker compose up --build -d
```

| File | Scope | What it covers |
|---|---|---|
| `tests/test_mcp_standalone.py` | MCP microservice | Dashboard HTML, customer auth, B2B pricing math, fuzzy SKU resolution, upsell recommendations, unknown-customer / not-found handling |
| `tests/test_integration.py` | Full stack | Two-turn voice-to-EDI conversation via `/api/chat`, unknown-customer 404, graceful missing-SKU handling |

The `conftest.py` `docker_compose_cluster` fixture boots the cluster, polls `/health` on both services until ready, yields to tests, then calls `docker compose down -v`. Pass `DEV=true` to include dev dependencies (pytest, mcp) in the container images.

---

## Deploying to Azure

### Azure architecture

```mermaid
graph TD
    Browser((Browser\nHTTPS))

    subgraph "Azure Resource Group"
        subgraph "Container Apps Environment"
            API["agent-api\n(external ingress :8000)\nFastAPI Gateway\nSystem-Assigned MI"]
            MCP["mcp-server\n(internal ingress :8002)\nMCP Tool Registry\nSystem-Assigned MI"]
            TTS["tts-server\n(internal ingress :8000)\nPiper TTS sidecar\nghcr.io/matatonic/openedai-speech"]
            LOG["Log Analytics\nWorkspace"]
        end

        KV["Key Vault\n(RBAC mode)\n• db-connection-string\n• gemma-api-key\n• whisper-api-key"]
        PG[("PostgreSQL 18\nFlexible Server\n• customers\n• products\n• upsell companions")]
        GEMMA["Azure AI MaaS\nGemma 4\n(serverless endpoint)"]
        STT["Azure AI Speech\nWhisper STT\n(optional)"]
        ACR["Azure Container\nRegistry\nb2b-agent:latest"]
    end

    Browser -->|HTTPS| API
    API -->|Streamable HTTP\ninternal| MCP
    API -->|POST /v1/audio/speech\ninternal| TTS
    API -->|POST /v1/audio/transcriptions\nexternal| STT
    API -->|chat completions\nexternal| GEMMA
    MCP -->|SQL\ninternal VNet| PG

    API -->|KV secret ref\nManaged Identity| KV
    MCP -->|KV secret ref\nManaged Identity| KV
    KV -.->|db-connection-string| MCP
    KV -.->|gemma-api-key\nwhisper-api-key| API

    ACR -->|image pull| API
    ACR -->|image pull| MCP

    API --- LOG
    MCP --- LOG
    TTS --- LOG
```

> **RBAC assignments (main.bicep):** `agent-api` MI and `mcp-server` MI both receive the `Key Vault Secrets User` built-in role. `tts-server` carries no secrets and is excluded.

The `infra/` folder contains Bicep modules that provision the full production stack:

| Module | Provisions |
|---|---|
| `acr.bicep` | Azure Container Registry (Standard SKU); stores `b2b-agent` image for Container Apps to pull |
| `postgres.bicep` | PostgreSQL 18 Flexible Server; local-admin + Entra auth enabled |
| `gemma.bicep` | Gemma 4 serverless endpoint via Azure AI MaaS (pay-per-token, no GPU) |
| `speech.bicep` | Azure AI Speech (Cognitive Services) resource for Whisper STT; API key retrieved via `listKeys()` |
| `keyvault.bicep` | Key Vault (RBAC mode); writes `db-connection-string`, `gemma-api-key`, and optionally `whisper-api-key` at deploy time |
| `containerapp.bicep` | Log Analytics + Container Apps environment; `agent-api` (external), `mcp-server` (internal), `tts-server` (internal) |
| `roleassignment.bicep` | Generic helper that assigns a built-in RBAC role to a principal |
| `main.bicep` | Root orchestrator — provisions ACR first, then all other modules; assigns "Key Vault Secrets User" to `agent-api` and `mcp-server` MIs |

### Container Apps

| App | Ingress | Image | Role |
|---|---|---|---|
| `agent-api` | External (HTTPS) | your ACR image | FastAPI gateway |
| `mcp-server` | Internal | your ACR image | MCP Tool Registry + DB |
| `tts-server` | Internal | `ghcr.io/matatonic/openedai-speech` | Piper TTS, no secrets needed |

`agent-api` and `mcp-server` are built from the same repo image. `tts-server` uses the public `openedai-speech` image directly — no build step needed.

### Security posture

- `dbPassword` is the only secret passed at deploy time; all other secrets derived from provisioned resources via `listKeys()`
- Secrets stored exclusively in Key Vault, fetched at runtime via Managed Identity
- Container Apps access KV using System-Assigned Managed Identities (RBAC "Key Vault Secrets User" role)
- `PYTHONPATH` baked into container image, not set in Bicep

### Deploying

1. **Create a resource group** (default prefix: `b2bagent`, Australia Southeast region):
   ```bash
   az group create \
     --name b2bagent-rg \
     --location australiasoutheast
   ```

2. **Deploy the Bicep template** to provision ACR and all supporting infrastructure:
   ```bash
   az deployment group create \
     --resource-group b2bagent-rg \
     --template-file infra/main.bicep \
     --parameters \
         dbPassword="<pg-password>"
   ```
   
   To use a custom prefix or region:
   ```bash
   az deployment group create \
     --resource-group b2bagent-rg \
     --template-file infra/main.bicep \
     --parameters \
         prefix="<custom-prefix>" \
         location="<azure-region>" \
         dbPassword="<pg-password>"
   ```

3. **Build and push the agent image to ACR** (after first deployment):
   ```bash
   # Get ACR login server from deployment outputs
   ACR_LOGIN=$(az deployment group show \
     --resource-group b2bagent-rg \
     --name main \
     --query properties.outputs.acrLoginServer.value \
     --output tsv)
   
   # Build and push image (requires Docker running locally)
   az acr build \
     --registry "${ACR_LOGIN%%.*}" \
     --image b2bagent-api:latest \
     .
   ```

4. **Re-deploy with the new ACR image** (optional; if using custom image):
   ```bash
   ACR_LOGIN=$(az deployment group show \
     --resource-group b2bagent-rg \
     --name main \
     --query properties.outputs.acrLoginServer.value \
     --output tsv)
   
   az deployment group create \
     --resource-group b2bagent-rg \
     --template-file infra/main.bicep \
     --parameters \
         dbPassword="<pg-password>" \
         agentImage="${ACR_LOGIN}/b2bagent-api:latest"
   ```

### Undeploying from Azure

**Delete everything** — removes all Azure resources in the resource group (Container Apps, PostgreSQL,
ACR, Key Vault, Gemma endpoint, Log Analytics):
```bash
az group delete \
  --name b2bagent-rg \
  --yes --no-wait
```
> `--no-wait` returns immediately; deletion runs asynchronously in Azure (typically 5–10 minutes).

**Selective teardown** — stop billing for the most expensive resources while keeping the RG:
```bash
# Stop Container Apps revisions (eliminates vCPU/memory charges; images remain in ACR)
az containerapp revision list \
  --name agent-api \
  --resource-group b2bagent-rg \
  --query "[].name" -o tsv | \
  xargs -I {} az containerapp revision deactivate \
    --name agent-api --resource-group b2bagent-rg --revision {}

# Scale PostgreSQL to Burstable B1ms to minimise compute cost
az postgres flexible-server update \
  --resource-group b2bagent-rg \
  --name "<postgres-server-name>" \
  --sku-name Standard_B1ms

# Delete the Gemma MaaS endpoint to stop token billing
az ml online-endpoint delete \
  --resource-group b2bagent-rg \
  --workspace-name "<ai-hub-name>" \
  --name "<gemma-endpoint-name>" \
  --yes
```

### All `main.bicep` parameters

| Parameter | Required | Default | Description |
|---|---|---|---|
| `dbPassword` | Yes | — | PostgreSQL local-admin password |
| `azureWhisperModel` | No | `whisper` | Model slug on the Azure AI Speech managed endpoint |
| `ttsVoice` | No | `alloy` | Piper voice passed to `tts-server` |
| `agentImage` | No | auto-computed from ACR | Full image URI; if empty, defaults to `<acrLoginServer>/b2bagent-api:latest` |
| `prefix` | No | `b2bagent` | Resource name prefix (max 10 chars) |
| `location` | No | resource group location | Azure region |

### Deployment outputs

```bash
az deployment group show \
  --resource-group <your-rg> \
  --name main \
  --query properties.outputs \
  --output json
```

| Output | Description |
|---|---|
| `appUrl` | Public HTTPS URL of `agent-api` |
| `agentImage` | Container image used (confirms what was deployed) |
| `acrLoginServer` | Azure Container Registry login server (for `az acr build` and image pulls) |
| `acrName` | Azure Container Registry name |
| `azureGemmaEndpoint` | Gemma 4 MaaS inference endpoint |
| `azureWhisperEndpoint` | Azure AI Speech STT endpoint |
| `mcpToolsUrl` | Internal `mcp-server` Streamable HTTP URL |
| `ttsBaseUrl` | Internal `tts-server` OpenAI-compatible base URL |
| `azureWhisperModel` | Whisper model slug |
| `ttsVoice` | Piper voice name |
| `postgresHost` | PostgreSQL Flexible Server FQDN |
| `keyVaultUri` | Key Vault URI |
| `keyVaultName` | Key Vault name |

All five secrets (`db-connection-string`, `gemma-api-key`, `gemma-endpoint`, `whisper-api-key`, `whisper-endpoint`) are written to Key Vault during deployment. No post-deploy secret management is required.

### Azure sample costs

Estimated monthly costs for 5-minute multi-turn conversations in Azure Australia Southeast (Melbourne) region. Assumes 20 back-to-back interactions per call (~5,000 input tokens + ~2,500 output tokens total per conversation). All costs in **AUD**.

| Calls / day | Calls / month | STT | Gemma 4 LLM | Container Apps | PostgreSQL | Monthly total |
|---|---|---|---|---|---|---|
| 10 | 300 | $14 | $1 | $90 | $36 | **$141** |
| 50 | 1,500 | $68 | $7 | $90 | $51 | **$216** |
| 100 | 3,000 | $135 | $14 | $105 | $53 | **$307** |
| 500 | 15,000 | $675 | $68 | $150 | $82 | **$975** |
| 1,000 | 30,000 | $1,350 | $135 | $225 | $120 | **$1,830** |

> **Calculation notes (Australia Southeast / Melbourne region):**

**STT (Azure AI Speech Whisper):**
- Rate: AUD $0.54 per audio-hour (Australia Southeast premium)
- Per call: AUD $0.045 per 5-minute conversation (~AUD $13.50/300 calls)

**Gemma 4 MaaS LLM:**
- Rate: AUD $0.30 / 1M input tokens + AUD $1.20 / 1M output tokens
- Per call: ~5,000 input + 2,500 output tokens = AUD $0.0045/call (~AUD $1.35/300 calls @ 10/day tier)

**Container Apps (2 replicas):**

| Calls / day | Tier | Config | Memory | vCPU cost/mo | Memory cost/mo | Total/mo |
|---|---|---|---|---|---|---|
| 10 | Light | 0.5 vCPU, 1 GB × 2 | 2 GB total | $36 | $27 | **$90** |
| 50 | Light | 0.5 vCPU, 1 GB × 2 | 2 GB total | $36 | $27 | **$90** |
| 100 | Standard | 1.0 vCPU, 2 GB × 2 | 4 GB total | $54 | $51 | **$105** |
| 500 | Standard | 1.0 vCPU, 2 GB × 2 | 4 GB total | $54 | $51 | **$150** |
| 1,000 | Standard | 1.0 vCPU, 2 GB × 2 | 4 GB total | $54 | $51 | **$225** |

*Australia Southeast rates: ~AUD $0.036/vCPU-hour, ~AUD $0.018/GB-hour (730 hours/month assumed; higher tiers add autoscaling premium for sustained call volume)*

**PostgreSQL Flexible Server (Australia Southeast):**

| Calls / day | Compute tier | Monthly compute | Storage | Storage cost | Total/mo |
|---|---|---|---|---|---|
| 10 | B1ms (1 vCPU, 2 GB) | AUD $27 | 50 GB | AUD $9 | **$36** |
| 50 | B2s (2 vCPU, 4 GB) | AUD $40 | 60 GB | AUD $11 | **$51** |
| 100 | B2s (2 vCPU, 4 GB) | AUD $40 | 70 GB | AUD $13 | **$53** |
| 500 | B2ms (2 vCPU, 8 GB) | AUD $68 | 80 GB | AUD $14 | **$82** |
| 1,000 | B2ms (2 vCPU, 8 GB) | AUD $68 | 100 GB | AUD $18 | **$120** |

*Storage: AUD $0.18/GB/month. Compute tiers chosen to handle connection pooling and query load at given call volumes.*

> **TTS is free** (local Piper sidecar in Container Apps, no per-synthesis cost)  
> **Infrastructure costs** (backups, egress, Log Analytics workspace) not included
