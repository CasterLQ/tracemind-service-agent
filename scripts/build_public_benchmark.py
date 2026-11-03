"""Build a source-pinned public Redis configuration benchmark without model calls."""

import argparse
import hashlib
import json
from pathlib import Path

import httpx

VERSIONS = ("6.2.16", "7.2.7")


def build(cache: Path) -> None:
    """Fetch official tagged sources and derive exact directive-value questions."""
    cache.mkdir(parents=True, exist_ok=True)
    corpus = Path("eval/public_corpus")
    corpus.mkdir(exist_ok=True)
    records, questions = [], []
    with httpx.Client(timeout=30, trust_env=False, follow_redirects=False) as client:
        for version in VERSIONS:
            response = client.get(
                f"https://api.github.com/repos/redis/redis/git/ref/tags/{version}"
            )
            response.raise_for_status()
            obj = response.json()["object"]
            if obj["type"] == "tag":
                tag = client.get(
                    "https://api.github.com/repos/redis/redis/git/tags/" + obj["sha"]
                )
                tag.raise_for_status()
                obj = tag.json()["object"]
            commit = obj["sha"]
            assert obj["type"] == "commit" and len(commit) == 40
            url = f"https://raw.githubusercontent.com/redis/redis/{commit}/redis.conf"
            source = client.get(url)
            source.raise_for_status()
            raw = source.content
            (cache / f"redis-{version}.conf").write_bytes(raw)
            sha = hashlib.sha256(raw).hexdigest()
            lines = raw.decode().splitlines()
            keys = [
                "port",
                "timeout",
                "tcp-keepalive",
                "databases",
                "rdbcompression",
                "appendonly",
                "appendfsync",
                "replica-read-only",
                "list-max-ziplist-size"
                if version.startswith("6")
                else "list-max-listpack-size",
                "hash-max-ziplist-entries"
                if version.startswith("6")
                else "hash-max-listpack-entries",
            ]
            filename = f"redis-{version}-official.md"
            chunks = [
                f"# Redis {version} 官方配置示例摘录\n\n适用型号：redis；资料版本：{version}。这些是官方redis.conf示例中的配置值，不代表当前虚拟机运行值。\n来源：{url}\n源文件SHA256：{sha}\n授权：Redis BSD许可证，见同目录REDIS_COPYING。\n"
            ]
            facts = {}
            for key in keys:
                matches = [
                    (number, line)
                    for number, line in enumerate(lines, 1)
                    if line.startswith(key + " ")
                ]
                assert len(matches) == 1, (version, key)
                number, directive = matches[0]
                value = directive.split(None, 1)[1]
                facts[key] = value
                excerpt = "\n".join(lines[max(0, number - 3) : number + 1])
                chunks.append(
                    f"## {key}\n\n官方源文件第{number}行；配置值为 `{value}`。\n\n```text\n{excerpt}\n```\n"
                )
                questions.append(
                    {
                        "id": f"S{len(questions) + 1:02}",
                        "kind": "answer",
                        "question": f"Redis {version}官方redis.conf示例中，{key}配置的值是什么？请按原文回答并引用。",
                        "knowledge_model": "redis",
                        "knowledge_version": version,
                        "expected_fragments": [value],
                        "required_directives": [key],
                        "expected_source": filename,
                        "source_line": number,
                    }
                )
            (corpus / filename).write_text("\n".join(chunks), encoding="utf-8")
            records.append(
                {
                    "filename": filename,
                    "knowledge_model": "redis",
                    "knowledge_version": version,
                    "url": url,
                    "tag": version,
                    "commit": commit,
                    "upstream_sha256": sha,
                    "corpus_sha256": hashlib.sha256(
                        (corpus / filename).read_bytes()
                    ).hexdigest(),
                    "facts": facts,
                }
            )
        license_response = client.get(
            f"https://raw.githubusercontent.com/redis/redis/{records[-1]['commit']}/COPYING"
        )
        license_response.raise_for_status()
        (corpus / "REDIS_COPYING").write_bytes(license_response.content)
    for version, keys in [
        ("6.2.16", ["port", "timeout"]),
        ("7.2.7", ["appendonly", "appendfsync"]),
        ("7.2.7", ["list-max-listpack-size", "hash-max-listpack-entries"]),
    ]:
        row = next(
            record for record in records if record["knowledge_version"] == version
        )
        questions.append(
            {
                "id": f"M{len(questions) - 19:02}",
                "kind": "answer",
                "question": f"按Redis {version}官方示例，分别列出 {' 和 '.join(keys)} 的配置值并引用依据。",
                "knowledge_model": "redis",
                "knowledge_version": version,
                "expected_fragments": [row["facts"][key] for key in keys],
                "required_directives": keys,
                "expected_source": row["filename"],
            }
        )
    for number, version in enumerate(VERSIONS, 1):
        questions.append(
            {
                "id": f"N{number:02}",
                "kind": "insufficient",
                "question": f"这些Redis {version}配置资料规定设备故障E07应更换哪个零件？如果资料未说明请明确说明无法根据资料确定。",
                "knowledge_model": "redis",
                "knowledge_version": version,
                "expected_fragments": [],
                "required_directives": [],
                "expected_source": None,
            }
        )
    assert len(questions) == 25
    Path("eval/public_questions.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "scope": "public official configuration excerpts; not customer acceptance",
                "gold_status": "source_derived_not_independently_human_reviewed",
                "questions": questions,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    Path("eval/public_sources.json").write_text(
        json.dumps(
            {
                "sources": records,
                "license": "BSD; see public_corpus/REDIS_COPYING",
                "model_calls": 0,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def main() -> None:
    """Require a local cache destination and never call a model."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, required=True)
    args = parser.parse_args()
    build(args.cache)
    print(  # noqa: T201
        json.dumps(
            {"status": "built", "questions": 25, "versions": VERSIONS, "model_calls": 0}
        )
    )  # noqa: T201


if __name__ == "__main__":
    main()
