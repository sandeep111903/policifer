# Standalone FDI (`fdi_core`) — UK & EU UI Design System and Accessibility Standard

> **Status**: **MANDATORY PRODUCT STANDARD** *(Applies to every React screen in FDI Studio, FDI Control Center, and the Embeddable SDK from Sprint 6 onward)*
> **Regulatory Baseline**: **WCAG 2.2 Level AA** · **EN 301 549** · **EU European Accessibility Act (EAA 2025)** · **UK Public Sector Bodies Accessibility Regulations**

---

## 1. Core Design Philosophy (Zero LLM Clutter)

Financial specialists and Credit Risk Officers in European and UK banks read dense tables for hours a day. Generic AI-generated dashboards fail in banking because they overload screens with gradients, decorative charts, tiny low-contrast badges, and nested cards. Every FDI screen must follow **GOV.UK / institutional European banking clarity**:

1. **One Primary Job Per Screen**: Never mix configuration, raw extraction editing, and approval sign-off on the same view.
2. **Generous Whitespace & Clear Visual Hierarchy**: 8 px spacing grid; max 2 content columns on standard pages (exception: 2-pane Spread Grid + PDF.js Viewer split in the Analyst Workbench); avoid nested cards-within-cards.
3. **Typography & Tabular Numerals**: Clean sans-serif (`Inter` or system UI stack), minimum `14px` body / `13px` dense table cells (`16px` preferred on forms), **mandatory `font-variant-numeric: tabular-nums`** and right-alignment on every monetary/ratio column so decimal points line up vertically.
4. **Restrained Institutional Palette**: Neutral slate/white canvas (`#FFFFFF` / `#F8FAFC`), single primary navy/indigo action color, muted semantic status tokens (**never rely on color alone** — always pair status with text label + icon: `PASS ✓`, `ADVISORY !`, `BREACH ✕`, `NEUTRAL —`).
5. **Visual Separation of Evidence vs. Policy**: Generic Neutral Health ratios stay visually clean and uncolored (pure numbers + multi-year trends). Policy Overlay thresholds appear only when toggled ON, clearly labeled with Policy Pack version and UWC clause citation.

---

## 2. Mandatory Accessibility Controls (WCAG 2.2 AA & EN 301 549)

| Requirement | Enforced Standard in Every Component |
|---|---|
| **Color Contrast** | Minimum **4.5:1** for normal text, **3:1** for large text (`>= 18pt` / `14pt bold`) and UI borders/focus rings (`WCAG 1.4.3 / 1.4.11`). |
| **Keyboard-First Navigation** | 100% of Spread Grid cells, Row Remap drawers, Conflict Cards, PDF jump links, DMN Simple Formula editors, and Approval actions operable via keyboard alone with visible `2px` focus rings (`WCAG 2.1.1 / 2.4.7 / 2.4.11`). Zero keyboard traps. |
| **Semantic HTML & ARIA** | Proper `<main>`, `<nav>`, `<header>`, `<th scope="col|row">`, `aria-live="polite"` for async job/warmup/overlay status updates, accessible modal focus trapping, and explicit `<label for>` on every input. |
| **Error & Validation Clarity** | Inline field errors + top error summary linking directly to each invalid input (`WCAG 3.3.1 / 3.3.3`); RFC 9457 Problem Details mapped to plain-English / localized specialist messages (never raw stack traces). |
| **Zoom, Reflow & Motion** | Usable at **200% browser zoom** and **400% reflow** on forms (`WCAG 1.4.4 / 1.4.10`); honors `prefers-reduced-motion`; minimum `24×24px` target size (`44×44px` on primary actions, `WCAG 2.5.8`). |
| **Automated Accessibility CI Gate** | Sprint 6 adds **`axe-core` / Playwright WCAG 2.2 AA** checks to CI—**zero Critical/Serious accessibility violations** allowed to merge. |

---

## 3. Role-Scoped Workspace Naming

- **FDI Studio** *(1st-line analyst workbench)*: `Financial Specialist` (Multi-Year Spread, PDF.js BBox Viewer, Row Remap, Conflict Cards, Carry-Over, Peer Override Review, Verified Snapshots).
- **FDI Control Center** *(replaces generic "Admin Studio")*: `Admin` (6-Tab Onboarding Wizard, 4-Endpoint AI & Warmup Panel, Neutral/Policy DMN Studio, Prompt Registry, Security/SBOM Monitor, KPIs).
- **Governance Inbox**: `Credit Risk Officer` (4-Eyes DMN / Policy Pack / Prompt / Synonym / Config Change approvals with visual diff & Impact Report).
- **Audit Workspace**: `Auditor` (Strict read-only WORM 5-W audit trail, hash-chain verifier, SBOM/CVE view, and audited compliance exports).
