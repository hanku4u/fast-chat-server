<script setup lang="ts">
import { ClientEvent, RoomEvent, type MatrixEvent, type Room } from "matrix-js-sdk";
import { computed, onMounted, onUnmounted, ref } from "vue";
import {
  client, listAgents, react, startDirectChat, toMessage,
  type AgentInfo, type ChatMessage,
} from "./matrix";

const c = client.value!;
const rooms = ref<Room[]>([]);
const currentId = ref<string | null>(null);
const messages = ref<ChatMessage[]>([]);
const draft = ref("");
const agents = ref<AgentInfo[]>([]);

const current = computed(() => rooms.value.find((r) => r.roomId === currentId.value) ?? null);

function refreshRooms(): void {
  rooms.value = c.getRooms().filter((r) => r.getMyMembership() !== "leave");
}

function refreshTimeline(): void {
  const room = current.value;
  messages.value = room
    ? room.getLiveTimeline().getEvents().map(toMessage).filter((m): m is ChatMessage => !!m)
    : [];
}

function onTimeline(_e: MatrixEvent, room: Room | undefined): void {
  if (room?.roomId === currentId.value) refreshTimeline();
}

function select(roomId: string): void {
  currentId.value = roomId;
  refreshTimeline();
}

async function send(): Promise<void> {
  if (!currentId.value || !draft.value.trim()) return;
  await c.sendTextMessage(currentId.value, draft.value);
  draft.value = "";
}

async function chatWith(agent: AgentInfo): Promise<void> {
  select(await startDirectChat(agent.user_id));
}

async function join(roomId: string): Promise<void> {
  await c.joinRoom(roomId);
  select(roomId);
}

onMounted(async () => {
  c.on(ClientEvent.Room, refreshRooms);
  c.on(ClientEvent.Sync, refreshRooms);
  c.on(RoomEvent.Timeline, onTimeline);
  c.on(RoomEvent.MyMembership, refreshRooms);
  refreshRooms();
  agents.value = await listAgents();
});

onUnmounted(() => {
  c.off(ClientEvent.Room, refreshRooms);
  c.off(ClientEvent.Sync, refreshRooms);
  c.off(RoomEvent.Timeline, onTimeline);
  c.off(RoomEvent.MyMembership, refreshRooms);
});
</script>

<template>
  <div class="layout">
    <aside>
      <h3>Rooms</h3>
      <ul>
        <li v-for="room in rooms" :key="room.roomId" :class="{ active: room.roomId === currentId }">
          <a v-if="room.getMyMembership() === 'join'" href="#" @click.prevent="select(room.roomId)">{{ room.name }}</a>
          <span v-else>{{ room.name }} <button @click="join(room.roomId)">Join</button></span>
        </li>
      </ul>
      <h3>Agents</h3>
      <ul>
        <li v-for="agent in agents" :key="agent.user_id" :title="agent.description">
          {{ agent.display_name }}
          <button @click="chatWith(agent)">Chat</button>
        </li>
      </ul>
    </aside>
    <main v-if="current">
      <h2>{{ current.name }}</h2>
      <ol class="timeline">
        <li v-for="m in messages" :key="m.id" :class="{ notice: m.notice, agent: m.agent, thread: m.threadRoot }">
          <b>{{ m.senderName }}</b>
          <span v-if="m.agent" class="badge">agent</span>
          <span v-if="m.threadRoot" class="badge">in thread</span>
          <div class="body">{{ m.body }}</div>
          <div v-if="m.approval" class="approval">
            <button @click="react(current.roomId, m.id, m.approval.approve_key)">Approve</button>
            <button @click="react(current.roomId, m.id, m.approval.deny_key)">Deny</button>
          </div>
        </li>
      </ol>
      <form @submit.prevent="send">
        <input v-model="draft" placeholder="Message (mention an agent by name to ask it)" />
        <button type="submit">Send</button>
      </form>
    </main>
    <main v-else><p>Pick a room, or start a chat with an agent.</p></main>
  </div>
</template>

<style scoped>
.layout { display: grid; grid-template-columns: 16rem 1fr; height: calc(100vh - 3rem); }
aside { border-right: 1px solid #ddd; padding: 0 1rem; overflow-y: auto; }
aside ul { list-style: none; padding: 0; }
aside li { margin: 0.25rem 0; }
.active { font-weight: bold; }
main { display: flex; flex-direction: column; padding: 0 1rem; }
.timeline { flex: 1; overflow-y: auto; list-style: none; padding: 0; }
.timeline li { padding: 0.4rem 0; border-bottom: 1px solid #f0f0f0; }
.thread { margin-left: 1.5rem; }
.notice .body { color: #555; font-style: italic; }
.badge { font-size: 0.7rem; background: #eef; border-radius: 0.3rem; padding: 0 0.3rem; margin-left: 0.3rem; }
.body { white-space: pre-wrap; }
form { display: flex; gap: 0.5rem; padding: 0.5rem 0; }
input { flex: 1; padding: 0.4rem; }
</style>
