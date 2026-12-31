"use client";

import { useEffect, useState } from "react";
import { chatbotGoal } from "../../lib/goal-request";
import { failureMessage, load, post, type Conversation } from "../../lib/workspace-api";

/** The names in the chatbot template; the server test checks that both lists agree. */
export const CHATBOT_KEYS = ["OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_MODEL"] as const;

/** Name and purpose in the owner's words. The files are fixed, so nothing here waits for the model. */
export function PrepareChatbot({ base, project, conversation, request, onPrepared }: {
  base: string; project: string; conversation: string; request: string; onPrepared: (conversation: Conversation, askedAt: number) => void;
}) {
  const [name, setName] = useState("Assistant");
  const [purpose, setPurpose] = useState(() => chatbotGoal(request)?.purpose ?? "");
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");
  async function prepare() {
    setWorking(true); setError("");
    try {
      const done = await post<{ conversation: Conversation; asked_at: number }>(
        `${base}/projects/${encodeURIComponent(project)}/chatbot/proposal`, { conversation_id: conversation, text: request, name, purpose });
      onPrepared(done.conversation, done.asked_at);
    } catch (failure) { setError(failureMessage(failure)); }
    finally { setWorking(false); }
  }
  return <form className="stack" data-testid="prepare-chatbot" onSubmit={event => { event.preventDefault(); void prepare(); }}>
    <label>Name people will see
      <input required maxLength={60} value={name} onChange={event => setName(event.target.value)} /></label>
    <label>What should it do?
      <textarea required maxLength={1500} rows={3} value={purpose} placeholder="Answer questions about my company, politely and briefly."
        onChange={event => setPurpose(event.target.value)} /></label>
    <p className="muted">I prepare all its files for you to check: the chatbot, a small chat page, tests and a GitHub check.
      What it knows goes into <code>facts.md</code>, which you can change later in chat.</p>
    {error && <div className="error" role="alert">{error}</div>}
    <div className="row"><button type="submit" className="primary" disabled={working || !name.trim() || !purpose.trim()}>
      {working ? "Preparing the files. This can take a minute…" : "Prepare the chatbot"}</button></div>
  </form>;
}

/** Healthy only says the page opens. A real answer shows that the key and the model work too. */
export function AskChatbot({ base, project, commit, onAnswered }: {
  base: string; project: string; commit: string; onAnswered: (commit: string) => void;
}) {
  const url = `${base}/projects/${encodeURIComponent(project)}/chatbot`;
  const [question, setQuestion] = useState("Hello! What can you help me with?");
  const [answer, setAnswer] = useState("");
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    if (!commit) return;
    load<{ commit: string; answered: boolean }>(url)
      .then(found => { if (found.answered) onAnswered(found.commit); }).catch(() => { /* asking still works */ });
  }, [url, commit]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!commit) return <p className="muted">You can ask it here when the merged version runs.</p>;
  async function ask() {
    setWorking(true); setError(""); setAnswer("");
    try {
      const said = await post<{ answer: string; commit: string }>(`${url}/ask`, { question });
      setAnswer(said.answer); onAnswered(said.commit);
    } catch (failure) { setError(failureMessage(failure)); }
    finally { setWorking(false); }
  }
  return <form className="stack" data-testid="ask-chatbot" onSubmit={event => { event.preventDefault(); void ask(); }}>
    <label>Your question<input required maxLength={1000} value={question} onChange={event => setQuestion(event.target.value)} /></label>
    <div className="row"><button type="submit" className="primary" disabled={working || !question.trim()}>
      {working ? "Waiting for the answer…" : "Ask"}</button></div>
    {answer && <blockquote role="status" style={{ whiteSpace: "pre-wrap" }}>{answer}</blockquote>}
    {error && <div className="error" role="alert">{error}</div>}
  </form>;
}
