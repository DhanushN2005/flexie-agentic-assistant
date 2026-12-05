# FLEXIE OS v2.0 — Dashboard Design Specification

> Purpose: Recreate the supplied FLEXIE OS dashboard reference as a responsive, functional HTML/CSS/JavaScript page.
>
> Visual direction: premium futuristic AI operations console; deep navy/near-black surfaces; restrained glassmorphism; electric cyan, blue, violet, teal, and green accents.
>
> This document describes the visible design and a practical browser implementation. Values shown in the reference are illustrative demo data, not real system telemetry.

---

## 1. Design goals

- Recreate the overall composition, visual hierarchy, colors, spacing, and component styling of the reference image.
- Keep the interface implementable with standard HTML, CSS, and JavaScript.
- Use CSS gradients, borders, shadows, and SVG/CSS effects for the central AI orb rather than requiring WebGL or a 3D engine.
- Use responsive layouts: full dashboard on desktop, collapsible navigation and stacked cards on smaller screens.
- Make controls visibly interactive: navigation, time-range selector, chart tabs, quick-action buttons, notification control, and chat input.
- Ensure all text and chart labels remain readable against the dark background.

## 2. Page structure

The page is a full-viewport application shell with four main areas:

1. **Left sidebar** — brand, primary navigation, promotional panel, and system-online indicator.
2. **Top header** — global search, live status, notification badge, and user profile.
3. **Main dashboard canvas** — KPI cards, system health, central AI orb, performance chart, activity timeline, service table, storage card, and quick actions.
4. **Bottom AI prompt bar** — wide floating assistant input near the bottom of the main canvas.

### Suggested semantic HTML

```html
<div class="app-shell">
  <aside class="sidebar">...</aside>
  <main class="main-area">
    <header class="topbar">...</header>
    <section class="dashboard">
      <section class="kpi-grid">...</section>
      <section class="overview-grid">...</section>
      <section class="detail-grid">...</section>
      <form class="assistant-bar">...</form>
    </section>
  </main>
</div>
```

## 3. Desktop layout

Reference target: wide desktop canvas, approximately 1648 × 928 pixels (16:9-ish landscape).

- App background: full viewport, no page-level white margins.
- Sidebar: approximately 232 px wide; fixed to the left on desktop.
- Main area: fills remaining width.
- Header: approximately 88–104 px high, aligned with the main area.
- Main content horizontal padding: 22–26 px.
- KPI row: four equal-width cards with consistent gaps.
- Overview row: four visual zones:
  - System Health card: about 28% of the available row.
  - AI orb zone: about 25%.
  - Performance Trends card: about 25%.
  - Recent Activity card: about 18–20%.
- Detail row:
  - Active Services table: about 40%.
  - Storage Overview: about 25%.
  - Quick Actions: about 22%.
  - Remaining space can be used for breathing room or adjusted to fit the viewport.
- Assistant bar: centered under the dashboard content, width around 55–65% of the main area.
- Keep card heights visually balanced; avoid excessive empty gaps.

Use CSS Grid for the dashboard. Do not position every card with absolute coordinates; absolute positioning is appropriate only for decorative orb rings, glow effects, and background flourishes.

## 4. Visual system

### Color palette

| Token | Suggested value | Usage |
|---|---|---|
| `--bg` | `#050B1A` | Page background |
| `--bg-deep` | `#020617` | Sidebar / deep areas |
| `--surface` | `#0B1530` | Main cards |
| `--surface-2` | `#101C3A` | Elevated cards |
| `--border` | `rgba(91, 128, 210, .20)` | Card outlines |
| `--text` | `#F4F7FF` | Primary text |
| `--muted` | `#9AA9C8` | Secondary labels |
| `--cyan` | `#08D9F5` | Primary accent |
| `--blue` | `#168BFF` | CPU / chart accent |
| `--violet` | `#873BFF` | Memory / AI accent |
| `--teal` | `#00D6B0` | Storage / healthy state |
| `--green` | `#00E59B` | Success / online |
| `--orange` | `#FF9D2E` | Network accent / warning |

Use gradients sparingly. The interface should feel luminous, not saturated everywhere.

### Typography

- Recommended: `Inter`, `Manrope`, or a similar modern sans-serif.
- Brand title: 18–20 px, bold.
- Main card titles: 15–17 px, semibold.
- KPI values: 22–25 px, bold.
- Body text: 13–14 px.
- Supporting labels: 11–12 px, muted.
- Use tabular numerals for metric values where possible.
- Avoid tiny text below 11 px except decorative micro-labels.

### Shape, borders, and shadows

- Card radius: 16–20 px.
- Buttons and inputs: 12–16 px radius; pill shape for primary assistant actions.
- Card border: 1 px subtle blue/violet translucent border.
- Card background: dark navy with a very subtle diagonal or radial gradient.
- Shadow: soft dark drop shadow plus a restrained colored glow on highlighted elements.
- Use `backdrop-filter: blur(...)` only as a progressive enhancement; the page must remain readable without it.

Example:

```css
.panel {
  background: linear-gradient(145deg, rgba(15, 28, 58, .96), rgba(5, 13, 31, .98));
  border: 1px solid rgba(95, 135, 220, .20);
  border-radius: 18px;
  box-shadow: 0 14px 36px rgba(0, 0, 0, .24);
}
```

## 5. Component specifications

### 5.1 Sidebar

**Top brand block**
- Abstract geometric blue/cyan logo mark.
- Text: `FLEXIE OS`, version badge `v2.0`.
- Subtitle: `AI-Powered Business OS`.
- A thin divider separates the brand from navigation.

**Navigation**
- Items in this order:
  1. Dashboard
  2. System Health
  3. Analytics
  4. Agents
  5. Settings
  6. Logs
  7. Help
- Each item has a simple line icon and label.
- Active Dashboard item: bright blue-to-violet gradient, cyan left indicator, rounded rectangle.
- Inactive items: muted blue-gray text and icons; hover state brightens the text and adds a subtle surface.
- Use inline SVG icons or a consistent icon library. Do not use emoji as the primary UI icons.

**Promotional panel**
- Small bordered card near the lower sidebar.
- Headline: `Smarter. Faster. More Insightful.`
- Supporting text: `Powered by Flexie OS`.
- Decorative flowing cyan/violet wave lines near the bottom.
- Small `Learn More` link/button.

**System status**
- Bottom card with green status dot.
- Text: `System Online`.
- Uptime example: `Uptime: 24d 12h 34m`.

### 5.2 Top header

- Search input aligned left within the main area; placeholder `Search anything... (⌘ + K)`.
- Right-side controls:
  - Green dot and `Live` status pill.
  - Vertical divider.
  - Notification bell with red badge showing `3`.
  - Circular user initials avatar `DN`.
  - User label `Dhanush N` and dropdown chevron.
- Header background blends into the page background; use a subtle bottom border.
- Search should expand or focus on click and accept keyboard input.

### 5.3 KPI cards

Four cards across the top row:

| Card | Icon accent | Main value | Change |
|---|---|---:|---:|
| CPU Usage | Blue/cyan | 38.2% | +2.1% |
| Memory Usage | Violet | 62.4% | +1.3% |
| Disk Usage | Teal/green | 71.8% | +0.5% |
| Network I/O | Orange | 24.6 MB/s | +3.7% |

Each card contains:
- Icon on the left.
- Metric title.
- Large metric value.
- Small green trend indicator beneath the value.
- Compact sparkline at the right/bottom, drawn with SVG or CSS.
- Accent-tinted radial glow behind the chart.
- Keep card heights around 126–132 px on the desktop reference.

The KPI values and trends are sample values. In a real application, populate them from a telemetry API.

### 5.4 System Health panel

- Title row: heart/pulse icon, `System Health`, green `Healthy` pill.
- Large circular health gauge showing `92%` and `Overall Health`.
- Four checklist rows:
  - CPU & Memory — Healthy
  - Database Services — Healthy
  - API Endpoints — Healthy
  - Network — Healthy
- Each row uses a green check icon and right-aligned green status text.
- Footer trend: `+2% from last hour`.
- Add a subtle cyan wave/area shape at the card bottom using SVG or CSS.
- Gauge should be SVG-based or use `conic-gradient`; expose the percentage as text for accessibility.

### 5.5 Central AI orb

This is the visual focal point of the dashboard.

- Center a circular orb in the overview row.
- Orb diameter: approximately 220–260 px on a wide desktop.
- Layered circles:
  - Outer thin orbital rings in blue and violet.
  - Soft cyan/violet glow.
  - Dark inner sphere with a blue radial gradient.
  - Center brand mark.
  - Text `FLEXIE OS`.
  - Subtitle `Your Intelligent Control Center`.
- Add small glowing orbit nodes at different positions.
- Under the orb, show a gradient pill button:
  - Pulse icon.
  - `Ask me anything...`
  - Right arrow.
- Use CSS keyframes for slow orbital rotation and gentle glow pulsing. Keep animation subtle and respect `prefers-reduced-motion`.

Implementation note: build the orb with nested `<div>` elements and pseudo-elements, or inline SVG. No 3D library is required.

### 5.6 Performance Trends panel

- Title: `Performance Trends`, with small chart icon.
- Time range selector: `Last 24h`.
- Tabs: CPU, Memory, Disk, Network.
- Default active tab: CPU.
- Main chart:
  - Y-axis labels: 0%, 25%, 50%, 75%, 100%.
  - X-axis labels: 12AM, 6AM, 12PM, 6PM, 12AM.
  - Blue line with circular points and a translucent blue area fill.
  - Floating current-value badge: `38.2%`.
- Use Recharts, Chart.js, or a hand-built SVG chart. For a static HTML-only prototype, SVG is sufficient.
- Tabs should update the selected metric and displayed chart data when JavaScript is enabled.

### 5.7 Recent Activity panel

- Title: `Recent Activity`.
- `View All` action at top right.
- Vertical timeline with colored icon nodes and a thin connecting line.
- Sample entries:
  1. `2 min ago` — `New task executed successfully` — `Task ID: #48293`
  2. `5 min ago` — `Database synced` — `924 records updated`
  3. `8 min ago` — `Agent response completed` — `Response time: 1.2s`
  4. `12 min ago` — `System health check passed` — `All metrics normal`
- Use green, cyan, violet, and teal timeline markers.
- Keep timestamps and metadata muted; event titles should be high contrast.

### 5.8 Active Services table

- Title: `Active Services`, with green cube/server icon.
- Right-side `View All` link.
- Columns: Service, Status, Load, Response.
- Sample rows:

| Service | Status | Load | Response |
|---|---|---:|---:|
| API Gateway | Running | 99.9% | 12ms |
| Database | Running | 99.7% | 8ms |
| Agent Engine | Running | 98.4% | 15ms |
| Analytics Core | Running | 97.6% | 17ms |
| Notification Service | Running | 99.1% | 10ms |

- Each status includes a green dot and `Running`.
- Use compact row spacing, subtle separators, and a horizontally scrollable table on narrow screens.
- Do not imply these demo service metrics are connected to real infrastructure.

### 5.9 Storage Overview

- Title: `Storage Overview`.
- Circular gauge showing `68% Used`.
- Legend:
  - Used — 680 GB
  - Free — 320 GB
  - Total — 1 TB
- Small blue/violet trend line at the bottom.
- Use a CSS conic gradient or SVG ring.
- Make the units explicit and consistent.

### 5.10 Quick Actions

- Title: `Quick Actions` with lightning icon.
- Six square action tiles in a 3 × 2 grid:
  - Monitor
  - Analyze
  - Search
  - Assist
  - Code
  - Settings
- Each tile has a distinct but coordinated accent color and a large icon.
- Hover: slight lift, brighter border, soft glow.
- Click: invoke a real application action or show a clear placeholder response; do not leave controls inert.

### 5.11 Bottom AI assistant bar

- Wide pill-shaped input centered near the bottom of the main content.
- Cyan-to-violet border/glow.
- Left sparkle icon.
- Placeholder: `Ask Flexie OS anything...`
- Right circular send button with paper-plane icon.
- Form should accept text and submit on Enter or send-button click.
- On submit, display the user message in a conversation panel or connect to the existing assistant API.
- On mobile, make the bar full width with safe horizontal padding.

### 5.12 Background decoration

- Deep navy background with subtle radial blue glows.
- Very subtle abstract wave curves along the bottom edge, in blue and violet.
- Decorative elements must sit behind content and never reduce text contrast.
- Prefer CSS gradients or a lightweight inline SVG. Avoid large raster backgrounds.

## 6. Responsive behavior

### Large desktop (≥ 1440 px)
- Full sidebar visible.
- Four KPI cards in one row.
- Overview and detail grids use the multi-column layout described above.
- AI orb remains centered in its own grid area.

### Laptop / medium desktop (1024–1439 px)
- Sidebar may reduce to 200–216 px.
- KPI cards remain four columns if there is enough room; otherwise use two columns.
- Overview cards may reflow into two columns.
- Reduce orb diameter to about 200 px.
- Allow the activity panel to move to the next row if needed.

### Tablet (768–1023 px)
- Sidebar becomes collapsible or icon-only.
- KPI cards use two columns.
- Overview and detail sections use two columns.
- Orb can span a full row or sit above the chart.
- Assistant bar remains visible without covering content.

### Mobile (< 768 px)
- Sidebar becomes a slide-out drawer opened by a menu button.
- Header search may become an icon or full-width row.
- KPI cards use one or two columns depending on available width.
- All dashboard panels stack vertically.
- Orb scales down to 180–210 px.
- Tables scroll horizontally.
- Assistant bar becomes sticky at the bottom, with adequate page padding so it does not cover the last card.
- Avoid horizontal page overflow.

## 7. Interaction requirements

Implement these baseline behaviors in vanilla JavaScript:

- Sidebar navigation: update active item and show the corresponding section or placeholder view.
- Search: focusable input; optional `Ctrl/Cmd + K` shortcut.
- Notification bell: open a small notification popover or panel.
- User profile: open a dropdown.
- Performance tabs: switch active metric and chart data.
- Time range: change the selected range label and data set.
- Quick actions: show an action-specific toast or trigger the relevant module.
- AI orb / Ask button: focus the assistant input.
- Assistant form: accept and submit a prompt; show a demo response if no backend is connected.
- Mobile menu: open and close the sidebar drawer.
- Respect keyboard navigation and visible focus states.

## 8. Accessibility

- Use semantic landmarks: `header`, `nav`, `main`, `aside`, `section`, and `form`.
- Give icon-only buttons accessible names using `aria-label`.
- Provide text labels for gauges; do not communicate health or status by color alone.
- Ensure contrast for muted text and chart labels.
- Use `aria-current="page"` for the active navigation link.
- Make menus and tabs keyboard accessible.
- Add `prefers-reduced-motion` handling to disable or reduce orb and background animations.
- Use real buttons and inputs rather than clickable generic `<div>` elements.

## 9. Suggested implementation stack

A plain HTML version can use:
- `index.html`
- `styles.css`
- `app.js`
- Inline SVG for icons, gauges, sparklines, and charts.

Optional libraries:
- **Lucide** for consistent icons.
- **Recharts** or **Chart.js** if the project already uses React or a charting library.
- **Google Fonts** or locally hosted Inter/Manrope for typography.

Do not add a framework solely for decorative effects. The reference can be recreated with CSS Grid, Flexbox, SVG, and a small amount of JavaScript.

## 10. Suggested project structure

```text
flexie-dashboard/
├── index.html
├── css/
│   └── styles.css
├── js/
│   └── app.js
└── assets/
    └── (optional local logo and icon assets)
```

For a React/Next.js project, split the page into reusable components:

```text
components/
├── Sidebar
├── Topbar
├── KpiCard
├── SystemHealthCard
├── AiOrb
├── PerformanceChart
├── ActivityTimeline
├── ActiveServicesTable
├── StorageOverview
├── QuickActions
└── AssistantBar
```

## 11. Build order

1. Create the app shell, sidebar, and top header.
2. Define CSS variables, typography, panel styles, and responsive breakpoints.
3. Build the four KPI cards.
4. Build the system health gauge and active services table.
5. Build the AI orb using CSS/SVG.
6. Build the performance chart and activity timeline.
7. Add storage and quick-action cards.
8. Add the assistant bar and basic interactions.
9. Add responsive behavior and accessibility.
10. Replace all sample metrics with real API data only when backend endpoints are available.

## 12. Acceptance checklist

- [ ] Overall layout closely follows the reference composition.
- [ ] Dark navy theme and blue/violet/cyan accent palette are consistent.
- [ ] Sidebar, header, KPI row, overview row, detail row, and assistant bar are present.
- [ ] KPI cards contain values, trend labels, and sparklines.
- [ ] System health gauge reads 92% in the demo.
- [ ] AI orb is built with HTML/CSS/SVG and does not require a 3D engine.
- [ ] Performance chart has working metric tabs.
- [ ] Activity timeline contains the four sample events.
- [ ] Services table contains the five sample services.
- [ ] Storage gauge reads 68% and shows used/free/total values.
- [ ] Quick-action tiles respond to clicks.
- [ ] Search, profile, notifications, and assistant input have visible interactions.
- [ ] Layout works at desktop, tablet, and mobile widths.
- [ ] No horizontal overflow on mobile.
- [ ] Keyboard focus states and reduced-motion support are included.
- [ ] Demo metrics are clearly treated as mock data until connected to real services.

---

## 13. Important implementation note

Treat the supplied image as a visual reference, not as a pixel-perfect source of hidden behavior. The image does not specify real API contracts, chart history, authentication, service health logic, or assistant responses. Use the sample values and labels above for the visual prototype, and connect real data only after the relevant backend interfaces are defined.
