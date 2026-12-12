# Source evidence at audit entry

Branch and commit: codex/product-recovery adfd52d36c89ec74d1a9d212e0ab14a32ed8ee89

Remote names: none configured

Index changes: none

Recent history

```
adfd52d Rebuild shared workspace and connect authorized accounts
1c591dd Correct M63 chat persistence and connection governance
a7a3ef7 chore: establish sanitized MercurivOps recovery baseline
```

Working tree before R0. No deletions. SHA-256 covers the worktree bytes.

```
 M apps/desktop/tests/native_mage_workflow.py
 M apps/web/app/styles.css
 M apps/web/components/workspace/chat-view.tsx
 M apps/web/components/workspace/cloud-stop-operations.tsx
 M apps/web/components/workspace/local-deployment-operations.tsx
 M apps/web/components/workspace/mage-chat-operations.tsx
 M apps/web/components/workspace/patch-operations.tsx
 M apps/web/components/workspace/projects-view.tsx
 M apps/web/components/workspace/self-service-connections.tsx
 M apps/web/components/workspace/use-conversation.ts
 M apps/web/components/workspace/workload-restart-operations.tsx
 M apps/web/components/workspace/workspace-app.tsx
 M apps/web/components/workspace/workspace-shell.tsx
 M apps/web/components/workspace/workspace-views.tsx
 M apps/web/tests/account-workspace.spec.ts
 M apps/web/tests/backend-workspace.spec.ts
 M apps/web/tests/mage-workspace.spec.ts
 M apps/web/tests/workspace.spec.ts
 M docs/architecture/ACCOUNT_AUTHORIZATION.md
 M docs/milestones/ROADMAP.md
 M docs/product/PRODUCT_RECOVERY.md
 M foundation/account_routes.py
 M foundation/app.py
?? apps/web/components/workspace/approval-review.tsx
```

- apps/web/components/workspace/approval-review.tsx • 78cf39eecbf14dd6503c75d1bf694e321b8aabffe8db52368ac72d3cb07484a8
- apps/desktop/tests/native_mage_workflow.py • 13af3c20177e0e5d80c97ca88d5e525cd4ef6e6bf4249b7c9b790bfc1ebd1060
- apps/web/app/styles.css • fe66404fe83afa1e7b5aa2a7f13fcd7d74712fcb74d04e8efc3e7114999186cd
- apps/web/components/workspace/chat-view.tsx • 11378e6ab12c22ef09cf51ee2350996e4331467dd5b69d38de3d412ea39cc909
- apps/web/components/workspace/cloud-stop-operations.tsx • 0030edee74c819d929908b6e1e9a99a795399035e3401160ad8cd9647213d435
- apps/web/components/workspace/local-deployment-operations.tsx • 0a7598754b8732c42c1a01883e3058b657624447fc9d2f23fed725a435c01d46
- apps/web/components/workspace/mage-chat-operations.tsx • 56a2d45fbf4b300aa7fb624349611dd3529605f7969a72e5dcabb4d1acc8aaf2
- apps/web/components/workspace/patch-operations.tsx • 164c5f2dd02ea4a35ed2dd5ee9ff9a059b571c2609b38a7e2aa3a68991e6696d
- apps/web/components/workspace/projects-view.tsx • 6161ce1dffbd6609819f2e7fe1ac994febfe672a1298d658d35b71b51435e08e
- apps/web/components/workspace/self-service-connections.tsx • b83b1ccb0277b763e900ec06ea2f4f179425e3645bb76c5927e51b7393b95ae0
- apps/web/components/workspace/use-conversation.ts • 769dfbb7cf0f89804cab22e5337be30910f0f219365b587cf4ba30de0629bc5c
- apps/web/components/workspace/workload-restart-operations.tsx • daedfc48c524668d68795984484cdcff9d179ae73127cdf9474e502b7b058e5d
- apps/web/components/workspace/workspace-app.tsx • 9ea07421fd6c4bf6b12772ecac8d93d485acf2391a9666ccce61a42d1359f445
- apps/web/components/workspace/workspace-shell.tsx • c4eccf2b385a3481d6664e1a50e59c9714cd7a800f1eabfc47dda7b3843abf92
- apps/web/components/workspace/workspace-views.tsx • c9dba2baac298e98efc09af85dc38ff25736e6dfe776b92cec95a4b601afe5bb
- apps/web/tests/account-workspace.spec.ts • 1980e325173b7777673f50f56d91824d600ae20fbe983f51a71f3209e12a0fed
- apps/web/tests/backend-workspace.spec.ts • 47a713d3ded2ce41f9c6e3dd55a061d222de7dd55f6fb1c86d28c8653f10af7d
- apps/web/tests/mage-workspace.spec.ts • 70981f07c069e39486ed374479dd0e3e96fc19ac5dd5ac91794bbe4daf23f948
- apps/web/tests/workspace.spec.ts • 94331416d23609edd59c0a641af6cfb9f62e7f79d6f2d53e324aea0691f80922
- docs/architecture/ACCOUNT_AUTHORIZATION.md • cffbfacc7c5ab25a90fcd7e0d7957e076dc76e9d66a3213d8a44c9edc1b447b0
- docs/milestones/ROADMAP.md • f4dcdaa8dbc35d2987d6334c5654e4483fb38276456d9e10c21966be2bd4cd72
- docs/product/PRODUCT_RECOVERY.md • c35d74674cf95d3d00458aae258b26562a6f852aa6fe3b7a0fbc1a139f1848a0
- foundation/account_routes.py • 17a0551c9be449251b3bbff72ac8ae4cc0599c98604c7ab975d19f1f9264f427
- foundation/app.py • 376ec109c91d65459c25ff94bc45d8834520670a4a7b46124e00b20450d81963

## HTTP contract index

Method and relative route, handler, source span, handler identity. Child routers may add prefixes.

- GET `/health` → health (foundation/app.py:1013–1015)
- GET `/ready` → ready (foundation/app.py:1017–1024)
- GET `/health/runtime` → runtime_health (foundation/app.py:1026–1040)
- POST `/auth/register` → register (foundation/app.py:1049–1056)
- POST `/auth/login` → login (foundation/app.py:1065–1069)
- POST `/auth/native-session` → create_native_session (foundation/app.py:1082–1084)
- POST `/auth/native-session/register` → register_native_session (foundation/app.py:1086–1088)
- DELETE `/auth/native-session` → revoke_native_session (foundation/app.py:1090–1098)
- POST `/auth/logout` → logout (foundation/app.py:1100–1105)
- GET `/auth/github` → github_login (foundation/app.py:1107–1125)
- GET `/auth/github/callback` → github_callback (foundation/app.py:1127–1154)
- GET `/me` → me (foundation/app.py:1156–1168)
- POST `/workspaces` → create_workspace (foundation/app.py:1170–1190)
- GET `/workspaces` → workspaces (foundation/app.py:1192–1199)
- POST `/workspaces/{workspace_id}/model` → save_model_key (foundation/app.py:1201–1207)
- GET `/workspaces/{workspace_id}/model` → get_model_settings (foundation/app.py:1259–1262)
- PUT `/workspaces/{workspace_id}/model` → update_model_settings (foundation/app.py:1264–1291)
- GET `/workspaces/{workspace_id}/routes` → get_routes (foundation/app.py:1293–1296)
- PUT `/workspaces/{workspace_id}/routes` → update_routes (foundation/app.py:1298–1319)
- GET `/workspaces/{workspace_id}/overview` → workspace_overview (foundation/app.py:1321–1340)
- GET `/github/repositories` → github_repositories (foundation/app.py:1342–1348)
- GET `/workspaces/{workspace_id}/github/repositories` → workspace_github_repositories (foundation/app.py:1350–1357)
- POST `/workspaces/{workspace_id}/repositories` → connect_repo (foundation/app.py:1359–1385)
- GET `/workspaces/{workspace_id}/repositories` → repositories (foundation/app.py:1387–1394)
- POST `/workspaces/{workspace_id}/repositories/{repository_id}/index` → index (foundation/app.py:1396–1418)
- POST `/webhooks/github` → webhook (foundation/app.py:1420–1442)
- GET `/workspaces/{workspace_id}/conversations/{conversation_id}` → get_conversation (foundation/app.py:1496–1499)
- GET `/workspaces/{workspace_id}/conversations` → list_conversations (foundation/app.py:1501–1507)
- GET `/workspaces/{workspace_id}/conversation-history` → search_conversations (foundation/app.py:1509–1526)
- GET `/workspaces/{workspace_id}/conversations/{conversation_id}/messages` → conversation_messages (foundation/app.py:1549–1562)
- GET `/workspaces/{workspace_id}/chat` → chat_history (foundation/app.py:1564–1574)
- GET `/workspaces/{workspace_id}/control` → get_control (foundation/app.py:1640–1643)
- PUT `/workspaces/{workspace_id}/control` → update_control (foundation/app.py:1645–1661)
- POST `/workspaces/{workspace_id}/chat` → chat (foundation/app.py:1780–2180)
- POST `/workspaces/{workspace_id}/agent/run` → run_deep_agent (foundation/app.py:2182–2279)
- POST `/workspaces/{workspace_id}/agent/resume` → resume_deep_agent (foundation/app.py:2281–2363)
- GET `/workspaces/{workspace_id}/connectors/catalog` → connector_catalog (foundation/app.py:3048–3051)
- GET `/workspaces/{workspace_id}/connectors/instances` → list_connector_instances (foundation/app.py:3094–3143)
- GET `/workspaces/{workspace_id}/connectors/instances/{connector_id}/{target_id}` → get_connector_instance (foundation/app.py:3151–3154)
- GET `/workspaces/{workspace_id}/connectors/instances/{connector_id}/{target_id}/health` → check_connector_health (foundation/app.py:3156–3199)
- POST `/workspaces/{workspace_id}/connectors/instances/{connector_id}/{target_id}/{action}` → change_connector_instance (foundation/app.py:3234–3253)
- PUT `/workspaces/{workspace_id}/connectors/credentials/{connector_id}/{project_id}` → update_connector_credential (foundation/app.py:3283–3307)
- POST `/workspaces/{workspace_id}/connectors/invoke` → invoke_project_read (foundation/app.py:3417–3462)
- GET `/workspaces/{workspace_id}/conversations/{conversation_id}/connector-receipts` → conversation_connector_receipts (foundation/app.py:3464–3498)
- POST `/workspaces/{workspace_id}/mcp/disposable-workspace` → create_mcp_disposable_workspace (foundation/app.py:3525–3552)
- POST `/workspaces/{workspace_id}/mcp/mutations/propose` → propose_mcp_mutation (foundation/app.py:3554–3651)
- POST `/workspaces/{workspace_id}/mcp/mutations/{op_id}/approve` → approve_mcp_mutation (foundation/app.py:3653–3694)
- POST `/workspaces/{workspace_id}/mcp/mutations/{op_id}/execute` → execute_mcp_mutation (foundation/app.py:3696–3792)
- POST `/workspaces/{workspace_id}/mcp/mutations/{op_id}/reconcile` → reconcile_mcp_mutation (foundation/app.py:3794–3840)
- GET `/workspaces/{workspace_id}/mcp/mutations/{op_id}` → get_mcp_mutation (foundation/app.py:3842–3853)
- POST `/workspaces/{workspace_id}/connectors/knowledge/{action}` → update_knowledge_instance (foundation/app.py:3914–3932)
- POST `/workspaces/{workspace_id}/connectors/github/{repository_id}/connect` → connect_github_instance (foundation/app.py:3934–3966)
- POST `/workspaces/{workspace_id}/connectors/github/{repository_id}/revoke` → revoke_github_instance (foundation/app.py:3968–3981)
- GET `/workspaces/{workspace_id}/connectors/github/{repository_id}/inventory` → github_connector_inventory (foundation/app.py:3983–4035)
- GET `/workspaces/{workspace_id}/connectors/local-agent/{device_id}/inventory` → connector_device_inventory (foundation/app.py:4062–4065)
- GET `/workspaces/{workspace_id}/connectors/local-agent/{device_id}/snapshot` → connector_device_snapshot (foundation/app.py:4093–4133)
- POST `/workspaces/{workspace_id}/projects/onboard-url` → onboard_project_url (foundation/app.py:4135–4190)
- GET `/workspaces/{workspace_id}/projects` → list_projects (foundation/app.py:4192–4204)
- GET `/workspaces/{workspace_id}/projects/{project_id}` → get_project (foundation/app.py:4206–4231)
- POST `/workspaces/{workspace_id}/projects/{project_id}/sources/{source_id}/select` → select_project_source (foundation/app.py:4273–4287)
- GET `/workspaces/{workspace_id}/projects/{project_id}/directory-grants` → list_project_directory_grants (foundation/app.py:4289–4304)
- GET `/workspaces/{workspace_id}/projects/{project_id}/intelligence` → get_project_intelligence (foundation/app.py:4306–4339)
- GET `/workspaces/{workspace_id}/projects/{project_id}/requirements` → get_project_requirements (foundation/app.py:4393–4406)
- POST `/workspaces/{workspace_id}/projects/{project_id}/requirements/extract` → extract_project_requirements (foundation/app.py:4408–4432)
- POST `/workspaces/{workspace_id}/projects/{project_id}/requirements/confirm` → confirm_project_requirements (foundation/app.py:4434–4455)
- GET `/workspaces/{workspace_id}/projects/{project_id}/requirements/revisions` → list_project_requirement_revisions (foundation/app.py:4457–4479)
- GET `/workspaces/{workspace_id}/projects/{project_id}/requirements/handoff` → export_project_requirements_handoff (foundation/app.py:4481–4491)
- GET `/workspaces/{workspace_id}/projects/{project_id}/architectures` → list_project_architectures (foundation/app.py:4535–4550)
- POST `/workspaces/{workspace_id}/projects/{project_id}/architectures/generate` → generate_project_architectures (foundation/app.py:4552–4593)
- GET `/workspaces/{workspace_id}/projects/{project_id}/architectures/{generation_id}` → get_project_architecture_generation (foundation/app.py:4595–4612)
- GET `/workspaces/{workspace_id}/projects/{project_id}/architectures/{generation_id}/candidates/{candidate_id}` → get_project_architecture_candidate (foundation/app.py:4614–4630)
- GET `/workspaces/{workspace_id}/projects/{project_id}/architectures/{generation_id}/candidates/{candidate_id}/handoff` → export_project_architecture_handoff (foundation/app.py:4632–4662)
- GET `/workspaces/{workspace_id}/projects/{project_id}/pipelines` → list_project_pipelines (foundation/app.py:4699–4716)
- POST `/workspaces/{workspace_id}/projects/{project_id}/pipelines/enumerate` → enumerate_project_pipelines (foundation/app.py:4718–4754)
- GET `/workspaces/{workspace_id}/projects/{project_id}/pipelines/{generation_id}/candidates/{candidate_id}` → get_project_pipeline_candidate (foundation/app.py:4756–4779)
- GET `/workspaces/{workspace_id}/projects/{project_id}/pipelines/{generation_id}/candidates/{candidate_id}/handoff` → export_project_pipeline_handoff (foundation/app.py:4781–4804)
- GET `/workspaces/{workspace_id}/projects/{project_id}/evaluations` → list_project_evaluations (foundation/app.py:4843–4863)
- POST `/workspaces/{workspace_id}/projects/{project_id}/evaluations/run` → run_project_evaluation (foundation/app.py:4865–4902)
- POST `/workspaces/{workspace_id}/projects/{project_id}/evaluations/{evaluation_id}/rerank` → rerank_project_evaluation (foundation/app.py:4904–4943)
- GET `/workspaces/{workspace_id}/projects/{project_id}/evaluations/{evaluation_id}/candidates/{candidate_id}/handoff` → export_project_m46_handoff (foundation/app.py:4945–4979)
- GET `/workspaces/{workspace_id}/projects/{project_id}/artifacts` → list_project_artifacts (foundation/app.py:5018–5044)
- POST `/workspaces/{workspace_id}/projects/{project_id}/artifacts/compile` → compile_project_artifacts (foundation/app.py:5046–5094)
- GET `/workspaces/{workspace_id}/projects/{project_id}/artifacts/{bundle_id}/export` → export_project_artifact_bundle (foundation/app.py:5096–5122)
- GET `/workspaces/{workspace_id}/projects/{project_id}/artifacts/{bundle_id}/handoff` → export_project_m47_handoff (foundation/app.py:5124–5157)
- GET `/workspaces/{workspace_id}/projects/{project_id}/costs/sources` → list_project_pricing_sources (foundation/app.py:5191–5196)
- POST `/workspaces/{workspace_id}/projects/{project_id}/costs/refresh-pricing` → refresh_project_pricing_sources (foundation/app.py:5198–5204)
- GET `/workspaces/{workspace_id}/projects/{project_id}/costs` → list_project_cost_estimates (foundation/app.py:5206–5218)
- POST `/workspaces/{workspace_id}/projects/{project_id}/costs/estimate` → estimate_project_cost (foundation/app.py:5220–5282)
- POST `/workspaces/{workspace_id}/projects/{project_id}/costs/{estimate_id}/scenario` → update_project_cost_scenario (foundation/app.py:5284–5305)
- GET `/workspaces/{workspace_id}/projects/{project_id}/costs/{estimate_id}/handoff` → export_project_m48_handoff (foundation/app.py:5329–5350)
- GET `/workspaces/{workspace_id}/projects/{project_id}/comparisons` → list_project_comparisons (foundation/app.py:5409–5421)
- POST `/workspaces/{workspace_id}/projects/{project_id}/comparisons` → create_project_comparison (foundation/app.py:5423–5463)
- POST `/workspaces/{workspace_id}/projects/{project_id}/comparisons/{comparison_id}/preferences` → update_comparison_preferences_route (foundation/app.py:5465–5493)
- POST `/workspaces/{workspace_id}/projects/{project_id}/comparisons/{comparison_id}/scenario` → update_comparison_scenario_route (foundation/app.py:5495–5523)
- GET `/workspaces/{workspace_id}/projects/{project_id}/decisions` → list_project_decisions (foundation/app.py:5525–5539)
- POST `/workspaces/{workspace_id}/projects/{project_id}/decisions/select` → select_project_decision (foundation/app.py:5541–5576)
- GET `/workspaces/{workspace_id}/projects/{project_id}/decisions/{decision_id}/package` → export_project_decision_package (foundation/app.py:5578–5604)
- GET `/workspaces/{workspace_id}/projects/{project_id}/decisions/{decision_id}/handoff` → export_project_m49_handoff (foundation/app.py:5606–5621)
- GET `/workspaces/{workspace_id}/projects/{project_id}/workflow` → get_project_workflow (foundation/app.py:5623–5644)
- POST `/workspaces/{workspace_id}/projects/{project_id}/workflow/recommend` → run_project_recommendation_workflow (foundation/app.py:5646–5708)
- GET `/workspaces/{workspace_id}/projects/{project_id}/workflow/{workflow_id}/handoff` → export_project_m50_handoff (foundation/app.py:5710–5734)
- POST `/workspaces/{workspace_id}/pipelines/synthesize` → synthesize_pipelines (foundation/app.py:5736–5746)
- GET `/workspaces/{workspace_id}/capabilities` → list_v3_capabilities (foundation/app.py:5748–5751)
- GET `/workspaces/{workspace_id}/knowledge/catalogue` → list_knowledge_catalogue (foundation/app.py:5773–5792)
- POST `/workspaces/{workspace_id}/knowledge/refresh` → trigger_knowledge_refresh (foundation/app.py:5794–5802)
- GET `/workspaces/{workspace_id}/knowledge/{technology}` → lookup_v3_knowledge (foundation/app.py:5804–5811)
- GET `/workspaces/{workspace_id}/research/providers` → list_research_providers (foundation/app.py:5817–5821)
- POST `/workspaces/{workspace_id}/research/query` → run_workspace_research (foundation/app.py:5823–5832)
- POST `/workspaces/{workspace_id}/devices/enroll/start` → enroll_device_start (foundation/app.py:5852–5868)
- POST `/workspaces/{workspace_id}/devices/enroll/complete` → enroll_device_complete (foundation/app.py:5870–5905)
- GET `/workspaces/{workspace_id}/devices` → list_devices (foundation/app.py:5907–5924)
- POST `/workspaces/{workspace_id}/devices/{device_id}/revoke` → revoke_device (foundation/app.py:5926–5935)
- POST `/workspaces/{workspace_id}/devices/{device_id}/grants` → create_device_grant (foundation/app.py:5937–5962)
- POST `/workspaces/{workspace_id}/devices/{device_id}/grants/{grant_id}/revoke` → revoke_device_grant (foundation/app.py:5964–5974)
- POST `/workspaces/{workspace_id}/devices/{device_id}/operations` → queue_device_operation (foundation/app.py:5976–6046)
- POST `/workspaces/{workspace_id}/devices/{device_id}/operations/{op_id}/approve` → approve_local_patch (foundation/app.py:6138–6170)
- GET `/workspaces/{workspace_id}/devices/{device_id}/operations/{op_id}` → get_device_operation (foundation/app.py:6172–6192)
- GET `/workspaces/{workspace_id}/conversations/{conversation_id}/commands` → conversation_commands (foundation/app.py:6266–6276)
- GET `/workspaces/{workspace_id}/conversations/{conversation_id}/operations` → conversation_operations (foundation/app.py:6308–6318)
- POST `/devices/{device_id}/heartbeat` → device_heartbeat (foundation/app.py:6320–6411)
- POST `/devices/{device_id}/operations/{op_id}/result` → device_operation_result (foundation/app.py:6413–6508)
- GET `/workspaces/{workspace_id}/repositories/{repository_id}/plans` → list_plans (foundation/app.py:6530–6538)
- POST `/workspaces/{workspace_id}/plans` → create_plan (foundation/app.py:6540–6556)
- POST `/workspaces/{workspace_id}/plans/{plan_id}/approve` → approve_plan (foundation/app.py:6570–6580)
- POST `/workspaces/{workspace_id}/plans/{plan_id}/cancel` → cancel_repository_plan (foundation/app.py:6582–6592)
- POST `/workspaces/{workspace_id}/plans/{plan_id}/advance` → advance_plan (foundation/app.py:6594–6624)
- GET `/workspaces/{workspace_id}/repositories/{repository_id}/intelligence` → repository_intelligence (foundation/app.py:6626–6638)
- POST `/workspaces/{workspace_id}/repositories/{repository_id}/diagnose` → diagnose_repository (foundation/app.py:6640–6652)
- POST `/workspaces/{workspace_id}/plans/{plan_id}/publish-pr` → publish_plan_pr (foundation/app.py:6654–6696)
- GET `/workspaces/{workspace_id}/plans/{plan_id}/verify` → verify_plan_pr (foundation/app.py:6698–6705)
- GET `/workspaces/{workspace_id}/cloud/connections` → list_cloud_connections (foundation/app.py:6707–6737)
- POST `/workspaces/{workspace_id}/cloud/connections` → create_cloud_connection (foundation/app.py:6739–6767)
- GET `/workspaces/{workspace_id}/deployments` → list_deployments (foundation/app.py:6769–6787)
- POST `/workspaces/{workspace_id}/deployments` → create_deployment (foundation/app.py:6789–6837)
- POST `/workspaces/{workspace_id}/deployments/{deployment_id}/approve` → approve_deployment (foundation/app.py:6839–6855)
- POST `/workspaces/{workspace_id}/deployments/{deployment_id}/rollback` → rollback_deployment (foundation/app.py:6857–6865)
- POST `/workspaces/{workspace_id}/deployments/{deployment_id}/cancel` → cancel_deployment_plan (foundation/app.py:6867–6883)
- GET `/workspaces/{workspace_id}/automations` → list_automations (foundation/app.py:6885–6902)
- POST `/workspaces/{workspace_id}/automations` → create_automation (foundation/app.py:6904–6930)
- GET `/workspaces/{workspace_id}/incidents` → list_incidents (foundation/app.py:6932–6950)
- POST `/workspaces/{workspace_id}/incidents` → create_incident (foundation/app.py:6952–6978)
- GET `/workspaces/{workspace_id}/usage` → workspace_usage (foundation/app.py:6980–7000)
- GET `/workspaces/{workspace_id}/audit` → list_audit_events (foundation/app.py:7002–7020)
- GET `/workspaces/{workspace_id}/audit/verify` → verify_workspace_audit (foundation/app.py:7022–7025)
- GET `/use-cases` → get_use_cases (foundation/app.py:7027–7029)
- GET `/tools` → get_tools (foundation/app.py:7031–7033)
- GET `/workspaces/{workspace_id}/agent-runs` → list_agent_runs (foundation/app.py:7035–7052)
- GET `/workspaces/{workspace_id}/evaluations/run` → run_evaluations (foundation/app.py:7054–7057)
- GET `/workspaces/{workspace_id}/release-gate` → release_gate (foundation/app.py:7059–7080)
- GET `/workspaces/{workspace_id}/tokens` → list_tokens (foundation/app.py:7082–7098)
- POST `/workspaces/{workspace_id}/tokens` → create_token (foundation/app.py:7100–7126)
- POST `/workspaces/{workspace_id}/tokens/{token_id}/revoke` → revoke_token (foundation/app.py:7128–7136)
- GET `/workspaces/{workspace_id}/mcp` → list_mcp (foundation/app.py:7138–7153)
- POST `/workspaces/{workspace_id}/mcp` → register_mcp (foundation/app.py:7155–7181)
- GET `/ecosystem/adapters` → ecosystem_adapters (foundation/app.py:7183–7185)
- POST `/workspaces/{workspace_id}/operate/analyze-logs` → operate_analyze_logs (foundation/app.py:7187–7208)
- POST `/workspaces/{workspace_id}/incidents/{incident_id}/runbook` → operate_execute_runbook (foundation/app.py:7210–7239)
- POST `/workspaces/{workspace_id}/operate/release-notes` → operate_release_notes (foundation/app.py:7241–7249)
- POST `/workspaces/{workspace_id}/operate/smoke-check` → operate_smoke_check (foundation/app.py:7251–7258)
- POST `/workspaces/{workspace_id}/repositories/{repository_id}/secure/remediate` → secure_remediate (foundation/app.py:7260–7268)
- POST `/workspaces/{workspace_id}/database/verify-backup` → verify_backup (foundation/app.py:7270–7279)
- GET `/workspaces/{workspace_id}/finops/analyze` → finops_analyze (foundation/app.py:7281–7290)
- POST `/workspaces/{workspace_id}/repositories/{repository_id}/runbook` → living_runbook (foundation/app.py:7292–7301)
- GET `/workspaces/{workspace_id}/projects/{project_id}/github/status` → github_project_status (foundation/app.py:7519–7566)
- POST `/workspaces/{workspace_id}/projects/{project_id}/github/proposals` → create_github_proposal_endpoint (foundation/app.py:7568–7612)
- GET `/workspaces/{workspace_id}/projects/{project_id}/github/proposals` → list_github_proposals_endpoint (foundation/app.py:7614–7633)
- POST `/workspaces/{workspace_id}/projects/{project_id}/github/proposals/{proposal_id}/approve` → approve_github_proposal_endpoint (foundation/app.py:7635–7654)
- POST `/workspaces/{workspace_id}/projects/{project_id}/github/proposals/{proposal_id}/execute` → execute_github_proposal_endpoint (foundation/app.py:7656–7748)
- GET `/workspaces/{workspace_id}/projects/{project_id}/github/runs/{run_id}/logs` → github_run_logs_endpoint (foundation/app.py:7750–7761)
- POST `/workspaces/{workspace_id}/projects/{project_id}/github/runs/{run_id}/{action}` → github_workflow_action_endpoint (foundation/app.py:7763–7802)
- GET `/workspaces/{workspace_id}/projects/{project_id}/github/m51-handoff` → github_m51_handoff_endpoint (foundation/app.py:7804–7815)
- GET `/workspaces/{workspace_id}/projects/{project_id}/jenkins/status` → jenkins_project_status (foundation/app.py:7897–7928)
- POST `/workspaces/{workspace_id}/projects/{project_id}/jenkins/connect` → connect_jenkins_controller (foundation/app.py:7930–7955)
- POST `/workspaces/{workspace_id}/projects/{project_id}/jenkins/revoke` → revoke_jenkins_controller (foundation/app.py:7957–7968)
- POST `/workspaces/{workspace_id}/projects/{project_id}/jenkins/proposals` → create_jenkins_proposal_endpoint (foundation/app.py:7970–7992)
- GET `/workspaces/{workspace_id}/projects/{project_id}/jenkins/proposals` → list_jenkins_proposals_endpoint (foundation/app.py:7994–8013)
- POST `/workspaces/{workspace_id}/projects/{project_id}/jenkins/proposals/{proposal_id}/approve` → approve_jenkins_proposal_endpoint (foundation/app.py:8015–8029)
- POST `/workspaces/{workspace_id}/projects/{project_id}/jenkins/proposals/{proposal_id}/execute` → execute_jenkins_proposal_endpoint (foundation/app.py:8031–8099)
- GET `/workspaces/{workspace_id}/projects/{project_id}/jenkins/builds/{build_number}/evidence` → jenkins_build_evidence_endpoint (foundation/app.py:8101–8117)
- GET `/workspaces/{workspace_id}/projects/{project_id}/jenkins/m52-handoff` → jenkins_m52_handoff_endpoint (foundation/app.py:8119–8123)
- POST `/workspaces/{workspace_id}/projects/{project_id}/azure-cloud/connections` → create_azure_connection (foundation/app.py:8174–8194)
- POST `/workspaces/{workspace_id}/projects/{project_id}/azure-cloud/connections/{connection_id}/verify` → verify_azure_connection (foundation/app.py:8196–8223)
- POST `/workspaces/{workspace_id}/projects/{project_id}/kube/connections/{connection_id}/diagnose` → diagnose_kube_workload (foundation/app.py:8283–8299)
- POST `/workspaces/{workspace_id}/projects/{project_id}/helm/generate` → helm_generate (foundation/app.py:8301–8309)
- POST `/workspaces/{workspace_id}/projects/{project_id}/helm/inspect` → helm_inspect (foundation/app.py:8311–8319)
- POST `/workspaces/{workspace_id}/projects/{project_id}/helm/release-plan` → helm_release_plan (foundation/app.py:8321–8330)
- POST `/workspaces/{workspace_id}/projects/{project_id}/gitops/drift` → gitops_drift (foundation/app.py:8332–8341)
- POST `/workspaces/{workspace_id}/projects/{project_id}/gitops/change/prepare` → gitops_change_prepare (foundation/app.py:8343–8352)
- POST `/workspaces/{workspace_id}/projects/{project_id}/gitops/proposal` → create_gitops_proposal_endpoint (foundation/app.py:8354–8389)
- POST `/workspaces/{workspace_id}/projects/{project_id}/azure-cloud/connections/{connection_id}/resources/{action}` → azure_inventory_action (foundation/app.py:8391–8432)
- POST `/workspaces/{workspace_id}/projects/{project_id}/gcp/connections` → create_gcp_connection (foundation/app.py:8459–8479)
- POST `/workspaces/{workspace_id}/projects/{project_id}/gcp/connections/{connection_id}/verify` → verify_gcp_connection (foundation/app.py:8481–8508)
- POST `/workspaces/{workspace_id}/projects/{project_id}/gcp/connections/{connection_id}/resources/{action}` → gcp_inventory_action (foundation/app.py:8571–8612)
- POST `/workspaces/{workspace_id}/projects/{project_id}/kube/connections` → create_kube_connection (foundation/app.py:8639–8664)
- POST `/workspaces/{workspace_id}/projects/{project_id}/kube/connections/{connection_id}/verify` → verify_kube_connection (foundation/app.py:8666–8693)
- POST `/workspaces/{workspace_id}/projects/{project_id}/kube/connections/{connection_id}/resources/{action}` → kube_inventory_action (foundation/app.py:8756–8797)
- POST `/workspaces/{workspace_id}/projects/{project_id}/aws/connections` → create_aws_connection (foundation/app.py:8830–8851)
- POST `/workspaces/{workspace_id}/projects/{project_id}/aws/connections/{connection_id}/verify` → verify_aws_connection (foundation/app.py:8853–8877)
- POST `/workspaces/{workspace_id}/projects/{project_id}/aws/connections/{connection_id}/vpc-grants` → grant_aws_vpc (foundation/app.py:8969–8972)
- POST `/workspaces/{workspace_id}/projects/{project_id}/aws/connections/{connection_id}/vpc-grants/revoke` → revoke_aws_vpc (foundation/app.py:8974–8977)
- POST `/workspaces/{workspace_id}/projects/{project_id}/aws/connections/{connection_id}/vpc-inspection` → inspect_aws_vpc (foundation/app.py:8979–8982)
- POST `/workspaces/{workspace_id}/projects/{project_id}/aws/connections/{connection_id}/resources/{kind}/{action}` → aws_inventory_action (foundation/app.py:8984–8995)
- POST `/workspaces/{workspace_id}/projects/{project_id}/azure-cloud/connections/{connection_id}/management-registration` → register_azure_management (foundation/app.py:9071–9074)
- POST `/workspaces/{workspace_id}/projects/{project_id}/azure-cloud/connections/{connection_id}/deallocate` → prepare_azure_deallocation (foundation/app.py:9076–9079)
- POST `/workspaces/{workspace_id}/projects/{project_id}/azure-cloud/deallocate/{operation_id}/approve` → approve_azure_deallocation (foundation/app.py:9081–9084)
- GET `/workspaces/{workspace_id}/projects/{project_id}/azure-cloud/deallocate/{operation_id}` → get_azure_deallocation (foundation/app.py:9086–9089)
- GET `/workspaces/{workspace_id}/conversations/{conversation_id}/azure-deallocations` → conversation_azure_deallocations (foundation/app.py:9091–9110)
- POST `/workspaces/{workspace_id}/projects/{project_id}/gcp/connections/{connection_id}/management-registration` → register_gcp_management (foundation/app.py:9139–9142)
- POST `/workspaces/{workspace_id}/projects/{project_id}/gcp/connections/{connection_id}/stop` → prepare_gcp_stop (foundation/app.py:9144–9147)
- POST `/workspaces/{workspace_id}/projects/{project_id}/gcp/stop/{operation_id}/approve` → approve_gcp_stop (foundation/app.py:9149–9152)
- GET `/workspaces/{workspace_id}/projects/{project_id}/gcp/stop/{operation_id}` → get_gcp_stop (foundation/app.py:9154–9157)
- GET `/workspaces/{workspace_id}/conversations/{conversation_id}/gcp-stops` → conversation_gcp_stops (foundation/app.py:9159–9178)
- POST `/workspaces/{workspace_id}/projects/{project_id}/kube/connections/{connection_id}/management-registration` → register_kube_management (foundation/app.py:9207–9210)
- POST `/workspaces/{workspace_id}/projects/{project_id}/kube/connections/{connection_id}/restart` → prepare_kube_restart (foundation/app.py:9212–9215)
- POST `/workspaces/{workspace_id}/projects/{project_id}/kube/restart/{operation_id}/approve` → approve_kube_restart (foundation/app.py:9217–9220)
- GET `/workspaces/{workspace_id}/projects/{project_id}/kube/restart/{operation_id}` → get_kube_restart (foundation/app.py:9222–9225)
- GET `/workspaces/{workspace_id}/conversations/{conversation_id}/kube-restarts` → conversation_kube_restarts (foundation/app.py:9227–9246)
- POST `/workspaces/{workspace_id}/projects/{project_id}/local/deployments` → prepare_local_deployment (foundation/app.py:9268–9272)
- POST `/workspaces/{workspace_id}/projects/{project_id}/local/deployments/{operation_id}/approve` → approve_local_deployment (foundation/app.py:9274–9277)
- POST `/workspaces/{workspace_id}/projects/{project_id}/local/deployments/{operation_id}/cleanup` → cleanup_local_deployment (foundation/app.py:9279–9282)
- POST `/workspaces/{workspace_id}/projects/{project_id}/operational/compose` → compose_operational_endpoint (foundation/app.py:9284–9302)
- GET `/workspaces/{workspace_id}/conversations/{conversation_id}/local-deployments` → conversation_local_deployments (foundation/app.py:9304–9316)
- GET `/workspaces/{workspace_id}/projects/{project_id}/local/deployments` → project_local_deployments (foundation/app.py:9318–9326)
- POST `/workspaces/{workspace_id}/projects/{project_id}/mage/connections` → create_mage_connection (foundation/app.py:9333–9361)
- POST `/workspaces/{workspace_id}/projects/{project_id}/mage/connections/{connection_id}/verify` → verify_mage_connection (foundation/app.py:9386–9407)
- GET `/workspaces/{workspace_id}/projects/{project_id}/mage/connections/{connection_id}/pipelines` → list_mage_pipelines (foundation/app.py:9411–9424)
- POST `/workspaces/{workspace_id}/projects/{project_id}/mage/connections/{connection_id}/grants` → create_mage_grant (foundation/app.py:9448–9482)
- POST `/workspaces/{workspace_id}/projects/{project_id}/mage/connections/{connection_id}/grants/{grant_id}/revoke` → revoke_mage_grant (foundation/app.py:9484–9505)
- POST `/workspaces/{workspace_id}/projects/{project_id}/mage/connections/{connection_id}/revoke` → revoke_mage_connection (foundation/app.py:9507–9541)
- POST `/workspaces/{workspace_id}/projects/{project_id}/mage/connections/{connection_id}/execution-grants` → create_mage_execution_grant (foundation/app.py:9565–9604)
- POST `/workspaces/{workspace_id}/projects/{project_id}/mage/executions` → create_mage_execution_proposal (foundation/app.py:9773–9786)
- POST `/workspaces/{workspace_id}/projects/{project_id}/mage/executions/{proposal_id}/approve` → approve_mage_execution (foundation/app.py:9788–9819)
- POST `/workspaces/{workspace_id}/projects/{project_id}/mage/executions/{proposal_id}/execute` → execute_mage_execution (foundation/app.py:9825–9940)
- POST `/workspaces/{workspace_id}/projects/{project_id}/mage/executions/{proposal_id}/enqueue` → enqueue_mage_execution (foundation/app.py:9946–10003)
- GET `/workspaces/{workspace_id}/projects/{project_id}/mage/proposals` → list_mage_proposals (foundation/app.py:10005–10016)
- GET `/workspaces/{workspace_id}/projects/{project_id}/mage/executions` → list_mage_executions (foundation/app.py:10018–10030)
- GET `/workspaces/{workspace_id}/projects/{project_id}/local/deployments/{operation_id}` → get_local_deployment (foundation/app.py:10032–10036)
- POST `/workspaces/{workspace_id}/projects/{project_id}/aws/connections/{connection_id}/management-registration` → register_cloud_management (foundation/app.py:10098–10135)
- POST `/workspaces/{workspace_id}/projects/{project_id}/aws/connections/{connection_id}/controlled-stop` → prepare_cloud_stop (foundation/app.py:10182–10186)
- POST `/workspaces/{workspace_id}/projects/{project_id}/aws/connections/{connection_id}/stop` → prepare_cloud_stop (foundation/app.py:10183–10186)
- POST `/workspaces/{workspace_id}/projects/{project_id}/aws/controlled-stop/{operation_id}/approve` → approve_cloud_stop (foundation/app.py:10231–10248)
- POST `/workspaces/{workspace_id}/projects/{project_id}/aws/stop/{operation_id}/approve` → approve_cloud_stop (foundation/app.py:10232–10248)
- GET `/workspaces/{workspace_id}/projects/{project_id}/aws/controlled-stop/{operation_id}` → get_cloud_stop (foundation/app.py:10250–10257)
- GET `/workspaces/{workspace_id}/projects/{project_id}/aws/stop/{operation_id}` → get_cloud_stop (foundation/app.py:10251–10257)
- GET `/workspaces/{workspace_id}/conversations/{conversation_id}/cloud-stops` → conversation_cloud_stops (foundation/app.py:10269–10289)
- GET `/workspaces/{workspace_id}/connections/v31` → list_v31_connections (foundation/app.py:10419–10457)
- POST `/workspaces/{workspace_id}/connections/v31` → create_v31_connection (foundation/app.py:10459–10508)
- POST `/workspaces/{workspace_id}/connections/v31/{connection_id}/rotate` → rotate_v31_connection (foundation/app.py:10510–10533)
- POST `/workspaces/{workspace_id}/connections/v31/{connection_id}/revoke` → revoke_v31_connection (foundation/app.py:10535–10556)
- POST `/workspaces/{workspace_id}/connections/v31/{connection_id}/share` → share_v31_connection (foundation/app.py:10582–10643)
- GET `/workspaces/{workspace_id}/connections/v31/{connection_id}/shares` → list_v31_shares (foundation/app.py:10645–10657)
- POST `/workspaces/{workspace_id}/connections/v31/{connection_id}/shares/{grant_id}/revoke` → revoke_v31_share (foundation/app.py:10659–10684)
- GET `/workspaces/{workspace_id}/connections/v31/mcp` → list_custom_mcp_servers (foundation/app.py:10686–10690)
- POST `/workspaces/{workspace_id}/connections/v31/mcp` → onboard_custom_mcp_server (foundation/app.py:10692–10709)
- GET `/workspaces/{workspace_id}/projects/{project_id}/working-memory` → get_working_memory (foundation/app.py:10711–10722)
- POST `/workspaces/{workspace_id}/projects/{project_id}/working-memory` → upsert_working_memory (foundation/app.py:10724–10752)
- GET `/workspaces/{workspace_id}/projects/{project_id}/gitlab/status` → gitlab_project_status (foundation/app.py:10860–10875)
- POST `/workspaces/{workspace_id}/projects/{project_id}/gitlab/proposals` → create_gitlab_proposal (foundation/app.py:10877–10898)
- POST `/workspaces/{workspace_id}/projects/{project_id}/gitlab/proposals/{proposal_id}/approve` → approve_gitlab_proposal (foundation/app.py:10900–10921)
- POST `/workspaces/{workspace_id}/projects/{project_id}/gitlab/proposals/{proposal_id}/execute` → execute_gitlab_proposal (foundation/app.py:10923–10974)
- GET `/workspaces/{workspace_id}/projects/{project_id}/gitlab/pipelines/{pipeline_id}/evidence` → gitlab_pipeline_evidence (foundation/app.py:10976–10992)
- POST `/workspaces/{workspace_id}/projects/{project_id}/gitlab/pipelines/{pipeline_id}/triage` → gitlab_pipeline_triage (foundation/app.py:10994–11008)
- GET `/workspaces/{workspace_id}/projects/{project_id}/azure-devops/status` → azure_project_status (foundation/app.py:11010–11025)
- POST `/workspaces/{workspace_id}/projects/{project_id}/azure-devops/proposals` → create_azure_proposal (foundation/app.py:11027–11049)
- POST `/workspaces/{workspace_id}/projects/{project_id}/azure-devops/proposals/{proposal_id}/approve` → approve_azure_proposal (foundation/app.py:11051–11072)
- POST `/workspaces/{workspace_id}/projects/{project_id}/azure-devops/proposals/{proposal_id}/execute` → execute_azure_proposal (foundation/app.py:11074–11126)
- GET `/workspaces/{workspace_id}/projects/{project_id}/azure-devops/builds/{build_id}/evidence` → azure_build_evidence (foundation/app.py:11128–11144)
- POST `/workspaces/{workspace_id}/projects/{project_id}/azure-devops/builds/{build_id}/triage` → azure_build_triage (foundation/app.py:11146–11158)
- POST `/workspaces/{workspace_id}/projects/{project_id}/operations/{operation_id}/reconcile` → reconcile_stuck_operation (foundation/app.py:11160–11290)
- POST `/webhooks/gitlab` → gitlab_webhook_endpoint (foundation/app.py:11300–11314)
- POST `/webhooks/azure-devops` → azure_webhook_endpoint (foundation/app.py:11316–11345)
- GET `/workspaces/{workspace_id}/projects/{project_id}/m53-handoff` → get_m53_handoff (foundation/app.py:11347–11358)
- GET `/workspaces/{workspace_id}/projects/{project_id}/containers/status` → container_project_status (foundation/app.py:11398–11409)
- POST `/workspaces/{workspace_id}/projects/{project_id}/containers/audit` → container_audit_endpoint (foundation/app.py:11411–11421)
- POST `/workspaces/{workspace_id}/projects/{project_id}/containers/proposals` → create_container_build_proposal (foundation/app.py:11423–11443)
- POST `/workspaces/{workspace_id}/projects/{project_id}/containers/proposals/{proposal_id}/approve` → approve_container_proposal (foundation/app.py:11445–11466)
- POST `/workspaces/{workspace_id}/projects/{project_id}/containers/proposals/{proposal_id}/execute` → execute_container_build_proposal (foundation/app.py:11468–11519)
- POST `/workspaces/{workspace_id}/projects/{project_id}/containers/push/proposals` → create_container_push_proposal (foundation/app.py:11521–11543)
- POST `/workspaces/{workspace_id}/projects/{project_id}/containers/push/proposals/{proposal_id}/execute` → execute_container_push_proposal (foundation/app.py:11545–11600)
- GET `/workspaces/{workspace_id}/projects/{project_id}/containers/builds/{build_id}/logs` → container_build_logs_endpoint (foundation/app.py:11602–11607)
- POST `/workspaces/{workspace_id}/projects/{project_id}/containers/builds/{build_id}/triage` → container_build_triage_endpoint (foundation/app.py:11609–11615)
- GET `/workspaces/{workspace_id}/projects/{project_id}/m54-handoff` → get_m54_handoff (foundation/app.py:11617–11628)
- GET `/workspaces/{workspace_id}/projects/{project_id}/tools/readiness` → project_tools_readiness (foundation/app.py:11667–11695)
- POST `/workspaces/{workspace_id}/projects/{project_id}/tools/proposals` → create_tool_install_proposal (foundation/app.py:11697–11773)
- POST `/workspaces/{workspace_id}/projects/{project_id}/tools/proposals/{proposal_id}/approve` → approve_tool_install_proposal (foundation/app.py:11775–11796)
- POST `/workspaces/{workspace_id}/projects/{project_id}/tools/proposals/{proposal_id}/execute` → execute_tool_install_proposal (foundation/app.py:11798–11849)
- GET `/workspaces/{workspace_id}/projects/{project_id}/m55-handoff` → get_m55_handoff (foundation/app.py:11851–11863)
- POST `/workspaces/{workspace_id}/ssh/connections` → create_ssh_connection (foundation/app.py:11906–11972)
- GET `/workspaces/{workspace_id}/ssh/connections` → list_ssh_connections (foundation/app.py:11974–11978)
- POST `/workspaces/{workspace_id}/ssh/connections/{connection_id}/revoke` → revoke_ssh_connection (foundation/app.py:11980–11998)
- GET `/workspaces/{workspace_id}/projects/{project_id}/ssh/status` → ssh_project_status (foundation/app.py:12014–12024)
- POST `/workspaces/{workspace_id}/projects/{project_id}/ssh/inspect` → ssh_inspect_endpoint (foundation/app.py:12026–12041)
- POST `/workspaces/{workspace_id}/projects/{project_id}/ssh/proposals` → create_ssh_proposal (foundation/app.py:12043–12065)
- POST `/workspaces/{workspace_id}/projects/{project_id}/ssh/proposals/{proposal_id}/approve` → approve_ssh_proposal (foundation/app.py:12067–12088)
- POST `/workspaces/{workspace_id}/projects/{project_id}/ssh/proposals/{proposal_id}/execute` → execute_ssh_proposal (foundation/app.py:12090–12149)
- GET `/workspaces/{workspace_id}/projects/{project_id}/m56-handoff` → get_m56_handoff (foundation/app.py:12151–12162)
- GET `/workspaces/{workspace_id}/projects/{project_id}/iac/status` → iac_project_status (foundation/app.py:12205–12217)
- POST `/workspaces/{workspace_id}/projects/{project_id}/iac/audit` → iac_audit_endpoint (foundation/app.py:12219–12224)
- POST `/workspaces/{workspace_id}/projects/{project_id}/iac/plan` → iac_plan_endpoint (foundation/app.py:12226–12263)
- POST `/workspaces/{workspace_id}/projects/{project_id}/iac/proposals/{proposal_id}/approve` → approve_iac_proposal (foundation/app.py:12265–12287)
- POST `/workspaces/{workspace_id}/projects/{project_id}/iac/proposals/{proposal_id}/execute` → execute_iac_proposal (foundation/app.py:12289–12370)
- POST `/workspaces/{workspace_id}/projects/{project_id}/ansible/proposals` → create_ansible_proposal (foundation/app.py:12372–12401)
- POST `/workspaces/{workspace_id}/projects/{project_id}/ansible/proposals/{proposal_id}/approve` → approve_ansible_proposal (foundation/app.py:12403–12424)
- POST `/workspaces/{workspace_id}/projects/{project_id}/ansible/proposals/{proposal_id}/execute` → execute_ansible_proposal (foundation/app.py:12426–12482)
- GET `/workspaces/{workspace_id}/projects/{project_id}/m57-handoff` → get_m57_handoff (foundation/app.py:12484–12495)
- GET `/account-authorization/{provider}/callback` → callback (foundation/account_routes.py:150–189)

## Relational model index

Physical table, ORM class, declared foreign keys and source span. JSON references and application-enforced ownership do not create a database constraint.

- `users` (User, foundation/store.py:18–23) → 
- `sessions` (Session, foundation/store.py:26–31) → users.id
- `oauth_attempts` (OAuthAttempt, foundation/store.py:34–37) → 
- `organizations` (Organization, foundation/store.py:40–43) → 
- `account_oauth_attempts` (AccountOAuthAttempt, foundation/store.py:46–57) → workspaces.id, users.id
- `organization_members` (OrganizationMember, foundation/store.py:60–64) → organizations.id, users.id
- `workspaces` (Workspace, foundation/store.py:67–72) → organizations.id
- `workspace_models` (WorkspaceModel, foundation/store.py:75–79) → workspaces.id
- `workspace_provider_keys` (WorkspaceProviderKey, foundation/store.py:82–86) → workspaces.id
- `workspace_routes` (WorkspaceRoute, foundation/store.py:89–96) → workspaces.id
- `members` (Member, foundation/store.py:99–103) → workspaces.id, users.id
- `repositories` (Repository, foundation/store.py:106–123) → 
- `connector_instances` (ConnectorInstance, foundation/store.py:126–144) → 
- `workspace_connector_settings` (WorkspaceConnectorSetting, foundation/store.py:147–156) → workspaces.id, projects.id
- `repository_documents` (Document, foundation/store.py:159–164) → repositories.id
- `chat_messages` (ChatMessage, foundation/store.py:167–180) → 
- `conversations` (Conversation, foundation/store.py:183–194) → 
- `github_deliveries` (Delivery, foundation/store.py:197–200) → 
- `provider_webhook_deliveries` (ProviderWebhookDelivery, foundation/store.py:202–206) → 
- `engineering_plans` (Plan, foundation/store.py:209–226) → users.id
- `engineering_plan_results` (PlanResult, foundation/store.py:229–234) → engineering_plans.id
- `cloud_connections` (CloudConnection, foundation/store.py:237–246) → workspaces.id
- `deployment_records` (DeploymentRecord, foundation/store.py:249–261) → workspaces.id, cloud_connections.id
- `automation_rules` (AutomationRule, foundation/store.py:264–274) → workspaces.id
- `incident_records` (IncidentRecord, foundation/store.py:277–287) → workspaces.id
- `usage_events` (UsageEvent, foundation/store.py:290–297) → workspaces.id
- `audit_events` (AuditEvent, foundation/store.py:300–313) → workspaces.id, conversations.id
- `agent_runs` (AgentRun, foundation/store.py:316–325) → workspaces.id
- `api_tokens` (ApiToken, foundation/store.py:328–338) → workspaces.id, users.id
- `mcp_integrations` (McpIntegration, foundation/store.py:341–349) → workspaces.id
- `workspace_controls` (WorkspaceControl, foundation/store.py:352–358) → workspaces.id
- `projects` (Project, foundation/store.py:361–369) → workspaces.id
- `project_sources` (ProjectSourceRecord, foundation/store.py:372–386) → projects.id, workspaces.id, local_directory_grants.id
- `local_enrollment_tokens` (LocalEnrollmentToken, foundation/store.py:389–397) → workspaces.id
- `enrolled_devices` (EnrolledDevice, foundation/store.py:400–415) → workspaces.id
- `local_directory_grants` (LocalDirectoryGrant, foundation/store.py:418–429) → enrolled_devices.id, workspaces.id
- `local_operations` (LocalOperation, foundation/store.py:432–445) → workspaces.id, enrolled_devices.id, conversations.id
- `connector_operations` (ConnectorOperation, foundation/store.py:448–465) → workspaces.id
- `cloud_ownership_records` (CloudOwnershipRecord, foundation/store.py:468–475) → 
- `cloud_resource_reservations` (CloudResourceReservation, foundation/store.py:478–486) → 
- `requirements_profiles` (RequirementsProfileRecord, foundation/store.py:489–504) → workspaces.id
- `architecture_generations` (ArchitectureGenerationRecord, foundation/store.py:507–519) → workspaces.id
- `pipeline_generations` (PipelineGenerationRecord, foundation/store.py:522–534) → workspaces.id
- `compatibility_evaluations` (CompatibilityEvaluationRecord, foundation/store.py:537–550) → workspaces.id
- `artifact_bundles` (ArtifactBundleRecord, foundation/store.py:553–567) → workspaces.id
- `cost_estimates` (CostEstimateRecord, foundation/store.py:570–585) → workspaces.id
- `comparison_snapshots` (ComparisonSnapshotRecord, foundation/store.py:588–599) → workspaces.id
- `engineering_decisions` (EngineeringDecisionRecordDB, foundation/store.py:602–614) → workspaces.id
- `engineering_workflows` (EngineeringWorkflowRecord, foundation/store.py:617–629) → workspaces.id
- `github_proposals` (GitHubProposalRecord, foundation/store.py:632–646) → workspaces.id
- `github_operations` (GitHubOperationRecord, foundation/store.py:649–659) → workspaces.id
- `github_webhook_events` (GitHubWebhookEventRecord, foundation/store.py:662–669) → 
- `jenkins_connections` (JenkinsConnectionRecord, foundation/store.py:672–682) → workspaces.id
- `jenkins_proposals` (JenkinsProposalRecord, foundation/store.py:685–698) → workspaces.id
- `jenkins_operations` (JenkinsOperationRecord, foundation/store.py:701–712) → workspaces.id
- `agent_working_memory` (WorkingMemoryRecord, foundation/store.py:715–724) → workspaces.id
- `self_service_connections` (SelfServiceConnectionRecord, foundation/store.py:727–740) → workspaces.id
- `resource_grants` (ResourceGrantRecord, foundation/store.py:743–753) → self_service_connections.id, workspaces.id
- `custom_mcp_servers` (CustomMcpServerRecord, foundation/store.py:756–765) → workspaces.id
- `tech_knowledge_entries` (TechKnowledgeEntry, foundation/store.py:768–777) → 
- `tech_knowledge_sources` (TechKnowledgeSource, foundation/store.py:780–799) → tech_knowledge_entries.id
- `tech_knowledge_evidence` (TechKnowledgeEvidence, foundation/store.py:802–827) → tech_knowledge_entries.id
- `tech_knowledge_edges` (TechKnowledgeEdge, foundation/store.py:830–838) → 
- `tech_refresh_jobs` (TechRefreshJob, foundation/store.py:841–855) → tech_knowledge_sources.id
- `mage_proposals` (MageProposalRecord, foundation/store.py:858–872) → workspaces.id
- `mage_operations` (MageOperationRecord, foundation/store.py:875–887) → workspaces.id
- `gitlab_proposals` (GitLabProposalRecord, foundation/store.py:890–904) → workspaces.id
- `gitlab_operations` (GitLabOperationRecord, foundation/store.py:907–916) → workspaces.id
- `azure_devops_proposals` (AzureDevOpsProposalRecord, foundation/store.py:919–934) → workspaces.id
- `azure_devops_operations` (AzureDevOpsOperationRecord, foundation/store.py:937–947) → workspaces.id
- `container_proposals` (ContainerProposalRecord, foundation/store.py:950–964) → workspaces.id
- `container_operations` (ContainerOperationRecord, foundation/store.py:967–977) → workspaces.id
- `tool_install_proposals` (ToolInstallProposalRecord, foundation/store.py:980–995) → workspaces.id
- `tool_install_operations` (ToolInstallOperationRecord, foundation/store.py:998–1008) → workspaces.id
- `ssh_connections` (SshConnectionRecord, foundation/store.py:1011–1028) → workspaces.id
- `ssh_proposals` (SshProposalRecord, foundation/store.py:1031–1044) → workspaces.id
- `ssh_operations` (SshOperationRecord, foundation/store.py:1047–1056) → workspaces.id
- `iac_proposals` (IacProposalRecord, foundation/store.py:1059–1073) → workspaces.id
- `iac_operations` (IacOperationRecord, foundation/store.py:1076–1085) → workspaces.id
- `ansible_proposals` (AnsibleProposalRecord, foundation/store.py:1088–1101) → workspaces.id
- `ansible_operations` (AnsibleOperationRecord, foundation/store.py:1104–1111) → workspaces.id

## Computed route expressions and composite constraints

- GET `base` → authorization_options (foundation/account_routes.py:127–130)
- POST `base + '/{provider}/start'` → start (foundation/account_routes.py:132–148)
- POST `base + '/attempts/{attempt_id}/cancel'` → cancel (foundation/account_routes.py:198–206)
- POST `base + '/attempts/{attempt_id}/complete'` → complete (foundation/account_routes.py:208–263)
- GET `base + '/gitlab/projects'` → gitlab_projects (foundation/account_routes.py:265–270)
- Repository: ForeignKeyConstraint(['workspace_id', 'connected_by'], ['members.workspace_id', 'members.user_id']) (foundation/store.py:111)
- ConnectorInstance: ForeignKeyConstraint(['workspace_id', 'repository_id'], ['repositories.workspace_id', 'repositories.id']) (foundation/store.py:130)
- ConnectorInstance: ForeignKeyConstraint(['workspace_id', 'owner_id'], ['members.workspace_id', 'members.user_id']) (foundation/store.py:131)
- ChatMessage: ForeignKeyConstraint(['workspace_id', 'user_id'], ['members.workspace_id', 'members.user_id']) (foundation/store.py:170)
- ChatMessage: ForeignKeyConstraint(['workspace_id', 'repository_id'], ['repositories.workspace_id', 'repositories.id']) (foundation/store.py:171)
- Conversation: ForeignKeyConstraint(['workspace_id', 'user_id'], ['members.workspace_id', 'members.user_id']) (foundation/store.py:186)
- Plan: ForeignKeyConstraint(['workspace_id', 'author_id'], ['members.workspace_id', 'members.user_id']) (foundation/store.py:212)
- Plan: ForeignKeyConstraint(['workspace_id', 'repository_id'], ['repositories.workspace_id', 'repositories.id']) (foundation/store.py:213)

Absolute-import mutual reachability across 104 foundation modules: []. Includes function-local imports. Relative/dynamic imports, dead code and runtime initialization cycles require separate inspection.
