"""从 components_catalog.json 的 pinout_note 文本自动提取 machine-readable pins。

Catalog 里元件没有 pinout.pins[]（只有开发板有），只有一句人类可读的描述：
  "pinout_note": "4 针 I2C 模块：GND、VCC、SCL、SDA"
  "pinout_note": "长脚为阳极(A)，短脚为阴极(K)"
  "pinout_note": "3 针模块：VCC、GND、IN"

这个 parser 把它变成 [{id, name, type}, ...] 数组，能直接塞进前端 canvas-engine 格式。

解析策略（顺序）：
  1. 中文顿号 / 逗号 / 分号分隔的"引脚名列表" → 提取
  2. 括号里的别名 (A)/(K)/(+) → 规范化
  3. 元件内置 pinout（已知 id → pins 映射表）兜底
  4. 2 脚元件 → 默认 [pin1, pin2]
  5. 3+ 脚元件 → 尽力从文字里提取
"""
from __future__ import annotations

import re
from typing import Any

# 已知元件的"理想 pin 定义"（兜底 + 覆盖 catalog 没覆盖的元件）
# 这些是前端 canvas-engine 里已经存在的元件
BUILTIN_COMPONENT_PINS: dict[str, list[dict[str, str]]] = {
    "led": [
        {"id": "anode", "name": "Anode", "type": "digital"},
        {"id": "cathode", "name": "Cathode", "type": "ground"},
    ],
    "resistor": [
        {"id": "pin1", "name": "Pin1", "type": "passive"},
        {"id": "pin2", "name": "Pin2", "type": "passive"},
    ],
    "capacitor": [
        {"id": "pos", "name": "+", "type": "passive"},
        {"id": "neg", "name": "-", "type": "passive"},
    ],
    "button": [
        {"id": "vcc", "name": "VCC", "type": "power"},
        {"id": "signal", "name": "Signal", "type": "digital"},
        {"id": "gnd", "name": "GND", "type": "ground"},
    ],
    "switch": [
        {"id": "vcc", "name": "VCC", "type": "power"},
        {"id": "signal", "name": "Signal", "type": "digital"},
        {"id": "gnd", "name": "GND", "type": "ground"},
    ],
    "buzzer": [
        {"id": "vcc", "name": "VCC", "type": "power"},
        {"id": "sig", "name": "Signal", "type": "digital"},
        {"id": "gnd", "name": "GND", "type": "ground"},
    ],
    "motor": [
        {"id": "in1", "name": "IN1", "type": "digital"},
        {"id": "in2", "name": "IN2", "type": "digital"},
    ],
}

# 引脚名 → type 推断表
PIN_TYPE_HINTS = {
    "vcc": "power", "v+": "power", "positive": "power", "+v": "power", "vs": "power",
    "gnd": "ground", "v-": "ground", "negative": "ground", "-v": "ground", "vsys": "ground",
    "scl": "digital", "sda": "digital", "mosi": "digital", "miso": "digital", "sck": "digital", "cs": "digital",
    "clk": "digital", "clock": "digital", "rx": "digital", "tx": "digital", "dio": "digital", "gpio": "digital",
    "int": "digital", "interrupt": "digital", "en": "digital", "enable": "digital", "rst": "digital", "reset": "digital",
    "sig": "digital", "signal": "digital", "in": "digital", "out": "digital", "a": "digital", "b": "digital",
    "anode": "digital", "a+": "digital", "a-": "passive", "b+": "digital", "b-": "passive",
    "cathode": "ground", "k": "ground", "-": "ground", "neg": "ground",
    "+": "passive", "pos": "passive",
}

# 引脚名规范化：各种变体 → 标准 id
PIN_NORMALIZE = {
    # 电源
    "vcc": "vcc", "vdd": "vcc", "v+": "vcc", "positive": "vcc", "vs": "vcc", "vin": "vcc",
    "5v": "vcc", "3v3": "vcc", "3.3v": "vcc", "voltage": "vcc",
    # 地
    "gnd": "gnd", "ground": "gnd", "v-": "gnd", "negative": "gnd", "-": "gnd",
    # I2C
    "scl": "scl", "sda": "sda",
    # SPI
    "mosi": "mosi", "miso": "miso", "sck": "sck", "clk": "sck", "cs": "cs",
    # UART
    "rx": "rx", "tx": "tx",
    # 其他
    "en": "en", "enable": "en", "rst": "rst", "reset": "rst",
    "int": "int", "signal": "signal", "sig": "sig",
    "anode": "anode", "cathode": "cathode",
    "a": "a", "k": "cathode",
}


def _normalize_pin(raw: str) -> str:
    """把原始 pin 名规范化成小写无空格 id。"""
    s = raw.strip().lower()
    s = re.sub(r"[\s_\-()（）]+", "", s)
    return s


def _infer_type(normalized_name: str) -> str:
    """根据规范化后的 pin id 推断类型。"""
    n = normalized_name
    if n in PIN_TYPE_HINTS:
        return PIN_TYPE_HINTS[n]
    if n.startswith("d") and n[1:].isdigit():
        return "digital"
    if n.startswith("a") and n[1:].isdigit():
        return "analog"
    if n.startswith("pa") or n.startswith("pb") or n.startswith("pc"):
        return "digital"
    if n.startswith("gpio"):
        return "digital"
    return "passive"


def parse_pinout_note(note: str | None, pin_count: int | None) -> list[dict[str, str]]:
    """从 pinout_note 文字描述提取 machine-readable pins。

    返回 [{id, name, type}]，能直接给前端 canvas-engine 用。
    """
    if not note:
        # 纯两端无极性
        if pin_count == 2:
            return BUILTIN_COMPONENT_PINS.get("resistor", [])
        if pin_count and pin_count > 2:
            return [
                {"id": f"pin{i}", "name": f"Pin{i}", "type": "passive"}
                for i in range(1, pin_count + 1)
            ]
        return BUILTIN_COMPONENT_PINS.get("resistor", [])

    text = note.strip()

    # 策略 1：从"X 针 Y 模块：PIN1、PIN2、PIN3"这种格式提取
    # 匹配中文顿号/逗号/分号分隔的引脚名列表
    candidates: list[str] = []

    # 先找冒号后的引脚列表
    colon_match = re.search(r"[：:](.+)", text)
    if colon_match:
        list_text = colon_match.group(1)
        # 去掉括号里的额外说明，保留核心引脚名
        list_text = re.sub(r"（[^）]*）|\([^)]*\)", "", list_text)
        parts = re.split(r"[、,，;；\s]+", list_text)
        for p in parts:
            p = p.strip()
            if p and not p.startswith(("板载", "部分", "地址", "必须", "跳线", "按丝印")):
                candidates.append(p)

    # 策略 2：如果冒号没给出好结果，从整个文本里提取已知 pin 关键词
    if len(candidates) < 2:
        all_text = text.upper()
        keywords = [
            "VCC", "VDD", "GND", "VSS", "SCL", "SDA", "MOSI", "MISO", "SCK", "CS",
            "RX", "TX", "EN", "RST", "INT", "IN", "OUT", "SIG", "OA1", "OA2", "OB1", "OB2",
            "PWMA", "PWMB", "AIN1", "AIN2", "BIN1", "BIN2", "STBY", "VMOT", "NFAULT", "NSLEEP",
            "A+", "A-", "B+", "B-", "V+", "V-", "IOREF",
            "ANODE", "CATHODE", "K", "A", "NC", "RES", "DC", "RESERVED",
        ]
        for kw in keywords:
            if kw in all_text and kw not in [c.upper() for c in candidates]:
                candidates.append(kw)

    # 策略 3：如果还是不行，按 pin_count 给通用编号
    if len(candidates) < 2 and pin_count and pin_count >= 2:
        candidates = [f"pin{i}" for i in range(1, pin_count + 1)]

    # 规范化每个 candidate
    pins = []
    seen_ids = set()
    for raw in candidates:
        norm = _normalize_pin(raw)
        # 跳过太短的无意义词
        if len(norm) < 2 and not norm.isalpha():
            continue
        # 去掉一些非 pin 词
        if norm in {"a0", "a1", "a2"}:  # LCD 地址焊盘不是引脚
            continue
        if norm == "nc":
            continue
        pin_id = PIN_NORMALIZE.get(norm, norm)
        # 处理重复 id
        base = pin_id
        suffix = 1
        while pin_id in seen_ids:
            pin_id = f"{base}{suffix}"
            suffix += 1
        seen_ids.add(pin_id)

        ptype = _infer_type(pin_id)
        pins.append({
            "id": pin_id,
            "name": raw.strip(),
            "type": ptype,
        })

    # 如果解析结果为 0，fallback 到通用 pin1/pin2
    if not pins:
        if pin_count and pin_count >= 2:
            pins = [
                {"id": f"pin{i}", "name": f"Pin{i}", "type": "passive"}
                for i in range(1, pin_count + 1)
            ]
        else:
            pins = BUILTIN_COMPONENT_PINS.get("resistor", [])

    return pins
