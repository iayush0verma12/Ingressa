"""
Load test for the APIVolt gateway.

Run against the nginx-fronted, horizontally-scaled stack (port 8080), not
against a single gateway replica directly -- the whole point is to measure
the system you'd actually claim on a resume: N replicas + LB + shared Redis
rate-limit state, under concurrent load.

    pip install locust
    docker compose up --build --scale gateway=3
    locust -f load_test/locustfile.py --host http://localhost:8080

Then open http://localhost:8089, set your user count / spawn rate, and
run it for a sustained period (5-10 min is enough for believable numbers;
run longer if you want a bigger "total requests served" headline figure).
After the run, screenshot the charts and pull the RPS / p50 / p95 / p99
numbers from the Locust UI into the README benchmarks table.
"""
import random
from locust import HttpUser, task, between


class GatewayUser(HttpUser):
    wait_time = between(0.01, 0.2)  # aggressive-ish, but not a pure hammer

    # Simulate many distinct clients so the rate limiter's per-key
    # behavior (not just raw throughput) gets exercised realistically --
    # a single API key hammering forever just measures one bucket.
    def on_start(self):
        self.api_key = f"client-{random.randint(1, 500)}"

    @task(6)
    def get_item(self):
        item_id = random.randint(1, 1000)
        self.client.get(
            f"/proxy/inventory/items/{item_id}",
            headers={"X-API-Key": self.api_key},
            name="/proxy/inventory/items/[id]",
        )

    @task(1)
    def get_missing_item(self):
        # occasionally miss the cache / hit a 404 path, like real traffic
        self.client.get(
            "/proxy/inventory/items/999999",
            headers={"X-API-Key": self.api_key},
            name="/proxy/inventory/items/[missing]",
        )
