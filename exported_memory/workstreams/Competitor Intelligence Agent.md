# Competitor Intelligence Agent

## Agent memory

The Competitor Intelligence Agent is a planned HyperCred component that collects cited public information on an applicant's competitors for the Specialist's credit review. It runs as an Azure AI agent with web search and informs the Specialist without scoring, recommending, or giving a credit opinion2.

The v1.0 design is written, but its corrected output schema has not yet been confirmed against the API.

## How it works

Pega calls the agent from a Specialist case with a JSON request holding the case ID, an as-of date, public applicant identifiers (sector code, region, revenue band, customer segments), known competitors tagged by source, and focus areas2.

The agent resolves each competitor to one legal entity, may add a few suggested peers, and returns a structured brief covering profile, market position, material events over 12 months, financial-health signals, legal and ESG issues, unverified signals, and a search log2.

Every finding carries a source, a date, and a verification level2.

Pega then runs deterministic checks (schema, citations, date window, negative-event verification, URL allow-list, audit storage), and the Specialist accepts or rejects each finding; only accepted findings reach the credit memo2.

### Azure setup

The generally available Web Search tool with forced tool use, a GPT-4.1 or GPT-5-class Azure OpenAI model, and the consulted source list returned in each response. A Bing Custom Search domain restriction is a later step2.

## Architecture decisions

- **Specialist controls the peer set** — a free model choice tends to pick well-known companies rather than the applicant's real competitors. Model-suggested peers stay flagged suggested and separate from confirmed competitors2.
- **No web-sourced benchmarks** — peer figures are returned only as published, with period and source. Most Dutch SME peers file abbreviated accounts, so web figures are thin and stale; benchmark ratios should come from licensed data such as Orbis, Graydon, or CBS2.
- **Public identifiers only** — web-search queries leave the Azure compliance boundary, so the agent receives no applicant financials, credit limits, internal ratings, or specialist notes. The applicant's public name is optional2.
- **Separate from the sector news agent** — competitor profiles and 12-month events are kept apart from a 30-day sector-headline brief with a different lookback and output2.
- **Agent informs, human decides** — approve or decline stays in Pega. The design cites the EU AI Act's high-risk treatment of credit scoring as the reason2.

## Verification tiers

Tier 1 covers filings, official registers, company releases, regulators, and rating agencies; tier 2 covers established press and bank sector research; tier 3 may only point to tier 1 or 2.

Negative events need one tier 1 source or two independent sources, otherwise they go to unverified signals2.

## Strict schema

Strict schema requires every key in required — an invalid_json_schema error occurred because a competitor object omitted suggestion_reason from required.

The v1.0 schema lists every key and sets additionalProperties: false on each object2.

## Go-live gate

Eight test cases cover identity ambiguity, a recent insolvency, an unverified rumour, an embedded prompt-injection, and run stability.

The target is zero hallucinated facts, with citation precision sampled by a specialist2.