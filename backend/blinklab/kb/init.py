"""T9：SQLite 知识库表 + T3b 种子迁移（从前端 wokwi-components.json / hardware-storage.js 导入）。

三张表（全部结构化字段，不搞向量库）：
  kb_components     — 元件目录（LED / 电阻 / 电容 / 开关 / 传感器 …）
  kb_boards         — 开发板（Arduino Uno / ESP32 / Nano / Mega …）
  kb_electrical_rules — 电气约束规则（pin type 连接矩阵）
  kb_code_templates  — 代码模板（Arduino / ESP32 / 通用）

和长期记忆表（blinklab_*）的区别：
  kb_*  = 静态知识，种子迁移写入后基本不变
  blinklab_* = 动态运行时数据（checkpointer 在 langgraph 内部表，episodes/facts/prefs 在 blinklab_*）
"""
from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path
from typing import Any

from blinklab.core.config import Settings, get_settings

logger = logging.getLogger(__name__)

_KB_SCHEMA = """
-- ============ 元件目录 ============
CREATE TABLE IF NOT EXISTS kb_components (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    comp_type     TEXT UNIQUE NOT NULL,          -- 'led', 'resistor', 'capacitor' …
    name          TEXT NOT NULL,                  -- 中文名
    category      TEXT DEFAULT 'passive',         -- passive / semiconductor / sensor / connector / power / mcu
    pins_json     TEXT NOT NULL DEFAULT '[]',    -- [{id, name, type}]
    params_json   TEXT NOT NULL DEFAULT '{}',    -- {default_value, min, max, unit}
    description   TEXT,
    builtin       INTEGER NOT NULL DEFAULT 1,     -- 1=内置, 0=用户导入
    created_at    INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_kb_components_type ON kb_components(comp_type);

-- ============ 开发板目录 ============
CREATE TABLE IF NOT EXISTS kb_boards (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    board_type    TEXT UNIQUE NOT NULL,           -- 'wokwi-arduino-uno' …
    name          TEXT NOT NULL,
    chip          TEXT,
    category      TEXT DEFAULT 'board',
    pins_json     TEXT NOT NULL DEFAULT '{}',    -- {pin_id: {中文, type, voltage}}
    attrs_json    TEXT NOT NULL DEFAULT '{}',    -- {frequency: {默认值, 可选值}}
    description   TEXT,
    builtin       INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_kb_boards_type ON kb_boards(board_type);

-- ============ 电气约束规则 ============
CREATE TABLE IF NOT EXISTS kb_electrical_rules (
    id            TEXT PRIMARY KEY,               -- 'rule_001' …
    name          TEXT NOT NULL,
    from_type     TEXT NOT NULL,                  -- pin type: power/signal/ground/input/output/analog
    to_type       TEXT NOT NULL,
    allowed       INTEGER NOT NULL,               -- 1=允许 0=禁止
    description   TEXT
);

-- ============ 代码模板 ============
CREATE TABLE IF NOT EXISTS kb_code_templates (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    platform      TEXT NOT NULL,                  -- 'arduino' / 'esp32' / 'common'
    template_name TEXT NOT NULL,                  -- 'blink_led' / 'adc_read' / 'pwm'
    language      TEXT DEFAULT 'cpp',
    code          TEXT NOT NULL,
    description   TEXT,
    params_json   TEXT NOT NULL DEFAULT '{}',    -- {placeholder_pin, placeholder_val}
    UNIQUE(platform, template_name)
);
"""


def init_knowledge_base(settings: Settings | None = None) -> Path:
    """确保 kb_* 表存在。返回 db 绝对路径。"""
    settings = settings or get_settings()
    db_path = settings.db_abs_path
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(str(db_path)) as conn:
        conn.executescript(_KB_SCHEMA)
        conn.commit()
    logger.info("知识库表初始化完成: %s", db_path)
    return db_path


# ======================================================================
# 种子迁移：从前端静态 JSON 导入元件/开发板/规则
# ======================================================================

def seed_from_wokwi_json(wokwi_json_path: str | Path, settings: Settings | None = None) -> int:
    """从 wokwi-components.json 导入 boards。返回插入条数。"""
    settings = settings or get_settings()
    db_path = settings.db_abs_path

    with open(wokwi_json_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    inserted = 0
    with sqlite3.connect(str(db_path)) as conn:
        for key, board in data.items():
            if key.startswith("_"):
                continue

            # 推断 pin type（简化版本：只标 power / ground / digital / analog）
            pins_raw = board.get("pins", {})
            if isinstance(pins_raw, str):
                # 有些条目是纯文档字符串
                processed_pins = {}
            elif isinstance(pins_raw, list):
                processed_pins = {}
                for i, p in enumerate(pins_raw):
                    if isinstance(p, dict):
                        processed_pins[p.get("id", str(i))] = {"中文": p.get("name", ""), "type": "digital"}
            elif isinstance(pins_raw, dict):
                processed_pins = {}
                for pin_id, info in pins_raw.items():
                    if not isinstance(info, dict):
                        info = {"中文": str(info)}
                    ptype = "digital"
                    pname = str(pin_id).upper()
                    if pname in ("5V", "3.3V", "VIN", "VCC") or pname.startswith("VCC"):
                        ptype = "power"
                    elif "GND" in pname:
                        ptype = "ground"
                    elif pname.startswith("A") and pname[1:].replace(".", "").isdigit():
                        ptype = "analog"
                    processed_pins[pin_id] = {"中文": info.get("中文", ""), "type": ptype}
            else:
                processed_pins = {}

            conn.execute(
                """INSERT OR REPLACE INTO kb_boards(board_type, name, chip, pins_json, attrs_json, description)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    key,
                    board.get("中文名", key),
                    board.get("芯片", ""),
                    json.dumps(processed_pins, ensure_ascii=False),
                    json.dumps(board.get("attrs", {}), ensure_ascii=False),
                    f"分类：{board.get('分类', '开发板')}",
                ),
            )
            inserted += 1

    logger.info("从 %s 导入了 %d 个开发板", wokwi_json_path, inserted)
    return inserted


def seed_from_boards_catalog(catalog_path: str | Path, settings: Settings | None = None) -> int:
    """从 boards_catalog.json 导入完整硬件规格 + pinout（51 块板）。

    catalog 新版含完整 pinout（每根 pin 有 name/connector/physical_pin/functions/voltage）。
    存入 kb_boards.pins_json，供 LLM 知道"每块板有哪些引脚"、也供前端 canvas-engine 渲染。
    """
    settings = settings or get_settings()
    db_path = settings.db_abs_path

    with open(catalog_path, "r", encoding="utf-8") as f:
        boards = json.load(f)

    inserted = 0
    with sqlite3.connect(str(db_path)) as conn:
        for b in boards:
            attrs = {
                "vendor": b.get("vendor", ""),
                "family": b.get("family", ""),
                "architecture": b.get("architecture", ""),
                "clock_mhz": b.get("clock_mhz"),
                "flash_kb": b.get("flash_kb"),
                "ram_kb": b.get("ram_kb"),
                "operating_voltage": b.get("operating_voltage", ""),
                "io_pins": b.get("io_pins"),
                "interfaces": b.get("interfaces", []),
                "datasheet_url": b.get("datasheet_url"),
                "onboard_components": b.get("onboard_components", []),
                "connectors": b.get("connectors", ""),
            }

            # 新版 catalog 有完整 pinout → 全部存入 pins_json
            pinout = b.get("pinout") or {}
            # 简化成 {pin_name: {connector, physical_pin, mcu_pin, functions, voltage}}
            pins_simplified = {}
            for p in pinout.get("pins", []):
                name = p.get("name") or f"pin{p.get('physical_pin', '?')}"
                pins_simplified[name] = {
                    "connector": p.get("connector", ""),
                    "physical_pin": p.get("physical_pin"),
                    "mcu_pin": p.get("mcu_pin"),
                    "gpio": p.get("gpio"),
                    "functions": p.get("functions", []),
                    "voltage": p.get("voltage"),
                }

            description = (
                f"{b.get('family', '')} · {b.get('architecture', '')} · "
                f"主频 {b.get('clock_mhz', '?')}MHz · "
                f"Flash {b.get('flash_kb', '?')}KB · RAM {b.get('ram_kb', '?')}KB · "
                f"电压 {b.get('operating_voltage', '?')} · "
                f"IO {b.get('io_pins', '?')} · "
                f"接口: {', '.join(b.get('interfaces', []))}"
            )

            row = conn.execute(
                "SELECT board_type FROM kb_boards WHERE board_type = ?", (b["id"],)
            ).fetchone()
            if row:
                conn.execute(
                    """UPDATE kb_boards SET chip=?, pins_json=?, attrs_json=?, description=?
                       WHERE board_type=?""",
                    (
                        b.get("mcu", ""),
                        json.dumps(pins_simplified, ensure_ascii=False),
                        json.dumps(attrs, ensure_ascii=False),
                        description,
                        b["id"],
                    ),
                )
            else:
                conn.execute(
                    """INSERT INTO kb_boards(board_type, name, chip, pins_json, attrs_json, description)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (
                        b["id"],
                        b.get("name", b["id"]),
                        b.get("mcu", ""),
                        json.dumps(pins_simplified, ensure_ascii=False),
                        json.dumps(attrs, ensure_ascii=False),
                        description,
                    ),
                )
            inserted += 1

    logger.info("从 boards_catalog.json 导入了 %d 块开发板（含完整 pinout）", inserted)
    return inserted


def seed_default_electrical_rules(settings: Settings | None = None) -> int:
    """导入默认电气规则（hardware-storage.js 的 defaultRules）。"""
    settings = settings or get_settings()
    db_path = settings.db_abs_path

    # 和 hardware-storage.js:87-96 完全一致
    rules = [
        {"id": "rule_001", "name": "电源禁接信号",   "from_type": "power",  "to_type": "signal",  "allowed": 0, "description": "电源引脚不可直接连接信号引脚"},
        {"id": "rule_002", "name": "电源禁接输入",   "from_type": "power",  "to_type": "input",   "allowed": 0, "description": "电源引脚不可直接连接输入引脚"},
        {"id": "rule_003", "name": "电源禁接输出",   "from_type": "power",  "to_type": "output",  "allowed": 0, "description": "电源引脚不可直接连接输出引脚"},
        {"id": "rule_004", "name": "输入不可互连",   "from_type": "input",  "to_type": "input",   "allowed": 0, "description": "两个输入引脚不可直接相连"},
        {"id": "rule_005", "name": "输出可接输入",   "from_type": "output", "to_type": "input",   "allowed": 1, "description": "输出引脚可连接输入引脚"},
        {"id": "rule_006", "name": "地线通用",      "from_type": "ground", "to_type": "ground",  "allowed": 1, "description": "GND引脚可互相连接形成公共地"},
        {"id": "rule_007", "name": "电源禁短接GND", "from_type": "power",  "to_type": "ground",  "allowed": 0, "description": "电源直接接GND将造成短路"},
        {"id": "rule_008", "name": "模拟可接模拟",  "from_type": "analog", "to_type": "analog",  "allowed": 1, "description": "模拟引脚可互连进行信号传递"},
        {"id": "rule_009", "name": "输出可接输出",   "from_type": "output", "to_type": "output",  "allowed": 0, "description": "两个主动输出引脚不可直接相连"},
        {"id": "rule_010", "name": "信号可接输入",   "from_type": "signal", "to_type": "input",   "allowed": 1, "description": "信号输出可接输入"},
        {"id": "rule_011", "name": "输出可接模拟",   "from_type": "output", "to_type": "analog",  "allowed": 1, "description": "PWM输出可驱动模拟输入"},
        {"id": "rule_012", "name": "模拟可接输入",   "from_type": "analog", "to_type": "input",   "allowed": 1, "description": "模拟引脚可接数字输入（ADC）"},
    ]

    with sqlite3.connect(str(db_path)) as conn:
        for r in rules:
            conn.execute(
                """INSERT OR REPLACE INTO kb_electrical_rules(id, name, from_type, to_type, allowed, description)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (r["id"], r["name"], r["from_type"], r["to_type"], r["allowed"], r["description"]),
            )
    logger.info("导入了 %d 条电气规则", len(rules))
    return len(rules)


def seed_builtin_components(settings: Settings | None = None) -> int:
    """导入内置元件（常见电子元件清单）。"""
    settings = settings or get_settings()
    db_path = settings.db_abs_path

    components = [
        {
            "comp_type": "led",
            "name": "LED 发光二极管",
            "category": "semiconductor",
            "pins": [
                {"id": "anode", "name": "阳极(+)", "type": "input"},
                {"id": "cathode", "name": "阴极(-)", "type": "ground"},
            ],
            "params": {"color": "red", "forward_voltage": 2.0, "forward_current_mA": 20},
            "description": "带限流电阻连接电源与 GPIO 的发光元件",
        },
        {
            "comp_type": "resistor",
            "name": "电阻器",
            "category": "passive",
            "pins": [
                {"id": "pin1", "name": "引脚1", "type": "passive"},
                {"id": "pin2", "name": "引脚2", "type": "passive"},
            ],
            "params": {"resistance_ohm": 220, "tolerance": "±5%"},
            "description": "限流/分压用，默认 220Ω",
        },
        {
            "comp_type": "capacitor",
            "name": "电容器",
            "category": "passive",
            "pins": [
                {"id": "pin1", "name": "引脚1", "type": "passive"},
                {"id": "pin2", "name": "引脚2", "type": "passive"},
            ],
            "params": {"capacitance_uF": 10, "voltage_v": 25},
            "description": "滤波/定时用，默认 10μF",
        },
        {
            "comp_type": "switch",
            "name": "单刀单掷开关",
            "category": "connector",
            "pins": [
                {"id": "common", "name": "公共端", "type": "passive"},
                {"id": "no", "name": "常开", "type": "passive"},
                {"id": "nc", "name": "常闭", "type": "passive"},
            ],
            "params": {"state": "open"},
            "description": "手动通断",
        },
        {
            "comp_type": "battery",
            "name": "电池",
            "category": "power",
            "pins": [
                {"id": "positive", "name": "正极", "type": "power"},
                {"id": "negative", "name": "负极", "type": "ground"},
            ],
            "params": {"voltage_v": 5.0, "capacity_mAh": 500},
            "description": "默认 5V 稳压电池",
        },
        {
            "comp_type": "pushbutton",
            "name": "按钮开关",
            "category": "connector",
            "pins": [
                {"id": "pin1", "name": "引脚1", "type": "passive"},
                {"id": "pin2", "name": "引脚2", "type": "passive"},
            ],
            "params": {"state": "released"},
            "description": "按下时导通，松开时断开",
        },
        {
            "comp_type": "buzzer",
            "name": "蜂鸣器",
            "category": "output",
            "pins": [
                {"id": "positive", "name": "正极", "type": "power"},
                {"id": "negative", "name": "负极", "type": "ground"},
                {"id": "signal", "name": "信号/PWM", "type": "input"},
            ],
            "params": {"frequency_hz": 2000},
            "description": "有源蜂鸣器，PWM 驱动发声",
        },
        {
            "comp_type": "potentiometer",
            "name": "电位器",
            "category": "passive",
            "pins": [
                {"id": "pin1", "name": "高端", "type": "passive"},
                {"id": "pin2", "name": "滑动端", "type": "analog"},
                {"id": "pin3", "name": "低端", "type": "passive"},
            ],
            "params": {"resistance_ohm": 10000},
            "description": "模拟输入常用，默认 10kΩ",
        },
        {
            "comp_type": "photoresistor",
            "name": "光敏电阻",
            "category": "sensor",
            "pins": [
                {"id": "pin1", "name": "引脚1", "type": "passive"},
                {"id": "pin2", "name": "引脚2", "type": "passive"},
            ],
            "params": {"dark_resistance_ohm": 1000000, "light_resistance_ohm": 1000},
            "description": "随光照变化的电阻，用于光强检测",
        },
        {
            "comp_type": "diode",
            "name": "整流二极管",
            "category": "semiconductor",
            "pins": [
                {"id": "anode", "name": "阳极", "type": "input"},
                {"id": "cathode", "name": "阴极", "type": "output"},
            ],
            "params": {"forward_voltage": 0.7, "max_current_mA": 1000},
            "description": "单向导电，保护/整流用",
        },
        {
            "comp_type": "transistor_npn",
            "name": "NPN 三极管",
            "category": "semiconductor",
            "pins": [
                {"id": "base", "name": "基极", "type": "input"},
                {"id": "collector", "name": "集电极", "type": "output"},
                {"id": "emitter", "name": "发射极", "type": "ground"},
            ],
            "params": {"h_fe": 100, "vce_max": 45},
            "description": "开关/放大用，默认 2N2222",
        },
    ]

    with sqlite3.connect(str(db_path)) as conn:
        for c in components:
            conn.execute(
                """INSERT OR REPLACE INTO kb_components(comp_type, name, category, pins_json, params_json, description)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    c["comp_type"], c["name"], c["category"],
                    json.dumps(c["pins"], ensure_ascii=False),
                    json.dumps(c["params"], ensure_ascii=False),
                    c["description"],
                ),
            )
    logger.info("导入了 %d 个内置元件", len(components))
    return len(components)


def seed_code_templates(settings: Settings | None = None) -> int:
    """导入基础代码模板（Arduino Uno 常用场景）。"""
    settings = settings or get_settings()
    db_path = settings.db_abs_path

    templates = [
        {
            "platform": "arduino",
            "template_name": "blink_led",
            "description": "最简单的 LED 闪烁",
            "params": {"led_pin": 13},
            "code": """// Blink LED on pin {{led_pin}}
const int ledPin = {{led_pin}};
void setup() { pinMode(ledPin, OUTPUT); }
void loop() { digitalWrite(ledPin, HIGH); delay(500); digitalWrite(ledPin, LOW); delay(500); }""",
        },
        {
            "platform": "arduino",
            "template_name": "digital_input",
            "description": "读取按钮/开关数字输入",
            "params": {"button_pin": 2, "led_pin": 13},
            "code": """// Read digital input on {{button_pin}}, drive LED on {{led_pin}}
const int btn = {{button_pin}};
const int led = {{led_pin}};
void setup() { pinMode(btn, INPUT_PULLUP); pinMode(led, OUTPUT); }
void loop() { digitalWrite(led, !digitalRead(btn)); }""",
        },
        {
            "platform": "arduino",
            "template_name": "analog_read",
            "description": "读取模拟电压（电位器/传感器）",
            "params": {"analog_pin": "A0"},
            "code": """// Read analog value from {{analog_pin}}, print to Serial
const int analogPin = {{analog_pin}};
void setup() { Serial.begin(9600); }
void loop() { int v = analogRead(analogPin); Serial.println(v); delay(100); }""",
        },
        {
            "platform": "arduino",
            "template_name": "pwm_output",
            "description": "PWM 驱动 LED 亮度",
            "params": {"pwm_pin": 5},
            "code": """// PWM fade LED on pin {{pwm_pin}}
const int led = {{pwm_pin}};
void setup() {}
void loop() { for (int i = 0; i <= 255; i += 5) { analogWrite(led, i); delay(30); }
              for (int i = 255; i >= 0; i -= 5) { analogWrite(led, i); delay(30); } }""",
        },
        {
            "platform": "arduino",
            "template_name": "servo_control",
            "description": "舵机角度控制",
            "params": {"servo_pin": 9},
            "code": """#include <Servo.h>
Servo myServo;
const int servoPin = {{servo_pin}};
void setup() { myServo.attach(servoPin); }
void loop() { for (int a = 0; a <= 180; a += 10) { myServo.write(a); delay(100); }
              for (int a = 180; a >= 0; a -= 10) { myServo.write(a); delay(100); } }""",
        },
        {
            "platform": "arduino",
            "template_name": "i2c_lcd",
            "description": "I2C LCD 显示屏输出",
            "params": {"address_hex": "0x27"},
            "code": """#include <LiquidCrystal_I2C.h>
LiquidCrystal_I2C lcd({{address_hex}}, 16, 2);
void setup() { lcd.init(); lcd.backlight(); lcd.setCursor(0, 0); lcd.print("Hello"); }
void loop() {}""",
        },
    ]

    with sqlite3.connect(str(db_path)) as conn:
        for t in templates:
            conn.execute(
                """INSERT OR REPLACE INTO kb_code_templates(platform, template_name, language, code, description, params_json)
                   VALUES (?, ?, 'cpp', ?, ?, ?)""",
                (t["platform"], t["template_name"], t["code"], t["description"],
                 json.dumps(t["params"], ensure_ascii=False)),
            )
    logger.info("导入了 %d 个代码模板", len(templates))
    return len(templates)


def run_all_seed(
    wokwi_json_path: str | Path | None = None,
    boards_catalog_path: str | Path | None = None,
    components_catalog_path: str | Path | None = None,
) -> dict[str, int]:
    """一键迁移：调用上面所有 seed 函数。返回各表插入条数。"""
    settings = get_settings()
    db_path = init_knowledge_base(settings)

    stats = {
        "electrical_rules": seed_default_electrical_rules(settings),
        "components": seed_builtin_components(settings),
        "code_templates": seed_code_templates(settings),
    }

    if wokwi_json_path:
        boards = seed_from_wokwi_json(wokwi_json_path, settings)
        stats["boards_wokwi"] = boards
    else:
        logger.info("未指定 wokwi-components.json，跳过 boards 迁移")
        stats["boards_wokwi"] = 0

    if boards_catalog_path:
        catalog = seed_from_boards_catalog(boards_catalog_path, settings)
        stats["boards_catalog"] = catalog
    else:
        stats["boards_catalog"] = 0

    if components_catalog_path:
        comps = seed_from_components_catalog(components_catalog_path, settings)
        stats["components_catalog"] = comps
    else:
        stats["components_catalog"] = 0

    logger.info("知识库种子迁移完成：%s （总 %d 条）", db_path, sum(stats.values()))
    return stats


def seed_from_components_catalog(
    catalog_path: str | Path, settings: Settings | None = None
) -> int:
    """从 components_catalog.json 导入独立元件目录（197 种，带 pinout_note + simulation_note + key_parameters）。

    Catalog 里元件没有 pinout.pins[]（只有开发板有），但有 pinout_note（文字描述）。
    用 pinout_parser.py 的 parse_pinout_note() 自动解析成 machine-readable pins。
    """
    from blinklab.kb.pinout_parser import parse_pinout_note

    settings = settings or get_settings()
    db_path = settings.db_abs_path

    with open(catalog_path, "r", encoding="utf-8") as f:
        comps = json.load(f)

    inserted = 0
    with sqlite3.connect(str(db_path)) as conn:
        for c in comps:
            # pinout_note → machine-readable pins
            pins = parse_pinout_note(c.get("pinout_note"), c.get("pin_count"))

            # 关键电气参数（抽最重要的几个进 params_json）
            params = c.get("key_parameters", {}) or {}
            if c.get("simulation_note"):
                params["_simulation"] = c["simulation_note"][:500]

            attrs = {
                "category": c.get("category", ""),
                "subcategory": c.get("subcategory", ""),
                "manufacturer": c.get("manufacturer", ""),
                "part_number": c.get("part_number", ""),
                "package": c.get("package", ""),
                "datasheet_url": c.get("datasheet_url"),
                "pin_count": c.get("pin_count"),
            }

            description_parts = [c.get("name", "")]
            if c.get("part_number"):
                description_parts.append(f"({c['part_number']})")
            sub = c.get("subcategory") or c.get("category")
            if sub:
                description_parts.append(f"· {sub}")
            pn = c.get("pin_count")
            if pn:
                description_parts.append(f"· {pn} pin")
            description = " ".join(description_parts)[:200]

            row = conn.execute(
                "SELECT comp_type FROM kb_components WHERE comp_type = ?", (c["id"],)
            ).fetchone()

            if row:
                conn.execute(
                    """UPDATE kb_components SET name=?, pins_json=?, params_json=?,
                       category=?, description=?
                       WHERE comp_type=?""",
                    (
                        c.get("name", c["id"]),
                        json.dumps(pins, ensure_ascii=False),
                        json.dumps(params, ensure_ascii=False),
                        c.get("category", ""),
                        description,
                        c["id"],
                    ),
                )
            else:
                conn.execute(
                    """INSERT INTO kb_components(comp_type, name, category, pins_json, params_json, description, builtin)
                       VALUES (?, ?, ?, ?, ?, ?, 0)""",
                    (
                        c["id"],
                        c.get("name", c["id"]),
                        c.get("category", ""),
                        json.dumps(pins, ensure_ascii=False),
                        json.dumps(params, ensure_ascii=False),
                        description,
                    ),
                )
            inserted += 1

    logger.info("从 components_catalog.json 导入了 %d 个元件（含自动解析的 pinout pins）", inserted)
    return inserted
