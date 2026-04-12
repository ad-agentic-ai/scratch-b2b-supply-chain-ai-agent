"""
conftest.py — PyTest Session Orchestrator

Boots the full Docker Compose cluster (API Gateway + MCP Tool Server + DB + Whisper)
before any tests run, polls until both microservices are healthy, then tears down
the cluster cleanly after all tests complete.
"""
import os
import subprocess
import time
import httpx
import pytest

# Find the repository root absolute path to pass to Docker
REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

@pytest.fixture(scope="session")
def docker_compose_cluster():
    """
    Session-scoped fixture that boots the Open Mode cluster (Gemma 4 via Ollama)
    and waits for both the API Gateway (port 8000) and MCP Tool Server (port 8002)
    to be healthy before releasing control to individual tests.
    """
    print("\n[pytest] Booting Open Mode Cluster (Gemma 4 + MCP + DB)...")

    # Strictly bind the Open Model environment variable the user requires
    env = os.environ.copy()
    env["MODEL_PROVIDER"] = "ollama"

    # Execute the build and detached boot
    subprocess.run(
        ["docker", "compose", "up", "--build", "-d"],
        cwd=REPO_ROOT,
        env=env,
        check=True
    )

    # Poll both microservices until they are confirmed healthy
    print("[pytest] Waiting for API Gateway (8000) and MCP Tool Server (8002)...")

    api_ready = False
    mcp_ready = False
    max_retries = 40  # 80 seconds total — allows for DB seeding + Ollama first-load

    with httpx.Client(timeout=2.0) as client:
        for _ in range(max_retries):
            if not api_ready:
                try:
                    r = client.get("http://localhost:8000/health")
                    if r.status_code == 200:
                        api_ready = True
                        print("\n[pytest] ✅ API Gateway ready!")
                except httpx.RequestError:
                    pass

            if not mcp_ready:
                try:
                    r = client.get("http://localhost:8002/health")
                    if r.status_code == 200:
                        mcp_ready = True
                        print("\n[pytest] ✅ MCP Tool Layer ready!")
                except httpx.RequestError:
                    pass

            if api_ready and mcp_ready:
                break

            time.sleep(2)
            print(".", end="", flush=True)

    if not (api_ready and mcp_ready):
        fail_msg = f"Cluster failed to boot. API Ready: {api_ready}, MCP Ready: {mcp_ready}"
        print(f"\n[pytest] CRITICAL ERROR: {fail_msg}")

        # Dump logs from BOTH services to surface the real root cause
        api_logs = subprocess.run(
            ["docker", "compose", "logs", "agent-api"],
            cwd=REPO_ROOT, capture_output=True, text=True
        )
        mcp_logs = subprocess.run(
            ["docker", "compose", "logs", "mcp-server"],
            cwd=REPO_ROOT, capture_output=True, text=True
        )
        subprocess.run(["docker", "compose", "down", "-v"], cwd=REPO_ROOT)

        pytest.fail(
            f"{fail_msg}\n\n"
            f"=== AGENT-API LOGS ===\n{api_logs.stdout}\n"
            f"=== MCP-SERVER LOGS ===\n{mcp_logs.stdout}\n"
            f"======================="
        )

    # Extra buffer for Ollama VRAM load and internal Docker network settling
    time.sleep(3)

    # Hand control back to the individual test functions
    yield

    # Clean up the cluster post-tests
    print("\n[pytest] Tearing down the integration cluster...")
    subprocess.run(
        ["docker", "compose", "down", "-v"],
        cwd=REPO_ROOT,
        check=True
    )
    print("[pytest] Docker network purged successfully.")
