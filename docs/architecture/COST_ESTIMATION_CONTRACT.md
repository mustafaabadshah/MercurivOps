# Cost Estimation Contract

## Canonical Models (`foundation/v3/pricing_intelligence.py`)

- `CostEstimationRequest`, `CostEstimationResult`
- `BillOfResources`, `BillOfResourcesItem`
- `PricingSource`, `PricingObservation`, `PricingTier`, `FreeAllowance`
- `UsageScenario`, `ResourceCostLineItem`, `CostUnknown`, `CostRange`
- `BudgetAssessment`, `BreakEvenResult`, `M48ComparativeExplorerHandoff` (`handoff_version="m48.handoff.v1"`)

## Persistence, HTTP APIs & Deep Agents

- Persistence: `CostEstimateRecord` in `foundation/store.py`
- HTTP endpoints in `foundation/app.py`:
  - `GET /workspaces/{workspace_id}/projects/{project_id}/costs`
  - `POST /workspaces/{workspace_id}/projects/{project_id}/costs/estimate`
  - `POST /workspaces/{workspace_id}/projects/{project_id}/costs/{estimate_id}/scenario`
  - `GET /workspaces/{workspace_id}/projects/{project_id}/costs/{estimate_id}/handoff`
  - `GET /workspaces/{workspace_id}/projects/{project_id}/costs/sources`
  - `POST /workspaces/{workspace_id}/projects/{project_id}/costs/refresh-pricing`
- Deep Agents tools in `foundation/agent_runtime/tool_adapter.py`:
  - `inspect_pricing_sources`, `inspect_bill_of_resources`, `estimate_engineering_cost`, `update_usage_scenario`, `compare_candidate_costs`, `export_m48_comparative_handoff`
- Workspace UI: `<CostPanel>` in `apps/web/components/workspace/cost-panel.tsx`.
