# -*- coding: utf-8 -*-
"""POYO 技能包加载与注册表（v1.0 模型无关技能基础设施）。
扫描 skills/*/skill.json，提供只读元数据查询与安全按需加载，待机零消耗。"""
import importlib.util
import json
import os

SKILLS_ROOT = os.path.dirname(os.path.abspath(__file__))


def discover_skills():
    """扫描 skills/ 目录下所有合法技能包，返回按 id 排序的元数据列表。"""
    found = []
    if not os.path.isdir(SKILLS_ROOT):
        return found
    for entry in sorted(os.listdir(SKILLS_ROOT)):
        sdir = os.path.join(SKILLS_ROOT, entry)
        meta_p = os.path.join(sdir, "skill.json")
        if not (os.path.isdir(sdir) and os.path.isfile(meta_p)):
            continue
        try:
            data = json.load(open(meta_p, "r", encoding="utf-8"))
            if not isinstance(data, dict) or not data.get("id"):
                continue
            data["_dir"] = sdir
            data["_has_handler"] = os.path.isfile(os.path.join(sdir, "handler.py"))
            data["_has_doc"] = os.path.isfile(os.path.join(sdir, "SKILL.md"))
            found.append(data)
        except Exception:
            continue
    return found


def load_skill_handler(skill_id):
    """按需加载指定技能包的 handler.py 模块；不存在或加载失败返回 None。"""
    sdir = os.path.join(SKILLS_ROOT, str(skill_id or "").strip())
    hp = os.path.join(sdir, "handler.py")
    if not os.path.isfile(hp):
        return None
    mod_name = "poyo_skill_%s" % str(skill_id).replace("-", "_")
    spec = importlib.util.spec_from_file_location(mod_name, hp)
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod
