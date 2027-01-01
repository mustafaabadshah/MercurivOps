/** Which card, if any, answers a sentence instead of the model. */
import { chatbotGoal, goalOf } from "./goal-request";

export type AppKind = "run" | "status" | "stop" | "merge" | "unclear" | "slack" | "terraform" | "data" | "database" | "goal" | "helm" | "change" | "chatbot" | "logs" | "copy";

/** Short requests about the running app or the pull request, answered from real records instead of the model.
 * Anything that asks to write or change code goes to the model as usual. */
export function appRequest(text: string): AppKind | null {
  const said = text.trim();
  if (said.length > 300 || /https?:|\brepo|github/i.test(said)) return null;
  if (/\b(difference|compare|versus|vs)\b/i.test(said)) return null;  // a question about two tools, not an order to use one
  if (/^(can|could|does|will)\b.*\b(aws|azure|gcp|google cloud|cloud)\b/i.test(said)) return null;  // asks what is possible; the card runs it here
  if (chatbotGoal(said)) return "chatbot";
  const goal = goalOf(said);
  if ([goal.data, goal.run, goal.slack].filter(Boolean).length > 1
    && !/^(how|why|what|explain)\b/i.test(said) && !/\b(code|write|fix|add|create|don'?t)\b/i.test(said)) return "goal";
  if (said.length > 200) return null;
  if (/^(please\s+|ok\s+|yes\s+)?(now\s+)?merge(\s+(it|this|that|the (pull request|pr|changes?)))?(\s+now)?(\s+please)?\s*[.!]?$/i.test(said)) return "merge";
  if (said.length <= 60 && /^((please|now|ok|can you)\s+)*((show|open|see|get|check|read|view|give)\b.*\b)?(app |last |latest |newest |error |my |the |database |worker )*logs?( of (my|the|this) (app|chatbot|bot|project|database|worker))?( please)?[.!?\s]*$/i.test(said)
    && !/\b(pods?|cluster|kubernetes|k8s|workflow|pipeline|build|ci|actions?|tests?|code|file|page|table)\b/i.test(said)) return "logs";
  if (said.length <= 80 && (/^((please|now|ok|can you|let me|i want to)\s+)*(try|preview) (it|this|that|the)( (change|version|pull request|pr))?( out)?( first| before (i |we )?(merg\w*( (it|this|that))?|it goes live))?( please)?[.!?\s]*$/i.test(said)
    || /^((please|now|ok|can you)\s+)*test (it|this|that|the)( (change|version|pull request|pr))?( out)?( first| before (i |we )?(merg\w*( (it|this|that))?|it goes live))[.!?\s]*$/i.test(said)
    || /^((please|now|ok|can you)\s+)*(start|run|make|create|open|show|stop|remove|delete)( me)?( a| the| my)? test copy\b.{0,20}$/i.test(said))) return "copy";
  // Looking at it, backups and removal have their own box. A database that is not there yet is a change to the code.
  if (said.length <= 60 && /\b(database|postgres(ql)?|redis|back\s?ups?|worker)\b/i.test(said) && !/\b(code|file|table|workflow|pipeline)\b|\bfrom (the|this|my) (app|code|project)\b/i.test(said)
    && /^((please|now|ok)\s+)?((show|open|check|start|restart|restore|delete|remove|back\s?up)\b|(make|take|create) (me )?(a |another )?(new )?back\s?up\b|(is|are)\b.*\b(running|up|working)\b)/i.test(said)) return "database";
  if (!/^(how|why|what|explain)\b/i.test(said) && !/\b(code|file|plan|workflow|pipeline)\b/i.test(said)
    && (/\bslack\b/i.test(said) || /\b(stop|pause|turn (on|off)) (the |my )?alerts?\b/i.test(said)
      || /\b(tell|alert|notify|message|warn) me\b.{0,30}\b(stops?|breaks?|down|fails?|crash\w*|slow)\b/i.test(said))) return "slack";
  // Work on a cluster the person already has (restart, scale, pods) is the agent's, with its own approval.
  if (/\b(helm|kubernetes|k8s)\b/i.test(said) && !/^(how|why|what|explain)\b/i.test(said) && !/\b(fix|plan|don'?t)\b/i.test(said)
    && !/\b(restart\w*|roll\w*|scale|pods?|namespaces?|deployments?|cluster|logs?)\b/i.test(said)) return "helm";
  if (/\b(data drift|has (my |the )?data changed)\b|^show (me )?(my |the )?(training )?data[.!?\s]*$/i.test(said)) return "data";
  if (/\b(dvc|track (my |the |this )?data|train (it |the model |my model )?again|retrain|which data|(old|previous|earlier) data)\b/i.test(said)
    && !/^(how|why|what|explain)\b/i.test(said) && !/\b(code|write|fix|don'?t)\b/i.test(said)) return "data";
  if (/\bterraform\b/i.test(said) && !/^(how|why|what|explain)\b/i.test(said) && !/\b(files?|code|write|create|add|fix|don'?t)\b/i.test(said)) return "terraform";
  if (/\b(plan|dockerfile|workflow|pipeline|add|write|create|fix|change|don'?t)\b/i.test(said)) return null;
  if (/\b(stop|shut down)\b[^.?!]{0,20}\b(app|it|container)\b/i.test(said) && !/^(how|why|should)\b/i.test(said)) return "stop";
  if ((/\b(links?|url|address)\b/i.test(said) && /\b(app|it|live|deploy\w*|others?|grafana)\b/i.test(said) && !/^(why|explain|should|will)\b|\b(safe|secure|risk\w*)\b/i.test(said))
    || /^(is|are)\b.{0,40}\b(running|live|up|deployed)\b/i.test(said)) return "status";
  if (/^(how|why|what|when|should|explain)\b/i.test(said)) return null;
  return /\b(deploy|go live|make (it|this|the app) live|(run|start) (this|my|the) (app|project))\b/i.test(said) ? "run" : null;
}

/** "fix it", "make it better": nothing says what "it" is. */
export const isVague = (text: string) =>
  /^\s*(please\s+)?(can you\s+)?(just\s+)?(fix|improve|change|update|make)\s+(it|this|that|things?|everything|the (app|project|code))(\s+(better|good|nice|work))?(\s+please)?\s*[.!?]*$/i.test(text);
