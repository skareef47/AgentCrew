# Widescreen layout reference (from the user)

Target sizes for the AgentArena shell on standard monitors. Kept as a
reference only; the layout has not been changed to match it yet.

## 1. Widescreen region sizes

| UI region | Responsive rule | 1440×900 (laptop) | 1600×900 (16:9) | 1920×1080 (Full HD) | 2560×1440 (2K) |
|---|---|---|---|---|---|
| Outer viewport | 100vw × 100vh | 1440 × 900 | 1600 × 900 | 1920 × 1080 | 2560 × 1440 |
| Outer padding & gap | 12px (14px at 2K) | 12 | 12 | 12 | 14 |
| Left sidebar | clamp(240px, 19vw, 340px) | 274 × 876 | 304 × 876 | 340 × 1056 | 340 × 1412 |
| Top utility bar | 1fr × 52px (56px at 2K) | 1130 × 52 | 1260 × 52 | 1544 × 54 | 2178 × 56 |
| Workspace card (total) | 1fr × calc(100vh - 88px) | 1130 × 812 | 1260 × 812 | 1544 × 990 | 2178 × 1342 |
| ↳ Chat pane (inspector view) | 33% (1fr of 3fr) | 373 × 812 | 416 × 812 | 510 × 990 | 718 × 1342 |
| ↳ Right inspector pane | 67% (2fr of 3fr) | 756 × 812 | 843 × 812 | 1033 × 990 | 1459 × 1342 |
| ↳ Chat pane (sheet/board view) | 52% (1.1fr) | 588 × 812 | 655 × 812 | 803 × 990 | 1132 × 1342 |
| ↳ Right sheet/board pane | 48% (1fr) | 541 × 812 | 604 × 812 | 740 × 990 | 1045 × 1342 |

## 2. Fixed inner component sizes (do not stretch on widescreen)

| Component | Exact size | Notes |
|---|---|---|
| Pane header bars (# general, Team) | height 52px | identical across middle and right panes |
| Navigation tab strip (Messages, Boards…) | height 36px | 2px bottom active border |
| Bottom message composer | min-height 90px | 12px margin left, right, bottom |
| Sidebar + Create / Agents buttons | height 36px | flex: 1 each, 8px gap |
| Pinned agent avatars (Ob, byggy, news, sa) | 40 × 40px | 1:1 circle, 12px column gap |
| Channel row pill (# general) | height 32px | 8px border-radius |
| Top utility buttons (<, >, Search, Bell) | 32 × 32px | |
| Brain pill | height 32px | padding 0 12px |
| Chat message avatars | 28 × 28px | 1:1 circle |
| Live agent card (sa · Working) | max-width 320px | min-height 104px, 12px border-radius |
| Inspector TEAM pills | height 26px | padding 0 10px, 999px radius |
| Inspector TASK prompt box | min-height 54px | padding 12px 14px, 8px radius |
| Inspector "what it's doing" step cards | height 38px | 8px vertical gap, 2px left status |
