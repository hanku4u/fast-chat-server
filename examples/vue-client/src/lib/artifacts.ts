// Documents (artifacts): file messages with an fcs.artifact field, shown in the
// artifact panel. Their text is written by agents (LLMs) and people, so Markdown
// is rendered without raw HTML and then sanitized like any message's HTML.
import MarkdownIt from "markdown-it";
import { sanitizeHtml } from "./html";
import { mediaUrl } from "./media";

const markdown = new MarkdownIt({ html: false, linkify: true });

/** Markdown as safe HTML: CommonMark with tables and strikethrough, no raw HTML or images. */
export function renderMarkdown(text: string): string {
  return sanitizeHtml(markdown.render(text));
}

const texts = new Map<string, Promise<string>>();

/** The text of a version (UTF-8), downloaded once per file. */
export function artifactText(mxc: string): Promise<string> {
  let text = texts.get(mxc);
  if (!text) {
    text = mediaUrl(mxc)
      .then((url) => fetch(url))
      .then((res) => res.arrayBuffer())
      .then((buf) => new TextDecoder("utf-8").decode(buf));
    texts.set(mxc, text);
    text.catch(() => texts.delete(mxc));
  }
  return text;
}

/** Rows of a CSV (RFC 4180: quoted fields, "" for a quote, newlines in quotes). */
export function parseCsv(text: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let field = "";
  let quoted = false;
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (quoted) {
      if (ch === '"' && text[i + 1] === '"') {
        field += '"';
        i++;
      } else if (ch === '"') quoted = false;
      else field += ch;
    } else if (ch === '"' && field === "") quoted = true;
    else if (ch === ",") {
      row.push(field);
      field = "";
    } else if (ch === "\n" || ch === "\r") {
      if (ch === "\r" && text[i + 1] === "\n") i++;
      row.push(field);
      rows.push(row);
      row = [];
      field = "";
    } else field += ch;
  }
  if (field !== "" || row.length) {
    row.push(field);
    rows.push(row);
  }
  return rows;
}

/** Save text as a file (a download in the browser). */
export function saveText(text: string, filename: string, mimetype: string): void {
  const url = URL.createObjectURL(new Blob([text], { type: mimetype }));
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}
