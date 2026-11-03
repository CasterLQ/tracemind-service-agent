"""Profile explicitly supplied documents locally and compare two chunking strategies."""

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from retrieval_graph.ingestion.profiling import profile_files
from retrieval_graph.settings import Settings


def main() -> None:
    """Require explicit inputs and avoid overwriting existing reports."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", type=Path, nargs="+")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--chunk-size", type=int, default=1000)
    parser.add_argument("--overlap", type=int, default=150)
    parser.add_argument("--embedding-max-bytes", type=int, default=0)
    parser.add_argument(
        "--include-text",
        action="store_true",
        help="Include private source text in the local report; off by default",
    )
    args = parser.parse_args()
    try:
        options: dict[str, Any] = {
            "_env_file": None,
            "chunk_strategy": "chars",
            "async_ingest_enabled": False,
            "chunk_size": args.chunk_size,
            "chunk_overlap": args.overlap,
            "embedding_max_input_bytes": args.embedding_max_bytes,
        }
        settings = Settings(**options)
        report = profile_files(args.files, settings, include_text=args.include_text)
        body = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        if args.output:
            with args.output.open("x", encoding="utf-8") as output:
                output.write(body)
            sys.stdout.write(
                json.dumps(
                    {
                        "status": "written",
                        "parsed_files": report["summary"]["parsed_files"],
                        "rejected_files": report["summary"]["rejected_files"],
                        "model_calls": 0,
                    }
                )
                + "\n"
            )
        else:
            sys.stdout.write(body)
    except Exception:
        sys.stdout.write(
            '{"status":"failed","code":"PROFILE_FAILED","hint":"Check explicit paths, limits and output file existence; details hidden"}\n'
        )
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
