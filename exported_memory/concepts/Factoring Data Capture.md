# Factoring Data Capture

## Agent memory

Factoring is receivables-based financing. HyperCred's data-capture exploration treats factoring information as relevant to facility eligibility, exposure, monitoring, and recovery decisions.

## What factoring is

A business sells or finances invoices through a factor. Recourse terms, debtor quality, invoice aging, and disputes all affect the risk and recovery picture.

## Proposed data model

- Separate a reusable facility/exposure base from factoring-specific details.
- Proposed factoring details include provider type, recourse and disclosure terms, advance rates, debtor concentration, credit insurance, pledge registration, and policy references.
- Treat these as design-exploration proposals; the note does not confirm that they are implemented fields or an approved API/schema.

## Receivables and debtor information

Proposed structured inputs include:

- Accounts-receivable aging
- Debtor and invoice identifiers
- Due dates
- Dispute flags
- Payment status

These inputs support eligibility, concentration, monitoring, and recovery analysis.

## Data sources

Data availability depends on the factor relationship:

- **Bank-held factoring:** Information may be available through internal systems.
- **External factor:** Information may need to come from customer disclosure, statements, or account data.

Confirm the source and reliability of external-factor data before relying on it in analysis.
