"use client";

import { Fragment, ReactNode } from "react";

function renderInline(text: string): ReactNode[] {
  const nodes: ReactNode[] = [];
  const pattern = /(\*\*[^*]+\*\*|`[^`]+`|\*[^*]+\*|\[[^\]]+\]\(https?:\/\/[^)]+\))/g;
  let last = 0;
  let idx = 0;
  let match: RegExpExecArray | null;
  while ((match = pattern.exec(text)) !== null) {
    if (match.index > last) {
      nodes.push(text.slice(last, match.index));
    }
    const token = match[0];
    if (token.startsWith("**") && token.endsWith("**")) {
      nodes.push(<strong key={idx++}>{token.slice(2, -2)}</strong>);
    } else if (token.startsWith("`") && token.endsWith("`")) {
      nodes.push(<code key={idx++}>{token.slice(1, -1)}</code>);
    } else if (token.startsWith("*") && token.endsWith("*")) {
      nodes.push(<em key={idx++}>{token.slice(1, -1)}</em>);
    } else if (token.startsWith("[")) {
      const split = token.indexOf("](");
      const label = token.slice(1, split).replace(/`/g, "");
      const url = token.slice(split + 2, -1);
      nodes.push(
        <a key={idx++} href={url} target="_blank" rel="noreferrer">
          {label}
        </a>,
      );
    }
    last = match.index + token.length;
  }
  if (last < text.length) {
    nodes.push(text.slice(last));
  }
  return nodes;
}

// Record numbers models copy into replies. The plan card keeps them under "Plan details".
const RECORD_LINE = /^\s*(?:[-*•]\s+)?\**(?:Plan ID|(?:Plan )?Digest)\**\s*:\**\s*`?[0-9a-f]{16,}`?\s*$/i;

// Run states a model writes at the top of its reply. The cards below the chat show the real ones.
const STATE_LINE = /^\s*(?:>\s*)?(?:#+\s*)?\**(?:Status\**\s*:\**\s*`|Outcome\**\s*:\**\s*`?[A-Z]+_[A-Z_]+)/;
const LONG_CODE = 8;

export default function MarkdownBody({ content, reply = false }: { content: string; reply?: boolean }) {
  const lines = content.replace(/\r\n/g, "\n").split("\n")
    .filter(line => !RECORD_LINE.test(line) && !(reply && STATE_LINE.test(line)));
  const blocks: ReactNode[] = [];
  let i = 0;
  let key = 0;

  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();

    // Internal handoff bookkeeping that some models copy into their reply.
    if (!trimmed || /^\**Contract Version\**:/i.test(trimmed)) {
      i++;
      continue;
    }

    if (trimmed.startsWith("```")) {
      const codeLines: string[] = [];
      i++;
      while (i < lines.length && !lines[i].trim().startsWith("```")) {
        codeLines.push(lines[i]);
        i++;
      }
      if (i < lines.length) i++;
      const code = <pre key={key} className="md-pre"><code>{codeLines.join("\n")}</code></pre>;
      blocks.push(codeLines.length <= LONG_CODE ? code
        : <details key={key} className="md-code"><summary>Show code · {codeLines.length} lines</summary>{code}</details>);
      key++;
      continue;
    }

    if (/^---+$/.test(trimmed)) {
      blocks.push(<hr key={key++} className="md-hr" />);
      i++;
      continue;
    }

    const heading = /^(#{1,6})\s+(.*)$/.exec(trimmed);
    if (heading) {
      const Tag = heading[1].length === 1 ? "h2" : heading[1].length === 2 ? "h3" : "h4";
      blocks.push(<Tag key={key++} className={`md-${Tag}`}>{renderInline(heading[2])}</Tag>);
      i++;
      continue;
    }

    if (trimmed === ">" || trimmed.startsWith("> ")) {
      const quoteLines: string[] = [];
      while (i < lines.length && (lines[i].trim() === ">" || lines[i].trim().startsWith("> "))) {
        const quoted = lines[i].trim().slice(2).replace(/^- /, "• ");
        if (quoted) quoteLines.push(quoted);
        i++;
      }
      blocks.push(
        <blockquote key={key++} className="md-quote">
          {quoteLines.map((ql, qi) => (
            <Fragment key={qi}>{renderInline(ql)}{qi < quoteLines.length - 1 ? <br /> : null}</Fragment>
          ))}
        </blockquote>,
      );
      continue;
    }

    if (trimmed.startsWith("|") && i + 1 < lines.length && /^\|?[\s:-]+\|/.test(lines[i + 1].trim())) {
      const parseRow = (row: string) =>
        row.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map(cell => cell.trim());
      const headers = parseRow(trimmed);
      i += 2;
      const rows: string[][] = [];
      while (i < lines.length && lines[i].trim().startsWith("|")) {
        rows.push(parseRow(lines[i]));
        i++;
      }
      blocks.push(
        <div key={key++} className="table-wrap md-table">
          <table>
            <thead>
              <tr>{headers.map((h, hi) => <th key={hi}>{renderInline(h)}</th>)}</tr>
            </thead>
            <tbody>
              {rows.map((r, ri) => (
                <tr key={ri}>
                  {headers.map((_, ci) => <td key={ci}>{renderInline(r[ci] || "")}</td>)}
                </tr>
              ))}
            </tbody>
          </table>
        </div>,
      );
      continue;
    }

    if (/^[-*•]\s+/.test(trimmed)) {
      const items: string[] = [];
      while (i < lines.length && /^[-*•]\s+/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^[-*•]\s+/, ""));
        i++;
      }
      blocks.push(
        <ul key={key++} className="md-list">
          {items.map((item, li) => <li key={li}>{renderInline(item)}</li>)}
        </ul>,
      );
      continue;
    }

    if (/^\d+\.\s+/.test(trimmed)) {
      const items: string[] = [];
      while (i < lines.length && /^\d+\.\s+/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^\d+\.\s+/, ""));
        i++;
      }
      blocks.push(
        <ol key={key++} className="md-list">
          {items.map((item, li) => <li key={li}>{renderInline(item)}</li>)}
        </ol>,
      );
      continue;
    }

    // Always take this line: a line no rule above claims must still move the reader on, or the page hangs.
    const paraLines: string[] = [trimmed];
    i++;
    while (
      i < lines.length
      && lines[i].trim()
      && !lines[i].trim().startsWith("```")
      && !/^#{1,6}\s/.test(lines[i].trim())
      && !lines[i].trim().startsWith("> ")
      && !/^---+$/.test(lines[i].trim())
      && !/^[-*•]\s+/.test(lines[i].trim())
      && !/^\d+\.\s+/.test(lines[i].trim())
      && !(lines[i].trim().startsWith("|") && i + 1 < lines.length && /^\|?[\s:-]+\|/.test(lines[i + 1].trim()))
    ) {
      paraLines.push(lines[i].trim());
      i++;
    }
    blocks.push(
      <p key={key++} className="md-p">
        {paraLines.map((pl, pi) => (
          <Fragment key={pi}>{renderInline(pl)}{pi < paraLines.length - 1 ? <br /> : null}</Fragment>
        ))}
      </p>,
    );
  }

  return <div className="md-body">{blocks}</div>;
}
