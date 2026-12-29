# Contributing to POYO / 参与共建指南

Thank you for your interest in **POYO** — a lightweight, zero-GPU, privacy-first Windows desktop AI companion!  
欢迎参与 **POYO** 共建！无论是提一个 Bug 反馈、新增一种界面语言、贡献一个 `skills/` 技能包，还是提交代码 PR，都非常欢迎。

---

## 1. Quick Local Setup / 本地开发环境

POYO v1.0 is deliberately kept **pure CPU & lightweight** (only 3 Python runtime dependencies):

1. Python 3.10+ on Windows 10/11
2. Run `setup_venv.ps1` (installs `sounddevice`, `Pillow`, `edge-tts`)
3. Copy `config.example.json` to `config.json` (never commit `config.json`!)
4. Set your API key in Windows environment variables (or configure it inside POYO Settings → Brain & Quota)
5. Launch via `Start_POYO.bat`

If you modify files under `ui_electron/`:
- Edit source files in `ui_electron/main.js` or `ui_electron/renderer/*`
- Run `ui_electron/make_dist.ps1` (or sync updated files into `ui_electron/dist/Poyo/resources/app/`) and verify changes on a real Windows desktop.

---

## 2. Three Great Ways to Contribute / 三种最受欢迎的贡献方式

### A. Add a New Language Pack (`locales/`) / 新增界面语言
POYO uses a zero-build JSON i18n architecture:
1. Duplicate `ui_electron/renderer/locales/en.json` to `ui_electron/renderer/locales/<lang-code>.json` (e.g., `ja.json`, `ko.json`, `es.json`).
2. Translate the values inside `"phrases"` and `"dynamic"`.
3. Register the locale option in `ui_electron/renderer/i18n.js` and Settings → General → Language.

### B. Contribute a Skill Pack (`skills/`) / 贡献社区技能包
Check [`skills/README.md`](./skills/README.md) for the full manifest spec (`skill.json` + `SKILL.md` + optional local Python hooks).  
Great skill ideas:
- `local_rule`: Instant deterministic templates & formatting rules (like `official-doc-gbt9704`)
- `playbook`: Multi-step vision/desktop workflow instructions (like `long-thread-summary`)
- `hybrid`: Lightweight CPU local vision / helpers (like `game-avatar-roster`)

> **Copyright Rule**: Never commit third-party copyrighted game screenshots, character art, icons, or proprietary datasets into `skills/`. Keep user assets strictly in `%LOCALAPPDATA%\Poyo\`.

### C. Submit Bug Fixes & Core Improvements / 提交修复与核心增强
- **Safety Red Lines (Non-Negotiable)**:
  - Never inject mouse/keyboard input into fullscreen games (anti-cheat safe read-only vision only).
  - Never automate clicks/sends inside WeChat PC (read-only vision + draft assist only).
  - Never attempt to bypass CAPTCHAs or anti-bot verification gates.
  - Keep **Standby Zero-Cost**: never capture screenshots or call LLMs while idle.
  - All Windows subprocesses must remain windowless (`CREATE_NO_WINDOW`).

---

## 3. Pre-PR Privacy & Quality Checklist / 提交前自检清单

Before opening a Pull Request, please verify:
- [ ] No API keys, tokens, personal paths (`C:\Users\<name>`), `config.json`, `memory.txt`, `logs/`, or private screenshots are staged.
- [ ] Python files compile cleanly (`python -m py_compile ...`).
- [ ] Any Electron UI changes are synced to `ui_electron/make_dist.ps1` and tested in both **简体中文** and **English**.
- [ ] No unnecessary heavy dependencies (keep v1.x runnable on thin-and-light laptops without a discrete GPU).
