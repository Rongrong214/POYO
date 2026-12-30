# -*- coding: utf-8 -*-
"""待办到点动作（pythonw 无窗运行）：写结构化 JSON fired 旗标 + 标记条目。

不弹窗、不发声——搭档主机运行时轮询旗标负责出声/冒泡；
主机没运行时，旗标留着，下次启动时补报完整提醒内容。
"""
import json
import os
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def main():
    rid = sys.argv[1] if len(sys.argv) > 1 else ""
    if not rid:
        return
    d = sys.argv[2] if len(sys.argv) > 2 else (os.environ.get("BUDDY_DATA_DIR") or ROOT)
    os.makedirs(d, exist_ok=True)
    now_iso = datetime.now().isoformat(timespec="seconds")
    store = os.path.join(d, "reminders.json")
    info = {"id": rid, "content": "到点提醒啦", "when": "", "fired_at": now_iso}
    try:
        with open(store, "r", encoding="utf-8") as f:
            items = json.load(f)
        repeat_hit = None
        for it in items:
            if it.get("id") == rid:
                info["content"] = it.get("content") or info["content"]
                info["when"] = it.get("when") or ""
                if int(it.get("repeat_minutes") or 0) > 0:
                    repeat_hit = dict(it)
                elif it.get("status") == "pending":
                    it["status"] = "fired"
                    it["fired_at"] = now_iso
        tmp_p = store + ".tmp"
        with open(tmp_p, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=1)
        os.replace(tmp_p, store)
        if repeat_hit is not None:
            try:
                sys.path.insert(0, ROOT)
                from app import reminders as _rem
                _rem.reschedule_recurring(rid)
            except Exception:
                pass
    except Exception:
        pass
    flag_p = os.path.join(d, "fired_%s.flag" % rid)
    tmp_f = flag_p + ".tmp"
    with open(tmp_f, "w", encoding="utf-8") as f:
        json.dump(info, f, ensure_ascii=False)
    os.replace(tmp_f, flag_p)


if __name__ == "__main__":
    main()
