"""
test_integration.py — End-to-End Voice-to-Order Agent Tests

Validates the full request path: Voice UI → API Gateway → MCP Tool Server → LLM (Gemma 4).
Requires the Docker Compose cluster to be running (managed by conftest.py).

Test levels:
  1. Happy Path       — full two-turn conversation producing valid EDI XML output
  2. Unknown Customer — unauthenticated caller returns a clean 404
  3. Part Not Found   — LLM handles missing SKU gracefully (no crash, sensible reply)
"""
import pytest
import httpx

pytestmark = pytest.mark.usefixtures("docker_compose_cluster")

API_URL = "http://localhost:8000/api/chat"
SEEDED_CALLER = "+15551234567"  # Global Manufacturing — seeded in init_db.py


@pytest.mark.asyncio
async def test_agent_chat_simulated_instruction():
    """
    Full two-turn conversation: part lookup → price quote → EDI XML order confirmation.

    Turn 1: Request a 12-inch gasket by natural language.
    Turn 2: Confirm order → agent must output EDI XML block.
    """
    payload_1 = {
        "caller_id": SEEDED_CALLER,
        "message": "I need to order a 12-inch gasket for my warehouse right now."
    }

    # Long timeout: Gemma 4 may be cold-booting into VRAM on first inference
    async with httpx.AsyncClient(timeout=120.0) as client:
        # Turn 1
        response_1 = await client.post(API_URL, json=payload_1)
        assert response_1.status_code == 200, f"Turn 1 failed: {response_1.text}"
        reply_1 = response_1.json()["reply"]
        print(f"\n[Agent T1]: {reply_1}")

        # Turn 2: confirm and request EDI summary
        payload_2 = {
            "caller_id": SEEDED_CALLER,
            "message": "Yes, finalize that order and print my summary."
        }
        response_2 = await client.post(API_URL, json=payload_2)
        assert response_2.status_code == 200, f"Turn 2 failed: {response_2.text}"
        reply_2 = response_2.json()["reply"]
        print(f"\n[Agent T2]: {reply_2}")

    # The agent must have rendered a complete EDI XML block
    assert "<EDI_Order>" in reply_2, f"Missing <EDI_Order> in: {reply_2}"
    assert "<LineItems>" in reply_2, f"Missing <LineItems> in: {reply_2}"
    assert "<OrderTotal>" in reply_2, f"Missing <OrderTotal> in: {reply_2}"


@pytest.mark.asyncio
async def test_agent_handles_unknown_customer():
    """
    A call from a non-seeded phone number must return HTTP 404 (not a 500 crash).
    Validates the MCP identity proxy integration in the API Gateway.
    """
    payload = {
        "caller_id": "+19998887777",  # Not in seed data
        "message": "Who am I?"
    }
    async with httpx.AsyncClient(timeout=10.0) as client:
        response = await client.post(API_URL, json=payload)
        assert response.status_code == 404, \
            f"Expected 404 for unknown customer, got {response.status_code}: {response.text}"
        assert "Customer not found" in response.json()["detail"]


@pytest.mark.asyncio
async def test_agent_fuzzy_part_not_found():
    """
    When the user requests a non-existent part, the agent should respond
    gracefully (200 OK) explaining it couldn't find the SKU.
    Validates Gemma 4's handling of a NOT_FOUND tool response.
    """
    payload = {
        "caller_id": SEEDED_CALLER,
        "message": "I need to order a flux capacitor."  # Not in seed DB
    }
    async with httpx.AsyncClient(timeout=60.0) as client:
        response = await client.post(API_URL, json=payload)
        assert response.status_code == 200, f"Unexpected error: {response.text}"
        reply = response.json()["reply"]
        print(f"\n[Agent Part Not Found]: {reply}")
        assert any(
            word in reply.lower()
            for word in ["not found", "cannot find", "sorry", "clarify", "unable", "sku"]
        ), f"Agent did not handle missing part gracefully: {reply}"
