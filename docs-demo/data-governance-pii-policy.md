# Data Governance & PII Policy

Owner: Data Governance  
Policy Name: PII Access Policy

## Sensitive Data Classification

ContextIQ classifies customer contact attributes as **PII** (`sensitivity_class = pii`):

- `core.customers.email`: Customer primary email address (PII)
- `core.customers.phone`: Customer phone number (PII)

## Access & Query Controls

1. Never return raw `core.customers.email` or `core.customers.phone` values to external LLM
   prompts on free-tier providers.
2. Apply masking, hashing, or aggregation before exposing customer-level extracts.
3. Any metric referencing PII columns must have an approved owner and pass governance validation.

## Metric Approval Workflow

Metrics transition through `draft -> in_review -> approved -> deprecated`. Approval requires an
assigned owner, at least one registered source dataset, and a non-empty formula.
