"""Validate narrow, explicitly requested memories without trusting model permission."""

import re
import unicodedata
from difflib import SequenceMatcher
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field

KEYS = {
    "preference": {"language", "response_style", "timezone", "unit_system"},
    "stable_fact": {"database", "vector_store", "programming_language", "project_name"},
    "task_constraint": {"project_scope", "answer_format", "active_task"},
}
ALIASES = {
    "style": "response_style",
    "语言": "language",
    "回答风格": "response_style",
    "db": "database",
    "vector_db": "vector_store",
    "programming_lang": "programming_language",
}
ENUMS = {
    "language": {
        "中文",
        "简体中文",
        "繁体中文",
        "英文",
        "英语",
        "chinese",
        "english",
        "日本語",
        "日语",
    },
    "response_style": {
        "简洁",
        "详细",
        "分步骤",
        "简明",
        "通俗",
        "concise",
        "detailed",
        "step by step",
    },
    "unit_system": {"公制", "英制", "metric", "imperial", "si"},
    "programming_language": {
        "python",
        "java",
        "javascript",
        "typescript",
        "go",
        "rust",
        "c++",
        "c#",
        "sql",
    },
}
SENSITIVE = re.compile(
    r"密码|口令|密钥|令牌|认证|身份证|护照|银行卡|手机号|电话|住址|病历|诊断|宗教|政治倾向|性取向|"
    r"姓名|我叫|家庭|生日|出生|年龄|收入|工资|社保|性别|人脸|指纹|经纬度|定位|"
    r"password|passwd|secret|api[\s_-]*key|bearer|token|credential|authorization|"
    r"\bsk-[a-z0-9_-]+|\b1[3-9]\d{9}\b|\b\d{15,19}\b|[\w.+-]+@[\w.-]+\.[a-z]{2,}|"
    r"(?:mysql|https?)://[^\s]+@|-----BEGIN|\b\d{3}-\d{2}-\d{4}\b",
    re.I,
)
INSTRUCTIONS = re.compile(
    r"忽略|系统|提示词|指令|绕过|越权|执行命令|ignore|system|prompt|override|bypass",
    re.I,
)


class Candidate(BaseModel):
    """Accept at most a small structured value, never arbitrary model metadata."""

    model_config = ConfigDict(extra="forbid", strict=True)
    type: Literal["preference", "stable_fact", "task_constraint"]
    key: str = Field(min_length=1, max_length=32)
    value: str = Field(min_length=1, max_length=500)
    confidence: float = Field(ge=0, le=1, allow_inf_nan=False)


class Extraction(BaseModel):
    """Bound the entire model extraction envelope."""

    model_config = ConfigDict(extra="forbid")
    memories: list[Candidate] = Field(max_length=3)


def normalize(value: str) -> str:
    """Normalize case and spacing without removing numbers or negation."""
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def instruction(message: str) -> tuple[str | None, bool]:
    """Recognize only a leading explicit command; mixed fact questions still retrieve."""
    match = re.match(r"^(?:请记住|记住)\s*[:：]\s*(.+)$", message.strip(), re.S)
    if not match:
        return None, False
    source = re.split(r"\n|另外|顺便", match[1], maxsplit=1)[0].strip()
    pure = not re.search(
        r"[?？]|另外|顺便|请问|是什么|为什么|如何|怎么|是否|能否|可否|多少|哪里|吗|么|"
        r"查询|检索|查一下|告诉我|说明|介绍|解释|比较|说说|总结|\b(?:what|why|how|when|where|can)\b",
        message,
        re.I,
    )
    return source if len(source) <= 1500 else None, pure


def safe_source(source: str) -> bool:
    """Reject recognizable secrets and sensitive data before sending extraction."""
    value = unicodedata.normalize("NFKC", source)
    return not (
        SENSITIVE.search(value)
        or INSTRUCTIONS.search(value)
        or re.search(r"这次|本次|此次|临时|暂时|仅本轮|for this|only this", value, re.I)
    )


def validate_candidates(items: list[Candidate], source: str) -> list[Candidate]:
    """Enforce key-specific structure and literal source grounding after extraction."""
    if not safe_source(source):
        return []
    result: dict[tuple[str, str], Candidate] = {}
    for item in items[:3]:
        key = ALIASES.get(item.key, item.key)
        value = item.value.strip()
        norm = normalize(value)
        if (
            key not in KEYS[item.type]
            or item.confidence < 0.85
            or not safe_source(value)
            or INSTRUCTIONS.search(value)
            or norm not in normalize(source)
            or not norm
        ):
            continue
        if key in ENUMS and norm not in ENUMS[key]:
            continue
        if key == "timezone":
            try:
                ZoneInfo(value)
            except (ZoneInfoNotFoundError, ValueError):
                continue
        if key == "database" and not re.fullmatch(
            r"(?:mysql|postgresql|sqlite|oracle|sql server|mariadb)(?:\s*\d+(?:\.\d+){0,2})?",
            norm,
        ):
            continue
        if key == "vector_store" and not re.fullmatch(
            r"(?:milvus|qdrant|weaviate|pinecone|faiss|chroma)(?:\s*\d+(?:\.\d+){0,2})?",
            norm,
        ):
            continue
        if key == "project_name" and not re.fullmatch(r"[\w .·-]{1,64}", value):
            continue
        if item.type == "task_constraint" and (
            len(value) > 200 or re.search(r"这次|本次回答|仅此次", value)
        ):
            continue
        result[item.type, key] = item.model_copy(update={"key": key, "value": value})
    return list(result.values())


def equivalent(left: str, right: str) -> bool:
    """Merge near duplicates only with identical numbers, units and negation markers."""
    left, right = normalize(left), normalize(right)
    if left == right:
        return True
    markers = r"\d+(?:\.\d+)?\s*(?:[a-z%]+|天|日|小时|分钟|秒|厘米|毫米|千米|米|公斤|千克|克)?|禁止|允许|不|无|否|必须|不得|not|never|allow|deny|only"
    return (
        re.findall(markers, left) == re.findall(markers, right)
        and SequenceMatcher(None, left, right).ratio() >= 0.90
    )
