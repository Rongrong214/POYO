# POYO `skills/` 技能包目录规范（v1.0 约定 · v1.5 生态共建）

欢迎一起共建 POYO 技能生态！

POYO 的技能设计坚持 **「模型无关（Model-Agnostic）」** 与 **「安全优先（Safety-First）」** 两大原则：一个好用的技能包不该被绑定在某一家付费大模型上，无论用户选择 Google Gemini、DeepSeek、OpenAI 兼容接口还是本地 Ollama，只要装入技能包就能复用沉淀下来的高效工作流。

---

## 一、已内置的 3 个官方示范技能包（v1.0 开箱即用）

仓库已随首版附带 3 个覆盖不同运行模式的示范技能包，同好可直接照着抄模板：

| 技能 ID | 模式 | 风险等级 | 说明 |
| --- | --- | --- | --- |
| [`official-doc-gbt9704`](official-doc-gbt9704/SKILL.md) | `local_rule` | `normal` | 0.18 秒纯本地生成 GB/T 9704 国标公文 `.docx` 并直开 WPS/Word |
| [`long-thread-summary`](long-thread-summary/SKILL.md) | `playbook` | `read_only` | 按需智能上翻上下文（最多 3 屏 ＋ 话题边界过滤 ＋ 精准滚回原位） |
| [`game-avatar-roster`](game-avatar-roster/SKILL.md) | `hybrid` | `read_only` | 纯 CPU 零显卡本机角色头像图鉴比对（不含任何游戏版权图），认一次永远认不错新角色 |

---

## 二、技能包目录结构

每个独立技能放在 `skills/<skill-id>/` 下（`<skill-id>` 仅使用小写字母、数字与短横线 `-`）：

```text
skills/
├── README.md                      # 本规范文档
├── loader.py                      # 技能元数据发现与按需加载器
├── official-doc-gbt9704/          # 官方示范 ①（local_rule）
├── long-thread-summary/           # 官方示范 ②（playbook）
├── game-avatar-roster/            # 官方示范 ③（hybrid：纯 CPU 头像图鉴比对）
└── <skill-id>/                    # 你的新技能目录
    ├── skill.json                 # 必填：技能元数据、触发规则、风险等级与步骤声明
    ├── SKILL.md                   # 必填：给人类和 AI 大脑阅读的清晰使用说明与示例口令
    └── handler.py                 # 可选：纯本地规则或轻量 Python 处理函数（零显卡、无多余重依赖）
```

---

## 三、`skill.json` 标准字段说明

```json
{
  "id": "official-doc-gbt9704",
  "name": "国标公文排版直出",
  "version": "1.0.0",
  "author": "your-github-handle",
  "description": "将口述内容或草稿按 GB/T 9704 党政机关公文格式生成 .docx 并自动打开 WPS/Word",
  "mode": "local_rule",
  "risk_level": "normal",
  "requires_vision": false,
  "triggers": {
    "keywords": ["公文格式", "改成公文", "写一份通知", "起草请示"],
    "regex": "^(?:帮我|请)?(?:把.*改成|起草|写一份)(?:公文|通知|请示|报告)"
  },
  "inputs": {
    "text": "用户输入正文或待排版原文",
    "context": "可选的当前屏幕或剪贴板上下文"
  },
  "playbook": [
    "提取标题、主送机关、正文层级（一、/（一）/1./（1））与落款日期",
    "调用本地排版器生成标准 .docx（方正小标宋/黑体/仿宋/楷体层级与 28pt 行距）",
    "调用系统默认办公软件打开生成文件，同时备份纯文本至剪贴板"
  ],
  "fallback_tip": "若系统未安装 WPS/Word，将把生成的文件路径显示在气泡中方便手动打开"
}
```

### 关键枚举值

| 字段 | 可选值 | 说明 |
| --- | --- | --- |
| `mode` | `local_rule` | 纯本地毫秒级规则/工具直出，不绕大模型（v1.0 本地直通引擎已支持思路） |
| `mode` | `playbook` | 模型无关的轨迹经验包（v1.5 Trajectory Playbooks），指导任意大脑按最优步骤完成跨软件操作 |
| `mode` | `hybrid` | 本地前置准备 + 大脑轻量决策 + 本地收尾校验 |
| `risk_level` | `read_only` | 只读分析/看屏/总结，不修改任何本地文件或对外发送 |
| `risk_level` | `normal` | 常规本地读写（如打开软件、生成本地文档、写入剪贴板） |
| `risk_level` | `high_confirm` | **强制二次确认**：涉及删文件、对外发送、修改系统设置等不可逆动作，执行前必须弹出 UI 确认条 |

---

## 四、社区贡献安全红线（PR 必审，触碰即拒）

为了让每一位 POYO 用户安心把搭档留在桌面上，所有技能包必须严格遵守以下红线：

1. **严禁游戏代肝与反作弊绕过**：禁止向任何游戏窗口注入键鼠事件、自动刷本/挂机脚本、内存读取或反作弊对抗逻辑。游戏相关技能仅允许**纯只读看屏攻略与语音陪聊**。
2. **严禁破解人机验证（CAPTCHA）**：禁止包含滑块拖动、图形验证码识别、反爬绕过逻辑；遇到验证码必须立刻停手交还给用户手动操作。
3. **严禁社交软件违规自动化**：禁止针对微信 / QQ 等社交客户端编写自动群发、自动加好友、自动刷屏/抢红包等高封号风险脚本。
4. **严禁任何密钥或隐私硬编码**：技能包内不得包含 API Key、个人用户名路径（如 `C:\Users\xxx`）、私密代理地址或个人聊天数据。
5. **严禁静默弹窗与重度依赖**：默认遵循「轻薄本免显卡友好」原则，子进程必须无窗化（`CREATE_NO_WINDOW`），不引入 PyTorch / CUDA 等重型依赖。

---

## 五、如何提交你的第一个技能 PR

1. Fork 仓库并在 `skills/<skill-id>/` 下创建 `skill.json` 与 `SKILL.md`（如有本地逻辑再附 `handler.py`）。
2. 在 `SKILL.md` 里写清：**解决什么痛点**、**3 句典型口令**、**依赖说明**与**风险等级**。
3. 确认代码通过 `python -m py_compile` 检查，无个人路径/密钥残留。
4. 发起 Pull Request，并在描述中附上简短录屏或截图，标注适用场景即可！

> 随着 **v1.5 路线图**推进，POYO 将内置热加载 `skills/` 目录的技能加载器与后台可视化技能开关面板；现在按本规范提交的技能包将在 v1.5 无缝接入。
