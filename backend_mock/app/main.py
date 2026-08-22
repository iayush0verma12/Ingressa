"""
Stand-in for a real backend (e.g. an inventory or order service). Injects
realistic latency jitter and an occasional failure so the gateway's
retry + circuit-breaker logic has something real to react to during load
testing -- without this, those code paths would never actually execute.
"""
import asyncio
import random

from fastapi import FastAPI, Response

app = FastAPI(title="Mock Inventory Backend")

ITEMS = {str(i): {"id": str(i), "name": f"item-{i}", "stock": random.randint(0, 500)} for i in range(1, 1001)}

FAILURE_RATE = 0.03       # 3% of requests fail -> exercises retry logic
MIN_LATENCY_MS, MAX_LATENCY_MS = 5, 40


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/items/{item_id}")
async def get_item(item_id: str, response: Response):
    await asyncio.sleep(random.uniform(MIN_LATENCY_MS, MAX_LATENCY_MS) / 1000)

    if random.random() < FAILURE_RATE:
        response.status_code = 500
        return {"error": "transient backend failure"}

    item = ITEMS.get(item_id)
    if item is None:
        response.status_code = 404
        return {"error": "not found"}
    return item
