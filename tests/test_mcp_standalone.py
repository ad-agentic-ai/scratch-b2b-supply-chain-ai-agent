"""
test_mcp_standalone.py — MCP Tool Server Isolation Tests

Directly connects to the MCP microservice over Streamable HTTP (bypassing the API Gateway)
to verify that all B2B business logic tools are correctly registered and operational.

Test levels:
  1. Dashboard Health   — HTML tool registry UI is served
  2. Identity + Pricing — customer auth proxy and contractual discount math
  3. Resolution + Upsell — fuzzy SKU matching and gap analysis recommendations
"""
import pytest
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

MCP_BASE_URL = "http://localhost:8002"
MCP_URL      = f"{MCP_BASE_URL}/mcp/"


@pytest.mark.asyncio
async def test_mcp_dashboard_health():
    """Verifies that the HTML Tool Registry Dashboard is reachable and rendering cards."""
    async with httpx.AsyncClient(timeout=10.0) as client:
        response = await client.get(f"{MCP_BASE_URL}/")
        assert response.status_code == 200, f"Dashboard not reachable: {response.status_code}"
        assert "B2B MCP Tool Registry" in response.text
        assert "tool-card" in response.text


@pytest.mark.asyncio
async def test_mcp_identity_and_pricing():
    """
    Directly verifies identity resolution and contractual B2B pricing math.

    Seed: Global Manufacturing (+15551234567) has a 15% discount.
    Expected price for GASK-12-IND ($150 base): $127.50
    """
    async with streamable_http_client(MCP_URL) as (read_stream, write_stream, _):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()

            # 1. Resolve customer by phone → expect "UUID|CompanyName"
            auth_result = await session.call_tool("get_customer_info", {"phone_number": "+15551234567"})
            auth_text = auth_result.content[0].text
            assert "|" in auth_text, f"Unexpected auth format: {auth_text}"
            customer_id, company = auth_text.split("|", 1)
            assert "Global Manufacturing" in company

            # 2. Verify contractual discount: $150 * 0.85 = $127.50
            price_result = await session.call_tool("get_b2b_price", {
                "customer_id": customer_id,
                "sku": "GASK-12-IND"
            })
            price_text = price_result.content[0].text
            assert "$127.50" in price_text, f"Unexpected price: {price_text}"
            assert "Discount: 15%" in price_text


@pytest.mark.asyncio
async def test_mcp_resolution_and_upsell():
    """
    Directly verifies fuzzy SKU resolution and companion product gap analysis.

    Seed: '12-inch gasket' → GASK-12-IND, companion → Sealing Compound
    """
    async with streamable_http_client(MCP_URL) as (read_stream, write_stream, _):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()

            # 1. Fuzzy name → SKU
            res_result = await session.call_tool("resolve_logical_part", {"logical_name": "12-inch gasket"})
            sku = res_result.content[0].text
            assert sku == "GASK-12-IND", f"Unexpected SKU: {sku}"

            # 2. Gap analysis → companion upsell
            upsell_result = await session.call_tool("get_upsell_recommendations", {
                "current_cart_skus": [sku]
            })
            upsell_text = upsell_result.content[0].text
            assert "Consider suggesting: Sealing Compound" in upsell_text, \
                f"Unexpected upsell response: {upsell_text}"


@pytest.mark.asyncio
async def test_mcp_unknown_customer():
    """Verifies that an unregistered phone number returns NOT_FOUND — not a server crash."""
    async with streamable_http_client(MCP_URL) as (read_stream, write_stream, _):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            result = await session.call_tool("get_customer_info", {"phone_number": "+19998887777"})
            assert result.content[0].text == "NOT_FOUND"


@pytest.mark.asyncio
async def test_mcp_part_not_found():
    """Verifies that an unresolvable part name returns NOT_FOUND — not a server crash."""
    async with streamable_http_client(MCP_URL) as (read_stream, write_stream, _):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            result = await session.call_tool("resolve_logical_part", {"logical_name": "flux capacitor"})
            assert result.content[0].text == "NOT_FOUND"
