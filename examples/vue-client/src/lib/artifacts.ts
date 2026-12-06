// Documents (artifacts): file messages with an fcs.artifact field, shown in the
// artifact panel. Their text is written by agents (LLMs) and people, so Markdown
// is rendered without raw HTML and then sanitized like any message's HTML.
import { EventType, type MatrixEvent, type Room } from "matrix-js-sdk";
import MarkdownIt from "markdown-it";
import { sanitizeHtml } from "./html";
import { mediaUrl } from "./media";
import { me } from "./session";
import { type ArtifactVersion, threadRootOf } from "./timeline";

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

// --- editing ---------------------------------------------------------------------
// Someone editing a document says so with fcs.artifact.editing events (clients
// don't show them), renewed while they edit, and "editing": false when they save
// or stop. One person edits at a time: the earliest to start. Agents don't update
// a document someone is editing.

export const EDITING_TYPE = "fcs.artifact.editing";
/** How long an editing event counts for; editors renew it well before. */
export const EDIT_TTL_MS = 10 * 60_000;
export const EDIT_RENEW_MS = 3 * 60_000;
const MAX_EDITING_MS = 15 * 60_000;

export interface Editor {
  userId: string;
  startedTs: number;
}

/** Who is editing a document now, the earliest to start first. */
export function activeEditors(room: Room, artifactId: string, now: number): Editor[] {
  const events = [...room.getLiveTimeline().getEvents(), ...room.getPendingEvents()];
  const newest = new Map<string, MatrixEvent>();
  for (const event of events) {
    if (event.getType() !== EDITING_TYPE || event.isRedacted()) continue;
    if (event.getContent().id !== artifactId) continue;
    newest.set(event.getSender()!, event); // oldest first: the last one wins
  }
  const editors: Editor[] = [];
  for (const [userId, event] of newest) {
    const content = event.getContent();
    const sent = event.getTs();
    if (content.editing !== true || typeof content.expires_ts !== "number") continue;
    if (Math.min(content.expires_ts, sent + MAX_EDITING_MS) <= now) continue;
    const started = typeof content.started_ts === "number" && content.started_ts <= sent ? content.started_ts : sent;
    editors.push({ userId, startedTs: started });
  }
  return editors.sort((a, b) => a.startedTs - b.startedTs || a.userId.localeCompare(b.userId));
}

export async function sendEditing(roomId: string, artifactId: string, editing: boolean, startedTs: number): Promise<void> {
  const content = { id: artifactId, editing, started_ts: startedTs, expires_ts: Date.now() + EDIT_TTL_MS };
  await me().sendEvent(roomId, EDITING_TYPE as never, content as never);
}

const KINDS: Record<string, { ext: string; mimetype: string }> = {
  markdown: { ext: ".md", mimetype: "text/markdown" },
  text: { ext: ".txt", mimetype: "text/plain" },
  csv: { ext: ".csv", mimetype: "text/csv" },
};

/** "Release notes" → "release-notes.md" (as the server names them). */
export function artifactFilename(title: string, kind: string): string {
  const stem = title.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 80).replace(/-+$/, "");
  return (stem || "document") + KINDS[kind].ext;
}

/** Save text as the next version of a document, where its latest version is (its
 * thread, if it's in one). Returns the new version number. */
export async function saveVersion(room: Room, latest: ArtifactVersion, title: string, text: string): Promise<number> {
  const c = me();
  const kind = KINDS[latest.kind];
  const mimetype = `${kind.mimetype}; charset=utf-8`;
  const filename = artifactFilename(title, latest.kind);
  const bytes = new TextEncoder().encode(text);
  const { content_uri } = await c.uploadContent(new Blob([bytes], { type: mimetype }), { name: filename, type: mimetype });
  const version = latest.version + 1;
  const content: Record<string, unknown> = {
    msgtype: "m.file",
    body: `${title} (version ${version})`,
    filename,
    url: content_uri,
    info: { mimetype, size: bytes.length },
    "fcs.artifact": { id: latest.id, kind: latest.kind, title, version },
  };
  const latestEvent = room.findEventById(latest.eventId);
  const root = latestEvent ? threadRootOf(latestEvent) : undefined;
  if (root) {
    content["m.relates_to"] = {
      rel_type: "m.thread",
      event_id: root,
      is_falling_back: true,
      "m.in_reply_to": { event_id: latest.eventId },
    };
  }
  await c.sendEvent(room.roomId, EventType.RoomMessage, content as never);
  return version;
}
