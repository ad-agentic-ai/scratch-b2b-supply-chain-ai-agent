"""
LangGraph Ordnance Module (Dynamic MCP Client)

Constructs the conversational state machine (Agentic Reasoning Graph). 
This module is entirely dynamic; it does not contain static tools. Instead, it acts as an 
MCP Client that binds tools fetched at runtime over SSE from the remote tool cluster.

Logic:
- LLM: Gemma 4 (Local or Azure Managed).
- Tooling: Latent tool-binding via 'langchain_mcp_adapters'.
- Output: Strict B2B EDI XML generation inside markdown wrappers.
"""
import json
import os
from typing import Annotated, TypedDict, List
from langgraph.graph import StateGraph, START, END
from langgraph.graph.message import add_messages
from langchain_core.messages import BaseMessage, SystemMessage, HumanMessage, AIMessage, ToolMessage
from langchain_openai import ChatOpenAI
from langchain_ollama import ChatOllama



# Initialize the model dynamically based on environment
PROVIDER = os.getenv("MODEL_PROVIDER", "ollama").lower()
OLLAMA_URL = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "gemma4")

if PROVIDER == "ollama":
    # The local model supports MCP/Tool calling natively
    llm = ChatOllama(model=OLLAMA_MODEL, base_url=OLLAMA_URL, temperature=0)
else:
    # Azure Managed Service for Open Models (Gemma 4 MaaS)
    # Uses the standard OpenAI-compatible API but points to the Azure Model Catalog endpoint
    llm = ChatOpenAI(
        model="gemma4", 
        base_url=os.getenv("AZURE_GEMMA_ENDPOINT"), 
        api_key=os.getenv("AZURE_GEMMA_KEY"),
        temperature=0
    )



class OrderState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]
    customer_id: str
    phone_number: str
    cart_skus: list[str]

async def build_graph(mcp_tools: list):
    llm_with_tools = llm.bind_tools(mcp_tools)
    tool_map = {t.name: t for t in mcp_tools}

    def chatbot_node(state: OrderState):
        """The main language model node that reasons and calls tools."""
        # Build System message dynamically with current cart state
        cart_str = ", ".join(state["cart_skus"]) if state["cart_skus"] else "Empty"
        system_prompt = f"""You are a helpful B2B supply chain agent.
Your goal is to help the customer place an order.
Current Cart SKUs: {cart_str}
Customer ID: {state['customer_id']}

Follow these steps:
1. When they ask for a part, use `resolve_logical_part` to find the SKU.
2. If you find a SKU, fetch its price using `get_b2b_price` and add it to the cart implicitly by telling the user you added it.
3. ONCE a part is added to the cart, PROACTIVELY check for upselling using `get_upsell_recommendations` and suggest the companion parts to the user in a natural, helpful way.
4. If they confirm the order, output a final XML summary block inside ```xml ... ``` tags and say goodbye.
You MUST output the XML exactly according to this precise structure, stripping strings down to strict `xs:decimal` and `xs:integer` data, and mathematically calculating the `OrderTotal`:
```xml
<EDI_Order>
  <LineItems>
    <Item>
      <PartNumber>extracted SKU here</PartNumber>
      <Quantity>integer quantity here</Quantity>
      <PricePerEA>decimal float price here</PricePerEA>
    </Item>
    <!-- Repeat <Item> for each product in the cart -->
  </LineItems>
  <OrderTotal>total mathematical sum decimal here</OrderTotal>
</EDI_Order>
```
"""
        msgs = [SystemMessage(content=system_prompt)] + state["messages"]
        response = llm_with_tools.invoke(msgs)
        return {"messages": [response]}


    async def tool_node(state: OrderState):
        """Executes the external MCP tool calls automatically."""
        messages = state["messages"]
        last_message = messages[-1]
        
        tool_msgs = []
        new_cart_skus = list(state["cart_skus"])
        
        for tool_call in last_message.tool_calls:
            tool_name = tool_call["name"]
            tool_args = tool_call["args"]
            
            tool = tool_map.get(tool_name)
            if tool:
                raw = await tool.ainvoke(tool_args)
                # langchain_mcp_adapters returns a list of content dicts; extract plain text
                if isinstance(raw, list):
                    result = raw[0].get("text", str(raw)) if raw else ""
                else:
                    result = str(raw)
            else:
                result = "Unknown tool"

            # Safely hook the database integration lookup to populate the internal LangGraph state cart
            if tool_name == "resolve_logical_part" and result != "NOT_FOUND" and result not in new_cart_skus:
                new_cart_skus.append(result)

            tool_msgs.append(ToolMessage(content=result, tool_call_id=tool_call["id"]))
            
        return {"messages": tool_msgs, "cart_skus": new_cart_skus}


    def should_continue(state: OrderState):
        """Determine if we need to call tools or if we are done reasoning."""
        messages = state["messages"]
        last_message = messages[-1]
        if last_message.tool_calls:
            return "tools"
        return END

    workflow = StateGraph(OrderState)
    
    workflow.add_node("agent", chatbot_node)
    workflow.add_node("tools", tool_node)
    
    workflow.add_edge(START, "agent")
    workflow.add_conditional_edges("agent", should_continue, ["tools", END])
    workflow.add_edge("tools", "agent")
    
    app = workflow.compile()
    return app
