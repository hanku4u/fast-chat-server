<script setup lang="ts">
// Room details: settings, address and directory listing, members with power levels
// and moderation, invites (including users on other servers), and leaving.
import { EventType, JoinRule, type Room, type RoomMember, Visibility } from "matrix-js-sdk";
import { computed, ref, watchEffect } from "vue";
import UserAvatar from "./UserAvatar.vue";
import UserPicker from "./UserPicker.vue";
import { errorText, me, serverOf, track } from "../lib/session";
import { adminInfo, agents, canSendState, isAgent, notify, openRoom, panel, powerLevel } from "../lib/store";

const props = defineProps<{ room: Room }>();
const c = me();
const myId = c.getUserId()!;

const state = (type: string) => props.room.currentState.getStateEvents(type, "")?.getContent() ?? {};

const name = ref("");
const topic = ref("");
const inviting = ref(false);
const published = ref<boolean | null>(null);

watchEffect(() => {
  track();
  name.value = state(EventType.RoomName).name ?? "";
  topic.value = state(EventType.RoomTopic).topic ?? "";
});

watchEffect(async () => {
  try {
    const res = await c.getRoomDirectoryVisibility(props.room.roomId);
    published.value = res.visibility === "public";
  } catch {
    published.value = null;
  }
});

const info = computed(() => {
  track();
  const create = props.room.currentState.getStateEvents(EventType.RoomCreate, "");
  return {
    version: create?.getContent().room_version ?? "1",
    creator: create?.getSender() ?? "",
    alias: state(EventType.RoomCanonicalAlias).alias as string | undefined,
    joinRule: state(EventType.RoomJoinRules).join_rule ?? "invite",
    historyVisibility: state(EventType.RoomHistoryVisibility).history_visibility ?? "shared",
  };
});

const myLevel = computed(() => {
  track();
  return powerLevel(props.room, myId);
});
const levels = computed(() => {
  track();
  return state(EventType.RoomPowerLevels);
});
const can = computed(() => {
  track();
  return {
    name: canSendState(props.room, EventType.RoomName),
    topic: canSendState(props.room, EventType.RoomTopic),
    joinRules: canSendState(props.room, EventType.RoomJoinRules),
    // The server lets members who may set the address change the directory listing.
    publish: canSendState(props.room, EventType.RoomCanonicalAlias),
    powerLevels: canSendState(props.room, EventType.RoomPowerLevels),
    invite: myLevel.value >= (levels.value.invite ?? 0),
    kick: myLevel.value >= (levels.value.kick ?? 50),
    ban: myLevel.value >= (levels.value.ban ?? 50),
  };
});

const groups = computed(() => {
  track();
  const members = props.room.getMembers();
  const byLevel = (a: RoomMember, b: RoomMember) => b.powerLevel - a.powerLevel || a.name.localeCompare(b.name);
  return {
    joined: members.filter((m) => m.membership === "join").sort(byLevel),
    invited: members.filter((m) => m.membership === "invite").sort(byLevel),
    banned: members.filter((m) => m.membership === "ban").sort(byLevel),
  };
});

const servers = computed(() => {
  const counts = new Map<string, number>();
  for (const m of groups.value.joined) counts.set(serverOf(m.userId), (counts.get(serverOf(m.userId)) ?? 0) + 1);
  return [...counts].sort((a, b) => b[1] - a[1]);
});

const missingAgents = computed(() => {
  track();
  return agents.value.filter((a) => {
    const membership = props.room.getMember(a.user_id)?.membership;
    return !membership || membership === "leave";
  });
});

function role(level: number): string {
  if (level >= 100) return "Admin";
  if (level >= 50) return "Moderator";
  return "";
}

async function run(action: () => Promise<unknown>, done?: string): Promise<void> {
  try {
    await action();
    if (done) notify(done);
  } catch (e) {
    notify(errorText(e), true);
  }
}

const saveName = () => run(() => c.setRoomName(props.room.roomId, name.value.trim()), "Room name saved");
const saveTopic = () => run(() => c.setRoomTopic(props.room.roomId, topic.value.trim()), "Topic saved");

async function setPublic(on: boolean): Promise<void> {
  await run(async () => {
    await c.setRoomDirectoryVisibility(props.room.roomId, on ? Visibility.Public : Visibility.Private);
    if (can.value.joinRules) {
      await c.sendStateEvent(props.room.roomId, EventType.RoomJoinRules, { join_rule: on ? JoinRule.Public : JoinRule.Invite });
    }
    published.value = on;
  }, on ? "Listed in the room directory" : "Removed from the room directory");
}

const invite = (userId: string) => run(() => c.invite(props.room.roomId, userId), `Invited ${userId}`);
const kick = (m: RoomMember) => {
  const reason = prompt(`Remove ${m.name} from the room? Reason (optional):`);
  if (reason !== null) void run(() => c.kick(props.room.roomId, m.userId, reason || undefined));
};
const ban = (m: RoomMember) => {
  const reason = prompt(`Ban ${m.name}? Reason (optional):`);
  if (reason !== null) void run(() => c.ban(props.room.roomId, m.userId, reason || undefined));
};
const unban = (m: RoomMember) => run(() => c.unban(props.room.roomId, m.userId));
const setLevel = (m: RoomMember, level: number) =>
  run(() => c.setPowerLevel(props.room.roomId, m.userId, level), `${m.name} is now ${role(level) || "a member"}`);

async function leave(): Promise<void> {
  if (!confirm(`Leave ${props.room.name}?`)) return;
  await run(async () => {
    await c.leave(props.room.roomId);
    panel.value = "none";
    openRoom(null);
  });
}
</script>

<template>
  <aside class="panel">
    <header class="row">
      <h3>Room details</h3>
      <span class="spacer" />
      <button class="icon" aria-label="Close details" @click="panel = 'none'">✕</button>
    </header>
    <div class="body">
      <section>
        <label for="room-name">Name</label>
        <div class="row">
          <input id="room-name" v-model="name" :disabled="!can.name" />
          <button v-if="can.name" @click="saveName">Save</button>
        </div>
        <label for="room-topic">Topic</label>
        <div class="row">
          <input id="room-topic" v-model="topic" :disabled="!can.topic" />
          <button v-if="can.topic" @click="saveTopic">Save</button>
        </div>
        <dl class="facts small">
          <dt>Address</dt><dd class="mono">{{ info.alias ?? "none" }}</dd>
          <dt>Room ID</dt><dd class="mono">{{ room.roomId }}</dd>
          <dt>Version</dt><dd>{{ info.version }}</dd>
          <dt>Join rule</dt><dd>{{ info.joinRule }}</dd>
          <dt>History</dt><dd>{{ info.historyVisibility }}</dd>
          <dt>Your level</dt><dd>{{ myLevel }} <span v-if="role(myLevel)" class="badge">{{ role(myLevel) }}</span></dd>
        </dl>
        <label v-if="published !== null" class="inline">
          <input
            type="checkbox"
            :checked="published"
            :disabled="!can.publish && !adminInfo"
            @change="setPublic(($event.target as HTMLInputElement).checked)"
          />
          Listed in the public room directory
        </label>
      </section>

      <section>
        <h4>Servers in this room</h4>
        <ul class="servers small">
          <li v-for="[server, n] in servers" :key="server">
            <span class="mono">{{ server }}</span>
            <span class="muted">{{ n }} {{ n === 1 ? "member" : "members" }}</span>
            <span v-if="server === serverOf(myId)" class="badge">this server</span>
            <span v-else class="badge">federated</span>
          </li>
        </ul>
      </section>

      <section>
        <div class="row">
          <h4>Members ({{ groups.joined.length }})</h4>
          <span class="spacer" />
          <button v-if="can.invite" class="link" @click="inviting = !inviting">{{ inviting ? "Done" : "+ Invite" }}</button>
        </div>
        <UserPicker v-if="inviting" :exclude="groups.joined.map((m) => m.userId)" @pick="invite" />
        <div v-if="can.invite && missingAgents.length && !inviting" class="add-agents small">
          Add an agent:
          <button v-for="a in missingAgents" :key="a.user_id" class="link" @click="invite(a.user_id)">{{ a.display_name }}</button>
        </div>
        <ul class="members">
          <li v-for="m in groups.joined" :key="m.userId" class="member">
            <UserAvatar :name="m.name" :mxc="m.getMxcAvatarUrl()" :size="28" :agent="isAgent(m.userId)" />
            <div class="who">
              <div>
                {{ m.name }}
                <span v-if="role(m.powerLevel)" class="badge">{{ role(m.powerLevel) }}</span>
                <span v-if="isAgent(m.userId)" class="badge agent">agent</span>
              </div>
              <div class="small muted mono">{{ m.userId }}</div>
            </div>
            <div v-if="m.userId !== myId" class="member-actions">
              <select
                v-if="can.powerLevels && m.powerLevel < myLevel"
                :value="m.powerLevel >= 100 ? 100 : m.powerLevel >= 50 ? 50 : 0"
                title="Power level"
                @change="setLevel(m, Number(($event.target as HTMLSelectElement).value))"
              >
                <option :value="0">Member</option>
                <option :value="50">Moderator</option>
                <option v-if="myLevel >= 100" :value="100">Admin</option>
              </select>
              <button v-if="can.kick && m.powerLevel < myLevel" class="icon" title="Remove" @click="kick(m)">⨯</button>
              <button v-if="can.ban && m.powerLevel < myLevel" class="icon" title="Ban" @click="ban(m)">⛔</button>
            </div>
          </li>
        </ul>
        <template v-if="groups.invited.length">
          <h5>Invited</h5>
          <ul class="members">
            <li v-for="m in groups.invited" :key="m.userId" class="member">
              <UserAvatar :name="m.name" :size="24" />
              <span class="who">{{ m.name }} <span class="small muted mono">{{ m.userId }}</span></span>
              <button v-if="can.kick" class="icon" title="Cancel invite" @click="run(() => c.kick(room.roomId, m.userId))">⨯</button>
            </li>
          </ul>
        </template>
        <template v-if="groups.banned.length">
          <h5>Banned</h5>
          <ul class="members">
            <li v-for="m in groups.banned" :key="m.userId" class="member">
              <span class="who mono small">{{ m.userId }}</span>
              <button v-if="can.ban" class="link" @click="unban(m)">Unban</button>
            </li>
          </ul>
        </template>
      </section>

      <section>
        <button class="danger" @click="leave">Leave room</button>
      </section>
    </div>
  </aside>
</template>

<style scoped>
.panel { border-left: 1px solid var(--border); background: var(--panel); display: flex; flex-direction: column; min-height: 0; }
header { padding: 0.75rem 1rem; border-bottom: 1px solid var(--border); }
h3 { margin: 0; font-size: 1rem; }
h4 { margin: 0.25rem 0; font-size: 0.9rem; }
h5 { margin: 0.75rem 0 0.25rem; font-size: 0.8rem; color: var(--muted); }
.body { flex: 1; overflow-y: auto; }
section { padding: 0.75rem 1rem; border-bottom: 1px solid var(--border); }
section label:first-child { margin-top: 0; }
.row input { flex: 1; min-width: 0; }
.facts { display: grid; grid-template-columns: auto 1fr; gap: 0.2rem 0.75rem; margin: 0.75rem 0 0; }
.facts dt { color: var(--muted); }
.facts dd { margin: 0; word-break: break-all; }
.servers { list-style: none; padding: 0; margin: 0.25rem 0 0; }
.servers li { display: flex; gap: 0.5rem; align-items: center; padding: 0.15rem 0; }
.members { list-style: none; padding: 0; margin: 0.4rem 0 0; }
.member { display: flex; gap: 0.5rem; align-items: center; padding: 0.3rem 0; }
.who { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; }
.member-actions { display: flex; gap: 0.2rem; align-items: center; }
.member-actions select { padding: 0.15rem; font-size: 0.8rem; }
.add-agents { margin-top: 0.3rem; display: flex; gap: 0.5rem; flex-wrap: wrap; }
</style>
