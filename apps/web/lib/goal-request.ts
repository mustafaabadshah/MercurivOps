/** Which jobs one plain sentence asks for, so the chat can show them as steps. */

// Work on a cluster the person already has (restart, scale, pods) is the agent's, not a new run.
const clusterWork = /\b(restart\w*|roll\w*|scale|pods?|namespaces?|deployments?|cluster|logs?)\b/i;

export const onKubernetes = (said: string) => /\b(kubernetes|k8s)\b/i.test(said) && !clusterWork.test(said);

export const goalOf = (said: string) => ({
  data: /\b(dvc|track (my |the |this )?data|train)\b/i.test(said),
  terraform: /\bterraform\b/i.test(said),
  run: /\b(terraform|deploy|go live|run it|run (the|my|this) app)\b/i.test(said)
    || (onKubernetes(said) && /\b(on|to) (kubernetes|k8s)\b/i.test(said)),
  kubernetes: onKubernetes(said),
  slack: /\bslack\b|\b(tell|alert|notify|warn) me\b.{0,30}\b(stops?|breaks?|down|fails?|crash\w*|slow)\b/i.test(said),
});

// "…, then merge", "… and deploy it": where the change ends and what to do with it begins.
const afterwards = /(?:[,;]\s*)?\b(?:and then|then|after that|and)\s+(?=(?:merge(?=\s*(?:it\b|the\b|and\b|[,.!]|$))|run it\b|run (?:the|my|this) app\b|deploy(?=\s*(?:it\b|this\b|the\b|my\b|to\b|on\b|[,.!]|$))|go live\b|put it on (?:kubernetes|k8s)\b|(?:tell|alert|notify|warn) me\b|slack me\b))/i;

const bot = String.raw`(?:chat ?bot|ai (?:assistant|agent|helper)|langgraph (?:agent|bot|app))`;
const newBot = new RegExp(String.raw`\b(?:deploy|make|build|create|set up|start|launch|give me|i (?:want|need))\b.{0,30}\b(?:an?|new)\s+(?:[\w-]+\s+){0,4}?${bot}\b`, "i");

/** A new chatbot from one sentence. What it should do is the owner's own words, which they can still change. */
export function chatbotGoal(text: string) {
  const said = text.trim();
  if (said.length > 400 || /^(how|why|what|when|should|explain|is|are|can|does)\b/i.test(said) || /\bdon'?t\b/i.test(said) || !newBot.test(said)) return null;
  const about = new RegExp(String.raw`${bot}\s+(that|which|who|to|for)\s+(.+)$`, "i").exec(said);
  // "…, then run it and tell me on Slack" is for MercurivOps, not for the chatbot.
  const purpose = `${about?.[1].toLowerCase() === "for" ? "helps with " : ""}${about?.[2] ?? ""}`.replace(/[,;.]?\s*(?:\b(?:and|then)\s+)+(?:merge|run|deploy|go live|tell me|alert me|notify me|slack)\b.*$/i, "")
    .replace(/[.!\s]+$/, "");
  return { purpose: purpose && purpose[0].toUpperCase() + purpose.slice(1) + ".",
    wants: { code: true, chatbot: true, data: false, terraform: false, kubernetes: false, run: true, slack: goalOf(said).slack } };
}

const aFile = /\b(readme|dockerfile|[\w-]+\.(?:md|py|ya?ml|json|txt|html|css|js|ts|toml))\b/i;
const anEdit = /^(add|change|make|put|write|turn|remove|update|fix|rename|replace|move|shorten|rewrite|set)\b/i;

/** An order to edit a named file. Without this, "List the pages in the README as a table" was answered in chat instead. */
export function asksForEdit(text: string) {
  const said = text.trim().replace(/^(?:please|can you|could you)\s+/i, "");
  if (said.length > 400 || /\bdon'?t\b/i.test(said) || !aFile.test(said)) return false;
  return anEdit.test(said)
    // "When X happens, the app does Y. Make it do Z in app.py": the order may come after what is wrong, but names the file itself.
    || said.replace(/^(?:when|if)\b[^,.?!]*,\s+/i, "").split(/(?<=[.!?])\s+/).some(part => anEdit.test(part) && aFile.test(part) && !part.endsWith("?"))
    || /^(list|describe|document|explain)\b.*\b(?:in|to|into) (?:the )?readme(?:\.md)?\b.*\b(?:as|with) (?:a |an )?(?:table|list|section|steps)\b/i.test(said);
}

/** A change to the code followed by what to do with it. Only the change itself goes to the model. */
export function changeGoal(text: string) {
  const said = text.trim();
  if (said.length > 400 || /^(how|why|what|when|should|explain|is|are)\b/i.test(said) || /\bdon'?t\b/i.test(said) || chatbotGoal(said)) return null;
  const found = afterwards.exec(said);
  if (!found) return null;
  const head = said.slice(0, found.index).trim();
  const tail = said.slice(found.index);
  // The first part must ask for a code change, not for running or watching what is already there.
  if (!/\b(make|change|add|fix|create|update|remove|replace|rename|return|show|set)\b/i.test(head)) return null;
  if (/\b(deploy|go live|make sure|make (it|this|the app|my app) (live|run)|run (it|this|my|the)|slack|alerts?|terraform|dvc|train)\b/i.test(head)) return null;
  const asks = goalOf(tail);
  const kubernetes = asks.kubernetes;
  return {
    head,
    wants: {
      code: true, data: false, terraform: asks.terraform, kubernetes, slack: asks.slack,
      run: asks.run || asks.slack || kubernetes || /\brun\b/i.test(tail),
    },
  };
}
