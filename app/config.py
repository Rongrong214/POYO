# -*- coding: utf-8 -*-
"""读取 config.json 与 memory.txt。路径以项目根目录为准。"""
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_config():
    path = os.path.join(ROOT, "config.json")
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def load_memory():
    path = os.path.join(ROOT, "memory.txt")
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = [ln.rstrip() for ln in f]
        facts = [ln for ln in lines if ln.strip() and not ln.lstrip().startswith("#")]
        return "\n".join(facts)
    except Exception:
        return ""
