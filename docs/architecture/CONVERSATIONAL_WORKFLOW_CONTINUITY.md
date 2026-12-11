# Conversational Workflow Continuity (M48–M49)

## Same-Thread Turn Continuity Fix
Previously, `ScriptedToolChatModel._generate` in `tests/test_m31_deep_agents.py` counted all `ToolMessage`s across the entire checkpointed thread history. On Turn 2 with the same `thread_id`, `done` exceeded the script length or misaligned with Turn 2's script, forcing tests to rotate `thread_id`.

`ScriptedToolChatModel._generate` now slices `messages` after the last `HumanMessage` before counting `ToolMessage`s. Turn 1 and Turn 2 can reuse the exact same `thread_id` (verified in `tests/test_m48_comparative_explorer.py` with `thread-m48-comp-1` and `tests/test_m49_recommendation_benchmark.py` with `thread-m49-continuous-1`).

## Sequential Dependent Tool Calls
In `tests/test_m48_comparative_explorer.py`, `test_m48_deep_agents_comparative_vertical_slice` also eliminated a race where `inspect_comparison_alternative` was emitted in the same parallel tool batch as `create_engineering_comparison`. Dependent tool calls (`create_engineering_comparison` -> `inspect_comparison_alternative`, and `select_engineering_alternative` -> `inspect_selected_engineering_decision`) now execute in sequential model steps.

## Restart & Workflow State Continuity
`tests/test_m49_recommendation_benchmark.py::test_m49_same_thread_continuity_and_restart_recovery` verifies:
- Same `thread_id` (`thread-m49-continuous-1`) across Turn 1 and Turn 2 without repeating Turn 1 tool calls (`no_repeated_turn1_tools: true`).
- Restart recovery preserves comparison state (`cmp_2c64ad8f8c5c`) and workflow state across runtime/store re-instantiation.
