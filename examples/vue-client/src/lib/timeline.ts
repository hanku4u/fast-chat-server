// Turns a room's live timeline into what the UI shows. The server doesn't bundle
// relations (no /relations endpoint), so reactions, edits, thread replies and
// approval outcomes are aggregated here from the events in the timeline.
import { EventStatus, EventType, type MatrixEvent, type Room } from "matrix-js-sdk";

export interface AgentInfoField {
  agent: string;
  model?: string;
  run_id?: string;
  status?: string;
  /** For "needs_provider" and "needs_connection" notices: who has to act. */
  user?: string;
  /** For "needs_connection" notices: the services to connect. */
  services?: string[];
  /** For "needs_connection" notices: "missing", "refused", "unreadable" or "remote". */
  reason?: string;
}

export interface ApprovalRequest {
  run_id: string;
  tools: { tool_call_id?: string; tool_name: string; args: Record<string, unknown> }[];
  approve_key: string;
  deny_key: string;
  min_power_level?: number;
  /** "requester": only the person who asked may approve (the tools act as them). */
  approval_by?: "power_level" | "requester";
  requester?: string;
}

export interface Reaction {
  key: string;
  senders: string[];
  /** My reaction's event ID, so clicking again removes it. */
  mine?: string;
}

export interface MediaInfo {
  mxc: string;
  mimetype?: string;
  size?: number;
  name: string;
  width?: number;
  height?: number;
}

/** A document (artifact) version a message carries: its fcs.artifact field. */
export interface ArtifactRef {
  id: string;
  kind: "markdown" | "text" | "csv";
  title: string;
  version: number;
}

const ARTIFACT_KINDS = new Set(["markdown", "text", "csv"]);

/** The fcs.artifact of a file message, or undefined (not one, or malformed). */
export function artifactOf(content: Record<string, any>): ArtifactRef | undefined {
  const a = content["fcs.artifact"];
  if (content.msgtype !== "m.file" || typeof content.url !== "string" || !content.url.startsWith("mxc://")) return undefined;
  if (!a || typeof a !== "object") return undefined;
  if (typeof a.id !== "string" || !/^[A-Za-z0-9_-]{1,64}$/.test(a.id)) return undefined;
  if (!ARTIFACT_KINDS.has(a.kind) || typeof a.title !== "string" || !a.title.trim()) return undefined;
  if (!Number.isInteger(a.version) || a.version < 1) return undefined;
  return { id: a.id, kind: a.kind, title: a.title.trim().slice(0, 200), version: a.version };
}

/** One version of a document, as sent in the room. */
export interface ArtifactVersion extends ArtifactRef {
  eventId: string;
  sender: string;
  ts: number;
  media: MediaInfo;
}

export interface MessageItem {
  kind: "message";
  id: string;
  event: MatrixEvent;
  sender: string;
  ts: number;
  msgtype: string;
  body: string;
  /** The formatted_body (HTML, unsanitized: sanitize before showing it), if any. */
  html?: string;
  edited: boolean;
  redacted: boolean;
  pending: boolean;
  failed: boolean;
  media?: MediaInfo;
  artifact?: ArtifactRef;
  /** For a document version: whether it's the latest one loaded. */
  artifactLatest?: boolean;
  replyTo?: string;
  threadRoot?: string;
  thread?: { count: number; lastTs: number; lastSender: string };
  reactions: Reaction[];
  agent?: AgentInfoField;
  approval?: ApprovalRequest;
  /** For approval requests: the agent's follow-up, once a decision was made. */
  approvalOutcome?: "approved" | "denied";
  readBy: string[];
}

export interface StateItem {
  kind: "state";
  id: string;
  ts: number;
  text: string;
}

export type TimelineItem = MessageItem | StateItem;

const STATE_TYPES = new Set<string>([
  EventType.RoomCreate,
  EventType.RoomMember,
  EventType.RoomName,
  EventType.RoomTopic,
  EventType.RoomCanonicalAlias,
  EventType.RoomJoinRules,
  EventType.RoomPowerLevels,
  EventType.RoomAvatar,
  EventType.SpaceParent,
]);

export function relation(event: MatrixEvent): Record<string, any> | undefined {
  // Redacted events lose their content, including the relation.
  return event.getWireContent()?.["m.relates_to"];
}

export function threadRootOf(event: MatrixEvent): string | undefined {
  const rel = relation(event);
  return rel?.rel_type === "m.thread" ? rel.event_id : undefined;
}

function stripReplyFallback(body: string): string {
  // Older clients quote the parent as "> <@user> text" lines before a blank line.
  if (!body.startsWith("> ")) return body;
  const end = body.indexOf("\n\n");
  return end === -1 ? body : body.slice(end + 2);
}

export function nameOf(room: Room | null, userId: string): string {
  return room?.getMember(userId)?.name ?? userId;
}

function stateText(event: MatrixEvent, room: Room): string | null {
  const who = nameOf(room, event.getSender()!);
  const content = event.getContent();
  const prev = event.getPrevContent();
  switch (event.getType()) {
    case EventType.RoomCreate:
      return `${who} created the room (version ${content.room_version ?? "1"})`;
    case EventType.RoomMember: {
      const target = content.displayname ?? event.getStateKey();
      const self = event.getStateKey() === event.getSender();
      const reason = content.reason ? `: ${content.reason}` : "";
      switch (content.membership) {
        case "join":
          if (prev.membership === "join") {
            if (prev.displayname !== content.displayname)
              return `${prev.displayname ?? event.getStateKey()} is now ${content.displayname}`;
            return prev.avatar_url !== content.avatar_url ? `${target} changed their avatar` : null;
          }
          return `${target} joined`;
        case "invite":
          return `${who} invited ${target}`;
        case "leave":
          if (prev.membership === "invite" && self) return `${target} declined the invite`;
          if (prev.membership === "ban") return `${who} unbanned ${event.getStateKey()}`;
          return self ? `${target} left` : `${who} removed ${prev.displayname ?? event.getStateKey()}${reason}`;
        case "ban":
          return `${who} banned ${prev.displayname ?? event.getStateKey()}${reason}`;
        default:
          return null;
      }
    }
    case EventType.RoomName:
      return content.name ? `${who} named the room "${content.name}"` : `${who} removed the room name`;
    case EventType.RoomTopic:
      return `${who} set the topic: ${content.topic ?? ""}`;
    case EventType.RoomCanonicalAlias:
      return content.alias ? `${who} set the address ${content.alias}` : `${who} removed the room address`;
    case EventType.RoomJoinRules: {
      if (content.join_rule === "restricted" || content.join_rule === "knock_restricted") {
        const spaceId = (content.allow ?? []).find((a: { room_id?: string }) => a?.room_id)?.room_id;
        const space = spaceId ? room.client.getRoom(spaceId)?.name : undefined;
        return `${who} let members of ${space ?? "its space"} join without an invite`;
      }
      return `${who} made the room ${content.join_rule === "public" ? "public" : "invite only"}`;
    }
    case EventType.SpaceParent: {
      const space = room.client.getRoom(event.getStateKey()!)?.name ?? "a space";
      if (Array.isArray(content.via) && content.via.length) return `${who} added the room to ${space}`;
      return Array.isArray(prev.via) && prev.via.length ? `${who} removed the room from ${space}` : null;
    }
    case EventType.RoomPowerLevels:
      return `${who} changed permissions`;
    case EventType.RoomAvatar:
      return `${who} changed the room avatar`;
    default:
      return null;
  }
}

export function mediaOf(content: Record<string, any>): MediaInfo | undefined {
  if (!["m.image", "m.file", "m.video", "m.audio"].includes(content.msgtype) || !content.url) {
    return undefined;
  }
  return {
    mxc: content.url,
    mimetype: content.info?.mimetype,
    size: content.info?.size,
    width: content.info?.w,
    height: content.info?.h,
    name: content.filename ?? content.body ?? "file",
  };
}

export interface BuiltTimeline {
  main: TimelineItem[];
  /** All thread replies, by root event ID, oldest first. */
  threads: Map<string, MessageItem[]>;
  byId: Map<string, MessageItem>;
  /** Each document's versions in the loaded timeline, by artifact ID, oldest first. */
  artifacts: Map<string, ArtifactVersion[]>;
}

export function buildTimeline(room: Room, myUserId: string): BuiltTimeline {
  const events = [...room.getLiveTimeline().getEvents(), ...room.getPendingEvents()];
  const reactions = new Map<string, Map<string, Reaction>>();
  const edits = new Map<string, MatrixEvent>();
  const repliesTo = new Map<string, MatrixEvent[]>();

  for (const event of events) {
    if (event.isRedacted()) continue;
    const rel = relation(event);
    if (!rel) continue;
    if (event.getType() === EventType.Reaction && rel.rel_type === "m.annotation") {
      const byKey = reactions.get(rel.event_id) ?? new Map<string, Reaction>();
      const entry: Reaction = byKey.get(rel.key) ?? { key: String(rel.key), senders: [] };
      if (!entry.senders.includes(event.getSender()!)) entry.senders.push(event.getSender()!);
      if (event.getSender() === myUserId) entry.mine = event.getId();
      byKey.set(rel.key, entry);
      reactions.set(rel.event_id, byKey);
    } else if (rel.rel_type === "m.replace") {
      const original = events.find((e) => e.getId() === rel.event_id);
      // Only the original sender may edit.
      if (original && original.getSender() === event.getSender()) edits.set(rel.event_id, event);
    }
    const parent = rel["m.in_reply_to"]?.event_id;
    if (parent && !rel.is_falling_back) {
      repliesTo.set(parent, [...(repliesTo.get(parent) ?? []), event]);
    }
  }

  // Read receipts: show each user on the newest message they have read.
  const readers = new Map<string, string[]>();
  for (const member of room.getJoinedMembers()) {
    if (member.userId === myUserId) continue;
    const upTo = room.getEventReadUpTo(member.userId);
    if (upTo) readers.set(upTo, [...(readers.get(upTo) ?? []), member.userId]);
  }

  const main: TimelineItem[] = [];
  const threads = new Map<string, MessageItem[]>();
  const byId = new Map<string, MessageItem>();
  const artifacts = new Map<string, ArtifactVersion[]>();

  for (const event of events) {
    const type = event.getType();
    if (event.isState() && STATE_TYPES.has(type)) {
      const text = stateText(event, room);
      if (text) main.push({ kind: "state", id: event.getId()!, ts: event.getTs(), text });
      continue;
    }
    if (type !== EventType.RoomMessage) continue;
    const rel = relation(event);
    if (rel?.rel_type === "m.replace") continue;

    const redacted = event.isRedacted();
    const edit = edits.get(event.getId()!);
    const content = edit?.getContent()["m.new_content"] ?? event.getContent();
    const id = event.getId()!;
    const item: MessageItem = {
      kind: "message",
      id,
      event,
      sender: event.getSender()!,
      ts: event.getTs(),
      msgtype: redacted ? "m.text" : String(content.msgtype ?? "m.text"),
      body: redacted ? "" : stripReplyFallback(String(content.body ?? "")),
      html:
        !redacted && content.format === "org.matrix.custom.html" && typeof content.formatted_body === "string"
          ? content.formatted_body
          : undefined,
      edited: !!edit,
      redacted,
      pending: !!event.status && event.status !== EventStatus.SENT,
      failed: event.status === EventStatus.NOT_SENT,
      media: redacted ? undefined : mediaOf(content),
      artifact: redacted || edit ? undefined : artifactOf(content),
      replyTo: rel?.is_falling_back ? undefined : rel?.["m.in_reply_to"]?.event_id,
      threadRoot: threadRootOf(event),
      reactions: [...(reactions.get(id)?.values() ?? [])],
      agent: event.getContent()["fcs.agent"],
      approval: redacted ? undefined : event.getContent()["fcs.agent.approval_request"],
      readBy: readers.get(id) ?? [],
    };
    if (item.approval) {
      // The resumed run answers as a reply to the approval notice.
      const followUp = (repliesTo.get(id) ?? []).find((e) => e.getSender() === item.sender);
      if (followUp) {
        const body = String(followUp.getContent().body ?? "").toLowerCase();
        item.approvalOutcome = body.includes("denied") ? "denied" : "approved";
      }
    }
    byId.set(id, item);
    if (item.artifact && item.media && !item.pending) {
      const versions = artifacts.get(item.artifact.id) ?? [];
      versions.push({ ...item.artifact, eventId: id, sender: item.sender, ts: item.ts, media: item.media });
      artifacts.set(item.artifact.id, versions);
    }
    if (item.threadRoot) {
      threads.set(item.threadRoot, [...(threads.get(item.threadRoot) ?? []), item]);
    } else {
      main.push(item);
    }
  }

  for (const versions of artifacts.values()) {
    const last = versions.at(-1);
    if (last) byId.get(last.eventId)!.artifactLatest = true;
  }

  for (const [root, replies] of threads) {
    const rootItem = byId.get(root);
    const last = replies[replies.length - 1];
    if (rootItem && last) {
      rootItem.thread = { count: replies.length, lastTs: last.ts, lastSender: last.sender };
    }
  }
  return { main, threads, byId, artifacts };
}

/** Messages from others after my read receipt (the server reports no unread counts). */
export function unreadCount(room: Room, myUserId: string): number {
  const events = room.getLiveTimeline().getEvents();
  const readUpTo = room.getEventReadUpTo(myUserId);
  let count = 0;
  for (let i = events.length - 1; i >= 0; i--) {
    const e = events[i];
    if (e.getId() === readUpTo || e.getSender() === myUserId) break;
    if (e.getType() === EventType.RoomMessage && !relation(e)?.rel_type?.startsWith("m.replace")) {
      count++;
    }
  }
  return count;
}

export function lastActivity(room: Room): number {
  const events = room.getLiveTimeline().getEvents();
  return events.length ? events[events.length - 1].getTs() : 0;
}
