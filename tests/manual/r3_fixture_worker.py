"""Run the real Linux v2 worker with an explicit local embedding fixture."""

import argparse
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    settings = json.loads(args.config.read_text(encoding="utf-8"))
    for key, value in settings.items():
        if value is not None:
            os.environ[key.upper()] = json.dumps(value) if isinstance(value, (dict, list, bool)) else str(value)
    os.environ["LANGSMITH_TRACING"] = "false"
    os.environ["LANGCHAIN_TRACING_V2"] = "false"
    calls = []

    class EmbeddingFixture(BaseHTTPRequestHandler):
        def do_POST(self):
            size = int(self.headers.get("Content-Length", "0"))
            if self.path != "/v1/embeddings" or size > 2 * 1024 * 1024:
                self.send_error(400)
                return
            payload = json.loads(self.rfile.read(size))
            texts = payload["input"]
            calls.append({"input_count": len(texts), "input_bytes": sum(len(text.encode()) for text in texts)})
            args.report.write_text(json.dumps({"synthetic": True, "calls": calls}), encoding="utf-8")
            if any("R3_SLOW_BUILD" in text for text in texts):
                time.sleep(6)
            result = {"model": "synthetic", "data": [{"index": index, "embedding": [1.0, 0.0, 0.0, 0.0]} for index in range(len(texts))], "usage": {"prompt_tokens": len(texts), "total_tokens": len(texts)}}
            body = json.dumps(result).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 18187), EmbeddingFixture)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    from retrieval_graph.settings import Settings

    Settings.model_config["env_file"] = None
    from retrieval_graph.processing_worker import main as worker_main

    try:
        worker_main()
    finally:
        server.shutdown()


if __name__ == "__main__":
    main()
