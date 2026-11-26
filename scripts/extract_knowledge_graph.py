"""Extract private MySQL graph candidates from an authorized sealed knowledge version."""

import argparse
import asyncio
import json
import sys
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from retrieval_graph.contracts.knowledge_graph import Extraction, GraphProfile
from retrieval_graph.errors import AppError
from retrieval_graph.offline.graph_extraction import ExtractionBudget, GraphExtractor
from retrieval_graph.providers.compatible import CompatibleProvider
from retrieval_graph.settings import Settings
from retrieval_graph.storage.graph_extractions import GraphExtractionStore
from retrieval_graph.storage.sql import MetadataStore


def checkpoint(path, value):
    """Atomically retain a run-local report containing authorized private source evidence."""
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    temporary.replace(path)


async def extract(
    settings,
    *,
    actor,
    kb,
    version,
    output,
    chunk_ids=None,
    maximum_units=8,
    maximum_http=24,
    seconds=900,
    corpus_kind="unspecified",
    prompt_version="manual-extract-v3",
    output_tokens=2048,
    normalization="exact-whitespace-v1",
):
    """Use normal source authorization and durable units with a bounded standalone operator run."""
    if (
        not 1 <= maximum_units <= 256
        or not 1 <= maximum_http <= 768
        or not 1 <= seconds <= 3600
    ):
        raise ValueError("Invalid extraction run limits")
    profile = GraphProfile(
        model=settings.chat_model,
        endpoint_hash=sha256(settings.chat_base_url.encode()).hexdigest(),
        chat_thinking=settings.chat_thinking,
        json_mode=settings.chat_json_mode,
        corpus_kind=corpus_kind,
        scope_confirmed=True,
        prompt_version=prompt_version,
        output_tokens=output_tokens,
        normalization=normalization,
    )
    output = output.resolve()
    if not output.is_relative_to(Path.cwd().resolve() / "private-evidence"):
        raise ValueError("Store private output in private-evidence")
    output.mkdir(parents=True, exist_ok=False)
    started = perf_counter()
    metadata, provider = MetadataStore(settings), CompatibleProvider(settings)
    store = GraphExtractionStore(metadata)
    budget = ExtractionBudget(maximum_http=maximum_http, seconds=seconds)
    service = GraphExtractor(store, provider, settings, budget)
    report = {
        "status": "running",
        "knowledge_base_id": kb,
        "version_id": version,
        "actor": actor,
        "profile": profile.model_dump(),
        "limits": {"units": maximum_units, "http": maximum_http, "seconds": seconds},
        "source_scope": "operator confirmed existing source tags",
        "human_semantic_review": None,
        "results": [],
        "cost_amount": None,
    }
    checkpoint(output / "receipt.json", report)
    try:
        async with asyncio.timeout(seconds):
            available = await store.chunks(actor, kb, version)
            selected = list(dict.fromkeys(chunk_ids)) if chunk_ids else available
            if not set(selected) <= set(available):
                raise AppError("NOT_FOUND", "指定分块不属于当前版本。", 404)
            report.update(
                total_version_chunks=len(available),
                selected_chunks=len(selected),
                attempted_chunks=min(maximum_units, len(selected)),
            )
            for chunk_id in selected[:maximum_units]:
                record = {"chunk_id": chunk_id, "status": "pending", "unit_id": None}
                report["results"].append(record)
                checkpoint(output / "receipt.json", report)
                try:
                    unit = await store.prepare(actor, kb, version, chunk_id, profile)
                    record["unit_id"] = unit["unit_id"]
                    unit = await service.run(actor, unit["unit_id"])
                    record.update(status=unit["status"], unit=unit)
                except asyncio.CancelledError:
                    record.update(status="interrupted", error_code="GRAPH_CANCELLED")
                    raise
                except Exception as exc:
                    record.update(
                        status="failed",
                        error_code=exc.code
                        if isinstance(exc, AppError)
                        else type(exc).__name__,
                    )
                    if record["unit_id"] is not None:
                        try:
                            record["unit"] = await store.detail(
                                actor, record["unit_id"]
                            )
                        except AppError:
                            pass
                finally:
                    checkpoint(output / "receipt.json", report)
                if record.get("error_code") in {
                    "GRAPH_HTTP_LIMIT",
                    "GRAPH_TIME_LIMIT",
                    "TASK_AUTHORIZATION_REVOKED",
                    "NOT_FOUND",
                    "GRAPH_SOURCE_CHANGED",
                    "MANIFEST_INVALID",
                }:
                    break
            report["status"] = (
                "completed"
                if len(report["results"]) == len(selected)
                and all(r["status"] == "completed" for r in report["results"])
                else "partial"
            )
    except asyncio.CancelledError:
        report.update(status="partial", error_code="GRAPH_CANCELLED")
        raise
    except TimeoutError:
        report.update(status="partial", error_code="GRAPH_TIME_LIMIT")
    except Exception as exc:
        report.update(
            status="partial",
            error_code=exc.code if isinstance(exc, AppError) else type(exc).__name__,
        )
    finally:
        report.update(
            actual_http=budget.calls, elapsed_seconds=round(perf_counter() - started, 3)
        )
        checkpoint(output / "receipt.json", report)
        await provider.close()
        await metadata.close()
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--schema",
        action="store_true",
        help="Print the typed extraction schema without contacting services",
    )
    parser.add_argument("--live", action="store_true")
    parser.add_argument(
        "--confirm-scope",
        action="store_true",
        help="Confirm the existing source model/version tags have been checked",
    )
    parser.add_argument("--actor")
    parser.add_argument("--knowledge-base")
    parser.add_argument("--version")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--chunk-id", action="append")
    parser.add_argument("--max-units", type=int, default=8)
    parser.add_argument("--max-http", type=int, default=24)
    parser.add_argument("--seconds", type=int, default=900)
    parser.add_argument(
        "--prompt-version",
        choices=(
            "manual-extract-v2",
            "manual-extract-v3",
            "manual-extract-v6",
            "manual-extract-v7",
            "manual-extract-v8",
            "manual-extract-v9",
            "manual-extract-v10",
            "manual-extract-v11",
            "manual-extract-v12",
            "manual-extract-v13",
            "manual-extract-v14",
        ),
        default="manual-extract-v3",
    )
    parser.add_argument("--output-tokens", type=int, default=2048)
    parser.add_argument(
        "--normalization",
        choices=("exact-whitespace-v1", "reviewed-mmu-v1", "reviewed-mmu-v2"),
        default="exact-whitespace-v1",
    )
    parser.add_argument(
        "--corpus-kind",
        choices=("synthetic", "technical_manual", "unspecified"),
        default="unspecified",
    )
    args = parser.parse_args()
    if args.schema:
        print(json.dumps(Extraction.model_json_schema(), ensure_ascii=False, indent=2))
        return
    if not all(
        (
            args.live,
            args.confirm_scope,
            args.actor,
            args.knowledge_base,
            args.version,
            args.output,
        )
    ):
        parser.error(
            "Live extraction needs --live --confirm-scope --actor --knowledge-base --version --output"
        )
    try:
        with asyncio.Runner(
            loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None
        ) as runner:
            report = runner.run(
                extract(
                    Settings(),
                    actor=args.actor,
                    kb=args.knowledge_base,
                    version=args.version,
                    output=args.output,
                    chunk_ids=args.chunk_id,
                    maximum_units=args.max_units,
                    maximum_http=args.max_http,
                    seconds=args.seconds,
                    corpus_kind=args.corpus_kind,
                    prompt_version=args.prompt_version,
                    output_tokens=args.output_tokens,
                    normalization=args.normalization,
                )
            )
    except Exception as exc:
        parser.exit(
            1,
            "Graph extraction failed: "
            + (exc.code if isinstance(exc, AppError) else type(exc).__name__)
            + "\n",
        )
    print(
        json.dumps(
            {
                key: report.get(key)
                for key in ("status", "actual_http", "elapsed_seconds", "error_code")
            }
        )
    )
    if report["status"] != "completed":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
