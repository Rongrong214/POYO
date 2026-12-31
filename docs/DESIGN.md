# POYO Design System (`DESIGN.md`)

> Single source of truth for POYO Desktop Settings & Floating UI — honoring **consistent spacing, type scale, restrained physics motion, complete UI states, and zero "AI slop"**.

---

## 1. Tech Stack Baseline (1 Component Baseline + 1 Motion Library)

| Layer | Approved Selection | Rationale |
|---|---|---|
| **Component Baseline** | **POYO Native Accessible Primitives** (Vanilla HTML/CSS/ESM + Radix-inspired ARIA/keyboard state machine + `madeofjelly` MIT icons + Sonner-style stacked toasts + `cmdk`-style `Ctrl+K` Quick Jump) | Native Electron renderer with 0-ms cold start, zero React bundler overhead, and minimal portable zip footprint. |
| **Motion Library** | **`anime.js` v4 ESM** (MIT, ~17 KB gzip, zero framework deps) | Drives spring number counters (`80ms`, `0 MB`), SVG ring strokes, staggered entrances, and micro-interactive visual gauges. |
| **Icons** | **`madeofjelly` (MIT)** unified dual-tone animated icons | Single icon language across all 6 skins; zero raw Windows system Emojis in UI chrome. |

---

## 2. Spacing Scale (Strict 4px Grid)

All padding, gaps, and margins MUST snap to this scale:

| Token | Value | Usage |
|---|---|---|
| `--sp-1` | `4px` | Micro badge padding, icon-to-label tight gap |
| `--sp-2` | `8px` | Chip gaps, compact control row spacing |
| `--sp-3` | `12px` | Inner sub-panel padding, grid gutter (dense) |
| `--sp-4` | `16px` | Standard card padding, section grid gutter |
| `--sp-5` | `20px` | Elevated stage card padding, modal padding |
| `--sp-6` | `24px` | Major section separation |

---

## 3. Type Scale (5 Crisp Levels)

| Token | Size | Weight | Line-Height | Usage |
|---|---|---|---|---|
| `--t-micro` | `11px` | `600` | `1.35` | Metric captions, status pills, keyboard hints (`Ctrl+K`) |
| `--t-meta` | `12px` | `500–600` | `1.45` | Short secondary hints (≤ 12 Chinese chars; details go into `?` tooltip) |
| `--t-body` | `13.5px` | `700` | `1.4` | Control row titles, card headers, pill buttons |
| `--t-title` | `15.5px` | `800` | `1.3` | Section headings, modal titles |
| `--t-hero` | `24px` | `900` | `1.05` | Visual gauge numbers (`80ms`, `10ms`, `25:00`, `0 MB`) |

**Anti-Clutter Rule ("以图代字")**:
- No explanatory paragraph > 18 Chinese characters exposed by default on settings cards.
- Replace behavioral explanations with **live visual micro-widgets** (mini bubble screen, live mosaic scan, animated audio equalizer, radial timer ring, 4-dot brush picker).
- Edge-case details belong in hover/focus `?` tooltips or collapsible drawers.

---

## 4. Motion Principles ("戒匀速 Linear")

- **NEVER use `linear` easing** for UI transitions or overlays (except continuous scan beams).
- **UI Pop & Card Settle**: `cubic-bezier(0.22, 1, 0.36, 1)` (Ease-Out Quart, `180ms–260ms`).
- **Tactile Switch & Spring Bounce**: `cubic-bezier(0.34, 1.56, 0.64, 1)` (`220ms`).
- **Reduced Motion**: Always honor `@media (prefers-reduced-motion: reduce)` by disabling keyframe loops and shortening transitions to `0.01ms`.

---

## 5. Six-Skin Native Palette Matrix (Scheme B)

| Skin ID | Name | Visual Pairing | Primary Accent | Secondary Accent | Primary Button Text / Icon |
|---|---|---|---|---|---|
| `a1` | 薄荷小岛 | 柔和双色胶囊 | `#2ea884` | `#e878a5` | `#ffffff` on `#2b9c7e` |
| `b1` | 复古像素 | 2px 硬描边像素 | `#d97736` | `#5b8c5a` | `#221d28` on pastel gradient |
| `b2` | 活页手帐 | 报刊虚线纸感 | `#4c9a83` | `#d97b97` | `#ffffff` on `var(--accent-deep)` |
| `b3` | 水晶扭蛋 | 3D 糖果微凸 | `#8a6ff0` | `#f072ad` | `#ffffff` on candy gradient |
| `c1` | 极光玻璃 | 浅色苹果磨砂留白 | `#5b7bfa` | `#e878a5` | `#ffffff` on `#5b7bfa→#8b7cf6` |
| `d1` | 波普贴布 | 2px 墨线硬阴影 | `#2858f0` | `#ff5d9e` | `#ffffff` on `#2858f0` |

*Hard rule: Never render pitch-black `#151517` / `#171923` primary buttons; always preserve ≥ 4.5:1 text & icon contrast.*

---

## 6. Mandatory Delivery Gate (Every Settings View)

Every shipped page or panel MUST include and pass verification for:
1. **Loading State**: Shimmer skeleton placeholders matching card geometry (no layout shift).
2. **Empty State**: Warm visual illustration/icon + 1-line guidance + 1 clear primary CTA.
3. **Error State**: Clear plain-language cause + 1-click Retry / Recovery button (never silent fail or raw internal IDs).
4. **Accessibility (A11y)**:
   - Proper `role="switch"`, `aria-checked`, `aria-label`, `role="dialog"` for `Ctrl+K` palette;
   - Full keyboard support (`Tab`, `Enter`/`Space`, `Esc` to close popovers/palette, `Ctrl+K` quick jump);
   - Visible `:focus-visible` ring (`2px solid var(--accent)`, `2px` offset);
   - `@media (prefers-reduced-motion: reduce)` compliance.
