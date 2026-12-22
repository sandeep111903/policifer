# Specialist AI Assistant

## Agent memory

The HyperCred specialist assistant is a planned Pega case-aware chat interface for policy-grounded answers, guided follow-up, and reviewable drafts rather than autonomous credit decisions.

## How it works

The design places the assistant in specialist case work, where it uses active case context and approved policy evidence to answer questions, identify missing information, and prepare structured report or action drafts.

## Architecture decisions

- **Evidence is part of the interaction** — Answers are intended to show policy title, section, page, and source evidence, and to state when information is missing or ambiguous.
- **Actions remain behind specialist review** — Proposed recommendations, case notes, tasks, and proposal content are drafts. Explicit specialist approval precedes case-changing or customer-facing actions.
- **Governance is a user-facing requirement** — The design includes role-based access, sensitive-data masking, separation of AI-generated interpretation from source material, and an audit trail of context, evidence, drafts, approvals, and actions.
- **Workflow and model authority are separated** — The Pega implementation plan combines agentic assistance with governed case data, tools, deterministic rules, and approval flows instead of giving the conversational agent unrestricted authority.
