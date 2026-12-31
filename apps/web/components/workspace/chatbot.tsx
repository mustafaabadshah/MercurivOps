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

type Test = { ask: string; must: string[]; must_not: string[] };
type Bot = { documents: string[]; questions: Test[]; public: boolean; old_program: boolean; changed_by_you: string[] };

const words = (text: string) => text.split(",").map(word => word.trim()).filter(Boolean);
const asBase64 = (file: File) => new Promise<string>((resolve, reject) => {
  const reader = new FileReader();
  reader.onload = () => resolve(String(reader.result).split(",")[1] ?? "");
  reader.onerror = () => reject(new Error(`${file.name} could not be read.`));
  reader.readAsDataURL(file);
});

/** Documents, test questions and the newest program for a chatbot that exists. It becomes one normal pull request. */
export function ChangeChatbot({ base, project }: { base: string; project: string }) {
  const url = `${base}/projects/${encodeURIComponent(project)}/chatbot/change`;
  const [bot, setBot] = useState<Bot | null>(null);
  const [files, setFiles] = useState<File[]>([]);
  const [tests, setTests] = useState<{ ask: string; must: string; mustNot: string }[]>([]);
  const [touched, setTouched] = useState(false);
  const [program, setProgram] = useState(false);
  const [overwrite, setOverwrite] = useState(false);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");
  const [chat, setChat] = useState("");
  useEffect(() => {
    load<Bot>(url).then(found => {
      setBot(found);
      setTests(found.questions.map(item => ({ ask: item.ask, must: item.must.join(", "), mustNot: item.must_not.join(", ") })));
    }).catch(failure => setError(failureMessage(failure)));
  }, [url]);
  const change = (index: number, part: Partial<{ ask: string; must: string; mustNot: string }>) => {
    setTouched(true); setTests(all => all.map((item, at) => at === index ? { ...item, ...part } : item));
  };
  async function prepare() {
    setWorking(true); setError("");
    try {
      const documents = await Promise.all(files.map(async file => ({ name: file.name, data: await asBase64(file) })));
      const done = await post<{ conversation: Conversation }>(url, { documents, program, overwrite,
        questions: touched ? tests.filter(item => item.ask.trim()).map(item => ({ ask: item.ask.trim(), must: words(item.must), must_not: words(item.mustNot) })) : null });
      setChat(done.conversation.id);
    } catch (failure) { setError(failureMessage(failure)); }
    finally { setWorking(false); }
  }
  if (chat) return <p role="status">The change is ready. <a href={`/?conversation=${encodeURIComponent(chat)}`}>Open the chat to check it</a></p>;
  if (!bot) return error ? <div className="error" role="alert">{error}</div> : <p role="status">Reading the chatbot from GitHub…</p>;
  // An older chatbot cannot search documents, so it gets the new program together with them.
  const updates = bot.old_program && (program || files.length > 0);
  return <form className="stack" data-testid="change-chatbot" onSubmit={event => { event.preventDefault(); void prepare(); }}>
    <strong>Documents</strong>
    <p className="muted">{bot.documents.length ? `It can look things up in: ${bot.documents.join(", ")}.` : "It has no documents yet."} A file with the same name replaces the old one.</p>
    <label>Add text or PDF files, together at most 5 MB
      <input type="file" multiple accept=".txt,.md,.pdf" onChange={event => setFiles([...event.target.files ?? []])} /></label>
    {bot.public && <p className="banner warn">This repository is public. Everyone on the internet can read the files you add.</p>}
    <strong>Test questions</strong>
    <p className="muted">I ask these for real each time a new version starts. If an answer is wrong, the version before comes back.</p>
    {tests.map((item, index) => <fieldset key={index} className="stack">
      <legend>Question {index + 1}</legend>
      <label>Ask<input required maxLength={1000} value={item.ask} onChange={event => change(index, { ask: event.target.value })} /></label>
      <label>The answer must have these words (comma between them)
        <input value={item.must} required={!item.mustNot.trim()} onChange={event => change(index, { must: event.target.value })} /></label>
      <label>It must not have these words
        <input value={item.mustNot} onChange={event => change(index, { mustNot: event.target.value })} /></label>
      <div className="row"><button type="button" className="ghost" onClick={() => { setTouched(true); setTests(all => all.filter((_, at) => at !== index)); }}>Remove</button></div>
    </fieldset>)}
    {tests.length < 10 && <div className="row"><button type="button" className="ghost"
      onClick={() => { setTouched(true); setTests(all => [...all, { ask: "", must: "", mustNot: "" }]); }}>Add a question</button></div>}
    {bot.old_program && <label className="row"><input type="checkbox" checked={program || files.length > 0} disabled={files.length > 0}
      onChange={event => setProgram(event.target.checked)} /> Update to the newest chatbot program. Your facts.md and instructions.md stay as they are.</label>}
    {updates && bot.changed_by_you.length > 0 && <label className="row"><input type="checkbox" checked={overwrite} onChange={event => setOverwrite(event.target.checked)} />
      Replace {bot.changed_by_you.join(", ")}. You changed {bot.changed_by_you.length === 1 ? "it" : "them"} yourself, and your version is lost in the new one.</label>}
    <p className="muted">It answers at most 200 questions a day. To change that, add DAILY_LIMIT in Settings and keys, then start it again.</p>
    {error && <div className="error" role="alert">{error}</div>}
    <div className="row"><button type="submit" className="primary" disabled={working || !(files.length || touched || program)}>
      {working ? "Preparing the change…" : "Prepare the change"}</button></div>
  </form>;
}
