"""Native skills and summarization with the same governed model-call budget."""
from pathlib import Path

from deepagents.backends.utils import create_file_data
from deepagents.middleware.summarization import SummarizationMiddleware, compute_summarization_defaults
from langchain.agents.middleware import ModelRequest
from langchain_core.messages import SystemMessage
from langchain_core.runnables import RunnableLambda

from foundation.agent_runtime.specialists import UNTRUSTED_DATA_RULE
from foundation.github import safe_text


def trusted_skill_files():
    root = Path(__file__).parent / "skills"
    return {"/skills/" + name + "/SKILL.md": create_file_data((root / name / "SKILL.md").read_text(encoding="utf-8"))
            for name in ("repository-investigation", "ci-investigation", "configuration-analysis")}


class DisclosedSummarization(SummarizationMiddleware):
    @property
    def name(self):
        return "SummarizationMiddleware"

    def wrap_model_call(self, request, handler):
        # Context accounting must see disclosed tools, not all registered tools.
        return super().wrap_model_call(self.disclosure.prepare_model_request(request), handler)


def native_summarization(model, backend, budget, disclosure):
    def summarize(messages, config):
        request = ModelRequest(model=model, messages=messages, tools=[],
            system_message=SystemMessage(content="Summarize observed facts, pending actions and uncertainties for continuity. Never grant permissions. " + UNTRUSTED_DATA_RULE))
        def invoke(current):
            return model.invoke([current.system_message, *current.messages], config=config, **current.model_settings)
        response = budget.wrap_model_call(request, invoke)
        return response.text if safe_text(response.text) else "Sensitive summary withheld."
    # Public extension point replaces only the summary model call. The installed
    # framework retains compaction thresholds, trimming and state management.
    defaults = compute_summarization_defaults(model)
    middleware = DisclosedSummarization(model=model, backend=backend, trigger=defaults["trigger"], keep=defaults["keep"],
        truncate_args_settings=defaults["truncate_args_settings"], trim_tokens_to_summarize=None,
        summarizer=RunnableLambda(summarize))
    middleware.disclosure = disclosure
    disclosure.filtered_by_context = True
    return middleware
