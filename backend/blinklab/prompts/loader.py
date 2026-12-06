"""Prompt YAML 加载器。

用法：
  from blinklab.prompts.loader import load_prompt
  system_prompt = load_prompt("analyze")        # 单节点 prompt
  full = load_prompts()                          # 全部 prompt dict
  rendered = load_prompt("plan", kb_components="led,resistor")  # 带占位符渲染
"""
from __future__ import annotations

import logging
from pathlib import Path
from string import Template
from typing import Any

import yaml

logger = logging.getLogger(__name__)

_PROMPTS_DIR = Path(__file__).parent
_CACHE: dict[str, str] = {}   # prompt_name → 原始模板字符串


def _load_all() -> dict[str, str]:
    """首次调用时扫描 prompts/*.yaml，把所有 prompt 载入 _CACHE。"""
    if _CACHE:
        return _CACHE

    for yaml_file in _PROMPTS_DIR.glob("*.yaml"):
        try:
            with open(yaml_file, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            if isinstance(data, dict):
                for key, value in data.items():
                    if isinstance(value, str):
                        _CACHE[key] = value.strip()
                        logger.info("加载 prompt: %s  (from %s)", key, yaml_file.name)
        except Exception as exc:
            logger.warning("加载 %s 失败: %s", yaml_file, exc)

    if not _CACHE:
        logger.warning("prompts 目录为空或全部加载失败")
    return _CACHE


def load_prompt(name: str, **placeholders: Any) -> str:
    """加载单个 prompt，可选渲染 {{placeholder}}。

    支持占位符语法（Python string.Template 风格，$name 或 ${name}）。
    """
    pool = _load_all()
    raw = pool.get(name)
    if raw is None:
        logger.warning("未找到 prompt: %s，返回空字符串", name)
        return ""

    if placeholders:
        # 先把 {{x}} 换成 ${x}（string.Template 语法），再 safe_substitute
        tpl = Template(raw.replace("{{", "${").replace("}}", ""))
        try:
            return tpl.safe_substitute({k: str(v) for k, v in placeholders.items()})
        except Exception as exc:
            logger.warning("prompt 渲染 %s 失败: %s，返回原始模板", name, exc)
            return raw
    return raw


def load_prompts() -> dict[str, str]:
    """加载所有 prompt（不渲染）。"""
    return _load_all().copy()
