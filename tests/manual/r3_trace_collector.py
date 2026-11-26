"""Collect bounded content-free OTLP evidence on a dedicated test endpoint."""

import argparse
import gzip
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    class Collector(BaseHTTPRequestHandler):
        def do_POST(self):
            size = int(self.headers.get("Content-Length", "0"))
            if self.path != "/v1/traces" or size > 2 * 1024 * 1024:
                self.send_error(400)
                return
            body = self.rfile.read(size)
            if self.headers.get("Content-Encoding") == "gzip":
                body = gzip.decompress(body)
            request = ExportTraceServiceRequest.FromString(body)
            with args.output.open("a", encoding="utf-8") as output:
                for resource in request.resource_spans:
                    service = next((a.value.string_value for a in resource.resource.attributes if a.key == "service.name"), "")
                    for scope in resource.scope_spans:
                        for span in scope.spans:
                            output.write(json.dumps({"service": service, "name": span.name, "trace_id": span.trace_id.hex(), "span_id": span.span_id.hex(), "parent_span_id": span.parent_span_id.hex(), "status": span.status.code, "attribute_names": [a.key for a in span.attributes]}) + "\n")
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    ThreadingHTTPServer(("0.0.0.0", 18188), Collector).serve_forever()


if __name__ == "__main__":
    main()
