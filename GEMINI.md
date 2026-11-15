# Policifer Project Instructions & Rules

## Schema Stability (CRITICAL RULE)
> **Never change any database schema, API request/response schema, or DTO contract without prior consultation.**
> Services are implemented and integrated into the active Pega case management application. Any uncoordinated changes to API fields, table structures, or response formats will break the Pega case integration.

## Financial Ingestion Pipeline
- Multi-tenant architecture (`tenant_id`, `case_id`).
- Standardized canonical fields (33 fields) extracted from financial statements.
- Dynamic ratios calculated during aggregation.
- Pega uploads attachment files to S3 with naming convention: `<case_id>_<stem>_<timestamp>.<ext>`.

## Pega Rule Creation & Class Inheritance Governance (CRITICAL RULES)
1. **Prior Confirmation Required**: Always ask for user confirmation before creating any Pega rules, specifying the exact **Class Name** and **Ruleset / Branch Ruleset**.
2. **CTS Core Model Class Inheritance**:
   - Work classes (`OZQGVU-Financial_1-Work-*`) remain under the application work hierarchy.
   - Any new Integration (`Int-`) or Data (`Data-`) classes should preferably inherit from the embedded **CTS Core Model** classes: **`CTS-Int`** (for integration classes) and **`CTS-Data`** (for data classes), unless explicitly instructed otherwise (e.g., when `OZQGVU-Financial_1-Int-*` is explicitly approved).
3. **Zero Redundant or Duplicate Rules**:
   - Never create redundant or overlapping rules across rulesets or branch rulesets.
   - Strictly validate that multiple rules with the **same name** or **same label** are NEVER generated within the same ruleset or branch ruleset, as duplicate names/labels break Pega Constellation UI loading. Always audit existing rules before creating a new rule.
