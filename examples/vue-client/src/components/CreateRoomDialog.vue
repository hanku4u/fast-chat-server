<script setup lang="ts">
import { Preset, Visibility } from "matrix-js-sdk";
import { ref } from "vue";
import ModalDialog from "./ModalDialog.vue";
import UserPicker from "./UserPicker.vue";
import { errorText, me, serverOf } from "../lib/session";
import { createRoomInSpace, currentSpace, type RoomAccess } from "../lib/spaces";
import { notify, openRoom } from "../lib/store";

const emit = defineEmits<{ close: [] }>();
const c = me();
const name = ref("");
const topic = ref("");
const alias = ref("");
const isPublic = ref(false);
// In a space, the room joins it; by default the space's members may join it.
const space = currentSpace.value;
const access = ref<RoomAccess>("space");
const invites = ref<string[]>([]);
const busy = ref(false);
const error = ref("");

function aliasFromName(): void {
  if (!alias.value) alias.value = name.value.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
}

async function create(): Promise<void> {
  busy.value = true;
  error.value = "";
  try {
    if (space) {
      const roomId = await createRoomInSpace(space.roomId, {
        name: name.value.trim(),
        topic: topic.value.trim() || undefined,
        access: access.value,
        invite: invites.value,
      });
      notify(`Created ${name.value} in ${space.name}`);
      openRoom(roomId);
      emit("close");
      return;
    }
    const { room_id } = await c.createRoom({
      name: name.value.trim(),
      topic: topic.value.trim() || undefined,
      room_alias_name: isPublic.value && alias.value ? alias.value : undefined,
      preset: isPublic.value ? Preset.PublicChat : Preset.PrivateChat,
      visibility: isPublic.value ? Visibility.Public : Visibility.Private,
      invite: invites.value,
    });
    notify(`Created ${name.value}`);
    openRoom(room_id);
    emit("close");
  } catch (e) {
    error.value = errorText(e);
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <ModalDialog :title="space ? `Create a room in ${space.name}` : 'Create a room'" @close="emit('close')">
    <form id="create-room" @submit.prevent="create">
      <label for="cr-name">Name</label>
      <input id="cr-name" v-model="name" required placeholder="e.g. Platform team" style="width: 100%" @blur="aliasFromName" />
      <label for="cr-topic">Topic</label>
      <input id="cr-topic" v-model="topic" placeholder="What is this room about?" style="width: 100%" />
      <fieldset v-if="space" class="access">
        <legend>Who can join</legend>
        <label class="inline"><input v-model="access" type="radio" value="space" /> Members of {{ space.name }}</label>
        <label class="inline"><input v-model="access" type="radio" value="invite" /> Only people who are invited</label>
        <label class="inline"><input v-model="access" type="radio" value="public" /> Anyone on the server</label>
      </fieldset>
      <label v-else class="inline"><input v-model="isPublic" type="checkbox" /> Public: anyone on the server can find and join it</label>
      <template v-if="isPublic && !space">
        <label for="cr-alias">Address</label>
        <div class="row">
          <span class="mono muted">#</span>
          <input id="cr-alias" v-model="alias" style="flex: 1" />
          <span class="mono muted">:{{ serverOf(c.getUserId()!) }}</span>
        </div>
      </template>
      <label>Invite</label>
      <div v-if="invites.length" class="chips">
        <span v-for="u in invites" :key="u" class="chip">
          {{ u }} <button type="button" class="icon" @click="invites = invites.filter((x) => x !== u)">✕</button>
        </span>
      </div>
      <UserPicker :exclude="invites" @pick="(u) => invites.push(u)" />
      <p v-if="error" class="error">{{ error }}</p>
    </form>
    <template #footer>
      <button @click="emit('close')">Cancel</button>
      <button class="primary" type="submit" form="create-room" :disabled="busy || !name.trim()">Create</button>
    </template>
  </ModalDialog>
</template>

<style scoped>
.access { border: none; padding: 0; margin: 0.9rem 0 0; display: flex; flex-direction: column; gap: 0.4rem; }
.access legend { font-size: 0.75rem; font-weight: 700; text-transform: uppercase; color: var(--muted); margin-bottom: 0.3rem; padding: 0; }
.chips { display: flex; flex-wrap: wrap; gap: 0.3rem; margin-bottom: 0.4rem; }
.chip { display: inline-flex; align-items: center; background: var(--accent-soft); color: var(--accent-text); border-radius: 4px; padding: 0.1rem 0.1rem 0.1rem 0.5rem; font-size: 0.85rem; }
</style>
