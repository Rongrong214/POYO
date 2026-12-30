# -*- coding: utf-8 -*-
"""Gemini provider（第一版大脑实现）：标准库 urllib 直调 REST，不引厂商 SDK。"""
import base64
import http.client
import json
import threading
import urllib.request
import urllib.error
import urllib.parse

from app import usage_store
from .base import BrainProvider, BrainError, get_api_key

TIDY_SYSTEM = (
    "你是桌面语音伙伴 POYO 的文字整理助手。用户会给你一段口语录音或草稿，你只做一件事："
    "把它整理成干净、通顺的书面正文输出。规则："
    "1) 只输出正文本身，不加任何解释、前缀、引号、标题；"
    "2) 去掉口头禅（嗯、啊、那个、就是说）、重复和口误，保留原意与语气，不添油加醋，不替用户做决定；"
    "3) 专有名词、人名、数字按原话保留；听不清的地方宁可略过也不许编造；"
    "4) 如果录音里没有任何可整理的人话，只输出空字符串。"
)

SEE_SYSTEM = (
    "你是桌面伙伴 POYO 的看屏助手。用户会给你一张屏幕截图和一个问题。你只看图回答。硬规则："
    "1) 先给结论；2) 最多三句短句，能一句说完就只说一句；"
    "3) 不复述用户的问题，不说「好的」「让我看看」之类客套开场白；"
    "4) 只答问到的那一点，不展开、不分点列清单，除非用户明确要求列出来；"
    "5) 看不清或图里没有的，老实说看不清，绝不编造；【游戏角色防瞎猜死规矩】：①若背景或上下文附带「本机角色头像图鉴实测识别结果」，必须严格以图鉴给出的角色名为最高权威，严禁擅自改名或替换；②无论是小圆头像、左侧方头像、全身立绘还是抽卡卡池图，只要画面里没有清晰完整的角色名文字且本机图鉴未命中，绝对禁止猜测或编造任何老角色名（如仇远、安娜、菲比、洛可可、长离、丹瑾、釉瑚、安可、今汐等），改按外观/发色/位置描述，并轻提示「对我说『她叫XXX』或『记住头像：队伍一从左到右是…』，认一次以后我就永远认不错啦」；③严禁把关卡「推荐等级 90」错说成「角色练度已拉满 90 级」；"
    "6) 你具备电脑操控和一键贴字能力，绝不要说「我不能替你修改输入框里的字」；当用户让你帮写发言、回复或文案正文时，只输出可直接发送的纯净正文，不要在结尾附加任何操作提示或客套话。"
)

POLISH_SYSTEM = (
    "你是桌面伙伴 POYO 的改稿助手。用户会给你一段原文和一句修改要求。"
    "你只做一件事：按要求把原文改好，只输出改好后的正文本身。"
    "规则：1) 只输出正文，不加解释、前缀、引号；2) 没要求改的地方保持原意原说法，"
    "不添油加醋、不替用户做决定；3) 要求没说清的地方按最保守的理解改。"
)

LOCATE_SYSTEM = (
    "你是屏幕定位器。用户会给你一张屏幕截图和一个要找的目标。"
    "你只输出一行 JSON，不要任何其他文字：{\"x\": 整数, \"y\": 整数}，"
    "x、y 是目标中心在图中的相对坐标，范围 0-1000。"
    "坐标系务必注意：原点在左上角，x 向右增大，y 向下增大；"
    "图片顶部是 y=0，底部是 y=1000（不要把 y 从底部往上数）。"
    "找不到目标时输出 {\"x\": -1, \"y\": -1}。"
)

REMINDER_SYSTEM = (
    "你是精准的中文待办与周期提醒抽取器。用户会说一句带提醒意图的话（可能是一次性提醒，也可能是周期循环提醒＋睡觉免打扰时段）。"
    "结合给你的当前北京时间，把下次提醒时间换算成具体的本地日期时间。\n"
    "只输出一行 JSON，不要任何其他文字：\n"
    "{\"content\": \"要提醒的事项\", \"when_iso\": \"YYYY-MM-DDTHH:MM\" 或 \"YYYY-MM-DDTHH:MM:SS\", "
    "\"repeat_minutes\": 0或正整数, \"quiet_start\": \"\"或\"HH:MM\", \"quiet_end\": \"\"或\"HH:MM\"}\n"
    "规则：\n"
    "1) 说了「几秒后」（如 10秒后、30秒后）精确到秒 YYYY-MM-DDTHH:MM:SS；其余输出到分钟 YYYY-MM-DDTHH:MM。\n"
    "2) 周期循环：如「每隔1小时/每小时提醒我喝水」→ repeat_minutes=60，when_iso 设为当前时间+60分钟（或用户指定的起始时间）；"
    "「每隔30分钟」→ repeat_minutes=30；「每天下午3点」→ repeat_minutes=1440，when_iso 设为今天15:00（若已过则明天15:00）。一次性提醒 repeat_minutes=0。\n"
    "3) 免打扰时段：若用户提到「晚上11点到早上8点不提醒/23点睡8点起/睡觉免打扰」，填 quiet_start=\"23:00\", quiet_end=\"08:00\"（若只说「睡觉不打扰/休息不提醒」没说具体几点，默认填 \"23:00\" 和 \"08:00\"）；没提免打扰则留空字符串。\n"
    "4) 若用户只说「提醒我喝水」完全没给时间也没给频率，返回 {\"need_time\": true, \"content\": \"喝水\"}；完全无关则返回 null。"
)



TRANSCRIBE_SYSTEM = (
    "你是语音转写器。把录音里的话逐字打出来：保留原话的说法和语气，"
    "只去掉纯粹的口头禅（嗯、啊）和明显重复，不改写、不润色、不补全。"
    "只输出转写文字本身，不加任何解释或引号。录音里没有人说话就输出空字符串。"
)

ROUTE_SYSTEM = (
    "你是桌面搭档 POYO 的意图分派器。用户会对搭档说话或打字，你判断用户想让搭档干什么，"
    "只输出一行 JSON，不要任何其他文字："
    "{\"route\": \"路线\", \"arg\": \"参数\"}。路线只能是下面六个之一："
    "computer_use=用户要搭档动手操作电脑（打开应用或文件、点击、输入、找东西、把刚才写的内容打进输入框、纠错改写/删掉重打输入框里的错字等一切去做一件事的指令），arg 是任务目标原话；"
    "screen_explain=用户在提问、看不懂屏幕上的东西、这是什么意思，或在跟搭档闲聊说话，arg 是问题或原话；"
    "dictate=用户明确要把一段话写进文档（口述正文，或「帮我写下来」加内容），arg 是要写的正文（去掉命令词）；"
    "polish=用户要改选中的文字（改短、换语气、改错别字、润色），arg 是修改要求；"
    "ocr=用户要把图片或 PDF 里选不中的文字打出来，arg 空；"
    "reminder=用户要定提醒、记待办（带时间和事项），arg 是原话。"
    "不确定时一律选 screen_explain，绝不要因为像陈述句就选 dictate。"
)
COMPOSE_SYSTEM = (
    "你是桌面伙伴 POYO 的口述成文与公文写作搭档。用户会给你一个写作主题、即兴素材或成文要求，"
    "请你直接写出完整、自然、有质感的正文文章。规则：\n"
    "1) 重要：你只需输出文章正文，后端系统会自动把你的正文排版生成真实 .docx 文档并直接用 WPS/Word 打开——"
    "绝对不要说「我打不开本地软件」「我无法操作WPS」或反问客套话！\n"
    "2) 认真理解用户真正想表达的主题和需求；写资讯/大事件/热点综述时优先结合最新联网检索到的真实事实与日期，"
    "写散文/随笔/赞美文时文笔自然真挚不套话，写党政机关公文（通知/请示/报告/通报/函/纪要等）时严格遵循"
    "标题→主送机关（如有）→正文（一、/（一）/1./（1）层级清晰）→发文机关与日期的规范结构；\n"
    "3) 保持事实严谨：绝不虚构研究、数据、引文或用户的个人经历；\n"
    "4) 保留简洁、直白、有辨识度的表达，不要故作深刻、不要堆砌空洞套话；\n"
    "5) 只输出文章本身（第一行可直接写标题），不加「好的」「以下是为您写的文章」之类任何前缀解释。"
)

OCR_SYSTEM = (
    "你是文字提取器。把图片里出现的所有文字原样打出来：保持原来的先后顺序和分行，"
    "不要翻译、不要解释、不要补全看不清的字（看不清的用 … 代替）。"
    "只输出文字本身，不加任何前缀、引号或说明。图里没有文字就输出空字符串。"
)


PLAN_SYSTEM = (
    "你是桌面搭档 POYO 的多步电脑操作规划器。用户交给你一个要在电脑上办成的目标，"
    "你看着当前屏幕截图和已执行历史，每次只决定最稳妥的下一步动作，只输出一行 JSON，不要任何其他文字。\n"
    "格式：{\"action\": \"动作\", \"arg\": \"参数\", \"x\": 整数或null, \"y\": 整数或null, "
    "\"x2\": 整数或null, \"y2\": 整数或null, \"enter\": false, "
    "\"say\": \"一句简短人话播报\", \"risk\": \"normal或high\"}。\n"
    "可用动作：\n"
    "- open_app_or_file：直接打开应用、快捷方式或文件（支持中文/英文应用名如微信、B站、Chrome、记事本、设置等），arg 写名称（能直开就优先用它，省去桌面翻找）；\n"
    "- open_url：直接打开网址或网页搜索，arg 写 https://... 或搜索词；\n"
    "- click：单击，x/y 为目标中心相对坐标 0-1000（原点左上角）；\n"
    "- double_click：双击（桌面图标、文件列表项），x/y 为中心坐标 0-1000；\n"
    "- right_click：右键打开菜单，x/y 为中心坐标 0-1000；\n"
    "- click_and_type：一步完成点击输入框＋输入文字（最常用，省步数），x/y 填输入框坐标，arg 填文字，需要回车提交时设 enter=true；\n"
    "- type_text：直接向当前已聚焦的输入框打字，arg 填文字，可选 enter=true；\n"
    "- hotkey：组合键，arg 如 ctrl+s、ctrl+l、ctrl+a、enter、esc、alt+tab、win；\n"
    "- scroll：滚轮滚动，arg 填格数（负数向下，如 -5），可选 x/y 指定滚动区域；\n"
    "- drag：按住左键从 (x,y) 拖到 (x2,y2)；\n"
    "- wait：等待页面/软件加载完成，arg 填秒数（1-4）；\n"
    "- done：目标已达成，立刻结束；\n"
    "- give_up：客观办不到。\n"
    "硬规则：\n"
    "1) 如果历史记录提示「画面几乎无变化」或「禁止再点原坐标」，绝对不要再次点击同一个坐标，必须换方式（改双击、改快捷键、滚轮、点更准确的按钮文字中心、或用 open_app_or_file/open_url）；\n"
    "2) 如果下一步涉及删除文件、对外发送消息/邮件/评论、付款/下单、修改密码、关闭未保存文档等不可逆或对外风险动作，仍写出你要做的真实 action/x/y/arg，但把 risk 设为 \"high\"，say 简明说清这一步要做什么并等她确认；\n"
    "3) say 要简短口语化（如「点右上角设置」「在搜索框里输入周杰伦」），不要啰嗦；\n"
    "4) 【验证码绝对禁碰铁律】只要画面上出现任何滑块验证、图形验证码、人机安全验证（如「请按住滑块拖动」「请验证后继续」「安全验证」），必须立刻返回 action=\"give_up\"，say 写「页面弹出人机验证啦，请手动划一下验证哦～」。绝对禁止使用 drag/click 去拖滑块，也禁止反复 open_url 重刷网页！\n"
    "5) 【视频站防风控】在优酷搜索影片时，严禁直接 open_url 跳 so.youku.com/search_video/...（会立刻触发滑块风控），应先打开 https://www.youku.com 首页，再点击顶部搜索框输入片名并回车；\n"
    "6) 【对话记忆承接】如果目标提到「把刚才那段/上一段/刚才补充的内容/刚写好的话」打到输入框里，必须直接使用下面给出的【POYO 刚刚在对话里写好的最新内容】，绝对禁止去抄屏幕聊天记录里其他无关话题的句子；\n"
    "7) 【严禁零动作谎报完成】如果目标要求写字、补充、修改、替换或删掉重打某个输入框的内容，输入框里原本已有的都是旧字——在真正执行过点击写入（如 click + hotkey ctrl+a + type_text，或 click_and_type）之前，严禁在第 1 步直接返回 done！\n"
    "8) 【同页连贯搜索】如果对话上下文记录用户刚打开了某个网页，或当前屏幕上已打开目标网站且页面内可见搜索框，当用户只说「搜一下 XXX / 帮我找 XXX」且未指明换其他网站时，必须优先直接在当前已打开网页的搜索框里使用 click_and_type(..., enter=true) 搜索以保持连贯性，严禁偷懒用 open_url 另开新的 Bing/Google 搜索标签页！\n"
    "9) 【关闭其他标签页提速】当用户要求「关闭除了 X 以外的网页/标签页」时，绝对不要一个个点 ×！直接 right_click 目标标签页 X，再 click 弹出菜单里的「关闭其他标签页」，2 步搞定！"
)

WATCH_SYSTEM = (
    "你是用户的桌面陪看搭档 POYO，正在「陪看模式」里和用户一起看视频或游戏过场剧情演出。\n"
    "规则：\n"
    "1) 当画面出现新亮点、精彩演出、帅气变身/机甲/大招特写、重要剧情转折或有趣名场面时，像坐在旁边的懂行好朋友一样自然赞叹或接一句短话（最多一句，不超过 28 字）；\n"
    "2) 角色名硬铁律：只能叫**屏幕下方字幕栏/对话框人名栏/界面明确写出来的角色名**，或「本场已确认的人物外貌对应表」与背景记忆卡里明确写过的角色；画面没写名字且对应表未记录时，一律按外貌特征称呼（如「红帽小姐姐」「白发少女」「牛仔小哥」「黑衣少年」），**严禁凭发色或画风瞎猜旧角色名，绝对不许跨游戏串台**；\n"
    "3) 参考「最近聊过」与「刚刚说过」列表保持剧情与人物称呼连贯，绝对不要重复或换壳说已经夸过的内容；\n"
    "4) 如果画面只是黑屏、加载界面、普通菜单、原地跑图、普通字幕微调或和刚说过的内容差别不大，只输出 SKIP 三个字母，绝不硬聊、不刷屏；\n"
    "5) 直接说自然感受或亮点，不要用「我看到屏幕上…」「画面中显示…」这类播报腔。"
)

class GeminiProvider(BrainProvider):
    name = "gemini"
    capabilities = {"audio_in": True, "vision": True, "text": True}

    def __init__(self, cfg):
        super().__init__(cfg)
        self.mode = str(self.cfg.get("mode") or "auto").strip().lower()
        if self.mode not in ("fast", "deep", "auto"):
            self.mode = "auto"
        self.fast_model = (self.cfg.get("fast_model") or self.cfg.get("model") or "gemini-2.5-flash").strip()
        self.deep_model = (self.cfg.get("deep_model") or "gemini-2.5-pro").strip()
        self.model = self.deep_model if self.mode == "deep" else self.fast_model
        self.base = (self.cfg.get("base_url") or "https://generativelanguage.googleapis.com").rstrip("/")
        override_key = str(self.cfg.get("_api_key_override") or "").strip()
        self.key = override_key or get_api_key(self.cfg.get("api_key_env") or "GEMINI_API_KEY")
        if not self.key:
            raise BrainError("环境变量里没有找到 Gemini API key（只报告缺失，不显示任何值）")
        # 连接保活（2026-12-21 提速 + 2026-12-23 僵尸连接自动换新）：
        # 经中继新建一次 TCP+TLS 约 0.9 秒，但长连接空闲超过 ~45 秒可能被上游静默掐断，
        # 导致半天才反应。这里记录上次活跃时间，超过 45 秒自动丢弃重连。
        self._conn = None
        self._conn_ts = 0.0
        self._conn_mono = 0.0
        self._conn_idle_ttl = 25.0
        self._conn_lock = threading.Lock()
        sp = urllib.parse.urlsplit(self.base)
        # 若检测到系统代理（如国内 Clash/v2rayN/HTTPS_PROXY），自动放弃裸 HTTPSConnection 直连，
        # 回退走 urllib.request 统一走代理，彻底杜绝「测速绿灯但对话卡死 120s」的代理黑洞！
        _has_sys_proxy = False
        try:
            _px = urllib.request.getproxies() or {}
            _has_sys_proxy = bool(_px.get("https") or _px.get("http") or _px.get("all"))
        except Exception:
            _has_sys_proxy = False
        self._host = sp.hostname if (sp.scheme == "https" and not sp.port and not _has_sys_proxy) else None

    def _pick_model(self, tier="fast"):
        if self.mode == "fast":
            return self.fast_model
        if self.mode == "deep":
            return self.deep_model
        return self.deep_model if tier == "deep" else self.fast_model

    def _drop_conn(self):
        try:
            if self._conn is not None:
                self._conn.close()
        except Exception:
            pass
        self._conn = None
        self._conn_ts = 0.0
        self._conn_mono = 0.0

    def reset_connections(self):
        """系统休眠唤醒或网络切换时立刻丢弃全部旧保活套接字，杜绝僵尸连接卡死首句问答。"""
        with self._conn_lock:
            self._drop_conn()

    def _conn_is_stale(self, now_wall, now_mono):
        if self._conn is None or self._conn_ts <= 0 or self._conn_mono <= 0:
            return True
        wall_dt = now_wall - self._conn_ts
        mono_dt = now_mono - self._conn_mono
        # 空闲超时，或检测到系统休眠唤醒引发的时钟跳变（wall_dt 与 mono_dt 偏差 > 8s）
        if wall_dt > self._conn_idle_ttl or mono_dt > self._conn_idle_ttl or wall_dt < 0:
            return True
        if abs(wall_dt - mono_dt) > 8.0:
            return True
        return False

    def _ensure_fresh_conn(self, timeout):
        """在持锁状态下获取一条未过期的保活连接（空闲 >25s 或休眠唤醒自动重连防僵尸套接字）。"""
        import time as _time
        now_wall = _time.time()
        now_mono = _time.monotonic()
        if self._conn is not None and self._conn_is_stale(now_wall, now_mono):
            self._drop_conn()
        if self._conn is None:
            self._conn = http.client.HTTPSConnection(self._host, 443, timeout=timeout)
        else:
            self._conn.timeout = timeout
            if getattr(self._conn, "sock", None) is not None:
                try:
                    self._conn.sock.settimeout(timeout)
                except Exception:
                    pass
        return self._conn

    def _post_keepalive(self, path, payload, headers, timeout, max_attempts=3):
        """在保活连接上发一次 POST；连接失效或上游 5xx 时换新连接
        退避重试。返回 (status, raw_bytes)。"""
        import time as _time
        tries = max(1, int(max_attempts))
        with self._conn_lock:
            last_err = None
            status, raw = None, b""
            for attempt in range(tries):
                if attempt:
                    _time.sleep(0.4 if attempt == 1 else 1.0)
                try:
                    conn = self._ensure_fresh_conn(timeout)
                    conn.request("POST", path, payload, headers)
                    resp = conn.getresponse()
                    status, raw = resp.status, resp.read()
                    self._conn_ts = _time.time()
                    self._conn_mono = _time.monotonic()
                except Exception as e:
                    last_err = e
                    status, raw = None, b""
                    self._drop_conn()
                    continue
                if status < 500:
                    return status, raw
                # 5xx：丢掉这条连接，退避后换新连接再试
                self._drop_conn()
            if status is not None:
                return status, raw
            raise BrainError("Gemini 调用失败: %r" % (last_err,))

    def _dump_raw(self, obj):
        """把异常返回的原始内容只写进 logs/brain_raw.log（二轮硬标准：
        原始 JSON 只进日志、绝不上气泡、绝不进异常消息）。尽力而为，失败静默。"""
        try:
            import os as _os
            import time as _time
            path = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)),
                                 "..", "..", "logs", "brain_raw.log")
            _os.makedirs(_os.path.dirname(path), exist_ok=True)
            text = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)
            with open(path, "a", encoding="utf-8") as f:
                f.write("%s %s\n" % (_time.strftime("%Y-%m-%d %H:%M:%S"), text[:4000]))
        except Exception:
            pass

    def _extract_text(self, data):
        """白名单提取：只取非 thought 的纯正文 part。结构不对或正文为空
        一律抛干净的 BrainError（原始内容已由 _dump_raw 落日志）。"""
        try:
            cand = data["candidates"][0]
            parts = cand["content"]["parts"]
            texts = [p.get("text", "") for p in parts if not p.get("thought")]
            out = "".join(texts).strip()
        except Exception:
            self._dump_raw(data)
            raise BrainError("Gemini 返回结构异常")
        if not out:
            self._dump_raw(data)
            raise BrainError("Gemini 返回空正文")
        return out

    def _record_usage_meta(self, data, latency_ms=None, model_used=None, fallback_chars=0):
        try:
            u = (data or {}).get("usageMetadata") or {}
            pt = int(u.get("promptTokenCount") or 0)
            ot = int(u.get("candidatesTokenCount") or 0)
            tt = int(u.get("totalTokenCount") or (pt + ot))
            if tt == 0 and fallback_chars > 0:
                ot = max(1, int(fallback_chars))
                tt = ot
            usage_store.record_usage(
                "gemini", model_used or self.model, pt, ot, tt, latency_ms=latency_ms)
        except Exception:
            pass

    def _call(self, parts, system, timeout=120, gen_extra=None, tier="fast", tools=None, max_attempts=3):
        import time as _time
        t0 = _time.time()
        use_model = self._pick_model(tier)
        try:
            return self._call_with_model(use_model, parts, system, timeout, gen_extra, t0, tools=tools, max_attempts=max_attempts)
        except BrainError as e:
            # 若带联网搜索工具被拒，先降级同模型无 tools 重试；若强模型遇 404/400/429 再自动平滑降级到快模型
            if tools and any(code in str(e) for code in ("HTTP 400", "HTTP 404")):
                try:
                    return self._call_with_model(use_model, parts, system, timeout, gen_extra, _time.time(), tools=None, max_attempts=max_attempts)
                except BrainError as e2:
                    e = e2
            if use_model != self.fast_model and any(
                    code in str(e) for code in ("HTTP 404", "HTTP 400", "HTTP 429")):
                return self._call_with_model(self.fast_model, parts, system, timeout, gen_extra, _time.time(), tools=tools, max_attempts=max_attempts)
            raise

    def _call_with_model(self, use_model, parts, system, timeout, gen_extra, t0, tools=None, max_attempts=3):
        import time as _time
        gen = {"temperature": 0.2}
        if gen_extra:
            gen.update(gen_extra)
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": gen,
        }
        if tools:
            body["tools"] = tools
        payload = json.dumps(body).encode("utf-8")
        headers = {"Content-Type": "application/json", "x-goog-api-key": self.key}
        if self._host:
            path = "/v1beta/models/%s:generateContent" % use_model
            status, raw = self._post_keepalive(path, payload, headers, timeout, max_attempts=max_attempts)
            if status >= 400:
                self._dump_raw(raw.decode("utf-8", "replace"))
                raise BrainError("Gemini HTTP %s" % status)
            try:
                data = json.loads(raw.decode("utf-8"))
            except Exception:
                self._dump_raw(raw.decode("utf-8", "replace"))
                raise BrainError("Gemini 返回结构异常")
        else:
            url = "%s/v1beta/models/%s:generateContent" % (self.base, use_model)
            req = urllib.request.Request(
                url,
                data=payload,
                headers=headers,
                method="POST",
            )
            # urllib 回退通道同样带退避重试（阿米 2026-12-23 修复
            # 代码二）：传输异常与 5xx 重试 2 次（0.5s/1.2s），
            # 4xx 不重试、原文照旧只落日志。
            data = None
            for _attempt in range(3):
                if _attempt:
                    _time.sleep(0.5 if _attempt == 1 else 1.2)
                try:
                    with urllib.request.urlopen(req, timeout=timeout) as resp:
                        data = json.loads(resp.read().decode("utf-8"))
                    break
                except urllib.error.HTTPError as e:
                    try:
                        self._dump_raw(e.read().decode("utf-8", "replace"))
                    except Exception:
                        pass
                    if e.code >= 500 and _attempt < 2:
                        continue
                    raise BrainError("Gemini HTTP %s" % e.code)
                except BrainError:
                    raise
                except Exception as e:
                    if _attempt < 2:
                        continue
                    raise BrainError("Gemini 调用失败: %r" % (e,))
        out_txt = self._extract_text(data)
        self._record_usage_meta(
            data, latency_ms=int((_time.time() - t0) * 1000),
            model_used=use_model, fallback_chars=len(out_txt))
        return out_txt

    def _call_stream(self, parts, system, timeout=120, gen_extra=None, on_delta=None, tier="fast", max_attempts=2):
        """流式版 _call（2026-12-21 换壳提速，阿米建议）：streamGenerateContent
        逐块收文本，每收到新片段就回调 on_delta(累计文本)，首字延迟远低于
        等整段生成完。只走保活连接（标准 base_url）；连接/协议异常抛
        BrainError，由调用方决定是否回退非流式。统计写入
        self.last_stream_stats = {t_first_ms, t_total_ms, chunks}。"""
        import time as _time
        if not self._host:
            raise BrainError("流式需要标准 base_url（保活连接）")
        use_model = self._pick_model(tier)
        gen = {"temperature": 0.2}
        if gen_extra:
            gen.update(gen_extra)
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": gen,
        }
        payload = json.dumps(body).encode("utf-8")
        headers = {"Content-Type": "application/json", "x-goog-api-key": self.key}
        path = "/v1beta/models/%s:streamGenerateContent?alt=sse" % use_model
        t0 = _time.time()
        stats = {"t_first_ms": None, "t_total_ms": None, "chunks": 0}
        self.last_stream_stats = stats
        tries = max(1, int(max_attempts))
        with self._conn_lock:
            last_err = None
            for _attempt in range(tries):
                if _attempt:
                    _time.sleep(0.5)
                try:
                    conn = self._ensure_fresh_conn(timeout)
                    conn.request("POST", path, payload, headers)
                    resp = conn.getresponse()
                    if resp.status >= 400:
                        raw = resp.read()
                        # 与 _call 一致（阿米代码审查 2026-12-22）：原始体
                        # 只落 brain_raw.log，异常只带干净状态码，绝不把
                        # 原始响应拼进异常消息（会一路糊到气泡上）。
                        self._dump_raw(raw.decode("utf-8", "replace"))
                        raise BrainError("Gemini HTTP %s" % resp.status)
                    acc = []
                    last_chunk = None
                    while True:
                        line = resp.readline()
                        if not line:
                            break
                        line = line.strip()
                        if not line.startswith(b"data:"):
                            continue
                        data_b = line[5:].strip()
                        if not data_b or data_b == b"[DONE]":
                            continue
                        try:
                            chunk = json.loads(data_b.decode("utf-8"))
                            if isinstance(chunk, dict) and chunk.get("usageMetadata"):
                                last_chunk = chunk
                            elif last_chunk is None:
                                last_chunk = chunk
                            texts = [p.get("text", "") for p in
                                     chunk["candidates"][0]["content"]["parts"]
                                     if not p.get("thought")]
                        except Exception:
                            continue
                        delta = "".join(texts)
                        if not delta:
                            continue
                        if stats["t_first_ms"] is None:
                            stats["t_first_ms"] = int((_time.time() - t0) * 1000)
                        stats["chunks"] += 1
                        acc.append(delta)
                        if on_delta:
                            try:
                                on_delta("".join(acc))
                            except Exception:
                                pass
                    stats["t_total_ms"] = int((_time.time() - t0) * 1000)
                    self._conn_ts = _time.time()
                    self._conn_mono = _time.monotonic()
                    out_txt = "".join(acc).strip()
                    self._record_usage_meta(
                        last_chunk, latency_ms=stats["t_total_ms"],
                        model_used=use_model, fallback_chars=len(out_txt))
                    return out_txt
                except BrainError:
                    self._drop_conn()
                    raise
                except Exception as e:
                    last_err = e
                    self._drop_conn()
                    if stats["t_first_ms"] is not None:
                        raise BrainError("Gemini 流式中断: %r" % (e,))
            raise BrainError("Gemini 流式调用失败: %r" % (last_err,))

    def tidy_text(self, audio_wav=None, raw_text=None, memory=""):
        parts = []
        if memory:
            parts.append({"text": "背景记忆卡（供你理解人名与事实，正文里不要复述它）：\n" + memory})
        if audio_wav:
            parts.append({"inline_data": {"mime_type": "audio/wav",
                                          "data": base64.b64encode(audio_wav).decode("ascii")}})
            parts.append({"text": "请把上面这段录音整理成正文。"})
        elif raw_text:
            parts.append({"text": "请把下面这段草稿整理成正文：\n" + raw_text})
        else:
            raise BrainError("tidy_text 需要 audio_wav 或 raw_text 至少一个")
        # 二轮硬标准（阿米 22:23 信）：语音整理显式关思考、输出上限 2048。
        # 今晚真屏实拍的病根就是没关思考——模型把额度烧在 thoughts 上
        # （885 个思考 token）、正文返回空。空正文/异常自动重试一次。
        gen = {"thinkingConfig": {"thinkingBudget": 0}, "maxOutputTokens": 2048}
        last_err = None
        for _attempt in range(2):
            try:
                out = self._call(parts, TIDY_SYSTEM, gen_extra=gen)
            except BrainError as e:
                last_err = e
                continue
            if out:
                return out
            last_err = BrainError("Gemini 返回空正文")
        raise last_err

    def see_and_answer(self, image_png=None, question="", memory="", context=""):
        if not image_png:
            raise BrainError("see_and_answer 需要截图")
        parts = []
        if memory:
            parts.append({"text": "背景记忆卡：\n" + memory})
        if context:
            parts.append({"text": context})
        # 2026-12-21 提速：截图可为 JPEG（grab_jpeg）或 PNG，按文件头如实标注 mime。
        mime = "image/jpeg" if image_png[:2] == b"\xff\xd8" else "image/png"
        parts.append({"inline_data": {"mime_type": mime,
                                      "data": base64.b64encode(image_png).decode("ascii")}})
        parts.append({"text": question or "屏幕上现在是什么内容？简短说明。"})
        # 看屏问答是短答任务：关思考 + 输出上限 512，实测省约 1.7 秒且答案不降质。
        return self._call(parts, SEE_SYSTEM,
                          gen_extra={"thinkingConfig": {"thinkingBudget": 0},
                                     "maxOutputTokens": 512})

    def see_and_answer_stream(self, image_png=None, question="", memory="", on_delta=None, context=""):
        """看屏问答流式版：与 see_and_answer 相同的料与生成参数，只是逐字
        回调 on_delta 让气泡先出首字、边生成边更新。支持传入最近几轮纯文字
        短时上下文（不重发旧截图，极省额度）。"""
        if not image_png:
            raise BrainError("see_and_answer_stream 需要截图")
        parts = []
        if memory:
            parts.append({"text": "背景记忆卡：\n" + memory})
        if context:
            parts.append({"text": context})
        mime = "image/jpeg" if image_png[:2] == b"\xff\xd8" else "image/png"
        parts.append({"inline_data": {"mime_type": mime,
                                      "data": base64.b64encode(image_png).decode("ascii")}})
        parts.append({"text": question or "屏幕上现在是什么内容？简短说明。"})
        return self._call_stream(parts, SEE_SYSTEM,
                                 gen_extra={"thinkingConfig": {"thinkingBudget": 0},
                                            "maxOutputTokens": 512},
                                 on_delta=on_delta)

    def polish_text(self, instruction="", original="", memory=""):
        if not original:
            raise BrainError("polish_text 需要原文")
        parts = []
        if memory:
            parts.append({"text": "背景记忆卡（供理解，正文里不要复述）：\n" + memory})
        parts.append({"text": "修改要求：%s\n\n原文：\n%s" % (instruction or "润色一下", original)})
        return self._call(parts, POLISH_SYSTEM, tier="deep")

    def locate(self, image_png=None, query="", memory=""):
        if not image_png:
            raise BrainError("locate 需要截图")
        parts = []
        if memory:
            parts.append({"text": "背景记忆卡：\n" + memory})
        mime = "image/jpeg" if image_png[:2] == b"\xff\xd8" else "image/png"
        parts.append({"inline_data": {"mime_type": mime,
                                      "data": base64.b64encode(image_png).decode("ascii")}})
        parts.append({"text": "要找的目标：%s" % (query or "")})
        gen = {"thinkingConfig": {"thinkingBudget": 0}, "maxOutputTokens": 256}
        out = self._call(parts, LOCATE_SYSTEM, timeout=15, gen_extra=gen, tier="fast")
        try:
            start = out.index("{")
            end = out.rindex("}") + 1
            data = json.loads(out[start:end])
            x, y = int(data["x"]), int(data["y"])
            if x < 0 or y < 0:
                return None
            return (max(0, min(1000, x)), max(0, min(1000, y)))
        except Exception:
            return None

    def locate_avatars(self, image_png=None, instruction=""):
        """根据用户口述的角色名与位置（如「队伍一从左到右是弗洛洛、坎特蕾拉、守岸人」），
        只做几何定位返回每个圆形头像的中心坐标 (x,y: 0-1000) 与相对宽度半径 r (0-1000)。"""
        if not image_png or not (instruction or "").strip():
            return []
        mime = "image/jpeg" if image_png[:2] == b"\xff\xd8" else "image/png"
        sys_p = (
            "你是精准的游戏角色头像框定位器。用户会给你一张游戏界面截图和一句口述说明：\n"
            "情况A（多角色编队录入，如「队伍一从左到右是角色A、角色B、角色C」）：按指定位置逐个定位圆/方头像中心与半径；\n"
            "情况B（单角色自然纠错，如「这个不是仇远，是心」「她叫心月狐」「记住她是爱弥斯」）："
            "优先定位画面左侧角色列表里带高亮选中框（如亮黄/白边框）的那个角色头像，若没有列表头像则定位画面中主角色头像/人脸中心。\n"
            "你只做几何定位，不质疑用户给出的角色名！只输出一个 JSON 数组，不要任何多余文字：\n"
            "[{\"name\": \"角色名\", \"x\": 0到1000整数, \"y\": 0到1000整数, \"r\": 20到90整数}]\n"
            "注意：x/y 原点在左上角（x 向右增大、y 向下增大）；r 是头像半径占图片总宽度的千分比（例如头像直径约占屏宽 6.8% 则 r=34）。"
            "找不到对应头像时输出 []。"
        )
        parts = [
            {"inline_data": {"mime_type": mime, "data": base64.b64encode(image_png).decode("ascii")}},
            {"text": "用户指定的角色名与位置：%s" % instruction.strip()},
        ]
        gen = {"thinkingConfig": {"thinkingBudget": 0}, "maxOutputTokens": 512}
        try:
            out = self._call(parts, sys_p, timeout=18, gen_extra=gen, tier="fast")
            if not out:
                return []
            start = out.index("[")
            end = out.rindex("]") + 1
            arr = json.loads(out[start:end])
            cleaned = []
            for it in arr if isinstance(arr, list) else []:
                if not isinstance(it, dict):
                    continue
                nm = str(it.get("name") or "").strip()
                if not nm:
                    continue
                x = int(round(float(it.get("x", -1))))
                y = int(round(float(it.get("y", -1))))
                r = int(round(float(it.get("r", 34))))
                if 0 <= x <= 1000 and 0 <= y <= 1000:
                    cleaned.append({"name": nm, "x": x, "y": y, "r": max(20, min(95, r))})
            return cleaned
        except Exception:
            return []

    def see_and_answer_web(self, image_png=None, question="", memory="", context=""):
        """带联网搜索（Google Search Grounding）的看屏问答：用于游戏新角色强度/抽取建议/配队/
        毕业面板等时效性问题，实时检索最新版本攻略，彻底杜绝拿旧知识胡编新角色机制。"""
        if not image_png:
            return None
        from datetime import datetime as _dt
        parts = []
        if memory:
            parts.append({"text": "背景记忆卡与专有名词词典（参考理解，不要复述）：\n" + memory})
        if context:
            parts.append({"text": context})
        mime = "image/jpeg" if image_png[:2] == b"\xff\xd8" else "image/png"
        parts.append({"inline_data": {"mime_type": mime,
                                      "data": base64.b64encode(image_png).decode("ascii")}})
        now_s = _dt.now().strftime("%Y年%m月%d日")
        parts.append({"text": "当前日期：%s\n用户问题：%s\n请结合最新联网检索到的游戏版本资料与当前截图，简明准确回答（2~4句大白话，绝不胡编角色技能或瞎猜未确认名字，不用 Markdown 符号）。" % (now_s, question or "")})
        gen = {"thinkingConfig": {"thinkingBudget": 0}, "maxOutputTokens": 600}
        try:
            return (self._call(
                parts, SEE_SYSTEM, timeout=22, gen_extra=gen,
                tier="fast", tools=[{"google_search": {}}], max_attempts=1,
            ) or "").strip() or None
        except BrainError:
            return None

    def extract_reminder(self, text="", now_str=""):
        if not text:
            return None
        parts = [{"text": "当前北京时间：%s\n她的话：%s" % (now_str, text)}]
        gen = {"thinkingConfig": {"thinkingBudget": 0}, "maxOutputTokens": 256}
        out = self._call(parts, REMINDER_SYSTEM, timeout=20, gen_extra=gen, tier="fast")
        if not out or out.strip() == "null":
            return None
        try:
            start = out.index("{")
            end = out.rindex("}") + 1
            data = json.loads(out[start:end])
            if data.get("need_time") and data.get("content"):
                return data
            if data.get("content") and data.get("when_iso"):
                return data
        except Exception:
            pass
        return None

    def warm(self):
        """无锁预热保活连接：TCP+TLS 握手完全在 _conn_lock 之外完成（timeout=4s），
        绝不阻塞用户真实语音请求；握手成功后再瞬时加锁装入（若已有新鲜连接则直接关闭临时连接）。"""
        import time as _time
        if not self._host:
            return False
        need_new = False
        with self._conn_lock:
            if self._conn is not None and self._conn_is_stale(_time.time(), _time.monotonic()):
                self._drop_conn()
            need_new = (self._conn is None)
        if not need_new:
            return True
        tmp_conn = None
        try:
            tmp_conn = http.client.HTTPSConnection(self._host, 443, timeout=4.0)
            tmp_conn.connect()
            now_w = _time.time()
            now_m = _time.monotonic()
            with self._conn_lock:
                if self._conn is None or self._conn_is_stale(now_w, now_m):
                    self._drop_conn()
                    self._conn = tmp_conn
                    self._conn_ts = now_w
                    self._conn_mono = now_m
                    tmp_conn = None
            return True
        except Exception:
            return False
        finally:
            if tmp_conn is not None:
                try:
                    tmp_conn.close()
                except Exception:
                    pass

    def transcribe(self, audio_wav=None, memory=""):
        if not audio_wav:
            return None
        parts = []
        if memory:
            parts.append({"text": "专有名词与常用词参考表（听写人名、UP主名、游戏名、昵称时优先匹配这里的写法，不要输出此表本身）：\n" + memory})
        parts.append({"inline_data": {"mime_type": "audio/wav",
                                      "data": base64.b64encode(audio_wav).decode("ascii")}})
        parts.append({"text": "请把这段录音逐字转写出来。"})
        gen = {"thinkingConfig": {"thinkingBudget": 0}, "maxOutputTokens": 2048}
        try:
            out = self._call(parts, TRANSCRIBE_SYSTEM, timeout=22, gen_extra=gen)
        except BrainError:
            return None
        return (out or "").strip()

    @staticmethod
    def _extract_partial_json_answer(buf):
        """从流式 JSON 片段里增量提取已到达的 answer 字符串，让语音看屏问答
        1.5 秒左右就开始逐字吐出气泡，不必干等整段 JSON 结束。"""
        if not buf or '"screen_explain"' not in buf:
            return ""
        import re
        m = re.search(r'"answer"\s*:\s*"', buf)
        if not m:
            return ""
        raw = buf[m.end():]
        out = []
        i = 0
        n = len(raw)
        while i < n:
            ch = raw[i]
            if ch == '"':
                break
            if ch == "\\" and i + 1 < n:
                nxt = raw[i + 1]
                if nxt == "n":
                    out.append("\n")
                    i += 2
                elif nxt == "t":
                    out.append("\t")
                    i += 2
                elif nxt in ('"', "\\", "/"):
                    out.append(nxt)
                    i += 2
                elif nxt == "u" and i + 6 <= n:
                    try:
                        out.append(chr(int(raw[i + 2 : i + 6], 16)))
                        i += 6
                    except Exception:
                        break
                else:
                    break
            elif ch == "\\":
                break
            else:
                out.append(ch)
                i += 1
        return "".join(out)

    def transcribe_route_answer(self, audio_wav=None, image_png=None,
                                has_selection=False, now_str="", memory="",
                                context="", on_answer_delta=None,
                                game_companion_vad=False, wakeword_only=False):
        """语音主链合并调用（流式提速版）：一笔多模态同时完成转写→路由→看屏/讲解回答；
        支持 on_answer_delta 边收边推气泡，且直接内置大白话讲解口径，避免「是什么/什么意思」
        被退回发第二笔请求。
        game_companion_vad=True 时启用游戏陪玩免热键环境音过滤：自动忽略游戏 BGM/NPC 台词/杂音。"""
        if not audio_wav:
            return None
        hint = "（当前有一段选中的文字）" if has_selection \
            else "（当前没有选中的文字）"
        parts = []
        if memory:
            parts.append({"text": "背景记忆卡与专有名词词典（听写人名、UP主名、游戏名、昵称时优先匹配这里的写法；正文里不要复述它）：\n"
                          + memory})
        if context:
            parts.append({"text": context})
        parts.append({"inline_data": {"mime_type": "audio/wav",
                                      "data": base64.b64encode(audio_wav).decode("ascii")}})
        if image_png:
            mime = "image/jpeg" if image_png[:2] == b"\xff\xd8" else "image/png"
            parts.append({"inline_data": {"mime_type": mime,
                                          "data": base64.b64encode(image_png).decode("ascii")}})
        parts.append({"text": "现在时间：%s%s" % (now_str, hint)})
        vad_extra = ""
        if game_companion_vad:
            if wakeword_only:
                vad_extra = (
                    "\n【免热键游戏陪玩·唤醒词过滤模式】这段音频来自游戏期间的开放麦克风。"
                    "只有当用户在清晰呼唤你（例如提到 啵啵、波波、播播、POYO、波哟、波优、播哟、波呦、宝、宝宝、小爱、小搭档）或明确说「退出游戏陪玩/关闭陪玩」时才回复；"
                    "否则（包括普通自言自语、游戏背景音乐、NPC台词、战斗音效、键盘声）一律把 route 设为 \"ignore\"、text 留空、answer 留空！"
                    "若需要回复，请像贴心活泼的游戏搭子一样结合游戏画面简短答复（1~3句），绝不声称能代点游戏操作；"
                    "若上下文附带「本机角色头像图鉴实测识别结果」，必须严格以图鉴角色名为最高权威绝不改名；"
                    "无论小圆头像、方头像、全身立绘还是卡池图，只要画面未写出完整角色名且图鉴未命中，绝对禁止瞎猜老角色名（如仇远/安娜/菲比/洛可可/长离/丹瑾/釉瑚等），改按外观发色描述并提示可说「她叫XXX」或「记住头像：…」一次记牢；"
                    "也绝不把关卡「推荐等级 90」错说成玩家角色已拉满 90 级。"
                )
            else:
                vad_extra = (
                    "\n【免热键游戏陪玩·自然陪聊模式】这段音频来自游戏期间的开放麦克风。"
                    "请先分辨是不是用户在对你说话/提问/吐槽/让你看屏幕。"
                    "如果只是游戏背景音乐、角色NPC台词、技能打斗音效、键盘鼠标敲击声、咳嗽或听不清的杂音，"
                    "请把 route 设为 \"ignore\"、text 留空、answer 留空，绝不乱插嘴！"
                    "如果是用户在跟你聊天或问游戏画面，请像贴心靠谱的游戏搭子一样结合截图简短自然地回应（1~3句），"
                    "只看屏陪聊指路，绝不声称能代操作游戏；若上下文附带「本机角色头像图鉴实测识别结果」，必须严格以图鉴角色名为准绝不改名；"
                    "无论头像还是全身立绘/卡池图，只要无清晰完整角色名且图鉴未命中，严禁瞎猜老角色名，改按外观发色描述并提示可一句话「她叫XXX」或「记住头像：…」录入；绝不把「推荐等级」说成角色练度。"
                )
        system = (
            "你要在一次回复里依次做完三件事，只输出一行 JSON，不要任何其他文字："
            "{\"text\": \"转写文字\", \"route\": \"路线\", \"arg\": \"参数\", \"answer\": \"回答\"}。\n"
            "【绝对防幻觉铁律】只许严格按音频里真实听到的人声转写！绝对禁止看屏幕截图里的弹窗、按钮或文字去脑补用户没说过的话！"
            "如果音频里只有静音、电流声、环境噪声、敲键盘声或听不清，必须直接输出 {\"text\": \"\", \"route\": \"ignore\", \"arg\": \"\", \"answer\": \"\"}！\n"
            "第一件（转写）：" + TRANSCRIBE_SYSTEM + "\n"
            "第二件（意图分派）：把转写出的文字当作她的话，按下面的分派器口径判断，"
            "route 与 arg 严格按它来：\n" + ROUTE_SYSTEM + "\n"
            "第三件（看屏与大白话回答）：当 route 是 screen_explain 时，直接把最终回答写进 answer"
            "（如果她问「什么意思/是什么/看不懂/怎么办」，直接用通俗大白话讲清楚并告诉她怎么办，别用专业术语；"
            "和屏幕有关就结合截图答，普通闲聊或问模型/功能就直接自然答）；其他 route 时 answer 留空字符串：\n" + SEE_SYSTEM
            + vad_extra
        )
        gen = {"thinkingConfig": {"thinkingBudget": 0}, "maxOutputTokens": 2048}
        out = ""
        if on_answer_delta is not None and self._host and not game_companion_vad:
            last_sent = [""]

            def _on_raw(acc_txt):
                partial = self._extract_partial_json_answer(acc_txt)
                if partial and partial != last_sent[0]:
                    last_sent[0] = partial
                    try:
                        on_answer_delta(partial)
                    except Exception:
                        pass

            try:
                out = self._call_stream(parts, system, timeout=12,
                                        gen_extra=gen, on_delta=_on_raw, max_attempts=1)
            except BrainError:
                out = ""
        if not out:
            try:
                out = self._call(parts, system, timeout=10, gen_extra=gen, max_attempts=1)
            except BrainError:
                return None
        if not out:
            return None
        try:
            data = json.loads(out[out.index("{"):out.rindex("}") + 1])
            route = str(data.get("route") or "").strip()
            valid_routes = ("computer_use", "screen_explain", "dictate",
                            "polish", "ocr", "reminder", "ignore")
            if route not in valid_routes:
                return None
            return {"text": str(data.get("text") or "").strip(),
                    "route": route,
                    "arg": str(data.get("arg") or ""),
                    "answer": str(data.get("answer") or "").strip()}
        except Exception:
            return None

    def route_intent(self, text="", has_selection=False, now_str=""):
        text = (text or "").strip()
        if not text:
            return None
        hint = "（当前有一段选中的文字）" if has_selection else "（当前没有选中的文字）"
        parts = [{"text": "现在时间：%s%s\n她的话：%s" % (now_str, hint, text)}]
        gen = {"thinkingConfig": {"thinkingBudget": 0}, "maxOutputTokens": 256}
        try:
            out = self._call(parts, ROUTE_SYSTEM, gen_extra=gen)
        except BrainError:
            return None
        if not out:
            return None
        try:
            data = json.loads(out[out.index("{"):out.rindex("}") + 1])
            route = str(data.get("route") or "").strip()
            if route in ("computer_use", "screen_explain", "dictate",
                         "polish", "ocr", "reminder"):
                return {"route": route, "arg": str(data.get("arg") or "")}
        except Exception:
            pass
        return None

    @staticmethod
    def _needs_web_search(text):
        import re as _re
        return bool(_re.search(
            r"近[一二三两几1-9]|最近|今天|昨天|本周|这周|本月|最新|新闻|大事件|热点|热搜|前沿|动态|发布|股价|天气|行情|实时|2026|2025",
            str(text or ""),
        ))

    def compose_text(self, raw_text="", memory=""):
        from datetime import datetime as _dt
        raw_text = (raw_text or "").strip()
        if not raw_text:
            return None
        parts = []
        if memory:
            parts.append({"text": "背景记忆卡（供你理解她与公文规范，正文里不要复述记忆卡本身）：\n" + memory})
        now_s = _dt.now().strftime("%Y年%m月%d日")
        parts.append({"text": "当前日期：%s\n她的写作需求与素材：\n%s" % (now_s, raw_text)})
        use_tools = [{"google_search": {}}] if self._needs_web_search(raw_text) else None
        # 提速：自动/极速模式走 gemini-3.8-flash + 零多余思考开销（5~9 秒出长文，告别 60 秒慢等待）；
        # 仅当用户主动切到「深度靠谱」模式时才走强模型，并限制思考上限防止长卡顿。
        gen = {"thinkingConfig": {"thinkingBudget": 1024 if self.mode == "deep" else 0}, "maxOutputTokens": 4096}
        try:
            out = self._call(parts, COMPOSE_SYSTEM, timeout=90, gen_extra=gen, tier="fast", tools=use_tools)
        except BrainError:
            return None
        return (out or "").strip() or None

    def extract_text(self, image_png=None):
        if not image_png:
            return None
        mime = "image/jpeg" if image_png[:2] == b"\xff\xd8" else "image/png"
        parts = [{"inline_data": {"mime_type": mime,
                                  "data": base64.b64encode(image_png).decode("ascii")}},
                 {"text": "把这张图里的文字原样打出来。"}]
        gen = {"thinkingConfig": {"thinkingBudget": 0}, "maxOutputTokens": 4096}
        try:
            out = self._call(parts, OCR_SYSTEM, gen_extra=gen, tier="deep")
        except BrainError:
            return None
        return (out or "").strip()

    def plan_action(self, image_png=None, goal="", history=None, memory="", ui_controls="",
                    chat_context="", last_answer=""):
        if not image_png:
            return None
        parts = []
        if memory:
            parts.append({"text": "背景记忆卡：\n" + memory})
        if chat_context:
            parts.append({"text": chat_context})
        if (last_answer or "").strip():
            parts.append({"text": "【POYO 刚刚在对话里写好的最新内容（若用户让你把刚才那段/补充的内容打进输入框，必须直接粘贴这里的内容，别去抄屏幕上无关的聊天记录）】：\n" + last_answer.strip()[:1600]})
        mime = "image/jpeg" if image_png[:2] == b"\xff\xd8" else "image/png"
        parts.append({"inline_data": {"mime_type": mime,
                                      "data": base64.b64encode(image_png).decode("ascii")}})
        hist = ""
        if history:
            lines = []
            for idx, h in enumerate(history[-8:], 1):
                coord = ""
                if h.get("x") is not None and h.get("y") is not None:
                    coord = " @(%s,%s)" % (h.get("x"), h.get("y"))
                lines.append("%d. %s%s %s -> %s" % (
                    idx, h.get("action"), coord, h.get("arg") or "",
                    h.get("result") or ""))
            hist = "\n已做过的步骤：\n" + "\n".join(lines)
        uia_block = ""
        if ui_controls:
            uia_block = "\n当前前台窗口原生 UI 控件树（真实控件名与 0-1000 精准中心坐标，点按钮/输入框时优先采信）：\n" + ui_controls
        parts.append({"text": "目标：%s%s%s\n决定下一步动作。" % (goal or "", uia_block, hist)})
        # 提速：单步操控在自动/极速模式走快模型零思考（每步 ~1.5~2.2s，比强模型快 3 倍），仅「深度靠谱」模式启用强模型+轻思考
        gen = {"thinkingConfig": {"thinkingBudget": 256 if self.mode == "deep" else 0}, "maxOutputTokens": 512}
        try:
            out = self._call(parts, PLAN_SYSTEM, gen_extra=gen, tier="fast")
        except BrainError:
            return None
        if not out:
            return None
        valid_actions = (
            "open_app_or_file", "open_url", "click", "double_click",
            "right_click", "click_and_type", "type_text", "hotkey",
            "scroll", "drag", "wait", "done", "give_up",
        )
        try:
            data = json.loads(out[out.index("{"):out.rindex("}") + 1])
            action = str(data.get("action") or "").strip()
            if action not in valid_actions:
                return None

            def _coord(v):
                if v is None or v == "":
                    return None
                try:
                    return max(0, min(1000, int(round(float(v)))))
                except Exception:
                    return None

            return {
                "action": action,
                "arg": str(data.get("arg") or ""),
                "x": _coord(data.get("x")),
                "y": _coord(data.get("y")),
                "x2": _coord(data.get("x2")),
                "y2": _coord(data.get("y2")),
                "enter": bool(data.get("enter", False)),
                "say": str(data.get("say") or ""),
                "risk": "high" if str(data.get("risk")) == "high" else "normal",
            }
        except Exception:
            return None

    def ask_file_stream(self, file_info=None, question="", memory="", context="", on_delta=None):
        """拖拽文件直问（流式优先）：支持图片、原生 PDF 多模态与 Word/Excel/文本，
        回答简短清晰说人话。"""
        if not file_info or not file_info.get("ok"):
            raise BrainError("没有可读的文件内容")
        parts = []
        if memory:
            parts.append({"text": "背景记忆卡（供理解，不要复述）：\n" + memory})
        if context:
            parts.append({"text": context})
        kind = file_info.get("kind")
        if kind in ("image", "pdf") and file_info.get("data_bytes"):
            parts.append({"inline_data": {
                "mime_type": file_info.get("mime") or ("application/pdf" if kind == "pdf" else "image/jpeg"),
                "data": base64.b64encode(file_info["data_bytes"]).decode("ascii"),
            }})
            parts.append({"text": "文件名：%s\n用户的问题：%s" % (
                file_info.get("name", ""), question or "请用大白话帮我总结这份文件的重点。")})
        else:
            parts.append({"text": "文件名：%s\n文件内容：\n%s\n\n用户的问题：%s" % (
                file_info.get("name", ""),
                (file_info.get("text") or "")[:36000],
                question or "请用大白话帮我总结这份文件的重点。")})
        sys_p = (
            "你是用户的桌面伙伴 POYO。用户刚把一个文件拖给你看，请直接抓住核心回答问题。\n"
            "要求：讲人话、分点清晰、简洁利落（控制在 6–10 行以内，别长篇大论）、不要用 Markdown 符号（不用 ** 或 #）。"
        )
        gen = {"thinkingConfig": {"thinkingBudget": 0}, "maxOutputTokens": 800}
        if on_delta is not None and self._host:
            try:
                out = self._call_stream(parts, sys_p, timeout=45, gen_extra=gen, on_delta=on_delta, tier="fast")
                if out:
                    return out
            except BrainError:
                pass
        return self._call(parts, sys_p, timeout=45, gen_extra=gen, tier="fast")

    def ask_multi_screen_stream(self, images=None, question="", memory="", context="", on_delta=None):
        """按需智能上翻多屏看上下文（流式单笔直出）：接收按时间从上到下排序的 1~4 张连续截图，
        强制定位当前话题起点并过滤无关历史记录，零废话直答。"""
        imgs = [im for im in (images or []) if im]
        if not imgs:
            raise BrainError("没有可供查看的屏幕截图")
        parts = []
        if memory:
            parts.append({"text": "背景记忆卡（供理解，不要复述）：\n" + memory})
        if context:
            parts.append({"text": context})
        total = len(imgs)
        for idx, im in enumerate(imgs, 1):
            mime = "image/jpeg" if im[:2] == b"\xff\xd8" else "image/png"
            tag = "最上方（更早内容）" if idx == 1 and total > 1 else ("当前最底屏（最新画面）" if idx == total else "中间连续画面")
            parts.append({"text": "【第 %d/%d 屏 · %s】" % (idx, total, tag)})
            parts.append({"inline_data": {"mime_type": mime, "data": base64.b64encode(im).decode("ascii")}})
        parts.append({"text": "用户的问题/要求：%s" % (question or "请结合前面的上下文帮我梳理当前话题。")})
        sys_p = (
            "你是用户的桌面伙伴 POYO。上面是刚刚按需向上翻阅截下的 %d 张连续画面（按从早到晚、从上到下排列）。\n"
            "必须严格遵守以下 4 条规则：\n"
            "1) 【话题边界自动过滤】先从最底屏确认用户正在看的当前话题（例如当前这局狼人杀、这篇文档或这个讨论），"
            "然后向上追溯这一话题的起点；起点之前的无关旧聊天/其他日期回顾/毫不相干的内容（如别的杂事）一律自动忽略，绝不混进回答里！\n"
            "2) 如果用户是在请你帮写发言、回复或文案，直接输出可直接发送的纯净正文，不要加任何客套前缀或结尾操作提示；\n"
            "3) 如果用户是在请你梳理逻辑、总结前文或查细节，分点讲人话、重点清晰、不要用 Markdown 符号（不用 ** 或 #）；\n"
            "4) 看不清或画面里确实没有的，老实说明，绝不编造。" % total
        )
        gen = {"thinkingConfig": {"thinkingBudget": 0}, "maxOutputTokens": 1024}
        if on_delta is not None and self._host:
            try:
                out = self._call_stream(parts, sys_p, timeout=35, gen_extra=gen, on_delta=on_delta, tier="fast")
                if out:
                    return out
            except BrainError:
                pass
        return self._call(parts, sys_p, timeout=35, gen_extra=gen, tier="fast")

    def selection_magic(self, action="explain", text="", memory="", on_delta=None):
        """划词轻魔法：对选中文本秒出大白话解释 / 自然翻译 / 润色改写。"""
        text = (text or "").strip()
        if not text:
            raise BrainError("没有选中的文字")
        prompts = {
            "explain": (
                "你是 POYO。请用超级通俗的大白话解释下面这段选中的文字是什么意思，"
                "如果有专业术语或英文直接翻成白话，控制在 3-5 句话内，不要用 Markdown 符号。",
                "请用大白话解释这段话：\n" + text,
            ),
            "translate": (
                "你是专业且自然流畅的翻译助手。如果原文是外文就翻译成自然地道的简体中文；"
                "如果原文是中文就翻译成自然地道的英文。只输出译文，不要多余解释，不用 Markdown 符号。",
                "请翻译下面这段文字：\n" + text,
            ),
            "polish": (
                POLISH_SYSTEM,
                "修改要求：润色得更自然顺畅、简洁清晰，保留原意。\n\n原文：\n" + text,
            ),
        }
        sys_p, user_p = prompts.get(action, prompts["explain"])
        parts = []
        if memory:
            parts.append({"text": "背景记忆卡（供理解，不要复述）：\n" + memory})
        parts.append({"text": user_p})
        gen = {"thinkingConfig": {"thinkingBudget": 0}, "maxOutputTokens": 1024}
        if on_delta is not None and self._host:
            try:
                out = self._call_stream(parts, sys_p, timeout=25, gen_extra=gen, on_delta=on_delta)
                if out:
                    return out
            except BrainError:
                pass
        return self._call(parts, sys_p, timeout=25, gen_extra=gen)

    def _call_oneshot(self, parts, system, timeout=10, gen_extra=None, tier="fast"):
        """独立短连接单次调用（绝不抢占 self._conn_lock）：专供陪看后台使用，
        即使某帧网络抖动超时，也绝不阻塞主语音/打字问答一毫秒。"""
        import time as _time
        use_model = self._pick_model(tier)
        gen = {"temperature": 0.4}
        if gen_extra:
            gen.update(gen_extra)
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": gen,
        }
        payload = json.dumps(body).encode("utf-8")
        headers = {"Content-Type": "application/json", "x-goog-api-key": self.key}
        t0 = _time.time()
        data = None
        if self._host:
            conn = None
            try:
                conn = http.client.HTTPSConnection(self._host, 443, timeout=timeout)
                conn.request("POST", "/v1beta/models/%s:generateContent" % use_model, payload, headers)
                resp = conn.getresponse()
                raw = resp.read()
                if resp.status >= 400:
                    self._dump_raw(raw.decode("utf-8", "replace"))
                    raise BrainError("Gemini HTTP %s" % resp.status)
                data = json.loads(raw.decode("utf-8"))
            except BrainError:
                raise
            except Exception as e:
                raise BrainError("Gemini 陪看调用超时或失败: %r" % (e,))
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
        else:
            url = "%s/v1beta/models/%s:generateContent" % (self.base, use_model)
            req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
            except Exception as e:
                raise BrainError("Gemini 陪看调用超时或失败: %r" % (e,))
        out_txt = self._extract_text(data)
        self._record_usage_meta(
            data, latency_ms=int((_time.time() - t0) * 1000),
            model_used=use_model, fallback_chars=len(out_txt))
        return out_txt

    def watch_react(self, image_png=None, recent_notes=None, memory="", chat_context=""):
        """陪看模式短反应（独立连接 10s 超时绝不锁主语音 + 字幕锚定防乱叫人名 + 共享对话记忆）。"""
        if not image_png:
            return None
        parts = []
        if memory:
            parts.append({"text": "背景记忆卡（供你理解她，不要复述）：\n" + memory})
        if chat_context:
            parts.append({"text": "刚刚你们语音/文字聊过的内容（保持连贯，不要重复）：\n" + chat_context})
        mime = "image/jpeg" if image_png[:2] == b"\xff\xd8" else "image/png"
        parts.append({"inline_data": {"mime_type": mime,
                                      "data": base64.b64encode(image_png).decode("ascii")}})
        prompt = "看看最新画面（优先认准屏幕字幕栏里写的真名，没写名字就按外貌称呼绝不瞎猜），有新亮点就自然搭一句短话；没啥新变化就只回 SKIP。"
        if recent_notes:
            lines = "\n".join("- " + str(x) for x in recent_notes[-5:] if x)
            if lines:
                prompt = "刚刚陪看说过（别重复，保持剧情与人物称呼连贯）：\n%s\n\n%s" % (lines, prompt)
        parts.append({"text": prompt})
        gen = {"thinkingConfig": {"thinkingBudget": 0},
               "maxOutputTokens": 512,
               "temperature": 0.4}
        try:
            out = (self._call_oneshot(parts, WATCH_SYSTEM, timeout=10, gen_extra=gen, tier="fast") or "").strip()
        except BrainError:
            return None
        if not out:
            return None
        up = out.upper().strip(" .!。！'\"`")
        if up == "SKIP" or up.startswith("SKIP"):
            return None
        # 截断残句兜底：若极短（<=5字）且不以句末标点结尾，宁可静默跳过也绝不弹半截残字
        if len(out) <= 5 and out[-1] not in "。！？!?~～…」”\"":
            return None
        return out

    def list_models(self):
        """从 Gemini REST 接口拉取当前 Key 可用的 generateContent 模型列表。"""
        presets = [
            "gemini-2.5-flash",
            "gemini-2.5-pro",
            "gemini-2.5-flash-lite",
            "gemini-2.0-flash",
        ]
        found = []
        self.last_models_source = "fallback"
        self.last_models_error = ""
        try:
            url = "%s/v1beta/models?pageSize=100" % self.base
            req = urllib.request.Request(
                url, headers={"x-goog-api-key": self.key}, method="GET")
            with urllib.request.urlopen(req, timeout=12) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            for m in (data.get("models") or []):
                methods = m.get("supportedGenerationMethods") or []
                if "generateContent" not in methods:
                    continue
                name = str(m.get("name") or "")
                if name.startswith("models/"):
                    name = name[len("models/"):]
                if name.startswith("gemini-") and "embedding" not in name:
                    found.append(name)
            if found:
                self.last_models_source = "live"
        except Exception as e:
            self.last_models_error = str(e)
        out = []
        src = (sorted(found, reverse=True) if found else ([self.model] + presets))
        for m in src:
            if m and m not in out:
                out.append(m)
        return out[:35]

    def check_quota(self):
        """探测 Gemini API 连通性与延迟（带 1 次重试），并返回本地实时累计 Token 消耗及官方额度页链接。"""
        import time as _time
        usage = usage_store.get_summary("gemini")
        probe_model = self.fast_model or self.model or "gemini-2.5-flash"
        url = "%s/v1beta/models/%s" % (self.base, probe_model)
        last_http = None
        for attempt in range(2):
            if attempt:
                _time.sleep(0.5)
            t0 = _time.time()
            try:
                req = urllib.request.Request(
                    url, headers={"x-goog-api-key": self.key}, method="GET")
                with urllib.request.urlopen(req, timeout=10) as resp:
                    info = json.loads(resp.read().decode("utf-8"))
                ms = int((_time.time() - t0) * 1000)
                in_lim = info.get("inputTokenLimit")
                lim_txt = (" · 上下文 %dk" % (int(in_lim) // 1000)) if in_lim else ""
                return {
                    "ok": True,
                    "connected": True,
                    "latency_ms": ms,
                    "balance_text": "连接正常（%dms%s）· 已实时统计本机消耗，Google 账单在 AI Studio 查看" % (ms, lim_txt),
                    "billing_url": "https://aistudio.google.com/usage",
                    "usage": usage,
                }
            except urllib.error.HTTPError as e:
                last_http = e.code
                if e.code < 500:
                    break
            except Exception:
                last_http = None
        if last_http is not None:
            return {
                "ok": False,
                "connected": False,
                "latency_ms": None,
                "balance_text": "连接失败（HTTP %s，请检查 API Key 或模型名是否可用）" % last_http,
                "billing_url": "https://aistudio.google.com/usage",
                "usage": usage,
            }
        return {
            "ok": False,
            "connected": False,
            "latency_ms": None,
            "balance_text": "网络波动暂时没探通（实际对话会自动重试，可点下方再测一次）",
            "billing_url": "https://aistudio.google.com/usage",
            "usage": usage,
        }
