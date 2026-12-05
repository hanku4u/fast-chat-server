<script setup lang="ts">
// Room settings: overview (avatar, name, topic, facts), privacy (who can join, the
// room directory), roles (what each role may do) and the danger zone (leave, and
// delete for server admins). Each field is enabled only if the user's power level
// allows that change; the server checks again.
import { EventType, JoinRule, type Room, Visibility } from "matrix-js-sdk";
import { computed, ref, watchEffect } from "vue";
import ModalDialog from "./ModalDialog.vue";
import UserAvatar from "./UserAvatar.vue";
import { uploadAvatar } from "../lib/media";
import { errorText, me, serverOf, track } from "../lib/session";
import {
  addToSpace,
  canManageRooms,
  currentSpaceId,
  moveInSpace,
  openSpace,
  parentSpaceOf,
  removeFromSpace,
  spaceRooms,
} from "../lib/spaces";
import { adminInfo, canSendState, deleteRoom, dialog, isDirect, leaveRoom, notify, powerLevel, roomRole, settingsTab } from "../lib/store";

const props = defineProps<{ room: Room }>();
const emit = defineEmits<{ close: [] }>();
const c = me();
const myId = c.getUserId()!;

// A space uses the same settings, with its own words and a Rooms tab.
const isSpace = props.room.isSpaceRoom();
const noun = isSpace ? "space" : "room";
const Noun = isSpace ? "Space" : "Room";

type Tab = "overview" | "rooms" | "privacy" | "roles" | "danger";
const tab = ref<Tab>(settingsTab.value === "rooms" && !isSpace ? "overview" : settingsTab.value);
const tabs: { id: Tab; label: string }[] = [
  { id: "overview", label: "Overview" },
  ...(isSpace ? [{ id: "rooms" as Tab, label: "Rooms" }] : []),
  { id: "privacy", label: "Privacy" },
  { id: "roles", label: "Roles" },
  { id: "danger", label: "Danger zone" },
];

const state = (type: string) => props.room.currentState.getStateEvents(type, "")?.getContent() ?? {};

const can = computed(() => {
  track();
  return {
    name: canSendState(props.room, EventType.RoomName),
    topic: canSendState(props.room, EventType.RoomTopic),
    avatar: canSendState(props.room, EventType.RoomAvatar),
    joinRules: canSendState(props.room, EventType.RoomJoinRules),
    // The server lets members who may set the address change the directory listing.
    publish: canSendState(props.room, EventType.RoomCanonicalAlias) || !!adminInfo.value,
    powerLevels: canSendState(props.room, EventType.RoomPowerLevels),
  };
});

// --- overview -----------------------------------------------------------------------
const name = ref("");
const topic = ref("");
watchEffect(() => {
  track();
  name.value = state(EventType.RoomName).name ?? "";
  topic.value = state(EventType.RoomTopic).topic ?? "";
});
const savedName = computed(() => {
  track();
  return state(EventType.RoomName).name ?? "";
});
const savedTopic = computed(() => {
  track();
  return state(EventType.RoomTopic).topic ?? "";
});
const dirty = computed(() => name.value.trim() !== savedName.value || topic.value.trim() !== savedTopic.value);
const fileInput = ref<HTMLInputElement | null>(null);

const facts = computed(() => {
  track();
  const create = props.room.currentState.getStateEvents(EventType.RoomCreate, "");
  const servers = new Map<string, number>();
  for (const m of props.room.getJoinedMembers()) servers.set(serverOf(m.userId), (servers.get(serverOf(m.userId)) ?? 0) + 1);
  return {
    alias: state(EventType.RoomCanonicalAlias).alias as string | undefined,
    version: create?.getContent().room_version ?? "1",
    creator: create?.getSender() ?? "",
    servers: [...servers].sort((a, b) => b[1] - a[1]),
  };
});

async function run(action: () => Promise<unknown>, done?: string): Promise<boolean> {
  try {
    await action();
    if (done) notify(done);
    return true;
  } catch (e) {
    notify(errorText(e), true);
    return false;
  }
}

async function saveOverview(): Promise<void> {
  await run(async () => {
    if (name.value.trim() !== savedName.value) await c.setRoomName(props.room.roomId, name.value.trim());
    if (topic.value.trim() !== savedTopic.value) await c.setRoomTopic(props.room.roomId, topic.value.trim());
  }, `${Noun} settings saved`);
}

async function changeAvatar(files: FileList | null): Promise<void> {
  const file = files?.[0];
  if (!file) return;
  await run(async () => {
    const url = await uploadAvatar(file);
    await c.sendStateEvent(props.room.roomId, EventType.RoomAvatar, { url });
  }, `${Noun} icon updated`);
}

const copy = (text: string) => run(() => navigator.clipboard.writeText(text), "Copied");

// --- privacy ------------------------------------------------------------------------
const published = ref<boolean | null>(null);
watchEffect(async () => {
  try {
    published.value = (await c.getRoomDirectoryVisibility(props.room.roomId)).visibility === "public";
  } catch {
    published.value = null;
  }
});
const joinRule = computed(() => {
  track();
  return (state(EventType.RoomJoinRules).join_rule as string | undefined) ?? "invite";
});

// A room in a space may let the space's members join it without an invite.
const parentSpace = computed(() => (isSpace ? null : parentSpaceOf(props.room)));

function setJoinRule(rule: JoinRule): Promise<boolean> {
  const content: Record<string, unknown> = { join_rule: rule };
  if (rule === JoinRule.Restricted && parentSpace.value) {
    content.allow = [{ type: "m.room_membership", room_id: parentSpace.value.roomId }];
  }
  const done =
    rule === JoinRule.Public
      ? "Anyone on the server can now join"
      : rule === JoinRule.Restricted
        ? `Members of ${parentSpace.value?.name} can now join`
        : `The ${noun} is now invite only`;
  return run(() => c.sendStateEvent(props.room.roomId, EventType.RoomJoinRules, content as never), done);
}

async function setPublished(on: boolean): Promise<void> {
  const ok = await run(
    () => c.setRoomDirectoryVisibility(props.room.roomId, on ? Visibility.Public : Visibility.Private),
    on ? "Listed in the room directory" : "Removed from the room directory",
  );
  if (ok) published.value = on;
}

// --- roles --------------------------------------------------------------------------
const myLevel = computed(() => {
  track();
  return powerLevel(props.room, myId);
});
const levels = computed(() => {
  track();
  return state(EventType.RoomPowerLevels) as Record<string, unknown>;
});

interface Permission {
  key: string;
  label: string;
  hint: string;
  fallback: number;
}
const permissions: Permission[] = isSpace
  ? [
      { key: "invite", label: "Invite people", hint: "Invite others to the space", fallback: 0 },
      { key: "kick", label: "Remove members", hint: "Remove someone from the space", fallback: 50 },
      { key: "ban", label: "Ban members", hint: "Remove someone and stop them rejoining", fallback: 50 },
      { key: "state_default", label: "Manage the space", hint: "Name, icon, privacy, and which rooms are in it", fallback: 50 },
    ]
  : [
      { key: "events_default", label: "Send messages", hint: "Write in the room", fallback: 0 },
      { key: "invite", label: "Invite people", hint: "Invite others, including agents", fallback: 0 },
      { key: "redact", label: "Delete others' messages", hint: "Everyone may delete their own", fallback: 50 },
      { key: "kick", label: "Remove members", hint: "Remove someone from the room", fallback: 50 },
      { key: "ban", label: "Ban members", hint: "Remove someone and stop them rejoining", fallback: 50 },
      { key: "state_default", label: "Change room settings", hint: "Name, topic, icon, privacy", fallback: 50 },
    ];
const levelOf = (p: Permission) => {
  const v = levels.value[p.key];
  return typeof v === "number" ? v : p.fallback;
};
const choices = [
  { value: 0, label: "Everyone" },
  { value: 50, label: "Moderators and admins" },
  { value: 100, label: "Admins only" },
];
const nearest = (v: number) => (v >= 100 ? 100 : v >= 50 ? 50 : 0);

const setPermission = (p: Permission, value: number) =>
  run(
    () => c.sendStateEvent(props.room.roomId, EventType.RoomPowerLevels, { ...levels.value, [p.key]: value }),
    `${p.label}: ${choices.find((x) => x.value === value)?.label.toLowerCase()}`,
  );

const roleCounts = computed(() => {
  track();
  const joined = props.room.getJoinedMembers();
  return {
    admins: joined.filter((m) => m.powerLevel >= 100).length,
    moderators: joined.filter((m) => m.powerLevel >= 50 && m.powerLevel < 100).length,
  };
});

// --- rooms (spaces only) -----------------------------------------------------------
const manage = computed(() => {
  track();
  return isSpace && canManageRooms(props.room);
});
const children = computed(() => {
  track();
  return isSpace
    ? spaceRooms(props.room).map((ch) => ({
        roomId: ch.roomId,
        name: ch.room?.name ?? ch.summary?.name ?? ch.roomId,
        joined: ch.room?.getMyMembership() === "join",
      }))
    : [];
});
const addable = computed(() => {
  track();
  const inSpace = new Set(children.value.map((ch) => ch.roomId));
  return c
    .getRooms()
    .filter((r) => r.getMyMembership() === "join" && !r.isSpaceRoom() && !isDirect(r) && !inSpace.has(r.roomId))
    .sort((a, b) => a.name.localeCompare(b.name));
});
const busyRoom = ref<string | null>(null);
async function changeRooms(roomId: string, action: () => Promise<unknown>, done: string): Promise<void> {
  busyRoom.value = roomId;
  await run(action, done);
  busyRoom.value = null;
}
function createRoomHere(): void {
  if (currentSpaceId.value !== props.room.roomId) openSpace(props.room.roomId);
  dialog.value = "create";
}

// --- danger zone --------------------------------------------------------------------
const confirmName = ref("");
const reason = ref("");
const deleting = ref(false);

async function leave(): Promise<void> {
  if (await leaveRoom(props.room)) emit("close");
}

async function remove(): Promise<void> {
  deleting.value = true;
  if (await deleteRoom(props.room, reason.value.trim())) emit("close");
  deleting.value = false;
}
</script>

<template>
  <ModalDialog :title="`${room.name} settings`" wide flush @close="emit('close')">
    <div class="settings">
      <nav class="tabs" aria-label="Settings sections">
        <div class="tabs-title">{{ room.name }}</div>
        <button
          v-for="t in tabs"
          :key="t.id"
          :class="{ active: tab === t.id, danger: t.id === 'danger' }"
          :aria-current="tab === t.id ? 'page' : undefined"
          @click="tab = t.id"
        >
          {{ t.label }}
        </button>
      </nav>

      <section v-if="tab === 'overview'" class="pane">
        <h3>Overview</h3>
        <div class="row top">
          <button class="avatar-button" :disabled="!can.avatar" :title="`Change the ${noun} icon`" @click="fileInput?.click()">
            <UserAvatar :name="room.name" :mxc="room.getMxcAvatarUrl()" :size="80" />
            <span v-if="can.avatar" class="small">Change icon</span>
          </button>
          <input ref="fileInput" type="file" accept="image/*" hidden @change="changeAvatar(($event.target as HTMLInputElement).files)" />
          <form class="grow" @submit.prevent="saveOverview">
            <label for="rs-name">{{ Noun }} name</label>
            <input id="rs-name" v-model="name" class="full" :disabled="!can.name" />
            <label for="rs-topic">Topic</label>
            <textarea id="rs-topic" v-model="topic" class="full" rows="3" :disabled="!can.topic" :placeholder="`What is this ${noun} about?`" />
            <div v-if="can.name || can.topic" class="row actions">
              <span v-if="dirty" class="small muted">Unsaved changes</span>
              <span class="spacer" />
              <button type="button" :disabled="!dirty" @click="name = savedName; topic = savedTopic">Reset</button>
              <button class="primary" :disabled="!dirty || !name.trim()">Save changes</button>
            </div>
          </form>
        </div>

        <h4>About this {{ noun }}</h4>
        <dl class="facts small">
          <dt>Address</dt>
          <dd><span class="mono">{{ facts.alias ?? "none" }}</span> <button v-if="facts.alias" class="link" @click="copy(facts.alias)">Copy</button></dd>
          <dt>{{ Noun }} ID</dt>
          <dd><span class="mono">{{ room.roomId }}</span> <button class="link" @click="copy(room.roomId)">Copy</button></dd>
          <dt>Created by</dt><dd class="mono">{{ facts.creator }}</dd>
          <dt>Version</dt><dd>{{ facts.version }}</dd>
        </dl>
        <h4>Servers in this {{ noun }}</h4>
        <ul class="servers small">
          <li v-for="[server, n] in facts.servers" :key="server">
            <span class="mono">{{ server }}</span>
            <span class="muted">{{ n }} {{ n === 1 ? "member" : "members" }}</span>
            <span class="badge" :class="{ ok: server === serverOf(myId) }">{{ server === serverOf(myId) ? "this server" : "federated" }}</span>
          </li>
        </ul>
      </section>

      <section v-else-if="tab === 'rooms'" class="pane">
        <h3>Rooms</h3>
        <p class="small muted">The rooms in this space, in the order members see them.</p>
        <ul class="children">
          <li v-for="(ch, i) in children" :key="ch.roomId">
            <span class="hash">#</span>
            <span class="grow">{{ ch.name }} <span v-if="!ch.joined" class="small muted">(you're not in it)</span></span>
            <template v-if="manage">
              <button class="icon" :disabled="i === 0 || !!busyRoom" :aria-label="`Move ${ch.name} up`" title="Move up" @click="changeRooms(ch.roomId, () => moveInSpace(room, ch.roomId, -1), 'Moved')">↑</button>
              <button class="icon" :disabled="i === children.length - 1 || !!busyRoom" :aria-label="`Move ${ch.name} down`" title="Move down" @click="changeRooms(ch.roomId, () => moveInSpace(room, ch.roomId, 1), 'Moved')">↓</button>
              <button class="link small" :disabled="!!busyRoom" @click="changeRooms(ch.roomId, () => removeFromSpace(room.roomId, ch.roomId), `Removed ${ch.name}`)">Remove</button>
            </template>
          </li>
          <li v-if="!children.length" class="muted small">No rooms yet.</li>
        </ul>
        <template v-if="manage">
          <div class="row add-row">
            <h4 class="grow">Add rooms you're in</h4>
            <button class="link small" @click="createRoomHere">Create a new room</button>
          </div>
          <ul class="children">
            <li v-for="r in addable" :key="r.roomId">
              <span class="hash">#</span>
              <span class="grow">{{ r.name }}</span>
              <button :disabled="!!busyRoom" :aria-label="`Add ${r.name}`" @click="changeRooms(r.roomId, () => addToSpace(room.roomId, r.roomId), `Added ${r.name}`)">Add</button>
            </li>
            <li v-if="!addable.length" class="muted small">All your rooms are in this space already.</li>
          </ul>
        </template>
        <p v-else class="small muted">Only people who may manage the space can change its rooms.</p>
      </section>

      <section v-else-if="tab === 'privacy'" class="pane">
        <h3>Privacy</h3>
        <h4>Who can join</h4>
        <div class="options">
          <label class="option" :class="{ disabled: !can.joinRules }">
            <input type="radio" name="join" :checked="joinRule !== 'public' && joinRule !== 'restricted'" :disabled="!can.joinRules" @change="setJoinRule(JoinRule.Invite)" />
            <span><b>Invite only</b><span class="small muted">People join when someone invites them.</span></span>
          </label>
          <label v-if="parentSpace || joinRule === 'restricted'" class="option" :class="{ disabled: !can.joinRules || !parentSpace }">
            <input type="radio" name="join" :checked="joinRule === 'restricted'" :disabled="!can.joinRules || !parentSpace" @change="setJoinRule(JoinRule.Restricted)" />
            <span>
              <b>Members of {{ parentSpace?.name ?? "its space" }}</b>
              <span class="small muted">Anyone in the space can find and join this room, without an invite.</span>
            </span>
          </label>
          <label class="option" :class="{ disabled: !can.joinRules }">
            <input type="radio" name="join" :checked="joinRule === 'public'" :disabled="!can.joinRules" @change="setJoinRule(JoinRule.Public)" />
            <span><b>Anyone on the server</b><span class="small muted">Anyone who can sign in to this server can join.</span></span>
          </label>
        </div>
        <h4>{{ isSpace ? "Explore" : "Room directory" }}</h4>
        <label v-if="published !== null" class="option" :class="{ disabled: !can.publish }">
          <input type="checkbox" :checked="published" :disabled="!can.publish" @change="setPublished(($event.target as HTMLInputElement).checked)" />
          <span><b>List in Explore</b><span class="small muted">The {{ noun }} shows up when people browse public rooms and spaces. Useful together with "Anyone on the server".</span></span>
        </label>
        <p v-else class="small muted">Couldn't read the directory listing.</p>
        <p v-if="!can.joinRules" class="small muted">Only moderators and admins can change these.</p>
      </section>

      <section v-else-if="tab === 'roles'" class="pane">
        <h3>Roles</h3>
        <p class="small muted">
          This {{ noun }} has {{ roleCounts.admins }} {{ roleCounts.admins === 1 ? "admin" : "admins" }} and
          {{ roleCounts.moderators }} {{ roleCounts.moderators === 1 ? "moderator" : "moderators" }}.
          Change someone's role from the member list. You are
          <b>{{ roomRole(myLevel) || "a member" }}</b>.
        </p>
        <table class="perms">
          <tbody>
            <tr v-for="p in permissions" :key="p.key">
              <td>
                <div>{{ p.label }}</div>
                <div class="small muted">{{ p.hint }}</div>
              </td>
              <td class="choice">
                <select
                  :value="nearest(levelOf(p))"
                  :disabled="!can.powerLevels"
                  :aria-label="p.label"
                  @change="setPermission(p, Number(($event.target as HTMLSelectElement).value))"
                >
                  <option v-for="o in choices" :key="o.value" :value="o.value" :disabled="o.value > myLevel">{{ o.label }}</option>
                </select>
              </td>
            </tr>
          </tbody>
        </table>
        <p v-if="!can.powerLevels" class="small muted">Only admins can change what each role may do.</p>
      </section>

      <section v-else class="pane">
        <h3>Danger zone</h3>
        <div class="danger-card">
          <div class="grow">
            <b>Leave {{ noun }}</b>
            <div class="small muted">
              You can rejoin later if the {{ noun }} is public, or if someone invites you.
              <template v-if="isSpace">You stay in its rooms; they move to Home.</template>
            </div>
          </div>
          <button class="danger-outline" @click="leave">Leave {{ noun }}</button>
        </div>
        <div v-if="adminInfo" class="danger-card column">
          <div>
            <b>Delete {{ noun }}</b>
            <div class="small muted">
              <template v-if="isSpace">The space's rooms are not deleted; they stay, outside any space.</template>
              For server admins. Everyone on this server is removed, the room's addresses are deleted and nobody here
              can join it again. Members on other servers keep their copy. This can't be undone from the client
              (Server admin → Rooms can unblock it).
            </div>
          </div>
          <label for="rs-reason">Reason (optional, shown to members)</label>
          <input id="rs-reason" v-model="reason" class="full" />
          <label for="rs-confirm">Type <b class="mono">{{ room.name }}</b> to confirm</label>
          <input id="rs-confirm" v-model="confirmName" class="full" autocomplete="off" />
          <div class="row">
            <span class="spacer" />
            <button class="danger" :disabled="confirmName !== room.name || deleting" @click="remove">
              {{ deleting ? "Deleting…" : `Delete ${noun}` }}
            </button>
          </div>
        </div>
      </section>
    </div>
  </ModalDialog>
</template>

<style scoped>
.settings { display: grid; grid-template-columns: 12rem 1fr; min-height: 26rem; }
.tabs { background: var(--modal-side); padding: 1rem 0.5rem; display: flex; flex-direction: column; gap: 2px; }
.tabs-title { font-size: 0.72rem; font-weight: 700; text-transform: uppercase; color: var(--muted); padding: 0 0.6rem 0.4rem; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.tabs button { background: none; text-align: left; padding: 0.4rem 0.6rem; color: var(--muted); }
.tabs button:hover:not(:disabled) { background: var(--sidebar-hover); color: var(--text); }
.tabs button.active { background: var(--sidebar-active); color: var(--strong); }
.tabs button.danger { color: var(--danger); }
.pane { padding: 1rem 1.5rem 1.5rem; overflow-y: auto; }
h3 { margin: 0 0 1rem; font-size: 1.15rem; }
h4 { margin: 1.5rem 0 0.4rem; font-size: 0.75rem; text-transform: uppercase; color: var(--muted); }
.top { align-items: flex-start; gap: 1.25rem; }
.grow { flex: 1; min-width: 0; }
.full { width: 100%; }
textarea { resize: vertical; }
label:first-child { margin-top: 0; }
.actions { margin-top: 0.75rem; }
.avatar-button { background: none; display: flex; flex-direction: column; align-items: center; gap: 0.35rem; padding: 0.25rem; color: var(--muted); }
.facts { display: grid; grid-template-columns: auto 1fr; gap: 0.3rem 1rem; margin: 0; }
.facts dt { color: var(--muted); }
.facts dd { margin: 0; word-break: break-all; }
.servers { list-style: none; padding: 0; margin: 0; }
.servers li { display: flex; gap: 0.6rem; align-items: center; padding: 0.15rem 0; }
.options { display: flex; flex-direction: column; gap: 0.4rem; }
.option { display: flex; align-items: flex-start; gap: 0.7rem; padding: 0.7rem 0.8rem; margin: 0; background: var(--panel-alt); border-radius: 6px; text-transform: none; letter-spacing: 0; font-size: 1em; font-weight: normal; color: var(--text); cursor: pointer; }
.option.disabled { cursor: default; opacity: 0.7; }
.option input { margin-top: 0.2rem; }
.option span { display: flex; flex-direction: column; gap: 0.1rem; }
.perms { width: 100%; border-collapse: collapse; }
.perms td { padding: 0.6rem 0; border-bottom: 1px solid var(--border); }
.perms .choice { text-align: right; }
.children { list-style: none; margin: 0; padding: 0; }
.children li { display: flex; align-items: center; gap: 0.5rem; padding: 0.35rem 0.25rem; border-bottom: 1px solid var(--border); }
.children .hash { color: var(--muted); width: 1rem; text-align: center; }
.add-row { margin-top: 0.75rem; }
.add-row h4 { margin-bottom: 0.4rem; }
.danger-card { display: flex; align-items: center; gap: 1rem; border: 1px solid var(--danger); border-radius: 6px; padding: 0.9rem 1rem; margin-bottom: 0.75rem; }
.danger-card.column { flex-direction: column; align-items: stretch; gap: 0; }
@media (max-width: 40rem) {
  .settings { grid-template-columns: 1fr; }
  .tabs { flex-direction: row; flex-wrap: wrap; }
}
</style>
