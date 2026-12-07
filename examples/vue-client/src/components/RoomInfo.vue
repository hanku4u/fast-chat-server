<script setup lang="ts">
// The member list: people grouped by role, with invite and add-an-agent at the top,
// and a menu on each member (role, direct message, remove, ban). Room settings live
// in RoomSettingsDialog.
import { EventType, type Room, type RoomMember } from "matrix-js-sdk";
import { computed, ref } from "vue";
import ContextMenu, { type MenuItem } from "./ContextMenu.vue";
import UserAvatar from "./UserAvatar.vue";
import { errorText, me, serverOf, track } from "../lib/session";
import {
  agents,
  canInvite,
  directChat,
  isAgent,
  notify,
  openRoom,
  openRoomDialog,
  panel,
  powerLevel,
  roomRole,
} from "../lib/store";

const props = defineProps<{ room: Room }>();
const c = me();
const myId = c.getUserId()!;

const levels = computed(() => {
  track();
  return props.room.currentState.getStateEvents(EventType.RoomPowerLevels, "")?.getContent() ?? {};
});
const myLevel = computed(() => {
  track();
  return powerLevel(props.room, myId);
});
const can = computed(() => {
  track();
  return {
    invite: canInvite(props.room),
    powerLevels: props.room.currentState.maySendStateEvent(EventType.RoomPowerLevels, myId),
    kick: myLevel.value >= (levels.value.kick ?? 50),
    ban: myLevel.value >= (levels.value.ban ?? 50),
  };
});

const groups = computed(() => {
  track();
  const members = props.room.getMembers();
  const byName = (a: RoomMember, b: RoomMember) => a.name.localeCompare(b.name);
  const joined = members.filter((m) => m.membership === "join");
  return {
    joinedCount: joined.length,
    roles: [
      { title: "Admins", members: joined.filter((m) => m.powerLevel >= 100).sort(byName) },
      { title: "Moderators", members: joined.filter((m) => m.powerLevel >= 50 && m.powerLevel < 100).sort(byName) },
      { title: "Members", members: joined.filter((m) => m.powerLevel < 50 && !isAgent(m.userId)).sort(byName) },
      { title: "Agents", members: joined.filter((m) => m.powerLevel < 50 && isAgent(m.userId)).sort(byName) },
    ].filter((g) => g.members.length),
    invited: members.filter((m) => m.membership === "invite").sort(byName),
    banned: members.filter((m) => m.membership === "ban").sort(byName),
  };
});

const missingAgents = computed(() => {
  track();
  return agents.value.filter((a) => {
    const membership = props.room.getMember(a.user_id)?.membership;
    return !membership || membership === "leave";
  });
});

async function run(action: () => Promise<unknown>, done?: string): Promise<void> {
  try {
    await action();
    if (done) notify(done);
  } catch (e) {
    notify(errorText(e), true);
  }
}

const invite = (userId: string, name: string) => run(() => c.invite(props.room.roomId, userId), `Invited ${name}`);
const kick = (m: RoomMember) => {
  const reason = prompt(`Remove ${m.name} from the room? Reason (optional):`);
  if (reason !== null) void run(() => c.kick(props.room.roomId, m.userId, reason || undefined), `Removed ${m.name}`);
};
const ban = (m: RoomMember) => {
  const reason = prompt(`Ban ${m.name}? They can't rejoin until unbanned. Reason (optional):`);
  if (reason !== null) void run(() => c.ban(props.room.roomId, m.userId, reason || undefined), `Banned ${m.name}`);
};
const unban = (m: RoomMember) => run(() => c.unban(props.room.roomId, m.userId), `Unbanned ${m.name}`);
const setLevel = (m: RoomMember, level: number) =>
  run(() => c.setPowerLevel(props.room.roomId, m.userId, level), `${m.name} is now ${roomRole(level) || "a member"}`);

// --- the member menu ------------------------------------------------------------------
const menu = ref<{ x: number; y: number; items: MenuItem[] } | null>(null);

function memberItems(m: RoomMember): MenuItem[] {
  const items: MenuItem[] = [];
  if (m.userId !== myId) {
    items.push({
      label: "Message",
      icon: "✉",
      action: () => void directChat(m.userId).then(openRoom, (e) => notify(errorText(e), true)),
    });
  }
  items.push({
    label: "Copy user ID",
    icon: "⧉",
    action: () => navigator.clipboard.writeText(m.userId).then(() => notify("Copied"), () => notify("Couldn't copy", true)),
  });
  const outranked = m.powerLevel < myLevel.value && m.userId !== myId;
  if (can.value.powerLevels && outranked) {
    const current = m.powerLevel >= 100 ? 100 : m.powerLevel >= 50 ? 50 : 0;
    const roles = [
      { level: 100, label: "Make admin" },
      { level: 50, label: "Make moderator" },
      { level: 0, label: "Make member" },
    ].filter((r) => r.level !== current && r.level <= myLevel.value);
    roles.forEach((r, i) => items.push({ label: r.label, icon: "★", separator: i === 0, action: () => void setLevel(m, r.level) }));
  }
  if (outranked && can.value.kick) items.push({ label: "Remove from room", icon: "⇥", danger: true, separator: true, action: () => kick(m) });
  if (outranked && can.value.ban) items.push({ label: "Ban", icon: "⛔", danger: true, separator: !can.value.kick, action: () => ban(m) });
  return items;
}

function openMenu(event: MouseEvent, m: RoomMember): void {
  if (event.type === "contextmenu") {
    menu.value = { x: event.clientX, y: event.clientY, items: memberItems(m) };
  } else {
    const r = (event.currentTarget as HTMLElement).getBoundingClientRect();
    menu.value = { x: r.right - 192, y: r.bottom + 4, items: memberItems(m) };
  }
}

const remote = (userId: string) => serverOf(userId) !== serverOf(myId);
</script>

<template>
  <aside class="panel">
    <header class="row">
      <h3>Members — {{ groups.joinedCount }}</h3>
      <span class="spacer" />
      <button class="icon" aria-label="Close members" title="Close" @click="panel = 'none'">✕</button>
    </header>
    <div class="body">
      <div v-if="can.invite" class="top-actions">
        <button class="primary invite" @click="openRoomDialog('invite', room.roomId)">＋ Invite people</button>
        <div v-if="missingAgents.length" class="add-agents small">
          <span class="muted">Add an agent:</span>
          <button v-for="a in missingAgents" :key="a.user_id" class="link" @click="invite(a.user_id, a.display_name)">{{ a.display_name }}</button>
        </div>
      </div>

      <section v-for="g in groups.roles" :key="g.title">
        <h4>{{ g.title }} — {{ g.members.length }}</h4>
        <div
          v-for="m in g.members"
          :key="m.userId"
          class="member"
          tabindex="0"
          @contextmenu.prevent="openMenu($event, m)"
          @keydown.enter="openMenu($event as unknown as MouseEvent, m)"
        >
          <UserAvatar :name="m.name" :mxc="m.getMxcAvatarUrl()" :size="32" :agent="isAgent(m.userId)" />
          <div class="who">
            <div class="name-line">
              <span class="name" :class="{ admin: m.powerLevel >= 100, mod: m.powerLevel >= 50 && m.powerLevel < 100 }">{{ m.name }}</span>
              <span v-if="isAgent(m.userId)" class="badge agent">agent</span>
              <span v-if="m.userId === myId" class="you small muted">you</span>
            </div>
            <div class="id small muted mono" :title="m.userId">{{ m.userId }}<span v-if="remote(m.userId)"> ⇄</span></div>
          </div>
          <button class="icon more" :aria-label="`Options for ${m.name}`" title="Options" @click.stop="openMenu($event, m)">⋯</button>
        </div>
      </section>

      <section v-if="groups.invited.length">
        <h4>Invited — {{ groups.invited.length }}</h4>
        <div v-for="m in groups.invited" :key="m.userId" class="member faded">
          <UserAvatar :name="m.name" :size="32" />
          <div class="who">
            <div class="name">{{ m.name }}</div>
            <div class="id small muted mono">{{ m.userId }}</div>
          </div>
          <button v-if="can.kick" class="icon" :aria-label="`Cancel invite for ${m.name}`" title="Cancel invite" @click="run(() => c.kick(room.roomId, m.userId), 'Invite cancelled')">✕</button>
        </div>
      </section>

      <section v-if="groups.banned.length">
        <h4>Banned — {{ groups.banned.length }}</h4>
        <div v-for="m in groups.banned" :key="m.userId" class="member faded">
          <div class="who"><div class="id small mono">{{ m.userId }}</div></div>
          <button v-if="can.ban" class="link small" @click="unban(m)">Unban</button>
        </div>
      </section>
    </div>
    <ContextMenu v-if="menu" :x="menu.x" :y="menu.y" :items="menu.items" @close="menu = null" />
  </aside>
</template>

<style scoped>
.panel { background: var(--panel-alt); display: flex; flex-direction: column; min-height: 0; }
header { height: 48px; flex-shrink: 0; padding: 0 0.75rem 0 1rem; box-shadow: 0 1px 0 rgba(0, 0, 0, 0.2); }
h3 { margin: 0; font-size: 0.95rem; }
h4 { margin: 1.1rem 0.5rem 0.3rem; font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.02em; color: var(--muted); }
.body { flex: 1; overflow-y: auto; padding: 0 0.5rem 1rem; }
.top-actions { padding: 0.75rem 0.5rem 0; }
.invite { width: 100%; }
.add-agents { margin-top: 0.5rem; display: flex; gap: 0.5rem; flex-wrap: wrap; align-items: center; }
.member { position: relative; display: flex; gap: 0.6rem; align-items: center; padding: 0.3rem 0.5rem; border-radius: 4px; outline: none; }
.member:hover, .member:focus-visible { background: var(--sidebar-hover); }
.member.faded { opacity: 0.75; }
.who { flex: 1; min-width: 0; }
.name-line { display: flex; align-items: center; gap: 0.35rem; min-width: 0; }
.name { font-weight: 500; color: var(--text); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.name.admin { color: var(--warn); }
.name.mod { color: var(--accent-text); }
.id { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 0.72rem; }
.more { display: none; }
.member:hover .more, .member:focus-within .more { display: block; }

/* Phones: the member list is a full-screen sheet, and its menu button is
   always visible (there is no hover). */
@media (max-width: 48rem) {
  .panel { position: fixed; inset: 56px 0 0; z-index: 30; border-left: none; }
  .member { padding: 0.5rem; }
  .more { display: block; padding: 0.4rem 0.5rem; }
  .body { padding: 0 0.65rem max(1rem, env(safe-area-inset-bottom)); }
}
</style>
