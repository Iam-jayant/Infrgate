"""
Locust load testing script for InfrGate.
Simulates realistic inference traffic to test routing, failover, and metrics.
"""

import os

from locust import HttpUser, between, task

# Create a tenant and key through the admin API, then export it before running.
# The tenant's RPM limit applies, so raise it or expect 429s.
API_KEY = os.environ["INFRGATE_API_KEY"]
MODEL = os.environ.get("INFRGATE_MODEL", "infrgate/fast")

class InferenceUser(HttpUser):
    wait_time = between(0.1, 1.0)
    
    def on_start(self):
        """Setup headers for all requests"""
        self.headers = {
            "Authorization": f"Bearer {API_KEY}",
            "Content-Type": "application/json"
        }
        
    @task(3)
    def simple_chat_completion(self):
        """Simulate a simple non-streaming chat completion request"""
        payload = {
            "model": MODEL,
            "messages": [
                {"role": "user", "content": "Hello, what time is it?"}
            ],
            "stream": False
        }
        
        with self.client.post("/v1/chat/completions", headers=self.headers, json=payload, catch_response=True) as response:
            if response.status_code == 200:
                response.success()
            else:
                response.failure(f"Failed with status: {response.status_code}")

    @task(1)
    def streaming_chat_completion(self):
        """Simulate a streaming chat completion request"""
        payload = {
            "model": MODEL,
            "messages": [
                {"role": "user", "content": "Write a short poem about the sea."}
            ],
            "stream": True
        }
        
        # Note: Locust doesn't natively parse SSE, but it will read the stream
        with self.client.post("/v1/chat/completions", headers=self.headers, json=payload, stream=True, catch_response=True) as response:
            if response.status_code == 200:
                # Read chunks
                for line in response.iter_lines():
                    if line:
                        pass
                response.success()
            else:
                response.failure(f"Streaming failed with status: {response.status_code}")
